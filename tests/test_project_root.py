"""
tests/test_project_root.py — 项目根判定与路径归属(2026-12-12)

============ 为什么需要这个文件 ============
`write_file` 原来用两行判断"这个文件在不在项目里":

    project_root = os.path.abspath(os.getcwd())
    in_project   = full_path.startswith(project_root)

两个都是错的,而且是安全相关的错(判成项目内 = 跳过写入确认)。

① cwd 当根:从 D:\\ 启动时整个 D 盘都算项目内;从别的目录启动时
   真项目文件反而算项目外。同一份代码,行为跟着启动位置变。

② 纯字符串前缀:D:\\Engineering\\dummy_old\\x.txt 以
   D:\\Engineering\\dummy 开头,于是被判成项目内。实测 7 条路径 5 条误判:
       dummy_old / dummy2 / dummy-backup / dummyX  全部误判
   后果是写到项目外的兄弟目录时**跳过确认直接写**,新建文件连 diff
   确认都没有。这不是构造场景 —— 本机工作区旁边就有 dummy.worktrees。

============ 修法 ============
根改由 workspace.PROJECT_ROOT 给出(从 __file__ 推导,跟着安装走,
不随 cwd 变、不写死路径);归属判定补分隔符比较,与 is_inside_garage
用同一套逻辑。

============ 本文件锁什么 ============
1. 项目根不依赖 cwd —— 换启动目录,根不变
2. 同前缀兄弟目录不算项目内 —— 这才是原来那个 bug
3. 各种路径写法(大小写/斜杠/跨盘符)判定正确
4. write_file 确实用了新判定,不再有 startswith
"""

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import workspace  # noqa: E402


class TestProjectRootIsLocationIndependent:
    """项目根必须由模块位置决定,不能随启动目录变。"""

    def test_root_points_at_repo_dir(self):
        """根 = 本仓库目录,且 workspace.py 确实在里面。"""
        assert os.path.isfile(os.path.join(workspace.PROJECT_ROOT, "workspace.py"))
        assert os.path.isfile(os.path.join(workspace.PROJECT_ROOT, "core.py"))

    def test_root_does_not_follow_cwd(self, tmp_path):
        """**核心断言**:换 cwd,根不变。

        旧实现取 os.getcwd(),这条会挂 —— 在 tmp_path 下根会变成 tmp_path。
        """
        before = workspace.PROJECT_ROOT
        old = os.getcwd()
        try:
            os.chdir(str(tmp_path))
            assert workspace.PROJECT_ROOT == before, \
                f"项目根跟着 cwd 变了: {before} -> {workspace.PROJECT_ROOT}"
        finally:
            os.chdir(old)

    def test_subprocess_from_other_cwd(self, tmp_path):
        """另起进程、在别的目录启动,根仍然正确。

        比 chdir 更严格:PROJECT_ROOT 是模块导入时算的,chdir 之后不变
        可能只是因为算过了;换进程才是真实场景(启动器/沙箱)。
        """
        code = (
            "import sys; sys.path.insert(0, r'%s');"
            "import workspace; print(workspace.PROJECT_ROOT)"
        ) % workspace.PROJECT_ROOT
        r = subprocess.run([sys.executable, "-c", code],
                           capture_output=True, text=True, cwd=str(tmp_path))
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == workspace.PROJECT_ROOT


class TestIsInsideProject:
    """归属判定必须区分"真子路径"和"同前缀的兄弟目录"。"""

    @pytest.mark.parametrize("rel,expect", [
        ("core.py", True),
        ("tools/terminal.py", True),
        ("garage/x.txt", True),
        ("docs/README.md", True),
    ])
    def test_really_inside(self, rel, expect):
        assert workspace.is_inside_project(os.path.join(workspace.PROJECT_ROOT, *rel.split("/"))) is expect

    @pytest.mark.parametrize("suffix", ["_old", "2", "-backup", "X", ".worktrees", "_v2"])
    def test_sibling_with_same_prefix_is_outside(self, suffix):
        """**这是原 bug 的核心断言**。

        旧实现 full_path.startswith(root) 对这些全部返回 True,
        于是写到兄弟目录不弹确认、直接落盘。
        """
        sibling = workspace.PROJECT_ROOT + suffix + os.sep + "x.txt"
        assert workspace.is_inside_project(sibling) is False, \
            f"同前缀兄弟目录被误判为项目内: {sibling}"

    def test_unrelated_dir_is_outside(self):
        other = os.path.join(os.path.dirname(workspace.PROJECT_ROOT), "some-other-dir", "a.txt")
        assert workspace.is_inside_project(other) is False

    def test_cross_drive_is_outside(self):
        """跨盘符不能抛异常,要返回 False。"""
        assert workspace.is_inside_project("E:\\other\\a.py") is False

    def test_root_itself_is_inside(self):
        assert workspace.is_inside_project(workspace.PROJECT_ROOT) is True

    def test_empty_and_relative_safe(self):
        """空串/相对路径不崩(调用方传的已是绝对路径)。"""
        assert workspace.is_inside_project("") is False
        assert workspace.is_inside_project("a.py") is False

    def test_case_and_slash_insensitive(self):
        """Windows 下大小写、正反斜杠都应认作同一路径。"""
        p = os.path.join(workspace.PROJECT_ROOT, "core.py")
        assert workspace.is_inside_project(p.lower()) is True
        assert workspace.is_inside_project(p.replace("\\", "/")) is True


class TestWriteFileUsesNewCheck:
    """write_file 必须用新判定,不能再有 startswith / getcwd。"""

    def test_no_startswith_on_project_root(self):
        """不能有"对 project_root 做字符串前缀"的代码(注释里提到不算)。

        用 ast 看去掉注释后的真实代码,避免"注释里写了这个词"误报 ——
        第一版就是因为修复注释里引用了旧写法而误判。
        """
        import ast
        import inspect
        import tools.write_file as wf

        src = inspect.getsource(wf)
        tree = ast.parse(src)

        offenders = []
        for node in ast.walk(tree):
            # 找 xxx.startswith(...) 调用
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if not (isinstance(f, ast.Attribute) and f.attr == "startswith"):
                continue
            # 参数里出现 project_root / PROJECT_ROOT 才算
            for arg in node.args:
                name = getattr(arg, "id", None) or getattr(arg, "attr", None)
                if name and "project_root" in name.lower():
                    offenders.append(ast.dump(node)[:120])

        assert not offenders, f"write_file 仍在用字符串前缀判定项目归属: {offenders}"

    def test_no_getcwd_as_project_root(self):
        """不能把 cwd 当项目根(注释里提到不算)。"""
        import ast
        import inspect
        import tools.write_file as wf

        tree = ast.parse(inspect.getsource(wf))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr == "getcwd":
                raise AssertionError("write_file 里还在调 os.getcwd() 当项目根")

    def test_uses_workspace_helpers(self):
        import inspect
        import tools.write_file as wf
        src = inspect.getsource(wf)
        assert "workspace.is_inside_project" in src
        assert "workspace.PROJECT_ROOT" in src
