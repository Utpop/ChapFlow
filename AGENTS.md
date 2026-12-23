# AGENT.md — ChapFlow

## 1. 项目基线

| 项 | 当前事实 |
|---|---|
| 用途 | EPUB 目录（TOC）编辑器：编辑目录/元数据/正文、导入 TXT/DOCX、合并、修复、标准化、校验 |
| 版本 | `1.4.0`（`src/chapflow.py::__version__`、`assets/version_info.txt`） |
| 运行时 | Python 3.9+（本机 3.15.1）；引擎/CLI 纯标准库；GUI 需 `PySide6-Essentials`；EPUBCheck 可选，需 Java 11+ |
| 入口 | GUI `src/chapflow_gui.py` / `ChapFlow.bat`；CLI `src/chapflow.py`；打包 `build_exe.py` |
| Release | GitHub `Utpop/ChapFlow`，tag `v1.4.0`；资产 `ChapFlow.exe`，40,198,208 字节，SHA-256 `51bbd0ed4e51af9e3bde5005e86c9268e5539843d48a7a875d0e78cc4f19885a` |
| 工作区 | `C:\Users\LocalAcc\Documents\Chapflow` 本身无 `.git`；发布 clone 在 `C:\Users\LocalAcc\Documents\_cfclone` |

## 2. 文件地图

| 路径 | 职责 |
|---|---|
| `src/chapflow.py` | `EpubBook`、`Node`、`Session`、`export_epub`、`validate_bytes`、修复/编号/标准化/转书、EPUBCheck、CLI |
| `src/xmldom.py` | 保真 XML DOM：`X`、`parse_xml`、`serialize_xml`、`get_loose`、`escape_*`、节点操作 |
| `src/txtconv.py` | TXT 解码/归一化、标题识别、`SplitRules`/智能分章、段落、XHTML、`tidy_title` |
| `src/docxconv.py` | OOXML 读取、标题层级/列表/表格/图片/元数据、DOCX 按规则切分、XHTML 渲染 |
| `src/llmseg.py` | LLM 切分配置、客户端、候选、提示词、解析、裁决、护栏；默认关闭 |
| `src/chapflow_gui.py` | GUI 入口、`--selftest` |
| `src/ui/main_window.py` | 主窗口、目录树/预览、`Worker(QRunnable)`、`_run`、后台任务信号 |
| `src/ui/dialogs.py` | 追加/新建/转换/合并/编号/书籍信息/LLM 设置/校验报告/关于 |
| `src/ui/models.py` | `ChapterTreeModel`、`ChapterFilterProxy`、拖放行号映射 |
| `src/ui/widgets.py` | 卡片、按钮、ChoiceChips/FlowLayout、预览列表、委托、日志、状态点 |
| `src/ui/reader.py` | `EpubView`、`ReaderWindow`、正文编辑、`ChapterPreview` |
| `src/ui/splitmem.py` | 分章设置记忆（QSettings，默认 `smart`）与正则历史 |
| `src/ui/theme.py` / `tokens.py` / `icons.py` / `fonts.py` / `paths.py` / `jobs.py` | QSS、令牌、SVG 图标、字体回退、PyInstaller 资源路径、同步阻塞任务线程 |
| `tests/` | 主套件 `run_tests.py`、`test_gui.py`、`test_audit.py`、`test_llmseg.py`；专项 `test_parser_fixes.py`、`test_engine_fixes.py`、`test_gui_fixes.py`、`test_review_fixes.py`、`verify_runtime_tmpdir.py` |
| `assets/` | 图标 PNG/ICO、`version_info.txt`、`make_icons.py` |
| `build_exe.py`、`ChapFlow.spec` | 单文件打包；`.spec` 由脚本生成并入库 |
| `agent.md` | 唯一项目文档；行为以代码和测试为准 |
| `_research/`、`build/`、`dist/`、`tools/` | 本地研究/构建/发布产物；除发布前验证外不参与运行 |

## 3. 架构与硬约束

