"""输入源抽象 —— 打断信号的统一入口（2026-11-11 输入架构改造 第 2 步）。

============ 要解决什么 ============
作者要求："agent 处理 tool calling 时依旧等待用户输入，
如果按下回车才打断并注入用户输入的内容。"

完整方案是让 prompt_toolkit 的 Application 常驻主线程、agent 跑后台
线程，用户输入经 **queue** 送进 agent（Hermes 的做法）。那是第 3-5 步。

但 core 不该关心"输入从哪来"。所以先把接口抽出来：

    InputSource
      ├── ListenerSource   ← 现在：msvcrt 监听器（第 2 步用这个）
      └── QueueSource      ← 第 3-4 步：prompt_toolkit 提交的 queue

core 只调两个方法：
    take()       取一行（没有返回 None）—— 检查点用
    poll()       有中断待处理吗？（**消费**）—— 长命令执行期间用

============ 为什么现在就要做这层 ============
不然第 3-5 步要同时改 core 的检查点、terminal 的探针、main 的主循环，
三处一起动，出问题无法归因。抽出来之后，第 3-4 步只换一个实现类。

============ 两个队列的职责（照抄 Hermes）============
Hermes cli.py:6083
    self._interrupt_queue.put(text) if self.busy_input_mode == "interrupt"
    else self._pending_input.put(text)

| 队列 | 什么时候进 | 消费方 |
|---|---|---|
| interrupt | agent **忙**时用户回车 | agent 检查点 → 打断 + 注入 |
| pending   | agent **空闲**时用户回车 | 主循环 → 下一轮任务 |
"""
import os
import queue
import sys
import threading


class WindowsConsoleKeys:
    """Read key-down events directly; CRT kbhit can stall behind Unicode key-up.

    Keep the listener's kbhit/getwch interface without changing console modes.
    Only one character is prefetched, so pause can hand input back to the prompt.
    """

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        from collections import deque

        class KeyEvent(ctypes.Structure):
            _fields_ = [("down", wintypes.BOOL), ("repeat", wintypes.WORD),
                        ("key", wintypes.WORD), ("scan", wintypes.WORD),
                        ("char", wintypes.WCHAR), ("control", wintypes.DWORD)]

        class Event(ctypes.Union):
            _fields_ = [("key", KeyEvent), ("padding", ctypes.c_byte * 16)]

        class Record(ctypes.Structure):
            _fields_ = [("kind", wintypes.WORD), ("event", Event)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel.GetStdHandle.restype = wintypes.HANDLE
        kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetNumberOfConsoleInputEvents.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.ReadConsoleInputW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Record),
                                            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        self._handle = kernel.GetStdHandle(-10)
        mode = wintypes.DWORD()
        if not kernel.GetConsoleMode(self._handle, ctypes.byref(mode)):
            raise OSError("stdin is not a Windows console")
        self._kernel, self._ctypes = kernel, ctypes
        self._record, self._count = Record(), wintypes.DWORD()
        self._chars = deque()
        self._high_surrogate = ""

    def kbhit(self):
        c, kernel = self._ctypes, self._kernel
        while not self._chars:
            if not kernel.GetNumberOfConsoleInputEvents(self._handle, c.byref(self._count)):
                raise OSError("cannot query Windows console input")
            if not self._count.value:
                return False
            if not kernel.ReadConsoleInputW(self._handle, c.byref(self._record), 1,
                                             c.byref(self._count)):
                raise OSError("cannot read Windows console input")
            event = self._record.event.key
            if self._record.kind != 1 or not event.down or event.char == "\x00":
                continue
            char = event.char
            if 0xD800 <= ord(char) <= 0xDBFF:
                self._high_surrogate = char
                continue
            if self._high_surrogate:
                if 0xDC00 <= ord(char) <= 0xDFFF:
                    char = chr(0x10000 + ((ord(self._high_surrogate) - 0xD800) << 10)
                               + ord(char) - 0xDC00)
                self._high_surrogate = ""
            self._chars.extend([char] * max(event.repeat, 1))
        return True

    def getwch(self):
        return self._chars.popleft()


class InputSource:
    """输入源基类 —— 只定义契约。"""

    def take(self) -> str | None:
        """取一行（没有则 None）。**会消费**。"""
        raise NotImplementedError

    def poll(self) -> bool:
        """是否有中断待处理。**会消费** —— 拿到就吃掉，避免重复触发。

        (第一版探针用的是"只读不消费"，结果 /p 留在缓冲区里，
         下一轮每轮都自动触发。用户实测报障过，别再犯。)
        """
        raise NotImplementedError

    def drain(self) -> None:
        """清空残留（本轮结束时调用，防止幽灵输入）。"""
        raise NotImplementedError


