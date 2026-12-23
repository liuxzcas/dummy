"""
tools/registry.py — 工具注册表核心

定义了 Tool（单个工具的封装）和 ToolRegistry（注册表）两个类。

=== dispatch 层加固 ===

dispatch() 统一处理以下横切关注点，各 handler 只关心业务逻辑：

1. 异常兜底：所有 handler 抛出的异常都被捕获并格式化为错误字符串。
   这样 core.py 不需要为 dispatch 单独做 try/except。
   —— 例外：InterruptSignal（用户 /p 打断）必须穿透，不做兜底。

2. 结果规范化：
   - None → ""
   - dict/list → json.dumps()
   - 其他类型 → str()
   确保回注给 LLM 的永远是字符串。

3. 超时控制：
   通过 tool.timeout 属性设置（默认无限制）。
   使用 concurrent.futures 实现跨平台超时。

=== 确认机制（2026-08-14 定稿） ===

确认语义归 handler（每种工具展示自己的确认内容），/p 拦截归 core：

- 工具注册时 confirm=True 声明需要确认
- dispatch 时向 handler 注入 _confirm 函数（core 提供）：
  * 输入收集：所有确认输入统一经 _confirm（单点 /p 检查）
  * /p 拦截：命中 '/p' 抛 InterruptSignal（纯触发，不携带提示词），
    普通输入原样返回给 handler 做 y/n/d 语义判断
- handler 不裸调 input()，打断不可能被 handler 内部逻辑误用
"""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event
from typing import Any, Callable, Literal, Optional

from lessons import is_tool_error


class InterruptSignal(Exception):
    """传递执行端能证明的阶段和输出。未标明阶段时不能推断可重试。"""

    def __init__(self, *, phase: Literal["before", "running", "unknown"] = "unknown",
                 partial_output: str = "", revision: str = ""):
        super().__init__("用户 /p 打断")
        self.phase = phase
        self.partial_output = partial_output
        self.revision = revision


# 每次派发的执行资格只在本次 handler 所在线程生效，不作为模型参数传递。
_active_guard: ContextVar[Optional[Callable[[], None]]] = ContextVar(
    "tool_dispatch_guard", default=None)


_receipt_sink = ContextVar("tool_receipt_sink", default=None)


@contextmanager
def capture_late_result(callback):
    """超时线程只回报本次尝试，不能写 Agent 历史或驱动下一步。"""
    token = _receipt_sink.set(callback)
    try:
        yield
    finally:
        _receipt_sink.reset(token)


class ReadReceipt(str):
    """绑定读取时实际观察到的输入版本，不重新访问文件。"""

    def __new__(cls, text, target, raw):
        import hashlib
        result = super().__new__(cls, text)
        result.target = target
        result.version = hashlib.sha256(raw).hexdigest()
        return result