```
CLI ─┐
     ├─ Session（唯一可变状态）─ Node 树 / new_files / undo-redo / log
GUI ─┘        │
             ├─ EpubBook（mmap + ZipFile + 保真 DOM）：container/OPF/nav/NCX/spine
             ├─ export_epub：重建 nav/NCX/OPF → validate → 原子写盘
             └─ 辅助：txtconv / docxconv / llmseg / repair / numbering / standardize
GUI 只渲染 Session、收集操作、调用引擎；不直接改 XML。
```

- **保真**：XML 只用 `xmldom` 改目标节点；保留注释、DOCTYPE、PI、空白、属性顺序。不要用 `xml.etree` 回写。
- **ZIP**：`mimetype` 必须首条、`ZIP_STORED`、无 extra；已压缩媒体用 STORE；其余沿用源压缩方式或 DEFLATE；未改条目流式复制。
- **写盘**：`export()` 写 `out_path.tmp` → `validate_path(tmp)` → `_atomic_replace()`（Windows 占用时退避重试 5 次）→ 清理临时文件。
- **编码**：读 XML/TXT 用 `utf-8-sig → utf-8 → gb18030`（TXT 继续 big5/utf-16）；写盘字节恒 UTF-8，XML 声明必须经 `_fix_xml_decl()` 改为 utf-8。禁止把替换符写回正文。
- **畸形 XML**：`xmldom` 对非法标签名/裸 `<` 等按文本处理，解析必须终止；修复清洗支持 HTML 命名实体、裸 `&`、空元素自闭合、HTML5 布尔属性（如 `alt />`），不静默丢内容。
- **资源管理**：`EpubBook` 用 mmap 按需读；`_LIVE_BOOKS` 跟踪活书；覆盖保存时在 `_BOOK_LOCK` 内 close 同路径书、replace、reopen；`reopen()`/按需 reopen 都 `rebuild_index=True`。`close()` 幂等。
- **会话事务**：`Session.push()` 前先校验；每个用户操作恰好一步撤销；多写操作用 `_atomic()`，失败恢复快照且不占撤销。`undo()`/`redo()` 对称，`dirty=True`。
- `_snapshot()` 包含 `toc / removed / new_files / new_manifest / spine_append / book.opf_text / version / nav_path / ncx_path / pending_cover`。
- 撤销栈按目录规模限额：≤500 节点 100 步，≤3000 节点 60 步，否则 30 步。`counts()` 每次实时遍历，不做缓存；`toc` 赋值、`push`、`invalidate_counts` 会失效结构版本。
- `Session.toc` 是唯一目录真相；`book.manifest/spine/metadata/opf_text` 在改 OPF 后同步重读；`new_files/new_manifest/spine_append` 表示未写盘变更，`_sync_pending()` 把它们并入 `book.href_space()`。

## 4. 目录模型与三处同步

- `Node(kind, title, file, anchor, href_raw, children)`；`kind` 为 `doc` 或 `group`。
- `Node.is_group_like`：`group` 或带子项的 `doc`（带链接的卷/部）。所有分组判断用它。
- 路径为 1 基下标字符串（`"1.2.3"`）；`parse_target` 支持 `"3"`、`"2.1"`、`"end"`、`"end:N"`。
- `move_many(paths,target)`：父与子同选只移父级；不能移进自身子树；一步撤销、保持相对顺序；目标位是被移节点时放入容器末尾。
- `delete(mode="auto"|"promote"|"cascade", physical=...)`：非空大标题必须指定 `promote`/`cascade`；`physical=True` 时仅当文件不再被任何目录节点引用才登记删除（含卷自身正文页、本次新增文件）。
- nav：链接用 `<a>`，无链接分组 `<span>`+非空 `<ol>`；空 `group` 导出时丢弃并写 `warnings`（`_drop_empty_groups`）；`doc` 无 file 但有子项降级为 `group` 保留子章。
- ncx：每个 `navPoint` 必须有 `content`；分组指向首个子项；同目标共用同一 `playOrder`，集合为连续 1..N，允许 `1,2,3,1`；`dtb:depth` 更新。
- **卷标题页**：`needs_volume_page()` 命中无正文或与首章同址的大标题；`export_epub` 在 `clone_toc(toc)` 上补 `partNN.xhtml`，同时登记 manifest/spine，不改会话。`swallowed_groups()`/`fix_swallowed_groups()` 供修复/报告使用。
- spine：`sync_spine=True` 按目录顺序重排，非目录项原位保留，同一 idref 重复项按原相对次序整体保留；EPUB2 不创建 nav，缺 NCX 自动补并维护 `spine@toc`。
- 外链判断大小写不敏感（协议头）；`resolve_href`/`encode_href` 必须可逆；写 href 只用 `href_for(relative_path(...))`；读/判存在用 `resolve_entry(base, href, entries)`（缺失时回退字面名）；合规判定用不回退的 `resolve_strict()`。
- `nav` / `page-list` 的 landmarks 只清指向真实不存在条目的链接，存活集合是包内真实条目，不是 TOC 文件集合。

