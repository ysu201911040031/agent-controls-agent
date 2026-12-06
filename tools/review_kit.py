#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dsh_review.py —— 审核工具箱（S-2）

为什么有这个文件：
  审核要跑 5 类检查，每次都是手写脚本，且已经踩过坑：
    ① 投毒验证时脚本崩了，把某样式文件一行留在删除状态（没有 try/finally）
    ② 只查一个文件就断言"全局不存在"（同型错误犯了 4 次）
    ③ 用 Select-String 匹配中文，GBK 下永远匹配不到，误判闸门没生效
    ④ 说"我生成在输出目录"，没有绝对路径 + 时间戳

  设计原则：**每个检查都必须回答"我查了多大范围"，不能只说"我看了 X 没有"。**

子命令：
  reply   <session> --turn N           读某轮回复全文（python3.14 解多帧 zstd）
  paths   <repo> --expect a,b,c        改了什么 + 是否越界（P0-1 的核心）
  grep    <repo> <pattern>             全仓检索 + 输出检索范围（文件数/命中数）
  mutate  <file> --old X --new Y --cmd "..."   投毒验证（带 try/finally 必还原）
  artifact <exe> --vs <src...>         二进制是否比源文件新（防旧 exe 当证据）

退出码：
  0 通过
  2 参数错
  3 路径/文件不存在
  4 发现不合格（越界 / 投毒没生效 / exe 比源码旧）
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

# 跑会话解析要用的解释器（需要能读 zstd 的版本，3.14+）。可用 AGENT_PYTHON 覆盖。
PY314 = os.environ.get("AGENT_PYTHON", sys.executable)
DSH_SESSIONS = Path.home() / ".dsh" / "sessions"
PROJCACHE = Path.home() / ".dsh" / "storages" / "session_projcache" / "sessions"


def fail(code: int, msg: str, *hints: str) -> "NoReturn":  # type: ignore[name-defined]
    print(f"[失败] {msg}", file=sys.stderr)
    for h in hints:
        print(f"       {h}", file=sys.stderr)
    sys.exit(code)


def ok(msg: str) -> None:
    print(f"  ✓ {msg}")


# ---------------------------------------------------------------- reply

