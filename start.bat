@echo off
rem ============================================================
rem  dummy 启动器
rem
rem  行为:
rem    · 有 Windows Terminal → 以管理员身份在其中运行
rem    · 没有 Windows Terminal → 就地以当前身份运行(cmd 窗口)
rem    · 已经是管理员 → 不再申请提权,直接跑(防递归)
rem
rem  为什么管理员要由 wt 承担:
rem    wt.exe 是 Store 应用别名,无法被"提权"一个正在运行的进程;
rem    必须让 wt 本身以管理员启动,它的子进程才继承管理员权限。
rem    实测(2026-12-07):提权后 python 仍是 C:\Program Files\Python311,
rem    import dotenv / git-bash 检测都正常。
rem
rem  为什么用 cmd /k:
rem    dummy 异常退出后窗口不会立刻消失,能看到 traceback。
rem ============================================================
setlocal
cd /d %~dp0

rem ---- 已是管理员?直接跑,避免无限递归 ----
net session >nul 2>&1
if %errorlevel%==0 goto :run

rem ---- 有 Windows Terminal?用它提权重开自己 ----
where wt.exe >nul 2>&1
if errorlevel 1 (
    echo [提示] 未检测到 Windows Terminal,以当前身份运行^(非管理员^)
    goto :run
)

echo [启动] 正在以管理员身份打开 Windows Terminal…
powershell -NoProfile -Command "Start-Process wt -ArgumentList '-d','\"%~dp0.\"','cmd','/k','\"%~f0\" elevated' -Verb RunAs"
exit /b

:run
rem ---- git-bash 检测(terminal 工具依赖 bash 执行)----
rem 已手动设置 DUMMY_BASH_PATH 时跳过检测
if not "%DUMMY_BASH_PATH%"=="" goto :launch
rem 常见安装位置(低优先级先检测,高优先级后覆盖)
if exist "%LOCALAPPDATA%\Programs\Git\bin\bash.exe" set "DUMMY_BASH_PATH=%LOCALAPPDATA%\Programs\Git\bin\bash.exe"
if exist "C:\Program Files (x86)\Git\bin\bash.exe" set "DUMMY_BASH_PATH=C:\Program Files (x86)\Git\bin\bash.exe"
if exist "C:\Program Files\Git\bin\bash.exe" set "DUMMY_BASH_PATH=C:\Program Files\Git\bin\bash.exe"

:launch
if "%DUMMY_BASH_PATH%"=="" echo [提示] 未检测到 git-bash,terminal 工具将回退 cmd(可安装 Git 或设置 DUMMY_BASH_PATH)
python main.py --autopilot --mode=b
