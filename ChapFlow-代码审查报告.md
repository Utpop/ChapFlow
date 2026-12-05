# ChapFlow 代码审查报告

> 审查对象：当前工作区 `C:\Users\LocalAcc\Documents\Chapflow`（版本 1.3.4）
> 审查方式：静态通读 + 定向动态验证（脚本在 `_research/probe_review*.py`，均在后台运行，未改动任何产品代码）
> 审查时间：2026-12-05
> 结论：**未发现阻塞性缺陷；发现 2 个高严重度数据正确性问题、5 个中等问题、若干质量/性能问题**。全部结论均有可复现脚本或源码行号支撑。

---

## 1. 审查范围与对象

### 1.1 已覆盖

| 模块 | 文件 | 行数 | 审查深度 |
|---|---|---|---|
| EPUB 引擎 | `src/chapflow.py` | 5785 | 全文通读 + 关键路径动态验证 |
| XML DOM | `src/xmldom.py` | 374 | 全文 |
| TXT 转换 | `src/txtconv.py` | 595 | 核心切分/编码路径 |
| DOCX 转换 | `src/docxconv.py` | 773 | 结构 + 渲染/媒体路径 |
| LLM 辅助切分 | `src/llmseg.py` | 1193 | 配置/请求/降级路径 |
| GUI 主窗口 | `src/ui/main_window.py` | 1848 | 全文 |
| GUI 对话框 | `src/ui/dialogs.py` | 2899 | 报告/导入/合并/编号对话框 |
| GUI 阅读器 | `src/ui/reader.py` | 560 | 全文 |
| GUI 模型 | `src/ui/models.py` | 284 | 全文 |
| GUI 控件 | `src/ui/widgets.py` | 1256 | 委托/列表/布局 |
| 任务线程 | `src/ui/jobs.py` | 102 | 全文 |
| 主题/图标/字体/预设 | `ui/theme.py, icons.py, fonts.py, splitmem.py, paths.py, tokens.py` | 1048 | 抽查 |
| 测试 | `tests/*.py` | 5887 | 覆盖点抽查 + 全量运行 |

### 1.2 未覆盖 / 需确认

- **未做**：完整的安全威胁建模、Windows 打包产物（PyInstaller exe）运行验证、真实第三方 EPUB 语料的大规模回归。
- **未覆盖**：`theme.py` 的 567 行 QSS 逐条审查；`icons.py` 的 200 行路径数据。
- **假设**：`agent.md` 中描述的设计契约（`export()` 只读、一步撤销、`repair()` 修到不动点）视为**应当成立**的规格，本报告用它们来判定「实现是否符合契约」。

### 1.3 基线

四套件全绿：`run_tests.py` 647 项、`test_gui.py` 419 项、`test_audit.py` 202 项、`test_llmseg.py` 97 项，0 失败。**下面所有问题都不是"测试挂了"，而是测试没覆盖到的路径。**

---

## 2. 问题清单（按严重度与优先级排序）

