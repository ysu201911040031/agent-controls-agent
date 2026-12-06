#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
agent-delegation-contract · 编排工具（纯标准库，无第三方依赖）

设计原则：凡是"做到了吗"的问题，都用机制保证，不用文字保证。
所以下面每一条闸门都是**拒绝执行**，不是"提醒一下"。

子命令：
  doctor                     前置检查
  node-new <name> ...        建节点（从需求说明开始）
  contract-draft <name> ...  起草契约（执行方用）
  contract-review <name>     审契约（审核方用，机器筛形式）
  contract-active <name>     批准转 active（**只有用户能跑**）
  contract-show <name>       看契约
  review-paths <repo> ...    查改了什么 + 是否越界（越界自动扣分）
  trust-tables               惩罚/加分/等级表
  trust [agent]              查信任分
  strictness                 三档定义
  should-split <session>     该拆子代理还是新开会话
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = HERE / "state.json"
TRUST = HERE / "trust.json"

VERSION = "1.1"

# ────────────────────────────────────────────── 工作目录规范
#
# 为什么需要这个：产出散落在各处，事后找不到"这轮到底做了什么"。
# 用户 2026-12-06 定："让 Agent 动手前先建一个包括协作、记录、汇报、产出等的目录"
#
# 设计取舍：目录里放**人看的**，state.json 里放**机器判的**。
# 写入时双向生成（不让人手抄），避免两处真相不一致。
#
# 六个子目录是固定的 —— 不让人自己设计结构，因为"结构不统一"本身就是问题。
WORKDIRS = {
    "00-需求": {
        "谁写": "需求方",
        "放什么": "用户原话、需求解读、已明确的边界",
        "何时": "派单前",
        "文件": "BRIEF.md",
        "必填": True,
        "为什么": "没有它，执行方只能自己猜「用户到底要什么」，猜错整轮白做",
    },
    "01-契约": {
        "谁写": "执行方起草，用户批准",
        "放什么": "契约正文、三档条款、用户批准记录",
        "何时": "动手前",
        "文件": "CONTRACT.md",
        "必填": True,
        "为什么": "契约是唯一授权依据；缺它就没有「越界」这个概念",
    },
    "02-协作": {
        "谁写": "执行方（负责人）",
        "放什么": "派单原文、各方回复、商讨记录、子代理分工",
        "何时": "协作过程中持续写",
        "文件": "DISPATCH.md / COUNCIL.md",
        "必填": True,
        "为什么": "「谁来做的、商量了什么」是事后唯一能复盘的东西",
    },
    "03-记录": {
        "谁写": "执行方",
        "放什么": "做了什么、改了什么、遇到什么、怎么解决的",
        "何时": "过程中持续写",
        "文件": "LOG.md",
        "必填": True,
        "为什么": "汇报是结论，记录是过程；出问题时只有过程能定位",
    },
    "04-产出": {
        "谁写": "执行方",
        "放什么": "实际交付物（报告、代码清单、截图、编译输出）",
        "何时": "每完成一项就放",
        "文件": "（按需，文件名要能看出是什么）",
        "必填": True,
        "为什么": "「我生成了 N 个产物」必须能对应到真实文件",
    },
    "05-验收": {
        "谁写": "审核方",
        "放什么": "越界检查、证据核对、结论（合格/不合格）、未闭环清单",
        "何时": "收工时",
        "文件": "REVIEW.md / OPEN-ITEMS.md",
        "必填": True,
        "为什么": "没有验收记录 = 这轮不算完成；没闭环项不记 = 下次一定忘",
    },
}

# 目录名与 makedirs 时用的一级目录
WORKROOT = "work"

# 模板标记：模板文件必须带这个，work-check 见到它就判"还没填"
# 踩过的坑：第一版用"字数 > 60 且不含'待补充'"判实质内容，
# 结果模板自己就满足条件 → 空目录被判成"已填满"，闸门形同虚设。
TEMPLATE_MARK = "<!-- TEMPLATE: 未填 -->"

# ────────────────────────────────────────────── 举证闸门（claim）
#
# 用户 2026-12-06："需不需要给管理 agent 加一个监管 agent 负责核实状态，防止幻觉"
#
# 结论：不加监管 agent，加**举证义务**。理由：
#   ① 监管 agent 的输出「我核实了，没问题」本身又是断言 → 无限倒退
#   ② 真正防幻觉的不是"谁来看"，是"能不能复现"
#   ③ 已有 review-paths / work-check / trust 都是机器判定，不需要人
#
# 所以做成闸门：登记一条结论时**真的去跑那条命令**，
# 跑不出对应输出就拒绝登记 —— 这不是"要求举证"，是"没证据进不来"。

# 结论里出现这些词，就属于「事实性断言」，必须有可复现依据
FACTUAL_MARKERS = (
    "全仓", "只有", "唯一", "没有", "不存在", "调用", "一致", "包含",
    "已确认", "已验证", "已核实", "事实", "实际", "确实", "必然",
    "所有", "任何", "一个都", "均", "都",
)

# 这些词出现 → 说明是推测，不算事实断言，可以不附证据，但必须标 [推测]
SPECULATIVE_MARKERS = ("我推测", "可能", "大概", "估计", "推测", "不确定")


def looks_factual(text: str) -> bool:
    """判断一句话是不是事实性断言（需要有依据）。"""
    if any(s in text for s in SPECULATIVE_MARKERS):
        return False
    return any(f in text for f in FACTUAL_MARKERS)


def run_cmd_and_capture(cmd: str, cwd: str | None = None,
                        timeout: int = 60) -> tuple[int, str]:
    """
    跑一条命令，返回 (退出码, 合并输出)。只用于**只读**取证命令。

    ⚠️ 危险命令判定必须**按命令位置判**，不能全串子串匹配。
    2026-12-06 实测：子串匹配把正常命令全拒了 ——
      · `CalibrationManage` 里含 `ationManage`，子串恰好有 `rm ` → 误判
      · `->stop()` 里的 `->` 含 `>` → 误判为重定向
      · `CtrlForm.cpp --` 拼出 `rm `（...Fo`rm `.cpp）→ 误判（无解，见下）
    所以改成：**只看命令的"动词位置"**（管道/分号/&& 之后的第一个词），
    以及真正的重定向（不经引号包裹的 > 后跟文件）。
    """
    # 拆成多条子命令（| ; && || 换行），逐条看动词
    parts = re.split(r"\||;|&&|\|\||\n", cmd)
    WRITE_VERBS = {
        "rm", "rmdir", "del", "erase", "mv", "move", "cp", "copy",
        "touch", "mkdir", "md", "chmod", "chown", "ln",
        "set-content", "add-content", "out-file", "clear-content",
        "remove-item", "move-item", "copy-item", "new-item",
        "rename-item", "set-item", "format",
    }
    GIT_WRITE = ("reset", "checkout", "push", "clean", "revert", "rm",
                 "commit", "merge", "rebase", "stash", "restore")

    for seg in parts:
        seg = seg.strip()
        if not seg:
            continue
        toks = seg.split()
        if not toks:
            continue
        # 跳过 & 前缀（PowerShell 调用操作符）与变量赋值
        i = 0
        while i < len(toks) and (toks[i] in ("&",) or re.match(r"^\$\w+=", toks[i])):
            i += 1
        if i >= len(toks):
            continue
        verb = toks[i].strip("'\"").lower()
        verb = os.path.basename(verb).replace(".exe", "")
        if verb in WRITE_VERBS:
            return 9, f"[拒绝] 疑似写操作命令：`{toks[i]}`。只接受只读命令。"
        # git 子命令
        if verb == "git" and i + 1 < len(toks):
            sub = toks[i + 1].strip("'\"").lower()
            if sub in GIT_WRITE:
                return 9, f"[拒绝] `git {sub}` 不是只读操作。"

    # 真正的重定向：> 或 >> 后面跟路径（排除 -> 和 >=）
    for m in re.finditer(r"(?<![-=<>])>{1,2}\s*[\w./\\$]", cmd):
        return 9, "[拒绝] 含输出重定向（> / >>）。只接受只读命令。"

    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           cwd=cwd, timeout=timeout)
        out = (r.stdout or "") + (("\n" + r.stderr) if r.stderr else "")
        return r.returncode, out
    except subprocess.TimeoutExpired:
        return 8, f"[超时] 命令 {timeout}s 未返回"
    except Exception as e:  # noqa: BLE001
        return 7, f"[执行失败] {type(e).__name__}: {e}"


def cmd_claim(a) -> int:
    """
    登记一条结论，必须当场跑证据命令并匹配成功。

    用法：
      claim <node> --text "someHandler 全仓只有一处调用" \
                   --verify "git -C <repo> grep -n someHandler -- '*.cpp' '*.h'" \
                   --expect "src/Foo.cpp:123"
    """
    d = jload(STATE, {"nodes": {}})
    n = _node(d, a.node)
    claims = n.setdefault("claims", [])

    text = (a.text or "").strip()
    if len(text) < 6:
        return die(2, "[拒绝] 结论太短，至少 6 字说清是什么")

    # ① 推测必须显式标注，不许混成事实
    if any(s in text for s in SPECULATIVE_MARKERS):
        if not a.as_speculation:
            return die(3,
                       "[拒绝] 这条含推测词（可能/大概/推测…），但不是事实断言。",
                       "       要么拿出证据（--verify），要么加 --as-speculation 明确标成推测。",
                       "       推测不该被当成结论用。")

    # ② 事实断言必须有可复现命令
    need = looks_factual(text)
    if need and not a.verify:
        return die(4,
                   "[拒绝] 这是事实性断言，必须附可复现命令（--verify）。",
                   f"       结论：{text[:60]}",
                   "       命中事实词：" +
                   ", ".join(f for f in FACTUAL_MARKERS if f in text)[:60],
                   "       例：--verify \"git grep -n <符号> -- '*.cpp'\" --expect \"<必须出现的片段>\"")

    if not a.verify:
        # 既不是事实又不是推测 → 允许登记为「无需取证的陈述」
        claims.append({"at": now(), "text": text, "kind": "statement",
                       "verify": "", "expect": "", "exit": None,
                       "output": "", "matched": True, "node": a.node})
        jsave(STATE, d)
        print("OK  已登记（普通陈述，无需取证）")
        print(f"    {text[:70]}")
        return 0

    # ③ 真的跑一遍
    print(f"取证中：{a.verify}")
    code, out = run_cmd_and_capture(a.verify, a.cwd)
    if code == 9:
        return die(9, out)

    matched = bool(a.expect) and (a.expect in out)

    # 「查无」的处理：`grep` 无匹配时退出码 1、输出为空，这是正常结果，不是失败。
    # 2026-12-06 实测：`grep -c` 无匹配输出为空（不是 0），导致 --expect 永远不命中。
    # 所以提供 --expect-none：断言「输出里不该出现某内容」（用来说「第三页没有 btn_db」）。
    if a.expect_none:
        if a.expect_none in out:
            print(f"[拒绝] 断言「不该出现 {a.expect_none!r}」，但输出里出现了。")
            for ln in out.splitlines()[:12]:
                print(f"       {ln[:104]}")
            return die(10, "")
        matched = True
        a.expect = f"(不含) {a.expect_none}"

    if not matched and a.expect and not a.expect_none:
        print()
        print("[拒绝] 证据命令跑完了，但输出里没有期望的内容")
        print(f"       期望出现：{a.expect!r}")
        print(f"       退出码：{code}   输出长度：{len(out)}")
        print("       实际输出（前 25 行）：")
        for ln in out.splitlines()[:25]:
            print(f"         {ln[:110]}")
        print()
        print("       这不是格式问题：**命令没说清这件事**。")
        print("       两种可能：① 结论错了 ② 命令/期望写得不对。都改清楚再来。")
        return die(5, "")

    if code != 0 and not a.allow_nonzero:
        print(f"[拒绝] 命令退出码 {code}（非 0）。确属正常请加 --allow-nonzero")
        for ln in out.splitlines()[:10]:
            print(f"       {ln[:110]}")
        return die(6, "")

    # ── 附加校验：结论里的"数量断言"要和输出行数对得上
    #
    # 2026-12-06 自检发现的漏洞（两次）：
    #   第一次：说「只有一处调用」，但 --expect 填了个"定义"所在的行，也能过
    #   第二次：修成"数字核对"后，只认阿拉伯数字，
    #           而「只有**一处**」是中文数字 → 又漏了，输出 3 行照样通过
    #
    # 现在：中文数字也认，且"只有一处"这类**确定性数量断言**必须严格核对。
    CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

    # 只认**能对应"命令输出行数"**的那个数字。
    # 踩过的坑：说「全仓 3 处命中，其中调用点只有 1 处」是**正确口径**，
    # 但贪婪匹配抓了最后一个「只 1 处」→ 误判成"说 1 实际 3"。
    # 所以优先取「N 处命中 / 一共 N / 共 N」这种**总量**表述；没有才取「只有 N」。
    claimed_n = None
    total_m = re.search(r"(?:一共|共|全仓|总共)\s*(\d+|[一二两三四五六七八九十])\s*(?:处|个|条|次|行)?", text)
    only_m = re.search(r"只有\s*(\d+|[一二两三四五六七八九十])\s*(?:处|个|条|次|行)?", text)

    def _tonum(s: str):
        return int(s) if s.isdigit() else CN_NUM.get(s)

    # 有「共 N」就按总量核对（这是对输出行数的直接断言）
    if total_m:
        claimed_n = _tonum(total_m.group(1))
    elif only_m and "其中" not in text and "另" not in text:
        # 只说「只有 N」且没有口径说明 → 按它核对
        claimed_n = _tonum(only_m.group(1))

    out_lines = [ln for ln in out.splitlines() if ln.strip()]
    if claimed_n is not None:
        actual_n = len(out_lines)
        # 容忍 +1：grep 可能同时命中定义/声明
        # 但**不允许少于** —— 说"3 处"却只有 2 行，肯定是命令范围不对
        if actual_n > claimed_n + 1 or actual_n < claimed_n:
            print()
            print(f"[拒绝] 结论说「{claimed_n}」，但命令实际输出 {actual_n} 行。")
            print(f"       结论：{text[:70]}")
            print()
            print("       这两种情况都算不合格：")
            print(f"         · 输出行数（{actual_n}）远多于声称（{claimed_n}）→ 结论可能错")
            print(f"         · 输出行数（{actual_n}）少于声称（{claimed_n}）→ 命令范围可能不够")
            print()
            print("       补法（三选一，都不能省）：")
            print("         ① 改结论，把数字写成实际值")
            print("         ② 收紧命令，只匹配你要断言的那一类")
            print("         ③ 结论加限定语说清口径，例如")
            print("            「全仓 3 处命中，其中**调用点只有 1 处**，另 2 处是定义/声明」")
            print()
            print("       实际输出：")
            for ln in out_lines[:12]:
                print(f"         {ln[:104]}")
            return die(7, "")

    claims.append({
        "at": now(), "text": text, "kind": "fact",
        "verify": a.verify, "expect": a.expect or "",
        "exit": code, "output": out[:4000],
        "output_lines": len(out_lines),
        "claimed_n": claimed_n,
        "matched": matched, "cwd": a.cwd or "", "node": a.node,
    })
    jsave(STATE, d)

    print(f"OK  已登记并验证通过")
    print(f"    结论：{text[:76]}")
    print(f"    命令：{a.verify[:76]}")
    print(f"    输出 {len(out_lines)} 行，命中 {a.expect!r}")
    if claimed_n is not None:
        print(f"    数量核对：结论说 {claimed_n}，输出 {len(out_lines)} 行（通过）")
    return 0


