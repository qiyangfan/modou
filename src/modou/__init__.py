"""墨斗（modou）：数据库工程化的本地层。"""

# 版本单一事实源（M-003）：pyproject 以 hatchling 动态版本从这里读取；
# CLI、MCP、pack 产物头三处消费本值，元数据由构建保证同源。
__version__ = "1.0.0"
