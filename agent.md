# agent.md — ChapFlow 项目导览（给后续 agent 的说明书）

> 面向对象：接手本项目的 AI agent / 人类维护者。
> 目标：**读这一份就能安全改代码**，不必先通读 2.3 万行源码。
> 版本基线：`src/chapflow.py` `__version__ = "1.4.0"`；本文对应 2026-12-22 的代码状态。
> 若代码与本文冲突，**以代码与测试为准**，并回来更新本文。

---

## 0. 三十秒速览

| 项 | 值 |
|---|---|
| 是什么 | EPUB **目录（TOC）编辑器**：打开一本书 → 改目录 / 加正文 / 改元数据 → 原样写回 |
| 语言/运行时 | Python 3.9+（本机 3.15.1 验证）；引擎**纯标准库**，界面需 `PySide6-Essentials` |
| 入口 | GUI：`src/chapflow_gui.py`（或双击 `ChapFlow.bat`）；CLI：`src/chapflow.py` |
| 核心不变量 | **只重写被改动的内容**：未改条目按原始字节复制，XML 只动目标节点 |
| 规模 | 引擎 9.6k 行、GUI 8.4k 行、测试 7.1k 行（4 个套件，共 1545 项断言：794 / 452 / 202 / 97，与 README 一致） |
| 目录 | `src/`（引擎+界面）、`tests/`（4 套件+样本生成）、`docs/`（审查报告）、`assets/`、`tools/`（epubcheck） |
| 状态 | 四套件全绿；EPUBCheck 复核各产线（含新增的 EPUB 3 标准化）均 **0 error 0 warn** |

---

## 1. 五分钟建立心智模型

### 1.1 数据流

```
        ┌──────────────┐        ┌──────────────┐
        │  CLI         │        │  GUI         │
        │ chapflow.py  │        │ src/ui/*     │
        └──────┬───────┘        └──────┬───────┘
               │   都只调 Session 的方法 │
               └───────────┬───────────┘
                           ▼
                  ┌─────────────────┐
                  │    Session      │  编辑会话：目录模型 + 撤销栈 + 新增/删除登记
                  └────────┬────────┘
        ┌──────────┬───────┼────────┬───────────┐
        ▼          ▼       ▼        ▼           ▼
    EpubBook    Node 树  export_epub  validate_bytes  repair/numbering
   (ZIP+XML)  (目录模型) (重建三处)   (结构自检)      (修复/编号)
        │          │
        ▼          ▼
      mmap        xmldom（保真 XML DOM：保留注释/DOCTYPE/PI/空白/属性顺序）
```

### 1.2 三个必须记住的概念

1. **`Session` 是唯一的状态容器。** GUI 与 CLI 都不许直接改 XML；它们调 `Session` 的方法，
   由 `Session` 改 `Node` 树 / `book.pkg` / `new_files`，并把改动包进撤销栈。
2. **`Node` 树是目录的唯一真相。** 节点路径是 **1 基**下标字符串（`"1.2.3"`）。
   `kind` 只有 `"doc"`（指向正文）与 `"group"`（无链接大标题）两种，
   但**带子项的 doc 也当大标题用**（`Node.is_group_like`，兼容别的软件导出的「带链接的卷」）。
3. **一次改动要同步三处**：`nav.xhtml`、`toc.ncx`、`spine`。任何目录类改动都必须
   在 `export_epub()` 里同时照顾到这三处，否则 EPUBCheck 会报 RSC-005 / NCX-001。

### 1.3 「导出」是唯一的写盘路径

`Session.export()` → `export_epub()` 返回**完整字节流** → `validate_bytes()` 自检 →
写入 `out.tmp` → `_atomic_replace()` 覆盖目标。

- `dry_run=True` 时**不写文件**，但仍会跑完整管线（含自检），用于「校验」按钮与保存前试运行。
- **导出绝不允许改动会话状态**（这是 2026-11-14 修复的不变量，见 §6.2）。
  卷标题页在 `export_epub` 内部对 `clone_toc(toc)` 的副本补齐，不回写 `self.toc`。

---

## 2. 文件地图（按「你要改什么」索引）

### 2.1 引擎 `src/`

| 文件 | 行数 | 职责 | 什么时候动它 |
|---|---|---|---|
| `chapflow.py` | 5.5k | `EpubBook`、`Node`、`Session`、`export_epub`、`validate_bytes`、`repair`、编号、合并、CLI | 绝大多数功能改动 |
| `xmldom.py` | 356 | 保真 XML DOM：`X`、`parse_xml`、`serialize_xml`、`el/tx/detach`、`get_loose` | 解析/序列化行为、实体处理 |
| `txtconv.py` | 576 | TXT：编码嗅探、标题识别、切分、段落、XHTML 生成、`SplitRules` | TXT 导入、分章规则 |
| `docxconv.py` | 770 | DOCX(OOXML)：样式/大纲层级、列表、表格、图片、渲染 | DOCX 导入 |
| `llmseg.py` | 1.18k | LLM 辅助切分：配置、候选、裁决、护栏、HTTP 客户端 | LLM 相关（默认关闭，不影响主流程） |
| `chapflow_gui.py` | 104 | GUI 入口、`--selftest` | 启动参数、打包自检 |