## 5. 引擎 API 与数据约定

```python
import chapflow as CF
book = CF.EpubBook(path)            # metadata/manifest/spine/toc/toc_source/warnings/nav_path/ncx_path
s = CF.Session(path)                # book/toc/removed/new_files/new_manifest/spine_append/dirty/log
s.rename(path,title); s.move(path,target); s.move_many(paths,target)
s.delete(path,mode="auto",physical=True); s.add_group(title,at="end")
s.wrap_group(paths,title); s.promote_to_top(path); s.root_of(node)
s.add_chapter(title,text,at="end",para_mode="auto",link_css=True)
s.chapter_text(path); s.edit_chapter_text(path,text)
s.append_txt(txt,group_title=None,at="end",split="auto",size=4000,para_mode="line",
             encoding=None,link_css=True,drop_page_numbers=False,rules=None,llm=None,skip=None)
s.append_docx(docx,split_level=1,at="end",link_css=True,group_title=None,skip=None,
              rules=None,size=4000)
s.merge_epubs(paths,group_each=True,prefix="merged")
s.metadata(); s.update_metadata(values,cover_bytes=None,cover_name="")
s.current_cover(); s.set_cover(data)
s.numbering_plan(scope="all",add_missing=False,style=None,per_group=False)
s.renumber(scope="all",dry_run=False,add_missing=False,style=None,per_group=False)
s.tidy_titles(scope="all",dry_run=False,paths=None)
s.repair_plan(); s.repair(max_rounds=3)
s.standardize_plan(); s.prepare_standardize(); s._apply_standardize_draft(draft); s.standardize()
s.export(out,sync_spine=True,sync_heading=False,dry_run=False,touch_modified=True,
         prune_broken=True,target_version=None)
s.undo(); s.redo(); s.can_undo; s.can_redo; s.undo_depth; s.counts()
CF.validate_bytes(data); CF.validate_path(path); CF.run_epubcheck(path)
```

- 编辑 API 成功返回中文说明；参数/业务错误抛中文 `ValueError`（`TxtError`/`DocxError` 为其子类）。
- `update_metadata` 只改传入键：书名/语言不能为空，已有标识符不能清空；可选字段传空移除元素。书名/作者排序、标签、丛书/编号/评分、标识符、出版方、日期、简介均按 EPUB 版本写正确位置。写完同步 `opf_text/metadata/manifest/spine`。
- `set_cover` 独立一步撤销；同扩展名覆盖，换格式新建并移除旧项；`current_cover()` 优先 pending 新封面，否则 `book.cover()`；`pending_cover` 随撤销/重做回滚。
- `export` 是只读操作：dry-run 不写盘、不改会话；卷标题页只在副本补；导出报告含 `bytes/removed_files/added_files/created_nav/created_ncx/reordered_spine/synced_headings/pruned_manifest/pruned_spine/fixed_uid/href_canon/warnings/issues/version_from/version_to/upgraded/upgraded_docs/spine_count/volume_pages`（dry-run 同源）。
- `export()` 真写盘时从临时文件校验；`_note_href_canon` 把 href 规范化计入 warn；error 级 issue 会阻断 GUI 保存/导出。

## 6. EPUB 3 标准化

