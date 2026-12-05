# ChapFlow「校验报告反复出现同样两条警告」根因分析与改进方案

> 分析对象：`https://github.com/Utpop/ChapFlow`（main 分支，`src/chapflow.py` `__version__ = "1.3.3"`）
> 输入证据：用户提供的「导出校验报告 - ChapFlow」截图（13 通过 / 2 警告 / 0 错误）
> 说明：本文只做分析与设计，**没有修改仓库任何代码**。实验用的临时产物全部在 `_research/`（仓库外），可随时删除。

---

## 0. 结论速览

| 项 | 结论 |
|---|---|
| 截图里那两条警告是什么 | ① `manifest 里 1 个文件被重复登记：OEBPS/OEBPS/33(0004).jpg` ② `包内 1 个文件未登记到 manifest：OEBPS/OEBPS/33%28004%29.jpg` |
| 为什么反复修不掉 | 修复在 **href 的「解码后路径空间」** 里做，落盘时却把 href **原样照抄 ZIP 条目名**。含 `%XX` 的文件名解码一次后指向另一个不存在的路径，于是「删条目 → 补条目 → 又变成未登记」每轮循环一次，永远收敛不了 |
| 为什么"修完再导出"还是原样 | `export_epub` 的 prune（`chapflow.py:1813`）用的是同一个 `resolve_href()`，把 repair 刚补上的条目在写盘前又剪掉了（实测 `pruned_manifest: 1`） |
| 有没有丢数据的风险 | 有。重复登记合并只按「解码后路径」判重，不比字节。两个不同内容、不同拼写的资源会被合并成一个，另一个静默丢失 |
| 校验器本身准不准 | 不齐。`a b.jpg`（href 带裸空格）ChapFlow 判 0 问题，EPUBCheck 判 **ERROR RSC-020**；重复登记 ChapFlow 只给 warn，EPUBCheck 给 **ERROR OPF-074** |
| 改进主线 | ① 建立 `entry_of(href_for(p)) == p` 的双射不变量 ② 修复器注册表（AutoSafe / ConfirmNeeded / Manual） ③ 修到不动点并断言"计划必须缩小" ④ 合并前做字节级无损校验 ⑤ 导出与修复共用同一份包层规范化 |

---

## 1. 问题现象与复现条件

### 1.1 截图现象逐条对照

截图里的状态与本地复现出来的状态**逐字一致**（同样 13 通过 / 2 警告 / 0 错误，同样两条文案，同样的路径字符串）：

| 截图条目 | 本地复现 |
|---|---|
| `manifest 764 个资源全部存在` | 同构（复现书为 5 个） |
| `manifest id 无重复` | 同构 |
| ⚠ `manifest 里 1 个文件被重复登记：OEBPS/OEBPS/33(0004).jpg` | 同文案同路径 |
| ⚠ `包内 1 个文件未登记到 manifest：OEBPS/OEBPS/33%28004%29.jpg` | 同文案同路径 |
| `spine 共 742 项` / nav 741 链接 / NCX 741 节点 | 结构一致，仅数量不同 |

**这两个"警告"其实是同一个问题的两个投影**，不是两个独立缺陷。用户点「修复 2 项并重新检查」，看到的是"修了 2 项"，下一次导出还是这 2 项。

### 1.2 复现条件

包内（ZIP 条目名层面）存在**含合法百分号转义序列的文件名**，例如：

- `OEBPS/OEBPS/33(0004).jpg` —— 字面圆括号
- `OEBPS/OEBPS/33%28004%29.jpg` —— 字面百分号（`%28`/`%29` 是 `(`/`)` 的转义写法）

两类最小复现：

**复现 A（单条目即可，最干净）**
1. ZIP 里放一个条目名为 `OEBPS/33%28004%29.jpg` 的图片；
2. manifest 写 `<item id="i0" href="33%28004%29.jpg" media-type="image/jpeg"/>`（照抄条目名，这是多数中文电子书工具的写法）；
3. 打开 → 校验：`包内 1 个文件未登记`；
4. 点修复 → 日志「移除 1 个指向缺失文件的清单条目 / 补登记 1 个未入清单的文件」；
5. 再校验 → **还是 `包内 1 个文件未登记`**。循环。

**复现 B（截图同款，两条警告同时出现）**
1. ZIP 同时放 `OEBPS/OEBPS/33(0004).jpg` 与 `OEBPS/OEBPS/33%28004%29.jpg`；
2. manifest 分别写 `href="OEBPS/33(0004).jpg"` 与 `href="OEBPS/33%28004%29.jpg"`；
3. 校验结果 = 截图那两条：一条"重复登记"、一条"未登记"；
4. 点修复 → 日志「合并 1 个重复登记的清单条目 / 补登记 1 个未入清单的文件」；
5. 再校验 → **两条原样回来**。

### 1.3 实测矩阵（`_research/` 下脚本可复跑）

