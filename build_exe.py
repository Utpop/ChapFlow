# -*- coding: utf-8 -*-
"""ChapFlow 打包脚本：生成 dist\\ChapFlow.exe（单文件，无控制台窗口）。

    py -3 build_exe.py            # 打包 + 自检
    py -3 build_exe.py --spec     # 只重新生成 ChapFlow.spec（不打包）

为什么不再用 build_exe.bat 直接调 PyInstaller：单文件 exe 的**自解包目录**必须是
一个与权限、杀软策略都无关的固定位置（见下面的 RUNTIME_TMPDIR），这只能用
.spec 里的 runtime_tmpdir 表达；命令行 --runtime-tmpdir 也能给，但 .spec 是入库的、
可审阅、可回归的东西，命令行参数容易在某次手打时丢掉。
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP_NAME = "ChapFlow"


# 单文件模式的自解包目录（PyInstaller 的 runtime_tmpdir）。
#
# **别改回 None**。默认取 %TEMP%，这里有两个独立的坑，任一个都能让引导器在
# Python 解释器启动之前弹出 "Could not create temporary directory!" —— 那时既没有
# traceback 也没有日志，用户只看到「双击没反应」：
#
#   1. %TEMP% 的值随进程权限变：管理员身份下会指到 C:\WINDOWS\TEMP，那个目录
#      允许普通用户建目录、却不允许删除，引导器管理不了自己的解包目录。
#   2. 火绒（sysdiag.sys）对「向 Temp 目录写 PE」有独立 HIPS 规则，即使 %TEMP%
#      完全可写，解包 exe 也可能被拦。这条规则不进 Defender 事件日志、也没有
#      可见开关，排查成本极高。
#
# 所以固定到 %LOCALAPPDATA% 下的一个单层目录：与权限无关、不在 Temp 下、
# 每个程序一个独立名字。写 %LOCALAPPDATA% 而不是绝对路径，是因为引导器会
# 调 ExpandEnvironmentStringsW 展开它，同一个 exe 换机器 / 换账号也能用。
#
# **必须是单层**：引导器用 CreateDirectory 建解包目录，不是 CreateDirectoryRecursive。
# 父目录不存在时它会报 "failed to create runtime-tmpdir path … CreateDirectory:
# The system cannot find the path specified." 然后同样弹窗退出。所以不能写成
# %LOCALAPPDATA%\ChapFlow\runtime —— 那要求 %LOCALAPPDATA%\ChapFlow 已经存在
# （FileCat 能这么写，是因为它自己的配置目录先建好了；新装的机器上一样会挂）。
#
# 同一套结论在 FileCat 项目里已经验证过（那边是 RUNTIME_TMPDIR +
# verify/runtime_tmpdir_smoke.py 回归闸门），这里是同源做法。
RUNTIME_TMPDIR = r"%LOCALAPPDATA%\ChapFlow-runtime"


SPEC_TEMPLATE = '''# -*- mode: python ; coding: utf-8 -*-
# 由 build_exe.py 生成（每次打包都会覆盖），不要手改。
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = ['PySide6.QtSvg']
hiddenimports += collect_submodules('ui')


a = Analysis(
    ['src/chapflow_gui.py'],
    pathex=['src'],
    binaries=[],
    datas=[('assets', 'assets')],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'pytest'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='ChapFlow',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    # 固定自解包目录，别用系统默认的 %TEMP%（原因见 build_exe.py 的
    # RUNTIME_TMPDIR 注释：权限会改 %TEMP% 的值，火绒还会拦「向 Temp 写 PE」）
    runtime_tmpdir=@TMPDIR@,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='assets/version_info.txt',
    icon=['assets/chapflow.ico'],
)
'''


def write_spec(path: str = "") -> str:
    """生成 ChapFlow.spec（占位符替换成 RUNTIME_TMPDIR 的字面量）"""
    path = path or os.path.join(HERE, APP_NAME + ".spec")
    text = SPEC_TEMPLATE.replace("@TMPDIR@", repr(RUNTIME_TMPDIR))
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def build() -> int:
    spec = write_spec()
    print("[build] 已生成 %s（runtime_tmpdir=%s）" % (os.path.basename(spec), RUNTIME_TMPDIR))
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", spec]
    print("[build] " + " ".join(cmd))
    rc = subprocess.call(cmd, cwd=HERE)
    if rc:
        print("[build] 打包失败，退出码 %d" % rc)
        return rc
    exe = os.path.join(HERE, "dist", APP_NAME + ".exe")
    if not os.path.isfile(exe):
        print("[build] 没找到产物：%s" % exe)
        return 1
    size = os.path.getsize(exe) / 1048576
    print("[build] 产物：%s（%.1f MB）" % (exe, size))
    return verify(exe)


def verify(exe: str) -> int:
    """自检：资源随包分发 + 单文件引导器能解包 + 窗口能起来。

    为什么要在**别的目录**里跑：开发用的工作区目录可能带 "Low Mandatory Level"
    完整性标签（沙箱常见）。exe 放在那里时子进程继承低完整性级别，连
    %LOCALAPPDATA% 都写不了，引导器会报 CreateDirectory: Access is denied ——
    那是环境问题，不是产物问题，但会让每次打包都「自检失败」。
    所以复制到系统临时目录下的一个普通子目录里跑，验证的才是用户真实场景。

    注意：**不要**用 TEMP=<某路径> 去「绕过」解包失败。exe 现在有固定的
    runtime_tmpdir，本来就不该依赖 %TEMP%；保持系统默认值，失败即真失败。
    """
    import shutil
    import tempfile

    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    box = tempfile.mkdtemp(prefix="chapflow-verify-")
    target = os.path.join(box, os.path.basename(exe))
    try:
        shutil.copy2(exe, target)
        print("[build] 自检 --selftest（在 %s）…" % box)
        rc = subprocess.call([target, "--selftest"], env=env, cwd=box)
        if rc:
            print("[build] 自检失败（退出码 %d）。若弹窗提示 Could not create "
                  "temporary directory!，说明 runtime_tmpdir 没生效；"
                  "若提示 Access is denied，则是当前目录的完整性标签问题。" % rc)
            return rc
        return 0
    finally:
        shutil.rmtree(box, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ChapFlow 打包")
    ap.add_argument("--spec", action="store_true", help="只生成 .spec，不打包")
    args = ap.parse_args(argv)
    if args.spec:
        print("[build] 已生成 %s" % write_spec())
        return 0
    return build()


if __name__ == "__main__":
    sys.exit(main())