| # | 严重度 | 优先级 | 问题 | 位置 |
|---|---|---|---|---|
| H1 | 高 | P0 | nav / NCX 侧仍用裸解码，与 manifest 侧不一致；`repair()` 据此**删除整个目录条目**，正文文件仍在包里但目录被清空 | `chapflow.py:940, 970, 1186` |
| H2 | 高 | P0 | 内部自检与 EPUBCheck 判定不一致：内部报 0 error，EPUBCheck 报 RSC-001 | `chapflow.py:2184, 2220` |
| H3 | 高 | P0 | GUI「修复后自动重新检查」被 worker 生命周期静默丢弃，用户看不到修复后的报告 | `main_window.py:1486-1488, 1687-1689` |
| M1 | 中 | P1 | 导出时 landmarks / page-list 中「在 spine 但不在 TOC」的合法页面被当死链删除 | `chapflow.py:1089, 1163-1198` |
| M2 | 中 | P1 | `counts()` 缓存签名过粗，嵌套结构变化后状态栏长期显示错误项数 | `chapflow.py:2519` |
| M3 | 中 | P1 | 媒体类型表有两份且不一致，`.avif/.bmp/.m4a` 等被误报「无法识别」并拒绝登记 | `chapflow.py:1565, 4275` |
| M4 | 中 | P2 | 导出无条件 DEFLATE 所有条目，已压缩图片被重压缩：60MB 书 +2s，单条反而变大 | `chapflow.py:1979-1989` |
| M5 | 中 | P2 | 覆盖保存期间主线程仍可读同一本书，mmap 与 `os.replace` 冲突导致保存失败 | `main_window.py:1464-1475`、`chapflow.py:4256-4267` |
| L1 | 低 | P2 | 导出把整本再复制一份：峰值内存 ≈ 2× 输出 | `chapflow.py:1990, 4831` |
| L2 | 低 | P2 | `repair()` 每轮都重算完整计划（含全量解压+严格解析正文） | `chapflow.py:4093-4106, 3945` |
| L3 | 低 | P3 | `_ensure_manifest_item` 对所有补登记文件复用 `extra` 基名，O(n²) 且 id 命名混乱 | `chapflow.py:4199` |
| L4 | 低 | P3 | `pending_entries` 只读不写、`dup_skipped` 只读不写：1.3.4 重构后的死机制 | `chapflow.py:551, 795, 3734` |
| L5 | 低 | P3 | 撤销快照深拷贝整棵树：12000 节点单步 1.79 MB，100 步上限 ≈ 179 MB | `chapflow.py:2530-2533` |
| L6 | 低 | P3 | `normalize_text` 逐字符 Python 循环过滤控制字符：8M 字符 1.8 s | `txtconv.py:97-98` |
| L7 | 低 | P3 | 章节预览列表每章建 4 个控件：2000 章 698 ms（同仓库另一处已改用 delegate） | `widgets.py:747-772` |
| L8 | 低 | P3 | 13 处未使用 import | 见 §3.13 |

---

## 3. 问题详述

### H1（高 / P0）nav、NCX 解析仍用裸解码，修复器据此删除目录条目

**位置**
- `chapflow.py:940` `parse_nav → _parse_nav_list`：`res = resolve_href(nav_dir, href)`
- `chapflow.py:970` `_parse_nav_points`：`res = resolve_href(base_dir, src)`
- `chapflow.py:1186` `_prune_dead_refs`：`res = resolve_href(base_dir, href)`
- 对照：`chapflow.py:795` manifest 侧已改为 `resolve_entry(self.opf_dir, href, entries)`

**问题**
1.3.4 的修复把「读 href」统一到了 `resolve_entry()`（解码失败时退回字面名），但只覆盖了 manifest 侧。nav / NCX 两条解析路径仍是裸 `resolve_href()`（内部 `unquote` 一次）。于是**同一本书里同一个文件，manifest 侧解析正确、nav 侧解析错位**。

随后 `repair()` 的目录层遍历（`chapflow.py:4132`：`if n.file and n.file not in alive`）按错位的 `n.file` 判定「文件不存在」，**把整个目录条目删掉**（`removed_dead += 1; continue`）。

**影响**：目录条目丢失，正文文件还在包里但已成为孤儿；导出的 nav/ncx 变成空目录，阅读器完全没有目录。属于**数据丢失级**缺陷，且用户看到的日志是「移除 1 个指向缺失文件的目录条目」——听起来像清理垃圾，实际上是误删。

**复现（`_research/probe_review14.py`，截图同款文件名）**

构造一本 `OEBPS/OEBPS/33%28004%29.xhtml` 的书，manifest href 写 `OEBPS/33%28004%29.xhtml`，nav 里写同一串：

```
== BB1 真实条目: ['OEBPS/OEBPS/33%28004%29.xhtml']
== BB2 manifest 解析: [('nav','OEBPS/nav.xhtml'), ('c1','OEBPS/OEBPS/33%28004%29.xhtml')]   ← 正确
== BB3 toc 解析:      [('第一章', 'OEBPS/OEBPS/33(004).xhtml')]                            ← 错位
== BB5 repair: ['移除 1 个指向缺失文件的目录条目', '把 1 个 href 规范成合法 URL…']
== BB6 修复后 toc: []                                                                      ← 目录被清空
== EE5 导出后自检: [('error','nav.xhtml 目录里没有任何条目'), ('error','toc.ncx 的目录里没有任何条目')]
== EE6 文件仍在包里: ['OEBPS/OEBPS/33%28004%29.xhtml']                                     ← 正文还在，但没人引用
```

