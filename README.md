# ChapFlow

**EPUB 目录编辑器**：打开一本书，编辑目录、正文与元数据，再按原结构写回。

当前版本 **1.4.0**。引擎与 CLI 仅使用 Python 标准库；图形界面基于 PySide6。

核心原则：**只重写被改动的内容**。未改动的 ZIP 条目按原始字节复制，XML 通过保真 DOM 仅修改目标节点，保留注释、DOCTYPE、处理指令、属性顺序与原有空白。

## 功能

| 功能 | 说明 |
|---|---|
| 目录编辑 | 改名、移动、批量移动、删除、新建/打包大标题、升级为一级；支持带链接的卷/部与拖放；整批操作一步撤销 |
| 章节编辑 | 直接新建章节；阅读窗口内修改正文，纯文字章节可调整段落数，含图片/表格时保护原结构 |
| 追加与转换 | 追加 TXT / DOCX 章节；将 TXT / DOCX 转为新的 EPUB 3 书籍；章节预览可删除误识别项 |
| 智能分章 | GUI 默认智能识别；TXT 支持 7 类标题族与结构评分；DOCX 支持按 Word 标题样式或按正文文本规则切分 |
| 合并书籍 | 多本 EPUB 资源隔离并入 `merged/bN/`，重写跨书引用；拒绝 DRM/字体混淆书籍 |
| 元数据 | 编辑书名、作者、语言、标识符、出版方、日期、简介、标签、丛书、评分；单独更换封面 |
| 校验与修复 | 结构自检、可选 EPUBCheck；一键修复悬空目录项/清单项、重复登记、元数据、坏 XML、未登记资源等 |
| EPUB 3 标准化 | 规范化 package、元数据、manifest、spine、nav、NCX、全部 XHTML、container.xml；幂等、整批一步撤销 |
| 编号 | 扫描缺号、乱序、重复；按整书或大标题重排，只替换数字并保留单位；可补号、规范章节名 |
| 升级与转书 | EPUB2 另存为 EPUB3；TXT / DOCX 直接生成带 nav、NCX、CSS 的 EPUB3 |
| LLM 辅助（可选） | 只将候选标题行交模型复核，正文不经过模型；默认关闭，失败自动回退本地规则 |
| 阅读 | 内置阅读器支持上下章、字号、锚点与内部链接；直接从包内加载图片，不执行脚本 |

## 快速开始

需要 Python 3.9+（已在 3.15.1 验证）。

```bash
# 安装 GUI 依赖（仅界面需要）
py -3 -m pip install PySide6-Essentials

py -3 src/chapflow_gui.py [book.epub]
```

Windows 也可双击 `ChapFlow.bat`。命令行、引擎与测试不需要 PySide6。

### 命令行

```bash
python src/chapflow.py info      book.epub
python src/chapflow.py tree      book.epub
python src/chapflow.py validate  book.epub --epubcheck
python src/chapflow.py edit      book.epub --op "rename 1.2 新标题" -o out.epub
python src/chapflow.py append    book.epub a.txt --group 番外 -o out.epub
python src/chapflow.py fromtxt   a.txt -o a.epub
python src/chapflow.py fromdocx  b.docx -o b.epub
python src/chapflow.py merge     main.epub b1.epub b2.epub -o all.epub
python src/chapflow.py numbering book.epub --apply -o out.epub
python src/chapflow.py repair    book.epub -o fixed.epub
python src/chapflow.py upgrade   old.epub -o new.epub
python src/chapflow.py standardize book.epub --dry-run
python src/chapflow.py standardize book.epub -o standardized.epub --epubcheck
```

其他命令：`llm [--test]`、`renumber`、`fix`、`std`、`to3`、`txt2epub`、`docx2epub`。退出码：`0` 成功，`1` 校验错误或异常，`2` 未指定操作。

EPUBCheck 为可选能力，需要 Java 11+；未安装时跳过并提示。

## Python API

```python
import sys
sys.path.insert(0, "src")
import chapflow as CF

s = CF.Session("book.epub")
s.rename("1.2", "新标题")
s.move("1.5", "2.1")
s.add_chapter("新章", "正文……")
s.append_txt("extra.txt", group_title="番外")

print(s.metadata())
s.update_metadata({"publisher": "某某出版社"})
s.set_cover(open("cover.png", "rb").read())

# 标准化为 EPUB 3：只改会话，一步撤销；写盘仍走 export
plan = s.standardize_plan()
res = s.standardize()

report = s.export("book.edited.epub")
for issue in report["issues"]:
    if issue["level"] in ("error", "warn"):
        print(issue["level"], issue["text"])
```