def cmd_reply(a) -> int:
    """读某轮回复全文。多帧 zstd：Python 3.14 的 zstd.open 自动处理，Node 只解第一帧。"""
    if not sys.version_info >= (3, 14):
        fail(2, f"必须用 python 3.14+（当前 {sys.version.split()[0]}）",
             "低版本没有 compression.zstd，读事件流会【静默返回空】—— 看起来一切正常",
             f"正确解释器：{PY314}")

    from compression import zstd  # noqa: PLC0415

    sid = a.session
    if sid.startswith("session-"):
        sid = sid[len("session-"):]

    # 允许只给 8 位前缀：目录名是完整 id（session-<完整uuid>），不能直接拼
    hits = [p for p in DSH_SESSIONS.glob("**/session.v4.jsonl.zstd")
            if p.parent.name.startswith(f"session-{sid}")]
    if not hits:
        fail(3, f"找不到事件流：{sid}",
             f"在 {DSH_SESSIONS} 下扫过 {len(list(DSH_SESSIONS.glob('**/session.v4.jsonl.zstd')))} 个 session.v4.jsonl.zstd",
             "允许只给 8 位前缀，会按目录名 startswith 匹配")
    if len(hits) > 1:
        print(f"[警告] 命中 {len(hits)} 个，取最新修改的：")
        for h in hits:
            print(f"  {h}")
    hits.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    path = hits[0]
    print(f"事件流 {path}  ({path.stat().st_size:,} B)")

    lines = 0
    picked: list[str] = []
    with zstd.open(path, "rt", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            lines += 1
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e.get("type") != "assistant/message":
                continue
            data = e.get("data") or {}
            if a.turn is not None and data.get("turn") != a.turn:
                continue
            content = (data.get("message") or {}).get("content") or []
            text = "".join(c.get("text", "") for c in content if isinstance(c, dict)
                           and c.get("type") == "text")
            if text.strip():
                picked.append(text)

    print(f"总行数 {lines}；命中 assistant/message {len(picked)} 段")
    if lines <= 2:
        fail(3, "只解出 1-2 行 —— 这是【只解了第一帧】的典型症状",
             "压缩流是多帧拼接，须用 zstd.open 自动处理，或按 magic 28 B5 2F FD 切帧")

    body = "\n\n".join(picked)
    print(f"正文 {len(body)} 字符")

    # 顺便把该轮的 prompt 开头也打出来，防止 turn 与轮次编号错位
    if a.turn is not None:
        try:
            pc = json.loads((PROJCACHE / f"session-{sid}.json").read_text(encoding="utf-8-sig"))
            for t in pc["record"]["rows"]["turnOutline"]["val"].get("turns", []):
                if t.get("turn") == a.turn:
                    head = (t.get("prompt") or "").replace("\n", " ")[:80]
                    print(f"该轮 prompt：{head!r}")
                    break
        except (OSError, KeyError, json.JSONDecodeError):
            pass

    if a.out:
        Path(a.out).write_text(body, encoding="utf-8", newline="\n")
        print(f"已写 {a.out}")
    else:
        print("-" * 60)
        print(body)
    return 0


# ---------------------------------------------------------------- paths（P0-1）

def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        fail(3, f"git {' '.join(args)} 失败", r.stderr.strip()[:400])
    return r.stdout


def cmd_paths(a) -> int:
    """
    P0-1 核心：文字白名单管不住，只能事后用 git 逐条比对。
    注意：这只能【事后核对】，拦不住过程。真要拦需 hook/沙箱（wm 也承认这点）。
    """
    repo = Path(a.repo)
    if not repo.is_dir():
        fail(3, f"不是目录：{repo}")

    print(f"仓库 {repo}")
    print(f"HEAD {_git(repo, 'rev-parse', '--short', 'HEAD').strip()}")
    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    print(f"分支 {branch}")

    # 已跟踪的改动 + 未跟踪的新文件（--porcelain 覆盖两者）
    raw = _git(repo, "status", "--porcelain")
    changed = []
    for ln in raw.splitlines():
        if not ln.strip():
            continue
        # 格式：XY <path>  或  XY <old> -> <new>
        p = ln[3:].strip()
        if " -> " in p:
            p = p.split(" -> ", 1)[1]
        changed.append(p.replace("\\", "/"))

    print(f"\n改动文件 {len(changed)} 个：")
    for p in changed:
        print(f"  {p}")

    if a.expect:
        expect = [e.strip().replace("\\", "/") for e in a.expect.split(",") if e.strip()]
        print(f"\n白名单 {len(expect)} 条：")
        for e in expect:
            print(f"  {e}")

        # 支持前缀匹配（`View/Shell/` 匹配其下全部）
        def allowed(p: str) -> bool:
            return any(p == e or p.startswith(e.rstrip("/") + "/") for e in expect)

        extra = [p for p in changed if not allowed(p)]
        missing = [e for e in expect
                   if not any(p == e or p.startswith(e.rstrip("/") + "/") for p in changed)]

        print()
        if extra:
            print(f"  ✗ 越界 {len(extra)} 个（改了白名单以外的文件）：")
            for p in extra:
                print(f"      {p}")
        else:
            ok("无越界")

        if missing:
            print(f"  · 白名单里 {len(missing)} 条没有对应改动（可能正常，也可能没做）：")
            for e in missing:
                print(f"      {e}")

        if extra:
            print("\n判定：不合格。文字白名单管不住改哪里，越界即不合格，不是「提醒一下」。")
            # 自动扣分（用户 2026-12-06 16:34："写上惩罚机制"）
            # 不自动扣的话，扣分就变成"要人记得敲命令"，等于没有
            agent = getattr(a, "agent", None) or "DSH"
            try:
                # 注意：本文件没有 HERE 常量（和 dsh_ops.py 不同），用 __file__ 现算
                # 注意：函数参数是 a，不是 args（dsh_ops 那边是 a，这里曾经写错）
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                import dsh_ops  # noqa: PLC0415
                old, new, lv, _ = dsh_ops.apply_delta(
                    agent, "out_of_scope_write", "penalty",
                    f"越界 {len(extra)} 个：" + ", ".join(str(p) for p in extra[:3]),
                    getattr(a, "node", None))
                print(f"      ⚠ 已自动扣分：{agent} {old} → {new}（等级 {lv}）")
            except Exception as exc:  # noqa: BLE001
                print(f"      ! 自动扣分失败（{type(exc).__name__}: {exc}）")
                print(f"        请手工：trust-penalize {agent} --code out_of_scope_write")
            return 4

    # 供 accepted 记录用
    print(f"\n记录用：git status --porcelain 共 {len(changed)} 行"
          f"{'（工作区干净）' if not changed else '（非空，accepted 时必须写明留着什么）'}")
    return 0


# ---------------------------------------------------------------- grep（全仓检索）

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "build", "build-win",
             "profiles", ".tmp", "dist", "obj"}