| 用例 | 条目名 | 首次 repair | 第二次 plan | EPUBCheck 实测 |
|---|---|---|---|---|
| A1 `%28` | `33%28004%29.jpg` | 移除 1 + 补 1 | **manifest 1 + orphan 1（不收敛）** | 该 href 解码后指向不存在文件 |
| A2 `#` | `a#1.jpg` | 移除 1 + 补 1 | **manifest 1 + orphan 1（不收敛）** | 无报错（EPUBCheck 不查） |
| B 截图同款 | 两个拼写 | 合并 1 + 补 1 | **manifest 1 + orphan 1（不收敛）** | 修复前 **ERROR OPF-074**（重复声明），修复后消失但 orphan 仍在 |
| C 空格 | `a b.jpg` | **空** | 空 | **ERROR RSC-020**（空格不是合法 URL 字符）—— ChapFlow 完全没报 |
| D 问号 | `a?b.jpg` | 空 | 空 | 无报错 |

四个用例里，**只有含 `%XX` 与 `#` 的会死循环**；这正是「大多数书没事、个别书修不掉」的原因。

---

## 2. 根因分析

### 2.1 主根因：href 与 ZIP 条目名之间不是双射（bijection）

三个函数构成一条链，链上没有闭环：

```python
# chapflow.py:99  —— 读：解码一次
def resolve_href(base_dir, href):
    path_part, anchor = split_anchor(href)
    path_part = unquote(path_part)          # ← 解码
    ...                                     # 拼成 ZIP 内的绝对路径
    return "/".join(out), anchor

# chapflow.py:137 —— 写：只编码"必须编码"的字符，但保留已有 %
def encode_href(p):
    return "/".join(quote(seg, safe="!$&'()*+,;=:@-._~") for seg in p.split("/"))

# chapflow.py:1228 —— 补登记：href 原样写入，不过 encode_href
def _ensure_manifest_item(pkg, item_id, href, media_type, properties=""):
    ...  # 直接把传入的 href 塞进 <item href="...">

# chapflow.py:3974 —— 调用点：relative_path 的产物是"ZIP 条目名"，不是合法 href
_ensure_manifest_item(self.book.pkg, "extra",
                      relative_path(self.book.opf_dir, name),   # name 是原始条目名
                      _MEDIA_TYPES.get(ext, "application/octet-stream"))
```

于是对条目 `OEBPS/OEBPS/33%28004%29.jpg`：

| 步骤 | 值 |
|---|---|
| 补登记写入的 href | `OEBPS/33%28004%29.jpg` |
| 下次 `resolve_href` 解码 | `OEBPS/OEBPS/33(004).jpg` |
| ZIP 里实际存在的是 | `OEBPS/OEBPS/33%28004%29.jpg` |
| 结论 | 条目"指向缺失文件" → 被删；真实文件"未登记" → 又被补 |

**状态在两个值之间振荡，永远没有不动点。** 实测连续 4 轮 repair，每轮日志一字不差：

```
轮次 1 日志: ['移除 1 个指向缺失文件的清单条目', '补登记 1 个未入清单的文件']
轮次 2 日志: ['移除 1 个指向缺失文件的清单条目', '补登记 1 个未入清单的文件']
轮次 3 日志: ['移除 1 个指向缺失文件的清单条目', '补登记 1 个未入清单的文件']
```

**反向验证**：只在补登记这一个边界上把 href 规范化（`href = encode_href(relative_path(...))`），其余一行不改，同样的书立刻收敛：

```
A 修复后计划: []   剩余告警: []
```

这证明主根因定位准确，也说明"少了一次编码"不是风格问题，是正确性问题。

> 注意方向：`encode_href` 对字面 `%` 会编码成 `%25`（`33%28004%29.jpg` → `33%2528004%29.jpg`），**这是对的**——因为 ZIP 条目名里的 `%` 是字面字符，href 作为 URL 必须写成 `%25`。当前实现"保留已有 %"的直觉恰恰是错的。

### 2.2 次根因：两条告警在不同的路径空间上计算

`validate_bytes` 里两个统计挨着写，但用的键不是同一种东西：

```python
# chapflow.py:2050 左右 —— 用"解码后路径"分组
path_counts[m["path"]] = ...      # m["path"] 来自 resolve_href → unquote 过
warn("manifest 里 %d 个文件被重复登记：%s" ...)

# chapflow.py:2060 左右 —— 用"原始 ZIP 条目名"比对
registered = {m["path"] for m in manifest}
orphans = [n for n in names if n not in registered ...]   # names 是 zf.infolist() 的原始名
warn("包内 %d 个文件未登记到 manifest：%s" ...)
```

一边是解码后的路径，一边是未解码的条目名，**两个集合天然对不上**。截图里"重复登记"和"未登记"同时出现，就是这套错位的直接产物：解码把两个不同拼写折叠成一个（造出"重复"），同时让真实的那个条目名对不上任何登记（造出"未登记"）。

