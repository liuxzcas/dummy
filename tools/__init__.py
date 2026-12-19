"""tools 包 — 工具注册表与工具实现

从 tools.py 拆分为包结构，每个工具独立文件。
集中式注册：所有注册调用在 create_default_registry() 中完成。
"""

import os

from .registry import Tool, ToolRegistry, InterruptSignal
from .terminal import terminal_handler
from .read_file import read_file_handler
from .write_file import write_file_handler
from .edit_file import edit_file_handler
from .web_search import web_search_handler
from .web_extract import web_extract_handler
from .read_image import read_image_handler


def create_default_registry() -> ToolRegistry:
    """工厂函数：创建并初始化一个包含默认工具的注册表。"""
    registry = ToolRegistry()

    # ---- terminal ----
    shell_info = ("Windows 优先使用 git-bash，支持 /d/xxx 或 D:/xxx，缺少 bash 时使用 cmd。"
                  if os.name == "nt" else
                  "优先使用系统 bash，缺少 bash 时使用 /bin/sh。使用当前系统的 POSIX 路径。")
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
                "description": "要执行的 shell 命令。使用 POSIX shell 语法（ls, cat, grep 等）。路径用斜杠（C:/Users/ 或 /c/Users/）。",
            },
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
            "读计划用 plan=true（不用传 path）。"
        ),
        parameters={
            "path": {
                "type": "string",
                "description": "文件路径（绝对路径或相对路径）。plan=true 时可省略。",
            },
            "offset": {
                "type": "integer",
                "description": "起始行号（从 1 开始，默认 1）。",
            },
            "limit": {
                "type": "integer",
                "description": "最多读取的行数（默认全部）。",
            },
            "plan": {
                "type": "boolean",
                "description": "读本会话的计划（不用给 path）。",
            },
        },
                required=["path"],
handler=read_file_handler,
        confirm=True,  # 读取本地文件,需用户确认(含隐私提示)
    )

    # ---- write_file ----
    registry.register(
        name="write_file",
        description=(
            "将内容写入指定文件。"
            "当需要创建新文件或覆盖已有文件时使用。"
            "自动创建父目录。"
            "支持三种模式：overwrite（覆盖，默认）、append（追加到文件末尾）"
            "和 line（替换指定行或行范围的内容，通过 line 和 line_end 参数控制）。"
            "对 .py 文件默认自动做语法检查，发现错误会返回具体行号。"
            "如果文件需要分多次写入，最后一次设 verify=True，之前设 False。"
            "如果生成的内容超过500行，建议分多次写入。"
            "注意：只能写入文本内容（UTF-8 编码）。"
        ),
        parameters={
            "path": {
                "type": "string",
                "description": "文件路径。可以是绝对路径或相对于项目目录的路径。",
            },
            "content": {
                "type": "string",
                "description": "要写入的文件内容（文本）。",
            },
            "mode": {
                "type": "string",
                "description": "写入模式：overwrite（覆盖，默认）、append（追加到文件末尾）或 line（替换指定行）。",
                "enum": ["overwrite", "append", "line"],
            },
            "line": {
                "type": "integer",
                "description": "仅 mode='line' 时有效。要替换的起始行号（从 1 开始）。",
            },
            "line_end": {
                "type": "integer",
                "description": "仅 mode='line' 时有效。要替换的结束行号（含两端，默认等于 line，即只替换一行）。",
            },
            "plan": {
                "type": "boolean",
                "description": "写本会话的计划（路径与文件名由工具决定，忽略 path 的目录部分）。",
            },
        },
                required=["path", "content"],
handler=write_file_handler,
        confirm=True,  # 写入本地文件,需用户确认(diff/行级预览)
    )

    # ---- edit_file ----
    registry.register(
        name="edit_file",
        description=(
            "修改已有文件的一段内容：把 old_string 替换成 new_string。"
            "**修改已有文件一律优先用 edit_file**；"
            "write_file(overwrite) 只用于新建文件或小文件全覆盖。"
            "用法：把要改的那段原样抄进 old_string（必须恰好出现一次），"
            "要换成什么写进 new_string。"
            "如果 old_string 出现多次、找不到，工具会如实告诉你、不替你猜 —— "
            "那就把 old_string 写长一点（带上前后几行上下文）。"
            "改 .py 文件默认自动做语法检查。"
        ),
        parameters={
            "path": {
                "type": "string",
                "description": "文件路径（同 write_file：相对路径落到 garage 下）。",
            },
            "old_string": {
                "type": "string",
                "description": "要被替换的原文。必须在文件里**恰好出现一次**。",
            },
            "new_string": {
                "type": "string",
                "description": "替换成什么。空字符串 = 删掉这段。",
            },
        },
        required=["path", "old_string", "new_string"],
        handler=edit_file_handler,
        confirm=True,  # 修改文件需确认(diff 预览)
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