class PosixBusyReader:
    """只在 chat 期间读取交互 TTY。复用终端行编辑和回显，不修改 termios。"""

    def __init__(self, submit, echo):
        self.submit = submit
        self.echo = echo
        self._gate = threading.Lock()
        self._paused = False
        self._fd = None
        self._thread = None
        self._done = threading.Event()

    @staticmethod
    def available():
        if os.name != "posix" or sys.stdin is None:
            return False
        try:
            import termios
        except ImportError:
            return False
        try:
            fd = sys.stdin.fileno()
            return (os.isatty(fd) and os.tcgetpgrp(fd) == os.getpgrp()
                    and bool(termios.tcgetattr(fd)[3] & termios.ICANON))
        except (OSError, ValueError, AttributeError, termios.error):
            return False

    def start(self):
        if not self.available():
            return False
        # 单独打开，避免把 stdin 或继承它的进程切换成非阻塞。
        self._fd = os.open(os.ttyname(sys.stdin.fileno()),
                           os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        self._encoding = sys.stdin.encoding or "utf-8"
        self._done.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="busy-tty")
        try:
            self._thread.start()
        except BaseException:
            os.close(self._fd)
            self._fd = None
            self._thread = None
            raise
        return True

    def pause(self):
        # 与实际读取互斥，返回后前台 prompt 可独占终端。
        with self._gate:
            self._paused = True

    def resume(self):
        with self._gate:
            self._paused = False

    def close(self):
        self._done.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def _loop(self):
        import select
        try:
            while not self._done.is_set():
                if self._paused:
                    self._done.wait(.02)
                    continue
                if not select.select([self._fd], [], [], .02)[0]:
                    continue
                with self._gate:
                    if self._paused or self._done.is_set():
                        continue
                    if os.tcgetpgrp(self._fd) != os.getpgrp():
                        return
                    try:
                        data = os.read(self._fd, 65536)
                    except BlockingIOError:
                        continue
                    if not data:
                        return
                    reply = self.submit(data.decode(self._encoding, "replace").strip())
                if reply:
                    self.echo(f"[{reply}]\n")
        except (OSError, ValueError):
            if not self._done.is_set():
                self.echo("[忙时终端输入已断开，本轮不再监听]\n")


class BusyInput:
    """单个前台轮次的控制状态。监听线程只交付输入，不写 history 或调用模型。"""

    def __init__(self):
        self._lock = threading.Lock()
        self.control = None
        self._phase = ""
        self._stopped = False
        self._notes = []
        self._seq = 0
        self._stop_generation = 0
        self._applying = None
        self._held = {}
        self._session = None

    def begin(self, session):
        with self._lock:
            self._session = session
            self._phase = "准备上下文"
            self._stopped = False

    def stage(self, text):
        with self._lock:
            self._phase = text

    def submit(self, line):
        """先限制派发，再在锁外持久化。保存失败不谎报成功。"""
        if line.lower() in ("/pause", "/cancel") and self.control:
            with self._lock:
                if not self._phase:
                    return None
                self._stopped = True
                self._stop_generation += 1
            try:
                state = self.control(line.lower()[1:])
            except Exception:
                return "本轮已限制后续派发，控制状态保存失败，恢复前请核实。"
            label = "暂停" if state == "paused" else "取消"
            return f"已保存{label}决定，已限制后续派发。在途效果仍需核实。"
        with self._lock:
            if not self._phase:
                return None
            if line.lower() == "/status":
                state = "已限制后续派发" if self._stopped else "处理中"
                return f"当前阶段：{self._phase}，{state}，待处理补充 {len(self._notes)} 条。"
            if is_interrupt(line):
                self._stopped = True
                self._stop_generation += 1
                return "收到停止请求，已限制后续派发。当前调用可能仍在进行。"
            if line:
                self._seq += 1
                if line.startswith("/") or line.lower() in ("y", "n", "yes", "no"):
                    self._held.setdefault(self._session, []).append((self._seq, line))
                    return "未作为命令或确认执行，已暂存到 /inbox。"
                self._notes.append((self._seq, line))
                return ("补充已暂存，停止后用 /inbox 查看。" if self._stopped
                        else "已收到补充，将在下一次交互前处理。")
            return ""

    def hold(self, line):
        with self._lock:
            self._seq += 1
            self._held.setdefault(self._session, []).append((self._seq, line))

    def stop_generation(self):
        with self._lock:
            return self._stop_generation

    def stopped(self):
        with self._lock:
            return self._stopped

    def restricted(self):
        with self._lock:
            return self._stopped or bool(self._notes)

    def take_notes(self):
        with self._lock:
            if self._stopped:
                return []
            if self._applying is not None:
                raise RuntimeError("上一批补充尚未确认保存。")
            notes, self._notes = self._notes, []
            if notes:
                self._applying = (self._session, notes)
            return [line for _, line in notes]

    def settle_notes(self, *, saved):
        """只在历史事务成功后消费；失败保留原归属与输入顺序。"""
        with self._lock:
            if self._applying is not None:
                session, notes = self._applying
                if not saved:
                    self._held.setdefault(session, []).extend(notes)
                self._applying = None

    def _hold_remaining(self):
        if self._notes:
            self._held.setdefault(self._session, []).extend(self._notes)
        self._notes = []

    def redirect(self):
        """显式转向时隔离停止前的补充。"""
        with self._lock:
            self._hold_remaining()
            self._stopped = False

    def finish(self):
        self.settle_notes(saved=False)
        with self._lock:
            self._hold_remaining()
            self._phase = ""
            self._stopped = False
            return len(self._held.get(self._session, []))

    def pending(self, session, *, remove=False):
        with self._lock:
            items = self._held.pop(session, []) if remove else self._held.get(session, [])
            return [line for _, line in sorted(items)]


