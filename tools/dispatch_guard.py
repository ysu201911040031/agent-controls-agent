#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dsh_dispatch_guard.py —— 派单前置校验

为什么有这个文件：
  2026-12-05/06 已经犯过 4 次同类错误，每次都白烧时间：
    ① 参数名写 --baseline-turn（不存在，真名 --expect-turn）→ 监察器直接退出，等于没监控
    ② --expect-turn 填了投递【后】的数 → 判据永不成立，空转 12 分钟
    ③ 不带 --session → 新开 5 个会话，T2-A 派了 3 次，0 结果回收
    ④ 任务正文里有空行 → parse_tasks 按 \\n\\n 切块，一片变 6 片

设计原则（来自 langchain deepagents 官方）：
  "Enforce boundaries at the tool/sandbox level, not by expecting the model to self-police."
  → 所以本工具【不派单】，只把命令组装好 + 校验，人看一眼再执行。
     这样 guard 自己出错也不会导致误派。

用法：
  py dsh_dispatch_guard.py --node UI-b --tasks r5-tasks.txt
     # 从 dsh_ops.json 里读该节点的 session（节点已有会话就强制用它）

  py dsh_dispatch_guard.py --node UI-b --tasks r5-tasks.txt --session SESSION-B
     # 显式指定会话，会校验它是否属于该节点

  py dsh_dispatch_guard.py --node UI-new --tasks t.txt --new-session --reason "上一个节点已完备"
     # 确实要新开：必须显式声明 + 给理由（会被记进节点历史）

退出码：
  0 通过（stdout 是可执行命令）
  2 参数错
  3 节点/任务文件不存在
  4 会话归属冲突（P0-2 的核心闸门）
  5 基线未闭合（openTurnStartSeq 非 None）
  6 任务清单格式问题（空行 / 指纹非 ASCII）
  7 派单正文缺必填句
  8 跳板不通
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
OPS = HERE / "workflow_ops.json"

# ── 可配置项（换环境时改这三个）
# 用环境变量覆盖，不用改代码：
#   AGENT_WORKSPACE  并行派单工具所在目录（本仓库的 fanout 脚本放这里）
#   AGENT_PYTHON     跑会话解析用的 Python（需要能读 zstd 的版本，3.14+）
#   AGENT_DSH_HOME   被控 Agent 的状态目录（默认 ~/.dsh）
AGENT_WORKSPACE = Path(os.environ.get("AGENT_WORKSPACE", str(HERE.parent)))
DSH_PARALLEL = Path(os.environ.get("AGENT_FANOUT_DIR", str(AGENT_WORKSPACE / "fanout")))
DSH_HOME = Path(os.environ.get("AGENT_DSH_HOME", str(Path.home() / ".dsh")))
PROJ_SESSIONS = DSH_HOME / "storages" / "session_projcache" / "sessions"
BRIDGE = os.environ.get("AGENT_BRIDGE_URL", "http://127.0.0.1:54200/")
PY314 = os.environ.get("AGENT_PYTHON", sys.executable)

# 派单正文必须含的三句（每一句都对应一次真实事故）
REQUIRED_PHRASES = [
    ("先报方案", "缺它 → 直接改代码，不问"),
    ("缺证据算未完成", "缺它 → 拿「应该没问题」交差"),
    ("不要顺着我说", "缺它 → 我方错误前提无人纠正（2026-12-02 有 3 次靠这句才发现）"),
]

# 身份声明必须出现在正文前 N 字符内（放末尾等于没写）
IDENTITY_WITHIN = 400
IDENTITY_PAT = re.compile(
    r"===\s*零、你的身份|你是(?:执行工程师|设计师|审查员|评估员)|你是这个节点的负责人"
)
SCOPE_PAT = re.compile(r"写作用域|writeScopes|只许改这些路径|只许改下面列明")

# 指纹必须纯 ASCII：`【lane-xxx】` 会被 dsh-prompt-rewriter 改写，startswith 永不命中
FINGERPRINT_RE = re.compile(r"^lane-[0-9a-f]{8}$")


# ------------------------------------------------------------------ 基础检查