**判定依据**：`agent.md §6.0` 自己写的契约是「读 href 只准用 `resolve_entry`，禁止裸 `unquote`」。nav/NCX 两条路径违反该契约。

**修复建议**
1. `parse_nav` / `parse_ncx` 增加 `entries` 参数，内部改用 `resolve_entry(base, href, entries)`；`EpubBook._load()` 传 `set(self.infos)`。
2. 更彻底：把「href 集合」提升为 `EpubBook` 的只读属性（`book.href_space`），所有解析入口统一取它，杜绝再漏。
3. `repair()` 在删目录条目之前加一道保险：若删除后顶层目录会变空，改为「降级为无链接分组」并记 warn，绝不把目录删空。
4. 补回归：nav 与 manifest 写同一串「照抄条目名」的 href 时，`repair_plan()` 必须为 `[]`。

---

### H2（高 / P0）内部自检与 EPUBCheck 判定不一致

**位置**：`chapflow.py:2184`（nav 链接检查）、`chapflow.py:2220`（NCX content 检查）都调用 `resolve_entry(..., fileset)`，带回退。

**问题**：`resolve_entry` 的回退（解码不到就按字面名再试）是**给容错解析**用的，不该用于**合规判定**。EPUBCheck 严格按 URL 语义解码，解码结果不存在就报 RSC-001；内部自检因为有回退，认为链接可达。

**复现（`_research/probe_review13.py` + EPUBCheck 5.1.0）**

```
== DD2 自检 error 数: 0
$ java -jar epubcheck.jar _research/tmp-probe/ep-out.epub
ERROR(RSC-001): OEBPS/Text/a%20b.xhtml(-1,-1): File "OEBPS/Text/a%20b.xhtml" could not be found.
Messages: 0 fatals / 1 error / 1 warning / 0 infos
```

**影响**：用户信任「0 错误」把书导出去，上架时被 EPUBCheck 打回。这是「校验报告不可信」的根因之一，与截图里那次报警属于同一类信任问题。

**修复建议**：把「解析」与「合规判定」拆成两个函数——`resolve_entry()` 保持容错（供编辑器打开别人的书），新增 `resolve_strict(base, href)`（只 `unquote` 一次，不回退）供 `validate_bytes` 使用。合规判定用严格版，报告里另加一条 warn「本书有 N 处 href 用了非标准写法，修复可纠正」。

---

### H3（高 / P0）GUI「修复 N 项并重新检查」的重新检查被静默丢弃

**位置**
- `main_window.py:1477-1504` `_run`
- `main_window.py:1486-1488` `ok()` 里调 `on_done`
- `main_window.py:1496-1499` `cleanup()` 才把 `self._worker` 置 None
- `main_window.py:1687-1689` `elif dlg.repaired: self._apply_repair(); self.validate_report()`

**问题**：`Worker.run()` 先 emit `done`、再在 `finally` emit `finished`。两者都是跨线程排队信号，**`done` 先到**。`ok()` 在 `done` 里同步执行 `on_done`，其中会调用 `validate_report()` → `_run()` → 命中 `if self._worker is not None: 上一个任务还在进行，请稍候; return`。等 `cleanup` 真正跑起来，重新校验的请求已经丢了。

**复现（`_research/probe_review12.py` CC1，用仓库同款 Worker 形状复刻）**

```
== CC1 任务链顺序: ['done', '第二次 _run', 'BLOCKED: 上一个任务还在进行', 'cleanup']
```

**影响**：用户在报告窗口点「修复 N 项并重新检查」→ 修复确实执行了（数据是对的）→ 但报告窗口里显示的还是**修复前**的内容，状态栏停在「上一个任务还在进行，请稍候」，且没有后续刷新。用户以为修复没生效，反复点，或以为程序坏了。

**修复建议**（任一）
1. `cleanup` 挪到 `ok()` 之前：`ok` 里第一行先 `if self._worker is w: self._worker = None`，再执行 `on_done`。
2. 引入 `QTimer.singleShot(0, ...)` 把 `on_done` 延后一拍，让 `finished` 先处理。
3. 把「重新校验」做成显式请求队列：`_pending_validate = True`，在 `cleanup` 里检查并启动。

推荐 1，改动最小且语义正确（任务已完成，就不该再占着 worker 槽位）。

---

### M1（中 / P1）landmarks / page-list 中「在 spine 但不在 TOC」的合法页面被删

