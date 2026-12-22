# -*- coding: utf-8 -*-
"""2026-12-22 审查回归：智能分章不丢正文、标准化清掉悬空条目、GC 引用计数。"""
import gc
import io
import os
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import chapflow as CF  # noqa: E402
import docxconv as DX  # noqa: E402
import docxkit  # noqa: E402
import txtconv as TX  # noqa: E402
import run_tests as RT  # noqa: E402

_passed = 0
_failed = []


def check(cond, msg):
    global _passed
    if cond:
        _passed += 1
    else:
        _failed.append(msg)
        print("  x %s" % msg)


def _pack(files):
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip",
                   compress_type=zipfile.ZIP_STORED)
        for name, data in files.items():
            z.writestr(name, data)
    return bio.getvalue()


def test_smart_split_keeps_content(tmp):
    intro = "开篇介绍。" * 800
    text = intro + "\n第一章 开始\n正文一\n第二章 继续\n正文二\n"
    ch, _ = TX.split_chapters(text, "x", rules=TX.SplitRules(mode="smart"))
    check([c.title for c in ch] == ["第一章 开始", "第二章 继续"],
          "大段卷首语不另造前言，但必须并入第一章")
    check(intro in "".join(ch[0].paragraphs) and "正文一" in "".join(ch[0].paragraphs),
          "首章前的正文与首章正文都保留")

    book = ("第一卷 起\n第一章 甲\n甲内容。\n第二章 乙\n乙内容。\n"
            "第二卷 承\n第一章 丙\n丙内容。\n第二章 丁\n丁内容。\n")
    marks, _ = TX.detect_headings(book)
    check(len(marks) == 6, "两卷各两章全部识别（%d）" % len(marks))
    check([t for _i, t in marks][-2:] == ["第一章 丙", "第二章 丁"],
          "第二卷章节号从 1 重置后不能被去重误删")
    vol = ("卷一 风起\n第一章 甲\n甲。\n第二章 乙\n乙。\n"
           "卷二 云涌\n第一章 丙\n丙。\n第二章 丁\n丁。\n")
    ch, _ = TX.split_chapters(vol, "x", rules=TX.SplitRules(mode="smart"))
    check([c.title for c in ch] == ["卷一 风起", "第一章 甲", "第二章 乙",
                                     "卷二 云涌", "第一章 丙", "第二章 丁"],
          "卷一/卷二（不带第）也参与识别并保留全部章节")

    plain = "没有章节标题的正文。\n" * 300
    ch, st = TX.split_chapters(plain, "普通书名", rules=TX.SplitRules(mode="smart"))
    check(len(ch) >= 1 and st.get("rule") == "size",
          "智能识别不到标题时回退按字数均分，而非报错")
    full = TX.split_chapters("１． 起初\n甲\n２． 后来\n乙\n", "x",
                             rules=TX.SplitRules(mode="smart"))[0]
    check([c.title for c in full] == ["１． 起初", "２． 后来"], "全角数字编号可识别")


def test_docx_smart_rules(tmp):
    path = os.path.join(tmp, "smart.docx")
    docxkit.build_docx(path, ["第一章 开端", "正文一", "第二章 终局", "正文二"])
    doc = DX.read_docx(path, rules=TX.SplitRules(mode="smart"))
    check([c.title for c in doc.chapters] == ["第一章 开端", "第二章 终局"],
          "DOCX 选择按正文文本规则+智能识别时真正按标题切分")
    plain = os.path.join(tmp, "plain.docx")
    docxkit.build_docx(plain, ["普通正文" * 200, "下一段" * 200])
    doc2 = DX.read_docx(plain, rules=TX.SplitRules(mode="smart"))
    check(len(doc2.chapters) >= 1 and all(c.blocks for c in doc2.chapters),
          "DOCX 无标题可识别时回退字数均分且不丢正文")


