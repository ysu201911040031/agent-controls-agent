#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
role_guard.py —— 角色身份与写作用域约束生成器

为什么有这个文件：
  2026-12-06 用户报："负责任务执行的 agent 老是忽略自己的身份去亲自实现"。

  查证结果（两个真实会话对照）：
    会话 SESSION-C（成功）：agentTeam.tasks = 4 条，每条有 ownerName + writeScopes
                           writeScopes 精确到单个文件，4 个子代理全部 completed
    会话 SESSION-B（失败）：agentTeam.tasks = []，全程单 agent 亲自改代码
                           派单原文 r3-tasks.txt 全文 29 行，没有一句身份声明

  所以根因不是"模型不听话"，是【派单里根本没写身份】+【没写作用域】。

  本工具产出两样东西，粘进派单正文：
    1. 身份块（放最前面，不是最后）—— 我是谁、我不做什么、越界了怎么被判定
    2. 写作用域表（每个子代理一个文件/目录，互不重叠）

用法：
  # 单执行者模式（只约束"你是执行者，不许当指挥"）
  py role_guard.py single --role engineer \\
      --scope "resources/theme/,src/ui/" --done "error=0|exe晚于源码"

  # 多角色模式（生成 owner + writeScopes 表）
  py role_guard.py team --spec "ui-flow:View/CalibrationManage/Pages/PageCalibFlow.ui" \\
                            "ui-instr:View/CalibrationManage/Pages/PageCalibInstr.ui" \\
                            "evaluator:评估/" --gate "evaluator:ui-flow,ui-instr"

  # 校验一份派单是否含身份块与作用域
  py role_guard.py check --tasks r3-tasks.txt

退出码：0 通过 / 2 参数错 / 4 check 发现缺口
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# 内置的角色定义。每个都必须是"四段齐全"：
# 身份 → 边界（能做/不能做/不许声称/被挡住怎么办）→ 输入契约 → 输出契约
ROLES = {
    "engineer": {
        "name": "执行工程师",
        "you_are": "你只负责**改代码**，不负责定方案、不负责决定范围。",
        "can": ["按已批准的方案改代码", "在允许路径内做实现方式选择",
                "报错后的前 2 次修复尝试", "跑构建/测试并贴原始输出"],
        "cannot": ["自己扩大改动范围", "改允许路径外的文件", "自己决定验收标准",
                   "把'我觉得更好'当成理由改设计", "提交 commit（除非派单明确授权）"],
        "never_claim": ["「已完成」而不给构建输出", "「应该没问题」", "「逻辑上是对的」"],
        "when_blocked": "停下来，用下面格式报，不要自己改方案：\n"
                        "  受阻：<哪一步>\n  原因：<具体报错/缺什么>\n"
                        "  我的判断：<我倾向怎么做>",
        "output": ["改了什么（文件:行 → 改前 → 改后）", "凭什么说对（命令 + 原始输出）",
                   "未做/未验证（明确列）", "风险：这东西最可能怎么坏"],
    },
    "designer": {
        "name": "设计师",
        "you_are": "你只负责**出方案与判据**，**不许自己写代码**。",
        "can": ["读代码、算数值、做对比", "给方案与取舍理由", "定视觉/交互判据",
                "指出执行方哪里做错了"],
        "cannot": ["改任何文件（一个字符都不许）", "自己实现方案",
                   "用「我已经改好了」代替「方案如下」"],
        "never_claim": ["「已经实现」", "「我顺手改了」"],
        "when_blocked": "说清缺什么信息才能定，不要猜。",
        "output": ["方案（含取舍与代价）", "判据（可证伪的数字/行为）",
                   "我读了哪些文件（文件:行）", "我不同意什么（如有）"],
    },
    "auditor": {
        "name": "审查员",
        "you_are": "你只负责**找问题**，**不许修问题**。",
        "can": ["读一切文件", "跑只读检查、复算数值", "给 P0-P3 问题表"],
        "cannot": ["改任何文件", "替执行方补做它漏掉的活",
                   "因为对方配合就放松标准"],
        "never_claim": ["「整体没问题」而不给逐条核对", "「建议关注」这种没法验收的话"],
        "when_blocked": "标为「我验不了」，并说清缺什么才能验。",
        "output": ["P0-P3 表（文件:行 + 会坏成什么样）", "需求逐条核对结果",
                   "我验不了的（明确列）"],
    },
    "evaluator": {
        "name": "评估员",
        "you_are": "你只负责**评分与对比**，**不许改被评估对象**。",
        "can": ["截图/测量/评分", "写评估报告"],
        "cannot": ["改被评估的代码或样式", "为了让评分好看而调参数"],
        "never_claim": ["「视觉上更好」而不给截图或数字"],
        "when_blocked": "说明缺什么素材/条件。",
        "output": ["逐项评分 + 依据（截图路径/测量值）", "最差的三项", "建议（不实施）"],
    },
}