更关键的是：**这个"重复"是解码器自己制造出来的**。`href="OEBPS/33%280004%29.jpg"` 与 `href="OEBPS/33(0004).jpg"` 在 URL 语义下并不指向同一个资源（前者指向字面名 `33(0004).jpg`，后者指向字面名 `33(0004).jpg`——解码后才相同），但 ZIP 里真正存在的是 `33%28004%29.jpg`（字面百分号）。三套语义混在一条判断里。

### 2.3 导出侧剪枝把修复结果当场撤销

```python
# chapflow.py:1813（export_epub 第 5.8 步）
for it in list(child_els(mf_el, "item")):
    res = resolve_href(book.opf_dir, it.get("href") or "")
    path = res[0] if res else ""
    if path and path not in files:        # files 的键是原始 ZIP 条目名
        _remove_spine_ref(pkg, it.get("id") or "")
        detach(mf_el, it)
        report["pruned_manifest"] += 1
```

同一次会话里实测：

```
repair() 日志: ['合并 1 个重复登记的清单条目', '补登记 1 个未入清单的文件']
export() 报告: {'pruned_manifest': 1, ...}
```

**修复刚写进 `book.pkg`，导出时又被同一套错误解析剪掉。** 这解释了为什么用户会觉得"点了修复、也提示修了，但保存出来的还是原样"——中间那一步修复从来没进过文件。

### 2.4 合并重复登记没有内容校验（有损风险）

`_apply_opf_fixes` 第 2 步（`chapflow.py:3690` 左右）：

```python
by_path.setdefault(p, []).append(it)      # p 是解码后路径
for group in by_path.values():
    for extra in group[1:]:
        ... 改 spine / cover 引用 ...
        _remove_manifest_item(pkg, extra)  # 直接删，不比字节
```

实测构造"两个拼写、内容不同"的书：

```
修复前: [('imgA','OEBPS/33(0004).jpg','...33(0004).jpg'),
         ('imgB','OEBPS/33%280004%29.jpg','...33(0004).jpg')]   ← 解码后撞车
修复后: [('imgA', ...)]                                          ← imgB 被删
二次计划: [('manifest', 1), ('orphan', 1)]                       ← 又开始循环
```

如果两个拼写背后是两张不同的图（这种命名在抓取/合并来的书里很常见），**修复动作会静默丢掉一张图**，而报告只说"合并 1 个重复登记的清单条目"。这与 `agent.md` §4.4「绝不连子章一起丢」是同一条纪律，只是没覆盖到包层。

### 2.5 没有不动点契约；GUI 的"重新检查"名不副实

- `repair()`（`chapflow.py:3898`）：`probe = self.repair_plan()` → `push()` → 逐项落实 → 结束。**没有"修完再 plan 一次"的断言**，也就没有任何机制能发现"计划没缩小"。
- 报告对话框 `ReportDialog._do_repair`（`dialogs.py:1214`）只有两行：`self.repaired = True` / `self.accept()`。按钮文案是「修复 2 项并重新检查」，但"重新检查"发生在调用方 `main_window._apply_repair`（`main_window.py:1721`）——那里只 `session.repair()` + 打日志 + 刷新目录树，**不跑 `validate_bytes`，也不刷新报告**。
- 于是"修复 → 重新检查"闭环实际上断在 UI 层：用户拿不到"修完之后还剩什么"的即时反馈，只能靠下一次导出重新撞见同样两条警告。

### 2.6 严重度与 EPUBCheck 不对齐（含校验盲区）

| 问题 | ChapFlow | EPUBCheck 5.1 实测 |
|---|---|---|
| 同一资源在 manifest 声明多次 | `warn` | **ERROR OPF-074** `declared in several manifest item` |
| href 含裸空格 `a b.jpg` | 不报 | **ERROR RSC-020** `not a valid URL` |
| 包内文件未登记 manifest | `warn` | **不报**（OCF 不禁止容器内存在未引用文件） |

两条推论：

1. **截图里"0 错误、通过（可导出）"是不可靠的**。同一本书交给 EPUBCheck 会出 OPF-074 错误。校验器的判级需要向 EPUBCheck 靠。
2. **"未登记文件"被当成"可修复项"，是本次死循环的放大器**。它在 EPUBCheck 层面不是错误，却被塞进 repair 计划；而 repair 的补登记动作恰好是唯一会触发编码 bug 的那条路径。**把一项非错误的问题自动化"修复"，比不修更危险。**

### 2.7 顺带的 UI 缺陷

`dialogs.py` 的分组徽章：

```python
badge = QLabel("%d 项%s" % (len(rows), "警告" if warn and not err else ("错误" if err else "通过")))
```

截图里「包结构（manifest / spine）」显示 **"5 项警告"**，而卡片内实际是 3 个 ✅ + 2 个 ⚠。徽章统计的是行数，不是警告数。这类"数字对不上"会直接削弱用户对报告的信任——在修复功能已经不可靠的前提下，这点尤其伤。

---

