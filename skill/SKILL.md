---
name: agent-delegation-contract
description: 在把一个任务委托给另一个 AI Agent（子代理/另一个会话/DSH）时，用契约管住它的范围、授权与验收。当用户说「派给 DSH」「让另一个 agent 干」「开个子代理做这个」「这次任务别让它越界」「验收一下这单」「它又说做完了但我不知道真假」时使用。不适用于：自己单 agent 一遍能干完的小任务、纯问答、只读分析。
license: MIT
compatibility: 需要 python3.10+。工具在 scripts/ 下，纯标准库，无第三方依赖。
---

# 委托给另一个 Agent 时，用契约管住它

> **这是「轻量版」：单流程应用，1 个 skill 装完就走。**
>
> | | 本版（轻量）| ACAS（进阶）|
> |---|---|---|
> | 结构 | **1 个包看全**（本目录）| 6 总管 × 30 功能 |
> | 上手 | 低 | 中 |
> | 适合 | 一条主线走完 | 按方向精细管控、要拆开复用 |
>
> **觉得这版「一包装太多」或者「只想用举证验收」，换 ACAS：**
> https://github.com/ysu201911040031/ACAS
>
> 方法论为什么这样设计，见同库 `docs/` 15 篇踩坑案例。

## 一句话

**最容易出的不是"它做不好"，是"它做了一件你没检查过的事，还告诉你做完了"。**

本 skill 给一套东西：**事前限范围、事中能商量、事后可核对**。

---

## 何时使用 / 不适用

| 用 | 不用 |
|---|---|
| 用户说「派给 DSH」「让另一个 agent 做」「开个子代理」 | 自己一遍能做完的小任务 |
| 任务要**改代码**且改坏了有代价 | 纯只读分析 / 纯问答 |
| 用户问「它说做完了，但我怎么知道真假」 | 只是让 agent 多写几份文档 |
| 交接续做；派出去后要验收 | 任务已有明确 CI 红灯兜底 |

**判据一句话**：**改错了要不要赔？** 要赔 → 用；不用赔 → 直接做。

---

## 三根支柱

| 支柱 | 回答什么 |
|---|---|
| **契约** | 改哪些文件 / 怎么算完成 |
| **举证** | 它说的话凭什么信 |
| **打扰纪律** | 什么时候该找人、什么时候不该 |

---

## 开工三步

```bash
# ① 体检
python scripts/orchestrate.py doctor [--port 54200]

# ② 建工作目录（动手之前，不是事后）
python scripts/orchestrate.py work-init <节点>

# ③ 判要不要契约
python scripts/orchestrate.py should-split <节点>
```

**体检有 ERROR 先修好再派单。**
端口不通**不等于**不能干活 —— 只读分析可以做，**只有派单会失败**。

**端口探测为什么要重试 3 次**：2026-12-06 实测过一次 —— 派单前检查正好碰上端口
还没起来，判「不可用」后整轮卡死，白烧 69 次工具调用。等几秒再测就好了。

命令全表（43 个）见 [references/commands.md](references/commands.md)。

---

## 按主题找（每条机制一篇）

### 契约

| 主题 | 文件 | 一句话 |
|---|---|---|
| **契约生命周期** | [contract-lifecycle.md](references/contract-lifecycle.md) | 执行方起草、`active` 要么用户批要么留痕自批、驳回是正常流转 |
| **自主档位三档** | [autonomy-tiers.md](references/autonomy-tiers.md) | 差别只有「什么时候允许打扰人」 |
| **条款强度三档** | [clause-strictness.md](references/clause-strictness.md) | 🔴严格执行 / 🟡参考执行 / ⚪忽视执行 |
| **契约协商** | [contract-negotiation.md](references/contract-negotiation.md) | 三段协作的输入输出 |
| **该不该拆子代理** | [when-to-split.md](references/when-to-split.md) | **真实任务实测：轮均 17 步，不需要拆** |

### 范围与授权

