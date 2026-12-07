# 命令与退出码全表

> **所属**：acas-core · 契约内核
> **总管**：见 `../../SKILL.md`

# 命令速查（40 个）

> 从 SKILL.md 拆出（正文超过 800 行硬上限）。
> 只列**什么时候会用到**。完整参数用 `<命令> --help`。

> 只列**你什么时候会用到**。完整参数用 `<命令> --help`。

### 开工 / 契约

| 命令 | 何时用 |
|---|---|
| `doctor [--port N]` | 开工前体检（Python、git、状态文件、桥接端口）|
| `work-init <节点>` | 建六个固定子目录 |
| `contract-draft <节点> ...` | 执行方起草契约 |
| `contract-import <文件>` | 从已有契约文件导入（不重写）|
| `contract-review <节点>` | 机器筛形式（P0/P1 拦路）|
| `contract-reject <节点> --why "P0: ...\|P1: ..."` | **驳回（正常流转，exit=0）** |
| `contract-active <节点> --by-user\|--by-agent X --mode auto\|checkpoint\|manual` | 批准 + 定档位 |
| `contract-show <节点>` | 看契约全文 |
| `contract-extend <节点> --add P --why W` | 同一轮内增补路径（只增不删）|

### 干活

| 命令 | 何时用 |
|---|---|
| `workspace <节点> --repo R [--allow-dirty]` | **动手前开独立 worktree** |
| `workspace-check <节点>` | 过闸：越界检查（exit=8）|
| `workspace-drop <节点> --force` | 丢弃整个工作区（改动全消失）|
| `claim <节点> --text T --verify CMD --expect S` | **每条结论都要举证** |
| `claims <节点>` | 看台账（有据几条 / 无据几条）|
| `skip <节点> --item I --reason R --why W` | 做不了的跳过留档 |
| `skips <节点>` / `unskip <节点> --item I` | 看跳过清单 / 标为已处理 |
| `budget <节点>` | 看预算（`claim`/`receipt` 自动记账）|

### 收活 / 验收

| 命令 | 何时用 |
|---|---|
| `receipt-schema` | 打印回收单模板 |
| `receipt <节点> --file F` | 收结构化回收单（缺字段拒收）|
| `receipts <节点>` | 看历史回收单 |
| `work-check <节点> --strict` | 收工前查六目录 + 台账 |
| `checkpoint <节点> --label L` | 拍可回滚快照 |
| `checkpoints <节点>` / `rollback <节点> --to L --force` | 列快照 / 回滚元数据 |

### 提案（状态三层）

| 命令 | 何时用 |
|---|---|
| `layers <节点>` | 看三层：正式 / 证据 / 提案 |
| `propose <节点> --add P --why W [--auto-adopt]` | 执行方提提案（不直接改正式）|
| `adopt <节点> --id P1` | 采纳提案 |

### 档位 / 派单

| 命令 | 何时用 |
|---|---|
| `mode <节点> [--set auto\|checkpoint\|manual --why W]` | 看/改自主档位 |
| `dispatch-note <节点> [--write F]` | **按契约内容自动生成派单里的工具用法** |
| `should-split --baseline B --dependency Y/N --overlap Y/N` | 该不该 fan-out（**编码任务通常不该**）|

### 信任分

| 命令 | 何时用 |
|---|---|
| `trust-tables` | 看惩罚表 / 加分表全表 |
| `trust [名字] [--limit N]` | 查某人分数与历史 |
| `trust-penalize <名字> --code C --note N` | 扣分（写错 code 会列出全部可用代码）|
| `trust-reward <名字> --code C --note N` | 加分（**必须独立 agent 复核**）|
| `strictness` | 看条款三档定义 |

### 运维

| 命令 | 何时用 |
|---|---|
| `backup` | **清理前必跑**（备份 state/trust）|
| `clean [--junk P]` | 只清缓存，**绝不碰台账** |
| `reset --yes-i-know` | 清空台账（危险）|
| `review-paths <repo> --expect P` | 越界检查（被 `workspace-check` 覆盖，保留兼容）|

---

---

## 退出码全表

| 码 | 含义 | 调用方该怎么做 |
|---|---|---|
| 0 | 成功（**含驳回成功**） | 继续 |
| 2 | **参数错**（值不合法 / 为空 / 路径不是有效目录） | 改参数重跑 |
| 3 | **对象不存在**（节点 / 契约文件 / 工作区 / 不是 git 仓库） | 先建再跑 |
| 4 | **状态或数据不对**（非法迁移 / 不是合法 JSON / 前置条件未满足） | 查状态，别硬推 |
| 5 | **形式不合规**（缺字段 / 证据不足 / 基线脏 / 缺备份） | 补齐再跑，**不算失败** |
| 6 | **越权或冲突**（不给批准人 / 工作区已存在 / 后门命令） | 换方式 |
| 7 | **数量对不上**（结论说 N 处但输出不是 N 行） | 改结论或收紧命令 |
| 8 | **越界 / 真不可逆** | **停**，人看 |
| 9 | **缺必填的理由类字段**（`--why` / `--risk` / `--revert`） | 补上再跑 |

⚠️ **2/3/4 有重叠**：判据是「**错在输入还是错在状态**」
- 输入给了但值不对 → **2**
- 输入指向的东西不存在 → **3**
- 东西在，但它的状态不允许这个操作 → **4**

**三个最容易被误判的**：

| 场景 | 实际码 | 别误判成 |
|---|---|---|
| `contract-review` 筛出 P0/P1 | **5** | "失败" —— 这是**一次正常驳回**，接着 `contract-reject` |
| `contract-reject` 成功 | **0** | "失败了" —— 驳回成功就是成功 |
| 主仓库基线脏不让开 worktree | **5** | "越界" —— 是前置条件没满足，加 `--allow-dirty` 可放行 |

