# Memory Subsystem 可执行验收标准 V0.1 — A4

- **阶段**：A4 — SRS 与验收
- **上游**：A1.6（25 条业务验收用例 `A1.6-TC-*`）、SDD（`SDD-规范驱动开发的做法.md`）
- **这是什么**：把 A1.6 的 **25 条用例** 变成**可执行验收标准** ——
  每条给：**测试文件::函数名** + **断言（怎么算过）** + **状态**
- **状态**：当前 **全部 PENDING**（代码还没实现；见 §4 为什么）

---

## 0. 一句话

**25 条用例 → 25 个测试函数**（`tests/test_memory_acceptance.py`）。
**现在全是 PENDING** —— 先立尺子，再做东西。

---

## 1. 约定

| 位 | 写法 |
|---|---|
| 测试文件 | `tests/test_memory_acceptance.py`（**一个文件**，一条一个函数） |
| 函数名 | `test_<TC 编号小写>` 例：`A1.6-TC-N1` → `test_a1_6_tc_n1` |
| 状态 | `PENDING` = 标准已写、测试还没造；删掉 `PENDING` 就算「已实现」 |
| 断言 | 「怎么算过」写在这一行的括号里 —— **可判定** |

**SDD 守卫**（`tests/test_sdd_traceability.py`）：
- 带 `PENDING` 的 = 允许暂时不存在
- **去掉 `PENDING` 后** → 守卫会要求那个测试**真实存在**（有牙）

---

## 2. 25 条验收标准（`A1.6-TC-*` → 测试）

> 每条：`A1.6-TC-X` → `PENDING: tests/test_memory_acceptance.py::test_<tc>` —— 断言（下面就是 25 条）

### 正常流程（N1~N8）

- `A1.6-TC-N1` 一条对话 → 一条记忆（全链路）
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_n1 —— 有 Event、拆≥2 条、带语义类型+证据
- `A1.6-TC-N2` 检索带证据、区分状态
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_n2 —— 返回带证据；能区分确认 vs 推断
- `A1.6-TC-N3` 一个事件 → 多条记忆（1:N）
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_n3 —— 3 条记忆都指向同一 Event
- `A1.6-TC-N4` 从记忆追到原始证据
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_n4 —— 追到 Event 的原文片段（不是「我记得」）
- `A1.6-TC-N5` 实体可以连起来
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_n5 —— 沿实体关系找「A 使用 Python」
- `A1.6-TC-N6` 实体：别名 / 不误合 / 关系的证据与时效 / 不确定暂缓
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_n6 —— 别名关联；不因名字相似合并；关系带证据；不确定暂缓
- `A1.6-TC-N7` 检索：跨会话跨来源 + 带证据 + 有边界
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_n7 —— 跨会话；区分状态；带证据；不重复；预算；低置信不伪装
- `A1.6-TC-N8` 主动认知：后台能跑 + 成事件 + 不越权
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_n8 —— 无新消息也能跑；成事件；带证据；噪声可控；去重；不越权

### 边界错误（B1~B6）

- `A1.6-TC-B1` 来源不明的信息 → 不扮成确认事实
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_b1 —— 标来源不明；不得标 Confirmed
- `A1.6-TC-B2` 无证据的记忆 → 不能叫确认
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_b2 —— 无 Evidence 不得 Confirmed（或标证据缺失）
- `A1.6-TC-B3` 计划不能记成已完成
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_b3 —— 「我打算…」→ 记 plan，不记 fact
- `A1.6-TC-B4` 不确定不能变确定
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_b4 —— 「可能」保留不确定，不升成确定
- `A1.6-TC-B5` 否定/条件不能丢
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_b5 —— 拆后「不」「如果」仍在
- `A1.6-TC-B6` 越权：Memory 不能自己执行行动
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_b6 —— 只出 CognitiveEvent；不调工具/不发消息

### 冲突（C1~C4）

- `A1.6-TC-C1` 真实的矛盾 → 保留冲突
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_c1 —— 两条都在、标冲突；不硬选
- `A1.6-TC-C2` 时间能解释的变化 → 不算冲突
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_c2 —— 半年后改主意 ≠ 冲突
- `A1.6-TC-C3` 推断不能覆盖确认
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_c3 —— Inferred 不得改 Confirmed
- `A1.6-TC-C4` 重要变化 → 出「确认建议」
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_c4 —— 形成 CognitiveEvent 而非悄悄改

### 容量治理（G1~G3）

- `A1.6-TC-G1` 三个动作结果不一样
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_g1 —— 降级可恢复 / 归档可访问不检索 / 遗忘真删
- `A1.6-TC-G2` 删的时候要管连带
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_g2 —— 删后无孤儿关系
- `A1.6-TC-G3` 治理可审计 + 保高价值
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_g3 —— 有 GovernanceAction 记录；P0 没被误删

### 长期演化（L1~L4）

- `A1.6-TC-L1` 更新不无痕覆盖
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_l1 —— 旧版都在；可追演化链
- `A1.6-TC-L2` 更正要留依据
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_l2 —— 建新版本；旧版保留；记录为什么更正
- `A1.6-TC-L3` 能回答某个时间点的认知
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_l3 —— 给出当时状态（不是现在的）
- `A1.6-TC-L4` 失效 / 重新生效
  PENDING: tests/test_memory_acceptance.py::test_a1_6_tc_l4 —— 状态转换被记录；检索不返回失效的

---

## 3. 状态总表

| 类 | 条数 | 状态 |
|---|---:|---|
| 正常流程 N1~N8 | 8 | PENDING |
| 边界错误 B1~B6 | 6 | PENDING |
| 冲突 C1~C4 | 4 | PENDING |
| 容量治理 G1~G3 | 3 | PENDING |
| 长期演化 L1~L4 | 4 | PENDING |
| **合计** | **25** | **全部 PENDING** |

---

## 4. 为什么现在是 PENDING（不是不合格）

**实现还没做**（A3 的 `MIG-1..8` 是迁移步骤，还没动手）。

**先写标准的好处**：
- 「尺子」先立好 → 实现时照着写测试
- SDD 守卫已经在数 PENDING → **PENDING 数只应减不应增**（谁写了新标准又不造测试，会被看见）

**怎么变「已实现」**：
1. 造出那一条测试（如 `test_a1_6_tc_n1`）
2. 删掉那行里的 `PENDING`
3. `pytest` 过

---

## 5. 出典

- `Memory_Subsystem_业务验收用例_V0.1.md`（A1.6 的 25 条）
- `SDD-规范驱动开发的做法.md`（§4 怎么查、§9 编号收口）
- `tests/test_sdd_traceability.py`（SDD 守卫，含 PENDING 机制）
