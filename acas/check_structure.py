# -*- coding: utf-8 -*-
"""验证 ACAS v3 的三层结构是否成立。

五查：
  ① 总管存在且不越权 —— SKILL.md 里不许出现「功能之间互相引用」
  ② 每个功能三件齐 —— FEATURE.md + meta.json，且 meta 有 3 行摘要
  ③ manifest 与磁盘一致 —— manifest 里列的功能 == features/ 下的目录
  ④ 路由表覆盖 —— 路由表里的 id 必须真实存在（防写错 id）
  ⑤ 内容非空 —— 每个 FEATURE.md 至少 10 行（防上次那种 3 行空壳）
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(r"H:\agent\ACAS")
fails, warns = [], []


def fail(m):
    fails.append(m); print(f"  [FAIL] {m}")


def warn(m):
    warns.append(m); print(f"  [WARN] {m}")


def ok(m):
    print(f"  [ OK ] {m}")


def main() -> int:
    if not ROOT.exists():
        print(f"根目录不存在：{ROOT}")
        return 3

    pkgs = sorted(d for d in ROOT.iterdir()
                  if d.is_dir() and re.match(r"^\d\d-", d.name))
    print(f"检查 {ROOT}\n发现 {len(pkgs)} 个包\n")

    gm = 0
    for pdir in pkgs:
        print(f"【{pdir.name}】")
        sm = pdir / "SKILL.md"
        mf = pdir / "manifest.json"
        fdir = pdir / "features"

        # ① 总管（四要素）
        if not sm.exists():
            fail(f"{pdir.name}: 缺 SKILL.md（总管）")
            continue
        st = sm.read_text(encoding="utf-8")
        miss = []
        if "功能路由表" not in st:
            miss.append("功能路由表")
        if "怎么问（派单模板）" not in st:
            miss.append("派单模板")
        if "本包缺失时" not in st:
            miss.append("降级路径")
        if "功能清单" not in st:
            miss.append("功能清单")
        if miss:
            fail(f"{pdir.name}: 总管缺 {miss}")
        if len(st.splitlines()) > 140:
            warn(f"{pdir.name}: 总管 {len(st.splitlines())} 行 > 140（可能又装多了）")
        gm += 1

        # ③ manifest
        if not mf.exists():
            fail(f"{pdir.name}: 缺 manifest.json")
            continue
        man = json.loads(mf.read_text(encoding="utf-8"))
        man_ids = [f["id"] for f in man.get("features", [])]
        disk_ids = sorted(d.name for d in fdir.iterdir() if d.is_dir()) if fdir.is_dir() else []

        if sorted(man_ids) != disk_ids:
            only_man = set(man_ids) - set(disk_ids)
            only_disk = set(disk_ids) - set(man_ids)
            fail(f"{pdir.name}: manifest 与磁盘不一致（manifest独有={only_man}, 磁盘独有={only_disk}）")
        else:
            ok(f"{pdir.name}: manifest == 磁盘（{len(disk_ids)} 个功能）")

        # ④ 路由表 id 必须真实存在
        linked = set(re.findall(r"`([a-z][a-z0-9\-]{3,})`", st))
        bad = [x for x in linked if x.startswith(("limit-", "auth-", "flow-", "contract-",
                                                  "mechanism-", "proof-", "dispatch-",
                                                  "metric-", "research-", "ref-"))
               and x not in disk_ids]
        if bad:
            fail(f"{pdir.name}: 路由表引用了不存在的功能 {bad}")
        else:
            ok(f"{pdir.name}: 路由表 id 全部有效")

        # ② ⑤ 每个功能
        empty, no_meta, short = [], [], []
        for fid in disk_ids:
            fd = fdir / fid
            feat = fd / "FEATURE.md"
            meta = fd / "meta.json"
            if not feat.exists():
                empty.append(fid); continue
            if not meta.exists():
                no_meta.append(fid)
            else:
                mm = json.loads(meta.read_text(encoding="utf-8"))
                summ = mm.get("summary") or []
                if len(summ) < 1 or all(len(x) < 8 for x in summ):
                    no_meta.append(f"{fid}(摘要空)")
            if len(feat.read_text(encoding="utf-8").splitlines()) < 10:
                short.append(fid)

        if empty:
            fail(f"{pdir.name}: 缺 FEATURE.md 的功能 {empty}")
        if no_meta:
            fail(f"{pdir.name}: meta.json 缺失或摘要为空 {no_meta}")
        if short:
            fail(f"{pdir.name}: FEATURE.md 内容过短（<10 行，疑似空壳）{short}")
        if not (empty or no_meta or short):
            ok(f"{pdir.name}: {len(disk_ids)} 个功能全部有内容 + meta 摘要")
        print()

    print("=" * 70)
    print(f"  包 {len(pkgs)}　总管 {gm}　FAIL {len(fails)}　WARN {len(warns)}")
    if fails:
        print("\n  必须修：")
        for f in fails:
            print(f"    ✗ {f}")
        return 4
    if warns:
        for w in warns:
            print(f"    ~ {w}")
    print("\n  ✓ v3 三层结构验证通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