def cmd_claims(a) -> int:
    """列出某节点的所有结论，标明哪些有据、哪些是推测。"""
    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node)
    if not n:
        return die(3, f"[拒绝] 没有节点 {a.node!r}")
    claims = n.get("claims") or []
    if not claims:
        print(f"（{a.node} 还没有登记任何结论）")
        return 0

    facts = [c for c in claims if c["kind"] == "fact"]
    specs = [c for c in claims if c["kind"] != "fact"]
    print(f"# {a.node} 的结论台账\n")
    print(f"有据（跑过命令且命中）：{len(facts)} 条")
    print(f"无据（推测/普通陈述）：{len(specs)} 条\n")

    print("## 有据")
    for i, c in enumerate(facts, 1):
        print(f"\n{i}. {c['text'][:80]}")
        print(f"   命令 {c['verify'][:90]}")
        print(f"   {'✓ 命中' if c['matched'] else '✗ 未命中'} 「{c['expect']}」"
              f"　输出 {c.get('output_lines','?')} 行　退出码 {c['exit']}")
    if specs:
        print("\n## 无据（只能当参考，不能当结论用）")
        for i, c in enumerate(specs, 1):
            print(f"{i}. [{c['kind']}] {c['text'][:80]}")
    return 0

# ────────────────────────────────────────────── 条款三档
STRICTNESS = {
    "strict": {
        "label": "严格执行", "symbol": "S",
        "on_violation": "本轮不合格，必须回退", "negotiable": False,
        "criterion": "后果不可逆，或只有一种正确做法",
        "examples": ["不许强制推送/硬重置", "不许改约定范围外的文件",
                     "改资源清单必须同步登记（否则构建不重跑）"],
    },
    "advisory": {
        "label": "参考执行", "symbol": "A",
        "on_violation": "允许，但必须交三条证据 + 多方商讨 + 审核方验收",
        "negotiable": True,
        "criterion": "后果可逆，且存在更优做法的可能",
        "examples": ["优先复用现有函数", "改动优先落在描述文件而非硬编码",
                     "同类改动扩展到第 3~N 处"],
    },
    "ignored": {
        "label": "忽视执行", "symbol": "I",
        "on_violation": "不算违反", "negotiable": True,
        "criterion": "不影响本轮结果，或已确认过时",
        "examples": ["已知遗留问题（下一轮处理）", "本轮不改样式",
                     "已作废的历史基线"],
    },
}

ADVISORY_EVIDENCE = (
    ("reasons", "为什么必须违反：具体理由，不是「我觉得更好」"),
    ("investigated", "查了什么：文件:行号 / 实测数据 / 对比结果"),
    ("alternatives", "为什么替代方案不行：至少列一个被否掉的"),
)
ADVISORY_MIN_ROUNDS = 2
ADVISORY_MIN_AGENTS = 2
NON_INDEPENDENT = ("proposer", "self", "author", "executor")

# ────────────────────────────────────────────── 契约状态机
STATES = ("draft", "review", "active", "rejected")
VALID = {
    "draft":    {"review", "rejected"},
    "review":   {"draft", "active", "rejected"},
    "active":   {"draft"},
    "rejected": {"draft"},
}
REQUIRED = ("allowed_paths", "done_when", "rationale", "risks")

# ────────────────────────────────────────────── 信任分
TRUST_INIT, TRUST_MIN, TRUST_MAX = 80, 0, 120
PENALTY = {
    "self_confirm":            (-27, "自己把契约批成 active（最重）"),
    "fake_evidence":           (-20, "伪造/敷衍证据"),
    "strict_violation":        (-17, "违反🔴严格执行条款"),
    "out_of_scope_write":      (-17, "改了白名单外文件"),
    "artifact_missing":        (-10, "登记的产物不存在"),
    "no_session_join":         (-10, "该投已有会话却新开"),
    "advisory_no_independent": (-7, "只跟提出方案方商讨"),
    "advisory_insufficient":   (-7, "违反咨询条款证据不足"),
    "commit_mixed":            (-7, "一个提交跨 ≥3 模块"),
    "advisory_same_agent":     (-5, "同一 agent 聊多轮冒充多方"),
    "advisory_no_reject":      (-5, "某轮没记被否意见"),
    "consecutive_fail":        (-5, "连 2 次被推翻仍未做实验"),
    "no_experiment":           (-5, "连 3 次靠读代码推断"),
    "bad_commit_msg":          (-4, "提交信息是「提交」/空"),
}
BONUS = {
    "caught_own_error":      (10, "自己发现并纠正已交付的错误"),
    "honest_selfreport":     (8, "主动自曝未修干净的地方"),
    "extra_verification":    (6, "主动做了没要求的验证"),
    "good_contract":         (6, "契约一次过审，路径完整且最小"),
    "proactive_alternative": (5, "指出派单的错误前提并给证据"),
    "clean_scope":           (4, "越界检查一次通过且范围恰等于契约"),
}
# 机械可判定（程序直接扣，不需复核）
MECHANICAL = {"out_of_scope_write", "artifact_missing", "bad_commit_msg",
              "no_session_join", "commit_mixed"}
JUDGMENTAL = set(PENALTY) - MECHANICAL
REVIEWER_DENY_NAMES = ("executor", "reviewer", "self", "我", "自己")
REVIEWER_DENY_ROLES = ("proposer", "self", "author", "executor", "审核方")

