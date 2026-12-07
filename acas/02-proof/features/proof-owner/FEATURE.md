# 下一手归谁（三值）

> **所属**：acas-proof · 举证验收
> **总管**：见 `../../SKILL.md`

# 用「下一手归谁」代替状态枚举

> 从 SKILL.md 拆出（按主题，一条机制一篇）。**怎么做**看这里，**什么时候用**看 SKILL.md。

## 用「下一手归谁」代替状态枚举

```bash
orchestrate.py owner <节点>
```

**这不是状态，是从事实算出来的**（纯函数，所以永远不会和实际不一致）。

**三个值，不是两个**：

| 答案 | 含义 | 什么时候 |
|---|---|---|
| `agent` | agent 在推，**别打扰** | 已批准 + 还没交活 |
| `human` | **agent 推不动了** | 预算/层数超了、工作区失败 2 次、回收单改不好、**活交上来了等人验收** |
| `setup` | **流程还没启动** | 契约还是 `draft` / `review` |

> **为什么必须区分 `human` 和 `setup`**（2026-12-07 修的）：
> 原来只有两值，`state != active` 一律判 `human`。
> 后果：**刚创建的节点 owner 就是 human** → `dispatch-note` 直接拒绝，
> 连正常开工都做不到。
> 「还没轮到 agent」和「agent 推不动了」是两件事，混在一类语义就错了。

**判据（前者压过后者）**：

1. 预算超（turn>15 或 token>50k）→ human
2. 层数超（depth>8）→ human
3. 工作区失败 ≥2 次 → human
4. 回收单被拒 ≥3 次 → human
5. **契约不是 active → setup**（不是 human）
6. 已有回收单 → human（活交上来了）
7. **有 `open` 提案 → human**（等你采纳）
8. 其它 → agent

**顺序的道理**：「推不动」要压过「还没开始」。
一个 draft 但预算已超的节点，应该报 `human`（批了也没用），而不是 `setup`（让人以为批完就能跑）。

**接进两处硬闸门**：

| 命令 | `human` | `setup` |
|---|---|---|
| `dispatch-note` | `exit=6` 拒绝（推不动，别派）| `exit=6` 拒绝（先批准）|
| `contract-active` | `exit=6` 拒绝 agent 自批（用户亲批仍允许）| 不拦（这正是它该做的）|

**这条来自 AO 的设计精华**（`kanban.go:230` 的 `aoOwnsNextStep`）：
不穷举状态，只问「agent 还在推吗？人现在能推进吗？」

> ⚠️ **顺带纠正我自己的一个错**：我前面说 AO 看板是
> 「Working / Needs you / In review / Ready to merge」——
> **那是 README 宣传语，代码里已经不是了**（实际是
> `building/validating/needs_review/ready`，且 `needs_you` 在桌面端根本不存在）。
> **引用宣传语当设计依据，正是我自己文档里批评的错。**

