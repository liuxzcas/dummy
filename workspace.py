"""garage —— dummy 的临时工作区。

============ 为什么需要它(2026-11-02 作者提出) ============
用户原话:"所有为了干活而生成的临时程序、临时脚本、临时文件
(除非是用户指定要求的)都放在一个固定的路径下运行或修改,
这样方便管理和清理。"

目标两条:
  ① 临时产物集中放 —— 好找、好清
  ② 有了这个约定,危险操作黑名单可以放宽(写 garage 内不算危险)

============ 为什么叫 garage 而不是 base_ws ============
base_ws/ 是用户**私人工作区**(机电2502 那些 docx 和备份),
明确要求"绝不进 repo"。临时产物混进去会很危险 ——
清理时可能误删私人文件。所以另开一个 garage/,两者职责分开:

    base_ws/  用户的, dummy 不碰, 永不清理
    garage/   dummy 的, 可随时清, 内容不入库

============ 相对路径的落点(用户 2026-11-02 定) ============
    write_file("foo.py")        → garage/foo.py      (相对路径进 garage)
    write_file("D:/x/foo.py")   → D:/x/foo.py        (绝对路径不动)
    terminal("python foo.py")   → 子进程 cwd = garage

这样模型干活产生的文件默认都归到一处,而"交付物"用绝对路径写。

============ 清理(用户选 b:手动) ============
不自动清 —— 每轮结束就删可能删掉模型还要用的中间文件。
提供 /workspace clean 命令手动清。
"""
import os

# garage 目录(本文件所在目录下的 garage/)
GARAGE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "garage")

# 计划文件:模型统一写 _plan.md,解析时重定向到会话专属文件(见 resolve)
PLAN_SHARED = "_plan.md"
PLAN_PREFIX = "_plan_"
_plan_sid: str | None = None
_task_id: str | None = None


def set_plan_session(session_id: str | None, task_id: str | None = None) -> None:
    """由 DummyAgent 在会话建立/恢复时调用,决定 _plan.md 落到哪个文件。"""
    global _plan_sid, _task_id
    _plan_sid = task_id or session_id
    _task_id = task_id


def active_dir() -> str:
    """Relative file targets and the initial terminal directory follow the foreground task."""
    root = ensure()
    if _task_id:
        root = os.path.join(root, "_tasks", _task_id)
        os.makedirs(root, exist_ok=True)
    return root


def active_task_id():
    return _task_id


def _plan_session_id() -> str | None:
    return _plan_sid


def ensure() -> str:
    """确保 garage 目录存在,返回其绝对路径。"""
    os.makedirs(GARAGE_DIR, exist_ok=True)
    return GARAGE_DIR


def resolve(path: str) -> str:
    """把工具收到的路径解析成绝对路径:相对路径一律落到 garage 下。

    ============ 为什么不用 os.getcwd()(2026-11-02) ============
    原来是 `os.path.abspath(path)` —— 相对路径跟着进程 cwd 走。
    但 dummy 可能从任意目录启动(启动器、沙箱、脚本),
    cwd 不一定等于项目根,模型写的 "foo.py" 会落到意想不到的地方。
    固定到 garage 后行为可预测:相对路径 = garage 里的文件。

    ============ 相对路径 ``_plan.md`` 重定向到会话专属文件(2026-12-01) ============
    prompt 让模型"计划写 garage/_plan.md",但固定的共享文件名会让
    上一个会话的计划被这个会话读到(实测踩到:12-01 的会话回显了
    11-26 那份"做 17 份 html"的计划,与当期任务毫无关系)。

    让模型自己拼会话 id 不可靠(它根本不知道 id),所以在**唯一的路径
    解析入口**做重定向:模型照旧写 `_plan.md`,落到 `_plan_<sid8>.md`。
    绝对路径不受影响(模型显式指定就不改)。
    """
    if not path:
        return path
    if os.path.isabs(path):
        return os.path.abspath(path)
    # ============ 计划文件重定向(2026-12-01 起,2026-12-02 放宽) ============
    # 模型写的计划可能带子目录(实测日志 conversation_20261202_211215.json #80
    # 写的是 `cw/_plan.md`,因为它把模板副本放在 garage/cw 下,计划也跟着放)。
    # 原来只认恰好等于 "_plan.md" 的路径 —— 于是那次计划落到了共享名,
    # 没有按会话隔离,检查点也读不到。
    #
    # 现在:只要**文件名部分**是 _plan.md,无论放在哪个子目录,都重定向到
    # 会话专属文件(仍留在原目录下,不打乱模型的目录结构)。
    head, tail = os.path.split(os.path.normpath(path))
    if os.path.normcase(tail) == os.path.normcase(PLAN_SHARED):
        sid = _plan_session_id()
        if sid:
            name = f"{PLAN_PREFIX}{str(sid)[:8]}.md"
            return os.path.join(active_dir(), head, name) if head else os.path.join(active_dir(), name)
    return os.path.join(active_dir(), path)


def is_inside_garage(path: str) -> bool:
    """判断一个(已解析的)绝对路径是否在 garage 里。"""
    root = os.path.abspath(GARAGE_DIR)
    target = os.path.abspath(path)
    return target == root or target.startswith(root + os.sep)