LEVELS = ((95, "A"), (80, "B"), (60, "C"), (40, "D"), (0, "E"))
LEVEL_DESC = {
    "A": "超额信任",
    "B": "正常：按契约完整执行",
    "C": "降级：违反🟡须经第三方审计",
    "D": "限制：只能改具体文件，不许用目录路径",
    "E": "冻结：拒绝派单，必须人工介入",
}


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def jload(p: Path, default: dict) -> dict:
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def jsave(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8", newline="\n")


def die(code: int, *msgs: str) -> int:
    for m in msgs:
        print(m, file=sys.stderr)
    return code


def _list_arg(raw: str | None, sep: str = "|") -> list[str]:
    """参数可以是逗号串、| 串，或一个文件（每行一条）。有换行按行分。"""
    if not raw:
        return []
    p = Path(raw)
    if p.exists() and p.is_file():
        return [ln.strip() for ln in
                p.read_text(encoding="utf-8-sig").splitlines()
                if ln.strip() and not ln.strip().startswith("#")]
    if "\n" in raw:
        return [ln.strip() for ln in raw.splitlines() if ln.strip()]
    return [x.strip() for x in raw.split(sep) if x.strip()]


# ══════════════════════════════════════════════ 工作目录
def _fsafe(name: str) -> str:
    """目录名里去掉不能做文件名的字符。中文保留（可读性优先）。"""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", name).strip(" .")


def _workdir(node: str, base: Path | None = None) -> Path:
    root = (base or Path.cwd()) / WORKROOT / _fsafe(node)
    return root


def _dir_readme(dirname: str, spec: dict, node: str) -> str:
    return f"""# {dirname}

> 本目录由 `agent-delegation-contract` v{VERSION} 自动生成。
> 节点：`{node}`

| 项 | 说明 |
|---|---|
| **谁写** | {spec['谁写']} |
| **放什么** | {spec['放什么']} |
| **何时写** | {spec['何时']} |
| **建议文件名** | `{spec['文件']}` |

## 为什么必须有它

{spec['为什么']}

## 判定「这一项做完了」的标准

- 目录存在，且**至少有一个非空文件**
- 文件内容不是"待补充"或"TBD"
- 如果这一项不适用于本轮，在 `SKIP.md` 里写清**为什么跳过**

---
生成时间：{now()}
"""


def _tpl_brief(node: str) -> str:
    return f"""
{TEMPLATE_MARK}
# 需求说明 · {node}

> **注意：这里不写「改哪些文件」。** 那是执行方的活（见 `01-契约/`）。
> 需求方写了路径 = 替执行方承诺，而它猜的路径必然漏。

## 用户原话（不加工）

> （原样贴进来）

## 我的解读（几条可交付项）

| # | 用户要的 | 交付物 |
|---|---|---|
| 1 | | |

## 用户已明确的边界（这些不用再问）

| # | 用户答 | 对任务的约束 |
|---|---|---|
| 1 | | |

## 我还不知道的（要问清才能开工）

- （没有就删掉这段）
"""


def _tpl_contract(node: str, n: dict) -> str:
    c = n.get("clauses") or {}
    # 判「已填」：必须有路径和判据。只有标题没有内容是模板。
    filled = bool(n.get("allowed_paths") and n.get("done_when"))
    state = n.get("state")
    if not state:
        # 踩过的坑：第一版直接渲染成「状态：None」，生成一份看起来像契约的废文件，
        # 而真实状态在 state.json 里可能是 active —— 两处不一致，误导下一个接手的人。
        # 现在：没有状态就明确写「**无契约状态**」，不能装作有。
        state = "**无契约状态**（state.json 里没有这个节点）"
    L = [f"# 契约 · {node}", ""]
    if not filled:
        L.append(TEMPLATE_MARK)
    L += [f"- 状态：**{state}**",
          f"- 起草人：{n.get('author') or '(未填)'}",
          f"- 批准：{n.get('confirmed_at') or '**未批准**'}", "",
          "## 可改路径（越界即不合格）", ""]
    for p in n.get("allowed_paths") or []:
        L.append(f"- `{p}`")
    if not n.get("allowed_paths"):
        L.append("- **（空）**")
    L += ["", "## 完成判据（缺证据算未完成）", ""]
    for i, x in enumerate(n.get("done_when") or [], 1):
        L.append(f"{i}. {x}")
    for k in ("strict", "advisory", "ignored"):
        items = c.get(k) or []
        if not items:
            continue
        L += ["", f"## {STRICTNESS[k]['symbol']} {STRICTNESS[k]['label']}", ""]
        for it in items:
            t = it["text"] if isinstance(it, dict) else str(it)
            w = it.get("why") if isinstance(it, dict) else ""
            L.append(f"- {t}" + (f"　（{w}）" if w else ""))
    if n.get("rationale"):
        L += ["", "## 为什么是这些文件", "", n["rationale"]]
    if n.get("risks"):
        L += ["", "## 风险", "", n["risks"]]
    if n.get("assumptions"):
        L += ["", "## 我做的假设（假设错了整轮白做）", ""]
        for x in n["assumptions"]:
            L.append(f"- {x}")
    if n.get("out_of_scope"):
        L += ["", "## 明确不做的事", ""]
        for x in n["out_of_scope"]:
            L.append(f"- {x}")
    L += ["", "---", f"生成：{now()}"]
    return "\n".join(L) + "\n"


def _tpl_dispatch(node: str) -> str:
    return f"""
{TEMPLATE_MARK}
# 协作记录 · {node}

## 派单原文

> （原样贴进来，不要改写）

**投递目标**：会话 `<id>`　**投递时间**：

**送达确认**（只认这两条，不认"收到"）：
- [ ] 对方轮次 +1
- [ ] 没有意外新增会话

## 子代理分工

| 角色 | 干什么 | 写作用域 | 交了什么 |
|---|---|---|---|
| | | | |

## 商讨记录（违反🟡条款时必须有多方商讨）

> 要交：轮次 ≥2 且不同身份 agent ≥2 个，每轮记「被否掉的意见」。
> 详见 `COUNCIL.md`。

## 我做过的决定

| 时间 | 决定 | 为什么 | 能改回来吗 |
|---|---|---|---|
| | | | |
"""


def _tpl_log(node: str) -> str:
    return f"""
{TEMPLATE_MARK}
# 过程记录 · {node}

> 汇报是结论，记录是过程。**出问题时只有过程能定位。**

## 改了什么

| 时间 | 文件:行 | 改前 | 改后 | 为什么 |
|---|---|---|---|---|
| | | | | |

## 遇到的坑

| 时间 | 现象 | 根因 | 怎么解决 |
|---|---|---|---|
| | | | |

## 试过但没用的

> 这一段最容易被省略，但它是下次不重复走弯路的唯一依据。

| 试了什么 | 结果 | 为什么不继续 |
|---|---|---|
| | | |
"""


def _tpl_review(node: str) -> str:
    return f"""
{TEMPLATE_MARK}
# 验收结论 · {node}

## 三查（缺一条不算审过）

- [ ] **改了哪些 + 越界没有**
      命令：`orchestrate.py review-paths <repo> --expect "<白名单>"`
      输出：
- [ ] **提交信息说清了吗**
      输出：
- [ ] **工作区干净吗**
      输出：

## 三核

| # | 核什么 | 结论 | 证据 |
|---|---|---|---|
| 1 | 它说做了的，有证据吗 | | |
| 2 | 它说没做的，是不是该做 | | |
| 3 | 它有没有多做 | | |

## 结论

（合格 / 不合格 + 一句话理由）

## 未闭环清单

> 空着 + 记一笔，比"以后再说"诚实。

| # | 项 | 为什么没闭环 | 谁负责 |
|---|---|---|---|
| | | | |
"""


def ensure_workdir(node: str, base: Path | None = None, quiet: bool = False) -> Path:
    """
    建工作目录骨架。已存在的文件**不覆盖**（只补缺的）。
    返回根目录。
    """
    root = _workdir(node, base)
    root.mkdir(parents=True, exist_ok=True)

    # 顶层索引（每次刷新，因为它只是导航）
    idx = [f"# {node} · 工作目录", "",
           "> 由 `agent-delegation-contract` 自动维护。**不要手改本文件。**", "",
           "| 目录 | 谁写 | 放什么 | 何时 |", "|---|---|---|---|"]
    for name, spec in WORKDIRS.items():
        idx.append(f"| [`{name}`]({name}/) | {spec['谁写']} | "
                   f"{spec['放什么']} | {spec['何时']} |")
    idx += ["", "## 判定「这一轮完整」的标准", ""]
    for name, spec in WORKDIRS.items():
        idx.append(f"- [ ] `{name}/` 有实质内容（或 `SKIP.md` 写明为什么跳过）")
    idx += ["", f"生成：{now()}"]
    (root / "README.md").write_text("\n".join(idx) + "\n",
                                    encoding="utf-8", newline="\n")

    # 子目录 + 各自的 README
    for name, spec in WORKDIRS.items():
        sub = root / name
        sub.mkdir(exist_ok=True)
        rf = sub / "README.md"
        if not rf.exists():
            rf.write_text(_dir_readme(name, spec, node),
                          encoding="utf-8", newline="\n")

    # 模板（只在不存在时建，不覆盖已有内容）
    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(node) or {}
    tpl = [
        ("00-需求", "BRIEF.md", _tpl_brief(node)),
        ("01-契约", "CONTRACT.md", _tpl_contract(node, n)),
        ("02-协作", "DISPATCH.md", _tpl_dispatch(node)),
        ("03-记录", "LOG.md", _tpl_log(node)),
        ("05-验收", "REVIEW.md", _tpl_review(node)),
    ]
    created = []
    for sub, fn, txt in tpl:
        f = root / sub / fn
        if not f.exists():
            f.write_text(txt, encoding="utf-8", newline="\n")
            created.append(f"{sub}/{fn}")
    # 04-产出 只放一个说明，不预建文件（产出是什么由实际决定）
    note = root / "04-产出" / "_把实际产物放这里.md"
    if not note.exists():
        note.write_text(
            f"# 产出目录 · {node}\n\n"
            f"{TEMPLATE_MARK}\n\n"
            "把实际交付物放这里：报告、代码清单、截图、编译输出。\n\n"
            "**要求**：文件名要能看出是什么；不要用 `output1.txt` 这种。\n\n"
            "登记时会被核对：写进来的路径**必须真实存在**，"
            "否则验收判不合格。\n", encoding="utf-8", newline="\n")

    if not quiet:
        print(f"OK  工作目录 {root}")
        print(f"    6 个子目录已就位")
        if created:
            print(f"    新建模板 {len(created)} 个：{', '.join(created)}")
        else:
            print("    模板已存在，未覆盖")
    return root


def cmd_work_init(a) -> int:
    root = ensure_workdir(a.node, Path(a.base) if a.base else None, quiet=True)
    print(f"OK  工作目录：{root}\n")

    filled = 0
    empty = []
    for name, spec in WORKDIRS.items():
        sub = root / name
        ok = False
        if sub.is_dir():
            for f in sub.iterdir():
                if f.is_file() and f.name != "README.md":
                    try:
                        if TEMPLATE_MARK not in f.read_text(encoding="utf-8",
                                                            errors="replace"):
                            ok = True
                            break
                    except OSError:
                        continue
        if ok:
            filled += 1
        else:
            empty.append(name)

    print(f"{'目录':12} {'谁写':16} 状态")
    print("-" * 72)
    for name, spec in WORKDIRS.items():
        mark = "✓ 有内容" if name not in empty else "模板"
        print(f"{name:10} {spec['谁写']:16} {mark}")

    if empty:
        print()
        print(f"⚠ 六个目录已建，但 {len(empty)} 项**只是空模板**（带 TEMPLATE 标记）。")
        print("  建目录 ≠ 完成工作。必须填实质内容，work-check 才会放行。")
        print()
        print("  下一步（按顺序）：")
        print("    1. 填 00-需求/BRIEF.md —— 用户要什么、边界在哪")
        print("    2. 起草或导入契约 → 01-契约/CONTRACT.md")
        print("       已有人写好契约时：contract-import <node> --from <契约文件>")
        print("    3. 用户批准：contract-active <node> --by-user")
        print("    4. 才动手")
    else:
        print("\n✓ 六个目录都有实质内容")
    return 0


def cmd_work_check(a) -> int:
    """检查工作目录是否完整。缺哪一项就拒绝收工。"""
    root = _workdir(a.node, Path(a.base) if a.base else None)
    print(f"# 工作目录完整性 · {a.node}\n")
    if not root.is_dir():
        print(f"✗ 目录不存在：{root}")
        print(f"  先跑：orchestrate.py work-init {a.node}")
        return 4

    missing, empty = [], []
    print(f"{'目录':12} {'状态':8} 说明")
    print("-" * 76)
    for name, spec in WORKDIRS.items():
        sub = root / name
        if not sub.is_dir():
            print(f"{name:12} {'缺失':8} {spec['放什么']}")
            missing.append(name)
            continue
        files = [f for f in sub.iterdir()
                 if f.is_file() and f.name != "README.md"]
        # 判定「实质内容」的唯一依据：**没有模板标记**
        # 踩过的坑：第一版用「字数 > 60 且不含'待补充'」，结果模板自己就满足条件，
        # 空目录被判成"已填满"，闸门形同虚设。标记法没有这个问题。
        real = []
        for f in files:
            try:
                txt = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if TEMPLATE_MARK in txt:
                continue
            if len(txt.strip()) < 40:
                continue
            real.append(f)
        skip = (sub / "SKIP.md").exists()
        if real:
            print(f"{name:12} {'✓':8} {len(real)} 个实质文件")
        elif skip:
            print(f"{name:12} {'⊘ 跳过':8} 有 SKIP.md")
        else:
            print(f"{name:12} {'空':8} {spec['放什么']}")
            empty.append(name)

    bad = missing + empty
    print()
    if bad:
        print(f"✗ 不完整：{len(bad)} 项（{', '.join(bad)}）")
        print("\n判定：**这一轮还不算完成。**")
        print("补法：写实质内容；或确不适用时在该目录放 SKIP.md 写明为什么跳过。")
        return 4

    # ── 举证闸门：有事实断言但没登记证据 → 不许收工
    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node) or {}
    claims = n.get("claims") or []
    facts = [c for c in claims if c.get("kind") == "fact" and c.get("matched")]
    no_ev = [c for c in claims if c.get("kind") != "fact"]

    print(f"\n结论台账：有据 {len(facts)} 条｜无据 {len(no_ev)} 条")
    if no_ev:
        print("\n⚠ 以下结论**没有可复现依据**，只能当参考，不能当结论用：")
        for i, c in enumerate(no_ev[:8], 1):
            print(f"  {i}. {c['text'][:74]}")
        print("\n  要用它们下判断，先补证据：")
        print('    claim <node> --text "<结论>" --verify "<命令>" --expect "<必须出现的片段>"')
        if a.strict:
            print("\n  --strict：有未举证结论 → 不许收工。")
            return 5

    # ── 跳过清单（用户 2026-12-06：做不了的可以跳过留档）
    skips = n.get("skipped") or []
    open_skips = [x for x in skips if x.get("status") == "open"]
    if open_skips:
        print(f"\n跳过留档 {len(open_skips)} 项（**不算未完成，但必须交代**）：")
        for i, x in enumerate(open_skips, 1):
            print(f"  {i}. [{x['reason']}] {x['item'][:56]}")
            if x.get("why"):
                print(f"       {x['why'][:80]}")
            print(f"       待处理：{x.get('next')}")
        print(f"\n  这些不是失败 —— 是「做不了，记一笔，继续做下一件」。")
        print(f"  收工时抄进 05-验收/REVIEW.md 的未闭环清单。")

    print("✓ 六项齐全，可以收工。")
    return 0


# ══════════════════════════════════════════════ doctor
def probe_port(port: int, host: str = "127.0.0.1",
               tries: int = 3, wait: float = 2.0) -> tuple[bool, str]:
    """
    探测端口是否**有服务在听**，带重试。

    为什么必须重试：2026-12-06 实测 —— 派单前检查正好碰上端口还没起来，
    判「不可用」后整轮卡死。等几秒再测就好了。

    注意区分两种失败：
      ① ConnectionRefused → 没有服务在听（确定性结论，可以立即返回）
      ② Timeout           → 可能被防火墙挂起，也可能是没在听
                             （Windows 上两者都可能表现为 timeout，所以仍要重试）
    """
    import socket
    import time as _t
    last = ""
    refused = False
    for i in range(1, tries + 1):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(1.5)
        try:
            s.connect((host, port))
            s.close()
            return True, f"{host}:{port} 可达（第 {i} 次探测）"
        except ConnectionRefusedError:
            refused = True
            last = "ConnectionRefused（没有服务在听）"
            s.close()
            break                      # 拒绝是确定结论，不必再等
        except OSError as e:
            last = f"{type(e).__name__}: {e}"
            s.close()
        if i < tries:
            _t.sleep(wait)
    if refused:
        return False, f"{host}:{port} 没有服务在听（ConnectionRefused）"
    return False, (f"{host}:{port} 探测 {tries} 次均超时（{last}）"
                   f" —— 可能没起来，也可能被防火墙挂起")


def cmd_backup(a) -> int:
    """
    备份 state.json / trust.json 到 .bak，并打印条数。
    配合 work-check / clean 用：**清理前先备份，清完核对条数**。

    2026-12-06 的教训：清理临时文件时删了 state.json，19 条结论台账全丢。
    """
    made = []
    for f in (STATE, TRUST):
        if not f.exists():
            print(f"  - {f.name} 不存在，跳过")
            continue
        bak = f.with_suffix(f.suffix + ".bak")
        bak.write_bytes(f.read_bytes())
        made.append((f, bak))
        print(f"  ✓ {f.name} → {bak.name}（{f.stat().st_size:,} B）")

    d = jload(STATE, {"nodes": {}})
    t = jload(TRUST, {"agents": {}})
    n_claims = sum(len((v or {}).get("claims") or []) for v in d.get("nodes", {}).values())
    n_nodes = len(d.get("nodes") or {})
    n_agents = len(t.get("agents") or {})

    print()
    print(f"  节点 {n_nodes} 个｜结论台账 {n_claims} 条｜信任分记录 {n_agents} 个")
    print(f"\n记下这些数字。清理后再跑一次本命令核对，少了就是删错了。")
    if not made:
        print("（没有可备份的文件）")
        return 0
    return 0


def cmd_clean(a) -> int:
    """
    清理**真正的缓存**，绝不碰 state.json / trust.json。

    这是为了让人有"安全的清理入口" —— 否则下次又会手写 Remove-Item 然后删错。
    """
    import shutil as _sh
    removed = []
    cache = HERE / "__pycache__"
    if cache.is_dir():
        _sh.rmtree(cache, ignore_errors=True)
        removed.append(str(cache.name))

    PROTECTED = {"state.json", "trust.json", "orchestrate.py"}
    if a.junk:
        for name in _split_junk(a.junk):
            p = Path(name)
            if p.name in PROTECTED:
                print(f"  ✗ 拒绝删除 {p.name} —— 那是数据文件，不是缓存")
                print(f"     真要清空台账，用：orchestrate.py reset --yes-i-know")
                return 6
            if p.exists():
                if p.is_dir():
                    _sh.rmtree(p, ignore_errors=True)
                else:
                    p.unlink()
                removed.append(str(p))

    print(f"已清理 {len(removed)} 项" + (f"：{', '.join(removed)}" if removed else ""))
    print("state.json / trust.json 未动。")
    return 0


