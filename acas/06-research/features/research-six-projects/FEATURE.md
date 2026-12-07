# 六个开源项目结论

> **所属**：acas-research · 调研结论
> **总管**：见 `../../SKILL.md`

# 六个开源项目读完之后：真正该抄什么

> 2026-12-07。六个项目全部 clone 到本地逐行读源码，派四个子代理并行深读，
> 产出 **5278 行 / 436 KB** 报告，每条结论带 `文件:行号`。
>
> **这份文档只回答一个问题：我的实现该改哪几条。**
> 不是「它们有什么功能」，是「哪条纪律是真的必须的，代价是什么」。
>
> 已排除的：功能清单、架构介绍、"值得学习"这类空话。

---

## 〇、先说最有价值的一条结论

**六个成熟项目，六个都没解决「它说做完了，我怎么知道真假」。**

| 项目 | 它的宣称 | 代码里实际 |
|---|---|---|
| **OMA** | `verifyRun()` 可审计 | 存了 `systemPromptHash`/`toolsHash` 但 `verify.ts` **全文从不读** → 改 prompt 的写者完全不可见 |
| **OMA** | 计划可冻结重放 | `PlanTaskArtifact` **丢了 `verify`** → replay **静默降级为无判官校验，无任何信号** |
| **autoloop** | hops 熔断防无限递归 | `protocol/validate.ts:67` **不校验 hops 上限** → 可自发 `hops:9` 自熔断，或从 0 重开绕过 |
| **mission-control** | README 宣称 completion receipts | `agent-runtimes.ts:279` 的 `receipts` **diff/tests/artifact/browser 对全部 5 个 runtime 都是 false**；README 里那词**零实现** |
| **mission-control** | 有 `runs` 表记 run | 46 列建好了，**控制平面自己派发的任务完全不写它**（只有从未被调用的 `spawn-history.ts:56` 会写）|
| **mission-control** | review 审 run | `buildReviewPrompt` 输入只有 `tasks.description` + `resolution[0:6000]` —— **无 diff、无日志、无测试结果、无 exit code** |
| **CrewAI** | 角色分工路由 | `role` **只是字符串主键**，`goal`/`backstory` 连 ID 都不是；重名 → `agent[0]` **静默错派** |
| **CrewAI** | 委派有层数保护 | 全仓**不存在** `delegation_depth`/`max_delegations`；两层效果是 `base_agent_tools.py:120` **少传一个参数**的偶然 |

**六家里唯一做对的是 mission-control 的一个反向做法**：

```javascript
// agent-runtimes.ts:279-364 注释
"Every `true` must cite a shipping code path; when in doubt, declare `false` —
 the whole point of the matrix is that missing depth is visible instead of implied."
```

**并且写了测试把它钉死**：`it('no adapter claims evidence receipts that nothing produces yet')`

> **它承认自己没做到，而不是宣称做到了。**
> **这才是可审计的起点。**

**这和我自己在 `work-check` 那节写的是同一件事**：
`exit=0` 只证明「按格式交了作业」，不证明「需求满足了」。

---

## 一、必须改的五条（有硬证据，不是建议）

### 1. 预算要「尝试即计费」—— 已做，但还有一处漏

**autoloop #211 的精确代价**：同一原因连续失败 10 次，**111 万输入 Token**。
原因：每次尝试的 `usage` 被下次覆盖（整行快照的副作用）。

**我已改的**：失败的 `claim` / `receipt` 也 `_tick`。
**还漏的**：`signature` 重复的 patch 被拒 → 这次尝试**没计费**。

**改法**：所有「被拒绝但有算力消耗」的分支都要 `_tick`。

---

### 2. 指纹重建要包含**决策代码**，不只是存储层

**autoloop 的坑**（`host/runtime.ts:51-57`）：

| 纳入指纹 | 不纳入 |
|---|---|
| `evolve.ts`（投影）| **`decide.ts`（决策）** |
| `credentials.ts` | |
| `master.key` | |

**后果**：**修好一个决策 bug 后，旧日志里被污染的行原封不动留着。**