## 3. 调研结论（EPUB 修复功能的常见实现与最佳实践）

### 3.1 规范层：ZIP 条目名是真源，href 是 IRI

- **OCF 3.2 / EPUB 3.3**：容器内文件之间「MUST reference each other via relative IRI references」。IRI ≠ 原始字节名，因此**文件名里的字面 `%` 在 href 中必须写成 `%25`**，字面空格必须写 `%20`，字面 `#`/`?` 必须写 `%23`/`%3F`。
- **OCF 文件名唯一性**：同目录下文件名「MUST be unique following case normalization」，「SHOULD be unique following NFC or NFD normalization」。这条决定了"判重"的正确维度是 **ZIP 条目名 + 大小写折叠 + Unicode 归一化**，而不是"解码后的 href 字符串"。
- 结论：**唯一可靠的主键是 ZIP 条目名（raw bytes）**；href 只是它的一个可逆表示。任何"按 href 判重/判存在"的代码都必须先证明该表示可逆。

### 3.2 EPUBCheck 层：先对齐判级，再谈自动修复

- `OPF-074`（同一资源多次声明）是 **error**；`RSC-020`（href 含非法字符）是 **error**；容器内未引用文件**不产生消息**。
- 最佳实践是"**修复的目标是让 EPUBCheck 从 error 变 0，而不是让自家校验器从 2 警告变 0 警告**"。自家规则可以更严，但**更严的规则不应自动改文件**。

### 3.3 epubsana（Rust，基于 epubveri）：修复器目录 + 分级 + 明确拒绝

这是最贴近本次需求的参考实现，其 `docs/FIXERS.md` 明确规定：

- 每个 fixer 必须写清三件事：**改什么**、**为什么内容保真**、**什么情况下拒绝**。
- 两级：`AutoSafe`（唯一正确解、内容保真、可无人值守）/ `ConfirmNeeded`（会改变可见内容，需用户确认）。
- 原话：「**epubsana never guesses. If a finding has no determinate, safe fix, it is reported and left untouched**」——没有确定安全解的项，只报告，不动手。
- 每个 fixer 只改"被报告的那一处"：例如 `RSC-020` 只把该 manifest item 的 href 里的空格编码成 `%20`，「**The file is not renamed**」，并且**只修 manifest，NCX 里同样的文件名要另有一条 fixer 单独修**。
- 幂等：`Re-running changes nothing`（`USAGE.md` 也强调先 `--dry-run` 看当前计划）。

### 3.4 bindery-cli：解析口径必须与写入口径一致

- 「The manifest existence check **resolves the href the way the resolver does** (unquoted, normalized)」——存在性判断必须走与解析完全相同的函数。
- 「**compares percent-decoded spellings on both sides, never twice**」——百分号解码**只做一次**，两边都做，绝不叠加（否则 `%25` 会被二次解码成 `%`）。这正是本项目 `encode_href` 保留 `%` 的动机来源，但方向反了：该做的是"写入时一次性完整编码"，而不是"读时少解码一次"。
- 「**Idempotent.** Re-running changes nothing once a document is well-formed.」

### 3.5 calibre `ebook-polish`：一轮修复 + 复检，且保守

- 「Check the book for errors and **automatically fix all errors that can be fixed automatically**」——只自动修"能自动修的错误"。
- 「**The cover image is always kept.**」——宁可留下疑似无用资源，也不删（对应本项目 §6.3 已有的"远程资源不能删"纪律，需要扩展到"同名不同字节不能合并"）。

### 3.6 归纳成五条可落地的原则

1. **单一主键**：ZIP 条目名是主键；href 是它的编码形式，必须可逆。
2. **口径一致**：检测、计划、执行、导出、校验五处必须调同一个解析函数。
3. **分级修复**：AutoSafe 才自动做；有歧义就只报告（"never guesses"）。
4. **不动点**：修完必须复算，计划不缩小就停手并降级为人工。
5. **无损优先**：合并/删除前做字节级校验；宁可留冗余，不可丢内容。

---

## 4. 具体改造设计

> 以下为设计草案，**未落地到仓库**。所有改动集中在 `src/chapflow.py`（引擎）与 `src/ui/dialogs.py`、`src/ui/main_window.py`（界面），符合 `agent.md` §4.5「界面只渲染 Session 状态」。

### 4.1 总体分层

```
        ┌──────────────────────────────────────────────┐
        │  ResourceKey 层（新）                         │
        │  entry_of(href) ⇄ href_for(entry)  双向可逆   │
        └───────────────┬──────────────────────────────┘
                        │ 唯一解析入口
        ┌───────────────▼──────────────────────────────┐
        │  PackageNormalizer（由 _apply_opf_fixes 演化）│
        │  repair() 与 export_epub() 共用同一份实现      │
        └───────────────┬──────────────────────────────┘
                        │ 返回 Finding[]
        ┌───────────────▼──────────────────────────────┐
        │  FixerRegistry（新）                          │
        │  detect / plan / apply / verify / decline     │
        └───────────────┬──────────────────────────────┘
                        │ RepairResult
        ┌───────────────▼──────────────────────────────┐
        │  FixpointRunner（新）                         │
        │  plan → apply → 复算 → 必须缩小，否则降级      │
        └──────────────────────────────────────────────┘
```