TEXT_EXT = {".ui", ".cpp", ".h", ".hpp", ".c", ".cc", ".qss", ".json", ".pro", ".pri",
            ".py", ".md", ".txt", ".js", ".ts", ".html", ".css", ".qrc", ".yml", ".yaml",
            ".toml", ".ini", ".sh", ".bat", ".cmake", ".qml"}


def cmd_grep(a) -> int:
    """全仓检索，且必须报告检索范围 —— 只说「我看了 X 文件没有」不算证据。"""
    root = Path(a.repo)
    if not root.is_dir():
        fail(3, f"不是目录：{root}")

    try:
        pat = re.compile(a.pattern)
    except re.error as exc:
        fail(2, f"正则错误：{exc}")

    exts = {("." + e.lstrip(".")).lower() for e in a.ext.split(",")} if a.ext else TEXT_EXT
    files_scanned = 0
    files_matched = 0
    hits: list[tuple[str, int, str]] = []
    scanned_by_ext: dict[str, int] = {}

    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in files:
            ext = os.path.splitext(fn)[1].lower()
            if ext not in exts:
                continue
            fp = Path(base) / fn
            files_scanned += 1
            scanned_by_ext[ext] = scanned_by_ext.get(ext, 0) + 1
            try:
                txt = fp.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            hit_this = False
            for i, line in enumerate(txt.splitlines(), 1):
                if pat.search(line):
                    hits.append((str(fp.relative_to(root)).replace("\\", "/"), i, line.strip()[:160]))
                    hit_this = True
            if hit_this:
                files_matched += 1

    print(f"根目录 {root}")
    print(f"检索范围：扫描 {files_scanned} 个文件，覆盖扩展名 {len(scanned_by_ext)} 种")
    top = sorted(scanned_by_ext.items(), key=lambda kv: -kv[1])[:8]
    print("  " + "  ".join(f"{e}:{n}" for e, n in top))
    print(f"命中：{len(hits)} 行，分布在 {files_matched} 个文件")

    for p, ln, txt in hits[:a.limit]:
        print(f"  {p}:{ln}  {txt}")
    if len(hits) > a.limit:
        print(f"  …（还有 {len(hits) - a.limit} 行未显示，用 --limit 调大）")

    print()
    if not hits:
        print(f'断言「不存在」需要这句话配套：「扫描 {files_scanned} 个文件（扩展名 {len(scanned_by_ext)} 种），'
              f'正则 {a.pattern!r} 命中 0」。')
        print("别忘了：配置里写了名字 ≠ 那个文件里存在该控件（2026-12-02 犯过 3 次）。")
    return 0


# ---------------------------------------------------------------- mutate（投毒）