`chapflow.py` 内部区段（按文件里的 `# ====` 分隔注释）：

```
1  模块头 / 常量
2  路径工具        dirname basename split_anchor resolve_href relative_path encode_href
3  TOC 模型        Node clone_toc count_nodes first_file_of needs_volume_page
                   make_volume_pages flatten_files collect_files
                   parse_path locate parse_target move_node _detach _order_key
4  EPUB 读取       EpubBook（mmap + ZipFile，_load 解析 container/OPF/nav/NCX/spine）
5  nav / ncx       parse_nav parse_ncx href_of _build_nav_ol _build_ncx_points
                   write_nav_text build_nav_text write_ncx_text build_ncx_text
6  （保留）
7  导出            export_epub _drop_empty_groups _BookFiles _atomic_replace
                   _ensure_manifest_item _reorder_spine _set_dc _set_meta ...
8  自检            validate_bytes _strict_parse_error clean_xhtml_text
8.5 正文编辑      apply_chapter_text chapter_text_of _rewrite_block_text
9  会话            Session（编辑 API、撤销、追加、合并、元数据、修复、导出）
9.5 合并辅助      guess_media_type _rewrite_external_refs
9.10 编号         cn_to_int int_to_cn parse_chapter_number scan_numbering _bucketize
10 直接转书        _pack_epub txt_to_epub docx_to_epub
11 epubcheck      find_java find_epubcheck run_epubcheck
12 CLI            build_parser cmd_* apply_ops main
```

### 2.2 界面 `src/ui/`

| 文件 | 行数 | 职责 |
|---|---|---|
| `main_window.py` | 1.84k | 主窗口：菜单/工具栏/目录树/预览/日志/状态栏；`Worker`(QRunnable) 后台任务；保存与导出 |
| `dialogs.py` | 2.85k | 全部业务对话框：追加、新建章节、格式转换、合并、校验报告、编号、书籍信息、LLM 设置、关于 |
| `models.py` | 284 | `ChapterTreeModel`(QAbstractItemModel) + `ChapterFilterProxy`（搜索过滤 + 拖放行号映射） |
| `widgets.py` | 1.26k | 卡片、统计行、封面、日志、空状态、`ChapterDelegate` 自绘 |
| `reader.py` | 545 | `EpubView`（`epub:/` 资源加载）、`ReaderWindow`（阅读+改正文）、`ChapterPreview` |
| `theme.py` / `tokens.py` | 567 / 46 | QSS 生成 / 颜色尺寸字体令牌 |
| `icons.py` / `fonts.py` / `paths.py` | 251 / 51 / 32 | SVG 图标（运行时染色）、字体回退、资源路径（兼容 PyInstaller） |
| `splitmem.py` | ~130 | 分章规则记忆（QSettings）：上次设置 + 正则输入历史 |
| `jobs.py` | 102 | `run_blocking()`：把阻塞任务丢进 QThread + 局部事件循环，UI 可重绘可取消 |

### 2.3 测试 `tests/`

| 套件 | 断言数 | 覆盖 |
|---|---|---|
| `run_tests.py` | 794 | 引擎全功能：增删改移、三处同步、TXT/DOCX 导入、合并、校验修复、编号、升级、EPUB 3 标准化（含「全毛病」样本与 EPUBCheck 复核）、元数据、IO、href 可逆性 |
| `test_gui.py` | 452 | 界面串联（离屏）：打开/选择/改名/撤销/移动/搜索/对话框/阅读器/导出/空状态/标准化按钮位于「关闭」左侧、无计划也可用 |
| `test_audit.py` | 202 | 边界与异常：XML 健壮性、路径、回滚、资源释放、TXT 边界、CLI 退出码、图标 |
| `test_llmseg.py` | 97 | LLM 切分（全走假客户端，**不联网**） |

```bash
python tests/make_fixtures.py   # 首次：生成 fixtures/（已入库，通常不用跑）
python tests/run_tests.py       # 引擎
python tests/test_llmseg.py     # LLM
python tests/test_audit.py      # 边界
QT_QPA_PLATFORM=offscreen python tests/test_gui.py   # 界面（必须离屏）
```

**契约**：每个套件 `exit 0` 表示全通过；失败项会打印 `✗` 并以 `1` 退出。

---

## 3. 关键 API 速查