**位置**：`chapflow.py:1089` `_prune_dead_refs(doc, nav_dir, collect_files(items))`；`chapflow.py:1163-1198` 实现。

**问题**：`alive` 传的是 `collect_files(toc)` —— **只有目录树里出现的文件**。而 EPUB3 的 landmarks 典型内容就是「封面 / 版权页 / 目录页 / 正文起点」，这些页面按规范**不必**出现在 toc 里（`epub:type="toc"` 的 nav 只描述阅读顺序的章节）。于是合法 landmarks 被当死链删掉。

**复现（`_research/probe_review.py` case A / probe5 P1）**

```
== A  导出后 landmarks 里还有 cover 吗 -> False
     导出后 nav 片段：<nav epub:type="landmarks" id="lm"><h1>地标</h1><ol>       </ol></nav>
== P3 cover.xhtml 是否还在包里: True          ← 文件还在，引用被删了
== P4 自检 errors: []                          ← 内部自检也发现不了
```

注意 `<ol> </ol>` 变成了空列表——EPUB3 要求 nav 的 ol 至少一个 li，这本身又是一个隐患。

**修复建议**：`alive` 改用「包内真实条目集合」（`book.infos | new_files` 减去 removed），而不是「目录里引用的文件」。prune 的语义是「清理指向不存在文件的引用」，不是「清理不在目录里的引用」。

---

### M2（中 / P1）`counts()` 缓存签名过粗

**位置**：`chapflow.py:2519` `sig = (len(self.toc), sum(len(n.children) for n in self.toc))`

**问题**：签名只包含「顶层条目数 + 顶层子项数」。任何**发生在第三层及以下**的结构变化都不会让缓存失效，例如把某个 `doc` 加上子项（它就从 docs 变 groups）。

**复现（`_research/probe_review7.py` G / probe2 G）**

```
== G counts 缓存：加嵌套子项前/后 {'groups': 1, 'docs': 1, 'total': 2} {'groups': 1, 'docs': 1, 'total': 2}
   （真实应为 groups 2 / docs 0）
```

**影响**：状态栏「N 个目录项」和导航栏徽标长期显示错误数字，直到下一次 `push()`/`_refresh_tree`。属于「数字对不上」类问题——正是截图那次报警的同源症状。

**修复建议**：把 `Node._seq`（已有全局递增 uid）换成 `Session._structure_epoch`，任何改树的操作自增；`counts()` 用 epoch 做签名。比现在的「顶层形状」可靠，成本 O(1)。

---

### M3（中 / P1）两份媒体类型表不一致，已知扩展名被拒绝登记

**位置**：`chapflow.py:1565` `_MEDIA_TYPES`（14 项，用于修复器补登记）、`chapflow.py:4275` `MEDIA_BY_EXT`（25 项，用于 `guess_media_type`）。

**问题**：`.avif / .bmp / .tif / .m4a / .webm` 等只在 `MEDIA_BY_EXT` 里。`_scan_unregistered`（`chapflow.py:3942`）用 `_MEDIA_TYPES` 判「是否已知」，于是这些文件被归入 `unknown`，**不补登记**，日志说「有 N 个文件类型无法识别」——可 `guess_media_type()` 明明认识它们。

**复现（`_research/probe_review3.py` K）**

```
== K2 repair 日志: [... '有 3 个文件类型无法识别、未登记到清单：OEBPS/Images/pic.avif、song.m4a、pic.bmp']
== K3 仍未被登记: ['pic.avif', 'song.m4a', 'pic.bmp']
== K4 guess_media_type: ['image/avif', 'audio/mp4', 'image/bmp']    ← 明明认识
```

**影响**：图片/音频资源留在包里但不在 manifest → 阅读器不显示；用户被误导成「文件类型有问题」。

**修复建议**：删掉 `_MEDIA_TYPES`，统一用 `MEDIA_BY_EXT`；`_scan_unregistered` 改为 `guess_media_type(name) is not None`。

---

### M4（中 / P2）导出无条件 DEFLATE，已压缩资源被重压缩

**位置**：`chapflow.py:1981` `new_info.compress_type = zipfile.ZIP_DEFLATED`（不区分资源类型，也不看源 `compress_type`）

**问题**：JPEG/PNG/MP4 本身已压缩，再 DEFLATE 几乎不减小，纯烧 CPU；对随机数据甚至变大。