def clean() -> tuple[int, int]:
    """清空 garage(保留目录本身和 .gitkeep)。返回 (删除的文件数, 释放字节数)。"""
    import shutil

    root = active_dir() if _task_id else GARAGE_DIR
    os.makedirs(root, exist_ok=True)
    files = 0
    size = 0
    for name in os.listdir(root):
        if name == ".gitkeep" or (not _task_id and os.path.normcase(name) == "_tasks"):
            continue
        full = os.path.join(root, name)
        try:
            if os.path.isdir(full):
                for dirpath, _dirnames, filenames in os.walk(full):
                    for f in filenames:
                        try:
                            size += os.path.getsize(os.path.join(dirpath, f))
                            files += 1
                        except OSError:
                            pass
                shutil.rmtree(full)
            else:
                size += os.path.getsize(full)
                files += 1
                os.remove(full)
        except OSError:
            pass
    return files, size


def listing() -> list[tuple[str, int]]:
    """列出 garage 里的内容,返回 [(相对名, 字节数), ...](目录递归统计)。"""
    root = active_dir() if _task_id else GARAGE_DIR
    os.makedirs(root, exist_ok=True)
    out = []
    for name in sorted(os.listdir(root)):
        if name == ".gitkeep" or (not _task_id and os.path.normcase(name) == "_tasks"):
            continue
        full = os.path.join(root, name)
        if os.path.isdir(full):
            total = 0
            for dirpath, _d, filenames in os.walk(full):
                for f in filenames:
                    try:
                        total += os.path.getsize(os.path.join(dirpath, f))
                    except OSError:
                        pass
            out.append((name + "/", total))
        else:
            try:
                out.append((name, os.path.getsize(full)))
            except OSError:
                out.append((name, 0))
    return out

# ============================================================
# 项目根与路径归属判定(2026-12-12)
# ============================================================
# ============ 项目根必须由模块位置推导,不能取 cwd、更不能写死 ============
# 要求:同一个仓库 clone 到任何机器、任何路径都要能正确判断"这个文件是不是
# 项目里的文件"。所以根目录只能从**本文件自己的位置**推导 ——
# __file__ 是这个模块被加载时 Python 给出的真实路径,天然跟着安装走。
#
# 三种错误做法(都实测过):
#   ① os.getcwd()            —— dummy 从任意目录启动时,根就变了。
#                               从 D:\ 启动,整个 D 盘都算"项目内"。
#   ② 写死 "D:/Engineering/dummy" —— 换机器、换目录直接失效。
#   ③ 纯字符串 startswith    —— D:\Engineering\dummy_old 会被判成
#                               D:\Engineering\dummy 的子路径(实测)。
#                               只要目录名以 dummy 开头,兄弟/备份/带版本号
#                               的目录全部误判为项目内,绕过写入确认。
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


def is_inside_project(path: str) -> bool:
    """判断一个绝对路径是否真的在项目目录内(**不含**同前缀的兄弟目录)。

    ============ 为什么不用 startswith(2026-12-12 实测) ============
    原实现: full_path.startswith(project_root)
    实测 7 条路径,5 条误判:

        D:\\Engineering\\dummy\\core.py          True   True    项目内
        D:\\Engineering\\dummy_old\\x.txt        True   False   <<< 误判
        D:\\Engineering\\dummy2\\y.txt           True   False   <<< 误判
        D:\\Engineering\\dummy-backup\\z.txt     True   False   <<< 误判
        D:\\Engineering\\dummyX\\b.txt           True   False   <<< 误判
        D:\\Engineering\\other\\a.txt            False  False   项目外

    后果: 写到项目外的兄弟目录时**跳过确认直接写**,新建文件时连 diff 都没有。
    这不是构造场景 —— 本机工作区旁边就有 dummy.worktrees。

    ============ 修法两种,这里用后者 ============
    ① pathlib: Path(p).is_relative_to(ROOT)      (需 Python >= 3.9)
    ② 规范化后比公共前缀再补分隔符: 与 is_inside_garage 同一套写法
    选 ② 的原因: 本文件已经用这个模式判断 garage,两处保持一致;
    而且它不需要 Python 3.9(项目虽然跑 3.11,但工具层尽量少依赖新语法)。

    ============ 实测覆盖的边界 ============
        - 大小写不同(盘符小写)       -> True   正确
        - 正斜杠/反斜杠混用            -> True   正确
        - 跨盘符(E:\\ vs D:\\)        -> False  正确(不抛异常)
        - 相对路径                    -> **False 正确,见下**
        - 指向项目根目录本身          -> True   正确

    ============ 为什么相对路径直接判 False(2026-12-12) ============
    os.path.abspath("a.py") 会按 **当前 cwd** 解析 —— 在项目目录下跑就变
    <root>/a.py,判成项目内;在别处跑又判成项目外。同一个入参两种答案,
    正是这个函数要消灭的不确定性,所以相对路径一律不认。

    调用方(write_file)传进来的 full_path 已经过 workspace.resolve(),
    必然是绝对路径;这条防御只影响误用,不影响正常流程。
    """
    if not path:
        return False
    # 相对路径不解析(cwd 不是判据),直接判外
    if not os.path.isabs(path):
        return False
    root = os.path.normcase(os.path.abspath(PROJECT_ROOT))
    target = os.path.normcase(os.path.abspath(path))
    # 等于根本身,或者以 "根 + 分隔符" 开头 —— 后者是堵住 dummy_old 的关键
    return target == root or target.startswith(root + os.sep)