```python
import chapflow as CF

book = CF.EpubBook("book.epub")     # 只读：metadata/manifest/spine/toc/toc_source/warnings
book.info()                         # 汇总字典；book.close() 释放 mmap（可重复调用）

s = CF.Session("book.epub")         # 编辑会话
s.toc                               # List[Node]；s.tree() 转成 dict

# —— 目录编辑（全部返回一句中文说明，全部可撤销）——
s.rename("1.1", "新标题")
s.move("1.2", "3")                  # 目标语法："3" | "2.1" | "end" | "end:2"
s.move_many(["1.1", "1.2"], "end:3")# 成组移动：一步撤销、相对顺序不变
s.delete("1.3", mode="auto", physical=True)   # mode: auto|promote|cascade
s.add_group("第二卷", at="end")
s.wrap_group(["1.1", "1.2"], "第一卷")
s.promote_to_top("1.1.2")

# —— 内容导入 ——
s.append_txt("a.txt", group_title="番外", split="auto", para_mode="line")
s.append_docx("b.docx", split_level=2)        # 2 级标题保留层级
s.add_chapter("新章", "正文……")               # 直接输入正文
s.edit_chapter_text("OEBPS/Text/ch01.xhtml", "改过的正文")
s.merge_epubs(["b1.epub", "b2.epub"], group_each=True)

# —— 元数据 ——
s.metadata()                                   # 当前值快照
s.update_metadata({"creators": "张三"})         # 只提交要改的键
s.set_cover(png_bytes)

# —— 导出 / 校验 / 修复 ——
rep = s.export("out.epub", sync_spine=True, prune_broken=True)
rep = s.export(os.devnull, dry_run=True)        # 只自检，不写盘、不改会话
plan = s.repair_plan()                          # 只读，列出可修项
logs = s.repair()                               # 一次修完，整批一步撤销

# —— 编号 / 升级 ——
s.numbering_plan(scope="all", per_group=False)
s.renumber(add_missing=True)
s.upgrade_to_epub3("out3.epub")                 # EPUB2 → EPUB3（另存为）
plan = s.standardize_plan()                     # 只读：标准化为 EPUB 3 要做哪些事（幂等）
res = s.standardize()                           # 会话内整批标准化：一步撤销，不写盘
# 界面唯一入口：校验报告底部独立按钮（固定在「关闭」左侧，不在主工具栏/菜单）；CLI：standardize [--dry-run]

# —— 撤销 ——
s.can_undo / s.undo() / s.redo() / s.undo_depth     # 上限 100 步
```

`Session.export()` 报告字段：
`bytes, removed_files, added_files, created_nav, created_ncx, reordered_spine,
synced_headings, pruned_manifest, pruned_spine, fixed_uid, warnings, issues,
volume_pages, version_from, version_to, upgraded, upgraded_docs, spine_count`

`validate_bytes(data)` 返回 `[{"level": "ok"|"warn"|"error", "text": ...}]`。
**error 即「不该保存」**：GUI 保存前会 dry-run，有 error 就一个字节都不写。

---

## 4. 必须遵守的工程约定

### 4.1 保真读写

- **XML**：只用 `xmldom`。它会保留注释 / DOCTYPE / 处理指令 / 原始空白 / 属性顺序。
  不要用 `xml.etree` 改写文档（它丢注释、改属性顺序）。`_strict_parse_error()` 里用
  etree 只是**判定合法性**，不参与回写。
- **ZIP**：`mimetype` 必须首条且 `STORE`、无 extra field。未改条目走
  `zf.open()` + `shutil.copyfileobj()` 流式复制，**不要**把整本读进 dict。
- **写盘**：一律 `out.tmp` → `_atomic_replace()`（内含 5 次退避重试，应对 Windows
  杀毒/索引器瞬时占用）。

### 4.2 编码

- 读：`utf-8-sig → utf-8 → gb18030` 嗅探（`EpubBook.text` / `_decode_xml_text`）。
  **禁止** `decode("utf-8", "replace")` 后回写——替换符会永久写进目录。
- 写：字节恒为 UTF-8，且必须 `_fix_xml_decl()` 把声明里的 `encoding="gb2312"` 改掉。

### 4.3 撤销与事务

- 每个用户可见操作 = **恰好一步撤销**。`push()` 前先做参数校验，失败不留撤销步。
- 多写操作（合并、追加、修复）用 `with self._atomic():` 包住；异常时自动回滚到进入前
  并弹出这次快照，撤销栈回到原深度。

### 4.4 目录模型的坑

- `Node.is_group_like` 而不是 `kind == "group"`：带子项的 doc 也算大标题。
- `_drop_empty_groups()` 只丢**真正空**的组；`kind="doc"` 且无 file **但有子章**的
  节点要**降级成 group**，绝不能连子章一起丢（§6.1）。
- `playOrder` 规则：**指向同一目标的 navPoint 共用同一序号**，序列允许回跳（`1,2,3,1`）。
- 卷标题页：`needs_volume_page()` 判定「无正文」或「与首章同址」→ `make_volume_pages()`
  在导出时补 `partNN.xhtml`。这是为了避免手机阅读器把「卷名 + 第一章」当重复项吞掉。

### 4.5 界面层纪律

- 界面只做三件事：**渲染 Session 状态、收集用户操作、调 Session 方法**。不改 XML。
- 耗时操作（打开/导出/合并/校验/LLM）必须走后台：主窗口用 `_run()`（QThreadPool），
  对话框用 `jobs.run_blocking()`。**不要**在 UI 线程里跑网络或整本读写。