| 主题 | 文件 | 一句话 |
|---|---|---|
| **层数熔断** | [depth-limit.md](references/depth-limit.md) | `depth > 8` 不许再派活 |
| **隔离工作区** | [isolated-worktree.md](references/isolated-worktree.md) | 动手前开 worktree，别在主仓库改 |
| **外部文字落文件** | [ctx-external-text.md](references/ctx-external-text.md) | 编译日志/Issue 不能拼进派单，只引用路径 |
| **信任分** | [trust-score.md](references/trust-score.md) | 初始 80，接进 guard，不是排行榜 |

### 执行与举证

| 主题 | 文件 | 一句话 |
|---|---|---|
| **下一手归谁** | [owner-next-step.md](references/owner-next-step.md) | 三值 `agent`/`human`/`setup`，接进两处硬闸门 |
| **结构化回收单** | [structured-receipt.md](references/structured-receipt.md) | 不收散文；写错只重写那一段，绝不重做业务 |
| **预算硬上限** | [budget-limit.md](references/budget-limit.md) | turn ≤15 / **token ≤200 万**（按实测改过），自动记账 |
| **跳过留档** | [skip-and-record.md](references/skip-and-record.md) | 做不了就 skip，不要停下等人 |
| **两振出局** | [two-strikes.md](references/two-strikes.md) | 同类错误两次就丢分支 |
| **派单工具用法** | [dispatch-tool-usage.md](references/dispatch-tool-usage.md) | 按契约内容自动生成，不是手写 |
| **证据落盘 / 重复结论 / 同一命令重复 / 长度闸门 / 提案闭环** | [mechanisms.md](references/mechanisms.md) | 五条机制的实现细节 |

### 验收与回滚

| 主题 | 文件 | 一句话 |
|---|---|---|
| **验收三查** | [acceptance.md](references/acceptance.md) | 缺一条不算审过 |
| **检查点回滚** | [checkpoint-rollback.md](references/checkpoint-rollback.md) | 指纹含代码版本；基线永不被裁 |
| **失败处理** | [failure-handling.md](references/failure-handling.md) | 失败分几类、各自怎么办 |

### 流程与踩坑

| 主题 | 文件 | 一句话 |
|---|---|---|
| **流程 第 0-2 步** | [flow-step-0-2.md](references/flow-step-0-2.md) | 建目录 / 判要不要契约 / 写需求说明 |
| **流程 第 3-8 步** | [flow-step-3-8.md](references/flow-step-3-8.md) | 要草案 / 审 / 批 / 派单 / 验收 / 收尾 |
| **Gotchas** | [gotchas.md](references/gotchas.md) | 都是真踩过的 |
| **角色身份** | [role-identity.md](references/role-identity.md) | 派单最前面必须有身份块 |

### 数据与判据

| 主题 | 文件 | 一句话 |
|---|---|---|
| **α/Ω 递归自优化** | [alpha-omega-loop.md](references/alpha-omega-loop.md) | **先能测，再谈优化**：`score(G)` 五信号 + 停条件 + 三条防自欺约束 |
| **真实任务实测数据** | [real-task-data.md](references/real-task-data.md) | **所有数字都是实测的**：轮均 17 步 / 单页 5-8 分钟 / page 宽 472px |
| **六个开源项目读后结论** | [six-projects-verdict.md](references/six-projects-verdict.md) | 六个都没解决「它说做完了我怎么知道真假」 |
| **OS 项目的教训** | [lessons-from-os-projects.md](references/lessons-from-os-projects.md) | |

---

## 三条最常踩的坑（详细见 gotchas.md）

| 坑 | 正确做法 |
|---|---|
| **验收写「全仓旧名 0 命中」** | 跨页同名，永远到不了 0。**必须锁定到那一个文件** |
| **布局不看宽度就上两列** | 先量真实可用宽（本项目 page 只有 **472px**）|
| **旧名写进 `.h` 注释** | 会把自己 `grep` 验收弄绿。注释只写新名 |

---

## 一条判据：**缺证据 = 未完成**

`work-check exit=0` **只证明下限**，不证明「需求满足了」。
要看的是：**它说做了的有没有证据 / 说没做的该不该做 / 有没有多做**。

---

## 变更记录

见 [references/changelog.md](references/changelog.md)。