- `_std_build_draft(session, now)` 是唯一规则源：克隆 OPF DOM，在草稿上完成所有改写；`standardize_plan()` 只读统计；`standardize()` = `prepare_standardize()` + `_apply_standardize_draft()`。
- GUI 必须：工作线程只调 `prepare_standardize()`；`done` 在主线程调 `_apply_standardize_draft(draft)`；完成后自动重校验。`standardize()` 仍供 CLI/同步 API 使用。
- 草稿失败阻塞时抛中文 `ValueError`，不改会话不占撤销。覆盖：
  - package：`version=3.0`、OPF/XHTML 命名空间、`xml:lang`、`unique-identifier`、自定义 property `prefix`。
  - 元数据：必填 title/language/identifier 缺失补值；BCP47 语言、ISO 日期；`opf:file-as/role` 迁为 `meta refines`；calibre 丛书 → `belongs-to-collection/collection-type/group-position`；`calibre:rating`、`meta property+content`、`dcterms:modified` 规范化；空元素/失效 refines 清理；非法 `urn:uuid` 确定性改写。
  - manifest：移缺失项、合重复项（首条无合法 id 时继承同组后续合法 id，保留 spine 顺序）、href 规范、媒体类型修正、补未登记文件、重建非法/缺失/重复 id 并同步 spine/cover/refines/fallback 等引用、properties 按内容扫描补全并清未定义 token。
  - nav/NCX：错标 `nav` 的章节不当目录覆盖；新建或规范 nav（HTML5 head、toc、landmarks），landmarks 仅指向 spine 内文档；NCX 缺失/UID 不一致/结构异常时重建，否则保留。
  - 正文：所有 XHTML 统一 HTML5 DOCTYPE/meta charset/lang/xml:lang/title/head/body、内联 SVG/MathML 命名空间；`scripted/svg/mathml/remote-resources` 从内容扫描（含内联 `<style>` 的 `@import/url`、script/object）。
  - guide → landmarks；spine 去悬空/重复项、校验 `linear`、必要时补 itemref。
  - 文件名含空白改下划线并递增避冲突，同步 manifest/nav/NCX/正文/CSS/SVG 引用；存在 `META-INF/encryption.xml` 时跳过改名并 warn；container.xml 规范化。
- 草稿内 `alive_set()` 是改名后的最终存活集；`lookup_set()` 同时含旧名，用于解析原 href；新建 nav 路径必须加入 `created_paths/alive_set()`，否则会被判缺失或丢 `nav` property。
- `resolve_item()` 必须同时验证解析结果属于存活集；缺失/空 href 归 `missing`，外链归 `external`。不能只判 `resolve_entry() is not None`。
- 无法解析文档保留原样并 warn；目录为空或无可用 spine 文档判 blocked。结果幂等；改名用 `new_files[新名] + removed(old,item_id="")` 保留旧条目字节到新名。

## 7. TXT / DOCX

### TXT（`txtconv`）

- 解码顺序：`utf-8-sig → utf-8 → gb18030 → big5 → utf-16 → utf-16-le/be`；UTF-16 BOM 优先 `utf-16`；显式 `encoding` 不再用乱码启发式否决；明显二进制/NUL 拒收；空文件/空白报错。
- `normalize_text`：BOM/零宽/换行/表单归一并删 XML 禁止控制字符（保留 `\t\n`）；`_CTRL_TABLE` 用 `str.translate`。
- `SplitRules(mode="smart"|"simple"|"regex"|"size"|"none", ...)`；GUI 只暴露 smart/size/none，默认 smart；`mode="smart"` 调 `detect_headings`。
- 智能分章：7 条候选族（第N章/卷N+章N/N./（N）/Chapter N/第N話/纯卷）各切，五维权重 seq .35 / size .20 / count .15 / marker .15 / cover .15。
- 标题形态：强信号（第N章/回/…、序章/楔子/番外…、卷一/第二部）可直接识别，允许行尾标点；弱信号（数字/括号/Chapter/Part/Section）行内无句读。全角数字编号 `１．` 支持。
- `_smart_ordinal_lis`：按 `_smart_skeleton` 分组求严格递增 LIS，去掉重复/倒挂假标题；纯卷标题 `_smart_is_volume_boundary` 开启新编号 epoch，后续各卷章号从 1 重新开始仍全部保留；卷标题自身按卷骨架过滤。纯卷/特殊标题会带入各候选族作为上下文。
- 无法识别标题：smart 保持/回退 `auto` → 字数切分，不报错；显式 `mode="heading"` 无标题才抛 `TxtError("未识别到任何章节标题…")`。
- 首章前正文：≥20 字且（首章序号为 None 或 >1 或前置内容 <3000 字）单独成 `前言`；否则前置段落并入第一章，不能丢。
- `tidy_title`/`_clean_title`：规范编号后分隔符为单个空格，原空格/全角空格保留；`SPECIAL_HEADS` 是导入/编号特殊章节唯一名单。
- `compile_user_regex()` 拒绝嵌套量词/危险分支；用户正则匹配截到 `MAX_TITLE_LEN=45`；simple/regex 模式标题限制长度与句末标点。
- 段落 `line/blank/indent`；丢弃纯页码行可选；`Chapter` 文本转 XHTML 按 EPUB2/3 选 DOCTYPE/charset，转义属性和文本，保留语言/可选 CSS/基础样式。

