#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""核心功能回归测试（无第三方依赖）"""
import io
import os
import posixpath
import re
import shutil
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

import chapflow as E          # noqa: E402
import docxconv as DX         # noqa: E402
import txtconv                # noqa: E402
import xmldom as XD           # noqa: E402
from docxkit import build_docx  # noqa: E402

FIX = os.path.join(HERE, "fixtures")

_passed = 0
_failed = []


def _make_png_bytes(w: int = 8, h: int = 8) -> bytes:
    """生成一张合法的最小 PNG（封面测试的兜底素材，不依赖外部文件）"""
    import struct
    import zlib

    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\x16\x83\x4b" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


PNG_BYTES = _make_png_bytes()


def check(cond, msg):
    global _passed
    if cond:
        _passed += 1
    else:
        _failed.append(msg)
        print("  ✗ %s" % msg)


def eq(actual, expected, msg):
    check(actual == expected, "%s（期望 %r，实际 %r）" % (msg, expected, actual))


def read_zip(path):
    with zipfile.ZipFile(path) as zf:
        return {i.filename: zf.read(i.filename) for i in zf.infolist()}, zf.infolist()


def text_of(files, name):
    return files[name].decode("utf-8")


def assert_no_errors(issues, label):
    errs = [i["text"] for i in issues if i["level"] == "error"]
    check(not errs, "%s 自检无 error：%s" % (label, "; ".join(errs)))


def assert_xml_ok(files, label):
    bad = []
    for name, data in files.items():
        if not name.lower().endswith((".xhtml", ".html", ".opf", ".ncx", ".xml")):
            continue
        raw = data.decode("utf-8", "replace")
        raw = re.sub(r"<!DOCTYPE[^>]*>", "", raw, count=1)
        try:
            ET.fromstring(raw)
        except ET.ParseError as exc:
            bad.append("%s: %s" % (name, exc))
    check(not bad, "%s 全部 XML 结构良好：%s" % (label, "; ".join(bad[:3])))


def nav_titles(files):
    """按顺序取出 nav 目录中的标题（只取 epub:type=toc 的那个 nav）"""
    txt = text_of(files, "OEBPS/nav.xhtml")
    txt = re.sub(r"<!DOCTYPE[^>]*>", "", txt, count=1)
    root = ET.fromstring(txt)
    ns = "{http://www.w3.org/1999/xhtml}"
    epub_type = "{http://www.idpf.org/2007/ops}type"
    toc_nav = None
    for nav in root.iter(ns + "nav"):
        if "toc" in (nav.get(epub_type) or "").split():
            toc_nav = nav
            break
    if toc_nav is None:
        return []
    out = []
    for li in toc_nav.iter(ns + "li"):
        a = li.find(ns + "a")
        sp = li.find(ns + "span")
        el = a if a is not None else sp
        if el is not None:
            out.append("".join(el.itertext()).strip())
    return out


def spine_ids(text):
    return re.findall(r'<itemref[^>]*idref="([^"]+)"', text)


def ncx_titles(text):
    return re.findall(r"<text>([^<]*)</text>", text)


# ---------------------------------------------------------------------------

def test_load():
    print("[1] 载入与结构识别")
    b = E.EpubBook(os.path.join(FIX, "book3.epub"))
    eq(b.version, "3.0", "EPUB 版本")
    eq(b.nav_path, "OEBPS/nav.xhtml", "nav 路径")
    eq(b.ncx_path, "OEBPS/toc.ncx", "ncx 路径")
    c = E.count_nodes(b.toc)
    eq((c["groups"], c["docs"]), (1, 4), "目录结构：1 个大标题 + 4 个章节")
    eq(b.toc[0].kind, "group", "第一个节点是大标题")
    eq(b.toc[0].children[0].file, "OEBPS/Text/ch01.xhtml", "章节文件解析正确")
    eq(b.metadata["title"], "测试之书", "书名")

    b2 = E.EpubBook(os.path.join(FIX, "book2.epub"))
    eq(b2.version, "2.0", "EPUB2 版本")
    eq(b2.nav_path, None, "EPUB2 无 nav")
    c2 = E.count_nodes(b2.toc)
    eq((c2["groups"], c2["docs"]), (1, 4),
       "EPUB2 目录来自 ncx（卷带 content + 子项，同样认作大标题）")
    check(b2.toc[0].is_group_like and b2.toc[0].kind == "doc",
          "带链接的卷：kind 仍是 doc（链接不丢），但按大标题对待")