### 4.2 ResourceKey 层：把"可逆"变成不变量

新增两个纯函数（替换现有 `resolve_href` / `encode_href` 的语义，保留旧名做薄封装以免破坏调用点）：

```python
def href_for(entry: str) -> str:
    """ZIP 条目名 → 合法 href。逐段做完整 percent-encode（保留 '/' 分隔）。"""
    return "/".join(quote(seg, safe="-._~!$&'()*+,;=:@") for seg in entry.split("/"))
    # 注意：'%' 不在 safe 里 → 字面 % 自动变成 %25，这是正确行为

def entry_of(base_dir: str, href: str) -> Optional[str]:
    """href → ZIP 条目名。解码恰好一次，然后归一化 '.'/'..'。
    外链返回 None。不做二次解码。"""
    path_part, _anchor = split_anchor(href)
    path_part = unquote(path_part)          # 只此一次
    return _join_and_normalize(base_dir, path_part)

def assert_roundtrip(entry: str) -> None:
    assert entry_of("", href_for(entry)) == entry, "href 与条目名不可逆：%r" % entry
```

三个使用纪律：

1. **写 href 一律走 `href_for()`**。凡是把"ZIP 条目名"塞进 `href` 的地方（`_ensure_manifest_item` 的 4 个调用点、nav/NCX 生成、TOC 链接、封面、合并、TXT/DOCX 导入）全部换成 `href_for(relative_path(...))`。
2. **读 href 一律走 `entry_of()`**。`validate_bytes`、`_apply_opf_fixes`、`_scan_unregistered`、`export_epub` 的 prune、`repair_plan`、`Session._alive_files` 全部改调它，**不许任何地方再直接 `unquote`**。
3. **打开即自检**：`EpubBook._load()` 末尾对全部 manifest 项跑 `assert_roundtrip`，失败的进 `book.warnings`（不抛异常，坏书仍要能打开）。这条能在用户点修复之前就把问题暴露成"这本书的文件名有特殊字符"，而不是让他反复点修复。

**匹配降级策略**（只用于"找不到"的兜底，且必须记录）：
1. 精确匹配条目名；
2. 不中 → Unicode NFC 归一化后匹配；
3. 不中 → 大小写折叠后匹配（命中则记为 `case_mismatch`，属于 ConfirmNeeded，不自动改名）；
4. 仍不中 → 判定"资源缺失"，进入 RSC-001 类修复（且按 4.5 的护栏处理）。

### 4.3 FixerRegistry：把"能修什么"变成可审计的目录

```python
@dataclass
class Fixer:
    fix_id: str                 # "manifest.href_encoding"
    tier: str                   # "AutoSafe" | "ConfirmNeeded" | "Manual"
    finding_key: str            # 与 validate 产出的 finding 对应
    label: str                  # 给用户看的中文一句话
    detect: Callable            # (book, session) -> list[Finding]
    apply: Callable             # (pkg, book, session) -> int  就地改 DOM
    verify: Callable            # (bytes) -> bool  重新解析导出字节，确认 finding 消失
    decline: Callable           # (finding) -> str | None  拒绝理由（人话）
```

首批 fixer（对应本次问题）：

| fix_id | tier | 触发条件 | 动作 | 拒绝条件 |
|---|---|---|---|---|
| `manifest.href_encoding` | **AutoSafe** | 条目存在，但 manifest href 经 `entry_of` 解析不到任何条目，而把 href 重新 `href_for` 后能命中 | 仅改写该 item 的 href | 改写后仍不命中 → 拒绝，转 `manifest.dangling` |
| `manifest.duplicate_href` | **ConfirmNeeded** | 两个 item 的 `entry_of` 结果相同 | 比较字节：(size, sha256) 相同 → 合并；不同 → **不合并**，改为"改名分离"提案 | 字节不同且用户未确认 → 拒绝 |
| `manifest.dangling` | ConfirmNeeded | `entry_of` 命中不到条目 | 删 item + 同批清 spine/guide/cover 引用 | 该 item 被 nav/NCX/正文引用 → 拒绝（先修引用） |
| `container.unreferenced` | **Manual（默认不自动修）** | 条目存在但无 item 指向 | 只报告；用户显式勾选"清理/补登记"才执行 | 扩展名未知 / 疑似 DRM 字体 → 拒绝 |
| `ncx.href_encoding` | AutoSafe | NCX `content/@src` 同上 | 仅改该 src | 同 `manifest.href_encoding` |
| `nav.href_encoding` | AutoSafe | nav `a/@href` 同上 | 仅改该 href | 同上 |