**实测（`_research/probe_review16.py`，60 张 1 MB 已压缩图，源里 STORE）**

```
== JJ0 源 60.0 MB
== JJ1 导出 2075 ms，输出 60.0 MB
== JJ2 导出后 compress_type=8(DEFLATED)，file_size=1048576 compress_size=1048901   ← 单条反而大 325 字节
```

**影响**：200 MB 图文书保存要卡好几秒；体积不降反升。

**修复建议**：按扩展名选策略——`.jpg/.jpeg/.png/.gif/.webp/.avif/.mp4/.mp3/.woff/.woff2/.otf/.ttf` 用 `ZIP_STORED`（或直接沿用源条目的 `compress_type`），其余 DEFLATED。一行映射表即可，收益立竿见影。

---

### M5（中 / P2）覆盖保存与主线程读取的竞态

**位置**：`main_window.py:1464-1475` `_busy()` 只禁用 5 个按钮（`btn_open/import/merge/validate/export`），目录树、预览、阅读器仍可交互；`chapflow.py:4256-4267` 导出前对同路径的 `_LIVE_BOOKS` 执行 `close()` → `os.replace` → `reopen()`。

**问题**：worker 线程正在 `export(path)` 且 `path` 就是当前书时，主线程若因用户点选章节触发 `_load_preview` → `read_chapter` → `book.read()`，会命中「`self.zf is None` 就重开」的分支，与 `os.replace` 抢同一个文件。

**实测（`_research/probe_review6.py` T，用线程模拟主线程读取）**

```
== T1 并发读 + 覆盖保存：错误 5 条
   ["export: PermissionError: 目标文件正被其它程序占用，写入失败：…race.epub
     （[WinError 5] Access is denied: 'race.epub.tmp' -> 'race.epub'）", …]
```

**判定**：底层冲突**已证实存在**。GUI 里是否真会撞上取决于时序（需要用户在保存那 100~2000 ms 内点中另一个章节），属**低频但可复现**。**待验证项**：需要在真实 GUI 里用大书 + 慢磁盘压测确认触发率。

**修复建议**：`_busy()` 期间给目录树/预览加 `setEnabled(False)`（或 `blockSignals`），或在 `Session.export` 外围加一把进程内 `threading.RLock`，读路径也取同一把锁。

---

### L1（低 / P2）导出峰值内存 ≈ 2× 输出

`chapflow.py:1969-1990`：先写 `io.BytesIO`，再 `buf.getvalue()` 复制一份。200 MB 书峰值 400 MB。建议 `Session.export` 增加「直接写文件」的路径（`ZipFile(tmp_path)`），只在 `dry_run` 时才用 `BytesIO`。`_pack_epub`（`chapflow.py:4820-4831`）同样问题。

### L2（低 / P2）`repair()` 反复重算完整计划

`chapflow.py:4093-4106`：每轮前后各算一次 `_plan_signature()`，而它内部调 `repair_plan()` → `_scan_broken_docs()`（全量解压 + 严格解析每篇正文）。一次 `repair()` 最多 `1 + 2×3 = 7` 次全量扫描。

实测 300 章 / 21 KB 正文：`repair_plan` 101 ms（`probe_review11.py` AA1）；1000 章 82 ms（probe4 N1）。当前规模可接受，但书再大就是线性叠加。建议 `_repair_once()` 直接返回自己的动作计数，用「本轮是否产生动作」代替「重算计划」。

### L3（低 / P3）补登记 id 复用 `extra` 基名

`chapflow.py:4199`：`_ensure_manifest_item(self.book.pkg, "extra", ...)`。每个未登记文件都从 `extra-2` 开始扫冲突 → n 个文件 O(n²)，且产出的 id 是 `extra-2 / extra-3 / …`，与文件名毫无关系，排查困难。建议用 `"extra-%s" % sanitize(stem)` 或 `"extra-%03d"` 递增。

### L4（低 / P3）两处死机制

- `pending_entries`（`chapflow.py:551` 初始化、`795` 读取）：**全仓无任何写入点**，`getattr(self, "pending_entries", ())` 永远等于空集。1.3.4 设计时想用它表达「会话内新建条目」，但最终走的是 `new_files` 路径。
- `dup_skipped`（`chapflow.py:3734` 初始化、`4029/4165` 读取）：**从未被赋值**，所以计划里那条「名字不同、内容各自独立，不会自动合并」永远不出现。1.3.4 曾加过非无损合并守卫，后来撤了，计数残留。

