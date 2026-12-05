# -*- coding: utf-8 -*-
"""ChapFlow 打包脚本：生成 dist\\ChapFlow.exe（单文件，无控制台窗口）。

    py -3 build_exe.py            # 打包 + 自检
    py -3 build_exe.py --spec     # 只重新生成 ChapFlow.spec（不打包）

发布形态只有一种：**单个 exe**。不做目录模式。

为什么用脚本生成 .spec 而不是直接调 PyInstaller：单文件 exe 的自解包目录必须是
一个与权限、杀软策略都无关的固定位置（见 RUNTIME_TMPDIR），这只能写在 .spec 里；
.spec 入库可审阅、可回归，命令行参数容易在某次手打时丢掉。
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_NAME = "ChapFlow"


# 单文件模式的自解包目录（PyInstaller 的 runtime_tmpdir）。
#
# **别改回 None**。默认取 %TEMP%，这里有两个独立的坑，任一个都能让引导器在
# Python 解释器启动之前弹出 "Could not create temporary directory!" —— 那时既没有
# traceback 也没有日志，用户只看到「双击没反应」：
#
#   1. 火绒（sysdiag.sys）对「向 Temp 目录写 PE」有独立 HIPS 规则。即使 %TEMP%
#      完全可写，解包 exe 也可能被拦。这条规则不进 Defender 事件日志、也没有
#      可见开关，排查成本极高。
#   2. %TEMP% 的值随进程权限变：管理员身份下会指到 C:\WINDOWS\TEMP，那个目录
#      允许普通用户建目录、却不允许删除，引导器管理不了自己的解包目录。
#
# **真正的根因（2026-12-05 用实验定死）**：不是火绒，是**完整性级别**。
#
# Windows 的强制完整性控制（MIC）规定「低完整性进程不能往中等完整性的目录写」。
# 用户的 exe 放在 %USERPROFILE%\Downloads，而 Downloads 带
#   Mandatory Label\Low Mandatory Level:(OI)(CI)(NW)
# 标签，进程从那里启动时**继承低完整性级别**，于是它在 %LOCALAPPDATA%
# （中等完整性、没有 Low 标签）里 CreateDirectory 一律被拒 —— 引导器报的正是
# 那句通用文案 "Could not create temporary directory!"，在解释器启动前，没有
# traceback、没有日志。以管理员启动是 High IL，能往下写，所以「提权一次就好」，
# 再退回普通权限又坏 —— 用户观察到的现象与此完全一致。
#
# 实测（同一份 exe 字节，只换存放目录）：
#   Desktop (无标签 = Medium)            → rc=0   OK
#   Downloads (Low Mandatory Level)      → rc=-1  Could not create temporary directory!
#
# **修法**：解包目录必须落在**低完整性也能写**的位置，也就是
# %USERPROFILE%\AppData\LocalLow —— Windows 用户配置里专门给低完整性进程用的
# 目录，出厂即带 Low 标签 + (NW)，所以低完整性进程能写、中等/高完整性进程
# 也能写（完整性只禁「往上写」，不禁「往下写」）。三个级别通吃。
#
# 实测三种宿主目录均可正常解包（MEIPASS 落在其中）：
#   Desktop / Downloads(Low) / 直接双击 —— 全部 rc=0。
#
# 顺带纠正一条早先的错误结论：引导器**会**逐段创建父目录
# （pyi_utils_win32.c 里对每级 \ 调一次 CreateDirectoryW），所以多级路径
# 没有问题；FileCat 的 %LOCALAPPDATA%\FileCat\runtime 写法在全新机器上也成立。
# 之前那次 "The system cannot find the path specified." 不是层数问题。
#
# 写 %VAR% 而不是绝对路径：引导器会调 ExpandEnvironmentStringsW 展开它，
# 同一个 exe 换机器 / 换账号也能用。
RUNTIME_TMPDIR = r"%USERPROFILE%\AppData\LocalLow\ChapFlow\Runtime"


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
    # RUNTIME_TMPDIR 注释：火绒会拦「向 Temp 写 PE」，权限也会改 %TEMP% 的值）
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
    """生成 ChapFlow.spec（把占位符替换成 RUNTIME_TMPDIR 的字面量）。"""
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
    print("[build] 产物：%s（%.1f MB）" % (exe, os.path.getsize(exe) / 1048576))
    return verify(exe)


def verify(exe: str) -> int:
    """自检：资源随包分发 + 引导器能解包 + 窗口能起来。

    在**别的目录**里跑：开发用的工作区可能带 "Low Mandatory Level" 完整性标签
    （沙箱常见），exe 放在那里时子进程继承低完整性级别，连 %LOCALAPPDATA% 都写
    不了，引导器会报 CreateDirectory: Access is denied —— 那是环境问题，不是产物
    问题，但会让每次打包都「自检失败」。复制到系统临时目录下的普通子目录里跑，
    验证的才是用户真实场景。

    注意：**不要**用 TEMP=<某路径> 去「绕过」解包失败。exe 有固定的
    runtime_tmpdir，本来就不该依赖 %TEMP%；保持系统默认值，失败即真失败。
    """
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


def read_version() -> str:
    """从 src/chapflow.py 读 __version__（不 import，避免拉起 GUI 依赖）"""
    try:
        with open(os.path.join(HERE, "src", "chapflow.py"), encoding="utf-8") as fh:
            m = re.search(r'__version__\s*=\s*"([^"]+)"', fh.read())
        return m.group(1) if m else "0.0.0"
    except OSError:
        return "0.0.0"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ChapFlow 打包（只产出单文件 exe）")
    ap.add_argument("--spec", action="store_true", help="只生成 .spec，不打包")
    ap.add_argument("--version", action="store_true", help="打印将要打包的版本号")
    args = ap.parse_args(argv)
    if args.version:
        print(read_version())
        return 0
    if args.spec:
        print("[build] 已生成 %s" % write_spec())
        return 0
    return build()


if __name__ == "__main__":
    sys.exit(main())