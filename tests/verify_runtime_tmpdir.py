# -*- coding: utf-8 -*-
r"""tests/verify_runtime_tmpdir.py —— 单文件 exe 的自解包目录必须是「低完整性可写」的位置。

真实根因（2026-12-05 实验定死，见 build_exe.py 的 RUNTIME_TMPDIR 注释）：
Windows 的强制完整性控制（MIC）禁止低完整性进程往中等完整性目录写。用户的 exe
常放在 %USERPROFILE%\Downloads，该目录带

    Mandatory Label\Low Mandatory Level:(OI)(CI)(NW)

进程从那里启动就继承低完整性，于是在 %LOCALAPPDATA%（无 Low 标签）里
CreateDirectory 一律被拒绝，引导器只吐一句通用文案

    Could not create temporary directory!

这句在 Python 解释器启动之前打印，没有 traceback、没有日志。
以管理员启动是 High IL，能往下写 → 「提权一次就好」，退回普通权限又坏。

所以解包目录必须落在 %USERPROFILE%\AppData\LocalLow —— 出厂即带 Low 标签 +
(NW)，低/中/高完整性都能写。

本脚本守五条：
  1. 定义了 RUNTIME_TMPDIR，且指向 LocalLow；
  2. 不是 %TEMP% / %TMP%（那个值随权限漂，管理员下变成 C:\WINDOWS\TEMP）；
  3. 用 %VAR% 写法（引导器 ExpandEnvironmentStringsW 展开，换机器/账号可用）；
  4. 生成的 .spec 里 runtime_tmpdir 用的就是它，不是 None；
  5. 不是裸 %USERPROFILE% 或 %LOCALAPPDATA%（那两个没有 Low 标签，低完整性写不进）。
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

    up = tmpdir.upper().replace("/", "\\")

    # 1. 必须落在 LocalLow：这是 Windows 专门给低完整性进程的目录，
    #    出厂就带 Low 标签 + (NW)，低/中/高完整性三档都能写。
    check("LOCALLOW" in up,
          "落在 %%USERPROFILE%%\\AppData\\LocalLow（低完整性可写）：%s" % tmpdir)

    # 2. 不能是 %TEMP% / %TMP%：值随权限漂，管理员下变成不可删的 C:\WINDOWS\TEMP。
    check("%TEMP%" not in up and "%TMP%" not in up,
          "不依赖 %%TEMP%%（它会随权限变到 C:\\WINDOWS\\TEMP）：%s" % tmpdir)

    # 3. 用环境变量，不写死绝对路径。
    check(":" not in tmpdir,
          "用环境变量而不是绝对路径（引导器会展开，换机器/账号可用）：%s" % tmpdir)

    # 4. 不能是裸的 %USERPROFILE% 或 %LOCALAPPDATA%：那两个没有 Low 标签，
    #    低完整性进程写不进去 —— 正是本 bug 的伪装形态，必须挡住。
    stripped = up.strip("\\")
    for bare in ("%USERPROFILE%", "%LOCALAPPDATA%", "%APPDATA%"):
        check(stripped != bare,
              "不是裸的 %s（它没有 Low 标签，低完整性写不进）：%s" % (bare, tmpdir))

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
            check("LocalLow" in value,
                  ".spec 里指向 LocalLow：%s" % value)
    else:
        print("  ..   还没有 ChapFlow.spec（没打过包），跳过此项")


main()
print()
print("全部通过" if not FAILS else ("失败 %d 项" % len(FAILS)))
sys.exit(1 if FAILS else 0)
