# 流程 3-8 步（要草案/审/批/派单/验收/收尾）

> **所属**：acas-core · 契约内核
> **总管**：见 `../../SKILL.md`

# 流程 第 3-8 步：要契约草案 / 审 / 批 / 派单 / 验收 / 收尾

> 从 SKILL.md 拆出（按主题，一条机制一篇）。**怎么做**看这里，**什么时候用**看 SKILL.md。

### 第 3 步 · 派单：要求执行方先交契约草案

**先判断：契约是不是已经有人写好了？**

| 情况 | 怎么做 |
|---|---|
| **用户已给出契约文件** | **`contract-import` 导入**（不要重新起草） |
| 没有契约 | 让执行方 `contract-draft` 起草 |

```bash
# 情况 A：用户已指定契约文件
python scripts/orchestrate.py contract-import <节点> \
    --from docs/CONTRACT-XXX.md \
    --paths "src/a.cpp,src/a.h" \
    --done "编译 error=0|该页仍能打开"
```

> **`--paths` / `--done` 强烈建议显式给。**
> 2026-12-06 实测：不显式给时靠正则从 markdown 猜，**把「不许改 `.cpp/.h/.ui`」抽成了可改路径** —— 完全相反。
> 正则只作兜底，猜错要核对。

`contract-import` 会做三件事：
1. 解析契约 → 写进 `state.json`
2. 生成 `01-契约/CONTRACT.md`
3. **据契约反推 `00-需求/BRIEF.md`**（`用户原话` 那段仍需人补）

```bash
# 情况 B：没有契约，让执行方起草
python scripts/orchestrate.py contract-draft <节点> --paths ... --done ...
```

派单正文必须含这三段（缺一段就会被自己的闸门拒）：

```markdown
【你不能做什么】
- 不许改 allowed_paths 之外的文件
- 不许自己把契约改成 active（改不动，会报错）
- 不许跳过验收就报完成

【你必须先交契约草案】
node-contract-draft <节点> --paths ... --done ... \
  --rationale ... --risks ... --assume ... \
  --strict "..." --advisory "..." --ignored "..."

【怎么算完成】（这几条抄自本 skill 的验收段）

【你判断，不要顺着我说】
```

**完成标准**：派单里三样齐全。**缺"不要顺着我说"这行 → 它不会纠正你的错误前提。**

### 第 4 步 · 审契约（重点挑四件事）

```bash
python scripts/orchestrate.py contract-review <节点>
```

机器查形式，**人工必须挑这四件**：

| # | 挑什么 | 不过就退回 |
|---|---|---|
| 1 | `allowed_paths` 有没有**漏** | 少了会被闸门拒，白跑一轮 |
| 2 | `allowed_paths` 有没有**多** | 多了就有越界空间，**最危险** |
| 3 | `done_when` 真能证明"需求满足了"吗 | 不是"改完了" |
| 4 | `risks` 里有没有"其实很严重但说成小问题"的 | |

**常见的"漏"**：改 `.cpp` 删了槽 → 必然要动 `.h` 声明；删控件 → 必然要动构造函数里的注册。

### 第 5 步 · 批准（用户批，或 Agent 自批但留痕）

```bash
# 用户批
python scripts/orchestrate.py contract-active <节点> --by-user

# Agent 自批（必须给理由和风险，且 ≤3 次）
python scripts/orchestrate.py contract-active <节点> \
    --by-agent manager \
    --why  "同一轮内发现漏了 .h，属增补范围" \
    --risk "只多改一个头文件，改错影响本模块编译"
```

**自批的四道硬上限**（见「核心概念 2」）：≤3 次 / ≤12 路径 / 不含删除 / 必须写 why+risk。

**完成标准**：状态变成 `active`。自批时终端会打 `⚠ **自批**（xxx）第 N/3 次`。

### 第 6 步 · 派单并确认真的送达

**"看起来成功"是最常见的假象**：点击成功、接口返回 ok，但对方根本没收到。

**完成标准**（两条同时满足）：
- [ ] 对方轮次 +1（不是"我点了发送"）
- [ ] 没有意外新增会话（想投进已有会话却新开了 = 分叉）

### 第 7 步 · 验收（三查，缺一条不算审过）

```bash
# ① 改了什么 + 是否越界
python scripts/orchestrate.py review-paths <仓库> --expect <白名单>

# ② 提交信息说清了吗
git -C <仓库> log --oneline -5

# ③ 工作区干净吗
git -C <仓库> status --porcelain
```

再核三件内容：

| # | 核什么 | 不过就退 |
|---|---|---|
| 1 | 它说做了的，**有证据吗**（编译 error 数 / 产物时间戳 / 行号） | 只有"已完成"三个字 → 退 |
| 2 | 它说没做的，**是不是该做**（拿"被打断"当理由跳过验证 = 不合格） | 退 |
| 3 | 它有没有**多做**（顺手重构、改别的文件、造假凑数） | 退 |

**完成标准**：三查 + 三核全部有输出记录。

### 第 8 步 · 记分与收尾

```bash
python scripts/orchestrate.py trust-tables          # 看惩罚/加分表
python scripts/orchestrate.py trust <agent>         # 看历史
```

越界会被**自动扣分**（`review-paths` 检出越界时自动记）。
需要人工判定的扣分**必须有独立 agent 复核**（不能自己和执行方互判）。