def file_version(path):
    """Digest regular files without retaining their content."""
    import hashlib
    import os
    import stat
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise ValueError("not a regular file")
    with open(path, "rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class FileReceipt(str):
    """成功提交的目标及提交前观测。兼容原有字符串接口。"""

    def __new__(cls, text, target, existed, verification=None, version=None):
        result = super().__new__(cls, text)
        result.target = target
        result.existed = existed
        result.verification = verification
        result.version = version
        return result


class UncertainResult(str):
    """调用已交给处理器，无法仅凭异常推定没有产生外部影响。"""


def check_before_action() -> None:
    """在耗时准备之后、不可拆分的操作之前重新确认。直接调用 handler 时不干预。"""
    guard = _active_guard.get()
    if guard is not None:
        guard()


class Tool:
    """单个工具的封装。

    属性：
    - name: 工具名称，LLM 通过这个名字来调用
    - schema: OpenAI 格式的工具定义（发给 LLM）
    - handler: 实际执行工具的函数
    - timeout: 超时秒数（None=无限制，可用于防止 handler 卡死）
    - confirm: 是否需要用户确认（确认交互在 handler 内，但输入收集与
               /p 拦截由 core 注入的 _confirm 函数统一处理）
    """

    def __init__(
        self,
        name: str,
        schema: dict,
        handler: Callable[..., str],
        timeout: Optional[int] = None,
        confirm: bool = False,
    ):
        self.name = name
        self.schema = schema
        self.handler = handler
        self.timeout = timeout
        self.confirm = confirm


class ToolRegistry:
    """工具注册表。

    核心职责：
    1. register():      注册新工具
    2. get_tool_definitions(): 获取所有工具定义（发给 LLM）
    3. dispatch():      根据工具名找到 handler 并执行（含加固逻辑）
    """

    def __init__(self):
        self._tools: dict[str, Tool] = {}
        self._dispatch_probe: Optional[Callable[[], bool]] = None
        # 确认函数提供者（core 注入）：handler 的 _confirm 参数从这里来
        self._confirm_provider: Optional[Callable[[str], str]] = None
        # Phase 3 Step 4:错误统计(D3-A 检测源 + §3.5 量化评估)
        # stats[tool] = {"calls", "errors", "error_samples"(最近 3 条)}
        self.stats: dict[str, dict] = {}
        self.unknown_calls = 0

    def set_dispatch_probe(self, probe: Callable[[], bool]) -> None:
        """入口提供只消费停止信号的探针，独立于批准策略。"""
        self._dispatch_probe = probe

    def _invoke(self, tool: Tool, arguments: dict, expired: Event | None = None):
        probe = self._dispatch_probe

        def guard():
            # 不能让迟到的超时线程消费下一轮的停止信号。
            if expired is not None and expired.is_set():
                raise TimeoutError("本次派发已过期")
            if probe is not None and probe():
                raise InterruptSignal(phase="before")

        token = _active_guard.set(guard)
        try:
            guard()
            return tool.handler(**arguments)
        finally:
            _active_guard.reset(token)

    def set_confirm_provider(self, provider: Callable[[str], str]) -> None:
        """注入确认函数提供者（core 在构造后调用）。

        provider 是一个包装 input() 的函数：内部先做 '/p' 检查，
        命中抛 InterruptSignal，否则把用户输入原样返回给 handler 处理。
        """
        self._confirm_provider = provider

    def register(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any],
        handler: Callable[..., str],
        timeout: Optional[int] = None,
        confirm: bool = False,
        required: list[str] | None = None,
    ):
        """注册一个新工具。

        新增参数：
        - timeout: 可选，该工具的超时秒数。
                   超过此时间未返回会被强制中断。
        - confirm: 可选，是否需要用户确认。确认交互写在 handler 内
                   （通过可选的 _confirm 参数），输入收集与 /p 拦截由
                   core 注入的确认函数统一处理。
        - required: **必填参数名列表**。不传时默认全部必填（保持旧行为）。

        ============ 为什么需要 required(2026-10-30 用户实测) ============
        原来一律 `"required": list(parameters.keys())` —— 把**所有**参数
        都标成必填,**连有默认值的可选参数也算**。

        write_file 有 6 个参数(path/content/mode/line/line_end/verify),
        schema 却说 6 个都必须给 —— 实测后果(742 次调用统计):
          · `line=0` 报"行号越界"16 次:模型以为 line 必填,只好瞎填一个值;
            而 line 只在 mode='line' 时才有意义。
          · 缺 path 14 次:6 个"必填"参数里最容易漏的就是第一个。

        改成显式声明后,write_file 的 required 只剩 ["path", "content"]。
        """
        req = list(required) if required is not None else list(parameters.keys())
        schema = {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": parameters,
                    "required": req,
                },
            },
        }
        self._tools[name] = Tool(
            name=name,
            schema=schema,
            handler=handler,
            timeout=timeout,
            confirm=confirm,
        )

    def get_tool_definitions(self) -> list[dict]:
        """获取所有工具定义列表（发给 LLM 的 tools 参数）。"""
        return [tool.schema for tool in self._tools.values()]

    def _normalize_result(self, raw: Any) -> Any:
        """将工具返回值规范化。

        规则：
        - None → ""
        - str → 原样返回
        - **_multimodal 标记的 dict → 原样返回(不改 JSON 字符串)**
        - list/dict → json.dumps()
        - 其他 → str()

        ============ 为什么要放行 _multimodal(2026-11-10) ============
        图片工具的返回值必须是结构化的:

            {"_multimodal": True,
             "content": [{"type": "text", ...},
                         {"type": "image_url", "image_url": {...}}],
             "text_summary": "..."}

        如果这里按老规则 json.dumps 成字符串,模型收到的会是
        {"_multimodal": true, "content": [...]} 这一坨**文本**,
        根本看不到图片 —— 正是 Claude Code issue #1671 里
        "图片退化成 base64 文本"的那个坑。

        所以带 _multimodal 标记的 dict 直接透传,交给 core 转成
        OpenAI 多部分 content。
        """
        if raw is None:
            return ""
        if isinstance(raw, str):
            return raw
        if isinstance(raw, dict) and raw.get("_multimodal"):
            return raw          # ← 图片:原样交给 core
        if isinstance(raw, (list, dict)):
            try:
                return json.dumps(raw, ensure_ascii=False)
            except Exception:
                return str(raw)
        return str(raw)

    def _run_with_timeout(self, tool: Tool, arguments: dict) -> str:
        """在子线程中执行 handler，超时则立即脱身（2026-12-08）。

        不能用 with ThreadPoolExecutor(...) 上下文管理器：退出 with 块时会自动调
        shutdown(wait=True)，即使 future.result(timeout=...) 已超时抛错，主线程仍会
        死等卡住的工作线程。超时分支必须 wait=False 立即返回。
        """
        import concurrent.futures

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        expired = Event()
        future = executor.submit(self._invoke, tool, arguments, expired)
        timed_out = False
        try:
            return future.result(timeout=tool.timeout)
        except concurrent.futures.TimeoutError:
            expired.set()
            timed_out = True
            sink = _receipt_sink.get()
            if sink is not None:
                def notify(done):
                    if done.cancelled():
                        sink("未进入执行线程")
                    elif done.exception() is not None:
                        sink("延迟结束：" + type(done.exception()).__name__)
                    else:
                        value = done.result()
                        sink(value[:500] if isinstance(value, str) else "已返回非文本结果")
                future.add_done_callback(notify)
            raise TimeoutError(
                f"工具 '{tool.name}' 执行超时（{tool.timeout} 秒）"
            )
        except InterruptSignal:
            # ============ /p 打断必须原样穿透(2026-11-11) ============
            # future.result() 会把 handler 里抛的异常重新抛出。
            # 如果不在这里显式放行，它会被下面 dispatch 的
            # `except Exception` 兜成一条"执行异常"字符串 ——
            # 打断就变成了"工具报错"，模型继续跑，loop 停不下来。
            raise
        finally:
            executor.shutdown(wait=not timed_out, cancel_futures=timed_out)

    def dispatch(self, tool_name: str, arguments: dict) -> str:
        """根据工具名称和参数执行对应的 handler。

        === 加固逻辑 ===

        1. 查找工具（不存在时返回错误字符串，不抛异常）
        2. 调用 handler（带超时控制，如果配置了）
        3. 异常兜底（任何异常都被捕获并格式化为错误字符串）
           —— InterruptSignal 除外：必须穿透，让 chat 循环处理打断
        4. 结果规范化（保证始终返回字符串）

        这样 core.py 调用 dispatch 时不需要额外的 try/except
        （InterruptSignal 例外，core 显式捕获）。
        """

        # ---- 1. 查找工具 ----
        tool = self._tools.get(tool_name)
        if tool is None:
            self.unknown_calls += 1
            return (
                f"[ToolDispatch] 未知工具: '{tool_name}'。"
                f" 可用工具: {list(self._tools.keys())}"
            )

        # Phase 3 Step 4:调用计数(错误计数在各错误出口统一记录)
        stat = self.stats.setdefault(
            tool_name, {"calls": 0, "errors": 0, "error_samples": []})
        stat["calls"] += 1

        # ---- 2. 参数校验 ----
        # 如果 core.py 解析 JSON 失败，会把错误信息放在 _error 中
        # 此时不调用 handler，直接返回错误
        if "_error" in arguments:
            msg = f"[ToolDispatch] {tool.name} 参数错误: {arguments['_error']}"
            self._record_error(stat, msg)
            return msg

        # ---- 2b. 必填参数缺失检查(2026-10-30 新增) ----
        #
        # ============ 为什么要在调用前查,而不是靠 Python 的 TypeError ============
        # 用户实测:742 次 write_file 调用里 14 次缺 path 参数,报的是:
        #     [ToolDispatch] write_file 执行异常:
        #     TypeError: write_file_handler() missing 1 required
        #     positional argument: 'path'
        #
        # 这条消息的问题:
        #   · 它是 Python 内部错误,措辞对模型很不友好
        #   · 它**没有说明该怎么改**(没给参数名清单、没给示例)
        #   · 实测第 86/92 条同样的错误连犯两次 —— 说明模型没从错误文本学到东西
        #
        # 所以改成:调用前显式检查,给出**可直接照着改**的提示。
        if tool_name in ("read_file", "write_file") and "plan" in arguments:
            msg = "[参数错误] 请改用 plan(action='read') 或 plan(action='write', content=...)。"
            self._record_error(stat, msg)
            return msg
        if tool_name == "write_file" and "old_string" in arguments and arguments.get("mode") != "replace":
            msg = "[参数错误] old_string 必须配合 mode='replace'，未执行写入。"
            self._record_error(stat, msg)
            return msg
        missing = self._missing_required(tool_name, arguments)
        if missing:
            msg = self._format_missing_params(tool_name, missing, arguments)
            self._record_error(stat, msg)
            return msg

        # ---- 3. 执行 handler ----
        # 确认类工具：注入 _confirm 函数（输入收集 + /p 拦截在 core）
        #
        # 注意：必须**拷贝**再注入，不能改调用方传进来的 dict。
        # 原实现是 `arguments["_confirm"] = ...`，直接改写调用方的参数对象，
        # 带来两个后果：
        #   1. 调用方的 args 被污染（core 若在 dispatch 后还用它，会多出一个
        #      不可序列化的函数字段）；
        #   2. 破坏"同一调用"的判定 —— P1a 护栏在 dispatch 前算一次签名
        #      （无 _confirm），dispatch 后按被污染的 args 又算一次（有
        #      _confirm），两个签名不同，失败计数永远对不上，护栏形同失效。
        #      （2026-09-14 实测踩到：计数停在另一个签名上，永不触发拦截）
        arguments = dict(arguments)
        if tool.confirm and self._confirm_provider is not None:
            provider = self._confirm_provider

            def confirm(prompt):
                # 内置工具的确认均位于实际操作前。输入期间到达的停止优先于批准。
                check_before_action()
                reply = provider(prompt)
                check_before_action()
                return reply

            arguments["_confirm"] = confirm
        try:
            if tool.timeout is not None:
                # 带超时执行
                result = self._run_with_timeout(tool, arguments)
            else:
                result = self._invoke(tool, arguments)

        except InterruptSignal:
            # 用户 /p 打断：必须穿透，不做异常兜底
            # （否则打断会变成一条"执行异常"字符串回注给 LLM）
            raise
        except Exception as e:
            msg = UncertainResult(f"[ToolDispatch] {tool.name} 执行异常: {type(e).__name__}: {e}")
            self._record_error(stat, msg)
            return msg

        # ---- 4. 结果规范化 ----
        result_str = self._normalize_result(result)
        # 错误特征计数:只对字符串判定。
        # _multimodal 的 dict(带图片)不是错误,跳过判定直接返回。
        if isinstance(result_str, str) and is_tool_error(result_str):
            self._record_error(stat, result_str)
        return result_str

    def _missing_required(self, tool_name: str, arguments: dict) -> list[str]:
        """返回缺失的必填参数名列表。"""
        tool = self._tools.get(tool_name)
        if tool is None:
            return []
        req = (tool.schema.get("function", {})
               .get("parameters", {}).get("required", []))
        if tool_name == "write_file" and arguments.get("mode") == "replace":
            req = [*req, "old_string"]
        if tool_name == "plan" and arguments.get("action") == "write":
            req = [*req, "content"]
        # 内部注入的参数(如 _confirm)不算模型该给的;
        # write_file.content 允许显式传空串 "" (如创建空 __init__.py)
        allow_empty = {"content"} if tool_name == "write_file" else set()
        return [
            p for p in req
            if p not in arguments
            or arguments[p] is None
            or (p not in allow_empty and arguments[p] == "")
        ]

    def _format_missing_params(self, tool_name: str, missing: list[str],
                               arguments: dict) -> str:
        """把"缺参数"写成模型一看就知道怎么改的提示。

        ============ 为什么要写成这样(2026-10-30) ============
        对比两条消息:

        旧(Python 原样抛出的):
            [ToolDispatch] write_file 执行异常:
            TypeError: write_file_handler() missing 1 required
            positional argument: 'path'
          → 模型要自己推断"哦,少给了 path";实测同类错误会连犯两次。

        新:
            [参数错误] write_file 缺少必填参数: path
              已收到: content(2956 字符)
              该工具需要: path, content
              正确示例: write_file(path="D:/proj/a.py", content="...")
              本次未执行 —— 补齐缺失参数后重新调用即可。
          → 缺什么、该给什么、怎么给,一次说清。
        """
        tool = self._tools.get(tool_name)
        props = (tool.schema.get("function", {})
                 .get("parameters", {}).get("properties", {})) if tool else {}
        req = (tool.schema.get("function", {})
               .get("parameters", {}).get("required", [])) if tool else []

        req = list(dict.fromkeys([*req, *missing]))
        got = []
        for k, v in arguments.items():
            if k.startswith("_"):
                continue           # 内部注入的(_confirm 等)不报给模型
            desc = props.get(k, {}).get("description", "")
            size = (f"{len(v)} 字符" if isinstance(v, str) else repr(v)[:40])
            got.append(f"{k}({size})")
        got_txt = ", ".join(got) if got else "(无)"

        example = ", ".join(
            f'{p}="{"D:/proj/example.txt" if p == "path" else "..."}"'
            for p in req)

        if tool_name == "write_file" and arguments.get("mode") == "replace":
            example = 'path="example.txt", mode="replace", old_string="原文", content="新文"'
        if tool_name == "plan":
            example = 'action="write", content="..."' if arguments.get("action") == "write" else 'action="read"'
        return (
            f"[参数错误] {tool_name} 缺少必填参数: {', '.join(missing)}\n"
            f"  已收到: {got_txt}\n"
            f"  该工具需要: {', '.join(req)}\n"
            f"  正确示例: {tool_name}({example})\n"
            f"  本次未执行 —— 补齐缺失参数后重新调用即可。"
        )

    def _record_error(self, stat: dict, msg: str) -> None:
        """记录一次工具错误(计数 + 保留最近 3 条样本供根因分析)。"""
        stat["errors"] += 1
        samples = stat["error_samples"]
        # 保留头尾，避免长输出截断后丢失末尾的 [EXIT CODE: N] 等关键信号
        sample = msg if len(msg) <= 200 else f"{msg[:115]}\n...\n{msg[-80:]}"
        samples.append(sample)
        del samples[:-3]

    def get_tool_stats(self) -> dict:
        """返回统计副本(Step 4 检测源 + §3.5 量化评估)。"""
        return {
            k: {"calls": v["calls"], "errors": v["errors"],
                "error_samples": list(v["error_samples"])}
            for k, v in self.stats.items()
        }

    def list_tools(self) -> list[str]:
        return list(self._tools.keys())