### DOCX（`docxconv`）

- 读 ZIP + `word/document.xml`；标题取 `w:cStyle`→`styles.xml basedOn` 最多 3 层（Heading N/标题 N）与 `w:outlineLvl`；`split_level=0` 整篇一章，`≥2` 保留层级（1=卷，2+=章）。
- 无标题样式时 `_promote_pattern_headings` 用正文“第X章/序章/Chapter N”兜底；`rules` 显式提供时走 `_split_by_rules`：
  - `none` 整篇、`size` 按字数均分；`smart` 用 `txtconv.detect_headings` 识别普通段落 → 升级标题 → 切分，无标题回退均分；simple/regex 用 `txtconv.build_matcher` 升级段落，找不到标题报错。
- 支持行内加粗/斜体/下划线、软换行/制表、列表 `numbering.xml` numFmt/ilvl、表格（首行表头）、图片 `a:blip r:embed` + `wp:extent` 宽度限 100%、核心属性标题/作者/语言。
- 追加/转书：章节正文进正文目录，图片进 `media/` 并登记；`docx_to_epub` 产出 EPUB3（nav+NCX+CSS+元数据）并自检。
- 不支持：脚注/尾注、批注、修订痕迹、页眉页脚、目录域、公式、文本框/SmartArt、分栏、字体嵌入。

## 8. LLM 辅助切分（`llmseg`）

- 默认 `enabled=False`，关闭时不联网；只裁决候选标题行，正文不送模型；`llm=None` 与原本地规则一致；失败/超时/解析错误/护栏触发默认回退本地并在 `stats["llm"]` 说明，`fallback=False` 才抛 `TxtError`。
- 配置优先级：显式参数 > `%APPDATA%\ChapFlow\llm.json`（或 `CHAPFLOW_LLM_CONFIG` / 显式路径）> `CHAPFLOW_LLM_*` > `OPENAI_*` / `DEEPSEEK_*`。密钥 DPAPI 加密保存（`api_key_enc`），不可用时回退；日志不得输出密钥。
- 布尔用 `_to_bool`（`"false"/"off"/"0"/"no"/...` 为假）；`base_url` 仅 `http(s)://` 且有 host、无控制字符；`normalized()` 限制 timeout 5..600、retries 1..6、batch 1..200、candidates 0..5000、max_chars 500..60000、max_tokens 64..32000、guard_ratio 1.2..20、temperature 0..2。
- 支持 provider `openai`/`ollama`；protocol `openai_chat`/`openai_responses`/`anthropic_messages`；默认 `https://api.deepseek.com`、`deepseek-chat`、timeout60、retries2、batch40、max_candidates300、max_chars6000、temp0、max_tokens1200、guard_ratio3。
- scope `auto`（仅本地无标题时找漏判）/`refine`/`augment`；候选=基线 marks + 弱候选；分批；重试第2次起严格 JSON；解析去围栏/截 JSON/兼容 KV 与逐行；护栏空结果或标题数偏离基线超 `guard_ratio` 整体回退。
- HTTP 用 urllib POST；响应读取上限 `MAX_RESPONSE_BYTES=2_000_000`；超时、HTTP 错误转可读中文 `LLMError`；CLI `llm [--test]`，GUI 状态灯红/黄/绿/灰、设置测试连接走后台。

## 9. 合并、校验、修复、编号、升级