- 拖放行号必须经 `ChapterFilterProxy.dropMimeData()` 映射（过滤态下代理行 ≠ 源行）。
- 阅读器资源走 `epub:/<包内路径>`，`loadResource` 直接返回字节，不落临时文件；脚本一律剥离。

---

## 5. 常见改动怎么做（配方）

### 5.1 加一个 Session 编辑方法

```python
def my_edit(self, path: str, value: str) -> str:
    node, parent, idx = locate(self.toc, path)      # 1. 先校验（失败不占撤销步）
    if not value.strip():
        raise ValueError("值不能为空")               # 2. 中文、可展示的错误
    self.push()                                     # 3. 再 push
    node.title = value.strip()                      # 4. 改模型
    self.dirty = True
    self.log.append("...")                          # 5. 记日志
    return "已……"                                   # 6. 返回一句人话
```

配套：CLI 加 `cmd_*` 子命令 + `build_parser()` 注册；GUI 加按钮并调该方法；
测试加进 `run_tests.py` 的一个 `test_*` 并在 `main()` 里调用。

> 标准化（1.4.0）：`_std_build_draft()` 在 OPF 克隆上做全部改写并同时服务
> `standardize_plan()`（只读）与 `standardize()`（提交）；新规则加在它的步骤里即可，
> 计划与执行会一起生效。提交时 `push()` 一次；`_snapshot()` 现包含
> `book.version / nav_path / ncx_path`，撤销/重做会完整回滚版本与 nav 路径。
> **界面主流程（校验 / 导出 / 保存）不调用 `standardize_plan()`**：它会把整本 XHTML
> 解析 + 规范化一遍，大书上拖慢校验；报告底部始终有「标准化为 EPUB 3」按钮，点击后
> 由 `standardize()` 真正执行并给出日志。`ReportDialog(std_plan=...)` 仅显式传入时显示计划卡片。
>
> **`Worker.run` 期间禁用自动 GC**（结束后 `gc_restore` 信号交主线程 `_restore_gc` 恢复并
> `gc.collect()`）：PySide 的 QObject 包装器只能在主线程析构，否则大书标准化时工作线程里
> 的一次 GC 就会 access violation 崩溃。不要在 worker 线程里 `gc.enable()/collect()`。

### 5.2 加一条校验规则

在 `validate_bytes()` 里用 `ok/warn/fail` 三选一追加。注意：
**判 error 的项必须真的能拦住保存**（GUI 保存前 dry-run 会看 error 数），
且要能被 `repair()` 修掉，否则用户会卡在「无法保存且无法修复」。

### 5.3 加一条修复规则

1. `repair_plan()` 里加一条 `{"key","label","count"}`（只读试算）；
2. `repair()` 里落实，**必须已 `push()` 过**（`repair()` 开头统一 push，整批一步撤销）；
3. 若涉及包层，把逻辑放进 `_apply_opf_fixes()`——`repair_plan()` 在序列化克隆上
   调同一函数，保证「计划说能修」与「实际修掉」一致。

### 5.4 改分章规则 / 标题识别

- 内置规则在 `txtconv._HEADING_RULES`；用户规则在 `SplitRules` + `build_matcher()`。
- 用户自定义正则一律走 `compile_user_regex()`（拦嵌套量词）+ 匹配前截到
  `MAX_TITLE_LEN`（45 字）。**不要**直接 `re.compile(用户输入)`。
- 「特殊章节」名单只有一份：`txtconv.SPECIAL_HEADS`（`chapflow.is_special_chapter` 引用它）。

---

## 6. 已知陷阱与近期修复（务必不要改回去）

### 6.0b 解析三处统一 + 合规判定与容错解析分离（2026-12-05 修，1.3.5）

1.3.4 只把 manifest 侧的 href 读取统一到了 `resolve_entry()`，nav / NCX 两条路径漏了。
后果不是「警告还在」，而是**修复器删数据**：同一本书里 manifest 认得、目录认不得，
目录条目的 `file` 被解成不存在的路径，`repair()` 把它当死链删掉，
正文文件留在包里但没人引用，导出的 nav/ncx 是空目录。

现在三条不变量（比 6.0 更硬）：

1. **可用条目集合只有一个来源**：`EpubBook.href_space()`（包内条目 + 会话内新建）。
   manifest / nav / NCX / 修复器 / 导出五处都从这里取，不许各自拼集合。
2. **读 href 一律 `resolve_entry(base, href, entries)`**，nav 与 NCX 的解析函数
   都带 `entries` 参数且**必须传**；导出写 nav 时也要传（`write_nav_text(..., entries)`）。
3. **合规判定用 `resolve_strict()`，容错解析只用于「打开别人的书」**。
   拿容错结论判合规会得到「内部 0 错误、EPUBCheck 报 RSC-001」，报告一旦不可信，
   用户就会把有问题的书导出去。导出侧则主动规范化 href 并在报告里如实说明改写了几个。

配套的两条硬保险：

- `repair()` 若这一轮会把顶层目录删到空，整轮放弃目录层改动并报 warn。
  解析错位历史上已经发生过两次，删除操作不该是「一次判断就不可逆」。