def test_standardize_fixes(tmp):
    src = RT._build_messy_epub(os.path.join(tmp, "messy.epub"))
    s = CF.Session(src)
    plan = s.standardize_plan()
    keys = {i["key"] for i in plan["items"]}
    check("manifest_missing" in keys, "计划识别悬空 manifest 条目")
    s.standardize()
    check('id="gone"' not in s.book.opf_text, "standardize 当场移除悬空清单条目（不靠导出兜底）")
    check(not s.standardize_plan()["needed"], "提交后再次计划确实为空")
    out = os.path.join(tmp, "messy-out.epub")
    rep = s.export(out)
    check(rep.get("pruned_manifest", 0) == 0, "标准化的成品无需导出再兜底清理")
    check(not [i for i in rep["issues"] if i["level"] == "error"], "成品无结构错误")
    s.undo()
    check(s.book.version == "2.0" and 'id="gone"' in s.book.opf_text,
          "撤销恢复版本与原 manifest")
    s.book.close()

    container = ('<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:'
                 'tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" '
                 'media-type="application/oebps-package+xml"/></rootfiles></container>')
    opf = ('<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" '
           'version="3.0" unique-identifier="uid"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           '<dc:identifier id="uid">x</dc:identifier><dc:title>T</dc:title><dc:language>en</dc:language>'
           '<meta property="dcterms:modified">2020-01-01T00:00:00Z</meta></metadata><manifest>'
           '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
           '<item id="a" href="a.xhtml" media-type="application/xhtml+xml"/>'
           '<item href="ch.xhtml" media-type="application/xhtml+xml"/>'
           '<item id="oldch" href="ch.xhtml" media-type="application/xhtml+xml"/></manifest>'
           '<spine><itemref idref="a"/><itemref idref="oldch"/></spine></package>')
    nav = ('<?xml version="1.0" encoding="utf-8"?><!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml" '
           'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>T</title></head><body>'
           '<nav epub:type="toc"><ol><li><a href="a.xhtml">A</a></li><li><a href="ch.xhtml">C</a></li>'
           '</ol></nav></body></html>')
    a = ('<?xml version="1.0" encoding="utf-8"?><!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml">'
         '<head><title>A</title></head><body><p>A</p></body></html>')
    ch = ('<?xml version="1.0" encoding="utf-8"?><!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml">'
          '<head><title>C</title><style>@import url("https://example.com/x.css");</style></head>'
          '<body><p>C</p></body></html>')
    path = os.path.join(tmp, "dup-id.epub")
    with open(path, "wb") as f:
        f.write(_pack({"META-INF/container.xml": container, "OEBPS/content.opf": opf,
                       "OEBPS/nav.xhtml": nav, "OEBPS/a.xhtml": a, "OEBPS/ch.xhtml": ch}))
    s = CF.Session(path)
    res = s.standardize()
    spine_ids = [ir["idref"] for ir in s.book.spine]
    ch_item = next(m for m in s.book.manifest if m["href"] == "ch.xhtml")
    check(len(spine_ids) == 2 and spine_ids[0] == "a" and spine_ids[1] == ch_item["id"],
          "重复登记首条无 id 时继承后条 id，spine 顺序与章节都不丢（实际 %r）"
          % spine_ids)
    check("remote-resources" in ch_item["properties"],
          "XHTML 内联 <style> 的远程 @import 也补 remote-resources")
    check(any("远程地址" in w for w in res["warnings"]), "内联样式远程引用给出提示")
    check(not s.standardize_plan()["needed"], "该样本标准化后幂等")
    s.book.close()


def test_cover_undo_and_worker_gc(tmp):
    import make_fixtures as MF
    s = CF.Session(os.path.join(ROOT, "tests", "fixtures", "book3.epub"))
    old = s.current_cover()
    new_png = MF._make_png(3, 3, (9, 88, 177))
    s.set_cover(new_png)
    s.undo()
    cur = s.current_cover()
    check(cur is not None and (old is None or cur[0] == old[0]),
          "撤销换封面后 current_cover 不指向未提交的新封面")
    s.redo()
    cur = s.current_cover()
    check(cur is not None and cur[0] == new_png, "重做后恢复新封面")
    s.book.close()

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from ui.main_window import Worker
    was = gc.isenabled()
    gc.enable()
    try:
        w1 = Worker(lambda: 1)
        w1.run()
        check(not gc.isenabled(), "第一个后台任务期间暂停 GC")
        w2 = Worker(lambda: 2)
        w2.run()
        Worker.restore_gc(True)
        check(not gc.isenabled(), "旧任务信号晚到、新任务仍在跑时不得提前开 GC")
        Worker.restore_gc(True)
        check(gc.isenabled(), "最后一个后台任务结束后恢复 GC")
    finally:
        Worker._gc_active = 0
        Worker._gc_was_enabled = False
        if was:
            gc.enable()
        else:
            gc.disable()


def main():
    tmp = tempfile.mkdtemp(prefix="chapflow-review-")
    try:
        test_smart_split_keeps_content(tmp)
        test_docx_smart_rules(tmp)
        test_standardize_fixes(tmp)
        test_cover_undo_and_worker_gc(tmp)
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    print("review fixes: %d passed, %d failed" % (_passed, len(_failed)))
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
