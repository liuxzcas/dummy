# B02 历史证据（截至 2026-12-23）

以下为收敛前的评审、实施和验证记录，保留当时判断。任务状态见[入口](README.md)，契约见[联合基线](baseline.md)。

评审证据：既有定向组复跑 94 passed、3 xfailed；另以 ScriptedLLM 在模型返回前通过 set_control 依次 pause/continue，旧回答仍被采用。该隔离实验失败，证明存储控制入口下的协议缺口，不声称复现普通 CLI 的完整操作路径。临时用例已删除，B02 恢复时应将该行为加入正式 V03 回归。

### 验收与实施预算

沿用现有矩阵：V03 加暂停→继续、owner 往返、三个回答出口、旁路采用分类；V05 加状态更新与准备事务两种顺序及重复控制；V09 加事务失败不改变代次、保存失败继续限制；V11 加旧库两次打开、迁移失败、D011 停机保留与前向恢复、pending 保留；V01 派生上下文一致性仍须补齐。

零真实模型调用、零真实数据库操作。批准后先用临时库和 ScriptedLLM 固定反例；一次定向基线和最多两轮相关验证。预算耗尽不等于验收通过；有未解决契约冲突就停止实施并报告。Q07 设计决定已经确认，B02 仅放宽为这一列及配套检查；B02 全部退出条件仍按原矩阵与完整闭环，不能被 Q07 单项通过代替。

## B02 实现增量状态

2026-12-22：V01 已通过真实历史事务失败注入验证（有任务/无任务）。BusyInput.take_notes 保留一批未确认输入，settle_notes(saved=True) 只在提交成功后调用；失败或 finish 将该批按原序号放回原 inbox。core 在补充应用异常时恢复修改前的内存历史。此保证限进程内，未改变持久接受点或崩溃耐久性。

主请求新增发送前/返回后控制状态复核；构建中或返回时持久暂停的两个用例通过。尚无统一 RequestEnvelope，其他请求出口与来源撤销的返回边界仍待完成，不将此局部实现标为 P02 全部实现。实际命令、结果、剩余验证及回退文件位置见开发入口。


### Q07 当前实现与剩余边界

2026-12-22：sessions.control_generation 通过独立 BEGIN IMMEDIATE 迁移段幂等补列；set_control、锁获取/释放原子递增，stale_locks 复用释放入口；非法代次或整数耗尽拒绝变化。runtime_snapshot 返回代次，prepare_attempt 可比较捕获的 expected_generation。现有直接本地登记调用允许省略该参数，含义是事务内取得当前资格，不代表已有模型请求有效；模型派发路径从请求绑定传入，不能用新快照替换旧绑定。

core 主请求、预算收尾、预览收尾及扣留回答出口检查控制代次；工具登记/执行边界保留同一绑定。BusyInput 另维护进程内停止代次，redirect 不复活旧请求。未新增持久 RequestEnvelope 或 input_id。

旁路分类已静态定位：memory.expand_query 为候选检索；memory.extract_from_history 内部落库；lessons.generate_lesson 产出候选、core 写回；compressor 摘要在 core 采用；self_improve 为显式代码改进。它们尚未完成 K04 的一致绑定及写回验收，不能宣称所有模型出口已受保护。来源撤销仍按 V04 待验，不由控制代次替代。

旧库验证覆盖补列、重复打开不重置以及 pending 保留；尚未验证迁移失败注入、完整真实文件闭环和保留兼容补丁的回退候选。本轮结束于两轮定向验证预算，下一轮先围绕上述缺口限定范围。

### K04 教训与摘要采用增量

2026-12-22：core 的纠正/工具错误教训与压缩采用捕获 session、turn、控制/停止代次、owner、task_ref 和已有来源引用，调用前与采用前复核；失效丢弃候选。压缩器接收历史副本，避免失效候选先污染内存。15 个新场景及相关回归共 107 passed，详见开发入口。此为采用边界检查，不是控制变化与持久写回的原子事务保证；记忆抽取内部写回、查询扩展、显式自改进及完整来源边界仍未完成。

### K04 记忆抽取写回增量