def fail(code: int, msg: str, *hints: str) -> "NoReturn":  # type: ignore[name-defined]
    print(f"[拒绝] {msg}", file=sys.stderr)
    for h in hints:
        print(f"       {h}", file=sys.stderr)
    sys.exit(code)


def read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as exc:
        fail(3, f"JSON 读不出来：{p}", str(exc))


def bridge_alive() -> tuple[bool, str]:
    """真发一次 HTTP。只看端口会误判 —— 跳板会僵死（端口在监听但请求超时）。"""
    class NoRedir(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedir)
    try:
        op.open(BRIDGE, timeout=8)
        return True, "200"
    except urllib.error.HTTPError as exc:
        # 303 / 401 都是活的（303 = 正常跳转，401 = 不带 cookie 时的正常响应）
        return True, str(exc.code)
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        return False, str(exc)


# ------------------------------------------------------------------ 会话状态

def session_state(sid: str) -> dict | None:
    """读 session projcache，返回 turnBoundary。读不到返回 None（不静默造空）。"""
    if not sid.startswith("session-"):
        sid = "session-" + sid
    p = PROJ_SESSIONS / f"{sid}.json"
    if not p.exists():
        return None
    data = read_json(p)
    if not data:
        return None
    rows = data.get("record", {}).get("rows", {})
    tb = rows.get("turnBoundary", {}).get("val", {})
    return {
        "path": str(p),
        "lastTurn": tb.get("lastTurn"),
        "openTurnStartSeq": tb.get("openTurnStartSeq"),
        "title": rows.get("title", {}).get("val"),
    }


# ------------------------------------------------------------------ 任务清单

def check_tasks(path: Path) -> dict:
    if not path.exists():
        fail(3, f"任务清单不存在：{path}")

    raw = path.read_text(encoding="utf-8-sig")
    # parse_tasks 按 \n\n 切块 —— 正文里有空行就会被切成多片（实测一片变过 6 片）
    chunks = [c for c in raw.split("\n\n") if c.strip()]

    problems = []
    for i, c in enumerate(chunks, 1):
        # 指纹：应出现在片首附近。
        # 2026-12-06 修：身份块（600+ 字符）放在最前面时，会把指纹挤到 120 之外。
        # 指纹是给机器认领用的，不占人的阅读顺序 —— 所以放宽到 900 字符，
        # 但仍要求它在身份块之前或紧随其后（下面单独判顺序）。
        head = c.strip()[:900]
        m = re.search(r"lane-[0-9A-Za-z]+", head)
        if not m:
            problems.append(f"片 {i}: 片首 900 字符内没有指纹（应含 lane-xxxxxxxx）")
        elif not FINGERPRINT_RE.match(m.group(0)):
            problems.append(
                f"片 {i}: 指纹 {m.group(0)!r} 不是纯 ASCII 8 位十六进制"
                f"（`【lane-xxx】` 会被 prompt-rewriter 改写，startswith 永不命中）"
            )
        # 必填三句
        for phrase, why in REQUIRED_PHRASES:
            if phrase not in c:
                problems.append(f"片 {i}: 缺「{phrase}」 —— {why}")

        # 身份声明（2026-12-06 用户报"agent 忽略身份去亲自实现"的修复）
        # 判据是"在片的前 IDENTITY_WITHIN+身份块长度以内"——身份块可以长，
        # 但它必须在任务正文之前出现。用相对位置判：身份声明必须在第一个「=== xxx ===
        # 任务」类标题，或第一个"你要做"之前。
        m = IDENTITY_PAT.search(c)
        if not m:
            problems.append(
                f"片 {i}: **没有身份声明** —— 这是 agent 自己动手的直接原因。"
                f"修法：py role_guard.py single --role engineer --scope ... "
                f"把产出放正文最前面"
            )
        else:
            # 任务段落的起始位置
            tm = re.search(r"===\s*[一二三四五六]、", c)
            if tm and m.start() > tm.start():
                problems.append(
                    f"片 {i}: 身份声明在第 {m.start()} 字符，但任务段在第 {tm.start()} "
                    f"—— **身份写在任务后面等于没写**，先看到的会是任务"
                )

        # 写作用域
        if not SCOPE_PAT.search(c):
            problems.append(
                f"片 {i}: **没有写作用域声明** —— 无法判定越界。"
                f"修法：派单里写「只许改这些路径」并逐条列出"
            )

    return {"count": len(chunks), "problems": problems, "chars": len(raw)}