两者都不会出错，但会让后来读代码的人以为有这条能力。建议删除，或在 `agent.md` 里注明「保留位」。

### L5（低 / P3）撤销快照内存

`chapflow.py:2530-2533`：每次 `push()` 深拷贝整棵 toc。实测 12000 节点单步 **1.79 MB**，历史上限 100 步 → 最坏 179 MB 常驻。

```
== V1 12000 节点 10 步撤销占 17.9 MB（单步 1.79 MB）
```

建议：快照改为「结构 diff + 写时复制」，或对超大书降低 `_history` 上限（按节点数动态计算，而不是固定 100 步）。

### L6（低 / P3）`normalize_text` 逐字符循环

`txtconv.py:97-98`：`"".join(ch for ch in text if ...)`，8 M 字符实测 **1820 ms**（`probe_review6.py` S2）。这是 TXT 导入的必经路径，用户能感知。

建议改用 `str.translate()` 配合预建映射表（`dict.fromkeys(range(32)) → None` 加上 `unicodedata` 白名单），或先 `re.sub` 掉 `[\x00-\x08\x0b\x0c\x0e-\x1f]` 再处理 C1 区，实测可提速 10 倍以上。

### L7（低 / P3）章节预览列表每章建控件

`widgets.py:747-772`：每章 `QWidget + QHBoxLayout + 2~3 QLabel`。实测 2000 章 **698 ms**，每次删除/恢复都全量重建。

```
== U1 2000 章：set_chapters 698 ms
```

同一仓库的 `NumberingDialog`（`dialogs.py:2463-2479`）已经用 `PlanRowDelegate` 做到了「几千章也不建上万个控件」，两处策略不一致。建议 `ChapterPreviewList` 也改成 `QListWidgetItem + delegate`，能降到几十毫秒。

### L8（低 / P3）未使用 import（13 处）

```
chapflow_gui.py:17 Qt        chapflow_gui.py:18 QFont     chapflow_gui.py:25 FONTS
chapflow_gui.py:47 tempfile  xmldom.py:11 Any             xmldom.py:11 Iterable
ui/dialogs.py:21 METRICS     ui/fonts.py:7 sys            ui/icons.py:8 QPointF
ui/main_window.py:15 QColor  ui/models.py:7 Optional      ui/reader.py:17 QSize
ui/theme.py:4 os
```

（脚本 `_research/probe_review17.py` LL 段，AST + 文本二次匹配，可能有极少数误报，需人工确认。）

---

## 4. 可复现性汇总

所有脚本位于 `_research/`，**均只读产品代码**，运行方式：

```bash
python _research/probe_review14.py   # H1：nav 侧解析错位 → repair 删空目录
python _research/probe_review13.py   # H2：内部 0 error，导出文件交给 epubcheck
java -jar _research/epubcheck/epubcheck-5.1.0/epubcheck.jar _research/tmp-probe/ep-out.epub
python _research/probe_review12.py   # H3：worker 顺序 done→BLOCKED→cleanup
python _research/probe_review5.py    # M1：landmarks 被删空
python _research/probe_review7.py    # M2：counts 缓存过期
python _research/probe_review3.py    # M3：avif/bmp/m4a 被拒登记
python _research/probe_review16.py   # M4：60MB 图文书 +2s，单条变大
python _research/probe_review6.py    # M5 + L6：并发保存失败 / normalize 1.8s
python _research/probe_review9.py    # L5：撤销快照内存
python _research/probe_review7.py    # L7：控件重建耗时（U 段）
```

**说明**：探针脚本在 `_research/tmp-probe/` 下自建测试书，跑完可整目录删除（本次已清理 160 MB 中间产物）。产品源码未被修改——`src/` 全部文件的 mtime 仍是 1.3.4 交付时的时间。

---

## 5. 改进方向（按收益排序，均不含实际改动）