2026-12-22：运行时经 ingest 透传只读 adoption_guard，extract_from_history 调用前及取得 memory_transaction 写锁后复核，失效返回零写入并记录 binding_invalidated 候选决定。复核在首次写入前，持久控制变更不能穿越该写事务；本地停止仍存在跨锁窗口。独立非运行时调用保留可选参数兼容。已有记忆列表本身的版本变化、查询扩展、自改进及其他旁路原子写回仍待验收。104 项定向测试通过，命令及范围见开发入口。

### K04 抽取已有列表复核增量

2026-12-22：extract_from_history 捕获 list_memories 返回的内容、版本、状态及成员集合，在 memory_transaction 内使用同一连接重新读取比较；忽略 hits 与时间戳，变化拒绝整批，读取失败不写入。新增八例与相关回归共 112 passed，实际命令见开发入口。此实现仅覆盖采用前列表复核，不宣称来源发送前撤销、生命周期往返、证据集合版本及所有旁路已完成；不修改现有选材或持久 schema。

### K04 查询扩展增量

2026-12-22：core 活跃轮次经门面向历史检索透传绑定 guard，在 expand_query 前后校验，失效不使用扩展词搜索。core 采用召回结果前再次校验；门面提供空候选及 source_error/binding_invalidated 缺口结果，避免把失效当空命中。独立无轮次 recall 保留原有行为。新增 12 例及相关回归最终 159 passed，范围和失败修正见开发入口。显式自改进及剩余来源/原子写回边界未完成。

### K04 显式自改进采用增量

2026-12-22：run_improvement 绑定原 session/控制代次/owner/task/本地停止，在提案返回、批准后、每个文件开始前、内容生成返回及验证后复核。失效停止后续采用，原动作已写文件恢复原备份；生成阶段未写文件不执行回退。备份恢复成功不再追加 git checkout。新增八例及回归共 57 passed，范围见开发入口。文件并发冲突、异常恢复和持久 attempt/崩溃恢复未完成，不宣称自改进整体验收。

### 自改进异常恢复增量

2026-12-22：文件应用阶段的验证/绑定异常触发整批回退，回退逐文件尝试并收集失败。恢复失败返回 recovery_failed 及原会话、备份路径，清理阶段保留失败备份；备份名独立，不覆盖残留备份。验证组 29 passed，细化绑定异常注入后 3 passed。文件并发修改、进程硬中断及持久恢复仍未验收，详见当前入口。

### 自改进已发生文件冲突检查

2026-12-22：生成前后、验证后、回退前比较字节内容；内容生成不再覆盖已知变化，回退只恢复仍匹配本次写入的文件，否则保留备份并报告 recovery_failed。32 项定向测试通过，含三个外部编辑场景。此为边界复核，不提供文件系统原子比较写入；检查后竞争、文件身份/符号链接及崩溃恢复仍待定界验收。

### 当前验收收敛

V01–V12 退出要求保持不变；不因连续局部测试通过扩大完成声明。自改进持久恢复登记为 register Q08，暂停继续细分该支线，不自行排除验收。P03 的检查后在途竞争边界保持有效。下一验证为 V07 实际文件效果与历史/FTS 失败联合断言，再推进正常/未知完整链与 V11。最新证据和未运行断言见当前入口。

### V07 与无任务真实文件恢复链证据

2026-12-22：V07 修正后通过；正常提交及文件效果产生后历史/FTS 提交失败两条链通过真实 chat、write_file、read_file 和 SessionStore。恢复后的 pending 零模型/工具，重复 resolve 不重放，明确新请求重新读取后继续写入并结算。定向组 40 passed、3 xfailed，见当前入口。覆盖无显式任务路径，任务补充修订完整链、旧库/回退候选和 Q08 仍未验收。

### 任务补充修订正常/未知联合链证据

2026-12-22：tests/test_sdd_task_chain.py 两例覆盖忙时补充、持久修订、旧回答丢弃、新请求携带补充、真实文件读取/写入、正常结算或生效后回执丢失、原任务修订 attempt、新 owner 恢复、resolve 不重放与明确新请求续做。定向组 40 passed。采用既有 autopilot，故障为受控异常，不替代硬崩溃/人工批准全部路径；V02 剩余窗口、V11、Q08 及来源/旁路缺口仍按当前入口待验收。

### V11 旧生产者局部证据

