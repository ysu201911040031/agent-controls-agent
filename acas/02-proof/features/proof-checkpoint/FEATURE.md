# 检查点与回滚

> **所属**：acas-proof · 举证验收
> **总管**：见 `../../SKILL.md`

# 检查点：可回滚，基线永不被裁

> 从 SKILL.md 拆出（按主题，一条机制一篇）。**怎么做**看这里，**什么时候用**看 SKILL.md。

### 11 检查点：可回滚，且基线的永远不会被裁掉

```bash
python scripts/orchestrate.py checkpoint <节点> --label base --note "契约批准后"
python scripts/orchestrate.py checkpoints <节点>
python scripts/orchestrate.py rollback <节点> --to base --force
```

**什么时候拍**：契约批准后（基线）/ 每完成一件 / merge 前。

**保留策略**：最近 10 个 + **基线永远保留**。

**指纹 = 快照内容 + 产生它的代码版本**（`VERSION` + `orchestrate.py` 的 sha256）。

> **为什么要加代码版本**：autoloop 的重建指纹只含 `evolve.ts`（投影）+ `credentials.ts`
> + `master.key`，**不含 `decide.ts`（决策）**。后果是
> **修好一个决策 bug 后，旧日志里被污染的行原封不动留着** —— 因为「重建」不会触发。
>
> 我的场景：`orchestrate.py` 一个文件既是投影也是决策。
> 如果指纹只看快照内容，「同一份快照在 v1.10 和 v1.11 下含义不同」就抓不出来。

`rollback` 时会对比代码版本，变了就警告：
> ⚠ **代码版本变了**：快照产生时 1.10（…）／现在 1.11（…）
> 旧数据可能含旧版本的 bug 污染行。回滚后建议跑一次 checkpoint 拍新快照。

**`rollback` 只回滚元数据**（契约/台账/跳过/预算），**不动磁盘文件**。
文件改动要用 `git checkout` 或 `workspace-drop`。

> 为什么不合并成一件事：元数据回滚和文件回滚是两种风险，
> 混在一起会让人不敢用。

**进阶概念（原 12~19 条）** 见 SKILL.md 索引里的「条款三档 / 信任分 / 该不该拆子代理」：
条款三档 / 多方商讨 / 信任分 / 拆子代理 / 增补路径 / 工作目录 / 举证依据。

**最常用的三条**：条款三档（🔴S 违反即不合格 / 🟡A 可商量但要三条证据 / ⚪I 不算违反）、
信任分（初始 80，<40 冻结不派）、举证依据（`claim` 硬闸门）。