# 身份块必须放在派单正文的前 N 字符内（放末尾等于没写）
IDENTITY_MUST_BE_WITHIN = 400
IDENTITY_MARKER = "=== 零、你的身份（先读这段，再读任务）==="
SCOPE_MARKER = "=== 写作用域（越界即不合格，不是提醒）==="


def fail(code: int, msg: str, *hints: str) -> "NoReturn":  # type: ignore[name-defined]
    print(f"[拒绝] {msg}", file=sys.stderr)
    for h in hints:
        print(f"       {h}", file=sys.stderr)
    sys.exit(code)


def render_identity(role_key: str, scope: list[str], done: list[str],
                    forbid_extra: list[str]) -> str:
    """
    渲染身份块。

    ⚠️ 硬约束：身份块内部【绝不能有空行】。
    dsh_fanout 的 parse_tasks 按 "\\n\\n" 切块，身份块里一条空行就会把一份派单切成两片。
    实测：第一版身份块有 6 处空行 → 一份派单被切成 13 片，guard 直接判不合格。
    所以这里全程用 '\\n' 拼，绝不出现连续两个换行。
    """
    r = ROLES.get(role_key)
    if r is None:
        fail(2, f"未知角色：{role_key}", f"可选：{', '.join(ROLES)}")

    L: list[str] = []
    L.append(IDENTITY_MARKER)
    L.append(f"**你是{r['name']}。{r['you_are']}**")
    L.append("【你能做】")
    for x in r["can"]:
        L.append(f"  - {x}")
    L.append("【你不能做（做了即本轮不合格）】")
    for x in r["cannot"]:
        L.append(f"  - {x}")
    for x in (forbid_extra or []):
        L.append(f"  - {x}")
    L.append("【不许声称】")
    for x in r["never_claim"]:
        L.append(f"  - {x}")
    L.append("【被挡住时怎么办】")
    for ln in r["when_blocked"].splitlines():
        L.append(f"  {ln}")
    L.append("【你的交付必须含】")
    for x in r["output"]:
        L.append(f"  - {x}")

    L.append(SCOPE_MARKER)
    if scope:
        L.append("只许改这些路径（用 git diff --name-only 逐条比对，越界即不合格）：")
        for p in scope:
            L.append(f"  - {p}")
    else:
        L.append("**本轮不许改任何文件**（只读角色）。")
    L.append("越界的判定：不是「提醒一下」，是直接判本轮不合格、要求回退。")

    if done:
        L.append("=== 完成判据（缺证据算未完成） ===")
        for d in done:
            L.append(f"  - {d}")

    # 保险：确保没有连续空行（万一根角色文本里混进来）
    return re.sub(r"\n{3,}", "\n", "\n".join(L))