- **合并**：被并入书整体放 `<OPF目录>/merged/bN/`；id 冲突加 `bN-`；重写目录文件跨书引用（CSS url、XHTML href/src）；源 OPF 目录外资源收 `_ext/`；`group_each=True` 按书名包大标题；仅用主书元数据/封面/语言，差异写 warnings；拒绝合并自身/非 EPUB/含 encryption.xml 的书；目录无可映射/异常时 `_atomic` 回滚。
- **校验** `_validate`：mimetype 首条+STORE+无 extra；manifest 资源存在（远程跳过）、id 非空唯一、重复路径 warn、重复 href error、裸空格/方括号/竖线 error、未登记文件 warn；spine 非空且 idref 有效；nav 存在/toc 完整/链接严格可达/非空；NCX content/playOrder/链接/非空；EPUB3 modified、unique-identifier、必填 dc 非空、悬空 cover warn；XHTML 严格 XML 可解析；`issues=[{level:"ok"|"warn"|"error",text}]`。
- **修复** `repair_plan()` 只读克隆试算 `_apply_opf_fixes`；`repair()` 最多 3 轮修到不动点、计划签名须严格缩小、整批一步撤销、无动作不脏不占撤销；删空目录安全网回滚目录层。覆盖目录悬空/空组/缺失卷正文降级保留子章/卷标题页；OPF 悬空、重复、href 规范化/非法转义、重复/缺失 id、无效/重复 spine、必填元数据、unique-id、cover、未登记文件；正文坏 XML 清洗（用户编辑的 `new_files` 跳过）。导出 `prune_broken=True` 为兜底。
- **编号**：识别标题开头 `第X章/节/回/篇` 与 `Chapter N`；只统计叶子章节，带子项卷不算章；特殊章节不占号不补号；缺号/乱序/重复检测；自动风格沿用多数写法，显式 style 才统一单位；`per_group=True` 按大标题切分且各卷从 1 开始；只替换数字，分隔符规范为单空格；`tidy_titles(paths=...)` 只处理指定项。
- **升级**：`upgrade_plan()/upgrade_to_epub3(out)` 复用 `export_epub`，仅另存不改当前会话；改 package 3.0、补 nav、刷新 modified、正文头 HTML5、cover-image、保留 NCX；`can_upgrade` 仅 EPUB2。
- **转书**：`txt_to_epub`/`docx_to_epub` 生成新 EPUB3（nav+NCX+CSS+元数据），带结构自检；不修改源文本/DOCX。

## 10. GUI 现状