**关键取舍**：`container.unreferenced` 从"可修复项"降级为"提示项"。它是本次死循环的唯一触发路径，而它在 EPUBCheck 里根本不是错误。默认不动手，报告里明说"这些文件没被引用，通常无害；如需清理请手动确认"。

### 4.4 FixpointRunner：修到不动点，否则降级

```python
def repair(self, max_rounds: int = 3) -> RepairResult:
    result = RepairResult()
    prev = self._plan_signature()            # 稳定签名：frozenset((fix_id, 目标路径, 计数))
    for rnd in range(1, max_rounds + 1):
        plan = self.repair_plan()            # 只读
        if not plan:
            break
        applied = self._apply_fixers(plan)   # 只做 tier=AutoSafe；ConfirmNeeded 返回提案
        result.applied.extend(applied)
        cur = self._plan_signature()
        if cur == prev:                      # 没有任何缩小 → 立刻停手
            result.unstable = plan
            break
        prev = cur
    else:
        result.unstable = self.repair_plan() # 跑满轮数仍未清空
    result.remaining = self.repair_plan()
    return result
```

配套三条硬约束：

1. **`_plan_signature()` 必须包含"目标条目名"**，不能只统计数——否则"删一个、加一个"计数不变会被误判成收敛。
2. **收敛后必须复检**：`repair()` 内部跑一次 `export(dry_run=True)`，断言 `issues` 里该 finding 类别的条数为 0。断言失败 → 整批回滚（`_atomic`），并标记 `verify_failed`。
3. **不稳定项不静默**：`RepairResult.unstable` 里的项在报告里显示为红色「需要人工处理」，并附一句原因（"这个文件名含 %，自动补登记会反复失效，建议改名后重试"）。

### 4.5 无损合并护栏

```python
def _merge_duplicate_items(self, group, files) -> Tuple[int, List[dict]]:
    keep = group[0]
    keep_bytes = files[entry_of(keep.href)]
    merged, skipped = 0, []
    for extra in group[1:]:
        other = files[entry_of(extra.href)]
        if len(other) != len(keep_bytes) or sha256(other) != sha256(keep_bytes):
            skipped.append({"keep": keep.id, "other": extra.id,
                            "reason": "内容不同（%d vs %d 字节），不合并"
                                      % (len(keep_bytes), len(other))})
            continue                      # ← 绝不合并不同内容
        self._repoint_spine(extra.id, keep.id)
        self._repoint_cover(extra.id, keep.id)
        _remove_manifest_item(self.book.pkg, extra)
        merged += 1
    return merged, skipped
```

并且合并后必须保证：spine / guide / cover / nav / NCX 中所有原先指向 `extra` 的引用都改到 `keep`，且**改完后这些引用全部仍能 `entry_of` 命中真实条目**（用一个 `_all_refs()` 收集器做断言）。`skipped` 项进 `RepairResult`，报告里明确写"未合并：内容不同"。

### 4.6 导出与修复共用同一份包层规范化

现在 `repair()` 走 `_apply_opf_fixes`、`export_epub()` 走自己的 5.8 prune，两套逻辑两套口径。改造为：

```python
# 抽出来，两个入口都调它
def normalize_package(book, pkg, files, *, mode) -> dict:
    """mode='repair' 只做 AutoSafe；mode='export' 只做无损裁剪（不新增、不改名）。"""
```

- `repair` 模式：可新增、可改写 href、可合并（带 4.5 护栏）。
- `export` 模式：**只允许删除"确实解析不到任何条目、且无任何引用"的项**，绝不新增、绝不改写。这样 `pruned_manifest` 不会再吃掉 repair 的成果。
- 两个模式都基于同一个 `entry_of()`，因此"修复说能修"与"导出不会撤"天然一致。

### 4.7 严重度对齐

```python
SEVERITY = {
    "manifest.duplicate_href": "error",   # 对齐 OPF-074
    "manifest.href_illegal_char": "error", # 对齐 RSC-020（新增检测）
    "manifest.dangling": "error",          # 对齐 RSC-001
    "container.unreferenced": "info",      # 对齐 EPUBCheck（不报）
    ...
}
```

新增两条检测（当前是盲区）：
- **href 含非法字符**：`href_for(entry_of(href)) != href` 且该 href 在原始字节里有空格/`[`/`]`/`|` 等 → error（RSC-020 类）。
- **文件名大小写冲突**：同目录两条目 case-fold 后相同 → error（OCF MUST）。

### 4.8 界面改造

