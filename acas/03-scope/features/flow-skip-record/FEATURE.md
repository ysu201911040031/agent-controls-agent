# 跳过留档

> **所属**：acas-scope · 范围授权
> **总管**：见 `../../SKILL.md`

# 做不了的跳过留档，不要停下等人

> 从 SKILL.md 拆出（按主题，一条机制一篇）。**怎么做**看这里，**什么时候用**看 SKILL.md。

### 5 做不了的**跳过留档**，不要停下等人

```bash
python scripts/orchestrate.py skip <节点> --item "btn_x" \
    --reason no-evidence --why "拿不出等价入口的 文件:行号" \
    --tried "查了 3 个目录，grep 0 命中"
```

**三种原因**（必须选一个）：

| reason | 含义 |
|---|---|
| `no-evidence` | 拿不出验收要求的证据 |
| `blocked` | 依赖外部条件没就绪（桥接不通 / 别人没提交） |
| `out-of-scope` | 需要动契约外的文件 |

```bash
python scripts/orchestrate.py skips <节点>      # 看清单
python scripts/orchestrate.py unskip <节点> --item "btn_x"   # 后续做掉了
```

**跳过 ≠ 失败。跳过 = 记一笔、继续做下一件。**
收工时 `work-check` 会把它们列进未闭环清单。