2026-12-22：固定 Git 基点 42a78d43 的存储模块创建临时旧库，当前代码升级两次，正常结算/pending 两种资产保留及控制代次拒绝通过；定向组最终 12 passed。旧模块复用当前 text_tokenize，不作为完整旧版候选。基点没有任务资产，未覆盖任务表迁移与候选执行往返。Q07 补丁本身不能替代后续来源/旁路安全修复；执行回退仍未获验收，见当前入口。

### V11 合成任务资产迁移证据

2026-12-22：临时库通过当前 API 生成前台/挂起任务、修订、预览及真实文件观察后删除代次列；正常结算/pending 两类样本升级和重复打开均逐表保留任务、观察、历史与 attempt，新 owner 接管保留限制。定向组 14 passed，见入口。此为合成 schema 兼容测试，非历史任务版本执行往返。V11 执行回退候选仍未定义/验收。

### D011 前向恢复证据

2026-12-23：作者选择 Q09-A，旧版执行降级候选要求已替换。真实文件提交失败路径补暂停、一致备份、重开保留暂停/pending、continue 不放行未知尝试、resolve 不重放及新请求继续。联合组 9 passed，详见入口。这是临时库受控故障验证，不等同真实部署或硬崩溃恢复；Q08 及 V02/来源/旁路剩余缺口不自动关闭。

### V02 输入接受与切换归属证据

2026-12-23：tests/test_sdd_input_ownership.py 验证补充提交且消费后反馈异常，重开保留任务修订与单次历史；停止暂存补充经 A→B→A 隔离，原任务明确投递。联合组 19 passed。注入点不涵盖提交与内存消费间硬中断，暂存切换限同进程；不新增持久 inbox、不按正文去重，P01 接受点不变。

### V04 补查返回复核

2026-12-23：实际进入请求的 lookup 缓存绑定被捕获并在状态复核时重验，撤销/来源不可用阻止旧答复采用。90 项定向测试通过，范围见入口。Q10/Q08 的定界提案未批准，不据此改写既有可见性或持久恢复契约。

## 实际验证记录

以下是整体验收前的实施期记录，均使用临时库/文件、假模型。后续统一验收见页末；真实数据库未迁移。各组计数不可相加。

| 范围 | 实际命令（统一前缀 `python -m pytest -q`，路径均在 tests/） | 结果 |
|---|---|---|
| D012 契约与整批恢复 | test_improvement_binding.py test_self_improve.py test_runtime_m6.py test_memory_source_binding.py test_control_generation.py | 72 passed，60.00 秒 |
| 请求一次性采用与文件来源 | test_request_adoption.py test_context_request.py test_context_lookup.py test_control_generation.py test_sdd_task_chain.py test_task_recovery.py | 116 passed，29.02 秒 |
| 旁路提交边界 | test_bypass_binding.py test_lessons.py test_compression.py test_memory.py test_memory_source_binding.py test_improvement_binding.py | 149 passed，47.48 秒 |
| 最新压缩事务/硬退出/迁移故障 | test_bypass_binding.py test_compression.py test_control_generation.py test_memory_source_binding.py test_improvement_binding.py | 94 passed，43.04 秒 |
| 最新历史提交影响回归 | test_runtime_recovery.py test_runtime_m6.py test_busy_input_commit.py test_sdd_input_ownership.py test_sdd_task_chain.py test_sdd_file_settlement.py | 53 passed，20.89 秒 |
| 查询扩展（此前） | test_query_binding.py test_memory.py test_memory_subsystem.py test_memory_decoupling.py test_context_request.py test_context_lookup.py test_bypass_binding.py | 159 passed，28.62 秒 |
| 旧库/任务资产（此前） | test_sdd_task_upgrade.py test_sdd_legacy_upgrade.py test_control_generation.py | 14 passed，5.07 秒 |
| D011 前向恢复（此前） | test_sdd_file_settlement.py test_sdd_task_chain.py test_sdd_legacy_upgrade.py test_sdd_task_upgrade.py | 9 passed，4.04 秒 |

失败与修正：D012 首轮五项旧备份清理预期按已批准 pending 策略修正；请求组首轮发现旧文件正文仍在派生复核提示，修复后通过。收尾先跑 improvement_binding/busy_input_commit/sdd_input_ownership/request_adoption/sdd_task_chain 得到 29 passed、1 failed（Windows 子进程输出编码）；最终事务组首轮 92 passed、2 failed（该编码及迁移测试 staticmethod 调用错误），修正夹具后第二轮全部通过。没有将失败隐藏为 xfail。旧三项 xfail 已按 D012 修正/修复。