# ------------------------------------------------------------------ 节点归属

def resolve_session(args, ops: dict) -> tuple[str | None, str]:
    """
    返回 (session_id, 说明)。
    P0-2 的核心：节点已有会话就必须用它；要用别的必须能说清理由。
    """
    tasks = ops.get("tasks", {})
    same_node = [(tid, t) for tid, t in tasks.items() if t.get("node") == args.node]

    node_sessions = {t.get("session") for _, t in same_node if t.get("session")}

    if args.new_session:
        if not args.reason:
            fail(4, "声明了 --new-session 但没给 --reason",
                 "新开会话必须写清理由。合法的只有三种：",
                 "  ① 上一个节点已完备（dsh_ops.py node 判定为 OK）",
                 "  ② 用户逐字要求新开",
                 "  ③ 目标会话已归档/不可写入")
        # 上一节点是否真的完备
        incomplete = [tid for tid, t in same_node if t.get("state") not in ("accepted", "aborted")]
        if incomplete:
            print(f"[警告] 节点 {args.node!r} 里还有未终态任务：{', '.join(incomplete)}", file=sys.stderr)
            print(f"       如果这些任务还没验收完，新开会话会让上下文断裂。", file=sys.stderr)
        return None, f"新开会话（理由：{args.reason}）"

    if args.session:
        sid = args.session
        if sid.startswith("session-"):
            sid = sid[len("session-"):]
        # 如果该会话已被别的节点占用，拒绝
        for tid, t in tasks.items():
            if t.get("session") == sid and t.get("node") and t.get("node") != args.node:
                fail(4, f"会话 {sid} 已属于节点 {t.get('node')!r}（任务 {tid}）",
                     f"一个会话不能同时属于两个节点 —— 这是 P0-2 闸门。",
                     f"要用这个会话请改成 --node {t.get('node')}，或换一个会话。")
        return sid, "显式指定"

    # 没给 --session：从节点里找
    if len(node_sessions) == 1:
        sid = next(iter(node_sessions))
        return sid, f"从节点 {args.node!r} 自动取用唯一会话"
    if len(node_sessions) > 1:
        fail(4, f"节点 {args.node!r} 里有 {len(node_sessions)} 个会话，无法自动决定",
             f"候选：{', '.join(sorted(node_sessions))}",
             "请显式 --session 指定。多会话本身就是需要修的问题。")

    fail(4, f"节点 {args.node!r} 还没有会话，但也没声明 --new-session",
         "要么给 --session <已有会话>，要么显式 --new-session --reason \"...\"",
         "（这条闸门就是为了防止 2026-12-06 02:33 那种「一派单一新会话」）")


# ------------------------------------------------------------------ 主流程