| 位置 | 现状 | 改为 |
|---|---|---|
| 分组徽章（`dialogs.py` `_group`） | `"%d 项%s" % (len(rows), "警告" if warn ...)` → 3✅+2⚠ 显示"5 项警告" | 分开计数：`"%d 项：%d 警告" % (len(rows), warn)`；无警告时显示"全部通过" |
| 「修复 N 项并重新检查」（`dialogs.py:1202`） | `_do_repair` 只 `accept()` | 按钮内直接执行 `session.repair()` → `export(dry_run=True)` → **原地重建报告列表**，并把按钮变成「已修复 N 项，剩余 M 项」 |
| 修复结果 | 只有一行日志 | 新增「修复明细」折叠区：每条 `before → after` 的 href 对照 + fixer 名称 + tier |
| 不稳定项 | 无概念 | 红色卡片「需要人工处理」，附 decline 理由；提供"改文件名"与"跳过"两个动作 |
| 结论行 | `通过（可导出）` | 改为三态：`可导出` / `可导出，但有 M 项需人工确认` / `存在 N 个错误，EPUBCheck 会失败` |

### 4.9 兼容与迁移

- `resolve_href` / `encode_href` 保留为薄封装（内部转调 `entry_of` / `href_for`），现有 4 个套件的断言不改也能过；新断言另起一节。
- `repair()` 返回值由 `List[str]` 改为 `RepairResult`，但实现 `__iter__` / `__len__` 并保留 `.logs` 属性，保证 `main_window._apply_repair` 里 `for line in logs` 继续可用。
- `repair_plan()` 的 `key` 字段保持向后兼容，新增 `fix_id` 与 `tier` 字段；旧测试里 `{"dup_id","dup_path","meta","cover","orphan","broken_xml"} <= keys` 这类断言需要同步更新（`orphan` 会变成 `unreferenced` 且 tier=Manual）。

---

## 5. 实施步骤

按 5 个可独立验收的 PR 推进，每个 PR 都必须"旧代码上失败、新代码上通过"（`agent.md` §8 的判定标准）。

### PR-1　ResourceKey 层（不改行为，只加能力）
1. 新增 `href_for()` / `entry_of()` / `assert_roundtrip()`；
2. `resolve_href` / `encode_href` 转调新函数（语义不变）；
3. `EpubBook._load()` 末尾加 roundtrip 自检，写入 `warnings`；
4. 测试：`entry_of(href_for(p)) == p` 对 20 个含 `% # ? 空格 中文 emoji` 的样本成立。
   **验收**：新增断言全绿，现有四套件不动。

### PR-2　写入口径统一（修掉主根因）
1. `repair()` 的补登记调用点改为 `href_for(relative_path(...))`；
2. 全仓 `_ensure_manifest_item` 的 4 个调用点统一走 `href_for`；
3. `nav`/`NCX` 生成、TOC 链接、封面、合并、导入的 href 产出统一走 `href_for`；
4. 测试：`%28` 用例 `repair(); assert repair_plan() == []`；`#` 用例同。
   **验收**：截图同款书 `repair()` 后 `repair_plan()` 为空；`export` 后 `validate_bytes` 0 warn 0 error。

### PR-3　FixerRegistry + FixpointRunner
1. 把 `_apply_opf_fixes` 拆成 6 个 fixer，标注 tier；
2. `repair()` 改为不动点循环，返回 `RepairResult`；
3. 加"计划签名必须缩小"的护栏与 `unstable` 降级；
4. 加"修完复检"断言（内部 dry-run）；
5. `container.unreferenced` 降级为 Manual，默认不执行。
   **验收**：`for _ in range(3): r = s.repair(); assert r.applied == [] after first`（幂等）；人为注入一个"修不掉"的 finding，断言 `r.unstable` 非空且 `undo` 能整批回退。

### PR-4　无损合并 + 导出/修复共用规范化
1. 合并前比 `(len, sha256)`；
2. 合并后 `_all_refs()` 断言所有引用仍可解析；
3. `export_epub` 的 5.8 改调 `normalize_package(mode="export")`（只删不改）；
4. 测试：构造"同名不同字节"书，断言两张图都在、`skipped` 里有记录。
   **验收**：`pruned_manifest` 不再吃掉 repair 的新增项（现有实测 `pruned_manifest: 1` 变 0）。

### PR-5　严重度对齐 + UI
1. `SEVERITY` 表；新增 RSC-020 类与大小写冲突检测；
2. 徽章计数修正；
3. 修复按钮内真跑 repair + dry-run 校验并原地刷新；
4. 修复明细 `before → after` 视图；
5. 不稳定项红色卡片 + 两个动作按钮。
   **验收**：截图场景下，点一次修复后报告直接变成"0 警告"，且按钮文案与实际行为一致。

---

## 6. 验证与回归测试建议

### 6.1 新增 fixture（放 `tests/fixtures/`，由 `make_fixtures.py` 生成）

| 文件 | 构造 | 覆盖 |
|---|---|---|
| `dup_pct.epub` | 截图同款：`33(0004).jpg` + `33%28004%29.jpg`，两条 href 解码撞车 | 本次主诉 |
| `pct_only.epub` | 单条目 `33%28004%29.jpg`，href 照抄条目名 | 最小复现 A |
| `pct_diffbytes.epub` | 两个拼写、**内容不同** | 无损合并护栏 |
| `hash_href.epub` | `a#1.jpg` | anchor 误切 |
| `space_href.epub` | `a b.jpg`，href 带裸空格 | RSC-020 盲区 |
| `nfc_href.epub` | NFD 文件名 + NFC href | 归一化降级匹配 |
| `case_clash.epub` | `A.jpg` / `a.jpg` | OCF 大小写唯一性 |