每个实施组预算最多两轮定向测试、零真实模型；最后一组仅验证 save_history 新参数及归档事务的受影响调用路径。此前一个测试句柄失效未取到结果，没有计为通过。详细历史实现增量见 baseline，现行状态以本页为准。

静态核对：重新搜索生产代码的模型调用与 sessions 控制/owner 写入，相关入口均落入既有绑定/原子变化路径；`git diff --check`、修改文件 AST 解析、docs/10-sdd 四份文档相对链接检查通过。此为静态核对，不替代动态整体验收。

## 阶段停止边界

作者已在此前停止点明确授权整体验收，本次已完成。当前停在 B02 交付后；不启动 B03、不提交混合工作区、不部署真实库。恢复时先核对检查点与最终指纹，不重跑已通过项或重新启动历史计划。

## B02 整体验收执行（2026-12-23）

作者已明确授权开始整体验收。固定清单与源码 SHA256：`C:\Users\xlinz\.codex\backups\dummy-b02-acceptance-20261223\manifest.json`；包含 38 个测试文件。一次统一基线，修复后最多两轮受影响验证；零付费模型，临时库/文件。逐项核对 V01–V12，失败或证据不足保持未验收；不启动 B03 或部署真实库。

命令：`python -m pytest -q tests/test_busy_input_commit.py tests/test_sdd_input_ownership.py tests/test_control_generation.py tests/test_request_adoption.py tests/test_context_request.py tests/test_context_lookup.py tests/test_memory_source_binding.py tests/test_runtime_recovery.py tests/test_runtime_m6.py tests/test_task_recovery.py tests/test_task_lifecycle.py tests/test_task_goal.py tests/test_task_switch.py tests/test_sdd_file_settlement.py tests/test_sdd_task_chain.py tests/test_sdd_legacy_upgrade.py tests/test_sdd_task_upgrade.py tests/test_query_binding.py tests/test_bypass_binding.py tests/test_improvement_binding.py tests/test_self_improve.py tests/test_compression.py tests/test_lessons.py tests/test_memory.py tests/test_memory_subsystem.py tests/test_memory_decoupling.py tests/test_memory_source.py tests/test_memory_governance.py tests/test_stale_locks.py tests/test_input_source.py tests/test_input_layer.py tests/test_stop_context_hold.py tests/test_task_evidence.py tests/test_read_file_encoding.py tests/test_write_file_encoding.py tests/test_edit_file.py tests/test_fts_incremental.py tests/test_new_file_confirmation.py --junitxml=C:/Users/xlinz/.codex/backups/dummy-b02-acceptance-20261223/baseline.xml`。实际结果：661 passed、2 failed，140.04 秒。

覆盖审计发现 V05 任务修订竞争只有串行旧版本断言，补 test_sdd_transaction_order.py：固定 pause/revision × prepare-first/change-first 四例，用事件与 SQLite trace 在 BEGIN IMMEDIATE 处控制顺序；验证两连接事务串行及原尝试归属。作为当前验收必需补证据，使用剩余最多两轮验证预算，不改产品语义、不作为模型质量留出集。

统一基线：661 passed、2 failed（140.04 秒），均为 memory_governance 的 archive/evict 后替换回归。分类为当前 V04/V12 兼容缺陷：提示只发送 active，内部替换校验保留完整目录；完整目录发送前/写回事务内比较，不改变非活跃条目治理状态。修复后第 1 轮受影响验证：memory/governance/source/门面、runtime_m6 及 V05 新事务顺序用例；最多还允许第 2 轮。


### 最终结果与覆盖结论

修复后实际命令：`python -m pytest -q tests/test_memory.py tests/test_memory_subsystem.py tests/test_memory_decoupling.py tests/test_memory_source.py tests/test_memory_governance.py tests/test_memory_source_binding.py tests/test_bypass_binding.py tests/test_runtime_m6.py tests/test_sdd_transaction_order.py --junitxml=C:/Users/xlinz/.codex/backups/dummy-b02-acceptance-20261223/affected-1.xml`。

