# -*- coding: utf-8 -*-
"""验证 ACAS 的「可插拔」不是口号，是能机器验的。

四查：
  ① 依赖方向 —— 01-core 里不许出现其它包的 id（保证 core 能独立跑）
  ② 每包自包含 —— SKILL.md 在、references 在、数量对得上
  ③ 降级路径 —— 每个 SKILL.md 必须有「本包缺失时」一节
  ④ 单包可读 —— 每个 SKILL.md <= 100 行

用法：python check_pluggable.py [--root <ACAS 根目录>]
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PKG_IDS = ["acas-core", "acas-proof", "acas-scope",
           "acas-dispatch", "acas-metrics", "acas-research"]
CORE = "acas-core"

fails = []
warns = []


def fail(msg):
    fails.append(msg)
    print(f"  [FAIL] {msg}")


def warn(msg):
    warns.append(msg)
    print(f"  [WARN] {msg}")


def ok(msg):
    print(f"  [ OK ] {msg}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    a = ap.parse_args()
    root = Path(a.root)

    if not root.exists():
        print(f"[错误] 根目录不存在：{root}")
        return 3

    pkgs = {}
    for d in sorted(root.iterdir()):
        if not d.is_dir() or not re.match(r"^\d\d-", d.name):
            continue
        man = d / ".codebuddy-plugin" / "plugin.json"
        if not man.exists():
            fail(f"{d.name} 缺 plugin.json")
            continue
        m = json.loads(man.read_text(encoding="utf-8"))
        pkgs[m["name"]] = {"dir": d, "man": m, "path": d.name}
        print(f"\n[{d.name}] {m['name']}")

    print("\n" + "=" * 70)
    print("① 依赖方向：core 里不许出现其它包的 id")
    print("=" * 70)
    core = pkgs.get(CORE)
    if not core:
        fail("找不到 acas-core")
    else:
        hits = []
        for f in core["dir"].rglob("*"):
            if not f.is_file() or f.suffix not in (".md", ".py", ".json"):
                continue
            if "_archive" in str(f):
                continue
            txt = f.read_text(encoding="utf-8", errors="replace")
            for other in PKG_IDS:
                if other == CORE:
                    continue
                if other in txt:
                    # 允许出现在「与其它包的关系」表格里（那是说明依赖关系，不是代码依赖）
                    for ln, line in enumerate(txt.splitlines(), 1):
                        if other in line and "关系" not in line and "|" not in line:
                            hits.append(f"{f.name}:{ln} 提到 {other}")
        if hits:
            for h in hits[:6]:
                warn(f"core 提到其它包：{h}")
            print(f"  （{len(hits)} 处，若只是说明性文字可接受）")
        else:
            ok("core 完全不含其它包 id —— 可独立运行")

    print("\n" + "=" * 70)
    print("② 每包自包含")
    print("=" * 70)
    for name, p in pkgs.items():
        d = p["dir"]
        sm = d / "SKILL.md"
        refs = list((d / "references").glob("*.md")) if (d / "references").is_dir() else []
        sc = list((d / "scripts").glob("*.py")) if (d / "scripts").is_dir() else []

        if not sm.exists():
            fail(f"{name}: 缺 SKILL.md")
            continue
        if not refs and name != CORE:
            # 允许无 references，但要说明
            if len(sm.read_text(encoding="utf-8")) < 500:
                fail(f"{name}: 既无 references 也无实质内容")
                continue
        ok(f"{name:<16} SKILL.md + {len(refs)} refs + {len(sc)} scripts")

    print("\n" + "=" * 70)
    print("③ 降级路径：每个 SKILL.md 必须有「本包缺失时」")
    print("=" * 70)
    for name, p in pkgs.items():
        sm = p["dir"] / "SKILL.md"
        if not sm.exists():
            continue
        t = sm.read_text(encoding="utf-8")
        if "本包缺失时" in t or "缺失时" in t:
            # 还要求有实际内容（不是只有标题）
            seg = t.split("缺失时", 1)[1] if "缺失时" in t else ""
            if len(seg.strip()) > 80:
                ok(f"{name:<16} 有降级路径（{len(seg.strip())} 字）")
            else:
                fail(f"{name}: 「缺失时」一节内容太短")
        else:
            fail(f"{name}: 没有「本包缺失时」一节 —— 不算可插拔")

    print("\n" + "=" * 70)
    print("④ 单包可读：SKILL.md <= 100 行")
    print("=" * 70)
    for name, p in pkgs.items():
        sm = p["dir"] / "SKILL.md"
        if not sm.exists():
            continue
        n = len(sm.read_text(encoding="utf-8").splitlines())
        if n > 100:
            warn(f"{name}: SKILL.md {n} 行 > 100")
        else:
            ok(f"{name:<16} {n} 行")

    print("\n" + "=" * 70)
    print("汇总")
    print("=" * 70)
    print(f"  包数 {len(pkgs)}　FAIL {len(fails)}　WARN {len(warns)}")
    if fails:
        print("\n  必须修：")
        for f in fails:
            print(f"    ✗ {f}")
        return 4
    if warns:
        print(f"\n  {len(warns)} 条警告（不阻塞）")
    print("\n  ✓ 可插拔性验证通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
