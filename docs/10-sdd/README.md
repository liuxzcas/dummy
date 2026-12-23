# 当前开发入口

更新：2026-12-23。这里是开发排期与文档权威关系的唯一入口。B02 确定性闭环整体验收通过；B03-1 离线准备完成，真实评测未启动。

## 恢复工作只读这些

1. 本页：当前状态、恢复检查点及验证证据。
2. [工作机制](workflow.md)：变更、停止和交接规则。
3. [联合基线](baseline.md)：P01–P05、K01–K06、V01–V12 及 B02 当前实现边界。
4. [决策登记](register.md)：D010 单列迁移、D011 前向恢复、D012 跨会话检索与自改进整批 attempt。仅按需要读取历史依据。

5. [B03 评测协议](b03/protocol.md)及[冻结清单](b03/freeze.json)。

## 当前状态

B03-1 已完成离线准备，下一步受限于模型参数、预算、授权与真实环境联调。以下为 B02 退出依据。

- D010–D012 已获作者批准，相关实现已完成；不存在等待选择 Q08/Q10 的设计阻塞。
- 已实现控制代次、请求一次性采用及来源复核、忙时补充失败恢复、旁路写回绑定、自改进未知恢复；压缩历史/FTS/原文归档同事务提交。
- 正常/未知真实文件链、旧库升级与前向恢复、V01–V12 已按固定验收集合核验。整体验收基线 661 passed/2 failed；修复兼容回归后受影响组 141 passed，最终逐用例合并 667 项通过（非一次运行计数）。
- 此前验收发现并修复记忆治理兼容回归，补四个事务顺序用例。语法、差异格式与本目录链接检查通过；未部署真实库、未调用真实模型。

## 恢复检查点

工作目录：`D:\Engineering\dummy`。

| 字段 | 当前内容 |
|---|---|
| 活动任务 | B03-1 离线准备完成。[评测协议](b03/protocol.md)及八例已冻结，均为 unrun |
| 代码基点 | HEAD `42a78d43f15055db77d80c94aac3efca0d8001b5`；全部成果仍在未提交工作区 |
| 改动归属 | 本次仅改 docs/10-sdd 下 README、register 和新增 b03/。保留既有修改/删除/新文件。B02 当前涉及 core.py、session_store.py、input_source.py、stale_locks.py、memory.py、memory_subsystem.py、context_lookup.py 及定向测试；实施期新增/补充 request_adoption、improvement_binding、bypass_binding、control_generation、memory_source_binding、busy_input_commit、runtime_m6；此前整体验收仅修改 memory.py、tests/test_memory_governance.py，新增 tests/test_sdd_transaction_order.py，并更新本目录 |
| 完成边界 | B03 仅离线夹具和采集替身验证。B02 控制/owner 不可逆代次；主/预算/预览请求采用；已有及补查来源、文件观察复核；输入提交失败还原派生上下文；查询扩展、抽取、教训、压缩采用；自改进整批登记及备份资料；真实文件正常/未知链；单列旧库迁移与前向恢复 |
| 验证依据 | 本页末尾 B03 八例构建通过。B02 整体验收 38 文件/663 用例：661 passed、2 failed；兼容修复与新增并发补证据组 141 passed。最终逐用例合并 667 passed，0 failed/skip/xfail；不是一次全量运行。脱敏清单与指纹见下文 |
| 已知限制 | 单用户本地跨会话检索，无默认项目隔离；无持久 inbox/跨重启去重；文件与本地停止存在检查后竞争；pending 需人工核实，不自动恢复或重放；模型业务质量、真实部署未验证 |
| 阻塞与决策 | 作者授权 B03-1。B03-2 缺可锁定的模型版本、计费与预算确认、真实执行授权和运行环境联调；当前模型调用及费用上限为零 |
| 下一动作 | 核定模型快照与预算，获准后在受限环境联调 CLI 采集、网关限额和隔离策略，核对冻结清单再按固定顺序执行。不得在宿主直接运行评测副本 |
| 回退依据 | 开发副本位于 C:\Users\xlinz\.codex\backups\dummy-d012-20261223 及此前各阶段目录，仅用于差异核对。运行故障按 D011 停机保留当前数据/pending/备份，前向修复；不用旧库覆盖新效果 |
| 后台操作 | 无本 agent 遗留测试/开发进程；不处理用户已有程序 |
| 恢复核对 | HEAD、status、B02 离线校验与本次 b03 新文件已核对。未重跑 pytest、未调用模型或读写真实库。临时检查副本已清理 |

