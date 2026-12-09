# 工具层超时：两种超时，别搞混

> 2026-12-09。起因：P0-5 修了 `ToolRegistry` 的一处超时失效，
> 发现项目里存在**两个层面**的超时机制，容易被当成同一件事。

---

## 一、两种超时分别是什么

| | terminal 工具超时 | ToolRegistry 超时 |
|---|---|---|
| 位置 | `tools/terminal.py` `_run_shell()` | `tools/registry.py` `_run_with_timeout()` |
| 管什么 | **一条 shell 命令**跑多久 | **任意工具的 handler** 跑多久 |
| 机制 | Popen + 自开线程 `read1()` 读管道 | `ThreadPoolExecutor(max_workers=1)` + `future.result(timeout=N)` |
| 超时后 | 杀整棵进程树，保留已产生的输出 | 放弃等待那个线程，返回超时错误给模型 |
| 文档 | `terminal-timeout-fix-plan.md`（完整诊断 + 实验） | 本文 |

`terminal` 工具的超时上限是 `MAX_TIMEOUT = 600` 秒。
`ToolRegistry` 的超时是每个工具注册时给的 `timeout` 参数。

**两者会叠加**：一次 `terminal` 调用里，registry 在外层等 `tool.timeout`，
`_run_shell` 在内层等自己的超时。正常配置下内层更短，所以先触发内层。

---

## 二、P0-5 修的那个 bug（2026-12-08）

### 症状

工具设 `timeout=2`，handler 里 `time.sleep(30)`：

```
返回: [ToolDispatch] hang 执行异常: TimeoutError: 工具 'hang' 执行超时(2 秒)
实际耗时 30.0s          ← 等了 30 秒
```

**超时只改变了返回的错误文案，没有真正缩短等待。**

### 根因

```python
with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
    future = executor.submit(tool.handler, **arguments)
    return future.result(timeout=tool.timeout)
```

`with` 退出时执行 `shutdown(wait=True)` —— 它会等所有线程真正结束。
超时分支抛了 `TimeoutError` 之后，`with` 块在退出时又把时间等回去了。

对 `terminal` 这种可能卡在网络/大文件上的工具，用户仍然要等满
工具自己的最大时长（最长 600 秒）。

### 修法

不用 `with`，手动管理 executor，用标志位区分两条出口：

```python
executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
future = executor.submit(tool.handler, **arguments)
timed_out = False
try:
    return future.result(timeout=tool.timeout)
except concurrent.futures.TimeoutError:
    timed_out = True
    raise TimeoutError(f"工具 '{tool.name}' 执行超时（{tool.timeout} 秒）")
except InterruptSignal:
    raise                       # /p 打断必须原样穿透(2026-11-11 的约束)
finally:
    # 超时 → 不等卡住的线程;其余情况线程已结束,正常回收
    executor.shutdown(wait=not timed_out, cancel_futures=timed_out)
```

**为什么用 `finally` + 标志位而不是三条分支各调一次 `shutdown`**：
单出口。将来加一个 `except` 分支不会漏掉清理。

### 代价（有意接受）

卡住的工具线程会残留在后台直到进程结束。
理由：工具本身已经失控，继续占用一个线程不会比卡住整个对话更糟。
`terminal` 有自己的进程树强杀，不受这里影响。

### 不变量

`InterruptSignal` 必须穿透 —— 见代码注释。如果被 `dispatch` 的
`except Exception` 兜成一条"执行异常"字符串，**打断就变成了"工具报错"，
模型会继续跑，loop 停不下来**（2026-11-11 实测踩过）。

---

## 三、验证

```python
# tests/test_terminal_timeout.py::test_registry_timeout_does_not_wait_on_hung_thread
release = threading.Event()
reg.register(name="hang", parameters={},
             handler=lambda: (release.wait(timeout=3.0), "done")[1],
             timeout=0.05)
t0 = time.time()
out = reg.dispatch("hang", {})
assert "超时" in out
assert time.time() - t0 < 0.5      # 修前是 3 秒(等 Event 超时)
```

用 `threading.Event` 而不是 `sleep`：耗时可压到 0.05 秒，且可控释放、
不留僵尸线程。

**这条测试打了 `@pytest.mark.timing`** —— 它断言真实耗时，与
`pytest-xdist` 并行不兼容（多 worker 抢 CPU 会让耗时断言假失败）。
并行时必须排除，见 `pytest.ini` 的说明。