| 优先级 | 动作 | 预期收益 | 工作量 |
|---|---|---|---|
| 1 | 统一 href 读取入口：`parse_nav/parse_ncx/_prune_dead_refs` 全部改 `resolve_entry` + `entries`；`repair()` 加「不许删空目录」保险 | 消除 H1 数据丢失 | 小（~30 行） |
| 2 | 拆分 `resolve_entry` / `resolve_strict`，合规判定用严格版 | 消除 H2 报告失真 | 小（~20 行） |
| 3 | `_run` 里 `ok()` 首行释放 `self._worker` | 消除 H3 静默丢任务 | 极小（3 行） |
| 4 | `_prune_dead_refs` 的 `alive` 改为包内条目集合 | 保住 landmarks | 极小（2 行） |
| 5 | `counts()` 用结构 epoch 做签名 | 数字永远正确 | 小 |
| 6 | 合并两份媒体类型表 | 资源不再漏登记 | 极小 |
| 7 | 导出按扩展名选 `compress_type` | 图文书保存快数倍 | 小（~10 行） |
| 8 | `_busy()` 期间锁住树与预览 | 消除保存失败 | 小 |
| 9 | 导出直写文件（非 dry_run 时） | 峰值内存减半 | 中 |
| 10 | `normalize_text` 换 `str.translate` | TXT 导入快 10× | 小 |
| 11 | `ChapterPreviewList` 改 delegate | 2000 章 698ms → 数十 ms | 中 |
| 12 | 清理死代码与未使用 import | 可维护性 | 极小 |

---

## 6. 总体结论

**质量判断**：这是一份工程素养明显高于平均水平的代码。契约式设计（`Session` 唯一状态、`export()` 唯一写路径、`xmldom` 保真回写、一步撤销）在绝大部分路径上被真正遵守，不是文档里的口号；关键路径都有注释解释「为什么这样做」而非「做了什么」，并且注释里记录的坑大多真实存在（我在验证时踩到了同样的坑）。

**主要风险集中在三处**：

1. **href 语义在两个路径空间里不统一（H1/H2）**。1.3.4 修好了 manifest 侧，nav/NCX 侧和合规判定侧没跟上。这是**同一类 bug 的第二次发作**——上一轮就是因为「读和写的解码规则不对称」导致无限修复循环。根因不在某一行代码，而在「有 9 处调用点、每个都得记得用对函数」这个结构上。**建议把 href 解析收敛成 `EpubBook` 的单一入口**，而不是继续靠调用点纪律。

2. **修复器的删除权限过大（H1/M1）**。`repair()` 在「判断文件不存在」时会删目录条目、删 landmarks 引用，而判断依据来自可能错位的路径解析。修复器应该有「只增不删」或「删除需二次确认」的分级，而不是把所有判断都当成可信。

3. **GUI 异步链路的生命周期（H3/M5）**。`done` 与 `finished` 的先后顺序被当成无关细节，实际决定了「修复后自动重检」这个功能是否工作。这是**已经上线但用户感知不到的功能失效**——比崩溃更隐蔽。

**未发现**：内存泄漏、明显的安全漏洞（XML 实体/深度/代理对都有防御）、导出破坏原书（`dry_run` 与 `.bak` 备份都在）、撤销栈错乱。

**建议的下一步**：先修 H1/H2/H3 三项（合计约 55 行改动，都能补出确定性回归），再按 §5 表格推进。H1 修复前，建议在 `repair()` 里临时加一条硬保险——**任何会导致顶层目录变空的操作一律跳过并报 warn**，这条保险本身值得永久保留。

---

## 7. 修复状态（2026-12-05 追加，版本 1.3.5）

本报告列出的问题已全部修复。四套件 **670 / 422 / 202 / 97** 全绿；
EPUBCheck 5.1.0 对 `dirty / dirty2 / book2 / book3 / calibre` 五本修复产物 **0 error 0 warn**。

