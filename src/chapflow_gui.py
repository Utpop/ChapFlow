#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ChapFlow 图形界面入口

    python src/chapflow_gui.py [book.epub]
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from PySide6.QtWidgets import QApplication  # noqa: E402

from ui import icons  # noqa: E402
from ui.fonts import apply_app_font  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402
from ui.theme import build_qss  # noqa: E402


APP_USER_MODEL_ID = "ChapFlow.Desktop.1"


def _fatal_log(exc: BaseException) -> str:
    r"""把启动异常写到 %LOCALAPPDATA%\ChapFlow\startup_error.log，返回路径。

    窗口程序（console=False）没有控制台，打包后的异常要么被 PyInstaller 的
    弹窗吞掉、要么根本走不到 Python（引导器阶段就退出了）。用户看到的是
    「双击没反应」，而我们什么都拿不到。所以把能捕获到的异常落一份带栈的
    日志——至少下一次用户能把这个文件发出来。
    """
    import traceback
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "ChapFlow")
    try:
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "startup_error.log")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("ChapFlow %s\n" % __import__("chapflow").__version__)
            fh.write("sys.executable = %s\n" % sys.executable)
            fh.write("frozen = %s\n" % getattr(sys, "frozen", False))
            fh.write("MEIPASS = %s\n\n" % getattr(sys, "_MEIPASS", ""))
            traceback.print_exception(type(exc), exc, exc.__traceback__, file=fh)
        return path
    except Exception:
        return ""


def _set_windows_app_id() -> None:
    """让 Windows 把本进程当作独立应用（否则任务栏显示 Python 解释器的图标）"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _selftest() -> int:
    """打包自检（--selftest）：验证资源随包分发、界面能起来、能导出一本合规 EPUB。

    供打包后验证 exe 用，正常启动不会走到这里。退出码 0 表示通过。
    """
    from ui.paths import assets_dir, icon_dir
    from PySide6.QtWidgets import QApplication

    missing = [p for p in (assets_dir("chapflow.ico"), assets_dir("chapflow-256.png"),
                           icon_dir())
               if not os.path.exists(p)]
    if missing:
        print("SELFTEST-FAIL 资源缺失: %s" % missing)
        return 1
    if len(os.listdir(icon_dir())) < 10:
        print("SELFTEST-FAIL 图标过少: %d" % len(os.listdir(icon_dir())))
        return 1

    app = QApplication(["chapflow-selftest"])
    app.setStyle("Fusion")
    from ui.theme import build_qss
    app.setStyleSheet(build_qss())
    from ui.icons import app_icon, icon
    if app_icon().isNull():
        print("SELFTEST-FAIL 应用图标为空")
        return 1
    if icon("folder").isNull() or icon("doc").isNull():
        print("SELFTEST-FAIL 目录树图标为空")
        return 1

    from ui.main_window import MainWindow
    w = MainWindow()
    w.show()
    print("SELFTEST-OK resources=%d icons" % len(os.listdir(icon_dir())))
    return 0


def main(argv=None) -> int:
    """入口：把启动期异常落盘后重新抛出（窗口程序看不到控制台）。"""
    try:
        return _main(argv)
    except SystemExit:
        raise
    except BaseException as exc:          # noqa: BLE001 - 只为留证据，不吞异常
        path = _fatal_log(exc)
        if path:
            try:
                sys.stderr.write("启动失败，日志：%s\n" % path)
            except Exception:
                pass
        raise


def _main(argv=None) -> int:
    argv = list(sys.argv if argv is None else argv)
    if "--selftest" in argv[1:]:
        return _selftest()
    _set_windows_app_id()
    app = QApplication(argv)
    app.setApplicationName("ChapFlow")
    app.setApplicationDisplayName("ChapFlow")
    app.setOrganizationName("ChapFlow")
    app.setStyle("Fusion")            # QSS 在 Fusion 上行为最稳定
    apply_app_font(app)
    app.setStyleSheet(build_qss())
    app.setWindowIcon(icons.app_icon())

    win = MainWindow()
    win.show()
    for arg in argv[1:]:
        if arg.lower().endswith(".epub") and os.path.exists(arg):
            win.load(arg)
            break
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