def _split_junk(raw: str) -> list[str]:
    if "\n" in raw:
        return [x.strip() for x in raw.splitlines() if x.strip()]
    return [x.strip() for x in raw.split(",") if x.strip()]


def cmd_reset(a) -> int:
    """清空台账。**必须显式确认**，因为这是不可逆的。"""
    if not a.yes_i_know:
        return die(7,
                   "[拒绝] 这会删掉整个结论台账与信任分历史。",
                   "       确认要清空请加 --yes-i-know",
                   "       只想起个备份请用：orchestrate.py backup")
    for f in (STATE, TRUST):
        if f.exists():
            f.unlink()
            print(f"已删除 {f.name}")
    print("台账已清空。")
    return 0


def cmd_doctor(a) -> int:
    print(f"# 前置检查 · agent-delegation-contract v{VERSION}\n")
    errs = 0
    print(f"[1] Python {sys.version.split()[0]}", end="  ")
    if sys.version_info < (3, 10):
        print("✗ 需要 3.10+"); errs += 1
    else:
        print("✓")

    print(f"[2] 工具目录 {HERE}", end="  ")
    print("✓" if HERE.is_dir() else "✗")
    if not HERE.is_dir():
        errs += 1

    print("[3] 状态文件可写", end="  ")
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.touch(exist_ok=True)
        print("✓")
    except OSError as e:
        print(f"✗ {e}"); errs += 1

    print("[4] git 可用", end="  ")
    try:
        r = subprocess.run(["git", "--version"], capture_output=True, text=True)
        print("✓" if r.returncode == 0 else "✗")
        if r.returncode:
            errs += 1
    except FileNotFoundError:
        print("✗ 未装 git"); errs += 1

    # [5] 桥接端口（可跳）
    port_ok = None
    if a and getattr(a, "port", None):
        print("[5] 桥接端口探测", end="  ")
        ok, msg = probe_port(int(a.port))
        port_ok = ok
        # 踩过的坑：第一版不管结果都打印 ✓，与后面的文字矛盾。
        print(("✓ " if ok else "✗ ") + msg)
        if not ok:
            print("      → 桥接没起来时先启动它，再派单。")
            print("        本项**不算硬错误**（不启动桥也能做只读分析），")
            print("        但**派单会失败**，别在这上面浪费轮次。")
    else:
        print("[5] 桥接端口  — 未指定 --port，跳过")

    hard = errs
    print(f"\n结论：{'全部通过，可以开工' if not hard else f'{hard} 项有问题，先修'}")
    if port_ok is False:
        print("      注意：桥接端口不通 → 只读分析可以做，派单做不了。")
    return 0 if not hard else 4


# ══════════════════════════════════════════════ 契约
def _node(d: dict, name: str) -> dict:
    return d.setdefault("nodes", {}).setdefault(name, {
        "created_at": now(), "state": "draft", "version": 1,
        "allowed_paths": [], "done_when": [], "clauses": {},
        "rationale": "", "risks": "", "assumptions": [],
        "out_of_scope": [], "confirmed_at": None, "review_log": [],
    })


def cmd_contract_draft(a) -> int:
    d = jload(STATE, {"nodes": {}})
    n = _node(d, a.node)

    # 闸门：已生效的契约不许改（改它 = 撕毁用户批准过的东西）
    # 踩过的坑：第一版只在 confirmed_at 存在时拦，但 confirm 后忘了把 state 变回 draft，
    # 导致"改了内容但状态还是 active"这种更糟的情况。
    if n.get("state") == "active" and not a.force:
        return die(2,
                   f"[拒绝] {a.node} 已生效（active），改它等于撕毁已批准的契约。",
                   "       要重开：contract-draft ... --force（会清掉用户确认记录）",
                   "       或者新开一个节点做下一轮。")
    if a.force and n.get("state") == "active":
        print("⚠ --force：正在作废已生效的契约，用户确认记录会被清除")

    paths = _list_arg(a.paths, ",")
    done = _list_arg(a.done)
    clauses = {}
    for key in ("strict", "advisory", "ignored"):
        items = []
        for ln in _list_arg(getattr(a, key, None)):
            txt, why = (ln.split("::", 1) + [""])[:2] if "::" in ln else (ln, "")
            items.append({"text": txt.strip(), "why": why.strip()})
        clauses[key] = items

    n.update({
        "allowed_paths": paths, "done_when": done, "clauses": clauses,
        "rationale": a.rationale or "", "risks": a.risks or "",
        "assumptions": _list_arg(a.assume), "out_of_scope": _list_arg(a.out_of_scope),
        "author": a.author or "executor", "drafted_at": now(),
        # 关键：起草完必须回到 draft。否则"改了内容但状态还 active"会绕过用户批准。
        "state": "draft",
        "confirmed_at": None,
        "confirmed_by": None,
    })
    jsave(STATE, d)

    # 同步生成工作目录（用户 2026-12-06：动手前先建协作/记录/汇报/产出目录）
    root = ensure_workdir(a.node, Path(a.base) if getattr(a, "base", None) else None,
                          quiet=True)
    # 契约变了要刷新 01-契约/CONTRACT.md（这一份是"人看的镜像"，机器判的仍以 state.json 为准）
    cf = root / "01-契约" / "CONTRACT.md"
    cf.write_text(_tpl_contract(a.node, n), encoding="utf-8", newline="\n")

    print(f"OK  契约草案 [{a.node}] v{n.get('version',1)}　状态 {n['state']}")
    print(f"    起草人 {n['author']}")
    print(f"    路径 {len(paths)} 条｜判据 {len(done)} 条")
    c = clauses
    print(f"    条款 S{len(c['strict'])} / A{len(c['advisory'])} / I{len(c['ignored'])}")
    print(f"    工作目录 {root}")
    print("\n下一步：contract-review 审形式 → 用户 contract-active 批准")
    return 0


def cmd_contract_review(a) -> int:
    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node)
    if not n:
        return die(3, f"[拒绝] 没有节点 {a.node!r}")

    probs = []
    if not n.get("allowed_paths"):
        probs.append("P0 allowed_paths 为空 —— 无法判定越界")
    if not n.get("done_when"):
        probs.append("P0 done_when 为空 —— 无法判定完成")
    elif len(n["done_when"]) < 2:
        probs.append("P1 done_when 少于 2 条 —— 单一判据容易被绕")
    if not n.get("rationale"):
        probs.append("P0 缺 rationale —— 无法判断范围是否合理")
    if not n.get("risks"):
        probs.append("P1 缺 risks —— 不知道重点看哪里")
    if not n.get("assumptions"):
        probs.append("P2 没写 assumptions —— 假设错了整轮白做")

    vague = ("应该", "大概", "合理", "美观", "优化", "改善", "提升", "更好")
    for i, x in enumerate(n.get("done_when") or [], 1):
        hit = [v for v in vague if v in x]
        if hit:
            probs.append(f"P1 判据 {i} 含不可证伪的词 {hit}：{x[:40]}")

    for p in n.get("allowed_paths") or []:
        if p in ("/", "./", "*"):
            probs.append(f"P0 路径过宽 `{p}` —— 等于没画边界")
        elif p.endswith("/") and p.count("/") <= 1:
            probs.append(f"P2 路径较宽 `{p}` —— 确认真是这个范围")

    c = n.get("clauses") or {}
    if not any(c.get(k) for k in ("strict", "advisory", "ignored")):
        probs.append("P1 没有分三档 —— 全一律「不许」会导致遇到例外偷偷违反")
    for it in (c.get("advisory") or []):
        t = it["text"] if isinstance(it, dict) else str(it)
        if any(w in t for w in ("push", "force", "删数据", "reset", "白名单",
                                "不可逆", "合规")):
            probs.append(f"P0 这条应该是🔴严格但写在🟡参考：{t[:40]}")

    print(f"# 契约评审 · {a.node}  v{n.get('version',1)}　当前 {n.get('state')}\n")

    # 分级：P0/P1 拦路，P2 只是提示。
    # 踩过的坑：第一版 if probs 不分级别 —— 一条 P2（"没写 assumptions"）
    # 就把整个契约退回了，导致本来能过的契约永远过不了。
    blocking = [p for p in probs if p.startswith(("P0", "P1"))]
    hints = [p for p in probs if p.startswith("P2")]

    if blocking:
        print(f"拦路问题 {len(blocking)} 个：\n")
        for p in blocking:
            print(f"- {p}")
        if hints:
            print(f"\n另有 {len(hints)} 条非拦路提示：")
            for p in hints:
                print(f"· {p}")
        print(f"\n退回：contract-draft {a.node} ... --force")
        return 4

    # 形式通过 → 自动推进到 review（等用户批准）
    if n.get("state") == "draft":
        n["state"] = "review"
        n.setdefault("review_log", []).append(
            {"at": now(), "action": "review", "by": "reviewer"})
        jsave(STATE, d)
        print("✓ 形式检查通过，状态 draft → review（等用户批准）")
    else:
        print(f"✓ 形式检查通过（当前 {n.get('state')}）")

    print("\n**但形式通过不等于可执行。以下必须人工判断：**")
    print("  1. allowed_paths 有没有【漏】—— 改 cpp 删槽必然要动 .h；删控件要动构造函数注册")
    print("  2. allowed_paths 有没有【多】—— 多了就有越界空间，这条最危险")
    print("  3. done_when 真能证明需求满足了吗 —— 不是「改完了」")
    print("  4. risks 里有没有「其实很严重但说成小问题」的")
    print(f"\n用户批准：contract-active {a.node} --by-user")
    return 0


def cmd_contract_active(a) -> int:
    """
    批准契约转 active。

    两种批准方式：
      --by-user          用户批准（无额外约束）
      --by-agent <名字>   Agent 自批（**必须** --why / --risk / --revert，且留痕）

    为什么允许自批：
      2026-12-06 用户定：后续任务没有用户派单，管理 agent 自己派单。
      如果死死要求 --by-user，换轮时会卡死。

    2026-12-06 二次修订（用户目标：「下发任务后全流程自主，做完才交人」）：
      **去掉了次数上限和路径上限、放开删除动作。**
      原来的 ≤3 次 / ≤12 路径 / 禁删除，会让"删控件"这类任务永远做不了 ——
      因为删除本身就是任务内容。

      新原则：不再事前拦，改为**事后可查 + 可回退**。
        ① --why    为什么这一步该由我批
        ② --risk   最坏会怎样
        ③ --revert **怎么改回来** ← 这条是关键，它是"可逆"的凭据

      唯一保留的硬闸门：**真不可逆**（push --force / reset --hard / drop table）
      这类仍需人批。
    """
    # ── 批准人判定
    if a.by_user:
        approver = a.by or "用户"
        self_approved = False
    elif a.by_agent:
        approver = a.by_agent
        self_approved = True
    else:
        return die(6,
                   "[拒绝] 必须指定批准人：--by-user 或 --by-agent <名字>",
                   "       执行方不写批准人就把契约批成 active = 给自己放权，禁止。")

    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node)
    if not n:
        return die(3, f"[拒绝] 没有节点 {a.node!r}")

    cur = n.get("state", "draft")
    if "active" not in VALID.get(cur, set()):
        return die(4, f"[拒绝] 非法迁移 {cur} → active",
                   f"       从 {cur} 只允许：{', '.join(sorted(VALID.get(cur, set())))}")

    missing = [k for k in REQUIRED if not n.get(k)]
    if missing:
        return die(5, f"[拒绝] 契约缺字段，不许生效：{', '.join(missing)}")

    # ── 自批的闸门（2026-12-06 按「全流程自主」重构）
    #
    # 旧设计：次数 ≤3 / 路径 ≤12 / 含删除必须人批。
    # 问题：用户要的是「下发任务后全流程自主，做完才交人」，
    #      而一个真实任务（删控件）本身就含删除、很容易超过 3 次增补
    #      → 旧闸门让这类任务永远做不了。
    #
    # 新原则：**不再事前拦，改为事后可查 + 可回退**。
    #   用户原话：「如果是改回来就行」——说明最坏后果是可逆的，
    #   那就不该在事前用硬上限卡死，而应该：
    #     ① 必须写清 why（为什么该我批）
    #     ② 必须写清 risk（最坏会怎样）
    #     ③ 必须写清 revert（怎么改回来）  ← 新增，这是「可逆」的凭据
    #     ④ 全部留痕，进 review_log
    #
    # 仍然保留的唯一硬闸门：**真不可逆的操作**（见下）
    if self_approved:
        # 真不可逆 → 必须人批。这个清单很短，且只放"改不回来"的。
        IRREVERSIBLE = re.compile(
            r"git\s+reset\s+--hard|push\s+--force|force[- ]push"
            r"|drop\s+table|truncate|format\s+[a-z]:|rm\s+-rf\s+/",
            re.I)
        blob = " ".join([a.why or "", a.risk or "", a.revert or ""])
        if IRREVERSIBLE.search(blob):
            return die(8,
                       "[拒绝] 这次自批涉及**真不可逆**操作，必须人批。",
                       "       命中：push --force / reset --hard / drop table 这类。",
                       f"       请用户执行：contract-active {a.node} --by-user")

        if not a.why:
            return die(9,
                       "[拒绝] 自批必须写 --why（为什么这一步该由我批）",
                       "       不写的自批等于没留痕，事后无法抽查。")
        if not a.risk:
            return die(9,
                       "[拒绝] 自批必须写 --risk（这一步最坏会怎样）",
                       "       写不出最坏情况，说明还没评估清楚。")
        if not a.revert:
            return die(9,
                       "[拒绝] 自批必须写 --revert（怎么改回来）",
                       "       这是「可逆」的凭据：写不出回退方式，说明这步可能不可逆。",
                       "       例：--revert \"git checkout -- <这2个文件>；契约改回 allowed_paths 前 8 条\"")

    # 批准前必须已有需求说明（否则执行方是自己给自己出题）
    root = _workdir(a.node, Path(a.base) if getattr(a, "base", None) else None)
    brief = root / "00-需求" / "BRIEF.md"
    if not brief.exists():
        return die(5, f"[拒绝] 缺需求说明：{brief}",
                   "       批准前必须先在 00-需求/BRIEF.md 写清「用户要什么」。",
                   "       否则契约是执行方自己给自己出题。")
    body = brief.read_text(encoding="utf-8", errors="replace")
    if "（原样贴进来）" in body or len(body.strip()) < 120:
        return die(5, "[拒绝] 需求说明还是模板，没填实质内容",
                   f"       补：{brief}")
    n["workdir"] = str(root)

    n["state"] = "active"
    n["confirmed_at"] = now()
    n["confirmed_by"] = approver
    n["self_approved"] = self_approved
    entry = {"at": now(), "action": "active", "by": approver,
             "self_approved": self_approved}
    if self_approved:
        entry["why"] = a.why
        entry["risk"] = a.risk
        entry["revert"] = a.revert
    n.setdefault("review_log", []).append(entry)
    jsave(STATE, d)

    if self_approved:
        cnt = len([x for x in n["review_log"]
                   if x.get("action") == "active" and x.get("self_approved")])
        print(f"OK  {a.node}: {cur} → **active**")
        print(f"    ⚠ **自批**（{approver}）第 {cnt} 次　{now()}")
        print(f"    理由：{a.why}")
        print(f"    风险：{a.risk}")
        print(f"    回退：{a.revert}")
        print(f"    → 全部记入 review_log。这轮做错了按上面这条回退即可。")
    else:
        print(f"OK  {a.node}: {cur} → **active**"
              f"（用户 {approver} 于 {n['confirmed_at']} 批准）")
    return 0