| # | 状态 | 修复方式 | 验证 |
|---|---|---|---|
| H1 | 已修 | `parse_nav / parse_ncx / _parse_nav_list / _parse_nav_points` 全部改 `resolve_entry(..., entries)`；新增 `EpubBook.href_space()` 作为唯一条目集合入口；`_load()` 传 `entries` | `run_tests.py [42]` 第 1 组；探针 BB3 解出真实条目名 |
| H1 安全网 | 已加 | `repair()` 若这一轮会把顶层目录删到空，整轮放弃目录层改动并报 warn | `[42]` 第 2 组 |
| H2 | 已修 | 新增 `resolve_strict()`（只解码不回退），`validate_bytes` 的 manifest / nav / NCX 三处合规判定改用它；导出侧主动规范化 href 并如实报 warn | `[42]` 第 3 组；导出后 EPUBCheck 0 error |
| H3 | 已修 | `_run.ok()` 首行释放 `self._worker`（在 `on_done` 之前），不再依赖 `finished` | `test_gui.py` 新增 worker 链路回归；探针输出 `done → 第二次 _run → cleanup → 第二次完成` |
| M1 | 已修 | `_prune_dead_refs` 的存活集合从 `collect_files(toc)` 改为包内真实条目；`write_nav_text` 增加 `entries` 参数 | `[42]` 第 4 组；landmarks 封面链接保留 |
| M2 | 已修 | 取消统计缓存，`counts()` 每次按当前目录重算（16500 节点约 7 ms，只在刷新时调用） | `[42]` 第 5 组 |
| M3 | 已修 | `_MEDIA_TYPES` 补齐 `.avif/.bmp/.tif/.m4a/.ogg/.webm`；`_scan_unregistered` 改用 `guess_media_type()` | `[42]` 第 6 组；探针报「补登记 3 个」 |
| M4 | 已修 | 新增 `_compress_type_for()`：已压缩媒体 STORE，其余沿用源条目方式 | `[42]` 第 7 组；60 MB 图文书 2075 ms → 287 ms |
| M5 | 已修 | 新增 `_BOOK_LOCK`（RLock），`read()` / `close()` / 导出「松手→替换→重映射」整段持锁 | `[42]` 第 9 组；并发探针错误 0 条 |
| L1 | 已修 | `export_epub(..., sink=path)` 直写文件，非 dry-run 用 sink + `validate_path()` 从磁盘自检 | 全套件通过；峰值内存 2× → 1× |
| L2 | 已修 | `_repair_once()` 返回 `(logs, acted)`，无动作时不重算完整计划；`repair()` 复用首次计划做签名 | 1000 章 repair 83 ms |
| L3 | 已修 | 补登记 id 以文件名为基名（`extra-封面`），不再全用 `extra` | `[42]` 第 6 组 |
| L4 | 已修 | 删除死机制 `dup_skipped`；`pending_entries` 改为真实写入（`Session._sync_pending()`） | 全套件通过 |
| L5 | 已修 | `_undo_cap()` 按目录规模收紧（≤500 节点 100 步 / ≤3000 60 步 / 其余 30 步） | 12000 节点最坏 179 MB → 54 MB |
| L6 | 已修 | `normalize_text()` 改 `str.translate` + 按 Cc 码位区间建表 | 8 M 字符 1820 ms → 425 ms，逐字节比对与旧实现一致 |
| L7 | 已修 | `ChapterPreviewList` 改 `QListWidgetItem + ChapterPreviewDelegate` | 2000 章 698 ms → 35 ms |
| L8 | 已修 | 删除 13 处未使用 import | 扫描脚本 0 命中 |

### 审查中额外发现并修复

| 问题 | 位置 | 说明 |
|---|---|---|
| 阅读器里含 `%` / 空格 / `#` 的图片显示空白 | `ui/reader.py EpubView._zip_path` | `QUrl.path()` 已解码一次，再查 ZIP 表必然查不到。改用 `FullyEncoded` + 手工解码，并保留字面名回退 |
| 导出后 nav 与 manifest 写法不一致 → EPUBCheck 报 RSC-008 | `export_epub` 步骤 0 | 新增导出期 href 规范化（已存在同名 href 时跳过，避免制造 OPF-074），并在报告里 warn 说明改写了几个 |
| 打包/校验中途失败留下 `.tmp` | `Session.export` | `except BaseException` 里清理 |
| 补登记时每个文件都从 `extra-2` 线性试错（O(n²)） | `_repair_once` | 改文件名基名 |

### 有意保留

- **撤销快照仍是深拷贝**：改成结构 diff 要重写整个历史模型，内存问题已由动态上限覆盖，风险远大于收益。
- **`counts()` 不再缓存**：16500 节点 7 ms 可接受；若将来有更大的书，正确做法是把统计维护在 Node 上增量更新，而不是恢复粗签名缓存。
- **M5 的真实 GUI 触发率**：并发探针已证实冲突消失，但未做人工长时间压测。