- **主题**：PySide6 Qt Widgets/QSS；`ui/tokens.py` 颜色/尺寸/字体令牌，`ui/theme.py` QSS 生成；图标 `assets/icons/*.svg` 运行时染色，`assets/chapflow.ico/png-*` 应用图标；浅色主题、点阵背景、中文界面。
- **主窗口**：目录树+详情/预览/日志/状态栏；工具栏顺序 来源→生成/合并→导入/新建→整理；「书籍信息」独立对话框；「打开」打开书后仍可用（灰色次要）；目录标题行展开/收起；多选拖放、批处理上下移/移入大标题；章节详情可编辑标题、显示所属一级标题并可升为一级。
- **性能/生命周期**：mmap 打开、流式导出；大书只展开第一层并按书记忆展开状态，小书全展开；预览首帧后延迟渲染；`_batched` 合并刷新；切书关闭旧 `_readers`；读取/导出/合并/校验/修复后校验/标准化等通过 `_run()` 的 `QThreadPool + QRunnable`。一次只跑一个 `_worker`；`Worker.run` `done/fail/finished/gc_restore` 队列信号回主线程。
- **GC 守卫（不可回退）**：`Worker` 用类级 `_gc_lock/_gc_active/_gc_was_enabled` 引用计数；首个任务开始若 GC 开启则暂停，最后一个 `gc_restore` 在主线程才恢复并 `gc.collect()`。避免 PySide 包装器在工作线程释放崩溃；嵌套任务不得提前开 GC 或永久关闭。`ok()` 先释放 `_worker` 再 `on_done`，允许 `done` 内再次 `_run`（修复后自动校验）；旧 `cleanup` 不得覆盖新 worker。
- **报告**：`ReportDialog(session,payload,title,parent,repair_plan,upgrade_plan,std_plan=None)`；底部按钮含升级、修复 N 项、标准化、关闭。**标准化按钮始终在「关闭」左侧**（计划可用时 Primary 项数，否则 Secondary；阻塞置灰并 tooltip 原因）；主工具栏/菜单无标准化按钮。计划卡片仅显式传 `std_plan` 时显示；主流程校验/导出/保存不预计算计划。修复在对话框内执行并重建报告；`dlg.deleteLater()` 在主线程。
- **标准流程**：`validate_report()` 后台 dry-run+repair_plan，不调用 standardize_plan；报告选标准化→`standardize_epub()` 后台 prepare+主线程 commit+`validate_report()`；修复请求后 `_apply_repair()`+重新校验；升级另存并载入；导出/保存 error 时保留未保存状态并展报告。保存原文件前先 dry-run，首次备份 `.bak`，写回用原子替换；导出到别处≠保存原文件。
- **分章面板**：仅 智能识别/按字数均分/整段不切分，默认 smart；LLM 辅助+高级正则在同一行右侧；smart/regex 才启用 LLM/高级；面板高度稳定；设置记忆、旧默认迁移、正则语法即时校验（执行仍走 `compile_user_regex`）。
- **对话框**：追加/转换预览可多选 Delete 删除错误章、右键恢复，只影响本次 skip；导入对话框附件 DOCX 有「按 Word 标题样式 / 按正文文本规则」；新建章节直接输入正文 `typed_paragraphs`；元数据页默认只读，点编辑/保存；换封面独立立即入会话；编号范围/补号/风格/预览；合并预览树+冲突+体积；文案用书面语、全角标点，统一术语（大标题/目录项/章节/校验/修复/导出 EPUB/保存）。
- **拖放**：`ChapterTreeModel.dropMimeData` 从 uid 找节点、拒绝拖进自身子树、调 `Session.move/move_many`；`ChapterFilterProxy` 必须显式映射 parent/row/source，过滤态不能丢父级或落错行。
- **阅读/正文编辑**：`EpubView(QTextBrowser)` `loadResource` 从会话/包直接读图；`_zip_path` 用 `QUrl.FullyEncoded` 再 `unquote`，并回退字面名；`<script>` 剥离，书内 CSS 合并、@import/@font-face去除、相对 url 转 `epub:/`；`ReaderWindow` 上下章、字号、内链、锚点、撤销提示、未保存关闭确认。正文编辑段落数不变时按比例把新文本写回原位文本节点（保留行内标签）；段数变更仅纯文字重建 body，含图/表格拒绝；保存写 `new_files` 并入撤销，触发 `chapterEdited` 刷新主界面。

## 11. CLI

`python src/chapflow.py <cmd>`；别名与核心参数：

- `info --json`；`tree [--files|--json]`。
- `edit --op ...`（可重复）/`--ops ops.json`、`-o`、`--dry-run`、`--no-sync-spine`、`--sync-heading`、`--epubcheck`、`--keep-modified`；ops 顺序执行，任一失败中止；op 名：rename/move/delete/group_add/group_wrap/group_remove 等。
- `append`（别名 append-txt/append-docx，按后缀分派）`--group --at --split --size --paragraphs --encoding --no-css --drop-page-numbers --keep-modified --epubcheck` 及规则/LLM 参数。
- `fromtxt`/`txt2epub`、`fromdocx`/`docx2epub`：`-o --title --author --language --split/--split-level --size --paragraphs --encoding --epubcheck` 等。
- `merge --no-group --prefix --no-sync-spine --keep-modified --dry-run --epubcheck`。
- `validate [--epubcheck]`；`repair`/`fix [-o]`；`numbering`/`renumber [--scope --add-missing --per-group --apply]`；`upgrade`/`to3 -o`；`standardize`/`std [--dry-run -o --epubcheck]`；`llm [--test]`。
- 退出码：0 成功；1 校验 error/异常；2 未指定操作。`--version` 输出 `ChapFlow 1.4.0`。`edit`/`append`/`merge`/转书无 `-o` 时有默认另存名；`main` 捕获异常/OSError 输出中文并返回 1。