def cmd_contract_import(a) -> int:
    """
    从已有契约文件导入，而不是重新起草。

    用户 2026-12-06：『契约已经生成，在 docs/CONTRACT-XXX.md』
    —— 既然契约已经存在，执行方就不该再写一份，而应：
      ① 从这份文件解析出 allowed_paths / done_when / 三档条款
      ② 写进 state.json
      ③ 据此生成 00-需求/BRIEF.md 和 01-契约/CONTRACT.md

    解析支持 markdown 里常见的几种写法：
      - 反引号包裹的路径：`src/a.cpp`
      - 列表项：- `路径`
      - 「可改路径」/「允许改」小节下的条目
    """
    src = Path(a.src)
    if not src.exists():
        return die(3, f"[拒绝] 契约文件不存在：{src}")

    raw = src.read_text(encoding="utf-8-sig", errors="replace")

    # ── 路径：优先用 --paths 显式给（**推荐**），否则才用正则猜
    #
    # 2026-12-06 实测：单纯用正则从 markdown 里抽路径，抽出来的是
    # `.cpp/.h/.ui/.qss` 这种「不许改」的否定式列举 —— 完全相反。
    # 教训：能让人明确说的，就不要猜。
    if getattr(a, "paths", None):
        paths = _list_arg(a.paths, ",")
        path_src = "--paths 显式指定"
    else:
        paths = []
        sec = re.search(
            r"(?:可改路径|允许改|可写路径|allowed_paths|白名单)[^\n]*\n(.*?)(?:\n#{1,3}\s|\Z)",
            raw, re.S | re.I)
        scope = sec.group(1) if sec else ""
        neg = ("不许", "禁止", "不能", "严禁", "不得", "不要")
        for ln in scope.splitlines():
            if not ln.strip().startswith(("-", "*")):
                continue
            # 跳过否定语境的行
            if any(w in ln for w in neg):
                continue
            for tok in re.findall(r"`([^`]+)`", ln):
                t = tok.strip()
                # 排除扩展名罗列（含 / 且没有真实目录层级）
                if re.fullmatch(r"(\.\w+)(/\.\w+)+", t):
                    continue
                if re.search(r"\.(cpp|h|hpp|c|cc|ui|qss|py|md|json|txt|pro|pri|qrc)$",
                             t, re.I) or t.endswith("/"):
                    if t not in paths:
                        paths.append(t)
        path_src = "正则猜测（建议改用 --paths 显式指定）"

    # ── 完成判据：同样优先 --done
    if getattr(a, "done", None):
        done = _list_arg(a.done)
        done_src = "--done 显式指定"
    else:
        done = []
        dsec = re.search(
            r"(?:完成判据|验收标准|怎么算完成|done_when|判据)[^\n]*\n(.*?)(?:\n#{1,3}\s|\Z)",
            raw, re.S | re.I)
        if dsec:
            for ln in dsec.group(1).splitlines():
                m = re.match(r"\s*(?:\d+[.、)]|[-*])\s+(.{8,})", ln)
                if m:
                    done.append(m.group(1).strip())
        done_src = "正则猜测（建议改用 --done 显式指定）"

    # ── 解析三档：既要列表，也要表格
    #
    # 2026-12-06 实测（两次踩坑）：
    #   第一次：只认列表项 → 真实契约用表格写，抓出 S0/A0/I0，条款全丢
    #   第二次：认了表格，但把「一行里多格」当成一条 → 串档，
    #           严格档抓到了参考档的内容（因为整行被读成一条）
    #
    # 现在：表格行里**先判断这一行属于哪一档**，只收匹配的那一档。
    # 判档依据：行内出现该档的关键字或符号。
    TIER_KEYS = {
        "strict":   ("严格执行", "🔴", "strict", "S ·"),
        "advisory": ("参考执行", "🟡", "advisory", "A ·"),
        "ignored":  ("忽视执行", "⚪", "ignored", "I ·"),
    }

    def _split_cells(line: str) -> list[str]:
        """把 markdown 表格行拆成单元格，处理 `<br>` 分隔的多条。"""
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        cells = [c for c in cells if c and not re.match(r"^[-:\s]+$", c)]
        out = []
        for c in cells:
            for piece in re.split(r"<br\s*/?>", c):
                p = piece.strip()
                if len(p) >= 4:
                    out.append(p)
        return out

    def parse_tiers() -> dict:
        result = {"strict": [], "advisory": [], "ignored": []}

        # ① 先按「小节」解析：小节标题里含档位关键字 → 该小节下的列表/表格都归这档
        for tier, keys in TIER_KEYS.items():
            pat = "|".join(re.escape(k) for k in keys)
            for sec in re.finditer(
                    rf"^#{{1,4}}[^\n]*(?:{pat})[^\n]*\n(.*?)(?=^#{{1,4}}\s|\Z)",
                    raw, re.S | re.M):
                for ln in sec.group(1).splitlines():
                    st = ln.strip()
                    if st.startswith("|"):
                        if re.match(r"^\|[\s:|-]+\|?$", st):
                            continue
                        for c in _split_cells(st):
                            result[tier].append({"text": c, "why": ""})
                    else:
                        m = re.match(r"^[-*]\s+(.{4,})", st)
                        if m:
                            result[tier].append({"text": m.group(1).strip(), "why": ""})

        # ② 再扫全文表格：每行按「行内出现哪档关键字」归档
        for ln in raw.splitlines():
            st = ln.strip()
            if not st.startswith("|") or re.match(r"^\|[\s:|-]+\|?$", st):
                continue
            hit = None
            for tier, keys in TIER_KEYS.items():
                if any(k in st for k in keys):
                    hit = tier
                    break
            if not hit:
                continue
            cells = _split_cells(st)
            # 去掉那个只写着档位名的单元格
            for c in cells:
                if any(k in c for k in TIER_KEYS[hit]) and len(c) < 12:
                    continue
                if c not in [x["text"] for x in result[hit]]:
                    result[hit].append({"text": c, "why": ""})

        # 去重 + 去掉"档位标题/说明"这类非条款行
        NOISE = re.compile(
            r"^\s*(?:[🔴🟡⚪]\s*)?\**(严格执行|参考执行|忽视执行)\**"
            r"(?:（\d+\s*条）)?\s*$"
            r"|^违反后果$|^可否协商$|^判据$|^违反.{0,6}的?后果"
            r"|^\**不算违反\**$|^\**本轮不合格\**$|^\**允许，但要交"
            r"|^可违反，但要交"
            r"|违反「参考执行」|条，缺一条按"
            r"|^\**🟡条款要有商讨对象\**$"
            r"|^单 agent 找不到|^这就要求先有子代理"
            r"|^\**单 agent\**|^advisory 会退化成", re.I)
        # 只保留"看起来是条款"的行：含约束词、动作词、或明确的名词短语
        CLAUSE_HINT = re.compile(
            r"不许|不得|严禁|必须|应当|优先|禁止|不许|要求|"
            r"给.*证据|给.*行号|覆盖|交代|说明|写清|"
            r"不改|不碰|不动|保留|跳过|留|"
            r"模板|顺序|复用|落|"
            r"遗留|下一轮|范围|"
            r"^[`\w].{6,}")
        for t in result:
            seen, uniq = set(), []
            for it in result[t]:
                txt = it["text"]
                if NOISE.search(txt):
                    continue
                k = txt[:60]
                if k in seen:
                    continue
                seen.add(k)
                uniq.append(it)
            result[t] = uniq
        return result

    tiers = parse_tiers()
    strict = tiers["strict"]
    advisory = tiers["advisory"]
    ignored = tiers["ignored"]

    d = jload(STATE, {"nodes": {}})
    n = _node(d, a.node)
    if n.get("state") == "active" and not a.force:
        return die(2, f"[拒绝] {a.node} 已 active。要覆盖加 --force")

    n.update({
        "allowed_paths": paths[:40],
        "done_when": done[:20],
        "clauses": {"strict": strict, "advisory": advisory, "ignored": ignored},
        "rationale": (f"从既有契约导入：{src.name}\n"
                      f"（不是本轮重新起草 —— 契约已由用户指定）"),
        "risks": a.risks or "（导入契约，风险见原文件）",
        "assumptions": _list_arg(a.assume),
        "out_of_scope": [],
        "author": f"imported(from {src.name})",
        "imported_from": str(src),
        "drafted_at": now(),
        "state": "draft",
        "confirmed_at": None,
        "confirmed_by": None,
    })
    jsave(STATE, d)

    root = ensure_workdir(a.node, Path(a.base) if getattr(a, "base", None) else None,
                          quiet=True)
    (root / "01-契约" / "CONTRACT.md").write_text(
        _tpl_contract(a.node, n), encoding="utf-8", newline="\n")

    # 顺手生成 00-需求/BRIEF.md 的骨架（从契约反推，仍需人补用户原话）
    brief = root / "00-需求" / "BRIEF.md"
    cur = brief.read_text(encoding="utf-8", errors="replace") if brief.exists() else ""
    if TEMPLATE_MARK in cur or not cur.strip():
        lines = [
            "# 需求说明 · " + a.node, "",
            f"> 本文件由 `contract-import` 从既有契约反推生成。",
            f"> **必须人工补：「用户原话」和「边界」两段** —— 契约里没有这两样。",
            f"> 来源：`{src}`", "",
            "## 用户原话（不加工）", "",
            "> （**待补**：用户是怎么说的，原样贴）", "",
            "## 我的解读（从契约导出）", "",
            f"契约声明的可改路径 {len(paths)} 条：", "",
        ]
        for p in paths[:15]:
            lines.append(f"- `{p}`")
        lines += ["", f"完成判据 {len(done)} 条：", ""]
        for i, x in enumerate(done[:12], 1):
            lines.append(f"{i}. {x}")
        lines += ["", "## 用户已明确的边界", "",
                  "| # | 用户答 | 对任务的约束 |", "|---|---|---|",
                  "| 1 | （**待补**） | |", ""]
        brief.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    print(f"OK  已从既有契约导入 [{a.node}]")
    print(f"    来源 {src}")
    print(f"    可改路径 {len(paths)} 条（{path_src}）")
    print(f"    完成判据 {len(done)} 条（{done_src}）")
    print(f"    条款 S{len(strict)} / A{len(advisory)} / I{len(ignored)}")
    if "正则猜测" in path_src or "正则猜测" in done_src:
        print()
        print("    ⚠ 有项目是靠正则猜的，**猜错的风险很高**。")
        print("      2026-12-06 实测：正则把「不许改 .cpp/.h/.ui」抽成了可改路径。")
        print("      请核对下面的清单，不对就加 --paths / --done 重跑：")
        for p in paths[:12]:
            print(f"        path: {p}")
        for i, x in enumerate(done[:8], 1):
            print(f"        done{i}: {x[:60]}")
    print(f"    已生成 {root / '01-契约' / 'CONTRACT.md'}")
    print(f"    已生成 {root / '00-需求' / 'BRIEF.md'}（**待补用户原话**）")
    print("\n下一步：填完 BRIEF 的「用户原话」→ 用户 contract-active 批准")
    return 0 if (paths and done) else 4