def cmd_single(a) -> int:
    scope = [s.strip() for s in a.scope.split(",") if s.strip()] if a.scope else []
    done = [s.strip() for s in a.done.split("|") if s.strip()] if a.done else []
    extra = [s.strip() for s in a.forbid.split("|") if s.strip()] if a.forbid else []

    if not done:
        print("[警告] 没给 --done，完成判据为空 —— 缺它无法判定完成。\n", file=sys.stderr)

    print(render_identity(a.role, scope, done, extra))
    print("--- 以上是身份块 ---")
    print("用法：把 --- 之前的内容原样放到派单正文最前面，不要加空行。")
    print("⚠️ 身份块内部没有空行是刻意的：parse_tasks 按 \\n\\n 切块，"
          "有空行会把一份派单切成多片。")
    print("实测：r3-tasks.txt 全文 29 行没有一句身份声明 → DSH 直接自己动手改代码。")
    return 0


def cmd_team(a) -> int:
    """
    生成多角色表。每个 --spec 是 "name:path"，一个 agent 一个作用域。
    --gate 是 "evaluator:a,b" 表示 evaluator 依赖 a 和 b 完成。
    """
    members = []
    for spec in a.spec:
        if ":" not in spec:
            fail(2, f"格式错：{spec!r}", "应为 name:path，例 ui-flow:View/X.ui")
        name, path = spec.split(":", 1)
        members.append((name.strip(), path.strip()))

    if not members:
        fail(2, "至少要一个 --spec")

    # 作用域不许重叠（重叠 = 两个人写同一个文件 = 后写覆盖前写）
    paths = [p for _, p in members]
    for i, p1 in enumerate(paths):
        for p2 in paths[i + 1:]:
            if p1 == p2 or p1.startswith(p2.rstrip("/") + "/") or p2.startswith(p1.rstrip("/") + "/"):
                fail(2, f"写作用域重叠：{p1} ↔ {p2}",
                     "重叠会导致后写覆盖前写，且冲突无法检测。",
                     "一个文件只能有一个 owner。")

    gates: dict[str, list[str]] = {}
    if a.gate:
        for g in a.gate.split("|"):
            if ":" not in g:
                fail(2, f"--gate 格式错：{g!r}", "应为 name:a,b")
            who, deps = g.split(":", 1)
            gates[who.strip()] = [d.strip() for d in deps.split(",") if d.strip()]

    L: list[str] = []
    L.append("=== 零、你的身份（你是负责人，不是实现者）===")
    L.append("**你是这个节点的负责人（owner）。你不亲自改代码。**")
    L.append("【你必须做的】")
    L.append("  - 把下面的任务派给对应子代理（用 subagent 工具），一个子代理一个写作用域")
    L.append("  - 子代理交活后审核它的证据，不合格就退回重做")
    L.append("  - 汇总时逐条列出证据，不许把子代理的话转述成「已完成」")
    L.append("【你绝对不许做的（做了即本轮不合格）】")
    L.append("  - 自己动手改 writeScopes 里的任何文件 —— 那是子代理的活")
    L.append("  - 因为「子代理太慢/说不清」就自己上手")
    L.append("  - 把子代理的产物当成自己的直接交，跳过审核")
    L.append("如果你发现自己想改代码，停下来，改成给子代理下指令。")
    L.append(SCOPE_MARKER)
    L.append("| 子代理 | owner | 写作用域（只许改这些） | 依赖 |")
    L.append("|---|---|---|---|")
    for name, path in members:
        dep = ",".join(gates.get(name, [])) or "-"
        L.append(f"| {name} | {name} | {path} | {dep} |")
    L.append("【规则】")
    L.append("  - 每个子代理只许改自己那一格，改别人的 = 不合格")
    L.append("  - 有依赖的必须等依赖 completed 才能开始")
    L.append("  - 作用域不许重叠（重叠会导致后写覆盖前写）")

    if a.done:
        L.append("=== 完成判据（缺证据算未完成） ===")
        for d in [s.strip() for s in a.done.split("|") if s.strip()]:
            L.append(f"  - {d}")

    text = re.sub(r"\n{3,}", "\n", "\n".join(L))
    print(text)
    print("--- 以上是负责人身份块 ---")
    print("用法：把 --- 之前的内容原样放到派单正文最前面，不要加空行。")
    print("⚠️ 块内无空行是刻意的：parse_tasks 按 \\n\\n 切块，有空行会切成多片。")
    print(f"实测依据：会话 SESSION-C 用 ownerName+writeScopes 跑了多个子代理全部 completed；")
    print("        会话 SESSION-B 的 agentTeam.tasks = []，全程单 agent 自己改。")
    return 0


