# 两个机制的实现细节

> 从 SKILL.md 拆出（正文超过 800 行硬上限）。
> 这两节讲的是「为什么这么实现」，不是「怎么用」。用法在 SKILL.md 的概要段。

## 证据要**完整落盘**，state 只存引用 + hash

```bash
orchestrate.py claim <节点> --text T --verify CMD --expect S
# 输出：证据全文 → 03-记录/evidence/001.txt
#       sha256 794686fe…（state 里只存引用，不存全文）
```

**为什么改**（原来是 `"output": out[:4000]`）：

Qt 场景里**编译错误 / grep 全仓结果经常几千行**，一截断，
「这条结论有据」就变成「这条结论有前半段据」。

| 落盘什么 | state 存什么 |
|---|---|
| `03-记录/evidence/NNN.txt`：**原始输出，不截断** | `evidence_file`（相对路径）|
| 带表头：结论 / 命令 / 退出码 / 行数 / sha256 | `evidence_sha256`（校验用）|
| | `output_chars` / `output_lines` |
| | `output_head`（前 3 行，方便人扫，**不是证据本体**）|

**被拒的 claim 也落盘**（`NNN-rejected.txt`），并记进 `claims`（`kind="rejected"`）。

> 因为**失败的尝试也是证据** —— autoloop 的 #211 就是靠「每次尝试的 usage 分别看」
> 才算清 111 万 Token 的。而且被拒时最该看的是「当时命令到底看到了什么」。

**这条抄了两个**：
- CrewAI `deferred_tool_result_reader.py`：超大工具结果外置，上下文只放引用
- autoloop 能力凭据：凭据不落 state，落推导/引用（它是 HMAC，我用 sha256）

---

## 预算超限 → **不许再派活**，要求交答案

```bash
orchestrate.py dispatch-note <节点>    # 预算超限时 exit=10
```

**依据 CrewAI `agent_executor.py` 的做法**：`max_iter` 超限时**强制要答案**而不是报错。

> 报错会让整轮卡住；强制收口能**拿到已有成果**。

超限时的提示：
> **不要再派新活，直接交回收单**（`receipt`）。
> 把没做完的写进 `not_done`，下一轮再继续 —— 这样已有成果不丢。

---
