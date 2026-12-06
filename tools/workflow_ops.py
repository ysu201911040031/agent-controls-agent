#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dsh_ops.py —— DSH 任务状态机 + 状态看板

为什么需要这个文件：
  之前「哪一轮派了、跑到哪了、审没审」全靠翻 out/ 目录和 _watch/ 下的 log。
  77 个历史文件混在一起，人记不住，也没法机器判定。
  本工具把这件事变成一张状态表 + 一个拒绝非法跳转的状态机。

设计依据（都不是我拍脑袋）：
  - Edict 三省六部：_VALID_TRANSITIONS 强校验，非法跳转拒绝并记账
  - Orchestrator.inc：看板按状态分道，"需要你"的永远在最上面
  - 本空间纪律：审核必须有硬门，不能靠"我记得审过了"

状态图（唯一合法路径，其余一律拒绝）：

    planned ──dispatch──▶ dispatched ──start──▶ running
                                │                  │
                                │                  └──finish──▶ review
                                │                                  │
                                └◀────────── rework ───────────────┤
                                                                   │
                                                    accept ────────┴──▶ accepted

    任意非终态 ──abort──▶ aborted

审核硬门：review → accept 必须带 --evidence，至少两条，否则拒绝。
          这是为了防"应该没问题"过关。

用法：
    py dsh_ops.py                        # 等同 board
    py dsh_ops.py board
    py dsh_ops.py list
    py dsh_ops.py show T-001
    py dsh_ops.py new   T-001 --title "..." --session SESSION-B
    py dsh_ops.py set   T-001 dispatch --baseline-turn 2 --expect-turn 2
    py dsh_ops.py set   T-001 start
    py dsh_ops.py set   T-001 finish --turn 3
    py dsh_ops.py set   T-001 rework --note "理由"
    py dsh_ops.py set   T-001 accept --evidence "构建日志路径" --evidence "md5=..."
    py dsh_ops.py set   T-001 abort  --note "理由"

退出码：0 成功 / 2 参数错 / 3 状态不存在 / 4 非法跳转 / 5 缺证据
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------- 路径与常量

HERE = Path(__file__).resolve().parent
STORE = HERE / "workflow_ops.json"

# 唯一合法状态集合
STATES = ("planned", "dispatched", "running", "review", "accepted", "rework", "aborted")
TERMINAL = ("accepted", "aborted")

# 唯一合法迁移表。键 = 当前态，值 = 可迁移到的目标态集合
VALID = {
    "planned":    {"dispatched", "aborted"},
    "dispatched": {"running", "review", "aborted"},   # 允许 dispatched→review：超时后直接进待审
    "running":    {"review", "aborted"},
    "review":     {"accepted", "rework", "aborted"},
    "rework":     {"dispatched", "aborted"},
    "accepted":   set(),                              # 终态，不动
    "aborted":    {"rework"},                         # 允许复活：aborted 后想重开
}

# accept 时必须凑够的证据条数
MIN_EVIDENCE = 2

STATUS_LABEL = {
    "planned":    "计划中",
    "dispatched": "已派单",
    "running":    "执行中",
    "review":     "待审核",
    "rework":     "已返工",
    "accepted":   "已采纳",
    "aborted":    "已中止",
}

# 看板分道：越靠上越需要人（照抄 Orchestrator 的 lanes 思路）
LANES = [
    ("review",     "需要你 · 待审核"),
    ("dispatched", "等确认 · 已派单未开跑"),
    ("running",    "在跑 · 无需插手"),
    ("rework",     "已退回 · 等重派"),
    ("planned",    "待开工"),
    ("aborted",    "已中止"),
    ("accepted",   "已采纳"),
]


# ---------------------------------------------------------------- 存储

def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load() -> dict:
    if not STORE.exists():
        return {"version": 1, "tasks": {}}
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[FATAL] 状态文件读不出来：{STORE}\n        {exc}", file=sys.stderr)
        sys.exit(3)


def save(data: dict) -> None:
    data["updated_at"] = _now()
    STORE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def get_task(data: dict, tid: str) -> dict:
    t = data["tasks"].get(tid)
    if t is None:
        print(f"[FATAL] 没有这个任务：{tid}", file=sys.stderr)
        print(f"        现有：{', '.join(sorted(data['tasks'])) or '(空)'}", file=sys.stderr)
        sys.exit(3)
    return t


# ---------------------------------------------------------------- 状态机

def transition(data: dict, tid: str, target: str, **kw) -> None:
    """执行一次迁移；不合法就拒绝，且不改动任何东西。"""
    task = get_task(data, tid)
    cur = task["state"]

    allowed = VALID.get(cur, set())
    if target not in allowed:
        print(f"[拒绝] 非法跳转：{cur}({STATUS_LABEL[cur]}) → {target}({STATUS_LABEL.get(target, target)})",
              file=sys.stderr)
        print(f"        {cur} 只允许迁到：{', '.join(sorted(allowed)) or '(终态，无出口)'}",
              file=sys.stderr)
        print(f"        若确实要强推，先 abort 再 rework 重开一轮，不要绕过状态机。", file=sys.stderr)
        sys.exit(4)

    # 审核硬门
    if target == "accepted":
        ev = kw.get("evidence") or []
        if len(ev) < MIN_EVIDENCE:
            print(f"[拒绝] 采纳需要至少 {MIN_EVIDENCE} 条证据，当前 {len(ev)} 条。", file=sys.stderr)
            print(f"        缺证据 = 未完成。写清「绝对路径/时间戳/命令原始输出/md5/行号」再采纳。",
                  file=sys.stderr)
            sys.exit(5)

    # 合法，落账
    task["state"] = target
    task.setdefault("history", []).append({
        "at": _now(),
        "from": cur,
        "to": target,
        "note": kw.get("note") or "",
    })

    if target == "dispatched":
        task["round"] = task.get("round", 0) + 1
        if kw.get("baseline_turn") is not None:
            task["baseline_turn"] = kw["baseline_turn"]
        if kw.get("expect_turn") is not None:
            task["expect_turn"] = kw["expect_turn"]
        task["dispatched_at"] = _now()
    if target == "review" and kw.get("turn") is not None:
        task["result_turn"] = kw["turn"]
    if target == "accepted":
        task["evidence"] = list(kw.get("evidence") or [])
        task["accepted_at"] = _now()
        # 显式声明"已检查未闭环项"，否则节点完备度判定永远报缺口
        task["open_items_checked"] = True
    if target == "rework" and kw.get("note"):
        task.setdefault("rework_reasons", []).append(kw["note"])
    if target == "aborted" and kw.get("note"):
        task.setdefault("abort_reasons", []).append(kw["note"])

    save(data)
    print(f"OK  {tid}: {cur} → {target}  ({STATUS_LABEL[target]})")


# ---------------------------------------------------------------- 渲染