## 12. 测试与质量门

```bash
python tests/run_tests.py                 # 794 断言
QT_QPA_PLATFORM=offscreen python tests/test_gui.py  # 452 断言；必须看退出码
python tests/test_audit.py                # 202 断言
python tests/test_llmseg.py               # 97 断言，全假客户端不联网
python tests/test_parser_fixes.py         # 34
python tests/test_engine_fixes.py         # 18
python tests/test_gui_fixes.py            # 11（offscreen）
QT_QPA_PLATFORM=offscreen python tests/test_review_fixes.py  # 24
python tests/verify_runtime_tmpdir.py     # 打包解包目录闸门
```

- 断言数随套件变动以运行输出为准；本文数字为 1.4.0 当前结果。四主套件当前全绿，EPUBCheck 5.1.0 复核 book2/book3/全毛病标准化产物 0 error 0 warn。
- 新回归优先加 `tests/test_review_fixes.py` 或对应套件；修 bug 的标准是旧代码失败、新代码通过。改导出/修复/标准化须 EPUBCheck 复核；GUI 测试收尾要关闭/deleteLater 顶层控件、close session、等 QThreadPool 完成，避免退出 access violation。
- DOCX/XHTML 修复测试覆盖布尔属性、畸形实体、页内脚本剥离、URL 编码、子进程隔离灾难输入等；失败操作必须回滚 `new_files/new_manifest/spine_append/history/dirty`。

## 13. 构建与发布

- 单文件 PyInstaller 6.22.3；`python build_exe.py` 生成 `ChapFlow.spec`→打包 `dist/ChapFlow.exe`→复制到普通临时目录执行 `--selftest`。`--spec` 只生成 spec，`--version` 读版本不 import GUI。打包入口不要改回裸 PyInstaller 命令（会丢 runtime_tmpdir）。
- **解包目录**：`RUNTIME_TMPDIR = r"%USERPROFILE%\AppData\LocalLow\ChapFlow\Runtime"`，写死在生成的 spec `runtime_tmpdir`。Windows 低完整性进程不能写 Medium 目录；LocalLow 低/中/高完整性均可写，避免弹窗 `Could not create temporary directory!`（Python 启动前）。不要改成 `%TEMP%`/`%LOCALAPPDATA%`/裸 `%USERPROFILE%` 或用 TEMP 覆盖掩盖问题；`verify_runtime_tmpdir.py` 检查上述约束。
- 验证：在普通目录/带 Low 标签目录复制 exe 后跑 `--selftest`（期望退出0、`SELFTEST-OK resources=37 icons`）、GUI启动冒烟、`VersionInfo.FileVersion` 与 `__version__` 一致。
- 发布：工作区无 `.git` 时在独立 clone 同步改动；只同步跟踪源码/文档/测试，不带 `_research/build/dist`。`git add/commit/push main`；`gh release upload v1.4.0 dist/ChapFlow.exe --clobber -R Utpop/ChapFlow` 替换同版本资产；下载回验 SHA-256、大小、版本、`--selftest`。每次发布产物复制回工作区根 `ChapFlow.exe` 与 `dist\ChapFlow.exe`。GitHub 账户 `Utpop` 已登录，repo `Utpop/ChapFlow` 公开。

## 14. 已知边界与修改检查

- 含 `META-INF/encryption.xml` 的书可打开编辑但拒参与合并；标准化改名会跳过并警告。
- 空目录/空 spine 导出必报 error，无法凭空补正文；阅读器是 `QTextBrowser`，复杂 CSS 与浏览器有差异，不执行脚本；正文编号后交叉引用文字不改写。
- 正文编辑对含图片/表格的章节禁止改段数；DOCX 复杂元素不保留；LLM 默认关闭且仅标题候选联网，密钥/错误信息不得回显明文。
- 修改前 grep 调用点（CLI、GUI、测试、API）；保持 `Session.export` 只读、计划/执行同源、save 前 dry-run、href 双射、堆栈/事务回滚。改完跑四主套件+专项+新回归；改打包再跑 `verify_runtime_tmpdir.py` 与 selftest；只在 `agent.md` 记录当前事实。
