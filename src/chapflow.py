#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ChapFlow —— EPUB 目录编辑器 · 核心引擎与命令行
=====================================

纯 Python 标准库实现（无第三方依赖），供桌面端 GUI / CLI 复用。

能力
----
* 读取 EPUB2 / EPUB3，解析 nav.xhtml 与 toc.ncx 两套目录
* 目录模型：大标题（分组，无链接）与章节（指向正文文件）两级/多级树
* 操作：改名、移动（拖动/指定序号等价）、删除章节、增删大标题
* 回写时同步：nav.xhtml、toc.ncx（playOrder 重排）、OPF manifest / spine / guide、
  spine 阅读顺序、landmarks 中的失效引用
* 导出后自检：mimetype 位置与压缩方式、manifest 完整性、链接可达性、playOrder 连续性

命令行示例
----------
    python chapflow.py info book.epub
    python chapflow.py tree book.epub
    python chapflow.py edit book.epub -o out.epub --op "rename 1.2 新的标题"
    python chapflow.py edit book.epub -o out.epub --ops ops.json
    python chapflow.py validate out.epub
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import io
import json
import mmap
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
import weakref
import zipfile
from collections.abc import MutableMapping
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote, unquote

__version__ = "1.4.0"

MIMETYPE_CONTENT = b"application/epub+zip"
XHTML11_DOCTYPE = ('<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" '
                   '"http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">')

# =========================================================================
from xmldom import (  # noqa: E402
    X, escape_attr, escape_text, parse_xml, serialize_xml, local_name,
    is_el, child_els, first_child, text_of, walk, el, tx, detach,
)



# =========================================================================
# 2. 路径工具
# =========================================================================

def dirname(p: str) -> str:
    return posixpath.dirname(p)


def basename(p: str) -> str:
    return posixpath.basename(p)


def split_anchor(href: str) -> Tuple[str, str]:
    i = href.find("#")
    return (href, "") if i < 0 else (href[:i], href[i + 1:])


def _is_external_href(href: str) -> bool:
    """外链判断：带协议（http:/https:/mailto:/tel:/file: …）或 Windows 盘符。

    协议名大小写不敏感——`HTTP://example.com/x.css` 与 `http://…` 是同一个外链，
    以前只比小写字面量，大写写法的远程资源会被当成包内相对路径，随后被判「文件缺失」。
    """
    if not href:
        return False
    if len(href) > 1 and href[1] == ":" and href[0].isalpha():
        return True
    head = href.split(":", 1)[0] if ":" in href else ""
    if not head or "/" in head or "?" in head or "#" in head:
        return False
    # 形如 `Chapter 1: xxx` 不是外链，靠「协议名只含字母/数字/+/-/.」且长度>=2 排除
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9+.\-]+", head))


def resolve_href(base_dir: str, href: str) -> Optional[Tuple[str, str]]:
    """把相对 href 解析成 (ZIP 内绝对路径, 锚点)；外链返回 None"""
    if not href:
        return None
    if _is_external_href(href):
        return None
    path_part, anchor = split_anchor(href)
    try:
        path_part = unquote(path_part)
    except Exception:
        pass
    if path_part.startswith("/"):
        segs = path_part[1:].split("/")
        out: List[str] = []
    else:
        segs = path_part.split("/")
        out = [s for s in base_dir.split("/") if s] if base_dir else []
    for s in segs:
        if s in ("", "."):
            continue
        if s == "..":
            if out:
                out.pop()
        else:
            out.append(s)
    return "/".join(out), anchor


def relative_path(from_dir: str, to_file: str) -> str:
    a = [s for s in from_dir.split("/") if s] if from_dir else []
    b = [s for s in to_file.split("/") if s]
    i = 0
    while i < len(a) and i < len(b) and a[i] == b[i]:
        i += 1
    parts = [".."] * (len(a) - i) + b[i:]
    return "/".join(parts)


def encode_href(p: str) -> str:
    """ZIP 条目名 → 合法 href。逐段 percent-encode，保留中文直写（EPUB 允许 UTF-8 IRI）。

    与 `resolve_href()` 构成一对可逆变换：`resolve_href("", encode_href(p)) == p`。
    关键点：`%` 不在 safe 集合里，因此条目名里的**字面百分号**会被写成 `%25`——
    这是唯一正确的写法。反过来（保留已有的 % 不动）会让解码与编码不对称，
    造成「补登记 → 解码指向别处 → 判缺失 → 再补登记」的无限循环。
    """
    return "/".join(quote(seg, safe="!$&'()*+,;=:@-._~") for seg in p.split("/"))


def href_for(entry: str) -> str:
    """写 href 的唯一入口：ZIP 条目名 → href（见 encode_href 的说明）。"""
    return encode_href(entry)


def resolve_entry(base_dir: str, href: str,
                  entries: Optional[Set[str]] = None) -> Optional[Tuple[str, str]]:
    """读 href 的唯一入口：href → (ZIP 条目名, 锚点)；外链返回 None。

    先按规范解码一次；解码结果不在 `entries` 里时，退回**字面名**再试一次。
    这一步兼容「把 ZIP 条目名原样写进 href」的书（抓取/合并来的书里很常见）：
    这类书在别家工具里能正常打开，按严格解码却会判成「资源缺失」，
    修复器随后删条目、补登记，反复来回。

    `entries` 缺省（None）时只做解码，等价于 `resolve_href()`。
    """
    res = resolve_href(base_dir, href)
    if res is None or entries is None:
        return res
    path, anchor = res
    if path in entries:
        return res
    # 退回字面名：把 href 当作未编码的路径再解析一次
    literal = _resolve_literal(base_dir, split_anchor(href)[0])
    if literal is not None and literal in entries:
        return literal, anchor
    # 再退一步：文件名里本来就带 '#' 的书（href 未转义），整串当路径试一次
    whole = _resolve_literal(base_dir, href)
    if whole is not None and whole in entries:
        return whole, ""
    return res


def resolve_strict(base_dir: str, href: str) -> Optional[Tuple[str, str]]:
    """合规判定专用：只按 URL 语义解码一次，**不做**字面名回退。

    与 resolve_entry() 的唯一区别就是「不回退」。EPUBCheck 与阅读器都按严格
    URL 语义解析 href，解码结果不存在就是不存在（RSC-001）；编辑器为了能打开
    别人的书必须容错（resolve_entry），但「这份文件合不合规」不能用容错结论，
    否则会出现「内部自检 0 错误、EPUBCheck 报 RSC-001」——报告一旦不可信，
    用户就会把有问题的书导出去。
    """
    return resolve_href(base_dir, href)


def _resolve_literal(base_dir: str, path_part: str) -> Optional[str]:
    """把 href 当成「未编码的原始条目名」解析成包内绝对路径"""
    if path_part.startswith("/"):
        segs = path_part[1:].split("/")
        out: List[str] = []
    else:
        segs = path_part.split("/")
        out = [s for s in base_dir.split("/") if s] if base_dir else []
    for s in segs:
        if s in ("", "."):
            continue
        if s == "..":
            if out:
                out.pop()
        else:
            out.append(s)
    return "/".join(out)


# =========================================================================
# 3. TOC 模型
# =========================================================================

class Node:
    """目录条目：kind = 'group'（大标题，无链接） / 'doc'（章节，指向正文）"""

    __slots__ = ("kind", "title", "file", "anchor", "href_raw", "children", "uid")

    _seq = 0

    def __init__(self, kind: str, title: str = "", file: Optional[str] = None,
                 anchor: str = "", href_raw: str = ""):
        Node._seq += 1
        self.uid = "n%d" % Node._seq
        self.kind = kind
        self.title = title
        self.file = file
        self.anchor = anchor or ""
        self.href_raw = href_raw or ""
        self.children: List["Node"] = []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.uid, "kind": self.kind, "title": self.title,
            "file": self.file, "anchor": self.anchor,
            "children": [c.to_dict() for c in self.children],
        }

    @property
    def is_group_like(self) -> bool:
        """能不能当「大标题」（分组）用：无链接的 group，或带子项的条目。

        ChapFlow 自己写的大标题是无链接的 group；但别的软件常把卷/部做成
        「带链接 + 子项」的条目（nav 里 <a> 后跟嵌套 <ol>，NCX 里 navPoint
        带 content 又带子 navPoint）。它们同样起分组作用，也认作大标题。
        """
        return self.kind == "group" or bool(self.children)


def clone_toc(items: List[Node]) -> List[Node]:
    out = []
    for n in items:
        c = Node(n.kind, n.title, n.file, n.anchor, n.href_raw)
        c.uid = n.uid
        c.children = clone_toc(n.children)
        out.append(c)
    return out


def count_nodes(items: List[Node]) -> Dict[str, int]:
    groups = docs = 0
    stack = list(items)
    while stack:
        n = stack.pop()
        if n.is_group_like:
            groups += 1
        else:
            docs += 1
        stack.extend(n.children)
    return {"groups": groups, "docs": docs, "total": groups + docs}


def first_file_of(node: Node) -> Optional[Tuple[str, str]]:
    if node.file:
        return node.file, node.anchor
    for c in node.children:
        r = first_file_of(c)
        if r:
            return r
    return None


def volume_page_text(title: str, language: str = "zh", epub2: bool = False) -> str:
    """卷标题页：只放一个卷名，给「没有正文的大标题」单独当目标用"""
    charset = ('<meta http-equiv="Content-Type" content="text/html; charset=utf-8"/>'
               if epub2 else '<meta charset="utf-8"/>')
    doctype = XHTML11_DOCTYPE if epub2 else "<!DOCTYPE html>"
    lang = escape_attr(language or "zh")
    safe = escape_text(title or "未命名")
    return """<?xml version="1.0" encoding="utf-8"?>
%s
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="%s" lang="%s">
<head>
%s
<title>%s</title>
<style type="text/css">
body{margin:0 6%%;line-height:1.8;}
h1{font-size:1.6em;margin:2em 0 1em;text-align:center;}
</style>
</head>
<body>
<h1>%s</h1>
</body>
</html>
""" % (doctype, lang, lang, charset, safe, safe)


def needs_volume_page(node: Node) -> bool:
    """这个大标题要不要单独来一页

    1. 没有正文（纯分组）；
    2. 正文就是第一个子项那一页（(file, anchor) 完全相同）—— 这种在 NCX 里
       也是同一个目标、同一个 playOrder，同样会被阅读器合并掉。
    """
    if not node.children:
        return False
    if not node.file:
        return True
    first = first_file_of(node.children[0])
    return bool(first) and first[0] == node.file and (first[1] or "") == (node.anchor or "")


def make_volume_pages(toc: List[Node], book: "EpubBook", files: Dict[str, bytes],
                      order: List[str], version: str = "") -> List[Dict[str, str]]:
    """给「有子项、但自己没有正文」的大标题补一页卷标题页

    为什么必须这么做：NCX 的每个 navPoint 都必须带 content，过去大标题借首个子项
    的文件当目标，于是「组名」和「第一章」指向同一个地址、还共用同一个 playOrder
    —— 手机阅读器按目标去重时会把第一条吞掉，表现为「大标题吞了第一章」。
    给大标题一个独立目标就彻底没有重复了。
    """
    made: List[Dict[str, str]] = []
    epub2 = str(version or book.version or "").startswith("2")
    taken = set(files) | set(order)
    counter = 0

    def walk(items: List[Node]) -> None:
        nonlocal counter
        for n in items:
            if needs_volume_page(n):
                anchor = first_file_of(n)
                if anchor:
                    directory = posixpath.dirname(anchor[0])
                    ext = posixpath.splitext(anchor[0])[1] or ".xhtml"
                    while True:
                        counter += 1
                        name = posixpath.join(directory, "part%02d%s" % (counter, ext))
                        if name not in taken:
                            break
                    taken.add(name)
                    page_data = volume_page_text(
                        n.title, (book.metadata or {}).get("language") or "zh",
                        epub2).encode("utf-8")
                    if not epub2:
                        # 导出的卷首页本身就是 EPUB3 规范写法（否则导出后再标准化
                        # 会把它算成「还有 1 篇文档要规范」，幂等性被打破）
                        _norm_page, _flags = _std_normalize_xhtml(
                            page_data, (book.metadata or {}).get("language") or "",
                            n.title)
                        if _norm_page is not None:
                            page_data = _norm_page
                    files[name] = page_data
                    order.append(name)
                    n.file = name
                    n.anchor = ""      # 目标换成卷首页，旧锚点不能带过去
                    made.append({"path": name, "title": n.title})
            if n.children:
                walk(n.children)

    walk(toc)
    return made


def flatten_files(items: List[Node]) -> List[str]:
    """目录顺序对应的文件顺序（大标题自带的卷首页也算在内，排在子项之前）"""
    out: List[str] = []
    seen = set()
    for n in items:
        if n.file and n.file not in seen:
            seen.add(n.file)
            out.append(n.file)
        out.extend(flatten_files(n.children))
    return out


def collect_files(items: List[Node]) -> set:
    s = set()
    stack = list(items)
    while stack:
        n = stack.pop()
        if n.file:
            s.add(n.file)
        stack.extend(n.children)
    return s


def parse_path(path: str) -> List[int]:
    """'1.2.3' -> [0,1,2]（用户看到的是 1 基序号）"""
    if not path or not str(path).strip():
        raise ValueError("路径不能为空")
    out = []
    for seg in str(path).replace(" ", "").split("."):
        if not seg:
            continue
        if not seg.isdigit():
            raise ValueError("非法路径：%s" % path)
        idx = int(seg) - 1
        if idx < 0:
            raise ValueError("序号从 1 开始：%s" % path)
        out.append(idx)
    if not out:
        raise ValueError("非法路径：%s" % path)
    return out


def locate(items: List[Node], path: str) -> Tuple[Node, List[Node], int]:
    idxs = parse_path(path)
    cur_list = items
    parent: List[Node] = items
    node: Optional[Node] = None
    for depth, idx in enumerate(idxs):
        if idx >= len(cur_list):
            raise ValueError("路径超出范围：%s" % path)
        node = cur_list[idx]
        if depth == len(idxs) - 1:
            return node, parent, idx
        parent = node.children
        cur_list = node.children
    raise ValueError("非法路径：%s" % path)


def parse_target(items: List[Node], target: str) -> Tuple[List[Node], int]:
    """
    移动目标位置 -> (容器列表, 插入下标 0 基)
    允许：
      '3'      根层级第 3 个位置（插到现第 3 项之前）
      '2.1'    节点 2 内部第 1 个位置
      'end'    根末尾
      'end:2'  节点 2 内部末尾
    """
    t = str(target).strip()
    if t in ("end", "last", ""):
        return items, len(items)
    if t.startswith("end:") or t.startswith("last:"):
        node, _, _ = locate(items, t.split(":", 1)[1])
        return node.children, len(node.children)
    parts = [p for p in t.split(".") if p]
    if len(parts) == 1:
        pos = _as_position(parts[0], t)
        if pos < 1:
            raise ValueError("序号从 1 开始")
        return items, min(pos - 1, len(items))
    container, _, _ = locate(items, ".".join(parts[:-1]))
    pos = _as_position(parts[-1], t)
    if pos < 1:
        raise ValueError("序号从 1 开始")
    return container.children, min(pos - 1, len(container.children))


def _as_position(seg: str, whole: str) -> int:
    """把位置段转成整数，非法输入给出中文提示而不是 int() 的原生报错"""
    try:
        return int(seg)
    except ValueError:
        raise ValueError("非法位置：%s（应填序号，如 1、2.1、end、end:2）" % whole)


def move_node(items: List[Node], path: str, target: str) -> Tuple[Node, str]:
    """把 path 指向的条目移动到 target 位置；返回 (节点, 说明)"""
    node, parent_list, idx = locate(items, path)
    container, ins = parse_target(items, target)

    # 不能把节点移进自己的后代
    if container is node.children or _list_inside(node, container):
        raise ValueError("不能把条目移动到它自己的内部")

    # 同一层内向后移动时，源节点先被摘掉，其后元素整体左移一位，
    # 插入点要跟着减 1，否则会落到目标位的后一格（拖放时表现为「多挪一格」）
    if container is parent_list and idx < ins:
        ins -= 1

    del parent_list[idx]
    ins = max(0, min(ins, len(container)))
    container.insert(ins, node)

    # 生成人类可读位置
    for i, n in enumerate(container):
        if n is node:
            if container is items:
                return node, "第 %d 位（顶级）" % (i + 1)
            return node, "第 %d 位" % (i + 1)
    return node, target


def _list_inside(node: Node, container: List[Node]) -> bool:
    if container is node.children:
        return True
    for c in node.children:
        if _list_inside(c, container):
            return True
    return False


def _contains_node(node: Node, target: Node) -> bool:
    """target 是否在 node 的后代里（不含 node 自己）"""
    for c in node.children:
        if c is target or _contains_node(c, target):
            return True
    return False


def _order_key(items: List[Node], node: Node) -> Optional[Tuple[int, ...]]:
    """节点在目录里的文档序（多个待移动条目靠它恢复原顺序）"""
    for i, n in enumerate(items):
        if n is node:
            return (i,)
        got = _order_key(n.children, node)
        if got is not None:
            return (i,) + got
    return None


def _detach(items: List[Node], node: Node) -> bool:
    """把节点从树里摘掉（就地修改），找不到返回 False"""
    for i, n in enumerate(items):
        if n is node:
            del items[i]
            return True
        if n.children and _detach(n.children, node):
            return True
    return False


def _container_owner(items: List[Node], container: List[Node]) -> Optional[Node]:
    """哪个节点拥有这个子列表（根层级返回 None）"""
    for n in items:
        if n.children is container:
            return n
        got = _container_owner(n.children, container)
        if got is not None:
            return got
    return None


# =========================================================================
# 4. EPUB 读取
# =========================================================================

# 所有活着的 EpubBook：Windows 上文件被映射时不能替换，覆盖保存前要挨个松手
_LIVE_BOOKS: "weakref.WeakSet[EpubBook]" = weakref.WeakSet()

# 包内条目读取与「松手 → 替换 → 重映射」之间的互斥锁。
# 覆盖保存时 export() 会 close() 同路径的映射再 os.replace()，若此时主线程正在
# 渲染预览（GUI 的 _busy() 只禁了 5 个按钮，目录树仍可点），读线程会命中
# 「zf is None 就重开」的分支，与替换抢同一个文件，结果是 PermissionError
# （WinError 5/32）。这把锁保证「松手到重新映射」期间没有任何读取。
_BOOK_LOCK = threading.RLock()


class EpubBook:
    def __init__(self, path: str):
        self.path = path
        self._mm = None
        self._fh = None
        self.zf = None
        self._size = 0
        try:
            self._size = os.path.getsize(path)
        except OSError as exc:
            raise ValueError("无法读取文件：%s（%s）" % (path, exc))
        if not self._size:
            raise ValueError("文件为空，不是有效的 EPUB：%s" % path)
        self._open_zip()
        self.warnings: List[Dict[str, str]] = []
        # 会话里新建、尚未写盘的条目：解析 href 时也要当作「存在」。
        # 由 Session 在新增章节 / 换封面 / 补登记时登记（见 Session.href_space），
        # 否则 repair 刚补登记的条目会在同一会话的下一次解析里被判缺失。
        self.pending_entries: Set[str] = set()
        self._load()

    # -- 打开 / 关闭 ------------------------------------------------------
    def _open_zip(self, rebuild_index: bool = True) -> None:
        """用 mmap 打开，不再把整本书读进内存

        以前是 `self.raw = f.read()` 再 `ZipFile(io.BytesIO(self.raw))`：
        10 MB 的书常驻 11 MB、200 MB 的图文书直接吃掉 200 MB。
        mmap 交给操作系统按页调入，只有真正读到的条目才占物理内存；
        代价是覆盖原文件前必须先 close()（Windows 上文件被映射时不能替换）。
        """
        self._fh = open(self.path, "rb")
        try:
            self._mm = mmap.mmap(self._fh.fileno(), 0, access=mmap.ACCESS_READ)
        except (ValueError, OSError):
            self._fh.close()
            self._fh = None
            raise
        try:
            self.zf = zipfile.ZipFile(self._mm)
        except zipfile.BadZipFile:
            self.close()
            raise ValueError("不是有效的 EPUB 文件（无法按 ZIP 解包，可能已损坏或并非 EPUB）：%s" % self.path)
        if rebuild_index:
            self.infos: Dict[str, zipfile.ZipInfo] = {i.filename: i for i in self.zf.infolist()}
            self.order: List[str] = [i.filename for i in self.zf.infolist()]
        _LIVE_BOOKS.add(self)          # reopen 之后也要重新登记，否则覆盖保存时漏掉它

    def close(self) -> None:
        """释放映射与句柄（可重复调用）"""
        with _BOOK_LOCK:
            self._close_unlocked()

    def _close_unlocked(self) -> None:
        try:
            _LIVE_BOOKS.discard(self)
        except TypeError:                    # pragma: no cover - 极端情况下对象不可哈希
            pass
        zf, self.zf = getattr(self, "zf", None), None
        if zf is not None:
            try:
                zf.close()
            except Exception:
                pass
        mm, self._mm = getattr(self, "_mm", None), None
        if mm is not None:
            try:
                mm.close()
            except (BufferError, ValueError):
                pass
        fh, self._fh = getattr(self, "_fh", None), None
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass

    def reopen(self) -> None:
        """原地覆盖保存后重新映射（与 close 成对，调用方应持有 _BOOK_LOCK）。

        infos / order 是「ZIP 条目索引」，不是目录树：覆盖写盘后包内条目已经
        变了（新章节、卷首页都在里面），必须重建，否则 has() 永远查不到新文件、
        下一次导出又只按旧 order 打包。目录模型（Session.toc）不在 EpubBook 里，
        重建索引不会影响编辑状态。
        """
        self.close()
        self._open_zip(rebuild_index=True)
        self._size = os.path.getsize(self.path)

    @property
    def raw(self) -> bytes:
        """整本字节（仅为兼容旧接口）；内部一律按需读取，不会常驻"""
        mm = getattr(self, "_mm", None)
        return mm[:] if mm is not None else b""

    def __enter__(self) -> "EpubBook":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:            # 解释器退出时锁/模块可能已拆掉，绝不能抛
            pass

    # -- 基础 ------------------------------------------------------------
    def read(self, name: str) -> bytes:
        with _BOOK_LOCK:
            if self.zf is None:      # 覆盖保存的瞬间会短暂松手，按需重开
                self._open_zip(rebuild_index=True)
            return self.zf.read(name)

    def text(self, name: str) -> str:
        data = self.read(name)
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                continue
        return data.decode("utf-8", "replace")

    def has(self, name: str) -> bool:
        return name in self.infos

    def href_space(self) -> Set[str]:
        """解析 href 时可用的条目名集合（包内条目 + 会话内新建，尚未落盘的）。

        href 解析散落在 manifest / nav / NCX / 修复器 / 导出五处，各处自己
        拼集合必然漏掉一种情况。统一从这里取，新增条目时只需改这一处。
        """
        return set(self.infos) | set(getattr(self, "pending_entries", ()) or ())

    # -- 解析 ------------------------------------------------------------
    def _load(self) -> None:
        if "META-INF/encryption.xml" in self.infos:
            self.warnings.append({"level": "warn",
                                  "text": "检测到 META-INF/encryption.xml（可能是 DRM 或字体混淆），修改后部分阅读器可能校验失败"})
        if "mimetype" not in self.infos:
            self.warnings.append({"level": "warn", "text": "缺少 mimetype 文件"})
        else:
            mt = self.text("mimetype").strip()
            if mt != "application/epub+zip":
                self.warnings.append({"level": "warn", "text": "mimetype 内容异常：%s" % mt})
            if self.order and self.order[0] != "mimetype":
                self.warnings.append({"level": "warn", "text": "mimetype 不是第一个条目（导出时自动修复）"})

        if "META-INF/container.xml" not in self.infos:
            raise ValueError("不是有效的 EPUB：缺少 META-INF/container.xml")
        cdoc = parse_xml(self.text("META-INF/container.xml"))
        rootfiles: List[Tuple[str, str]] = []
        walk(cdoc, lambda n: rootfiles.append((n.get("full-path") or "", n.get("media-type") or ""))
             if local_name(n.name) == "rootfile" else None)
        rootfiles = [(p, mt) for p, mt in rootfiles if p]
        if not rootfiles:
            raise ValueError("container.xml 中没有 rootfile")

        self.opf_path = rootfiles[0][0]
        for p, mt in rootfiles:
            if "oebps-package" in mt or "epub" in mt:
                self.opf_path = p
                break
        if self.opf_path not in self.infos:
            raise ValueError("OPF 文件不存在：%s" % self.opf_path)

        self.opf_text = self.text(self.opf_path)
        self.opf_doc = parse_xml(self.opf_text)
        self.pkg = _find_first(self.opf_doc, "package")
        if self.pkg is None:
            raise ValueError("OPF 中找不到 package 元素")
        self.opf_dir = dirname(self.opf_path)
        self.version = self.pkg.get("version") or "2.0"

        self.metadata = self._read_metadata()
        self.manifest = self._read_manifest()
        self.spine = self._read_spine()

        # nav
        nav_item = next((m for m in self.manifest if "nav" in (m["properties"] or "").split()), None)
        if nav_item is None:
            nav_item = next((m for m in self.manifest
                             if m["media_type"] == "application/xhtml+xml"
                             and posixpath.basename(m["path"]).lower() in ("nav.xhtml", "nav.html")), None)
        self.nav_path = nav_item["path"] if nav_item else None

        # ncx
        spine_el = first_child(self.pkg, "spine")
        ncx_item = None
        if spine_el is not None:
            toc_id = spine_el.get("toc")
            if toc_id:
                ncx_item = next((m for m in self.manifest if m["id"] == toc_id), None)
        if ncx_item is None:
            ncx_item = next((m for m in self.manifest
                             if m["media_type"] == "application/x-dtbncx+xml"), None)
        self.ncx_path = ncx_item["path"] if ncx_item else None

        # TOC
        # nav / NCX 与 manifest 用**同一套** href 解析规则（见 resolve_entry）：
        # 三条路径各自解码会让同一本书里「manifest 认得、目录认不得」，
        # 修复器随即把条目当死链删掉——1.3.4 只修了 manifest 侧，这里补齐。
        entries = self.href_space()
        self.toc: List[Node] = []
        self.toc_source = "none"
        if self.nav_path and self.has(self.nav_path):
            try:
                self.toc = parse_nav(self.text(self.nav_path), dirname(self.nav_path), entries)
                if self.toc:
                    self.toc_source = "nav"
            except Exception as exc:  # pragma: no cover
                self.warnings.append({"level": "warn", "text": "nav 解析失败：%s" % exc})
        if not self.toc and self.ncx_path and self.has(self.ncx_path):
            try:
                self.toc = parse_ncx(self.text(self.ncx_path), dirname(self.ncx_path), entries)
                if self.toc:
                    self.toc_source = "nav+ncx" if self.toc_source == "nav" else "ncx"
            except Exception as exc:  # pragma: no cover
                self.warnings.append({"level": "warn", "text": "NCX 解析失败：%s" % exc})
        if not self.toc:
            for s in self.spine:
                if s["item"]:
                    self.toc.append(Node("doc", _title_from_name(s["item"]["path"]),
                                         s["item"]["path"], "", ""))
            self.toc_source = "spine"
            self.warnings.append({"level": "info", "text": "原书目录为空，已按阅读顺序（spine）生成基础目录"})

    def _read_metadata(self) -> Dict[str, Any]:
        meta = {"title": "", "sort_title": "", "creators": [], "sort_creator": "",
                "language": "", "identifier": "", "modified": "", "publisher": "",
                "date": "", "description": "", "subjects": [],
                "series": "", "series_index": "", "rating": ""}
        md = first_child(self.pkg, "metadata")
        if md is None:
            return meta
        for c in child_els(md):
            ln = local_name(c.name)
            if ln == "title" and not meta["title"]:
                meta["title"] = text_of(c).strip()
                meta["sort_title"] = meta["sort_title"] or (c.get_loose("file-as") or "")
            elif ln == "creator" and (c.get_loose("file-as") or ""):
                meta["sort_creator"] = meta["sort_creator"] or c.get_loose("file-as")
            elif ln == "creator":
                meta["creators"].append(text_of(c).strip())
            elif ln == "language" and not meta["language"]:
                meta["language"] = text_of(c).strip()
            elif ln == "identifier" and not meta["identifier"]:
                meta["identifier"] = text_of(c).strip()
            elif ln == "publisher" and not meta["publisher"]:
                meta["publisher"] = text_of(c).strip()
            elif ln == "date" and not meta["date"]:
                meta["date"] = text_of(c).strip()
            elif ln == "description" and not meta["description"]:
                meta["description"] = text_of(c).strip()
            elif ln == "subject":
                val = text_of(c).strip()
                if val:
                    meta["subjects"].append(val)
            elif ln == "meta":
                prop = c.get("property") or c.get("name") or ""
                val = text_of(c).strip() or (c.get("content") or "").strip()
                if prop == "dcterms:modified":
                    meta["modified"] = val
                elif prop == "calibre:series":
                    meta["series"] = val
                elif prop == "calibre:series_index":
                    meta["series_index"] = val
                elif prop == "calibre:rating":
                    meta["rating"] = val
                elif prop == "file-as" and (c.get("refines") or "") in ("#title", "#title-id"):
                    meta["sort_title"] = val
                elif prop == "file-as" and (c.get("refines") or "") in ("#creator", "#creator-id"):
                    meta["sort_creator"] = val
        return meta

    def _read_manifest(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        mf = first_child(self.pkg, "manifest")
        if mf is None:
            return out
        entries = self.href_space()
        for it in child_els(mf, "item"):
            href = it.get("href") or ""
            res = resolve_entry(self.opf_dir, href, entries)
            out.append({
                "id": it.get("id") or "",
                "href": href,
                "path": res[0] if res else href,
                # 远程资源（http/https 等）没有包内路径，存在性检查要跳过它
                "external": res is None,
                "media_type": it.get("media-type") or "",
                "properties": it.get("properties") or "",
                "node": it,
                "parent": mf,
            })
        return out

    def _read_spine(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        sp = first_child(self.pkg, "spine")
        if sp is None:
            return out
        by_id = {m["id"]: m for m in self.manifest}
        for ir in child_els(sp, "itemref"):
            idref = ir.get("idref") or ""
            out.append({"idref": idref, "node": ir, "parent": sp,
                        "linear": ir.get("linear") or "yes",
                        "item": by_id.get(idref)})
        return out

    # -- 封面 ------------------------------------------------------------
    def cover(self) -> Optional[Tuple[bytes, str]]:
        """返回 (图片字节, media_type)；没有封面或读取失败返回 None"""
        cover_id = None
        md = first_child(self.pkg, "metadata")
        if md is not None:
            for m in child_els(md, "meta"):
                if (m.get("name") or "") == "cover":
                    cover_id = m.get("content")
        item = None
        if cover_id:
            item = next((x for x in self.manifest if x["id"] == cover_id), None)
        if item is None:
            item = next((x for x in self.manifest
                         if "cover-image" in (x["properties"] or "").split()), None)
        if item is None or item["media_type"] not in (
                "image/jpeg", "image/png", "image/gif", "image/webp", "image/svg+xml"):
            return None
        if item["path"] not in self.infos:
            return None
        try:
            return self.read(item["path"]), item["media_type"]
        except KeyError:
            return None

    # -- 报告 ------------------------------------------------------------
    def info(self) -> Dict[str, Any]:
        counts = count_nodes(self.toc)
        return {
            "file": self.path,
            "size": self._size,
            "version": self.version,
            "title": self.metadata["title"],
            "creators": self.metadata["creators"],
            "language": self.metadata["language"],
            "identifier": self.metadata["identifier"],
            "opf": self.opf_path,
            "nav": self.nav_path,
            "ncx": self.ncx_path,
            "toc_source": self.toc_source,
            "counts": counts,
            "spine": len(self.spine),
            "manifest": len(self.manifest),
            "warnings": self.warnings,
        }


def _find_first(root: X, name: str) -> Optional[X]:
    hit = None

    def visit(n: X) -> None:
        nonlocal hit
        if hit is None and local_name(n.name) == name:
            hit = n

    walk(root, visit)
    return hit


def _title_from_name(path: str) -> str:
    return os.path.splitext(basename(path))[0] or path


# =========================================================================
# 5. nav / ncx 解析
# =========================================================================

def _find_toc_nav(doc: X) -> Optional[X]:
    hit = None

    def visit(n: X) -> None:
        nonlocal hit
        if hit is not None or local_name(n.name) != "nav":
            return
        t = n.get_loose("type") or ""
        if "toc" in t.split():
            hit = n

    walk(doc, visit)
    if hit is None:
        def visit2(n: X) -> None:
            nonlocal hit
            if hit is None and local_name(n.name) == "nav" and n.get("id") == "toc":
                hit = n

        walk(doc, visit2)
    return hit


def _norm_title(s: str) -> str:
    """只压掉换行/制表符与多余半角空格，保留全角空格等原有排版"""
    s = s.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return re.sub(r" {2,}", " ", s).strip()


def parse_nav(text: str, nav_dir: str,
              entries: Optional[Set[str]] = None) -> List[Node]:
    """解析 nav.xhtml 的目录。

    `entries` 是包内真实条目名集合，必须传：href 的读取规则与 manifest 侧
    完全一致（见 resolve_entry），否则同一本书里 manifest 认得、nav 认不得，
    修复器就会按错位的路径把目录条目当死链删掉（1.3.4 漏掉的一处）。
    """
    doc = parse_xml(text)
    nav = _find_toc_nav(doc)
    if nav is None:
        return []
    ol = first_child(nav, "ol")
    if ol is None:
        return []
    return _parse_nav_list(ol, nav_dir, entries)


def _parse_nav_list(ol: X, nav_dir: str,
                    entries: Optional[Set[str]] = None) -> List[Node]:
    out: List[Node] = []
    for li in child_els(ol, "li"):
        a = first_child(li, "a")
        span = first_child(li, "span")
        label = a if a is not None else span
        href = a.get("href") if a is not None else None
        title = _norm_title(text_of(label)) if label is not None else ""
        if href:
            res = resolve_entry(nav_dir, href, entries)
            node = Node("doc", title, res[0] if res else None, res[1] if res else "", href)
        else:
            node = Node("group", title)
        sub = first_child(li, "ol")
        if sub is not None:
            node.children = _parse_nav_list(sub, nav_dir, entries)
        out.append(node)
    return out


def parse_ncx(text: str, ncx_dir: str,
              entries: Optional[Set[str]] = None) -> List[Node]:
    """解析 toc.ncx；`entries` 的含义与 parse_nav 相同（必须传）"""
    doc = parse_xml(text)
    nav_map = _find_first(doc, "navMap")
    if nav_map is None:
        return []
    return _parse_nav_points(nav_map, ncx_dir, entries)


def _parse_nav_points(parent: X, base_dir: str,
                      entries: Optional[Set[str]] = None) -> List[Node]:
    out: List[Node] = []
    for np in child_els(parent, "navPoint"):
        label = first_child(np, "navLabel")
        title = ""
        if label is not None:
            t = first_child(label, "text")
            title = _norm_title(text_of(t if t is not None else label))
        content = first_child(np, "content")
        src = content.get("src") if content is not None else None
        if src:
            res = resolve_entry(base_dir, src, entries)
            node = Node("doc", title, res[0] if res else None, res[1] if res else "", src)
        else:
            node = Node("group", title)
        node.children = _parse_nav_points(np, base_dir, entries)
        out.append(node)
    return out


# =========================================================================
# 6. nav / ncx 生成
# =========================================================================

def href_of(node: Node, base_dir: str) -> str:
    if not node.file:
        return ""
    if node.href_raw:
        res = resolve_href(base_dir, node.href_raw)
        if res and res[0] == node.file and (res[1] or "") == (node.anchor or ""):
            return node.href_raw
    rel = encode_href(relative_path(base_dir, node.file))
    return rel + ("#" + node.anchor if node.anchor else "")


def _build_nav_ol(items: List[Node], pad: str, base_dir: str) -> X:
    ol = el("ol")
    for it in items:
        ol.children.append(tx("\n" + pad + "  "))
        li = el("li")
        if not it.file:
            li.children.append(el("span", children=[tx(it.title)]))
        else:
            li.children.append(el("a", {"href": href_of(it, base_dir)}, [tx(it.title)]))
        if it.children:
            li.children.append(_build_nav_ol(it.children, pad + "  ", base_dir))
            li.children.append(tx("\n" + pad + "  "))
        ol.children.append(li)
    ol.children.append(tx("\n" + pad))
    return ol


def max_depth(items: List[Node]) -> int:
    d = 0
    for n in items:
        d = max(d, 1 + (max_depth(n.children) if n.children else 0))
    return d


def _build_ncx_points(items: List[Node], base_dir: str, ctx: Dict[str, Any], pad: str) -> List[X]:
    """
    NCX 规则要点：
    * 每个 navPoint 必须带 content（DTD 强制）
    * 指向同一目标的多个 navPoint 必须共用同一个 playOrder，且序号连续（1,1,2,3…）
      所以大标题与其首个子项共用 playOrder；无目标的分组无法表达，降级为扁平（子项上提）
    """
    out: List[X] = []
    for it in items:
        target = (it.file, it.anchor) if it.file else first_file_of(it)
        if not target:
            # 空分组：NCX 里没有合法写法，子项上提、自身丢弃
            if it.children:
                out.extend(_build_ncx_points(it.children, base_dir, ctx, pad))
            ctx["flattened"] = ctx.get("flattened", 0) + 1
            continue

        if it.file:
            src = href_of(it, base_dir)
        else:
            rel = encode_href(relative_path(base_dir, target[0]))
            src = rel + ("#" + target[1] if target[1] else "")

        by_src = ctx.setdefault("by_src", {})
        if src in by_src:
            play = by_src[src]
        else:
            ctx["play"] += 1
            play = ctx["play"]
            by_src[src] = play

        np = el("navPoint", {"id": "navPoint-%d" % ctx["seq"], "playOrder": str(play)})
        ctx["seq"] += 1
        np.children.append(tx("\n" + pad + "  "))
        np.children.append(el("navLabel", children=[el("text", children=[tx(it.title)])]))
        np.children.append(tx("\n" + pad + "  "))
        np.children.append(el("content", {"src": src}))
        if it.children:
            np.children.extend(_build_ncx_points(it.children, base_dir, ctx, pad + "  "))
            np.children.append(tx("\n" + pad + "  "))
        else:
            np.children.append(tx("\n" + pad))
        out.append(np)
        out.append(tx("\n" + pad))
    return out


def write_nav_text(nav_text: str, items: List[Node], nav_dir: str,
                   entries: Optional[Set[str]] = None) -> Optional[str]:
    doc = parse_xml(nav_text)
    nav = _find_toc_nav(doc)
    if nav is None:
        body = _find_first(doc, "body")
        if body is None:
            return None
        attrs = {"id": "toc"}
        if "xmlns:epub" in nav_text:
            attrs = {"epub:type": "toc", "id": "toc"}
        nav = el("nav", attrs, [el("h1", children=[tx("目录")])])
        body.children.insert(0, nav)
        body.children.insert(1, tx("\n"))

    old_ol = first_child(nav, "ol")
    new_ol = _build_nav_ol(items, "", nav_dir)
    if old_ol is not None:
        for i, c in enumerate(nav.children):
            if c is old_ol:
                nav.children[i] = new_ol
                break
    else:
        nav.children.extend([tx("\n"), new_ol, tx("\n")])

    # 存活集合 = 包内真实条目（不传时退回目录引用，仅作兜底，调用方应尽量传）
    _prune_dead_refs(doc, nav_dir, set(entries) if entries is not None
                     else collect_files(items))
    return serialize_xml(doc)


def build_nav_text(items: List[Node], nav_dir: str, title: str) -> str:
    body = _build_nav_ol(items, "", nav_dir)
    doc = el("html", {
        "xmlns": "http://www.w3.org/1999/xhtml",
        "xmlns:epub": "http://www.idpf.org/2007/ops",
    }, [
        tx("\n"),
        el("head", children=[tx("\n    "), el("title", children=[tx(title or "目录")]), tx("\n  ")]),
        tx("\n  "),
        el("body", children=[
            tx("\n    "),
            el("nav", {"epub:type": "toc", "id": "toc"}, [
                tx("\n      "), el("h1", children=[tx(title or "目录")]), tx("\n      "),
                body, tx("\n    "),
            ]),
            tx("\n  "),
        ]),
        tx("\n"),
    ])
    return '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n' + serialize_xml(doc) + "\n"


def write_ncx_text(ncx_text: str, items: List[Node], ncx_dir: str) -> Optional[str]:
    doc = parse_xml(ncx_text)
    nav_map = _find_first(doc, "navMap")
    if nav_map is None:
        return None
    ctx = {"play": 0, "seq": 1}
    points = _build_ncx_points(items, ncx_dir, ctx, "")

    # 保留 navMap 前后的空白格式
    head_ws = "\n"
    tail_ws = "\n  "
    if nav_map.children and nav_map.children[0].kind == "text":
        head_ws = nav_map.children[0].value
    nav_map.children = [tx(head_ws)] + points + [tx(tail_ws)]

    def fix_depth(n: X) -> None:
        if local_name(n.name) == "meta" and n.get("name") == "dtb:depth":
            n.set("content", str(max(1, max_depth(items))))

    walk(doc, fix_depth)
    return serialize_xml(doc)


def build_ncx_text(items: List[Node], ncx_dir: str, metadata: Dict[str, Any]) -> str:
    ctx = {"play": 0, "seq": 1}
    points = _build_ncx_points(items, ncx_dir, ctx, "")
    doc = el("ncx", {"xmlns": "http://www.daisy.org/z3986/2005/ncx/", "version": "2005-1"}, [
        tx("\n  "),
        el("head", children=[
            tx("\n    "),
            el("meta", {"name": "dtb:uid", "content": metadata.get("identifier") or "urn:uuid:epub-toc-editor"}),
            tx("\n    "),
            el("meta", {"name": "dtb:depth", "content": str(max(1, max_depth(items)))}),
            tx("\n    "),
            el("meta", {"name": "dtb:totalPageCount", "content": "0"}),
            tx("\n    "),
            el("meta", {"name": "dtb:maxPageNumber", "content": "0"}),
            tx("\n  "),
        ]),
        tx("\n  "),
        el("docTitle", children=[el("text", children=[tx(metadata.get("title") or "")])]),
        tx("\n  "),
        el("navMap", children=[tx("\n")] + points + [tx("\n  ")]),
        tx("\n"),
    ])
    return '<?xml version="1.0" encoding="utf-8"?>\n' + serialize_xml(doc) + "\n"


def _prune_dead_refs(doc: X, base_dir: str, entries: Set[str]) -> None:
    """清理 landmarks / page-list 等非 toc 导航里指向**包内不存在文件**的条目。

    `entries` 必须是包内真实条目集合，不是「目录里引用的文件」：EPUB3 的
    landmarks 典型内容就是封面 / 版权页 / 目录页，这些页面按规范**不必**出现在
    toc 里。以前传 collect_files(toc)，于是合法的地标被当成死链删空，
    留下 `<ol> </ol>`（连 EPUBCheck 都只当它是空目录，用户完全看不出丢了东西）。
    """
    parents: Dict[int, X] = {}

    def index(node: X) -> None:
        for c in node.children:
            parents[id(c)] = node
            if c.kind == "element":
                index(c)

    index(doc)
    victims: List[X] = []

    def visit(n: X) -> None:
        if local_name(n.name) != "nav":
            return
        nav_type = n.get_loose("type") or ""
        if "toc" in nav_type.split():
            return
        for a in _iter_els(n, "a"):
            href = a.get("href")
            if not href:
                continue
            res = resolve_entry(base_dir, href, entries)
            if res and res[0] not in entries:
                victims.append(a)

    walk(doc, visit)
    for a in victims:
        li = a
        while li is not None and local_name(li.name) != "li":
            li = parents.get(id(li))
        target = li or a
        parent = parents.get(id(target))
        if parent is not None:
            detach(parent, target)


def _iter_els(root: X, name: str) -> Iterable[X]:
    for c in root.children:
        if c.kind != "element":
            continue
        if local_name(c.name) == name:
            yield c
        yield from _iter_els(c, name)


# =========================================================================
# 7. 导出（同步 OPF / spine / nav / ncx 并重新打包）
# =========================================================================

def _drop_empty_groups(items: List[Node], counter: Optional[List[int]] = None):
    """EPUB 规范不允许“只有标题、没有子项”的分组（span 必须跟非空 ol），导出时丢弃"""
    counter = counter if counter is not None else [0]
    out: List[Node] = []
    for n in items:
        n.children = _drop_empty_groups(n.children, counter) if n.children else []
        if n.kind == "group" and not n.children:
            counter[0] += 1
            continue
        if n.kind == "doc" and not n.file and not n.children:
            counter[0] += 1
            continue
        if n.kind == "doc" and not n.file:
            # repair() 会把「卷自身正文页失效」的条目降级成无链接、但带子章的分组；
            # 这里只改类型，绝不连子章一起丢掉。nav 会写成 <span>+<ol>，
            # 随后的 make_volume_pages 再给它补一页独立的卷标题页。
            n.kind = "group"
        out.append(n)
    return out


def _normalize_xhtml(text: str, epub2: bool) -> str:
    """合并异构版本时统一 DOCTYPE 与 charset 声明"""
    if epub2:
        text = re.sub(r"<!DOCTYPE\s+html[^>]*>", XHTML11_DOCTYPE, text, count=1, flags=re.I)
        text = re.sub(r"<meta\s+charset=\"[^\"]*\"\s*/?>",
                      '<meta http-equiv="Content-Type" content="text/html; charset=utf-8"/>',
                      text, count=1, flags=re.I)
    else:
        text = re.sub(r"<!DOCTYPE\s+html[^>]*>", "<!DOCTYPE html>", text, count=1, flags=re.I)
        text = re.sub(r"<meta\s+http-equiv=\"Content-Type\"[^>]*?/?>",
                      '<meta charset="utf-8"/>', text, count=1, flags=re.I)
    return text


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_replace(tmp: str, out_path: str, attempts: int = 5) -> None:
    """把 tmp 原子替换成目标文件；目标被别的程序短暂占用时重试几次。

    Windows 上杀毒、索引器、资源管理器预览会在写入瞬间打开目标文件，直接
    os.replace 抛 PermissionError（WinError 5 / 32），用户只看到「保存失败」，
    目录里还留着 .tmp。重试几次通常就过去了；彻底失败时清掉 .tmp 并给出可读提示。
    """
    last: Optional[BaseException] = None
    for i in range(max(1, attempts)):
        try:
            os.replace(tmp, out_path)
            return
        except OSError as exc:
            code = getattr(exc, "winerror", None)
            if code is None and isinstance(exc, PermissionError):
                code = 5
            if code not in (5, 32, 33):
                raise
            last = exc
            time.sleep(0.12 * (i + 1))
    try:
        os.remove(tmp)
    except OSError:
        pass
    raise PermissionError(
        "目标文件正被其它程序占用，写入失败：%s。请关闭占用它的程序后重试（%s）"
        % (out_path, last))


# 本身已压缩、再 DEFLATE 只会白烧 CPU 的扩展名（实测 1 MB 随机图：1048576 → 1048901，
# 体积反而变大；60 张图的书导出要多花 2 秒）。这些条目用 STORE。
_ALREADY_COMPRESSED = {
    ".jpg", ".jpeg", ".jpe", ".png", ".gif", ".webp", ".avif", ".heic", ".heif",
    ".mp4", ".m4a", ".m4v", ".mp3", ".ogg", ".oga", ".opus", ".webm", ".zip", ".gz",
    ".woff", ".woff2", ".otf", ".ttf", ".pdf",
}


def _compress_type_for(name: str, src_info: Optional[zipfile.ZipInfo]) -> int:
    """给导出条目选压缩方式：已压缩的媒体直接 STORE，其余沿用源条目的方式。

    OCF 只对 mimetype 有「必须 STORE」的硬性要求，其余条目怎么压都合规；
    保留源条目的压缩方式还能让「没改过的书导出后体积不变」。
    """
    ext = posixpath.splitext(name)[1].lower()
    if ext in _ALREADY_COMPRESSED:
        return zipfile.ZIP_STORED
    if src_info is not None:
        return src_info.compress_type
    return zipfile.ZIP_DEFLATED


def _opf_prefix(pkg: X, wanted: str) -> str:
    for c in child_els(pkg):
        if local_name(c.name) == wanted:
            i = c.name.find(":")
            return "" if i < 0 else c.name[:i + 1]
    return ""


def _ensure_manifest_item(pkg: X, item_id: str, href: str, media_type: str,
                          properties: str = "") -> Optional[X]:
    mf = first_child(pkg, "manifest")
    if mf is None:
        return None
    items = child_els(mf, "item")
    existing = next((it for it in items if it.get("id") == item_id), None)
    if existing is not None and (existing.get("href") or "") == href:
        existing.set("media-type", media_type)
        if properties:
            existing.set("properties", properties)
        return existing
    if existing is not None:
        # id 冲突但指向别的文件：生成新 id，绝不覆盖原有资源
        used = {it.get("id") for it in items}
        k = 2
        new_id = "%s-%d" % (item_id, k)
        while new_id in used:
            k += 1
            new_id = "%s-%d" % (item_id, k)
        item_id = new_id
    node = el(_opf_prefix(pkg, "item") + "item",
              {"id": item_id, "href": href, "media-type": media_type})
    if properties:
        node.attrs.append(["properties", properties])
    mf.children.extend([tx("\n    "), node, tx("\n  ")])
    return node


def _remove_manifest_item(pkg: X, item_node: X) -> None:
    mf = first_child(pkg, "manifest")
    if mf is not None:
        detach(mf, item_node)


def _remove_spine_ref(pkg: X, idref: str) -> None:
    sp = first_child(pkg, "spine")
    if sp is None:
        return
    for ir in list(child_els(sp, "itemref")):
        if ir.get("idref") == idref:
            detach(sp, ir)


def _reorder_spine(pkg: X, manifest: List[Dict[str, Any]], doc_order: List[str]) -> None:
    sp = first_child(pkg, "spine")
    if sp is None:
        return
    itemrefs = child_els(sp, "itemref")
    by_path = {m["path"]: m["id"] for m in manifest}
    wanted: List[str] = []
    for p in doc_order:
        mid = by_path.get(p)
        if mid and mid not in wanted:
            wanted.append(mid)
    if not wanted:
        return
    wanted_set = set(wanted)
    orig_ids = [ir.get("idref") for ir in itemrefs]
    if not any(i in wanted_set for i in orig_ids):
        return
    # 同一 idref 在 spine 中可能出现多次（如精装版与导航版都指向同一文档），
    # 必须按原相对次序整体保留，不能像字典那样吞掉重复项。
    groups: Dict[str, List[X]] = {}
    for ir in itemrefs:
        rid = ir.get("idref")
        if rid in wanted_set:
            groups.setdefault(rid, []).append(ir)
    ordered = [ir for wid in wanted for ir in groups.get(wid, [])]
    if [ir.get("idref") for ir in itemrefs if ir.get("idref") in wanted_set] == [ir.get("idref") for ir in ordered]:
        return  # 顺序已一致，避免无谓重排

    new_children: List[X] = []
    head_ws = "\n    "
    if sp.children and sp.children[0].kind == "text":
        head_ws = sp.children[0].value
    new_children.append(tx(head_ws))
    inserted = False
    for ir in itemrefs:
        rid = ir.get("idref")
        if rid not in wanted_set:
            new_children.extend([ir, tx("\n    ")])
        elif not inserted:
            for node in ordered:
                new_children.extend([node, tx("\n    ")])
            inserted = True
    if new_children and new_children[-1].kind == "text":
        new_children[-1] = tx("\n  ")
    sp.children = new_children


def _sniff_image_ext(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"GIF8":
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return ""


def _append_md(md: X, node: X) -> None:
    """把元素插到 metadata 末尾（放在收尾空白之前），保持缩进美观"""
    idx = len(md.children)
    while idx > 0:
        prev = md.children[idx - 1]
        if prev.kind == "text" and not (prev.value or "").strip():
            idx -= 1
        else:
            break
    md.children.insert(idx, tx("\n    "))
    md.children.insert(idx + 1, node)


def _metadata_el(pkg: X) -> Optional[X]:
    md = first_child(pkg, "metadata")
    if md is None:
        md = el(_opf_prefix(pkg, "metadata") + "metadata")
        md.set("xmlns:dc", "http://purl.org/dc/elements/1.1/")
        pkg.children.insert(0, md)
        pkg.children.insert(1, tx("\n  "))
    return md


def _dc_children(md: X, name: str) -> List[X]:
    return [c for c in child_els(md) if local_name(c.name) == name]


def _set_dc(pkg: X, md: X, name: str, value: str, el_id: str = "",
            remove_empty: bool = True) -> Optional[X]:
    """设置/新建一个 dc 元素（保留已有元素的位置与 id）

    value 为空时：remove_empty=True 直接移除该元素（空的 dc:* 会被 EPUBCheck 判
    RSC-005），否则保留一个空元素（dc:identifier 这类必须存在的字段用）。
    """
    nodes = _dc_children(md, name)
    if nodes:
        target = nodes[0]
        if not value:
            if remove_empty:
                for n in nodes:
                    detach(md, n)
                return None
            target.children = []
            return target
        target.children = [tx(value)]
        for extra in nodes[1:]:
            detach(md, extra)
    elif value:
        prefix = "dc:"
        for c in child_els(md):
            if c.name.startswith("dc:"):
                prefix = "dc:"
                break
        target = el(prefix + name, children=[tx(value)])
        _append_md(md, target)
    else:
        return None
    if el_id and not target.get("id"):
        target.set("id", el_id)
    return target


def _set_meta(pkg: X, md: X, prop: str, value: str, epub2: bool) -> None:
    """EPUB3 用 <meta property>；EPUB2 用 <meta name/content>；value 为空则删除"""
    existing = []
    for c in child_els(md, "meta"):
        key = c.get("property") or c.get("name") or ""
        if key == prop:
            existing.append(c)
    if not value:
        for c in existing:
            detach(md, c)
        return
    node = existing[0] if existing else None
    if node is None:
        node = el(_opf_prefix(pkg, "meta") + "meta")
        _append_md(md, node)
    if epub2:
        node.set("name", prop)
        node.set("content", value)
        node.children = []
    else:
        node.set("property", prop)
        node.children = [tx(value)]
    for extra in existing[1:]:
        detach(md, extra)


def _set_file_as(pkg: X, md: X, target_id: str, target_node: Optional[X], value: str,
                 epub2: bool) -> None:
    """EPUB3 用 refines+file-as；EPUB2 用 opf:file-as 属性"""
    if epub2:
        if target_node is not None:
            if value:
                target_node.set("opf:file-as", value)
            else:
                target_node.attrs = [(k, v) for (k, v) in target_node.attrs
                                     if local_name(k) != "file-as"]
        return
    refines = "#" + target_id if target_id else ""
    for c in list(child_els(md, "meta")):
        if (c.get("property") or "") == "file-as" and (c.get("refines") or "") == refines:
            detach(md, c)
    if value and refines:
        _append_md(md, el("meta", {"refines": refines, "property": "file-as"}, [tx(value)]))


def _fix_unique_identifier(pkg: X) -> bool:
    """unique-identifier 指向不存在的 id 时，改为第一个 dc:identifier 的 id"""
    md = first_child(pkg, "metadata")
    if md is None:
        return False
    ids = child_els(md, "identifier")
    if not ids:
        return False
    uid = pkg.get("unique-identifier")
    if uid and any((el.get("id") or "") == uid for el in ids):
        return False
    first = ids[0]
    if not first.get("id"):
        first.set("id", "bookid")
    pkg.set("unique-identifier", first.get("id"))
    return True


def _update_modified(pkg: X, stamp: str) -> None:
    md = first_child(pkg, "metadata")
    if md is None:
        return
    for c in child_els(md, "meta"):
        if c.get("property") == "dcterms:modified":
            c.children = [tx(stamp)]
            return
    # dcterms:modified 是 EPUB3 才允许的写法：OPF 2.0 里 <meta> 只能是
    # name/content 两个属性，凭空加一条 property= 会被 EPUBCheck 判为 RSC-005
    if not str(pkg.get("version") or "").startswith("3"):
        return
    md.children.extend([tx("\n    "),
                        el("meta", {"property": "dcterms:modified"}, [tx(stamp)])])


_XML_DECL_RE = re.compile(r"(<\?xml\b[^>]*?encoding\s*=\s*)([\"'])[^\"']*\2", re.I)


def _decode_xml_text(data: bytes) -> str:
    """解码 XML/XHTML 文本（utf-8 → gb18030 嗅探），与 EpubBook.text 同策略。

    不能用 decode("utf-8", "replace")：替换符会被永久写回，非 UTF-8 的 nav/ncx 一导出就乱码。
    """
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _fix_xml_decl(text: str) -> str:
    """把 XML 声明里的 encoding 统一改成 utf-8（导出字节恒为 UTF-8）。

    自研 xmldom 会原样保留 <?xml ... encoding="gb2312"?> 这类处理指令；
    若不改写，字节是 UTF-8、声明是旧编码，阅读器按声明解析就乱码。
    """
    return _XML_DECL_RE.sub(lambda m: m.group(1) + m.group(2) + "utf-8" + m.group(2),
                            text, count=1)


# -- 坏 XHTML 清洗（修复用）------------------------------------------------
_VOID_ELEMENTS = ("br", "hr", "img", "meta", "link", "input", "col", "area",
                  "base", "wbr", "embed", "param", "source", "track")
_XML_ENTS = ("amp", "lt", "gt", "quot", "apos")

#: HTML5 的布尔属性：合法 HTML 里可以只写名字、不写值。
#:
#: XML 不允许这种写法（属性必须有值），expat 报 invalid token，列号正好落在
#: 属性名之后那个空格上。低质转换工具与手工编辑的 EPUB 里 `<img ... alt />`
#: 极常见，整章会因此被判「无法解析」而阅读器一片空白。
#: 只给这张表里的属性补空值：其余属性一概不动 —— 猜错属性值比报错更糟。
_HTML_BOOL_ATTRS = frozenset((
    "allowfullscreen", "alt", "async", "autofocus", "autoplay", "checked",
    "controls", "default", "defer", "disabled", "formnovalidate", "hidden",
    "inert", "ismap", "itemscope", "loop", "multiple", "muted", "nomodule",
    "novalidate", "open", "playsinline", "readonly", "required", "reversed",
    "selected", "truespeed",
))

_MEDIA_TYPES = {
    ".xhtml": "application/xhtml+xml", ".html": "application/xhtml+xml",
    ".htm": "application/xhtml+xml", ".css": "text/css",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".svg": "image/svg+xml", ".webp": "image/webp",
    ".ttf": "font/ttf", ".otf": "font/otf", ".woff": "font/woff",
    ".woff2": "font/woff2", ".js": "text/javascript", ".xml": "application/xml",
    ".smil": "application/smil+xml", ".mp3": "audio/mpeg", ".mp4": "video/mp4",
    # 与 MEDIA_BY_EXT 保持同步：这两张表曾经各写一份、内容不一致，
    # 于是 .avif/.bmp/.m4a 这类「猜得出类型」的文件被误报「无法识别」并拒绝登记。
    ".avif": "image/avif", ".bmp": "image/bmp", ".tif": "image/tiff",
    ".tiff": "image/tiff", ".m4a": "audio/mp4", ".ogg": "audio/ogg", ".webm": "video/webm",
}


def clean_xhtml_text(text: str) -> str:
    """把最常见的「HTML 习惯写法」清成合法 XML（只做确定性改写，不猜内容）。

    XML 只认 5 个命名实体；`&nbsp;` 这类 HTML 实体、裸 `&`、`<br>` 这类
    未自闭合空元素，任何一样都能让解析器整章报错，是低质工具产出与手工
    编辑的 EPUB 里最高频的损坏源。改写不改变文本含义与显示效果。
    """
    from html.entities import html5 as _ents

    def ent(m):
        name = m.group(1)
        if name in _XML_ENTS:
            return m.group(0)
        repl = _ents.get(name + ";")
        return repl if repl else m.group(0)

    # 1) HTML 命名实体 → 字符（认不出的留给下一步统一转义）
    text = re.sub(r"&([a-zA-Z][a-zA-Z0-9]{1,31});", ent, text)
    # 2) 剩余裸 & → &amp;（合法实体引用不动）
    text = re.sub(r"&(?!(?:[a-zA-Z][a-zA-Z0-9]{1,31}|#\d{1,7}|#[xX][0-9a-fA-F]{1,6});)",
                  "&amp;", text)
    # 3) 空元素补自闭合（<br> → <br/>），并删掉它们误写的闭合标签（</br>）
    tags = "|".join(_VOID_ELEMENTS)
    text = re.sub(r"<(%s)(\s[^<>]*?)?/?>" % tags,
                  lambda m: "<%s%s/>" % (m.group(1), m.group(2) or ""),
                  text, flags=re.I)
    text = re.sub(r"</(?:%s)>" % tags, "", text, flags=re.I)
    # 4) HTML5 布尔属性补空值（alt -> alt=""）
    #
    # XML 要求属性必须带值。<img src="a.jpg" alt /> 这种写法在 HTML 里合法、
    # 在 XML 里是语法错误（expat 报 invalid token，列号落在 alt 之后的空格上），
    # 阅读器整章空白，而界面上只有一句「无法解析」，用户无从下手。
    text = _fix_bool_attrs(text)
    return text


#: 一个完整标签：<名字 属性... /?>
_TAG_RE = re.compile(r"<([a-zA-Z][\w:.-]*)((?:\s+[^<>]*?)?)(\s*/?)>")

#: 一个属性：名字，或 名字="值" / 名字='值'
_ATTR_RE = re.compile(
    "([a-zA-Z][\\w:.-]*)(\\s*=\\s*(?:\"[^\"]*\"|'[^']*'))?")


def _fix_bool_attrs(text: str) -> str:
    """给 HTML5 布尔属性补上空值：<img alt /> -> <img alt="" />。

    为什么必须逐个标签扫属性，而不是一条正则搞定：一条正则只能锚定
    「标签里最后一个属性」（它后面紧跟 >），遇到 <input checked disabled>
    时只补得到 disabled，checked 仍是无值属性，文档照样解析失败。
    这里按标签切开、逐个属性判断，一个标签上有几个布尔属性都能补齐。

    只改 _HTML_BOOL_ATTRS 里的属性名，其余属性（含它们原有的值）原样返回，
    因此对合法文档是恒等变换。
    """
    def fix_tag(m):
        name, attrs, tail = m.group(1), m.group(2) or "", m.group(3) or ""
        if not attrs.strip():
            return m.group(0)
        out = []
        pos = 0
        for a in _ATTR_RE.finditer(attrs):
            out.append(attrs[pos:a.start()])
            aname, aval = a.group(1), a.group(2)
            if aval is None and aname.lower() in _HTML_BOOL_ATTRS:
                out.append(aname + '=""')
            else:
                out.append(a.group(0))
            pos = a.end()
        out.append(attrs[pos:])
        return "<" + name + "".join(out) + tail + ">"

    return _TAG_RE.sub(fix_tag, text)


def _try_clean_xhtml(data: bytes) -> Optional[bytes]:
    """尝试把解析失败的正文洗回合法 XML；成功返回新字节，失败返回 None。

    解码按 utf-8 → gb18030 嗅探（与 EpubBook.text 同策略）；清洗后字节恒为
    UTF-8，XML 声明里的旧编码一并改写，避免字节与声明打架。
    """
    text = _decode_xml_text(data)
    cleaned = clean_xhtml_text(text)
    for candidate in (cleaned, re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", cleaned)):
        out = _fix_xml_decl(candidate).encode("utf-8")
        if _strict_parse_error(out) is None:
            return out
    return None


def _strict_parse_error(data: bytes) -> Optional[str]:
    """严格 XML 解析；返回 None 表示合法，否则返回简短错误信息。

    自研 xmldom 对未定义实体（`&nbsp;`）这类问题是宽容的，但阅读器与
    EPUBCheck 都按严格 XML 处理，坏文档会整章空白——所以「能不能读」
    必须用严格解析器（xml.etree）判定。解析前先把 gb2312 之类的旧编码
    声明统一成 utf-8：expat 对多字节编码声明直接罢工，那与文档好坏无关。
    """
    import xml.etree.ElementTree as ET
    text = _fix_xml_decl(_decode_xml_text(data))
    try:
        ET.fromstring(text.encode("utf-8"))
        return None
    except Exception as exc:
        return str(exc)[:80]


def _rename_in_html(html: str, title: str) -> str:
    safe = escape_text(title)
    out = re.sub(r"(<title[^>]*>)([\s\S]*?)(</title>)", lambda m: m.group(1) + safe + m.group(3),
                 html, count=1, flags=re.I)
    def repl(m):
        inner = m.group(3)
        if "<" in inner:
            return m.group(0)
        return m.group(1) + safe + m.group(4)
    out = re.sub(r"(<h([1-6])[^>]*>)([\s\S]*?)(</h\2>)", repl, out, count=1, flags=re.I)
    return out


class _BookFiles(MutableMapping):
    """导出时的「文件表」：按需读取，未修改的条目在打包时直接流式复制

    以前 export 开头就把整本书读进 dict：4 MB 的章节文本在内存里就是 4 MB
    （压缩后才 0.2 MB），200 MB 的图文书保存时峰值再翻一倍。这里保留 dict 的
    用法（in / [] / del / keys），但内容只在真正取用时才从 ZIP 解压，
    而且解压出来不缓存——写完即释放。
    """

    def __init__(self, book: "EpubBook"):
        self._book = book
        self._data: Dict[str, bytes] = {}     # 新建或修改过的条目
        self._gone: set = set()               # 被删除的条目

    # -- 读 --------------------------------------------------------------
    def _has_source(self, name: str) -> bool:
        return name not in self._gone and name in self._book.infos

    def __getitem__(self, name: str) -> bytes:
        if name in self._data:
            return self._data[name]
        if not self._has_source(name):
            raise KeyError(name)
        return self._book.read(name)          # 不缓存：解压一份用一份

    def __contains__(self, name) -> bool:
        return name in self._data or self._has_source(name)

    def __iter__(self):
        seen = set()
        for name in list(self._book.order) + list(self._data):
            if name in seen or name in self._gone:
                continue
            seen.add(name)
            yield name

    def __len__(self) -> int:
        return sum(1 for _ in self)

    # -- 写 --------------------------------------------------------------
    def __setitem__(self, name: str, data: bytes) -> None:
        self._data[name] = data
        self._gone.discard(name)

    def __delitem__(self, name: str) -> None:
        existed = name in self._data or self._has_source(name)
        self._data.pop(name, None)
        self._gone.add(name)
        if not existed:
            raise KeyError(name)

    # -- 打包用 ----------------------------------------------------------
    def modified(self, name: str):
        """改过的内容（bytes）；None 表示原样从源 ZIP 复制"""
        return self._data.get(name)


def export_epub(book: EpubBook, toc: List[Node], removed: List[Dict[str, str]],
                sync_spine: bool = True, sync_heading: bool = False,
                new_files: Optional[Dict[str, bytes]] = None,
                new_manifest: Optional[List[Dict[str, str]]] = None,
                spine_append: Optional[List[str]] = None,
                touch_modified: bool = True,
                prune_broken: bool = True,
                target_version: Optional[str] = None,
                sink: Optional[str] = None) -> Tuple[bytes, Dict[str, Any]]:
    """按编辑后的目录重建 EPUB，返回 (字节流, 报告)。

    `sink` 给定时**直接写入该路径**，返回值里的字节流为空串（bytes 为 0）。
    以前一律先写 io.BytesIO 再 getvalue()，等于把整本复制一份：200 MB 的
    图文书保存峰值 400 MB。真写盘的场景用 sink 可以省掉这一份。
    """
    report: Dict[str, Any] = {"removed_files": [], "created_nav": False,
                              "created_ncx": False, "reordered_spine": False,
                              "synced_headings": 0, "added_files": [], "warnings": [],
                              "pruned_manifest": 0, "pruned_spine": 0, "fixed_uid": False,
                              "href_canon": 0,
                              "version_from": str(book.version),
                              "version_to": str(book.version),
                              "upgraded": False, "upgraded_docs": 0}
    new_files = new_files or {}
    new_manifest = new_manifest or []
    spine_append = spine_append or []

    files = _BookFiles(book)
    order: List[str] = [n for n in book.order]

    opf_doc = parse_xml(book.opf_text)
    pkg = _find_first(opf_doc, "package")
    if pkg is None:
        raise ValueError("OPF 解析失败")
    # 用新文档重新收集 manifest
    manifest_nodes = []
    mf = first_child(pkg, "manifest")
    if mf is not None:
        # 与 EpubBook.href_space() 同义：包内条目 + 本次会话新建（尚未落盘）的条目
        entries_all = set(files) | set(new_files) | book.href_space()
        for it in child_els(mf, "item"):
            res = resolve_entry(book.opf_dir, it.get("href") or "", entries_all)
            manifest_nodes.append({
                "id": it.get("id") or "", "href": it.get("href") or "",
                "path": res[0] if res else (it.get("href") or ""),
                "media_type": it.get("media-type") or "",
                "properties": it.get("properties") or "",
                "node": it,
            })

    # 0) manifest href 规范化：写盘一律用合法 URL 写法（与 nav/NCX 的 href_of 一致）。
    #    解析时我们容忍「照抄 ZIP 条目名」的写法（见 resolve_entry），但写出去的
    #    必须是 URL：否则 nav 里是规范写法、manifest 里是字面名，两者对不上，
    #    EPUBCheck 会额外报一条 RSC-008（nav 引用的资源未在 manifest 声明）。
    #    已存在同名 href 时跳过——那种情况该由 repair 的合并规则处理，
    #    导出不该擅自制造 OPF-074。
    _taken = {(it.get("href") or "") for it in child_els(mf, "item")} if mf is not None else set()
    for m in manifest_nodes:
        node = m["node"]
        old_href = node.get("href") or ""
        path = m["path"]
        if not old_href or not path or path not in files and path not in new_files:
            continue
        canon = href_for(relative_path(book.opf_dir, path))
        if canon == old_href or canon in _taken:
            continue
        _taken.discard(old_href)
        _taken.add(canon)
        node.set("href", canon)
        report["href_canon"] = report.get("href_canon", 0) + 1

    # 1) 物理删除
    alive = collect_files(toc)
    removed_paths = set()
    for r in removed:
        if r.get("path") in alive:
            continue
        m = next((x for x in manifest_nodes if x["path"] == r.get("path") or x["id"] == r.get("item_id")), None)
        if m is not None:
            _remove_manifest_item(pkg, m["node"])
            _remove_spine_ref(pkg, m["id"])
            manifest_nodes.remove(m)
        guide = first_child(pkg, "guide")
        if guide is not None:
            for ref in list(child_els(guide, "reference")):
                res = resolve_href(book.opf_dir, ref.get("href") or "")
                if res and res[0] == r.get("path"):
                    detach(guide, ref)
        if r.get("path") in files:
            del files[r["path"]]
            report["removed_files"].append(r["path"])
        removed_paths.add(r.get("path"))
    if removed_paths:
        order = [p for p in order if p not in removed_paths]

    # 1.5) 丢弃空大标题（规范无合法写法）
    drop_counter = [0]
    toc = _drop_empty_groups(clone_toc(toc), drop_counter)
    if drop_counter[0]:
        report["warnings"].append("有 %d 个空大标题未写入目录（大标题必须至少含一个子项）"
                                 % drop_counter[0])

    # 1.6) 没有正文的大标题 → 补一页卷标题页（见 make_volume_pages 里的说明）
    vol_pages = make_volume_pages(toc, book, files, order,
                                  str(target_version or book.version))
    report["volume_pages"] = [dict(v) for v in vol_pages]

    # 2) 目录文件路径（EPUB2 不凭空创建 nav，避免 OEBPS 2.0 校验报错）
    target_version = (target_version or "").strip() or None
    upgrading = bool(target_version and str(target_version) != str(book.version))
    version = str(target_version or book.version)
    is_epub2 = version.startswith("2")
    if upgrading:
        pkg.set("version", version)
        report["version_to"] = version
        report["upgraded"] = True
    nav_path = book.nav_path
    ncx_path = book.ncx_path
    if not nav_path and not is_epub2:
        nav_path = (book.opf_dir + "/nav.xhtml") if book.opf_dir else "nav.xhtml"
        report["created_nav"] = True
    if not ncx_path:
        ncx_path = (book.opf_dir + "/toc.ncx") if book.opf_dir else "toc.ncx"
        report["created_ncx"] = True
    nav_dir = dirname(nav_path) if nav_path else book.opf_dir
    ncx_dir = dirname(ncx_path)

    def _pending_source(path: str) -> Optional[bytes]:
        """读取即将写出的文档当前内容：会话内改过的（new_files）优先于原包。

        以前这一步只读 `files`（原包）——会话里对 nav.xhtml 的修改（例如
        标准化写入的 landmarks）在导出时会被原包旧内容覆盖、丢弃。
        """
        if path in new_files:
            return new_files[path]
        if path in files:
            return files[path]
        return None

    # 3) nav
    if nav_path:
        nav_src = _pending_source(nav_path)
        if report["created_nav"] or nav_src is None:
            nav_text = build_nav_text(toc, nav_dir, book.metadata.get("title") or "目录")
        else:
            old = _decode_xml_text(nav_src)
            nav_text = write_nav_text(old, toc, nav_dir, set(files) | set(new_files))
            if nav_text is None:
                nav_text = build_nav_text(toc, nav_dir, book.metadata.get("title") or "目录")
        files[nav_path] = _fix_xml_decl(nav_text).encode("utf-8")
        if nav_path not in order:
            order.append(nav_path)

    # 4) ncx
    ncx_src = _pending_source(ncx_path)
    if ncx_src is not None:
        old_ncx = _decode_xml_text(ncx_src)
        ncx_text = write_ncx_text(old_ncx, toc, ncx_dir) or build_ncx_text(toc, ncx_dir, book.metadata)
    else:
        ncx_text = build_ncx_text(toc, ncx_dir, book.metadata)
    files[ncx_path] = _fix_xml_decl(ncx_text).encode("utf-8")
    if ncx_path not in order:
        order.append(ncx_path)

    # 5) manifest 中确保 nav / ncx 存在
    spine_el = first_child(pkg, "spine")
    nav_node = None
    nav_id = "nav"
    if nav_path:
        nav_id = next((m["id"] for m in manifest_nodes if m["path"] == nav_path), "nav")
        nav_node = _ensure_manifest_item(pkg, nav_id,
                                         href_for(relative_path(book.opf_dir, nav_path)),
                                         "application/xhtml+xml", "nav")
    ncx_id = next((m["id"] for m in manifest_nodes if m["path"] == ncx_path), "ncx")
    ncx_node = _ensure_manifest_item(pkg, ncx_id,
                                     href_for(relative_path(book.opf_dir, ncx_path)),
                                     "application/x-dtbncx+xml")
    if spine_el is not None and ncx_node is not None:
        spine_el.set("toc", ncx_node.get("id") or ncx_id)

    # 5.1) 卷首页登记进 manifest（id 冲突时 _ensure_manifest_item 会另起一个）
    vol_ids: List[str] = []
    for k, vp in enumerate(vol_pages, 1):
        node = _ensure_manifest_item(pkg, "vol%d" % k,
                                     href_for(relative_path(book.opf_dir, vp["path"])),
                                     "application/xhtml+xml")
        if node is not None and node.get("id"):
            vol_ids.append(node.get("id"))

    # 5.5) 新增文件（如 TXT 转换出的章节）
    for path, data in new_files.items():
        files[path] = data
        if path not in order:
            order.append(path)
        report["added_files"].append(path)

    for item in new_manifest:
        _ensure_manifest_item(pkg, item["id"], href_for(relative_path(book.opf_dir, item["path"])),
                              item.get("media_type") or "application/xhtml+xml",
                              item.get("properties") or "")

    if vol_ids:
        spine_append = list(spine_append) + vol_ids

    if spine_append and spine_el is not None:
        pre = _opf_prefix(pkg, "itemref")
        existing = {ir.get("idref") for ir in child_els(spine_el, "itemref")}
        for idref in spine_append:
            if idref in existing:
                continue
            spine_el.children.extend([tx("\n    "), el(pre + "itemref", {"idref": idref}), tx("\n  ")])
            existing.add(idref)

    # 5.8) 修复：清理指向不存在文件的 manifest 项与失效 spine 引用
    if prune_broken:
        mf_el = first_child(pkg, "manifest")
        if mf_el is not None:
            entries = set(files) | set(new_files)
            for it in list(child_els(mf_el, "item")):
                res = resolve_entry(book.opf_dir, it.get("href") or "", entries)
                path = res[0] if res else ""
                if path and path not in files:
                    _remove_spine_ref(pkg, it.get("id") or "")
                    detach(mf_el, it)
                    report["pruned_manifest"] += 1
            valid_ids = {it.get("id") for it in child_els(mf_el, "item")}
            sp_el = first_child(pkg, "spine")
            if sp_el is not None:
                for ir in list(child_els(sp_el, "itemref")):
                    if (ir.get("idref") or "") not in valid_ids:
                        detach(sp_el, ir)
                        report["pruned_spine"] += 1
        report["fixed_uid"] = _fix_unique_identifier(pkg)

    # 5.9) EPUB2 → EPUB3 升级：补 dcterms:modified、cover-image 属性、统一文档头
    upgraded_docs = 0
    if upgrading and not is_epub2:
        touch_modified = True
        md_el = first_child(pkg, "metadata")
        mf_el = first_child(pkg, "manifest")
        cover_id = None
        if md_el is not None:
            for m in child_els(md_el, "meta"):
                if (m.get("name") or "") == "cover":
                    cover_id = m.get("content")
        if cover_id and mf_el is not None:
            for it in child_els(mf_el, "item"):
                if (it.get("id") or "") == cover_id:
                    props = (it.get("properties") or "").split()
                    if "cover-image" not in props:
                        props.append("cover-image")
                        it.set("properties", " ".join(props))
        for name in list(files.keys()):
            if not name.lower().endswith((".xhtml", ".html", ".htm")):
                continue
            text = _decode_xml_text(files[name])
            updated = _normalize_xhtml(text, False)
            if updated != text:
                files[name] = updated.encode("utf-8")
                upgraded_docs += 1

    # 6) spine 阅读顺序
    if sync_spine:
        mf2 = []
        mf_el = first_child(pkg, "manifest")
        if mf_el is not None:
            for it in child_els(mf_el, "item"):
                res = resolve_href(book.opf_dir, it.get("href") or "")
                mf2.append({"id": it.get("id") or "", "path": res[0] if res else (it.get("href") or "")})
        before = [ir.get("idref") for ir in child_els(first_child(pkg, "spine"), "itemref")] \
            if first_child(pkg, "spine") is not None else []
        _reorder_spine(pkg, mf2, flatten_files(toc))
        after = [ir.get("idref") for ir in child_els(first_child(pkg, "spine"), "itemref")] \
            if first_child(pkg, "spine") is not None else []
        report["reordered_spine"] = before != after

    # 7) 正文标题同步（可选）
    if sync_heading:
        done = set()

        def visit(n: Node) -> None:
            if n.file and not n.children and n.file not in done:
                done.add(n.file)
                if n.file in files:
                    try:
                        old = files[n.file].decode("utf-8")
                        new = _rename_in_html(old, n.title)
                        if new != old:
                            files[n.file] = new.encode("utf-8")
                            report["synced_headings"] += 1
                    except (UnicodeDecodeError, KeyError):
                        report["warnings"].append("正文标题同步失败：%s" % n.file)

        for it in _walk_nodes(toc):
            visit(it)

    # 8) 时间戳
    if touch_modified:
        _update_modified(pkg, _iso_now())

    # 9) OPF 回写
    files[book.opf_path] = _fix_xml_decl(serialize_xml(opf_doc)).encode("utf-8")

    # 10) 打包（mimetype 必须第一且不压缩）
    buf = None if sink else io.BytesIO()
    with zipfile.ZipFile(sink or buf, "w", zipfile.ZIP_DEFLATED) as zf:
        info = zipfile.ZipInfo("mimetype", date_time=datetime.now().timetuple()[:6])
        info.compress_type = zipfile.ZIP_STORED
        info.external_attr = 0o644 << 16
        zf.writestr(info, MIMETYPE_CONTENT)
        for name in order:
            if name == "mimetype" or name not in files:
                continue
            src_info = book.infos.get(name)
            new_info = zipfile.ZipInfo(name, date_time=(src_info.date_time if src_info
                                                       else datetime.now().timetuple()[:6]))
            new_info.compress_type = _compress_type_for(name, src_info)
            new_info.external_attr = (src_info.external_attr if src_info else (0o644 << 16))
            changed = files.modified(name)
            if changed is not None:
                zf.writestr(new_info, changed)
            else:
                # 一条一条地复制：峰值内存只跟单个条目有关
                with book.zf.open(name) as src, zf.open(new_info, "w") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
    if sink:
        data = b""
        report["bytes"] = os.path.getsize(sink)
    else:
        data = buf.getvalue()
        report["bytes"] = len(data)
    report["upgraded_docs"] = upgraded_docs
    report["spine_count"] = len(child_els(first_child(pkg, "spine"), "itemref")) \
        if first_child(pkg, "spine") is not None else 0
    return data, report


def _note_href_canon(report: Dict[str, Any]) -> None:
    """导出时若改写了 href 写法，在报告里留一条 warn。

    改写本身是对的（写出去必须是合法 URL，否则 EPUBCheck 报 RSC-008/RSC-001），
    但用户有权知道「这本书原本的写法不合规、我替你改了」。不提示的话，
    用户下次用别的工具打开还会遇到同样的问题，却不知道是自己那本书的毛病。
    """
    n = int(report.get("href_canon") or 0)
    if n:
        report["issues"].append({
            "level": "warn",
            "text": "导出时把 %d 个 manifest href 规范成合法 URL（文件名未改动）" % n,
        })


def _without_skipped(items, skip):
    """按 0 基索引剔除界面上手动删掉的章节（顺序与切分结果一致）"""
    if not skip:
        return list(items)
    drop = {int(i) for i in skip}
    return [c for i, c in enumerate(items) if i not in drop]


def _walk_nodes(items: List[Node]) -> Iterable[Node]:
    for n in items:
        yield n
        yield from _walk_nodes(n.children)


def _tree_from_chapters(chapters: List[Any], nodes: List[Node]) -> List[Node]:
    """按 Chapter.level 把平铺的章节节点组装成层级（卷 → 章 → 节）。

    TXT 与 DOCX 的 Chapter.level 语义一致（1 = 卷/部，2+ = 章节），所以
    「按 2 级标题切分」的 Word 文档也能得到 第二章 → 2.1 这样的嵌套目录，
    而不是全部拍平成一级。
    """
    roots: List[Node] = []
    stack: List[Tuple[int, List[Node]]] = []
    for ch, node in zip(chapters, nodes):
        level = max(1, int(getattr(ch, "level", 1) or 1))
        while stack and stack[-1][0] >= level:
            stack.pop()
        (stack[-1][1] if stack else roots).append(node)
        stack.append((level, node.children))
    return roots


# =========================================================================
# 8. 自检
# =========================================================================

def validate_bytes(data: bytes) -> List[Dict[str, str]]:
    """校验内存里的 EPUB 字节"""
    return _validate(io.BytesIO(data))


def validate_path(path: str) -> List[Dict[str, str]]:
    """校验磁盘上的 EPUB 文件（导出直写文件时用，避免把整本再读进内存）"""
    try:
        return _validate(path)
    except OSError as exc:
        return [{"level": "error", "text": "无法读取生成的文件：%s" % exc}]


def _validate(source) -> List[Dict[str, str]]:
    """对 ZipFile 可接受的任何来源（bytes 流 / 路径）做结构自检"""
    issues: List[Dict[str, str]] = []

    def ok(t): issues.append({"level": "ok", "text": t})
    def warn(t): issues.append({"level": "warn", "text": t})
    def fail(t): issues.append({"level": "error", "text": t})

    try:
        zf = zipfile.ZipFile(source)
    except Exception as exc:
        fail("无法读取生成的文件：%s" % exc)
        return issues
    infos = zf.infolist()
    names = [i.filename for i in infos]
    fileset = set(names)

    if not names or names[0] != "mimetype":
        fail("mimetype 不是第一个条目")
    else:
        info = infos[0]
        if info.compress_type != zipfile.ZIP_STORED:
            fail("mimetype 被压缩（OCF 规范要求 STORE）")
        elif info.extra:
            fail("mimetype 带 extra field（规范不允许）")
        else:
            ok("mimetype 位置、存储方式、extra field 均合规")

    if "META-INF/container.xml" not in fileset:
        fail("缺少 META-INF/container.xml")
        return issues
    cdoc = parse_xml(zf.read("META-INF/container.xml").decode("utf-8", "replace"))
    opf_path = None
    for p, _mt in [(n.get("full-path"), n.get("media-type")) for n in _iter_els(cdoc, "rootfile")]:
        if p:
            opf_path = p
            break
    if not opf_path or opf_path not in fileset:
        fail("OPF 缺失")
        return issues

    opf_doc = parse_xml(zf.read(opf_path).decode("utf-8", "replace"))
    pkg = _find_first(opf_doc, "package")
    if pkg is None:
        fail("OPF 无 package 元素")
        return issues
    opf_dir = dirname(opf_path)

    # 合规判定用**严格**解析（resolve_strict）：EPUBCheck 与阅读器都按 URL
    # 语义解码一次，解码结果不存在就是 RSC-001。容错解析（resolve_entry）只
    # 用于「打开别人的书」，拿它判合规会出现「内部 0 错误、EPUBCheck 报错」。
    manifest = []
    mf = first_child(pkg, "manifest")
    if mf is not None:
        for it in child_els(mf, "item"):
            href = it.get("href") or ""
            strict = resolve_strict(opf_dir, href)
            manifest.append({"id": it.get("id") or "", "href": href,
                             "path": strict[0] if strict else "",
                             # 容错路径只用来算「未登记文件」，不参与合规判定
                             "path_loose": (resolve_entry(opf_dir, href, fileset) or ("", ""))[0],
                             "external": strict is None,
                             "media_type": it.get("media-type") or "",
                             "properties": it.get("properties") or ""})

    missing = [m["path"] for m in manifest if not m["external"] and m["path"] not in fileset]
    if missing:
        fail("manifest 引用的文件不存在（EPUBCheck 判 RSC-001）：%s" % ", ".join(missing[:5]))
    else:
        ok("manifest %d 个资源全部存在" % (len(manifest) - sum(1 for m in manifest if m["external"])))
    remote = [m["id"] or m["path"] for m in manifest if m["external"]]
    if remote:
        ok("manifest 含 %d 个远程资源（不校验包内存在性）：%s"
           % (len(remote), ", ".join(remote[:5])))

    id_counts: Dict[str, int] = {}
    for m in manifest:
        if m["id"]:
            id_counts[m["id"]] = id_counts.get(m["id"], 0) + 1
    dup_ids = sorted(k for k, v in id_counts.items() if v > 1)
    if dup_ids:
        # manifest id 在包内必须唯一；EPUBCheck 判 RSC-005
        fail("manifest 里有重复的 id：%s" % ", ".join(dup_ids[:5]))
    elif manifest:
        ok("manifest id 无重复")
    no_id = sum(1 for m in manifest if not m["id"])
    if no_id:
        fail("manifest 里有 %d 个条目缺少 id（id 必填）" % no_id)

    # 同一文件被重复登记为多个条目
    path_counts: Dict[str, int] = {}
    for m in manifest:
        if not m["external"] and m["path"]:
            path_counts[m["path"]] = path_counts.get(m["path"], 0) + 1
    dup_paths = sorted(p for p, v in path_counts.items() if v > 1)
    if dup_paths:
        warn("manifest 里 %d 个文件被重复登记：%s" % (len(dup_paths), ", ".join(dup_paths[:5])))

    # 同一个 href 被声明两次：EPUBCheck 判 OPF-074（error），不是警告。
    # 与上面的「解码后路径重复」分开判：后者可能只是两个不同拼写，未必真重复。
    href_counts: Dict[str, int] = {}
    for it in child_els(mf, "item") if mf is not None else []:
        href_counts[it.get("href") or ""] = href_counts.get(it.get("href") or "", 0) + 1
    dup_hrefs = sorted(h for h, v in href_counts.items() if h and v > 1)
    if dup_hrefs:
        fail("manifest 里有 %d 个 href 被重复声明（EPUBCheck 判 OPF-074）：%s"
             % (len(dup_hrefs), ", ".join(dup_hrefs[:5])))

    # href 里出现裸空格等非法字符：EPUBCheck 判 RSC-020（error）
    illegal = []
    for it in child_els(mf, "item") if mf is not None else []:
        href = it.get("href") or ""
        if not href or _is_external_href(href):
            continue
        if any(ch in href for ch in (" ", "\t", "\n", "[", "]", "|")):
            illegal.append(href)
    if illegal:
        fail("manifest 里有 %d 个 href 含非法字符（空格 / 方括号 / 竖线，EPUBCheck 判 RSC-020）：%s"
             % (len(illegal), ", ".join(illegal[:5])))

    # 包内存在但没登记进 manifest 的文件（mimetype / META-INF / OPF 自身除外）
    # 用容错路径算「已登记」：字面名写法虽然不合规（上面已判 error），
    # 但它确实登记了那个文件，不该再重复报一条「未登记」。
    registered = {m["path"] for m in manifest} | {m["path_loose"] for m in manifest}
    orphans = [n for n in names
               if n not in registered and n not in (opf_path, "mimetype")
               and not n.startswith("META-INF/") and not n.endswith("/")]
    if orphans:
        warn("包内 %d 个文件未登记到 manifest：%s" % (len(orphans), ", ".join(orphans[:5])))

    spine = []
    sp = first_child(pkg, "spine")
    if sp is not None:
        ids = {m["id"] for m in manifest}
        for ir in child_els(sp, "itemref"):
            if ir.get("idref") not in ids:
                fail("spine 引用不存在的 id：%s" % ir.get("idref"))
            else:
                spine.append(ir.get("idref"))
    if not spine:
        # OPF 规范要求 spine 至少包含一个 itemref，空目录的书大多数阅读器打不开
        fail("spine 里没有任何正文条目（EPUB 要求至少一项）")
    else:
        ok("spine 共 %d 项" % len(spine))

    nav_item = next((m for m in manifest if "nav" in (m["properties"] or "").split()), None)
    if nav_item is None:
        warn("未找到 EPUB3 nav 文档")
    elif nav_item["path"] not in fileset:
        fail("nav 文档不存在：%s" % nav_item["path"])
    else:
        doc = parse_xml(zf.read(nav_item["path"]).decode("utf-8", "replace"))
        nav = _find_toc_nav(doc)
        if nav is None:
            fail("nav 文档缺少 epub:type=\"toc\"")
        else:
            links = [a.get("href") for a in _iter_els(nav, "a")]
            bad = []
            remote_links = 0
            for h in links:
                res = resolve_strict(dirname(nav_item["path"]), h or "")
                if res is None:
                    remote_links += 1
                elif res[0] not in fileset:
                    bad.append(h or "")
            if bad:
                fail("nav 链接失效：%s" % ", ".join(bad[:5]))
            elif not links:
                # nav 里的 ol 至少要有一个 li，空目录会被阅读器判为无效
                fail("nav.xhtml 目录里没有任何条目（至少需要一项）")
            else:
                ok("nav.xhtml 目录 %d 个链接全部可达%s"
                   % (len(links), ("（含 %d 个远程链接，不校验包内存在性）" % remote_links)
                      if remote_links else ""))

    ncx_item = next((m for m in manifest if m["media_type"] == "application/x-dtbncx+xml"), None)
    if ncx_item is None:
        warn("未找到 toc.ncx（EPUB2 阅读器可能无目录）")
    elif ncx_item["path"] not in fileset:
        fail("toc.ncx 不存在")
    else:
        doc = parse_xml(zf.read(ncx_item["path"]).decode("utf-8", "replace"))
        points = list(_iter_els(doc, "navPoint"))
        link_bad = 0
        missing_content = 0
        remote_content = 0
        orders: List[int] = []
        for p in points:
            try:
                orders.append(int(p.get("playOrder") or 0))
            except ValueError:
                orders.append(0)
            c = first_child(p, "content")
            if c is None:
                missing_content += 1
                continue
            res = resolve_strict(dirname(ncx_item["path"]), c.get("src") or "")
            if res is None:
                remote_content += 1
            elif res[0] not in fileset:
                link_bad += 1
        # 同一目标必须共用同一 playOrder（EPUBCheck 强制），因此序列允许"回跳"，
        # 例如同一章在目录出现两次时为 1,2,3,1 —— 只要求取值集合是连续的 1..max。
        order_bad = 0
        if not points:
            # NCX DTD 要求 navMap 至少包含一个 navPoint
            fail("toc.ncx 的目录里没有任何条目（至少需要一项）")
        elif not orders or min(orders) < 1:
            order_bad += 1
        if orders and sorted(set(orders)) != list(range(1, max(orders) + 1)):
            order_bad += 1
        if missing_content:
            fail("NCX 有 %d 个 navPoint 缺少 content" % missing_content)
        if order_bad:
            fail("NCX playOrder 序号异常（不连续或乱序）")
        else:
            ok("NCX %d 个节点，playOrder 连续" % len(points))
        if link_bad:
            fail("NCX 有 %d 个链接失效" % link_bad)
        else:
            ok("NCX 链接全部可达%s"
               % (("（含 %d 个远程链接，不校验包内存在性）" % remote_content)
                  if remote_content else ""))
    # 元数据（真实检查，不做装饰）
    md = first_child(pkg, "metadata")
    version = pkg.get("version") or ""
    if md is not None:
        if version.startswith("3"):
            mod = ""
            for m in child_els(md, "meta"):
                if (m.get("property") or "") == "dcterms:modified":
                    mod = text_of(m).strip()
                    break
            if not mod:
                fail("EPUB3 缺少 dcterms:modified")
            elif not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", mod):
                fail("dcterms:modified 格式不合法：%s" % mod)
            else:
                ok("dcterms:modified 格式正确：%s" % mod)
        uid = pkg.get("unique-identifier")
        if uid:
            hit = any((x.get("id") or "") == uid
                      for x in child_els(md) if local_name(x.name) == "identifier")
            if hit:
                ok("unique-identifier 指向存在的 dc:identifier")
            else:
                fail("unique-identifier 找不到对应的 dc:identifier（id=%s）" % uid)
        # 必填 dc 字段必须有非空文本：空的 <dc:title/> 会被 EPUBCheck 判 RSC-005
        for name, label in (("title", "书名"), ("language", "语言"), ("identifier", "标识符")):
            els = [c for c in child_els(md) if local_name(c.name) == name]
            if not els:
                warn("缺少 dc:%s（%s）" % (name, label))
            elif not any(text_of(c).strip() for c in els):
                fail("dc:%s 为空（%s 必须有内容）" % (name, label))
            else:
                ok("dc:%s 非空" % name)
        # 封面标记指向不存在的条目
        id_set = {m["id"] for m in manifest}
        for m in child_els(md, "meta"):
            if (m.get("name") or "") == "cover":
                cid = m.get("content") or ""
                if cid and cid not in id_set:
                    warn('封面标记（meta name="cover"）指向不存在的条目：%s' % cid)

    # 正文文档必须能被解析：坏 XML（含未定义实体）会让阅读器整章空白，
    # 而宽松解析器看不出来——这里按严格 XML 判定
    broken: List[str] = []
    checked = 0
    for m in manifest:
        if m["external"] or m["media_type"] != "application/xhtml+xml":
            continue
        if m["path"] not in fileset:
            continue
        err = _strict_parse_error(zf.read(m["path"]))
        if err:
            broken.append("%s（%s）" % (m["path"], err))
        else:
            checked += 1
    if broken:
        fail("正文文档无法解析：%s" % "；".join(broken[:3]))
    elif checked:
        ok("%d 篇正文文档均可解析" % checked)
    return issues


# =========================================================================
# 9. 编辑会话（供 CLI 与 GUI 复用）
# =========================================================================

def typed_paragraphs(text: str, para_mode: str = "auto") -> Tuple[List[str], str]:
    """把用户直接输入的正文切成段落，返回 (段落列表, 实际使用的模式)。

    auto：正文里有空行就按空行分段（粘贴排版好的文本），否则每行一段（手打小说）。
    供「添加章节」落盘与界面字数统计共用，保证两边算出来的段落完全一致。
    """
    try:
        import txtconv  # type: ignore
    except ImportError:  # pragma: no cover - 单独运行 src 目录时的兜底
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import txtconv  # type: ignore

    body = txtconv.normalize_text(text or "")
    mode = para_mode if para_mode in ("blank", "line", "indent") else (
        "blank" if re.search(r"\n[ \t\u3000]*\n", body) else "line")
    if not body.strip():
        return [], mode
    chapters, _ = txtconv.split_chapters(body, "_", mode="none", para_mode=mode)
    return (chapters[0].paragraphs if chapters else []), mode


# =========================================================================
# 8.5 正文段落编辑（阅读窗口「编辑正文」用）
# =========================================================================

_EDIT_BLOCK_TAGS = ("p", "h1", "h2", "h3", "h4", "h5", "h6",
                    "li", "blockquote", "pre", "dt", "dd", "figcaption",
                    "td", "th")
_EDIT_INLINE_TAGS = ("b", "i", "u", "em", "strong", "span", "br", "a", "small",
                     "sub", "sup", "code", "font", "abbr", "cite", "q", "s",
                     "strike", "tt", "wbr")
_EDIT_HEADING_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6")


def _edit_body(html: str) -> Tuple[X, X]:
    """解析并取出 <body>；找不到时报可读错误。"""
    doc = parse_xml(html)
    body = _find_first(doc, "body")
    if body is None:
        raise ValueError("找不到正文（<body>），无法编辑")
    return doc, body


def _edit_blocks(body: X) -> List[X]:
    """按文档顺序取「最内层」块级元素（不再包含其他块级元素），一块 = 一段。"""
    out: List[X] = []

    def visit(n: X) -> None:
        kids = [c for c in n.children if c.kind == "element"]
        block_kids = [c for c in kids if local_name(c.name) in _EDIT_BLOCK_TAGS]
        if local_name(n.name) in _EDIT_BLOCK_TAGS and not block_kids:
            out.append(n)
            return
        for c in kids:
            visit(c)

    for c in body.children:
        if c.kind == "element":
            visit(c)
    return out


def _edit_text(n: X) -> str:
    """块内文本（压缩空白，用于展示与「未改动」判断）。"""
    return re.sub(r"\s+", " ", text_of(n)).strip()


def _edit_block_plain(n: X) -> bool:
    """块里只有文字与行内格式（没有图片/表格等）时可安全整体重建。"""
    ok = True

    def visit(x: X) -> None:
        nonlocal ok
        if not ok:
            return
        for c in x.children:
            if c.kind == "element":
                if local_name(c.name) not in _EDIT_INLINE_TAGS:
                    ok = False
                    return
                visit(c)

    visit(n)
    return ok


def chapter_text_of(html: str) -> str:
    """把正文按段落提取成纯文本（段之间空行分隔），供编辑框展示。"""
    _doc, body = _edit_body(html)
    blocks = _edit_blocks(body)
    if not blocks:
        raise ValueError("正文里没有可编辑的段落")
    return "\n\n".join(_edit_text(b) for b in blocks)


def _block_text_nodes(block: X) -> List[X]:
    """块内所有承载文字的文本节点（按文档顺序，含行内标签内部的）"""
    out: List[X] = []

    def walk_text(n: X) -> None:
        for c in n.children:
            if c.kind == "text":
                out.append(c)
            elif c.kind == "element" and local_name(c.name) in _EDIT_INLINE_TAGS:
                walk_text(c)

    walk_text(block)
    return out


def _rewrite_block_text(block: X, new_text: str) -> None:
    """把整段文字写回块内，同时尽量保留原有的行内标签位置。

    做法：按各文本节点原有字数占总字数的比例，把新文字切分回这些节点。
    这样 `<p>前<strong>粗</strong>后</p>` 改成「前中后」得到
    `<p>前<strong>中</strong>后</p>` —— 加粗仍在中间，且**不会**像早先那样
    把旧的「粗」追加到新文字后面（那是文本重复的来源）。
    """
    nodes = _block_text_nodes(block)
    total = sum(len(n.value or "") for n in nodes)
    if not nodes or total <= 0:
        media = [c for c in block.children
                 if c.kind == "element" and local_name(c.name) not in _EDIT_INLINE_TAGS]
        block.children = [tx(new_text)] + media
        return
    length = len(new_text)
    shares = [(len(n.value or "") * length) // total for n in nodes]
    rest = length - sum(shares)
    i = 0
    while rest > 0:                       # 余数从前往后补，保证拼起来正好是全文
        shares[i % len(shares)] += 1
        rest -= 1
        i += 1
    pos = 0
    for node, share in zip(nodes, shares):
        node.value = new_text[pos:pos + share]
        pos += share


def apply_chapter_text(html: str, text: str) -> Tuple[str, Dict[str, Any]]:
    """把编辑后的段落文本写回 XHTML，返回 (新 html, 报告)。

    · 段数与原文一致：逐段替换文字，行内标签（加粗/斜体/图片）原位保留；
    · 段数不一致且全是纯文字段落：按新段落重建 <body>（首段沿用原标题级别）；
    · 段数不一致但含图片/表格：拒绝并说明原因（防止误删内容）。
    """
    doc, body = _edit_body(html)
    blocks = _edit_blocks(body)
    if not blocks:
        raise ValueError("正文里没有可编辑的段落")

    paras = [p.strip() for p in re.split(r"\n\s*\n", text or "")]
    paras = [p for p in paras if p]
    if not paras:
        raise ValueError("正文内容不能为空")

    rebuilt = False
    if len(paras) == len(blocks):
        for b, para in zip(blocks, paras):
            if para != _edit_text(b):
                _rewrite_block_text(b, para)
    else:
        if any(not _edit_block_plain(b) for b in blocks):
            raise ValueError(
                "修改后的段落数（%d）与原文（%d）不一致，且本章含图片/表格等复杂内容，"
                "无法安全重建；请保持段落数一致后再保存"
                % (len(paras), len(blocks)))
        first = local_name(blocks[0].name)
        tag0 = first if first in _EDIT_HEADING_TAGS else "p"
        children: List[X] = []
        for i, para in enumerate(paras):
            if i:
                children.append(tx("\n"))
            children.append(el(tag0 if i == 0 else "p", None, [tx(para)]))
        body.children = children
        rebuilt = True

    return serialize_xml(doc), {"paragraphs": len(paras), "rebuilt": rebuilt,
                                "blocks": len(blocks)}


# =========================================================================
# 8.6 EPUB 3 标准化辅助（校验页「标准化」按钮 / CLI standardize 共用）
# =========================================================================
_EPUB3_NS = "http://www.idpf.org/2007/opf"
_DC_NS = "http://purl.org/dc/elements/1.1/"
_XHTML_NS = "http://www.w3.org/1999/xhtml"
_EPUB_OPS_NS = "http://www.idpf.org/2007/ops"
_SVG_NS = "http://www.w3.org/2000/svg"
_MATHML_NS = "http://www.w3.org/1998/Math/MathML"
#: EPUB 3 保留前缀：property / scheme 里用到时不需要在 package 上声明
_RESERVED_PREFIXES = frozenset(("a11y", "dcterms", "epub", "marc", "media", "onix",
                                "rendition", "schema", "xsd"))
_MODIFIED_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_XML_ID_RE = re.compile(r"^[^\W\d][\w.-]*$", re.UNICODE)
_STD_DC_NAMES = ("title", "creator", "contributor", "publisher", "date",
                 "description", "subject", "language", "identifier", "source",
                 "relation", "coverage", "rights", "type", "format")
#: EPUB 3 定义的 manifest properties（其余 token 会被 EPUBCheck 判 OPF-027 未定义）
_STD_MANIFEST_PROPS = frozenset(("cover-image", "data-nav", "mathml", "nav",
                                 "remote-resources", "scripted", "svg"))
#: guide 的 type → EPUB 3 landmarks 的 epub:type（两者词表不同，必须映射）
_STD_GUIDE_TO_LANDMARK = {
    "cover": "cover", "toc": "toc", "text": "bodymatter", "start": "bodymatter",
    "title-page": "titlepage", "titlepage": "titlepage", "copyright": "copyright-page",
    "copyright-page": "copyright-page", "acknowledgments": "acknowledgements",
    "acknowledgements": "acknowledgements", "bibliography": "bibliography",
    "glossary": "glossary", "index": "index", "loi": "loi", "lot": "lot",
    "notes": "notes", "preface": "preface", "foreword": "foreword",
    "dedication": "dedication", "epigraph": "epigraph", "colophon": "colophon",
    "appendix": "appendix",
}
_STD_LANDMARK_LABELS = {
    "cover": "封面", "toc": "目录", "bodymatter": "正文", "backmatter": "后记",
    "titlepage": "扉页", "copyright-page": "版权页", "acknowledgements": "致谢",
    "bibliography": "参考书目", "glossary": "术语表", "index": "索引", "loi": "插图目录",
    "lot": "表格目录", "notes": "注释", "preface": "前言", "foreword": "前言",
    "dedication": "献词", "epigraph": "题词", "colophon": "版本记录", "appendix": "附录",
}
#: 远程资源引用（CSS 的 url()/@import、标记里的 href/src）
_REMOTE_REF_RE = re.compile(
    r"""(?:url\(\s*['"]?|@import\s+['"]?|(?:xlink:)?href\s*=\s*['"]|src\s*=\s*['"])(?:https?:)?//""",
    re.I)


def _std_language(raw: str) -> str:
    """把 zh_CN / EN-us / zh-Hans-cn 之类的写法规范成 BCP 47 形式；非法返回空串"""
    tag = re.sub(r"\s+", "", str(raw or "")).replace("_", "-")
    parts = [p for p in tag.split("-") if p]
    if not parts or not re.fullmatch(r"[A-Za-z]{2,3}", parts[0]):
        return ""
    out = [parts[0].lower()]
    for p in parts[1:]:
        if re.fullmatch(r"[A-Za-z]{4}", p):
            out.append(p.title())
        elif re.fullmatch(r"[A-Za-z]{2}", p):
            out.append(p.upper())
        elif re.fullmatch(r"[A-Za-z0-9]{1,8}", p):
            out.append(p.lower())
        else:
            return ""
    return "-".join(out)


def _std_date(raw: str) -> str:
    """把常见日期写法（2020年5月1日 / 2020/5/1 / 20200501 / 2020-05）规范成 ISO 8601。

    认不出的返回空串（调用方保留原文，不擅自丢出版日期）。
    """
    s = (raw or "").strip()
    if not s:
        return ""
    m = re.fullmatch(r"(\d{4})(?:[-/.](\d{1,2})(?:[-/.](\d{1,2}))?)?", s)
    if m is None:
        m = re.fullmatch(r"(\d{4})年(?:\s*(\d{1,2})月(?:\s*(\d{1,2})日)?)?", s)
    if m is None:
        m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", s)
    if m is None:
        return ""
    y, mo, d = m.group(1), m.group(2), m.group(3)
    if mo is not None and not 1 <= int(mo) <= 12:
        return ""
    if d is not None:
        try:
            datetime(int(y), int(mo), int(d))
        except ValueError:
            return ""
    out = y
    if mo is not None:
        out += "-%02d" % int(mo)
        if d is not None:
            out += "-%02d" % int(d)
    return out


def _std_media_type(path: str) -> str:
    """按扩展名给出 EPUB 3 合法的媒体类型；未知返回空串"""
    ext = posixpath.splitext(path)[1].lower()
    if ext == ".ncx":
        return "application/x-dtbncx+xml"
    if ext in (".xhtml", ".html", ".htm"):
        return "application/xhtml+xml"
    if ext == ".css":
        return "text/css"
    return MEDIA_BY_EXT.get(ext) or _MEDIA_TYPES.get(ext) or ""


def _std_unique_id(base: str, used: Set[str]) -> str:
    """生成合法且未被占用的 XML id（NCName：不含冒号、不以数字开头）"""
    base = re.sub(r"[^\w.-]", "-", base or "").strip(".-")
    if not base:
        base = "id"
    if not _XML_ID_RE.match(base):
        base = "id-" + base
    cand = base
    k = 2
    while cand in used:
        cand = "%s-%d" % (base, k)
        k += 1
    used.add(cand)
    return cand


def _std_normalize_xhtml(data: bytes, language: str = "", fallback_title: str = "",
                         force_epub_ns: bool = False, src_path: str = "",
                         rename_map: Optional[Dict[str, str]] = None,
                         ) -> Tuple[Optional[bytes], Dict[str, bool]]:
    """把一篇 XHTML 规范成 EPUB 3（HTML5）文档；无法解析返回 (None, flags)。

    返回 (新字节, 特征)。特征 = 是否内联 svg / mathml / 脚本 / 引用远程资源，
    供 manifest 的 properties 使用。函数是幂等的：对输出再跑一遍结果不变。
    只做确定性改写（DOCTYPE、命名空间、lang、charset、title、head/body、
    svg/math 命名空间），不改正文内容与样式。
    """
    flags = {"svg": False, "mathml": False, "scripted": False, "remote": False}
    text = _decode_xml_text(data)
    if _strict_parse_error(data) is not None:
        cleaned = _try_clean_xhtml(data)
        if cleaned is None:
            return None, flags
        text = _decode_xml_text(cleaned)
    try:
        doc = parse_xml(text)
    except Exception:
        return None, flags
    html = None
    for c in doc.children:
        if c.kind == "element" and local_name(c.name) == "html":
            html = c
            break
    if html is None:
        return None, flags

    uses_epub = bool(force_epub_ns)

    def scan(n: X) -> None:
        nonlocal uses_epub
        ln = local_name(n.name)
        if n.name.startswith("epub:"):
            uses_epub = True
        if ln == "svg":
            flags["svg"] = True
        elif ln == "math":
            flags["mathml"] = True
        elif ln == "script":
            flags["scripted"] = True
        for k, v in n.attrs:
            if k.startswith("epub:"):
                uses_epub = True
            kl = local_name(k).lower()
            val = (v or "").strip().lower()
            if (ln in ("img", "audio", "video", "source", "track", "iframe", "embed",
                       "input", "link", "image", "use", "script", "object")
                    and kl in ("src", "poster", "href", "data")
                    and val.startswith(("http://", "https://", "//"))):
                    flags["remote"] = True
            if kl == "style" and _REMOTE_REF_RE.search(v or ""):
                flags["remote"] = True
        if ln == "style":
            # <style>@import url(https://…)</style> 没有属性，必须检查文本内容；
            # 只看标签属性会漏标 remote-resources。
            for c in n.children:
                if c.kind in ("text", "cdata") and _REMOTE_REF_RE.search(c.value or ""):
                    flags["remote"] = True
        for c in n.children:
            if c.kind == "element":
                scan(c)

    for c in html.children:
        if c.kind == "element":
            scan(c)

    # --- 根元素：命名空间 / lang / epub 前缀 ---
    if html.get("xmlns") != _XHTML_NS:
        html.set("xmlns", _XHTML_NS)
    for c in html.children:
        if c.kind == "element" and local_name(c.name) == "svg":
            c.set("xmlns", _SVG_NS)
        elif c.kind == "element" and local_name(c.name) == "math":
            c.set("xmlns", _MATHML_NS)
    want_lang = (_std_language(html.get("xml:lang") or "")
                 or _std_language(html.get("lang") or "")
                 or _std_language(language))
    if want_lang:
        if (html.get("xml:lang") or "") != want_lang:
            html.set("xml:lang", want_lang)
        if (html.get("lang") or "") != want_lang:
            html.set("lang", want_lang)
    if uses_epub and html.get("xmlns:epub") != _EPUB_OPS_NS:
        html.set("xmlns:epub", _EPUB_OPS_NS)

    # --- head / body ---
    head = first_child(html, "head")
    body = first_child(html, "body")
    if body is None:
        body = el("body")
        moved = [c for c in list(html.children)
                 if c.kind == "element" and c is not head and local_name(c.name) != "body"]
        for c in moved:
            detach(html, c)
        for c in moved:
            body.children.extend([tx("\n  "), c])
        if moved:
            body.children.append(tx("\n"))
        html.children.append(body)
    if head is None:
        head = el("head")

    # 标题：优先取正文第一个标题作兜底
    fallback = (fallback_title or "").strip()
    if not fallback:
        for level in range(1, 7):
            for c in _iter_els(body, "h%d" % level):
                fallback = text_of(c).strip()
                if fallback:
                    break
            if fallback:
                break
    if not fallback:
        fallback = "未命名"

    # 规范化 head：去掉旧 charset 声明，统一重建为
    # <head><meta charset="utf-8"/>\n    <title>…</title> + 其余子节点
    rest: List[X] = []
    title_node = None
    for c in head.children:
        if c.kind == "text":
            continue                      # head 里的纯空白/杂文本不进 rest
        if c.kind == "element" and local_name(c.name) == "meta":
            if (c.get("charset") is not None
                    or (c.get("http-equiv") or "").strip().lower() == "content-type"):
                continue
        if c.kind == "element" and local_name(c.name) == "title":
            if title_node is None:
                title_node = c
            continue
        rest.append(c)
    if title_node is None:
        title_node = el("title", children=[tx(fallback)])
    elif not text_of(title_node).strip():
        title_node.children = [tx(fallback)]
    head.children = [el("meta", {"charset": "utf-8"}), tx("\n    "), title_node]
    for c in rest:
        head.children.extend([tx("\n    "), c])
    head.children.append(tx("\n  "))

    # head 必须是 html 的第一个元素子节点
    first_el = next((c for c in html.children if c.kind == "element"), None)
    if first_el is not head:
        detach(html, head)
        idx = 0
        while idx < len(html.children) and html.children[idx].kind == "text":
            idx += 1
        html.children.insert(idx, head)

    # 内联 svg / math 补命名空间（整棵树）
    def fix_ns(n: X) -> None:
        ln = local_name(n.name)
        if ln == "svg" and n.get("xmlns") != _SVG_NS:
            n.set("xmlns", _SVG_NS)
        elif ln == "math" and n.get("xmlns") != _MATHML_NS:
            n.set("xmlns", _MATHML_NS)
        for c in n.children:
            if c.kind == "element":
                fix_ns(c)

    for c in html.children:
        if c.kind == "element":
            fix_ns(c)

    # 同步改写被重命名文件的引用（href/src/poster/data、style 里的 url()、<style>）
    if rename_map:
        base_dir = dirname(src_path)

        def rewrite_refs(n: X) -> None:
            for pair in n.attrs:
                kl = local_name(pair[0]).lower()
                if kl in ("href", "src", "poster", "data"):
                    newv = _std_map_ref(pair[1], base_dir, rename_map)
                    if newv is not None:
                        pair[1] = newv
                elif kl == "style" and "url(" in (pair[1] or "").lower():
                    pair[1] = _std_rewrite_css_renames(pair[1], base_dir, rename_map)
            if local_name(n.name) == "style":
                for c in n.children:
                    if c.kind in ("text", "cdata") and "url(" in (c.value or "").lower():
                        c.value = _std_rewrite_css_renames(c.value, base_dir, rename_map)
            for c in n.children:
                if c.kind == "element":
                    rewrite_refs(c)

        rewrite_refs(html)

    try:
        out = ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
               + serialize_xml(html) + "\n").encode("utf-8")
    except Exception:
        return None, flags
    if _strict_parse_error(out) is not None:
        return None, flags
    return out, flags


def _std_scan_remote_markup(text: str) -> Tuple[bool, bool]:
    """扫描 CSS / SVG 文本：返回 (引用远程资源, 含脚本)"""
    remote = bool(_REMOTE_REF_RE.search(text or ""))
    scripted = bool(re.search(r"<\s*(?:[A-Za-z_][\w.-]*:)?script\b", text or "", re.I))
    return remote, scripted


_STD_CSS_URL_RE = re.compile(r"""(url\(\s*)(['"]?)([^'")]+)\2(\s*\))""", re.I)
_STD_CSS_IMPORT_RE = re.compile(r"""(@import\s+)(['"])([^'"]+)\2""", re.I)
_STD_ATTR_REF_RE = re.compile(r"""(\b(?:xlink:)?href\s*=\s*["'])([^"']+)(["'])""")


def _std_map_ref(value: str, base_dir: str, rename_map: Dict[str, str]) -> Optional[str]:
    """把一个相对引用改写到重命名后的目标；无需改写返回 None。

    重命名只动文件名、不动所在目录，所以目标解析到旧绝对路径后查表，
    再按引用方所在目录重新求相对路径（锚点 / 查询串原样保留）。
    """
    if not value or not rename_map:
        return None
    raw = value.strip()
    if raw.startswith(("#", "data:", "mailto:", "tel:", "javascript:")) or _is_external_href(raw):
        return None
    path_part, anchor = split_anchor(raw)
    query = ""
    if "?" in path_part:
        path_part, query = path_part.split("?", 1)
        query = "?" + query
    res = resolve_href(base_dir, path_part)
    if res is None:
        return None
    new_abs = rename_map.get(res[0])
    if not new_abs:
        return None
    return (encode_href(relative_path(base_dir, new_abs)) + query
            + ("#" + anchor if anchor else ""))


def _std_rewrite_css_renames(css: str, base_dir: str,
                             rename_map: Optional[Dict[str, str]]) -> str:
    """CSS 里的 url() / @import 引用随文件重命名同步改写"""
    if not rename_map or not css:
        return css

    def repl_url(m):
        newv = _std_map_ref(m.group(3), base_dir, rename_map)
        if newv is None:
            return m.group(0)
        return m.group(1) + m.group(2) + newv + m.group(2) + m.group(4)

    def repl_import(m):
        newv = _std_map_ref(m.group(3), base_dir, rename_map)
        if newv is None:
            return m.group(0)
        return m.group(1) + m.group(2) + newv + m.group(2)

    css = _STD_CSS_URL_RE.sub(repl_url, css)
    return _STD_CSS_IMPORT_RE.sub(repl_import, css)


def _std_rewrite_svg_renames(svg: str, base_dir: str,
                             rename_map: Optional[Dict[str, str]]) -> str:
    if not rename_map or not svg:
        return svg

    def repl(m):
        newv = _std_map_ref(m.group(2), base_dir, rename_map)
        if newv is None:
            return m.group(0)
        return m.group(1) + newv + m.group(3)

    return _STD_ATTR_REF_RE.sub(repl, svg)


def _std_ncx_valid(data: bytes, identifier: str, toc: List[Node]) -> bool:
    """已有 toc.ncx 是否已合规且与当前书目一致（不合规才重建，保证幂等）"""
    try:
        if _strict_parse_error(data) is not None:
            return False
        doc = parse_xml(_decode_xml_text(data))
    except Exception:
        return False
    if _find_first(doc, "navMap") is None:
        return False
    uid = ""
    for m in _iter_els(doc, "meta"):
        if (m.get("name") or "") == "dtb:uid":
            uid = (m.get("content") or "").strip()
            break
    if identifier and uid and uid != identifier:
        return False
    # navPoint 基本结构 + playOrder 连续性
    points = list(_iter_els(doc, "navPoint"))
    if toc and not points:
        return False
    orders: List[int] = []
    for p in points:
        if first_child(p, "content") is None or first_child(p, "navLabel") is None:
            return False
        try:
            orders.append(int(p.get("playOrder") or "0"))
        except ValueError:
            return False
    if orders and (min(orders) < 1 or sorted(set(orders)) != list(range(1, max(orders) + 1))):
        return False
    return True


_STD_LABELS = {
    "pkg_attrs": "规范化 package 属性（命名空间 / xml:lang / prefix，%d 处）",
    "meta_attrs": "迁移 / 清理旧式 OPF 属性（opf:file-as / opf:role 等，%d 处）",
    "meta_required": "补全必填元数据（书名 / 语言 / 标识符，%d 项）",
    "meta_lang": "规范语言标签为 BCP 47 写法（%d 处）",
    "meta_empty": "清理空的或失效的元数据元素（%d 处）",
    "meta_date": "规范出版日期为 ISO 8601（%d 处）",
    "uuid": "把非法的 urn:uuid 标识符规范为合法 UUID 写法（%d 个）",
    "meta_legacy": "把旧式 meta 写法迁移为 EPUB 3 写法（%d 处）",
    "meta_series": "把丛书信息迁移为标准 belongs-to-collection 集合元数据（%d 项）",
    "modified": "补齐 / 规范 dcterms:modified（UTC 时间）",
    "uid": "修正 unique-identifier，使其指向存在的 dc:identifier",
    "meta_prefix": "为自定义 property 前缀补 package prefix 声明（%d 个）",
    "manifest_missing": "移除指向缺失文件的清单条目（%d 个）",
    "manifest_dup": "合并重复登记的清单条目（%d 个）",
    "manifest_media": "修正清单媒体类型（%d 个）",
    "href_fix": "规范化清单 href 写法为合法 URL（%d 个）",
    "rename": "重命名文件名含空白的包内文件（EPUBCheck PKG-010，%d 个）并同步全部引用",
    "orphan": "补登记包内未入清单的文件（%d 个）",
    "guide": "把旧式 guide 迁移为 nav landmarks（%d 处）",
    "ids": "规范清单条目 id（非法 / 重复 / 缺失，%d 个）并同步引用",
    "props": "规范清单 properties（补全 nav / cover-image / svg / mathml / scripted / "
             "remote-resources，清理未定义属性，%d 处）",
    "spine": "修正 spine 阅读顺序引用（%d 处）",
    "nav_create": "新建 nav.xhtml 导航文档（EPUB 3 必需）",
    "nav_fix": "规范化 nav.xhtml（HTML5 文档头 / 目录 / landmarks）",
    "ncx": "确保 toc.ncx 兼容目录有效（结构与 UID 一致）",
    "xhtml": "规范化 %d 篇正文文档（HTML5 DOCTYPE / 命名空间 / lang / charset / title）",
    "container": "规范化 META-INF/container.xml",
}
_STD_SINGLE_LABELS = {
    "modified": "补齐 / 规范 dcterms:modified（UTC 时间）",
    "uid": "修正 unique-identifier，使其指向存在的 dc:identifier",
    "nav_create": "新建 nav.xhtml 导航文档（EPUB 3 必需）",
    "nav_fix": "规范化 nav.xhtml（HTML5 文档头 / 目录 / landmarks）",
    "ncx": "确保 toc.ncx 兼容目录有效（结构与 UID 一致）",
    "container": "规范化 META-INF/container.xml",
}


def _std_label(key: str, count: int, old_version: str = "") -> str:
    if key == "version":
        return "package 版本号 %s → 3.0" % (old_version or "2.0")
    if key in _STD_SINGLE_LABELS:
        return _STD_SINGLE_LABELS[key]
    tmpl = _STD_LABELS.get(key)
    if not tmpl:
        return "%s ×%d" % (key, count)
    return tmpl % count if "%d" in tmpl else tmpl


def _std_set_landmarks(nav_text: str, nav_path: str,
                       landmarks: List[Tuple[str, str, str]]) -> str:
    """在 nav 文档里重建 landmarks 导航（toc 不动）。幂等：旧 landmarks 连同周边空白一起清掉。"""
    doc = parse_xml(nav_text)
    html = None
    for c in doc.children:
        if c.kind == "element" and local_name(c.name) == "html":
            html = c
            break
    if html is None:
        return nav_text
    body = first_child(html, "body")
    if body is None:
        return nav_text
    for nav in list(child_els(body, "nav")):
        if "landmarks" not in (nav.get_loose("type") or "").split():
            continue
        idx = next((i for i, c in enumerate(body.children) if c is nav), -1)
        if idx < 0:
            continue
        # 连带前后空白文本节点一起摘掉，否则每跑一次空白就多一层
        lo, hi = idx, idx + 1
        while lo > 0 and body.children[lo - 1].kind == "text" \
                and not body.children[lo - 1].value.strip():
            lo -= 1
        while hi < len(body.children) and body.children[hi].kind == "text" \
                and not body.children[hi].value.strip():
            hi += 1
        del body.children[lo:hi]
    if not landmarks:
        return _fix_xml_decl(serialize_xml(doc))
    ol = el("ol")
    for ltype, title, href in landmarks:
        ol.children.extend([
            tx("\n      "),
            el("li", children=[
                el("a", {"epub:type": ltype, "href": href}, [tx(title or ltype)])
            ]),
        ])
    ol.children.append(tx("\n    "))
    nav_node = el("nav", {"epub:type": "landmarks", "id": "landmarks", "hidden": "hidden"}, [
        tx("\n    "),
        el("h2", children=[tx("导览")]),
        tx("\n    "),
        ol,
        tx("\n  "),
    ])
    while body.children and body.children[-1].kind == "text" \
            and not body.children[-1].value.strip():
        body.children.pop()
    body.children.extend([tx("\n  "), nav_node, tx("\n")])
    return _fix_xml_decl(serialize_xml(doc))


def _std_build_draft(session: "Session", now: str) -> Dict[str, Any]:
    """在 OPF DOM 的克隆上执行全部标准化改写（只读会话），返回草稿与变更清单。

    plan（只读）与 standardize（提交）共用这一个函数：「计划说要做」与
    「实际做了」永远一致。所有改写都先在草稿里完成并自检；失败时调用方
    不会碰到会话（事务性）。
    """
    from collections import OrderedDict
    book = session.book
    counts: "OrderedDict[str, int]" = OrderedDict()

    def bump(key: str, n: int = 1) -> None:
        counts[key] = counts.get(key, 0) + n

    warnings: List[str] = []
    overrides: Dict[str, bytes] = {}
    old_version = str(book.version)

    removed_paths = {r.get("path") for r in getattr(session, "removed", []) or [] if r.get("path")}

    # 包内文件名含空白：EPUBCheck 报 PKG-010（互操作警告）。只改文件名、不动目录，
    # 并同步改写 manifest / nav / NCX / 正文引用里指向旧名字的链接。
    occupied = [p for p in list(book.order) + list(session.new_files)
                if p not in removed_paths]
    taken = set(occupied)
    path_map: Dict[str, str] = {}
    # 有 encryption.xml（DRM / 字体混淆）时绝不改文件名：加密条目用旧路径登记，
    # 改名会让阅读器解不开字体甚至整本打不开。
    if "META-INF/encryption.xml" in book.infos:
        if any(re.search(r"\s", p) for p in occupied if not p.startswith("META-INF/")):
            warnings.append("检测到 META-INF/encryption.xml（DRM / 字体混淆），"
                            "已跳过含空白文件名的重命名，以免破坏加密引用")
    else:
        for name in sorted(taken):
            if (name in (book.opf_path, "mimetype") or name.startswith("META-INF/")
                    or name.endswith("/")):
                continue
            d, b = posixpath.split(name)
            if not re.search(r"\s", b):
                continue
            nb = re.sub(r"\s+", "_", b)
            stem, ext = posixpath.splitext(nb)
            cand = posixpath.join(d, nb) if d else nb
            k = 2
            while cand in taken:
                ncand = "%s-%d%s" % (stem, k, ext)
                cand = posixpath.join(d, ncand) if d else ncand
                k += 1
            taken.add(cand)
            path_map[name] = cand
        leftovers = sorted(p for p in taken
                           if p != "mimetype" and not p.startswith("META-INF/")
                           and re.search(r"\s", p) and p not in path_map)
        if leftovers:
            warnings.append("以下路径含空白但未自动改名（位于目录名或 OPF 路径），"
                            "EPUBCheck 可能报 PKG-010：%s" % "、".join(leftovers[:3]))
    if path_map:
        bump("rename", len(path_map))
    rev_map = {v: k for k, v in path_map.items()}

    def final_path(p: str) -> str:
        return path_map.get(p, p)

    created_paths: Set[str] = set()

    def alive_set() -> Set[str]:
        raw = (set(book.infos) - removed_paths) | set(session.new_files)
        return {final_path(p) for p in raw} | set(overrides) | created_paths

    def lookup_set() -> Set[str]:
        """解析旧 OPF/href 用：既含改名前的原始条目名，也含改名后的最终名。

        3.2 以前只把最终名交给 resolve_entry，含空格文件被计划改名后，
        原 manifest 的旧 href 会被误判成缺失并在第一步删掉。
        """
        raw = (set(book.infos) - removed_paths) | set(session.new_files)
        return alive_set() | raw

    def read_any(path: str) -> bytes:
        """path 处在「重命名后的最终路径」命名空间；读字节时映射回源路径"""
        if path in overrides:
            return overrides[path]
        src = rev_map.get(path, path)
        if src in session.new_files:
            return session.new_files[src]
        return book.read(src)

    opf_doc = parse_xml(serialize_xml(book.opf_doc))
    pkg = _find_first(opf_doc, "package")
    if pkg is None:
        raise ValueError("OPF 中找不到 package 元素")
    opf_dir = book.opf_dir

    def pref(tag: str) -> str:
        return _opf_prefix(pkg, tag) + tag

    # ---------------------------------------------------------------- 1. 版本 / 命名空间
    if (pkg.get("version") or "") != "3.0":
        pkg.set("version", "3.0")
        bump("version")
    if pkg.get("xmlns") != _EPUB3_NS:
        pkg.set("xmlns", _EPUB3_NS)
        bump("pkg_attrs")

    # 目录树的副本：文件路径同样映射到最终路径（给 nav / NCX / spine 排序用）
    toc_items = clone_toc(session.toc)
    if path_map:
        for n in _walk_nodes(toc_items):
            if n.file and n.file in path_map:
                n.file = path_map[n.file]
                n.href_raw = ""

    # ---------------------------------------------------------------- 2. metadata
    md = first_child(pkg, "metadata")
    if md is None:
        md = el(pref("metadata"))
        md.set("xmlns:dc", _DC_NS)
        pkg.children.insert(0, md)
        pkg.children.insert(1, tx("\n  "))
        bump("meta_required")
    if md.get("xmlns:dc") != _DC_NS:
        md.set("xmlns:dc", _DC_NS)
        bump("meta_attrs")
    all_ids: Set[str] = {c.get("id") for c in child_els(md) if c.get("id")}

    def add_meta(attrs: Dict[str, str], text: str = "") -> X:
        node = el(pref("meta"), attrs, [tx(text)] if text != "" else [])
        _append_md(md, node)
        return node

    def ensure_dc_id(node: X, base: str) -> str:
        cid = node.get("id") or ""
        if not cid or not _XML_ID_RE.match(cid):
            cid = _std_unique_id(base, all_ids)
            node.set("id", cid)
        return cid

    fb_title = (book.metadata.get("title") or "").strip()
    if not fb_title:
        fb_title = os.path.splitext(os.path.basename(book.path or ""))[0] or "未命名"
    fb_lang = _std_language(str(book.metadata.get("language") or "")) or "zh"

    # 2.1 opf:* 旧属性迁移（EPUB3 里 dc:* 只允许 dir/id/xml:lang）
    for c in list(child_els(md)):
        ln = local_name(c.name)
        if ln == "meta" or ln not in _STD_DC_NAMES:
            continue
        for pair in list(c.attrs):
            k, v = pair[0], pair[1]
            if ":" not in k:
                continue
            pfx, local = k.split(":", 1)
            if pfx != "opf":
                continue
            val = (v or "").strip()
            c.attrs.remove(pair)
            c.attr_raw = {}
            if local == "file-as" and ln in ("title", "creator", "contributor") and val:
                cid = ensure_dc_id(c, "title" if ln == "title" else "creator")
                if not any((m.get("property") or "") == "file-as"
                           and (m.get("refines") or "") == "#" + cid
                           for m in child_els(md, "meta")):
                    add_meta({"refines": "#" + cid, "property": "file-as"}, val)
            elif local == "role" and ln in ("creator", "contributor") and val:
                cid = ensure_dc_id(c, "creator")
                if not any((m.get("property") or "") == "role"
                           and (m.get("refines") or "") == "#" + cid
                           for m in child_els(md, "meta")):
                    add_meta({"refines": "#" + cid, "property": "role",
                              "scheme": "marc:relators"}, val)
            bump("meta_attrs")

    # 2.2 语言标签规范化
    for c in _dc_children(md, "language"):
        raw = text_of(c).strip()
        if not raw:
            continue
        want = _std_language(raw) or fb_lang
        if want != raw:
            c.children = [tx(want)]
            bump("meta_lang")

    # 2.3 空的可选 dc 元素（必填三项下一步补值）
    for c in list(child_els(md)):
        ln = local_name(c.name)
        if ln == "meta" or ln not in _STD_DC_NAMES:
            continue
        if not text_of(c).strip() and ln not in ("title", "language", "identifier"):
            detach(md, c)
            bump("meta_empty")

    # 2.4 必填三项
    defaults = (("title", fb_title), ("language", fb_lang),
                ("identifier", "urn:uuid:" + str(uuid.uuid4())))
    for name, default in defaults:
        nodes = _dc_children(md, name)
        nonempty = [n for n in nodes if text_of(n).strip()]
        if nonempty:
            for n in nodes:
                if n not in nonempty:
                    detach(md, n)
                    bump("meta_empty")
            continue
        if nodes:
            target = nodes[0]
            target.children = [tx(default)]
            for extra in nodes[1:]:
                detach(md, extra)
            if not target.get("id") and name in ("title", "identifier"):
                target.set("id", _std_unique_id("title" if name == "title" else "bookid", all_ids))
        else:
            target = el("dc:" + name, children=[tx(default)])
            if name in ("title", "identifier"):
                target.set("id", _std_unique_id("title" if name == "title" else "bookid", all_ids))
            _append_md(md, target)
        bump("meta_required")

    # 2.5 日期
    for c in _dc_children(md, "date"):
        raw = text_of(c).strip()
        iso = _std_date(raw)
        if iso and iso != raw:
            c.children = [tx(iso)]
            bump("meta_date")

    # 2.5b urn:uuid 写法（EPUBCheck 对非法 UUID 报 OPF-085 警告）
    for c in _dc_children(md, "identifier"):
        raw = text_of(c).strip()
        if not raw.lower().startswith("urn:uuid:"):
            continue
        try:
            canon = "urn:uuid:" + str(uuid.UUID(raw[9:]))
        except ValueError:
            # 确定性派生：同一本坏书每次得到同一个新 UUID，不丢"这是同一本书"的语义
            canon = "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL,
                                                 "chapflow:identifier:" + raw))
        if canon != raw:
            c.children = [tx(canon)]
            bump("uuid")

    # 2.6 unique-identifier 指向存在的 dc:identifier
    idents = [c for c in _dc_children(md, "identifier") if text_of(c).strip()]
    if idents:
        uid = pkg.get("unique-identifier") or ""
        target = next((c for c in idents if (c.get("id") or "") == uid), None)
        if target is None:
            target = idents[0]
            bump("uid")
        tid = target.get("id") or ""
        if not tid or not _XML_ID_RE.match(tid):
            tid = _std_unique_id("bookid", all_ids)
            target.set("id", tid)
            bump("uid")
        if pkg.get("unique-identifier") != tid:
            pkg.set("unique-identifier", tid)
            bump("uid")

    # 2.7 package xml:lang
    langs = [text_of(c).strip() for c in _dc_children(md, "language") if text_of(c).strip()]
    pkg_lang = (pkg.get("xml:lang") or "").strip()
    if pkg_lang:
        norm = _std_language(pkg_lang)
        if norm and norm != pkg_lang:
            pkg.set("xml:lang", norm)
            bump("pkg_attrs")
    elif langs:
        pkg.set("xml:lang", langs[0])
        bump("pkg_attrs")

    # 2.8 meta：property/content 写法、calibre 丛书、dcterms:modified
    series_vals: List[str] = []
    index_val = ""
    seen_mod: List[X] = []
    for m in list(child_els(md, "meta")):
        prop = (m.get("property") or "").strip()
        name = (m.get("name") or "").strip()
        content = m.get("content")
        val = text_of(m).strip()
        if prop and content is not None:
            # <meta property="x" content="y"/> 在 EPUB3 非法：改成文本内容
            if not val and (content or "").strip():
                m.children = [tx(content.strip())]
            m.attrs = [p for p in m.attrs if p[0] != "content"]
            m.attr_raw = {}
            bump("meta_legacy")
            val = text_of(m).strip()
        key = prop or name
        if key in ("calibre:series", "calibre:series_index"):
            data = val or (content or "").strip()
            if key == "calibre:series_index":
                index_val = data
            elif data:
                series_vals.append(data)
            detach(md, m)
            bump("meta_series")
            continue
        if key == "calibre:rating":
            data = val or (content or "").strip()
            if prop:      # 不带前缀声明的 calibre: 会报 OPF-028；name/content 写法合法且保数据
                m.attrs = [["name", "calibre:rating"], ["content", data]]
                m.children = []
                m.attr_raw = {}
                bump("meta_legacy")
            continue
        if prop == "dcterms:modified":
            seen_mod.append(m)
            continue
        if prop:
            if not val:
                detach(md, m)
                bump("meta_empty")
            continue
        if name == "dcterms:modified":
            data = val or (content or "").strip()
            m.attrs = [["property", "dcterms:modified"]]
            m.children = [tx(data)] if data else []
            m.attr_raw = {}
            bump("meta_legacy")
            seen_mod.append(m)
        # 其余 name/content 元数据（含 meta name="cover"）在 EPUB3 中仍合法，保留

    # 丛书 → belongs-to-collection + collection-type + group-position
    coll_els = [m for m in child_els(md, "meta")
                if (m.get("property") or "") == "belongs-to-collection"]
    series_name = next((v.strip() for v in series_vals if v.strip()), "")
    if not series_name:
        series_name = next((text_of(m).strip() for m in coll_els if text_of(m).strip()), "")
    if series_name:
        target = next((m for m in coll_els if text_of(m).strip() == series_name), None)
        if target is None:
            cid = _std_unique_id("collection", all_ids)
            target = add_meta({"property": "belongs-to-collection", "id": cid}, series_name)
            bump("meta_series")
        cid = (target.get("id") or "").strip()
        if not cid or not _XML_ID_RE.match(cid):
            cid = _std_unique_id("collection", all_ids)
            target.set("id", cid)
        refs = [m for m in child_els(md, "meta") if (m.get("refines") or "") == "#" + cid]
        if not any((m.get("property") or "") == "collection-type" for m in refs):
            add_meta({"refines": "#" + cid, "property": "collection-type"}, "series")
        if index_val.strip() and not any((m.get("property") or "") == "group-position" for m in refs):
            add_meta({"refines": "#" + cid, "property": "group-position"}, index_val.strip())

    # dcterms:modified：必须恰好一条且是 UTC 格式
    keep_mod = None
    for m in seen_mod:
        if keep_mod is None and _MODIFIED_RE.match(text_of(m).strip()):
            keep_mod = m
    mod_bad = keep_mod is None or len(seen_mod) != 1
    for m in seen_mod:
        if m is not keep_mod:
            detach(md, m)
    if keep_mod is None:
        keep_mod = add_meta({"property": "dcterms:modified"}, now)
    if mod_bad:
        keep_mod.children = [tx(now)]
        bump("modified")

    title_now = next((text_of(c).strip() for c in _dc_children(md, "title")
                      if text_of(c).strip()), "") or fb_title
    ident_now = next((text_of(c).strip() for c in _dc_children(md, "identifier")
                      if text_of(c).strip()), "")
    lang_now = next((text_of(c).strip() for c in _dc_children(md, "language")
                     if text_of(c).strip()), "") or fb_lang
    meta_for_build = {"title": title_now, "identifier": ident_now or "urn:uuid:epub-toc-editor",
                      "language": lang_now}

    # ---------------------------------------------------------------- 3. manifest 结构
    mf = first_child(pkg, "manifest")
    if mf is None:
        mf = el(pref("manifest"))
        pos = pkg.children.index(md) + 1 if md in pkg.children else 0
        pkg.children[pos:pos] = [tx("\n  "), mf]
        bump("manifest_missing")

    def items() -> List[X]:
        return child_els(mf, "item")

    def resolve_item(it: X) -> Tuple[Optional[str], str]:
        href = (it.get("href") or "").strip()
        if not href:
            return None, "missing"
        if _is_external_href(href):
            return None, "external"
        entries = lookup_set()
        res = resolve_entry(opf_dir, href, entries)
        if res is not None and res[0] in entries:
            return final_path(res[0]), "internal"
        return None, "missing"

    # 3.1 空 href / 指向缺失文件的条目
    for it in list(items()):
        path, kind = resolve_item(it)
        if kind != "missing":
            continue
        _remove_spine_ref(pkg, it.get("id") or "")
        detach(mf, it)
        bump("manifest_missing")

    # 3.2 同一文件重复登记 → 合并到首个，spine / 封面标记跟着改
    by_path: Dict[str, List[X]] = {}
    for it in items():
        p, kind = resolve_item(it)
        if kind == "internal" and p:
            by_path.setdefault(p, []).append(it)
    for group in by_path.values():
        keep = group[0]
        # 首个条目没写 id / id 非法时，优先继承同组后续条目的合法 id：
        # spine / refines 原本引用的就是那个 id，直接丢弃会让章节从阅读顺序里消失。
        if not _XML_ID_RE.match(keep.get("id") or ""):
            donor = next((x for x in group[1:] if _XML_ID_RE.match(x.get("id") or "")), None)
            if donor is not None:
                keep.set("id", donor.get("id") or "")
        for extra in group[1:]:
            old_id = extra.get("id") or ""
            keep_id = keep.get("id") or ""
            if old_id and keep_id and old_id != keep_id:
                sp0 = first_child(pkg, "spine")
                if sp0 is not None:
                    for ir in child_els(sp0, "itemref"):
                        if (ir.get("idref") or "") == old_id:
                            ir.set("idref", keep_id)
                for m in child_els(md, "meta"):
                    if (m.get("name") or "") == "cover" and (m.get("content") or "") == old_id:
                        m.set("content", keep_id)
            detach(mf, extra)
            bump("manifest_dup")

    # 3.3 href 规范化 + 媒体类型修正
    flags_by_path: Dict[str, Dict[str, bool]] = {}
    for it in items():
        p, kind = resolve_item(it)
        href = it.get("href") or ""
        if kind == "internal" and p:
            canon = href_for(relative_path(opf_dir, p))
            if canon != href:
                it.set("href", canon)
                bump("href_fix")
            mt = _std_media_type(p)
            if mt and (it.get("media-type") or "") != mt:
                it.set("media-type", mt)
                bump("manifest_media")
        elif kind == "external":
            if not (it.get("media-type") or "").strip():
                it.set("media-type", _std_media_type(split_anchor(href)[0]) or "application/octet-stream")
                bump("manifest_media")

    # 3.4 会话内新建资源 + 包内未登记文件补登记
    registered: Set[str] = set()
    for it in items():
        p, kind = resolve_item(it)
        if kind == "internal" and p:
            registered.add(p)
    for nm in list(getattr(session, "new_manifest", []) or []):
        p = nm.get("path") or ""
        if not p:
            continue
        fp = final_path(p)
        if fp in registered or fp not in alive_set():
            continue
        mt = nm.get("media_type") or _std_media_type(fp) or "application/octet-stream"
        _ensure_manifest_item(pkg, nm.get("id") or "item",
                              href_for(relative_path(opf_dir, fp)), mt,
                              nm.get("properties") or "")
        registered.add(fp)
        bump("orphan")
    special = {book.opf_path, "mimetype"}
    candidates: List[str] = list(book.order)
    for n in list(session.new_files):
        if n not in candidates:
            candidates.append(n)
    unknown_orphans: List[str] = []
    for name in candidates:
        fp = final_path(name)
        if (fp in special or fp in registered or name.startswith("META-INF/")
                or name.endswith("/") or name in removed_paths or fp not in alive_set()):
            continue
        mt = _std_media_type(fp)
        if not mt:
            unknown_orphans.append(fp)
            continue
        stem = re.sub(r"[^0-9A-Za-z_-]", "-", posixpath.splitext(posixpath.basename(fp))[0])
        _ensure_manifest_item(pkg, "extra-" + (stem or "item"),
                              href_for(relative_path(opf_dir, fp)), mt)
        registered.add(fp)
        bump("orphan")
    if unknown_orphans:
        warnings.append("有 %d 个文件类型无法识别、未登记到清单：%s"
                        % (len(unknown_orphans), "、".join(unknown_orphans[:5])))

    # ---------------------------------------------------------------- 4. guide → landmarks
    guide_refs: List[Tuple[str, str, str]] = []
    guide_cover_image: Optional[str] = None

    def item_at(path: str) -> Optional[X]:
        for it in items():
            p, kind = resolve_item(it)
            if kind == "internal" and p == path:
                return it
        return None

    guide = first_child(pkg, "guide")
    if guide is not None:
        for ref in child_els(guide, "reference"):
            rtype = (ref.get("type") or "").strip().lower()
            title = (ref.get("title") or "").strip()
            href = (ref.get("href") or "").strip()
            if not href or _is_external_href(href):
                continue
            res = resolve_entry(opf_dir, href, lookup_set())
            if res is None:
                continue
            target, anchor = final_path(res[0]), res[1]
            it = item_at(target)
            if it is None:
                continue
            mt = it.get("media-type") or ""
            if rtype == "cover" and mt.startswith("image/"):
                guide_cover_image = guide_cover_image or target
                continue
            if mt not in ("application/xhtml+xml", "image/svg+xml"):
                continue
            ltype = _STD_GUIDE_TO_LANDMARK.get(rtype, "")
            if not ltype:
                continue
            guide_refs.append((ltype, title, target + ("#" + anchor if anchor else "")))
        detach(pkg, guide)
        bump("guide")

    # ---------------------------------------------------------------- 5. NCX
    ncx_item = next((it for it in items()
                     if (it.get("media-type") or "") == "application/x-dtbncx+xml"), None)
    ncx_path = (final_path(book.ncx_path)
                if (book.ncx_path and final_path(book.ncx_path) in alive_set()) else None)
    if ncx_path is None and ncx_item is not None:
        p, kind = resolve_item(ncx_item)
        if kind == "internal":
            ncx_path = p
    if ncx_path is None:
        base_ncx = book.ncx_path or (posixpath.join(opf_dir, "toc.ncx") if opf_dir else "toc.ncx")
        ncx_path = base_ncx
        k = 2
        while ncx_path in alive_set():
            ncx_path = posixpath.join(dirname(base_ncx), "toc-%d.ncx" % k)
            k += 1
    ncx_item_now = item_at(ncx_path)
    ncx_bytes = None
    if ncx_path in alive_set():
        try:
            ncx_bytes = read_any(ncx_path)
        except Exception:
            ncx_bytes = None
    ncx_ok = ncx_bytes is not None and _std_ncx_valid(ncx_bytes, ident_now, toc_items)
    if not ncx_ok:
        ncx_text = build_ncx_text(toc_items, dirname(ncx_path), meta_for_build)
        overrides[ncx_path] = _fix_xml_decl(ncx_text).encode("utf-8")
        bump("ncx")
    if ncx_item_now is None:
        mid = _std_unique_id("ncx", {it.get("id") or "" for it in items()})
        _ensure_manifest_item(pkg, mid, href_for(relative_path(opf_dir, ncx_path)),
                              "application/x-dtbncx+xml")
        if ncx_ok:
            bump("ncx")

    # ---------------------------------------------------------------- 6. nav 文档
    def _has_toc_nav(path: str) -> bool:
        try:
            return _find_toc_nav(parse_xml(_decode_xml_text(read_any(path)))) is not None
        except Exception:
            return False

    nav_item = None
    nav_path = None
    sp_existing = first_child(pkg, "spine")
    spine_idrefs = ({ir.get("idref") for ir in child_els(sp_existing, "itemref")}
                    if sp_existing is not None else set())
    # 带 nav 属性的条目要核实确实是导航文档：不然「给章节错标了 nav 属性」的书
    # 会被整章改写成目录（丢正文）。先看内容里有没有 toc nav、文件名像不像 nav、
    # 是否不在 spine 里；都不是就当错误属性剥掉，另建真正的 nav。
    for it in [x for x in items() if "nav" in (x.get("properties") or "").split()]:
        p, kind = resolve_item(it)
        if kind != "internal" or not p:
            continue
        base = posixpath.basename(p).lower()
        if (base in ("nav.xhtml", "nav.html") or _has_toc_nav(p)
                or (it.get("id") or "") not in spine_idrefs):
            nav_item = it
            nav_path = p
            break
    if nav_item is None:
        for it in items():
            p, kind = resolve_item(it)
            if (kind == "internal" and p
                    and (it.get("media-type") or "") == "application/xhtml+xml"
                    and posixpath.basename(p).lower() in ("nav.xhtml", "nav.html")):
                nav_item = it
                nav_path = p
                break
    nav_created = False
    orig_nav: Optional[bytes] = None
    if nav_item is not None and nav_path:
        if (nav_item.get("media-type") or "") != "application/xhtml+xml":
            nav_item.set("media-type", "application/xhtml+xml")
            bump("manifest_media")
    else:
        base_nav = posixpath.join(opf_dir, "nav.xhtml") if opf_dir else "nav.xhtml"
        nav_path = base_nav
        k = 2
        while nav_path in alive_set():
            nav_path = posixpath.join(dirname(base_nav), "nav-%d.xhtml" % k)
            k += 1
        nav_created = True
        created_paths.add(nav_path)
        nav_id = _std_unique_id("nav", {it.get("id") or "" for it in items()})
        nav_item = _ensure_manifest_item(pkg, nav_id,
                                         href_for(relative_path(opf_dir, nav_path)),
                                         "application/xhtml+xml", "nav")
        bump("nav_create")
    nav_dir = dirname(nav_path)
    if not nav_created:
        try:
            orig_nav = read_any(nav_path)
        except Exception:
            orig_nav = None
    if nav_created or orig_nav is None:
        base_nav_bytes = build_nav_text(toc_items, nav_dir, title_now).encode("utf-8")
    else:
        base_nav_bytes = orig_nav
    nav_title = next((n.title for n in _walk_nodes(toc_items) if n.file == nav_path), "") or title_now
    nav_norm, _nav_flags = _std_normalize_xhtml(base_nav_bytes, lang_now, nav_title,
                                                force_epub_ns=True, src_path=nav_path,
                                                rename_map=path_map or None)
    if nav_norm is None:
        nav_norm, _nav_flags = _std_normalize_xhtml(
            build_nav_text(toc_items, nav_dir, title_now).encode("utf-8"),
            lang_now, nav_title, force_epub_ns=True, src_path=nav_path,
            rename_map=path_map or None)
    if nav_norm is None:
        nav_norm = build_nav_text(toc_items, nav_dir, title_now).encode("utf-8")
    nav_text = _decode_xml_text(nav_norm)
    try:
        rewritten = write_nav_text(nav_text, toc_items, nav_dir, alive_set())
    except Exception:
        rewritten = None
    if rewritten is not None:
        nav_text = rewritten

    # ---------------------------------------------------------------- 7. 正文文档规范化 + 内容特征
    for it in items():
        p, kind = resolve_item(it)
        if kind != "internal" or not p or p == nav_path:
            continue
        mt = it.get("media-type") or ""
        if mt == "application/xhtml+xml":
            try:
                data = read_any(p)
            except Exception:
                continue
            toc_title = next((n.title for n in _walk_nodes(toc_items) if n.file == p), "")
            fb = toc_title or posixpath.splitext(posixpath.basename(p))[0] or title_now
            newb, flags = _std_normalize_xhtml(data, lang_now, fb, src_path=p,
                                               rename_map=path_map or None)
            if newb is None:
                warnings.append("正文无法解析，保持原样：%s" % p)
                continue
            flags_by_path[p] = flags
            if newb != data:
                overrides[p] = newb
                bump("xhtml")
        elif mt in ("text/css", "image/svg+xml"):
            try:
                data = read_any(p)
            except Exception:
                continue
            text = _decode_xml_text(data)
            remote, scripted = _std_scan_remote_markup(text)
            flags_by_path[p] = {"svg": False, "mathml": False,
                                "scripted": scripted if mt == "image/svg+xml" else False,
                                "remote": remote}
            if path_map:
                if mt == "text/css":
                    new_text = _std_rewrite_css_renames(text, dirname(p), path_map)
                else:
                    new_text = _std_rewrite_svg_renames(text, dirname(p), path_map)
                if new_text != text:
                    overrides[p] = new_text.encode("utf-8")

    # ---------------------------------------------------------------- 8. id 规范化（同步引用）
    items_now = items()
    seen_ids: Set[str] = set()
    occurrence: Dict[str, int] = {}
    first_new_for_old: Dict[str, str] = {}
    for it in items_now:
        old = it.get("id") or ""
        n = occurrence.get(old, 0) + 1
        occurrence[old] = n
        if old and _XML_ID_RE.match(old) and old not in seen_ids:
            seen_ids.add(old)
            first_new_for_old.setdefault(old, old)
            continue
        if old and _XML_ID_RE.match(old):
            base = old
        else:
            base = re.sub(r"[^\w.-]", "-", old).strip(".-")
        if not base:
            p, _k = resolve_item(it)
            base = posixpath.splitext(posixpath.basename(p))[0] if p else "item"
        new_id = _std_unique_id(base, seen_ids)
        if old and n > 1:
            # 同名 id 的第 n 个条目：spine 里第 n 个引用跟着改
            sp0 = first_child(pkg, "spine")
            if sp0 is not None:
                pos = 0
                for ir in child_els(sp0, "itemref"):
                    if (ir.get("idref") or "") == old:
                        pos += 1
                        if pos == n:
                            ir.set("idref", new_id)
                            break
        elif old:
            sp0 = first_child(pkg, "spine")
            if sp0 is not None:
                for ir in child_els(sp0, "itemref"):
                    if (ir.get("idref") or "") == old:
                        ir.set("idref", new_id)
            for m in child_els(md, "meta"):
                if (m.get("name") or "") == "cover" and (m.get("content") or "") == old:
                    m.set("content", new_id)
            first_new_for_old.setdefault(old, new_id)
        if old:
            for other in items_now:
                if other is it:
                    continue
                for attr in ("fallback", "fallback-style", "media-overlay"):
                    if (other.get(attr) or "") == old:
                        other.set(attr, new_id)
        it.set("id", new_id)
        bump("ids")
    for m in child_els(md, "meta"):
        ref = m.get("refines") or ""
        if ref.startswith("#") and ref[1:] in first_new_for_old:
            nid = first_new_for_old[ref[1:]]
            if nid != ref[1:]:
                m.set("refines", "#" + nid)

    # ---------------------------------------------------------------- 9. manifest properties
    nav_item_now = item_at(nav_path)
    cover_ids: List[str] = []
    for m in child_els(md, "meta"):
        if (m.get("name") or "") == "cover":
            cid = (m.get("content") or "").strip()
            if cid:
                cover_ids.append(cid)
    cover_item: Optional[X] = None
    for it in items_now:
        if ("cover-image" in (it.get("properties") or "").split()
                and (it.get("media-type") or "").startswith("image/")):
            cover_item = it
            break
    if cover_item is None:
        for cid in cover_ids:
            it = next((x for x in items_now if x.get("id") == cid), None)
            if it is not None and (it.get("media-type") or "").startswith("image/"):
                cover_item = it
                break
    if cover_item is None and guide_cover_image:
        it = item_at(guide_cover_image)
        if it is not None and (it.get("media-type") or "").startswith("image/"):
            cover_item = it
    if cover_item is None:
        for it in items_now:
            p, kind = resolve_item(it)
            if kind == "internal" and (it.get("media-type") or "").startswith("image/"):
                base_name = (posixpath.basename(p) + " " + (it.get("id") or "")).lower()
                if "cover" in base_name:
                    cover_item = it
                    break

    for it in items_now:
        kind = resolve_item(it)[1]
        p, _k = resolve_item(it)
        props = [x for x in (it.get("properties") or "").split() if x]
        if it is nav_item_now:
            if "nav" not in props:
                props.insert(0, "nav")
        else:
            props = [x for x in props if x != "nav"]
        if it is cover_item:
            if "cover-image" not in props:
                props.append("cover-image")
        else:
            props = [x for x in props if x != "cover-image"]
        fl = flags_by_path.get(p) if kind == "internal" and p else None
        if fl is not None:
            for token, flag in (("svg", "svg"), ("mathml", "mathml"),
                                ("scripted", "scripted"), ("remote-resources", "remote")):
                if fl.get(flag) and token not in props:
                    props.append(token)
        if kind == "external" and "remote-resources" not in props:
            props.append("remote-resources")
        dedup: List[str] = []
        for x in props:
            # 只保留 EPUB 3 定义的清单属性；未定义的 token（"bogus" 之类）EPUBCheck 判 OPF-027
            if x in _STD_MANIFEST_PROPS and x not in dedup:
                dedup.append(x)
        new_props = " ".join(dedup)
        if new_props != (it.get("properties") or ""):
            if new_props:
                it.set("properties", new_props)
            else:
                it.attrs = [a for a in it.attrs if a[0] != "properties"]
            bump("props")
        if kind == "internal" and fl is not None and fl.get("remote"):
            # 只做提示，不阻断：remote-resources 已标注，但部分上下文 EPUB3 仍不允许远程引用
            pass

    # ---------------------------------------------------------------- 10. spine
    sp = first_child(pkg, "spine")
    if sp is None:
        sp = el(pref("spine"))
        pos = pkg.children.index(mf) + 1 if mf in pkg.children else len(pkg.children)
        pkg.children[pos:pos] = [tx("\n  "), sp]
        bump("spine")
    valid_ids: Dict[str, X] = {}
    for it in items_now:
        if (it.get("media-type") or "") in ("application/xhtml+xml", "image/svg+xml"):
            valid_ids[it.get("id") or ""] = it
    seen_ref: Set[str] = set()
    for ir in list(child_els(sp, "itemref")):
        idref = ir.get("idref") or ""
        if idref not in valid_ids or idref in seen_ref:
            detach(sp, ir)
            bump("spine")
            continue
        seen_ref.add(idref)
        lin = ir.get("linear")
        if lin is not None and lin not in ("yes", "no"):
            ir.set("linear", "yes")
            bump("spine")
    if not child_els(sp, "itemref"):
        for it in items_now:
            if it is nav_item_now or (it.get("id") or "") not in valid_ids:
                continue
            sp.children.extend([tx("\n    "),
                                el(pref("itemref"), {"idref": it.get("id") or ""})])
            seen_ref.add(it.get("id") or "")
            bump("spine")
        if not child_els(sp, "itemref"):
            for it in items_now:
                if (it.get("id") or "") in valid_ids:
                    sp.children.extend([tx("\n    "),
                                        el(pref("itemref"), {"idref": it.get("id") or ""})])
                    seen_ref.add(it.get("id") or "")
                    bump("spine")
        if child_els(sp, "itemref"):
            sp.children.append(tx("\n  "))
    ppd = sp.get("page-progression-direction")
    if ppd is not None and ppd not in ("ltr", "rtl", "default"):
        sp.attrs = [a for a in sp.attrs if a[0] != "page-progression-direction"]
        bump("spine")
    ncx_final = next((it for it in items_now
                      if (it.get("media-type") or "") == "application/x-dtbncx+xml"
                      and (it.get("id") or "")), None)
    if ncx_final is not None and sp.get("toc") != ncx_final.get("id"):
        sp.set("toc", ncx_final.get("id"))
        bump("spine")

    # ---------------------------------------------------------------- 11. refines 失效 + 前缀声明
    md_ids = {c.get("id") for c in child_els(md) if c.get("id")}
    for m in list(child_els(md, "meta")):
        ref = m.get("refines") or ""
        if ref.startswith("#") and ref[1:] not in md_ids:
            detach(md, m)
            bump("meta_empty")
    used_pfx = set()
    for c in child_els(md):
        if local_name(c.name) != "meta":
            continue
        for attr in ("property", "scheme"):
            v = (c.get(attr) or "").strip()
            if ":" in v:
                pfx = v.split(":", 1)[0]
                if pfx and pfx not in _RESERVED_PREFIXES:
                    used_pfx.add(pfx)
    if used_pfx:
        existing = pkg.get("prefix") or ""
        declared = set(re.findall(r"(?:^|\s)([A-Za-z_][\w.-]*):\s", existing + " "))
        missing = sorted(p for p in used_pfx if p not in declared)
        if missing:
            existing_norm = " ".join(existing.split()) if existing.strip() else ""
            add = " ".join("%s: http://example.com/ns/%s" % (p, p) for p in missing)
            pkg.set("prefix", ((existing_norm + " ") if existing_norm else "") + add)
            bump("meta_prefix")
        elif existing != " ".join(existing.split()):
            pkg.set("prefix", " ".join(existing.split()))
            bump("pkg_attrs")

    # ---------------------------------------------------------------- 12. landmarks + nav 定稿
    # landmarks 只能指向 spine 里的文档（否则 EPUBCheck 报 RSC-011）
    spine_paths: Set[str] = set()
    for ir in child_els(sp, "itemref"):
        idref = ir.get("idref") or ""
        it = next((x for x in items_now if (x.get("id") or "") == idref), None)
        if it is None:
            continue
        p, kind = resolve_item(it)
        if kind == "internal" and p:
            spine_paths.add(p)
    sp_first = None
    for ir in child_els(sp, "itemref"):
        idref = ir.get("idref") or ""
        it = next((x for x in items_now if (x.get("id") or "") == idref), None)
        if it is None:
            continue
        p, kind = resolve_item(it)
        if kind == "internal" and p and p != nav_path and (it.get("media-type") or "") == "application/xhtml+xml":
            sp_first = p
            break
    cover_page = None
    for ltype, _title, target in guide_refs:
        if ltype == "cover":
            cover_page = split_anchor(target)[0]
            break
    if cover_page is None:
        for it in items_now:
            if (it.get("media-type") or "") != "application/xhtml+xml":
                continue
            p, kind = resolve_item(it)
            if kind == "internal" and p and p != nav_path:
                if "cover" in posixpath.basename(p).lower():
                    cover_page = p
                    break

    entries_now = alive_set()
    merged_lm: List[Tuple[str, str, str]] = []
    seen_types: Set[str] = set()
    try:
        ndoc = parse_xml(nav_text)
        for nav in _iter_els(ndoc, "nav"):
            if "landmarks" not in (nav.get_loose("type") or "").split():
                continue
            for a in _iter_els(nav, "a"):
                href = a.get("href") or ""
                ltypes = (a.get_loose("type") or "").split()
                if not href or not ltypes or _is_external_href(href):
                    continue
                res = resolve_entry(dirname(nav_path), href, entries_now)
                if res is None or res[0] not in entries_now or res[0] not in spine_paths:
                    continue
                ltype = ltypes[0]
                if ltype in seen_types:
                    continue
                seen_types.add(ltype)
                merged_lm.append((ltype,
                                  _norm_title(text_of(a)) or _STD_LANDMARK_LABELS.get(ltype, ltype),
                                  href))
    except Exception:
        pass

    def rel_href(target: str) -> str:
        path, anchor = split_anchor(target)
        h = href_for(relative_path(dirname(nav_path), path))
        return h + ("#" + anchor if anchor else "")

    for ltype, title, target in guide_refs:
        if ltype in seen_types:
            continue
        if split_anchor(target)[0] not in spine_paths:
            continue
        seen_types.add(ltype)
        merged_lm.append((ltype, title or _STD_LANDMARK_LABELS.get(ltype, ltype),
                          rel_href(target)))
    if "toc" not in seen_types and nav_path in spine_paths:
        seen_types.add("toc")
        merged_lm.append(("toc", _STD_LANDMARK_LABELS["toc"], rel_href(nav_path)))
    if "bodymatter" not in seen_types and sp_first:
        seen_types.add("bodymatter")
        merged_lm.append(("bodymatter", _STD_LANDMARK_LABELS["bodymatter"],
                          rel_href(sp_first)))
    if "cover" not in seen_types and cover_page and cover_page in spine_paths:
        seen_types.add("cover")
        merged_lm.append(("cover", _STD_LANDMARK_LABELS["cover"], rel_href(cover_page)))

    nav_final_text = _std_set_landmarks(nav_text, nav_path, merged_lm)
    nav_final_bytes = _fix_xml_decl(nav_final_text).encode("utf-8")
    if nav_created:
        overrides[nav_path] = nav_final_bytes
    elif orig_nav is not None and nav_final_bytes != orig_nav:
        overrides[nav_path] = nav_final_bytes
        bump("nav_fix")

    # 有资源引用远程地址：提示用户（remote-resources 已标注，但部分上下文仍不被允许）
    remote_items = [p for p, fl in flags_by_path.items() if fl.get("remote")]
    if remote_items:
        warnings.append("有 %d 个资源引用了远程地址（已标注 remote-resources，"
                        "部分上下文仍不被 EPUB 3 允许，请自行确认）：%s"
                        % (len(remote_items), "、".join(remote_items[:3])))

    # ---------------------------------------------------------------- 13. 至少一篇正文
    blocked_reason = ""
    if not toc_items:
        blocked_reason = "目录为空，无法生成有效的 nav.xhtml（至少需要一项；请先添加章节）"
        warnings.append(blocked_reason)
        blocked = True
    elif not child_els(sp, "itemref"):
        blocked_reason = "没有可放入 spine 的正文文档（XHTML / SVG），无法标准化为 EPUB 3"
        warnings.append(blocked_reason)
        blocked = True
    else:
        blocked = False

    # ---------------------------------------------------------------- 14. container.xml
    try:
        cdata = (read_any("META-INF/container.xml")
                 if "META-INF/container.xml" in alive_set() else None)
    except Exception:
        cdata = None
    if cdata is not None:
        try:
            cdoc = parse_xml(_decode_xml_text(cdata))
            cont = _find_first(cdoc, "container")
            cchanged = False
            if cont is not None:
                if cont.get("version") != "1.0":
                    cont.set("version", "1.0")
                    cchanged = True
                if cont.get("xmlns") != "urn:oasis:names:tc:opendocument:xmlns:container":
                    cont.set("xmlns", "urn:oasis:names:tc:opendocument:xmlns:container")
                    cchanged = True
                rootfiles = list(_iter_els(cont, "rootfile"))
                found_rf = False
                for rf in rootfiles:
                    if (rf.get("full-path") or "") == book.opf_path:
                        found_rf = True
                        if (rf.get("media-type") or "") != "application/oebps-package+xml":
                            rf.set("media-type", "application/oebps-package+xml")
                            cchanged = True
                if not found_rf:
                    cont.children.append(el("rootfile", {
                        "full-path": book.opf_path,
                        "media-type": "application/oebps-package+xml"}))
                    cchanged = True
            if cchanged:
                out_c = ('<?xml version="1.0" encoding="utf-8"?>\n'
                         + serialize_xml(cont) + "\n").encode("utf-8")
                if out_c != cdata:
                    overrides["META-INF/container.xml"] = out_c
                    bump("container")
        except Exception:
            warnings.append("META-INF/container.xml 无法解析，保持原样")

    items_out = [{"key": k, "label": _std_label(k, v, old_version), "count": v}
                 for k, v in counts.items()]
    # 被改名的条目即使内容不用改写（图片、字体等二进制），也必须以新文件名
    # 出现在草稿里：提交后旧 ZIP 条目会被移除，新文件名没有字节就成了缺文件。
    for _old_p, _new_p in path_map.items():
        if _new_p not in overrides:
            try:
                overrides[_new_p] = read_any(_new_p)
            except Exception:
                pass
    return {
        "opf_doc": opf_doc, "pkg": pkg, "files": overrides,
        "nav_path": nav_path, "ncx_path": ncx_path,
        "path_map": dict(path_map),
        "items": items_out, "warnings": warnings, "blocked": blocked,
        "blocked_reason": blocked_reason,
        "from": old_version, "to": "3.0",
    }


class Session:
    """一次打开 → 多次编辑 → 导出 的会话"""

    def __init__(self, path: str):
        self.book = EpubBook(path)
        self._toc: List[Node] = clone_toc(self.book.toc)
        self.removed: List[Dict[str, str]] = []
        self.new_files: Dict[str, bytes] = {}
        self.new_manifest: List[Dict[str, str]] = []
        self.spine_append: List[str] = []
        self.dirty = False
        self.log: List[str] = []
        self._history: List[Tuple[Any, ...]] = []
        self._future: List[Tuple[Any, ...]] = []
        self._counts_cache: Optional[Dict[str, int]] = None
        self._counts_epoch = -1          # 缓存对应的结构版本号
        self._structure_epoch = 0        # 目录结构版本号（任何改树动作自增）

    # -- 统计 ------------------------------------------------------------
    @property
    def toc(self) -> List[Node]:
        """目录树根列表。

        赋值走 setter 顺手让统计缓存失效：`session.toc = [...]` 是外部最容易
        犯的写法（测试、脚本、未来的插件），漏掉失效就会让状态栏长期显示
        旧数字。就地改子项（`node.children.append(...)`）捕获不到，那种情况
        必须调 `touch_structure()`——所有内置编辑动作都经由 push() 自动完成。
        """
        return self._toc

    @toc.setter
    def toc(self, value: List[Node]) -> None:
        self._toc = value
        if hasattr(self, "_structure_epoch"):
            self._structure_epoch += 1

    def counts(self) -> Dict[str, int]:
        """目录统计（分组数 / 章节数 / 合计）。

        这里**不做缓存**。以前按「顶层条目数 + 顶层子项数」做签名，第三层以下
        的结构变化不会让缓存失效（给章节加子项，它就 doc→group，统计全错），
        状态栏与导航栏会长期显示错误数字——「数字对不上」是用户最先察觉、
        也最伤信任的那类问题，为一个 O(n) 遍历换这种风险不划算。
        实测 16500 节点一次遍历约 7 ms，只在刷新时调用，完全可接受。
        """
        return count_nodes(self.toc)

    def touch_structure(self) -> None:
        """目录结构变了：让统计缓存失效（比 invalidate_counts 更轻，只自增计数）"""
        self._structure_epoch += 1

    def invalidate_counts(self) -> None:
        # getattr 兜底：Session 可能由 __new__ / 反序列化构造，没跑过 __init__
        self._structure_epoch = getattr(self, "_structure_epoch", 0) + 1
        self._counts_cache = None
        self._counts_epoch = -1

    # -- 历史 ------------------------------------------------------------
    def _snapshot(self) -> Tuple[Any, ...]:
        return (clone_toc(self.toc), copy.deepcopy(self.removed),
                dict(self.new_files), copy.deepcopy(self.new_manifest),
                list(self.spine_append), self.book.opf_text,
                self.book.version, self.book.nav_path, self.book.ncx_path,
                getattr(self, "pending_cover", None))

    def _restore(self, snap: Tuple[Any, ...]) -> None:
        self.invalidate_counts()            # 撤销/重做后目录可能整个换掉
        (self.toc, self.removed, self.new_files,
         self.new_manifest, self.spine_append, opf_text,
         version, nav_path, ncx_path, pending_cover) = snap
        if pending_cover is not None:
            self.pending_cover = pending_cover
        else:
            self.__dict__.pop("pending_cover", None)
        self._sync_pending()
        self.book.opf_text = opf_text
        self.book.opf_doc = parse_xml(opf_text)
        self.book.pkg = _find_first(self.book.opf_doc, "package")
        # 标准化会改版本号 / nav / NCX 路径：撤销时必须一起回滚，否则撤销后
        # 包仍是 3.0 或还指着撤销后才不存在的 nav.xhtml。
        self.book.version = version
        self.book.nav_path = nav_path
        self.book.ncx_path = ncx_path
        self.book.metadata = self.book._read_metadata()
        self.book.manifest = self.book._read_manifest()
        self.book.spine = self.book._read_spine()

    def _sync_pending(self) -> None:
        """把「会话内新建、尚未写盘」的条目告诉 book，供 href 解析当作已存在。

        href_space() 是 manifest / nav / NCX / 修复器共用的条目集合；新增章节、
        换封面、补登记都会往 new_files 里塞条目，不登记的话同一会话里下一次
        解析会把这些条目判成「缺失」，修复器随即删掉刚补上的东西。
        """
        self.book.pending_entries = set(self.new_files)

    def _undo_cap(self) -> int:
        """撤销栈上限：按目录规模动态收紧。

        每步快照都深拷贝整棵目录树，实测 12000 节点单步约 1.8 MB；固定 100 步
        在大书上就是 180 MB 常驻内存。小书给足 100 步（用户确实会连着改几十处），
        大书收到 30 步——人也不会真的回退三十次以上，但内存差一个数量级。
        """
        try:
            nodes = count_nodes(self.toc)["total"]
        except Exception:                    # 目录还没建好时按小书处理
            return 100
        if nodes <= 500:
            return 100
        if nodes <= 3000:
            return 60
        return 30

    def push(self) -> None:
        self.invalidate_counts()            # 紧接着就会改目录
        self._history.append(self._snapshot())
        self._future.clear()
        cap = self._undo_cap()
        while len(self._history) > cap:
            self._history.pop(0)

    @contextlib.contextmanager
    def _atomic(self):
        """把一段多处写入的编辑包成事务：中途抛异常就整体回滚到进入前。

        merge_epubs 这类操作会连续写 new_files / new_manifest / spine_append，
        中途失败（读到坏条目、磁盘错误、编码异常）若不回滚，会留下半截资源与
        manifest 不匹配的会话；用户此时保存就得到一个损坏的包。
        """
        snap = self._snapshot()
        self.push()
        try:
            yield
        except BaseException:
            self._restore(snap)
            if self._history:
                self._history.pop()      # 丢掉这次没做完的快照，撤销栈回到原深度
            self._future.clear()         # 不许 redo 回到半截状态
            raise

    @property
    def can_undo(self) -> bool:
        return bool(self._history)

    @property
    def can_redo(self) -> bool:
        return bool(self._future)

    @property
    def undo_depth(self) -> int:
        return len(self._history)

    def undo(self) -> bool:
        if not self._history:
            return False
        self._future.append(self._snapshot())
        self._restore(self._history.pop())
        self.dirty = True
        return True

    def redo(self) -> bool:
        if not self._future:
            return False
        self._history.append(self._snapshot())
        self._restore(self._future.pop())
        self.dirty = True
        return True

    # -- 查询 ------------------------------------------------------------
    def tree(self) -> List[Dict[str, Any]]:
        return [n.to_dict() for n in self.toc]

    def find(self, path: str) -> Dict[str, Any]:
        node, parent, idx = locate(self.toc, path)
        return {
            "path": path, "title": node.title, "kind": node.kind,
            "file": node.file, "anchor": node.anchor,
            "children": len(node.children),
            "position": idx + 1,
            "siblings": len(parent),
        }

    # -- 编辑 ------------------------------------------------------------
    def rename(self, path: str, title: str) -> str:
        title = (title or "").strip()
        if not title:
            raise ValueError("标题不能为空")
        # 先定位再 push：路径非法时不应占用一步撤销
        node, _, _ = locate(self.toc, path)
        self.push()
        old = node.title
        node.title = title
        self.dirty = True
        return "改名：%s → %s" % (old, title)

    def move(self, path: str, target: str) -> str:
        # 先校验路径与目标位，确认可行再 push，失败不留半截历史
        node, parent_list, idx = locate(self.toc, path)
        container, ins = parse_target(self.toc, target)
        if container is node.children or _list_inside(node, container):
            raise ValueError("不能把条目移动到它自己的内部")
        self.push()
        node, desc = move_node(self.toc, path, target)
        self.dirty = True
        return "移动《%s》到 %s" % (node.title, desc)

    def move_many(self, paths: List[str], target: str) -> str:
        """成组移动多个条目：一次撤销、相对顺序不变、可以跨层级

        paths 顺序随意（内部按目录顺序排好）；父与子同时选中时只移父级，
        否则子的路径一移动就失效。校验全部通过才 push，失败不留半截历史。
        """
        paths = [str(p) for p in (paths or []) if str(p).strip()]
        if not paths:
            raise ValueError("没有要移动的条目")
        if len(paths) == 1:
            return self.move(paths[0], target)

        picked: List[Node] = []
        for p in paths:
            node = locate(self.toc, p)[0]
            if all(node is not x for x in picked):
                picked.append(node)
        if len(picked) == 1:
            return self.move(paths[0], target)

        container, ins = parse_target(self.toc, target)
        for n in picked:
            if container is n.children or _list_inside(n, container):
                raise ValueError("不能把条目移动到它自己的内部")

        moving = [n for n in picked
                  if not any(_contains_node(m, n) for m in picked if m is not n)]
        moving.sort(key=lambda n: _order_key(self.toc, n) or ())
        anchor = container[ins] if 0 <= ins < len(container) else None
        if anchor is not None and any(anchor is n for n in moving):
            anchor = None       # 目标位正好是被移条目本身 → 放容器末尾，别把自己卡住

        self.push()
        for n in moving:
            _detach(self.toc, n)
        at = len(container) if anchor is None else container.index(anchor)
        for k, n in enumerate(moving):
            container.insert(at + k, n)
        self.dirty = True

        owner = _container_owner(self.toc, container)
        where = "目录末尾" if owner is None else "《%s》下" % owner.title
        self.log.append("移动 %d 个条目到%s" % (len(moving), where))
        return "把 %d 个条目移到%s" % (len(moving), where)

    def delete(self, path: str, mode: str = "auto", physical: bool = True) -> str:
        """
        mode: auto / promote（大标题提升子项）/ cascade（大标题连子项一起删）
        physical: 是否真删正文文件（卷自身的正文页同样处理）
        """
        node, parent, idx = locate(self.toc, path)
        if node.children:
            if mode not in ("promote", "cascade"):
                raise ValueError("《%s》是一个大标题，含 %d 个子条目，请指定 mode=promote 或 cascade"
                                 % (node.title, len(node.children)))
        self.push()
        if node.children:
            if mode == "promote":
                kids = list(node.children)
                for c in reversed(kids):
                    parent.insert(idx, c)
                del parent[idx + len(kids)]
                victims = [node]
                msg = "删除大标题《%s》，%d 个子条目已提升到上一层" % (node.title, len(kids))
            else:
                victims = list(_walk_nodes([node]))
                del parent[idx]
                msg = "删除大标题《%s》（连带 %d 条）" % (node.title, len(node.children))
        else:
            victims = [node]
            del parent[idx]
            msg = "删除《%s》%s" % (node.title, "（文件已标记删除）" if physical and node.file else "（仅移出目录）")
        # 先从树上摘掉，再判断文件是否还被别的目录条目引用；卷自身的正文页
        # 以前因为 kind=="group" 被跳过，删完会在包里留下一份没人引用的文件。
        if physical:
            alive = {n.file for n in _walk_nodes(self.toc) if n.file}
            for v in victims:
                if v.file and v.file not in alive:
                    self._mark_removed(v)
        self.dirty = True
        return msg

    def _mark_removed(self, node: Node) -> None:
        path = node.file
        if not path:
            return
        in_original = path in self.book.infos
        # 本次会话新写入的内容（新增章节、卷首页、换封面覆盖同名文件）先从会话撤掉
        if path in self.new_files:
            del self.new_files[path]
        if not in_original:
            dead_ids = {m["id"] for m in self.new_manifest if m["path"] == path}
            self.new_manifest = [m for m in self.new_manifest if m["path"] != path]
            if dead_ids:
                self.spine_append = [i for i in self.spine_append if i not in dead_ids]
            return
        item = next((m for m in self.book.manifest if m["path"] == path), None)
        if item is None:
            return
        if not any(r.get("path") == path for r in self.removed):
            self.removed.append({"path": path, "item_id": item["id"]})

    def add_group(self, title: str, at: str = "end") -> str:
        title = (title or "").strip() or "新建大标题"
        container, idx = parse_target(self.toc, at)
        self.push()
        node = Node("group", title)
        container.insert(idx, node)
        self.dirty = True
        return "新增大标题《%s》于第 %d 位" % (title, idx + 1)

    def root_of(self, node: Node) -> Optional[Node]:
        """node 所属的一级条目（自己就是一级条目时返回它自己）"""
        def contains(n: Node) -> bool:
            return n is node or any(contains(c) for c in n.children)

        return next((n for n in self.toc if contains(n)), None)

    def promote_to_top(self, path: str) -> str:
        """把某个下级条目升为一级条目：挪到它所属一级条目的后面。

        条目自带的子级与正文链接原样带走；原大标题若因此空了也不自动删除
        （交给「校验 → 修复 / 删除空大标题」处理，避免误会式删数据）。
        """
        node, parent_list, _idx = locate(self.toc, path)
        if parent_list is self.toc:
            raise ValueError("《%s》已经是一级条目，不需要升级" % node.title)
        owner = self.root_of(node)
        if owner is None:      # pragma: no cover - locate 已保证节点在树里
            raise ValueError("找不到《%s》所属的一级条目" % node.title)
        pos = next(i for i, n in enumerate(self.toc) if n is owner)
        self.push()
        moved, _desc = move_node(self.toc, path, str(pos + 2))
        self.dirty = True
        self.log.append("升级为一级：%s" % moved.title)
        return "把《%s》升为一级，排在《%s》之后" % (moved.title, owner.title)

    def wrap_group(self, paths: List[str], title: str) -> str:
        if not paths:
            raise ValueError("请至少指定一个子条目")
        title = (title or "").strip() or "新建大标题"
        nodes = []
        for p in paths:
            node, parent, idx = locate(self.toc, p)
            nodes.append((p, node, parent, idx))
        # 必须同层且连续
        parents = {id(x[2]) for x in nodes}
        if len(parents) != 1:
            raise ValueError("被分组的条目必须处于同一层级")
        parent = nodes[0][2]
        idxs = sorted(x[3] for x in nodes)
        if idxs != list(range(idxs[0], idxs[0] + len(idxs))):
            raise ValueError("被分组的条目必须是连续的一段")
        self.push()
        group = Node("group", title)
        # 按文档顺序收纳（调用方传入的 paths 顺序不保证是正序）
        group.children = [x[1] for x in sorted(nodes, key=lambda t: t[3])]
        for _ in range(len(nodes)):
            del parent[idxs[0]]
        parent.insert(idxs[0], group)
        self.dirty = True
        return "已将 %d 个条目归入大标题《%s》" % (len(nodes), title)

    # -- 直接输入正文新增章节 ---------------------------------------------
    def _doc_target(self, link_css: bool = True) -> Tuple[str, Optional[str]]:
        """新章节落在哪个目录、挂哪张样式表：沿用书中正文最常见的位置与样式"""
        dirs: Dict[str, int] = {}
        for m in self.book.manifest:
            if m["media_type"] == "application/xhtml+xml":
                d = dirname(m["path"])
                dirs[d] = dirs.get(d, 0) + 1
        content_dir = max(dirs, key=lambda k: dirs[k]) if dirs else self.book.opf_dir

        css_href = None
        if link_css:
            css = next((m for m in self.book.manifest if m["media_type"] == "text/css"), None)
            if css is not None:
                css_href = encode_href(relative_path(content_dir, css["path"])) if content_dir \
                    else encode_href(basename(css["path"]))
        return content_dir, css_href

    def _next_chapter_title(self) -> str:
        """没填标题时的默认名：新章节 / 新章节 2 / 新章节 3…（保证不重名）"""
        existing = {n.title for n in _walk_nodes(self.toc)}
        base = "新章节"
        if base not in existing:
            return base
        i = 2
        while "%s %d" % (base, i) in existing:
            i += 1
        return "%s %d" % (base, i)

    def add_chapter(self, title: str, text: str, *, at: str = "end",
                    para_mode: str = "auto", link_css: bool = True) -> Dict[str, Any]:
        """
        把用户直接输入的正文作为一个新章节追加到本书：
        新增 XHTML 文件 + manifest 项 + spine 项 + 目录条目，原有内容与元数据不动。

        title 留空时自动命名；text 只有空白字符时报错（不写入任何文件）。
        """
        try:
            import txtconv  # type: ignore
        except ImportError:  # pragma: no cover - 单独运行 src 目录时的兜底
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import txtconv  # type: ignore

        paragraphs, used_mode = typed_paragraphs(text, para_mode)
        if not paragraphs:
            raise ValueError("章节正文为空：请输入正文后再添加")

        name = re.sub(r"\s+", " ", (title or "")).strip()
        name = txtconv.tidy_title(name)[:120] or self._next_chapter_title()

        # 插入位置先校验：非法位置要在这里就失败，否则会留下「进了 spine 却不在目录里」的孤儿章节
        container, idx = parse_target(self.toc, at)

        content_dir, css_href = self._doc_target(link_css)
        used_paths = set(self.book.infos) | set(self.new_files)
        used_ids = {m["id"] for m in self.book.manifest} | {m["id"] for m in self.new_manifest}

        seq = 1
        while True:
            stem = "chap-%03d" % seq
            path = (content_dir + "/" + stem + ".xhtml") if content_dir else (stem + ".xhtml")
            if path not in used_paths and stem not in used_ids:
                break
            seq += 1

        self.push()

        chapter = txtconv.Chapter(name, 2, paragraphs)
        xhtml = txtconv.build_xhtml(chapter, epub_version=self.book.version,
                                    language=self.book.metadata.get("language") or "zh",
                                    css_href=css_href)
        node = Node("doc", name, path, "", "")
        self.new_files[path] = xhtml.encode("utf-8")
        self.new_manifest.append({"id": stem, "path": path,
                                  "media_type": "application/xhtml+xml"})
        self.spine_append.append(stem)
        container.insert(idx, node)

        self.dirty = True
        self.log.append("新增章节：%s（%d 字）" % (name, sum(len(p) for p in paragraphs)))
        return {
            "title": name,
            "path": path,
            "uid": node.uid,
            "chars": sum(len(p) for p in paragraphs),
            "paragraphs": len(paragraphs),
            "para_mode": used_mode,
            "where": "目录末尾" if str(at).strip() in ("", "end", "last") else "指定位置",
        }

    # -- 阅读窗口编辑正文 -------------------------------------------------
    def chapter_text(self, path: str) -> str:
        """取出某正文文件的段落纯文本（段之间空行分隔），供编辑框展示。"""
        if path in self.new_files:
            html = self.new_files[path].decode("utf-8", "replace")
        elif path in self.book.infos:
            html = self.book.text(path)
        else:
            raise ValueError("正文文件不存在：%s" % path)
        return chapter_text_of(html)

    def edit_chapter_text(self, path: str, text: str) -> Dict[str, Any]:
        """把编辑后的正文写回（可撤销）。

        优先写入 new_files（不动原包字节），导出时自然覆盖原文件；
        段数不一致且含图片/表格时抛 ValueError，防止误删内容。
        """
        if path in self.new_files:
            html = self.new_files[path].decode("utf-8", "replace")
        elif path in self.book.infos:
            html = self.book.text(path)
        else:
            raise ValueError("正文文件不存在：%s" % path)
        new_html, report = apply_chapter_text(html, text)
        self.push()
        self.new_files[path] = new_html.encode("utf-8")
        self.dirty = True
        self.log.append("编辑正文：%s（%d 段）" % (basename(path), report["paragraphs"]))
        report["path"] = path
        return report

    # -- TXT 追加 --------------------------------------------------------
    def append_txt(self, txt_path: str, *, group_title: Optional[str] = None,
                   at: str = "end", split: str = "auto", size: int = 4000,
                   para_mode: str = "line", encoding: Optional[str] = None,
                   link_css: bool = True, drop_page_numbers: bool = False,
                   rules=None, llm=None, skip=None) -> Dict[str, Any]:
        """
        把 TXT 按章节切分后作为新章节追加到本书：
        新增 XHTML 文件 + manifest 项 + spine 项 + 目录条目，原有章节与元数据不动。

        llm: 可选的 LLM 辅助裁定（llmseg.LLMOptions / dict / None），
             失败时自动回退本地规则，不影响追加本身。
        """
        try:
            import txtconv  # type: ignore
        except ImportError:  # pragma: no cover - 单独运行 src 目录时的兜底
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import txtconv  # type: ignore

        text, used_enc = txtconv.read_text_file(txt_path, encoding)
        base_title = os.path.splitext(os.path.basename(txt_path))[0] or "追加内容"
        chapters, stats = txtconv.split_chapters(
            text, base_title, mode=split, size=size,
            para_mode=para_mode, drop_page_numbers=drop_page_numbers, rules=rules,
            llm=llm)
        chapters = _without_skipped(chapters, skip)
        if not chapters:
            raise ValueError("TXT 没有任何可用的正文内容：%s" % txt_path)
        if not any(c.char_count for c in chapters):
            raise ValueError("TXT 内容为空（只有标题、没有正文），已中止：%s" % txt_path)

        # 插入位置先校验：非法位置必须在这里就失败，
        # 否则下面已经把新文件写进会话，抛异常后会留下「目录里看不到却进了 spine」的孤儿章节
        container, idx = parse_target(self.toc, at)

        # 内容目录与样式表：沿用书中正文最常见的位置，保证排版观感一致
        content_dir, css_href = self._doc_target(link_css)

        used_paths = set(self.book.infos) | set(self.new_files)
        used_ids = {m["id"] for m in self.book.manifest} | {m["id"] for m in self.new_manifest}

        self.push()

        seq = 0
        entries: List[Tuple[int, Node]] = []
        for ch in chapters:
            # 纯标题（卷/部，无正文）→ 仅作大标题，不生成空白页
            if ch.level == 1 and ch.char_count == 0:
                entries.append((1, Node("group", ch.title)))
                continue

            seq += 1
            stem = "txt-%03d" % seq
            path = (content_dir + "/" + stem + ".xhtml") if content_dir else (stem + ".xhtml")
            k = 1
            while path in used_paths:
                k += 1
                path = (content_dir + "/" + "%s-%d.xhtml" % (stem, k)) if content_dir else \
                    ("%s-%d.xhtml" % (stem, k))
            used_paths.add(path)

            item_id = stem
            while item_id in used_ids:
                k += 1
                item_id = "%s-%d" % (stem, k)
            used_ids.add(item_id)

            xhtml = txtconv.build_xhtml(ch, epub_version=self.book.version,
                                        language=self.book.metadata.get("language") or "zh",
                                        css_href=css_href)
            self.new_files[path] = xhtml.encode("utf-8")
            self.new_manifest.append({"id": item_id, "path": path,
                                      "media_type": "application/xhtml+xml"})
            self.spine_append.append(item_id)
            entries.append((ch.level, Node("doc", ch.title, path, "", "")))

        # 挂到目录树上（container / idx 已在前面校验过）
        if group_title:
            group = Node("group", group_title.strip() or "新增章节")
            container.insert(idx, group)
            group.children.extend(n for _lv, n in entries)
            where = "大标题《%s》下" % group.title
        else:
            pos = idx
            current: Optional[Node] = None
            for level, node in entries:
                if level == 1:
                    container.insert(pos, node)
                    pos += 1
                    current = node
                elif current is not None:
                    current.children.append(node)
                else:
                    container.insert(pos, node)
                    pos += 1
            where = "目录末尾" if at in ("end", "") else "指定位置"

        self.dirty = True
        self.log.append("追加 TXT：%s" % txt_path)
        return {
            "encoding": used_enc,
            "chapters": len([1 for lv, _ in entries if lv == 2]) or len(entries),
            "groups": len([1 for lv, _ in entries if lv == 1]),
            "files": [m["path"] for m in self.new_manifest],
            "where": where,
            "split_rule": stats.get("rule"),
            "headings": stats.get("headings", 0),
            "chars": sum(c.char_count for c in chapters),
            "llm": stats.get("llm"),
        }

    # -- DOCX 追加 --------------------------------------------------------
    def append_docx(self, docx_path: str, *, group_title: Optional[str] = None,
                    at: str = "end", split_level: int = 1,
                    link_css: bool = True, skip=None,
                    rules=None, size: int = 4000) -> Dict[str, Any]:
        """
        把 DOCX 按标题切分后作为新章节追加：保留加粗/斜体、列表、表格、图片。
        """
        try:
            import docxconv  # type: ignore
        except ImportError:  # pragma: no cover
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import docxconv  # type: ignore

        doc = docxconv.read_docx(docx_path, split_level=split_level, rules=rules, size=size)
        chapters = _without_skipped(doc.chapters, skip)
        if not chapters:
            raise ValueError("DOCX 里没有任何可用的正文内容：%s" % docx_path)

        # 插入位置先校验：失败时必须还没有往会话里写任何东西
        container, ins = parse_target(self.toc, at)

        dirs: Dict[str, int] = {}
        for m in self.book.manifest:
            if m["media_type"] == "application/xhtml+xml":
                d = dirname(m["path"])
                dirs[d] = dirs.get(d, 0) + 1
        content_dir = max(dirs, key=lambda k: dirs[k]) if dirs else self.book.opf_dir

        css_href = None
        if link_css:
            css = next((m for m in self.book.manifest if m["media_type"] == "text/css"), None)
            if css is not None:
                css_href = encode_href(relative_path(content_dir, css["path"])) if content_dir \
                    else encode_href(basename(css["path"]))

        used_paths = set(self.book.infos) | set(self.new_files)
        used_ids = {m["id"] for m in self.book.manifest} | {m["id"] for m in self.new_manifest}

        self.push()

        entries: List[Node] = []
        image_count = 0
        for idx, ch in enumerate(chapters, start=1):
            stem = "docx-%03d" % idx
            path = (content_dir + "/" + stem + ".xhtml") if content_dir else (stem + ".xhtml")
            k = 1
            while path in used_paths:
                k += 1
                path = (content_dir + "/" + "%s-%d.xhtml" % (stem, k)) if content_dir \
                    else ("%s-%d.xhtml" % (stem, k))
            used_paths.add(path)

            item_id = stem
            k = 1
            while item_id in used_ids:
                k += 1
                item_id = "%s-%d" % (stem, k)
            used_ids.add(item_id)

            # 本章用到的图片：落到 <正文目录>/media/ 下，名字带章节前缀避免冲突
            href_map: Dict[str, str] = {}
            for media_name in ch.images():
                data = doc.media.get(media_name)
                if not data:
                    continue
                ext = posixpath.splitext(media_name)[1].lower() or ".png"
                media_type = docxconv.MEDIA_TYPES.get(ext)
                if not media_type:
                    continue
                fname = "%s-%s%s" % (stem, posixpath.splitext(posixpath.basename(media_name))[0], ext)
                media_path = ((content_dir + "/media/") if content_dir else "media/") + fname
                k = 1
                while media_path in used_paths:
                    k += 1
                    media_path = ((content_dir + "/media/") if content_dir else "media/") + \
                        "%s-%d%s" % (posixpath.splitext(fname)[0], k, ext)
                used_paths.add(media_path)
                self.new_files[media_path] = data

                mid = "img-%s" % posixpath.splitext(fname)[0]
                k = 1
                while mid in used_ids:
                    k += 1
                    mid = "img-%s-%d" % (posixpath.splitext(fname)[0], k)
                used_ids.add(mid)
                self.new_manifest.append({"id": mid, "path": media_path, "media_type": media_type})
                href_map[media_name] = encode_href(relative_path(dirname(path), media_path))
                image_count += 1

            body = docxconv.render_blocks(ch, lambda m: href_map.get(m, ""),
                                          heading_base=split_level)
            xhtml = docxconv.wrap_xhtml(body, ch.title,
                                        epub_version=self.book.version,
                                        language=self.book.metadata.get("language") or "zh",
                                        css_href=css_href)
            self.new_files[path] = xhtml.encode("utf-8")
            self.new_manifest.append({"id": item_id, "path": path,
                                      "media_type": "application/xhtml+xml"})
            self.spine_append.append(item_id)
            entries.append(Node("doc", ch.title, path, "", ""))

        # 挂到目录树上（container / ins 已在前面校验过）
        tree = _tree_from_chapters(chapters, entries)
        if group_title:
            group = Node("group", group_title.strip() or "DOCX 导入")
            container.insert(ins, group)
            group.children.extend(tree)
            where = "大标题《%s》下" % group.title
        else:
            container[ins:ins] = tree
            where = "目录末尾" if at in ("end", "") else "指定位置"

        self.dirty = True
        self.log.append("追加 DOCX：%s" % docx_path)
        return {
            "title": doc.title,
            "author": doc.author,
            "chapters": len(entries),
            "images": image_count,
            "split_level": split_level,
            "where": where,
            "files": [m["path"] for m in self.new_manifest
                      if m["media_type"] == "application/xhtml+xml"],
        }

    # -- EPUB 合并 --------------------------------------------------------
    def merge_epubs(self, paths: List[str], group_each: bool = True,
                    prefix: str = "merged") -> Dict[str, Any]:
        """
        把若干本 EPUB 合并进当前书：
        每本书的资源整棵子树搬到 <prefix>/bN/ 下（内部相对链接原样有效），
        manifest / spine / 目录按新路径重映射，元数据以当前书为准。
        """
        if not paths:
            raise ValueError("请至少指定一本要合并的 EPUB")

        self_path = os.path.abspath(self.book.path)
        others: List[EpubBook] = []
        for p in paths:
            if os.path.abspath(p) == self_path:
                raise ValueError("不能把书合并进它自己：%s" % p)
            book = EpubBook(p)
            if "META-INF/encryption.xml" in book.infos:
                raise ValueError("《%s》包含加密条目（DRM 或字体混淆），无法合并：%s"
                                 % (book.metadata.get("title") or basename(p), p))
            others.append(book)

        with self._atomic():
            used_paths = set(self.book.infos) | set(self.new_files)
            used_ids = {m["id"] for m in self.book.manifest} | {m["id"] for m in self.new_manifest}
            prefix_dir = (prefix or "merged").strip("/")
            added_nodes: List[Node] = []
            warnings: List[str] = []
            stats: List[Dict[str, Any]] = []
            total_docs = total_groups = total_files = 0

            for bi, other in enumerate(others, start=1):
                src_dir = other.opf_dir
                base_dir = ((self.book.opf_dir + "/") if self.book.opf_dir else "") + \
                    "%s/b%d" % (prefix_dir, bi)
                skip = {other.opf_path}
                if other.nav_path:
                    skip.add(other.nav_path)
                if other.ncx_path:
                    skip.add(other.ncx_path)

                src_to_new: Dict[str, str] = {}
                for name in other.order:
                    if not name or name.endswith("/") or name == "mimetype":
                        continue
                    if name.startswith("META-INF/") or name in skip:
                        continue
                    if src_dir and name.startswith(src_dir + "/"):
                        new = base_dir + "/" + name[len(src_dir) + 1:]
                    elif not src_dir:
                        new = base_dir + "/" + name
                    else:
                        # 落在 OPF 目录之外的资源（少见的共享目录），单独收纳并改写引用
                        new = base_dir + "/_ext/" + posixpath.basename(name)
                    if new in used_paths:
                        stem, ext = posixpath.splitext(new)
                        k = 1
                        while new in used_paths:
                            k += 1
                            new = "%s-%d%s" % (stem, k, ext)
                    used_paths.add(new)
                    src_to_new[name] = new
                    self.new_files[new] = other.read(name)

                # 跨版本合并（EPUB2 ↔ EPUB3）需要统一 XHTML 文档头，否则校验报 HTM-004
                target_epub2 = str(self.book.version).startswith("2")
                cross_version = (str(other.version).startswith("2") != target_epub2)
                if cross_version:
                    warnings.append("《%s》是 EPUB %s，与主书版本不同，已统一 XHTML 文档头"
                                    % (other.metadata.get("title") or basename(other.path),
                                       other.version))

                for name, new in list(src_to_new.items()):
                    ext = posixpath.splitext(name)[1].lower()
                    if ext not in (".xhtml", ".html", ".htm", ".css", ".svg"):
                        continue
                    text = _decode_xml_text(self.new_files[new])
                    updated = text
                    if cross_version and ext in (".xhtml", ".html", ".htm"):
                        updated = _normalize_xhtml(updated, target_epub2)
                    if src_dir:
                        updated = _rewrite_external_refs(updated, name, new, src_dir, src_to_new)
                    if updated != text:
                        self.new_files[new] = updated.encode("utf-8")

                # manifest / spine
                mt_by_path = {m["path"]: m["media_type"] for m in other.manifest}
                id_by_path = {m["path"]: m["id"] for m in other.manifest}
                props_by_path = {m["path"]: m["properties"] for m in other.manifest}
                id_map: Dict[str, str] = {}
                for name, new in src_to_new.items():
                    media_type = mt_by_path.get(name) or guess_media_type(new)
                    if not media_type or media_type == "application/x-dtbncx+xml":
                        continue
                    raw_id = id_by_path.get(name) or posixpath.splitext(posixpath.basename(new))[0]
                    safe = re.sub(r"[^0-9A-Za-z_-]", "-", raw_id) or "item"
                    item_id = "b%d-%s" % (bi, safe)
                    if item_id in used_ids:
                        k = 1
                        base_id = item_id
                        while item_id in used_ids:
                            k += 1
                            item_id = "%s-%d" % (base_id, k)
                    used_ids.add(item_id)
                    id_map[name] = item_id
                    # 保留 svg/scripted 等属性；nav 与 cover-image 不重复声明
                    props = " ".join(x for x in (props_by_path.get(name) or "").split()
                                     if x not in ("nav", "cover-image"))
                    entry = {"id": item_id, "path": new, "media_type": media_type}
                    if props:
                        entry["properties"] = props
                    self.new_manifest.append(entry)

                for ir in other.spine:
                    item = ir["item"]
                    if not item:
                        continue
                    nid = id_map.get(item["path"])
                    if nid and nid not in self.spine_append:
                        self.spine_append.append(nid)

                # 目录映射
                def convert(nodes: List[Node]) -> List[Node]:
                    out: List[Node] = []
                    for n in nodes:
                        if n.file:
                            newf = src_to_new.get(n.file)
                            if not newf:
                                continue
                            c = Node("doc", n.title, newf, n.anchor, "")
                            c.children = convert(n.children)
                            out.append(c)
                        elif n.children:
                            c = Node("group", n.title)
                            c.children = convert(n.children)
                            if c.children:
                                out.append(c)
                    return out

                sub = convert(other.toc)
                title = other.metadata.get("title") or posixpath.splitext(os.path.basename(other.path))[0]
                if not sub:
                    warnings.append("《%s》没有可映射的目录条目，正文已并入但不进目录" % title)
                    continue
                if group_each:
                    g = Node("group", title)
                    g.children = sub
                    added_nodes.append(g)
                else:
                    added_nodes.extend(sub)

                cnt = count_nodes(sub)
                total_docs += cnt["docs"]
                total_groups += cnt["groups"]
                total_files += len(src_to_new)
                stats.append({"title": title, "path": other.path, "docs": cnt["docs"],
                              "groups": cnt["groups"], "files": len(src_to_new),
                              "dir": base_dir})

                # 元数据差异提示（合并后统一用主书的）
                for key, label in (("language", "语言"), ("creators", "作者")):
                    if other.metadata.get(key) and other.metadata.get(key) != self.book.metadata.get(key):
                        warnings.append("《%s》的%s与主书不同，合并后沿用主书" % (title, label))

            if not added_nodes:
                raise ValueError("没有合并到任何内容，请检查这些 EPUB 的目录结构")

            self.toc.extend(added_nodes)
            self.dirty = True
            self.log.append("合并 %d 本 EPUB" % len(stats))
            return {
                "books": stats,
                "chapters": total_docs,
                "groups": total_groups,
                "files": total_files,
                "prefix": prefix_dir,
                "warnings": warnings,
            }

    # -- 元数据编辑 ------------------------------------------------------
    def metadata(self) -> Dict[str, Any]:
        """当前元数据快照（供编辑对话框回填）"""
        md = self.book.metadata
        cover = self.book.cover()
        return {
            "title": md.get("title", ""),
            "sort_title": md.get("sort_title", ""),
            "creators": "、".join(md.get("creators") or []),
            "sort_creator": md.get("sort_creator", ""),
            "language": md.get("language", ""),
            "identifier": md.get("identifier", ""),
            "publisher": md.get("publisher", ""),
            "date": md.get("date", ""),
            "description": md.get("description", ""),
            "subjects": "、".join(md.get("subjects") or []),
            "series": md.get("series", ""),
            "series_index": md.get("series_index", ""),
            "rating": md.get("rating", ""),
            "has_cover": bool(cover),
            "cover_type": cover[1] if cover else "",
        }

    def update_metadata(self, values: Dict[str, Any], cover_bytes: Optional[bytes] = None,
                        cover_name: str = "") -> List[str]:
        """更新 OPF 元数据（可撤销）。

        values 的键与 metadata() 一致，且**只需传要改的字段**：
        未出现的键保持原值；空字符串表示清空该项（书名 / 语言是 EPUB 必填项，
        已有标识符时也不能清空，这些会直接报错）。可选字段清空后元素会被移除，
        避免留下空 <dc:*/> 让 EPUBCheck 判 RSC-005。
        """
        book = self.book
        pkg = book.pkg
        md = _metadata_el(pkg)
        if md is None:
            raise ValueError("这本 EPUB 没有 metadata 节点，无法编辑")
        # 必填字段先校验，失败时不占用撤销步、也不改动 DOM
        for key, label in (("title", "书名"), ("language", "语言")):
            if key in values and not str(values.get(key) or "").strip():
                raise ValueError("%s不能为空（EPUB 要求必须存在）" % label)
        if ("identifier" in values and not str(values.get("identifier") or "").strip()
                and _dc_children(md, "identifier")):
            raise ValueError("标识符不能为空（EPUB 要求必须存在）")
        epub2 = str(book.version).startswith("2")
        self.push()
        changed: List[str] = []

        raw_title = values.get("title")
        sort_title = values.get("sort_title")
        if raw_title is not None:
            title_node = _set_dc(pkg, md, "title", str(raw_title).strip(), "title")
            changed.append("书名")
        else:
            title_node = (_dc_children(md, "title") or [None])[0]
        if title_node is not None and not title_node.get("id"):
            title_node.set("id", "title")
        if raw_title is not None or sort_title is not None:
            _set_file_as(pkg, md, "title", title_node,
                         (sort_title or "").strip(), epub2)

        raw_creators = values.get("creators")
        if raw_creators is not None:
            names = [c.strip() for c in re.split(r"[、,;；/]", str(raw_creators)) if c.strip()]
            nodes = _dc_children(md, "creator")
            first = nodes[0] if nodes else None
            if not names:
                # 清空作者 = 移除元素，而不是留一个空的 <dc:creator/>
                for c in nodes:
                    detach(md, c)
                first = None
            elif first is None:
                first = el("dc:creator", {"id": "creator"}, [tx(names[0])])
                _append_md(md, first)
            else:
                first.children = [tx(names[0])]
                if not first.get("id"):
                    first.set("id", "creator")
                for extra in nodes[1:]:
                    detach(md, extra)
            if first is not None:
                for name in names[1:]:
                    _append_md(md, el("dc:creator", children=[tx(name)]))
            _set_file_as(pkg, md, "creator", first,
                         (values.get("sort_creator") or "").strip(), epub2)
            changed.append("作者")

        if values.get("language") is not None:
            _set_dc(pkg, md, "language", str(values.get("language")).strip())
            changed.append("语言")

        if values.get("identifier") is not None:
            ident = str(values.get("identifier")).strip()
            uid = pkg.get("unique-identifier")
            target = next((c for c in _dc_children(md, "identifier")
                           if (c.get("id") or "") == uid), None)
            if target is None:
                target = _dc_children(md, "identifier")[0] if _dc_children(md, "identifier") else None
            if target is not None:
                target.children = [tx(ident)]
            else:
                _set_dc(pkg, md, "identifier", ident, "bookid")
            changed.append("标识符")

        for key, dc_name, label in (("publisher", "publisher", "出版方"),
                                    ("date", "date", "出版日期"),
                                    ("description", "description", "简介")):
            if values.get(key) is not None:
                _set_dc(pkg, md, dc_name, str(values.get(key)).strip())
                changed.append(label)

        if values.get("subjects") is not None:
            for c in _dc_children(md, "subject"):
                detach(md, c)
            for tag in re.split(r"[、,;；]", str(values.get("subjects") or "")):
                tag = tag.strip()
                if tag:
                    _append_md(md, el("dc:subject", children=[tx(tag)]))
            changed.append("标签")

        for key, prop, label in (("series", "calibre:series", "丛书"),
                                 ("series_index", "calibre:series_index", "丛书编号"),
                                 ("rating", "calibre:rating", "评分")):
            if values.get(key) is not None:
                _set_meta(pkg, md, prop, str(values.get(key) or "").strip(), epub2)
                changed.append(label)

        if cover_bytes:
            if self._replace_cover(cover_bytes):
                changed.append("封面")

        book.opf_text = serialize_xml(book.opf_doc)
        book.metadata = book._read_metadata()
        book.manifest = book._read_manifest()
        book.spine = book._read_spine()
        self.dirty = True
        return changed

    def current_cover(self) -> Optional[Tuple[bytes, str]]:
        """当前封面：优先本次会话刚换上的那张（还没导出写入），否则读原书"""
        pending = getattr(self, "pending_cover", None)
        if pending and pending[0] in self.new_files:
            return self.new_files[pending[0]], pending[1]
        return self.book.cover()

    def set_cover(self, data: bytes) -> str:
        """只换封面，不动任何其它元数据（一次撤销即可退回）

        与 update_metadata 分开：换封面是独立动作，不该顺手把别的字段重写一遍。
        """
        if not data:
            raise ValueError("没有图片数据")
        if not _sniff_image_ext(data):
            raise ValueError("不支持的封面图片格式（支持 JPG / PNG / GIF / WEBP）")
        self.push()
        path = self._replace_cover(data)
        if not path:
            raise ValueError("封面替换失败")
        media = {"jpg": "image/jpeg", "png": "image/png",
                 "gif": "image/gif", "webp": "image/webp"}[_sniff_image_ext(data)]
        self.pending_cover = (path, media)
        book = self.book
        book.opf_text = serialize_xml(book.opf_doc)
        book.metadata = book._read_metadata()
        book.manifest = book._read_manifest()
        book.spine = book._read_spine()
        self.dirty = True
        self.log.append("更换封面")
        return "已更换封面"

    def _replace_cover(self, data: bytes) -> str:
        """替换封面：同扩展名直接覆盖，否则新建文件并移除旧项"""
        book = self.book
        ext = _sniff_image_ext(data)
        if not ext:
            raise ValueError("不支持的封面图片格式（支持 JPG / PNG / GIF / WEBP）")
        media = {"jpg": "image/jpeg", "png": "image/png",
                 "gif": "image/gif", "webp": "image/webp"}[ext]

        cover_item = None
        md = first_child(book.pkg, "metadata")
        cover_id = None
        if md is not None:
            for m in child_els(md, "meta"):
                if (m.get("name") or "") == "cover":
                    cover_id = m.get("content")
        if cover_id:
            cover_item = next((x for x in book.manifest if x["id"] == cover_id), None)
        if cover_item is None:
            cover_item = next((x for x in book.manifest
                               if "cover-image" in (x["properties"] or "").split()), None)

        if cover_item is not None:
            old_ext = posixpath.splitext(cover_item["path"])[1].lower().lstrip(".")
            if old_ext == ext:
                self.new_files[cover_item["path"]] = data
                return cover_item["path"]
            base_dir = dirname(cover_item["path"])
            self.removed.append({"path": cover_item["path"], "item_id": cover_item["id"]})
        else:
            base_dir = posixpath.join(book.opf_dir, "Images") if book.opf_dir else "Images"

        used = set(self.book.infos) | set(self.new_files)
        path = posixpath.join(base_dir, "cover." + ext)
        k = 1
        while path in used:
            k += 1
            path = posixpath.join(base_dir, "cover-%d.%s" % (k, ext))
        self.new_files[path] = data

        used_ids = {m["id"] for m in book.manifest} | {m["id"] for m in self.new_manifest}
        new_id = "cover-image"
        k = 1
        while new_id in used_ids and (cover_item is None or new_id != cover_item["id"]):
            k += 1
            new_id = "cover-image-%d" % k
        self.new_manifest.append({"id": new_id, "path": path, "media_type": media,
                                  "properties": "cover-image"})
        if md is not None:
            _set_meta(book.pkg, md, "cover", new_id, True)
        return path

    # -- 版本升级 --------------------------------------------------------
    @property
    def can_upgrade(self) -> bool:
        return str(self.book.version).startswith("2")

    def upgrade_plan(self) -> Dict[str, Any]:
        """列出 EPUB2 → EPUB3 会做哪些事（只读）"""
        if not self.can_upgrade:
            return {"needed": False, "from": str(self.book.version),
                    "to": str(self.book.version), "items": []}
        has_nav = bool(self.book.nav_path)
        md = first_child(self.book.pkg, "metadata")
        has_modified = False
        has_cover_meta = False
        if md is not None:
            for m in child_els(md, "meta"):
                if (m.get("property") or "") == "dcterms:modified":
                    has_modified = True
                if (m.get("name") or "") == "cover":
                    has_cover_meta = True
        docs = sum(1 for m in self.book.manifest
                   if m["media_type"] == "application/xhtml+xml")

        items = ["package 版本号 %s → 3.0" % self.book.version]
        items.append("新建 nav.xhtml 目录（EPUB3 必需）" if not has_nav
                     else "复用现有 nav.xhtml（补 nav 属性）")
        items.append("补 dcterms:modified（EPUB3 必需）" if not has_modified
                     else "刷新 dcterms:modified 为当前时间")
        if has_cover_meta:
            items.append("给封面图片补 cover-image 属性")
        items.append("正文文档头统一为 HTML5（%d 篇）" % docs)
        items.append("保留 toc.ncx 以兼容旧阅读器")
        return {"needed": True, "from": str(self.book.version), "to": "3.0", "items": items}

    def upgrade_to_epub3(self, out_path: str, **kwargs) -> Dict[str, Any]:
        """导出为 EPUB3（不改动当前会话），返回报告"""
        return self.export(out_path, target_version="3.0", touch_modified=True, **kwargs)

    # -- EPUB 3 标准化（校验页「标准化」/ CLI standardize）------------------
    def standardize_plan(self) -> Dict[str, Any]:
        """只读：列出把当前书标准化为 EPUB 3 规范要做哪些事。

        与 standardize() 共用同一套草稿改写逻辑（只读副本上执行），
        所以「计划里列的」与「真正做掉的」一致。
        """
        draft = _std_build_draft(self, _iso_now())
        items = list(draft["items"])
        blocked = bool(draft.get("blocked"))
        reason = ""
        if blocked:
            reason = draft.get("blocked_reason") or "结构不完整，无法标准化为 EPUB 3"
            items = []
        return {"needed": bool(items) and not blocked, "blocked": blocked, "reason": reason,
                "from": str(self.book.version), "to": "3.0", "items": items,
                "warnings": list(draft["warnings"]),
                "total": sum(i["count"] for i in items)}

    def prepare_standardize(self) -> Dict[str, Any]:
        """只读阶段：在快照/克隆上完成全部重计算，返回草稿供主线程提交。

        GUI 必须把这段放到工作线程、把 `_apply_standardize_draft()` 放到主线程：
        Qt 界面和 Session 状态都不能从工作线程改写。
        """
        draft = _std_build_draft(self, _iso_now())
        if draft.get("blocked"):
            raise ValueError(draft.get("blocked_reason") or "结构不完整，无法标准化为 EPUB 3")
        return draft

    def _apply_standardize_draft(self, draft: Dict[str, Any]) -> Dict[str, Any]:
        """提交 `prepare_standardize()` 的草稿（调用方保证在主线程且期间无人改会话）"""
        items = list(draft["items"])
        path_map = draft.get("path_map") or {}
        result: Dict[str, Any] = {
            "from": str(self.book.version), "to": "3.0",
            "changes": items, "warnings": list(draft["warnings"]),
            "logs": [], "changed": False,
            "added_files": sorted(p for p in draft["files"]
                                  if p not in self.book.infos and p not in self.new_files
                                  and p not in set(path_map.values())),
            "renamed_files": dict(path_map),
        }
        if not items:
            return result
        self.push()
        book = self.book
        if path_map:
            # 文件改名：目录节点 / 会话新文件 / 待删旧条目 / 封面缓存 / 新登记表全部跟着走
            for n in _walk_nodes(self.toc):
                if n.file in path_map:
                    n.file = path_map[n.file]
                    n.href_raw = ""
            self.new_files = {path_map.get(k, k): v for k, v in self.new_files.items()}
            existing_removed = {r.get("path") for r in self.removed}
            for old_p in path_map:
                if old_p not in existing_removed:
                    # 只删 ZIP 旧条目，不带 item_id：manifest 条目已改指向新文件名
                    self.removed.append({"path": old_p, "item_id": ""})
            pc = getattr(self, "pending_cover", None)
            if pc and pc[0] in path_map:
                self.pending_cover = (path_map[pc[0]], pc[1])
            self.new_manifest = [dict(m, path=path_map.get(m.get("path"), m.get("path")))
                                 for m in self.new_manifest]
        self.new_files.update(draft["files"])
        book.opf_doc = draft["opf_doc"]
        book.pkg = draft["pkg"]
        book.opf_text = serialize_xml(book.opf_doc)
        book.version = "3.0"
        book.nav_path = draft["nav_path"]
        book.ncx_path = draft["ncx_path"]
        self._sync_pending()
        book.metadata = book._read_metadata()
        book.manifest = book._read_manifest()
        book.spine = book._read_spine()
        self.touch_structure()
        self.dirty = True
        self.log.append("标准化为 EPUB 3：%d 项" % len(items))
        result["changed"] = True
        result["logs"] = [it["label"] for it in items]
        return result

    def standardize(self) -> Dict[str, Any]:
        """把当前会话标准化为 EPUB 3 规范（整批改动 = 一步撤销，不写盘）。

        覆盖：package 版本 / 元数据（必填字段、语言标签、日期、旧 opf:* 属性、
        丛书 belongs-to-collection、dcterms:modified、前缀声明）、manifest
        （失效项、重复项、媒体类型、href、id、未登记文件、properties）、
        spine、guide → landmarks、nav.xhtml（新建 / 文档头 / 目录 / landmarks）、
        toc.ncx、全部 XHTML 文档（HTML5 DOCTYPE / 命名空间 / lang / charset /
        title / head / body）、container.xml。无法安全处理的保持原样并写 warnings。
        """
        return self._apply_standardize_draft(self.prepare_standardize())

    # -- 章节编号 --------------------------------------------------------
    def numbering_plan(self, scope: str = "all", add_missing: bool = False,
                       style: Optional[Dict[str, str]] = None,
                       per_group: bool = False) -> Dict[str, Any]:
        """扫描编号（只读）。add_missing=True 时把无编号章节也纳入补号计划。

        per_group=True：每个大标题各自从 1 开始编号（各卷互不影响）。
        """
        if not scope or scope in ("all", "root"):
            return scan_numbering(self.toc, "", "整本书",
                                  add_missing=add_missing, style=style,
                                  per_group=per_group)
        node, _, _ = locate(self.toc, scope)
        label = ("大标题《%s》" % node.title) if node.is_group_like \
            else ("章节《%s》" % node.title)
        return scan_numbering(self.toc, scope, label,
                              add_missing=add_missing, style=style,
                              per_group=per_group)

    def tidy_titles(self, scope: str = "all", dry_run: bool = False,
                    paths: Optional[List[str]] = None) -> List[Dict[str, str]]:
        """只规范章节名（第二章.俾斯麦 → 第二章 俾斯麦），不动编号，可撤销

        paths：只处理这些目录路径（界面用来排除疑似混入正文的异常标题）；
               缺省时处理范围内的全部目录条目。
        """
        def walk(items, prefix=""):
            out = []
            for i, n in enumerate(items, start=1):
                path = ("%s.%d" % (prefix, i)) if prefix else str(i)
                out.append((path, n))
                if n.children:
                    out.extend(walk(n.children, path))
            return out

        if not scope or scope in ("all", "root"):
            nodes = walk(self.toc)
        else:
            node, _, _ = locate(self.toc, scope)
            nodes = [(scope, node)] + (walk(node.children, scope) if node.children else [])
        wanted = None if paths is None else {str(p) for p in paths}
        changes: List[Dict[str, str]] = []
        for path, item in nodes:
            if wanted is not None and path not in wanted:
                continue
            new = _tidy_title(item.title)
            if new and new != item.title:
                changes.append({"path": path, "old": item.title, "new": new})
        if dry_run or not changes:
            return changes
        self.push()
        for ch in changes:
            try:
                node, _, _ = locate(self.toc, ch["path"])
            except ValueError:
                continue
            node.title = ch["new"]
        self.dirty = True
        self.log.append("规范章节名：%d 处" % len(changes))
        return changes

    def renumber(self, scope: str = "all", dry_run: bool = False,
                 add_missing: bool = False,
                 style: Optional[Dict[str, str]] = None,
                 per_group: bool = False) -> List[Dict[str, str]]:
        """按目录顺序重排（可含补号）；per_group=True 时每个大标题各自从 1 开始"""
        plan = self.numbering_plan(scope, add_missing=add_missing, style=style,
                                   per_group=per_group)
        changes = plan.get("changes") or []
        if dry_run or not changes:
            return changes
        self.push()
        applied: List[Dict[str, str]] = []
        for ch in changes:
            try:
                node, _, _ = locate(self.toc, ch["path"])
            except ValueError:
                continue
            node.title = ch["new"]
            applied.append(ch)
        if applied:
            self.dirty = True
        return applied

    # -- 校验后修复 ------------------------------------------------------
    def _alive_files(self) -> set:
        alive = set(self.book.infos)
        alive |= set(self.new_files)
        for r in self.removed:
            alive.discard(r.get("path"))
        return alive

    def swallowed_groups(self) -> List[Node]:
        """与首章共用同一页、会被手机阅读器「吞掉第一章」的大标题"""
        out: List[Node] = []

        def walk(items):
            for n in items:
                if needs_volume_page(n):
                    out.append(n)
                if n.children:
                    walk(n.children)

        walk(self.toc)
        return out

    def fix_swallowed_groups(self) -> List[Dict[str, str]]:
        """给这些大标题各补一页卷标题页，返回补了哪些（导出时自动调用）

        修的是 NCX 的「同目标同 playOrder」：有了独立页面，组名与首章就不再指向
        同一个地址，手机阅读器也就不会把第一章当重复项合并掉。
        """
        if not self.swallowed_groups():
            return []
        files: Dict[str, bytes] = {p: b"" for p in self.book.order}
        order = list(self.book.order)
        made = make_volume_pages(self.toc, self.book, files, order, str(self.book.version))
        if not made:
            return []
        used = {m["id"] for m in self.book.manifest} | {m["id"] for m in self.new_manifest}
        for vp in made:
            self.new_files[vp["path"]] = files[vp["path"]]
            vid, k = "vol-exp", 2
            while vid in used:
                vid, k = "vol-exp-%d" % k, k + 1
            used.add(vid)
            self.new_manifest.append({"id": vid, "path": vp["path"],
                                      "media_type": "application/xhtml+xml"})
            self.spine_append.append(vid)
        self.touch_structure()
        self.dirty = True
        self.log.append("给 %d 个大标题补了卷标题页" % len(made))
        return made

    def _apply_opf_fixes(self, pkg: X) -> Dict[str, int]:
        """对 OPF DOM 执行包层修复（就地改写），返回各项修复计数。

        repair() 对真正的 book.pkg 调用；repair_plan() 对序列化克隆调用——
        两边共用同一段代码，「计划说能修」与「执行真修掉」永远一致。
        修复顺序有意排定：先删失效条目，再合并重复登记（改写引用），
        再给重复/缺失的 id 改名（spine 上第 k 个同名引用跟着改），
        最后清无效引用、补必填元数据、修唯一标识、清封面标记。
        """
        book = self.book
        alive = self._alive_files()
        counts = {"manifest": 0, "dup_path": 0, "dup_id": 0, "spine": 0,
                  "uid": 0, "meta": 0, "cover": 0,
                  "href_illegal": 0, "href_canon": 0, "spine_dup": 0}
        mf = first_child(pkg, "manifest")
        sp = first_child(pkg, "spine")
        md = first_child(pkg, "metadata")
        if mf is None:
            return counts

        def path_of(it):
            res = resolve_entry(book.opf_dir, it.get("href") or "", alive)
            return res[0] if res else ""

        def is_external(it):
            # EPUB3 允许 https: 等远程资源（properties="remote-resources"）；它们
            # 没有包内路径，不能按「缺失文件」误删，否则 repair() 会破坏合法的书。
            return resolve_entry(book.opf_dir, it.get("href") or "", alive) is None

        def entry_bytes(path):
            """取包内某条目的字节；取不到返回 None（此时不参与内容比对）"""
            if path in self.new_files:
                return self.new_files[path]
            try:
                if path in book.infos:
                    return book.read(path)
            except Exception:
                return None
            return None

        def spine_refs():
            return list(child_els(sp, "itemref")) if sp is not None else []

        # 0) href 规范化：把「照抄 ZIP 条目名」的写法改成合法 href
        #    解析时我们容忍字面名（见 resolve_entry），但写盘必须是 URL：
        #    字面 '%' 要写成 %25、字面 '#' 要写成 %23，否则 EPUBCheck 判
        #    OPF-091 / RSC-001，阅读器也可能找不到文件。
        for it in child_els(mf, "item"):
            href = it.get("href") or ""
            if not href or is_external(it):
                continue
            entry = path_of(it)
            if not entry or entry not in alive:
                continue
            canon = href_for(relative_path(book.opf_dir, entry))
            if canon and canon != href:
                it.set("href", canon)
                counts["href_canon"] = counts.get("href_canon", 0) + 1

        # 1) 失效清单条目（连同 spine 引用一起清）
        for it in list(child_els(mf, "item")):
            if is_external(it):
                continue
            p = path_of(it)
            if not p or p not in alive:
                _remove_spine_ref(pkg, it.get("id") or "")
                _remove_manifest_item(pkg, it)
                counts["manifest"] += 1

        # 2) 同一文件重复登记：保留首个，其余合并（spine / 封面指向并入首个）
        by_path: Dict[str, List[X]] = {}
        for it in child_els(mf, "item"):
            p = path_of(it)
            if p and not is_external(it):
                by_path.setdefault(p, []).append(it)
        for group in by_path.values():
            for extra in group[1:]:
                old_id = extra.get("id") or ""
                keep_id = group[0].get("id") or ""
                # 能走到这里的两个条目，href 在 URL 语义下指向同一个文件
                # （解码后路径相同），合并是规范允许的。被合并掉的条目名如果
                # 对应着包内另一个真实文件，会由「未登记文件」那条规则重新登记，
                # 因此不会丢内容——测试里对此有断言。
                for ir in spine_refs():
                    if ir.get("idref") == old_id:
                        ir.set("idref", keep_id)
                if md is not None:
                    for m in child_els(md, "meta"):
                        if ((m.get("name") or "") == "cover"
                                and (m.get("content") or "") == old_id):
                            m.set("content", keep_id)
                _remove_manifest_item(pkg, extra)
                counts["dup_path"] += 1

        # 2.5) href 含裸空格等非法字符 → 只把非法字符按 URL 规则编码，文件名不动
        #      （对齐 EPUBCheck RSC-020：href 是 URL，空格不是合法字符）
        for it in child_els(mf, "item"):
            href = it.get("href") or ""
            if not href or is_external(it):
                continue
            if not any(ch in href for ch in (" ", "\t", "\n", "[", "]", "|")):
                continue
            path_part, anchor = split_anchor(href)
            fixed = "/".join(quote(seg, safe="!$&'()*+,;=:@-._~%")
                             for seg in path_part.split("/"))
            if anchor:
                fixed = fixed + "#" + anchor
            if fixed != href:
                it.set("href", fixed)
                counts["href_illegal"] = counts.get("href_illegal", 0) + 1

        # 3) 重复 / 空 id 改名；spine 上第 k 个同名引用跟着改到新 id
        items = child_els(mf, "item")
        used = {it.get("id") for it in items if it.get("id")}
        seen: Dict[str, int] = {}
        for it in items:
            iid = it.get("id") or ""
            n = seen.get(iid, 0) + 1
            seen[iid] = n
            if iid and n == 1:
                continue            # 首次出现，保留原 id
            base = iid or "item"
            k = n if iid else n + 1  # 重复 x → x-2；空 id → item-2 起步
            new_id = "%s-%d" % (base, k)
            while new_id in used or new_id == iid:
                k += 1
                new_id = "%s-%d" % (base, k)
            used.add(new_id)
            it.set("id", new_id)
            counts["dup_id"] += 1
            if iid:
                pos = 0
                for ir in spine_refs():
                    if ir.get("idref") == iid:
                        pos += 1
                        if pos == n:    # 第 n 个 manifest 实例 ↔ 第 n 个引用
                            ir.set("idref", new_id)
                            break

        # 4) 无效 spine 引用
        ids_now = {it.get("id") for it in child_els(mf, "item")}
        for ir in spine_refs():
            if (ir.get("idref") or "") not in ids_now:
                detach(sp, ir)
                counts["spine"] += 1

        # 4.5) 重复的 spine 引用：合并重复登记后，原本指向两个 id 的 itemref
        #      会变成两条一模一样的引用。EPUBCheck 判 RSC-005
        #      （Itemref refers to the same manifest entry as a previous itemref），
        #      只保留首次出现。
        seen_refs: Set[str] = set()
        for ir in spine_refs():
            idref = ir.get("idref") or ""
            if idref in seen_refs:
                detach(sp, ir)
                counts["spine_dup"] = counts.get("spine_dup", 0) + 1
            else:
                seen_refs.add(idref)

        # 5) 必填元数据为空/缺失 → 补默认值（书名取文件名、语言 zh、标识符 uuid）
        if md is not None:
            defaults = {
                "title": os.path.splitext(os.path.basename(book.path or ""))[0] or "未命名",
                "language": "zh",
                "identifier": "urn:uuid:" + str(uuid.uuid4()),
            }
            for name, default in defaults.items():
                els = _dc_children(md, name)
                if els and any(text_of(c).strip() for c in els):
                    continue
                _set_dc(pkg, md, name, default)
                counts["meta"] += 1

        # 6) 唯一标识指向不存在的编号 → 改指第一个 dc:identifier
        if _fix_unique_identifier(pkg):
            counts["uid"] += 1

        # 7) 封面标记指向不存在的条目 → 摘掉标记（文件缺失的走 1）
        ids_now = {it.get("id") or "" for it in child_els(mf, "item")}
        if md is not None:
            for m in list(child_els(md, "meta")):
                if (m.get("name") or "") == "cover":
                    cid = m.get("content") or ""
                    if cid and cid not in ids_now:
                        detach(md, m)
                        counts["cover"] += 1
        return counts

    def _scan_unregistered(self) -> Tuple[List[str], List[str]]:
        """包内存在但没登记进清单的文件，返回 (可补登记的, 扩展名未知的)"""
        book = self.book
        pkg = book.pkg
        mf = first_child(pkg, "manifest") if pkg is not None else None
        alive = self._alive_files()
        registered = set()
        for it in child_els(mf, "item") if mf is not None else []:
            res = resolve_entry(book.opf_dir, it.get("href") or "", alive)
            if res:
                registered.add(res[0])
        for nm in self.new_manifest:
            registered.add(nm.get("path") or "")
        special = {book.opf_path, "mimetype"}
        known: List[str] = []
        unknown: List[str] = []
        for name in book.order:
            if (name in special or name in registered
                    or name.startswith("META-INF/") or name.endswith("/")):
                continue
            if name not in alive:
                continue
            # 用 guess_media_type 判「是否已知」：它读的是 MEDIA_BY_EXT，
            # 与补登记时用的类型表必须是同一份，否则会出现「判成未知、其实猜得出」。
            (known if guess_media_type(name) else unknown).append(name)
        return known, unknown

    def _scan_broken_docs(self) -> Tuple[List[Tuple[str, bytes]], List[str]]:
        """解析失败的正文文档，返回 (清洗后可恢复的, 无法自动修复的)"""
        book = self.book
        alive = self._alive_files()
        fixable: List[Tuple[str, bytes]] = []
        dead: List[str] = []
        for m in book.manifest:
            if m.get("external") or (m.get("media_type") or "") != "application/xhtml+xml":
                continue
            path = m.get("path") or ""
            if not path or path not in alive:
                continue
            if path in self.new_files:
                data = self.new_files[path]
            elif path in book.infos:
                data = book.read(path)
            else:
                continue
            # 严格解析：xmldom 宽容未定义实体，但阅读器整章空白
            if _strict_parse_error(data) is None:
                continue
            cleaned = _try_clean_xhtml(data)
            if cleaned is not None:
                fixable.append((path, cleaned))
            else:
                dead.append(path)
        return fixable, dead

    def repair_plan(self) -> List[Dict[str, Any]]:
        """列出可以安全自动修复的问题（只读，不改动任何东西）"""
        alive = self._alive_files()
        dead = downgraded = empty = 0

        def walk(items):
            nonlocal dead, downgraded, empty
            for n in items:
                broken = bool(n.file and n.file not in alive)
                if broken and n.children:
                    # 卷自己的正文页没了，但子章还在：只摘掉失效链接，不动子章
                    downgraded += 1
                    walk(n.children)
                    continue
                if broken:
                    dead += 1
                    continue
                if n.children:
                    walk(n.children)
                elif n.kind == "group":
                    empty += 1

        walk(self.toc)
        # 包层计数在序列化克隆上试跑一遍修复，与 repair() 的实际动作一致
        try:
            clone_pkg = _find_first(parse_xml(serialize_xml(self.book.opf_doc)), "package")
        except Exception:
            clone_pkg = None
        c = self._apply_opf_fixes(clone_pkg) if clone_pkg is not None else {}
        orphans, orphans_unknown = self._scan_unregistered()
        fixable_xml, dead_xml = self._scan_broken_docs()
        plan = []
        if dead:
            plan.append({"key": "dead", "label": "目录里有 %d 个条目指向不存在的文件" % dead,
                         "count": dead})
        if downgraded:
            plan.append({"key": "downgrade",
                         "label": "有 %d 个卷的正文页缺失，将改为纯分组（子章保留）" % downgraded,
                         "count": downgraded})
        if empty:
            plan.append({"key": "empty", "label": "有 %d 个空大标题（没有任何子项）" % empty,
                         "count": empty})
        if c.get("manifest"):
            plan.append({"key": "manifest", "label": "%d 个文件清单条目指向不存在的文件" % c["manifest"],
                         "count": c["manifest"]})
        if c.get("dup_path"):
            plan.append({"key": "dup_path", "label": "%d 个文件被重复登记到清单（将合并）" % c["dup_path"],
                         "count": c["dup_path"]})
        if c.get("href_canon"):
            plan.append({"key": "href_canon",
                         "label": "%d 个 href 用了非规范的转义写法（将改写成合法 URL，文件名不变）"
                                  % c["href_canon"], "count": c["href_canon"]})
        if c.get("href_illegal"):
            plan.append({"key": "href_illegal",
                         "label": "%d 个 href 含空格等非法字符（将按 URL 规则编码，文件名不变）"
                                  % c["href_illegal"], "count": c["href_illegal"]})
        if c.get("dup_id"):
            plan.append({"key": "dup_id", "label": "%d 个清单条目编号重复或缺失（将重新编号）" % c["dup_id"],
                         "count": c["dup_id"]})
        if c.get("spine"):
            plan.append({"key": "spine", "label": "%d 个正文顺序引用是无效的" % c["spine"],
                         "count": c["spine"]})
        if c.get("spine_dup"):
            plan.append({"key": "spine_dup",
                         "label": "%d 个正文顺序引用重复（EPUBCheck 判 RSC-005）" % c["spine_dup"],
                         "count": c["spine_dup"]})
        if c.get("meta"):
            plan.append({"key": "meta", "label": "%d 项必填元数据缺失或为空（书名/语言/标识符）" % c["meta"],
                         "count": c["meta"]})
        if c.get("uid"):
            plan.append({"key": "uid", "label": "书籍唯一标识指向了不存在的编号", "count": 1})
        if c.get("cover"):
            plan.append({"key": "cover", "label": "%d 处封面标记指向不存在的条目（将清理）" % c["cover"],
                         "count": c["cover"]})
        if len(orphans):
            plan.append({"key": "orphan", "label": "%d 个包内文件未登记到清单（将补登记）" % len(orphans),
                         "count": len(orphans)})
        if fixable_xml:
            plan.append({"key": "broken_xml", "label": "%d 篇正文无法解析（将清洗实体与转义）" % len(fixable_xml),
                         "count": len(fixable_xml)})
        swallow = len(self.swallowed_groups())
        if swallow:
            plan.append({"key": "swallow",
                         "label": "有 %d 个大标题与首章共用同一页（手机阅读器会吞掉第一章）"
                                  % swallow, "count": swallow})
        return plan

    @staticmethod
    def _signature_of(plan: List[Dict[str, Any]]) -> Tuple[Any, ...]:
        """把一份计划折成稳定签名。

        只比较「项数」是不够的：删一条、补一条时计数不变，会被误判成已收敛。
        因此把 key 与目标计数一起纳入签名，并要求每轮严格缩小。
        """
        return tuple(sorted((p.get("key") or "", int(p.get("count") or 0))
                            for p in plan))

    def _plan_signature(self) -> Tuple[Any, ...]:
        """当前计划的签名（只读；内部会算一次完整计划，代价见 repair_plan）"""
        return self._signature_of(self.repair_plan())

    def repair(self, max_rounds: int = 3) -> List[str]:
        """修掉能安全自动修复的问题，全部改动合并为一步撤销。

        目录层：悬空条目 / 空大标题 / 卷正文页缺失（只摘链接，绝不连删子章）/
        吞首章的大标题补卷标题页。
        包层：清单失效与重复登记、编号重复或缺失、无效正文顺序、必填元数据、
        唯一标识、封面标记、未登记文件。
        正文层：坏 XML 按「HTML 实体 / 裸 & / 空元素自闭合」清洗恢复。
        无法自动清洗的坏正文保留原样并在日志里点名，绝不静默丢内容。

        **修到不动点**：一轮修完再算一次计划，只要计划还在缩小就继续；
        计划不再缩小（或跑满 max_rounds）就停手，并把剩余项写进日志。
        以前只修一轮且不复算，修复器之间互相抵消时（例如「补登记」被
        「按缺失删除」撤销）用户会看到同一个问题每轮都"修好了"，实际从没修掉。
        """
        plan = self.repair_plan()
        if not plan:
            return []
        logs: List[str] = []
        self.push()
        prev = self._signature_of(plan)     # 复用上面那份计划，不再多扫一遍
        unstable: List[Dict[str, Any]] = []
        touched = False                     # 整次 repair 是否真的改过东西
        for _round in range(max(1, int(max_rounds))):
            round_logs, acted = self._repair_once()
            logs.extend(round_logs)
            touched = touched or acted
            if not acted:
                # 这一轮没有任何实际改动（日志里可能只有「无法修复」的提示），
                # 再算计划也不会变，直接停手。
                unstable = self.repair_plan()
                break
            cur_plan = self.repair_plan()
            cur = self._signature_of(cur_plan)
            if cur == prev:                 # 修了但计划没净缩小 → 收敛失败
                unstable = cur_plan
                break
            prev = cur
        else:
            unstable = self.repair_plan()
        if unstable:
            logs.append("仍有 %d 项无法自动修复，需要人工处理：%s"
                        % (len(unstable), "、".join(p["label"] for p in unstable[:3])))
        if touched:
            self.dirty = True
        else:
            # 一个动作都没做（计划里的项全是「需要人工」），别把会话标脏、
            # 也别白占一步撤销：用户什么都没改，状态栏却显示「未保存」会让人
            # 以为有未保存的改动，关窗时还会多一次确认。
            if self._history:
                self._history.pop()
            self._future.clear()
        # 多轮修复可能重复报告同一条（例如每轮都会重新发现的「不自动合并」），去重保序
        seen: Set[str] = set()
        deduped: List[str] = []
        for line in logs:
            if line in seen:
                continue
            seen.add(line)
            deduped.append(line)
        return deduped

    def _repair_once(self) -> Tuple[List[str], bool]:
        """执行一轮修复（调用方负责 push / dirty / 收敛判断）。

        返回 (日志, 是否真的改动了什么)。调用方靠第二个值决定要不要再算一次
        计划——算一次计划要把每篇正文解压 + 严格解析一遍，能省则省。
        """
        logs: List[str] = []
        acted = False
        # -- 目录层 --
        alive = self._alive_files()
        removed_dead = removed_empty = downgraded = 0

        def walk(items):
            nonlocal removed_dead, removed_empty, downgraded
            keep = []
            for n in items:
                if n.file and n.file not in alive:
                    if n.children:
                        n.file = ""
                        n.anchor = ""
                        n.href_raw = ""
                        downgraded += 1
                    else:
                        removed_dead += 1
                        continue
                if n.children:
                    n.children = walk(n.children)
                if n.kind == "group" and not n.children:
                    removed_empty += 1
                    continue
                keep.append(n)
            return keep

        # 安全网：修复器宁可少修，也不能把目录清空。
        # 「文件不存在」的判断依赖 href 解析，解析一旦错位（历史上真发生过两次），
        # 删光目录就是不可逆的数据损失——正文文件还在包里，但没人引用了。
        # 所以：如果这一轮会把目录删到空，就整轮放弃目录层改动并报 warn。
        before_top = list(self.toc)
        self.toc = walk(self.toc)
        if before_top and not self.toc:
            self.toc = before_top
            removed_dead = removed_empty = downgraded = 0
            logs.append("警告：修复会把目录删空，已放弃目录层改动（请检查 href 是否与包内文件名一致）")
        if removed_dead:
            logs.append("移除 %d 个指向缺失文件的目录条目" % removed_dead)
            acted = True
        if downgraded:
            logs.append("%d 个卷的正文页缺失，已改为纯分组（子章保留）" % downgraded)
            acted = True
        if removed_empty:
            logs.append("移除 %d 个空大标题" % removed_empty)
            acted = True
        made = self.fix_swallowed_groups()
        if made:
            logs.append("给 %d 个大标题补了卷标题页（手机阅读器不再吞掉首章）" % len(made))
            acted = True
        # -- 包层 --
        c = self._apply_opf_fixes(self.book.pkg)
        if any(c.values()):
            acted = True
        if c["manifest"]:
            logs.append("移除 %d 个指向缺失文件的清单条目" % c["manifest"])
        if c["dup_path"]:
            logs.append("合并 %d 个重复登记的清单条目" % c["dup_path"])
        if c.get("href_canon"):
            logs.append("把 %d 个 href 规范成合法 URL（文件名不变，只改转义写法）"
                        % c["href_canon"])
        if c.get("href_illegal"):
            logs.append("把 %d 个 href 里的非法字符按 URL 规则编码（文件名不变）"
                        % c["href_illegal"])
        if c["dup_id"]:
            logs.append("重新编号 %d 个重复或缺失的清单编号" % c["dup_id"])
        if c["spine"]:
            logs.append("移除 %d 个无效的正文顺序引用" % c["spine"])
        if c.get("spine_dup"):
            logs.append("去掉 %d 个重复的正文顺序引用" % c["spine_dup"])
        if c["meta"]:
            logs.append("补上 %d 项必填元数据（书名 / 语言 / 标识符）" % c["meta"])
        if c["uid"]:
            logs.append("修正书籍唯一标识")
        if c["cover"]:
            logs.append("清理 %d 处指向不存在条目的封面标记" % c["cover"])
        if any(c.values()):
            book = self.book
            book.opf_text = serialize_xml(book.opf_doc)
            book.metadata = book._read_metadata()
            book.manifest = book._read_manifest()
            book.spine = book._read_spine()
        # -- 未登记文件 --
        orphans, orphans_unknown = self._scan_unregistered()
        for name in orphans:
            ext = os.path.splitext(name)[1].lower()
            # href 必须按条目名重新编码（见 encode_href 的说明）：直接写
            # relative_path() 的产物会让含 % 的条目名解码后指向别处，
            # 于是每轮修复都在「删条目 → 补条目」之间来回，永远收敛不了。
            # id 以文件名为基名（extra-封面 / extra-图01），不要全用 "extra"：
            # 那样 n 个文件要各自从 extra-2 开始线性试错（O(n²)），产出的
            # extra-2 / extra-3 / … 也与文件毫无对应关系，排查时无从下手。
            stem = re.sub(r"[^0-9A-Za-z_-]", "-", posixpath.splitext(basename(name))[0])
            _ensure_manifest_item(self.book.pkg, "extra-" + (stem or "item"),
                                  href_for(relative_path(self.book.opf_dir, name)),
                                  _MEDIA_TYPES.get(ext, "application/octet-stream"))
        if orphans:
            logs.append("补登记 %d 个未入清单的文件" % len(orphans))
            acted = True
            book = self.book
            book.opf_text = serialize_xml(book.opf_doc)
            book.manifest = book._read_manifest()
        if orphans_unknown:
            logs.append("有 %d 个文件类型无法识别、未登记到清单：%s"
                        % (len(orphans_unknown), "、".join(orphans_unknown[:3])))
        # -- 坏 XML 正文 --
        fixable_xml, dead_xml = self._scan_broken_docs()
        cleaned_count = 0
        skipped_edits = []
        for path, cleaned in fixable_xml:
            if path in self.new_files:
                skipped_edits.append(path)
                continue
            self.new_files[path] = cleaned
            cleaned_count += 1
        if cleaned_count:
            logs.append("清洗 %d 篇无法解析的正文（实体 / 转义 / 空元素）" % cleaned_count)
            acted = True
        if skipped_edits:
            logs.append("有 %d 篇坏正文存在用户编辑，跳过清洗（用户编辑优先）：%s"
                        % (len(skipped_edits), "、".join(skipped_edits[:3])))
        if dead_xml:
            logs.append("有 %d 篇正文损坏且无法自动修复（保留原样）：%s"
                        % (len(dead_xml), "、".join(dead_xml[:3])))
        if acted:
            self.touch_structure()      # 目录可能被改过，统计缓存必须失效
            self.dirty = True
        return logs, acted

    # -- 导出 ------------------------------------------------------------
    def export(self, out_path: str, sync_spine: bool = True,
               sync_heading: bool = False, dry_run: bool = False,
               touch_modified: bool = True, prune_broken: bool = True,
               target_version: Optional[str] = None) -> Dict[str, Any]:
        # 卷标题页由 export_epub 在「目录副本」上补齐（见 make_volume_pages）：
        # 导出、dry-run、另存为都不该改动会话。以前这里先调一次
        # fix_swallowed_groups()，会把卷页塞进 new_files/new_manifest、置 dirty，
        # 且不占撤销步——点一次「校验」或「另存为」就让用户凭空多出未保存改动。
        if dry_run:
            # 干跑：只在内存里打包，绝不碰磁盘
            data, report = export_epub(self.book, self.toc, self.removed,
                                       sync_spine=sync_spine, sync_heading=sync_heading,
                                       new_files=self.new_files, new_manifest=self.new_manifest,
                                       spine_append=self.spine_append,
                                       touch_modified=touch_modified,
                                       prune_broken=prune_broken,
                                       target_version=target_version)
            report["issues"] = validate_bytes(data)
            _note_href_canon(report)
            return report

        # 真写盘：直接打进 .tmp，再用磁盘上的文件做自检。
        # 以前是「先 getvalue() 再写盘再校验内存字节」，等于整本在内存里存两份；
        # 图文书 200 MB 时峰值 400 MB，纯属白烧。
        tmp = out_path + ".tmp"
        try:
            _, report = export_epub(self.book, self.toc, self.removed,
                                    sync_spine=sync_spine, sync_heading=sync_heading,
                                    new_files=self.new_files, new_manifest=self.new_manifest,
                                    spine_append=self.spine_append,
                                    touch_modified=touch_modified,
                                    prune_broken=prune_broken,
                                    target_version=target_version,
                                    sink=tmp)
            report["issues"] = validate_path(tmp)
            _note_href_canon(report)
            # Windows 上文件被 mmap 占着时不能替换：同路径的映射先全部松手，
            # 写完再逐个重新映射（通常只有当前这一本，多开时也不会互相绊倒）
            target = os.path.abspath(out_path)
            # 整段「松手 → 替换 → 重映射」持锁：期间任何 read() 都会等在这里，
            # 不会出现「读到一半映射被关掉」或「重开与替换抢同一文件」。
            with _BOOK_LOCK:
                holders = [b for b in list(_LIVE_BOOKS)
                           if b.zf is not None and os.path.abspath(b.path) == target]
                for b in holders:
                    b.close()
                try:
                    _atomic_replace(tmp, out_path)
                finally:
                    for b in holders:
                        try:
                            b.reopen()
                        except Exception:    # 重开失败也不能掩盖上一步的异常
                            pass
        except BaseException:
            # 打包/校验中途失败时别把 .tmp 留在用户目录里
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        return report


# =========================================================================
# 9.5 合并辅助
# =========================================================================

MEDIA_BY_EXT = {
    ".xhtml": "application/xhtml+xml", ".html": "application/xhtml+xml", ".htm": "application/xhtml+xml",
    ".css": "text/css", ".svg": "image/svg+xml",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
    ".webp": "image/webp", ".avif": "image/avif", ".bmp": "image/bmp", ".tif": "image/tiff",
    ".ttf": "font/ttf", ".otf": "font/otf", ".woff": "font/woff", ".woff2": "font/woff2",
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".ogg": "audio/ogg",
    ".mp4": "video/mp4", ".webm": "video/webm",
    ".js": "application/javascript", ".json": "application/json",
    ".txt": "text/plain", ".ncx": "application/x-dtbncx+xml",
}

_ATTR_REF_RE = None
_CSS_URL_RE = None


def guess_media_type(path: str) -> Optional[str]:
    ext = posixpath.splitext(path)[1].lower()
    return MEDIA_BY_EXT.get(ext)


def _rewrite_external_refs(text: str, src_file: str, new_file: str,
                           src_dir: str, src_to_new: Dict[str, str]) -> str:
    """只改写"目标位于源 OPF 目录之外"的引用；目录内相对结构保留，不做任何改写"""
    global _ATTR_REF_RE, _CSS_URL_RE
    if _ATTR_REF_RE is None:
        _ATTR_REF_RE = re.compile(r"\b(href|src)\s*=\s*([\"'])([^\"']*)\2", re.I)
        _CSS_URL_RE = re.compile(r"url\(\s*([\"']?)([^)\"']+)\1\s*\)", re.I)

    src_dir_of_file = dirname(src_file)
    new_dir_of_file = dirname(new_file)

    def fix(ref: str) -> Optional[str]:
        if not ref or ref.startswith(("#", "//")):
            return None
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", ref):
            return None
        path_part, anchor = split_anchor(ref)
        if not path_part:
            return None
        res = resolve_href(src_dir_of_file, path_part)
        if not res:
            return None
        target = src_to_new.get(res[0])
        if not target:
            return None
        # 目标在 OPF 目录内 → 相对结构未变，保持原样
        inside = res[0].startswith(src_dir + "/") if src_dir else True
        if inside:
            return None
        rel = relative_path(new_dir_of_file, target)
        return rel + (("#" + anchor) if anchor else "")

    def repl_attr(m):
        new_ref = fix(m.group(3))
        return m.group(0) if new_ref is None else '%s=%s%s%s' % (m.group(1), m.group(2), new_ref, m.group(2))

    out = _ATTR_REF_RE.sub(repl_attr, text)

    def repl_css(m):
        new_ref = fix(m.group(2))
        return m.group(0) if new_ref is None else "url(%s%s%s)" % (m.group(1), new_ref, m.group(1))

    return _CSS_URL_RE.sub(repl_css, out)


# =========================================================================
# 9.10 章节编号：检测缺号与重新序列化
# =========================================================================

_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000}
_CN_DIGITS = "零一二三四五六七八九"

# 第X章 / 第X节 / 第X回 / 第X篇；Chapter N / CHAPTER N
_RE_CN = re.compile(r"^(第)\s*([0-9]+|[零〇一二两三四五六七八九十百千]+)\s*([章节回篇])(.*)$")
_RE_EN = re.compile(r"^(Chapter|CHAPTER|chapter)\s*([0-9]+)(.*)$")


def cn_to_int(text: str) -> Optional[int]:
    """中文数字转整数（支持 十 / 二十一 / 一百零三，上限 9999）"""
    text = (text or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    total, section, number = 0, 0, 0
    for ch in text:
        if ch in _CN_DIGIT:
            number = _CN_DIGIT[ch]
        elif ch in _CN_UNIT:
            unit = _CN_UNIT[ch]
            if number == 0:
                number = 1
            section += number * unit
            number = 0
        else:
            return None
    return total + section + number


def int_to_cn(n: int) -> str:
    """整数转中文数字（1..9999），与常见章节写法一致：十一 / 二十 / 一百零三"""
    if n <= 0:
        return str(n)
    if n < 10:
        return _CN_DIGITS[n]
    if n < 20:
        return "十" + (_CN_DIGITS[n % 10] if n % 10 else "")
    if n < 100:
        tens, rest = divmod(n, 10)
        return _CN_DIGITS[tens] + "十" + (_CN_DIGITS[rest] if rest else "")
    if n < 1000:
        hundreds, rest = divmod(n, 100)
        out = _CN_DIGITS[hundreds] + "百"
        if rest == 0:
            return out
        if rest < 10:
            return out + "零" + _CN_DIGITS[rest]
        tens, one = divmod(rest, 10)
        return out + _CN_DIGITS[tens] + "十" + (_CN_DIGITS[one] if one else "")
    thousands, rest = divmod(n, 1000)
    out = _CN_DIGITS[thousands] + "千"
    if rest == 0:
        return out
    if rest < 100:
        return out + "零" + int_to_cn(rest)   # 一千零一，不是「一千一」
    return out + int_to_cn(rest)


def parse_chapter_number(title: str) -> Optional[Dict[str, Any]]:
    """
    解析章节标题里的编号，返回：
      {"kind": "cn"|"digit"|"chapter", "num": int, "unit": "章", "rest": " 剩余文字", "label": "第X章"}
    识别不了返回 None（这类章节不参与编号检测与重排）
    """
    if not title:
        return None
    m = _RE_CN.match(title.strip())
    if m:
        raw = m.group(2)
        num = cn_to_int(raw)
        if not num or num <= 0:
            return None
        kind = "digit" if raw.isdigit() else "cn"
        return {"kind": kind, "num": num, "unit": m.group(3), "rest": m.group(4),
                "prefix": "第"}
    m = _RE_EN.match(title.strip())
    if m:
        num = int(m.group(2))
        if num <= 0:
            return None
        return {"kind": "chapter", "num": num, "unit": "", "rest": m.group(3),
                "prefix": m.group(1)}
    return None


# 常见"不参与编号"的特殊章节（序章、前言、附录等），既不占号也不加号。
# 与 txtconv.SPECIAL_HEADS 是同一份名单（导入与编号必须用同一套判定）。
_SPECIAL_PREFIXES = ("序章", "序言", "自序", "楔子", "引子", "引言", "前言",
                     "后记", "尾声", "终章", "附录", "番外", "作者的话", "内容简介")


def _special_prefixes() -> Tuple[str, ...]:
    try:
        import txtconv  # type: ignore
    except ImportError:  # pragma: no cover - 单独运行 src 目录时的兜底
        return _SPECIAL_PREFIXES
    return tuple(getattr(txtconv, "SPECIAL_HEADS", _SPECIAL_PREFIXES))


def is_special_chapter(title: str) -> bool:
    t = (title or "").strip()
    return any(t.startswith(word) for word in _special_prefixes())


def _style_key(info: Dict[str, Any]) -> Tuple[str, str, str]:
    return (info["kind"], info["unit"], info["prefix"])


def _style_label(style: Dict[str, str]) -> str:
    if style["kind"] == "chapter":
        return "%s N（阿拉伯数字）" % style["prefix"]
    if style["kind"] == "cn":
        return "第X%s（中文数字）" % style["unit"]
    return "第X%s（阿拉伯数字）" % style["unit"]


# 编号与章节名之间不该存在的分隔符（与 txtconv.tidy_title 同一套规则）
_TITLE_SEPS = ".．·‚、,，:：;；-—–_|/"


def _tidy_title(title: str) -> str:
    """规范章节名（延迟导入 txtconv，失败时原样返回）"""
    try:
        import txtconv  # type: ignore
    except ImportError:  # pragma: no cover
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        try:
            import txtconv  # type: ignore
        except ImportError:
            return title
    return txtconv.tidy_title(title)


def _tidy_rest(rest: str) -> str:
    """把「编号之后的那一截」收拾成「空格 + 章节名」：.俾斯麦 → ' 俾斯麦'

    原本用空格（含全角）分开的沿用原空格，避免整本书被无端改写。
    """
    t = rest or ""
    if not t.strip():
        return ""
    lead = t[:1]
    body = t.lstrip(" \u3000\t")
    while body[:1] and body[0] in _TITLE_SEPS:
        body = body[1:].lstrip(" \u3000\t")
    if not body:
        return ""
    return (lead + body) if lead in (" ", "\u3000") else (" " + body)


def _format_title(style: Dict[str, str], num: int, rest: str = "", unit: str = "") -> str:
    """按风格拼标题；unit 非空时沿用该章自己的单位（章/节/回…）"""
    tail = _tidy_rest(rest)
    if style["kind"] == "chapter":
        return "%s %d%s" % (style["prefix"], num, tail)
    text = int_to_cn(num) if style["kind"] == "cn" else str(num)
    return "%s%s%s%s" % (style["prefix"], text, unit or style["unit"], tail)


def normalize_style(style: Optional[Dict[str, str]]) -> Dict[str, str]:
    """把外部传入的风格补齐成完整描述，缺省为 第一章（中文数字）"""
    style = dict(style or {})
    kind = style.get("kind") or "cn"
    if kind == "chapter":
        return {"kind": "chapter", "unit": "", "prefix": style.get("prefix") or "Chapter"}
    return {"kind": kind, "unit": style.get("unit") or "章", "prefix": "第"}


def _walk_docs(items: List[Node], prefix: str = "") -> List[Tuple[str, Node]]:
    """按目录顺序列出「叶子章节」。

    注意：只要有子项就往下走 —— 卷既可以是不带链接的大标题，也可以是
    「有正文 + 子章」的可点击卷；后者若按 file 判断就会把它当章节，子章永远扫不到。
    """
    out: List[Tuple[str, Node]] = []
    for i, n in enumerate(items, start=1):
        path = ("%s.%d" % (prefix, i)) if prefix else str(i)
        if n.children:
            out.extend(_walk_docs(n.children, path))
        elif n.file:
            out.append((path, n))
    return out


def _entries_for(docs: List[Tuple[str, Node]]) -> List[Dict[str, Any]]:
    """把 (路径, 节点) 列表变成带解析信息与分类的条目"""
    entries: List[Dict[str, Any]] = []
    for path, node in docs:
        info = parse_chapter_number(node.title)
        kind = "numbered" if info else ("special" if is_special_chapter(node.title) else "plain")
        entries.append({"path": path, "node": node, "title": node.title,
                        "info": info, "category": kind})
    return entries


def _plan_for_entries(entries: List[Dict[str, Any]], chosen: Dict[str, str],
                      add_missing: bool, label: str,
                      keep_unit: bool = False) -> Dict[str, Any]:
    """给一个编号单元（整本书，或某一卷）算缺号、乱序与重排计划，序号从 1 起

    keep_unit：沿用每章原有的「章/节/回」单位（风格是自动推断时这么做；
    用户显式指定风格时才按指定单位统一）。"""
    numbered = [e for e in entries if e["category"] == "numbered"]
    plain = [e for e in entries if e["category"] == "plain"]
    special = [e for e in entries if e["category"] == "special"]

    # 缺号 / 乱序（只在带编号章节之间判断）
    gaps, disorder, duplicates = [], [], []
    for i in range(1, len(numbered)):
        prev, cur = numbered[i - 1], numbered[i]
        if cur["info"]["num"] > prev["info"]["num"] + 1:
            gaps.append({"after": prev["info"]["num"], "before": cur["info"]["num"],
                         "missing": list(range(prev["info"]["num"] + 1, cur["info"]["num"])),
                         "after_title": prev["title"], "before_title": cur["title"]})
        elif cur["info"]["num"] == prev["info"]["num"]:
            duplicates.append({"num": cur["info"]["num"], "title": cur["title"]})
        elif cur["info"]["num"] < prev["info"]["num"]:
            disorder.append({"prev": prev["info"]["num"], "cur": cur["info"]["num"],
                             "title": cur["title"]})

    seen = set()
    seen_pairs = {(d["num"], d["title"]) for d in duplicates}
    for e in numbered:
        num = e["info"]["num"]
        key = (num, e["title"])
        # 去重用集合查表：全书编号都一样时别退回 O(n²) 扫描
        if num in seen and key not in seen_pairs:
            duplicates.append({"num": num, "title": e["title"]})
            seen_pairs.add(key)
        seen.add(num)

    # 补号时沿用书中已有的空格写法（半角/全角）
    separator = " "
    for e in numbered:
        rest = e["info"]["rest"]
        if rest[:1] in (" ", "\u3000"):
            separator = rest[:1]
            break

    targets = list(entries) if add_missing else list(numbered)
    changes: List[Dict[str, str]] = []
    plan_items: List[Dict[str, Any]] = []
    seq = 0
    for e in targets:
        if e["category"] == "special":
            continue
        seq += 1
        if e["category"] == "numbered":
            new_title = _format_title(chosen, seq, e["info"]["rest"],
                                      e["info"]["unit"] if keep_unit else "")
        else:
            new_title = _format_title(chosen, seq, separator + e["title"])
        e["new_title"] = new_title
        e["new_num"] = seq
        plan_items.append({"path": e["path"], "title": e["title"], "num": seq,
                           "new_title": new_title, "added": e["category"] == "plain"})
        if new_title != e["title"]:
            changes.append({"path": e["path"], "old": e["title"], "new": new_title,
                            "added": e["category"] == "plain"})

    return {
        "label": label,
        "style": chosen,
        "style_label": _style_label(chosen),
        "total": len(entries),
        "numbered": len(numbered),
        "plain": len(plain),
        "special": [e["title"] for e in special],
        "numbers": [e["info"]["num"] for e in numbered],
        "gaps": gaps,
        "disorder": disorder,
        "duplicates": duplicates,
        "items": [{"path": p["path"], "title": p["title"], "num": p["num"],
                   "new_title": p["new_title"], "added": p["added"]} for p in plan_items],
        "changes": changes,
    }


def _bucketize(nodes: List[Node]) -> List[Tuple[str, List[Tuple[str, Node]]]]:
    """按「大标题」切分编号单元：每个卷各自从 1 开始数。

    边界取「直接含叶子章节的那一层大标题」—— 部→卷→章 的书按卷分，
    卷→章 的书按卷分；不属于任何大标题的散章单独成一单元。

    一个部既直接挂着章、又下辖若干卷时，部的直属章单独成单元，卷各自成单元
    （早先的写法会把子卷的章节并进「部」这一个单元，卷的边界就丢了）。
    """
    buckets: List[Tuple[str, List[Tuple[str, Node]]]] = []
    loose: Optional[List[Tuple[str, Node]]] = None   # 散章按它第一次出现的位置插入

    def walk(pairs: List[Tuple[str, Node]]) -> None:
        nonlocal loose
        for path, n in pairs:
            if not n.children:
                if n.file:
                    if loose is None:
                        loose = []
                        buckets.append(("（未归入大标题）", loose))
                    loose.append((path, n))
                continue
            # 先按目录顺序走一遍子项：连续的直接叶子章节归到本级大标题，
            # 子卷在它自己的位置单独成单元 —— 单元顺序与目录顺序一致。
            current: Optional[List[Tuple[str, Node]]] = None
            for j, c in enumerate(n.children, start=1):
                cpath = path + "." + str(j)
                if not c.children:
                    if not c.file:
                        current = None
                        continue
                    if current is None:
                        current = []
                        buckets.append((n.title or "未命名大标题", current))
                    current.append((cpath, c))
                else:
                    current = None
                    walk([(cpath, c)])

    walk([(str(i), n) for i, n in enumerate(nodes, start=1)])
    return [b for b in buckets if b[1]]


def scan_numbering(items: List[Node], scope_path: str = "",
                   scope_label: str = "整本书",
                   add_missing: bool = False,
                   style: Optional[Dict[str, str]] = None,
                   per_group: bool = False) -> Dict[str, Any]:
    """
    扫描范围内的章节编号，并给出重排 / 补号计划。

    判定规则：
      * 范围：整本书，或某个目录节点（大标题）下的所有叶子章节，按目录顺序
      * 编号单元：per_group=True 时每个大标题各自从 1 开始数（各卷互不影响）；
        否则整本书连续编号
      * 带编号：标题能解析出「第X章 / 第X节 / 第X回 / 第X篇 / Chapter N」
      * 特殊章节：以 序章 / 前言 / 楔子 / 后记 / 附录 / 番外 等开头，不参与编号
      * 缺号：相邻两个带编号章节之间，后一个编号 > 前一个 + 1（中间缺的号即为缺号）
      * 乱序 / 重复：后一个编号 <= 前一个编号
      * 补号：add_missing=True 时，无编号的常规章节按目录位置补上编号；
              add_missing=False 时只重排已有编号，无编号章节保持原样
      * 编号风格：显式指定 > 范围内出现最多的风格 > 第一章（中文数字）
    """
    if scope_path:
        try:
            node, _, _ = locate(items, scope_path)
        except ValueError:
            return {"error": "找不到范围：%s" % scope_path}
        # 有子项就只看子项（范围节点本身是卷，不当作一章）
        docs = _walk_docs(node.children, scope_path) if node.children \
            else [(scope_path, node)]
        buckets = [(scope_label, docs)]
    elif per_group:
        buckets = _bucketize(items)
    else:
        buckets = [(scope_label, _walk_docs(items))]

    dataset = [(label, _entries_for(docs)) for label, docs in buckets]
    all_entries = [e for _label, entries in dataset for e in entries]
    numbered_all = [e for e in all_entries if e["category"] == "numbered"]

    # 风格：显式 > 出现最多的 > 第一章（整本统一，各卷共用同一套写法）
    if style:
        chosen = normalize_style(style)
    elif numbered_all:
        counts: Dict[Tuple[str, str, str], int] = {}
        for e in numbered_all:
            k = _style_key(e["info"])
            counts[k] = counts.get(k, 0) + 1
        best = max(counts.items(), key=lambda kv: kv[1])[0]
        chosen = {"kind": best[0], "unit": best[1], "prefix": best[2]}
    else:
        chosen = normalize_style(None)

    groups = []
    changes: List[Dict[str, str]] = []
    keep_unit = not style          # 自动推断风格时不动每章原有的单位
    for label, entries in dataset:
        if not entries:
            continue
        g = _plan_for_entries(entries, chosen, add_missing, label, keep_unit=keep_unit)
        groups.append(g)
        changes.extend(g["changes"])

    return {
        "scope": scope_label,
        "scope_path": scope_path,
        "per_group": bool(per_group and not scope_path),
        "total_docs": len(all_entries),
        "numbered_docs": len(numbered_all),
        "plain_docs": sum(1 for e in all_entries if e["category"] == "plain"),
        "special_docs": sum(1 for e in all_entries if e["category"] == "special"),
        "style": chosen,
        "style_label": _style_label(chosen),
        "add_missing": add_missing,
        "groups": groups,
        "changes": changes,
        "has_gap": any(g["gaps"] or g["disorder"] or g["duplicates"] for g in groups),
        "has_disorder": any(g["disorder"] or g["duplicates"] for g in groups),
        "can_fix": bool(changes),
    }


DOCX_CSS = """body { margin: 0 5%; line-height: 1.7; font-family: serif; }
h1 { font-size: 1.5em; text-align: center; margin: 1.4em 0 1em; }
h2, h3, h4 { margin: 1.2em 0 0.6em; }
p { margin: 0.5em 0; text-indent: 2em; }
p.img { text-indent: 0; text-align: center; }
table.docx-table { border-collapse: collapse; margin: 1em 0; width: 100%; }
table.docx-table th, table.docx-table td { border: 1px solid #bbb; padding: 0.3em 0.5em; }
ul, ol { margin: 0.5em 0 0.5em 1.6em; padding: 0; }
li { margin: 0.2em 0; }
"""

CONTAINER_XML = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""


def _pack_epub(out_path: Optional[str], *, title: str, author: str, language: str,
               nodes: List[Node], files: Dict[str, bytes],
               manifest_items: List[Dict[str, str]], spine: List[str]) -> Dict[str, Any]:
    """把已经生成好的章节文件打包成 EPUB3（nav + NCX + OPF + CSS），并做结构自检"""
    import uuid as _uuid

    manifest = [
        {"id": "nav", "href": "nav.xhtml", "media_type": "application/xhtml+xml",
         "properties": "nav"},
        {"id": "ncx", "href": "toc.ncx", "media_type": "application/x-dtbncx+xml"},
        {"id": "css", "href": "Styles/style.css", "media_type": "text/css"},
    ] + manifest_items

    meta = {"title": title, "identifier": "urn:uuid:%s" % _uuid.uuid4(),
            "language": language}
    files["OEBPS/nav.xhtml"] = build_nav_text(nodes, "OEBPS", title).encode("utf-8")
    files["OEBPS/toc.ncx"] = build_ncx_text(nodes, "OEBPS", meta).encode("utf-8")
    files["OEBPS/Styles/style.css"] = DOCX_CSS.encode("utf-8")

    opf_items = []
    for m in manifest:
        extra = ' properties="%s"' % m["properties"] if m.get("properties") else ""
        opf_items.append('    <item id="%s" href="%s" media-type="%s"%s/>'
                         % (escape_attr(m["id"]), escape_attr(m["href"]),
                            escape_attr(m["media_type"]), extra))
    opf_spine = "\n".join('    <itemref idref="%s"/>' % escape_attr(x) for x in spine)
    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="%s">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="bookid">%s</dc:identifier>
    <dc:title>%s</dc:title>
%s    <dc:language>%s</dc:language>
    <meta property="dcterms:modified">%s</meta>
  </metadata>
  <manifest>
%s
  </manifest>
  <spine toc="ncx">
%s
  </spine>
</package>
""" % (escape_attr(language), escape_text(meta["identifier"]), escape_text(title),
       ('    <dc:creator>%s</dc:creator>\n' % escape_text(author)) if author else "",
       escape_text(language), _iso_now(), "\n".join(opf_items), opf_spine)
    files["OEBPS/content.opf"] = opf.encode("utf-8")
    files["META-INF/container.xml"] = CONTAINER_XML.encode("utf-8")

    order = ["META-INF/container.xml", "OEBPS/content.opf", "OEBPS/nav.xhtml",
             "OEBPS/toc.ncx", "OEBPS/Styles/style.css"]
    order += [p for p in files if p not in order]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        info = zipfile.ZipInfo("mimetype", date_time=datetime.now().timetuple()[:6])
        info.compress_type = zipfile.ZIP_STORED
        info.external_attr = 0o644 << 16
        zf.writestr(info, MIMETYPE_CONTENT)
        for name in order:
            ni = zipfile.ZipInfo(name, date_time=datetime.now().timetuple()[:6])
            ni.compress_type = _compress_type_for(name, None)
            ni.external_attr = 0o644 << 16
            zf.writestr(ni, files[name])
    data = buf.getvalue()

    if out_path:
        tmp = out_path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        _atomic_replace(tmp, out_path)

    return {"bytes": len(data), "title": title, "author": author,
            "language": language, "chapters": len(spine), "images": 0,
            "split_level": 1, "issues": validate_bytes(data)}


def docx_to_epub(docx_path: str, out_path: Optional[str] = None, *,
                 title: Optional[str] = None, author: Optional[str] = None,
                 language: Optional[str] = None, split_level: int = 1,
                 skip=None, rules=None, size: int = 4000) -> Dict[str, Any]:
    """
    把一份 DOCX 转成全新的 EPUB3 书：
    标题切分为章节，图片抽出到 Images/，生成 nav + NCX + OPF，并做结构自检。
    """
    try:
        import docxconv  # type: ignore
    except ImportError:  # pragma: no cover
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import docxconv  # type: ignore

    doc = docxconv.read_docx(docx_path, split_level=split_level, rules=rules, size=size)
    chapters = _without_skipped(doc.chapters, skip)
    if not chapters:
        raise ValueError("DOCX 里没有任何可用的正文内容：%s" % docx_path)
    book_title = (title or doc.title or
                  os.path.splitext(os.path.basename(docx_path))[0]).strip()
    book_author = (author if author is not None else doc.author).strip()
    lang = (language or doc.language or "zh").strip() or "zh"

    files: Dict[str, bytes] = {}
    manifest_items: List[Dict[str, str]] = []
    spine: List[str] = []
    nodes: List[Node] = []
    img_seq = 0

    for i, ch in enumerate(chapters, start=1):
        stem = "chapter%03d" % i
        path = "OEBPS/Text/%s.xhtml" % stem
        href_map: Dict[str, str] = {}
        for media in ch.images():
            data = doc.media.get(media)
            if not data:
                continue
            ext = posixpath.splitext(media)[1].lower() or ".png"
            media_type = docxconv.MEDIA_TYPES.get(ext)
            if not media_type:
                continue
            img_seq += 1
            ipath = "OEBPS/Images/docx-%03d%s" % (img_seq, ext)
            files[ipath] = data
            manifest_items.append({"id": "img%03d" % img_seq,
                                   "href": "Images/docx-%03d%s" % (img_seq, ext),
                                   "media_type": media_type})
            href_map[media] = encode_href(relative_path("OEBPS/Text", ipath))

        body = docxconv.render_blocks(ch, lambda m: href_map.get(m, ""),
                                      heading_base=max(1, int(split_level)))
        files[path] = docxconv.wrap_xhtml(body, ch.title, epub_version="3.0",
                                          language=lang, css_href="../Styles/style.css").encode("utf-8")
        manifest_items.append({"id": stem, "href": "Text/%s.xhtml" % stem,
                               "media_type": "application/xhtml+xml"})
        spine.append(stem)
        nodes.append(Node("doc", ch.title, path, "", ""))

    rep = _pack_epub(out_path, title=book_title, author=book_author, language=lang,
                     nodes=_tree_from_chapters(chapters, nodes),
                     files=files, manifest_items=manifest_items, spine=spine)
    rep["images"] = img_seq
    rep["split_level"] = split_level
    rep["skipped"] = len(doc.chapters) - len(chapters)
    rep["split_source"] = doc.split_source
    return rep


def txt_to_epub(txt_path: str, out_path: Optional[str] = None, *,
                title: Optional[str] = None, author: str = "", language: str = "zh",
                split: str = "auto", size: int = 4000, para_mode: str = "line",
                encoding: Optional[str] = None,
                drop_page_numbers: bool = False,
                rules=None, llm=None, skip=None) -> Dict[str, Any]:
    """把一份 TXT 转成全新的 EPUB3 书：按标题切章，卷标题作为大标题分组"""
    try:
        import txtconv  # type: ignore
        import docxconv  # type: ignore
    except ImportError:  # pragma: no cover
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import txtconv  # type: ignore
        import docxconv  # type: ignore

    text, used = txtconv.read_text_file(txt_path, encoding)
    base = os.path.splitext(os.path.basename(txt_path))[0]
    chapters, stats = txtconv.split_chapters(
        text, base, mode=split, size=size, para_mode=para_mode,
        drop_page_numbers=drop_page_numbers, rules=rules, llm=llm)
    chapters = _without_skipped(chapters, skip)
    if not chapters or not any(c.char_count for c in chapters):
        raise ValueError("TXT 没有可用的正文内容：%s" % txt_path)

    book_title = (title or base).strip()
    lang = (language or "zh").strip() or "zh"

    files: Dict[str, bytes] = {}
    manifest_items: List[Dict[str, str]] = []
    spine: List[str] = []
    nodes: List[Node] = []
    container: List[Node] = nodes
    seq = 0

    for ch in chapters:
        if ch.level == 1:
            container = nodes
            if ch.char_count == 0:
                group = Node("group", ch.title)
                nodes.append(group)
                container = group.children
                continue
        seq += 1
        stem = "chapter%03d" % seq
        path = "OEBPS/Text/%s.xhtml" % stem
        body = "\n".join("<p>%s</p>" % escape_text(p) for p in ch.paragraphs)
        files[path] = docxconv.wrap_xhtml(body, ch.title, epub_version="3.0",
                                          language=lang, css_href="../Styles/style.css").encode("utf-8")
        manifest_items.append({"id": stem, "href": "Text/%s.xhtml" % stem,
                               "media_type": "application/xhtml+xml"})
        spine.append(stem)
        container.append(Node("doc", ch.title, path, "", ""))

    rep = _pack_epub(out_path, title=book_title, author=(author or "").strip(),
                     language=lang, nodes=nodes, files=files,
                     manifest_items=manifest_items, spine=spine)
    rep["encoding"] = used
    rep["split_rule"] = stats.get("rule")
    rep["groups"] = sum(1 for n in _iter_groups(nodes))
    rep["llm"] = stats.get("llm")
    return rep


def _iter_groups(items: List[Node]):
    for n in items:
        if n.is_group_like:
            yield n
        if n.children:
            yield from _iter_groups(n.children)


# =========================================================================
# 9.8 EPUBCheck 集成（可选，找不到就跳过）
# =========================================================================

def _project_roots() -> List[str]:
    here = os.path.dirname(os.path.abspath(__file__))
    roots = [os.getcwd(), here, os.path.dirname(here)]
    seen, out = set(), []
    for r in roots:
        if r and r not in seen:
            seen.add(r)
            out.append(r)
    return out


def find_epubcheck() -> Optional[str]:
    """定位 epubcheck.jar：环境变量 → <根>/tools/epubcheck*/epubcheck.jar"""
    env = os.environ.get("EPUBCHECK_JAR")
    if env and os.path.isfile(env):
        return env
    import glob
    for root in _project_roots():
        hits = sorted(glob.glob(os.path.join(root, "tools", "epubcheck*", "epubcheck.jar")))
        if hits:
            return hits[-1]
        direct = os.path.join(root, "tools", "epubcheck.jar")
        if os.path.isfile(direct):
            return direct
    return None


def find_java() -> Optional[str]:
    """定位 java：JAVA_HOME → PATH → Windows 常见安装目录"""
    import glob
    home = os.environ.get("JAVA_HOME")
    if home:
        for exe in ("java.exe", "java"):
            cand = os.path.join(home, "bin", exe)
            if os.path.isfile(cand):
                return cand
    found = shutil.which("java")
    if found:
        return found
    for pattern in (r"C://Program Files//Java//*//bin//java.exe",
                    r"C://Program Files//Eclipse Adoptium//*//bin//java.exe",
                    r"C://Program Files//Amazon Corretto//*//bin//java.exe",
                    r"C://Program Files//Microsoft//jdk*//bin//java.exe"):
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[-1]
    return None


def run_epubcheck(epub_path: str, timeout: int = 300) -> List[Dict[str, str]]:
    """调用 EPUBCheck 做规范级校验，返回与内部自检同构的 issues"""
    issues: List[Dict[str, str]] = []
    jar = find_epubcheck()
    java = find_java()
    if not jar:
        return [{"level": "warn", "text": "未找到 EPUBCheck（可放到 tools/epubcheck-*/epubcheck.jar）"}]
    if not java:
        return [{"level": "warn", "text": "未找到 Java 运行时，跳过 EPUBCheck"}]

    try:
        proc = subprocess.run([java, "-jar", jar, epub_path],
                              capture_output=True, timeout=timeout)
        out = (proc.stdout or b"").decode("utf-8", "replace") + \
              (proc.stderr or b"").decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError) as exc:
        return [{"level": "warn", "text": "EPUBCheck 执行失败：%s" % exc}]

    counts = ""
    for line in out.splitlines():
        line = line.strip()
        if line.startswith(("ERROR(", "FATAL(")):
            issues.append({"level": "error", "text": "EPUBCheck " + line})
        elif line.startswith("WARNING("):
            issues.append({"level": "warn", "text": "EPUBCheck " + line})
        elif line.startswith("USAGE("):
            issues.append({"level": "info", "text": "EPUBCheck " + line})
        elif line.startswith("Messages:"):
            counts = line
    if not any(i["level"] == "error" for i in issues):
        issues.insert(0, {"level": "ok", "text": "EPUBCheck 通过（%s）" % (counts or "无错误")})
    return issues


# =========================================================================
# 10. CLI
# =========================================================================

def _print_tree(items: List[Node], out=sys.stdout, prefix: str = "", show_file: bool = False) -> None:
    for i, n in enumerate(items):
        last = i == len(items) - 1
        branch = "└─ " if last else "├─ "
        mark = "▣ " if n.is_group_like else "  "
        path_hint = ""
        if show_file and n.file:
            path_hint = "  ← %s%s" % (n.file, "#" + n.anchor if n.anchor else "")
        out.write("%s%s%s%s%s\n" % (prefix, branch, mark, n.title, path_hint))
        if n.children:
            _print_tree(n.children, out, prefix + ("   " if last else "│  "), show_file)


def _parse_op_args(op_text: str) -> List[Dict[str, Any]]:
    """把 '--op "rename 1.2 新标题"' 解析为操作字典"""
    parts = shlex.split(op_text)
    if not parts:
        raise ValueError("空操作")
    verb = parts[0].lower().replace("_", "-")
    if verb == "rename" and len(parts) >= 3:
        return [{"op": "rename", "path": parts[1], "title": " ".join(parts[2:])}]
    if verb == "move" and len(parts) >= 3:
        return [{"op": "move", "path": parts[1], "to": parts[2]}]
    if verb == "delete" and len(parts) >= 2:
        op = {"op": "delete", "path": parts[1], "physical": True}
        if "--keep" in parts:
            op["physical"] = False
        for m in ("promote", "cascade"):
            if m in parts:
                op["mode"] = m
        return [op]
    if verb in ("group-add", "group", "add-group") and len(parts) >= 3:
        at = "end"
        if "@" in parts[2]:
            at = parts[2].split("@", 1)[1]
            title = parts[2].split("@", 1)[0]
        else:
            title = " ".join(parts[2:])
        return [{"op": "group_add", "title": title, "at": at}]
    if verb in ("group-wrap", "wrap") and len(parts) >= 3:
        return [{"op": "group_wrap", "title": parts[1], "paths": parts[2:]}]
    if verb in ("group-remove", "ungroup") and len(parts) >= 2:
        mode = "promote"
        for m in ("promote", "cascade"):
            if m in parts[1:]:
                mode = m
        return [{"op": "group_remove", "path": parts[1], "mode": mode}]
    raise ValueError("无法识别的操作：%s" % op_text)


def apply_ops(session: Session, ops: List[Dict[str, Any]]) -> List[str]:
    logs = []
    for i, op in enumerate(ops):
        kind = (op.get("op") or "").replace("-", "_")
        try:
            if kind == "rename":
                logs.append(session.rename(str(op["path"]), str(op["title"])))
            elif kind == "move":
                logs.append(session.move(str(op["path"]), str(op["to"])))
            elif kind == "delete":
                logs.append(session.delete(str(op["path"]),
                                           mode=op.get("mode", "auto"),
                                           physical=bool(op.get("physical", True))))
            elif kind == "group_add":
                logs.append(session.add_group(str(op.get("title", "")), str(op.get("at", "end"))))
            elif kind == "group_wrap":
                logs.append(session.wrap_group([str(p) for p in op["paths"]],
                                               str(op.get("title", ""))))
            elif kind == "group_remove":
                logs.append(session.delete(str(op["path"]), mode=op.get("mode", "promote"),
                                           physical=False))
            elif kind == "sync_heading":
                continue
            else:
                raise ValueError("未知操作：%s" % kind)
        except Exception as exc:
            raise ValueError("第 %d 个操作失败（%s）：%s" % (i + 1, kind, exc))
    return logs


def cmd_info(args) -> int:
    book = EpubBook(args.epub)
    info = book.info()
    if args.json:
        info["toc"] = [n.to_dict() for n in book.toc]
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    print("文件      : %s (%.1f KB)" % (info["file"], info["size"] / 1024.0))
    print("版本      : EPUB %s" % info["version"])
    print("书名      : %s" % info["title"])
    print("作者      : %s" % ("、".join(info["creators"]) or "-"))
    print("OPF       : %s" % info["opf"])
    print("nav.xhtml : %s" % (info["nav"] or "（无）"))
    print("toc.ncx   : %s" % (info["ncx"] or "（无）"))
    print("目录来源  : %s" % info["toc_source"])
    print("条目      : %d 个大标题 / %d 个章节" % (info["counts"]["groups"], info["counts"]["docs"]))
    print("spine     : %d 项，manifest %d 项" % (info["spine"], info["manifest"]))
    for w in info["warnings"]:
        print("  ! %s" % w["text"])
    return 0


def cmd_tree(args) -> int:
    book = EpubBook(args.epub)
    if args.json:
        print(json.dumps([n.to_dict() for n in book.toc], ensure_ascii=False, indent=2))
    else:
        _print_tree(book.toc, show_file=args.files)
    return 0


def cmd_edit(args) -> int:
    session = Session(args.epub)
    ops: List[Dict[str, Any]] = []
    if args.ops:
        with open(args.ops, "r", encoding="utf-8") as f:
            data = json.load(f)
            ops.extend(data if isinstance(data, list) else data.get("ops", []))
    for text in args.op or []:
        ops.extend(_parse_op_args(text))
    if not ops and not args.dry_run:
        print("没有指定任何操作（--op / --ops）", file=sys.stderr)
        return 2

    logs = apply_ops(session, ops)
    for line in logs:
        print("· %s" % line)

    out = args.output or os.path.splitext(args.epub)[0] + ".toc-edited.epub"
    report = session.export(out, sync_spine=not args.no_sync_spine,
                            sync_heading=args.sync_heading, dry_run=args.dry_run)

    print()
    if args.dry_run:
        print("预览模式（未写文件），编辑后的目录：")
        _print_tree(session.toc, show_file=True)
    else:
        print("已导出：%s (%.1f KB)" % (out, report["bytes"] / 1024.0))
    if report["removed_files"]:
        print("已删除文件：%s" % ", ".join(report["removed_files"]))
    if report["created_nav"]:
        print("已补建 nav.xhtml")
    if report["created_ncx"]:
        print("已补建 toc.ncx")
    if report["reordered_spine"]:
        print("已按新目录顺序同步 spine 阅读顺序")

    if args.epubcheck and not args.dry_run:
        report["issues"].extend(run_epubcheck(out))

    print()
    for it in report["issues"]:
        mark = {"ok": "  ✓", "warn": "  !", "error": "  ✗"}[it["level"]]
        print("%s %s" % (mark, it["text"]))
    has_error = any(i["level"] == "error" for i in report["issues"])
    return 1 if has_error else 0


def cmd_validate(args) -> int:
    with open(args.epub, "rb") as f:
        data = f.read()
    issues = validate_bytes(data)
    if args.epubcheck:
        issues.extend(run_epubcheck(args.epub))
    for it in issues:
        mark = {"ok": "✓", "warn": "!", "error": "✗"}[it["level"]]
        print("%s %s" % (mark, it["text"]))
    return 1 if any(i["level"] == "error" for i in issues) else 0


def _rules_from_args(args):
    """把命令行里的分章规则参数转成 txtconv.SplitRules。

    2.0 起默认是「智能识别」（mode="smart"）：不传任何分章参数时由引擎
    自己判断标题族，不再需要用户在命令行拼 prefix/unit/numerals。
    显式给了 --pattern 才走 regex；老参数 --prefix/--unit 仍兼容，
    会被翻译成等价正则，避免既有脚本失效。
    """
    import txtconv  # type: ignore
    if getattr(args, "pattern", None):
        return txtconv.SplitRules(mode="regex", pattern=args.pattern,
                                  size=getattr(args, "size", 4000))
    legacy = [getattr(args, "indent", False), getattr(args, "prefix", None),
              getattr(args, "unit", None), getattr(args, "numerals", None)]
    if any(legacy):
        # 老写法：prefix + unit 组合还原成正则（indent/numerals 也一并尊重）
        import re as _re
        prefix = args.prefix or "第"
        unit = args.unit or "章"
        numerals = args.numerals or "any"
        num = {"cn": r"[零〇一二三四五六七八九十百千两]{1,8}",
               "digit": r"[0-9]{1,8}"}.get(numerals,
                                            r"[零〇一二三四五六七八九十百千万两0-9]{1,8}")
        head = r"^\s+" if getattr(args, "indent", False) else r"^\s*"
        pattern = head + _re.escape(prefix) + r"\s*" + num + r"\s*" + _re.escape(unit)
        return txtconv.SplitRules(mode="regex", pattern=pattern,
                                  size=getattr(args, "size", 4000))
    return txtconv.SplitRules(mode="smart", size=getattr(args, "size", 4000))


def _llm_options(args):
    """按命令行参数组装 LLM 切分选项；未启用返回 None（完全不影响原行为）"""
    if not getattr(args, "llm", False):
        return None
    try:
        import llmseg  # type: ignore
    except ImportError:  # pragma: no cover
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import llmseg  # type: ignore
    cfg = llmseg.LLMOptions.load(getattr(args, "llm_config", "") or "")
    cfg.enabled = True
    model = getattr(args, "llm_model", None)
    base = getattr(args, "llm_base_url", None)
    if model:
        cfg.model = model
    if base:
        cfg.base_url = base
    if getattr(args, "llm_timeout", None):
        cfg.timeout = args.llm_timeout
    if getattr(args, "llm_retries", None):
        cfg.max_retries = args.llm_retries
    if getattr(args, "llm_scope", None):
        cfg.scope = args.llm_scope
    if getattr(args, "llm_no_fallback", False):
        cfg.fallback = False
    return cfg.normalized()


def _llm_summary(info) -> str:
    """把切分里的 llm 统计说成一句人话"""
    try:
        import llmseg  # type: ignore
    except ImportError:  # pragma: no cover
        return str(info)
    return llmseg.summarize(info)


def cmd_llm(args) -> int:
    """查看 / 测试 LLM 接入配置"""
    try:
        import llmseg  # type: ignore
    except ImportError:  # pragma: no cover
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import llmseg  # type: ignore

    cfg = llmseg.LLMOptions.load(getattr(args, "config", "") or "")
    if getattr(args, "model", None):
        cfg.model = args.model
    if getattr(args, "base_url", None):
        cfg.base_url = args.base_url
    cfg = cfg.normalized()
    path = llmseg.config_path(getattr(args, "config", "") or "")
    print("配置文件    : %s%s" % (path, "" if os.path.isfile(path) else "（不存在）"))
    print("启用        : %s" % ("是" if cfg.enabled else "否（加 --llm 才会启用）"))
    print("协议/供应商 : %s / %s" % (cfg.protocol, cfg.provider))
    print("服务地址    : %s" % (cfg.base_url or "-"))
    print("模型        : %s" % (cfg.model or "-"))
    print("API Key     : %s" % ("已配置（%d 字符）" % len(cfg.api_key) if cfg.api_key else "未配置"))
    print("超时/重试   : %d 秒 / %d 次" % (cfg.timeout, cfg.max_retries))
    print("批量/上限   : %d 条一批 / 弱候选最多 %d 条" % (cfg.batch, cfg.max_candidates))
    print("复核范围    : %s（auto=没认出标题时才找漏判）" % cfg.scope)
    print("失败兜底    : %s" % ("回退本地规则" if cfg.fallback else "报错中止"))
    was_enabled = cfg.enabled
    cfg.enabled = True            # 只看「配置是否完整」，与开关状态分开讲
    problem = cfg.problem()
    print("可用性      : %s" % (problem or "配置完整，加 --llm 即可启用"))
    cfg.enabled = was_enabled
    if getattr(args, "test", False):
        cfg.enabled = True
        result = llmseg.test_connection(cfg)
        print()
        print("连接测试    : %s %s" % ("✓" if result["ok"] else "✗", result["message"]))
        return 0 if result["ok"] else 1
    return 0


def _add_llm_args(parser) -> None:
    """给子命令加一组 LLM 参数（fromtxt / append 共用）"""
    parser.add_argument("--llm", action="store_true",
                        help="启用 LLM 辅助识别标题（未配密钥或调用失败时自动回退本地规则）")
    parser.add_argument("--llm-config", help="LLM 配置文件（默认 %%APPDATA%%\\ChapFlow\\llm.json）")
    parser.add_argument("--llm-model", help="模型名，如 deepseek-chat / qwen2.5:7b")
    parser.add_argument("--llm-base-url", help="服务地址，如 https://api.deepseek.com")
    parser.add_argument("--llm-timeout", type=int, help="单次请求超时秒数（默认 60）")
    parser.add_argument("--llm-retries", type=int, help="单批最大尝试次数（默认 2）")
    parser.add_argument("--llm-scope", choices=["auto", "refine", "augment"],
                        help="auto=本地没认出标题时才找漏判；refine=只复核已认出的；"
                             "augment=同时找漏判")
    parser.add_argument("--llm-no-fallback", action="store_true",
                        help="LLM 失败时直接报错，而不是回退本地规则")


def cmd_append(args) -> int:
    session = Session(args.epub)
    source = args.source
    if source.lower().endswith(".docx"):
        info = session.append_docx(source, group_title=args.group, at=args.at,
                                   split_level=args.split_level,
                                   link_css=not args.no_css)
        print("来源          : DOCX《%s》%s" % (info["title"],
                                                "（作者：%s）" % info["author"] if info["author"] else ""))
        print("切分规则      : 按标题层级 ≤ %d 切章" % info["split_level"])
        print("新增章节      : %d 个，内嵌图片 %d 张" % (info["chapters"], info["images"]))
        print("挂载位置      : %s" % info["where"])
        print("新增文件      : %s" % ", ".join(info["files"][:3]) +
              (" …" if len(info["files"]) > 3 else ""))
    else:
        info = session.append_txt(
            source, group_title=args.group, at=args.at, split=args.split,
            size=args.size, para_mode=args.paragraphs, encoding=args.encoding,
            link_css=not args.no_css, drop_page_numbers=args.drop_page_numbers,
            rules=_rules_from_args(args), llm=_llm_options(args),
        )
        print("TXT 编码      : %s" % info["encoding"])
        print("切分规则      : %s（命中标题 %d 处）" % (info["split_rule"], info["headings"]))
        if info.get("llm"):
            print("LLM 复核      : %s" % _llm_summary(info["llm"]))
        print("新增章节      : %d 个%s，共 %d 字"
              % (info["chapters"], "，大标题 %d 个" % info["groups"] if info["groups"] else "",
                 info["chars"]))
        print("挂载位置      : %s" % info["where"])
        print("新增文件      : %s" % ", ".join(info["files"][:3]) +
              (" …" if len(info["files"]) > 3 else ""))

    out = args.output or os.path.splitext(args.epub)[0] + ".with-txt.epub"
    report = session.export(out, sync_spine=not args.no_sync_spine,
                            dry_run=args.dry_run, touch_modified=not args.keep_modified)

    print()
    if args.dry_run:
        print("预览模式（未写文件），追加后的目录：")
        _print_tree(session.toc, show_file=True)
    else:
        print("已导出：%s (%.1f KB)" % (out, report["bytes"] / 1024.0))
    if report["reordered_spine"]:
        print("已同步 spine 阅读顺序")

    if args.epubcheck and not args.dry_run:
        report["issues"].extend(run_epubcheck(out))

    print()
    for it in report["issues"]:
        print("%s %s" % ({"ok": "  ✓", "warn": "  !", "error": "  ✗"}[it["level"]], it["text"]))
    return 1 if any(i["level"] == "error" for i in report["issues"]) else 0


def cmd_fromdocx(args) -> int:
    out = args.output or os.path.splitext(args.docx)[0] + ".epub"
    rep = docx_to_epub(args.docx, out, title=args.title, author=args.author,
                       language=args.language, split_level=args.split_level)
    print("书名      : %s" % rep["title"])
    print("作者      : %s" % (rep["author"] or "-"))
    print("语言      : %s" % rep["language"])
    print("章节      : %d 章 / 图片 %d 张（按标题层级 ≤ %d 切分）"
          % (rep["chapters"], rep["images"], rep["split_level"]))
    print("已生成    : %s (%.1f KB)" % (out, rep["bytes"] / 1024.0))

    issues = list(rep["issues"])
    if args.epubcheck:
        issues.extend(run_epubcheck(out))

    print()
    for it in issues:
        print("%s %s" % ({"ok": "  ✓", "warn": "  !", "error": "  ✗"}[it["level"]], it["text"]))
    return 1 if any(i["level"] == "error" for i in issues) else 0


def cmd_fromtxt(args) -> int:
    out = args.output or os.path.splitext(args.txt)[0] + ".epub"
    rep = txt_to_epub(args.txt, out, title=args.title, author=args.author or "",
                      language=args.language or "zh", split=args.split,
                      size=args.size, para_mode=args.paragraphs,
                      encoding=args.encoding,
                      drop_page_numbers=args.drop_page_numbers,
                      rules=_rules_from_args(args), llm=_llm_options(args))
    print("书名      : %s" % rep["title"])
    print("作者      : %s" % (rep["author"] or "-"))
    print("编码      : %s（%s）" % (rep.get("encoding"), rep.get("split_rule")))
    print("章节      : %d 章 / %d 个大标题" % (rep["chapters"], rep.get("groups", 0)))
    if rep.get("llm"):
        print("LLM 复核  : %s" % _llm_summary(rep["llm"]))
    print("已生成    : %s (%.1f KB)" % (out, rep["bytes"] / 1024.0))

    issues = list(rep["issues"])
    if args.epubcheck:
        issues.extend(run_epubcheck(out))
    print()
    for it in issues:
        print("%s %s" % ({"ok": "  ✓", "warn": "  !", "error": "  ✗"}[it["level"]], it["text"]))
    return 1 if any(i["level"] == "error" for i in issues) else 0


def cmd_repair(args) -> int:
    """修复可自动处理的问题（目录悬空 / 清单失效与重复 / 元数据 / 坏 XML 正文）"""
    session = Session(args.epub)
    plan = session.repair_plan()
    if not plan:
        print("没有发现可自动修复的问题：%s" % args.epub)
        return 0
    print("发现问题：")
    for p in plan:
        print("  · %s" % p["label"])

    logs = session.repair()
    out = args.output or args.epub
    report = session.export(out)
    print()
    print("已修复：")
    for line in logs:
        print("  ✓ %s" % line)
    if report.get("pruned_manifest") or report.get("pruned_spine") or report.get("fixed_uid"):
        print("  ✓ 导出时清理：清单 %d 项 / 正文顺序 %d 项%s"
              % (report["pruned_manifest"], report["pruned_spine"],
                 "，并修正唯一标识" if report["fixed_uid"] else ""))
    print()
    print("已写入：%s" % out)
    issues = list(report["issues"])
    if args.epubcheck:
        issues.extend(run_epubcheck(out))
    errors = [i for i in issues if i["level"] == "error"]
    for it in issues:
        if it["level"] != "ok":
            print("%s %s" % ("  ✗" if it["level"] == "error" else "  !", it["text"]))
    print("自检：%d 个错误 / %d 条提示" % (len(errors), len(issues) - len(errors)))
    return 1 if errors else 0


def cmd_upgrade(args) -> int:
    """把 EPUB2 升级为 EPUB3（另存为新文件）"""
    session = Session(args.epub)
    if not session.can_upgrade:
        print("这本书已经是 EPUB %s，无需升级。" % session.book.version)
        return 0
    plan = session.upgrade_plan()
    print("升级计划（%s → %s）：" % (plan["from"], plan["to"]))
    for item in plan["items"]:
        print("  · %s" % item)
    out = args.output or os.path.splitext(args.epub)[0] + "-EPUB3.epub"
    rep = session.upgrade_to_epub3(out)
    print("\n已生成：%s（重写 %d 篇文档头）" % (out, rep["upgraded_docs"]))
    issues = list(rep["issues"])
    if args.epubcheck:
        issues.extend(run_epubcheck(out))
    errors = [i for i in issues if i["level"] == "error"]
    for it in issues:
        if it["level"] != "ok":
            print("%s %s" % ("  ✗" if it["level"] == "error" else "  !", it["text"]))
    print("自检：%d 个错误" % len(errors))
    return 1 if errors else 0


def cmd_standardize(args) -> int:
    """把任意 EPUB 标准化为 EPUB 3 规范（升级版本 + 规范化全部包元素）"""
    session = Session(args.epub)
    plan = session.standardize_plan()
    print("标准化计划（%s → %s）：%s" % (plan["from"], plan["to"],
                                       "需要改动" if plan["needed"] else "已是规范结构"))
    for item in plan["items"]:
        print("  · %s" % item["label"])
    for w in plan.get("warnings", []):
        print("  ! %s" % w)
    if plan.get("blocked"):
        print("无法标准化：%s" % (plan.get("reason") or "没有可用的正文文档"))
        return 1
    if args.dry_run:
        return 0
    if not plan["needed"]:
        print("无需改动。")
        return 0

    res = session.standardize()
    out = args.output or args.epub
    report = session.export(out)
    print()
    print("已标准化（%d 项，一步可撤销）：" % len(res["changes"]))
    for line in res["logs"]:
        print("  ✓ %s" % line)
    for w in res.get("warnings", []):
        print("  ! %s" % w)
    print()
    print("已写入：%s" % out)
    issues = list(report["issues"])
    if args.epubcheck:
        issues.extend(run_epubcheck(out))
    errors = [i for i in issues if i["level"] == "error"]
    for it in issues:
        if it["level"] != "ok":
            print("%s %s" % ("  ✗" if it["level"] == "error" else "  !", it["text"]))
    print("自检：%d 个错误 / %d 条提示" % (len(errors), len(issues) - len(errors)))
    return 1 if errors else 0


def cmd_numbering(args) -> int:
    session = Session(args.epub)
    plan = session.numbering_plan(args.scope, add_missing=args.add_missing,
                                  per_group=getattr(args, "per_group", False))
    if plan.get("error"):
        print(plan["error"])
        return 1
    print("范围      : %s（共 %d 章：带编号 %d / 无编号 %d / 特殊 %d）"
          % (plan["scope"], plan["total_docs"], plan["numbered_docs"],
             plan["plain_docs"], plan["special_docs"]))
    g = plan["groups"][0] if plan["groups"] else None
    if not g:
        print("没有识别到章节。")
        return 0
    print("编号体系  : %s%s" % (plan["style_label"],
                             "（每个大标题各自从 1 开始）" if plan.get("per_group") else ""))
    multi = len(plan["groups"]) > 1
    for grp in plan["groups"]:
        head = ("          · %s：" % grp["label"]) if multi else "          "
        print("%s原序列 %s" % (head, grp["numbers"]))
        for gap in grp["gaps"]:
            print("%s缺号：第 %s 章（「%s」与「%s」之间）"
                  % (head, "、".join(str(n) for n in gap["missing"]),
                     gap["after_title"], gap["before_title"]))
        for bad in grp["disorder"]:
            print("%s乱序：「%s」编号 %d，却排在 %d 之后"
                  % (head, bad["title"], bad["cur"], bad["prev"]))
        for dup in grp["duplicates"]:
            print("%s重复：编号 %d 出现多次（如「%s」）"
                  % (head, dup["num"], dup["title"]))
        if grp["special"]:
            print("%s跳过（特殊章节）：%s" % (head, "、".join(grp["special"])))

    changes = plan["changes"]
    print("\n重新编号预览：%d 处变更" % len(changes))
    for ch in changes[:10]:
        print("  %s%s → %s" % ("[补] " if ch.get("added") else "", ch["old"], ch["new"]))
    if len(changes) > 10:
        print("  … 其余 %d 处" % (len(changes) - 10))

    if not args.apply:
        print("\n（未修改；加 --apply 执行重排并导出）")
        return 0
    applied = session.renumber(args.scope, add_missing=args.add_missing,
                               per_group=getattr(args, "per_group", False))
    out = args.output or args.epub
    rep = session.export(out)
    print("\n已重编 %d 章并写入：%s" % (len(applied), out))
    errors = [i for i in rep["issues"] if i["level"] == "error"]
    for it in errors:
        print("  ✗ %s" % it["text"])
    print("自检：%d 个错误" % len(errors))
    return 1 if errors else 0


def cmd_merge(args) -> int:
    session = Session(args.epub)
    info = session.merge_epubs(args.others, group_each=not args.no_group, prefix=args.prefix)

    print("主书      : %s" % session.book.metadata.get("title"))
    for b in info["books"]:
        print("并入      : 《%s》 %d 章 / %d 组 → %s/" % (b["title"], b["docs"], b["groups"], b["dir"]))
    print("合计新增  : %d 章 / %d 组 / %d 个文件"
          % (info["chapters"], info["groups"], info["files"]))
    for w in info["warnings"]:
        print("  ! %s" % w)

    out = args.output or os.path.splitext(args.epub)[0] + ".merged.epub"
    report = session.export(out, sync_spine=not args.no_sync_spine,
                            dry_run=args.dry_run, touch_modified=not args.keep_modified)

    print()
    if args.dry_run:
        print("预览模式（未写文件），合并后的目录：")
        _print_tree(session.toc, show_file=False)
    else:
        print("已导出：%s (%.1f KB)" % (out, report["bytes"] / 1024.0))

    if args.epubcheck and not args.dry_run:
        report["issues"].extend(run_epubcheck(out))

    print()
    for it in report["issues"]:
        print("%s %s" % ({"ok": "  ✓", "warn": "  !", "error": "  ✗"}[it["level"]], it["text"]))
    return 1 if any(i["level"] == "error" for i in report["issues"]) else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="chapflow",
        description="ChapFlow —— EPUB 目录编辑器（核心功能 / 命令行）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例：
  python chapflow.py info book.epub
  python chapflow.py tree book.epub --files
  python chapflow.py edit book.epub -o out.epub --op "rename 1.2 新的标题"
  python chapflow.py edit book.epub -o out.epub --op "move 1.5 2.1" --op "delete 1.9"
  python chapflow.py edit book.epub -o out.epub --op "group-add 第一卷@3"
  python chapflow.py edit book.epub -o out.epub --op "group-wrap 第一卷 1.1 1.2 1.3"
  python chapflow.py edit book.epub --dry-run --ops ops.json
  python chapflow.py append book.epub 新章节.txt -o out.epub --group "外传"
  python chapflow.py merge 主书.epub 外传.epub 番外.epub -o 合集.epub
  python chapflow.py append 书.epub 新章节.docx -o out.epub --group "附录"
  python chapflow.py fromdocx 手稿.docx -o 手稿.epub --split-level 1
  python chapflow.py fromtxt 手稿.txt -o 手稿.epub --author 某人
  python chapflow.py repair 书.epub -o 书-已修复.epub
  python chapflow.py numbering 书.epub --scope 2 --apply -o 书-重排.epub
  python chapflow.py upgrade 旧书.epub -o 新书.epub
  python chapflow.py validate out.epub
""")
    p.add_argument("--version", action="version", version="ChapFlow " + __version__)
    sub = p.add_subparsers(dest="cmd")

    pi = sub.add_parser("info", help="查看书籍信息与统计")
    pi.add_argument("epub")
    pi.add_argument("--json", action="store_true")
    pi.set_defaults(func=cmd_info)

    pt = sub.add_parser("tree", help="打印目录树")
    pt.add_argument("epub")
    pt.add_argument("--files", action="store_true", help="显示对应文件路径")
    pt.add_argument("--json", action="store_true")
    pt.set_defaults(func=cmd_tree)

    pe = sub.add_parser("edit", help="编辑目录并导出")
    pe.add_argument("epub")
    pe.add_argument("-o", "--output", help="输出文件（默认 *.toc-edited.epub）")
    pe.add_argument("--op", action="append", metavar="TEXT",
                    help='单条操作，如 "rename 1.2 新标题"')
    pe.add_argument("--ops", metavar="JSON", help="操作列表 JSON 文件")
    pe.add_argument("--no-sync-spine", action="store_true", help="不同步 spine 阅读顺序")
    pe.add_argument("--sync-heading", action="store_true", help="同时改写正文 <title> 与首个 h1-h6")
    pe.add_argument("--dry-run", action="store_true", help="只预览，不写文件")
    pe.add_argument("--epubcheck", action="store_true", help="额外跑 EPUBCheck 规范校验（需 Java）")
    pe.set_defaults(func=cmd_edit)

    pv = sub.add_parser("validate", help="检查 EPUB 结构与目录一致性")
    pv.add_argument("epub")
    pv.add_argument("--epubcheck", action="store_true", help="额外跑 EPUBCheck 规范校验（需 Java）")
    pv.set_defaults(func=cmd_validate)

    pa = sub.add_parser("append", aliases=["append-txt", "append-docx"],
                        help="把 TXT / DOCX 转成章节追加到 EPUB")
    pa.add_argument("epub")
    pa.add_argument("source", metavar="SOURCE", help="TXT 或 DOCX 文件（按扩展名自动识别）")
    pa.add_argument("-o", "--output", help="输出文件（默认 *.with-txt.epub）")
    pa.add_argument("--group", metavar="TITLE", help="把新增章节放进一个新的大标题")
    pa.add_argument("--at", default="end", metavar="POS",
                    help="插入位置：end / 3 / end:2 / 2.1（默认目录末尾）")
    pa.add_argument("--split", default="auto", choices=["auto", "heading", "size", "none"],
                    help="切分方式（默认 auto：有标题按标题，否则按长度）")
    pa.add_argument("--size", type=int, default=4000, help="按长度切分时每章约多少字（默认 4000）")
    pa.add_argument("--paragraphs", default="line", choices=["line", "blank", "indent"],
                    help="段落判定：line 每行一段 / blank 空行分段 / indent 缩进分段")
    pa.add_argument("--encoding", help="强制指定 TXT 编码（utf-8 / gbk / big5 …）")
    pa.add_argument("--no-css", action="store_true", help="不继承书内样式表")
    pa.add_argument("--drop-page-numbers", action="store_true", help="丢弃纯页码行")
    pa.add_argument("--pattern", help="自定义章节标题正则（每命中一行即一章）")
    pa.add_argument("--indent", action="store_true", help="简易规则：标题行必须缩进")
    pa.add_argument("--prefix", help="简易规则：编号前文字（默认 第）")
    pa.add_argument("--unit", help="简易规则：单位字（默认 章，可用 节/回/卷）")
    pa.add_argument("--numerals", choices=["cn", "digit", "any"],
                    help="简易规则：数字类型（默认 any）")
    pa.add_argument("--split-level", type=int, default=1, metavar="N",
                    help="DOCX 按几级标题切章（默认 1，即“标题 1 / Heading 1”）")
    pa.add_argument("--no-sync-spine", action="store_true", help="不重排 spine 阅读顺序")
    pa.add_argument("--keep-modified", action="store_true", help="不改写 dcterms:modified 时间戳")
    pa.add_argument("--dry-run", action="store_true", help="只预览，不写文件")
    pa.add_argument("--epubcheck", action="store_true", help="额外跑 EPUBCheck 规范校验（需 Java）")
    _add_llm_args(pa)
    pa.set_defaults(func=cmd_append)

    pf = sub.add_parser("fromdocx", aliases=["docx2epub"],
                        help="把 DOCX 直接转换成一本新的 EPUB")
    pf.add_argument("docx")
    pf.add_argument("-o", "--output", help="输出文件（默认与 DOCX 同名 .epub）")
    pf.add_argument("--title", help="书名（默认取 DOCX 属性或文件名）")
    pf.add_argument("--author", help="作者（默认取 DOCX 属性）")
    pf.add_argument("--language", help="语言代码（默认取 DOCX 属性，缺省 zh）")
    pf.add_argument("--split-level", type=int, default=1, metavar="N",
                    help="按几级标题切章（默认 1）")
    pf.add_argument("--epubcheck", action="store_true", help="额外跑 EPUBCheck 规范校验（需 Java）")
    pf.set_defaults(func=cmd_fromdocx)

    pu = sub.add_parser("upgrade", aliases=["to3"],
                        help="把 EPUB2 升级为 EPUB3（另存为新文件）")
    pu.add_argument("epub")
    pu.add_argument("-o", "--output", help="输出文件（默认 原名-EPUB3.epub）")
    pu.add_argument("--epubcheck", action="store_true", help="额外跑 EPUBCheck（需 Java）")
    pu.set_defaults(func=cmd_upgrade)

    ps = sub.add_parser("standardize", aliases=["std"],
                        help="把书标准化为 EPUB 3 规范（升级版本并规范全部包元素）")
    ps.add_argument("epub")
    ps.add_argument("-o", "--output", help="输出文件（默认覆盖原文件）")
    ps.add_argument("--dry-run", action="store_true", help="只列出标准化计划，不写文件")
    ps.add_argument("--epubcheck", action="store_true", help="额外跑 EPUBCheck（需 Java）")
    ps.set_defaults(func=cmd_standardize)

    pn = sub.add_parser("numbering", aliases=["renumber"],
                        help="扫描章节编号缺号并可选重排")
    pn.add_argument("epub")
    pn.add_argument("--scope", default="all", help="范围：all 或目录路径（如 2、2.1）")
    pn.add_argument("--apply", action="store_true", help="执行重排并导出")
    pn.add_argument("--per-group", action="store_true",
                    help="每个大标题各自从 1 开始编号（各卷互不影响）")
    pn.add_argument("--add-missing", action="store_true",
                    help="给没有编号的章节补上编号（序章/前言等特殊章节会跳过）")
    pn.add_argument("-o", "--output", help="输出文件（默认覆盖原文件）")
    pn.set_defaults(func=cmd_numbering)

    pr = sub.add_parser("repair", aliases=["fix"],
                        help="修复目录中的失效条目并导出（默认覆盖原文件）")
    pr.add_argument("epub")
    pr.add_argument("-o", "--output", help="输出文件（默认覆盖原文件）")
    pr.add_argument("--epubcheck", action="store_true", help="额外跑 EPUBCheck（需 Java）")
    pr.set_defaults(func=cmd_repair)

    pt = sub.add_parser("fromtxt", aliases=["txt2epub"],
                        help="把 TXT 直接转换成一本新的 EPUB")
    pt.add_argument("txt")
    pt.add_argument("-o", "--output", help="输出文件（默认与 TXT 同名 .epub）")
    pt.add_argument("--title", help="书名（默认取文件名）")
    pt.add_argument("--author", help="作者")
    pt.add_argument("--language", default="zh", help="语言代码（默认 zh）")
    pt.add_argument("--split", default="auto", choices=["auto", "heading", "size", "none"],
                    help="切分方式（默认 auto）")
    pt.add_argument("--size", type=int, default=4000, help="按字数切分时每章字数")
    pt.add_argument("--paragraphs", default="line", choices=["line", "blank", "indent"])
    pt.add_argument("--encoding", help="强制指定编码")
    pt.add_argument("--pattern", help="自定义章节标题正则（每命中一行即一章）")
    pt.add_argument("--indent", action="store_true", help="简易规则：标题行必须缩进")
    pt.add_argument("--prefix", help="简易规则：编号前文字（默认 第）")
    pt.add_argument("--unit", help="简易规则：单位字（默认 章）")
    pt.add_argument("--numerals", choices=["cn", "digit", "any"], help="简易规则：数字类型")
    pt.add_argument("--drop-page-numbers", action="store_true", help="丢弃纯页码行")
    pt.add_argument("--epubcheck", action="store_true", help="额外跑 EPUBCheck（需 Java）")
    _add_llm_args(pt)
    pt.set_defaults(func=cmd_fromtxt)

    pm = sub.add_parser("merge", help="把多本 EPUB 合并成一本（资源自动隔离重命名）")
    pm.add_argument("epub", help="主书：元数据、封面与阅读起点以它为准")
    pm.add_argument("others", nargs="+", help="要并入的一本或多本 EPUB")
    pm.add_argument("-o", "--output", help="输出文件（默认 *.merged.epub）")
    pm.add_argument("--no-group", action="store_true", help="不按书名包一层大标题，直接平铺")
    pm.add_argument("--prefix", default="merged", help="合并资源的目录前缀（默认 merged）")
    pm.add_argument("--no-sync-spine", action="store_true", help="不重排 spine 阅读顺序")
    pm.add_argument("--keep-modified", action="store_true", help="不改写 dcterms:modified 时间戳")
    pm.add_argument("--dry-run", action="store_true", help="只预览，不写文件")
    pm.add_argument("--epubcheck", action="store_true", help="额外跑 EPUBCheck 规范校验（需 Java）")
    pm.set_defaults(func=cmd_merge)

    pl = sub.add_parser("llm", help="查看 / 测试 LLM 辅助切分配置")
    pl.add_argument("--config", help="配置文件（默认 %%APPDATA%%\\ChapFlow\\llm.json）")
    pl.add_argument("--model", help="临时指定模型名")
    pl.add_argument("--base-url", help="临时指定服务地址")
    pl.add_argument("--test", action="store_true", help="真发一次请求测试连通性")
    pl.set_defaults(func=cmd_llm)
    return p



def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError, OSError) as exc:
        print("错误：%s" % exc, file=sys.stderr)
        return 1
    except zipfile.BadZipFile:
        print("错误：不是有效的 ZIP/EPUB 文件", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
