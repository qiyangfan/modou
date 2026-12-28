"""调用 OpenAI 兼容的 BYOK 端点；传输层可注入，测试不触发真实网络。"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

ENV_BASE_URL = "MOUDO_AI_BASE_URL"
ENV_API_KEY = "MOUDO_AI_API_KEY"
ENV_MODEL = "MOUDO_AI_MODEL"

DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_REQUEST_BYTES = 1_048_576
MAX_RESPONSE_BYTES = 1_048_576
_RETRYABLE_HTTP_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})

Transport = Callable[[str, str, dict[str, Any], float], dict[str, Any]]

_JSON_ARRAY_PATTERN = re.compile(r"\[.*\]", re.DOTALL)


def extract_json_array(content: str) -> list[Any] | None:
    """提取回复中的 JSON 数组；找不到或不是数组时返回 None。"""
    match = _JSON_ARRAY_PATTERN.search(content)
    if match is None:
        return None
    try:
        items = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return items if isinstance(items, list) else None


class AiCallError(Exception):
    """BYOK 调用失败（网络/超时/响应不可解析）；调用方据此降级，不中断报告。"""


@dataclass
class AiConfig:
    base_url: str
    api_key: str
    model: str


def config_from_env(env: Mapping[str, str]) -> AiConfig | None:
    """三个环境变量缺一（含空白值）即视为未配置，不发起网络请求。"""
    base_url = (env.get(ENV_BASE_URL) or "").strip()
    api_key = (env.get(ENV_API_KEY) or "").strip()
    model = (env.get(ENV_MODEL) or "").strip()
    if not base_url or not api_key or not model:
        return None
    return AiConfig(base_url=base_url, api_key=api_key, model=model)


def _is_loopback(host: str | None) -> bool:
    """本机回环地址允许 http(BYOK 本地 Ollama/vLLM 的常见形态,数据不出主机)。"""
    if host is None:
        return False
    if host in {"localhost", "::1"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validate_endpoint(url: str) -> None:
    """密钥随请求头明文发送:非 https 仅对回环主机放行。"""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https" and parts.netloc:
        return
    if parts.scheme == "http" and parts.netloc and _is_loopback(parts.hostname):
        return
    raise AiCallError(f"AI endpoint must be https or loopback http, got: {url}")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        _req: urllib.request.Request,
        _fp: Any,
        _code: int,
        _msg: str,
        _hdrs: Any,
        _newurl: str,
    ) -> None:
        return None


def default_transport(url: str, api_key: str, payload: dict[str, Any], timeout: float) -> dict[str, object]:
    """用标准库调用 OpenAI 兼容端点。"""
    _validate_endpoint(url)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(body) > MAX_REQUEST_BYTES:
        raise AiCallError(f"request exceeds {MAX_REQUEST_BYTES} bytes")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    # 端点已校验:https 或回环 http;request 不携带 scheme,bandit 无从判断。
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310
    opener = urllib.request.build_opener(_NoRedirectHandler())
    with opener.open(request, timeout=timeout) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise AiCallError(f"response exceeds {MAX_RESPONSE_BYTES} bytes")
    try:
        decoded = json.loads(body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AiCallError(f"invalid AI endpoint response: {exc}") from exc
    if not isinstance(decoded, dict):
        raise AiCallError("invalid AI endpoint response shape")
    return decoded


def _is_retryable(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in _RETRYABLE_HTTP_STATUSES
    return isinstance(exc, (TimeoutError, ConnectionError, OSError, http.client.HTTPException, urllib.error.URLError))


def complete(
    config: AiConfig,
    payload: dict[str, Any],
    *,
    transport: Transport = default_transport,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    attempts: int = 2,
) -> str:
    """发送 chat/completions 请求并返回回复文本；失败按 attempts 重试，耗尽后抛 AiCallError。"""
    last_error: AiCallError | None = None
    for attempt in range(max(1, attempts)):
        try:
            response = transport(
                config.base_url.rstrip("/") + "/chat/completions",
                config.api_key,
                payload,
                timeout_seconds,
            )
            try:
                content = response["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise AiCallError("invalid AI endpoint response shape") from exc
            if content is None:
                raise AiCallError("empty content in AI response")
            if not isinstance(content, str):
                raise AiCallError("invalid AI endpoint response shape")
            return content
        except AiCallError:
            raise
        except Exception as exc:
            if isinstance(exc, urllib.error.HTTPError):
                message = f"HTTP {exc.code}: {exc.reason}"
                exc.close()
            else:
                message = str(exc) or exc.__class__.__name__
            last_error = AiCallError(message)
            if not _is_retryable(exc) or attempt + 1 >= max(1, attempts):
                raise last_error from exc
    if last_error is None:  # attempts >= 1 时不可达，仅用于类型收窄
        raise AiCallError("AI call failed without error detail")
    raise last_error


def chat_content(
    config: AiConfig,
    *,
    system: str,
    user_payload: object,
    transport: Transport = default_transport,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    """单轮补全：把 system 与 user 载荷装配为请求体，语义同 complete。"""
    payload = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
        "temperature": 0,
    }
    return complete(config, payload, transport=transport, timeout_seconds=timeout_seconds)