- `landmarks` / `page-list` 的存活集合是**包内真实条目**，不是「目录里引用的文件」。
  封面 / 版权页按规范不必出现在 toc 里，用后者会把它们当死链删空。

回归：`run_tests.py [42]` 覆盖 nav 侧解析、删空安全网、严格解析、landmarks 保留、
缓存时效、媒体类型统一、压缩策略、并发保存、repair 无动作不置脏。

### 6.0 href 与 ZIP 条目名必须可逆（2026-12-05 修，最重要的一条）

`resolve_href()` / `encode_href()` 是**一对可逆变换**：`resolve_href("", encode_href(p)) == p`。
任何"把 ZIP 条目名写进 href"的地方都必须过 `href_for()`，任何"读 href 判存在/判重"的地方
都必须过 `resolve_entry()`（它会在解码结果不存在时退回字面名再试一次）。

以前补登记用的是 `relative_path()` 的产物（原始条目名），`encode_href` 又保留已有的 `%`，
于是 `33%28004%29.jpg` 写进 href 后解码成 `33(004).jpg` → 判缺失 → 删条目 → 再补登记，
**每轮循环一次，用户反复点「修复」也永远修不掉**（截图里的两条警告就是这个循环的两端）。

配套三条不变量：

1. 写 href 只准用 `href_for(relative_path(...))`——**字面 `%` 会被编码成 `%25`，这是对的**。
2. 读 href 只准用 `resolve_entry(base, href, entries)`，禁止裸 `unquote`。
3. `repair()` 必须**修到不动点**：`_plan_signature()` 每轮必须严格缩小，不缩小就停手
   并把剩余项写进日志（`仍有 N 项无法自动修复`）。只修一轮不复算，等于没有修复契约。

回归测试：`run_tests.py` 的 `[41] href 与 ZIP 条目名必须可逆`。

### 6.1 卷正文页失效时不能连子章一起丢（2026-11-14 修）

`repair()` 会把「卷自身正文页不存在、但有子章」的节点降级为无链接分组（`kind` 仍是
`doc`、`file` 已清空）。`_drop_empty_groups()` 必须把这种节点**改成 group 并保留**，
否则整卷连同全部子章在导出时消失——用户只看到「1 个条目」的修复提示，实际丢掉几十章。

```python
if n.kind == "doc" and not n.file and not n.children:
    counter[0] += 1; continue          # 真空壳才丢
if n.kind == "doc" and not n.file:
    n.kind = "group"                   # 有子章：降级保留
```

### 6.2 导出必须是只读操作（2026-11-14 修）

以前 `Session.export()` 先调 `fix_swallowed_groups()`，把卷页塞进 `new_files` /
`new_manifest` / `spine_append` 并置 `dirty=True`，**且不占撤销步**。
后果：点一次「校验」或「另存为」，用户凭空多出无法撤回的未保存改动。
现在卷页只在 `export_epub()` 内部对 `clone_toc()` 副本补齐。

**任何让 `export()` 修改 `self.*` 的改动都是回归。**

### 6.3 `repair()` 不能删合法远程资源（2026-11-14 修）

EPUB3 允许 `href="https://cdn…/a.css"`（`properties="remote-resources"`）。
这类 manifest 项的 `resolve_href()` 返回 `None`，**必须跳过存在性检查**，
否则 `_apply_opf_fixes()` 会把它们当「指向缺失文件」删掉。

### 6.4 覆盖保存后必须重建 ZIP 索引（2026-11-14 修）

`EpubBook.reopen()` 曾经用 `rebuild_index=False`。覆盖写盘后包内条目已变，
旧 `infos`/`order` 会让 `has()` 永远查不到新章节、下次导出按旧 `order` 打包。
现在 `reopen()` / 按需重开（`read()`）都 `rebuild_index=True`。
**目录模型在 `Session.toc` 里，不在 `EpubBook`，重建索引不会丢编辑状态。**

### 6.5 外链判断大小写不敏感（2026-11-14 修）

`_is_external_href()` 按「协议名」判定，不枚举小写字面量。`HTTP://`、`MAILTO:`、
`FILE:` 都是外链；`Chapter 1: 夜雨.xhtml` 这种带冒号的文件名仍是包内路径。

### 6.6 用户正则的灾难性回溯（2026-11-14 修）

`(a+)+$` 配 40 个 `a` 就能让进程卡死几分钟（UI 直接「未响应」）。
`compile_user_regex()` 拒绝嵌套量词，`build_matcher()` 匹配前截到 45 字。
正则来自 GUI 输入框与 QSettings，可能由第三方提供，必须当不可信输入处理。

### 6.7 LLM 配置的布尔与地址（2026-11-14 修）

- `bool("false") is True`：手改配置写 `"enabled": "false"` 曾会**打开**联网。
  统一走 `_to_bool()`。
- `base_url` 只接受 `http(s)://`。`file://` 会让 urllib 直接读本机文件，
  内容片段又经错误信息回显——等于把本地文件当「模型回复」。
