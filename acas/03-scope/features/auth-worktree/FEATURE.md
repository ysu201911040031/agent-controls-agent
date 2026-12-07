# 隔离工作区

> **所属**：acas-scope · 范围授权
> **总管**：见 `../../SKILL.md`

# 动手前开独立 worktree，别在主仓库改

> 从 SKILL.md 拆出（按主题，一条机制一篇）。**怎么做**看这里，**什么时候用**看 SKILL.md。

### 6 动手前开**独立 worktree**，别在主仓库改

```bash
python scripts/orchestrate.py workspace <节点> --repo <主仓库> --allow-dirty
```

**为什么必须隔离**（2026-12-06 实测教训）：

执行方直接在主仓库改 → `git status` 里既有「它改的」也有「别人改的」
→ 验收时 `git diff` **分不清谁改了什么** → **整个越界检查失效**。

主流方案（Composio Agent Orchestrator / Orca / ZeroLabs）都用同一招：
每个 agent 一个独立 worktree + 独立分支。

**实测代价**：建 4.1 秒 / 占 28 MB（共享 `.git` 对象库，不复制）。

改完过闸：

```bash
python scripts/orchestrate.py workspace-check <节点>
# 契约外的改动 → exit=8，直接判不合格
# 第二次越界 → 提示 Strike 2，整个工作区丢掉
```

丢弃整个工作区（**改动全部消失，这是「可回退」的终极形式**）：

```bash
python scripts/orchestrate.py workspace-drop <节点> --force
```

