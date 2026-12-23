"""
============================================================
core.py — Agent 核心循环
============================================================

本模块是整个项目的核心 —— 实现了 Tool-Calling Agent 的主循环。

=== Agent 是什么？===

在 LLM 的语境下，Agent = LLM + Tools + Loop。

- LLM 提供"大脑"：理解用户意图、做出决策
- Tools 提供"手脚"：执行具体操作（运行命令、读文件等）
- Loop 提供"控制流"：LLM 决定做什么 → 执行 → 看结果 → 再决定

=== 核心循环：Tool-Calling Loop ===

这是 Agent 最基础的结构，所有复杂 Agent 系统
（AutoGPT、LangChain Agent、Claude Code、Hermes Agent）都基于此。

流程：
                          ┌──────────────┐
                          │  用户输入     │
                          └──────┬───────┘
                                 ▼
                    ┌──────────────────────┐
                    │ 构造消息列表          │
                    │ (system + 历史 + 新消息)│
                    └──────────┬───────────┘
                               ▼
                    ┌──────────────────────┐
                    │ 调用 LLM（带工具定义） │
                    └──────────┬───────────┘
                               ▼
                    ┌──────────────────────┐
                    │  LLM 返回了什么？     │
                    └──────────┬───────────┘
                               │
              ┌────────────────┼────────────────┐
              ▼                ▼                ▼
        ┌──────────┐    ┌──────────┐    ┌──────────┐
        │ 文本回答 │    │ tool_call│    │ 其它/空  │
        └────┬─────┘    └────┬─────┘    └────┬─────┘
             │               │               │
             ▼               ▼               ▼
        ┌──────────┐  ┌──────────────┐ ┌──────────┐
        │ 返回给   │  │ 执行工具     │ │ 错误处理 │
        │ 用户     │  │ 回注结果     │ └──────────┘
        └──────────┘  │ 回到循环    │
                      └──────┬───────┘
                             │
                             ▼
                    ┌──────────────────────┐
                    │  再次调用 LLM        │
                    └──────────────────────┘

=== 为什么不能只用一次 LLM 调用？===

因为 LLM 不知道工具执行的结果。
比如用户说"当前目录有什么文件"，LLM 调用 terminal("ls")。
它不知道 ls 输出了什么，必须等执行结果回来才能回答用户。
所以需要循环：先调工具 → 拿到结果 → 再调 LLM 生成最终回答。

这个过程可能有多步：
用户："安装 Flask 并启动服务器"
Agent：terminal("pip install flask") → LLM 看到成功
      → terminal("flask run") → LLM 看到输出
      → 告诉用户"服务器已在 http://127.0.0.1:5000 运行"

=== Phase 0 的限制 ===

1. 无状态保存：退出后历史丢失
2. 无 context compression：长对话会超 token 限制
3. 无并行 tool calling：一次只处理一个工具调用
4. 无安全审批：工具直接执行

这些在后续 Phase 逐步解决。
============================================================
"""

import json
import os
import re
import shutil
import sys
import datetime
import threading
import uuid
import time
from typing import Any, Optional

from llm import LLMClient, extract_cached_tokens, resolve_window_tokens, is_local_endpoint, DEFAULT_WINDOW_TOKENS
from memory import MemoryExtractor
from tools import ToolRegistry
from tools.registry import (FileReceipt, InterruptSignal, ReadReceipt, UncertainResult,
                            capture_late_result)
import task_context
import context_lookup
from prompt import build_system_prompt
from session_store import (
    PREVIEW_TOOLS, preview_allowed,
    PendingAttemptError,
    SessionStore,
    close_interrupted_tool_sequence,
    repair_tool_pairing,
    SKIPPED_TEXT,
    CANCELLED_TEXT,
    INTERRUPT_UNKNOWN_TEXT,
    INTERRUPTED_RESULT_NOTE,
    INTERRUPTED_TEXT,
)
from tool_guardrails import (
    GuardrailConfig,
    ToolCallGuardrailController,
    append_guidance,
)
from turn_context import TurnContext
from memory_subsystem import MemoryQuery, MemorySubsystem
from input_source import is_interrupt, PosixBusyReader
from colors import paint, GRAY, BLUE, SLATE, PURPLE, YELLOW, NEUTRAL, RED, GREEN
from ui import ui, KIND_THINKING, KIND_TOOL_CALL, KIND_TOOL_RESULT
from ui import _strip_control
from input_layer import read_plain
import workspace
import arg_guard
from skills_manager import build_skills_index
from lessons import (
    has_correction_signal, is_tool_error, generate_lesson,
    MAX_TOOL_ERROR_REFLECTIONS_PER_TURN,
)
from self_improve import (
    detect_tool_issue, generate_proposal, verify_change,
    rollback_file, append_improve_log, _is_allowed_file,
    _generate_new_content, PROJECT_ROOT,
)
from compressor import (
    ContextCompressor,
    CompressionConfig,
    CompressionResult,
    strip_meta,
)


# ===========================================================
# Agent 类
# ===========================================================
# 封装了 agent 的所有状态：LLM 客户端、工具集、对话历史、配置。
#
# 为什么不设计成纯函数？
# 对话历史需要累积，状态需要保持。
# 类是最自然的方式。后续可以加数据库持久化。=================


# 记忆来源的显示名(注入时用)。见 session_store._ensure_schema 里 source 列的说明。
SOURCE_LABEL = {
    "user_said": "用户明说",
    "model_inferred": "模型推断",
    "unknown": "来源不明",
}

# 注入时贴在记忆块前面的说明。抽成常量是为了测试能引用同一份文案 ——
# 否则测试里自己拼一份,生产改了文案测试照旧绿,等于没锁住。
SOURCE_HINT = (
    "  (标签里的来源:用户明说 = 用户原文匹配,按原意理解;未核实 = 不能当用户要求;"
    "模型推断 = 你自己之前主张的,不是用户要求,不能当验收标准;"
    "来源不明 = 2026-12-01 之前的老数据,未标注来源)"
)

# ============ 记忆注入的容量与召回(2026-12-07) ============
# 记忆段的字符预算 —— **上限,不是配额**。
# Per MemCredit(arXiv:2611.15600):预算是 ceiling,没有合格候选就停,
# 不要把预算填满。三道闸门筛完通常到不了这个数。
MEMORY_BLOCK_BUDGET = 400

# 先按相关性召回多少条进闸门。取 10 是为了让"近似重复"和"低相关"
# 有足够的候选可筛 —— 只召回 3 条的话,闸门会先把候选筛空。
MEMORY_RECALL_LIMIT = 10


def _env_int(name: str, default: int) -> int:
    """读环境变量整数;未设置/非法/<1 时返回默认值。"""
    raw = os.environ.get(name)
    try:
        value = int(raw) if raw is not None else default
    except ValueError:
        return default
    return value if value >= 1 else default


def _tool_text(result) -> str:
    """取工具返回值的**文本视图**(用于预览、日志、教训、观察记录)。

    ============ 为什么需要它(2026-11-10) ============
    工具返回值有两种形态(str / _multimodal dict),但一堆地方只想要
    一段可读文本:
        · core.py 的工具结果预览(result[:300])
        · core.py 生成教训时的事件描述
        · turn_context 的本轮观察记录
        · guardrails 的错误判定
    这些地方如果都各写一遍 isinstance 判断,迟早漏(实测已经漏了三处,
    每次都是运行时 TypeError)。

    统一入口:dict 取 text_summary,str 原样。
    """
    if isinstance(result, dict):
        if result.get("_multimodal"):
            return str(result.get("text_summary") or "[图片]")
        return str(result.get("text_summary") or result)
    return result if isinstance(result, str) else str(result)


def _tool_content(result, note: str = ""):
    """把工具返回值转成 tool 消息的 content。

    ============ 为什么要这一层(2026-11-10) ============
    工具现在有两种返回形态:
      · str                     —— 普通文本结果(5 个旧工具都是)
      · _multimodal dict        —— 带图片(read_image)

    图片必须让 OpenAI 兼容 API 收到**多部分 content 数组**:

        [{"type": "text", "text": "..."},
         {"type": "image_url", "image_url": {"url": "data:..."}}]

    如果直接把 dict 塞进 content,API 会拒;如果转成 JSON 字符串,
    模型只会看到一坨 base64 文本 —— 正是 Claude Code issue #1671
    那个"图片退化成文本、白烧几十万 token"的坑。

    note: 打断旁注(字符串)。dict 情况下并进第一个 text 块。
    """
    if isinstance(result, dict) and result.get("_multimodal"):
        content = list(result.get("content") or [])
        if note:
            # 旁注并进第一个 text 块,保持数组结构
            for i, blk in enumerate(content):
                if blk.get("type") == "text":
                    content[i] = {"type": "text",
                                  "text": blk["text"] + note}
                    break
            else:
                content.insert(0, {"type": "text", "text": note.lstrip()})
        return content
    return (result or "") + note


def _clean_history_controls(history: list) -> int:
    """就地剥掉历史消息里的控制序列,返回清理条数。

    ============ 为什么单独抽成函数(2026-11-17) ============
    原来这段逻辑内联在 resume_session 里,测不到 —— 写了个假测试
    (mock 掉 store 后 resume 提前返回,断言空过,回滚也照样绿)。

    抽出来之后可以直接构造脏数据验证。

    ============ 背景 ============
    2026-11-05 起,terminal 工具输出尾部带 \x1b[H\x1b[2J\x1b[3J
    (清屏 + 清 scrollback),已存进 db。旧会话一恢复就带着,
    打印时(尤其 /history)会真的清屏。这里在入口清洗,
    内存 history 从此干净,后续 persist 会把干净版本写回 db。
    """
    cleaned = 0
    for m in history:
        c = m.get("content")
        if isinstance(c, str) and "\x1b" in c:
            m["content"] = _strip_control(c)
            cleaned += 1
    return cleaned


def _apply_backspace(buffer: str) -> str:
    """退格键：只删当前未提交行的最后一个字符，不跨 \\n。"""
    last_nl = buffer.rfind(chr(10))
    if len(buffer) > last_nl + 1:
        return buffer[:-1]
    return buffer


class _InterruptListener:
    """Windows 按键监听与 POSIX 忙时整行读取，前台询问期间交还输入。"""

    on_submit = None
    _posix = None

    def __init__(self):
        self._buffer = ""
        self._paused = False
        self._paused_seen = threading.Event()   # 后台线程已进入暂停状态
        self._stop = False
        self._lock = threading.Lock()  # 保护 buffer(线程写/检查点读)
        self._msvcrt = None
        # ============ 对照实验开关(2026-11-12) ============
        # 用户报"清屏",trace 抓到一个铁证:
        #     538  kind=tool_result  cursor=34,0
        #     539  kind=thinking     cursor=1,0     ← 从底行跳回第 1 行
        # 而这两条之间代码只做了 "llm.chat() 等 1 秒 + 打印思考",
        # 期间唯一在动控制台的是本监听器(每 20ms msvcrt.kbhit())。
        #
        # 所以给一个开关把监听器整个关掉,做 A/B 对照:
        #     DUMMY_NO_INTERRUPT_LISTENER=1 python main.py --autopilot --trace
        # 若关掉后不再清屏 → 锁定是 msvcrt 干扰控制台。
        #
        # 关掉之后 /p 失效(这是实验代价,/p 靠它收字符)。
        if os.environ.get("DUMMY_NO_INTERRUPT_LISTENER", "").strip().lower() \
                in {"1", "true", "yes", "on"}:
            return
        if os.name == "posix":
            self._posix = PosixBusyReader(lambda line: self.on_submit(line), self._echo_raw)
            return
        try:
            from input_source import WindowsConsoleKeys
            self._msvcrt = WindowsConsoleKeys()
            self._thread = threading.Thread(
                target=self._poll_loop, daemon=True, name="interrupt-listener")
            self._thread.start()
        except (ImportError, OSError):
            pass

    def _poll_loop(self) -> None:
        """逐字符回显，提交后在监听线程处理控制并显示回执，不触碰模型历史。"""
        typing = False      # 当前是否正在输入打断指令
        while not self._stop:
            if self._paused:
                # ★ 通知 pause() 的调用方:我已经停下来了(不再碰控制台)
                self._paused_seen.set()
            else:
                self._paused_seen.clear()
                try:
                    while not self._paused and self._msvcrt.kbhit():
                        ch = self._msvcrt.getwch()
                        if ch in (chr(13), chr(10)):  # CR/LF:行结束标记
                            with self._lock:
                                head, sep, line = self._buffer.rpartition("\n")
                                feedback = self.on_submit(line.strip()) if self.on_submit else None
                                self._buffer = head + sep if feedback is not None else self._buffer + "\n"
                            if typing:
                                self._echo_raw("\n")
                                typing = False
                            if feedback:
                                self._echo_raw(f"[{feedback}]\n")
                            continue
                        if ch == chr(3):  # Ctrl+C
                            self._stop = True
                            return
                        if ch in (chr(8), chr(127)):  # 退格/删除
                            with self._lock:
                                self._buffer = _apply_backspace(self._buffer)
                            if typing:
                                # 擦掉屏幕上一个字符:"\b \b"
                                self._echo_raw("\b \b")
                        else:  # 普通字符
                            with self._lock:
                                self._buffer += ch
                            if not typing:
                                # 首个字符:另起一行并说明在做什么
                                self._echo_raw(
                                    "\n[正在输入打断指令或补充（/status 查阶段，停止建议输入 /p)] ")
                                typing = True
                            self._echo_raw(ch)
                except Exception:
                    pass
            time.sleep(0.02)

    @staticmethod
    def _echo_raw(text: str) -> None:
        """原样写出(用于逐字符回显,不加任何前后缀)。

        为什么直接写 stdout:此刻 prompt_toolkit 不在读输入(工具在跑),
        终端归我们控制;而且 terminal 工具执行期间不发实时输出
        (输出是在 buf 里攒着,命令结束后一次性打印),
        所以回显不会和命令输出混行。

        写失败(如 stdout 已关闭)静默忽略 —— 不能影响打断线程。
        """
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except Exception:
            pass

    def pause(self, timeout: float = 0.5) -> None:
        """暂停轮询,**并等它真的停下来**才返回。

        ============ 为什么要等(2026-10-19 修丢字 bug) ============
        原来只设 _paused=True 就返回 —— 但后台线程可能正卡在内层
        `while kbhit(): getwch()` 里,或者在 time.sleep(0.02) 中,
        要等下一轮才看到标志位。这个窗口里它仍然在和 prompt_toolkit
        抢同一个控制台 → 丢字符。

        实测现象:粘贴 "https://item.jd.com/100019213412.html#none"
        变成 "https://io1#"、"ht:c1n" 之类 —— 字符被两边分吃。

        修法:设标志后**等 _paused_seen 事件**,确保后台线程已经退出
        内层循环。超时兜底(0.5s),不阻塞太久。
        """
        if self._posix is not None:
            self._posix.pause()
            self._paused_seen.set()
            return
        if self._msvcrt is None:
            return
        self._paused = True
        self._paused_seen.wait(timeout)

    def resume(self) -> None:
        """恢复轮询。"""
        self._paused_seen.clear()
        if self._posix is not None:
            self._posix.resume()
        self._paused = False

    def take_line(self) -> str | None:
        """消费累积的完整行(检查点调用);无完整行返回 None。"""
        with self._lock:
            if chr(10) in self._buffer:
                line, self._buffer = self._buffer.split(chr(10), 1)
                return line.strip() or None
        return None

    def _find_interrupt(self, *, consume: bool) -> bool:
        """检查所有已提交行。普通正文和末尾未提交的输入保持原顺序。"""
        with self._lock:
            start = 0
            while True:
                end = self._buffer.find("\n", start)
                if end < 0:
                    return False
                if is_interrupt(self._buffer[start:end]):
                    if consume:
                        self._buffer = self._buffer[:start] + self._buffer[end + 1:]
                    return True
                start = end + 1

    def peek_interrupt(self) -> bool:
        return self._find_interrupt(consume=False)

    def consume_interrupt(self) -> bool:
        return self._find_interrupt(consume=True)


