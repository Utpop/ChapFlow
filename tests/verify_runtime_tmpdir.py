# -*- coding: utf-8 -*-
r"""tests/verify_runtime_tmpdir.py —— 单文件 exe 的自解包目录必须固定。

背景：PyInstaller 默认把自身解包到 %TEMP%。有两个独立的坑，任一个都会让
引导器在 Python 解释器启动之前弹出 "Could not create temporary directory!"
（那时没有 traceback、没有日志，用户只看到「双击没反应」）：

  1. %TEMP% 的值随进程权限变。管理员身份下会指到 C:\WINDOWS\TEMP ——
     那个目录允许普通用户建目录、却不允许删除，引导器管理不了自己的解包目录。
  2. 火绒（sysdiag.sys）对「向 Temp 目录写 PE」有独立 HIPS 规则。即使 %TEMP%
     完全可写，解包 exe 也可能被拦。这条规则不进 Defender 事件日志、也没有
     可见开关，排查成本极高（FileCat 项目已经踩过，见那边的 RUNTIME_TMPDIR）。

本脚本守四条：
  1. build_exe.py 定义了 RUNTIME_TMPDIR，指向 %LOCALAPPDATA% 下，且不是 %TEMP%；
  2. 它不落在任何 Temp 目录下（火绒规则针对的就是向 Temp 写 PE）；
  3. 生成的 ChapFlow.spec 里 runtime_tmpdir 用的是它，不是 None；
  4. 用 %VAR% 写法而不是绝对路径 —— 引导器会 ExpandEnvironmentStringsW 展开，
     换机器 / 换账号也能用。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

FAILS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def main():
    import build_exe as B

    print("== 1. RUNTIME_TMPDIR 常量 ==")
    tmpdir = getattr(B, "RUNTIME_TMPDIR", None)
    check(bool(tmpdir), "定义了 RUNTIME_TMPDIR：%r" % (tmpdir,))
    if not tmpdir:
        return
    up = tmpdir.upper()
    check("LOCALAPPDATA" in up, "指向 %%LOCALAPPDATA%% 下（当前用户可读写）：%s" % tmpdir)
    check("%TEMP%" not in up and "%TMP%" not in up,
          "不依赖 %%TEMP%%（它会随权限变到 C:\\WINDOWS\\TEMP）：%s" % tmpdir)
    check("\\TEMP" not in up.rstrip("\\") and not up.rstrip("\\").endswith("TEMP"),
          "不落在 Temp 目录下（火绒会对向 Temp 写 exe 拦截）：%s" % tmpdir)
    check(":" not in tmpdir,
          "用环境变量而不是绝对路径（引导器会展开，换机器/账号也能用）：%s" % tmpdir)
    # 引导器用 CreateDirectory 而不是递归建目录：父目录不存在时会报
    # "failed to create runtime-tmpdir path … The system cannot find the path
    # specified." 然后弹窗退出。所以解包目录必须**直接**挂在 LOCALAPPDATA 下，
    # 不能是 %LOCALAPPDATA%\ChapFlow\runtime 这种两层的写法。
    # 引导器用 CreateDirectory 而不递归：父目录必须已存在。
    # 唯一「一定存在 + 一定可写 + 不在 Temp 下」的目录就是 %LOCALAPPDATA% 本身。
    rel = tmpdir.upper().replace("%LOCALAPPDATA%", "").strip("\\")
    check(rel == "",
          "就是 %%LOCALAPPDATA%% 本身（唯一保证存在且可写、又不在 Temp 下的目录）：%s" % tmpdir)

    print("== 2. spec 里确实是这个值 ==")
    src = open(os.path.join(ROOT, "build_exe.py"), encoding="utf-8").read().replace("\r\n", "\n")
    check("runtime_tmpdir=@TMPDIR@" in src,
          "spec 模板用 @TMPDIR@ 占位（而不是写死 None）")
    check('("@TMPDIR@", RUNTIME_TMPDIR)' in src or 'replace("@TMPDIR@"' in src,
          "占位符被替换成 RUNTIME_TMPDIR")
    check("runtime_tmpdir=None" not in src, "模板里没有残留 runtime_tmpdir=None")

    spec = os.path.join(ROOT, "ChapFlow.spec")
    if os.path.isfile(spec):
        text = open(spec, encoding="utf-8").read()
        m = re.search(r"runtime_tmpdir=(.+?),?\s*$", text, re.M)
        check(m is not None, "已生成的 .spec 带 runtime_tmpdir")
        if m:
            value = m.group(1).strip().rstrip(",")
            check(value != "None", ".spec 里不是 None：%s" % value)
            check("LOCALAPPDATA" in value.upper(), ".spec 里指向 %%LOCALAPPDATA%%：%s" % value)
    else:
        print("  ..   还没有 ChapFlow.spec（没打过包），跳过此项")


main()
print()
print("全部通过" if not FAILS else ("失败 %d 项" % len(FAILS)))
sys.exit(1 if FAILS else 0)