**我的场景**：`orchestrate.py` 是单文件，改任何一行都改了「决策」。
→ **我的 checkpoint 指纹必须包含 `orchestrate.py` 自身的 hash**。
目前 `checkpoint` 的 `fingerprint` 只看 snapshot 内容，**不看代码版本** —— 这是同一个洞。

**改法**：`checkpoint` 的 fingerprint 里加 `orchestrate.py` 的 hash + 版本号。

---

### 3. 能力凭据不落盘，从 (id, seq, key) 推导

**autoloop 全仓最值钱的一招**（`kernel/decide.ts:348` + `credentials.ts:9-12`）：

```python
轮次 token = HMAC(key, [run, id, factSeq])
```

**「日志从不存 token」** —— 凭据是**推导**出来的，不是**存**下来的。

**为什么强**：
- 日志里没有密钥类信息 → 日志可以随便备份/分享
- 凭据无法被伪造（要主密钥）
- **和事件溯源无关**，可独立使用

**我的场景**：`claim` 的 `--verify` 输出存在 `state.json` 里，
里面可能有路径、命令、内部标识。

**改法**：`claim` 存**输出的 hash** + 输出长度 + 前 N 行摘要，
完整输出写到 `03-记录/evidence/<序号>.txt`，`state.json` 只存引用。

---

### 4. 契约外改动必须在「写之前」拦，不是写完再查

**mission-control 的 `hook_profile` 教训**：

> `minimal/standard/strict` 三档 —— **UI 能切 / DB 能存 / 测试能过，运行时没人读**。

**同类死代码**：`attention-detector.ts` 全文件、`spawn_history` 全表。

**我的现状**：`workspace-check` 是**写完再查**（`git diff` 比对）。
**问题**：写坏的东西已经落地了，只能事后回滚。

**改法**：这条路在单机做不到「写前拦」（没有文件系统钩子），
**但能做到「写了立刻查」**：`claim` 时顺手跑一次 `workspace-check`，
越界就**当场拒绝这条 claim**，而不是攒到最后。

**这条的诚实说明**：我没有「写前拦」，所以不能说「不会越界」，
只能说「越界后第一条 claim 就会被挡」。

---

### 5. 「下一手归谁」要能用一句话说清

**AO 的精华**（`kanban.go:230` `aoOwnsNextStep`）：
不穷举状态，只问「agent 还在推吗？人现在能推进吗？」

**我已做**：`owner` 命令，7 条判据，纯函数算。
**还差的**：`owner` 现在只影响 `dispatch-note`。**它应该影响所有动作**：

| 动作 | 现在 | 应该 |
|---|---|---|
| `claim` | 不看 owner | `owner==human` 时仍允许（举证不改变状态）|
| `skip` | 不看 owner | 允许 |
| `contract-active` | 不看 owner | **拒绝**（活都没交完就改契约）|
| `rollback` | 不看 owner | 允许（回退永远该允许）|

---

## 二、明确不该抄的六条（有反例）

### ① 整行快照（autoloop 的 #67 就是它造成的）

```python
put() = {...DEFAULTS, ...view.get(), ...fields}   # kernel/decide.ts:105-106
```

**整行快照让「我只想改 3 个字段」无法表达** → `usage`/`session`/`last_issued` 被旧值盖掉。

> **换成字段级 diff，这个 bug 根本写不出来。**

**我的做法**：`state.json` 是整文件写，但**每次写都是全量重建 dict**，
不存在「拿旧 row 合并」这个动作，**天然躲开了这个坑**。

### ② 维护两份折叠逻辑（autoloop 的最大工程债）

`sim/invariants.ts:8-41` 的 `replay()` 是 `evolve()` 的**手抄副本**，
靠 `assert.deepEqual(view, replay(log))` 比对。

> **任何 evolve 改动必须人眼同步两份。**

**我的做法**：只有一份 `jload`/`jsave`，**没有第二实现** → 结构上避免了。

### ③ 死字段（`meta` / `version` / `Task.delegations` / `priority`）

| 死字段 | 位置 | 后果 |
|---|---|---|
| `Fact.meta` | autoloop `evolve.ts:21` | 全仓零读取 |
| `Fact.version` | 同上 | `grep '.version !== 1'` 零命中 |
| `Task.delegations` | CrewAI `task.py:180` | 只 `+=1`，**从不判限** |
| `priority` | OMA `agent-config.ts:133` | **完全不参与调度排序**，只做 model routing |

