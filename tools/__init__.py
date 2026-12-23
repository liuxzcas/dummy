"""tools 包 — 工具注册表与工具实现

从 tools.py 拆分为包结构，每个工具独立文件。
集中式注册：所有注册调用在 create_default_registry() 中完成。
"""


from .registry import Tool, ToolRegistry, InterruptSignal
from .terminal import OUTPUT_ENCODINGS, available_shells, terminal_handler
from .read_file import read_file_handler
from .write_file import write_file_handler
from .plan import plan_handler
from .web_search import web_search_handler
from .web_extract import web_extract_handler
from .read_image import read_image_handler


def create_default_registry() -> ToolRegistry:
    """工厂函数：创建并初始化一个包含默认工具的注册表。"""
    registry = ToolRegistry()

    # ---- terminal ----
    shells = list(available_shells())
    shell_info = (f"默认 {shells[0]}。按所选解释器的原生语法写命令并引用含空格的路径。"
                  "Windows Terminal 是宿主。cmd 仅短单行，PowerShell 用分号分隔。远程使用已授权的 ssh 命令，远端语法由目标决定。")
    registry.register(
        name="terminal",
        description=(
            "在本地系统 shell 中执行命令，返回命令的输出结果。"
            "当你需要读取文件、运行脚本、安装软件、查询系统信息等操作时使用。"
            f"{shell_info}"
            "命令一执行完就立刻返回（即使 timeout 设得很大也不会变慢），"
            "所以给构建、安装、测试套件这类长任务设大一点的 timeout 没有额外代价。"
            "注意：此命令会在用户系统上直接执行，请谨慎使用 rm、del 等破坏性操作。"
        ),
        parameters={
            "command": {
                "type": "string",
                "description": "要执行的 shell 命令。无需手动转码，不要为乱码重复执行。",
            },
            "shell": {"type": "string", "enum": ["auto", *shells],
                      "description": f"默认 auto 使用 {shells[0]}。指定其他解释器时用对应语法。"},
            "output_encoding": {"type": "string", "enum": list(OUTPUT_ENCODINGS),
                                "description": "默认 auto。仅已知程序输出编码时指定，作用于 stdout/stderr。"},
            "timeout": {
                "type": "integer",
                "description": "可选，单位秒。默认 120，最大 600。只影响长任务的等待上限；命令提前结束会立刻返回。",
            },
        },
        required=["command"],
        handler=terminal_handler,
        confirm=True,  # 执行本地命令,需用户确认(确认交互在 handler 内)
    )

    # ---- read_file ----
    registry.register(
        name="read_file",
        description=(
            "读取指定文件的内容并返回。"
            "当你需要查看代码、配置文件、日志等文本文件的内容时使用。"
            "支持 offset 和 limit 参数实现分页读取。"
        ),
        parameters={
            "path": {
                "type": "string",
                "description": "文件路径（绝对路径或相对路径）。",
            },
            "offset": {
                "type": "integer",
                "description": "起始行号（从 1 开始，默认 1）。",
            },
            "limit": {
                "type": "integer",
                "description": "最多读取的行数（默认全部）。",
            },
        },
        required=["path"],
        handler=read_file_handler,
        confirm=True,
    )

    registry.register(
        name="write_file",
        description=("写入文本文件。局部修改优先用 replace，原文必须唯一匹配；"
                     "overwrite 新建或全覆盖为 UTF-8，append 追加，line 按行替换。"
                     "局部修改沿用已有文件编码，.py 默认验证语法。"),
        parameters={
            "path": {"type": "string", "description": "绝对路径或相对当前工作区的路径。"},
            "content": {"type": "string", "description": "新内容。replace 时空串表示删除匹配段。"},
            "mode": {"type": "string", "enum": ["overwrite", "append", "line", "replace"],
                     "description": "默认 overwrite。按原文替换必须指定 replace。"},
            "old_string": {"type": "string", "description": "仅 replace 必填，原样提供唯一匹配的非空原文。"},
            "line": {"type": "integer", "description": "仅 line 必填，从 1 开始。"},
            "line_end": {"type": "integer", "description": "结束行（含），默认等于 line。"},
            "verify": {"type": "boolean", "description": "默认验证，分段写可只验证最后一次。"},
        },
        required=["path", "content"],
        handler=write_file_handler,
        confirm=True,
    )

    registry.register(
        name="plan",
        description="读写当前任务或会话的计划，路径自动确定。write 整份写入目标、读到的、推断和步骤。",
        parameters={
            "action": {"type": "string", "enum": ["read", "write"]},
            "content": {"type": "string", "description": "仅 write 必填，完整计划正文。"},
        },
        required=["action"],
        handler=plan_handler,
        confirm=True,
    )

    # ---- web_search ----
    registry.register(
        name="web_search",
        description=(
            "搜索网络并返回搜索结果列表（标题、链接、内容摘要）。"
            "当需要查找实时信息、文档、新闻、代码示例等网络内容时使用。"
            "使用 Tavily Search API，结果质量高。"
            "每条搜索请求有 15 秒超时。"
            "需要设置 TAVILY_API_KEY 环境变量。"
        ),
        parameters={
            "query": {
                "type": "string",
                "description": "搜索关键词。",
            },
            "limit": {
                "type": "integer",
                "description": "返回的结果数量，默认 5，最大 10。",
            },
        },
                required=["query"],
handler=web_search_handler,
    )

    # ---- web_extract ----
    registry.register(
        name="web_extract",
        description=(
            "提取指定 URL 网页的可读文本内容（去除广告、导航等噪音）。"
            "当需要读取在线文档、文章、API 文档等网页内容时使用。"
            "自动处理编码、提取标题。最大提取 10000 字符，超出部分截断。"
            "注意：无法渲染 JavaScript，SPA 页面可能提取不全。"
        ),
        parameters={
            "url": {
                "type": "string",
                "description": "网页 URL。自动补全 https:// 前缀。",
            },
            "char_limit": {
                "type": "integer",
                "description": "最大提取字符数，默认 10000。",
            },
        },
                required=["url"],
handler=web_extract_handler,
    )

    # ---- read_image ----
    registry.register(
        name="read_image",
        description=(
            "读取本地图片并交给模型查看（多模态）。"
            "当需要理解截图、照片、图表、扫描件等图片内容时使用。"
            "本工具不做 OCR —— 图片直接送给模型,由模型自己看图。"
            "相对路径以 garage 为基准,也可用绝对路径。"
            "可选 question 指定你想从图片里得到什么答案,"
            "比让模型自由描述更聚焦。"
            "注意:图片会发送给在线模型,请确认不含敏感信息。"
        ),
        parameters={
            "path": {
                "type": "string",
                "description": "图片路径。相对路径以 garage 为基准。",
            },
            "question": {
                "type": "string",
                "description": (
                    "可选。针对这张图的具体问题,例如"
                    "'这个报错是什么原因' / '表格第三列是什么'。"
                    "不传则让模型自由描述图片内容。"
                ),
            },
        },
        required=["path"],
        handler=read_image_handler,
        confirm=True,   # 图片会发给在线模型,需用户确认(隐私提示)
    )

    return registry