- 响应体读取上限 `MAX_RESPONSE_BYTES`（2 MB）。

### 6.8 GUI 测试的退出码（2026-11-14 修）

`tests/test_gui.py` 的 `main()` 返回后若把局部 `QApplication` 交给解释器回收，
而 100+ 顶层控件仍活着，进程会以 access violation 崩掉（断言全绿、退出码非 0）。
现在 `main()` 末尾显式 `close()` + `deleteLater()` 全部顶层控件、关掉 session 的
`book`、删掉测试用 QSettings 目录，然后 `sys.exit(main())`。

> 反面教材：曾试过 `os._exit(rc)` 跳过解释器收尾，反而**必然崩溃**。不要再用。

### 6.9 其它仍需注意的点

- `EpubBook` 用 mmap：Windows 上**覆盖原文件前必须 `close()`**。`Session.export()`
  已用 `_LIVE_BOOKS` 收集同路径的活 book，替换前后自动松手/重开。
- `ChapterFilterProxy.dropMimeData()` 的行号映射不要删，否则搜索过滤时拖放会落错位置。
- `models.py` 的 `dropMimeData` 里 `except Exception: return False` 是**故意的**
  （业务层已校验），但失败没有用户反馈——若要做提示，改成信号回调，别改成抛异常。
- `_read_metadata` 里 `calibre:series_index` 只判断一次（历史重复项已清理）。
- `merge_epubs` 里非 UTF-8 正文（GBK 章节）解码失败时**跳过链接改写**，
  只会在 `warnings` 里体现为「没有可映射的目录条目」这类间接信号——这是已知局限。
- 编号重排**只替换数字**，不改单位（`第X节` 不会被改成 `第X章`）；
  `_bucketize` 按目录顺序分桶，不按「第一个含叶子的层」截断。

---

## 7. 环境与排障

```bash
# 依赖
py -3 -m pip install PySide6-Essentials      # 界面
py -3 -m pip install pyinstaller             # 打包（可选）

# 运行
py -3 src/chapflow_gui.py [book.epub]
py -3 src/chapflow.py tree book.epub
py -3 src/chapflow.py validate book.epub --epubcheck     # 需要 Java 11+

# 打包
py -3 build_exe.py                            # → dist\ChapFlow.exe（含 --selftest 验证）
py -3 tests/verify_runtime_tmpdir.py          # 自解包目录回归闸门
set QT_QPA_PLATFORM=offscreen && dist\ChapFlow.exe --selftest
```

### 7.1 单文件 exe 的解包目录必须落在 LocalLow（2026-12-05 实验定死）

**症状**：exe 双击或命令行启动弹一个只有 OK 的对话框 —— `Could not create temporary directory!`，
退出码 -1，stdout / stderr 全空。弹窗来自 PyInstaller 引导器的 C 代码，发生在 Python 解释器
启动之前，所以没有 traceback、没有日志，用户只看到「双击没反应」。

#### 真根因：**完整性级别（MIC）**，不是火绒

Windows 强制完整性控制规定：**低完整性进程不能往中等完整性的目录写**。用户的 exe 放在
`%USERPROFILE%\Downloads`，而该目录带标签

```
Mandatory Label\Low Mandatory Level:(OI)(CI)(NW)
```

进程从那里启动就**继承低完整性级别**，之后在 `%LOCALAPPDATA%`（无 Low 标签 = Medium）
里 `CreateDirectory` 一律被拒 —— 引导器报的正是那句通用文案。以管理员启动是 High IL，
可以往下写，所以「提权启动一次就正常」；退回普通权限从 Downloads 启动又坏。用户观察到的
现象与此完全一致。

**实测（同一份 exe 字节，只换存放目录）**：

| 宿主目录 | 完整性标签 | `--selftest` |
|---|---|---|
| `Desktop` | 无（Medium） | rc=0 ✅ |
| `Downloads` | `Low Mandatory Level` | rc=-1 ❌ `Could not create temporary directory!` |

#### 修法

```python
# build_exe.py
RUNTIME_TMPDIR = r"%USERPROFILE%\AppData\LocalLow\ChapFlow\Runtime"
```

`%USERPROFILE%\AppData\LocalLow` 是 Windows 专门给低完整性进程用的目录，**出厂即带
Low 标签 + (NW)**，因此低 / 中 / 高完整性三档全能写（完整性只禁「往上写」，不禁「往下写」）。

四条约束：

- **必须落在 LocalLow**：这是唯一低完整性也能写的位置。`%LOCALAPPDATA%`、
  `%USERPROFILE%` 本身都没有 Low 标签，从 Downloads 启动时写不进 —— 正是本 bug 的
  伪装形态。
- **不在 Temp 下**：`%TEMP%` 的值随权限漂（管理员下变 `C:\WINDOWS\TEMP`），且杀软
  对「向 Temp 写 PE」有额外规则。放 Temp 下等于没修。
- **用 `%VAR%` 而不是绝对路径**：引导器调 `ExpandEnvironmentStringsW` 展开，
  同一个 exe 换机器 / 换账号也能用。