def test_rename(tmp):
    print("[2] 改名并同步 nav / ncx")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.rename("1.2", "第二章 迷雾（修订版）")
    out = os.path.join(tmp, "rename.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "改名")

    files, _ = read_zip(out)
    nav = text_of(files, "OEBPS/nav.xhtml")
    ncx = text_of(files, "OEBPS/toc.ncx")
    check("第二章 迷雾（修订版）" in nav, "nav 已写入新标题")
    check("第二章 迷雾（修订版）" in ncx, "ncx 已写入新标题")
    check(">第二章 迷雾<" not in nav, "nav 中旧标题已消失")
    opf = text_of(files, "OEBPS/content.opf")
    check(">测试之书<" in opf and ">测试作者<" in opf, "元数据未被改动")

    orig, _ = read_zip(os.path.join(FIX, "book3.epub"))
    for name in ("OEBPS/Text/ch01.xhtml", "OEBPS/Images/cover.png", "OEBPS/Styles/style.css"):
        check(files[name] == orig[name], "未涉及的文件保持原字节：%s" % name)
    assert_xml_ok(files, "改名后")


def test_move(tmp):
    print("[3] 移动章节（跨层级）并同步阅读顺序")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.move("1.2", "3")  # 从大标题里提到根层级第 3 位
    out = os.path.join(tmp, "move.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "移动")
    files, _ = read_zip(out)
    titles = nav_titles(files)
    eq(titles, ["第一卷 试炼", "第一章 初见", "第三章 远行", "第二章 迷雾", "第四章 归途"],
       "nav 顺序正确")
    sp = spine_ids(text_of(files, "OEBPS/content.opf"))
    eq(sp, ["vol1", "ch01", "ch03", "ch02", "ch04"],
       "spine 阅读顺序已同步（卷首页排在最前）")

    # 同层移动到本组末尾：1.1 → 1.2 之后
    s2 = E.Session(os.path.join(FIX, "book3.epub"))
    s2.move("1.1", "end:1")
    out2 = os.path.join(tmp, "move2.epub")
    s2.export(out2)
    files2, _ = read_zip(out2)
    eq(nav_titles(files2)[:3], ["第一卷 试炼", "第二章 迷雾", "第一章 初见"], "同层移动顺序正确")

    # 移到紧邻的下一格应为空操作（目标位语义是「插到现第 N 项之前」）
    s2b = E.Session(os.path.join(FIX, "book3.epub"))
    s2b.move("1.1", "1.2")
    out2b = os.path.join(tmp, "move2b.epub")
    s2b.export(out2b)
    files2b, _ = read_zip(out2b)
    eq(nav_titles(files2b)[:3], ["第一卷 试炼", "第一章 初见", "第二章 迷雾"],
       "下移一格为空操作")

    # 指定序号移动到某组内部
    s3 = E.Session(os.path.join(FIX, "book3.epub"))
    s3.move("2", "1.1")
    out3 = os.path.join(tmp, "move3.epub")
    s3.export(out3)
    files3, _ = read_zip(out3)
    eq(nav_titles(files3), ["第一卷 试炼", "第三章 远行", "第一章 初见", "第二章 迷雾", "第四章 归途"],
       "移入大标题内部顺序正确")


def test_move_many(tmp):
    print("[3b] 批量移动：多章一次挪进大标题（一次撤销）")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    msg = s.move_many(["3", "2"], "end:1")     # 故意倒着给：内部应按目录顺序还原
    eq([c.title for c in s.toc[0].children],
       ["第一章 初见", "第二章 迷雾", "第三章 远行", "第四章 归途"],
       "两章一起挪进大标题，相对顺序不变")
    eq(len(s.toc), 1, "根层级只剩大标题")
    check("2 个条目" in msg and "第一卷" in msg, "返回说明写清数量与目标（%s）" % msg)

    # 一次撤销要回到批量移动之前（不是一步一个）
    s.undo()
    eq([n.title for n in s.toc], ["第一卷 试炼", "第三章 远行", "第四章 归途"],
       "一次撤销把两章一起退回")
    s.redo()
    eq(len(s.toc[0].children), 4, "重做后两章又回到大标题下")

    out = os.path.join(tmp, "move_many.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "批量移动")
    files, _ = read_zip(out)
    eq(nav_titles(files), ["第一卷 试炼", "第一章 初见", "第二章 迷雾",
                           "第三章 远行", "第四章 归途"], "nav 与目录树一致")

    # 父子同时选中：只移父级（子的路径一移动就失效）
    s2 = E.Session(os.path.join(FIX, "book3.epub"))
    s2.move_many(["1", "1.1"], "end")
    eq([n.title for n in s2.toc], ["第三章 远行", "第四章 归途", "第一卷 试炼"],
       "父子同选时只移动父级，不会把子项漏在外面")
    eq([c.title for c in s2.toc[-1].children], ["第一章 初见", "第二章 迷雾"],
       "子项随父级一起走")

    # 不能挪进自己的内部
    s3 = E.Session(os.path.join(FIX, "book3.epub"))
    try:
        s3.move_many(["1", "2"], "end:1.1")
        check(False, "把条目挪进自己的内部应被拒绝")
    except ValueError as exc:
        check("内部" in str(exc), "拒绝挪进自己内部（%s）" % exc)
    eq(len(s3.toc), 3, "拒绝后目录原样，没有半截改动")
    check(not s3.can_undo, "校验失败不留撤销记录")

    # 目标位正好落在被移条目上：不能把自己卡死，落到容器末尾
    s4 = E.Session(os.path.join(FIX, "book3.epub"))
    s4.move_many(["2", "3"], "2")
    eq([n.title for n in s4.toc], ["第一卷 试炼", "第三章 远行", "第四章 归途"],
       "落点在被移条目上时放到末尾，不会原地打转")


def test_volume_pages(tmp):
    print("[3c] 卷首页：别让大标题吞掉第一章")
    import re as _re

    def ncx_targets(files):
        ncx = text_of(files, "OEBPS/toc.ncx")
        pairs = _re.findall(r'playOrder="(\d+)"[^>]*>\s*<navLabel><text>([^<]*)</text>'
                            r'</navLabel>\s*<content src="([^"]*)"', ncx)
        return [(p, t, s) for p, t, s in pairs]

    # book3 的「第一卷 试炼」自己没有正文，导出时必须给它一页卷首页
    s = E.Session(os.path.join(FIX, "book3.epub"))
    eq([n.title for n in s.swallowed_groups()], ["第一卷 试炼"], "识别出会被吞章的大标题")
    check(any(p["key"] == "swallow" for p in s.repair_plan()), "修复计划里列出这一项")

    out = os.path.join(tmp, "vol.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "卷首页")
    files, _ = read_zip(out)
    rows = ncx_targets(files)
    eq([r[1] for r in rows], ["第一卷 试炼", "第一章 初见", "第二章 迷雾",
                             "第三章 远行", "第四章 归途"], "第一章仍在目录里")
    check(len({r[2] for r in rows}) == len(rows), "NCX 每个条目目标互不相同（%s）"
          % [r[2] for r in rows])
    check(len({r[0] for r in rows}) == len(rows), "playOrder 不再重复")
    check(any("part" in r[2] for r in rows), "卷首页已写进 NCX")
    page = next(n for n in files if "part" in n)
    check("第一卷 试炼" in text_of(files, page), "卷首页里写着卷名")
    check(posixpath.basename(page) in text_of(files, "OEBPS/content.opf"),
          "卷首页登记进 manifest")
    # 卷标题页是「导出时按需补」的，导出本身不改动会话；再次校验仍会列出
    # 该可修项，但重新导出的产物完全合规（见下面 assertions）。
    eq([p["key"] for p in s.repair_plan()], ["swallow"],
       "导出不改动会话，卷首页按需补页仍可被列出")

    # book2 的「第一卷」与第一章共用同一页（同 file 同 anchor）也要修
    s2 = E.Session(os.path.join(FIX, "book2.epub"))
    eq([n.title for n in s2.swallowed_groups()], ["第一卷 试炼"], "共用同一页的卷也会被识别")
    out2 = os.path.join(tmp, "vol2.epub")
    s2.export(out2)
    files2, _ = read_zip(out2)
    rows2 = ncx_targets(files2)
    check(len({r[2] for r in rows2}) == len(rows2), "共用目标被拆开（%s）"
          % [r[2] for r in rows2])
    eq([r[1] for r in rows2][:2], ["第一卷 试炼", "第一章 初见"], "卷名与首章都还在")

    # 已经在正文里的章节文件不能丢：spine 里仍能看到它
    opf2 = text_of(files2, "OEBPS/content.opf")
    check(spine_ids(opf2)[0] != "ch01" and "ch01" in spine_ids(opf2),
          "首章仍在阅读顺序里（%s）" % spine_ids(opf2))


def test_set_cover(tmp):
    print("[3d] 换封面：独立动作，选完即生效")
    png = bytes.fromhex("89504e470d0a1a0a0000000d494844520000000200000002080600000072b60d24000000097048597300000ec400000ec401952b0e1b0000001449444154089963d4ab8dfecfc0c0c0c0c40005001e5b0209d83d2da60000000049454e44ae426082")

    # 原本没有封面：换完立刻能读到，且不动别的元数据
    s = E.Session(os.path.join(FIX, "book2.epub"))
    check(s.current_cover() is None, "原书没有封面")
    title0 = s.metadata().get("title")
    msg = s.set_cover(png)
    eq(msg, "已更换封面", "返回可读说明")
    cov = s.current_cover()
    check(cov is not None and cov[1] == "image/png", "换完立刻能读到新封面（%s）"
          % (cov[1] if cov else None))
    eq(len(cov[0]), len(png), "读到的就是刚选的那张图")
    eq(s.metadata().get("title"), title0, "换封面不改书名")
    check(s.dirty, "换封面后标记为未保存")
    check(s.can_undo, "换封面进撤销栈")

    out = os.path.join(tmp, "cover.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "换封面")
    files, _ = read_zip(out)
    check("第一卷 试炼" in text_of(files, "OEBPS/toc.ncx"), "目录没被换封面影响")
    opf = text_of(files, "OEBPS/content.opf")
    check('cover-image' in opf, "新封面登记为 cover-image")
    check('name="cover"' in opf, "metadata 里写了 cover 指向")
    cover_files = [n for n in files if "cover" in n.lower()]
    check(bool(cover_files), "ZIP 里确实写进了封面文件（%s）" % cover_files)
    check(any(files[n] == png for n in cover_files), "写入的字节就是选中的那张")

    # 一次撤销回到没有封面
    s.undo()
    check(s.current_cover() is None, "撤销后回到没有封面")

    # 已有同格式封面：直接覆盖原文件，不新增条目
    s2 = E.Session(os.path.join(FIX, "book3.epub"))
    old_cov = s2.current_cover()
    check(old_cov is not None and old_cov[1] == "image/png", "book3 原本有 PNG 封面")
    s2.set_cover(png)
    eq(s2.current_cover()[0], png, "覆盖后读到新字节")
    out2 = os.path.join(tmp, "cover2.epub")
    s2.export(out2)
    files2, _ = read_zip(out2)
    covers = [n for n in files2 if "cover" in n.lower()]
    eq(len(covers), 1, "同格式覆盖不会多出第二个封面文件（%s）" % covers)
    check(files2[covers[0]] == png, "覆盖的是原封面文件")

    # 非法数据：拒绝且不留撤销记录
    s3 = E.Session(os.path.join(FIX, "book3.epub"))
    try:
        s3.set_cover(b"not an image")
        check(False, "非法图片应被拒绝")
    except ValueError as exc:
        check("格式" in str(exc), "拒绝非图片数据（%s）" % exc)
    eq(s3.undo_depth, 0, "被拒绝不留撤销记录")
    check(not s3.dirty, "被拒绝不标记 dirty")


def test_book_io(tmp):
    print("[3e] 书籍 IO：mmap 打开、流式导出、原地覆盖")
    import mmap as _mmap

    p = os.path.join(FIX, "book3.epub")
    b = E.EpubBook(p)
    check(isinstance(getattr(b, "_mm", None), _mmap.mmap), "EpubBook 用 mmap 打开（不整本读进内存）")
    check(b.info()["size"] == os.path.getsize(p), "大小取自文件系统（%d）" % b.info()["size"])
    check(len(b.raw) == os.path.getsize(p), "raw 兼容属性仍返回整本字节")
    first = b.read(b.opf_path)
    b.close()
    check(b.zf is None, "close() 释放了 zip 句柄")
    # 覆盖保存的瞬间会短暂松手，此时读正文不能把界面弄崩：按需重开
    check(len(b.read(b.opf_path)) == len(first), "关闭后按需重开，仍能读到同样内容")
    b.close()
    gone = os.path.join(tmp, "gone.epub")
    shutil.copy2(p, gone)
    b2 = E.EpubBook(gone)
    b2.close()
    os.remove(gone)
    try:
        b2.read(b2.opf_path)
        check(False, "文件没了再读应当失败")
    except Exception as exc:
        check(isinstance(exc, (OSError, FileNotFoundError, AttributeError, KeyError)),
              "文件不存在时如实报错（%s）" % type(exc).__name__)
    del first

    # 导出的包结构与源一致，且 mimetype 仍是第一条 STORE
    s = E.Session(p)
    out = os.path.join(tmp, "io.epub")
    rep = s.export(out)
    files, _infos = read_zip(out)
    check(set(E.EpubBook(p).order) <= set(files), "源条目一个不少")
    eq(sorted(set(files) - set(E.EpubBook(p).order)),
       ["OEBPS/Text/part01.xhtml"], "导出只多出卷标题页")
    with zipfile.ZipFile(out) as zf:
        eq(zf.namelist()[0], "mimetype", "mimetype 仍是第一个条目")
        eq(zf.infolist()[0].compress_type, zipfile.ZIP_STORED, "mimetype 仍不压缩")
        eq(len(zf.namelist()), len(files), "条目数量与读取结果一致")

    # 原地覆盖：Windows 上映射着的文件不能直接替换，必须先松手
    p2 = os.path.join(tmp, "inplace.epub")
    shutil.copy2(p, p2)
    s2 = E.Session(p2)
    s2.rename("1", "改过的标题")
    s2.export(p2)
    reopened = E.Session(p2)
    eq(reopened.toc[0].title, "改过的标题", "原地保存后重新打开能看到改动")
    eq(s2.book.read(s2.book.opf_path)[:5], b"<?xml", "原地保存后会话仍能读文件（reopen 生效）")
    s2.export(p2)                       # 再存一次，确认可重复
    check(os.path.getsize(p2) > 0, "原地重复保存成功")
    reopened.book.close()
    s.book.close()
    s2.book.close()


def test_counts_cache(tmp):
    print("[3f] 目录统计缓存：改了才重算")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    c1 = s.counts()
    eq((c1["groups"], c1["docs"], c1["total"]), (1, 4, 5), "首次统计正确")
    eq(s.counts(), c1, "连续取用结果一致（统计不再缓存，永远按当前目录算）")
    s.rename("1", "改个名")
    eq(s.counts()["total"], 5, "改名不影响统计")
    s.add_group("新卷", "end")
    eq(s.counts()["total"], 6, "新增分组后统计更新")
    s.undo()
    eq(s.counts()["total"], 5, "撤销后统计回退")
    s.delete("2", physical=False)
    eq(s.counts()["total"], 4, "删除后统计减少")


def test_delete(tmp):
    print("[4] 删除章节（含物理删文件）")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.delete("1.1")
    out = os.path.join(tmp, "delete.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "删除")
    files, infos = read_zip(out)
    check("OEBPS/Text/ch01.xhtml" not in files, "被删章节文件已从 ZIP 移除")
    opf = text_of(files, "OEBPS/content.opf")
    check('id="ch01"' not in opf, "manifest 中已移除")
    check("ch01" not in spine_ids(opf), "spine 中已移除")
    check("第一章 初见" not in text_of(files, "OEBPS/nav.xhtml"), "nav 中已移除")
    check("第一章 初见" not in text_of(files, "OEBPS/toc.ncx"), "ncx 中已移除")
    check(infos[0].filename == "mimetype" and infos[0].compress_type == 0, "mimetype 仍为第一个且未压缩")

    # 只移出目录、保留文件
    s2 = E.Session(os.path.join(FIX, "book3.epub"))
    s2.delete("3", physical=False)  # 第四章
    out2 = os.path.join(tmp, "delete-soft.epub")
    s2.export(out2)
    files2, _ = read_zip(out2)
    check("OEBPS/Text/ch04.xhtml" in files2, "软删除保留正文文件")


def test_group(tmp):
    print("[5] 大标题增删")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.add_group("第二卷 归途", "end")
    s.move("3", "4.1")   # 把第四章移进末尾的新大标题
    out = os.path.join(tmp, "group.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "分组")
    files, _ = read_zip(out)
    eq(nav_titles(files), ["第一卷 试炼", "第一章 初见", "第二章 迷雾", "第三章 远行",
                           "第二卷 归途", "第四章 归途"], "新增大标题并收纳章节")
    nav_xml = text_of(files, "OEBPS/nav.xhtml")
    check('<a href="Text/part' in nav_xml and ">第二卷 归途</a>" in nav_xml,
          "大标题在 nav 中指向自己的卷首页（可点，不再是被吞掉的 span）")
    ncx = text_of(files, "OEBPS/toc.ncx")
    check("第二卷 归途" in ncx, "大标题写入 ncx")

    # 删除大标题并提升子项
    s2 = E.Session(os.path.join(FIX, "book3.epub"))
    s2.delete("1", mode="promote", physical=False)
    out2 = os.path.join(tmp, "ungroup.epub")
    s2.export(out2)
    files2, _ = read_zip(out2)
    eq(nav_titles(files2), ["第一章 初见", "第二章 迷雾", "第三章 远行", "第四章 归途"],
       "删除大标题后子项提升")

    # 连续条目打包成组
    s3 = E.Session(os.path.join(FIX, "book3.epub"))
    s3.wrap_group(["2", "3"], "后半部分")
    out3 = os.path.join(tmp, "wrap.epub")
    s3.export(out3)
    files3, _ = read_zip(out3)
    check("后半部分" in nav_titles(files3), "打包分组成功")
    eq(nav_titles(files3)[-1], "第四章 归途", "分组后仍保留后续章节")


def test_append_txt(tmp):
    print("[6] TXT 追加为新章节")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    info = s.append_txt(os.path.join(FIX, "sample_utf8.txt"))
    eq(info["encoding"], "utf-8-sig", "识别 UTF-8 BOM")
    eq((info["groups"], info["chapters"]), (2, 5), "识别 2 个大标题 + 5 个章节（含序章）")

    out = os.path.join(tmp, "append.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "追加 TXT")

    files, infos = read_zip(out)
    titles = nav_titles(files)
    eq(titles, ["第一卷 试炼", "第一章 初见", "第二章 迷雾", "第三章 远行", "第四章 归途",
                "序章", "第一卷\u3000山中来客", "第一章\u3000投宿", "第二章\u3000夜话",
                "第二卷\u3000雾散之后", "第三章\u3000远行", "第四章\u3000归途"], "目录追加顺序正确")

    opf = text_of(files, "OEBPS/content.opf")
    sp_ids = spine_ids(opf)
    eq([i for i in sp_ids if i.startswith("txt-")],
       ["txt-001", "txt-002", "txt-003", "txt-004", "txt-005"], "spine 里新章节顺序正确")
    check(sp_ids[-1] == "txt-005", "最后一章落在 spine 末尾（%s）" % sp_ids[-1])
    vol_ids = [i for i in sp_ids if i.startswith("vol")]
    check(vol_ids and sp_ids.index(vol_ids[0]) < sp_ids.index("ch01"),
          "卷首页排在首个子项之前")
    eq(len(re.findall(r'<item id="txt-00\d"', opf)), 5, "manifest 新增 5 项")
    for name in ("OEBPS/Text/txt-001.xhtml", "OEBPS/Text/txt-005.xhtml"):
        check(name in files, "生成文件存在：%s" % name)
    check("txt-001.xhtml" in text_of(files, "OEBPS/nav.xhtml"), "nav 指向新文件")

    body = text_of(files, "OEBPS/Text/txt-002.xhtml")
    check("&lt;script&gt;alert(1)&lt;/script&gt;" in body, "HTML 特殊字符已转义")
    check("A &amp; B &lt; C &gt; D" in body, "& < > 正确转义")
    check("<h1>第一章　投宿</h1>" in body, "章节标题保留")
    check('href="../Styles/style.css"' in body, "继承书内样式表")
    assert_xml_ok(files, "追加后")

    # 原有章节字节不变
    orig, _ = read_zip(os.path.join(FIX, "book3.epub"))
    for name in ("OEBPS/Text/ch01.xhtml", "OEBPS/Images/cover.png"):
        check(files[name] == orig[name], "原章节未被改写：%s" % name)
    check(">测试之书<" in opf and ">测试作者<" in opf and "示例出版社" in opf, "元数据保持不变")

    # 撤销后不应残留
    s.undo()
    out_undo = os.path.join(tmp, "append-undo.epub")
    s.export(out_undo)
    files_u, _ = read_zip(out_undo)
    check(not any(n.startswith("OEBPS/Text/txt-") for n in files_u), "撤销后新增文件不残留")


def test_append_group(tmp):
    print("[7] TXT 挂到指定大标题 / 指定位置")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    info = s.append_txt(os.path.join(FIX, "sample_gbk.txt"), group_title="新增：外传", at="end")
    eq(info["encoding"], "gb18030", "GBK 文本被正确识别")
    eq(info["chapters"], 3, "识别 3 个章节")
    out = os.path.join(tmp, "append-group.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "TXT 分组追加")
    files, _ = read_zip(out)
    titles = nav_titles(files)
    eq(titles[-4], "新增：外传", "新增大标题")
    eq(titles[-3:], ["楔子", "第一章 初到", "第二章 旧识"], "新章节位于大标题下")

    # 插到第 1 位
    s2 = E.Session(os.path.join(FIX, "book3.epub"))
    s2.append_txt(os.path.join(FIX, "sample_gbk.txt"), at="1")
    out2 = os.path.join(tmp, "append-front.epub")
    s2.export(out2)
    files2, _ = read_zip(out2)
    eq(nav_titles(files2)[0], "楔子", "支持插入到目录首位")


def test_append_epub2(tmp):
    print("[8] EPUB2 追加")
    s = E.Session(os.path.join(FIX, "book2.epub"))
    s.append_txt(os.path.join(FIX, "sample_gbk.txt"))
    out = os.path.join(tmp, "book2-append.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "EPUB2 追加")
    files, _ = read_zip(out)
    check("OEBPS/nav.xhtml" not in files, "EPUB2 不会被塞入 nav.xhtml")
    ncx = text_of(files, "OEBPS/toc.ncx")
    check("第一章 初到" in ncx, "新章节写入 ncx")
    opf = text_of(files, "OEBPS/content.opf")
    check('toc="ncx"' in opf, "spine 仍保留 toc 指向 ncx")
    eq(spine_ids(opf)[-3:], ["txt-001", "txt-002", "txt-003"], "EPUB2 spine 追加")
    check("<guide>" in opf or "<guide" in opf, "guide 保留")


def test_split_modes(tmp):
    print("[9] 切分策略")
    # 无标题 → 按长度兜底
    s = E.Session(os.path.join(FIX, "book3.epub"))
    info = s.append_txt(os.path.join(FIX, "noheading.txt"), size=800)
    check(info["chapters"] >= 2, "无标题时按长度切分为多章（实际 %d）" % info["chapters"])
    check(info["split_rule"] == "size", "标记为 size 规则")

    chapters, _ = txtconv.split_chapters(
        open(os.path.join(FIX, "noheading.txt"), encoding="utf-8").read(), "无名", mode="size", size=800)
    check(len(chapters) >= 2, "size=800 时切出更多章节（实际 %d）" % len(chapters))

    chapters2, _ = txtconv.split_chapters(
        open(os.path.join(FIX, "sample_utf8.txt"), encoding="utf-8-sig").read(), "样本", mode="heading")
    eq([c.title for c in chapters2],
       ["序章", "第一卷　山中来客", "第一章　投宿", "第二章　夜话",
        "第二卷　雾散之后", "第三章　远行", "第四章　归途"], "标题识别完整")
    eq([c.level for c in chapters2], [2, 1, 2, 2, 1, 2, 2], "卷/章层级识别正确")

    # 段落模式
    text = "第一段\n第二段\n\n第三段"
    ch_line, _ = txtconv.split_chapters(text, "x", mode="none", para_mode="line")
    eq(ch_line[0].paragraphs, ["第一段", "第二段", "第三段"], "line 模式每行一段")
    ch_blank, _ = txtconv.split_chapters(text, "x", mode="none", para_mode="blank")
    eq(ch_blank[0].paragraphs, ["第一段第二段", "第三段"], "blank 模式按空行分段")


def test_errors(tmp):
    print("[10] 错误提示")
    def expect_error(fn, keyword, label):
        try:
            fn()
        except Exception as exc:
            check(keyword in str(exc), "%s 提示明确（实际：%s）" % (label, exc))
        else:
            check(False, "%s 未抛出错误" % label)

    expect_error(lambda: E.EpubBook(os.path.join(FIX, "empty.txt")), "不是有效的 EPUB", "空文件当 EPUB")
    expect_error(lambda: open(os.path.join(FIX, "broken.epub"), "rb").read() and
                 E.EpubBook(os.path.join(FIX, "broken.epub")), "不是有效的 EPUB", "损坏的 EPUB")

    s = E.Session(os.path.join(FIX, "book3.epub"))
    expect_error(lambda: s.append_txt(os.path.join(FIX, "empty.txt")), "为空", "空 TXT")
    expect_error(lambda: s.append_txt(os.path.join(FIX, "blank.txt")), "为空", "全空白 TXT")
    expect_error(lambda: s.append_txt(os.path.join(FIX, "missing.txt")), "不存在", "TXT 不存在")
    expect_error(lambda: s.rename("9.9", "x"), "超出范围", "非法路径")
    expect_error(lambda: s.delete("1"), "大标题", "删除非空大标题需指定方式")
    eq(s.dirty, False, "失败的操作不产生脏状态")


def test_validation_and_meta(tmp):
    print("[11] 自检与元数据")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.rename("2", "第三章 远行（改）")
    s.append_txt(os.path.join(FIX, "sample_gbk.txt"))
    out = os.path.join(tmp, "final.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "综合编辑")

    files, infos = read_zip(out)
    opf = text_of(files, "OEBPS/content.opf")
    check("2020-01-01T00:00:00Z" not in opf, "dcterms:modified 已刷新")
    check(re.search(r"<meta property=\"dcterms:modified\">\d{4}-\d\d-\d\dT", opf) is not None,
          "新时间戳格式正确")
    check("urn:uuid:11111111-2222-3333-4444-555555555555" in opf, "identifier 未变")
    check(opf.count("<dc:title>测试之书</dc:title>") == 1, "书名未重复/未变")

    # 每个条目名唯一、无空文件
    names = [i.filename for i in infos]
    eq(len(names), len(set(names)), "ZIP 内文件名无重复")
    check(all(i.file_size > 0 for i in infos), "无空文件")

    # 用自检复核
    issues = E.validate_bytes(open(out, "rb").read())
    assert_no_errors(issues, "重新校验")


def test_calibre(tmp):
    print("[12] Calibre 风格多目录 / 锚点")
    b = E.EpubBook(os.path.join(FIX, "calibre.epub"))
    eq(b.nav_path, "EPUB/text/nav.xhtml", "nav 位于 text 子目录")
    eq(b.ncx_path, "EPUB/toc.ncx", "ncx 位于 OPF 同级")
    eq(b.toc[0].children[0].anchor, "sig1", "锚点被解析")
    eq(b.toc[0].children[0].file, "EPUB/text/chapter0001.xhtml", "跨目录 href 解析正确")

    s = E.Session(os.path.join(FIX, "calibre.epub"))
    info = s.append_txt(os.path.join(FIX, "sample_gbk.txt"))
    eq(info["files"][0].split("/")[0:2], ["EPUB", "text"], "新章节写入正文目录")
    s.rename("2", "第二话 途中（改）")
    out = os.path.join(tmp, "calibre.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "Calibre 追加")

    files, _ = read_zip(out)
    body = text_of(files, "EPUB/text/txt-001.xhtml")
    check('href="../styles/style0001.css"' in body, "样式表相对路径正确")
    nav = text_of(files, "EPUB/text/nav.xhtml")
    check("chapter0002.xhtml" in nav, "原有相对链接写法保持")
    check("#sig1" in nav, "锚点链接保持")
    eq(nav_titles_cal(files)[-1], "第二章 旧识", "新章节追加在末尾")
    assert_xml_ok(files, "Calibre 追加后")

    # 删除被 page-list 引用的章节，应同步清理非 toc 导航
    # （带锚点子项的条目要显式选 mode：cascade = 连子项一起删，等价于旧行为）
    s2 = E.Session(os.path.join(FIX, "calibre.epub"))
    s2.delete("1", mode="cascade")
    out2 = os.path.join(tmp, "calibre-del.epub")
    rep2 = s2.export(out2)
    assert_no_errors(rep2["issues"], "Calibre 删除")
    files2, _ = read_zip(out2)
    nav2 = text_of(files2, "EPUB/text/nav.xhtml")
    check("chapter0001.xhtml" not in nav2, "已删除章节的 nav 条目被清除")
    check("chapter0001.xhtml" not in text_of(files2, "EPUB/toc.ncx"), "ncx 条目被清除")
    check("EPUB/text/chapter0001.xhtml" not in files2, "文件被删除")
    check('id="c1"' not in text_of(files2, "EPUB/content.opf"), "manifest 条目被删除")
    assert_xml_ok(files2, "Calibre 删除后")


def nav_titles_cal(files):
    txt = text_of(files, "EPUB/text/nav.xhtml")
    txt = re.sub(r"<!DOCTYPE[^>]*>", "", txt, count=1)
    root = ET.fromstring(txt)
    ns = "{http://www.w3.org/1999/xhtml}"
    epub_type = "{http://www.idpf.org/2007/ops}type"
    for nav in root.iter(ns + "nav"):
        if "toc" in (nav.get(epub_type) or "").split():
            out = []
            for li in nav.iter(ns + "li"):
                a = li.find(ns + "a")
                sp = li.find(ns + "span")
                el = a if a is not None else sp
                if el is not None:
                    out.append("".join(el.itertext()).strip())
            return out
    return []


def test_merge(tmp):
    print("[13] EPUB 合并")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    info = s.merge_epubs([os.path.join(FIX, "book2.epub"), os.path.join(FIX, "calibre.epub")])
    eq(len(info["books"]), 2, "合并两本书")
    eq((info["chapters"], info["groups"]), (8, 2),
       "合并后新增 8 个章节 + 2 个大标题（带链接的卷算大标题）")
    check(all(b["dir"].startswith("OEBPS/merged/") for b in info["books"]), "资源隔离到 OPF 目录内")

    out = os.path.join(tmp, "merged.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "合并")
    files, infos = read_zip(out)

    names = [i.filename for i in infos]
    eq(len(names), len(set(names)), "合并后无路径冲突")
    for name in ("OEBPS/merged/b1/Text/ch01.xhtml", "OEBPS/merged/b1/Styles/style.css",
                 "OEBPS/merged/b2/text/chapter0001.xhtml", "OEBPS/merged/b2/styles/style0001.css"):
        check(name in files, "隔离后的资源存在：%s" % name)

    titles = nav_titles(files)
    check("EPUB2 测试书" in titles and "Calibre 样本" in titles, "每本书生成一个大标题")
    check(titles.index("Calibre 样本") > titles.index("EPUB2 测试书"), "按传入顺序排列")
    eq(titles[-1], "第三话 终点", "最后一章来自第二本并入书")

    opf = text_of(files, "OEBPS/content.opf")
    ids = re.findall(r'<item id="([^"]+)"', opf)
    eq(len(ids), len(set(ids)), "manifest id 唯一")
    eq(spine_ids(opf)[-3:], ["b2-c1", "b2-c2", "b2-c3"], "spine 追加 Calibre 章节")
    check("b1-ch03" in spine_ids(opf), "spine 包含第一本并入书")

    # 原书章节与元数据不动
    orig, _ = read_zip(os.path.join(FIX, "book3.epub"))
    for name in ("OEBPS/Text/ch01.xhtml", "OEBPS/Images/cover.png"):
        check(files[name] == orig[name], "主书资源未被改写：%s" % name)
    check(">测试之书<" in opf and ">测试作者<" in opf, "主书元数据保持不变")

    # 并入书的正文仍能正确引用自己的样式表
    body = text_of(files, "OEBPS/merged/b1/Text/ch01.xhtml")
    check('href="../Styles/style.css"' in body, "并入书正文相对链接保持原样")
    check("OEBPS/merged/b1/Styles/style.css" in files, "对应样式表就位")
    assert_xml_ok(files, "合并后")

    # 不包大标题
    s2 = E.Session(os.path.join(FIX, "book3.epub"))
    s2.merge_epubs([os.path.join(FIX, "book2.epub")], group_each=False)
    out2 = os.path.join(tmp, "merged-flat.epub")
    s2.export(out2)
    files2, _ = read_zip(out2)
    eq(nav_titles(files2)[-1], "第四章 归途", "平铺模式下末章为并入书最后一章")
    check("EPUB2 测试书" not in nav_titles(files2), "平铺模式不生成书名大标题")

    # 合并进 EPUB2 主书
    s3 = E.Session(os.path.join(FIX, "book2.epub"))
    s3.merge_epubs([os.path.join(FIX, "calibre.epub")])
    out3 = os.path.join(tmp, "merged-into-epub2.epub")
    rep3 = s3.export(out3)
    assert_no_errors(rep3["issues"], "合并进 EPUB2")
    files3, _ = read_zip(out3)
    check("OEBPS/nav.xhtml" not in files3, "EPUB2 主书不生成 nav")
    check("第一话 起点" in text_of(files3, "OEBPS/toc.ncx"), "并入内容写入 NCX")

    # 撤销
    s3.undo()
    out4 = os.path.join(tmp, "merged-undo.epub")
    s3.export(out4)
    files4, _ = read_zip(out4)
    check(not any("/merged/" in n for n in files4), "撤销后不残留合并资源")


def test_merge_errors(tmp):
    print("[14] 合并错误处理")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    try:
        s.merge_epubs([os.path.join(FIX, "book3.epub")])
    except Exception as exc:
        check("自己" in str(exc), "拒绝合并自身（%s）" % exc)
    else:
        check(False, "合并自身未报错")

    try:
        s.merge_epubs([os.path.join(FIX, "broken.epub")])
    except Exception as exc:
        check("不是有效的 EPUB" in str(exc), "损坏文件提示明确（%s）" % exc)
    else:
        check(False, "损坏文件未报错")

    try:
        s.merge_epubs([os.path.join(FIX, "empty.txt")])
    except Exception as exc:
        check("不是有效的 EPUB" in str(exc), "非 EPUB 提示明确")
    else:
        check(False, "非 EPUB 未报错")


def test_docx_parse(tmp):
    print("[15] DOCX 解析与渲染")
    d = DX.read_docx(os.path.join(FIX, "sample.docx"))
    eq(d.title, "DOCX 测试文稿", "读取 docProps 标题")
    eq(d.author, "文档作者", "读取作者")
    eq(len(d.chapters), 2, "按一级标题切出 2 章")
    eq(d.chapters[0].title, "第一章　来自 Word", "章节标题（保留全角空格）")
    eq(len(d.media), 1, "抽出 1 张图片")

    html = DX.render_blocks(d.chapters[0], lambda m: "../Images/a.png")
    check("<strong>加粗</strong>" in html, "加粗保留")
    check("<em>斜体</em>" in html, "斜体保留")
    check("A &amp; B &lt; C" in html, "特殊字符转义")
    check("<ul><li>" in html and "<ul><li>嵌套子项" in html, "列表与嵌套层级")
    check("<table class=\"docx-table\">" in html and "<th>项目</th>" in html, "表格渲染")
    check('src="../Images/a.png"' in html, "图片路径正确")
    check("width:200px" in html, "图片按 wp:extent 计算宽度")

    html2 = DX.render_blocks(d.chapters[1], lambda m: "")
    check("<h2>2.1　一个小节</h2>" in html2, "二级标题降为 h2")

    plain = DX.read_docx(os.path.join(FIX, "plain.docx"))
    eq(len(plain.chapters), 1, "无标题文档兜底为单章")
    eq(plain.chapters[0].title, "DOCX 测试文稿", "兜底章节用文档标题")

    # rels 的 Target 可能是包内绝对路径（"/word/media/image1.png"）。
    # 直接 posixpath.join("word", target) 会得到 "/word/…"（前导斜杠被当根），
    # 既查不到条目也无法当包内路径用，图片会整张丢掉。
    absdoc = os.path.join(tmp, "abs-target.docx")
    with zipfile.ZipFile(os.path.join(FIX, "sample.docx")) as zin, \
            zipfile.ZipFile(absdoc, "w", zipfile.ZIP_DEFLATED) as zout:
        for it in zin.infolist():
            data = zin.read(it.filename)
            if it.filename == "word/_rels/document.xml.rels":
                data = data.decode("utf-8").replace(
                    'Target="media/', 'Target="/word/media/').encode("utf-8")
            zout.writestr(it, data)
    dabs = DX.read_docx(absdoc)
    eq(len(dabs.media), 1, "包内绝对路径的图片 Target 也能解析")
    check(all(not p.startswith("/") for p in dabs.media),
          "解析后的媒体路径不带前导斜杠（%r）" % list(dabs.media))


def test_docx_append(tmp):
    print("[16] DOCX 追加到既有 EPUB")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    info = s.append_docx(os.path.join(FIX, "sample.docx"), group_title="Word 附录")
    eq(info["chapters"], 2, "追加 2 章")
    eq(info["images"], 1, "追加 1 张图片")

    out = os.path.join(tmp, "docx-append.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "DOCX 追加")
    files, _ = read_zip(out)

    check("OEBPS/Text/docx-001.xhtml" in files, "章节文件写入正文目录")
    check("OEBPS/Text/media/docx-001-image1.png" in files, "图片写入 media 目录")
    titles = nav_titles(files)
    check("Word 附录" in titles, "生成大标题")
    eq(titles[-1], "第二章　表格与图片", "目录末尾是 DOCX 最后一章")
    opf = text_of(files, "OEBPS/content.opf")
    check('media-type="image/png"' in opf, "图片进入 manifest")
    eq(spine_ids(opf)[-2:], ["docx-001", "docx-002"], "spine 追加 DOCX 章节")

    body = text_of(files, "OEBPS/Text/docx-001.xhtml")
    check("<strong>加粗</strong>" in body, "正文保留加粗")
    check('src="media/docx-001-image1.png"' in body, "图片相对路径正确")
    orig, _ = read_zip(os.path.join(FIX, "book3.epub"))
    check(files["OEBPS/Text/ch01.xhtml"] == orig["OEBPS/Text/ch01.xhtml"], "原章节未被改写")
    assert_xml_ok(files, "DOCX 追加后")

    s.undo()
    out2 = os.path.join(tmp, "docx-append-undo.epub")
    s.export(out2)
    files2, _ = read_zip(out2)
    check(not any("docx-00" in n for n in files2), "撤销后不残留 DOCX 资源")


def test_docx_to_epub(tmp):
    print("[17] DOCX 转新 EPUB")
    out = os.path.join(tmp, "from-docx.epub")
    rep = E.docx_to_epub(os.path.join(FIX, "sample.docx"), out, title="手稿测试")
    eq(rep["title"], "手稿测试", "书名可覆盖")
    eq(rep["chapters"], 2, "生成 2 章")
    eq(rep["images"], 1, "生成 1 张图片")
    assert_no_errors(rep["issues"], "DOCX 转 EPUB")

    files, infos = read_zip(out)
    for name in ("mimetype", "META-INF/container.xml", "OEBPS/content.opf",
                 "OEBPS/nav.xhtml", "OEBPS/toc.ncx", "OEBPS/Styles/style.css",
                 "OEBPS/Text/chapter001.xhtml", "OEBPS/Images/docx-001.png"):
        check(name in files, "生成 %s" % name)
    eq(infos[0].filename, "mimetype", "mimetype 在首位")
    eq(infos[0].compress_type, 0, "mimetype 未压缩")
    opf = text_of(files, "OEBPS/content.opf")
    check('version="3.0"' in opf and "<dc:title>手稿测试</dc:title>" in opf, "OPF 元数据正确")
    eq(nav_titles(files), ["第一章　来自 Word", "第二章　表格与图片"], "nav 章节顺序正确")
    assert_xml_ok(files, "DOCX 转 EPUB")

    out2 = os.path.join(tmp, "from-plain.epub")
    rep2 = E.docx_to_epub(os.path.join(FIX, "plain.docx"), out2)
    eq(rep2["chapters"], 1, "无标题 DOCX 生成单章")
    assert_no_errors(rep2["issues"], "无标题 DOCX 转 EPUB")


def test_docx_errors(tmp):
    print("[18] DOCX 错误处理")
    import docxconv as DX2

    def expect(fn, keyword, label):
        try:
            fn()
        except Exception as exc:
            check(keyword in str(exc), "%s 提示明确（%s）" % (label, exc))
        else:
            check(False, "%s 未抛出错误" % label)

    expect(lambda: DX2.read_docx(os.path.join(FIX, "broken.docx")),
           "不是有效的 DOCX", "损坏的 DOCX")
    expect(lambda: DX2.read_docx(os.path.join(FIX, "empty.docx")), "为空", "空 DOCX")
    expect(lambda: DX2.read_docx(os.path.join(FIX, "nodoc.docx")),
           "缺少 word/document.xml", "缺 document.xml")
    expect(lambda: DX2.read_docx(os.path.join(FIX, "sample_utf8.txt")), "DOCX", "TXT 当 DOCX")
    expect(lambda: DX2.read_docx(os.path.join(FIX, "nope.docx")), "不存在", "文件不存在")


def test_repair(tmp):
    print("[19] 校验后修复")
    s = E.Session(os.path.join(FIX, "dirty.epub"))
    plan = s.repair_plan()
    keys = {p["key"] for p in plan}
    check({"dead", "manifest", "spine", "uid"} <= keys,
          "修复计划识别出目录悬空/清单缺失/顺序无效/标识错误（%s）" % sorted(keys))
    eq(len(s.toc), 4, "原目录含 1 个指向缺失文件的条目")

    # 不清理时导出：应该能被自检发现
    bad = os.path.join(tmp, "dirty-bad.epub")
    rep_bad = s.export(bad, prune_broken=False)
    check(any(i["level"] == "error" for i in rep_bad["issues"]),
          "未修复时自检报错")

    # 修复目录层
    logs = s.repair()
    check(any("移除 1 个" in x for x in logs), "修复移除了悬空目录条目")
    eq(len(s.toc), 3, "悬空条目已从目录移除")
    s.undo()
    eq(len(s.toc), 4, "修复可撤销")
    s.repair()

    good = os.path.join(tmp, "dirty-fixed.epub")
    rep = s.export(good)
    assert_no_errors(rep["issues"], "修复后导出")
    # 清单 / spine / 唯一标识已在 repair() 里就地修好，导出无需再修剪
    eq(rep["pruned_manifest"], 0, "清单清理已在修复时完成")
    eq(rep["pruned_spine"], 0, "spine 清理已在修复时完成")
    check(rep["fixed_uid"] is False, "唯一标识已在修复时修正")

    files, _ = read_zip(good)
    opf = text_of(files, "OEBPS/content.opf")
    check('id="ghost"' not in opf, "失效清单条目已从 OPF 移除")
    check('idref="nope-ref"' not in opf, "无效 spine 引用已移除")
    check('unique-identifier="bookid"' in opf, "唯一标识已指向存在的 identifier")
    assert_xml_ok(files, "修复后")

    # 空大标题
    s2 = E.Session(os.path.join(FIX, "book3.epub"))
    s2.add_group("空组", "end")
    check(any(p["key"] == "empty" for p in s2.repair_plan()), "能识别空大标题")
    s2.repair()
    check(not any(n.kind == "group" and not n.children for n in s2.toc), "空大标题已移除")


def test_txt_to_epub(tmp):
    print("[20] TXT 转新 EPUB")
    out = os.path.join(tmp, "txt-book.epub")
    rep = E.txt_to_epub(os.path.join(FIX, "sample_utf8.txt"), out, title="TXT 转书")
    eq(rep["title"], "TXT 转书", "书名可覆盖")
    eq(rep["chapters"], 5, "按标题切出 5 章")
    eq(rep.get("groups"), 2, "卷标题生成 2 个大标题")
    assert_no_errors(rep["issues"], "TXT 转 EPUB")

    files, infos = read_zip(out)
    for name in ("OEBPS/content.opf", "OEBPS/nav.xhtml", "OEBPS/toc.ncx",
                 "OEBPS/Text/chapter001.xhtml"):
        check(name in files, "生成 %s" % name)
    eq(infos[0].filename, "mimetype", "mimetype 在首位")
    nav = text_of(files, "OEBPS/nav.xhtml")
    check("<span>第一卷　山中来客</span>" in nav, "卷作为无链接分组")
    body = text_of(files, "OEBPS/Text/chapter001.xhtml")
    check("<h1>序章</h1>" in body, "首章标题写入 h1")
    check("风从北边来" in body, "正文写入")
    assert_xml_ok(files, "TXT 转 EPUB")

    # 无标题文本：按长度兜底
    out2 = os.path.join(tmp, "txt-size.epub")
    rep2 = E.txt_to_epub(os.path.join(FIX, "noheading.txt"), out2, size=800)
    check(rep2["chapters"] >= 2, "无标题时按字数切分（%d 章）" % rep2["chapters"])
    assert_no_errors(rep2["issues"], "无标题 TXT 转 EPUB")

    # 空文件
    try:
        E.txt_to_epub(os.path.join(FIX, "empty.txt"), os.path.join(tmp, "x.epub"))
    except Exception as exc:
        check("为空" in str(exc) or "没有可用的正文" in str(exc),
              "空 TXT 明确报错（%s）" % exc)
    else:
        check(False, "空 TXT 未报错")


def test_ncx_duplicate_target(tmp):
    print("[21] NCX 同一目标重复出现")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.toc.append(E.Node("doc", "重出的一章", "OEBPS/Text/ch01.xhtml", "", ""))
    rep = s.export(os.path.join(tmp, "dup.epub"))
    assert_no_errors(rep["issues"], "同一目标重复时不应误报")
    files, _ = read_zip(os.path.join(tmp, "dup.epub"))
    orders = [int(x) for x in re.findall(r'playOrder="(\d+)"', text_of(files, "OEBPS/toc.ncx"))]
    check(orders and sorted(set(orders)) == list(range(1, max(orders) + 1)),
          "playOrder 取值连续（允许回跳）：%s" % orders)
    check(orders != sorted(orders), "重复目标确实复用了较早的 playOrder")


def test_numbering(tmp):
    print("[22] 章节编号：缺号与重排")
    # 中文数字与阿拉伯数字互转
    eq(E.cn_to_int("十一"), 11, "中文数字 十一 → 11")
    eq(E.cn_to_int("一百零三"), 103, "中文数字 一百零三 → 103")
    eq(E.int_to_cn(21), "二十一", "21 → 二十一")
    eq(E.int_to_cn(100), "一百", "100 → 一百")

    # 缺号检测
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.delete("1.2", physical=False)          # 删掉第二章
    plan = s.numbering_plan()
    eq(plan["groups"][0]["numbers"], [1, 3, 4], "识别出编号序列 1,3,4")
    eq(plan["groups"][0]["gaps"][0]["missing"], [2], "缺号判定为第 2 章")
    check(plan["has_gap"], "标记为存在缺号")

    # 重排（只改已有编号）
    changes = s.renumber()
    eq([c["new"] for c in changes], ["第二章 远行", "第三章 归途"], "按顺序重排已有编号")
    s.undo()
    eq([n.title for n in s.toc if n.kind == "doc"], ["第三章 远行", "第四章 归途"],
       "重排可撤销（恢复原编号）")

    # 补号 + 特殊章节跳过
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.toc[0].children.insert(0, E.Node("doc", "序章 引子", "OEBPS/Text/ch01.xhtml", "", ""))
    s.toc[0].children.insert(2, E.Node("doc", "雾中独行", "OEBPS/Text/ch02.xhtml", "", ""))
    plan = s.numbering_plan(add_missing=True)
    texts = [c["new"] for c in plan["changes"]]
    check("第二章 雾中独行" in texts, "无编号章节被补上编号")
    check(not any("序章" in t and t.startswith("第") for t in texts), "序章不参与编号")
    eq(plan["groups"][0]["special"], ["序章 引子"], "识别出特殊章节")
    s.renumber(add_missing=True)
    eq(s.toc[0].children[0].title, "序章 引子", "特殊章节标题保持不变")
    eq(s.toc[0].children[2].title, "第二章 雾中独行", "补号位置正确")
    eq(s.toc[0].children[1].title, "第一章 初见", "原文编号与标题内容保持不变")

    # 范围限定：只看某个大标题
    s = E.Session(os.path.join(FIX, "book3.epub"))
    scoped = s.numbering_plan("1")
    eq(scoped["scope"], "大标题《第一卷 试炼》", "范围标签为指定大标题")
    eq(scoped["total_docs"], 2, "只统计该大标题下的章节")
    eq(len(s.numbering_plan("all")["groups"][0]["items"]), 4, "整本书统计全部章节")

    # 阿拉伯数字风格
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.rename("1.1", "第1章 初见")
    s.rename("1.2", "第2章 迷雾")
    plan = s.numbering_plan(style={"kind": "digit", "unit": "章"})
    eq(plan["style_label"], "第X章（阿拉伯数字）", "可指定编号风格")


def test_upgrade(tmp):
    print("[23] EPUB2 → EPUB3 升级")
    s = E.Session(os.path.join(FIX, "book2.epub"))
    check(s.can_upgrade, "EPUB2 标记为可升级")
    plan = s.upgrade_plan()
    check(plan["needed"] and plan["to"] == "3.0", "升级计划指向 3.0")
    check(any("nav.xhtml" in i for i in plan["items"]), "计划里包含新建 nav")

    out = os.path.join(tmp, "upgraded.epub")
    rep = s.upgrade_to_epub3(out)
    assert_no_errors(rep["issues"], "升级后自检")
    check(rep["upgraded"] is True, "报告标记为已升级")
    eq(rep["version_to"], "3.0", "报告目标版本 3.0")
    check(rep["upgraded_docs"] >= 1, "改写正文文档头（%d 篇）" % rep["upgraded_docs"])

    files, _ = read_zip(out)
    opf = text_of(files, "OEBPS/content.opf")
    check('version="3.0"' in opf, "OPF 版本写成 3.0")
    check("properties=\"nav\"" in opf, "manifest 里有 nav")
    check("dcterms:modified" in opf, "补了 dcterms:modified")
    check("OEBPS/nav.xhtml" in files, "生成了 nav.xhtml")
    check("OEBPS/toc.ncx" in files, "保留 NCX 兼容旧阅读器")
    doctype = text_of(files, "OEBPS/Text/ch01.xhtml").split("\n")[1]
    check("<!DOCTYPE html>" in doctype, "正文文档头改为 HTML5（%s）" % doctype.strip()[:20])

    # EPUB3 书不需要升级
    s3 = E.Session(os.path.join(FIX, "book3.epub"))
    check(not s3.can_upgrade, "EPUB3 不标记为可升级")
    check(not s3.upgrade_plan()["needed"], "EPUB3 升级计划为空")


def test_split_rules(tmp):
    print("[24] 自定义分章规则")
    text = ("序章\n正文0\n第一卷 风起\n第一章 初见\n正文a\n第二章 迷雾\n正文b\n"
            "　第三章 缩进\n正文c\nChapter 4 The End\n正文d")

    # 简易规则（不含内置写法）
    r = txtconv.SplitRules(mode="simple", prefix="第", numerals="any", unit="章", builtin=False)
    ch, _ = txtconv.split_chapters(text, "x", rules=r)
    eq([c.title for c in ch], ["第一章 初见", "第二章 迷雾", "第三章 缩进"],
       "简易规则只认 第X章")

    # 含常见写法
    r2 = txtconv.SplitRules(mode="simple", prefix="第", numerals="any", unit="章", builtin=True)
    ch2, _ = txtconv.split_chapters(text, "x", rules=r2)
    check("序章" in [c.title for c in ch2], "开启「含常见写法」后识别序章")
    check("第一卷 风起" in [c.title for c in ch2], "识别卷级标题")

    # 行首空格
    r3 = txtconv.SplitRules(mode="simple", prefix="第", numerals="any", unit="章",
                       indent=True, builtin=False)
    ch3, _ = txtconv.split_chapters(text, "x", rules=r3)
    eq([c.title for c in ch3 if c.title != "前言"], ["第三章 缩进"], "要求缩进时只认缩进行")

    # 附加规则
    r4 = txtconv.SplitRules(mode="simple", prefix="第", numerals="any", unit="章",
                       extra=r"^Chapter\s+\d+", builtin=False)
    ch4, _ = txtconv.split_chapters(text, "x", rules=r4)
    check("Chapter 4 The End" in [c.title for c in ch4], "附加规则命中额外标题")

    # 自定义正则
    r5 = txtconv.SplitRules(mode="regex", pattern=r"^(序章|第[一二三四五六七八九十]+章)")
    ch5, _ = txtconv.split_chapters(text, "x", rules=r5)
    eq([c.title for c in ch5], ["序章", "第一章 初见", "第二章 迷雾", "第三章 缩进"],
       "自定义正则按行匹配")

    # 纯数字 / 中文数字限制
    r6 = txtconv.SplitRules(mode="simple", prefix="第", numerals="cn", unit="章", builtin=False)
    ch6, _ = txtconv.split_chapters("第1章 A\n正文\n第一章 B\n正文", "x", rules=r6)
    eq([c.title for c in ch6], ["第一章 B"], "限制纯中文数字时不认 第1章")

    # 非法正则
    try:
        txtconv.split_chapters("第一章 A\n正文", "x",
                          rules=txtconv.SplitRules(mode="regex", pattern="(["))
    except Exception as exc:
        check("正则表达式无效" in str(exc), "非法正则给出明确错误（%s）" % exc)
    else:
        check(False, "非法正则未报错")

    # 未命中标题
    try:
        txtconv.split_chapters("只是一段正文，没有任何标题", "x",
                          rules=txtconv.SplitRules(mode="simple", unit="章", builtin=False))
    except Exception as exc:
        check("未识别到任何章节标题" in str(exc), "无标题时明确报错")
    else:
        check(False, "无标题未报错")

    # 按字数
    long_text = "\n".join(["这是用来填充字数的一段正文内容，反复出现以便超过阈值。" * 4
                           for _ in range(8)])
    r7 = txtconv.SplitRules(mode="size", size=500)
    ch7, _ = txtconv.split_chapters(long_text, "x", rules=r7, para_mode="line")
    check(len(ch7) >= 2, "规则可切换为按字数切分（%d 章）" % len(ch7))


def test_title_separator(tmp):
    """编号与章节名之间的分隔符：「第二章.xxx」→「第二章 xxx」"""
    cases = [("第二章.俾斯麦与提尔比茨的沦陷", "第二章 俾斯麦与提尔比茨的沦陷"),
             ("第三章．齐柏林 彼得史特拉塞", "第三章 齐柏林 彼得史特拉塞"),
             ("第二章·夜雨", "第二章 夜雨"),
             ("第2章、准备", "第2章 准备"),
             ("第十二回：归途", "第十二回 归途"),
             ("Chapter 5.Dawn", "Chapter 5 Dawn"),
             ("第二章 夜雨", "第二章 夜雨"),       # 已有空格 → 不动
             ("第二章\u3000夜雨", "第二章\u3000夜雨"),  # 全角空格 → 沿用
             ("第二章", "第二章"),                 # 没有章节名
             ("夜雨.上", "夜雨.上")]               # 不是编号标题 → 不动
    for src, want in cases:
        eq(txtconv.tidy_title(src), want, "标题规范化：%s" % src)

    # 导入 TXT 时直接生效
    text = "第一章.起\n正文一\n第二章.俾斯麦与提尔比茨的沦陷\n正文二\n"
    chapters, _ = txtconv.split_chapters(text, "书", mode="heading")
    eq([c.title for c in chapters], ["第一章 起", "第二章 俾斯麦与提尔比茨的沦陷"],
       "TXT 切分后标题已去掉分隔符")

    # 重排 / 补号时顺手规范（编号没变也会出现在变更里）
    nodes = [E.Node("doc", t, "p%d.xhtml" % i, "", "") for i, t in enumerate(
        ["第一章.起", "第二章.俾斯麦", "第三章．齐柏林", "第五章.归途"], start=1)]
    plan = E.scan_numbering(nodes)
    pairs = [(c["old"], c["new"]) for c in plan["changes"]]
    check(("第一章.起", "第一章 起") in pairs, "重排计划里第一章的分隔符被规范")
    check(("第五章.归途", "第四章 归途") in pairs, "缺号修正时标题仍保留并规范")
    eq(plan["groups"][0]["gaps"][0]["missing"], [4], "缺号仍被识别")


def test_nested_volume(tmp):
    """有正文的卷（doc 带子章）不能被当成一章，否则子章永远扫不到"""
    vol = E.Node("doc", "第一卷 试炼", "v1.xhtml")
    for i, t in enumerate(["第一章 初见", "第二章 迷雾"], start=1):
        vol.children.append(E.Node("doc", t, "c%d.xhtml" % i))
    vol2 = E.Node("group", "第二卷 风起")          # 无正文的纯大标题
    vol2.children.append(E.Node("doc", "第三章 远行", "c3.xhtml"))
    toc = [vol, vol2, E.Node("doc", "序章", "p.xhtml")]

    leaves = [(p, n.title) for p, n in E._walk_docs(toc)]
    eq(leaves, [("1.1", "第一章 初见"), ("1.2", "第二章 迷雾"),
                ("2.1", "第三章 远行"), ("3", "序章")],
       "遍历只返回叶子章节，路径含卷层")

    plan = E.scan_numbering(toc)
    eq(plan["total_docs"], 4, "整本共 4 章（卷本身不算章）")
    eq([i["title"] for i in plan["groups"][0]["items"]],
       ["第一章 初见", "第二章 迷雾", "第三章 远行"], "预览列出子章，不列卷名")

    scoped = E.scan_numbering(toc, "1", "第一卷")
    eq([i["title"] for i in scoped["groups"][0]["items"]],
       ["第一章 初见", "第二章 迷雾"], "范围选到「有正文的卷」时仍列出其子章")

    # 卷下子章乱序时按目录顺序重排，卷标题不参与
    vol.children[1].title = "第五章 迷雾"
    changes = E.scan_numbering([vol])["changes"]
    eq([(c["old"], c["new"]) for c in changes],
       [("第五章 迷雾", "第二章 迷雾")], "卷下子章按顺序重排，卷本身不编号")


def test_per_group_numbering(tmp):
    """每个大标题各自从 1 开始编号"""
    toc = []
    for v in (1, 2):
        g = E.Node("group", "第%d卷" % v)
        for c in (1, 2, 3):
            g.children.append(E.Node("doc", "第%d章 卷%d-%d" % (c, v, c),
                                     "p%d%d.xhtml" % (v, c)))
        toc.append(g)
    toc.append(E.Node("doc", "第9章 散章", "x.xhtml"))

    flat = E.scan_numbering(toc)
    eq([i["new_title"] for g in flat["groups"] for i in g["items"]],
       ["第1章 卷1-1", "第2章 卷1-2", "第3章 卷1-3",
        "第4章 卷2-1", "第5章 卷2-2", "第6章 卷2-3", "第7章 散章"],
       "默认整本连续编号")

    plan = E.scan_numbering(toc, per_group=True)
    eq(len(plan["groups"]), 3, "按大标题拆成 3 个编号单元（两卷 + 散章）")
    eq([g["label"] for g in plan["groups"]],
       ["第1卷", "第2卷", "（未归入大标题）"], "单元按目录顺序排列")
    for g in plan["groups"][:2]:
        eq([i["num"] for i in g["items"]], [1, 2, 3], "每卷都从 1 重新数：%s" % g["label"])
    eq([i["new_title"] for i in plan["groups"][0]["items"]],
       ["第1章 卷1-1", "第2章 卷1-2", "第3章 卷1-3"], "第一卷保持 1..3")
    eq([i["new_title"] for i in plan["groups"][1]["items"]],
       ["第1章 卷2-1", "第2章 卷2-2", "第3章 卷2-3"], "第二卷从第 1 章重新开始")

    # 范围锁定某一卷时，per_group 不再起作用（本来就只有一个单元）
    scoped = E.scan_numbering(toc, "2", "第2卷", per_group=True)
    eq(len(scoped["groups"]), 1, "限定范围时只有一个编号单元")
    eq(scoped["per_group"], False, "限定范围时 per_group 标记为 False")


def test_metadata(tmp):
    print("[25] 元数据编辑")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    meta = s.metadata()
    eq(meta["title"], "测试之书", "读出书名")
    eq(meta["creators"], "测试作者", "读出作者")

    changes = s.update_metadata({
        "title": "新书名", "sort_title": "Xin Shu Ming", "creators": "张三、李四",
        "sort_creator": "Zhang San", "language": "zh",
        "identifier": "urn:uuid:123e4567-e89b-12d3-a456-426614174099",
        "publisher": "新出版社", "date": "2026-10-31", "description": "简介一句话",
        "subjects": "科幻、文学", "series": "三体", "series_index": "1", "rating": "10"})
    check("书名" in changes and "封面" not in changes, "返回变更项")
    eq(s.metadata()["title"], "新书名", "书名已更新")
    eq(s.metadata()["creators"], "张三、李四", "多作者以顿号连接")

    out = os.path.join(tmp, "meta.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "元数据导出")
    files, _ = read_zip(out)
    opf = text_of(files, "OEBPS/content.opf")
    for token in ("<dc:title", ">新书名<", "<dc:creator", ">张三<", ">李四<",
                  "<dc:publisher>新出版社</dc:publisher>",
                  "<dc:subject>科幻</dc:subject>", "<dc:subject>文学</dc:subject>",
                  "calibre:series", ">三体<", "calibre:series_index",
                  "dcterms:modified"):
        check(token in opf, "OPF 含 %s" % token)
    check("urn:uuid:123e4567-e89b-12d3-a456-426614174099" in opf, "标识符已改写")
    assert_xml_ok(files, "元数据导出")

    # 撤销 / 重做
    s.undo()
    eq(s.metadata()["title"], "测试之书", "元数据编辑可撤销")
    s.redo()
    eq(s.metadata()["title"], "新书名", "元数据编辑可重做")

    # 封面：同扩展名覆盖
    cover_png = open(os.path.join(FIX, "..", "shots", "newcover.png"), "rb").read() \
        if os.path.exists(os.path.join(FIX, "..", "shots", "newcover.png")) else PNG_BYTES
    s2 = E.Session(os.path.join(FIX, "book3.epub"))
    old_cover = s2.book.cover()
    check(old_cover is not None, "原书有封面")
    s2.update_metadata({}, cover_bytes=cover_png)
    rep2 = s2.export(os.path.join(tmp, "cover-same.epub"))
    assert_no_errors(rep2["issues"], "封面覆盖后导出")
    files2, _ = read_zip(os.path.join(tmp, "cover-same.epub"))
    eq([n for n in files2 if n.lower().endswith((".png", ".jpg"))], ["OEBPS/Images/cover.png"],
       "同扩展名覆盖时文件名不变")

    # 封面：换成 JPEG（旧文件应被移除）
    jpeg = (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            b"\xff\xdb\x00C\x00" + b"\x08" * 64 + b"\xff\xd9")
    s3 = E.Session(os.path.join(FIX, "book3.epub"))
    s3.update_metadata({}, cover_bytes=jpeg)
    rep3 = s3.export(os.path.join(tmp, "cover-jpg.epub"))
    files3, _ = read_zip(os.path.join(tmp, "cover-jpg.epub"))
    eq([n for n in files3 if n.lower().endswith((".png", ".jpg"))], ["OEBPS/Images/cover.jpg"],
       "换扩展名后只保留新封面")
    opf3 = text_of(files3, "OEBPS/content.opf")
    check("cover.jpg" in opf3 and "image/jpeg" in opf3, "manifest 更新为新封面")

    # 非法图片
    try:
        s3.update_metadata({}, cover_bytes=b"not an image")
    except Exception as exc:
        check("不支持的封面" in str(exc), "非法图片给出明确错误")
    else:
        check(False, "非法图片未报错")


def test_add_chapter(tmp):
    print("[29] 直接输入正文新增章节")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    before_top = len(s.toc)

    # 空内容：必须报错，且不写文件、不产生撤销记录
    for bad in ("", "   ", "\n\n\t \n"):
        try:
            s.add_chapter("空章", bad)
        except ValueError as exc:
            check("空" in str(exc), "空正文给出可读提示（%s）" % exc)
        else:
            check(False, "空正文应报错")
    eq(len(s.toc), before_top, "空正文不改动目录")
    eq(s.undo_depth, 0, "空正文不产生撤销记录")
    eq(len(s.new_files), 0, "空正文不写入文件")

    info = s.add_chapter("番外 一", "第一段。\n\n第二段 <script>alert(1)</script>")
    eq(info["title"], "番外 一", "标题保留")
    eq(info["para_mode"], "blank", "有空行时按空行分段")
    eq(info["paragraphs"], 2, "正文切成 2 段")
    eq(info["where"], "目录末尾", "默认插到目录末尾")
    eq(len(s.toc), before_top + 1, "目录新增 1 个条目")
    eq(s.toc[-1].kind, "doc", "新条目是章节（不是大标题）")
    eq(s.can_undo, True, "新增章节可撤销")

    out = os.path.join(tmp, "add-chapter.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "新增章节")
    files, _ = read_zip(out)
    titles = nav_titles(files)
    eq(titles[-1], "番外 一", "nav 里出现新章节")
    opf = text_of(files, "OEBPS/content.opf")
    eq(spine_ids(opf)[-1], "chap-001", "spine 末尾追加新章节")
    check('id="chap-001"' in opf, "manifest 登记新章节")
    body = text_of(files, "OEBPS/Text/chap-001.xhtml")
    check("<h1>番外 一</h1>" in body, "XHTML 里有章节标题")
    check(body.count("<p>") == 2, "两段正文各一个 <p>")
    check("&lt;script&gt;alert(1)&lt;/script&gt;" in body, "正文特殊字符已转义")
    check('href="../Styles/style.css"' in body, "继承书内样式表")
    assert_xml_ok(files, "新增章节后")

    # 留空标题 → 自动命名且不重名
    s2 = E.Session(os.path.join(FIX, "book3.epub"))
    eq(s2.add_chapter("", "只有正文")["title"], "新章节", "没填标题时自动命名")
    eq(s2.add_chapter("", "第二回")["title"], "新章节 2", "自动命名自动去重")
    eq(s2.add_chapter("   ", "第三回")["title"], "新章节 3", "纯空白标题也走自动命名")

    # 指定位置 + 每行一段
    s3 = E.Session(os.path.join(FIX, "book3.epub"))
    info3 = s3.add_chapter("卷首语", "第一行\n第二行\n第三行", at="1", para_mode="line")
    eq(info3["paragraphs"], 3, "每行一段")
    eq(s3.toc[0].title, "卷首语", "at=1 插到目录首位")
    out3 = os.path.join(tmp, "add-front.epub")
    rep3 = s3.export(out3)
    assert_no_errors(rep3["issues"], "插到首位")
    files3, _ = read_zip(out3)
    eq(nav_titles(files3)[0], "卷首语", "nav 首位也是新章节")

    # 非法位置：必须在写入前失败，不留孤儿文件
    s4 = E.Session(os.path.join(FIX, "book3.epub"))
    try:
        s4.add_chapter("坏位置", "正文", at="99.9")
    except ValueError as exc:
        check("超出范围" in str(exc) or "非法" in str(exc), "非法位置给出可读提示")
    else:
        check(False, "非法位置应报错")
    eq(len(s4.new_files), 0, "位置非法时不写文件")
    eq(len(s4.toc), len(E.Session(os.path.join(FIX, "book3.epub")).toc), "位置非法时不改目录")

    # 撤销后文件不残留
    s.undo()
    out_u = os.path.join(tmp, "add-chapter-undo.epub")
    s.export(out_u)
    files_u, _ = read_zip(out_u)
    check(not any(n.startswith("OEBPS/Text/chap-") for n in files_u), "撤销后新增文件不残留")

    # EPUB2：文档头保持 XHTML 1.1
    s5 = E.Session(os.path.join(FIX, "book2.epub"))
    s5.add_chapter("补录", "EPUB2 里新增的章节正文。")
    out5 = os.path.join(tmp, "add-epub2.epub")
    rep5 = s5.export(out5)
    assert_no_errors(rep5["issues"], "EPUB2 新增章节")
    files5, _ = read_zip(out5)
    body5 = text_of(files5, "OEBPS/Text/chap-001.xhtml")
    check("XHTML 1.1" in body5, "EPUB2 用 XHTML 1.1 文档头")
    check("补录" in text_of(files5, "OEBPS/toc.ncx"), "EPUB2 写入 ncx")


def test_docx_plain_headings(tmp):
    print("[31] DOCX 没有标题样式时按正文标题行切分")
    path = os.path.join(tmp, "plain-headings.docx")
    build_docx(path, ["第一章 雪夜", "这是第一章的正文。", "第二章 归途", "这是第二章的正文。",
                      "番外 后记", "这是番外的正文。"])

    doc = DX.read_docx(path, split_level=1)
    eq([c.title for c in doc.chapters], ["第一章 雪夜", "第二章 归途", "番外 后记"],
       "普通段落里的「第X章」被识别为章节")
    eq(doc.split_source, "pattern", "标记为按正文标题行切分")
    check(any("标题" in w for w in doc.warnings), "给出“没有标题样式”的提示")

    # 正文段落不会被误判成标题
    eq([b.kind for b in doc.chapters[0].blocks], ["p"], "章节正文仍是普通段落")

    # 不切分
    doc0 = DX.read_docx(path, split_level=0)
    eq(len(doc0.chapters), 1, "split_level=0 时整篇一章")
    eq(len(doc0.chapters[0].blocks), 6, "不切分时所有段落都在这一章里")

    # 导出时跳过手动删掉的章节
    out = os.path.join(tmp, "plain-headings.epub")
    rep = E.docx_to_epub(path, out, title="无样式", skip=[1])
    eq(rep["skipped"], 1, "记录被跳过的章数")
    files, _ = read_zip(out)
    eq(nav_titles(files), ["第一章 雪夜", "番外 后记"], "被删掉的第二章不写入 nav")
    check("这是第一章的正文。" in text_of(files, "OEBPS/Text/chapter001.xhtml"),
          "保留章节的正文完整")

    # 追加到既有书时同样跳过
    s = E.Session(os.path.join(FIX, "book3.epub"))
    info = s.append_docx(path, skip=[0])
    eq(info["chapters"], 2, "追加时跳过第 1 章，只写入 2 章")
    eq([n.title for n in s.toc][-2:], ["第二章 归途", "番外 后记"], "目录顺序正确")
    rep2 = s.export(os.path.join(tmp, "plain-append.epub"))
    assert_no_errors(rep2["issues"], "跳过章节后导出")

    # 按 TXT 那套规则切（界面里的「按正文文本规则」）
    rx = txtconv.SplitRules(mode="regex", pattern=r"^第[一二三]章")
    d_rx = DX.read_docx(path, rules=rx)
    eq([c.title for c in d_rx.chapters], ["第一章 雪夜", "第二章 归途"], "正则规则命中两章")
    eq(d_rx.split_source, "rules", "标记为按规则切分")

    rx2 = txtconv.SplitRules(mode="regex", pattern=r"^番外")
    d_rx2 = DX.read_docx(path, rules=rx2)
    eq([c.title for c in d_rx2.chapters], ["前言", "番外 后记"], "未命中的段落归入前言")

    eq(len(DX.read_docx(path, rules=txtconv.SplitRules(mode="none")).chapters), 1,
       "规则选「整段不切分」时整篇一章")
    simple = txtconv.SplitRules(mode="simple", prefix="第", unit="章", builtin=True)
    eq(len(DX.read_docx(path, rules=simple).chapters), 3, "简易规则也能切 DOCX")

    out3 = os.path.join(tmp, "plain-rules.epub")
    rep3 = E.docx_to_epub(path, out3, title="规则切分", rules=rx)
    eq(rep3["split_source"], "rules", "导出的切分来源标记为 rules")
    check(not any(i["level"] == "error" for i in rep3["issues"]), "按规则切分导出无 error")
    files3, _ = read_zip(out3)
    eq(nav_titles(files3), ["第一章 雪夜", "第二章 归途"], "按规则切出两章写进 nav")

    s3 = E.Session(os.path.join(FIX, "book3.epub"))
    info3 = s3.append_docx(path, rules=rx2)
    eq(info3["chapters"], 2, "追加时按规则切分（含前言）")

    # 有标题样式的文档不受影响
    styled = DX.read_docx(os.path.join(FIX, "sample.docx"), split_level=1)
    eq(styled.split_source, "style", "带标题样式的文档仍按样式切分")
    eq(len(styled.chapters), 2, "标题样式文档章数不变")


def test_promote(tmp):
    print("[30] 下级条目升级为一级")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    eq([n.title for n in s.toc], ["第一卷 试炼", "第三章 远行", "第四章 归途"], "初始一级条目")
    msg = s.promote_to_top("1.2")
    check("第二章 迷雾" in msg, "返回可读提示（%s）" % msg)
    eq([n.title for n in s.toc],
       ["第一卷 试炼", "第二章 迷雾", "第三章 远行", "第四章 归途"], "升级后排到原一级条目之后")
    eq([c.title for c in s.toc[0].children], ["第一章 初见"], "原大标题里只少掉被升级的那条")
    check(s.can_undo, "升级可撤销")
    out = os.path.join(tmp, "promote.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "升级后导出")
    files, _ = read_zip(out)
    eq(nav_titles(files)[:5], ["第一卷 试炼", "第一章 初见", "第二章 迷雾", "第三章 远行", "第四章 归途"],
       "nav 里一级/二级层级正确")

    # 自带子级的条目：整棵子树跟着升级
    s2 = E.Session(os.path.join(FIX, "book3.epub"))
    g = E.Node("group", "卷内小组")
    g.children.append(E.Node("doc", "小组里的章", "OEBPS/Text/ch02.xhtml", "", ""))
    s2.toc[0].children.append(g)
    s2.promote_to_top("1.3")
    eq(s2.toc[1].title, "卷内小组", "带子级的分组升为一级")
    eq([c.title for c in s2.toc[1].children], ["小组里的章"], "子级关系原样保留")

    # 已经是一级 → 拒绝
    try:
        s2.promote_to_top("1")
    except ValueError as exc:
        check("已经是一级" in str(exc), "一级条目再升级给出提示（%s）" % exc)
    else:
        check(False, "一级条目再升级应报错")

    # 撤销后回到原层级
    s2.undo()
    eq(s2.toc[0].children[-1].title, "卷内小组", "撤销后回到原大标题下")


def test_tidy_paths(tmp):
    print("[32] 规范章节名可按目录路径限定范围")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.toc[0].children[0].title = "第一章.初见"
    s.toc[0].children[1].title = "第二章.迷雾"
    all_changes = s.tidy_titles(dry_run=True)
    eq([c["old"] for c in all_changes], ["第一章.初见", "第二章.迷雾"], "默认处理全部条目")

    only = s.tidy_titles(paths=["1.2"], dry_run=True)
    eq([c["path"] for c in only], ["1.2"], "指定路径后只返回该条目")
    done = s.tidy_titles(paths=["1.2"])
    eq(len(done), 1, "只规范指定条目")
    eq(s.toc[0].children[1].title, "第二章 迷雾", "被指定的条目已规范")
    eq(s.toc[0].children[0].title, "第一章.初见", "未指定的条目保持原样")
    check(s.can_undo, "限定范围同样可撤销")


def test_review_fixes(tmp):
    print("[33] 审查修复回归")

    # -- xmldom：代理对/越界码位实体不得解成孤立 surrogate（导出会崩）--
    doc = XD.parse_xml("<p>前&#65;&#xD800;后&#x110000;</p>")
    out = XD.serialize_xml(doc)
    check("\ud800" not in out and "\udc00" not in out, "代理对实体不解码为孤立 surrogate")
    try:
        out.encode("utf-8")
        check(True, "序列化结果可安全编码为 UTF-8")
    except UnicodeEncodeError:
        check(False, "序列化结果可安全编码为 UTF-8")
    check("A" in out and "前" in out, "合法数字实体仍正常解码")
    check("&#xD800;" in out, "非法实体原文保留")
    check("&#x110000;" in out, "越界码位原文保留")

    # -- xmldom：属性里的未知实体原文保留，不被双重转义 --
    doc = XD.parse_xml('<a href="&unknown;" known="&amp;" mix="1&amp;2"/>')
    out = XD.serialize_xml(doc)
    check("&unknown;" in out and "&amp;unknown;" not in out,
          "属性未知实体保留原文而非双重转义（%s）" % out)
    check('known="&amp;"' in out and 'mix="1&amp;2"' in out,
          "属性中的已知实体仍正常往返（%s）" % out)
    a = XD.child_els(doc, "a")[0]
    a.set("href", 'q"<&')
    out = XD.serialize_xml(doc)
    check("&unknown;" not in out and "&amp;" in out and "&quot;" in out,
          "set() 更新属性后走普通转义并清除 raw 标记（%s）" % out)
    # -- xmldom：set() 只精确匹配全名，不误改带命名空间的同名局部属性 --
    node = XD.el("e", {"xml:ref": "A"})
    node.set("ref", "B")
    eq(node.get("xml:ref"), "A", "set() 不误改 xml:ref")
    eq(node.get("ref"), "B", "set() 新增精确匹配的属性")
    # -- xmldom：超过 MAX_XML_DEPTH 的嵌套给出可读错误，正常深度不受影响 --
    ok_doc = XD.parse_xml("<r>" + "<a>" * 100 + "x" + "</a>" * 100 + "</r>")
    check(XD.text_of(ok_doc) == "x", "正常深度（100 层）解析不受深度保护影响")
    try:
        XD.parse_xml("<r>" + "<a>" * (XD.MAX_XML_DEPTH + 50) + "x"
                     + "</a>" * (XD.MAX_XML_DEPTH + 50) + "</r>")
    except ValueError as exc:
        check("XML 嵌套过深" in str(exc), "超深嵌套抛可读错误（%s）" % exc)
    else:
        check(False, "超深嵌套应抛 ValueError")

    # -- _fix_xml_decl：导出声明统一 utf-8 --
    eq(E._fix_xml_decl('<?xml version="1.0" encoding="gb2312"?><a/>'),
       '<?xml version="1.0" encoding="utf-8"?><a/>', "双引号声明改写为 utf-8")
    eq(E._fix_xml_decl("<?xml version='1.0' encoding='gbk'?><a/>"),
       "<?xml version='1.0' encoding='utf-8'?><a/>", "单引号声明同样改写")
    eq(E._fix_xml_decl('<?xml version="1.0"?><a/>'), '<?xml version="1.0"?><a/>',
       "无 encoding 声明保持原样")

    # -- 导出编码回环：gb18030 字节 + gb2312 声明的旧书，导出后声明/字节一致 --
    src = os.path.join(tmp, "legacy-enc.epub")
    opf = ('<?xml version="1.0" encoding="gb2312"?>\n'
           '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">\n'
           '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
           '    <dc:identifier id="id">urn:x</dc:identifier>\n'
           '    <dc:title>测试书名</dc:title>\n'
           '    <dc:language>zh</dc:language>\n'
           '  </metadata>\n'
           '  <manifest>\n'
           '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>\n'
           '    <item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>\n'
           '  </manifest>\n'
           '  <spine toc="ncx"><itemref idref="c1"/></spine>\n'
           '</package>')
    ncx = ('<?xml version="1.0" encoding="gb2312"?>\n'
           '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
           '  <head><meta name="dtb:uid" content="urn:x"/></head>\n'
           '  <docTitle><text>测试书名</text></docTitle>\n'
           '  <navMap><navPoint id="n1" playOrder="1"><navLabel><text>第一章 试炼</text>'
           '</navLabel><content src="c1.xhtml"/></navPoint></navMap>\n</ncx>')
    c1 = ('<?xml version="1.0" encoding="gb2312"?>\n'
          '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>c1</title></head>'
          '<body><h1>第一章 试炼</h1><p>正文</p></body></html>')
    with zipfile.ZipFile(src, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml",
                    '<?xml version="1.0"?>\n<container version="1.0" '
                    'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                    '<rootfiles><rootfile full-path="content.opf" '
                    'media-type="application/oebps-package+xml"/></rootfiles></container>')
        zf.writestr("content.opf", opf.encode("gb18030"))
        zf.writestr("toc.ncx", ncx.encode("gb18030"))
        zf.writestr("c1.xhtml", c1.encode("gb18030"))

    s = E.Session(src)
    out_path = os.path.join(tmp, "legacy-enc-out.epub")
    rep = s.export(out_path)
    assert_no_errors(rep["issues"], "gb2312 旧书导出后")
    files, _ = read_zip(out_path)
    opf2 = text_of(files, "content.opf")
    ncx2 = text_of(files, "toc.ncx")
    check('encoding="utf-8"' in opf2.split("?>")[0], "OPF 声明改为 utf-8")
    check('encoding="utf-8"' in ncx2.split("?>")[0], "NCX 声明改为 utf-8")
    check("测试书名" in opf2, "OPF 标题未乱码")
    check("第一章 试炼" in ncx2, "NCX 目录标题未乱码")
    check("\ufffd" not in opf2 + ncx2, "导出内容不含替换符（�）")


def test_reader_edit(tmp):
    print("[34] 阅读窗口正文编辑 + 合并事务回滚")
    s = E.Session(os.path.join(FIX, "book3.epub"))
    node = s.toc[0].children[0]
    text = s.chapter_text(node.file)
    check("他推开门" in text, "取出正文纯文本（%s）" % node.file)
    check("\n\n" in text, "段落之间用空行分隔")
    check("<p" not in text and "<h1" not in text, "展示的是纯文本，不含标签")

    rep = s.edit_chapter_text(node.file, text.replace("他推开门", "她推开门"))
    check(rep["paragraphs"] >= 2, "返回段落数（%d）" % rep["paragraphs"])
    check(s.dirty, "改正文后会话标记为已修改")
    check(s.can_undo, "改正文可撤销")

    out = os.path.join(tmp, "edit-body.epub")
    rep2 = s.export(out)
    assert_no_errors(rep2["issues"], "改正文后导出")
    files, _ = read_zip(out)
    body = text_of(files, node.file)
    check("她推开门" in body, "导出包里是新正文")
    check("他推开门" not in body, "旧正文已被替换")
    check("<html" in body and "</body>" in body, "文档结构仍完整")

    # 再改一次再撤销：回到上一次的结果
    depth = s.undo_depth
    s.edit_chapter_text(node.file, text.replace("他推开门", "又一次改动"))
    check(s.undo_depth == depth + 1, "每次编辑只加一个撤销点")
    s.undo()
    out2 = os.path.join(tmp, "edit-body-undo.epub")
    s.export(out2)
    files2, _ = read_zip(out2)
    check("她推开门" in text_of(files2, node.file), "撤销回到上一次的编辑结果")

    # 含图片的章节改段数 -> 拒绝（防止误删图片）
    html_img = ('<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                '<h1>图</h1><p>说明文字</p><p><img src="a.png" alt=""/></p></body></html>')
    try:
        E.apply_chapter_text(html_img, "只有一段")
    except ValueError as exc:
        check("段落数" in str(exc), "含图章节改段数被拒绝（%s）" % exc)
    else:
        check(False, "含图章节改段数应被拒绝")

    # 纯文字章节改段数：重建 body，首段沿用原标题级别
    html_txt = ('<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                '<h1>标题</h1><p>一</p><p>二</p></body></html>')
    new_html, rep3 = E.apply_chapter_text(html_txt, "标题\n\n一\n\n新的\n\n更长的")
    check("<h1>标题</h1>" in new_html, "首段沿用原标题级别")
    check("更长的" in new_html, "新增段落写入")
    check(rep3["rebuilt"] is True, "报告标记为重建")
    eq(rep3["paragraphs"], 4, "报告里的段落数正确")

    # 段数一致时保留段内行内格式（加粗不被拍平）
    html_fmt = ('<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                '<p>前<strong>粗</strong>后</p><p>第二段</p></body></html>')
    fmt_html, _ = E.apply_chapter_text(html_fmt, "前中后\n\n第二段")
    check("<strong>" in fmt_html, "段数不变时保留行内标签")

    # -- merge_epubs 中途失败必须整体回滚 --
    s2 = E.Session(os.path.join(FIX, "book3.epub"))
    before_files = dict(s2.new_files)
    before_depth = s2.undo_depth
    before_manifest = list(s2.new_manifest)
    before_spine = list(s2.spine_append)
    orig_read = E.EpubBook.read
    state = {"n": 0}

    def flaky(book_self, name):
        state["n"] += 1
        if state["n"] > 3:
            raise OSError("模拟合并中途读取失败")
        return orig_read(book_self, name)

    E.EpubBook.read = flaky
    try:
        try:
            s2.merge_epubs([os.path.join(FIX, "book2.epub"),
                            os.path.join(FIX, "calibre.epub")])
        except OSError as exc:
            check("模拟合并中途" in str(exc), "中途失败照常抛给调用方（%s）" % exc)
        else:
            check(False, "中途失败应抛出")
    finally:
        E.EpubBook.read = orig_read

    check(state["n"] > 3, "确实在拷贝资源阶段失败（读了 %d 个条目）" % state["n"])
    check(s2.new_files == before_files, "失败后不残留新增文件")
    check(s2.new_manifest == before_manifest, "失败后不残留 manifest 项")
    check(s2.spine_append == before_spine, "失败后不残留 spine 项")
    check(s2.undo_depth == before_depth, "失败后撤销栈回到原深度")
    check(not s2.dirty, "失败后不标记为已修改")
    out3 = os.path.join(tmp, "merge-rollback.epub")
    s2.export(out3)
    files3, _ = read_zip(out3)
    check(not any("/merged/" in n for n in files3), "回滚后导出不含合并资源")
    # 失败之后还能正常合并（事务没把会话弄坏）
    info = s2.merge_epubs([os.path.join(FIX, "book2.epub")])
    check(info["chapters"] >= 1, "回滚后仍可正常合并（%d 章）" % info["chapters"])


def test_function_review_fixes(tmp):
    """功能审查（2026-11-03）发现的缺陷逐条钉住"""
    print("[35] 功能审查修复回归")

    # -- 1. 局部元数据更新不得清空其它字段；空值不留空元素 --
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.update_metadata({"creators": ""})
    eq(s.metadata()["title"], "测试之书", "只改作者时书名保持不变")
    eq(s.metadata()["creators"], "", "作者已清空")
    out = os.path.join(tmp, "fix-meta.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "清空作者后导出")
    files, _ = read_zip(out)
    opf = text_of(files, "OEBPS/content.opf")
    check("<dc:creator/>" not in opf.replace(" />", "/>"), "清空作者后不留空 <dc:creator/>")
    try:
        s.update_metadata({"title": ""})
    except ValueError as exc:
        check("不能为空" in str(exc), "清空必填书名给出明确错误（%s）" % exc)
    else:
        check(False, "清空书名应被拒绝")
    eq(s.metadata()["title"], "测试之书", "被拒绝后书名未被改动")
    eq(s.undo_depth, 1, "失败的元数据更新不额外占用撤销步")

    # -- 2. 正文编辑：旧的行内文字不得残留 --
    html_fmt = ('<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                '<p>他<em>轻声</em>说道：“走吧。”</p><p>第二段<b>加粗</b>结尾。</p></body></html>')
    new_html, _ = E.apply_chapter_text(html_fmt, "他大声喊道：“快走！”\n\n第二段加粗结尾。")
    check("轻声" not in new_html and "说道" not in new_html, "改过的段落不残留旧文字")
    check("快走" in new_html, "新文字已写入")
    check("<em>" in new_html, "行内标签仍在原位")

    # -- 3. 修复：卷正文缺失只摘链接，不连带删除子章 --
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.toc[0].file = "OEBPS/Text/lost.xhtml"
    kids = len(s.toc[0].children)
    check(any(p["key"] == "downgrade" for p in s.repair_plan()), "修复计划单列「卷正文缺失」")
    depth = s.undo_depth
    logs = s.repair()
    eq(len(s.toc[0].children), kids, "卷的子章全部保留")
    check(s.toc[0].file != "OEBPS/Text/lost.xhtml", "失效的卷链接已摘掉")
    check(s.undo_depth == depth + 1, "补卷标题页与目录修复合并为一步撤销")
    check(any("纯分组" in x for x in logs), "日志说明卷已降级为纯分组")
    s.undo()
    eq(s.toc[0].file, "OEBPS/Text/lost.xhtml", "修复可撤销（恢复原链接）")

    # -- 4. 删除本次新增的章节：文件与清单项一并撤掉 --
    s = E.Session(os.path.join(FIX, "book3.epub"))
    info = s.add_chapter("临时章节", "正文一号。\n\n正文二号。")
    idx = next(str(i) for i, n in enumerate(s.toc, 1) if n.file == info["path"])
    s.delete(idx, physical=True)
    check(info["path"] not in s.new_files, "删除后不残留新增文件")
    check(not any(m["path"] == info["path"] for m in s.new_manifest), "删除后不残留 manifest 项")
    out = os.path.join(tmp, "fix-del-new.epub")
    s.export(out)
    files, _ = read_zip(out)
    check(info["path"] not in files, "导出包里没有孤立章节文件")

    # -- 5. 删除「卷自身的正文页」也要清理 --
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.delete("2", physical=False)                      # 先移出引用 ch03 的章节
    s.toc[0].file = "OEBPS/Text/ch03.xhtml"
    s.toc[0].kind = "group"
    s.delete("1", mode="cascade", physical=True)
    check("OEBPS/Text/ch03.xhtml" in [r["path"] for r in s.removed], "卷自身正文页已登记删除")

    # -- 6. 远程资源不得被误判为 manifest 缺失 --
    src = os.path.join(FIX, "book3.epub")
    remote = os.path.join(tmp, "remote.epub")
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(remote, "w") as zout:
        for it in zin.infolist():
            data = zin.read(it.filename)
            if it.filename.endswith("content.opf"):
                data = data.decode("utf-8").replace(
                    "</manifest>",
                    '<item id="remote-css" href="https://cdn.example.com/a.css"'
                    ' media-type="text/css" properties="remote-resources"/>\n</manifest>'
                ).encode("utf-8")
            zout.writestr(it, data)
    with open(remote, "rb") as f:
        issues = E.validate_bytes(f.read())
    check(not [i for i in issues if i["level"] == "error"], "远程资源不再被判缺失")
    check(any("远程资源" in i["text"] for i in issues), "报告里单列远程资源")

    # -- 7. dry-run 与真实导出的报告同源 --
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.toc[0].file = "OEBPS/Text/ch01.xhtml"            # 造一个「吞章」的卷
    dry = s.export(os.devnull, dry_run=True)
    check(not s.dirty, "dry-run 不把会话标成未保存")
    real = s.export(os.path.join(tmp, "fix-dry.epub"))
    eq(dry["added_files"], real["added_files"], "dry-run 与真实导出的新增文件一致")
    eq(dry["volume_pages"], real["volume_pages"], "dry-run 与真实导出的卷页一致")

    # -- 8. DOCX 多级标题保留层级 --
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.append_docx(os.path.join(FIX, "sample.docx"), split_level=2)
    parents = [n for n in s.toc if n.title.startswith("第二章")]
    check(bool(parents) and any(c.title.startswith("2.1") for c in parents[0].children),
          "split_level=2 时 2.1 是第二章的子项")

    # -- 9. 编号重排不改单位；分卷单元按目录顺序 --
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.rename("1.1", "第一章 初见")
    s.rename("1.2", "第三章 迷雾")
    s.rename("2", "第三节 远行")
    changes = s.numbering_plan()["changes"]
    eq([(c["old"], c["new"]) for c in changes], [("第三章 迷雾", "第二章 迷雾")],
       "只改数字，不动「节」这个单位")
    vol = E.Node("group", "第一卷")
    vol.children = [E.Node("doc", "第一章 甲", "OEBPS/Text/ch01.xhtml", "", "")]
    top = E.Node("group", "第一部")
    top.children = [vol, E.Node("doc", "第二章 乙", "OEBPS/Text/ch02.xhtml", "", "")]
    units = [(g["label"], [i["title"] for i in g["items"]])
             for g in E.scan_numbering([top], per_group=True)["groups"]]
    eq(units, [("第一卷", ["第一章 甲"]), ("第一部", ["第二章 乙"])],
       "部→卷→章 按卷分单元，顺序与目录一致")

    # -- 10. 自检能发现重复的 manifest id 与空 dc:title --
    dup = os.path.join(tmp, "dup-id.epub")
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dup, "w") as zout:
        for it in zin.infolist():
            data = zin.read(it.filename)
            if it.filename.endswith("content.opf"):
                txt = data.decode("utf-8")
                m = re.search(r'<item id="[^"]+"[^>]*/>', txt)
                txt = txt.replace("</manifest>", (m.group(0) if m else "") + "\n</manifest>", 1)
                data = txt.encode("utf-8")
            zout.writestr(it, data)
    with open(dup, "rb") as f:
        issues = E.validate_bytes(f.read())
    check(any("重复的 id" in i["text"] for i in issues), "自检报出重复 manifest id")


def test_linked_parts(tmp):
    print("[36] 带链接的大标题（其他软件的卷/部写法）")
    # nav：卷用 <a> 带链接、后跟嵌套 <ol>（Sigil / Calibre 等常见写法）
    nav = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>t</title></head>
<body>
<nav epub:type="toc"><ol>
<li><a href="Text/part1.xhtml">第一卷 试炼</a>
<ol>
<li><a href="Text/ch01.xhtml">第一章 初见</a></li>
<li><a href="Text/ch02.xhtml">第二章 迷雾</a></li>
</ol></li>
<li><a href="Text/ch03.xhtml">第三章 远行</a></li>
</ol></nav>
</body></html>"""
    toc = E.parse_nav(nav, "OEBPS")
    eq(len(toc), 2, "nav 解析出 2 个根条目")
    eq(toc[0].kind, "doc", "带链接的卷保留 doc（导出时链接不丢）")
    check(toc[0].is_group_like, "带链接 + 子项的卷认作大标题")
    check(not toc[1].is_group_like, "叶子章节不算大标题")
    c = E.count_nodes(toc)
    eq((c["groups"], c["docs"]), (1, 3), "统计：1 个大标题 + 3 个章节（卷按大标题算）")

    # book2.epub：NCX 的卷带 content 又带子项（「没有可用的目标」弹窗的场景）
    s = E.Session(os.path.join(FIX, "book2.epub"))
    check(s.toc[0].is_group_like, "NCX 卷（带 content + 子项）认作大标题")
    eq(s.numbering_plan(scope="1")["scope"], "大标题《第一卷 试炼》",
       "编号范围把带链接的卷称作大标题")
    s.move_many(["2", "3"], "end:1")
    eq([c.title for c in s.toc[0].children][-2:], ["第三章 远行", "第四章 归途"],
       "条目可以移进带链接的大标题")

    # 带子项的卷必须显式选 promote / cascade，不能静默吞掉子树
    s2 = E.Session(os.path.join(FIX, "book2.epub"))
    got = None
    try:
        s2.delete("1")
    except ValueError as exc:
        got = str(exc)
    check(got is not None and "mode=promote" in got, "删除带子项的卷要求指定 mode：%s" % got)
    msg = s2.delete("1", mode="promote")
    eq([n.title for n in s2.toc][:2], ["第一章 初见", "第二章 迷雾"],
       "promote：卷的子条目上提")
    check("第一卷" in msg, "删除消息提到卷名（%s）" % msg)

    # ChapFlow 导出时给大标题补卷首页 → 变成「带链接 + 子项」，重开也要认
    s3 = E.Session(os.path.join(FIX, "book3.epub"))
    s3.export(os.path.join(tmp, "relinked.epub"))
    b = E.EpubBook(os.path.join(tmp, "relinked.epub"))
    check(b.toc[0].kind == "doc" and b.toc[0].is_group_like,
          "导出后重开：带卷首页的大标题仍被认作大标题")


def test_bool_attr_clean(tmp):
    print("[37a] 坏 XHTML 清洗：HTML5 布尔属性（alt / checked / controls）")
    # XML 要求属性必须带值。<img alt /> 在 HTML 里合法、在 XML 里是语法错误
    # （expat: invalid token，列号正好落在 alt 之后的空格上）。这类文档会让
    # 阅读器整章空白，而界面上只有一句「无法解析」，用户无从修复。
    cases = [
        ('<p><img src="a.jpg" class="fit" alt /></p>', "alt 布尔属性"),
        ('<img src="a.jpg" alt>', "alt 且未自闭合"),
        ('<input type="checkbox" checked disabled>', "一个标签上多个布尔属性"),
        ('<video controls autoplay src="a.mp4"></video>', "video 布尔属性"),
        ('<p class="c"><img src="a.jpg" alt /><img src="b.jpg" alt /></p>', "同页两个 img"),
    ]
    for raw, label in cases:
        out = E.clean_xhtml_text(raw)
        check(E._strict_parse_error(out.encode("utf-8")) is None,
              "%s：清洗后可严格解析（%s）" % (label, out))

    # 合法写法必须原样返回：清洗器不能改用户的属性值
    untouched = [
        '<p class="x" title="a b">t</p>',
        '<a href="x.html" title="t">l</a>',
        '<img src="a.jpg" alt="" />',
        "<img alt='x' src='a.jpg' />",
        '<p>正文</p>',
    ]
    for raw in untouched:
        eq(E.clean_xhtml_text(raw), raw, "合法标签原样保留：%s" % raw)

    # 端到端：造一份只坏在布尔属性上的书，修复后应 0 错误
    src_book = os.path.join(FIX, "book3.epub")
    broken = os.path.join(tmp, "bool-attr.epub")
    files, _infos = read_zip(src_book)
    target = None
    for name in files:
        if name.endswith(".xhtml") and name.startswith("OEBPS/"):
            target = name
            break
    check(target is not None, "找到一篇正文用于注入")
    html = text_of(files, target)
    html = html.replace("</body>", '<p><img src="p001.jpg" class="fit" alt /></p></body>')
    files[target] = html.encode("utf-8")
    with zipfile.ZipFile(src_book) as zin, zipfile.ZipFile(broken, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = files.get(info.filename)
            if data is None:
                continue
            zout.writestr(info.filename, data)

    check(E._strict_parse_error(files[target]) is not None,
          "注入的文档确实解析失败（构造有效）")
    s = E.Session(broken)
    plan = s.repair_plan()
    check(any(p["key"] == "broken_xml" for p in plan),
          "修复计划识别出坏正文（%s）" % [p["key"] for p in plan])
    s.repair()
    out = os.path.join(tmp, "bool-attr-fixed.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "布尔属性修复后导出")
    fixed, _ = read_zip(out)
    check(E._strict_parse_error(fixed[target]) is None, "导出后该篇可严格解析")
    check('alt=""' in text_of(fixed, target), "alt 已补成 alt=\"\"")


def test_repair_deep(tmp):
    print("[37] 修复强化：清单重复 / 元数据 / 坏正文 / 未登记文件")
    s = E.Session(os.path.join(FIX, "dirty2.epub"))
    plan = s.repair_plan()
    keys = {p["key"] for p in plan}
    check({"dup_id", "dup_path", "meta", "cover", "orphan", "broken_xml"} <= keys,
          "修复计划识别出包层与正文问题（%s）" % sorted(keys))
    counts = {p["key"]: p["count"] for p in plan}
    eq(counts.get("dup_id"), 1, "1 个重复的清单编号")
    eq(counts.get("dup_path"), 1, "1 个重复登记的条目")
    eq(counts.get("meta"), 2, "书名与语言为空（2 项必填元数据）")
    eq(counts.get("cover"), 1, "1 处封面标记悬空")
    eq(counts.get("orphan"), 1, "1 个包内文件未登记")
    eq(counts.get("broken_xml"), 1, "1 篇正文无法解析")

    # 未修复时导出：自检应把问题报出来
    bad = os.path.join(tmp, "dirty2-bad.epub")
    rep_bad = s.export(bad, prune_broken=False)
    texts = [i["text"] for i in rep_bad["issues"] if i["level"] == "error"]
    check(any("重复的 id" in t for t in texts), "未修复时报出重复 id（%s）" % texts[:2])
    check(any("dc:title 为空" in t for t in texts), "未修复时报出空书名")
    check(any("无法解析" in t for t in texts), "未修复时报出坏正文")

    logs = s.repair()
    check(any("重新编号" in x for x in logs), "重新编号重复的清单编号")
    check(any("合并" in x for x in logs), "合并重复登记的条目")
    check(any("必填元数据" in x for x in logs), "补上必填元数据")
    check(any("封面标记" in x for x in logs), "清理悬空封面标记")
    check(any("补登记" in x for x in logs), "补登记未入清单的文件")
    check(any("清洗" in x for x in logs), "清洗无法解析的正文")

    # 一次撤销退回全部改动
    s.undo()
    check(any(p["key"] == "dup_id" for p in s.repair_plan()), "修复可撤销")
    check(any(p["key"] == "broken_xml" for p in s.repair_plan()), "坏正文修复可撤销")
    s.repair()

    good = os.path.join(tmp, "dirty2-fixed.epub")
    rep = s.export(good)
    assert_no_errors(rep["issues"], "修复后导出")
    files, _ = read_zip(good)
    opf = text_of(files, "OEBPS/content.opf")
    check('id="ch01-2"' in opf, "重复 id 已重新编号")
    check('idref="ch01-2"' in opf, "spine 引用跟着改到新 id")
    check('id="ch04b"' not in opf and 'idref="ch04b"' not in opf, "重复登记已合并")
    check('content="no-such-id"' not in opf, "悬空封面标记已清理")
    check("unused.css" in opf, "未登记文件已补进清单")
    check("<dc:title></dc:title>" not in opf and "<dc:language></dc:language>" not in opf,
          "空的必填元数据已补默认值")
    body = text_of(files, "OEBPS/Text/ch03.xhtml")
    check("&nbsp;" not in body and "& 裸连" not in body,
          "HTML 实体与裸 & 已清洗")
    check("<br/>空元素" in body, "空元素已自闭合")
    assert_xml_ok(files, "修复后")

    # 清洗是确定性改写：解析结果能过，正文含义不变
    check("坏" in body and "空元素" in body, "清洗不动正文文字")


def test_review_fixes_2(tmp):
    """2026-11-14 代码审查修复回归：导出只读、降级卷、远程资源、覆盖保存索引。"""
    print("[38] 结构审查修复回归")

    def snapshot(s):
        return (len(s.new_files), len(s.new_manifest), len(s.spine_append),
                s.undo_depth, s.dirty, len(s.swallowed_groups()))

    # -- 1. 卷正文页失效被 repair 降级后，导出仍保留卷名与全部子章 --
    s = E.Session(os.path.join(FIX, "book3.epub"))
    s.toc[0].file = "OEBPS/Text/lost.xhtml"
    kids = [c.title for c in s.toc[0].children]
    s.repair()
    check(s.toc[0].file != "OEBPS/Text/lost.xhtml", "失效卷链接已摘掉")
    eq([c.title for c in s.toc[0].children], kids, "降级后子章未丢")
    out = os.path.join(tmp, "r2-downgrade.epub")
    rep = s.export(out)
    assert_no_errors(rep["issues"], "降级卷导出")
    files, _ = read_zip(out)
    nav = text_of(files, "OEBPS/nav.xhtml")
    check("第一卷 试炼" in nav, "降级卷仍写进 nav")
    check(all(k in nav for k in kids), "降级卷的子章全部写进 nav")
    check(not any("空大标题" in w for w in rep["warnings"]), "没有误报空大标题")
    s.book.close()

    # -- 2. dry-run / 另存为都不改动会话；两次报告同源 --
    s = E.Session(os.path.join(FIX, "book3.epub"))
    g = E.Node("group", "新卷")
    g.children.append(E.Node("doc", "新章", s.toc[0].children[0].file, ""))
    s.toc.append(g)
    before = snapshot(s)
    dry = s.export(os.devnull, dry_run=True)
    eq(snapshot(s), before, "dry-run 完全不改动会话")
    real = s.export(os.path.join(tmp, "r2-export.epub"))
    eq(snapshot(s), before, "另存为同样不改动会话")
    eq(dry["volume_pages"], real["volume_pages"], "两种导出的卷页一致")
    eq(dry["added_files"], real["added_files"], "两种导出的新增文件一致")
    check(not s.dirty and s.undo_depth == 0, "导出不产生未保存状态、不占撤销步")
    s.book.close()

    # -- 3. repair() 不误删合法的远程 manifest 项 --
    remote = os.path.join(tmp, "r2-remote.epub")
    with zipfile.ZipFile(os.path.join(FIX, "book3.epub")) as zin, \
            zipfile.ZipFile(remote, "w") as zout:
        for it in zin.infolist():
            data = zin.read(it.filename)
            if it.filename.endswith("content.opf"):
                data = data.decode("utf-8").replace(
                    "</manifest>",
                    '<item id="remote-css" href="https://cdn.example.com/a.css"'
                    ' media-type="text/css" properties="remote-resources"/></manifest>'
                ).encode("utf-8")
            zout.writestr(it, data)
    s = E.Session(remote)
    s.repair()
    check(any(m["id"] == "remote-css" for m in s.book.manifest),
          "修复后远程资源仍在清单里")
    rep = s.export(os.path.join(tmp, "r2-remote-out.epub"))
    assert_no_errors(rep["issues"], "含远程资源的书修复后导出")
    files, _ = read_zip(os.path.join(tmp, "r2-remote-out.epub"))
    check("remote-css" in text_of(files, "OEBPS/content.opf"),
          "导出包仍登记远程资源")
    s.book.close()

    # -- 4. 覆盖保存后 EpubBook 的 ZIP 索引必须重建 --
    inplace = os.path.join(tmp, "r2-inplace.epub")
    shutil.copy2(os.path.join(FIX, "book3.epub"), inplace)
    s = E.Session(inplace)
    info = s.add_chapter("新章节", "这是一段正文。")
    s.export(inplace)
    check(s.book.has(info["path"]), "覆盖保存后 has() 能查到新文件")
    with zipfile.ZipFile(inplace) as z:
        eq(len(s.book.order), len(z.namelist()), "order 与实际 ZIP 条目数一致")
        check(info["path"] in z.namelist(), "新章节确实写进了包")
    assert_no_errors(s.export(os.devnull, dry_run=True)["issues"], "覆盖保存后再次导出")
    s.book.close()

    # -- 5. close() 之后按需重开，text() 与 read() 都可用 --
    b = E.EpubBook(os.path.join(FIX, "book3.epub"))
    first = b.read(b.opf_path)
    b.close()
    eq(len(b.text("META-INF/container.xml")) > 0, True,
       "close 后 text() 自动重开")
    eq(b.read(b.opf_path), first, "close 后 read() 自动重开")
    b.close()


def test_atomic_replace_retry(tmp):
    print("[40] D12 写盘重试与临时文件清理")
    tmp_path = os.path.join(tmp, "retry.epub.tmp")
    out_path = os.path.join(tmp, "retry.epub")
    with open(tmp_path, "wb") as fh:
        fh.write(b"payload")

    real_replace = E.os.replace
    calls = []

    def flaky(src, dst):
        calls.append((src, dst))
        if len(calls) <= 2:
            err = OSError(5, "Access is denied")
            err.winerror = 5
            raise err
        return real_replace(src, dst)

    try:
        E.os.replace = flaky
        E._atomic_replace(tmp_path, out_path, attempts=5)
    finally:
        E.os.replace = real_replace
    eq(len(calls), 3, "os.replace 前两次 WinError 5 后第三次成功")
    check(os.path.exists(out_path), "重试成功后目标文件存在")
    check(not os.path.exists(tmp_path), "成功后 .tmp 已被引擎消费，不残留")
    with open(out_path, "rb") as fh:
        eq(fh.read(), b"payload", "重试成功后目标文件内容正确")

    # 全部失败：抛可读错误，且不留 .tmp
    tmp_path2 = os.path.join(tmp, "fail.epub.tmp")
    out_path2 = os.path.join(tmp, "fail.epub")
    with open(tmp_path2, "wb") as fh:
        fh.write(b"payload")

    calls2 = []

    def always_fail(src, dst):
        calls2.append((src, dst))
        err = OSError(5, "Access is denied")
        err.winerror = 5
        raise err

    try:
        E.os.replace = always_fail
        try:
            E._atomic_replace(tmp_path2, out_path2, attempts=3)
        except PermissionError as exc:
            check("占用" in str(exc) and "写入失败" in str(exc),
                  "全失败抛可读错误（%s）" % exc)
        else:
            check(False, "os.replace 全失败应抛 PermissionError")
    finally:
        E.os.replace = real_replace
    eq(len(calls2), 3, "全失败时按 attempts 次数重试")
    check(not os.path.exists(tmp_path2), "全失败后清理 .tmp，不残留")


def test_href_roundtrip(tmp):
    print("[41] href 与 ZIP 条目名必须可逆（百分号 / 井号 / 空格）")
    # 这条是 2026-12-05 那次「校验报告反复出现同样两条警告」的回归测试：
    # 修复器在解码后的路径空间里做判断，落盘却照抄条目名，于是每轮都在
    # 「删条目 → 补条目」之间循环。断言修一次就必须清零，且导出不撤销修复。

    def build(name, entries, hrefs=None):
        """entries: 包内真实条目名；hrefs: 与之一一对应的 href（缺省照抄条目名）"""
        if hrefs is None:
            hrefs = list(entries)
        path = os.path.join(tmp, name + ".epub")
        container = (b'<?xml version="1.0" encoding="UTF-8"?><container version="1.0" '
                     b'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                     b'<rootfile full-path="OEBPS/content.opf" '
                     b'media-type="application/oebps-package+xml"/></rootfiles></container>')
        items = "".join('<item id="i%d" href="%s" media-type="image/jpeg"/>' % (k, h)
                        for k, h in enumerate(hrefs))
        opf = ('<?xml version="1.0" encoding="UTF-8"?>'
               '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
               '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
               '<dc:identifier id="uid">urn:uuid:11111111-2222-3333-4444-555555555555</dc:identifier>'
               '<dc:title>t</dc:title><dc:language>zh</dc:language>'
               '<meta property="dcterms:modified">2026-12-05T10:00:00Z</meta></metadata><manifest>'
               '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
               '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
               '<item id="ch1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>' + items +
               '</manifest><spine toc="ncx"><itemref idref="ch1"/></spine></package>')
        nav = ('<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml" '
               'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>t</title></head><body>'
               '<nav epub:type="toc"><ol><li><a href="Text/ch1.xhtml">c1</a></li></ol></nav>'
               '</body></html>')
        ncx = ('<?xml version="1.0" encoding="UTF-8"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" '
               'version="2005-1"><head><meta name="dtb:uid" content="x"/></head><docTitle><text>t</text>'
               '</docTitle><navMap><navPoint id="p1" playOrder="1"><navLabel><text>c1</text></navLabel>'
               '<content src="Text/ch1.xhtml"/></navPoint></navMap></ncx>')
        ch = ('<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
              '<head><title>c1</title></head><body><p>hi</p></body></html>')
        if os.path.exists(path):
            os.remove(path)
        with zipfile.ZipFile(path, "w") as z:
            zi = zipfile.ZipInfo("mimetype")
            zi.compress_type = zipfile.ZIP_STORED
            z.writestr(zi, "application/epub+zip")
            z.writestr("META-INF/container.xml", container)
            z.writestr("OEBPS/content.opf", opf.encode("utf-8"))
            z.writestr("OEBPS/nav.xhtml", nav.encode("utf-8"))
            z.writestr("OEBPS/toc.ncx", ncx.encode("utf-8"))
            z.writestr("OEBPS/Text/ch1.xhtml", ch.encode("utf-8"))
            for h in entries:
                z.writestr("OEBPS/" + h, b"\xff\xd8\xff\xd9")
        return path

    # 0) 双射不变量：条目名 → href → 条目名
    for name in ("OEBPS/33%28004%29.jpg", "OEBPS/a#1.jpg", "OEBPS/a b.jpg",
                 "OEBPS/Text/第 一 章.xhtml", "OEBPS/100%.png"):
        eq(E.resolve_entry("", E.href_for(name), {name}), (name, ""),
           "href 与条目名可逆：%s" % name)

    # 1a) href 照抄条目名（含字面 %）：编辑器必须能打开它，但自检必须**如实**
    #     报「按 URL 语义找不到」（EPUBCheck 判 RSC-001），且一键修复能修好。
    #     以前这里断言「零告警」——那等于让自检用容错解析判合规，结果就是
    #     内部 0 错误、EPUBCheck 报错，用户拿着「通过」的报告导出了坏书。
    literal = build("literal", ["33%28004%29.jpg"])
    sl = E.Session(literal)
    eq([n.file for n in sl.toc], ["OEBPS/Text/ch1.xhtml"], "目录条目照常解析（只有那张图片的 href 不合规）")
    # 严格解析必须判它不合规（EPUBCheck 判 RSC-001）
    eq(E.resolve_strict("OEBPS", "33%28004%29.jpg"), ("OEBPS/33(004).jpg", ""),
       "严格解析按 URL 语义解码（得到 33(004).jpg，包内没有）")
    # 但导出会先把 href 规范成合法 URL，写出去的文件是合规的，并如实告知用户
    rep_l = sl.export(os.devnull, dry_run=True)
    texts = [i["text"] for i in rep_l["issues"] if i["level"] != "ok"]
    eq([i["text"] for i in rep_l["issues"] if i["level"] == "error"], [],
       "导出时已把 href 规范化，自检零 error（%s）" % texts)
    check(any("规范成合法 URL" in t for t in texts),
          "并在报告里如实说明改写了几个 href：%s" % texts)
    check(not any("未登记" in t for t in texts),
          "不再误报「未登记到 manifest」：%s" % texts)
    sl.book.close()

    # 1b) 截图同款：href 里是「%28 写多了一个 0」的错拼，解码后才和真条目撞车
    shot = build("shot", ["OEBPS/33(0004).jpg", "OEBPS/33%28004%29.jpg"],
                 ["OEBPS/33(0004).jpg", "OEBPS/33%280004%29.jpg"])
    s = E.Session(shot)
    before = s.export(os.devnull, dry_run=True)
    warns = [i["text"] for i in before["issues"] if i["level"] == "warn"]
    check(any("被重复登记" in t for t in warns), "复现「文件被重复登记」警告（%s）" % warns[:2])
    check(any("未登记到 manifest" in t for t in warns), "复现「未登记到 manifest」警告")
    logs = s.repair()
    eq(s.repair_plan(), [], "修一次就清零，不再反复出现（%s）" % logs)
    out = os.path.join(tmp, "shot-out.epub")
    rep = s.export(out)
    eq(rep["pruned_manifest"], 0, "导出不得撤销修复新增的条目")
    eq([i["text"] for i in rep["issues"] if i["level"] != "ok"], [], "修复后导出零告警")
    files, _ = read_zip(out)
    opf = text_of(files, "OEBPS/content.opf")
    check("33%2528004%2529.jpg" in opf, "字面百分号按 URL 规则编码成 %25")
    check("OEBPS/OEBPS/33%28004%29.jpg" in files, "原始条目一个都没丢")
    s.book.close()

    # 2) 幂等：再修三次不应有任何动作
    s2 = E.Session(out)
    for _ in range(3):
        eq(s2.repair(), [], "重复修复必须无操作")
    s2.book.close()

    # 3) 裸空格 / 井号：href 必须规范化，文件名不动
    for name, expect in (("a b.jpg", "a%20b.jpg"), ("a#1.jpg", "a%231.jpg")):
        p = build("one", [name])
        s3 = E.Session(p)
        s3.repair()
        o = os.path.join(tmp, "one-out.epub")
        rep3 = s3.export(o)
        f3, _ = read_zip(o)
        opf3 = text_of(f3, "OEBPS/content.opf")
        check('href="%s"' % expect in opf3, "%s 的 href 规范成 %s" % (name, expect))
        check("OEBPS/" + name in f3, "%s 的文件名没有被改动" % name)
        eq([i["text"] for i in rep3["issues"] if i["level"] == "error"], [],
           "%s 修复后无 error" % name)
        s3.book.close()

    # 4) 两个拼写在 URL 语义下指向同一文件：合并后包内两个真实文件都必须还在
    diff = build("diff", ["a b.jpg", "a%20b.jpg"])
    s4 = E.Session(diff)
    s4.repair()
    eq(s4.repair_plan(), [], "两个拼写的书也能修到清零")
    o4 = os.path.join(tmp, "diff-out.epub")
    rep4 = s4.export(o4)
    f4, _ = read_zip(o4)
    check("OEBPS/a b.jpg" in f4 and "OEBPS/a%20b.jpg" in f4,
          "两个真实文件都还在包里（%s）" % sorted(n for n in f4 if n.endswith(".jpg")))
    eq([i["text"] for i in rep4["issues"] if i["level"] != "ok"], [], "修复后导出零告警")
    s4.book.close()


def test_review_fixes_3(tmp):
    """[42] 2026-12-05 全量审查修复回归

    覆盖审查报告里的 H1/H2/M1/M2/M3/M4/M5 与 L2/L3/L4：
    nav/NCX 与 manifest 用同一套 href 解析、合规判定用严格解析、
    landmarks 不被误删、counts 缓存跟得上嵌套变化、媒体类型表统一、
    已压缩资源不重压缩、并发保存不再抢文件、repair 不做无谓扫描。
    """
    print("[42] 全量审查修复回归（nav 解析 / 严格合规 / landmarks / 缓存 / 压缩）")

    def build(name, entries, hrefs=None, manifest=None, nav=None, extra_files=None):
        path = os.path.join(tmp, name + ".epub")
        container = (b'<?xml version="1.0" encoding="UTF-8"?><container version="1.0" '
                     b'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                     b'<rootfile full-path="OEBPS/content.opf" '
                     b'media-type="application/oebps-package+xml"/></rootfiles></container>')
        if hrefs is None:
            hrefs = list(entries)
        items = "".join('<item id="i%d" href="%s" media-type="image/jpeg"/>' % (k, h)
                        for k, h in enumerate(hrefs))
        opf = ('<?xml version="1.0" encoding="UTF-8"?>'
               '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
               '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
               '<dc:identifier id="uid">urn:uuid:11111111-2222-3333-4444-555555555555</dc:identifier>'
               '<dc:title>t</dc:title><dc:language>zh</dc:language>'
               '<meta property="dcterms:modified">2026-12-05T10:00:00Z</meta></metadata><manifest>'
               '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
               '<item id="ch1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>'
               + (manifest or "") + items +
               '</manifest><spine><itemref idref="ch1"/></spine></package>')
        if nav is None:
            nav = ('<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml" '
                   'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>t</title></head><body>'
                   '<nav epub:type="toc"><ol><li><a href="Text/ch1.xhtml">c1</a></li></ol></nav>'
                   '</body></html>')
        ch = ('<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
              '<head><title>c1</title></head><body><p>hi</p></body></html>')
        if os.path.exists(path):
            os.remove(path)
        with zipfile.ZipFile(path, "w") as z:
            zi = zipfile.ZipInfo("mimetype")
            zi.compress_type = zipfile.ZIP_STORED
            z.writestr(zi, "application/epub+zip")
            z.writestr("META-INF/container.xml", container)
            z.writestr("OEBPS/content.opf", opf.encode("utf-8"))
            z.writestr("OEBPS/nav.xhtml", nav.encode("utf-8"))
            z.writestr("OEBPS/Text/ch1.xhtml", ch.encode("utf-8"))
            for h in entries:
                z.writestr("OEBPS/" + h, b"\xff\xd8\xff\xd9")
            for n, data in (extra_files or {}).items():
                z.writestr(n, data)
        return path

    # 1) H1：nav 里「照抄条目名」的 href 必须与 manifest 一样解析成功，
    #    修复器不得据此删掉目录条目
    shot_nav = ('<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml" '
                'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>t</title></head><body>'
                '<nav epub:type="toc"><ol><li><a href="Text/a%2520b.xhtml">c2</a></li></ol></nav>'
                '</body></html>')
    p = build("navpct", ["Text/a%20b.xhtml"], hrefs=["Text/a%2520b.xhtml"], nav=shot_nav)
    s = E.Session(p)
    eq([n.file for n in s.toc], ["OEBPS/Text/a%20b.xhtml"],
       "nav 侧按同一套规则解析出真实条目名")
    eq(s.repair_plan(), [], "href 写法正确时不产生任何修复项（%s）" % s.repair_plan())
    logs = s.repair()
    eq([n.file for n in s.toc], ["OEBPS/Text/a%20b.xhtml"],
       "repair 不得删掉 nav 解析正确的目录条目（%s）" % logs)
    s.book.close()

    # 2) H1 安全网：即使真的全指向缺失文件，也不能把目录删空
    dead_nav = shot_nav.replace("Text/a%2520b.xhtml", "Text/gone.xhtml")
    p2 = build("alldead", ["Text/a%20b.xhtml"], hrefs=["Text/a%20b.xhtml"], nav=dead_nav)
    s2 = E.Session(p2)
    logs2 = s2.repair()
    check(len(s2.toc) > 0, "修复器绝不把目录删空（%s）" % logs2)
    check(any("放弃目录层改动" in t for t in logs2),
          "删空时给出明确警告而不是静默清空（%s）" % logs2)
    s2.book.close()

    # 3) H2：合规判定用严格解析（不回退），导出时自动规范化并告知
    eq(E.resolve_strict("", "a%20b.jpg"), ("a b.jpg", ""),
       "严格解析解码一次、不回退字面名")
    eq(E.resolve_entry("", "a%20b.jpg", {"a%20b.jpg"}), ("a%20b.jpg", ""),
       "容错解析（编辑器打开别人的书用）仍能认出字面条目名")
    p3 = build("strict", ["a%20b.jpg"], hrefs=["a%20b.jpg"])
    s3 = E.Session(p3)
    rep3 = s3.export(os.devnull, dry_run=True)
    eq([i["text"] for i in rep3["issues"] if i["level"] == "error"], [],
       "导出产物零 error（href 已被规范化）")
    check(any("规范成合法 URL" in i["text"] for i in rep3["issues"]),
          "报告里说明改写了 href（%s）" % [i["text"] for i in rep3["issues"]])
    s3.book.close()

    # 4) M1：landmarks 指向「在 spine 但不在 TOC」的合法页面，导出后不得被删
    lm_nav = ('<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml" '
              'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>t</title></head><body>'
              '<nav epub:type="toc"><ol><li><a href="Text/ch1.xhtml">c1</a></li></ol></nav>'
              '<nav epub:type="landmarks"><ol>'
              '<li><a epub:type="cover" href="Text/cover.xhtml">封面</a></li></ol></nav>'
              '</body></html>')
    p4 = build("lm", [], manifest='<item id="cover" href="Text/cover.xhtml" '
               'media-type="application/xhtml+xml"/>', nav=lm_nav,
               extra_files={"OEBPS/Text/cover.xhtml": (
                   '<?xml version="1.0" encoding="UTF-8"?><html '
                   'xmlns="http://www.w3.org/1999/xhtml"><head><title>cover</title>'
                   '</head><body><p>cover</p></body></html>').encode("utf-8")})
    s4 = E.Session(p4)
    out4 = os.path.join(tmp, "lm-out.epub")
    s4.export(out4)
    f4, _ = read_zip(out4)
    check("cover.xhtml" in text_of(f4, "OEBPS/nav.xhtml"),
          "landmarks 里的封面页链接保留（不被当死链删）")
    s4.book.close()

    # 5) M2：counts 缓存必须跟得上嵌套结构变化
    p5 = build("cnt", [])
    s5 = E.Session(p5)
    s5.toc = [E.Node("group", "G")]
    s5.toc[0].children = [E.Node("doc", "d", "OEBPS/Text/ch1.xhtml")]
    s5.invalidate_counts()
    c1 = dict(s5.counts())
    s5.toc[0].children[0].children = [E.Node("doc", "深一层", "OEBPS/Text/ch1.xhtml")]
    s5.touch_structure()
    c2 = dict(s5.counts())
    eq((c1["groups"], c1["docs"]), (1, 1), "初始统计")
    eq((c2["groups"], c2["docs"]), (2, 1), "嵌套变化后统计立即更新（groups 1→2）")
    s5.book.close()

    # 6) M3：媒体类型表统一，.avif/.bmp/.m4a 能补登记
    p6 = build("media", [], extra_files={
        "OEBPS/Images/pic.avif": b"\x00\x00\x00\x1cftypavif" + b"0" * 20,
        "OEBPS/Images/pic.bmp": b"BM" + b"0" * 20,
        "OEBPS/Images/song.m4a": b"\x00\x00\x00\x1cftypM4A " + b"0" * 20,
    })
    s6 = E.Session(p6)
    logs6 = s6.repair()
    opf6 = s6.book.opf_text
    check("pic.avif" in opf6 and "pic.bmp" in opf6 and "song.m4a" in opf6,
          "avif/bmp/m4a 都被补登记（%s）" % logs6)
    check(not any("无法识别" in t for t in logs6), "不再误报「类型无法识别」")
    s6.book.close()

    # 7) M4：已压缩资源用 STORE，其余沿用源条目压缩方式
    p7 = build("cmp", [], extra_files={"OEBPS/Images/x.jpg": b"\xff\xd8\xff" + bytes(4096)})
    s7 = E.Session(p7)
    out7 = os.path.join(tmp, "cmp-out.epub")
    s7.export(out7)
    with zipfile.ZipFile(out7) as z:
        check(z.getinfo("OEBPS/Images/x.jpg").compress_type == zipfile.ZIP_STORED,
              "JPEG 用 STORE（不再白烧 CPU 重压缩）")
        # 非媒体条目沿用源条目的压缩方式（这本书源里是 STORE，导出也是 STORE）：
        # 好处是「没改过的书导出后体积不变」，不会因为工具换了就整本重压一遍。
        with zipfile.ZipFile(p7) as src_z:
            src_type = src_z.getinfo("OEBPS/Text/ch1.xhtml").compress_type
        check(z.getinfo("OEBPS/Text/ch1.xhtml").compress_type == src_type,
              "非媒体条目沿用源条目的压缩方式（%d）" % src_type)
    s7.book.close()

    # 8) L2：repair 在无实际动作时既不置脏也不占撤销步
    p8 = build("noop", [])
    s8 = E.Session(p8)
    depth0, dirty0 = s8.undo_depth, s8.dirty
    eq(s8.repair(), [], "没有可修项时不产生日志")
    eq((s8.undo_depth, s8.dirty), (depth0, dirty0), "不占撤销步、不置脏")
    s8.book.close()

    # 9) M5：覆盖保存期间并发读同一本书不应失败
    import threading as _th
    p9 = build("conc", [])
    s9 = E.Session(p9)
    errs9 = []
    stop9 = _th.Event()

    def _reader():
        while not stop9.is_set():
            try:
                s9.book.read("OEBPS/Text/ch1.xhtml")
            except Exception as exc:      # noqa: BLE001 - 记下即可
                errs9.append("%s: %s" % (type(exc).__name__, exc))
                return

    th = _th.Thread(target=_reader, daemon=True)
    th.start()
    try:
        for _ in range(3):
            s9.export(p9, touch_modified=False)
    except Exception as exc:              # noqa: BLE001
        errs9.append("export: %s" % exc)
    stop9.set()
    th.join(timeout=2)
    eq(errs9, [], "并发读 + 覆盖保存不再互相抢文件（%s）" % errs9[:2])
    s9.book.close()


def _build_messy_epub(path):
    """合成一本「什么毛病都有」的 EPUB2：旧元数据 / 坏清单 / 坏 spine / 坏文档头 /
    文件名含空格 / 未登记资源 / 非法 UUID / 未声明前缀。返回生成的文件路径。"""
    opf = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="missing-id" xmlns:opf="http://www.idpf.org/2007/opf">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:identifier id="isbn">urn:uuid:aaaa</dc:identifier>
    <dc:title id="t1"></dc:title>
    <dc:creator opf:file-as="Zhang San" opf:role="aut">张三</dc:creator>
    <dc:language>zh_CN</dc:language>
    <dc:publisher>   </dc:publisher>
    <dc:subject></dc:subject>
    <dc:date>2020年5月1日</dc:date>
    <dc:description>简介</dc:description>
    <meta name="cover" content="covimg"/>
    <meta name="calibre:series" content="测试丛书"/>
    <meta name="calibre:series_index" content="2"/>
    <meta property="calibre:rating">5</meta>
    <meta property="dcterms:modified" content="2020-01-01T00:00:00Z"/>
    <meta property="vendor:foo" content="bar"/>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="css" href="Styles/style.css" media-type="text/css"/>
    <item id="1bad" href="Text/ch 01.xhtml" media-type="text/html"/>
    <item id="ch2" href="Text/ch02.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch2dup" href="Text/ch02.xhtml" media-type="application/xhtml+xml"/>
    <item id="gone" href="Text/missing.xhtml" media-type="application/xhtml+xml"/>
    <item id="covimg" href="Images/cover.png" media-type="image/png"/>
    <item id="ch3" href="Text/ch03.xhtml" media-type="application/xhtml+xml" properties="nav cover-image bogus"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="gone"/>
    <itemref idref="1bad"/>
    <itemref idref="ch2"/>
    <itemref idref="ch2"/>
    <itemref idref="ch3" linear="maybe"/>
    <itemref idref="nope"/>
  </spine>
  <guide>
    <reference type="text" title="正文" href="Text/ch 01.xhtml"/>
    <reference type="cover" title="封面" href="Images/cover.png"/>
    <reference type="toc" title="目录" href="Text/ch02.xhtml"/>
  </guide>
</package>
'''
    ncx = '''<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head><meta name="dtb:uid" content="urn:uuid:WRONG"/></head>
  <docTitle><text>旧书</text></docTitle>
  <navMap><navPoint id="n1" playOrder="1"><navLabel><text>旧章</text></navLabel>
  <content src="Text/ch02.xhtml"/></navPoint></navMap>
</ncx>
'''
    ch1 = '''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" "http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">
<html>
<head>
  <meta http-equiv="Content-Type" content="text/html; charset=utf-8"/>
  <link rel="stylesheet" type="text/css" href="../Styles/style.css"/>
</head>
<body>
  <h1>第一章 风起</h1>
  <p>正文第一段&nbsp;带实体 &amp; 符号。</p>
  <svg viewBox="0 0 10 10"><rect width="10" height="10"/></svg>
</body>
</html>
'''  # 无 xmlns、无 title、&nbsp; 未定义实体、内联 SVG 无命名空间
    ch2 = '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
  <title>  </title>
  <script>var a = 1;</script>
  <style>p { background: url("../Images/cover.png"); }</style>
</head>
<body>
  <p>第二章正文。<a href="ch 01.xhtml">上一章</a></p>
</body>
</html>
'''
    ch3 = '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>第三章 归途</title></head>
<body><p>第三章正文，不是目录。</p>
  <math><mi>x</mi><mo>+</mo><mn>1</mn></math>
</body>
</html>
'''
    container = '''<?xml version="1.0" encoding="utf-8"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="text/plain"/>
  </rootfiles>
</container>
'''
    with zipfile.ZipFile(path, "w") as z:
        zi = zipfile.ZipInfo("mimetype", date_time=(2020, 1, 1, 0, 0, 0))
        zi.compress_type = zipfile.ZIP_STORED
        z.writestr(zi, "application/epub+zip")
        for name, data in (
                ("META-INF/container.xml", container),
                ("OEBPS/content.opf", opf),
                ("OEBPS/toc.ncx", ncx),
                ("OEBPS/Styles/style.css",
                 'body { margin: 1em; }\n.x { background: url("../Images/cover.png"); }\n'),
                ("OEBPS/Text/ch 01.xhtml", ch1),
                ("OEBPS/Text/ch02.xhtml", ch2),
                ("OEBPS/Text/ch03.xhtml", ch3),
                ("OEBPS/extra/orphan.css", "p { color: #333; }\n"),
                ("OEBPS/Images/cover.png", PNG_BYTES),
                ("OEBPS/Images/orphan.png", PNG_BYTES),
                ("OEBPS/Images/big pic.png", PNG_BYTES)):
            z.writestr(name, data)
    return path


def _build_remote_epub(path):
    """最小 EPUB3：正文引用远程图片、CSS 引用远程字体（验证 remote-resources 标注）"""
    opf = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id" xml:lang="en">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="id">urn:uuid:12345678-1234-4234-8234-123456789abc</dc:identifier>
    <dc:title>Remote</dc:title>
    <dc:language>en</dc:language>
    <meta property="dcterms:modified">2020-01-01T00:00:00Z</meta>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ch1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="css" href="Styles/a.css" media-type="text/css"/>
  </manifest>
  <spine><itemref idref="ch1"/></spine>
</package>
'''
    nav = '''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><meta charset="utf-8"/><title>Contents</title></head>
<body><nav epub:type="toc" id="toc"><ol><li><a href="Text/ch1.xhtml">One</a></li></ol></nav></body>
</html>
'''
    ch1 = '''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head><meta charset="utf-8"/><title>One</title><link rel="stylesheet" type="text/css" href="../Styles/a.css"/></head>
<body><p>Hello</p><img src="https://example.com/a.png" alt="x"/></body>
</html>
'''
    container = '''<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
'''
    with zipfile.ZipFile(path, "w") as z:
        zi = zipfile.ZipInfo("mimetype", date_time=(2020, 1, 1, 0, 0, 0))
        zi.compress_type = zipfile.ZIP_STORED
        z.writestr(zi, "application/epub+zip")
        for name, data in (("META-INF/container.xml", container),
                           ("OEBPS/content.opf", opf), ("OEBPS/nav.xhtml", nav),
                           ("OEBPS/Text/ch1.xhtml", ch1),
                           ("OEBPS/Styles/a.css",
                            "@font-face{font-family:x;src:url(https://example.com/a.woff);}\n")):
            z.writestr(name, data)
    return path


def _epubcheck_available():
    import glob as _glob
    hits = sorted(_glob.glob(os.path.join(ROOT, "_research", "epubcheck",
                                         "epubcheck-*", "epubcheck.jar")))
    return hits[-1] if (hits and E.find_java()) else None


def _assert_epubcheck_clean(out, label):
    jar = _epubcheck_available()
    if not jar:
        return
    old = os.environ.get("EPUBCHECK_JAR")
    os.environ["EPUBCHECK_JAR"] = jar
    try:
        issues = E.run_epubcheck(out)
    finally:
        if old is None:
            os.environ.pop("EPUBCHECK_JAR", None)
        else:
            os.environ["EPUBCHECK_JAR"] = old
    bad = [i["text"] for i in issues if i["level"] in ("error", "warn")]
    check(not bad, "%s EPUBCheck 复核 0 error 0 warn：%s" % (label, bad[:2]))


def test_standardize(tmp):
    print("[43] EPUB 3 标准化（校验页 / CLI 共用的引擎能力）")

    # ---- A. EPUB2 → EPUB3：版本 / nav / guide / 正文文档头 / 封面 / 会话编辑保留 ----
    s = E.Session(os.path.join(FIX, "book2.epub"))
    plan = s.standardize_plan()
    check(plan["needed"] and not plan["blocked"], "EPUB2 需要标准化")
    eq((plan["from"], plan["to"]), ("2.0", "3.0"), "标准化目标 3.0")
    keys = {i["key"] for i in plan["items"]}
    check({"version", "nav_create", "guide", "xhtml", "orphan"} <= keys,
          "计划覆盖版本/新建 nav/guide 迁移/正文文档/补登记（%s）" % sorted(keys))
    eq(plan["warnings"], [], "标准书没有额外警告")

    s.rename("1.1", "第一章 改名后的初见")          # 会话内的编辑必须保留
    depth = s.undo_depth
    res = s.standardize()
    check(res["changed"] and len(res["changes"]) == len(plan["items"]),
          "standardize 执行了计划里的各项")
    eq(s.undo_depth, depth + 1, "整批标准化只占一步撤销")
    eq((s.book.version, s.book.nav_path), ("3.0", "OEBPS/nav.xhtml"),
       "会话内版本与 nav 路径已更新")
    plan2 = s.standardize_plan()
    check(not plan2["needed"] and plan2["total"] == 0,
          "标准化后计划为空（幂等，%s）" % [i["label"] for i in plan2["items"]])
    again = s.standardize()
    check(not again["changed"], "已是标准结构时不再改动")
    eq(s.undo_depth, depth + 1, "无需改动时不占撤销步")
    check(s.dirty, "标准化后会话标记为已修改")

    out2 = os.path.join(tmp, "std-book2.epub")
    rep = s.export(out2)
    assert_no_errors(rep["issues"], "标准化 book2 自检")
    check(not [i for i in rep["issues"] if i["level"] == "warn"],
          "标准化 book2 自检无警告：%s" % [i["text"] for i in rep["issues"] if i["level"] == "warn"])
    files, _infos = read_zip(out2)
    assert_xml_ok(files, "标准化 book2")
    opf = text_of(files, "OEBPS/content.opf")
    check('version="3.0"' in opf, "OPF 写成 3.0")
    check("dcterms:modified" in opf, "补了 dcterms:modified")
    check('properties="cover-image"' in opf and "extra-cover" in opf,
          "未登记的封面图补登记并标 cover-image")
    check('properties="nav"' in opf, "manifest 标出 nav")
    check("<guide" not in opf, "旧式 guide 已迁移移除")
    check('xml:lang="zh-CN"' in opf, "package 补 xml:lang")
    check("belongs-to-collection" not in opf, "没有丛书信息时不凭空造集合元数据")
    nav = text_of(files, "OEBPS/nav.xhtml")
    check('epub:type="toc"' in nav and 'epub:type="landmarks"' in nav, "nav 含 toc 与 landmarks")
    check('epub:type="bodymatter"' in nav and "Text/ch01.xhtml" in nav,
          "landmarks 指向 spine 里的正文")
    check("xmlns:epub" in nav and 'xml:lang="zh-CN"' in nav and '<meta charset="utf-8"/>' in nav,
          "nav 文档头规范（命名空间 / lang / charset）")
    check("第一章 改名后的初见" in nav, "会话内改名保留在 nav 里")
    ch1 = text_of(files, "OEBPS/Text/ch01.xhtml")
    check("<!DOCTYPE html>" in ch1 and "XHTML 1.1" not in ch1, "正文 DOCTYPE 改为 HTML5")
    check('xmlns="http://www.w3.org/1999/xhtml"' in ch1 and "xml:lang" in ch1
          and "lang=" in ch1, "正文补命名空间与 lang")
    check('<meta charset="utf-8"/>' in ch1 and "http-equiv" not in ch1,
          "charset 改为 HTML5 写法")
    check(ch1.count("<title>") == 1 and "<title></title>" not in ch1, "正文标题存在且非空")
    check("OEBPS/toc.ncx" in files, "保留 NCX 兼容旧阅读器")
    _assert_epubcheck_clean(out2, "book2 标准化产物")

    # 撤销 / 重做：版本号、nav 路径、文件全部回滚，且不动用户的改名
    s.undo()
    eq((s.book.version, s.book.nav_path), ("2.0", None), "撤销后版本与 nav 路径回滚")
    check("OEBPS/nav.xhtml" not in s.new_files, "撤销后会话里不再有 nav")
    check(s.toc[0].children[0].title == "第一章 改名后的初见", "撤销标准化不撤销用户的改名")
    s.redo()
    eq((s.book.version, s.book.nav_path), ("3.0", "OEBPS/nav.xhtml"), "重做恢复标准化")
    check("OEBPS/nav.xhtml" in s.new_files, "重做后 nav 回到会话")
    s.book.close()

    # 重新打开已标准化的产物：无需再标准化；无改动时不置脏、不占撤销步
    s_re = E.Session(out2)
    p_re = s_re.standardize_plan()
    check(not p_re["needed"], "标准化产物重新打开后无需再标准化（%s）"
          % [i["label"] for i in p_re["items"]])
    r_re = s_re.standardize()
    check(not r_re["changed"] and not s_re.dirty and s_re.undo_depth == 0,
          "无改动时不置脏、不占撤销步")
    s_re.book.close()

    # ---- B. 合规 EPUB3 也能标准化（补 lang / charset），且保留原有 landmarks ----
    s3 = E.Session(os.path.join(FIX, "book3.epub"))
    plan3 = s3.standardize_plan()
    keys3 = {i["key"] for i in plan3["items"]}
    check(plan3["needed"] and "version" not in keys3 and "nav_create" not in keys3,
          "EPUB3 不升级版本、不重建已有 nav")
    check({"xhtml", "nav_fix"} <= keys3, "计划识别正文文档头与 nav 文档头规范化")
    s3.standardize()
    check(not s3.standardize_plan()["needed"], "book3 标准化后计划为空")
    out3 = os.path.join(tmp, "std-book3.epub")
    rep3 = s3.export(out3)
    assert_no_errors(rep3["issues"], "标准化 book3 自检")
    files3, _ = read_zip(out3)
    check('xml:lang="zh-CN"' in text_of(files3, "OEBPS/Text/ch01.xhtml")
          and '<meta charset="utf-8"/>' in text_of(files3, "OEBPS/Text/ch01.xhtml"),
          "book3 正文补上 lang 与 charset")
    nav3 = text_of(files3, "OEBPS/nav.xhtml")
    check('epub:type="backmatter"' in nav3, "已有 landmarks（backmatter）保留")
    check('<a epub:type="toc" href="nav.xhtml">' not in nav3,
          "nav 不在 spine 里时不写自指的 toc landmark（EPUBCheck RSC-011）")
    _assert_epubcheck_clean(out3, "book3 标准化产物")
    s3.book.close()

    # ---- C. 「什么毛病都有」的书：一次性全部规范化 ----
    messy_src = _build_messy_epub(os.path.join(tmp, "messy.epub"))
    m = E.Session(messy_src)
    mplan = m.standardize_plan()
    mkeys = {i["key"] for i in mplan["items"]}
    expect_keys = {"rename", "version", "meta_attrs", "meta_lang", "meta_empty",
                   "meta_required", "meta_date", "uuid", "uid", "meta_series",
                   "meta_legacy", "meta_prefix", "manifest_dup", "href_fix",
                   "manifest_media", "orphan", "guide", "ncx", "nav_create",
                   "xhtml", "ids", "props", "spine", "container"}
    check(expect_keys <= mkeys, "计划识别出全部问题类型（缺：%s）" % sorted(expect_keys - mkeys))
    eq(mplan["warnings"], [], "messy 计划无额外警告")
    mres = m.standardize()
    check(mres["changed"] and mres["renamed_files"] == {
        "OEBPS/Text/ch 01.xhtml": "OEBPS/Text/ch_01.xhtml",
        "OEBPS/Images/big pic.png": "OEBPS/Images/big_pic.png"},
          "含空格文件名被改名并记入报告")
    check(not m.standardize_plan()["needed"], "messy 标准化后计划为空（幂等）")

    out_m = os.path.join(tmp, "std-messy.epub")
    mrep = m.export(out_m)
    check(not [i for i in mrep["issues"] if i["level"] in ("error", "warn")],
          "messy 产物自检 0 错 0 警：%s"
          % [i["text"] for i in mrep["issues"] if i["level"] in ("error", "warn")][:3])
    mfiles, _ = read_zip(out_m)
    assert_xml_ok(mfiles, "标准化 messy")
    mopf = text_of(mfiles, "OEBPS/content.opf")
    check("opf:file-as" not in mopf and "opf:role" not in mopf, "dc 上旧 opf:* 属性已迁移")
    check('property="file-as"' in mopf and "Zhang San" in mopf,
          "opf:file-as → meta refines file-as")
    check('property="role" scheme="marc:relators"' in mopf and ">aut<" in mopf,
          "opf:role → meta role（marc:relators）")
    check("<dc:language>zh-CN</dc:language>" in mopf, "语言标签 zh_CN → zh-CN")
    check("<dc:date>2020-05-01</dc:date>" in mopf, "日期规范为 ISO 8601")
    check("<dc:publisher" not in mopf and "<dc:subject" not in mopf, "空 dc 元素已清理")
    check("<dc:title id=\"t1\">" in mopf and "<dc:title id=\"t1\"></dc:title>" not in mopf,
          "空书名补上默认值")
    check("urn:uuid:aaaa<" not in mopf and "urn:uuid:" in mopf, "非法 UUID 标识符已改写")
    check('unique-identifier="isbn"' in mopf, "unique-identifier 指向真实存在的标识符")
    check('property="belongs-to-collection" id="collection"' in mopf
          and 'property="collection-type">series<' in mopf
          and 'property="group-position">2<' in mopf,
          "calibre 丛书 → belongs-to-collection 标准三件套")
    check('name="calibre:rating" content="5"' in mopf
          and 'property="calibre:rating"' not in mopf,
          "calibre:rating 改为合法的 name/content 写法")
    check('prefix="vendor: http' in mopf and 'property="vendor:foo">bar<' in mopf,
          "自定义 property 前缀已声明且 content 属性改为文本")
    check('property="dcterms:modified">' in mopf
          and 'content="2020-01-01T00:00:00Z"' not in mopf,
          "dcterms:modified 改为文本内容并刷新")
    check('id="gone"' not in mopf and "missing.xhtml" not in mopf, "失效清单条目已移除")
    check(mopf.count('href="Text/ch02.xhtml"') == 1, "重复登记的 ch02 已合并（1 条）")
    check('href="Text/ch%2001.xhtml"' not in mopf and 'href="Text/ch_01.xhtml"' in mopf,
          "改名后 manifest href 同步且顺序正确")
    check('id="id-1bad"' in mopf, "非法 id（数字开头）已改名")
    check('properties="svg"' in text_of(mfiles, "OEBPS/content.opf")
          and 'id="ch2" href="Text/ch02.xhtml" media-type="application/xhtml+xml" properties="scripted"' in mopf,
          "svg / scripted 属性从正文内容扫描补全")
    check('id="ch3" href="Text/ch03.xhtml" media-type="application/xhtml+xml"' in mopf
          and "bogus" not in mopf, "未定义 properties 已清理")
    check('id="ch3" href="Text/ch03.xhtml" media-type="application/xhtml+xml" properties="mathml"' in mopf,
          "ch3 的 mathml 属性已从正文内容扫描补全")
    check('id="extra-orphan"' in mopf and 'id="extra-orphan-2"' in mopf,
          "未登记文件（css / png）补登记")
    check('id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"' in mopf,
          "新建 nav 并登记")
    check('href="Text/ch_01.xhtml"' in mopf and 'href="Text/ch 01.xhtml"' not in mopf,
          "manifest 里不再出现旧文件名")
    check(mopf.count("cover-image") == 1, "cover-image 只标在一个图片条目上（ch3 的错标已清）")
    check("<guide" not in mopf, "guide 已迁移")
    sp_ids = spine_ids(mopf)
    check(set(sp_ids) == {"id-1bad", "ch2", "ch3"} and len(sp_ids) == 3,
          "spine 清掉悬空 / 重复引用，保留三篇正文（%s）" % sp_ids)
    check("gone" not in sp_ids and "nope" not in sp_ids, "无效 itemref 已移除")
    check('idref="ch3" linear="yes"' in mopf, "linear 非法值改为 yes")

    check("OEBPS/Text/ch 01.xhtml" not in mfiles, "ZIP 里不再有含空格的旧条目")
    check("OEBPS/Text/ch_01.xhtml" in mfiles, "改名后的条目已写入 ZIP")
    check(mfiles.get("OEBPS/Images/big_pic.png") == PNG_BYTES,
          "改名的二进制文件按新名字完整复制（字节不变）")
    check('id="extra-big_pic" href="Images/big_pic.png"' in mopf
          and "big pic.png" not in mopf, "改名的未登记图片补登记并用新 href")
    check("OEBPS/nav.xhtml" in mfiles, "生成 nav.xhtml")
    mnav = text_of(mfiles, "OEBPS/nav.xhtml")
    check('epub:type="landmarks"' in mnav and "Text/ch_01.xhtml" in mnav
          and 'epub:type="bodymatter"' in mnav,
          "guide 的 text → landmarks bodymatter（指向改名后的正文）")
    check('epub:type="toc" href="Text/ch02.xhtml"' in mnav, "guide 的 toc 保留为 landmarks toc")
    mch1 = text_of(mfiles, "OEBPS/Text/ch_01.xhtml")
    check("正文第一段" in mch1 and "带实体" in mch1 and "符号" in mch1,
          "&nbsp; 实体清洗后正文内容不丢")
    check("<title>ch_01</title>" in mch1 or "<title>" in mch1 and "<title></title>" not in mch1,
          "缺 title 的正文补上非空标题")
    check('xmlns="http://www.w3.org/2000/svg"' in mch1, "内联 SVG 补命名空间")
    mch2 = text_of(mfiles, "OEBPS/Text/ch02.xhtml")
    check('href="ch_01.xhtml"' in mch2 and 'href="ch 01.xhtml"' not in mch2,
          "正文里的链接随改名同步改写")
    check("<title>旧章</title>" in mch2, "空白 title 用目录标题兜底")
    check('url("../Images/cover.png")' in mch2, "正文内联样式保留")
    mch3 = text_of(mfiles, "OEBPS/Text/ch03.xhtml")
    check("第三章正文，不是目录。" in mch3, "错标 nav 属性的章节正文未被目录覆盖")
    check('xmlns="http://www.w3.org/1998/Math/MathML"' in mch3, "MathML 补命名空间")
    mcont = text_of(mfiles, "META-INF/container.xml")
    check('version="1.0"' in mcont and 'media-type="application/oebps-package+xml"' in mcont,
          "container.xml 版本与 rootfile 媒体类型已规范")
    mcss = text_of(mfiles, "OEBPS/Styles/style.css")
    check('url("../Images/cover.png")' in mcss, "CSS 相对引用保持不变")
    _assert_epubcheck_clean(out_m, "messy 标准化产物")

    m.undo()
    out_u = os.path.join(tmp, "std-messy-undo.epub")
    m.export(out_u)
    ufiles, _ = read_zip(out_u)
    check("OEBPS/Text/ch 01.xhtml" in ufiles and "OEBPS/Text/ch_01.xhtml" not in ufiles,
          "撤销后文件名恢复")
    check('version="2.0"' in text_of(ufiles, "OEBPS/content.opf"), "撤销后 OPF 恢复 2.0")
    check("OEBPS/nav.xhtml" not in ufiles, "撤销后不再有新建的 nav")
    m.redo()
    eq((m.book.version, m.book.nav_path, m.book.ncx_path),
       ("3.0", "OEBPS/nav.xhtml", "OEBPS/toc.ncx"), "重做恢复标准化结果")
    m.book.close()

    # ---- D. 远程资源：补 remote-resources 属性并给出提示 ----
    remote_src = _build_remote_epub(os.path.join(tmp, "remote.epub"))
    r = E.Session(remote_src)
    rres = r.standardize()
    check(any("远程地址" in w for w in rres["warnings"]), "远程引用给出 warning 提示")
    ropf = r.book.opf_text
    check(ropf.count("remote-resources") == 2, "正文与 CSS 的 manifest 项都标 remote-resources")
    check(not r.standardize_plan()["needed"], "远程资源书标准化后幂等")
    r.book.close()

    # ---- E. 空目录：阻塞并明确报错，不改会话 ----
    s_empty = E.Session(os.path.join(FIX, "book3.epub"))
    s_empty.toc = []
    pe = s_empty.standardize_plan()
    check(pe["blocked"] and not pe["needed"] and "目录为空" in pe["reason"],
          "空目录：计划判为阻塞并说明原因")
    try:
        s_empty.standardize()
        blocked_raised = False
    except ValueError as exc:
        blocked_raised = "目录为空" in str(exc)
    check(blocked_raised, "空目录：standardize 抛中文错误")
    check(s_empty.undo_depth == 0 and not s_empty.new_files, "阻塞时不留撤销步、不改会话")
    s_empty.book.close()


def main():
    if not os.path.isdir(FIX):
        print("请先运行 make_fixtures.py")
        return 1
    tmp = tempfile.mkdtemp(prefix="epubtoc-test-")
    try:
        test_load()
        test_rename(tmp)
        test_move(tmp)
        test_move_many(tmp)
        test_volume_pages(tmp)
        test_set_cover(tmp)
        test_book_io(tmp)
        test_counts_cache(tmp)
        test_delete(tmp)
        test_group(tmp)
        test_append_txt(tmp)
        test_append_group(tmp)
        test_append_epub2(tmp)
        test_split_modes(tmp)
        test_errors(tmp)
        test_validation_and_meta(tmp)
        test_calibre(tmp)
        test_merge(tmp)
        test_merge_errors(tmp)
        test_docx_parse(tmp)
        test_docx_append(tmp)
        test_docx_to_epub(tmp)
        test_docx_errors(tmp)
        test_repair(tmp)
        test_txt_to_epub(tmp)
        test_ncx_duplicate_target(tmp)
        test_numbering(tmp)
        test_upgrade(tmp)
        test_split_rules(tmp)
        test_title_separator(tmp)
        test_nested_volume(tmp)
        test_per_group_numbering(tmp)
        test_metadata(tmp)
        test_add_chapter(tmp)
        test_promote(tmp)
        test_docx_plain_headings(tmp)
        test_tidy_paths(tmp)
        test_review_fixes(tmp)
        test_reader_edit(tmp)
        test_function_review_fixes(tmp)
        test_linked_parts(tmp)
        test_repair_deep(tmp)
        test_bool_attr_clean(tmp)
        test_review_fixes_2(tmp)
        test_atomic_replace_retry(tmp)
        test_href_roundtrip(tmp)
        test_review_fixes_3(tmp)
        test_standardize(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    print("通过 %d 项，失败 %d 项" % (_passed, len(_failed)))
    if _failed:
        for f in _failed:
            print("  - %s" % f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