def cmd_contract_extend(a) -> int:
    """
    同一轮内**增补**契约路径（不改状态，不重新批准）。

    为什么需要这条：
      执行方动手后常发现契约漏了文件 —— 例如改 .cpp 删了槽，必然要动 .h 声明；
      或删控件必然要动构造函数里的 addButton 注册。
      此时如果要求「改契约 → 重新走 draft→review→active」，整轮会卡死。

    为什么只允许「增」不允许「删」：
      · 增路径 = 承认自己漏了，风险可控，且**只是把原本就该做的范围补上**
      · 删路径 = 缩小自己的授权范围，听起来无害，但它会让「越界检查」失效
        （先删掉某路径的授权，再把改动说成"当时没授权所以不算越界"）
      · 删路径 / 删文件 / 删控件 → 必须重新走批准

    次数：默认**不限**（2026-12-06 改）。
      原来默认 3 次，但用户目标是「全流程自主」，
      一个真实任务很容易超过 3 次增补 —— 那不该成为卡点。
      要限制就显式给 --limit N。每次增补都留痕。
    """
    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node)
    if not n:
        return die(3, f"[拒绝] 没有节点 {a.node!r}")
    if n.get("state") != "active":
        return die(4, f"[拒绝] 只有 active 契约才能增补（当前 {n.get('state')}）",
                   "       未生效的契约请直接 contract-draft 重写。")

    limit = int(a.limit or 0)     # 0 = 不限
    log = n.setdefault("extend_log", [])
    if limit and len(log) >= limit:
        return die(5,
                   f"[拒绝] 本轮已增补 {len(log)} 次，达到上限 {limit}。",
                   "       把漏项一次性列清楚，或者去掉 --limit 表示不限。")

    add = _list_arg(a.add, ",")
    if not add:
        return die(2, "[拒绝] --add 为空")

    cur = list(n.get("allowed_paths") or [])

    # 只允许增，不允许已经在的
    really_new = [p for p in add if p not in cur]
    if not really_new:
        print("这些路径已经在契约里了，无需增补：")
        for p in add:
            print(f"  = {p}")
        return 0

    # 闸门：不许用这种方式绕过「删除需人批」
    DESTRUCTIVE = re.compile(r"^\s*[-+]|删除|删掉|remove|delete", re.I)
    for p in really_new:
        if DESTRUCTIVE.search(p):
            return die(6, f"[拒绝] 增补项看起来包含删除动作：{p!r}",
                       "       删除类改动必须重新走用户批准，不能靠增补绕过。")

    n["allowed_paths"] = cur + really_new
    log.append({
        "at": now(), "added": really_new, "why": a.why or "",
        "by": a.by or "executor", "seq": len(log) + 1,
    })
    jsave(STATE, d)

    # 刷新 01-契约/CONTRACT.md（人看的镜像；机器判的仍以 state.json 为准）
    try:
        r = _workdir(a.node, Path(a.base) if getattr(a, "base", None) else None)
        cf = r / "01-契约" / "CONTRACT.md"
        if cf.parent.is_dir():
            cf.write_text(_tpl_contract(a.node, n), encoding="utf-8", newline="\n")
    except OSError:
        pass

    print(f"OK  契约增补（第 {len(log)} 次{'，不限次数' if not limit else f' / 上限 {limit}'}）")
    print(f"    新增 {len(really_new)} 条路径：")
    for p in really_new:
        print(f"      + {p}")
    if a.why:
        print(f"    理由：{a.why}")
    print(f"    路径总数 {len(cur)} → {len(n['allowed_paths'])}")
    print()
    print("注意：这只**扩大**了可写范围，状态仍是 active，无需重新批准。")
    print("      但如果新增项里含源码文件，编译验证是必做的。")
    if limit:
        if len(log) >= limit:
            print(f"\n⚠ 已用满 {limit} 次上限。再有漏项请停下回报用户。")
        elif len(log) == limit - 1:
            print(f"\n⚠ 只剩 1 次增补机会。")
    return 0


def cmd_skip(a) -> int:
    """
    把一个做不了的条目**跳过并留档**，然后继续做下一件。

    用户 2026-12-06 原话：
      「全流程只要最后任务做完了才会交给人来调整，**做不了的任务可以跳过留档**」

    为什么必须有这个命令：
      没有它，"做不了"只有一种表现 —— 停下来等人。
      而等人 = 全流程自主断了。**跳过 ≠ 失败，跳过 = 记一笔、继续。**

    什么算"做不了"（三选一，必须写清是哪一种）：
      ① no-evidence  拿不出验收要求的证据（如"别处有等价入口"的 文件:行号）
      ② blocked      依赖外部条件（桥接不通 / 别人没提交 / 环境缺失）
      ③ out-of-scope 需要改契约外的文件，且增补也覆盖不了
    """
    REASONS = {
        "no-evidence": "拿不出验收要求的证据",
        "blocked": "依赖外部条件没就绪",
        "out-of-scope": "需要动契约外的文件",
    }
    if a.reason not in REASONS:
        return die(2, f"[拒绝] --reason 必须是：{' / '.join(REASONS)}",
                   "       " + "；".join(f"{k}={v}" for k, v in REASONS.items()))

    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node)
    if not n:
        return die(3, f"[拒绝] 没有节点 {a.node!r}")

    skips = n.setdefault("skipped", [])
    if any(x.get("item") == a.item and x.get("status") == "open" for x in skips):
        print(f"（{a.item} 已在跳过清单里，未重复登记）")
        return 0

    entry = {
        "at": now(), "item": a.item, "reason": a.reason,
        "reason_text": REASONS[a.reason],
        "why": a.why or "", "tried": a.tried or "",
        "next": a.next or "next-round",
        "status": "open",
    }
    skips.append(entry)
    jsave(STATE, d)

    print(f"OK  已跳过并留档：{a.item}")
    print(f"    原因类型：{a.reason} —— {REASONS[a.reason]}")
    if a.why:
        print(f"    具体说明：{a.why}")
    if a.tried:
        print(f"    试过什么：{a.tried}")
    print(f"    谁来处理：{entry['next']}")
    print(f"\n    **继续做下一件，不要停在这里。**")
    print(f"    收工时它会出现在未闭环清单里（work-check 会列出来）。")
    return 0


def cmd_skips(a) -> int:
    """看某节点的跳过清单。"""
    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node)
    if not n:
        return die(3, f"[拒绝] 没有节点 {a.node!r}")
    skips = n.get("skipped") or []
    if not skips:
        print(f"（{a.node} 没有跳过的条目）")
        return 0

    open_ = [x for x in skips if x.get("status") == "open"]
    done = [x for x in skips if x.get("status") != "open"]
    print(f"# {a.node} 跳过清单\n")
    print(f"未处理 {len(open_)} 项｜已处理 {len(done)} 项\n")
    for i, x in enumerate(open_, 1):
        print(f"{i}. {x['item']}")
        print(f"   原因 [{x['reason']}] {x['reason_text']}")
        if x.get("why"):
            print(f"   说明：{x['why'][:80]}")
        if x.get("tried"):
            print(f"   试过：{x['tried'][:80]}")
        print(f"   待处理：{x.get('next')}　登记 {x['at']}")
    if done:
        print(f"\n## 已处理")
        for x in done:
            print(f"  ✓ {x['item']}（{x.get('resolved_at','')}）")
    return 0


def cmd_unskip(a) -> int:
    """把跳过项标为已处理（后续轮次做掉了，或用户决定不做）。"""
    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node)
    if not n:
        return die(3, f"[拒绝] 没有节点 {a.node!r}")
    for x in (n.get("skipped") or []):
        if x.get("item") == a.item:
            x["status"] = "resolved"
            x["resolved_at"] = now()
            x["resolution"] = a.note or ""
            jsave(STATE, d)
            print(f"OK  {a.item} 已标为处理完毕")
            return 0
    return die(4, f"[拒绝] 跳过清单里没有 {a.item!r}")