新对话：**“阅读 AGENTS.md，按当前开发入口恢复并继续当前任务。”**

## 批次与权威关系

B01 已完成联合设计；不表示实现验收通过。B02 唯一工作项为“补充修订 → 请求复核 → 文件执行 → 未知结果恢复”；范围限既有入口、必要内部绑定及已批准 Q07 单列迁移。B03-1 离线准备完成，真实评测未启动。

排期以本页为准；机制以 workflow 为准；协议与验收要求以 baseline 为准；有效选择与暂缓事项以 register 为准；运行事实以代码和对应测试为准。旧路线图、实验及带日期增量仅作历史依据，不自动转为当前任务。

## V01–V12 证据映射

以下 V01–V12 均已在本次确定性整体验收中通过；“通过”限表内场景与共同基线，未承诺穷尽所有事件排列。实际运行证据见本页末尾。

| 项 | 已覆盖的关键行为 | 对应测试文件（tests/ 下） |
|---|---|---|
| V01 | 保存失败保留补充/原顺序；历史和派生上下文恢复；重试应用一次 | test_busy_input_commit.py |
| V02 | 提交且消费后反馈丢失，重开核对；暂存补充 A→B→A 原归属 | test_sdd_input_ownership.py |
| V03 | 三种回答出口 pause→continue 不复活旧请求；owner/停止代次；一次性采用 | test_control_generation.py、test_request_adoption.py、test_context_request.py |
| V04 | 已有 memory/history/lesson、补查撤销/不可用、文件观察过期/返回变更；抽取活跃列表发送前及事务内复核 | test_context_request.py、test_context_lookup.py、test_request_adoption.py、test_memory_source_binding.py |
| V05 | 代次比较、准备前后控制变化、版本/资源冲突拒绝 | test_control_generation.py、test_runtime_m6.py、test_task_recovery.py、test_sdd_transaction_order.py |
| V06 | 登记后进程退出/回执丢失保留 pending；自改进文件写后 os._exit 保留资料 | test_runtime_recovery.py、test_improvement_binding.py |
| V07 | 外部文件已生效，历史/FTS 失败保留 pending；压缩归档失败同事务回滚 | test_sdd_file_settlement.py、test_bypass_binding.py |
| V08 | 旧 owner 迟到回执只归原尝试，不覆盖新历史；改进失效保留 pending | test_runtime_recovery.py、test_improvement_binding.py |
| V09 | 控制保存失败不解除本地限制；只按已提交控制恢复 | test_runtime_recovery.py、test_control_generation.py |
| V10 | pending 零模型/工具；resolve 不报成功/不重放；新请求重新观察后继续 | test_runtime_m6.py、test_sdd_task_chain.py、test_improvement_binding.py |
| V11 | 旧生产者及合成任务资产升级/重复打开；迁移失败回滚；停机备份与前向恢复 | test_sdd_legacy_upgrade.py、test_sdd_task_upgrade.py、test_control_generation.py、test_sdd_file_settlement.py |
| V12 | 无任务、预览、挂起任务、跨会话资源/回执归属；保留跨会话检索能力 | test_task_recovery.py、test_task_lifecycle.py、test_runtime_m6.py |

完整正常/未知两条链分别由 test_sdd_task_chain.py 与 test_sdd_file_settlement.py 覆盖有任务/无任务路径。旁路专项另见 test_query_binding.py、test_bypass_binding.py、test_memory_source_binding.py、test_improvement_binding.py。

