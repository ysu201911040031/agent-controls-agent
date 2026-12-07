# ACAS · Agent Contract & Audit System

> 把「怎么管住另一个 AI Agent」拆成 **6 个总管 × 30 个功能** 的可插拔结构。
> **每个总管管自己的功能，功能之间不互相引用。**

---

## 结构（总管 → 功能，两层）

```
ACAS/
├── 01-core/                        ← 总管（supervisor）
│   ├── SKILL.md                    ← 路由表：你想干什么 → 看哪个功能
│   ├── manifest.json               ← 机器可读：功能清单 + 摘要
│   ├── features/                   ← 功能（worker）
│   │   ├── contract-us/
│   │   │   ├── FEATURE.md          ← 本体
│   │   │   └── meta.json           ← 3 行摘要（总管只读这个）
│   │   └── ...
│   └── scripts/orchestrate.py      ← 该包专属脚本
├── 02-proof/  ...  06-research/
├── _archive/                       ← 历史版本
├── check_structure.py              ← 结构验证
└── README.md
```

**「总管 → 功能」两层。功能之内不再嵌套。**

---

## 6 个总管 × 30 个功能

| # | 包 | 总管管什么 | 功能数 | 可卸？ |
|---:|---|---|---:|---|
| 1 | `01-core` **契约内核** | 契约怎么定、怎么批、怎么走完流程 | 10 | ⚠️ 内核 |
| 2 | `02-proof` **举证验收** | 它说做完了，怎么证明是真的 | 5 | ✅ |
| 3 | `03-scope` **范围授权** | 能动多大范围、能动多久、越界什么后果 | 7 | ✅ |
| 4 | `04-dispatch` **派单生成** | 派单怎么写，它才真的照做 | 2 | ✅ |
| 5 | `05-metrics` **度量与自优化** | 这套规则有没有变好，人还要管多少 | 2 | ✅ |
| 6 | `06-research` **调研结论** | 为什么这样设计，别人怎么做的 | 4 | ✅ 叶子 |

明细见各包 `SKILL.md` 的**路由表**。

---

## 为什么这样拆（依据 GitHub 上的 supervisor 模式）

不是自己想的，是读了 `ai-agent-handbook` 的 supervisor-pattern 等材料后落地的：

| 原文结论 | 我的落地 |
|---|---|
| **「Supervisor 的上下文是真正的瓶颈」** | 总管**只读 `meta.json` 的 3 行摘要**，不读 `FEATURE.md` 全文 |
| **「Worker 只回结论 + 引用 + 指针」** | 每个功能有 `meta.json`，正文在 `FEATURE.md` 里按需下钻 |
| **「层级过深要质疑，三层以上强烈质疑」** | **只做两层**（总管→功能），功能之内不再嵌套 |
| **「星型拓扑：Worker 之间互不通信」** | 功能之间**不互相引用**，全部经总管路由 |
| **「任务描述质量 = 系统上限」** | 每个 `SKILL.md` 带**派发模板**（问的时候该带哪四项）|
| **「给 Supervisor 配放弃策略」** | 每个包有**降级路径**，找不到就凑合，不无限找 |

---

## 怎么用

```
① 打开对应包的 SKILL.md
② 看路由表找到功能 id
③ 读 features/<id>/FEATURE.md
```

**总管不会让你读完 30 个功能。** 路由表就是全部入口。

---

## 验证

```bash
python check_structure.py
```

五查：

| # | 查什么 | 防什么 |
|---|---|---|
| ① | 总管有降级路径、有路由表、≤140 行 | 总管又装成大堆 |
| ② | 每个功能有 `FEATURE.md` + `meta.json` 且摘要有内容 | 出现空壳 |
| ③ | `manifest.json` 与磁盘一致 | 清单和实物不符 |
| ④ | 路由表里的 id 真实存在 | 写错 id 找不到 |
| ⑤ | 每个 `FEATURE.md` ≥10 行 | 上次那种 3 行空壳 |

**当前：包 6 / 总管 6 / 功能 30 / FAIL 0 / WARN 0**

---

## 可插拔

| 卸掉 | 后果 |
|---|---|
| `02`–`06` 任一 | `01-core` 照常跑，只是少了那部分能力 |
| `01-core` | ⚠️ 只剩手写契约（降级路径见其 `SKILL.md`）|
| `06-research` | **完全无影响**（纯参考）|

**每个包的 `SKILL.md` 都有「本包缺失时（降级路径）」一节**，写明怎么凑合、代价是什么。

---

## 版本历史

| 版本 | 结构 | 位置 |
|---|---|---|
| v1 | 单体：98 行 SKILL + 30 篇 references（3979 行）| `_archive/origin-agent-delegation-contract/` |
| v2 | 6 包扁平：每包 SKILL + references/ | `_archive/v2-plugins-6/` |
| **v3** | **6 总管 × 30 功能**（当前）| 根目录 |

**v1 完整保留**：所有原始 references 逐字都在 `_archive/origin-agent-delegation-contract/`。

---

## 命名

`ACAS` = **A**gent **C**ontract & **A**udit **S**ystem
（契约 + 审计。这个名字是我起的，不是既有标准。）