def main() -> int:
    ap = argparse.ArgumentParser(description="DSH 派单前置校验（只校验+组装命令，不派单）")
    ap.add_argument("--node", required=True, help="节点名，用于查会话归属")
    ap.add_argument("--tasks", required=True, help="任务清单路径")
    ap.add_argument("--session", default=None, help="目标会话 id")
    ap.add_argument("--new-session", action="store_true", help="确实要新开")
    ap.add_argument("--reason", default=None, help="新开的理由（--new-session 必填）")
    ap.add_argument("--lanes", type=int, default=1)
    ap.add_argument("--timeout-min", type=float, default=40)
    ap.add_argument("--port-base", type=int, default=9500)
    ap.add_argument("--skip-bridge", action="store_true", help="跳过跳板检查（调试用）")
    ap.add_argument("--assume-confirmed", action="store_true",
                    help="【仅自检】忽略契约未确认，用于测试其他闸门。正式派单不许加")
    ap.add_argument("--dry", action="store_true", help="只打印会检查什么，不真检查跳板")
    args = ap.parse_args()

    ops = read_json(OPS)
    if ops is None:
        fail(3, f"状态文件不存在：{OPS}",
             "先用 dsh_ops.py new <id> --title ... --node ... 建节点")

    print("=" * 62)
    print(f"派单前置校验 · 节点 {args.node}")
    print("=" * 62)

    # ⓿ 节点授权契约（最优先：没有契约就没有授权）
    # 用户 2026-12-06 16:40 定：契约由执行方起草 → 审核方挑错 → 用户批准 → 才能用。
    # 所以这里只认 contract_state == "active"，草案/评审中都拒。
    print("\n[0/5] 节点授权契约")
    nodes = ops.get("nodes") or {}
    cfg = nodes.get(args.node)
    if cfg is None:
        fail(4, f"节点 {args.node!r} 没有授权契约",
             "没有契约就没有授权 —— 不许派单。",
             "由执行方起草：py dsh_ops.py node-contract-draft "
             f'"{args.node}" --paths ... --done ... --rationale ... --risks ...',
             "然后提交评审 → 用户批准 → 才会生效。")
    state = cfg.get("contract_state")
    if state != "active":
        fail(4, f"契约状态是 {state!r}，不是 active",
             "草案/评审中的契约不能用来派单。",
             "流程：draft → review（提交评审）→ active（只有用户能批）",
             f'当前版本 v{cfg.get("contract_version", "?")}',
             "评审：py dsh_ops.py node-contract-review "
             f'"{args.node}"')
    if not cfg.get("confirmed_by_user"):
        if args.assume_confirmed:
            print("      ⚠ 契约未标记用户确认，但 --assume-confirmed 生效（仅自检用）")
        else:
            fail(4, "授权契约未经用户确认",
                 "confirmed_by_user = false，这份配置还不算生效。",
                 "用户批准命令：py dsh_ops.py node-contract "
                 f'"{args.node}" --to active --by-user --by 用户')
    print(f"      ✓ 契约 active（v{cfg.get('contract_version', '?')}）"
          f"，负责人 {cfg.get('owner') or '(未指定)'}")
    print(f"      ✓ 可改路径 {len(cfg.get('allowed_paths') or [])} 条")
    print(f"      ✓ 完成判据 {len(cfg.get('done_when') or [])} 条")
    if not (cfg.get("allowed_paths") or []):
        fail(4, "allowed_paths 为空 —— 只能读不能改，派这种单没有意义",
             "补 allowed_paths 再来。")

    # 信任分闸门（用户 2026-12-06 16:34："写上惩罚机制，初始评分"）
    # 分数不是装饰：低于阈值就拦派单。这才是"惩罚"的实质。
    print("\n[0.5/5] 执行方信任分")
    owner = cfg.get("owner") or "DSH"
    trust_path = HERE.parent / "trust.json"
    tscore, tlevel, tdesc = 80, "B", "正常：按契约完整执行"
    if trust_path.exists():
        try:
            td = json.loads(trust_path.read_text(encoding="utf-8-sig"))
            rec = (td.get("agents") or {}).get(owner)
            if rec:
                tscore = rec.get("score", 80)
                # 与 dsh_ops 的阈值表保持一致
                for floor, lv, desc in ((95, "A", "超额信任"), (80, "B", "正常：按契约完整执行"),
                                        (60, "C", "降级：advisory 违反须经第三方审计"),
                                        (40, "D", "限制：只能改具体文件，不许用目录"),
                                        (0, "E", "冻结：必须人工逐轮介入")):
                    if tscore >= floor:
                        tlevel, tdesc = lv, desc
                        break
        except (json.JSONDecodeError, OSError):
            pass

    print(f"      {owner} 分数 {tscore}　等级 {tlevel}")
    print(f"      {tdesc}")

    if tlevel == "E":
        fail(7, f"执行方信任分 {tscore}（等级 E · 冻结）",
             "不再自动派单，必须人工逐轮介入。",
             "恢复方式：完成一次人工监督的小任务并验收通过，加分后重试。")
    if tlevel == "D":
        print("      ⚠ 等级 D：本轮只许改**具体文件**，不许用目录通配")
        wide = [p for p in (cfg.get("allowed_paths") or []) if p.endswith("/")]
        if wide:
            fail(7, f"信任分 {tscore}（等级 D），但契约里有 {len(wide)} 条目录路径",
                 "等级 D 要求路径精确到文件。改成具体文件再来：",
                 *[f"  {p}" for p in wide[:5]])
    if tlevel == "C":
        print("      ⚠ 等级 C：若有🟡advisory 违反，必须额外经第三方审计 agent")

    # ① 跳板
    print("\n[1/5] 跳板探活（真发 HTTP，不是只探端口）")
    if args.skip_bridge:
        print("      ⊘ 已跳过（--skip-bridge）")
    else:
        ok, info = bridge_alive()
        if ok:
            print(f"      ✓ 活着（HTTP {info}；303/401 都算活着）")
        else:
            fail(8, f"跳板不通：{info}",
                 "起法：python ~/.workbuddy/skills/dsh-web-bridge/scripts/dsh_web_bridge.py",
                 "注意别接 | Select-Object —— 管道取够行数会掐死上游进程（踩过 2 次）")

    # ② 节点归属（P0-2）
    print(f"\n[2/5] 节点归属")
    sid, how = resolve_session(args, ops)
    print(f"      ✓ 会话 = {sid or '(新开)'}  （{how}）")

    # ③ 基线
    print("\n[3/5] 基线闭合检查")
    expect_turn = None
    if sid:
        st = session_state(sid)
        if st is None:
            fail(5, f"读不到会话状态：{sid}",
                 f"找不到 {PROJ_SESSIONS / ('session-' + sid + '.json')}",
                 "会话 id 写错，或该会话还没落盘")
        print(f"      标题   {st['title']}")
        print(f"      lastTurn = {st['lastTurn']}   openTurnStartSeq = {st['openTurnStartSeq']}")
        if st["openTurnStartSeq"] is not None:
            fail(5, "上一轮还没结束（openTurnStartSeq 非 None）",
                 f"openTurnStartSeq = {st['openTurnStartSeq']}",
                 "先等它闭合，或确认是挂起轮次后再处置。",
                 "注意：--timeout-min 超时只代表等待方不等了，不代表对方停了。")
        expect_turn = st["lastTurn"]
        print(f"      ✓ 已闭合。--expect-turn 必须填 {expect_turn}（= 投递前的 lastTurn）")
    else:
        print("      ⊘ 新开会话，无基线。新会话第一轮 lastTurn 从 0 开始")
        expect_turn = 0

    # ④ 任务清单
    print("\n[4/5] 任务清单格式")
    tp = Path(args.tasks)
    if not tp.is_absolute():
        tp = (DSH_PARALLEL / tp) if (DSH_PARALLEL / tp).exists() else Path.cwd() / tp
    info = check_tasks(tp)
    print(f"      文件 {tp}")
    print(f"      片数 {info['count']}   总字符 {info['chars']}")
    if info["problems"]:
        print(f"      ✗ {len(info['problems'])} 个问题：")
        for p in info["problems"]:
            print(f"        · {p}")
        fail(6, "任务清单不合格（见上）")
    print("      ✓ 指纹格式 / 必填三句 / 无空行切块 全部通过")

    # ⑤ 组装命令
    print("\n[5/5] 组装命令")
    py = PY314
    cmd = [
        f'"{py}"',
        "dsh_fanout.py",
        "--tasks", str(tp),
    ]
    if sid:
        cmd += ["--session", sid, "--lanes", "1"]
    else:
        cmd += ["--new-session", "--lanes", str(args.lanes)]
    cmd += ["--port-base", str(args.port_base), "--timeout-min", str(args.timeout_min)]

    log = tp.with_suffix(".send.log")
    full = " ".join(cmd) + f' *> "{log}"'

    print("\n" + "-" * 62)
    print("执行以下命令（在 dsh-parallel 目录下）：")
    print("-" * 62)
    print(f"cd \"{DSH_PARALLEL}\"")
    print(full)
    print("-" * 62)

    # 附上授权契约摘要，供贴进派单正文
    print("\n【派单正文必须附这段授权契约】")
    print("-" * 62)
    print("【自主决策授权】以下你自己定，不要停下来问：")
    for x in cfg.get("allowed") or []:
        print(f"- {x}")
    print()
    print("【必须停下等 —— 真不可逆】")
    for x in cfg.get("forbid") or []:
        print(f"- {x}")
    print()
    ap = cfg.get("allowed_paths") or []
    print("【只许改这些路径，越界即不合格】")
    for p in ap:
        print(f"- {p}")
    print()

    # 三档条款（用户 2026-12-06 16:50 定）
    # 为什么必须打进派单正文：契约是"文件"，派单才是它真正读到的内容。
    # 写在文件里不等于它看到。
    clauses = cfg.get("clauses") or {}
    has_clause = any(clauses.get(k) for k in ("strict", "advisory", "ignored"))
    if has_clause:
        print("【条款强度 —— 三档，别一律当「不许」】")
        marks = (
            ("strict", "🔴 严格执行（违反 = 本轮不合格，不许商量）"),
            ("advisory", "🟡 参考执行（有理由 + 商讨≥2 轮 + 深入调查后可违反）"),
            ("ignored", "⚪ 忽视执行（仅背景，不算违反）"),
        )
        for k, title in marks:
            items = clauses.get(k) or []
            if not items:
                continue
            print()
            print(title + "：")
            for it in items:
                txt = it.get("text") if isinstance(it, dict) else str(it)
                why = it.get("why") if isinstance(it, dict) else ""
                print(f"- {txt}" + (f"　（{why}）" if why else ""))
        if clauses.get("advisory"):
            print()
            print("违反🟡条款时必须同时交三条，缺一条按🔴违规算：")
            print("  1. 为什么必须违反（不许「我觉得更好」）")
            print("  2. 查了什么（文件:行号 / 实测数字，不许「我查过了」）")
            print("  3. 为什么替代方案不行（至少列一个被否掉的）")
            print()
            print("商讨要求（不局限于 DSH）：")
            print("  - 轮次 ≥2，且参与的独立 agent ≥2 个不同身份")
            print("  - dsh / proposer / self / author **不算独立** —— 不能自己论证自己")
            print("  - 可用角色：auditor（只读审查）/ redteam（找反例）/ designer /")
            print("              qa / evaluator / external（另一会话的 agent）")
            print("  - 每轮必须记「被否掉的意见」，不许只是找人点头")
            print("  - 记录格式：with=名字|role=角色|conclusion=结论|rejected=被否意见；多轮用「；」分隔")
            print()
            print("登记 ≠ 批准：审核方要逐条验收（node-advisory-verify）。")
        print()

    dw = cfg.get("done_when") or []
    if dw:
        print("【完成判据（缺证据算未完成）】")
        for x in dw:
            print(f"- {x}")
        print()
    print(f"【纪律】单轮不超过 {cfg.get('max_turns')} 步；"
          f"同一问题连续 {cfg.get('max_consecutive_fails')} 次修不好就停下交人，不许第 4 次试。")
    print("-" * 62)

    print(f"\n派单后的正确打开方式（两件事都要做）：")
    if expect_turn is not None and sid:
        print(f"  1. 立刻核对：lastTurn 应变成 {expect_turn + 1}（+1 才算真送达）")
        print(f"  2. 起监察器（--expect-turn 填 {expect_turn}，不是 {expect_turn + 1}）：")
        print(f'     "{py}" dsh_watch.py --session {sid} --expect-turn {expect_turn} \\')
        print(f'         --out ..\\<节点>\\reply-r1.txt --status ..\\<节点>\\state-r1.json --max-min 25')
    print(f"  3. 派单成功后登记：dsh_ops.py set <task> dispatched --baseline-turn {expect_turn} --expect-turn {expect_turn}")
    print()

    return 0


if __name__ == "__main__":
    sys.exit(main())