class DummyAgent:
    """
    Dummy Agent — 最小可用的 Tool-Calling Agent。

    核心方法：
    - chat(user_input): 处理用户输入，返回最终回答
    - get_history(): 获取当前对话历史
    - reset(): 清空对话历史
    """

    # 最大连续工具调用轮次
    # 防止 agent 陷入无限循环（比如一直调工具但不回答用户）
    #
    # ============ 为什么从 40 提到 100(2026-11-04 实测) ============
    # 一次真实任务(解析 44 页 PPT 模板 + 抽取 7 份 .doc + 写工具库
    # + 生成课件 + 检查溢出)正好用满 40 轮,任务只做到一半。
    #
    # 数据显示那 40 轮是"terminal 23 / read_file 9 / write_file 8",
    # 每轮只调 1 个工具,没有明显死循环 —— 纯粹是任务规模大。
    #
    # 为什么不担心烧 token:
    #   tool_guardrails 已经在防死循环(完全相同的失败 6 次 /
    #   只读工具无进展 6 次 → 追加报告让模型自己判断)。
    #   护栏是纯观察者不拦截,所以轮次上限是最后一道保险,
    #   调到 100 仍然安全。
    #
    # 仍可用 DUMMY_MAX_TOOL_TURNS 环境变量临时覆盖。
    MAX_TOOL_TURNS = 100

    def __init__(
        self,
        llm_client: LLMClient,
        tool_registry: ToolRegistry,
        system_prompt: Optional[str] = None,
        session_store: Optional["SessionStore"] = None,
        log_dir: Optional[str] = None,
    ):
        """
        初始化 Agent。

        参数：
        - llm_client: 配置好的 LLM 客户端实例
        - tool_registry: 注册好工具的注册表实例
        - system_prompt: 可选的 system prompt 覆盖
        - log_dir: 对话日志目录。默认 <项目>/logs；测试传 tmp_path，
                   避免假 LLM 的对话混进用户真实日志(2026-12-02)。

        === 为什么需要外部传入这些，而不是内部创建？===
        依赖注入（Dependency Injection）模式。
        Agent 不负责创建 LLM 客户端和工具 —— 它只负责"使用"它们。
        好处：
        1. 可测试：可以 mock LLM 客户端来测试 agent 逻辑
        2. 灵活：换模型、换工具都不需要改 agent 代码
        3. 单一职责：Agent 只关心循环逻辑
        """
        self.llm = llm_client
        self.tools = tool_registry
        self._lookup = None
        self._task_ref = (None, None)
        self._active_task_id = None
        self._file_alerts = {}
        self._write_check = None
        self._independent = None
        self._changed_during_dispatch = False
        self._activation = object()
        context_lookup.register(self.tools, self._lookup_context)
        self.log_dir = log_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "logs")
        # 可注入:测试传临时库,避免依赖生产 session.db。
        # 不传时行为不变(内部建默认库)。
        # 为什么重要(2026-11-23):测试用生产库时,每轮 chat 会触发
        # FTS 索引全量重建(4800+ 行 ≈ 22s),两条用例各慢 45s;
        # 而且测试会往生产库写数据,污染真实会话历史。
        self.session_store = session_store or SessionStore()
        self.current_session_id: Optional[str] = None
        # 会话占用锁 owner(进程级唯一:pid + 启动时间戳,防 pid 复用)
        self._session_owner = self._new_owner()
        self._bound_session = None
        self._resume_boundary = False
        self._control_save_failed = False
        self._request_binding = None
        self._settled_attempts = []
        self._configured_prompt = system_prompt
        self._custom_prompt = system_prompt
        # 当前会话 token 累计(输入/输出/缓存命中;每次 LLM 调用后累加,
        # 与 db sessions 表同步,/resume 时从 db 读回)
        self.session_usage = {"prompt": 0, "completion": 0, "cached": 0}
        # 跨 Session 记忆抽取器(Phase 2.4)
        self.memory_extractor = MemoryExtractor(self.llm, self.session_store)
        # Memory Subsystem 门面（MIG-4.5）：召回/选/抽取的「编排」搬到这里面
        self.memory_subsystem = MemorySubsystem(self.session_store,
                                                self.memory_extractor)

        # -------------------------------------------------------
        # 上下文压缩器(Phase 2.2)
        # 两级压缩:L1 折叠超长 tool 结果(零 LLM)+ L2 增量摘要早期对话
        # (enable_l2 用 compressor 默认 True;曾有一段"待 Step 5 实现"的
        # 临时覆盖 enable_l2=False,Step 5 早已完成,2026-08-14 移除恢复)
        # 窗口按模型解析:本地模型(qwen/llama 等)窗口各异,
        # 云端用全局默认 DEFAULT_WINDOW_TOKENS(128K,匹配不上时回落)
        try:
            _model_name = llm_client.get_model_name()
        except Exception:
            _model_name = None
        self.compressor = ContextCompressor(
            self.llm, CompressionConfig(
                window_tokens=resolve_window_tokens(_model_name),
            )
        )

        # -------------------------------------------------------
        # 构建 system prompt
        # 如果外部传入了，就用外部的；否则自动生成。
        # 自动生成的好处：添加新工具后，system prompt 自动更新。
        # -------------------------------------------------------
        if system_prompt:
            self.system_prompt = system_prompt
        else:
            self.system_prompt = build_system_prompt(
                self.tools.list_tools()
            )

        # -------------------------------------------------------
        # 对话历史
        # 存储结构：list[dict]
        # 每个元素是 OpenAI 格式的消息：
        # {"role": "system"|"user"|"assistant"|"tool", "content": "...", ...}
        # 初始只有 system message。
        # -------------------------------------------------------
        self.history: list[dict] = [
            {"role": "system", "content": self.system_prompt}
        ]

        # Tool 定义（缓存起来，每次调用都传给 LLM）
        self.tool_definitions = self.tools.get_tool_definitions()

        # 随时打断监听器(工具运行中/LLM 等待时用户可输入 /p 触发)
        self._interrupt_listener = _InterruptListener()
        # ============ 把 /p 检查能力交给 terminal 工具(2026-11-11) ============
        # 长命令执行期间(proc.wait 阻塞主线程)由工具每 50ms 回调这里。
        # 探针只消费停止指令，命中后由工具或派发检查通知循环收尾。
        #
        # 这是 autopilot 下唯一能打断长命令的路径:那边 confirm 直接返回
        # "y",没有 read_plain(prompt_toolkit)那段输入环节可依赖。
        from tools import terminal as _terminal_mod
        # ============ 输入源抽象(2026-11-11 第 2 步) ============
        # core 只依赖 InputSource 契约,不关心底层是 msvcrt 监听器
        # 还是 prompt_toolkit 的 queue。第 3-4 步换实现即可。
        from input_source import ListenerSource
        self._input_source = ListenerSource(self._interrupt_listener)
        _terminal_mod.set_interrupt_probe(self._input_source.poll)
        self.tools.set_dispatch_probe(self._dispatch_restricted)
        self._input_source.busy.control = self._save_control

        # 工具循环护栏(P1a):循环内实时数两类"原地打转"——
        # 完全相同调用反复失败 / 只读调用毫无进展。
        # 纯控制器(只记账返回决策),读写都在工具循环里;
        # 每轮 chat 开头 reset_for_turn()。阈值可用环境变量覆盖,见模块头。
        self.guardrails = ToolCallGuardrailController(GuardrailConfig.from_env())

        # 收尾前验证门(P1b,档 A):本轮改过代码却没有"全量测试通过"的证据时,
        # 本轮情况说明(替代原"收尾验证门"):只记录事实,不判决。
        # 旧的门靠硬规则判"任务完成了吗/什么算证据",三个实测 bug 证明
        # 那条路走不通(规则枚举不完现实)。改为把情况摆给模型自己判断。
        self.turn_context = TurnContext.from_env()

        # 工具轮次上限(可在运行时用环境变量覆盖,便于长任务调高/调试调低)
        self.max_tool_turns = _env_int("DUMMY_MAX_TOOL_TURNS", self.MAX_TOOL_TURNS)

        # ============ 全托管模式(2026-11-02 作者提出) ============
        # 用户:"如果我想要让 dummy 全托管自动运行 tool calling loop,
        #      不需要人去打 y、敲回车等等确认东西,仅保持 /p 打断的能力,
        #      需要修改哪些地方?"
        #
        # 打开方式:main.py 收到 --autopilot 参数后置位(不用环境变量 ——
        # 作者明确"开关只用命令行参数,有需要大不了写两个版本的 bat")。
        #
        # 打开后:
        #   · 工具确认(y/n、按 Enter)→ 自动批准,不阻塞
        #   · /p 打断 → **仍然有效**(监听线程一直在跑,检查点照常消费)
        #   · 危险操作黑名单 → 命中即拒绝(不等人,直接报错给模型)
        #   · 会话锁冲突 → 放弃恢复(保守:不抢别人的会话)
        self.autopilot = False
        # 计划里的「推断」只提示/询问一次 —— 否则模型每改一次计划就打断一次。
        # 每次 chat() 开头重置(新的一轮用户可以重新决定要不要看)。
        self._plan_gate_done = False
        # 预算提醒同样每轮只给一次(2026-12-03)
        self._budget_warned = False
        # autopilot 下每轮开始时的 garage 文件快照(轮末做差集报告用)
        self._garage_snapshot: dict[str, int] | None = None

        # 注入确认函数提供者:handler 的 _confirm 参数从这里来
        # (输入收集 + /p 拦截在 core,确认语义判断留在 handler)
        self.tools.set_confirm_provider(self._make_confirm())

        # 不在 __init__ 时创建新 session；
        # 只有真正进入 chat() 或 reset() 时才开始持久化。
        # 这样 /resume 可以准确加载此前的会话，而不是把当前空实例
        # 误判成最新会话。

    def chat(self, user_input: str) -> str:
        """
        处理用户的一条消息，返回 Agent 的最终回答。

        参数：
        - user_input: 用户输入的文本消息

        返回值：
        Agent 最终的回答文本。

        === 执行流程 ===
        1. 将用户输入追加到历史
        2. 进入工具调用循环：
           a. 调用 LLM（带工具定义）
           b. 如果返回 tool_calls → 执行 → 回注结果 → 继续循环
           c. 如果返回文本 → 追加到历史 → 返回文本
        3. 如果循环轮次超限，返回超限提示

        === 为什么需要 MAX_TOOL_TURNS？===
        假设用户说"给我讲个故事"，
        理论上 LLM 可以直接回答，不需要调任何工具。
        但如果 LLM 在训练数据中学到"每件事都先 ls 一下"，
        就可能在回答前先调 terminal("ls")。

        如果 LLM 陷入"ls → 看到文件 → 再 ls"的死循环，
        或者在一次推理中产生多个 tool_call，会耗尽 token 配额。

        MAX_TOOL_TURNS 是安全网 —— 限制单次 chat 调用中工具调用的轮次上限。
        默认 40(Hermes 是 90),可用环境变量 DUMMY_MAX_TOOL_TURNS 覆盖。

        用尽后不再"硬停",而是剥掉工具再放一次调用,让模型用已有信息写
        收尾总结(见 _finalize_after_budget_exhausted)——几十轮的工具成果
        不该只换回一句"已停止"。
        """
        # ===============================================================
        # 本体整体包在 try/finally 里 —— 这是路线 3"单点收口"的落点。
        # finally 覆盖**所有**退出方式(正常返回 / 异常 / Ctrl+C / SystemExit),
        # 保证无论这轮怎么结束,落到磁盘的历史都是合法的。
        # 详见 _settle_history 的说明。
        # ===============================================================
        self._ensure_session()
        snap = self.session_store.runtime_snapshot(self.current_session_id)
        if snap["owner"] != self._session_owner:
            raise RuntimeError("会话已被接管，请重新恢复会话。")
        if self._control_save_failed or snap["state"] != "ready":
            ui.raw(self.recovery_status())
            return INTERRUPTED_TEXT
        if not self.session_store.has_session_history(self.current_session_id):
            self._persist_history()
        self._request_sections = {}
        self._context_refs = {}
        self._review_prompt = None
        self._request_binding = None
        self._turn_id = uuid.uuid4().hex
        self._task_ref = self.session_store.task_ref(snap.get("task"))
        if self._independent and self._independent[0] != self._task_ref:
            self._independent = None
        self._lookup = context_lookup.Lookup(user_input)
        self._input_source.busy.begin(self._inbox_key())
        reader = self._interrupt_listener._posix
        try:
            if reader:
                try:
                    reader.start()
                except OSError as exc:
                    ui.raw(f"无法打开交互终端，本轮不支持忙时输入：{exc}")
            return self._chat_impl(user_input)
        finally:
            if reader:
                reader.close()
            self._request_binding = None
            self._lookup = None
            self._independent = None
            self._task_ref = (None, None)
            self._request_sections = None
            self._context_refs = {}
            self._review_prompt = None
            count = self._input_source.busy.finish()
            if count:
                ui.raw(f"  本会话有 {count} 条未发送补充，输入 /inbox 查看。")
            self._settle_history()
            self._cleanup_round_temp_files()
            self._report_garage_changes()
            # 忙时正文已由 finish 保留，这里只清旧式监听缓存。
            # 用户报障过:"下一轮对话我啥也不打又开始一直触发 /p 停止。"
            # 根因是打断信号没被清干净,留到下一轮。虽然有消费逻辑,
            # 但轮末统一 drain 是最后一道保险 —— 一轮结束后,
            # 残留停止不能影响下一轮。
            try:
                self._input_source.drain()
            except Exception:
                pass

    @property
    def busy_input_available(self):
        listener = self._interrupt_listener
        if listener._posix is not None:
            return listener._posix.available()
        return listener._msvcrt is not None and not listener._stop and sys.stdin.isatty()

    def can_send_pending(self):
        if not self.current_session_id or self._control_save_failed:
            return False
        snap = self.session_store.runtime_snapshot(self.current_session_id)
        return snap["state"] == "ready" and snap["owner"] == self._session_owner

    def _inbox_key(self):
        return ((self.current_session_id, self._active_task_id)
                if self._active_task_id else self.current_session_id)

    def pending_input(self, *, remove=False):
        """只访问本会话内存中的待处理正文，不跨会话投递。"""
        return self._input_source.busy.pending(self._inbox_key(), remove=remove)

    def _check_request_sources(self, refs=None):
        """复用前检查已选来源。无法复核时移除整组，避免把旧值当作唯一值。"""
        refs = self._context_refs if refs is None else refs
        if not refs:
            return True
        store = self.session_store
        try:
            if refs.get("memory") and not store.memory_refs_current(refs["memory"]):
                return self._invalidate_sources()
            if refs.get("history") and any(
                    store.dialogue_stamp(sid, seq) != stamp for sid, seq, stamp in refs["history"]):
                return self._invalidate_sources()
            if refs.get("lessons"):
                current = {l["id"]: (l["lesson"], l["status"], l.get("applies_when"))
                           for l in store.list_lessons()}
                if any(current.get(i) != v for i, v in refs["lessons"].items()):
                    return self._invalidate_sources()
        except Exception:
            return self._invalidate_sources()
        return True

    def _invalidate_sources(self):
        self._context_refs.clear()
        self._inject_section("教训范围:", None)
        self._strip_memory_block()
        self._inject_section("已知教训(规则):", None)
        self._inject_section("证据范围:", "证据范围: 先前资料已变化或无法复核，不得沿用旧结论。")

    def _build_request(self, snapshot):
        """每次请求从持久历史重新构建。收尾核对只展示一次。"""
        from copy import deepcopy
        snapshot["request_id"] = uuid.uuid4().hex
        snapshot["stop_generation"] = self._input_source.busy.stop_generation()
        self._request_binding = dict(snapshot)
        self._check_request_sources()
        # 老版本保存过的临时收尾对照不再进入后续请求。只移除成对包装。
        history = task_context.without_old_reviews(self.history)
        request = strip_meta(history)
        for msg, raw in zip(request, history):
            if (raw.get("_meta") or {}).get("resume_boundary"):
                marker = ("[运行时：以下是切换任务后的新输入，旧批准不再有效]\n"
                          if raw["_meta"]["resume_boundary"] == "switch"
                          else "[运行时：以下是恢复会话后的新输入]\n")
                if isinstance(msg["content"], str):
                    msg["content"] = marker + msg["content"]
                elif isinstance(msg["content"], list):
                    msg["content"] = [{"type": "text", "text": marker}, *msg["content"]]
        if any((m.get("_meta") or {}).get("revision")
               and (m.get("_meta") or {}).get("turn") == self._turn_id for m in self.history):
            request[0] = dict(request[0], content=request[0]["content"] +
                              "\n用户已补充或修订要求。重新核对受影响的计划、输入、授权和验证，保留仍有效的结果。")
        if self._context_needs.temporary:
            request[0] = dict(request[0], content=request[0]["content"] +
                              "\n本次明确要求优先于历史偏好，旧数据不能当作当前状态。")
        if snapshot["pending"]:
            if self._lookup:
                self._lookup.reset_scope(self._lookup.query)
            # 不把可能包含不可信内容的回执放进 system。
            request[0] = dict(request[0], content=request[0]["content"] +
                              "\n\n有未决操作，执行情况未知。仅回答问题，不得重试。请用 /recovery 核实。")
        if self._lookup and not snapshot["pending"]:
            self._lookup.materialize(request, history, self)
            if not self._lookup.remaining:
                request[0]["content"] += "\n本轮补查次数已用尽，不要再查询；缺少依据请说明。"
        from tools.registry import file_version
        snapshot["file_refs"] = {}
        stale_file_observation = False
        for msg, raw in zip(request, history):
            obs = (raw.get("_meta") or {}).get("observation") or {}
            path, version = obs.get("target"), obs.get("version") or obs.get("file_version")
            if msg.get("role") != "tool" or not path or not version:
                continue
            try:
                valid = file_version(path) == version
            except Exception:
                valid = False
            if valid:
                snapshot["file_refs"][path] = version
            else:
                stale_file_observation = True
                msg["content"] = "[文件观察已过期或无法复核；重新读取后才能依赖]"
        snapshot["lookup_refs"] = deepcopy([
            self._lookup.cache[token] for raw in history
            if self._lookup and (token := (raw.get("_meta") or {}).get("lookup"))
            and token in self._lookup.cache])
        snapshot["source_refs"] = deepcopy(self._context_refs)
        self._request_binding = dict(snapshot)
        review, self._review_prompt = self._review_prompt, None
        if stale_file_observation:
            review = None
        request = task_context.assemble(
            request, history, self._request_sections or {},
            self.activity_report() if self._context_needs.activity else "", review)
        task = snapshot.get("task")
        if task:
            # The goal is user input. Keep it out of system, history and memory extraction.
            request[0]["content"] += (
                "\n当前任务以所附目标和补充为准，旧计划和批准不自动沿用。"
                "补充可能包含追问或临时要求，按原意和适用范围理解。")
            if task["preview"]:
                request[0]["content"] += "\n本任务仅预览。只可读取文件、查看活动，禁止执行修改或外部操作。"
            data = json.dumps(dict(目标=task["goal"], 补充=task["notes"],
                                   旧验证失效需重新读取=list(self._file_alerts)), ensure_ascii=False)
            prefix = f"当前任务（第 {task['revision']} 版）：{data}\n"
            for msg, raw in reversed(list(zip(request, history))):
                if raw["role"] == "user" and not (raw.get("_meta") or {}).get("synthetic"):
                    value = msg["content"]
                    msg["content"] = ([{"type": "text", "text": prefix}, *value]
                                      if isinstance(value, list) else prefix + value)
                    break
        return request

    def _stop_waiting(self):
        """模型等待期间已停止，不能把迟到的文本当成交付。"""
        if self.history[-1]["role"] != "assistant":
            self.history.append({"role": "assistant", "content": INTERRUPTED_TEXT,
                                 "_meta": {"synthetic": "stopped"}})
        self._persist_history()
        self._save_conversation_log()
        ui.raw("  本轮已停止，未采用迟到的答复。")
        return INTERRUPTED_TEXT

    def _apply_busy_notes(self, notes):
        from copy import deepcopy
        history = deepcopy(self.history)
        derived = {name: deepcopy(getattr(self, name, None)) for name in
                   ("_context_needs", "_lookup", "_context_refs", "_review_prompt", "_request_sections")}
        busy = self._input_source.busy
        try:
            if self.history[-1]["role"] != "assistant":
                self.history.append({"role": "assistant", "content": "已收到补充，重新核对要求。",
                                     "_meta": {"synthetic": "revision"}})
            self._append_revision("\n".join(notes))
        except Exception:
            self.history = history
            for name, value in derived.items():
                setattr(self, name, value)
            busy.settle_notes(saved=False)
            ui.raw("补充未保存，已保留在原任务的 /inbox；请核实后重试。")
            raise
        else:
            busy.settle_notes(saved=True)

    def _append_revision(self, text):
        self._append_user_turn(text)
        self._context_needs = task_context.needs(text)
        self._lookup.reset_scope(text)
        self._review_prompt = None
        self._context_refs.clear()
        self._inject_section("教训范围:", None)
        self._strip_memory_block()
        self._inject_section("已知教训(规则):", None)
        self.history[-1].setdefault("_meta", {}).update(
            turn=self._turn_id, revision=True)
        self._persist_revision(text)

    def _persist_revision(self, text):
        task_id, version = self._task_ref
        if not task_id:
            self._persist_history()
            return
        self.history[-1]["_meta"].update(task_id=task_id, task_revision=version + 1)
        self._persist_history(task_note=(self._task_ref, text))
        self._task_ref = (task_id, version + 1)

    def _report_garage_changes(self) -> None:
        """autopilot 下,本轮结束时报一句 garage 新增了什么。

        ============ 为什么只在 autopilot 下报(2026-11-03 用户选 2.a) ============
        普通模式下文件是**边生成边显示**的(write_file 打印 diff、terminal
        打印命令和输出),用户当场看得见,再报一遍是噪音。
        autopilot 下同理显示,但一轮可能跑几十次工具调用、屏幕滚动飞快,
        事后需要一句话告诉他"这轮到底产出了哪些文件"。

        只报不删 —— 清理仍然手动(/workspace clean),理由见 workspace.py。

        快照在 _chat_impl 开始时拍(见 _garage_snapshot),这里只做差集。
        """
        if not self.autopilot:
            return
        before = getattr(self, "_garage_snapshot", None)
        self._garage_snapshot = None
        if before is None:
            return
        try:
            import workspace
            after = {n: s for n, s in workspace.listing()}
            added = [n for n in after if n not in before]
            if not added:
                return
            preview = ", ".join(added[:5])
            more = f" 等 {len(added)} 项" if len(added) > 5 else ""
            ui.raw(f"\n  🧰 本轮 garage 新增: {preview}{more}")
            ui.raw("     (清空: /workspace clean)")
        except Exception:
            pass    # 报告是尽力而为,不该影响对话

    def _cleanup_round_temp_files(self) -> None:
        """本轮结束 → 回收输入层登记的临时文件(pastes/*.txt)。

        ============ 为什么挂在这里(2026-10-19 作者反馈) ============
        用户:"粘贴完文本之后,发送完消息可以自动清除临时文件。
              现在临时文件完全不清。"

        时序上必须等到**本轮结束**才能删 —— 模型的 read_file 可能发生在
        任何一轮工具调用里,删早了会让它读不到文件(报不存在)。
        chat() 的 finally 覆盖所有退出方式(正常返回/异常/Ctrl+C),
        是"单点收口"的自然落点(与 _settle_history 同处)。

        失败静默:清理是**尽力而为**,不该因为删不掉文件而影响对话。
        """
        try:
            from input_layer import take_round_files, cleanup_files
            files = take_round_files()
            if files:
                cleanup_files(files)
        except Exception:
            pass

    def _chat_impl(self, user_input: str) -> str:
        """chat() 的本体(工具循环)。调用方负责收口,见 chat()。"""
        # ============ 每轮开头清零连续截断计数(2026-12-14) ============
        # "连续 N 次"只在**同一场对话里反复撞墙**时才有意义。
        # 不清零的话它是进程级的:上午撞一次上限、下午再撞一次,
        # 第二条消息就会说"这是连续第 2 次" —— 而两次之间毫无关系,
        # 模型会以为自己陷入了循环。(同 guardrails.reset_for_turn 的理由)
        arg_guard.reset_streak()

        # ============ autopilot:轮开始前拍一份 garage 快照 ============
        # 轮末 _report_garage_changes 用差集算出"本轮新增了什么"。
        # 只在 autopilot 下拍 —— 普通模式不需要这份报告,
        # 省一次目录扫描。
        if self.autopilot:
            try:
                import workspace
                self._garage_snapshot = {n: s for n, s in workspace.listing()}
            except Exception:
                self._garage_snapshot = None

        # chat 在开始接收忙时输入前已绑定会话。

        # Phase 2.4：按当前输入检索记忆并注入 system prompt
        # （注入在追加 user 消息之前，LLM 首轮就能看到记忆）
        #
        # 顺序要求（2026-09-16 定，2026-12-08 修正）：静态在前、动态在后，会变的内容排最后。
        # Prompt cache 按前缀严格匹配，system 是消息序列第 0 条，前缀里任意一个字节变化，
        # 其后全部内容都按未命中计费（实测缓存价 ¥0.1/M vs 未命中输入价 ¥3.0/M，差 30 倍；
        # 见 test_skills.py::test_system_prompt_is_stable_across_turns）。
        # 此前 _inject_memories 排在 _inject_skills 之前，每轮检索结果变化都会击穿
        # 其后整段技能索引的缓存前缀；把静态技能索引移到动态记忆和教训之前，
        # 跨天日期（今天是）仍留在最后（test_volatile_field_is_last_in_system）。
        self._inject_cwd()
        self._inject_workspace()
        self._inject_skills()
        self._context_needs = task_context.needs(user_input)
        if self._context_needs.memory and not self._active_task_id:
            self._inject_memories(user_input)
        else:
            self._strip_memory_block()
        if not self._active_task_id and self._context_needs.lessons and not self._input_source.busy.stopped():
            try:
                self._inject_lessons(user_input)
            except Exception:
                self._inject_section("已知教训(规则):", None)
                self._inject_section("教训范围:", "教训来源不可用，不能据此判断没有相关经验。")
        else:
            self._inject_section("已知教训(规则):", None)
        self._inject_datetime()      # ← 跨天唯一会变，排在最后
        # Phase 3 Step 3:用户纠正 → 即时反思生成教训(旁路 LLM)
        if not self._active_task_id and not self._input_source.busy.stopped():
            self._learn_from_correction(user_input)
        # 每轮工具错误反思计数(防连错连反思烧 token)
        self._tool_error_reflections = 0
        # P1a:护栏按轮统计,每轮清零(上一轮的重复不该牵连这一轮)
        self.guardrails.reset_for_turn()
        # P1b:验证账本同样按轮清零(本轮没改代码就不该被上轮的证据/计数影响)
        self.turn_context.reset_for_turn()
        # 计划「推断」只提示一次/轮 —— 新的一轮重新给用户看一眼的机会
        self._plan_gate_done = False
        # 预算提醒同理:新的一轮重新算
        self._budget_warned = False
        context_delivered = False   # 情况说明每轮只给一次
        # 被情况说明扣住的那句回答(2026-12-05):正常情况下它会被下一轮的
        # 完整答复取代;若下一轮预算耗尽,它就是用户唯一能拿到的东西。
        pending_final = ""
        # Phase 3 Step 4:自动检测(I1-A 报警灯)——错误率超阈值提示一次
        issue = detect_tool_issue(self.tools.get_tool_stats())
        if issue and issue not in getattr(self, "_improve_hinted", set()):
            self._improve_hinted = getattr(self, "_improve_hinted", set())
            self._improve_hinted.add(issue)
            ui.raw(f"\n  {paint(f'⚠️ 检测到 {issue} 错误率偏高', YELLOW)}: "
                  f"输入 /improve {issue} 可分析修复")

        # -------------------------------------------------------
        # Step 1: 追加用户消息
        # 角色是 "user"，这是 OpenAI 格式的要求。
        # 注意 content 可以是字符串，也可以是数组（包含图片等）。
        # Phase 0 只处理纯文本。
        # -------------------------------------------------------
        self._append_user_turn(user_input)
        self.history[-1].setdefault("_meta", {})["turn"] = self._turn_id
        if self._task_ref[0]:
            self.history[-1]["_meta"].update(task_id=self._task_ref[0], task_revision=self._task_ref[1])
        if self._resume_boundary:
            self.history[-1].setdefault("_meta", {})["resume_boundary"] = self._resume_boundary
            self._resume_boundary = False
        self._persist_history()
        busy = self._input_source.busy

        # -------------------------------------------------------
        # Step 2: 工具调用循环
        # 每次循环：
        #   调用 LLM → 检查是否有 tool_calls →
        #   有则执行并回注 → 继续；无则返回文本。
        # -------------------------------------------------------
        for turn in range(self.max_tool_turns):
            # 保险丝(一):自愈 tool 配对(补缺失/删孤儿/去重)。
            # 放在最前,使压缩器拿到的就是合法历史——压缩器若在不合法
            # 的配对上做 L1 折叠/L2 摘要,可能把残缺结构"固化"下来。
            # 正常历史零改动、零输出。
            self._repair_history()

            # Phase 2.2:压缩触发点(每次调 LLM 之前检查,
            # 压缩只发生在"即将调 LLM"的静止点,绝不在循环中途)
            self._maybe_compress()

            # 保险丝(二):压缩会整体重写 self.history,这里在真正发出
            # 请求前再校验一次。两次自愈都是幂等的,O(n) 且无改动时静默,
            # 换来的是"无论哪条路径把历史搞坏,都到不了 API"。
            self._repair_history()

            if busy.stopped():
                return self._stop_waiting()
            notes = busy.take_notes()
            if notes:
                pending_final = ""
                self._apply_busy_notes(notes)
            busy.stage("等待模型回复")
            # 2a. 调用 LLM
            # 传入当前完整历史 + 工具定义
            # LLM 返回的 message 可能包含 content 或 tool_calls
            # strip_meta:压缩摘要消息携带的 _meta 是内部元数据,
            # 发 API 前必须剥离(DeepSeek 对未知顶层字段严格,见 D6)
            snapshot = self.session_store.runtime_snapshot(self.current_session_id)
            if (snapshot["owner"] != self._session_owner or snapshot["state"] != "ready"
                    or self.session_store.task_ref(snapshot.get("task")) != self._task_ref):
                return self._stop_waiting()
            # An unknown-effect tool is a recovery boundary. Do not ask the
            # model to continue with tools=[]: some providers emit literal
            # XML/DSML tool syntax, which looks like a repeated tool call.
            if snapshot["pending"]:
                status = self.recovery_status()
                self.history.append({"role": "assistant", "content": status,
                                     "_meta": {"synthetic": "recovery_boundary"}})
                self._persist_history()
                return status
            request = self._build_request(snapshot)
            # 复核可能访问 SQLite；期间到达的停止或修订不能被旧请求越过。
            if busy.stopped() or self._request_state_changed(snapshot):
                return self._stop_waiting()
            if busy.restricted():
                pending_final = ""
                continue
            available_tools = self._lookup.tools_for_request(
                self.tool_definitions, isolated=bool(self._active_task_id))
            preview = snapshot.get("task") and snapshot["task"]["preview"]
            if preview:
                from copy import deepcopy
                available_tools = deepcopy([t for t in available_tools
                                            if t["function"]["name"] in PREVIEW_TOOLS | {"plan"}])
                for definition in available_tools:
                    fn = definition["function"]
                    if fn["name"] == "plan":
                        fn["description"] = "仅可读取当前计划。"
                        fn["parameters"]["properties"] = {"action": {"type": "string", "enum": ["read"]}}
            response_message = self.llm.chat(
                messages=request,
                tools=available_tools,
                temperature=0.3,  # 工具调用时低温度更稳定
            )
            self._accumulate_usage()  # 本次调用 token 计入会话累计
            if not self._accept_request(snapshot):
                return self._stop_waiting()

            if not response_message.tool_calls:
                if busy.stopped():
                    return self._stop_waiting()
                if turn + 1 >= self.max_tool_turns and busy.restricted():
                    return self._stop_waiting()
                if turn + 1 < self.max_tool_turns:
                    notes = busy.take_notes()
                    if notes:
                        self._apply_busy_notes(notes)
                        pending_final = ""
                        continue
            # 显示思考内容(deepseek 推理模型的 reasoning_content,
            # 非推理模型为 None 时静默跳过)
            reasoning = getattr(self.llm, "last_reasoning", None)
            if reasoning and not busy.restricted():
                ui.show(KIND_THINKING, reasoning)

            # -------------------------------------------------------
            # 2b. 检查是否有 tool_calls
            # tool_calls 是一个列表，每个元素是一个工具调用请求
            # {
            #   "id": "call_xxx",
            #   "function": {"name": "terminal", "arguments": "{\"command\": \"ls\"}"},
            #   "type": "function"
            # }
            # -------------------------------------------------------
            if response_message.tool_calls:
                # 先把这个包含 tool_calls 的 assistant 消息追加到历史
                # 这是 OpenAI API 的要求：
                # tool_calls 必须出现在 assistant message 里
                # 注意剥离 reasoning_content:发 API 时未知字段会被拒
                # 或浪费 token(思维链不需要回传)
                msg_dict = response_message.to_dict()
                msg_dict.pop("reasoning_content", None)
                self.history.append(msg_dict)
                if preview and any(not self._preview_call(tc) for tc in response_message.tool_calls):
                    return self._finish_preview(response_message.tool_calls)

                # -------------------------------------------------------
                # 2c. 遍历所有 tool_calls 并执行
                # 一个 LLM 响应可能包含多个 tool_calls（虽然 Phase 0 的模型通常一次只调一个）
                # 每个 tool_call 独立执行
                # -------------------------------------------------------
                interrupt_triggered = False
                revision = ""

                # ============ 响应被截断 → 整批不执行(2026-12-13) ============
                # 判据:llm.chat() 每次调用后刷新 self.llm.last_truncated
                # (finish_reason ∈ TRUNCATION_FINISH_REASONS)。
                #
                # 为什么整批而不是"只跳过坏的那条":
                #   finish_reason 是**响应级**信号,代码无法知道切在哪条 tool_call。
                #   而且被截断时,后面没写完的调用可能在 JSON 里**根本不存在** ——
                #   不是"某条残缺",是"少了几条"。这时"只跳过残缺那条"会让模型
                #   以为剩下的都执行了。
                #   代价只多一次重发;pytest 里 prompt.py 第 4 条本来就要求
                #   "一次只调用一个工具",实际批次绝大多数是 1 条,两种选法在
                #   常见情况下等价 —— 那就选更保守的那个。
                #
                # 配对必须完整:每条 tool_call 都要有 tool 消息回复,否则下次
                # 请求 400。所以这里不是 continue 整个循环,而是给每一条补一条
                # tool 消息(内容相同),然后统一 continue。
                #
                # getattr 防御:测试替身(ScriptedLLM)不实现这套属性,
                # 用默认值 False 意味着"没有截断信息" —— 与 provider 不返回
                # finish_reason 时的处理一致,不假装检测过。
                if getattr(self.llm, "last_truncated", False):
                    # 先记账再渲染 —— 渲染要用这次的计数。
                    # 走 arg_guard.note_truncation() 而不是自己 += 1:
                    # 那是私有变量,两处各加会迟早双计数
                    # (同一响应既跑了 guard() 又跑了拦截的情况)。
                    _streak = arg_guard.note_truncation()
                    # ============ 证据落盘(2026-12-15) ============
                    # 原来这条分支**连残骸都不存** —— 直接 continue,模型只看到
                    # 「都没有执行」四个字。而走 arg_guard.guard() 的另一条路
                    # (解析走正则兜底 + looks_truncated)是会存 garage/_partials/
                    # 并给断点尾部的。两条路不对称:被 finish_reason 拦下的那条
                    # 消息量通常更大(content 型参数,截断就发生在这里)。
                    # 实测依据:12-03 唯一一次真实截断(write_file 11733 字符)
                    # 当时走的是 guard 路径,模型看到断点后自己改成分段写成功了;
                    # 若走这条分支,模型什么都看不到。
                    # 只对写内容型参数的工具落盘(TOOLS_WITH_PARTIAL),因为那份
                    # 证据是给"续写"用的 —— terminal 的参数没有续写一说。
                    _partials: dict[str, str | None] = {}
                    for _tc in response_message.tool_calls:
                        _name = getattr(getattr(_tc, "function", None), "name", None)
                        _raw = getattr(getattr(_tc, "function", None), "arguments", None) or ""
                        _partials[_tc.id] = (
                            arg_guard.save_partial(_name, _raw, None)
                            if _name and _raw else None)
                    _trunc_msg = self._truncation_block_message(
                        response_message.tool_calls,
                        getattr(self.llm, "last_finish_reason", None),
                        streak=_streak)
                    for _tc in response_message.tool_calls:
                        self.history.append({
                            "role": "tool",
                            "tool_call_id": _tc.id,
                            "content": self._add_partial_note(_trunc_msg, _partials.get(_tc.id)),
                        })
                    self._persist_history()
                    ui.raw(f"  {paint('✂️ 响应被截断', YELLOW)}: "
                           f"本批 {len(response_message.tool_calls)} 个调用均未执行")
                    continue
                # ============ 批次上下文(2026-12-13,阶段二) ============
                # 模型一次可能声明多个 tool_call。记下"这一批共几个、当前第几个",
                # 收尾情况说明就能渲染成 [2/3] 这种 N/M 标记 ——
                # 让模型知道还有几个没跑,而不是只知道"跑了哪些"。
                _batch_total = len(response_message.tool_calls)
                batch_read = False
                for _batch_idx, tool_call in enumerate(
                        response_message.tool_calls, start=1):
                    # M2：等待模型、重试或上一项保存期间已收到停止，整批余项只补位。
                    if self._input_source.before_dispatch():
                        interrupt_triggered = True
                        break

                    # 从 LLM 返回中提取信息
                    tool_name = tool_call.function.name
                    tool_call_id = tool_call.id
                    if tool_name == context_lookup.NAME:
                        if not self._lookup.remaining:
                            self.history.append({"role": "tool", "tool_call_id": tool_call_id,
                                                 "_meta": {"lookup_result": True},
                                                 "content": "limit_reached"})
                            self._lookup.exhausted = True
                            continue
                        # 连参数错误也消耗机会，避免通过坏请求反复绕过上限。
                        self._lookup.remaining -= 1

                    # arguments 是 JSON 字符串，需要解析
                    # LLM 生成的 JSON 有时不合法（content 中未转义的引号、字面换行符）。
                    # 采用多层容错策略：
                    #   1. 标准 json.loads
                    #   2. json5（允许单引号、尾逗号等）
                    #   3. 正则提取已知键（最坏情况兜底）
                    raw_args = tool_call.function.arguments
                    # 返回 (参数, 解析策略)。策略交给下面的 arg_guard:
                    # json/json5 解析成功意味着结构完整,不该再猜是否截断。
                    tool_args, parse_strategy = self._parse_tool_arguments(raw_args)

                    if tool_name in ("plan", "write_file") and not isinstance(tool_args, dict):
                        tool_args = {"_error": "工具参数必须是 JSON 对象。"}

                    # 截断保全(arg_guard):参数串结构不完整时,把原始串与断点证据
                    # 落到 garage/_partials/,并给模型一条能自己判断的提示。
                    # 为什么放在 dispatch 之前:截断发生在解析之前,handler 根本
                    # 收不到那段没写完的内容 —— buffer 加在 handler 里是拿不到的。
                    # 命中时**不执行**该工具(避免落半成品),直接用提示作为工具结果。
                    trunc_note = None
                    if not tool_args.get("_error"):
                        trunc_note = arg_guard.guard(tool_name, raw_args, tool_args,
                                                     parse_strategy=parse_strategy)
                    if not trunc_note and tool_name == "plan" and tool_args.get("action") not in ("read", "write"):
                        trunc_note = "[参数错误] plan 需要 action='read' 或 action='write'，未执行。"
                    if not trunc_note and parse_strategy not in ("json", "json5") and (
                        tool_name == "plan" or (tool_name == "write_file" and
                        any(k in raw_args for k in ("old_string", "replace", '"plan"')))
                    ):
                        trunc_note = "[参数错误] 无法完整解析操作参数，未执行。请提供完整 JSON。"
                    if trunc_note:
                        result = trunc_note
                        self.history.append({
                            "role": "tool", "tool_call_id": tool_call_id,
                            "content": result,
                        })
                        self._persist_history()
                        continue

                    # 打印工具调用日志
                    ui.show(KIND_TOOL_CALL, tool=tool_name, args=tool_args)

                    # 签名用参数快照:dispatch 可能往参数里注入内部字段(如 _confirm),
                    # 用同一份快照保证"判定的是同一次调用"。
                    # (registry 已修为不改调用方 dict;这里再兜一层,防后续回归)
                    sig_args = dict(tool_args)
                    if self._active_task_id and batch_read and not preview_allowed(tool_name, tool_args.get("action")):
                        return self._block_batch(response_message.tool_calls,
                                                 "[未执行] 本批已有文件读取结果，请先核对后重新提出操作。")
                    if self._active_task_id and self._stale_target(tool_name, tool_args):
                        return self._block_batch(response_message.tool_calls,
                                                 "[未执行] 文件已变化或无法核实，请重新读取后再决定。"
                                                 "用 /recovery 查看。若写入与变化无关，可用 /task independent <输出路径> 后重新请求。")

                    # ---------------------------------------------------
                    # 分发执行工具（dispatch 内部已做异常兜底和结果规范化）
                    # 确认类工具:dispatch 注入 _confirm(输入收集 + /p 拦截)
                    # InterruptSignal 穿透 dispatch,在这里捕获处理打断
                    # ---------------------------------------------------
                    try:
                        # 参数准备也可能耗时。未进入注册表的调用由统一收尾标为未派发。
                        if self._input_source.before_dispatch():
                            interrupt_triggered = True
                            break
                        busy.stage(f"处理工具 {tool_name}（{_batch_idx}/{_batch_total}）")
                        result, attempt = self._dispatch_recorded(tool_name, tool_args, tool_call_id)
                        if tool_name == context_lookup.NAME:
                            # 正文仅存于本轮内存；日志、压缩、经验学习只接触占位。
                            token = result if isinstance(result, str) and result in self._lookup.cache else None
                            content = "[补查资料仅限当轮]" if token else result
                            msg = {"role": "tool", "tool_call_id": tool_call_id, "content": content,
                                   "_meta": {"lookup_result": True}}
                            if token:
                                msg["_meta"]["lookup"] = token
                            self.history.append(msg)
                            self._persist_history()

                            continue
                        observation = self._observation(attempt, tool_name, result)
                        batch_read |= tool_name == "read_file" or (tool_name == "plan" and tool_args.get("action") == "read")
                        # 工具真的跑通了 → 连续截断计数清零(arg_guard 的重复提示靠它)。
                        # 注意:dispatch 失败时也返回字符串(不抛异常),所以要看结果,
                        # 否则一次失败的写入也会把"连续截断"计数抹掉。
                        if not is_tool_error(result):
                            arg_guard.reset_streak()
                    except PendingAttemptError as exc:
                        # Close the entire batch without prompting for /p or
                        # sending another session's recovery details to the model.
                        note = "[未执行] 其他会话有可能影响同一资源的未决操作，本批未继续。"
                        self._backfill_pending_tool_calls(response_message.tool_calls, content=note)
                        self.history.append({"role": "assistant", "content": note,
                                             "_meta": {"synthetic": "pending_conflict"}})
                        self._persist_history()
                        return (f"{note} 请先等待原操作结束。若需恢复，"
                                f"请用 /resume {_strip_control(exc.session_id)}，再用 /recovery 核实。")
                    except InterruptSignal as exc:
                        if self._changed_during_dispatch and exc.phase == "before":
                            return self._block_batch(response_message.tool_calls,
                                                     "[未执行] 确认期间文件已变化，请重新读取后再决定。")
                        interrupt_triggered = True
                        revision = exc.revision
                        summary = str(raw_args)[:120]
                        if exc.phase == "before":
                            content = SKIPPED_TEXT
                            self.turn_context.note_unexecuted(
                                tool_name, summary, batch_index=_batch_idx,
                                batch_total=_batch_total, interrupted=True)
                        else:
                            content = (CANCELLED_TEXT if exc.phase == "running"
                                       else INTERRUPT_UNKNOWN_TEXT)
                            if exc.partial_output:
                                content += "\n[部分输出]\n" + exc.partial_output
                            self.turn_context.note_interrupted(
                                tool_name, summary, content, _batch_idx, _batch_total)
                            ui.show(KIND_TOOL_RESULT, content[:300], tool=tool_name, indent="  ")
                        self.history.append({
                            "role": "tool", "tool_call_id": tool_call_id,
                            "_meta": {"observation": dict(
                                run=self._session_owner, turn=self._turn_id, tool=tool_name,
                                attempt=getattr(exc, "attempt", None) or tool_call_id,
                                effect="未开始" if exc.phase == "before" else "结果未知")},
                            "content": content})
                        break

                    # ---------------------------------------------------
                    # P1a 护栏:纯观察者,只在重复到阈值时**添一句事实**。
                    #
                    #   为什么不再拦/暂停:循环每轮都会回到模型 —— 模型看到工具
                    #   结果后本来就必须重新决策。所以"要不要继续"根本不需要
                    #   代码替它按一下暂停键:把事实说出来,它下一轮自己就判断了。
                    #
                    #   代价是那次重复调用真的执行了(本地命令,代价≈0);
                    #   换来的是代码彻底不介入判断,也不存在"被拦一次才能绕开"。
                    # ---------------------------------------------------
                    guard = self.guardrails.after_call(
                        tool_name, sig_args, result)
                    if guard.action == "report":
                        result = append_guidance(
                            result, self._guardrail_report(guard, sig_args))
                        ui.raw(f"  {paint('ℹ️ 护栏报告', YELLOW)}: "
                              f"{guard.tool_name} 连续相同 {guard.count} 次")

                    # 本轮情况:如实记录"做了什么 + 结果长什么样"。
                    # 带上批次序号与总数(阶段二):收尾情况说明渲染 [i/N]。
                    self.turn_context.note_tool_result(
                        tool_name, sig_args, result,
                        batch_index=_batch_idx, batch_total=_batch_total)

                    # 打印执行结果摘要
                    # (_tool_text:图片结果是 dict,不能直接切片/len)
                    text_view = _tool_text(result)
                    result_preview = (text_view[:300] + "..."
                                      if len(text_view) > 300 else text_view)
                    ui.show(KIND_TOOL_RESULT, result_preview, tool=tool_name, indent="  ")

                    # Phase 3 Step 3:工具错误 → 即时反思生成教训
                    # (旁路 LLM,每轮限 1 次;检查点 A 之前,不打断主流程)
                    if not self._active_task_id and not busy.restricted():
                        self._learn_from_tool_error(tool_name, result)

                    # ---------------------------------------------------
                    # 检查点 A:工具执行后,检查监听线程累积的 /p 触发
                    # (工具运行中用户敲 /p,执行完立即消费)
                    #
                    # ★ 2026-10-16 修复:这里原来用占位符
                    #   "[用户打断,工具未执行]" **顶掉了已经拿到的真实结果** ——
                    #   工具明明跑完了(result 已取得、上面刚打印给用户看过),
                    #   却告诉模型"未执行",与用户看到的不一致。
                    #
                    #   现在保留真实结果,只附一句说明中断的旁注。
                    #   (不担心落库:break 之后会走检查点 B,那里统一 persist;
                    #    也不担心被重复补位:_backfill_pending_tool_calls 幂等。)
                    # ---------------------------------------------------
                    # 同检查点 B:无条件 drain,避免残留行留到下一轮重复触发
                    if self._drain_interrupt():
                        interrupt_triggered = True
                    if interrupt_triggered:
                        self.history.append({
                            "role": "tool", "tool_call_id": tool_call_id,
                            "_meta": {"observation": observation},
                            "content": _tool_content(result, INTERRUPTED_RESULT_NOTE)})
                        break

                    # -------------------------------------------------------
                    # 2d. 将工具结果以 tool role 回注给 LLM
                    # 这是关键步骤！必须设置正确的 tool_call_id！
                    # tool_call_id 必须和 assistant message 中的 tool_calls[].id 一致。
                    # 否则 LLM 无法把结果和调用关联起来。
                    # -------------------------------------------------------
                    self.history.append({
                        "role": "tool",
                        "tool_call_id": tool_call_id,
                        "_meta": {"observation": observation},
                        "content": _tool_content(result),
                    })
                    self._persist_history()

                if busy.restricted():
                    interrupt_triggered = True
                # P/Q 可能追加 user，必须等整个 assistant 批次的真实结果都已回注。
                # 计划确认中的 /p 与工具确认共用停止路径，不重写已经完成的结果。
                if not interrupt_triggered:
                    try:
                        self._gate_on_inferences()
                    except InterruptSignal:
                        interrupt_triggered = True

                if (not interrupt_triggered and not self._budget_warned
                        and turn >= self.max_tool_turns // 2 and self.history[-1]["role"] == "tool"):
                    self._budget_warned = True
                    self._append_user_turn(
                        f"[预算] 已用 {turn + 1}/{self.max_tool_turns} 轮,还剩 "
                        f"{self.max_tool_turns - turn - 1}。\n"
                        "如果已经做出了能用的东西,现在就把它们放进目标目录；"
                        "剩下的预算优先保证'已完成的都交付、都校验过',"
                        "而不是'再多做一点'。没把握做完的部分,明确告诉用户还差什么。",
                        synthetic="budget")
                # -------------------------------------------------------
                # 检查点 B:整轮 tool_calls 执行完后(continue 前)
                # -------------------------------------------------------
                # ============ 这里必须无条件 drain(2026-11-11) ============
                # 原来是 `if not interrupt_triggered: drain()` —— 已经打断过
                # 就跳过。但那样 buffer 里的残留行没人清,下一轮会被
                # 重复触发(用户实测:"到了下一轮对话我啥也不打又开始
                # 一直触发 /p 停止")。
                #
                # 现在无条件消费:已经在打断流程里了,多清一行不影响;
                # 而漏清会留下"幽灵 /p"。
                triggered_now = self._drain_interrupt()
                if triggered_now:
                    interrupt_triggered = True

                if self._lookup.exhausted and not interrupt_triggered:
                    self._persist_history()
                    return self._finalize_after_budget_exhausted()

                if interrupt_triggered:
                    # ============ 打断 = 真的停下来(2026-11-25 用户定) ============
                    # 旧实现:autopilot 下 prompt 恒为空 → 走不到 `if prompt: continue`,
                    # 于是打断只补齐了占位消息,循环**照常往下跑**,用户按了 /p 等于没按。
                    # 普通模式更隐蔽:按 Enter 取消提示词时同样不停。
                    #
                    # 现在的语义:**检测到打断就终止本轮工具循环**。
                    # 三条必做,缺一条都会让历史或资源处于脏状态:
                    #   ① 补齐"已声明但未执行"的 tool_calls 占位消息
                    #      —— API 要求 tool_calls 与 tool 回复一一对应,否则下次发请求 400
                    #   ② 落库(否则内存与磁盘不一致,resume 时读到半轮)
                    #   ③ 清掉输入源残留(否则下一轮被"幽灵 /p"反复触发)
                    # 在等待转向输入前闭合并落库，避免用户退出时丢失已有结果。
                    self._backfill_pending_tool_calls(response_message.tool_calls)
                    self._persist_history()

                    if self._task_changed():
                        if revision:
                            busy.hold(revision)
                        return self._stop_waiting()
                    if busy.stopped():
                        if revision:
                            busy.hold(revision)
                        prompt = ""
                        if not self.autopilot and self.can_send_pending():
                            prompt = read_plain(
                                "  已停止后续派发。输入新指令转向，回车结束本轮：", self).strip()
                            if prompt and not is_interrupt(prompt):
                                # 旧输入留在本地，不随新指令自动发出。
                                busy.redirect()
                                revision = prompt
                            else:
                                prompt = ""
                    elif busy.restricted():
                        if turn + 1 >= self.max_tool_turns:
                            return self._stop_waiting()
                        notes = busy.take_notes()
                        if revision:
                            notes.append(revision)
                        if notes:
                            self._apply_busy_notes(notes)
                            pending_final = ""
                            continue
                        prompt = ""
                    elif revision and not triggered_now:
                        # 这句用户原话取代旧行动，不是对原参数的授权。
                        prompt = revision
                    elif self.autopilot:
                        prompt = ""
                        ui.raw("  🧭 检测到 /p 打断(autopilot:终止本轮工具循环)")
                    else:
                        prompt = read_plain(
                            "  🧭 检测到 /p 打断,请输入提示词(Enter 取消): ",
                            self,
                        ).strip()

                    if prompt:
                        # 用户给了新指令 → 注入后重开一轮(这是"打断并转向")
                        ui.raw(f"\n  {paint('🧭 用户打断:', YELLOW)} {prompt}")
                        self._append_revision(prompt)
                        self._persist_history()
                        continue

                    # 没给新指令 → **停下来**,把控制权交还调用方
                    #
                    # ============ 收尾三件事(2026-11-25 实测缺一即脏) ============
                    # ① 闭合被打断的那一轮:历史此时通常停在 role="tool",
                    #    用户下一句话接上去就是 tool → user,违反角色交替。
                    #    Gemini/Claude 会据此幻觉续写、忽略前文(用户体感"上下文丢了")。
                    #    注意:这里**不写 assistant 发言** —— 模型没说话,伪造一条
                    #    会让下次 resume 时模型以为自己说过。所以用
                    #    close_interrupted_tool_sequence 的合成轮次文案。
                    # ② 落库
                    # ③ 返回 INTERRUPTED_TEXT 让 main 区分"正常完成"与"中止"
                    closed, _ = close_interrupted_tool_sequence(self.history)
                    if closed is not self.history:
                        self.history = closed
                        self._persist_history()
                    ui.raw(f"  {paint('⏹ 本轮已中止', SLATE)}")
                    self._save_conversation_log()
                    return INTERRUPTED_TEXT

                # 工具执行完后，回到循环顶部，再次调 LLM
                # 这次 LLM 能看到工具的执行结果，可以决定下一步
                continue

            # -------------------------------------------------------
            # 2e. LLM 返回的是文本（没有 tool_calls）
            # 这意味着 LLM 认为不需要再调工具了
            # 可以认为这是对用户的最终回答
            # -------------------------------------------------------
            final_text = response_message.content or ""

            # ---- 本轮情况说明(替代原 P1b 收尾验证门) ----
            # 旧做法:门判决"你没证据"→ 驳回,模型只能去满足规则,而且规则
            # 枚举不完现实(三个实测 bug 都是这个病)。
            # 新做法:**陈述事实**——本轮改了什么、跑了什么、结果长什么样,
            # 由模型自己判断够不够。只给一次(给过就不再打扰,否则又成循环)。
            if not context_delivered:
                parts = []
                ctx = self.turn_context.build_stop_context()
                if ctx:
                    parts.append(ctx)
                # 计划对照(Phase 4 Step 1):模型开工时若写了 garage/_plan.md,
                # 就把计划与实际并排摆回它眼前,让它交活前自查。
                # 没写计划 → 什么都不加,不提醒也不追问。
                plan_ctx = self.turn_context.build_plan_context()
                if plan_ctx:
                    parts.append(plan_ctx)
                if parts:
                    context_delivered = True
                    ui.raw(f"  {paint('ℹ️ 本轮情况说明已附上', SLATE)}")
                    # ============ 这句回答先扣住(2026-12-05) ============
                    # 原来这里把 final_text 原样当成 assistant 消息追加再追问,
                    # 等于告诉模型"你已经跟用户说过这句了" —— 于是它下一轮
                    # 只需补一句「核对结论:没有需要更改的」,用户就再也看不到
                    # 真正的结论(12-04 实测:用户连问两次"结论是什么")。
                    #
                    # 仅请求副本需要 assistant 占位:上面是 tool 消息,后面
                    # 紧跟 user 会违反角色交替,自愈逻辑会补一条
                    # 「操作被中断。」——实测会污染历史(garage/probe_hold_answer.py)。
                    # 所以保留这一条,但内容换成占位,明确告诉模型"刚才那版不算数"。
                    pending_final = final_text
                    self._review_prompt = "\n\n".join(parts)
                    continue

            # 把最终回答追加到历史（记住 LLM 说了什么）
            self.history.append({"role": "assistant", "content": final_text})
            self._persist_history()

            # ============ 纯文本回答被截断(2026-12-13) ============
            # 这条路径没有 tool_calls,后面也不会走 tool_call 循环那道拦截,
            # 所以必须单独判 —— 否则用户看到半句话,而且更糟的是紧接着的
            # _extract_memories() 会把这段**半截回答**当完整上下文去抽事实,
            # 抽出错误记忆。
            if getattr(self.llm, "last_truncated", False):
                ui.raw(f"\n  {paint('✂️ 回答被截断', YELLOW)}: "
                       "达到输出上限,以上内容不完整。"
                       "需要完整内容的话请让我分段说 / 继续说完。")
                # 跳过记忆抽取(半截内容抽出来的记忆本身就是错的)
                self._save_conversation_log()
                return final_text

            # Phase 2.4:对话结束抽取记忆(旁路调用,不影响返回)
            busy.stage("整理本轮记忆")
            if not self._active_task_id and not busy.restricted():
                self._extract_memories()

            self._save_conversation_log()
            return INTERRUPTED_TEXT if busy.stopped() else final_text

        # -------------------------------------------------------
        # 如果循环正常结束但没返回（即轮次用尽仍没得到文本回答）
        # 这通常意味着 agent 陷入了无限工具循环
        # -------------------------------------------------------
        # 被情况说明扣住的那句还没机会重新说 —— 它比"轮次用尽"的提示有用,
        # 先把它交出去(2026-12-05,同 Hermes conversation_loop 的
        # _pending_verification_response 兜底)。
        if self._input_source.busy.restricted():
            return self._stop_waiting()
        if pending_final:
            if self._request_binding and self._request_state_changed(self._request_binding):
                return self._stop_waiting()
            ui.raw(f"  {paint('ℹ️ 轮次用尽,交回扣住的那份回答', SLATE)}")
            self.history.append({"role": "assistant", "content": pending_final})
            self._persist_history()
            busy.stage("整理本轮记忆")
            if not self._active_task_id and not busy.restricted():
                self._extract_memories()
            self._save_conversation_log()
            return INTERRUPTED_TEXT if busy.stopped() else pending_final

        return self._finalize_after_budget_exhausted()

    def _settle_history(self) -> None:
        """把内存历史结算干净:补齐残缺 tool 配对并落库。

        ============ 这是"收口",不是"补丁" ============
        危险时刻 = "assistant(tool_calls) 已入历史,同批 tool 回复未写全"。
        能让进程停在这个时刻的原因很多(异常 / Ctrl+C / 强杀 / 断电),
        逐个出口去堵既堵不全也难维护——因为出口是**原因**的集合,而原因
        永远比我们能枚举的多。

        所以只在唯一出口收口:chat() 的 finally。无论这轮怎么结束
        (正常返回 / 抛异常 / KeyboardInterrupt / SystemExit),都会走到这。

        ============ 为什么必须是 finally 而不是 except ============
        except 只覆盖"抛异常",漏掉正常返回(正常返回也可能停在危险时刻:
        轮次用尽、验证门放行、模型在批次中途返回文本)。
        finally 覆盖所有退出方式——这就是"单点"的含义。

        ============ 为什么这里必须静默 ============
        finally 里再抛异常会**盖掉原始异常**,调用方看到的是个莫名其妙的
        收尾错误,而非真正的故障原因。所以收尾失败只提示、不外抛;
        启动时 resume 还有一次自愈兜底(见 resume_session)。

        幂等:_repair_history 只在确有改动时才落库,干净历史零额外 IO。
        """
        try:
            self._repair_history()
        except Exception as e:
            # 尽力而为:收尾失败不能成为新的故障点
            ui.raw(f"  {paint('⚠️ 历史收尾失败', YELLOW)}: {type(e).__name__}: {e}")

    def _finalize_after_budget_exhausted(self) -> str:
        """轮次用尽:剥掉工具再放一次调用,让模型用已有信息写收尾总结。

        ============ 为什么不直接返回一句"已停止" ============
        MAX_TOOL_TURNS 用尽意味着这一轮烧掉了几十次工具调用却没能正常收尾。
        旧实现只追加一句 "[已达最大工具调用轮次 40,停止循环]" 就返回,用户
        拿不到"干到哪了 / 卡在哪 / 磁盘上有没有半成品"——而那几十轮的成果
        是真实存在的(文件真的写出来了、命令真的跑了)。

        这里额外花**一次** LLM 调用换一份总结:不带工具定义,模型无法再动手,
        只能交代现状。

        ============ 失败也不能让收尾变成新故障点 ============
        这次调用异常或返回空 → 退回旧的提示文本;落库与日志照常执行。
        """
        fallback = ("[已达本轮补查上限，停止循环]" if self._lookup and self._lookup.exhausted
                    else f"[已达最大工具调用轮次 {self.max_tool_turns}，停止循环]")
        self.history.append({"role": "assistant", "content": fallback})
        self._append_user_turn(
            "[系统: 本轮可用的调用轮次已用尽,你不能再执行任何操作。"
            "请只依据已有信息给出收尾总结:"
            "① 已完成什么;② 卡在哪一步、原因是什么;"
            "③ 磁盘上留下了哪些文件(包括半成品);④ 建议的下一步。"
            "不要编造未经证实的结论。]",
            synthetic="budget_exhausted",
        )
        self._persist_history()

        text = ""
        try:
            snapshot = self.session_store.runtime_snapshot(self.current_session_id)
            if self.session_store.task_ref(snapshot.get("task")) != self._task_ref:
                return self._stop_waiting()
            request = self._build_request(snapshot)
            if self._request_state_changed(snapshot) or self._input_source.busy.restricted():
                return self._stop_waiting()
            response = self.llm.chat(messages=request, temperature=0.3)
            if not self._accept_request(snapshot) or self._input_source.busy.restricted():
                return self._stop_waiting()
            self._accumulate_usage()
            text = (response.content or "").strip()
        except Exception as e:
            ui.raw(f"  {paint('⚠️ 收尾总结失败', YELLOW)}: {type(e).__name__}: {e}")

        if self._input_source.busy.restricted() or self._task_changed():
            return self._stop_waiting()
        if text:
            self.history.append({"role": "assistant", "content": text})
            self._persist_history()
            ui.raw(f"\n  {paint('📋 轮次用尽,已生成收尾总结', YELLOW)}")

        self._save_conversation_log()
        return text or fallback

    def _guardrail_report(self, guard, sig_args: dict) -> str:
        """把护栏决策变成一份**事实报告**发给模型(见 _pause_report 的说明)。

        这里补的是 Agent 才知道的事实:本轮改过哪些文件。
        因为"我重复调用,但这期间我刚改过东西"与"我什么都没改还在重跑"
        是完全不同的两种情况 —— 后者才像空转,而这个区别**只有 Agent 知道**。
        """
        facts: list[str] = []
        changed = list(dict.fromkeys(self.turn_context.changed))
        if changed:
            facts.append(f"这期间你改动过 {len(changed)} 个文件: "
                         + "、".join(changed[:3])
                         + ("…" if len(changed) > 3 else ""))
        else:
            facts.append("这期间你没有改动任何文件")
        return self.guardrails.build_report(guard, extra_facts=facts)

    def _append_user_turn(self, content: str, synthetic: str | None = None) -> None:
        """追加一条 user 消息——**所有** user 消息的唯一入口。

        ============ 为什么要单点收口 ============
        历史尾巴是 role="tool" 时直接接 user,序列就成了 `... tool → user`,
        违反角色交替。OpenAI/DeepSeek 容忍,Gemini/Claude 这类严格 provider
        会据此幻觉续写并忽略前文,用户体感是"上下文丢了"。

        所以追加前先调 close_interrupted_tool_sequence 把中断的序列闭合掉。

        只在"追加 user 消息"这一刻需要这么做:工具循环**中途**尾巴是 tool
        属正常状态(API 正等着模型对工具结果作回应),那时补假发言会破坏语义。

        ============ synthetic 参数 ============
        系统自己合成的 user 消息(打断提示词 / 验证门驳回 / 轮次用尽指令)
        传一个非空标签,会被记进 `_meta.synthetic`。压缩器据此把它们
        排除在"保留最近 N 轮"的计数之外——否则每触发一次驳回就吃掉一个
        名额,真实对话会被提前摘要掉(实测:4 条合成消息让真实保留轮数
        从 6 掉到 2)。_meta 在发 API 前由 strip_meta 剥离,不影响协议。

        与 _make_confirm 同类做法:一件横切的事收在一个门里,调用方不必各自记得。
        """
        if synthetic in ("budget", "plan_gate") and self.history and self.history[-1]["role"] == "tool":
            # 批次已完成，不能向模型谎报「操作被中断」。
            self.history.append({"role": "assistant", "content": "本批工具结果已收到。",
                                 "_meta": {"synthetic": "batch_complete"}})
        else:
            self.history, closed = close_interrupted_tool_sequence(self.history)
            if closed:
                ui.raw(f"  {paint('🔧 已闭合中断序列', GRAY)}: 补一条合成 assistant 轮次")
        msg: dict[str, Any] = {"role": "user", "content": content}
        if synthetic:
            msg["_meta"] = {"synthetic": synthetic}
        self.history.append(msg)

    @staticmethod
    def _new_owner():
        return f"pid:{os.getpid()}:{int(time.time())}:{uuid.uuid4().hex}"

    def _accept_request(self, expected):
        request_id = expected.get("request_id")
        if not request_id or request_id in getattr(self, "_accepted_requests", set()):
            return False
        if self._request_state_changed(expected):
            return False
        if not hasattr(self, "_accepted_requests"):
            self._accepted_requests = set()
        self._accepted_requests.add(request_id)
        return True

    def _request_state_changed(self, expected):
        from tools.registry import file_version
        try:
            if any(file_version(path) != version for path, version in expected.get("file_refs", {}).items()):
                return True
        except Exception:
            return True
        if expected.get("lookup_refs") and (not self._lookup or not self._lookup.bindings_current(expected["lookup_refs"], self)):
            return True
        if not self._check_request_sources(expected.get("source_refs", {})):
            return True
        current = self.session_store.runtime_snapshot(self.current_session_id)
        return (self._input_source.busy.stop_generation() != expected.get("stop_generation", self._input_source.busy.stop_generation())
                or current["owner"] != expected["owner"]
                or current["owner"] != self._session_owner
                or current["control_generation"] != expected["control_generation"]
                or current["state"] != "ready"
                or any(row[0] != expected.get("owned_attempt") for row in current["pending"])
                or self.session_store.task_ref(current.get("task"))
                != self.session_store.task_ref(expected.get("task")))

    def _capture_bypass_binding(self):
        from copy import deepcopy
        snapshot = self.session_store.runtime_snapshot(self.current_session_id)
        snapshot["stop_generation"] = self._input_source.busy.stop_generation()
        snapshot["source_refs"] = deepcopy(getattr(self, "_context_refs", {}))
        return (self.current_session_id, getattr(self, "_turn_id", None), snapshot)

    def _bypass_binding_current(self, binding):
        sid, turn, snapshot = binding
        return (sid == self.current_session_id
                and turn == getattr(self, "_turn_id", None)
                and not self._input_source.busy.stopped()
                and not self._request_state_changed(snapshot))

    def _task_changed(self):
        snap = self.session_store.runtime_snapshot(self.current_session_id)
        return self.session_store.task_ref(snap.get("task")) != self._task_ref

    def _preview_call(self, call):
        fn = call.function
        if fn.name != "plan":
            return preview_allowed(fn.name)
        args, strategy = self._parse_tool_arguments(fn.arguments)
        return strategy in ("json", "json5") and args == {"action": "read"}

    def _finish_preview(self, calls):
        """A denied optional action must not discard an otherwise answerable request."""
        note = "[未执行] 当前任务仅预览，已阻止本批工具调用。"
        self._backfill_pending_tool_calls(calls, content=note)
        self._persist_history()
        answer = ""
        if self._dispatch_restricted():
            return self._stop_waiting()
        try:
            snap = self.session_store.runtime_snapshot(self.current_session_id)
            request = self._build_request(snap)
            request[0]["content"] += (
                "\n本批调用被预览模式拒绝，不能再调用工具。直接完成用户要求的文本交付，"
                "优先采用最新读取结果。缺少信息时标明待确认项，不推断日期、保存地点或已执行的操作。")
            if self._dispatch_restricted():
                return self._stop_waiting()
            if self._request_state_changed(snap):
                return self._stop_waiting()
            response = self.llm.chat(messages=request, tools=[], temperature=0.3)
            self._accumulate_usage()
            if not self._accept_request(snap):
                return self._stop_waiting()
            if not response.tool_calls and not getattr(self.llm, "last_truncated", False):
                answer = (response.content or "").strip()
        except Exception as exc:
            ui.raw(f"仅预览收尾失败：{type(exc).__name__}")
        if self._dispatch_restricted():
            return self._stop_waiting()
        text = (answer + "\n\n" + note if answer else
                note + " 未能生成完整答复，已保留本轮读取结果。")
        self.history.append({"role": "assistant", "content": text})
        self._persist_history()
        self._save_conversation_log()
        return text

    def _block_batch(self, calls, note):
        self._backfill_pending_tool_calls(calls, content=note)
        self.history.append({"role": "assistant", "content": note,
                             "_meta": {"synthetic": "task_restriction"}})
        self._persist_history()
        return note

    @staticmethod
    def _version_issue(path, version, *, automatic=False):
        from tools.registry import file_version
        try:
            if automatic and (path.startswith("\\\\") or os.path.getsize(path) > 16 * 1024 * 1024):
                return "无法自动核实"
            return "已变化" if file_version(path) != version else ""
        except (OSError, ValueError):
            return "无法核实"

    def _review_files(self):
        self._file_alerts = {}
        if not self._active_task_id:
            return ""
        lines = []
        for path, version, verification in self.session_store.task_files(
                self.current_session_id, self._active_task_id):
            issue = self._version_issue(path, version, automatic=True)
            if issue:
                self._file_alerts[path] = issue
            label = issue or "内容与上次一致"
            prior = f"，当时{verification}" if verification else ""
            lines.append(f"{_strip_control(path)} · 上次版本 {version[:10]}{prior} · {label}")
        if self._file_alerts:
            lines.append("旧验证不能沿用，请重新读取相关文件。")
        return "\n".join(lines)

    def _stale_target(self, name, arguments):
        self._write_check = None
        if name not in ("write_file", "edit_file", "terminal") and not (
                name == "plan" and arguments.get("action") == "write"):
            return False
        key = self._write_resource(name, arguments)
        exception, self._independent = self._independent, None
        exempt = (exception[2] if key and exception and exception[:2] == (self._task_ref, key)
                  else set())
        checks = []
        for path, version, _ in self.session_store.task_files(self.current_session_id, self._active_task_id):
            if path in exempt and self._write_resource("edit_file", {"path": path}) != key:
                continue
            issue = self._version_issue(path, version)
            if issue:
                self._file_alerts[path] = issue
                return True
            checks.append((path, version))
        self._write_check = checks
        return False

    def _dispatch_restricted(self):
        if self._input_source.before_dispatch():
            return True
        if self.current_session_id is None:
            return False
        snap = self.session_store.runtime_snapshot(self.current_session_id)
        for path, version in self._write_check or ():
            if self._version_issue(path, version):
                self._changed_during_dispatch = True
                self._file_alerts[path] = "请重新读取"
                return True
        return (self._control_save_failed or snap["owner"] != self._session_owner
                or self.session_store.task_ref(snap.get("task")) != self._task_ref
                or (self._request_binding is not None
                    and (snap["control_generation"] != self._request_binding["control_generation"]
                         or self._input_source.busy.stop_generation()
                         != self._request_binding["stop_generation"]))
                or snap["state"] != "ready" or self._input_source.before_dispatch())

    def _save_control(self, command):
        try:
            state = self.session_store.set_control(
                self.current_session_id, self._session_owner, command)
        except Exception:
            self._control_save_failed = True
            raise
        if command in ("pause", "cancel"):
            self._control_save_failed = False
        return state

    @staticmethod
    def _task_status(task):
        if not task:
            return "尚未设定任务。可用 /task set <目标>。"
        lines = [f"任务 {task['id'][:8]} · 第 {task['revision']} 版",
                 "目标：" + _strip_control(task["goal"])]
        if task["preview"]:
            lines.append("仅预览，禁止模型工具写入。")
        lines.extend("补充：" + _strip_control(note) for note in task["notes"])
        return "\n".join(lines)

    def _activate_task(self, task):
        from tools import terminal
        self._active_task_id = task["id"] if task else None
        self._independent = None
        self._file_alerts = {}
        self._write_check = None
        self._activation = object()
        activation = self._activation
        self.tools.set_dispatch_probe(
            lambda: activation is not self._activation or self._dispatch_restricted())
        terminal.bind_directory((self.current_session_id, self._active_task_id),
                                task.get("cwd") if task else None, restore=True)
        self.turn_context = TurnContext.from_env()
        self._ensure_session()

    def _switch_task(self, current, action, text):
        from tools import terminal
        if self._lookup is not None or self._control_save_failed:
            return "本轮尚未结束或控制未保存，未切换任务。"
        sid = self.current_session_id
        switch = dict(expected=self.session_store.task_ref(current),
                      closing={"done": "completed", "cancel": "cancelled"}.get(action),
                      new_goal=text if action == "new" else None,
                      prefix=text if action == "switch" else None,
                      preview=action == "back" and text == "preview",
                      cwd=terminal.current_directory())
        system = {"role": "system", "content": self.system_prompt, "_meta": {"runtime": True}}
        task, history = self.session_store.save_history(
            sid, [system], owner=self._session_owner, custom_prompt=self._custom_prompt, switch=switch)
        _clean_history_controls(history)
        self.history = history
        self._resume_boundary = "switch"
        self._context_refs = {}
        self._review_prompt = None
        self._request_sections = None
        self._activate_task(task)
        if action in ("done", "cancel"):
            result = "已完成" if action == "done" else "已取消"
            return (f"任务 {current['id'][:8]} {result}。未启动操作。\n" +
                    (self.recovery_status() if task else "当前无前台任务。用 /task list 查看挂起任务。"))
        return self.recovery_status() + "\n已切换，未启动操作。"

    def task_command(self, command):
        parts = command.strip().split(maxsplit=2)
        if len(parts) == 1:
            task = (self.session_store.runtime_snapshot(self.current_session_id)["task"]
                    if self.current_session_id else None)
            return self._task_status(task)
        action = parts[1].lower()
        if action == "history" and len(parts) == 2:
            rows = self.session_store.task_history(self.current_session_id)
            return "\n".join(f"{'已完成' if state == 'completed' else '已取消'} {tid[:8]} · {_strip_control(goal)}"
                             for tid, goal, state in rows) or "没有已结束的任务。"
        if ((action in ("back", "done", "cancel") and len(parts) == 2)
                or (action == "back" and parts[2] == "preview")):
            if not self.current_session_id or (action != "back" and not self._active_task_id):
                return self._task_status(None)
            current = self.session_store.runtime_snapshot(self.current_session_id)["task"]
            try:
                return self._switch_task(current, action, parts[2] if len(parts) == 3 else "")
            except ValueError as exc:
                return str(exc)
        if action == "independent":
            self._independent = None
            if len(parts) != 3 or not self._active_task_id or self._lookup is not None:
                return "请在当前任务空闲时用 /task independent <输出路径>。"
            snap = self.session_store.runtime_snapshot(self.current_session_id)
            task = snap["task"]
            if (snap["owner"] != self._session_owner or snap["state"] != "ready"
                    or snap["pending"] or not task or task["preview"]):
                return "当前任务受限，未登记例外。"
            key = self._write_resource("edit_file", {"path": parts[2]})
            self._review_files()
            if not self._file_alerts:
                return "没有需要排除的文件变化。"
            if not key or any(self._write_resource("edit_file", {"path": p}) in (key, None)
                              for p in self._file_alerts):
                return "输出目标本身可能已变化，请重新读取。"
            self._independent = (self.session_store.task_ref(task), key, set(self._file_alerts))
            return "已声明下一轮首次写入该路径与当前变化无关，仍需正常批准。"
        if action == "list" and len(parts) == 2:
            lines = [self.task_command("/task")]
            if self.current_session_id:
                path = self.session_store.return_path(self.current_session_id)
                if path:
                    lines.append("返回顺序：" + " → ".join(tid[:8] for tid in path))
                for tid, revision, goal, preview in self.session_store.suspended_tasks(self.current_session_id):
                    label = "仅预览 · " if preview else ""
                    lines.append(f"挂起 {tid[:8]} · 第 {revision} 版 · {label}{_strip_control(goal)}")
            return "\n".join(lines)
        if action == "preview":
            args = parts[2].split() if len(parts) == 3 else []
            if not args or args[0] not in ("on", "off") or len(args) > 2:
                return "用法：/task preview on|off [任务编号]"
            if not self.current_session_id:
                return self._task_status(None)
            sid = self.current_session_id
            current = self.session_store.runtime_snapshot(sid)["task"]
            try:
                tid = self.session_store.set_preview(
                    sid, self._session_owner, self.session_store.task_ref(current),
                    args[0] == "on", args[1] if len(args) == 2 else None)
            except ValueError as exc:
                return str(exc)
            label = "已开启仅预览" if args[0] == "on" else "已解除仅预览，未批准任何操作"
            return f"任务 {tid[:8]} {label}。"
        if not ((action in ("set", "revise", "new", "switch", "amend") and len(parts) == 3)
                or (action == "clear" and len(parts) == 2)):
            return "用法：/task [list | set <目标> | revise <完整目标> | clear | new <目标> | back [preview] | done | cancel | history | switch <编号> | amend <编号> <完整目标> | preview on|off [编号]]"
        if not self.current_session_id and action != "set":
            return self._task_status(None)
        if self._lookup is not None and action in ("set", "clear"):
            return "请等本轮结束后再设定或清除任务。"
        self._ensure_session()
        sid = self.current_session_id
        if not self.session_store.has_session_history(sid):
            self._persist_history()
        current = self.session_store.runtime_snapshot(sid)["task"]
        try:
            if action in ("new", "switch"):
                return self._switch_task(current, action, parts[2])
            if action == "amend":
                args = parts[2].split(maxsplit=1)
                if len(args) != 2:
                    return "用法：/task amend <挂起任务编号> <完整新目标>"
                tid = self.session_store.amend_suspended(sid, self._session_owner, *args)
                return f"已修订挂起任务 {tid[:8]}，未切换或执行。"
            task = self.session_store.update_task(
                sid, self._session_owner, action, parts[2] if len(parts) == 3 else "",
                self.session_store.task_ref(current))
        except ValueError as exc:
            return str(exc)
        if action in ("set", "clear"):
            self._activate_task(task)
        if not task:
            return ("已移除当前任务编号、目标、补充及文件版本记录；该编号不能再切回。"
                    "保留当前对话、实际文件与未决操作，其他挂起任务仍可 back 或 switch。"
                    "已恢复普通会话的记忆与历史检索。")
        return self._task_status(task) + "\n已保存，未启动操作。显式任务期间暂停全局记忆与教训读写。"

    def recovery_status(self):
        if not self.current_session_id:
            return "尚未开始会话。"
        snap = self.session_store.runtime_snapshot(self.current_session_id)
        label = {"ready": "就绪", "paused": "已暂停，/continue 解除暂停",
                 "cancelled": "已取消，/reset 开始新会话"}[snap["state"]]
        lines = [f"本会话状态：{label}。"]
        if snap.get("task"):
            lines.append(self._task_status(snap["task"]))
            review = self._review_files()
            if review:
                lines.append(review)
        if self._control_save_failed:
            lines.append("控制保存失败，已阻止执行。请重新输入 /pause 或 /cancel。")
        if snap["pending"]:
            lines.append("存在未决操作，已停用工具。请核实后再解除限制。")
        for attempt, tool, timestamp, receipt in snap["pending"]:
            lines.append(f"待核实：{_strip_control(tool)}，{timestamp}，编号 {attempt}。")
            if tool == "self_improve":
                for message in self.session_store.load_history(self.current_session_id):
                    meta = message.get("_meta") or {}
                    if meta.get("synthetic") == "improvement_recovery" and meta.get("attempt") == attempt:
                        lines.append("待核实文件：" + _strip_control(str(meta.get("file", ""))))
                        lines.append("原始备份：" + _strip_control(str(meta.get("backup", ""))))
            if receipt:
                lines.append("回执摘要：" + _strip_control(receipt))
            lines.append(f"核实实际影响后输入 /resolve {attempt}，不会自动重试。")
        return "\n".join(lines)

    def control_session(self, command):
        """只更新控制决定，不调用模型或自动续做。"""
        if not self.current_session_id:
            return self.recovery_status()
        if command.startswith("resolve "):
            if not self.session_store.acknowledge_attempt(
                    self.current_session_id, self._session_owner, command[8:].strip()):
                return "未找到本会话的待核实编号。"
        elif command in ("pause", "cancel", "continue"):
            self._save_control(command)
        return self.recovery_status()

    def _lookup_context(self, source=None, query=None, **extra):
        if self._lookup is None or extra:
            return "invalid_query"
        return self._lookup.lookup(self, source, query)

    @staticmethod
    def _write_resource(name, arguments):
        """Fingerprint the local target only. Never interpret a shell command as a path."""
        if name not in ("write_file", "edit_file", "plan"):
            return None
        import hashlib
        from tools.write_file import write_target
        from tools.plan import plan_target
        path = arguments.get("path")
        try:
            if name == "plan":
                if arguments.get("action") != "write":
                    return None
                target = plan_target()
            elif not isinstance(path, str):
                return None
            else:
                target = write_target(path) if name == "write_file" else workspace.resolve(path)
            if not target:
                return None
            resolved = os.path.normcase(os.path.realpath(target))
            try:
                if os.stat(resolved).st_nlink > 1:
                    return None
            except FileNotFoundError:
                pass
            return hashlib.sha256(os.fsencode(resolved)).hexdigest()
        except (OSError, ValueError, TypeError):
            return None

    def _dispatch_recorded(self, name, arguments, call_id):
        self._changed_during_dispatch = False
        sid, owner = self.current_session_id, self._session_owner
        attempt = self.session_store.prepare_attempt(
            sid, owner, name, call_id, resource_key=self._write_resource(name, arguments),
            plan_action=arguments.get("action") if name == "plan" else None,
            task_ref=self._task_ref,
            expected_generation=(self._request_binding["control_generation"]
                                 if self._request_binding is not None else None))
        if attempt is None:
            self._write_check = None
            ui.raw(self.recovery_status())
            raise InterruptSignal(phase="before")
        store = self.session_store

        def record_receipt(text):
            store.record_late_receipt(sid, owner, attempt, text)

        try:
            with capture_late_result(record_receipt):
                result = self.tools.dispatch(name, arguments)
        except InterruptSignal as exc:
            exc.attempt = attempt
            if exc.phase == "before":
                self._settled_attempts.append(attempt)
            elif exc.partial_output:
                self.session_store.record_late_receipt(sid, owner, attempt, exc.partial_output)
            raise
        finally:
            self._write_check = None
        # 直到真实回复与 history 一起提交前，准备记录始终保留。
        text = _tool_text(result)
        snap = self.session_store.runtime_snapshot(sid)
        if snap["owner"] != owner:
            self.session_store.record_late_receipt(sid, owner, attempt, text)
            raise RuntimeError("会话已接管，迟到回执仅记录到原尝试。")
        if isinstance(result, UncertainResult):
            ui.raw(self.recovery_status())
        else:
            self._settled_attempts.append(attempt)
        return result, attempt

    def activity_report(self):
        return task_context.describe_activity(self.history, self._session_owner)

    def _observation(self, attempt, name, result):
        row = dict(run=self._session_owner, turn=self._turn_id, attempt=attempt,
                   tool=name, effect="收到返回，外部效果未验")
        if self._task_ref[0]:
            row.update(task_id=self._task_ref[0], task_revision=self._task_ref[1])
            if isinstance(result, (FileReceipt, ReadReceipt)) and result.version:
                row["file_version"] = result.version
        if isinstance(result, FileReceipt):
            row["version"] = result.version
            row.update(target=result.target, effect="改写" if result.existed else "创建",
                       verification=result.verification or "未验证")
        elif isinstance(result, ReadReceipt):
            row.update(target=result.target, version=result.version, effect="读取")
        elif isinstance(result, UncertainResult):
            row["effect"] = "结果未知"
        elif is_tool_error(result):
            row["effect"] = "工具报告失败或未执行"
        return row

    def _ensure_session(self) -> None:
        """如果当前 Agent 还没有绑定 session，就创建一个新的会话。"""
        if self.current_session_id is None:
            sid = self.session_store.create_session()
            self.current_session_id = sid
        if self._bound_session != self.current_session_id:
            ok, msg = self.session_store.acquire_session_lock(
                self.current_session_id, self._session_owner)
            if not ok:
                raise RuntimeError(msg)
            self._bound_session = self.current_session_id
        # 计划文件按会话隔离:模型统一写 _plan.md,workspace.resolve 会把它
        # 重定向到 _plan_<sid8>.md。新建 / resume 换了会话都要跟随。
        self.turn_context.session_id = self._active_task_id or self.current_session_id
        workspace.set_plan_session(self.current_session_id, self._active_task_id)
        from tools import terminal
        terminal.bind_directory((self.current_session_id, self._active_task_id))

    def _persist_history(self, *, task_note=None, expected_binding=None, archived_results=()) -> None:
        """把当前内存历史同步持久化到 SQLite。"""
        self._ensure_session()
        file_observation = None
        if self._active_task_id and self._settled_attempts:
            # A stop may append placeholders after the successful file receipt.
            for msg in reversed(self.history):
                if msg.get("role") == "assistant" and msg.get("tool_calls"):
                    break
                obs = (msg.get("_meta") or {}).get("observation") or {}
                if obs.get("file_version") and obs["attempt"] in self._settled_attempts:
                    file_observation = obs
                    break
        if self.history and self.history[0].get("role") == "system":
            self.history[0].setdefault("_meta", {})["runtime"] = True
        from tools import terminal
        task_cwd = (self._active_task_id, terminal.current_directory()) if self._active_task_id else None
        self.session_store.save_history(self.current_session_id, self.history,
                                        owner=self._session_owner,
                                        settled=self._settled_attempts,
                                        custom_prompt=self._custom_prompt, task_note=task_note,
                                        task_cwd=task_cwd, file_observation=file_observation, expected_binding=expected_binding,
                                        archived_results=archived_results)
        if file_observation:
            self._file_alerts.pop(os.path.normcase(os.path.abspath(file_observation["target"])), None)
        self._settled_attempts.clear()

    def _repair_history(self) -> None:
        """内存历史的 tool 配对自愈(每次发请求前的保险丝)。

        ============ 为什么放在"发请求前" ============
        tool 配对的破坏点散落在多处(Ctrl+C、/p 打断后提示词为空、
        handler 抛非 InterruptSignal 异常、进程被强杀……),逐个出口去堵
        既堵不全也难维护。而它们最终都会汇到同一个动作:**调 LLM**。

        所以把自愈放在唯一咽喉点——循环里 `self.llm.chat(...)` 之前:
        无论破坏来自哪条路径、乃至来自磁盘上的历史遗留坏数据,
        在真正发出去之前都会被修正,属于"打开开关就永久免疫"。

        行为:确有改动 → 替换 self.history + 立即落库;
              无改动 → 完全静默,零开销(仅一次 O(n) 遍历)。
        具体的配对规则见 session_store.repair_tool_pairing。
        """
        repaired, stats = repair_tool_pairing(self.history)
        if not stats["total"]:
            return
        self.history = repaired
        ui.raw(f"  {paint('🔧 已自愈历史 tool 配对', YELLOW)}: "
              f"补 {stats['backfilled']} / 删孤儿 {stats['dropped_orphans']} / "
              f"删重复 {stats['dropped_duplicates']}")
        self._persist_history()

    def _truncation_block_message(self, tool_calls, finish_reason: str | None,
                                  streak: int = 0) -> str:
        """整批不执行时,给**每一条** tool_call 的回复内容(2026-12-13)。

        为什么不复用 arg_guard.truncation_message:
        那条讲的是"参数串结构不完整,证据落在哪,怎么续写" —— 面向
        write_file 的内容续写。这里是"响应撞到输出上限,整批都没执行",
        性质不同:参数**可能**是完整的,只是无法确认它是不是模型打算发出的
        最终版本。措辞必须如实说出这种不确定性,不能让代码替模型断言
        "你这条一定是坏的"。

        streak:本次是连续第几次截断。**必须由调用方传入** ——
        默认 0 表示"不是连续",不再回退去读私有全局。

        ============ 为什么删掉了 getattr 兜底(2026-12-14) ============
        上一版在 streak is None 时 `getattr(arg_guard, "_truncation_streak", 0)`
        —— 读私有全局。留着不影响正确性(生产路径一定传值),但它让
        "递增只走 note_truncation()"这条不变量**多了一个例外口子**:
        谁都可以绕过共用入口、直接从全局读到一个陈旧计数。

        删掉之后,唯一读全局的地方就是 note_truncation() 自己。
        默认 0 的语义是"没有连续信息" —— 这与 provider 不返回
        finish_reason 时 getattr(..., False) 的处理一致:不假装检测过。
        """
        n = len(tool_calls)
        names = "、".join(
            getattr(getattr(tc, "function", None), "name", "?") for tc in tool_calls)
        lines = [
            f"[输出被截断] 这次响应达到输出上限(finish_reason={finish_reason}),"
            f"本批 {n} 个调用({names})**都没有执行**。",
            "",
            "  需要说清的不确定性:这个信号只证明「这条响应被切了」,"
            "证明不了「切在哪条参数里」。",
            "  参数结构**可能**是完整的,但无法确认这就是你打算发出的最终版本 ——"
            "所以按最保守的方式处理了。",
            "  如果你确认某个调用本来就是完整的,原样重发即可,这次会被正常执行。",
            "",
            "  降低再次发生的办法:",
            "  · 改已有文件 → 用 write_file(mode='replace', old_string=原文, content=新文) 只传要改的那一小段;",
            "  · 要写长文件 → 拆成多次 write_file(mode=\"overwrite\") + 后续 append,",
            "    而不是让 content 一次性长到撞上限;",
            "  · 要跑命令 → 精简表达(过长的命令参数最容易在这里被切断)。",
            "  · 别用 terminal 的 heredoc(cat << 'EOF' > ...) 写大文件 —— 一样会撞上限。",
        ]
        # 连续截断的升级建议:streak 由调用方传入(见 docstring,不再读全局)
        if streak >= arg_guard.REPEAT_HINT_THRESHOLD:
            lines.extend([
                "",
                f"  这是本进程内连续第 {streak} 次因截断被拦。"
                "别原样重试 —— 换一种表达方式再写:",
                "  改已有文件用 write_file 的 replace 模式;要写长文件拆成多次调用;"
                "减少同一行里的引号层数。",
            ])
        return "\n".join(lines)

    def _add_partial_note(self, msg: str, partial_path: str | None) -> str:
        """把「证据落在哪」这行追加到截断提示后面(2026-12-15)。

        partial_path 为 None(非白名单工具 / 落盘失败)时不加这行 ——
        terminal 这类工具的参数没得续写,落盘没价值(见 TOOLS_WITH_PARTIAL 说明)。

        措辞只陈述事实(路径 + 文件里有断点尾部),不替模型决定怎么办。
        """
        if not partial_path:
            return msg
        try:
            rel = os.path.relpath(partial_path, os.getcwd()).replace("\\", "/")
        except ValueError:          # 跨盘符时 relpath 抛 ValueError
            rel = partial_path
        return "\n".join([
            msg,
            "",
            f"  已把这次响应的原始参数存到: {rel}",
            "  （里面有断点尾部,可以 read_file 看清断在哪 —— 是否续写由你判断）",
        ])

    def _backfill_pending_tool_calls(self, tool_calls, *, content=SKIPPED_TEXT) -> int:
        """给"已声明但未执行"的 tool_calls 补占位 tool 消息。

        与 _repair_history 的分工:
        - _repair_history:兜底保险丝,任何来源的历史破损都修,
          占位文案 MISSING_TOOL_REPLY(强调的是"缺",且不知道当时发生了什么);
        - 本方法:打断场景下的**语义化**补位,用 SKIPPED_TEXT
          (让 LLM 知道是用户叫停、且这次调用【没有产生副作用】)。

        返回补入的条数。已回复过的 id 不会重复补(幂等)。

        ★ 幂等性很重要(2026-10-16):检查点 A 在保留真实结果后 break,
          那条 id 已经被回复过 → 这里会跳过它,不会覆盖成占位符。
        """
        # 调用 ID 可能在另一轮被复用，只检查当前批次。
        replied = set()
        for message in reversed(self.history):
            if message.get("role") == "assistant" and message.get("tool_calls"):
                break
            if message.get("role") == "tool":
                replied.add(message.get("tool_call_id"))
        added = 0
        total = len(tool_calls)
        for idx, tc in enumerate(tool_calls, start=1):
            if tc.id not in replied:
                self.history.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": content,
                })
                # ============ 阶段二:未执行的调用也要进情况说明 ============
                # 否则收尾时 runs 里只有"跑完了的"那几条,模型看到 [1/3]
                # 就断了,不知道 2/3、3/3 去哪了。这里补一条"未开始"记录。
                try:
                    name = tc.function.name
                    args = getattr(tc.function, "arguments", "") or ""
                except AttributeError:
                    name, args = "?", ""
                self.turn_context.note_unexecuted(
                    name, str(args)[:120],
                    batch_index=idx, batch_total=total)
                added += 1
        return added

    def _maybe_compress(self) -> None:
        """压缩触发点:工具循环每次调 LLM 之前调用(容错设计 6.x)。

        流程:should_compress(最近一次 usage.prompt_tokens)→ compress →
        成功则替换 history + 落库 + 折叠原文归档(决策 C)→ 事件日志(成败都记)。

        容错原则:压缩失败不能比不压缩更糟——
        - compress() 返回 success=False → 跳过,继续对话
        - compress() 抛异常(如 Step 5 守卫)→ 按失败处理,跳过
        - 落库/归档失败 → 同事务回滚,恢复原内存历史
        """
        last_tokens = (
            self.llm.last_usage.prompt_tokens if self.llm.last_usage else None
        )
        if not self.compressor.should_compress(last_tokens):
            return

        binding = self._capture_bypass_binding()
        if not self._bypass_binding_current(binding):
            return
        try:
            from copy import deepcopy
            result = self.compressor.compress(deepcopy(self.history))
        except Exception as e:
            # 防御:压缩器异常(开发期如 L2 未实现守卫)按失败处理,不拖垮主流程
            self.compressor.register_failure()
            self._log_compression_event(
                None, last_tokens, error_type="compress_exception", error_msg=str(e)
            )
            ui.raw(f"{paint('⚠️ 压缩异常', YELLOW)}({type(e).__name__}): 已跳过,对话继续")
            return

        if not self._bypass_binding_current(binding):
            return
        persist_error = None
        if result.success:
            original_history = self.history
            self.history = result.history
            try:
                items = result.folded_originals or []
                if self._active_task_id:
                    items = [dict(item, tool_call_id=f"{self._active_task_id}:{item['tool_call_id']}")
                             for item in items]
                self._persist_history(expected_binding=binding[2], archived_results=items)
                self.compressor.register_success()
            except Exception as e:
                self.history = original_history
                self.compressor.register_failure()
                persist_error = str(e)
                ui.raw(f"{paint('⚠️ 压缩后落库失败', YELLOW)}: {e}(已保留最后成功提交的历史)")
        else:
            self.compressor.register_failure()
            ui.raw(f"{paint('⚠️ 压缩失败', YELLOW)}({result.error_type}): 已跳过,对话继续")

        # 事件日志:成败都记;落库/归档失败也写入 error_type=persist_failed,
        # 使"落库失败率"可统计(plan 6.5,print 不可追溯,error_type 可统计)
        self._log_compression_event(
            result,
            last_tokens,
            error_type="persist_failed" if persist_error else None,
            error_msg=persist_error,
        )

    def _log_compression_event(
        self,
        result: Optional[CompressionResult],
        trigger_tokens: Optional[int],
        error_type: Optional[str] = None,
        error_msg: Optional[str] = None,
    ) -> None:
        """压缩事件写 logs/compression.jsonl(成败都记,容错设计 6.5)。

        用途:复盘压缩行为、统计失败率、调阈值。写日志失败不影响主流程。
        """
        try:
            log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
            os.makedirs(log_dir, exist_ok=True)
            event = {
                "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "session": self.current_session_id,
                "trigger_tokens": trigger_tokens,
                "strategy": result.strategy_used if result else "none",
                "folded": result.folded_count if result else 0,
                "covers": result.summary_covers if result else 0,
                "chars_before": result.chars_before if result else 0,
                "chars_after": result.chars_after if result else 0,
                "success": bool(result and result.success),
                "error_type": error_type or (result.error_type if result else None),
                "error_msg": error_msg or (result.error_msg if result else None),
                "duration_ms": result.duration_ms if result else 0,
            }
            with open(
                os.path.join(log_dir, "compression.jsonl"), "a", encoding="utf-8"
            ) as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        except Exception as e:
            ui.raw(f"{paint('⚠️ 压缩事件日志写入失败', YELLOW)}: {e}")

    # ---------------------------------------------------------------
    # Phase 2.4: 跨 Session 记忆(注入 + 抽取)
    # ---------------------------------------------------------------
    def _inject_section(self, marker: str, block: str | None) -> None:
        """按区块边界幂等替换或移除 system 中的指定分段（2026-12-08）。

        ============ 为什么要按区块替换 ============
        旧实现里 _strip_memory_block、_inject_skills、_inject_lessons 各自用
        content[:idx] 截断到文末再拼接。这隐含“各段写入顺序永远与截断顺序一致”
        的脆弱前提：一旦 Turn 1 无记忆（skills 先落地），Turn 2 新命中记忆被
        追加到 skills 之后，紧接着 _inject_skills 的 content[:idx] 会把刚注入
        的记忆一并抹掉。按区块起止替换后，各段互不牵连，顺序调整不再丢段。

        ============ 为什么用 \\n\\n 作分段结束符 ============
        system 里所有注入段都约定段内只用单换行 \\n、段间用空行 \\n\\n 分隔，
        且各 marker 只出现在段首。从 idx 找第一个 \\n\\n 即可定位段尾，因此
        注入内容本身不得含 \\n\\n（调用方需先压成单换行）。

        ============ 移除分段时为什么要判断 idx >= 2 ============
        普通分段前面隔着 \\n\\n（idx >= 2），需连同前置 \\n\\n 一并删掉，避免两段
        之间留下多余空行导致缓存前缀多出字节；若目标在文首（idx < 2），则只剥掉
        后继开头残留的换行。
        """
        if not self.history:
            return
        sections = getattr(self, "_request_sections", None)
        if sections is not None:
            if block:
                sections[marker] = block
            else:
                sections.pop(marker, None)
            return
        content = self.history[0].get("content") or ""
        idx = content.find(marker)
        if idx >= 0:
            end = content.find("\n\n", idx)
            if end < 0:
                end = len(content)
            if block:
                content = content[:idx] + block + content[end:]
            else:
                if idx >= 2 and content[idx - 2:idx] == "\n\n":
                    content = content[:idx - 2] + content[end:]
                else:
                    content = content[:idx] + content[end:].lstrip("\n")
        elif block:
            content = (content.rstrip() + f"\n\n{block}") if content.strip() else block
        else:
            return
        self.history[0] = {"role": "system", "content": content}

    def _strip_memory_block(self) -> None:
        """剥掉 system prompt 里上一轮的记忆段与历史段（2026-12-07，2026-12-08 改按区块移除）。

        ============ 为什么要单独抽出来 ============
        注入是幂等替换，不是追加：每轮先把旧的剥掉，再贴新的。原来清理写在
        _inject_memories 后半段，前半段有多处 return（无记忆库 / 检索零命中 /
        装填为空），任何一处都会跳过清理，上一轮记忆就会留在 system 里继续被当成
        “已知事实”。抽出来按区块移除后，无论走哪条返回路径都不会留残余，也不再
        误伤排在其后的教训和日期分段。

        两个 marker 一起剥：历史兜底段跟着记忆段共生，单独留一个没有意义。
        """
        if not self.history:
            return
        self._inject_section("证据范围:", None)
        self._inject_section("已知事实(记忆):", None)
        self._inject_section("相关历史记录:", None)

    def recall_memories(self, user_input: str) -> dict[str, Any]:
        """**召回**（薄适配：把请求打包成 MemoryQuery → 调 Memory Subsystem 门面）。

        SDD: A1.5-IF2-5 ——「Memory 负责提供记忆，Context Assembler 负责决定如何使用记忆」
        编排逻辑在 memory_subsystem.MemorySubsystem.retrieve()；这里只是 core 的适配。
        返回 {"sel", "hist_lines", "mems_count", "hist_omitted"}（与门面一致）。
        """
        # 「本轮已要发给模型的历史」：同 session 且 seq <= len(history) —— 告诉 Memory
        # 不要再返回（而不是让 Memory 去读 self.history）。
        q = MemoryQuery(
            query=user_input,
            exclude_session_id=getattr(self, "current_session_id", None),
            exclude_max_seq=len(self.history),
            budget=MEMORY_BLOCK_BUDGET,
            recall_limit=MEMORY_RECALL_LIMIT,
            include_history=task_context.needs(user_input).history,
        )
        # SDD: A1.5-IF2-5, A1.5-IF2-6
        guard = self._query_adoption_guard()
        result = self._memory_subsystem().retrieve(
            q, store=self.session_store, memory_extractor=getattr(self, "memory_extractor", None),
            adoption_guard=guard)
        if guard is not None and not guard():
            return self._memory_subsystem().invalidated_retrieval()
        return result

    def _query_adoption_guard(self):
        # Standalone recall has no runtime turn; active chat must retain its binding.
        if not getattr(self, "_turn_id", None):
            return None
        binding = self._capture_bypass_binding()
        return lambda: self._bypass_binding_current(binding)

    def _memory_subsystem(self):
        """取 Memory Subsystem 门面（惰性：`__new__` 构造的最小 agent 没有它）。

        （`__init__` 里已建；这里兜底：测试用 DummyAgent.__new__ 构造只填
        session_store/history 的最小 agent，没有 memory_subsystem 属性。）
        """
        ms = getattr(self, "memory_subsystem", None)
        if ms is None:
            ms = MemorySubsystem()
            self.memory_subsystem = ms
        return ms

    def _inject_memories(self, user_input: str) -> None:
        """把「召回」的结果**注入** system prompt（2026-12-07 重构）。

        ============ 现在 ============
        ① 召回 = `recall_memories`（按问句 FTS 召回 → 闸门 → 装填）
        ② 注入 = 本方法（把 picked 拼成段、_inject_section）
        ③ 记账 + 可见性输出

        confidence 用结构规则算(见 confidence.py),不再信模型自评。

        user_input: 用于 FTS 召回。
        """
        # 先剥掉上一轮的记忆段。原来清理写在函数后半段,而前半段有多处
        # return(无记忆库 / 检索零命中 / 装填为空),任何一处都会跳过清理,
        # 于是上一轮的记忆留在 system prompt 里继续被当成"已知事实"。
        self._strip_memory_block()

        res = self.recall_memories(user_input)
        sel = res["sel"]
        hist_lines = res["hist_lines"]
        mems_count = res["mems_count"]
        hidden, gaps = task_context.evidence_policy(res.get("coverage", {}))
        if gaps:
            if getattr(self, "_lookup", None):
                if "memory" in hidden:
                    self._lookup.bind_memory(self, user_input, res)
                gaps.append("必要时用 lookup_context 补查，仍有缺口请说明或澄清，不能猜测。")
            self._inject_section("证据范围:", "证据范围: " + " ".join(gaps))
        if "history" in hidden:
            hist_lines = []
        if "memory" in hidden:
            return

        block_lines: list[str] = []
        ids = []
        if sel.picked:                       # 没有命中就整段不出,不留空标题
            # 旧实现靠 "\n" + "\n".join(block_lines) 拼出段前空行，所以首项放 ""；
            # 现在由 _inject_section 统一管理段间 \n\n 分隔，首项必须直接是 marker。
            block_lines = ["已知事实(记忆):", SOURCE_HINT]
            for c in sel.picked:
                label = SOURCE_LABEL.get(c.source, "来源不明")
                if c.source == "user_said" and c.state != "confirmed":
                    label = "未核实"
                tag = f"{c.category}·{label}"
                # _inject_section 以 \n\n 判定分段结束，正文中连续空行会让段界提前截断（格式约束）。
                block_lines.append(c.line(tag).replace("\n\n", "\n"))
                ids.append(c.id)

        if not block_lines and not hist_lines:
            return          # 两条通道都空 → 本轮不注入

        if block_lines:
            self._inject_section("已知事实(记忆):", "\n".join(block_lines))
        if hist_lines:
            # 与记忆段同理：历史片段源自消息正文，可能自带空行，必须压成单换行防截断。
            safe_hist = [line.replace("\n\n", "\n") for line in hist_lines]
            self._inject_section(
                "相关历史记录:", "相关历史记录:\n" + "\n".join(safe_hist)
            )
        if getattr(self, "_request_sections", None) is not None:
            self._context_refs["history"] = res.get("history_refs", []) if hist_lines else []
            self._context_refs["memory"] = res.get("memory_refs", {})
        self.session_store.increment_memory_hits(ids)
        # 可见性:注入条数 + 字符数 + 丢弃原因(便于观察闸门是否过严)
        drops = sel.reason_summary()
        drop_note = ("  (丢弃: " + ", ".join(f"{k}{v}" for k, v in drops.items()) + ")"
                     if drops else "")
        ui.raw(f"\n  {paint('🧠 注入记忆', PURPLE)} ({len(ids)}/{mems_count} 条,"
              f" ~{sel.total_chars} chars{drop_note}"
              f"{f' + 历史 {len(hist_lines)} 条' if hist_lines else ''}):")
        for line in block_lines[2:]:
            ui.raw(f"    {line}")

    def _inject_datetime(self) -> None:
        """注入当前**日期**到 system prompt(精度:天,不是分钟)。

        ============ 为什么降精度（2026-09-16 改） ============
        system 消息是**缓存前缀**:LLM 的 prompt cache 按前缀匹配,
        **前缀里任何一个字节变了,它之后的全部内容都按未命中计费**
        (缓存价 ¥0.1/M vs 输入价 ¥3.0/M,差 30 倍)。

        旧实现每轮都就地改写 history[0] 里的"当前时间"(精度到分钟),
        变更点在第 776 字符处 —— 于是后面 641 字符(当前工作目录、技能
        列表)每轮都白算一遍。实测:单次对话里被废部分成本是命中部分的 25 倍。

        改法:**精度降到天**。同一天内 system 完全不变 → 前缀永远命中。
        模型需要"几点几分"时,它有 terminal 工具可以 `date`(本来就该这样,
        分钟级时间戳对它的决策几乎没有价值)。

        注意:这里是**幂等替换**(不是每轮追加),所以同一会话内 system
        保持稳定;跨天时才会变一次。
        """
        now = datetime.datetime.now().strftime("%Y-%m-%d")
        marker = "今天是:"
        self._inject_section(marker, None)
        self._inject_section(marker, f"{marker} {now}")

    def _inject_cwd(self) -> None:
        """注入当前工作目录到 system prompt(每轮刷新,LLM 不再猜路径基准)。

        真机发现:LLM 对 read_file/write_file/terminal 的相对路径基准
        是黑盒(cd 了 terminal 就以为文件系统基准变了,导致技能路径
        失效)。注入 cwd 绝对路径,相对路径语义明确;运行时计算,
        部署自适应(设计见 phase3-research.md §7)。
        """
        cwd = os.getcwd()
        marker = "当前工作目录:"
        block = (
            f"{marker} {cwd}\n"
            "路径规则:read_file / write_file / terminal 的相对路径"
            "**都以 garage 为基准**;绝对路径原样使用。"
        )
        self._inject_section(marker, block)

    def _inject_workspace(self) -> None:
        """注入 garage 工作区的用法约定 + 清理引导(2026-11-03 用户定)。

        ============ 为什么放 system 的可变段,不放工具描述 ============
        用户的问题:"这个提示词在 autopilot 模式下加在哪?"

        关键约束:autopilot 下**没有"轮末"这个动作** ——
        模型给出最终回答后就结束了,不会再看任何东西,所以
        "轮末再提醒它清理"不可行(那会多一轮 LLM 调用,
        而 autopilot 下没人喊停 → 死循环风险)。

        只能在**规划期**就告诉它。而规划期看得到的只有 system prompt。
        工具描述要等它调 write_file 才进上下文 —— 那时已经在写了。

        放可变段而非常驻段:与 _inject_cwd / _inject_memories /
        _inject_lessons 同一类(每轮注入的运行时上下文)。

        ============ 为什么清理引导用"可以"而不是"必须"(用户先试这个) ============
        强硬的"必须清理"可能让模型过度删除(连该留的也删)。
        先用宽松措辞观察实际行为,发现 garage 堆垃圾再收紧。

        ============ 为什么路径规则和清理引导写在同一段 ============
        同一件事的两面:先知道"临时东西放 garage",
        才谈得上"任务完成后清理 garage 里的临时东西"。
        分开写会让 system 变长而不多出信息。
        """
        marker = "## 工作区约定"
        garage = workspace.active_dir()
        block = (
            f"{marker}\n"
            f"- 临时工作区 garage: {garage}\n"
            "- 写文件的路径选择:\n"
            "  · 要改用户指定的文件、或把交付物放到用户给的位置 "
            "→ **用绝对路径**\n"
            "  · 自己干活产生的脚本、探针、中间数据 → **用相对路径**"
            "(落到 garage)\n"
            "- 任务完成后,如果 garage 里有你判断为一次性中间产物的文件"
            "(调试脚本、探针、临时数据),可以用 terminal 删掉;"
            "认为可能对用户有用的,不用动。"
        )
        self._inject_section(marker, block)

    def _inject_skills(self) -> None:
        """注入技能索引到 system prompt（渐进式加载，Phase 3 Step 1）。

        索引只含名称与描述（一行一个，≤MAX_SKILLS 上限），全文由模型按需 read_file
        读取 skills/<name>/SKILL.md。本段内容不随用户输入变化，必须排在动态记忆与
        教训之前，避免每轮检索结果变化连带打碎整段技能索引的缓存前缀（未命中输入价
        ¥3.0/M vs 缓存价 ¥0.1/M，差 30 倍）。
        """
        index = build_skills_index()
        if not index:
            return
        self._inject_section("## 可用技能", index)

    # ---------------------------------------------------------------
    # Phase 3 Step 3:教训(错误学习:生成 + 注入)
    # ---------------------------------------------------------------
    def _inject_lessons(self, user_input: str) -> None:
        """注入相关教训到 system prompt(按需检索 ≤5 条,Phase 3 Step 3)。

        L3-B 定稿:≤5 条。检索用 user_input 直接 FTS(source='lesson'),
        命中 <3 时补 hits 最高的 verified 条目保底(教训库小时不空转)。
        幂等:重复注入先移除旧教训段。三库边界(§8):教训 = 规则,
        独立段"已知教训(规则):",与记忆/技能分开。
        """
        lessons = self.session_store.list_lessons()      # 默认已排除 retired
        if not lessons:
            self._inject_section("已知教训(规则):", None)
            return
        lessons.sort(
            key=lambda l: (l["status"] == "verified", l["hits"]),
            reverse=True,
        )
        by_id = {l["id"]: l for l in lessons}
        picked: list[dict] = []
        retrieved_ids: list[int] = []      # ★ 只记【检索命中】的,不含保底填充
        seen: set[int] = set()
        for r in self.session_store.search(user_input, source="lesson", limit=8):
            lid = r.get("seq")
            if lid in seen or lid not in by_id:
                continue
            picked.append(by_id[lid])
            seen.add(lid)
            retrieved_ids.append(lid)
        # 保底:检索命中不足时补高频教训(verified 优先,lessons 已排序;
        # pending 也补——新教训库注入不空转,标记"待验证"即可)
        if len(picked) < 3:
            for l in lessons:
                if l["id"] in seen:
                    continue
                picked.append(l)
                seen.add(l["id"])
                if len(picked) >= 5:
                    break
        picked = picked[:5]
        if not picked:
            self._inject_section("已知教训(规则):", None)
            return
        block_lines = ["已知教训(规则):"]
        for l in picked:
            mark = "" if l["status"] == "verified" else " (待验证)"
            # _inject_section 以 \n\n 判定分段结束，规则与适用条件里的连续空行需压成单换行。
            block_lines.append(f"- [{l['category']}] {l['lesson']}{mark}".replace("\n\n", "\n"))
            # 适用条件:一并展示,让模型自己判断"现在还成立吗"(代码不解析)
            aw = (l.get("applies_when") or "").strip().replace("\n\n", "\n")
            if aw:
                block_lines.append(f"    ↳ 适用条件: {aw}")
        self._inject_section("已知教训(规则):", "\n".join(block_lines))
        if getattr(self, "_request_sections", None) is not None:
            self._context_refs["lessons"] = {
                l["id"]: (l["lesson"], l["status"], l.get("applies_when")) for l in picked}
        self.session_store.increment_lesson_hits(retrieved_ids)
        ui.raw(f"\n  {paint('🧠 注入教训', PURPLE)} ({len(picked)} 条):")
        for l in picked:
            ui.raw(f"    - [{l['category']}] {l['lesson'][:60]}")

    def _learn_from_correction(self, user_input: str) -> None:
        """用户纠正 → 即时反思生成教训(旁路 LLM,不影响主对话)。

        触发:用户消息含强纠正信号(lessons.has_correction_signal)。
        反思生成(Reflexion 式简化):事件 → 一句话规则 → 存 lessons 表。
        """
        if not has_correction_signal(user_input):
            return
        if self.llm is None:
            return
        # Only the immediately preceding exchange can substantiate a correction.
        prior = []
        for message in reversed(self.history):
            if message.get("role") == "system":
                break
            entry = dict(message)
            if isinstance(entry.get("content"), list):
                entry["content"] = "\n".join(
                    block.get("text", "") if block.get("type") == "text"
                    else "[非文本内容未用于本次反思]"
                    for block in entry["content"] if isinstance(block, dict))
            prior.append(entry)
            if message.get("role") == "user":
                break
        if not any(m.get("role") == "assistant" for m in prior):
            return
        evidence = json.dumps(list(reversed(prior)), ensure_ascii=False, default=str)
        binding = self._capture_bypass_binding()
        if not self._bypass_binding_current(binding):
            return
        items = generate_lesson(self.llm, f"上一轮交互（可能截断）: {evidence[:6000]}\n用户纠正: {user_input[:500]}")
        for item in items:
            if not self._bypass_binding_current(binding):
                return
            self.session_store.add_lesson(
                self.current_session_id, item["lesson"], item["category"],
                item.get("applies_when", ""), expected_binding=binding[2])
            ui.raw(f"\n  {paint('🧠 学到教训', PURPLE)}: {item['lesson']}")

    def _learn_from_tool_error(self, tool_name: str, result: str) -> None:
        """工具错误 → 即时反思生成教训(旁路 LLM,每轮限 1 次)。

        触发:dispatch 返回含错误特征(lessons.is_tool_error)。
        每轮限 MAX_TOOL_ERROR_REFLECTIONS_PER_TURN 次,防连错连反思
        烧 token;工具错误高频时由 Curator(Step 5)去重。
        """
        if not is_tool_error(result):
            return
        if self.llm is None:
            return
        if getattr(self, "_tool_error_reflections", 0) >= MAX_TOOL_ERROR_REFLECTIONS_PER_TURN:
            return
        binding = self._capture_bypass_binding()
        if not self._bypass_binding_current(binding):
            return
        self._tool_error_reflections += 1
        items = generate_lesson(
            self.llm, f"工具 {tool_name} 执行失败: {_tool_text(result)[:200]}")
        for item in items:
            if not self._bypass_binding_current(binding):
                return
            self.session_store.add_lesson(
                self.current_session_id, item["lesson"], item["category"],
                item.get("applies_when", ""), expected_binding=binding[2])
            ui.raw(f"\n  {paint('🧠 学到教训', PURPLE)}: {item['lesson']}")

    # ---------------------------------------------------------------
    # Phase 3 Step 4:自我改进闭环(检测→提案→批准→修改→验证→回退)
    # ---------------------------------------------------------------
    def run_improvement(self, tool_name: str) -> dict:
        """执行自我改进闭环,返回改进记录(§3.5 量化)。

        决策(I1-A 手动触发 / I2-A 批准即授权整条链,回退是安全网 /
        I3-A 只改提案列明的文件 / I4-A 阈值在 detect_tool_issue)。
        安全(§3.4):禁止区永不触碰;修改后验证门链(语法→导入→
        pytest→启动),失败自动回退 + 记教训。
        """
        stats = self.tools.get_tool_stats()
        if tool_name not in stats:
            ui.raw(f"\n  {paint('❌ 无该工具统计', RED)}: {tool_name}")
            return {"status": "no_data", "tool": tool_name}
        if self.llm is None:
            return {"status": "no_llm", "tool": tool_name}
        self._ensure_session()
        binding = self._capture_bypass_binding()
        invalidated = {"status": "invalidated", "tool": tool_name, "session": binding[0]}
        if not self._bypass_binding_current(binding):
            return invalidated
        stat = stats[tool_name]
        proposal = generate_proposal(self.llm, tool_name, stat)
        if not self._bypass_binding_current(binding):
            return invalidated
        if not proposal:
            ui.raw(f"\n  {paint('🧭 无法生成修复提案', YELLOW)} (工具 {tool_name})")
            return {"status": "no_proposal", "tool": tool_name}
        # 展示提案
        ui.raw(f"\n  {paint('🧭 修复提案', YELLOW)} — {tool_name} "
              f"({stat['calls']} 次调用 / {stat['errors']} 次错误):")
        ui.raw(f"    根因: {proposal['root_cause']}")
        for i, ch in enumerate(proposal["changes"], 1):
            ui.raw(f"    {i}. {ch['file']}: {ch['description']}")
        ui.raw(f"    验证计划: {proposal['verification']}")
        # 用户批准(I2-A:批准即授权整条链,验证门 + 自动回退兜底)
        try:
            answer = self._make_confirm()(
                f"\n  {paint('⚠️ 批准修改并执行(改坏自动回退)?', YELLOW)} "
                "输入 y 批准 / n 拒绝: ").strip().lower()
        except InterruptSignal:
            return {"status": "interrupted", "tool": tool_name}
        if answer != "y":
            ui.raw("\n  已拒绝,不做修改。")
            return {"status": "rejected", "tool": tool_name}
        if not self._bypass_binding_current(binding):
            return invalidated
        # 执行修改(受控区协议:前置全量检查 → 备份 → 修改 → 验证 → 任一失败整批回退)
        for ch in proposal["changes"]:
            file_path = ch["file"]
            ok, reason = _is_allowed_file(file_path)
            if not ok:
                ui.raw(f"\n  {paint('❌ 禁止修改', RED)}: {reason}")
                return {"status": "blocked", "tool": tool_name,
                        "file": file_path, "reason": reason}
            abs_path = os.path.join(PROJECT_ROOT, file_path)
            if not os.path.isfile(abs_path):
                ui.raw(f"\n  {paint('❌ 文件不存在', RED)}: {file_path}")
                return {"status": "file_missing", "tool": tool_name,
                        "file": file_path}

        attempt = self.session_store.prepare_attempt(
            binding[0], self._session_owner, "self_improve", uuid.uuid4().hex,
            task_ref=self.session_store.task_ref(binding[2].get("task")),
            expected_generation=binding[2]["control_generation"])
        if not attempt:
            return invalidated
        binding[2]["owned_attempt"] = attempt
        backups: dict[str, str] = {}
        completed = False
        settled = False
        applied = set()
        written = {}

        def _file_bytes(path):
            with open(path, "rb") as stream:
                return stream.read()
        rollback_errors = {}

        def _rollback_all() -> None:
            nonlocal completed
            for fp, bak in reversed(list(backups.items())):
                if fp in applied and fp not in rollback_errors:
                    try:
                        if _file_bytes(os.path.join(PROJECT_ROOT, fp)) != written.get(fp):
                            raise RuntimeError("File changed after self-improvement write; backup retained")
                        rollback_file(fp, bak)
                        applied.remove(fp)
                    except Exception as exc:
                        rollback_errors[fp] = str(exc)
            if rollback_errors:
                raise RuntimeError("Self-improvement rollback failed")
            completed = True

        try:
            for ch in proposal["changes"]:
                if not self._bypass_binding_current(binding):
                    _rollback_all()
                    return invalidated
                file_path = ch["file"]
                abs_path = os.path.join(PROJECT_ROOT, file_path)
                # ② 备份(同一文件多次修改只保留最初备份,避免二次覆盖原始状态)
                if file_path not in backups:
                    backup = abs_path + "." + uuid.uuid4().hex + ".improve-bak"
                    shutil.copy(abs_path, backup)
                    backups[file_path] = backup
                    self.history.append({"role": "assistant", "content": "自改进恢复资料已保存。",
                                         "_meta": {"synthetic": "improvement_recovery", "attempt": attempt,
                                                   "file": abs_path, "backup": backup}})
                    self.session_store.save_history(binding[0], self.history, owner=binding[2]["owner"], expected_binding=binding[2])
                before = _file_bytes(abs_path)
                if file_path not in applied and before != _file_bytes(backups[file_path]):
                    raise RuntimeError("File changed while creating backup")
                if file_path in applied and before != written[file_path]:
                    raise RuntimeError("File changed between self-improvement steps")
                # ③ 修改(LLM 生成新内容,write_file 语义)
                try:
                    new_content = _generate_new_content(
                        self.llm, abs_path, ch["description"])
                    if not self._bypass_binding_current(binding):
                        _rollback_all()
                        return invalidated
                    if _file_bytes(abs_path) != before:
                        raise RuntimeError("File changed during content generation")
                    completed = False
                    applied.add(file_path)
                    written[file_path] = new_content.encode("utf-8")
                    with open(abs_path, "wb") as f:
                        f.write(written[file_path])
                except Exception as e:
                    _rollback_all()
                    ui.raw(f"\n  {paint('⛔ 修改应用失败,已回退', RED)}: {e}")
                    return {"status": "apply_failed", "tool": tool_name,
                            "file": file_path, "error": str(e)}
                # ④⑤⑥ 验证门链
                failures = verify_change(file_path)
                for fp in applied:
                    if _file_bytes(os.path.join(PROJECT_ROOT, fp)) != written[fp]:
                        raise RuntimeError("File changed during verification")
                if not self._bypass_binding_current(binding):
                    _rollback_all()
                    return invalidated
                if failures:
                    _rollback_all()
                    for fail in failures:
                        self.session_store.add_lesson(
                            binding[0],
                            f"自我改进修改 {file_path} 失败: {fail}",
                            "self-improve", expected_binding=binding[2])
                    ui.raw(f"\n  {paint('⛔ 验证失败,已自动回退', RED)}:")
                    for fail in failures:
                        ui.raw(f"    - {fail}")
                    entry = {"status": "rolled_back", "tool": tool_name,
                             "file": file_path, "failures": failures,
                             "errors_before": stat["errors"],
                             "calls_before": stat["calls"]}
                    append_improve_log(entry)
                    return entry
                ui.raw(f"\n  {paint('✅ 修改成功', GREEN)}: {file_path}(验证门全过)")
            completed = True
        except Exception as exc:
            try:
                _rollback_all()
            except Exception:
                return {"status": "recovery_failed", "tool": tool_name,
                        "session": binding[0], "error": str(exc),
                        "rollback_errors": dict(rollback_errors),
                        "backups": {fp: backups[fp] for fp in rollback_errors}}
            return {"status": "apply_failed", "tool": tool_name,
                    "session": binding[0], "error": str(exc)}
        finally:
            if completed and not rollback_errors:
                try:
                    if self._bypass_binding_current(binding):
                        self.session_store.save_history(
                            binding[0], self.history, owner=binding[2]["owner"], settled=[attempt], expected_binding=binding[2])
                        settled = True
                except Exception:
                    settled = False
            for fp, bak in backups.items():
                if not settled or fp in rollback_errors:
                    continue
                try:
                    os.remove(bak)
                except OSError:
                    pass
        entry = {"status": "ok" if settled else "recovery_required", "tool": tool_name,
                 "changes": [c["file"] for c in proposal["changes"]],
                 "errors_before": stat["errors"],
                 "calls_before": stat["calls"]}
        append_improve_log(entry)
        return entry

    def _retrieve_history_evidence(self, user_input: str) -> list[str]:
        """历史兜底（薄适配：调门面的 _history_evidence）。

        编排在 memory_subsystem.MemorySubsystem 里；这里把「已在本轮 history 里的」
        信息（session + max_seq）通过 MemoryQuery 传进去。
        SDD: A1.6-TC-N7 ④
        """
        q = MemoryQuery(
            query=user_input,
            exclude_session_id=getattr(self, "current_session_id", None),
            exclude_max_seq=len(self.history),
        )
        guard = self._query_adoption_guard()
        hist_lines, _ = self._memory_subsystem()._history_evidence(
            q, store=self.session_store, memory_extractor=getattr(self, "memory_extractor", None),
            adoption_guard=guard)
        return [] if guard is not None and not guard() else hist_lines

    def _extract_memories(self) -> None:
        """对话结束抽取记忆(决策点 1A)。

        旁路调用:抽取结果不污染对话历史;失败由 extractor 内部降级
        (记 memory.jsonl 事件,返回 0)。

        MIG-5.4（2026-12-18）：走**门面** `memory_subsystem.ingest`（IF-1）——
        不再直调 memory_extractor.extract_from_history（否则门面加了 FLOW-3 也会被绕过）。
        """
        try:
            from copy import deepcopy
            binding = self._capture_bypass_binding()
            facts, conflicts = self._memory_subsystem().ingest(
                deepcopy(self.history), binding[0],
                adoption_guard=lambda: self._bypass_binding_current(binding),
                store=self.session_store,
                memory_extractor=getattr(self, "memory_extractor", None),
            )
        except Exception:
            return
        if facts:
            ui.raw(f"  {paint('🧠 已抽取', PURPLE)} {facts} 条事实({conflicts} 条覆盖旧事实)")

    def resume_last_session(self) -> bool:
        """恢复数据库中最新的会话历史到当前 Agent。"""
        latest_session_id = self.session_store.get_latest_session_id()
        if not latest_session_id:
            return False
        return self.resume_session(latest_session_id)

    def resume_session(self, session_id: str) -> bool:
        """恢复指定 session_id 的历史到当前 Agent。

        多进程防呆:会话被其他进程持有时(TTL 内)询问用户——
        继续会导致历史交错,由用户决定;选择继续则接管锁。
        """
        if self._control_save_failed:
            ui.raw("控制决定尚未保存，请先重试 /pause 或 /cancel。")
            return False
        if not self.session_store.has_session_history(session_id):
            return False
        next_owner = self._new_owner()
        ok, msg = self.session_store.acquire_session_lock(
            session_id, next_owner, previous_owner=self._session_owner)
        if not ok and "持有" in msg:
            # ============ autopilot 下不等人(2026-11-02) ============
            # 全托管时没人会回答"强制接管吗" —— 直接放弃恢复(保守):
            # 抢别人的会话会让两边的历史交错,而沙箱里本来就不该
            # 同时开两个 dummy 用同一个会话。
            if self.autopilot:
                ui.raw(f"  会话被其他进程持有,autopilot 下不接管: {msg}")
                return False
            try:
                answer = read_plain(
                    f"\n  ⚠️ 会话 {session_id[:8]}… {msg}。\n"
                    "  同时使用同一会话会导致历史交错!\n"
                    "  输入 y 强制接管 / n 放弃: ", self).strip().lower()
            except EOFError:
                answer = "n"
            if answer != "y":
                ui.raw("  已放弃恢复该会话。")
                return False
            # 强制接管:force 覆盖他人锁
            ok, msg = self.session_store.acquire_session_lock(
                session_id, next_owner, force=True)
        if not ok:
            ui.raw(f"  无法锁定会话: {msg}")
            return False
        previous = self.current_session_id
        if previous and previous != session_id:
            self.session_store.release_session_lock(previous, self._session_owner)
        self._session_owner = next_owner
        self._control_save_failed = False
        self.current_session_id = self._bound_session = session_id
        self._resume_boundary = True
        self._settled_attempts.clear()
        # 先锁定再重新读，不能使用等待接管确认前的旧快照。
        history = self.session_store.load_history(session_id)
        cleaned = _clean_history_controls(history)
        if cleaned:
            ui.raw(f"  已清理 {cleaned} 条历史消息里的终端控制序列")
        snap = self.session_store.runtime_snapshot(session_id)
        if (self._configured_prompt and snap["custom_prompt"]
                and self._configured_prompt != snap["custom_prompt"]):
            ui.raw("当前显式提示与已保存的会话提示不同。本次使用当前提示，保留原会话配置。")
        self._custom_prompt = snap["custom_prompt"] or self._configured_prompt
        self.system_prompt = self._configured_prompt or self._custom_prompt or build_system_prompt(self.tools.list_tools())
        self.tool_definitions = self.tools.get_tool_definitions()
        content = self.system_prompt + "\n\n当前运行段已恢复历史会话。旧观察仅代表当时状态，恢复不授权重做。"
        current = {"role": "system", "content": content}
        if history and history[0].get("role") == "system":
            if not snap["custom_prompt"] and not (history[0].get("_meta") or {}).get("runtime"):
                ui.raw("旧会话未标记提示来源，已使用当前规则。旧自定义要求如有需要请重新说明。")
            history[0] = current
        else:
            history.insert(0, current)
        self.history = history
        self._activate_task(snap["task"])
        ui.raw(self.recovery_status())

        # resume 是"磁盘上的历史进入内存"的唯一入口,在这里做一次配对自愈:
        # 若该会话曾被中断/Ctrl+C 打断在一批多个 tool_calls 中间,库里会留下
        # "声明 N 个、只回 M<N 个"的残缺结构,直接使用会稳定触发
        # 400 insufficient tool messages。修好后立刻回写,使磁盘数据也随之干净。
        # (持久层 load_history 保持忠实读取,不改写数据;约束在 Agent 边界执行)
        self._repair_history()

        # 恢复会话累计用量(/resume 后统计延续)
        self.session_usage = self.session_store.get_session_usage(session_id)
        return True

    def _save_conversation_log(self):
        """将当前对话历史保存到 logs/ 目录下的 JSON 文件。

        文件名格式: logs/conversation_YYYYMMDD_HHMMSS.json
        包含完整的 role/content/tool_calls 历史，用于 debug。

        ============ 目录改成可注入(2026-12-02) ============
        原来直接拼 __file__/logs —— 测试跑 chat() 时会把**假 LLM 的对话**
        写进真实 logs/,和用户的真实会话混在一起。实测:一次全量测试在
        logs/ 里留下二十多份 conversation_*.json,内容是"测试""第一轮",
        分析真实日志时真假难辨。

        改成读 self.log_dir(构造时可传),测试用 tmp_path 覆盖。
        """
        import json, os
        log_dir = self.log_dir
        os.makedirs(log_dir, exist_ok=True)

        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        log_path = os.path.join(log_dir, f"conversation_{timestamp}.json")

        try:
            with open(log_path, "w", encoding="utf-8") as f:
                json.dump(self.history, f, ensure_ascii=False, indent=2, default=str)
        except Exception:
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(str(self.history))
            ui.raw(f"[警告] 对话历史保存为非 JSON 格式: {log_path}")
            pass  # 日志写入失败不影响主流程

    @staticmethod
    def _parse_tool_arguments(raw: str) -> tuple[dict, str]:
        """多层容错解析 LLM 返回的工具参数 JSON。返回 (参数, 用了哪条策略)。

        策略：
        1. json.loads（标准）
        2. json5.loads（容错单引号、尾逗号、未转义字符等）
        3. 正则提取（找到已知 key 并提取值 —— 只有这条可能读到半截内容）

        ============ 为什么要把策略名传出去(2026-12-12) ============
        下游的 arg_guard.guard() 需要判断"这个参数串是不是被截断了"。
        原来它只能拿 raw 数引号奇偶和花括号平衡来**猜**,于是把
        json.loads 已经解析成功的合法参数判成截断 —— 实测 12 个场景
        3 个误判(正文含不配平的花括号,写模板/正则/CSS 时常见),
        后果是工具不执行、文件不落盘。

        解析策略本身就是"结构完整吗"的权威答案:
            json / json5 解析成功 → 结构必然完整,不需要猜
            regex           → 才可能是在读半截
        所以把策略名交出去,让 guard 用事实而不是启发式。
        """
        # 策略 1: 标准 JSON
        try:
            return json.loads(raw), "json"
        except json.JSONDecodeError:
            pass

        # 策略 2: json5
        try:
            import json5
            return json5.loads(raw), "json5"
        except Exception:
            pass

        # 策略 3: 正则提取（针对 write_file 等已知结构的扁平 JSON）
        # 当 content 含未转义引号时，标准解析必然失败。
        # 这里利用"已知 key 的顺序"做容错提取。
        result = {}
        try:
            # 提取 path
            m = re.search(r'"(?:path|file)"\s*:\s*"([^"]*)"', raw)
            if m:
                result["path"] = m.group(1)

            # 提取 content（最难：值里可能有未转义引号）
            # 做法：找到 "content": " 之后的内容，然后向前扫描直到
            # 遇到 ", "mode" 或 "}" 或字符串结尾
            cm = re.search(r'"(?:content|text)"\s*:\s*"(.*)', raw, re.DOTALL)
            if cm:
                rest = cm.group(1)
                # 尝试找结束位置：", "mode" 或 "}" 或 ", " 后跟已知 key
                end_patterns = [
                    r'",\s*"(?:mode|path|encoding|append)"',  # , "mode": ...
                    r'"\s*\}\s*$',                          # "} 结尾
                    r'"\s*,\s*\}',                          # ",}
                ]
                content_end = len(rest)
                for pat in end_patterns:
                    m2 = re.search(pat, rest)
                    if m2:
                        content_end = m2.start()
                        break
                result["content"] = rest[:content_end]

            # 提取 mode
            m = re.search(r'"mode"\s*:\s*"([^"]*)"', raw)
            if m:
                result["mode"] = m.group(1)

        except Exception:
            pass

        if result:
            # 单遍反转义（避免顺序 replace 把 \\n 中的第二个 \ 与 n 误配成换行）
            _unescape_map = {
                "n": "\n",
                "r": "\r",
                "t": "\t",
                '"': '"',
                "\\": "\\",
            }
            _unescape_re = re.compile(r'\\([nrt"\\])')
            for key in result:
                if isinstance(result[key], str):
                    result[key] = _unescape_re.sub(
                        lambda m: _unescape_map[m.group(1)], result[key]
                    )
            return result, "regex"


        # 全部失败
        return {"_error": f"参数 JSON 解析失败: {raw[:100]}"}, "failed"

    # ---------------------------------------------------------------
    # 统一确认与随时打断(core 只做输入收集与 /p 拦截,语义在 handler)
    # ---------------------------------------------------------------
    def _gate_on_inferences(self) -> None:
        """计划里出现「推断」时,按交互模式决定:只提示(A) 还是停下来等(B)。

        ============ 解决什么问题(2026-12-01 作者提出) ============
        用户原话:「自己都问出了拿不准的、需要和用户确认的问题了,结果不知道
        出于什么理由没有选择停工具轮,而是直接跑下一轮工具了,导致自己臆想的
        东西被当作确证。」

        实测(conversation_20261201_194600.json):模型把"模板里没有教学反思栏"
        (只看了前几段就下的结论)写进计划当成事实,基于它做了 45 轮改造。
        它不是没问 —— 它问了"我的方案行不行"。问题在于**推断和事实混在一起**,
        用户看不出哪一条是没核实的。

        ============ 为什么触发放这里 ============
        时机:模型刚写完计划的第一个工具间隙。学术数据(arXiv 2605.07937)
        表明 goal 类信息过了执行 10% 再澄清就不如不问 —— 等收尾才提示没用。

        ============ 边界:判断权仍归模型 ============
        这里**不判断推断对不对**,只做两件事:
          ① 把模型自己写的「推断」照原样摆出来
          ② B 模式下停下来问一句"这些可以吗"
        "该不该有推断"、"推断错没错"都由模型和人判断。
        """
        design = self.turn_context.plan_state()
        if not design or self._plan_gate_done:
            return
        try:
            pending = self.turn_context.plan_gate_pending()
        except Exception:
            return
        if not pending:
            return
        self._plan_gate_done = True

        import interaction_mode
        ui.raw(f"\n  {paint('🧭 这条计划里有你没核实的推断', YELLOW)}:")
        for x in pending:
            ui.raw(f"     · {x}")

        if not interaction_mode.is_blocking():
            ui.raw(f"  {paint('继续执行', SLATE)}(A 模式;错了可以 /p 打断)")
            return

        # B 模式:停下来问一句。
        #
        # ============ 为什么不用 _make_confirm()(2026-12-03 修 bug) ============
        # 原来这里调 self._make_confirm()(...),想着"复用它已含的 /p 拦截"。
        # 但 _make_confirm 在 autopilot 下**无条件返回 "y"** —— 那是为工具
        # 确认设计的("沙箱里全自动跑完,不等人敲 y")。复用的后果:
        # B 模式在 autopilot 下等于没生效,推断提示一闪而过,用户根本没机会答。
        #
        # 两者的语义本来就不同,不能共用:
        #   · 工具确认 —— "要不要执行这个工具"。autopilot = 全都批准,合理。
        #   · 推断确认 —— "我这些推断对不对"。**只有人能答**,没有"自动批准"
        #     这回事,程序替自己批准等于把检查点架空。
        #
        # 所以这里直接走输入层,不受 autopilot 影响。
        ui.raw("  这些推断对吗?(Enter 继续 / 输入说明让我改 / 输入 n 先别动): ")
        ans = read_plain(
            "     或输入 /p(或 、p)打断,随后输入提示词: ", self).strip()
        if ans.lower() in ("/pause", "/cancel"):
            ui.raw(self._input_source.busy.submit(ans) or self.control_session(ans[1:].lower()))
            raise InterruptSignal()
        if is_interrupt(ans):
            raise InterruptSignal()
        if ans.strip().lower() == "n":
            # 用户说"先别动"。
            #
            # 不抛 InterruptSignal:检查点是在工具**执行完之后**调的,此时
            # 结果已经拿到,走打断收尾(补占位 + 合成轮次)会把一条正常完成
            # 的调用描述成"被打断",与用户看到的对不上。
            #
            # 改成把用户的话如实记进历史,让模型自己读到"先别动"就停 ——
            # 停不停本来该归模型判断(与 prompt 的原则一致)。
            self._append_user_turn(
                "[用户回复] 先别动。上面这些推断还没核实,停下来等我确认。",
                synthetic="plan_gate")
            ui.raw("  已告知模型停下。")
            return
        if ans.strip():
            if getattr(self, "_lookup", None):
                self._lookup.reset_scope(ans.strip())
                self._invalidate_sources()
            self._append_user_turn(
                "[用户对推断的说明] " + ans.strip(), synthetic="plan_gate")
            if self.history[-1].get("_meta", {}).get("synthetic") == "plan_gate":
                self.history[-1]["_meta"].update(
                    user_text=ans.strip(), turn=getattr(self, "_turn_id", None),
                    revision=True)
                if getattr(self, "_task_ref", (None, None))[0]:
                    self._persist_revision(ans.strip())

    def _make_confirm(self):
        """创建注入给 handler 的确认函数(dispatch 时注入 _confirm 参数)。

        职责(两条):
        1. 输入收集:所有确认输入统一经此函数(单点 /p 检查)
        2. /p 拦截:命中 '/p' 前缀抛 InterruptSignal(纯触发,后缀忽略),
           选项由 handler 处理，其余正文中止旧行动并转交模型重新理解

        设计决策(2026-08-14 定稿):确认语义归 handler(每种工具展示
        内容不同),/p 拦截归 core(全局一致)——handler 不裸调 input(),
        打断不可能被 handler 内部逻辑误用。打断触发后提示词由 chat
        循环打断处理点统一收集(阻塞式 input)。
        """
        def confirm(prompt: str) -> str:
            # ============ 全托管:不等人,直接批准(2026-11-02) ============
            # 用户要的场景:沙箱里全自动跑完 tool-calling loop,
            # 不打断、不等人敲 y / 回车,但保留 /p 打断能力。
            #
            # 注册表在确认前后均检查忙时停止，自动批准也不能略过。
            # 为什么返回 "y":
            #   各工具对"批准"的判定不同:
            #     read_file / terminal → 只要不是 "n" 就继续("y" 可以)
            #     write_file           → 必须是 "y" 才写
            #   "y" 是唯一对所有工具都成立的值。
            #
            # 仍然打印 prompt:用户要看得到"系统问了什么、系统答了什么",
            # 否则自动跑完一头雾水,不知道中间批准了什么。
            if self.autopilot:
                ui.raw(prompt.rstrip() + " [autopilot] 自动批准")
                return "y"
            # 走输入层:已含 pause/resume(避免与监听器抢控制台)
            ui.raw(prompt)
            while True:
                raw = read_plain(
                    "     或输入 /p 打断。其他说明会停止本批并作为新指令发送给模型: ", self).strip()
                if raw.lower() != "/status":
                    break
                ui.raw("  当前阶段：等待确认，尚未批准。")
                ui.raw(prompt)
            if raw.lower() in ("/pause", "/cancel"):
                ui.raw(self._input_source.busy.submit(raw) or self.control_session(raw[1:].lower()))
                raise InterruptSignal(phase="before")
            if is_interrupt(raw):
                raise InterruptSignal(phase="before")  # 工具执行前确认
            choice = raw.lower()
            if choice in ("yes", "no"):
                return choice[0]
            if choice in ("", "y", "n") or (choice == "d" and "查看完整 diff" in prompt):
                return raw
            raise InterruptSignal(phase="before", revision=raw)
        return confirm

    def _drain_interrupt(self) -> bool:
        """与派发前检查共用输入源，当前监听器只消费已提交的停止信号。"""
        return self._input_source.poll()

    # ---------------------------------------------------------------
    # Token 用量统计(当前会话累计 + 显示行)
    # ---------------------------------------------------------------
    # 单价(元/百万 token;2026-08 用户指定,换模型时按实际定价调整)
    PRICE_INPUT = 3.0
    PRICE_OUTPUT = 9.0
    PRICE_CACHED = 0.1

    def _accumulate_usage(self) -> None:
        """把最近一次 LLM 调用的 usage 计入会话累计(内存 + db)。"""
        usage = getattr(self.llm, "last_usage", None)
        if usage is None:
            return
        prompt = getattr(usage, "prompt_tokens", 0) or 0
        completion = getattr(usage, "completion_tokens", 0) or 0
        cached = extract_cached_tokens(usage)
        self.session_usage["prompt"] += prompt
        self.session_usage["completion"] += completion
        self.session_usage["cached"] += cached
        if self.current_session_id:
            try:
                self.session_store.add_usage(
                    self.current_session_id, prompt, completion, cached)
            except Exception:
                pass  # 统计落库失败不影响对话

    def format_usage_line(self) -> str:
        """生成当前会话用量显示行(6 项:本次/累计/缓存命中率/成本/窗口占用)。"""
        usage = getattr(self.llm, "last_usage", None)
        if usage is None:
            last_prompt = last_completion = last_cached = 0
        else:
            last_prompt = getattr(usage, "prompt_tokens", 0) or 0
            last_completion = getattr(usage, "completion_tokens", 0) or 0
            last_cached = extract_cached_tokens(usage)
        hit_rate = last_cached / last_prompt * 100 if last_prompt else 0.0
        u = self.session_usage
        # ============ 成本计算(2026-09-16 修正) ============
        # DeepSeek 的 prompt_tokens **已包含** cached_tokens
        # (实测: prompt=1620, cached=1408, miss=212, 1408+212=1620)。
        # 所以输入部分必须拆成"未命中"和"命中"两段计价,否则缓存那部分
        # 会被算两遍(按 ¥3.0 算一次 + 按 ¥0.1 算一次) —— 命中越多高估越狠,
        # 实测高估 5.59 倍。
        cost = ((u["prompt"] - u["cached"]) * self.PRICE_INPUT
                + u["cached"] * self.PRICE_CACHED
                + u["completion"] * self.PRICE_OUTPUT) / 1_000_000
        # 本地部署(ollama/vllm)无 API 计费,不按云端单价估算
        local = is_local_endpoint(getattr(self.llm, "base_url", None))
        cost_text = "本地 (无 API 成本)" if local else f"≈¥{cost:.4f}"
        window = getattr(self.compressor.config, "window_tokens", DEFAULT_WINDOW_TOKENS) or DEFAULT_WINDOW_TOKENS
        ratio = last_prompt / window * 100 if window else 0.0
        try:
            model = self.llm.get_model_name()
        except Exception:
            model = "?"
        return (
            f"{paint('📊', NEUTRAL)} [{model}] 本次 in {last_prompt:,} · out {last_completion:,} · "
            f"cache {last_cached:,} (命中 {hit_rate:.0f}%) · "
            f"累计 in {u['prompt']:,} / out {u['completion']:,} / cache {u['cached']:,} · "
            f"{cost_text} · 窗口 {ratio:.1f}%"
        )

    def get_history(self) -> list[dict]:
        """
        获取完整的对话历史（包括 system prompt）。
        用于调试或后续的持久化存储。
        """
        return list(self.history)

    def reset(self):
        """
        重置对话历史，只保留 system prompt。
        相当于重新开始对话，但保留工具注册等配置。
        """
        # 释放旧会话锁(放弃当前会话;新会话在 _persist 时自动加锁)
        if self.current_session_id is not None:
            self.session_store.release_session_lock(
                self.current_session_id, self._session_owner)
        self._session_owner = self._new_owner()
        self._resume_boundary = False
        self._settled_attempts.clear()
        self._control_save_failed = False
        self._custom_prompt = self._configured_prompt
        self.system_prompt = self._custom_prompt or build_system_prompt(self.tools.list_tools())
        self.history = [
            {"role": "system", "content": self.system_prompt}
        ]
        self.current_session_id = self.session_store.create_session()
        self._activate_task(None)
        self._persist_history()
        # 新会话用量归零
        self.session_usage = {"prompt": 0, "completion": 0, "cached": 0}