### 6.2 断言清单（每条都要"旧代码失败、新代码通过"）

```python
# 1) 收敛性：修一次就该清零
s = CF.Session("dup_pct.epub"); s.repair()
eq(s.repair_plan(), [], "修复后计划为空")

# 2) 幂等性：再修三次不应有任何动作
for _ in range(3):
    eq(s.repair().applied, [], "重复修复必须无操作")

# 3) 写盘后仍成立（防"导出撤销修复"）
tmp = s.export("out.epub")
eq([i for i in CF.validate_bytes(open(tmp,'rb').read()) if i["level"]!="ok"], [],
   "导出字节零告警")
eq(tmp_report["pruned_manifest"], 0, "导出不得剪掉修复新增的条目")

# 4) 无损：合并前后字节可追溯
eq(len(kept_images), 2, "内容不同的两个资源都保留")

# 5) 双射不变量（性质测试）
for name in FUZZ_NAMES:                      # 含 % # ? 空格 中文 emoji NFC/NFD
    eq(CF.entry_of("", CF.href_for(name)), name, "href 可逆")

# 6) 与 EPUBCheck 对齐
eq(run_epubcheck("out.epub")["errors"], 0, "EPUBCheck 0 error")
```

### 6.3 性质测试 / 模糊测试

- **文件名生成器**：随机组合 `[a-z0-9 %#?()[]中文emoji]`，长度 1–40，生成 200 个名字 → 建包 → 导出 → 断言"ZIP 条目集合不变 + manifest 全部可解析 + 零告警"。
- **修复-导出交换律**：`repair(); export()` 与 `export(); repair(); export()` 两条路径产出的 ZIP 条目集合与 manifest 语义必须一致。
- **随机注入**：往干净书里随机插入 1–5 个"坏项"（悬空 item / 重复 id / 重复 href / 未登记文件 / 裸空格 href），断言 `repair()` 后 `repair_plan()` 为空或全部落在 `unstable/Manual`。

### 6.4 回归门禁

沿用 `agent.md` §8：

```bash
python tests/run_tests.py                                   # exit 0
python tests/test_audit.py                                  # exit 0
python tests/test_llmseg.py                                 # exit 0
QT_QPA_PLATFORM=offscreen python tests/test_gui.py          # exit 0（看退出码）
python -c "import chapflow as CF; print(CF.run_epubcheck('out.epub'))"   # 0 error 0 warn
```

补充一条**新增门禁**（建议进 CI）：对 `tests/fixtures/` 里所有 `*.epub` 跑 `repair(); export(); epubcheck`，要求 `errors == 0`。这条能把"修复后仍不合法"这类问题永久挡在门外。

### 6.5 上线观测

- `repair()` 的 `RepairResult` 落进 `logs/`（每次修复一行 JSON：`applied` / `unstable` / `skipped`）；
- GUI 状态栏加一个"上次修复：N 项，仍剩 M 项"的常驻提示，避免用户误以为已清零；
- 对 `unstable` 计数埋点：若某类 finding 长期占据 `unstable`，说明它缺一个正确的 fixer，而不是需要更强的循环。

---

## 附录：本次实验记录（可复跑）

| 文件 | 用途 |
|---|---|
| `_research/repro3.py` | 构造截图同款书（13 ok / 2 warn / 0 error，文案逐字一致） |
| `_research/cases.py` | `% # ? 空格` 四类文件名用例矩阵 |
| `_research/verify_fix.py` | 反证：只在补登记处加 `encode_href` 即收敛；另含"不同字节被合并"的有损实验 |
| `_research/converge.py` | 连续三轮 repair 的收敛性测量 |
| `_research/epubcheck/` | EPUBCheck 5.1.0，用于实测 `OPF-074` / `RSC-020` |

关键实测输出（原样）：

```
轮次 1 日志: ['移除 1 个指向缺失文件的清单条目', '补登记 1 个未入清单的文件']
轮次 2 日志: ['移除 1 个指向缺失文件的清单条目', '补登记 1 个未入清单的文件']
轮次 3 日志: ['移除 1 个指向缺失文件的清单条目', '补登记 1 个未入清单的文件']

export() 报告: {'pruned_manifest': 1, ...}      # 修复成果被导出剪掉

反证（补登记处加 encode_href）:
A 修复后计划: []   剩余告警: []

EPUBCheck（修复前 / 修复后）:
ERROR(OPF-074) Package resource "OEBPS/OEBPS/33(0004).jpg" is declared in several manifest item.
ERROR(RSC-020) "a b.jpg" is not a valid URL (Illegal character in path segment: space is not allowed)
```