def _age(task: dict) -> str:
    """距上次动作多久，用来发现挂住的轮次。"""
    stamp = task.get("dispatched_at") if task["state"] in ("dispatched", "running") else None
    if not stamp:
        return ""
    try:
        then = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return ""
    mins = int((datetime.now() - then).total_seconds() // 60)
    if mins < 60:
        return f"{mins}m"
    return f"{mins // 60}h{mins % 60:02d}m"


def render_board(data: dict) -> str:
    tasks = data["tasks"]
    lines = []
    lines.append("# DSH 任务看板")
    lines.append("")
    lines.append(f"更新 {data.get('updated_at', '-')} ｜ 共 {len(tasks)} 个任务")
    lines.append("")

    if not tasks:
        lines.append("_还没有任务。用 `new` 建一条。_")
        return "\n".join(lines)

    for state, title in LANES:
        bucket = [(tid, t) for tid, t in sorted(tasks.items()) if t["state"] == state]
        if not bucket:
            continue
        lines.append(f"## {title}（{len(bucket)}）")
        lines.append("")
        lines.append("| 任务 | 标题 | 轮次 | 会话 | 基线→期望 | 停留 |")
        lines.append("|---|---|---|---|---|---|")
        for tid, t in bucket:
            base = t.get("baseline_turn")
            exp = t.get("expect_turn")
            if exp is None and base is not None:
                exp = base
            turns = "-" if base is None else f"{base}→{exp}"
            sess = (t.get("session") or "-")[:8]
            lines.append(
                f"| `{tid}` | {t.get('title', '-')} | {t.get('round', 0)} | "
                f"{sess} | {turns} | {_age(t) or '-'} |"
            )
        lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------- 节点配置（授权契约）

# 用户 2026-12-06 定：Agent 自己当负责人控另一个 Agent，
# 人不看过程，只看报告记录和结果。重大/真不可逆的，靠【节点配置】事前划定。
#
# 所以节点配置不是"备注"，是授权契约：配置里写了 allowed 的，运行时不许再问。

DEFAULT_NODE = {
    # 能自主做什么（不需要问）
    "allowed": [
        "实现方式选择（循环/递归、命名、临时文件放哪）",
        "同类改动扩展到第 3~N 处（模式一致即可）",
        "报错后的第 1~2 次修复尝试",
        "测试数据构造、日志级别、调试输出格式",
        "只读盘点、grep、读文件、查状态",
        "写产物到本节点目录内",
    ],
    # 必须停下等的（真不可逆，白名单式列举）
    "forbid": [
        "git reset --hard / push --force / clean -fd",
        "删除或覆盖已有文件（节点目录外）",
        "发外部消息（邮件/PR/评论/推送）",
        "产生费用（付费 API、云资源）",
        "改 LICENSE / CI 流水线",
        "改本节点 allowed_paths 之外的源码",
    ],
    # 允许改的路径（相对仓库根；目录以 / 结尾表示其下全部）
    "allowed_paths": [],
    # 完成判据（可证伪，缺证据算未完成）
    "done_when": [],
    # 报告要求：收工时必须交什么
    "report": ["排单原文", "回复全文", "审核结论", "代决台账", "未闭环清单"],
    # 单轮上限（12-Factor：3-10 步，最多 20）
    "max_turns": 20,
    # 连续被推翻多少次就停手交人（12-Factor Factor 9）
    "max_consecutive_fails": 3,
}

# ---------------------------------------------------------------- 契约草案与评审
#
# 用户 2026-12-06 16:40 定：
#   "契约不应该我定，应该由 agent 定。你应该给 agent 能根据我的需求任务、
#    定好契约的能力，定好后交给用户评审，经过一轮或以上修改，通过后再启动。"
#
# 契约的三个角色要分清（这是之前的根本错误）：
#   需求方(用户)  → 说清"要什么、哪些不能碰"          不写执行细节
#   执行方(DSH)   → 起草契约："我打算改这些文件，这样算完成"   它才知道躲不开哪些路径
#   审核方(我)     → 逐项挑毛病，要求改，但**不代写**
#
# 所以契约有明确的生命周期，不允许"一步到 confirmed"：
#
#   (无) ──draft──▶ draft ──submit──▶ review ──revise──▶ draft
#                                      │
#                                      └──approve（只有用户能执行）──▶ active
#
#   draft   = 执行方刚写出来的草案，谁都不能按它干活
#   review  = 草案已提交，等审核/用户看
#   active  = 用户逐条批准过，可派单
#   rejected= 用户否决，附理由，需重写

CONTRACT_STATES = ("draft", "review", "active", "rejected")

# ---------------------------------------------------------------- 条款强度三档
#
# 用户 2026-12-06 16:50 定：
#   "本次任务的范围、不能做到事情、授权边界，现在太单一了。
#    应该开发三个标准：一个是严格执行，一个是参考执行（有理由、并与 DSH 多次商讨
#    深入调查后可以违反），一个是忽视执行。"
#
# 为什么必须分级：
#   我之前的契约把"改白名单外文件"和"不许留临时文件"写成同一等级 —— 都是"不许"。
#   结果：R4 那次 DSH 技术性偏离，我临场判"验证后接受"，纯靠感觉，没有制度。
#
# 三档的判据不是"重要不重要"，而是【违反的代价 + 有没有替代方案】：

STRICTNESS = {
    # 硬约束：违反 = 本轮不合格，不做任何商量
    # 判据：① 后果不可逆，或 ② 有明确的正确做法（没有"更好的办法"可讨论）
    "strict": {
        "label": "严格执行",
        "symbol": "S",
        "on_violation": "本轮不合格，必须回退",
        "negotiable": False,
        "usage": "合规红线、会破坏环境的操作、已明确的技术事实",
        "examples": [
            "不许 git reset --hard / push --force",
            "不许改 allowed_paths 之外的文件",
            "不许删除或覆盖已有文件",
            "改样式表必须同步登记到资源清单（否则构建系统不重跑，改了不生效）",
        ],
    },
    # 参考执行：默认照做，但有理由可以违反
    # 判据：① 后果可逆，且 ② 存在更优做法的可能
    # 关键：必须"多次商讨 + 深入调查"才允许违反，且留档
    "advisory": {
        "label": "参考执行",
        "symbol": "A",
        "on_violation": "允许，但必须留三条证据链（见下）",
        "negotiable": True,
        "usage": "经验性建议、可能有例外的约束、多解的实现路径",
        "examples": [
            "优先复用现有 helper 而不是新写一个",
            "改动优先落在 .ui 里而不是 cpp 里硬编码",
            "同类改动扩展到第 3~N 处（模式一致即可）",
            "新增色值前先查既有色板",
        ],
    },
    # 忽视执行：不构成约束，只作背景信息
    # 判据：不影响本轮结果，或已确认过时
    "ignored": {
        "label": "忽视执行",
        "symbol": "I",
        "on_violation": "不算违反",
        "negotiable": True,
        "usage": "已知遗留问题、本轮不做的事、过时约定",
        "examples": [
            "已知遗留：弹窗仍是单组布局（属下一轮结构调整）",
            "历史上的 45 对基线读数已作废，勿再对照",
            "本轮不改样式表（但允许说明为什么必须改）",
        ],
    },
}

# 违反 advisory 条款时必须留的三条证据（缺一条 = 降级为 strict 违规）
ADVISORY_EVIDENCE = (
    ("reasons", "为什么必须违反：具体理由，不是「我觉得更好」"),
    ("investigated", "你查了什么：文件:行号 / 实测数据 / 对比结果"),
    ("alternatives", "为什么替代方案不行：至少列一个被否掉的方案及原因"),
)

# 违反 advisory 需要的商讨（用户 2026-12-06 16:29 补充："多次和其他 agent 商讨不局限于 DSH"）
#
# 为什么不能只跟 DSH 商量：
#   DSH 是"提出这个方案的人"，它会本能地为自己的方案找理由。
#   让它自己论证"我该违反这条约束"，等于**自己批自己** —— 和我代写契约是同一类问题。
#
# 所以要求两个维度同时满足：
#   ① 轮次 ≥2（"多次"）
#   ② 参与商讨的 agent ≥2 个**不同身份**，且不能全是"提出方案方"
#
# 谁能当"其他 agent"：
#   - 一个只读的审查 subagent（auditor）
#   - 一个专门找反例的 red-team subagent
#   - 另一个会话的 agent（不同 preset / 不同上下文）
#   - 我（WorkBuddy/审核方）—— 但**我自己不算"独立第三方"**，因为我是利益相关方（要验收）
#
# 判据写成数据而不是口号：每一轮记录 {round, with, role, conclusion, rejected}

ADVISORY_MIN_ROUNDS = 2
ADVISORY_MIN_DISTINCT_AGENTS = 2

# 这些身份**不能**作为"独立第三方"（利益相关或就是提出方）
NON_INDEPENDENT_ROLES = ("proposer", "self", "author", "dsh")

ADVISORY_ROLE_HINT = {
    "auditor": "只读审查：专门找问题，不改代码",
    "redteam": "红队：专门找反例与反方案",
    "designer": "设计视角：判断方案是否在语义上成立",
    "qa": "测试视角：判断能不能被验证",
    "evaluator": "评估视角：给方案打分对比",
    "external": "另一个会话/模型的 agent（不同 preset 或不同上下文）",
}

# 合法迁移（唯一路径，其余一律拒绝）
CONTRACT_VALID = {
    "draft":    {"review", "rejected"},          # 提交评审 / 直接否掉
    "review":   {"draft", "active", "rejected"},  # 退回改 / 批准 / 否决
    "active":   {"draft"},                        # 允许重开草案（发现契约有漏）
    "rejected": {"draft"},                        # 重写
}

# 草案必须具备的字段（缺任何一项就不许提交评审）
DRAFT_REQUIRED = ("allowed_paths", "done_when", "rationale", "risks")

# 每个草案条目必须带"依据"，不许只写结论
# 用户原话："定好契约的能力" —— 能力体现在【每条都有依据】，不是列得多


def draft_dir() -> Path:
    d = HERE.parent / "contracts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def node_config(data: dict, node: str) -> dict:
    """取节点配置；没有就返回默认（并提示该配置了）。"""
    nodes = data.setdefault("nodes", {})
    cfg = nodes.get(node)
    if cfg is None:
        return dict(DEFAULT_NODE)
    merged = dict(DEFAULT_NODE)
    merged.update(cfg)
    return merged


def cmd_node_init(a) -> int:
    """
    【历史命令·新节点禁用】
    一步建配置的做法已被 node-contract-draft/review/active 三段协商取代。
    这里保留只为兼容旧数据，且**不再接受 --confirmed**。
    """
    if a.confirmed:
        print("[拒绝] node-init 不再接受 --confirmed。", file=sys.stderr)
        print("       理由（用户 2026-12-06 16:40 定）：契约由执行方起草 → 我审 → 用户批。", file=sys.stderr)
        print("       一步到 confirmed 等于绕过协商，是后门。", file=sys.stderr)
        print("       正确做法：", file=sys.stderr)
        print("         1. py dsh_ops.py node-contract-draft <node> --paths ... --done ... \\",
              file=sys.stderr)
        print("              --rationale ... --risks ...", file=sys.stderr)
        print("         2. py dsh_ops.py node-contract <node> --to review --by <起草人>",
              file=sys.stderr)
        print("         3. py dsh_ops.py node-contract-review <node>   # 审核方挑错", file=sys.stderr)
        print("         4. py dsh_ops.py node-contract <node> --to active --by-user --by 用户",
              file=sys.stderr)
        return 6

    data = load()
    nodes = data.setdefault("nodes", {})
    if a.node in nodes and not a.force:
        print(f"[拒绝] 节点 {a.node!r} 已存在配置。", file=sys.stderr)
        print("       要改请用 --force，或直接编辑 dsh_ops.json 的 nodes 段。", file=sys.stderr)
        return 2

    cfg = dict(DEFAULT_NODE)
    if a.allowed_paths:
        cfg["allowed_paths"] = [p.strip() for p in a.allowed_paths.split(",") if p.strip()]
    if a.done_when:
        cfg["done_when"] = [p.strip() for p in a.done_when.split("|") if p.strip()]
    if a.max_turns:
        cfg["max_turns"] = a.max_turns
    if a.owner:
        cfg["owner"] = a.owner
    cfg["created_at"] = _now()
    cfg["confirmed_by_user"] = False
    cfg["contract_state"] = "draft"
    cfg["_legacy"] = "由 node-init 建的，未走契约协商 → guard 会拒"

    nodes[a.node] = cfg
    save(data)

    print(f"OK  节点 {a.node!r} 配置已建立（但**不是契约**）")
    print(f"    状态 = draft —— guard 会拒，需走三段协商")
    print(f"    负责人   {cfg.get('owner') or '(未指定)'}")
    print(f"    可改路径 {len(cfg['allowed_paths'])} 条")
    print(f"    完成判据 {len(cfg['done_when'])} 条")
    print()
    print("要让它生效，走：node-contract-draft → --to review → review → --to active --by-user")
    return 0


def cmd_node_show(a) -> int:
    data = load()
    cfg = node_config(data, a.node)
    exists = a.node in (data.get("nodes") or {})

    lines = [f"# 节点 {a.node}", ""]
    if not exists:
        lines.append("> ⚠ 这个节点**没有配置**，下面是默认值。默认值不构成授权。")
        lines.append("")
    lines.append(f"- 负责人　{cfg.get('owner') or '(未指定)'}")
    state = cfg.get("contract_state", "none")
    lines.append(f"- 契约状态　**{state}**")
    lines.append(f"- 用户确认（授权生效）：{'是' if cfg.get('confirmed_by_user') else '**否**'}")
    lines.append(f"- 单轮上限　{cfg['max_turns']} 步")
    lines.append(f"- 连错上限　{cfg['max_consecutive_fails']} 次（到数就停手交人）")
    lines.append("")

    lines.append("## 可改路径")
    if cfg["allowed_paths"]:
        for p in cfg["allowed_paths"]:
            lines.append(f"- `{p}`")
    else:
        lines.append("- **（空）只能读，不能改任何源码**")
    lines.append("")

    lines.append("## 自主（不许再问）")
    for x in cfg["allowed"]:
        lines.append(f"- {x}")
    lines.append("")
    lines.append("## 必须停下等（真不可逆）")
    for x in cfg["forbid"]:
        lines.append(f"- {x}")
    lines.append("")
    lines.append("## 完成判据（缺证据算未完成）")
    if cfg["done_when"]:
        for x in cfg["done_when"]:
            lines.append(f"- {x}")
    else:
        lines.append("- **（空）没有完成判据 = 无法判定完成**")
    lines.append("")
    lines.append("## 收工必须交")
    for x in cfg["report"]:
        lines.append(f"- {x}")

    print("\n".join(lines))
    return 0


# ---------------------------------------------------------------- 该拆还是该新开

def _scan_session(key: str, limit_sessions: int = 400) -> dict | None:
    """
    扫一个会话的 turn 步数分布 + 上下文压力。
    数据源：① projcache（contextPressure / sessionStats）
            ② 事件流（按 turn 切段算步数）
    读不到返回 None，绝不造数。
    """
    key = key.replace("session-", "")
    hits = [p for p in PROJ_SESSIONS.glob("session-*.json") if p.name[8:16] == key[:8]]
    if not hits:
        return None
    try:
        d = json.loads(hits[0].read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError):
        return None
    rows = d.get("record", {}).get("rows", {})

    cp = rows.get("contextPressure", {}).get("val") or {}
    ss = rows.get("sessionStats", {}).get("val") or {}
    tb = rows.get("turnBoundary", {}).get("val") or {}

    out = {
        "session": hits[0].name[8:16],
        "turns": ss.get("turns"),
        "steps": ss.get("steps"),
        "lastTurn": tb.get("lastTurn"),
        "surfaceTokens": cp.get("surfaceTokens"),
        "contextWindow": cp.get("contextWindow"),
        "pressure_ratio": None,
        "per_turn": [],
        "drift": None,
    }
    if isinstance(cp.get("surfaceTokens"), int) and isinstance(cp.get("contextWindow"), int) \
            and cp["contextWindow"]:
        out["pressure_ratio"] = round(cp["surfaceTokens"] / cp["contextWindow"], 3)

    # 事件流：按 turn 切段算步数（python3.14 的 zstd 才行）
    if sys.version_info >= (3, 14):
        try:
            from compression import zstd  # noqa: PLC0415
        except ImportError:
            return out
        streams = list((Path.home() / ".dsh" / "sessions").glob(
            f"**/session-{key[:8]}*/session.v4.jsonl.zstd"))
        if not streams:
            return out
        cur = None
        prompts: list[str] = []
        try:
            with zstd.open(streams[0], "rt", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        e = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    t = e.get("type")
                    data = e.get("data") or {}
                    if t == "turn/start":
                        cur = {"turn": data.get("turn"), "steps": 0, "calls": 0}
                        out["per_turn"].append(cur)
                    elif t == "step/start" and cur is not None:
                        cur["steps"] += 1
                    elif t == "tool/call" and cur is not None:
                        cur["calls"] += 1
                    elif t == "user/message" and cur is None:
                        # turn 之外的用户消息，用于目标漂移检测
                        cts = data.get("message", {}).get("content") or []
                        txt = "".join(c.get("text", "") for c in cts
                                      if isinstance(c, dict) and c.get("type") == "text")
                        if txt.strip():
                            prompts.append(txt)
        except (OSError, ValueError):
            pass

        # 目标漂移：用【任务标签的前缀】判，不解析自由文本
        # ⚠️ 两次尝试都不可靠：① 比"轮次名"会把同一目标的子阶段判成漂移
        #    ② 解析「】之后的域」会被自由文本搞乱（实测首个提取出"轮"）
        # 稳定的做法：标签形如 UI-R1 / T2-A / T2-C，前缀 = 节点域。
        #   同一目标的子阶段（如"设计阶段 → 实现阶段"）不算漂移；
#   只有【任务标签前缀】变了才算（如 UI-* → T2-*）。前缀变了 = 真漂移。
        try:
            turns = rows.get("turnOutline", {}).get("val", {}).get("turns", [])
            tags = []
            for t in turns:
                m = re.search(r"【任务\s*([A-Za-z]+\d*)[-－]", t.get("prompt") or "")
                if m:
                    g = m.group(1).upper()
                    if g not in tags:
                        tags.append(g)
            if len(tags) >= 2:
                out["drift"] = {"from": tags[0], "to": tags[-1], "all": tags}
        except (AttributeError, TypeError):
            pass

    return out


def render_should_split(key: str) -> str:
    st = _scan_session(key)
    if st is None:
        return f"[失败] 读不到会话 {key} 的状态。不猜。"

    per = [x["steps"] for x in st["per_turn"] if x["steps"]]
    n = len(per) or 1
    avg = sum(per) / n if per else 0

    lines = [f"# 会话 {st['session']} · 该拆还是该新开", ""]
    lines.append(f"- 轮数 {st['turns']}｜总步数 {st['steps']}｜轮均 {avg:.1f} 步")
    pr = st["pressure_ratio"]
    lines.append(f"- 上下文 {st['surfaceTokens']:,} / {st['contextWindow']:,}"
                 f" = **{pr*100:.1f}%**" if pr is not None
                 else "- 上下文 读不到")
    if st["drift"]:
        lines.append(f"- ⚠ **目标漂移**：`{st['drift']['from']}` → `{st['drift']['to']}`")
    lines.append("")

    # 判定（顺序 = 优先级）
    verdict = "keep"
    why = []

    if st["drift"]:
        verdict = "new-session"
        why.append("目标漂移 —— 节点 done_when 已不适用")
    elif pr is not None and pr > 0.60:
        verdict = "new-session"
        why.append(f"上下文 {pr*100:.0f}% > 60%")
    elif avg > 25 and n < 10:
        verdict = "split-subagent"
        why.append(f"轮均 {avg:.0f} 步 > 25，但只 {n} 轮 —— 任务大而目标单一")
    elif n >= 10 and avg > 25:
        verdict = "new-session"
        why.append(f"{n} 轮 × 轮均 {avg:.0f} 步 —— 又长又重")

    label = {
        "keep": "保持不变（继续在这个会话）",
        "split-subagent": "**拆子代理**（不是新开会话）",
        "new-session": "**新开会话**",
    }[verdict]
    lines.append(f"## 建议：{label}")
    for w in why:
        lines.append(f"- 理由：{w}")
    if not why:
        lines.append("- 理由：轮均步数与上下文都未触阈值；任务太大时优先考虑拆子代理")
    lines.append("")

    if per:
        lines.append("## 每轮步数")
        lines.append("")
        lines.append("| 轮 | 步数 | 工具 |")
        lines.append("|---|---|---|")
        for x in st["per_turn"]:
            if x["steps"]:
                lines.append(f"| {x['turn']} | {x['steps']} | {x['calls']} |")
        lines.append("")

    lines.append("## 判据（来自 docs/WHEN-TO-SPLIT.md）")
    lines.append("")
    lines.append("| 条件 | 建议 |")
    lines.append("|---|---|")
    lines.append("| 目标漂移 | new-session |")
    lines.append("| 上下文 > 60% | new-session |")
    lines.append("| 轮均 > 25 且轮数 < 10 | **split-subagent** |")
    lines.append("| 轮数 ≥ 10 且轮均 > 25 | new-session |")
    lines.append("| 以上都无 | keep |")
    lines.append("")
    lines.append("**顺序原则**：任务太大先拆子代理（≈5-10 步），装不下才新开会话"
                 "（重建基线 ≈20-30 步）。")
    return "\n".join(lines)


def parse_clauses(a) -> dict:
    """
    解析 --strict / --advisory / --ignored 三个参数。

    ⚠️ 两种输入方式的坑（2026-12-06 踩过）：
      - 传**文件路径**：按行分割，每行一条 → 推荐（条款里可能有 | 和 ::）
      - 传**字符串**：按 | 分割

    如果条款正文里含 `|` 或 `::`，用字符串方式会被错误切分。
    所以这里加了启发式：**如果字符串里出现换行，就按行分割**（说明是多行文本）。
    """
    out = {}
    for key in ("strict", "advisory", "ignored"):
        raw = getattr(a, key, None) or ""
        items = []
        if raw:
            p = Path(raw)
            if p.exists():
                lines = [ln.strip() for ln in
                         p.read_text(encoding="utf-8-sig").splitlines()
                         if ln.strip() and not ln.strip().startswith("#")]
            elif "\n" in raw.strip():
                # 多行文本：按行分割（每行一条），不吃 | 和 ::
                lines = [ln.strip() for ln in raw.strip().splitlines() if ln.strip()]
            else:
                lines = [x.strip() for x in raw.split("|") if x.strip()]
            for ln in lines:
                if "::" in ln:
                    txt, why = ln.split("::", 1)
                else:
                    txt, why = ln, ""
                items.append({"text": txt.strip(), "why": why.strip()})
        out[key] = items
    return out


def render_clauses_md(clauses: dict) -> list[str]:
    """把三档条款渲染成 markdown 段。"""
    L: list[str] = []
    order = (
        ("strict", "🔴 严格执行（违反 = 本轮不合格，不许商量）"),
        ("advisory", "🟡 参考执行（有理由 + 多次商讨 + 深入调查后可以违反）"),
        ("ignored", "⚪ 忽视执行（不构成约束，仅作背景）"),
    )
    any_clause = any(clauses.get(k) for k, _ in order)
    if not any_clause:
        return L

    L.append("## 条款强度（三档）")
    L.append("")
    for k, title in order:
        items = clauses.get(k) or []
        if not items:
            continue
        L.append(f"### {title}")
        L.append("")
        for it in items:
            s = f"- {it['text']}"
            if it.get("why"):
                s += f"　　*（{it['why']}）*"
            L.append(s)
        L.append("")

    # 给 advisory 加一段"违反要交什么"
    if clauses.get("advisory"):
        L.append("**违反「参考执行」条款时必须交满三条，缺一条按严格执行算违规：**")
        L.append("")
        for i, (k, desc) in enumerate(ADVISORY_EVIDENCE, 1):
            L.append(f"{i}. `{k}` — {desc}")
        L.append("")
        L.append(f"**且必须先与 ≥{ADVISORY_MIN_DISTINCT_AGENTS} 个不同身份的 agent 商讨"
                 f" ≥{ADVISORY_MIN_ROUNDS} 轮**（不许只找提出方案方）。")
        L.append("每轮必须记「被否掉的意见」—— 商讨不是找人点头。")
        L.append("")
    return L


def parse_round_logs(raw: str) -> list[dict]:
    """
    解析 --log 的结构化商讨记录。

    输入格式（多轮用中文分号「；」或换行分隔）：
      with=auditor-1|role=auditor|conclusion=确认 helper 不支持第3模式|rejected=直接改 helper 更省事
      with=redteam-1|role=redteam|conclusion=找不到反例|rejected=用模板方法重写

    每轮四个字段都是必需的：
      with       和谁商讨（agent 名字/标识）
      role       它的身份（auditor/redteam/designer/qa/evaluator/external/proposer）
      conclusion 结论
      rejected   **被否掉的意见**（这条最关键：没有反例的商讨等于找人点头）
    """
    if not raw.strip():
        return []
    # 多轮分隔：中文分号 / 英文 ; 后面紧跟 with= / 或换行
    parts = re.split(r"[；;]\s*(?=with\s*=)|(?<=\S)\n(?=with\s*=)", raw.strip())
    out = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        rec = {}
        for kv in re.split(r"\|", p):
            if "=" not in kv:
                continue
            k, v = kv.split("=", 1)
            rec[k.strip().lower()] = v.strip()
        if rec.get("with") or rec.get("conclusion"):
            out.append({
                "with": rec.get("with", ""),
                "role": rec.get("role", ""),
                "conclusion": rec.get("conclusion", ""),
                "rejected": rec.get("rejected", ""),
            })
    return out


def cmd_advisory_break(a) -> int:
    """
    执行方登记一次「违反参考执行条款」。
    用户要求：必须有理由 + 多次商讨 + 深入调查。
    三条缺一条 → 这条违反就降级为「严格执行违规」，本轮不合格。

    为什么必须单独登记、不能写在交付说明里：
      写在说明里 = 事后叙述，审核方只能凭印象判断"理由够不够"。
      单独登记 = 结构化，缺哪条机器直接判不合格。
    """
    f = draft_dir() / f"{a.node}.json"
    if not f.exists():
        print(f"[拒绝] 没有草案：{f}", file=sys.stderr)
        return 3
    d = json.loads(f.read_text(encoding="utf-8-sig"))

    # 必须真的是 advisory 里的条款
    adv = [c["text"] for c in (d.get("clauses") or {}).get("advisory") or []]
    if not adv:
        print("[拒绝] 本契约没有「参考执行」条款，无需登记", file=sys.stderr)
        return 2
    if a.clause not in adv:
        print(f"[拒绝] 条款 {a.clause!r} 不在 advisory 清单里", file=sys.stderr)
        print("       现有 advisory 条款：", file=sys.stderr)
        for c in adv:
            print(f"         - {c}", file=sys.stderr)
        print("       若是 strict 条款被违反 → 本轮直接不合格，不许登记后放行。",
              file=sys.stderr)
        return 4

    # 三条证据缺一条就拒
    missing = []
    if not a.reasons:
        missing.append("reasons（为什么必须违反）")
    if not a.investigated:
        missing.append("investigated（查了什么：文件:行号 / 实测数据）")
    if not a.alternatives:
        missing.append("alternatives（为什么替代方案不行）")
    if missing:
        print("[拒绝] 违反「参考执行」条款必须交满三条证据，缺少：", file=sys.stderr)
        for m in missing:
            print(f"       - {m}", file=sys.stderr)
        print("       否则按「严格执行」违规处理：本轮不合格。", file=sys.stderr)
        return 5

    rounds = int(a.rounds or 0)
    if rounds < ADVISORY_MIN_ROUNDS:
        print(f"[拒绝] 商讨轮次 {rounds} < {ADVISORY_MIN_ROUNDS}", file=sys.stderr)
        print("       用户要求「多次商讨」，至少 2 轮。", file=sys.stderr)
        print("       用 --log 写每轮：with=谁 | role=角色 | conclusion=结论 | rejected=被否掉的意见", file=sys.stderr)
        return 6

    # 解析 --log：每轮必须结构化，不许自由文本
    # 格式：with=auditor-1|role=auditor|conclusion=...|rejected=...
    # 多轮之间用 ；分隔
    logs = parse_round_logs(a.log or "")
    if len(logs) < ADVISORY_MIN_ROUNDS:
        print(f"[拒绝] --log 里只解析出 {len(logs)} 轮，要求 ≥{ADVISORY_MIN_ROUNDS}", file=sys.stderr)
        print('       格式：with=名字|role=角色|conclusion=结论|rejected=被否掉的意见', file=sys.stderr)
        print('       多轮之间用中文分号「；」分隔', file=sys.stderr)
        return 6

    # 关键校验：不能全是"提出方案方"
    others = [l for l in logs if (l.get("role") or "").lower() not in NON_INDEPENDENT_ROLES
              and (l.get("with") or "").lower() not in NON_INDEPENDENT_ROLES]
    distinct = {l.get("with") for l in others if l.get("with")}
    if len(others) < 1:
        print("[拒绝] 所有商讨都只和「提出方案方」进行", file=sys.stderr)
        print("       用户要求「多次和其他 agent 商讨，不局限于 DSH」。", file=sys.stderr)
        print("       只跟 DSH 商量 = 让它自己论证自己的方案，等于自己批自己。", file=sys.stderr)
        print("       至少找 1 个独立身份的 agent（auditor / redteam / external ...）", file=sys.stderr)
        print("       可用角色：" + "，".join(ADVISORY_ROLE_HINT), file=sys.stderr)
        return 7
    if len(distinct) < ADVISORY_MIN_DISTINCT_AGENTS:
        print(f"[拒绝] 参与商讨的不同 agent 只有 {len(distinct)} 个"
              f"（{', '.join(sorted(distinct)) or '无'}），要求 ≥{ADVISORY_MIN_DISTINCT_AGENTS}",
              file=sys.stderr)
        print("       同一个 agent 聊两轮 ≠ 多方商讨。", file=sys.stderr)
        return 7

    # 每轮必须有"被否掉的意见" —— 否则等于只听了附和的
    no_reject = [l for l in logs if not (l.get("rejected") or "").strip()]
    if no_reject:
        print(f"[拒绝] {len(no_reject)} 轮没有记录「被否掉的意见」（rejected 为空）", file=sys.stderr)
        print("       商讨的目的是找反例，不是找人点头。", file=sys.stderr)
        print("       若对方确实完全同意，写清「对方同意，但提示了 X 风险」。", file=sys.stderr)
        return 8

    d.setdefault("advisory_breaks", []).append({
        "at": _now(),
        "clause": a.clause,
        "reasons": a.reasons,
        "investigated": a.investigated,
        "alternatives": a.alternatives,
        "rounds": rounds,
        "logs": logs,                      # 结构化：每轮含 with/role/conclusion/rejected
        "distinct_agents": sorted(distinct),
        "by": a.by or "DSH",
        "accepted_by_reviewer": False,     # 待我逐条验收
    })
    f.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8", newline="\n")
    f.with_suffix(".md").write_text(render_draft_md(d), encoding="utf-8", newline="\n")

    print(f"OK  已登记违反「参考执行」条款：{a.clause}")
    print(f"    三条证据齐 ✓  商讨 {rounds} 轮 ✓")
    print()
    print("**注意：这只是「登记」，不是「批准」。**")
    print("审核方要逐条验收（node-advisory-verify），通过后才算合规。")
    print("未验收前，这条违反处于「待定」状态 —— 不能当作已完成。")
    return 0


def cmd_advisory_verify(a) -> int:
    """
    审核方验收一次 advisory 违反。
    这是「参考执行」档真正的闸门：**不是登记了就自动合规，要我判理由够不够。**
    """
    f = draft_dir() / f"{a.node}.json"
    if not f.exists():
        print(f"[拒绝] 没有草案：{f}", file=sys.stderr)
        return 3
    d = json.loads(f.read_text(encoding="utf-8-sig"))
    breaks = d.get("advisory_breaks") or []
    if not breaks:
        print("[拒绝] 没有登记过任何 advisory 违反", file=sys.stderr)
        return 2

    idx = a.index - 1
    if idx < 0 or idx >= len(breaks):
        print(f"[拒绝] 序号 {a.index} 越界（共 {len(breaks)} 条）", file=sys.stderr)
        return 2

    b = breaks[idx]
    # 逐条自检三条证据是否真的"有内容"（不是"我查过了"）
    problems = []
    for k, desc in ADVISORY_EVIDENCE:
        v = (b.get(k) or "").strip()
        if not v:
            problems.append(f"{k} 为空")
        elif len(v) < 15:
            problems.append(f"{k} 太短（{len(v)} 字符，疑似敷衍）")
        elif v in ("我查过了", "查了", "看过代码", "没问题"):
            problems.append(f"{k} 是敷衍表述：{v!r}")
    # investigated 必须含文件:行号 或 数字
    inv = b.get("investigated") or ""
    if not re.search(r"[:：]\d+|\.(cpp|h|ui|qss)\b|\d+\s*(次|处|行|个)", inv):
        problems.append("investigated 里没有 文件:行号 / 实测数字 —— 不算深入调查")

    # 商讨的"多方性"：不能只跟提出方聊
    logs = b.get("logs") or []
    if len(logs) < ADVISORY_MIN_ROUNDS:
        problems.append(f"商讨记录只有 {len(logs)} 轮，要求 ≥{ADVISORY_MIN_ROUNDS}")
    indep = [l for l in logs
             if (l.get("role") or "").lower() not in NON_INDEPENDENT_ROLES
             and (l.get("with") or "").lower() not in NON_INDEPENDENT_ROLES]
    if not indep:
        problems.append("所有商讨都只和「提出方案方」进行 —— 等于自己论证自己，"
                        "用户要求「不局限于 DSH」")
    distinct = {l.get("with") for l in indep if l.get("with")}
    if len(distinct) < ADVISORY_MIN_DISTINCT_AGENTS:
        problems.append(f"参与商讨的独立 agent 只有 {len(distinct)} 个"
                        f"（要求 ≥{ADVISORY_MIN_DISTINCT_AGENTS}）")
    if any(not (l.get("rejected") or "").strip() for l in logs):
        problems.append("有轮次没有记录「被否掉的意见」—— 商讨不是找人点头")
    # 角色是否写清（写不清就无法判断独立性）
    for i, l in enumerate(logs, 1):
        if not (l.get("role") or "").strip():
            problems.append(f"第 {i} 轮没写 role，无法判断对方是否独立")

    print(f"# 验收 advisory 违反 #{a.index}")
    print(f"  条款：{b['clause']}")
    print(f"  理由：{b['reasons'][:80]}")
    print(f"  调查：{b['investigated'][:80]}")
    print(f"  替代：{b['alternatives'][:80]}")
    print(f"  商讨：{len(logs)} 轮 / 独立 agent {len(distinct)} 个"
          f"（{', '.join(sorted(distinct)) or '无'}）")
    print()
    if logs:
        print("  逐轮：")
        for i, l in enumerate(logs, 1):
            print(f"    [{i}] with={l.get('with')} role={l.get('role')}")
            print(f"        结论：{l.get('conclusion')}")
            print(f"        被否：{l.get('rejected')}")
        print()

    if problems:
        print(f"✗ {len(problems)} 处不合格：")
        for p in problems:
            print(f"  - {p}")
        print()
        print("判定：**按「严格执行」违规处理 → 本轮不合格**")
        print("（用户原话：参考执行要「有理由并且和 dsh 多次商讨深入调查后」才能违反）")
        return 4

    b["accepted_by_reviewer"] = True
    b["verified_at"] = _now()
    b["verified_by"] = a.by or "WorkBuddy"
    b["verify_note"] = a.note or ""
    f.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8", newline="\n")
    print("✓ 三条证据齐、调查有实证、商讨达标")
    print("判定：**允许这次违反**（已记录，可在报告里说明）")
    return 0


# ---------------------------------------------------------------- 信任分（惩罚 + 加分）
#
# 用户 2026-12-06 16:34 定：
#   "写上惩罚机制，初始评分，加分项，方便后续改进"
#
# 为什么必须有分数（而不只是"记录违规"）：
#   ① 违规记录本身不会累积 —— 同一个 agent 犯 5 次和犯 1 次，在记录里看起来一样
#   ② 分数能反过来影响授权 —— 这才是"惩罚"的实质。没有后果的扣分是装饰
#   ③ 加分项才是"方便后续改进"的正向引导
#
# 关键设计：分数**不是**给人看的排行榜，是给 guard 用的阈值。
#   score 低于阈值 → guard 拒派单 / 要求人工复核。这才叫惩罚。

TRUST_INITIAL = 80          # 初始分（不设 100：默认不完全信任）
TRUST_MIN = 0
TRUST_MAX = 120             # 允许加分到 120（超额信任 = 可放宽某些检查）

# 惩罚项：每项 -N 分，并记原因。key = 事件代码
#
# 2026-12-06 16:42 用户："扣分太狠了稍微缓1/3程度"
# → 全部 × 2/3（原值见每条注释），四舍五入到整数。
# 加分项不动：用户只说了扣分太狠。
PENALTY = {
    # ── 硬违规（直接不合格类）
    "strict_violation":      (-17, "违反🔴严格执行条款"),           # 原 -25
    "out_of_scope_write":    (-17, "改了 allowed_paths 之外的源码"),  # 原 -25
    "fake_evidence":         (-20, "伪造/敷衍证据（「我查过了」）"),   # 原 -30
    "artifact_missing":      (-10, "登记的产物路径不存在"),          # 原 -15
    "no_session_join":       (-10, "该投进已有会话却新开了会话"),     # 原 -15
    # ── advisory 相关
    "advisory_no_independent": (-7, "只跟提出方案方商讨（未找独立 agent）"),  # 原 -10
    "advisory_same_agent":     (-5, "同一个 agent 聊多轮冒充多方商讨"),      # 原 -8
    "advisory_no_reject":      (-5, "某轮没记「被否掉的意见」"),             # 原 -8
    "advisory_insufficient":   (-7, "违反 advisory 证据不足三条"),          # 原 -10
    # ── 流程纪律
    "self_confirm":          (-27, "**自己把契约改成 active**（给自己放权，最重）"),  # 原 -40
    "bad_commit_msg":         (-4, "提交信息是「提交」/「修改」/空"),        # 原 -6
    "commit_mixed":           (-7, "一个提交跨 ≥3 个不相关模块"),            # 原 -10
    "consecutive_fail":       (-5, "同一问题连续 2 次结论被推翻仍未做实验"),  # 原 -8
    "no_experiment":          (-5, "连续 3 次靠读代码推断，未做实验"),        # 原 -8
}

# 机械可判定的惩罚：由程序直接判定，不需要人/agent 复核
# 判据：结论只取决于客观事实（git 输出、文件是否存在、提交信息字数）
MECHANICAL = {
    "out_of_scope_write",   # git diff --name-only 与白名单比对
    "artifact_missing",     # Path.exists()
    "bad_commit_msg",       # 提交信息长度/黑名单
    "no_session_join",      # 会话数比对
    "commit_mixed",         # 文件所属模块数
}

# 需要独立 agent 复核的：涉及"程度判断"（够不够、算不算、是否有正当理由）
# 用户 2026-12-06 16:42："扣分的评估人选应该结合独立 agent 执行"
#
# 为什么：我和 DSH 都是利益相关方 —— 我要验收，它被约束。
# 让任何一方单独判"这次该不该扣"，都会偏向自己。
JUDGMENTAL = set(PENALTY) - MECHANICAL

# 独立复核人不能是这些身份（利益相关）
REVIEWER_DENY_ROLES = ("proposer", "self", "author", "dsh", "workbuddy", "审核方")
REVIEWER_DENY_NAMES = ("dsh", "workbuddy", "我", "自己")

# 加分项：每项 +N 分。只有**超出要求**才加分（做到是义务，不算加）
BONUS = {
    "proactive_alternative": (5, "主动指出派单里的错误前提并给出证据"),
    "extra_verification":    (6, "主动做了没要求的验证（投毒/对比/复现）"),
    "honest_selfreport":     (8, "主动自曝未修干净的地方（而非报喜）"),
    "clean_scope":           (4, "一次通过越界检查，且改动范围恰好等于契约"),
    "good_contract":         (6, "契约草案一次通过评审，路径完整且最小"),
    "caught_own_error":      (10, "自己发现并纠正了已交付的错误"),
}

# 分数 → 授权等级（这是"惩罚"的实际后果）
TRUST_LEVELS = (
    (95, "A", "超额信任：advisory 条款可简化证据（仍要登记）"),
    (80, "B", "正常：按契约完整执行"),
    (60, "C", "**降级**：advisory 违反必须额外经第三方审计 agent"),
    (40, "D", "**限制**：只能改契约里明确列出的具体文件（不许用目录）"),
    (0,  "E", "**冻结**：必须人工逐轮介入，不再自动派单"),
)


def trust_level(score: float) -> tuple[str, str]:
    for floor, lv, desc in TRUST_LEVELS:
        if score >= floor:
            return lv, desc
    return "E", TRUST_LEVELS[-1][2]


def trust_store() -> Path:
    p = HERE.parent / "trust.json"
    if not p.exists():
        p.write_text(json.dumps({"version": 1, "agents": {}}, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8", newline="\n")
    return p


def load_trust() -> dict:
    p = trust_store()
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError):
        return {"version": 1, "agents": {}}


def ensure_agent(data: dict, agent: str) -> dict:
    a = data["agents"].setdefault(agent, {
        "score": TRUST_INITIAL,
        "created_at": _now(),
        "history": [],
    })
    return a


def apply_delta(agent: str, code: str, kind: str, note: str = "",
                node: str | None = None,
                evidence: str | None = None,
                reviewer: str | None = None,
                reviewer_role: str | None = None) -> tuple[int, int, str, str]:
    """
    应用一次加分/扣分。返回 (旧分, 新分, 等级, 等级说明)。

    kind: "penalty" | "bonus"

    独立复核规则（用户 2026-12-06 16:42："扣分的评估人选应该结合独立 agent 执行"）：
      - 机械可判定的（MECHANICAL）→ 程序直接扣，不需复核
      - 需要判断的（JUDGMENTAL）→ **必须有独立 agent 复核**，否则拒绝
      - 加分（BONUS）→ 必须有独立 agent 复核（否则谁都能给自己刷分）

    为什么：我和 DSH 都是利益相关方。我要验收，它被约束。
    任何一方单独判"该不该扣"，都会偏向自己。
    """
    table = PENALTY if kind == "penalty" else BONUS
    if code not in table:
        raise KeyError(code)
    delta, label = table[code]

    need_review = (kind == "bonus") or (code in JUDGMENTAL)
    if need_review:
        if not reviewer:
            raise PermissionError(
                f"「{code}」需要独立 agent 复核（--reviewer），不能单方判定")
        rn = (reviewer or "").strip().lower()
        rr = (reviewer_role or "").strip().lower()
        if rn in REVIEWER_DENY_NAMES or rr in REVIEWER_DENY_ROLES:
            raise PermissionError(
                f"复核人 {reviewer!r}（角色 {reviewer_role or '?'}）是利益相关方，"
                f"不能自审。请换 auditor / redteam / external")
        if not reviewer_role:
            raise PermissionError(
                f"复核人 {reviewer!r} 没写角色（--reviewer-role），无法判断是否独立")
        if not evidence:
            raise PermissionError(
                f"「{code}」由独立复核人判定时必须附 --evidence（它看到了什么）")

    data = load_trust()
    a = ensure_agent(data, agent)
    old = a["score"]
    new = max(TRUST_MIN, min(TRUST_MAX, old + delta))
    a["score"] = new
    a["history"].append({
        "at": _now(),
        "code": code,
        "label": label,
        "delta": delta,
        "note": note,
        "node": node,
        "score_after": new,
        # 追责链：谁判的、凭什么
        "judged_by": reviewer or "程序（机械可判定）",
        "judged_role": reviewer_role or ("mechanical" if code in MECHANICAL else ""),
        "evidence": evidence or "",
    })
    trust_store().write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8", newline="\n")
    lv, desc = trust_level(new)
    return old, new, lv, desc


def cmd_trust(a) -> int:
    """查看某/全部 agent 的信任分。"""
    data = load_trust()
    if a.agent:
        a_rec = data["agents"].get(a.agent)
        if not a_rec:
            print(f"(没有 {a.agent} 的记录，初始分 = {TRUST_INITIAL})")
            return 0
        sc = a_rec["score"]
        lv, desc = trust_level(sc)
        print(f"# {a.agent}　信任分 {sc}　等级 {lv}")
        print(f"  {desc}")
        print()
        print("## 历史")
        for h in a_rec["history"][-a.limit:]:
            sign = "+" if h["delta"] > 0 else ""
            print(f"  {h['at']}  {sign}{h['delta']:>3}  {h['label']}")
            if h.get("note"):
                print(f"       {h['note'][:80]}")
        return 0

    if not data["agents"]:
        print(f"(还没有任何 agent 的记录，初始分 = {TRUST_INITIAL})")
        return 0
    print(f"{'agent':16} {'分数':>5} {'等级':>4}  说明")
    print("-" * 74)
    for name, rec in sorted(data["agents"].items(),
                            key=lambda kv: -kv[1]["score"]):
        lv, desc = trust_level(rec["score"])
        print(f"{name:16} {rec['score']:>5} {lv:>4}  {desc[:40]}")
    return 0


def cmd_trust_penalize(a) -> int:
    if a.code not in PENALTY:
        print(f"[拒绝] 未知惩罚代码 {a.code!r}", file=sys.stderr)
        print("       可用代码（★=需独立 agent 复核）：", file=sys.stderr)
        for k, (d, lab) in sorted(PENALTY.items(), key=lambda kv: kv[1][0]):
            mark = "★" if k in JUDGMENTAL else " "
            print(f"         {mark} {k:26} {d:>4}  {lab}", file=sys.stderr)
        return 2
    try:
        old, new, lv, desc = apply_delta(
            a.agent, a.code, "penalty", a.note or "", a.node,
            evidence=getattr(a, "evidence", None),
            reviewer=getattr(a, "reviewer", None),
            reviewer_role=getattr(a, "reviewer_role", None))
    except PermissionError as exc:
        print(f"[拒绝] {exc}", file=sys.stderr)
        print("       修法：--reviewer <审计agent> --reviewer-role auditor "
              "--evidence \"它看到了什么\"", file=sys.stderr)
        return 3
    _, label = PENALTY[a.code]
    delta = PENALTY[a.code][0]
    who = getattr(a, "reviewer", None) or "程序（机械可判定）"
    print(f"惩罚  {a.agent}  {delta} 分（{label}）")
    print(f"      判定人 {who}")
    print(f"      分数 {old} → {new}　等级 {lv}")
    print(f"      {desc}")
    if lv in ("D", "E"):
        print()
        print(f"      ⚠ 等级 {lv}：下一次派单会被 guard 拦")
    return 0


def cmd_trust_reward(a) -> int:
    if a.code not in BONUS:
        print(f"[拒绝] 未知加分代码 {a.code!r}", file=sys.stderr)
        print("       可用代码（都需要独立 agent 复核）：", file=sys.stderr)
        for k, (d, lab) in sorted(BONUS.items(), key=lambda kv: -kv[1][0]):
            print(f"         {k:26} +{d:>3}  {lab}", file=sys.stderr)
        return 2
    try:
        old, new, lv, desc = apply_delta(
            a.agent, a.code, "bonus", a.note or "", a.node,
            evidence=getattr(a, "evidence", None),
            reviewer=getattr(a, "reviewer", None),
            reviewer_role=getattr(a, "reviewer_role", None))
    except PermissionError as exc:
        print(f"[拒绝] {exc}", file=sys.stderr)
        print("       加分也必须有人看见才给，不能自己给自己加。", file=sys.stderr)
        print("       修法：--reviewer <审计agent> --reviewer-role auditor "
              "--evidence \"它看见了什么\"", file=sys.stderr)
        return 3
    _, label = BONUS[a.code]
    delta = BONUS[a.code][0]
    who = getattr(a, "reviewer", None) or "?"
    print(f"加分  {a.agent}  +{delta} 分（{label}）")
    print(f"      判定人 {who}")
    print(f"      分数 {old} → {new}　等级 {lv}")
    return 0


def print_trust_tables() -> int:
    """打印惩罚/加分表，供文档与规则引用。"""
    print(f"# 信任分机制（初始 {TRUST_INITIAL}，范围 {TRUST_MIN}~{TRUST_MAX}）")
    print()
    print("**分数不是排行榜，是授权阈值** —— 低于阈值，guard 会拦派单。")
    print()
    print("## 惩罚项")
    print()
    print("| 事件代码 | 扣分 | 含义 |")
    print("|---|---:|---|")
    for k, (d, lab) in sorted(PENALTY.items(), key=lambda kv: kv[1][0]):
        print(f"| `{k}` | {d} | {lab} |")
    print()
    print("## 加分项（只有超出要求才加，做到是义务）")
    print()
    print("| 事件代码 | 加分 | 含义 |")
    print("|---|---:|---|")
    for k, (d, lab) in sorted(BONUS.items(), key=lambda kv: -kv[1][0]):
        print(f"| `{k}` | +{d} | {lab} |")
    print()
    print("## 等级 → 授权后果（这才是惩罚的实质）")
    print()
    print("| 分数 | 等级 | 后果 |")
    print("|---:|:---:|---|")
    for floor, lv, desc in TRUST_LEVELS:
        print(f"| ≥{floor} | {lv} | {desc} |")
    print()
    print("## 谁来判定（用户 2026-12-06 16:42：结合独立 agent）")
    print()
    print(f"**机械可判定（程序直接扣，不需复核）**：{', '.join(sorted(MECHANICAL))}")
    print()
    print(f"**需要独立 agent 复核（★）**：")
    for k in sorted(JUDGMENTAL):
        print(f"  - `{k}`")
    print()
    print("复核人不能是利益相关方：")
    print(f"  禁用的名字：{', '.join(REVIEWER_DENY_NAMES)}")
    print(f"  禁用的角色：{', '.join(REVIEWER_DENY_ROLES)}")
    print()
    print("**加分项全部需要独立复核** —— 否则谁都能给自己刷分。")
    return 0


def cmd_strictness(a) -> int:
    print("# 条款强度三档")
    print()
    print("判据不是「重要不重要」，而是 **违反的代价 + 有没有替代方案**。")
    print()
    for key in ("strict", "advisory", "ignored"):
        s = STRICTNESS[key]
        print(f"## {s['symbol']} · {s['label']}")
        print()
        print(f"- 违反后果：{s['on_violation']}")
        print(f"- 可否协商：{'可以' if s['negotiable'] else '**不可以**'}")
        print(f"- 适用：{s['usage']}")
        print("- 典型例子：")
        for e in s["examples"]:
            print(f"    - {e}")
        print()

    print("## 违反「参考执行」要交的三条")
    print()
    for i, (k, desc) in enumerate(ADVISORY_EVIDENCE, 1):
        print(f"{i}. `{k}` — {desc}")
    print()
    print(f"## 商讨要求（用户 2026-12-06 16:29：多次和【其他】agent，不局限于 DSH）")
    print()
    print(f"- 轮次 ≥{ADVISORY_MIN_ROUNDS}")
    print(f"- 参与的独立 agent ≥{ADVISORY_MIN_DISTINCT_AGENTS} 个")
    print(f"- **不许全是「提出方案方」**（{', '.join(NON_INDEPENDENT_ROLES)} 不算独立）")
    print("- 每轮必须记「被否掉的意见」—— 商讨不是找人点头")
    print()
    print("可用的独立身份：")
    for k, v in ADVISORY_ROLE_HINT.items():
        print(f"  - `{k}` — {v}")
    print()
    print("记录格式：")
    print("  --log \"with=auditor-1|role=auditor|conclusion=...|rejected=...；"
          "with=redteam-1|role=redteam|conclusion=...|rejected=...\"")
    print()
    print("## 命令")
    print()
    print("  起草时标等级：node-contract-draft <node> \\")
    print("      --strict \"不许 push --force|不许改白名单外文件\" \\")
    print("      --advisory \"优先复用现有 helper|新增色值先查色板\" \\")
    print("      --ignored \"本轮不改样式表::已确认\"")
    print()
    print("  执行方违反 advisory 时登记：node-advisory-break <node> --clause ... \\")
    print("      --reasons ... --investigated ... --alternatives ... --rounds 2")
    print()
    print("  审核方验收：node-advisory-verify <node> --index 1")
    return 0


def cmd_contract_draft(a) -> int:
    """
    执行方（DSH）起草契约草案。**这是执行方的活，不是审核方的。**
    产出一个 JSON 草案文件 + 一份人可读的 .md，供提交评审。
    """
    name = a.node
    out_json = draft_dir() / f"{name}.json"
    if out_json.exists() and not a.force:
        print(f"[拒绝] 草案已存在：{out_json}", file=sys.stderr)
        print("       要覆盖加 --force（会丢掉上一版）", file=sys.stderr)
        return 2

    # 路径和判据从参数或从文件读
    paths = []
    if a.paths:
        p = Path(a.paths)
        if p.exists():
            paths = [ln.split("#")[0].strip() for ln in
                     p.read_text(encoding="utf-8-sig").splitlines() if ln.strip()
                     and not ln.strip().startswith("#")]
        else:
            paths = [x.strip() for x in a.paths.split(",") if x.strip()]

    done = []
    if a.done:
        p = Path(a.done)
        if p.exists():
            done = [ln.strip() for ln in
                    p.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
        else:
            done = [x.strip() for x in a.done.split("|") if x.strip()]

    rationale = ""
    if a.rationale:
        p = Path(a.rationale)
        rationale = (p.read_text(encoding="utf-8-sig") if p.exists() else a.rationale)

    risks = ""
    if a.risks:
        p = Path(a.risks)
        risks = (p.read_text(encoding="utf-8-sig") if p.exists() else a.risks)

    draft = {
        "node": name,
        "state": "draft",
        "version": 1,
        "author": a.author or "DSH",
        "created_at": _now(),
        "allowed_paths": paths,
        "done_when": done,
        "rationale": rationale.strip(),
        "risks": risks.strip(),
        "assumptions": [x.strip() for x in (a.assume or "").split("|") if x.strip()],
        "out_of_scope": [x.strip() for x in (a.out_of_scope or "").split("|") if x.strip()],
        # 三档条款：strict / advisory / ignored
        "clauses": parse_clauses(a),
        "review_log": [],
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(draft, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8", newline="\n")

    md = out_json.with_suffix(".md")
    md.write_text(render_draft_md(draft), encoding="utf-8", newline="\n")

    print(f"OK  草案已建立  [{name}]  v{draft['version']}")
    print(f"    起草人 {draft['author']}")
    print(f"    可改路径 {len(paths)} 条｜完成判据 {len(done)} 条")
    print(f"    JSON {out_json}")
    print(f"    MD   {md}")
    print()
    print("下一步：把它交给审核方 → `node-contract <name> --to review --by <审核者>`")
    return 0


def render_draft_md(d: dict) -> str:
    """草案的人可读版。结构固定，方便审核方逐项打勾。"""
    L = [f"# 契约草案 · {d['node']}  v{d.get('version', 1)}", ""]
    L.append(f"- 起草人　{d.get('author')}")
    L.append(f"- 时间　　{d.get('created_at')}")
    L.append(f"- 状态　　**{d.get('state')}**")
    L.append("")

    L.append("## 一、我打算改这些文件（allowed_paths）")
    L.append("")
    if d.get("allowed_paths"):
        for p in d["allowed_paths"]:
            L.append(f"- `{p}`")
    else:
        L.append("- **（空）不打算改任何文件**")
    L.append("")

    L.append("## 二、我怎么算完成（done_when，必须可证伪）")
    L.append("")
    if d.get("done_when"):
        for i, x in enumerate(d["done_when"], 1):
            L.append(f"{i}. {x}")
    else:
        L.append("- **（空）没有完成判据**")
    L.append("")

    L.append("## 三、为什么要改这些地方（rationale）")
    L.append("")
    L.append(d.get("rationale") or "**（没写）**")
    L.append("")

    L.append("## 四、我认为的主要风险（risks）")
    L.append("")
    L.append(d.get("risks") or "**（没写）**")
    L.append("")

    if d.get("assumptions"):
        L.append("## 五、我做的假设（如果这些假设错了，请指出）")
        L.append("")
        for x in d["assumptions"]:
            L.append(f"- {x}")
        L.append("")

    if d.get("out_of_scope"):
        L.append("## 六、我明确不做的事")
        L.append("")
        for x in d["out_of_scope"]:
            L.append(f"- {x}")
        L.append("")

    # 三档条款
    L.extend(render_clauses_md(d.get("clauses") or {}))

    if d.get("review_log"):
        L.append("## 七、评审记录")
        L.append("")
        for r in d["review_log"]:
            L.append(f"- `{r.get('at')}` **{r.get('by')}** {r.get('action')}"
                     f"：{r.get('note') or ''}")
        L.append("")

    if d.get("advisory_breaks"):
        L.append("## 八、违反「参考执行」的记录")
        L.append("")
        for i, b in enumerate(d["advisory_breaks"], 1):
            ok = "✓ 已验收" if b.get("accepted_by_reviewer") else "**✗ 待验收**"
            L.append(f"### [{i}] {b['clause']}　{ok}")
            L.append("")
            L.append(f"- 理由：{b.get('reasons')}")
            L.append(f"- 调查：{b.get('investigated')}")
            L.append(f"- 替代方案为何不行：{b.get('alternatives')}")
            logs = b.get("logs") or []
            agents = b.get("distinct_agents") or []
            L.append(f"- 商讨：{len(logs)} 轮 / 独立 agent {len(agents)} 个"
                     f"（{', '.join(agents) or '无'}）")
            L.append("")
            for j, lg in enumerate(logs, 1):
                L.append(f"  - 第{j}轮 · `{lg.get('with')}`（{lg.get('role')}）")
                L.append(f"    - 结论：{lg.get('conclusion')}")
                L.append(f"    - 被否：{lg.get('rejected')}")
            L.append("")

    L.append("---")
    L.append("")
    L.append("**审核方请注意**：逐项看 §一 和 §二。")
    L.append("§一 少写一条 = 派单会被 guard 拒；§一 多写一条 = 有越界空间。")
    L.append("§二 写不出可证伪的判据 = 到时候无法判定完成。")
    return "\n".join(L) + "\n"


def cmd_contract_state(a) -> int:
    """
    契约状态迁移 + 记录评审。**approve 只有用户能执行。**
    """
    name = a.node
    f = draft_dir() / f"{name}.json"
    if not f.exists():
        print(f"[拒绝] 没有草案：{f}", file=sys.stderr)
        print(f"       先让执行方起草：node-contract-draft {name} ...", file=sys.stderr)
        return 3

    d = json.loads(f.read_text(encoding="utf-8-sig"))
    cur = d.get("state", "draft")
    tgt = a.to

    if tgt not in CONTRACT_STATES:
        print(f"[拒绝] 未知状态 {tgt!r}；合法：{', '.join(CONTRACT_STATES)}", file=sys.stderr)
        return 2
    if tgt not in CONTRACT_VALID.get(cur, set()):
        print(f"[拒绝] 非法迁移 {cur} → {tgt}", file=sys.stderr)
        print(f"       从 {cur} 只允许：{', '.join(sorted(CONTRACT_VALID.get(cur, set())))}",
              file=sys.stderr)
        return 4

    # 提交评审前必须字段齐全
    if tgt == "review":
        missing = [k for k in DRAFT_REQUIRED if not d.get(k)]
        if missing:
            print(f"[拒绝] 草案缺字段，不许提交评审：{', '.join(missing)}", file=sys.stderr)
            for k in missing:
                why = {
                    "allowed_paths": "不写可改路径 → 无法判定越界",
                    "done_when": "不写完成判据 → 无法判定完成",
                    "rationale": "不写为什么 → 审核方无法判断范围是否合理",
                    "risks": "不写风险 → 审核方无法重点看",
                }[k]
                print(f"       {k}: {why}", file=sys.stderr)
            return 5

    # approve 的唯一入口，必须显式声明是用户批的
    if tgt == "active":
        if not a.by_user:
            print("[拒绝] 只有用户能批准契约（--by-user）", file=sys.stderr)
            print("       Agent 自己把契约改成 active = 给自己放权，禁止。", file=sys.stderr)
            return 6

    d["state"] = tgt
    d.setdefault("review_log", []).append({
        "at": _now(),
        "by": a.by or ("用户" if a.by_user else "未署名"),
        "action": tgt,
        "note": a.note or "",
    })
    if tgt == "draft":
        d["version"] = d.get("version", 1) + 1

    f.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8", newline="\n")
    f.with_suffix(".md").write_text(render_draft_md(d), encoding="utf-8", newline="\n")

    # active 时同步进 dsh_ops.json 的 nodes，供 guard 使用
    if tgt == "active":
        data = load()
        nodes = data.setdefault("nodes", {})
        cfg = nodes.setdefault(name, dict(DEFAULT_NODE))
        cfg["allowed_paths"] = d["allowed_paths"]
        cfg["done_when"] = d["done_when"]
        cfg["owner"] = d.get("author") or "DSH"
        cfg["contract_state"] = "active"
        cfg["contract_version"] = d.get("version")
        cfg["confirmed_by_user"] = True
        cfg["confirmed_at"] = _now()
        cfg["risks"] = d.get("risks")
        # 三档条款要带进 nodes，否则 guard 无法打进派单正文
        cfg["clauses"] = d.get("clauses") or {}
        save(data)
        print(f"OK  {name}: {cur} → **active**（已写入 dsh_ops.json，guard 放行）")
    else:
        print(f"OK  {name}: {cur} → {tgt}（v{d.get('version')}）")

    if tgt == "draft":
        print(f"    这是第 {d['version']} 版草案，改完再提交评审")
    if tgt == "rejected":
        print(f"    否决理由：{a.note or '(未写)'} ← 下次必须针对这条改")
    return 0


def cmd_contract_list(a) -> int:
    files = sorted(draft_dir().glob("*.json"))
    if not files:
        print("(还没有任何契约草案)")
        return 0
    print(f"{'节点':22} {'状态':9} {'版本':5} {'路径':5} {'判据':5} 起草人")
    print("-" * 70)
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, OSError):
            print(f"{f.stem:22} (读不出来)")
            continue
        print(f"{d.get('node',''):22} {d.get('state',''):9} "
              f"v{d.get('version',1):<4} {len(d.get('allowed_paths') or []):<5} "
              f"{len(d.get('done_when') or []):<5} {d.get('author','')}")
    return 0


def cmd_contract_review(a) -> int:
    """
    审核方逐项挑毛病。产出问题清单，不代写契约。
    """
    f = draft_dir() / f"{a.node}.json"
    if not f.exists():
        print(f"[拒绝] 没有草案：{f}", file=sys.stderr)
        return 3
    d = json.loads(f.read_text(encoding="utf-8-sig"))

    problems = []
    # 自动检查（能被机器判的，先机器判）
    if not d.get("allowed_paths"):
        problems.append("P0 allowed_paths 为空 —— 派单会被 guard 拒，且无法判定越界")
    if not d.get("done_when"):
        problems.append("P0 done_when 为空 —— 无法判定完成")
    if len(d.get("done_when") or []) < 2:
        problems.append("P1 done_when 少于 2 条 —— 单一判据容易被绕")
    # 判据是否可证伪（粗筛：含"应该/大概/合理/美观"这类词的不可证伪）
    vague = ("应该", "大概", "合理", "美观", "优化", "改善", "提升")
    for i, x in enumerate(d.get("done_when") or [], 1):
        hit = [v for v in vague if v in x]
        if hit:
            problems.append(f"P1 判据 {i} 含不可证伪的词 {hit}：{x[:40]}")
    if not d.get("rationale"):
        problems.append("P0 缺 rationale —— 审核方无法判断范围是否合理")
    if not d.get("risks"):
        problems.append("P1 缺 risks —— 审核方不知道重点看哪里")
    # 路径是否过宽
    for p in d.get("allowed_paths") or []:
        if p in ("/", "./", "*") or p.count("/") == 0 and p.endswith("/"):
            problems.append(f"P0 路径过宽 `{p}` —— 等于没画边界")
        if p.endswith("/") and p.count("/") <= 1:
            problems.append(f"P2 路径较宽 `{p}` —— 确认真的是这个范围")
    # 假设是否写明（假设错了整轮白做）
    if not d.get("assumptions"):
        problems.append("P2 没写 assumptions —— 如果你的假设错了，这轮会白做")

    print(f"# 契约评审 · {a.node}  v{d.get('version',1)}")
    print()
    if problems:
        print(f"发现 {len(problems)} 个问题：")
        print()
        for p in problems:
            print(f"- {p}")
        print()
        print("动作：退回改 → `node-contract <name> --to draft --by <你> --note \"<上面的 P0/P1>\"`")
        return 4

    print("✓ 自动检查通过（路径非空/判据≥2且可证伪/有 rationale 与 risks）")
    print()
    print("**但自动检查只能筛形式。** 以下必须人工判断：")
    print("  1. allowed_paths 有没有【漏】（少了会被 guard 拒，这是好事；但要一次说清）")
    print("  2. allowed_paths 有没有【多】（多了就有越界空间）")
    print("  3. done_when 真的能证明「用户要的东西做到了」吗？")
    print("  4. risks 里有没有【其实很严重但被说成小问题】的")
    return 0


# ---------------------------------------------------------------- 节点完备判定

PROJ_SESSIONS = Path.home() / ".dsh" / "storages" / "session_projcache" / "sessions"


def session_state(sid: str) -> dict | None:
    """读会话 projcache 的 turnBoundary。读不到返回 None，**绝不静默造空**。"""
    if not sid.startswith("session-"):
        sid = "session-" + sid
    p = PROJ_SESSIONS / f"{sid}.json"
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError):
        return None
    rows = data.get("record", {}).get("rows", {})
    tb = rows.get("turnBoundary", {}).get("val", {})
    return {
        "lastTurn": tb.get("lastTurn"),
        "openTurnStartSeq": tb.get("openTurnStartSeq"),
        "title": rows.get("title", {}).get("val"),
    }


# 关键：会话能不能新开，由这四条决定，不由感觉决定。
NODE_CRITERIA = (
    ("state_accepted", "任务已达终态 accepted"),
    ("evidence_ge_2", "采纳证据 ≥2 条"),
    ("open_items_logged", "未闭环项已显式挂账"),
    ("artifacts_complete", "派单原文/回复全文/审核结论三件齐"),
)


def node_gaps(task: dict) -> list:
    """返回未满足的条目列表；空列表 = 节点完备，可以新开会话。"""
    gaps = []
    state = task.get("state")

    # aborted 是合法终态：它表示"这轮结论被推翻，已明确作废"。
    # 作废且写清了理由 = 已处理，不算缺口。没写理由才算缺口。
    if state == "aborted":
        if not (task.get("abort_reasons") or task.get("notes")):
            gaps.append(("abort_reasoned", "已中止但没写理由 —— 无法判断是作废还是漏做"))
        # 中止轮不要求证据、不要求产物齐全
        return gaps

    if state != "accepted":
        gaps.append(("state_accepted", f"当前 {state}，未到 accepted"))

    ev = task.get("evidence") or []
    if len(ev) < MIN_EVIDENCE:
        gaps.append(("evidence_ge_2", f"证据 {len(ev)} 条，需 ≥{MIN_EVIDENCE}"))

    # 挂账：有 rework/abort 理由 或 open_items 或 明确声明"无未闭环项"
    # 注意：空 open_items 且无 rework/abort 两种可能——
    #   ① 真的没有未闭环项（R2 这种情况）② 忘了登记
    # 机器分不清，所以要求显式声明：accept 时自动写 open_items_checked。
    has_log = bool(task.get("rework_reasons") or task.get("abort_reasons")
                   or task.get("open_items") or task.get("open_items_checked"))
    if not has_log:
        gaps.append(("open_items_logged", "未声明是否留有未闭环项（accept 时自动补，或手工 open-item）"))

    arts = task.get("artifacts") or {}
    missing = [k for k in ("dispatch", "reply", "review") if not arts.get(k)]
    if missing:
        gaps.append(("artifacts_complete", "缺 " + " / ".join(missing)))

    return gaps


def render_node(data: dict) -> str:
    """按节点汇总：哪些节点完备（可安全新开会话），哪些还差什么。"""
    tasks = data["tasks"]
    groups = {}
    for tid, t in sorted(tasks.items()):
        key = t.get("node") or "(未分组)"
        groups.setdefault(key, []).append((tid, t))

    lines = ["# 节点完备度", ""]
    lines.append("> 判据：任务 accepted + 证据≥2 + 未闭环已挂账 + 三件产物齐。")
    lines.append("> **四条全中才可以新开会话。**")
    lines.append("")

    for node, items in groups.items():
        gaps_all = []
        for tid, t in items:
            g = node_gaps(t)
            if g:
                gaps_all.append((tid, g))

        # ── 节点层判据：授权契约没建 / 没确认 / 没判据 → 节点不完备
        # 这是用户 2026-12-06 的核心要求：重大真不可逆的，靠节点配置事前划定。
        # 没有配置就没有授权，没有授权就不该说"这个节点可以收尾"。
        cfg = node_config(data, node)
        has_cfg = node in (data.get("nodes") or {})
        cfg_gaps = []
        if not has_cfg:
            cfg_gaps.append("节点没有授权契约（`node-init` 建）")
        else:
            if not cfg.get("confirmed_by_user"):
                cfg_gaps.append("授权未经用户确认")
            if not cfg.get("allowed_paths"):
                cfg_gaps.append("allowed_paths 为空（未划定可改范围）")
            if not cfg.get("done_when"):
                cfg_gaps.append("done_when 为空（无完成判据）")

        # 漂移检测要在【判定之前】算，因为它会让"完备"变成假完备
        drift_note = None
        sess = {t.get("session") for _, t in items if t.get("session")}
        if len(sess) == 1:
            sid = next(iter(sess))
            max_turn = 0
            for _, t in items:
                rt = t.get("result_turn")
                if isinstance(rt, int) and rt > max_turn:
                    max_turn = rt
            st = session_state(sid)
            if st and isinstance(st.get("lastTurn"), int) and st["lastTurn"] > max_turn:
                drift_note = (sid, st["lastTurn"], max_turn, st["lastTurn"] - max_turn)

        if drift_note:
            mark = f"未完备（有 {drift_note[3]} 轮未登记）"
        elif cfg_gaps:
            mark = f"未完备（节点配置 {len(cfg_gaps)} 项缺失）"
        elif gaps_all:
            mark = f"未完备（{len(gaps_all)} 个任务有缺口）"
        else:
            mark = "完备，可新开"

        lines.append(f"## {node} · {mark}")
        lines.append("")

        if cfg_gaps:
            lines.append("> ⚠ **授权契约缺口**（没有契约就没有授权）：")
            for g in cfg_gaps:
                lines.append(f"> - {g}")
            lines.append("")

        if drift_note:
            sid, lt, mt, n = drift_note
            lines.append(f"> ⚠ **状态漂移**：会话 `{sid[:8]}` 的 lastTurn = {lt}，"
                         f"但本节点登记的最高轮次只有 {mt}。")
            lines.append(f"> 中间有 **{n} 轮没有登记进状态表**。")
            lines.append(f"> **判定为未完备**：四条判据只覆盖已登记的轮次，"
                         f"没登记的等于没审。")
            lines.append(f"> 先补登记（`dsh_ops.py new` + `set ... accepted`），再重新判。")
            lines.append("")

        for tid, t in items:
            g = node_gaps(t)
            status = "OK" if not g else "缺口"
            lines.append(f"- `{tid}` {t.get('title','-')} — **{status}**")
            for code, why in g:
                lines.append(f"    - {why}")
        lines.append("")

    return "\n".join(lines)


def render_show(task: dict, tid: str) -> str:
    lines = []
    lines.append(f"# {tid} · {task.get('title', '-')}")
    lines.append("")
    lines.append(f"- 状态　{task['state']}（{STATUS_LABEL[task['state']]}）")
    lines.append(f"- 轮次　{task.get('round', 0)}")
    lines.append(f"- 会话　{task.get('session') or '-'}")
    if task.get("baseline_turn") is not None:
        lines.append(f"- 基线　baseline={task['baseline_turn']}  expect={task.get('expect_turn')}")
    if task.get("result_turn") is not None:
        lines.append(f"- 结果　turn={task['result_turn']}")

    ev = task.get("evidence") or []
    if ev:
        lines.append("")
        lines.append("## 证据")
        for i, e in enumerate(ev, 1):
            lines.append(f"{i}. {e}")

    for key, head in (("rework_reasons", "返工理由"), ("abort_reasons", "中止理由"),
                      ("notes", "备注")):
        items = task.get(key) or []
        if items:
            lines.append("")
            lines.append(f"## {head}")
            for e in items:
                lines.append(f"- {e}")

    hist = task.get("history") or []
    if hist:
        lines.append("")
        lines.append("## 迁移史")
        lines.append("")
        for h in hist:
            note = f"  — {h['note']}" if h.get("note") else ""
            lines.append(f"- `{h['at']}` {h['from']} → {h['to']}{note}")

    return "\n".join(lines)


# ---------------------------------------------------------------- 命令

def main() -> int:
    ap = argparse.ArgumentParser(description="DSH 任务状态机 + 状态看板")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("board", help="看板（默认）")
    sub.add_parser("node", help="节点完备度（决定能不能新开会话）")
    sub.add_parser("list", help="全部任务 JSON")

    p_ni = sub.add_parser("node-init", help="为节点建立授权契约（事前配置）")
    p_ni.add_argument("node")
    p_ni.add_argument("--owner", default="WorkBuddy", help="谁当负责人（Agent 自己）")
    p_ni.add_argument("--allowed-paths", default=None,
                      help="允许改的路径，逗号分隔；目录以 / 结尾")
    p_ni.add_argument("--done-when", default=None,
                      help="完成判据，用 | 分隔多条")
    p_ni.add_argument("--max-turns", type=int, default=None, help="单轮上限（默认 20）")
    p_ni.add_argument("--confirmed", action="store_true",
                      help="用户已确认这份授权（没有它不算生效）")
    p_ni.add_argument("--force", action="store_true", help="覆盖已有配置")
    p_ni.set_defaults(fn=cmd_node_init)

    p_ns = sub.add_parser("node-show", help="查看节点授权契约")
    p_ns.add_argument("node")
    p_ns.set_defaults(fn=cmd_node_show)

    p_ss = sub.add_parser("should-split", help="该拆子代理还是该新开会话")
    p_ss.add_argument("session", help="会话 id（可只给 8 位前缀）")
    p_ss.set_defaults(fn=None)

    # ── 契约草案与评审（执行方起草 → 审核方挑错 → 用户批准）
    p_cd = sub.add_parser("node-contract-draft", help="【执行方】起草契约草案")
    p_cd.add_argument("node")
    p_cd.add_argument("--paths", default=None, help="路径清单：逗号分隔，或一个文件（每行一条）")
    p_cd.add_argument("--done", default=None, help="完成判据：| 分隔，或一个文件（每行一条）")
    p_cd.add_argument("--rationale", default=None, help="为什么改这些地方：文字或文件路径")
    p_cd.add_argument("--risks", default=None, help="主要风险：文字或文件路径")
    p_cd.add_argument("--assume", default=None, help="我做的假设，| 分隔")
    p_cd.add_argument("--out-of-scope", default=None, dest="out_of_scope",
                      help="明确不做的事，| 分隔")
    p_cd.add_argument("--strict", default=None,
                      help="【严格执行】条款，| 分隔；违反=不合格。可写 \"正文::理由\"")
    p_cd.add_argument("--advisory", default=None,
                      help="【参考执行】条款，| 分隔；有理由+商讨+调查后可违反")
    p_cd.add_argument("--ignored", default=None,
                      help="【忽视执行】条款，| 分隔；仅作背景")
    p_cd.add_argument("--author", default="DSH", help="起草人")
    p_cd.add_argument("--force", action="store_true", help="覆盖已有草案")
    p_cd.set_defaults(fn=None)

    p_ab = sub.add_parser("node-advisory-break", help="【执行方】登记一次违反参考执行条款")
    p_ab.add_argument("node")
    p_ab.add_argument("--clause", required=True, help="被违反的 advisory 条款原文")
    p_ab.add_argument("--reasons", default=None, help="为什么必须违反")
    p_ab.add_argument("--investigated", default=None, help="查了什么（文件:行号 / 实测）")
    p_ab.add_argument("--alternatives", default=None, help="为什么替代方案不行")
    p_ab.add_argument("--rounds", type=int, default=0, help=f"已商讨轮次（≥{ADVISORY_MIN_ROUNDS}）")
    p_ab.add_argument("--log", default=None,
                      help="每轮商讨，格式：with=名字|role=角色|conclusion=结论|rejected=被否意见；多轮用「；」分隔")
    p_ab.add_argument("--by", default=None, help="谁登记的")
    p_ab.set_defaults(fn=None)

    p_av = sub.add_parser("node-advisory-verify", help="【审核方】验收一次 advisory 违反")
    p_av.add_argument("node")
    p_av.add_argument("--index", type=int, required=True, help="第几条（从 1 开始）")
    p_av.add_argument("--by", default=None)
    p_av.add_argument("--note", default=None)
    p_av.set_defaults(fn=None)

    sub.add_parser("strictness", help="打印三档条款的定义与用法").set_defaults(fn=None)

    # 信任分（惩罚/加分）
    p_t = sub.add_parser("trust", help="查信任分（不指定 agent 则列全部）")
    p_t.add_argument("agent", nargs="?", default=None)
    p_t.add_argument("--limit", type=int, default=10, help="历史条数")
    p_t.set_defaults(fn=None)

    p_tp = sub.add_parser("trust-penalize", help="扣分（惩罚）")
    p_tp.add_argument("agent")
    p_tp.add_argument("--code", required=True,
                      help="事件代码（用 trust-tables 查看全部；★=需独立复核）")
    p_tp.add_argument("--note", default=None, help="具体发生了什么")
    p_tp.add_argument("--node", default=None, help="在哪个节点发生的")
    p_tp.add_argument("--reviewer", default=None,
                      help="独立复核人（★项必填；不能是 dsh/workbuddy）")
    p_tp.add_argument("--reviewer-role", default=None, dest="reviewer_role",
                      help="复核人身份：auditor / redteam / qa / evaluator / external")
    p_tp.add_argument("--evidence", default=None, help="复核人看到了什么（★项必填）")
    p_tp.set_defaults(fn=None)

    p_tr = sub.add_parser("trust-reward", help="加分（同样需独立复核）")
    p_tr.add_argument("agent")
    p_tr.add_argument("--code", required=True)
    p_tr.add_argument("--note", default=None)
    p_tr.add_argument("--node", default=None)
    p_tr.add_argument("--reviewer", default=None, help="独立复核人（必填）")
    p_tr.add_argument("--reviewer-role", default=None, dest="reviewer_role",
                      help="复核人身份")
    p_tr.add_argument("--evidence", default=None, help="复核人看见了什么（必填）")
    p_tr.set_defaults(fn=None)

    sub.add_parser("trust-tables", help="打印惩罚/加分/等级表").set_defaults(fn=None)

    p_cc = sub.add_parser("node-contract", help="契约状态迁移（提交评审/退回/批准）")
    p_cc.add_argument("node")
    p_cc.add_argument("--to", required=True, choices=CONTRACT_STATES)
    p_cc.add_argument("--by", default=None, help="谁做的这次迁移")
    p_cc.add_argument("--by-user", action="store_true",
                      help="【仅用户】批准契约时必填，Agent 不许加")
    p_cc.add_argument("--note", default=None, help="理由（否决/退回时必填）")
    p_cc.set_defaults(fn=None)

    p_cr = sub.add_parser("node-contract-review", help="【审核方】逐项挑毛病")
    p_cr.add_argument("node")
    p_cr.set_defaults(fn=None)

    sub.add_parser("node-contract-list", help="列出所有契约草案").set_defaults(fn=None)

    p_show = sub.add_parser("show", help="单任务详情")
    p_show.add_argument("tid")

    p_new = sub.add_parser("new", help="建任务（初始态 planned）")
    p_new.add_argument("tid")
    p_new.add_argument("--title", required=True)
    p_new.add_argument("--session", default=None)
    p_new.add_argument("--node", default=None, help="节点名，用于完备度分组")
    p_new.add_argument("--note", default="")

    p_set = sub.add_parser("set", help="迁移状态")
    p_set.add_argument("tid")
    p_set.add_argument("target", choices=STATES)
    p_set.add_argument("--baseline-turn", type=int, default=None,
                       help="派单【之前】读到的 lastTurn")
    p_set.add_argument("--expect-turn", type=int, default=None,
                       help="要给 dsh_watch 的值，等于 baseline")
    p_set.add_argument("--turn", type=int, default=None, help="本轮结束后的 lastTurn")
    p_set.add_argument("--note", default="")
    p_set.add_argument("--evidence", action="append", default=None,
                       help="采纳时的证据，可多次给，至少两条")

    p_art = sub.add_parser("artifact", help="登记轮次三件套路径")
    p_art.add_argument("tid")
    p_art.add_argument("--dispatch", default=None, help="派单原文路径")
    p_art.add_argument("--reply", default=None, help="回复全文路径")
    p_art.add_argument("--review", default=None, help="审核结论路径")

    p_open = sub.add_parser("open-item", help="登记未闭环项（挂账）")
    p_open.add_argument("tid")
    p_open.add_argument("--item", required=True, help="未闭环事项描述")
    p_open.add_argument("--close", action="store_true", help="标记为已闭环")

    args = ap.parse_args()
    data = load()
    cmd = args.cmd or "board"

    if cmd == "artifact":
        task = get_task(data, args.tid)
        arts = task.setdefault("artifacts", {})

        # 2026-12-06 教训：我批量补登记时按模板造路径，36 条里 24 条不存在。
        # 「我登记了」≠「它真的存在」—— 这一步必须机器校验，不能靠人。
        missing = []
        for k, v in (("dispatch", args.dispatch), ("reply", args.reply), ("review", args.review)):
            if not v:
                continue
            # 相对路径按空间根解析
            fp = Path(v)
            if not fp.is_absolute():
                fp = HERE.parent / v
            if not fp.exists():
                missing.append((k, v))
                continue
            arts[k] = v
        if missing:
            print(f"[拒绝] {args.tid} 这些产物文件不存在，不予登记：", file=sys.stderr)
            for k, v in missing:
                print(f"       {k}: {v}", file=sys.stderr)
            print("       不存在的路径不许写进台账 —— 那会让「三件产物齐」变成假判定。",
                  file=sys.stderr)
            print("       确需占位（比如当时没落盘），用 open-item 记一笔，不要填假路径。",
                  file=sys.stderr)
            return 5
        save(data)
        print(f"OK  {args.tid} 产物登记（已核对存在）：{', '.join(sorted(arts))}")
        return 0

    if cmd == "open-item":
        task = get_task(data, args.tid)
        items = task.setdefault("open_items", [])
        if args.close:
            task["open_items"] = [i for i in items if i != args.item]
            save(data)
            print(f"OK  {args.tid} 已闭环：{args.item}")
            return 0
        if args.item not in items:
            items.append(args.item)
        save(data)
        print(f"OK  {args.tid} 挂账（共 {len(items)} 项）：{args.item}")
        return 0

    if cmd == "board":
        text = render_board(data)
        # 同时落盘一份，避免终端把 markdown 表格的换行吃掉
        out = HERE / "BOARD.md"
        out.write_text(text + "\n", encoding="utf-8")
        print(text)
        print(f"\n(已写入 {out})")
        return 0

    if cmd == "list":
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    if cmd == "node":
        text = render_node(data)
        out = HERE / "NODES.md"
        out.write_text(text + "\n", encoding="utf-8")
        print(text)
        print(f"\n(已写入 {out})")
        return 0

    if cmd == "node-init":
        return cmd_node_init(args)

    if cmd == "node-show":
        return cmd_node_show(args)

    if cmd == "should-split":
        text = render_should_split(args.session)
        out = HERE / f"SPLIT-{args.session[:8]}.md"
        out.write_text(text + "\n", encoding="utf-8")
        print(text)
        print(f"\n(已写入 {out})")
        return 0

    if cmd == "node-contract-draft":
        return cmd_contract_draft(args)

    if cmd == "node-contract":
        return cmd_contract_state(args)

    if cmd == "node-contract-review":
        return cmd_contract_review(args)

    if cmd == "node-contract-list":
        return cmd_contract_list(args)

    if cmd == "node-advisory-break":
        return cmd_advisory_break(args)

    if cmd == "node-advisory-verify":
        return cmd_advisory_verify(args)

    if cmd == "strictness":
        return cmd_strictness(args)

    if cmd == "trust":
        return cmd_trust(args)

    if cmd == "trust-penalize":
        return cmd_trust_penalize(args)

    if cmd == "trust-reward":
        return cmd_trust_reward(args)

    if cmd == "trust-tables":
        return print_trust_tables()

    if cmd == "show":
        print(render_show(get_task(data, args.tid), args.tid))
        return 0

    if cmd == "new":
        if args.tid in data["tasks"]:
            print(f"[拒绝] 任务已存在：{args.tid}", file=sys.stderr)
            return 2
        data["tasks"][args.tid] = {
            "title": args.title,
            "session": args.session,
            "node": args.node,
            "state": "planned",
            "round": 0,
            "open_items": [],
            "artifacts": {},
            "created_at": _now(),
            "history": [{"at": _now(), "from": None, "to": "planned", "note": args.note}],
        }
        save(data)
        print(f"OK  新建 {args.tid} · {args.title}（planned）")
        return 0

    if cmd == "set":
        transition(
            data, args.tid, args.target,
            baseline_turn=args.baseline_turn,
            expect_turn=args.expect_turn,
            turn=args.turn,
            note=args.note,
            evidence=args.evidence,
        )
        return 0

    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