def cmd_check(a) -> int:
    """校验一份派单是否含身份块与作用域。"""
    p = Path(a.tasks)
    if not p.is_file():
        fail(2, f"不存在：{p}")

    txt = p.read_text(encoding="utf-8-sig")
    problems = []

    # ① 身份块必须在前面
    idx = txt.find(IDENTITY_MARKER)
    if idx < 0:
        # 宽松些：任何"你是..."的强声明
        m = re.search(r"(你是[^\n]{2,30}(?:工程师|设计师|审查员|评估员|负责人))", txt)
        if m:
            idx = m.start()
            problems.append(f"身份声明用的是「{m.group(1)}」，建议用标准块 {IDENTITY_MARKER!r}")
        else:
            problems.append("**没有任何身份声明** —— 这是 DSH 自己动手的直接原因")
    if idx >= 0 and idx > IDENTITY_MUST_BE_WITHIN:
        problems.append(f"身份块在第 {idx} 字符处（要求 ≤{IDENTITY_MUST_BE_WITHIN}）—— "
                        f"放太后面等于没写，先看到的会是任务本身")

    # ② 作用域标记
    if SCOPE_MARKER not in txt and "writeScopes" not in txt and "只许改" not in txt:
        problems.append("**没有写作用域声明** —— 无法判定越界")

    # ③ 有没有"不许"但位置太靠后
    forbids = [m.start() for m in re.finditer(r"不许|禁止|不得", txt)]
    if forbids:
        first = min(forbids)
        if first > len(txt) * 0.6:
            problems.append(f"第一条「不许」在第 {first}/{len(txt)} 字符（{first*100//len(txt)}%）—— "
                            f"禁令写在末尾，先看到的是「做什么」")

    # ④ 必填三句（沿用 guard 的口径）
    for phrase in ("先报方案", "缺证据算未完成", "不要顺着我说"):
        if phrase not in txt:
            problems.append(f"缺「{phrase}」")

    print(f"文件 {p}（{len(txt)} 字符）")
    print()
    if problems:
        print(f"✗ {len(problems)} 个缺口：")
        for x in problems:
            print(f"  - {x}")
        print()
        print("修法：")
        print("  py role_guard.py single --role engineer --scope ... --done ... > identity.txt")
        print("  然后把 identity.txt 的内容放到派单正文最前面")
        return 4

    print("✓ 身份块位置、作用域、禁令位置、必填三句 全部通过")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="角色身份与写作用域约束生成器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("single", help="单执行者身份块")
    p.add_argument("--role", default="engineer", choices=list(ROLES))
    p.add_argument("--scope", default=None, help="允许改的路径，逗号分隔")
    p.add_argument("--done", default=None, help="完成判据，| 分隔")
    p.add_argument("--forbid", default=None, help="额外禁令，| 分隔")
    p.set_defaults(fn=cmd_single)

    p = sub.add_parser("team", help="多角色表（owner + writeScopes）")
    p.add_argument("--spec", nargs="+", required=True, help="name:path 形式，可多个")
    p.add_argument("--gate", default=None, help="依赖，形如 evaluator:a,b；多个用 | 分隔")
    p.add_argument("--done", default=None, help="完成判据，| 分隔")
    p.set_defaults(fn=cmd_team)

    p = sub.add_parser("check", help="校验派单是否含身份块")
    p.add_argument("--tasks", required=True)
    p.set_defaults(fn=cmd_check)

    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
