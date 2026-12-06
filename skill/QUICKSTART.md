# 10 分钟上手

## 第一步永远是建目录

```bash
S=<skill目录>/scripts/orchestrate.py
PY=python   # 换成你的解释器

$PY $S work-init my-task
```

生成 `work/my-task/`，六个子目录：

| 目录 | 放什么 |
|---|---|
| `00-需求` | 用户要什么、边界在哪 |
| `01-契约` | 改哪些文件、怎么算完成 |
| `02-协作` | 派给谁、商讨了什么、子代理分工 |
| `03-记录` | 改了什么、遇到什么坑、**试过什么没用** |
| `04-产出` | 实际交付物 |
| `05-验收` | 三查三核、结论、未闭环清单 |

**这一步是动手之前做的**，不是事后补。事后补 = 记录的是回忆。

---

## 你只需要记四条命令

```bash
$PY $S doctor                        # 开工前自检
$PY $S strictness                    # 看三档怎么分
$PY $S work-check my-task --strict   # 收工前查（缺项或有未举证结论都拒）
$PY $S claims my-task                # 看哪些结论有据、哪些是推测
```

## 一条结论怎么登记

```bash
$PY $S claim my-task \
  --text   "calibrationDeal 全仓只有一处调用" \
  --verify "git -C <repo> grep -n calibrationDeal -- '*.cpp' '*.h'" \
  --expect "CommunicateCtrlForm.cpp:2496"
```

**它真的会去跑那条命令。** 跑不出 `--expect` 的内容 → 拒绝登记。

| 情况 | 结果 |
|---|---|
| 事实性断言（含"全仓/只有/都/唯一"等词）但没 `--verify` | **exit=4** |
| 含"可能/大概"但没标 `--as-speculation` | **exit=3** |
| 命令跑了但输出里没 `--expect` | **exit=5** |
| 结论说"只有 1 处"但输出 3 行 | **exit=7** |
| 取证命令里含 `rm` / 重定向 | **exit=9** |

**推测就老实标推测**，别混成事实 —— 推测只能当参考，不能拿去下判断。

---

## 完整一轮长什么样

### 你是需求方：写需求，不写文件清单

```markdown
## 用户原话
> 这块我不想要了，看看能不能去掉

## 我的解读
1. 分析这块有哪些入口
2. 查别处有没有等价实现
3. 能去就改代码

## 已明确的边界
- 整页保留，只精简局部
- 某个开关先别动
```

**注意这里没有 `allowed_paths`。** 那是执行方的活。

### 执行方：先交契约

```bash
$PY $S contract-draft my-task \
  --paths "src/a.cpp,src/a.h" \
  --done "编译 error=0|exe 晚于源码|该页仍能打开" \
  --rationale "只改这两个文件，因为其余依赖已满足" \
  --risks "a.h 是公共头，改错影响其它模块" \
  --assume "a.cpp 里没有隐藏的写文件逻辑" \
  --strict   "不许改白名单外文件::越界即不合格" \
  --advisory "优先复用现有函数" \
  --ignored  "本轮不改样式::已确认"
```

### 审核方（你或另一个 agent）：审形式

```bash
$PY $S contract-review my-task
```

**它会自动挑这些**：路径空 / 判据少 / 没写理由 / 没写风险 / 判据含"优化""更好"这类不可证伪词 /
该严格的写在参考档。

**形式过了还会提醒你人工看四件事**（机器查不出）：
漏没漏、多没多、判据真能证明需求吗、风险有没有被说小。

### 用户批准（**只有你能做**）

```bash
$PY $S contract-active my-task --by-user
```

执行方跑这条会报错（`exit=6`）：**"执行方自己把契约批成 active = 给自己放权，禁止。"**

### 干完活：验收

```bash
$PY $S review-paths /path/to/repo --expect "src/a.cpp,src/a.h"
```

**越界会直接判不合格（`exit=4`），并自动扣分。**

---

## 三条最容易踩的

### 1 契约里写目录等于没边界

```
❌ --paths "src/"          ← 整个 src 都能改
✅ --paths "src/a.cpp,src/a.h"
```

### 2 删入口 = 静默失效

编译能过、界面还在、点下去没反应。**要跑起来才发现。**

所以契约里必须写：**删这类东西前，先给"别处有等价实现"的 `文件:行号`。**

### 3 "我查过了"不是证据

验收时看到这三种，直接判不合格：

| 它说 | 你要 |
|---|---|
| "我查过了" | `文件:行号` |
| "应该没问题" | 编译输出 / 时间戳 / 数字 |
| "已完成" | 具体改了什么，改前改后 |

---

## 什么时候别用这套

| 情况 | 为什么 |
|---|---|
| 只读分析、查状态 | 没有"改坏"的风险 |
| 一遍能做完的小任务 | 流程成本大于收益 |
| 已有 CI 红灯兜底 | CI 比文档可靠 |

**判据一句话**：**改错了要不要赔？** 要赔 → 用；不用赔 → 直接做。

---

## 常用命令速查

```bash
$PY $S doctor                        # 开工前自检
$PY $S strictness                    # 三档定义
$PY $S trust-tables                  # 惩罚/加分/等级表
$PY $S trust <agent>                 # 某 agent 的分数与历史
$PY $S contract-show <node>          # 看契约全文
$PY $S contract-import <node> --from <契约文件>   # 导入已有契约
$PY $S work-init <node>              # 建工作目录
$PY $S work-check <node> --strict    # 查目录 + 查举证
$PY $S claim <node> --text ... --verify ... --expect ...  # 登记结论
$PY $S claims <node>                 # 结论台账
$PY $S review-paths <repo> --expect "<白名单>"   # 查越界
$PY $S should-split                  # 该拆子代理还是新开会话
```