class ListenerSource(InputSource):
    """Windows 按键监听与 POSIX 整行读取共用的输入源。

    语义保持与原 _drain_interrupt 一致：只有 /p 前缀算打断。
    """

    def __init__(self, listener):
        self._listener = listener
        self.busy = BusyInput()
        listener.on_submit = self.busy.submit

    def take(self) -> str | None:
        return self._listener.take_line()

    def poll(self) -> bool:
        # consume_interrupt：只吃掉 /p 那一行，其他行原样留着
        return self.busy.stopped() or self._listener.consume_interrupt()

    def before_dispatch(self):
        return self.poll() or self.busy.restricted()

    def drain(self) -> None:
        while self._listener.take_line() is not None:
            pass


class QueueSource(InputSource):
    """第 3-4 步用：prompt_toolkit 应用把用户回车的内容 put 进来。

    ============ 与 ListenerSource 的语义差异 ============
    · 不再要求 /p 前缀 —— **任何非空行**都算打断
      （用户："按下回车，才打断并注入用户输入的内容"）
    · 输入内容要**保留**（用于注入），不能只返回 bool
    · /p 前缀仍然接受（兼容旧习惯），但注入时要剥掉

    ============ 为什么用 0.1 秒超时的 get ============
    照抄 Hermes cli.py:12430。blocking get 让长命令执行期间
    检查点能"边等边看"；0.1 秒保证打断延迟可接受。
    """

    def __init__(self, q: queue.Queue):
        self._q = q

    def take(self) -> str | None:
        try:
            return self._q.get_nowait()
        except queue.Empty:
            return None

    def poll(self) -> bool:
        """★ 注意：这里只探测不消费（与 ListenerSource 不同）。

        原因：队列里的内容**有用**（要注入给模型），
        不能像 /p 那样取走就丢。
        """
        try:
            self._q.queue[0]        # deque 首元素，只读
            return True
        except (IndexError, AttributeError):
            return not self._q.empty()

    def drain(self) -> None:
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                return


# ============ 打断指令的等价写法(2026-11-26 作者提出) ============
# 用户:"打断加入一个判断条件:'、p'也算。很多时候因为输入法问题我会误输入
#       顿号,这个误操作目前无法补救。"
#
# 中文输入法下敲 "/" 常常出不来,顿号"、"是同一键位的候选 —— 用户实际敲的是
# "、p"。既然意图明确(就是要打断),不该因为输入法差异惩罚用户。
# 同类易错写法一并接受:全角斜杠"／p"、全角顿号变体。
#
# 这是**唯一的判定入口**:以前 5 处各自 startswith("/p"),改一处漏一处
# (2026-11-11 就因为 peek/consume 两处不一致踩过幽灵 /p),现在统一在这里。
INTERRUPT_PREFIXES = ("/p", "、p", "／p", "＼p", "。p")


def is_interrupt(text: str) -> bool:
    """该行是不是打断指令(/p 或输入法误输的等价写法)。

    只认前缀,不认大小写以外的变体 —— 判据简单到一眼能验证。
    """
    s = (text or "").strip()
    return any(s.startswith(p) for p in INTERRUPT_PREFIXES)


def strip_prefix(line: str) -> str:
    """去掉打断前缀（如果用户还习惯敲的话）。"""
    s = (line or "").strip()
    for p in INTERRUPT_PREFIXES:
        if s.startswith(p):
            return s[len(p):].strip()
    return s
