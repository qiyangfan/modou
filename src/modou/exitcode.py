"""进程退出码单源：verify/compare/merge/optimize/lint/patrol 各车道共用。

口径：0=成功或无发现；1=存在发现/差异/门槛不通过；2=环境或输入错误。
优化车道是唯一两值档：建议是观点不是发现，不存在 1 档，仍复用同一常量。
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2

__all__ = ["EXIT_ERROR", "EXIT_FINDINGS", "EXIT_OK"]
