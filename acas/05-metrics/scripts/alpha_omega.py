# -*- coding: utf-8 -*-
"""α/Ω 递归自优化 —— 第 1 步：把「契约写得好不好」变成可算的数。

设计原则（为什么先做评分，后做优化）：
  原论文的 Φ(G) = M(G, O(G(I), Ω)) 只说了"收敛到不动点"，
  **没说怎么知道自己变好了**。没有度量，G_{n+1} 比 G_n 好在哪无法判定，
  循环就退化成"每次重写一遍，看起来更高级了"。

  所以顺序必须是：**先证明能测，再证明能优化。**

评分必须由机器算，不能 AI 自评 —— 自评就是"自己批自己"，
和 DSH 自抬信任分是同一个病。

用法：
  python alpha_omega.py score [--state <path>] [--min-n 5]
  python alpha_omega.py rules            # 列出可优化的规则条目
"""
import argparse
import json
import sys
from pathlib import Path

STATE_DEFAULT = Path.home() / ".workbuddy/skills/agent-delegation-contract/scripts/state.json"


def load(state: Path) -> dict:
    if not state.exists():
        print(f"[错误] 找不到 state 文件：{state}", file=sys.stderr)
        sys.exit(3)
    return json.loads(state.read_text(encoding="utf-8"))


def node_signals(n: dict) -> dict:
    """从一个节点提取 5 个可观测信号。"""
    claims = n.get("claims") or []
    receipts = n.get("receipts") or []
    rl = n.get("review_log") or []
    ws = n.get("ws_failures") or []
    skips = n.get("skipped") or []

    # S1 一次过：有 accepted 的回收单，且没有 rework
    rework = int(n.get("receipt_repairs") or 0)
    accepted = bool(receipts) and any(
        str(r.get("status") or "").lower() in ("accepted", "ok", "pass")
        for r in receipts
    )
    s1 = 1.0 if (accepted and rework == 0) else 0.0

    # S2 判据被顶回：review_log 里 action 含 "reject" / "rework" 的条数
    s2 = sum(1 for x in rl
             if any(k in str(x.get("action") or "").lower()
                    for k in ("reject", "rework", "pushback", "顶回")))

    # S3 越界：ws_failures 里 reason 含越界的
    s3 = sum(1 for x in ws
             if any(k in json.dumps(x, ensure_ascii=False)
                    for k in ("越界", "out_of_scope", "allowed_paths")))

    # S4 返工轮次
    s4 = rework

    # S5 咨询次数：review_log 里 action 含 "ask"/"question"/"consult"
    s5 = sum(1 for x in rl
             if any(k in str(x.get("action") or "").lower()
                    for k in ("ask", "question", "consult", "咨询")))

    return {
        "node": n.get("name") or "?",
        "state": n.get("state"),
        "S1_pass_first": s1,
        "S2_criteria_pushed_back": s2,
        "S3_out_of_scope": s3,
        "S4_rework_rounds": s4,
        "S5_consultations": s5,
        "claims": len(claims),
        "receipts": len(receipts),
        "skips": len(skips),
        "has_data": bool(claims or receipts or rl or ws),
    }


def score_node(sig: dict, n_max_s2: int, n_max_s4: int, n_max_s5: int) -> float:
    """单节点评分。归一化用全样本最大值，避免"绝对值大小"影响判断。"""
    def norm(v, m):
        return (v / m) if m > 0 else 0.0

    return (100.0
            + 30.0 * sig["S1_pass_first"]
            - 15.0 * norm(sig["S2_criteria_pushed_back"], n_max_s2)
            - 25.0 * sig["S3_out_of_scope"]
            - 10.0 * norm(sig["S4_rework_rounds"], n_max_s4)
            - 5.0 * norm(sig["S5_consultations"], n_max_s5))