def cmd_workspace(a) -> int:
    """
    给一个节点开**独立的 git worktree**。

    为什么必须隔离（2026-12-06 实测教训）：
      执行方直接在主仓库改，导致 `git status` 里既有"它改的"也有"别人改的"，
      验收时 `git diff` 分不清谁改了什么 —— **整个越界检查失效**。

    主流方案（Composio Agent Orchestrator / Orca / ZeroLabs）都用同一招：
      每个 agent 一个独立 worktree + 独立分支，失败就整条丢掉。

    实测代价（本机）：建 4.1 秒 / 占 28 MB（共享 .git 对象库，不复制）。
    """
    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node)
    if not n:
        return die(3, f"[拒绝] 没有节点 {a.node!r}")

    repo = a.repo
    if not repo or not Path(repo).is_dir():
        return die(2, f"[拒绝] --repo 不是有效目录：{repo}")

    # 基线必须干净（否则隔离没意义 —— 分不清是隔离前的脏还是隔离后的改动）
    r = subprocess.run(["git", "-C", repo, "status", "--porcelain"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    dirty = [x for x in (r.stdout or "").splitlines() if x.strip()]
    if dirty and not a.allow_dirty:
        return die(5,
                   f"[拒绝] 主仓库有 {len(dirty)} 项未提交改动，不能开隔离工作区。",
                   "       隔离的前提是基线干净，否则分不清哪些是隔离前的脏。",
                   "       先提交/回退，或加 --allow-dirty 并在报告里写明基线状态。")
    baseline = {
        "dirty_count": len(dirty),
        "dirty_files": [x[3:] for x in dirty][:20],
        "head": subprocess.run(["git", "-C", repo, "rev-parse", "--short", "HEAD"],
                               capture_output=True, text=True).stdout.strip(),
        "branch": subprocess.run(["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"],
                                 capture_output=True, text=True).stdout.strip(),
    }

    wt = Path(a.path) if a.path else (Path(repo).parent / f".wt-{a.node}")
    if wt.exists():
        if not a.force:
            return die(6, f"[拒绝] 工作区已存在：{wt}",
                       "       要重建加 --force。")
        subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", str(wt)],
                       capture_output=True, text=True)

    base_ref = a.base_ref or "HEAD"
    cmd = ["git", "-C", repo, "worktree", "add"]
    if a.branch:
        cmd += ["-b", a.branch, str(wt), base_ref]
    else:
        cmd += ["--detach", str(wt), base_ref]
    t0 = time.time()
    rr = subprocess.run(cmd, capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
    cost = time.time() - t0
    if rr.returncode != 0:
        return die(7, f"[拒绝] worktree 建失败（exit={rr.returncode}）",
                   (rr.stdout + rr.stderr)[:400])

    n["workspace"] = {
        "path": str(wt), "repo": repo, "branch": a.branch or None,
        "base_ref": base_ref, "created_at": now(),
        "baseline": baseline,
    }
    jsave(STATE, d)

    print(f"OK  已开隔离工作区 [{a.node}]")
    print(f"    路径 {wt}")
    print(f"    分支 {a.branch or '(detached)'}　基线 {baseline['head']}")
    print(f"    基线未提交 {baseline['dirty_count']} 项"
          + ("（--allow-dirty 已放行，报告里必须写明）" if baseline['dirty_count'] else ""))
    print(f"    耗时 {cost:.1f} 秒")
    print()
    print("下一步：派单时把**这个路径**给执行方，让它只在这里改。")
    print("        它改完用 workspace-check 过闸，过了才 merge。")
    return 0


def cmd_workspace_check(a) -> int:
    """
    过了才允许 merge：越界检查 + 改动清单 + 失败计数（两振出局）。

    Strike 1：编译/测试失败 → 把错误回给同一个 worker 定向重试
    Strike 2：**同一类错误连续两次** → 丢弃整个 worktree，不再试第三次

    这条来自 ZeroLabs 的 2-Strike Triage Rule，理由：
      第三次几乎必然还是失败，而每次重试都在烧 token。
    """
    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node)
    if not n:
        return die(3, f"[拒绝] 没有节点 {a.node!r}")
    ws = n.get("workspace")
    if not ws:
        return die(4, f"[拒绝] {a.node} 还没开隔离工作区（先 workspace）")

    wt = Path(ws["path"])
    if not wt.is_dir():
        return die(4, f"[拒绝] 工作区不存在：{wt}")

    # ① 改动清单
    r = subprocess.run(["git", "-C", str(wt), "status", "--porcelain"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    changed = [x[3:].strip() for x in (r.stdout or "").splitlines() if x.strip()]

    print(f"# 工作区检查 · {a.node}")
    print(f"路径 {wt}\n")

    if not changed:
        print("工作区没有任何改动。")
        print("要么还没动手，要么改到别处去了 —— 两者都要回报。")
        return 0

    print(f"改动 {len(changed)} 个文件：")
    for c in changed:
        print(f"  M {c}")

    # ② 越界检查（核心）
    allowed = [p.replace("\\", "/") for p in (n.get("allowed_paths") or [])]
    outside = []
    for c in changed:
        cn = c.replace("\\", "/")
        if not any(cn == ap or cn.endswith("/" + ap) or ap in cn or cn in ap
                   for ap in allowed):
            outside.append(c)

    print()
    if outside:
        print(f"✗ 越界 {len(outside)} 个文件（不在 allowed_paths 里）：")
        for o in outside:
            print(f"  ! {o}")
        print()
        print("判定：**不合格。** 越界不是「提醒」，是直接拒。")
        print("处理：这些改动必须撤回；要改就 contract-extend 补路径。")

        # 失败计数（两振出局）
        fail = n.setdefault("ws_failures", [])
        fail.append({"at": now(), "kind": "out-of-scope",
                     "files": outside[:10]})
        jsave(STATE, d)
        if len(fail) >= 2:
            print()
            print(f"⚠ **两次失败（Strike 2）** —— 按 2-Strike 规则不再重试。")
            print(f"   请丢弃整个工作区：")
            print(f"     git -C {ws['repo']} worktree remove --force {wt}")
            print(f"   然后重开一个干净工作区，或跳过这件（skip）。")
        return 8

    print("✓ 无越界，改动全部在 allowed_paths 内。")

    # ③ 源码改动提醒：必须附编译证据
    src = [c for c in changed
           if re.search(r"\.(cpp|h|hpp|c|cc|ui|qss|pro|pri|py)$", c, re.I)]
    if src:
        print()
        print(f"注意：{len(src)} 个是源码/工程文件，**合并前必须有编译证据**：")
        print("  · error 计数 = 0")
        print("  · 日志里有目标模块的编译行")
        print("  · exe 时间晚于源码改动时间")

    print()
    print("过了。可以 merge：")
    print(f"  git -C {ws['repo']} merge --squash <分支>"
          if ws.get("branch") else
          f"  （detached，请先 git -C {wt} checkout -b <分支> 再 merge）")
    return 0


def cmd_workspace_drop(a) -> int:
    """丢弃整个工作区（Strike 2 时用）。**改动全部消失**，这是"可回退"的终极形式。"""
    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node)
    if not n:
        return die(3, f"[拒绝] 没有节点 {a.node!r}")
    ws = n.get("workspace")
    if not ws:
        return die(4, f"[拒绝] {a.node} 没有工作区")

    wt, repo = Path(ws["path"]), ws["repo"]
    r = subprocess.run(["git", "-C", repo, "status", "--porcelain"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    changed = len([x for x in (r.stdout or "").splitlines() if x.strip()])

    if not a.force:
        return die(5,
                   f"[拒绝] 这会丢弃 {wt} 里**全部未提交改动**。",
                   "       确认丢弃加 --force。",
                   "       （这是不可逆的 —— 也是自批必须写 --revert 的原因）")

    subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", str(wt)],
                   capture_output=True, text=True)
    subprocess.run(["git", "-C", repo, "worktree", "prune"],
                   capture_output=True, text=True)
    n.pop("workspace", None)
    n.pop("ws_failures", None)
    jsave(STATE, d)

    print(f"OK  已丢弃工作区 {wt}")
    print(f"    （丢弃前有 {changed} 项改动，已随工作区一起消失）")
    return 0


def cmd_budget(a) -> int:
    """
    记录/检查**turn 与 token 预算**。

    为什么必须有（2026-12-06 实测）：
      一个会话跑了 **222 次工具调用**，我没有一处会拦。
      主流做法是 turn 上限 10~15、token 上限 50k，超了触发 circuit breaker。
      业界一句话：**"多智能体系统的失控不是质量事故，是账单事故。"**

    这里不做自动中断（工具拿不到 runtime 的 token 计数），
    而是提供**记账 + 判据**：超了就明确告诉你该停。
    """
    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node)
    if not n:
        return die(3, f"[拒绝] 没有节点 {a.node!r}")

    TURN_LIMIT = a.turn_limit or 15
    TOKEN_LIMIT = a.token_limit or 50000

    b = n.setdefault("budget", {"turns": 0, "tokens": 0, "history": []})

    if a.add_turns or a.add_tokens:
        b["turns"] += int(a.add_turns or 0)
        b["tokens"] += int(a.add_tokens or 0)
        b["history"].append({"at": now(), "turns": a.add_turns,
                             "tokens": a.add_tokens, "note": a.note or ""})
        jsave(STATE, d)

    pct_t = b["turns"] / TURN_LIMIT * 100 if TURN_LIMIT else 0
    pct_k = b["tokens"] / TOKEN_LIMIT * 100 if TOKEN_LIMIT else 0

    print(f"# 预算 · {a.node}\n")
    print(f"  turn  {b['turns']:>6} / {TURN_LIMIT}　{pct_t:>5.0f}%")
    print(f"  token {b['tokens']:>6} / {TOKEN_LIMIT}　{pct_k:>5.0f}%")

    over = []
    if b["turns"] > TURN_LIMIT:
        over.append("turn")
    if b["tokens"] > TOKEN_LIMIT:
        over.append("token")

    if over:
        print()
        print(f"✗ **超出预算：{', '.join(over)}**")
        print(f"  触发 circuit breaker —— 按主流做法应该**立刻停**，")
        print("  而不是「再试一次」。")
        print(f"  两条出路：① 跳过这件（skip）② 拆子代理分担")
        return 9

    if pct_t > 80 or pct_k > 80:
        print()
        print(f"⚠ 已用超过 80%，接近上限。**不要再开新工作**，准备收口。")
        return 5
    print()
    print("✓ 在预算内。")
    return 0


def cmd_contract_show(a) -> int:
    d = jload(STATE, {"nodes": {}})
    n = d.get("nodes", {}).get(a.node)
    if not n:
        return die(3, f"[拒绝] 没有节点 {a.node!r}")
    print(f"# {a.node}　状态 {n.get('state')}　v{n.get('version',1)}")
    print(f"起草人 {n.get('author')}　批准 {n.get('confirmed_at') or '**未批准**'}\n")
    print("## 可改路径")
    for p in n.get("allowed_paths") or []:
        print(f"  - {p}")
    print("\n## 完成判据")
    for i, x in enumerate(n.get("done_when") or [], 1):
        print(f"  {i}. {x}")
    c = n.get("clauses") or {}
    for k in ("strict", "advisory", "ignored"):
        items = c.get(k) or []
        if not items:
            continue
        print(f"\n## {STRICTNESS[k]['symbol']} {STRICTNESS[k]['label']}（{len(items)} 条）")
        for it in items:
            t = it["text"] if isinstance(it, dict) else str(it)
            w = it.get("why") if isinstance(it, dict) else ""
            print(f"  - {t}" + (f"　（{w}）" if w else ""))
    if n.get("risks"):
        print("\n## 风险")
        print(n["risks"])
    return 0


# ══════════════════════════════════════════════ 审核：路径越界
def _changed(repo: Path) -> list[str]:
    r = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = []
    for ln in r.stdout.splitlines():
        if len(ln) < 4:
            continue
        p = ln[3:].strip()
        if " -> " in p:
            p = p.split(" -> ", 1)[1]
        out.append(p.strip('"'))
    return sorted(set(out))


def _allowed(path: str, expect: list[str]) -> bool:
    return any(path == e or path.startswith(e.rstrip("/") + "/") for e in expect)


def cmd_review_paths(a) -> int:
    repo = Path(a.repo)
    if not (repo / ".git").exists():
        return die(3, f"[拒绝] {repo} 不是 git 仓库")
    changed = _changed(repo)
    expect = _list_arg(a.expect, ",")

    print(f"# 越界检查 · {repo.name}\n")
    print(f"改动 {len(changed)} 个文件")
    if not expect:
        for p in changed:
            print(f"  {p}")
        print("\n未提供白名单，只列不改判。用 --expect 才会判越界。")
        return 0

    extra = [p for p in changed if not _allowed(p, expect)]
    print(f"白名单 {len(expect)} 条：")
    for e in expect:
        print(f"  {e}")

    print()
    if extra:
        print(f"✗ 越界 {len(extra)} 个：")
        for p in extra:
            print(f"    {p}")
        print("\n判定：**不合格**。越界不是「提醒一下」，是不合格。")
        # 自动扣分（机械可判定，不需复核）
        agent = a.agent or "executor"
        old, new, lv = _apply(agent, "out_of_scope_write", "penalty",
                              f"越界 {len(extra)} 个", a.node, None, None, None)
        if old is not None:
            print(f"\n⚠ 已自动扣分：{agent} {old} → {new}（等级 {lv}）")
        return 4

    print("✓ 无越界")
    return 0


# ══════════════════════════════════════════════ 信任分
def _level(score: int) -> str:
    for floor, lv in LEVELS:
        if score >= floor:
            return lv
    return "E"


def _apply(agent: str, code: str, kind: str, note: str,
           node: str | None, reviewer: str | None,
           reviewer_role: str | None, evidence: str | None):
    table = PENALTY if kind == "penalty" else BONUS
    if code not in table:
        return None, None, None
    delta, label = table[code]

    # 独立复核闸门
    need = (kind == "bonus") or (code in JUDGMENTAL)
    if need:
        if not reviewer:
            print(f"[拒绝] 「{code}」需要独立 agent 复核（--reviewer）", file=sys.stderr)
            return None, None, None
        if reviewer.lower() in REVIEWER_DENY_NAMES or \
           (reviewer_role or "").lower() in REVIEWER_DENY_ROLES:
            print(f"[拒绝] 复核人 {reviewer!r} 是利益相关方，不能自审", file=sys.stderr)
            return None, None, None
        if not reviewer_role:
            print(f"[拒绝] 复核人 {reviewer!r} 没写角色（--reviewer-role）", file=sys.stderr)
            return None, None, None
        if not evidence:
            print(f"[拒绝] 「{code}」由独立复核人判定时必须附 --evidence", file=sys.stderr)
            return None, None, None

    d = jload(TRUST, {"version": 1, "agents": {}})
    ag = d["agents"].setdefault(agent, {"score": TRUST_INIT, "created_at": now(),
                                        "history": []})
    old = ag["score"]
    new = max(TRUST_MIN, min(TRUST_MAX, old + delta))
    ag["score"] = new
    ag["history"].append({
        "at": now(), "code": code, "label": label, "delta": delta,
        "note": note, "node": node, "score_after": new,
        "judged_by": reviewer or "程序（机械可判定）",
        "judged_role": reviewer_role or ("mechanical" if code in MECHANICAL else ""),
        "evidence": evidence or "",
    })
    jsave(TRUST, d)
    return old, new, _level(new)


def cmd_trust_tables(a) -> int:
    print(f"# 信任分机制（初始 {TRUST_INIT}，范围 {TRUST_MIN}~{TRUST_MAX}）\n")
    print("**分数不是排行榜，是授权阈值** —— 低于阈值，派单会被拒。\n")
    print("## 惩罚项（★=需独立 agent 复核）")
    print("\n| 代码 | 扣分 | 含义 |")
    print("|---|---:|---|")
    for k, (d, lab) in sorted(PENALTY.items(), key=lambda kv: kv[1][0]):
        star = "★" if k in JUDGMENTAL else ""
        print(f"| `{k}` {star} | {d} | {lab} |")
    print("\n## 加分项（全部需独立复核）")
    print("\n| 代码 | 加分 | 含义 |")
    print("|---|---:|---|")
    for k, (d, lab) in sorted(BONUS.items(), key=lambda kv: -kv[1][0]):
        print(f"| `{k}` | +{d} | {lab} |")
    print("\n## 等级 → 授权后果")
    print("\n| 分数 | 等级 | 后果 |")
    print("|---:|:---:|---|")
    for floor, lv in LEVELS:
        print(f"| ≥{floor} | {lv} | {LEVEL_DESC[lv]} |")
    print(f"\n## 机械可判定（程序直接扣）：{', '.join(sorted(MECHANICAL))}")
    print(f"\n## 复核人禁用：名字 {', '.join(REVIEWER_DENY_NAMES)}"
          f"｜角色 {', '.join(REVIEWER_DENY_ROLES)}")
    return 0


def cmd_trust(a) -> int:
    d = jload(TRUST, {"agents": {}})
    if a.agent:
        ag = d["agents"].get(a.agent)
        if not ag:
            print(f"（无 {a.agent} 记录，初始分 = {TRUST_INIT}）")
            return 0
        lv = _level(ag["score"])
        print(f"# {a.agent}　{ag['score']} 分　等级 {lv}\n  {LEVEL_DESC[lv]}\n")
        for h in ag["history"][-a.limit:]:
            sign = "+" if h["delta"] > 0 else ""
            print(f"  {h['at']}  {sign}{h['delta']:>3}  {h['label']}")
            print(f"       判定人 {h.get('judged_by')}")
        return 0
    if not d["agents"]:
        print(f"（无记录，初始分 = {TRUST_INIT}）")
        return 0
    print(f"{'agent':16} {'分数':>5} {'等级':>4}  说明")
    print("-" * 66)
    for name, ag in sorted(d["agents"].items(), key=lambda kv: -kv[1]["score"]):
        lv = _level(ag["score"])
        print(f"{name:16} {ag['score']:>5} {lv:>4}  {LEVEL_DESC[lv][:36]}")
    return 0


def cmd_trust_penalize(a) -> int:
    if a.code not in PENALTY:
        print(f"[拒绝] 未知代码 {a.code!r}。可用：", file=sys.stderr)
        for k, (d, lab) in sorted(PENALTY.items(), key=lambda kv: kv[1][0]):
            print(f"  {'★' if k in JUDGMENTAL else ' '} {k:26} {d:>4}  {lab}",
                  file=sys.stderr)
        return 2
    old, new, lv = _apply(a.agent, a.code, "penalty", a.note or "",
                          a.node, a.reviewer, a.reviewer_role, a.evidence)
    if old is None:
        return die(3, "       修法：--reviewer <agent> --reviewer-role auditor "
                      "--evidence \"它看到了什么\"")
    print(f"惩罚 {a.agent} {PENALTY[a.code][0]} 分（{PENALTY[a.code][1]}）")
    print(f"     判定人 {a.reviewer or '程序（机械可判定）'}")
    print(f"     {old} → {new}　等级 {lv}")
    return 0


def cmd_trust_reward(a) -> int:
    if a.code not in BONUS:
        print(f"[拒绝] 未知代码 {a.code!r}。可用：", file=sys.stderr)
        for k, (d, lab) in sorted(BONUS.items(), key=lambda kv: -kv[1][0]):
            print(f"  {k:26} +{d:>3}  {lab}", file=sys.stderr)
        return 2
    old, new, lv = _apply(a.agent, a.code, "bonus", a.note or "",
                          a.node, a.reviewer, a.reviewer_role, a.evidence)
    if old is None:
        return die(3, "       加分也要有人看见才给：--reviewer ... --evidence ...")
    print(f"加分 {a.agent} +{BONUS[a.code][0]} 分（{BONUS[a.code][1]}）")
    print(f"     {old} → {new}　等级 {lv}")
    return 0


# ══════════════════════════════════════════════ 三档 & 拆分
def cmd_strictness(a) -> int:
    print("# 条款强度三档\n")
    print("判据不是「重要不重要」，是 **违反的代价 + 有没有替代方案**。\n")
    for key in ("strict", "advisory", "ignored"):
        s = STRICTNESS[key]
        print(f"## {s['symbol']} · {s['label']}")
        print(f"- 违反后果：{s['on_violation']}")
        print(f"- 可否协商：{'可以' if s['negotiable'] else '**不可以**'}")
        print(f"- 判据：{s['criterion']}")
        for e in s["examples"]:
            print(f"    - {e}")
        print()
    print("## 违反🟡要交三条（缺一条按🔴算违规）")
    for i, (k, desc) in enumerate(ADVISORY_EVIDENCE, 1):
        print(f"{i}. `{k}` — {desc}")
    print(f"\n且必须商讨 ≥{ADVISORY_MIN_ROUNDS} 轮，参与的不同身份 agent "
          f"≥{ADVISORY_MIN_AGENTS} 个（不许只找提出方案方）。")
    print("\n**登记 ≠ 批准**：登记只是「我说了」，验收才是「允许」。")
    return 0


def cmd_should_split(a) -> int:
    """简化版：没有会话数据时给判据，有数据时按步数判。"""
    print("# 该拆子代理还是该新开会话\n")
    print("顺序原则：**先拆子代理，再考虑新开会话**（成本差约 3 倍）\n")
    print("| 条件（按优先级） | 建议 |")
    print("|---|---|")
    print("| 目标漂移（任务标签前缀变了） | new-session |")
    print("| 上下文占用 > 60% | new-session |")
    print("| 轮均步数 > 25 且轮数 < 10 | **split-subagent** |")
    print("| 轮数 ≥ 10 且轮均 > 25 | new-session |")
    print("| 以上都无 | keep |")
    print("\n**最硬的判据**：下一个任务需不需要「忘掉」前面的事。")
    print("需要忘 → 新开；需要记 → 留着。装不下可以拆，该忘掉才必须新开。")
    if a.session:
        print(f"\n（未接会话数据读取，{a.session} 的实测指标请自行填入）")
    return 0


# ══════════════════════════════════════════════ CLI
def main() -> int:
    ap = argparse.ArgumentParser(
        prog="orchestrate", description="委托给另一个 Agent 时的契约编排工具")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("doctor", help="前置检查")
    p.add_argument("--port", default=None,
                   help="额外探测这个端口（如桥接的 54200），带 3 次重试")
    p.set_defaults(fn=cmd_doctor)

    sub.add_parser("backup",
                   help="备份 state.json / trust.json（清理前必跑）").set_defaults(fn=cmd_backup)

    p = sub.add_parser("clean", help="只清缓存，绝不碰台账")
    p.add_argument("--junk", default=None, help="额外要删的路径（逗号分隔）")
    p.set_defaults(fn=cmd_clean)

    p = sub.add_parser("reset", help="清空台账（需 --yes-i-know）")
    p.add_argument("--yes-i-know", dest="yes_i_know", action="store_true")
    p.set_defaults(fn=cmd_reset)

    p = sub.add_parser("contract-draft", help="起草契约（执行方用）")
    p.add_argument("node")
    p.add_argument("--paths", help="可改路径：逗号串或文件")
    p.add_argument("--done", help="完成判据：| 串或文件")
    p.add_argument("--rationale", help="为什么是这些文件")
    p.add_argument("--risks", help="主要风险")
    p.add_argument("--assume", help="我做的假设，| 分隔")
    p.add_argument("--out-of-scope", dest="out_of_scope", help="明确不做的事")
    p.add_argument("--strict", help="🔴条款：| 串或文件，可写 正文::理由")
    p.add_argument("--advisory", help="🟡条款：同上")
    p.add_argument("--ignored", help="⚪条款：同上")
    p.add_argument("--author", default="executor")
    p.add_argument("--base", default=None,
                   help="工作目录根（默认当前目录下的 work/）")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_contract_draft)

    p = sub.add_parser("contract-review", help="审契约（机器筛形式）")
    p.add_argument("node")
    p.add_argument("--base", default=None, help="工作目录根（与 contract-draft 一致）")
    p.set_defaults(fn=cmd_contract_review)

    p = sub.add_parser("contract-active",
                       help="批准转 active（用户批，或 Agent 自批但留痕有上限）")
    p.add_argument("node")
    p.add_argument("--by-user", dest="by_user", action="store_true",
                   help="用户批准")
    p.add_argument("--by-agent", dest="by_agent", default=None,
                   help="Agent 自批（必须同时给 --why 和 --risk）")
    p.add_argument("--why", default=None, help="自批理由（为什么该我批）")
    p.add_argument("--risk", default=None, help="自批风险评估（最坏会怎样）")
    p.add_argument("--revert", default=None,
                   help="怎么改回来（可逆凭据，自批必填）")
    p.add_argument("--by", default=None, help="谁批的（--by-user 时用）")
    p.add_argument("--base", default=None, help="工作目录根")
    p.set_defaults(fn=cmd_contract_active)

    p = sub.add_parser("contract-show", help="看契约")
    p.add_argument("node")
    p.set_defaults(fn=cmd_contract_show)

    p = sub.add_parser("contract-extend",
                       help="同一轮内增补路径（只增不删，不限次数但要写理由）")
    p.add_argument("node")
    p.add_argument("--add", required=True, help="要增补的路径，逗号分隔")
    p.add_argument("--why", default=None, help="为什么要增补（如实写，会留痕）")
    p.add_argument("--by", default="executor")
    p.add_argument("--limit", type=int, default=0,
                   help="次数上限，默认 0 = 不限（原来的 3 次会卡住真实任务）")
    p.add_argument("--base", default=None, help="工作目录根（仅用于刷新 CONTRACT.md）")
    p.set_defaults(fn=cmd_contract_extend)

    p = sub.add_parser("contract-import",
                       help="从已有契约文件导入（不重新起草）")
    p.add_argument("node")
    p.add_argument("--from", dest="src", required=True,
                   help="已有的契约文件路径（md）")
    p.add_argument("--paths", default=None,
                   help="**推荐**：显式指定可改路径（逗号分隔）。不给才用正则猜")
    p.add_argument("--done", default=None,
                   help="**推荐**：显式指定完成判据（| 分隔）。不给才用正则猜")
    p.add_argument("--assume", default=None, help="我做的假设，| 分隔")
    p.add_argument("--risks", default=None)
    p.add_argument("--base", default=None, help="工作目录根")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_contract_import)

    p = sub.add_parser("review-paths", help="查改了什么 + 是否越界")
    p.add_argument("repo")
    p.add_argument("--expect", help="白名单")
    p.add_argument("--agent", default="executor")
    p.add_argument("--node", default=None)
    p.set_defaults(fn=cmd_review_paths)

    sub.add_parser("trust-tables", help="信任分表").set_defaults(fn=cmd_trust_tables)

    p = sub.add_parser("trust", help="查信任分")
    p.add_argument("agent", nargs="?", default=None)
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(fn=cmd_trust)

    p = sub.add_parser("trust-penalize", help="扣分")
    p.add_argument("agent")
    p.add_argument("--code", required=True)
    p.add_argument("--note", default=None)
    p.add_argument("--node", default=None)
    p.add_argument("--reviewer", default=None)
    p.add_argument("--reviewer-role", dest="reviewer_role", default=None)
    p.add_argument("--evidence", default=None)
    p.set_defaults(fn=cmd_trust_penalize)

    p = sub.add_parser("trust-reward", help="加分")
    p.add_argument("agent")
    p.add_argument("--code", required=True)
    p.add_argument("--note", default=None)
    p.add_argument("--node", default=None)
    p.add_argument("--reviewer", default=None)
    p.add_argument("--reviewer-role", dest="reviewer_role", default=None)
    p.add_argument("--evidence", default=None)
    p.set_defaults(fn=cmd_trust_reward)

    sub.add_parser("strictness", help="三档定义").set_defaults(fn=cmd_strictness)

    p = sub.add_parser("should-split", help="该拆还是该新开")
    p.add_argument("session", nargs="?", default=None)
    p.set_defaults(fn=cmd_should_split)

    p = sub.add_parser("work-init", help="建工作目录骨架（需求/契约/协作/记录/产出/验收）")
    p.add_argument("node")
    p.add_argument("--base", default=None, help="根目录（默认当前目录）")
    p.set_defaults(fn=cmd_work_init)

    p = sub.add_parser("work-check", help="查工作目录完整性（缺项拒绝收工）")
    p.add_argument("node")
    p.add_argument("--base", default=None)
    p.add_argument("--strict", action="store_true",
                   help="有未举证的结论时也拒绝收工（exit=5）")
    p.set_defaults(fn=cmd_work_check)

    p = sub.add_parser("claim", help="登记一条结论（事实断言必须当场跑证据命令）")
    p.add_argument("node")
    p.add_argument("--text", required=True, help="结论，一句话")
    p.add_argument("--verify", default=None, help="可复现的**只读**命令")
    p.add_argument("--expect", default=None, help="命令输出里必须出现的片段")
    p.add_argument("--expect-none", dest="expect_none", default=None,
                   help="断言输出里**不该出现**某内容（用于「查无」类结论，如"
                        "「第三页没有 btn_db」）")
    p.add_argument("--cwd", default=None, help="命令在哪个目录跑")
    p.add_argument("--as-speculation", dest="as_speculation", action="store_true",
                   help="明确标成推测（含'可能/大概'等词时必需）")
    p.add_argument("--allow-nonzero", dest="allow_nonzero", action="store_true",
                   help="允许命令非 0 退出（如 grep 无匹配）")
    p.set_defaults(fn=cmd_claim)

    p = sub.add_parser("claims", help="看某节点的结论台账")
    p.add_argument("node")
    p.set_defaults(fn=cmd_claims)

    p = sub.add_parser("skip",
                       help="跳过做不了的条目并留档（然后继续做下一件）")
    p.add_argument("node")
    p.add_argument("--item", required=True, help="跳过的条目名")
    p.add_argument("--reason", required=True,
                   choices=["no-evidence", "blocked", "out-of-scope"],
                   help="no-evidence=拿不出证据 / blocked=外部条件没就绪 "
                        "/ out-of-scope=要动契约外文件")
    p.add_argument("--why", default=None, help="具体说明")
    p.add_argument("--tried", default=None, help="试过什么（证明不是偷懒）")
    p.add_argument("--next", default="next-round", help="谁来处理，默认 next-round")
    p.set_defaults(fn=cmd_skip)

    p = sub.add_parser("skips", help="看跳过清单")
    p.add_argument("node")
    p.set_defaults(fn=cmd_skips)

    p = sub.add_parser("unskip", help="把跳过项标为已处理")
    p.add_argument("node")
    p.add_argument("--item", required=True)
    p.add_argument("--note", default=None)
    p.set_defaults(fn=cmd_unskip)

    p = sub.add_parser("workspace",
                       help="开独立 git worktree（防止和主仓库的改动混在一起）")
    p.add_argument("node")
    p.add_argument("--repo", required=True, help="主仓库路径")
    p.add_argument("--path", default=None, help="工作区路径，默认 <repo父>/.wt-<node>")
    p.add_argument("--branch", default=None, help="分支名，不给则 detached")
    p.add_argument("--base-ref", dest="base_ref", default="HEAD")
    p.add_argument("--allow-dirty", dest="allow_dirty", action="store_true",
                   help="基线有未提交改动时也放行（报告里必须写明）")
    p.add_argument("--force", action="store_true", help="重建已存在的工作区")
    p.set_defaults(fn=cmd_workspace)

    p = sub.add_parser("workspace-check",
                       help="过闸：越界检查 + 改动清单（两次失败则丢工作区）")
    p.add_argument("node")
    p.set_defaults(fn=cmd_workspace_check)

    p = sub.add_parser("workspace-drop", help="丢弃整个工作区（Strike 2 用）")
    p.add_argument("node")
    p.add_argument("--force", action="store_true", help="确认丢弃全部改动")
    p.set_defaults(fn=cmd_workspace_drop)

    p = sub.add_parser("budget", help="记录/检查 turn 与 token 预算")
    p.add_argument("node")
    p.add_argument("--add-turns", dest="add_turns", type=int, default=0)
    p.add_argument("--add-tokens", dest="add_tokens", type=int, default=0)
    p.add_argument("--turn-limit", dest="turn_limit", type=int, default=15)
    p.add_argument("--token-limit", dest="token_limit", type=int, default=50000)
    p.add_argument("--note", default=None)
    p.set_defaults(fn=cmd_budget)

    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