结果：**141 passed，21.96 秒**。使用一次统一基线与一次受影响验证，未用第二轮预算。最终唯一用例 667 项全部有通过证据；其中基线失败的两例在受影响组通过，新增四例首次通过，无 skip/xfail。没有再执行一次完整验收集合，不能写成“单次 667 passed”。

- V01/V02：事务失败保留输入与派生上下文、提交后反馈失败、原任务暂存归属均通过；无持久 inbox 或重送去重承诺。
- V03/V04：三个答复出口的控制往返、一次性采用、已有/补查/文件来源复核及各旁路通过。治理修复保留非活跃记忆内部替换能力，模型提示仍不包含其旧正文。
- V05：新增两连接竞争四例（pause/revision × prepare-first/change-first）全部通过；准备先提交则保留原修订 pending，变化先提交则拒绝旧资格。使用事件屏障和 SQLite trace，不用 sleep 猜顺序。
- V06–V10：进程硬退出、文件实际生效后提交失败、旧 owner 迟到、控制失败、pending 禁执行及 resolve 不重放通过；正常与未知完整链覆盖有任务/无任务。
- V11/V12：旧生产者及合成任务样本、迁移失败原子回滚、停机备份/前向恢复、预览/挂起/跨会话归属通过。旧模块样本不是完整历史发行版，前向恢复为临时环境受控故障，不是生产部署实测。

平台：Windows 10 build 19045，Python 3.11.3。证据目录：`C:\Users\xlinz\.codex\backups\dummy-b02-acceptance-20261223`，包含 manifest.json（验收前源码/测试指纹与清单）、baseline.xml、affected-1.xml、final-results.json（逐用例最新结果）、final-manifest.json（最终指纹）；tracked.patch/status.txt 用于原工作区差异核对。最终指纹核对仅 memory.py 与 memory_governance 测试改变，另新增事务顺序测试；没有其他产品文件在验收期间改变。

最终静态检查：相关差异格式、修改文件 AST 与本目录相对链接通过。无需接管的后台测试进程。B02 的确定性协议与闭环验收通过；真实模型业务效果、实际用户终端交互和真实部署没有因此获验收。人工批准的程序分支由替身输入覆盖，不冒充用户手工操作实测。本次未建立独立模型质量留出集，新增四例仅为预先固定的协议顺序补证据，不报告任务成功率。

## B02 工作成果评审（2026-12-23）

评审结论：在已声明的单前台、确定性闭环与 D010–D012 边界内，建议接受 B02。本次为重点抽查，不是全部改动逐行审计，不宣称消除全部缺陷或达到 SOTA。

独立核对：final-manifest.json 中 81 项文件指纹全部匹配当前工作区；baseline.xml 为 663 项/2 failures，affected-1.xml 为 141 项/0 failures；final-results.json 为 667 项 passed。未重复运行 667 项，合并清单的全部逐例覆盖关系未重新审计。

实际复跑：`python -m pytest -q tests/test_request_adoption.py tests/test_sdd_transaction_order.py tests/test_sdd_task_chain.py tests/test_sdd_file_settlement.py`，12 passed，8.05 秒。范围为一次性采用、文件来源、两种事务顺序及正常/未知闭环；临时库与假模型，不触碰真实数据库。

代码抽查支持共同设计方向：控制代次/owner/task 绑定，事务内写回校验，外部效果未知保留 pending，回执结算与历史统一提交。四层职责仍主要落在 core/SessionStore 中；本批达成协议加固，不等于模块解耦已完成。

后续优先收敛交付基线：验收 XML/清单目前只在仓库外绝对路径，需整理可移植且不包含用户数据的证据包；baseline 仍有“草案/接口尚未冻结”与多段历史实施增量，需将现行契约合并为唯一正文、历史记录明确降为证据。混合工作区应核对归属后再形成可追溯提交，不批量提交全部文件。本评审未提交代码或启动 B03。

下一阶段建议：基线收敛后定义有限的真实终端/真实模型交互评测，验证停止、补充、恢复、任务切换的可用性和任务完成效果，预先固定范围、预算与停止条件；不默认开放外部模型费用或升级真实数据库。先收集架构瓶颈证据，再决定后续模块提取，避免无边界重写。