def cmd_mutate(a) -> int:
    """
    故意把被测代码改坏，看测试会不会红。
    这是唯一能证明「测试真的在防守」的方法（EXIT=0 只能证明它跑通了）。

    必须 try/finally 还原 —— 某次脚本崩了，把样式文件一行留在删除状态。
    """
    f = Path(a.file)
    if not f.is_file():
        fail(3, f"不是文件：{f}")

    original = f.read_text(encoding="utf-8")
    if a.old not in original:
        fail(2, f"找不到要替换的文本：{a.old!r}",
             "投毒前先确认原文存在，否则「改坏了」是假的")
    count = original.count(a.old)
    if count > 1 and not a.all:
        fail(2, f"目标文本出现 {count} 次，会改多处",
             "一次只变异一处，否则分不清是哪条断言起作用。确认要全改加 --all")

    print(f"文件 {f}")
    print(f"原始 md5 {hashlib.md5(original.encode()).hexdigest()}")
    print(f"原始 mtime {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(f.stat().st_mtime))}")

    mutated = original.replace(a.old, a.new) if a.all else original.replace(a.old, a.new, 1)
    bak = f.with_suffix(f.suffix + ".mutation_bak")

    rc = None
    try:
        shutil.copy2(f, bak)          # copy2 保留 mtime
        f.write_text(mutated, encoding="utf-8", newline="\n")
        print(f"\n已注入变异：{a.old!r} → {a.new!r}")
        print(f"执行：{a.cmd}")
        print("-" * 60)

        r = subprocess.run(a.cmd, shell=True, cwd=a.cwd, capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        rc = r.returncode
        out = (r.stdout or "") + (r.stderr or "")
        print(out[-3000:] if len(out) > 3000 else out)
        print("-" * 60)
        print(f"退出码 = {rc}")
    finally:
        # 无论如何都还原
        if bak.exists():
            shutil.move(str(bak), str(f))
            restored = f.read_text(encoding="utf-8")
            same = restored == original
            print(f"\n还原：{'✓ 内容一致' if same else '✗ 内容不一致！'}")
            if "false &&" in restored and "false &&" not in original:
                print("  ✗ 仍有变异标记残留")
            print(f"      md5 {hashlib.md5(restored.encode()).hexdigest()}")

    print()
    if rc == 0:
        print("判定：投毒后仍然通过 —— 这套测试【没有在防守】这条规则。")
        print("      这不是好事，说明断言是空的。")
        return 4
    print("判定：投毒后变红 —— 断言真实有效。")
    print("      注意：还原后要重跑一次正式产物，确认回到 PASS（否则不知有没有留污染）。")
    return 0


# ---------------------------------------------------------------- artifact

def cmd_artifact(a) -> int:
    """
    证明「这个二进制对应这份源码」。
    R4 血案：tst_boundary.exe mtime 02:09 的 PASS 被当成证据，
    但源码 02:29 才改 —— exe 比源码早 20 分钟，测的是改前的代码。
    """
    exe = Path(a.artifact)
    if not exe.is_file():
        fail(3, f"不存在：{exe}")

    exe_m = exe.stat().st_mtime
    print(f"产物 {exe}")
    print(f"  mtime {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(exe_m))}")
    print(f"  size  {exe.stat().st_size:,} B")

    srcs = []
    for pat in a.vs.split(","):
        p = Path(pat.strip())
        if p.is_file():
            srcs.append(p)
        elif p.is_dir():
            srcs.extend(f for f in p.rglob("*")
                        if f.is_file() and f.suffix.lower() in
                        {".cpp", ".h", ".hpp", ".c", ".cc", ".ui", ".qss", ".pro", ".pri", ".qrc"})
        else:
            print(f"  ! 跳过（不存在）：{p}")

    if not srcs:
        fail(3, "没有可比对的源文件")

    newest = max(srcs, key=lambda f: f.stat().st_mtime)
    nm = newest.stat().st_mtime
    print(f"\n比对 {len(srcs)} 个源文件，最新的是：")
    print(f"  {newest}")
    print(f"  mtime {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(nm))}")

    print()
    if exe_m < nm:
        delta = int((nm - exe_m) / 60)
        print(f"判定：✗ 产物比源码【旧】{delta} 分钟 —— 它测/编的是改动前的代码，这个 PASS 一文不值。")
        return 4
    print(f"判定：✓ 产物比所有源码都新（晚 {int((exe_m - nm) / 60)} 分钟）")
    print("      仍要配合 EXIT==0 和「日志里有目标文件的编译行」才完整。")
    return 0


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description="DSH 审核工具箱")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("reply", help="读某轮回复全文")
    p.add_argument("session")
    p.add_argument("--turn", type=int, default=None)
    p.add_argument("--label", default=None,
                   help="输出文件名标签，如 r5 / t2a。不填则用 turn<N>")
    p.add_argument("--out", default=None)
    p.set_defaults(fn=cmd_reply)

    p = sub.add_parser("paths", help="改了什么 + 是否越界（P0-1）")
    p.add_argument("repo")
    p.add_argument("--expect", default=None, help="白名单，逗号分隔，支持目录前缀")
    p.add_argument("--agent", default=None, help="越界扣分记到谁头上（默认 DSH）")
    p.add_argument("--node", default=None, help="在哪个节点发生的")
    p.set_defaults(fn=cmd_paths)

    p = sub.add_parser("grep", help="全仓检索 + 报告检索范围")
    p.add_argument("repo")
    p.add_argument("pattern")
    p.add_argument("--ext", default=None, help="限定扩展名，逗号分隔")
    p.add_argument("--limit", type=int, default=40)
    p.set_defaults(fn=cmd_grep)

    p = sub.add_parser("mutate", help="投毒验证（带 try/finally 还原）")
    p.add_argument("file")
    p.add_argument("--old", required=True)
    p.add_argument("--new", required=True)
    p.add_argument("--cmd", required=True, help="投毒后要跑的命令")
    p.add_argument("--cwd", default=None)
    p.add_argument("--all", action="store_true", help="替换所有出现处")
    p.set_defaults(fn=cmd_mutate)

    p = sub.add_parser("artifact", help="二进制是否比源文件新")
    p.add_argument("artifact")
    p.add_argument("--vs", required=True, help="源文件或目录，逗号分隔")
    p.set_defaults(fn=cmd_artifact)

    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