主要接口：

- 目录：`rename`、`move`、`move_many`、`delete`、`add_group`、`wrap_group`、`promote_to_top`
- 内容：`append_txt`、`append_docx`、`add_chapter`、`chapter_text`、`edit_chapter_text`、`merge_epubs`
- 元数据：`metadata`、`update_metadata`、`current_cover`、`set_cover`
- 质量：`validate_bytes`、`repair_plan`、`repair`、`numbering_plan`、`renumber`、`tidy_titles`
- 标准化：`standardize_plan`、`prepare_standardize`、`standardize`
- 导出：`export`、`upgrade_to_epub3`、`txt_to_epub`、`docx_to_epub`
- 撤销：`undo`、`redo`、`can_undo`、`can_redo`、`undo_depth`

`export(..., dry_run=True)` 不写盘、不改会话；`error` 级校验问题应阻止保存。完整 API、算法、不变量与维护约定见 [agent.md](agent.md)。

## 智能分章

- GUI 分章方式：智能识别（默认）/ 按字数均分 / 整段不切分；高级选项可用自定义正则覆盖。
- 智能识别按 7 条候选标题族切分并按五维评分选优；支持全角数字、卷标题、多卷章节号从 1 重置。
- 无法识别标题时自动回退按字数切分；首章前的正文不会丢弃。
- TXT：编码自动探测、控制字符清理、可丢弃页码行、三种段落模式、可选继承书内 CSS。
- DOCX：保留标题层级、加粗斜体、下划线、列表、表格与图片；无标题样式时可从正文识别标题。
- 对话式 LLM 配置存于 `%APPDATA%\ChapFlow\llm.json`，API Key 在 Windows 上用 DPAPI 加密；支持 OpenAI 兼容、OpenAI Responses、Anthropic Messages 与本地 Ollama。

## 标准校验与修复

内部校验检查 mimetype、manifest/href/id、spine、nav、NCX、元数据、封面标记、未登记资源及 XHTML 严格 XML 可解析性。修复覆盖目录、OPF 与坏 XML 清洗，修到不动点并作为一步撤销；无法自动修复的内容保留并告警。

“标准化为 EPUB 3”位于校验报告底部；计划与执行共用同一草稿逻辑，无法解析的文档保持原样并给出警告，空目录判为阻塞。当前非目标：DOCX 脚注/批注/修订/公式/文本框等复杂元素不保留；阅读器不执行脚本且复杂 CSS 渲染可能与浏览器不同。

## 测试

```bash
python tests/run_tests.py
python tests/test_audit.py
python tests/test_llmseg.py
python tests/verify_runtime_tmpdir.py

# GUI 必须离屏
set QT_QPA_PLATFORM=offscreen
python tests/test_gui.py
python tests/test_gui_fixes.py
python tests/test_review_fixes.py

python tests/test_parser_fixes.py
python tests/test_engine_fixes.py
```

当前主套件断言：引擎 794、GUI 452、边界 202、LLM 97；专项套件：解析 34、引擎 18、GUI 11、审查回归 24。标准化产物另用 EPUBCheck 复核。

## 打包

```bash
py -3 -m pip install pyinstaller
py -3 build_exe.py
```

生成 `ChapFlow.spec` 与单文件 `dist/ChapFlow.exe`，随后自动执行 `--selftest`。自解包目录固定为 `%USERPROFILE%\AppData\LocalLow\ChapFlow\Runtime`，不要改回 `%TEMP%` 或 `None`；从 `Downloads` 等低完整性目录启动时需要 LocalLow 才能正常解包。`python tests/verify_runtime_tmpdir.py` 校验该配置。

发布资产位于 GitHub Releases，当前版本 `v1.4.0`。

## 目录

```text
src/
  chapflow.py        引擎与 CLI
  xmldom.py          保真 XML DOM
  txtconv.py         TXT 解析与智能分章
  docxconv.py        DOCX 读取、切分与 XHTML 渲染
  llmseg.py          LLM 辅助切分（可选）
  chapflow_gui.py    GUI 入口
  ui/                PySide6 界面
tests/              回归、边界、GUI、LLM、打包校验
assets/             图标与版本资源
agent.md            开发与维护唯一事实文档
```