def cmd_score(a) -> int:
    d = load(Path(a.state))
    nodes = d.get("nodes") or {}

    sigs = []
    for name, n in nodes.items():
        n2 = dict(n)
        n2["name"] = name
        sigs.append(node_signals(n2))

    with_data = [s for s in sigs if s["has_data"]]
    print(f"# α 评分 · 契约规则集的质量\n")
    print(f"  节点总数 {len(sigs)}　有数据 {len(with_data)}　"
          f"要求最少 {a.min_n}")

    if len(with_data) < a.min_n:
        print()
        print(f"[数据不足] 只有 {len(with_data)} 个节点有数据，"
              f"不到 {a.min_n}，**不计算总分**。")
        print(f"          为什么不算：样本太少时任何分数都不可信，")
        print(f"          算出来的数会被当成「已经验证过了」—— 那比没有更糟。")
        print()
        print("  各节点原始信号（仅供查看，不是分数）：")
        for s in sigs:
            mark = "有数据" if s["has_data"] else "空"
            print(f"    {s['node']:<18} state={str(s['state']):<10} {mark}  "
                  f"claims={s['claims']} receipts={s['receipts']} "
                  f"S2={s['S2_criteria_pushed_back']} S3={s['S3_out_of_scope']} "
                  f"S4={s['S4_rework_rounds']}")
        return 4

    mx2 = max((s["S2_criteria_pushed_back"] for s in with_data), default=0)
    mx4 = max((s["S4_rework_rounds"] for s in with_data), default=0)
    mx5 = max((s["S5_consultations"] for s in with_data), default=0)

    print()
    print(f"  {'节点':<18}{'S1一次过':>9}{'S2顶回':>8}{'S3越界':>8}"
          f"{'S4返工':>8}{'S5咨询':>8}{'score':>9}")
    print("  " + "-" * 68)

    total = 0.0
    for s in with_data:
        sc = score_node(s, mx2, mx4, mx5)
        total += sc
        print(f"  {s['node']:<18}{s['S1_pass_first']:>9.0f}"
              f"{s['S2_criteria_pushed_back']:>8}{s['S3_out_of_scope']:>8}"
              f"{s['S4_rework_rounds']:>8}{s['S5_consultations']:>8}"
              f"{sc:>9.1f}")

    avg = total / len(with_data)
    print("  " + "-" * 68)
    print(f"  {'平均':<18}{'':>41}{avg:>9.1f}")
    print()
    print(f"  基线 100 分。高于 100 = 一次过率高且没越界；低于 100 = 有扣分项。")
    print(f"  **权重依据**：S3 越界 -25（唯一不可逆）> S2 判据错 -15"
          f"（说明规则本身错）> S4 -10 > S5 -5")
    print()
    print(f"  归一化基准：S2 max={mx2}  S4 max={mx4}  S5 max={mx5}")
    return 0


def cmd_rules(a) -> int:
    print("""# 可优化的规则条目（Ω 只能改这些，不能改评分函数）

| # | 规则 | 在哪个文件 | 出错表现 |
|---|---|---|---|
| R1 | 判据必须"锁定到具体文件"而非全仓 grep | acceptance.md | S2 上升（执行方顶回"全仓到不了 0"）|
| R2 | done_when 必须可证伪 | contract-lifecycle.md | S2 上升 |
| R3 | allowed_paths 必须含所有间接改动文件 | contract-lifecycle.md | S3 上升（越界）|
| R4 | 派单必须写"删控件要先问" | flow-step-3-8.md | S3 上升 |
| R5 | 需求说明必须有"非目标"段 | flow-step-0-2.md | S4 上升（顺手扩展导致返工）|

**Ω 的硬约束（防自欺）**：
  ① Ω 不能改评分函数 —— 否则等于改考卷让自己及格
  ② 每轮必须保留上一版快照 —— 回退要一条命令能还原
  ③ score 只统计已验收节点 —— 否则把做砸的节点标成未完成就能刷分

**Ω 的输出必须是数字**，例：
  R1 在 3 次里被顶回 3 次 → 误判率 100% → 该改
  R2 在 5 次里被顶回 0 次 → 不用动
""")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="alpha_omega")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("score", help="算 α（契约规则集）的评分")
    p.add_argument("--state", default=str(STATE_DEFAULT))
    p.add_argument("--min-n", dest="min_n", type=int, default=5,
                   help="少于这么多个有数据的节点就拒绝算分（默认 5）")
    p.set_defaults(fn=cmd_score)

    p = sub.add_parser("rules", help="列出可优化的规则条目与防自欺约束")
    p.set_defaults(fn=cmd_rules)

    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
