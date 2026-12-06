# 状态机与看板 · dsh_ops.py

> 建立 2026-12-06 00:20。解决一个具体问题：**「哪一轮派了、跑到哪、审没审」原来要靠翻 77 个 out 文件。**
> 现在是一张表 + 一个会拒绝非法跳转的状态机。

---

## 0 为什么加这一层（不是"想更规范"）

原来有三个真实痛点，都不是假想：

| 痛点 | 具体现象（实测） |
|---|---|
| **不知道在跑还是在挂** | 某一轮 派单 00:10 我方超时，但 DSH 侧 `openTurnStartSeq=783` 仍在跑。**超时 ≠ 它停了。** 没有状态记录就只能靠猜 |
| **审核可以"凭印象"过** | 4 轮审核写了 4 份 md，但没有一处能机器判定"这轮到底通过了没有、凭什么" |
| **返工没有闭环** | R3 有 3 处数字错误 + 1 处越权要追认 + 41 项存量要挂账。**这三件事没有任何机制保证在 某一轮 里被处理** |

照抄了 Edict 的 `_VALID_TRANSITIONS`（状态强校验）与 Orchestrator.inc 的看板分道（"需要你"的排最上）。

---

## 1 状态图

```
              ┌──────────────────────── abort ──────────────────┐
              │                                                  ▼
   planned ──dispatch──▶ dispatched ──start──▶ running        aborted
                            │                    │                │
                            │                    │                │ rework（复活）
                            └──finish（超时也走这里）┘              │
                                     │                             │
                                     ▼                             │
                                  review ──────rework─────────────┘
                                     │
                                accept（需 ≥2 条证据）
                                     ▼
                                 accepted（终态）
```

**唯一合法迁移表**：

| 当前态 | 可迁到 |
|---|---|
| `planned` | dispatched, aborted |
| `dispatched` | running, review, aborted ← 允许直接进 review：等超时了就跳过 running |
| `running` | review, aborted |
| `review` | accepted, rework, aborted |
| `rework` | dispatched, aborted |
| `accepted` | **无出口**（终态） |
| `aborted` | rework（允许复活） |

**非法跳转一律 exit=4 并打印"当前态只允许迁到 ___"**，不改动任何数据。

---

## 2 审核硬门（这是整个工具的重点）

`review → accepted` 必须带 **≥2 条 `--evidence`**，否则 `exit=5`。

**为什么是 2 条而不是 1 条**：一条证据往往能被两种解释共用。
本项目已经踩过：`counts.txt` 的 mode=4 那行**是真证据**，但它证明的是"模式过滤在工作"，
不是"新 JSON 被读进去了"。**单条证据最容易犯的就是这种错。**

**证据写什么**（按硬到软排）：

```
1. 命令原始输出（不是转述）       例：EXIT=1  41 项问题  7 部件  3181 行
2. md5 / 文件字节数              例：r1.txt 24449 字节
3. 绝对路径 + 时间戳              例：_watch/r3.txt  2026-12-06 00:00
4. 行号 + 代码原文                例：shell.样式文件:14-21 border-left 在 border 之后
5. 「我复算的结果」这个不算证据 —— 要写算法和输入
```

**反例（会被拒但更重要的是别写）**：
- ❌ "功能正常" / "应该没问题" / "我检查过了"
- ❌ "DSH 报告说通过了"（那是它的结论，不是证据）

---

## 3 用法

```bash
PY=<PY>
OPS=<WORKSPACE>/tools/dsh_ops.py

$PY $OPS                          # 看板（同时写 tools/BOARD.md）
$PY $OPS show TASK-2               # 单任务：状态 + 证据 + 迁移史
$PY $OPS new TASK-3 --title "..." --session SESSION-B
$PY $OPS set TASK-3 dispatched --baseline-turn 6 --expect-turn 6
$PY $OPS set TASK-3 running
$PY $OPS set TASK-3 review --turn 7
$PY $OPS set TASK-3 accepted --evidence "..." --evidence "..."
$PY $OPS set TASK-3 rework --note "理由"
```

**派单时顺手记一行**：`set <id> dispatched --baseline-turn <投递前读数>`。
这行的 `--baseline-turn` 就是第 4 节那个 `--expect-turn` 的来源，**两处填同一个数**。

---

## 4 与派单/监察的对接（唯一权威写法）

```
① 派单【之前】读基线        → lastTurn = N
② dsh_ops set X dispatched --baseline-turn N --expect-turn N
③ dsh_fanout ... --session <id>
④ dsh_watch --expect-turn N     ← 必须是 N，不是 N+1
⑤ 收到完成 → dsh_ops set X review --turn <新读数>
```

**为什么 ② 和 ④ 是同一个数**：`lastTurn` 表示"已开始的轮次号"，**本轮结束不会再加**。
所以判据只能是 `lastTurn > N`。拿投递后的 N+1 当基线 → `> N+1` 永不成立 → 空转到超时。

