
# -*- coding: utf-8 -*-
"""分章规则的本地记忆
====================

2.0 起分章面板只剩三个选项（智能识别 / 按字数均分 / 整段不切分），
以前那套「简易规则（前缀+数字类型+单位+行首空格+附加规则）+ 正则表达式」
整体删掉了。所以这里只保留两样：

1. 上次用的设置 —— 关掉对话框再打开，规则还在；
2. 输入历史 —— 自定义标题正则敲过什么，记最近若干条，可回选。

旧的 QSettings 里可能还留着 mode="simple" 之类的值。
DEFAULT_PARAMS 只认新键，SplitRulePanel.set_params 会把老参数
（prefix/unit/extra）还原成正则，用户数据不丢。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QSettings

ORG = "ChapFlow"
APP = "ChapFlow"

HISTORY_MAX = 12

#: 「智能识别」不需要任何参数；保留这两个常量是为了外部代码还能 import 到。
UNIVERSAL_NAME = "智能识别"
UNIVERSAL_PATTERN = ""

#: 面板参数的默认值：智能识别
DEFAULT_PARAMS: Dict[str, Any] = {
    "mode": "smart",
    "pattern": "",
    "size": 4000,
}

#: 旧版默认值（1.2.10 ~ 2.0）：仅用于识别「用户从没调过」。
LEGACY_DEFAULT: Dict[str, Any] = {
    "mode": "regex",
    "indent": False,
    "prefix": "第",
    "numerals": "any",
    "unit": "章",
    "extra": "",
    "pattern": "",
    "size": 4000,
    "builtin": True,
}


#: 1.2.10 ~ 1.3.5 的默认正则「中文标题通杀」的特征片段。
#: 只要记忆里的 pattern 与它高度相似，就认定是「从没改过的默认值」。
_LEGACY_UNIVERSAL_MARKS = (
    "第\\s*[0-9零〇一二三四五六七八九十百千万两]{1,8}",
    "[卷部篇集]\\s*[0-9零〇一二三四五六七八九十百千万两]{1,6}",
    "序章|序曲|楔子|引子|前言|序言|自序|后记",
)


def _is_legacy_universal(pattern: str) -> bool:
    """这条正则是不是 1.3.x 的默认「中文标题通杀」。"""
    return all(mark in pattern for mark in _LEGACY_UNIVERSAL_MARKS)


def _s() -> QSettings:
    # 显式指定 IniFormat + UserScope：落到 %APPDATA% 下的人类可读 ini 文件，
    # 而不是注册表；测试里也能用 QSettings.setPath 整体隔离到临时目录。
    from PySide6.QtCore import QSettings as _Q
    return _Q(_Q.IniFormat, _Q.UserScope, ORG, APP)


# ---------------------------------------------------------------------------
# 上次用的设置
# ---------------------------------------------------------------------------

def load_last() -> Optional[Dict[str, Any]]:
    """读上次的分章设置；没存过返回 None。

    2.0 起默认是「智能识别」：若记忆里的 mode 还是旧版的 simple/regex
    且用户从没写过自定义正则，返回 None 让面板用新默认。
    """
    raw = _s().value("split/last", "")
    last = _decode_dict(raw)
    if last is None:
        return None
    pattern = str(last.get("pattern") or "").strip()
    if last.get("mode") in ("simple", "regex"):
        # 没有正则 → 旧版 simple 默认；正则就是旧版「中文标题通杀」→ 也是默认值。
        # 两种都让位给「智能识别」，否则老用户升级后永远享受不到新引擎。
        if not pattern or _is_legacy_universal(pattern):
            return None
    return last


def save_last(params: Dict[str, Any]) -> None:
    try:
        q = _s()
        q.setValue("split/last", json.dumps(dict(params), ensure_ascii=False))
        q.sync()
    except (TypeError, ValueError):
        pass


# ---------------------------------------------------------------------------
# 输入历史
# ---------------------------------------------------------------------------

def load_history(kind: str) -> List[str]:
    raw = _s().value("split/history-%s" % kind, "")
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [str(x) for x in data if str(x).strip()]


def push_history(kind: str, value: str) -> List[str]:
    """把一条输入记到最前面（去重、限长），返回新的历史"""
    value = (value or "").strip()
    if not value:
        return load_history(kind)
    items = [x for x in load_history(kind) if x != value]
    items.insert(0, value)
    del items[HISTORY_MAX:]
    try:
        q = _s()
        q.setValue("split/history-%s" % kind, json.dumps(items, ensure_ascii=False))
        q.sync()
    except (TypeError, ValueError):
        pass
    return items


# ---------------------------------------------------------------------------
# 内部
# ---------------------------------------------------------------------------

def _decode_dict(raw: Any) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    merged = dict(DEFAULT_PARAMS)
    for key, val in data.items():
        if key in DEFAULT_PARAMS and isinstance(val, type(DEFAULT_PARAMS[key])):
            merged[key] = val
        elif key == "size":
            try:
                merged[key] = int(val)
            except (TypeError, ValueError):
                pass
        elif key in ("pattern", "mode"):
            merged[key] = str(val)   # 老数据里的 mode="simple" 也留下，交给 set_params 迁移
    return merged


__all__ = ["DEFAULT_PARAMS", "UNIVERSAL_NAME", "UNIVERSAL_PATTERN",
           "LEGACY_DEFAULT", "load_last", "save_last",
           "load_history", "push_history"]