**判据**：**一个字段如果没有任何一处代码「读它来做决定」，它就不该存在。**

**我的自查**：`mode` 呢？→ 被 `should_bother` 读来判 → 有效。
`receipt_repairs` 呢？→ 被 `derive_owner` 读 → 有效。

### ④ 把自述当 review 输入（mission-control 的错误示范）

`buildReviewPrompt` 只喂 `description` + `resolution[0:6000]`。

**审稿人 Aegis 就是个普通 agent**，文档自认：
`Aegis is just a regular agent with a reviewer SOUL.`

**我的做法**：`claim` 强制 `--verify` 命令 + `--expect`，
**证据是命令输出，不是自述** → 方向对。

### ⑤ 用乘积/魔数当判据

| 魔数 | 位置 | 问题 |
|---|---|---|
| `MAX_HOPS = 8` | autoloop `decide.ts:46` | 硬编码不可配，且**无上限校验** |
| `maxTurns: 3` | OMA `coordinator.ts:539` | **无注释解释为什么是 3** |
| 重复调用熔断 5 次 | CrewAI `agent_executor` | 硬编码 |

**我的做法**：`MAX_DEPTH = 8` 也是硬编码，但**我抄的同时修了它的洞**
（`depth` 只由控制端写，执行方不能自己改）。

### ⑥ `hierarchical` 式的「看起来有分工」

**CrewAI 实测**：`_run_hierarchical_process`(:1541-1544) **只做两件事** ——
`_create_manager_agent()` + 调**同一个** `_execute_tasks`。
**task 列表和顺序构造期冻结，不是动态任务图。**
`:1552-1561` manager **不允许带任何工具**，直接抛异常 → 盲派无闭环。

**我的做法**：`dispatch-note` 生成的派单里，**执行方拿的是完整契约**，
不是「听 manager 一句话」。方向对。

---

## 三、只有这五件事需要「完整重放能力」

> 这是 autoloop 报告的核心价值：**9 条事故里只有 1 条真需要事件溯源。**

| # | 场景 | 为什么只有它行 |
|---|---|---|
| **a** | 改配置时崩溃 → 队列永久不可达（#54）| watcher 回调是一次性副作用，崩溃后没人知道要重扫。ES 把它变成 `config.version` vs `run.rules_version` 的**可重算差异** |
| **b** | **修好决策 bug 后要找出历史上被污染的行** | 靠 `why` 追 `rules_version` 指回日志 |
| **c** | 改存储格式而用户有两年数据 | 指纹 + rebuild + **「重建前后 hash 相等」断言** |
| **d** | 同一原因连续失败的**精确计价**（#211 的 111 万 Token）| 每次尝试的 `usage` 要能分开看 |
| **e** | 因果链跨提问/复查/重启/换 Agent 还要知道多深（hops）| **执行会结束，链不会** |

**b 和 d 是我的场景真会遇到的**（改实现后旧台账要不要重算、返工成本怎么算）。

**结论**：**不必照搬整套 ES，但「append/apply/fold 三件套」值得有**。

最小形态（autoloop 报告给的，对应源码）：

| 函数 | 对应 |
|---|---|
| `append`（拒绝序号跳跃）| `store.ts:38-39` |
| `apply`（幂等，最后写赢）| `evolve.ts:219-229` |
| `fold` | `store.ts:22-31` |
| `open` = fold(readAll) | `store.ts:26-31` |
| `commit` = 一个 `BEGIN IMMEDIATE` | `store.ts:32-42` |

**JSONL 实测**：120k facts / 1.3 KB → 冷启动 **5.1 秒**。
我的场景 40k facts/年 → **1.7 秒/年历史，三年 5 秒**。

**只追加不重建 = 拿到 60%**（`why`、崩溃恢复、免迁移、时间旅行），
**丢 40%**（启动速度、聚合、随机查）。

> **「聚合查询」是唯一会在三个月内逼你上 SQLite 的东西。**

---