- **层数不限**：早先「引导器不递归建目录、只能单层」的结论是**错的**。
  `pyi_utils_win32.c` 的 `_pyi_create_runtime_tmpdir()` 对路径里每个 `\` 各调一次
  `CreateDirectoryW`，多级路径正常。FileCat 的 `%LOCALAPPDATA%\FileCat\runtime`
  写法本身没问题（它的问题同样只是 LocalLow vs Local 的完整性差异）。

#### 决策表（以后再遇到这个弹窗，按此二分）

1. 弹窗里**只有** `Could not create temporary directory!` → 先看 exe 放在哪。
   放在 Downloads / 任何带 `Low Mandatory Level` 的目录 → 就是本 bug，检查
   `RUNTIME_TMPDIR` 是否落在 LocalLow。
2. 弹窗前面还有 `LOADER: failed to create runtime-tmpdir path <P>!` → 路径本身
   建不出来（`runtime_tmpdir` 已生效但目标不可用）。看后面的 Win32 原因：
   `Access is denied` = 权限/完整性；`The system cannot find the path specified` =
   路径含有不存在的盘符或非法字符。
3. 完全没有 `failed to create runtime-tmpdir path` 前缀 → `runtime_tmpdir` 是
   `None`（旧 build），走了 `%TEMP%`。

判据提取（不用跑程序）：

```bash
python -c "import re;d=open(r'dist/ChapFlow.exe','rb').read();m=re.search(rb'pyi-runtime-tmpdir ([\x20-\x7e]{0,90})',d);print(m.group(1).split(b chr(0))[0] if m else 'NONE')"
```

**打包入口改成 `build_exe.py`**（原来的 `build_exe.bat` 直接调 PyInstaller，
命令行没有 `--runtime-tmpdir` 会丢掉这个设置）。`.spec` 由脚本生成、入库可审阅：

```bash
py -3 build_exe.py            # 生成 .spec → 打包 → 自检
py -3 build_exe.py --spec     # 只重新生成 ChapFlow.spec
```

**回归闸门**：`python tests/verify_runtime_tmpdir.py` 守四条（非空、指向 %LOCALAPPDATA%、
不在 Temp 下、只有一层），并检查 `.spec` 里确实是这个值而不是 `None`。

**排查方法**：先用 `--console --debug bootloader` 打一份调试版，bootloader 会把每一步
打到控制台，最后一行直接给出真实原因（是 create 失败还是路径不存在）。比反复猜杀软快得多：

```bash
python -m PyInstaller --noconfirm --clean --onefile --console --debug bootloader \
    --name CFDbg --icon assets/chapflow.ico --add-data "assets;assets" \
    --paths src --hidden-import PySide6.QtSvg --collect-submodules ui \
    src/chapflow_gui.py
```

**验证规则**：

1. 必须在**普通目录**里验证（复制出去，不要在带特殊 ACL 的工作区里跑）。
2. 验证三件套：`--selftest`（资源随包分发）、GUI 启动冒烟（启动后 8 秒仍在运行）、
   `VersionInfo.FileVersion` 与 `__version__` 一致。
3. 不要用 `TEMP=<某路径>` 去「绕过」报错——修好之后本来就不该依赖 %TEMP%，
   用覆盖去让它「能跑」等于把坑重新藏起来。
4. **必须从带 `Low Mandatory Level` 标签的目录再跑一次**（`Downloads` 就是现成的）：
   这是用户真实的失败场景，只在 Desktop 验证会漏掉整个完整性级别问题。

**这不再是「开发环境干扰项」，而是本产品的核心约束**：`Downloads`、沙箱工作区等目录带
`Low Mandatory Level` 标签，子进程继承低完整性级别后写不进 `%LOCALAPPDATA%`。
这正是 §7.1 那个 bug 的成因，所以解包目录必须落在 LocalLow。用 `icacls <目录>` 能看出来：

```
Everyone:(CI)(DENY)(DC)
Mandatory Label\Low Mandatory Level:(OI)(CI)(NW)
```

这种情况把 exe 复制到工作区外的普通目录即可，产品本身没问题。同理，测试脚本里
`tempfile.mkdtemp()` 在受限目录下抛 `PermissionError` 也是环境问题，跑套件用
`_research/run_suite.py` 垫片。

### 7.2 发布流程（v1.3.3 起的实际做法）

仓库工作副本可能不在 `.git` 里（解压/沙箱环境），发布前先确认：

```bash
git rev-parse --is-inside-work-tree      # 不是仓库就 clone 一份到工作区外
gh auth status                           # 需要 repo scope
```

然后在 clone 里同步源码（排除 `_research/`、`build/`、`dist/`、`__pycache__/`），
跑完整套件，再走三步：

```bash
git add -A && git commit -F - <<'MSG'
release: vX.Y.Z —— <一句话主题>
...
MSG
git push origin main
git tag -a vX.Y.Z -m 'vX.Y.Z —— <一句话主题>' && git push origin vX.Y.Z
gh release create vX.Y.Z <工作区外的 exe> -R <owner>/<repo> \
    --title 'vX.Y.Z' --notes-file <release-notes>.md