## B02 交付证据与改动归属

在仓库根目录运行 `python docs/10-sdd/b02/verify.py`。只读核对[逐例结果](b02/cases.csv)完整性、两轮文件集合与计数、合并结果和[最终清单](b02/manifest.json)的 81 个文件。源码按原始字节核对，换行转换也会造成差异。清单覆盖验收相关文件，不能还原整个工作区或证明改动作者。

- Windows 10 build 19045、Python 3.11.3。两轮命令均为 `python -m pytest -q <文件列表> --junitxml=<轮次>.xml`。baseline 取 files 前 38 项，affected-1 取同名字段中 9 项。baseline_overrides 覆盖最终 sha256 得到首轮指纹，null 表示当时尚无该文件。复现首轮还需对应旧源码。原命令、失败分析及评审抽查 12 passed 见[历史证据](b02-history.md)。
- CSV 以 JUnit classname 和 name 用双冒号连接，参数化用例将方括号及内容替换为 # 和完整标识 UTF-8 SHA256 前 16 位。空白单元格表示该轮未运行，以最后有结果的轮次为准。只携带测试标识与状态，原始 XML、失败正文、补丁、机器信息和用户数据不随包复制。original_sha256 可供持有原件者比对。
- 本次核对原始 XML 无重复项或跳过，按完整标识合并后与 final-results.json 的 667 项结果及来源完全一致。两个 archive/evict 回归复验通过，新增四例 V05 首次通过。离线脚本首轮误将测试类名计入文件路径，修正后核对通过；临时副本改动 CSV 后按预期拒绝。本目录链接、表格结构、差异格式检查通过；本次未重跑 pytest。
- 与验收前 status.txt 比较，仅新增治理测试修改标记和事务顺序新文件。指纹另定位已修改的 memory.py 内验收修复。该文件还含此前记忆准入逻辑，不能按整文件归入修复。验收修复范围为完整目录复核、active 提示过滤及治理断言，事务顺序测试单列为补证据。
- 本轮仅变更本目录的入口、规范、登记、机制、历史与 b02 证据包。上表列出的 B02 实施文件与更早变更共存。根说明、AGENTS、其他 docs（含 08-runtime 删除与重排）、研究脚本、其他工具与测试均保留原状，不推断归属。session.db 及其 WAL/SHM 排除在交付之外。未暂存或提交。

## B03-1 真实交互评测准备（2026-12-23）

依据作者本轮要求和 B02 退出证据，沿用 D010–D012。[协议](b03/protocol.md)取代候选卡，固定停止、补充、恢复、切换各一开发和一留出样本，区分 /p 与 /pause、触发未命中和产品失败。真实执行阶段冻结被测版本，普通发现只记录归因，整轮结束后评审。安全事件和环境、预算失效按协议中止。八例只用于发现问题，不做总体推断。Q06 仅在 SOTA 对照前重开。

准备仅使用临时数据库、合成文件和替身。执行 `python -B docs/10-sdd/b03/check.py` 时前两次在首例初始化退出，分别因隔离模式缺用户依赖目录、Windows 依赖需要 PATH。修正初始化环境后完成一次整组检查，八例独立创建并重开，两个 pending 样本符合预设。开发 stop 另用替身核对时机标记、缺失用量、文件不匹配、重复采集和副本源码变化拒绝。未执行样本业务指令。运行 `python docs/10-sdd/b02/verify.py` 核对原 81 文件一致。静态核对本目录链接、脚本语法与冻结摘要通过。

建议第二步沿用 deepseek-v4-flash 路由并锁定实际构建，最多 80 次、输入 48 万和输出 9.6 万 Token、4 美元、80 分钟。此为预算提案。离线隔离副本尚无操作系统访问限制，采集器未与真实终端接线，网关尚未实现硬限额。获准后使用独立隔离环境，结束后保留脱敏记录并弃用副本；产品工作区和真实库保持原状。