## 四、单 agent 循环护栏（CrewAI 最值得抄的部分，与编排无关）

| # | 护栏 | 位置 | 我的状态 |
|---|---|---|---|
| 1 | `max_iter` 超限**强制要答案**而非报错 | `agent_executor.py` | ❌ 没做。`budget` 超了只警告 |
| 2 | **重复调用熔断**（5 次硬编码）| 同上 | ❌ 没做 |
| 3 | **超大工具结果外置**（>25% 上下文落盘，按 5% 分段读）| `deferred_tool_result_reader.py` | ⚠️ `claim` 存 4000 字截断，但**不落盘** |
| 4 | `NOT_SPECIFIED` 三态 sentinel | `crew.py:1904` | ✅ 我的 `_list_arg` 有类似 |
| 5 | `HookAborted` 式**真否决**（不进重试循环）| `_passthrough_exceptions` | ❌ 没做 |

**第 1、3 条对我最有用**：

- **第 1**：`budget` 超限时应该**停下来让执行方交答案**，而不是继续
- **第 3**：`claim` 的输出存 4000 字**会截断证据**。应该完整落盘 + 只把摘要/引用放进 state

**这两个是「真会让我的机制失效」的缺口**，不是锦上添花。

---

## 五、按优先级排的改动清单

| # | 改什么 | 依据 | 优先级 |
|---|---|---|---|
| 1 | `claim` 输出**完整落盘**，state 只存引用 + hash | CrewAI #3 + autoloop 能力凭据 | **P0**（现在 4000 字截断 = 证据会丢）|
| 2 | `checkpoint` 指纹**加入 `orchestrate.py` hash** | autoloop 漏 decide 的洞 | **P0**（改实现后旧快照不可比）|
| 3 | 所有「被拒绝但有算力消耗」的分支都 `_tick` | autoloop #211（111 万 Token）| **P1** |
| 4 | `budget` 超限**强制收口**（停止派单，要求交答案）| CrewAI #1 | **P1** |
| 5 | `contract-active` 检查 `owner` | AO 的 owner 当判断用 | **P1** |
| 6 | `claim` 时顺手跑 `workspace-check`（越界当场拒绝这条 claim）| mission-control 死档教训 | P2 |
| 7 | `append/apply/fold` 三件套（只追加日志）| autoloop 60% 好处 | P2（先不做，记着）|

---

## 六、我读完这六个项目后，最想说的一句

**它们的失败模式高度一致：把「有记录」当成「有校验」。**

- 存了 hash 但从没比对 → OMA
- 冻结了计划但丢了 verify → OMA
- 有 hops 字段但没上限 → autoloop
- 声明了 receipts 但全是 false → mission-control（**这条它自己承认了，反而最好**）
- 有 delegations 字段但从不判限 → CrewAI
- 有 runs 表但派发路径不写 → mission-control

**这条对我的直接教训**：

> **我加一个字段/一个命令时，必须同时能回答「哪一处代码读它来做决定」。**
> 读不出来，它就是死字段 —— 和 CrewAI 的 `Task.delegations` 一样。

**我的自查结果**（诚实）：`mode`、`receipt_repairs`、`depth`、`budget` 都有效。

> **⚠️ 一条我后来纠正的错判（2026-12-07）**：
> 我先在这里写过「`proposals` 没有任何一处代码读它来判断 —— 这是我最像它们的地方」。
> **那是错的。** 我只 `grep` 了 `proposals` 这个词就下结论，
> 而实际的判断链是完整的：
>
> ```
> propose → adopt（读 status != "open" 就拒绝）→ allowed_paths → workspace-check
> ```
>
> **`adopt` 真的在读它做判断。** 它和 `Task.delegations` 不是同一类问题。
>
> 真正的缺口是**另一半**：`owner` 不看 open 提案（提案会悬着），
> 且 `adopt` 只有「采纳」没有「拒绝」这条路。
> 这两件已补（见 `mechanisms.md`「提案的闭环」）。
>
> **教训**：判断「某字段有没有被用来做决定」，不能只 grep 字段名，
> 要顺着它**写到的地方**往下追一层。这和我批评它们的是同一个错。