```

发布后回验：`gh release view vX.Y.Z --json assets` 看文件名与大小，
下载回来在**工作区外**跑一次 `--selftest`（下载目录同样不能在受限 ACL 下）。

提交信息格式沿用 `release: vX.Y.Z —— <主题>`，正文按「数据正确性 / 功能失效 / 并发与 IO /
性能 / 质量 / 回归 / 文档」分节，每节写清「改了什么 + 为什么 + 怎么验证」。

| 症状 | 排查方向 |
|---|---|
| `ChapFlow.bat` 报「找不到 Python with PySide6」 | 脚本会依次试 `py -3`、`python`、`%LOCALAPPDATA%\Python\pythoncore-*`；手动跑 `python src\chapflow_gui.py` 看真实报错 |
| exe 启动只弹「Could not create temporary directory!」 | 见 §7.1。**先看 exe 放在哪**：在 `Downloads` 等带 `Low Mandatory Level` 的目录里，进程继承低完整性，写不进 `%LOCALAPPDATA%` → 解包目录必须是 `%USERPROFILE%\AppData\LocalLow\...`。跑 `tests/verify_runtime_tmpdir.py` 确认 |
| exe 启动弹「failed to create runtime-tmpdir path … Access is denied」 | `runtime_tmpdir` 已生效但目标不可写：要么落在 Medium-IL 目录而进程是 Low-IL（改 LocalLow），要么目标被 ACL 拒绝 |
| exe 启动弹「failed to create runtime-tmpdir path … The system cannot find the path specified」 | 路径含不存在的盘符或非法字符。**不是**层数问题——引导器会逐级建父目录（见 §7.1 第四条约束） |
| GUI 测试在 CI 里退出码非 0 但断言全绿 | 见 §6.8：检查是否又有人删掉了收尾清理 |
| 导出后阅读器乱码 | XML 声明编码是否被 `_fix_xml_decl()` 改写；有没有用 `replace` 解码 |
| 保存报「目标文件正被其它程序占用」 | `_atomic_replace()` 重试 5 次仍失败；关掉占用程序（杀毒/预览） |
| EPUBCheck 报 RSC-005 | `nav` 里 `<span>` 必须跟非空 `<ol>`；空大标题应在导出时丢弃并写 `warnings` |
| EPUBCheck 报 RSC-001 / RSC-008 | href 与 ZIP 条目名不一致；`resolve_strict()` 判合规、导出期自动规范化并 warn |
| EPUBCheck 报 NCX-001 | `unique-identifier` 没指向存在的 `dc:identifier`；`export_epub` 有 `_fix_unique_identifier()` |

日志位置：`logs/launcher.txt`（启动器记录的 pythonw 路径）。

---

## 8. 改代码的检查清单

动手前：

- [ ] 读 §4 的约定，确认改动落在正确层（引擎 / 界面 / 测试）
- [ ] `grep` 目标函数的所有调用点（CLI、GUI、测试三处都要看）

改完必须：

- [ ] `python tests/run_tests.py` → exit 0
- [ ] `python tests/test_audit.py` → exit 0
- [ ] `python tests/test_llmseg.py` → exit 0
- [ ] `QT_QPA_PLATFORM=offscreen python tests/test_gui.py` → exit 0（**看退出码，不只看"通过 N 项"**）
- [ ] 若改了导出/修复：用 `chapflow.run_epubcheck()` 复核产物 **0 error 0 warn**
- [ ] 新行为有对应断言（加在哪个套件见 §2.3）
- [ ] 同步更新 `README.md` / `docs/功能清单.md` 里被改变的行为描述与断言数

**判定「修好了」的标准**：不是「代码看起来对」，而是「有一条断言在旧代码上失败、
在新代码上通过」。本项目的四份审查报告（`docs/代码审查报告.md`、
`docs/功能审查报告-2026-11-03.md` 等）就是按这个标准写的，可以照抄格式。

---

## 9. 文档索引

| 文档 | 内容 |
|---|---|
| `README.md` | 面向用户的功能说明 + 架构 + 规范约束表（**最详细**） |
| `docs/功能清单.md` | 逐条功能 → 实现入口对照表 |
| `docs/代码审查报告.md` | 2026-11-01 代码质量与安全审查（P0/P1/P2 + 修复记录） |
| `docs/功能审查报告-2026-11-03.md` | 功能有效性与一致性审查（D1–D12 + C1–C6 + 修复记录） |
| `docs/GUI-开发接口.md` | 界面层与引擎的接口契约 |
| `docs/GUI-设计对照.md` | 设计稿与实现的对照 |
| `docs/文案规范.md` | 界面中文文案规范 |
| `docs/性能分析-打开书籍.md` | 大书打开性能的测量与优化记录 |
| `tools/bench_open.py` / `bench_numbering.py` | 性能基准脚本 |

> 文档里的断言数会漂移。**以实际运行输出为准**，发现不一致就顺手改掉——
> 这是维护本项目的常态工作之一。