2026-12-05 的 R1 就是这么错的：`r1-status.json` 里 `base=3, lastTurn=3, done=false`，挂了 12 分钟。

---

## 5 退出码

| 码 | 含义 | 该怎么办 |
|---|---|---|
| 0 | 成功 | — |
| 2 | 参数错 / 任务已存在 | 检查命令 |
| 3 | 状态文件读不出 / 任务不存在 | 看 `dsh_ops.json` 是否存在、编码是否 UTF-8 无 BOM |
| 4 | **非法跳转** | 看提示里"当前态只允许迁到 ___"。别绕过，先 abort 再 rework |
| 5 | **证据不足** | 补证据，不是改代码绕过检查 |

⚠️ **BOM 坑**：PowerShell 的 `Set-Content -Encoding UTF8` 会写 BOM，Python 读 `utf-8` 会炸
（`Unexpected UTF-8 BOM`）。**本文件全程用 Python 的 `open(..., encoding='utf-8')` 写**，
不要用 PowerShell 改它。

---

## 6 当前已录入的任务（2026-12-06 00:20）

| 任务 | 状态 | 依据 |
|---|---|---|
| `UI-R1` 对齐轮 | **已采纳** | 3 条证据：r1.txt 24449B / 派单 3493 字符 / lastTurn 2→3 且 session 65 未变 |
| `UI-R2` 设计定稿轮 | **已采纳** | 3 条证据：r2.txt 24364B / 派单 3009 字符 / lastTurn 3→4 |
| `TASK-2` 执行轮 | **已采纳（有条件）** | 4 条证据：门禁 EXIT=1 / 41 项 / 投毒 41→47 / bdflow 541 行 |
| `UI-某一轮` 编译验证轮 | **执行中** | DSH 侧 `openTurnStartSeq=783`，mtime 00:19:56 仍在动 |

**R3 的三个条件没有状态位**——这是当前设计的缺口：
「有条件通过」在状态机里只能记 `accepted`，条件挂在 `notes` 里靠人记。
真正的解法是加一个 `accepted_with_conditions` 态 + `conditions` 数组，但那要等 某一轮 收工后再改，避免边跑边改工具。

---

## 7 本次自检过什么（已获批准的部分）

| 验的内容 | 结果 |
|---|---|
| 空态看板 | exit=0 |
| 完整正向流程 planned→…→accepted | 4 个任务全部走通 |
| 非法跳转 `accepted → running` | exit=4，拒绝 |
| 跳过 review 直接 `running → accepted` | exit=4，拒绝 |
| 只给 1 条证据 `review → accepted` | exit=5，拒绝 |
| 不存在的任务 `show T-NOPE` | exit=3，列出应有任务 |
| markdown 换行渲染 | 落盘 `BOARD.md` 后正常 |

**未验的**：多人并发写同一个 `dsh_ops.json`（无文件锁）。当前只有我一个写入者，够用；
若以后要并行，得加 `dsh_lock` 那种租约锁。

---

## 8 节点完备度：决定「能不能新开会话」

> **用户 2026-12-06 修正**：不是"永不新开"，也不是"随便新开"——
> **验收完一个完备节点后可以新开。**

这条判据不能靠感觉，所以做成了命令：

```bash
$PY $OPS node        # 同时写 tools/NODES.md
```

**四条全中才算节点完备**：

| # | 判据 | 机器怎么查 |
|---|---|---|
| ① | 任务已达终态 `accepted` | `task["state"]` |
| ② | 采纳证据 ≥2 条 | `len(task["evidence"]) >= 2` |
| ③ | 未闭环项已显式挂账 | `open_items` / `open_items_checked` / `rework_reasons` 非空 |
| ④ | 三件产物路径都登记了 | `task["artifacts"]` 含 dispatch / reply / review |

**第 ③ 条有个设计细节值得说**：空 `open_items` 有两种可能——
真的没有未闭环项（R2 这种情况），或者忘了登记。机器分不清。
所以 `accept` 时会自动写 `open_items_checked = True`，**要求显式声明**。
宁可多一步，也不要让"忘了登记"伪装成"没有遗留"。

### 配套命令

```bash
$PY $OPS artifact TASK-3 --dispatch ... --reply ... --review ...
$PY $OPS open-item TASK-3 --item "xxx 待办"
$PY $OPS open-item TASK-3 --item "xxx 待办" --close
```

### 当前实测（2026-12-06 00:28）

```
## 某节点（会话 SESSION-B） · 未完备（1 个任务有缺口）
- UI-R1 对齐轮（只读）        — OK
- UI-R2 设计定稿轮（只读）    — OK
- TASK-2 执行轮（可改 样式文件）    — OK
- UI-某一轮 编译验证轮            — 缺口
    - 当前 running，未到 accepted
    - 证据 0 条，需 ≥2
    - 未声明是否留有未闭环项
```

**结论：这个节点还不能新开会话。某一轮 正在编译，等它完成并审核后再判。**
