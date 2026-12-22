# ChapFlow

**EPUB 目录编辑器**：打开一本书，修正目录，再原样打包写回。

引擎（解析 / 编辑 / 导出 / 校验）以**纯 Python 标准库**实现，不依赖第三方包；
图形界面基于 PySide6。当前版本 **v1.3.5**。

核心原则：**仅重写被改动的内容**。未改动的条目按原始字节复制，XML 只修改目标节点，
注释、DOCTYPE、处理指令、属性顺序与原始缩进一律保留，因此经本工具处理的书不会被重新格式化。

---

## 1. 快速开始

```bash
# 界面需要 PySide6；引擎与 CLI 不需要任何依赖
py -3 -m pip install PySide6-Essentials

py -3 src/chapflow_gui.py [book.epub]     # Windows 也可双击 ChapFlow.bat
```

打包为单个 exe（约 40 MB，无控制台窗口）：

```bash
py -3 -m pip install pyinstaller
py -3 build_exe.py                 # 生成 ChapFlow.spec → 打包 → 自检
py -3 build_exe.py --spec          # 只重新生成 .spec
py -3 tests/verify_runtime_tmpdir.py   # 自解包目录回归闸门
```

`--selftest` 为打包自检开关：检查图标与 QSS 资源是否随包分发、界面能否启动，退出码 0 表示通过；
正常启动不会进入该分支。打包后资源路径由 `ui/paths.py` 经 `sys._MEIPASS` 解析，不再依赖源码树层级。

> **单文件 exe 的自解包目录固定为 `%USERPROFILE%\AppData\LocalLow\ChapFlow\Runtime`，别改回 `None`。**
> 根因是 Windows 完整性级别：exe 放在 `Downloads` 等带 `Low Mandatory Level` 标签的目录时，
> 进程继承低完整性，写不进 `%LOCALAPPDATA%`，启动即弹 `Could not create temporary directory!`
> （该弹窗在 Python 启动前，无日志）。LocalLow 出厂即带 Low 标签，低/中/高完整性全能写。
> 细节见 `agent.md` §7.1。

常用命令：

```bash
python src/chapflow.py tree     book.epub                  # 查看目录
python src/chapflow.py edit     book.epub --op "rename 1.2 新标题" -o out.epub
python src/chapflow.py append   book.epub a.txt --group 番外 -o out.epub
python src/chapflow.py repair   book.epub                  # 清理失效条目
python src/chapflow.py validate book.epub --epubcheck      # 规范级复核（需 Java）
```

---

## 2. 核心功能

| 功能 | 具体行为 |
|---|---|
| 目录编辑 | 支持改名、拖动或按序号移动、删除（仅移出目录 / 连同正文文件一并删除）、新建大标题、将选中条目打包为大标题、将二级条目提升为一级；其他软件导出的「带链接的卷 / 部」同样按大标题识别，可拖入、可移入。支持多选批量操作：框选若干章节后一次拖入大标题、整块上移或下移，或通过右键「移入大标题…」指定目标；一次操作仅占用一步撤销，相对顺序保持不变 |
| 追加章节 | 将 TXT / DOCX 按标题切分后并入当前书，图片落至正文目录下的 `media/` 并登记 manifest；DOCX 的多级标题会保留层级（`1 级` = 卷、`2 级` = 章） |
| 新建章节 | 可在对话框中直接输入或粘贴正文，确认后作为新章节写入目录、manifest 与阅读顺序，无需预先准备 TXT / DOCX；空内容会被拦截并提示，操作可撤销 |
| 格式转换 | 将 TXT / DOCX 直接转换为新的 EPUB3（nav + NCX + 基础 CSS）。DOCX 可选「按 Word 标题样式」或「按正文文本规则」（与 TXT 同为一套：智能识别 / 字数 / 整段）；多级标题按层级生成嵌套目录；缺少标题样式时，另按正文中的「第 X 章」兜底切分 |
| 合并书籍 | 支持多本 EPUB 合并：左列为主书与合并后的目录结构树（`merged/bN/`），右列列出待合并书籍，可排序、可移除，行内显示封面、章数与目录来源。合并选项以日常用语呈现（分组 / 翻页顺序 / 修改时间）；含 DRM 的书会被拒绝并说明原因；底部实时给出冲突检查与预计输出体积 |
| 章节编号 | 扫描缺号、乱序与重复，按目录顺序重排；重排只改数字，不动「章 / 节 / 回」单位（显式指定风格时才统一）；可为无编号章节补号；可仅规范分隔符 |
| 版本升级 | 将 EPUB2 另存为 EPUB3：改写版本号、补 nav 与 `dcterms:modified`、统一文档头 |
| 标准化为 EPUB 3 | 校验报告底部的独立「标准化为 EPUB 3」按钮（固定在「关闭」左侧，不在主界面）：整本书升级并规范为 EPUB 3 —— 元数据、manifest、spine、guide→landmarks、nav、NCX、全部 XHTML 文档头、container.xml；整批改动一步撤销，保存或导出时写盘；已是标准结构时提示无需改动，无法标准化时中文报错说明；校验不预先计算标准化计划（不拖慢校验） |
| 打开速度 | 目录达数百至上千章时仍保持流畅：大书仅展开第一层，并按书记录展开状态；正文预览推迟至界面呈现之后；书籍以 mmap 打开，10 MB 的图文书打开后内存占用基本不增长 |
| 校验与修复 | 结构校验 + 可选 EPUBCheck；一键修复悬空条目、空大标题、清单失效与重复、重复/缺失编号、必填元数据、悬空封面标记、未登记文件、坏 XML 正文（HTML 实体 / 裸 & / 空元素清洗恢复）；卷的正文页缺失时只摘链接、保留子章；为会被阅读器「吞掉第一章」的大标题自动生成卷标题页（导出时同样自动补齐） |
| 元数据 | 书名、排序名、作者、语言、标识符、出版方、日期、简介、标签、丛书、评分，并支持替换封面；可只提交要改的字段，未提交的保持原值；清空可选字段会移除元素而不是留空标签 |
| LLM 辅助切分 | 可选功能：将候选标题行交由大模型复核；**正文不经过模型**，失败时自动回退本地规则 |
| 阅读 | 双击章节打开阅读器：上一章 / 下一章、字号调整、内部链接跳转；**可直接在窗口内修改正文**（Ctrl+S 保存，可撤销）；主界面左侧实时预览，图片直接从包内读取 |

所有编辑操作进入撤销栈（上限 100 步），支持撤销与重做。

---

## 3. 实现方式

### 3.1 架构

```
CLI (chapflow.py::main)          GUI (src/ui/)
        │                              │
        └──────────┬───────────────────┘
                   ▼
        Session（编辑会话：目录模型 + 撤销栈 + 新增资源）
                   │
      ┌────────────┼─────────────┬──────────────┐
      ▼            ▼             ▼              ▼
   EpubBook     Node 树      export_epub    validate_bytes
（ZIP + XML）  （目录模型）  （重建 nav/NCX/OPF） （结构校验）
                   │
                   ▼
            xmldom（保真 XML DOM）
```

界面层职责限于三项：渲染 `Session` 状态、收集用户操作、调用引擎方法；不直接修改 XML。

### 3.2 保真读写

- **XML**：`xmldom` 保留注释、DOCTYPE、处理指令、原始空白与属性顺序；仅改动目标节点，其余按原样序列化。
- **ZIP**：`mimetype` 必须为首条且以 `STORE` 方式存储；未修改的文件沿用原始字节。
- **写盘**：先写入 `out.tmp`，成功后以 `os.replace` 覆盖目标，避免产生半成品文件。
- **畸形输入**：标签名不合法时（如正文中的裸 `<`、数学式 `1<2`）按普通文本转义保留，不构造元素，也不会使解析器无法终止。

### 3.3 目录模型与三处同步

目录为 `Node` 树，节点路径以 1 基下标表示（如 `"1.2.3"`）：

```python
Node(kind="doc"|"group", title, file, anchor, children)
```

单次改动同步至三处：

| 目标 | 规则 |
|---|---|
| `nav.xhtml` | `doc` → `<li><a href>`；`group` → `<li><span>标题</span><ol>…</ol>` |
| `toc.ncx` | 每个 `navPoint` 必须带 `content`；大标题指向其首个子项；无正文的大标题在导出时补卷标题页并指向该页 |
| `spine` | 按目录顺序重排 `itemref`（`sync_spine=True`，默认开启） |

`playOrder` 分配规则：**指向同一目标的 navPoint 共用同一序号**，其余依次递增。
因此同一章在目录中出现两次时，序号序列会回跳（`1,2,3,1`），此为该规范的要求。

### 3.4 规范约束与相应处理

| 约束 | 不处理的后果 | 本项目的处理 |
|---|---|---|
| `nav` 中 `<span>` 必须跟非空 `<ol>` | `RSC-005: li incomplete` | 空大标题在导出时丢弃，并写入 `report["warnings"]` |
| 同一目标的 navPoint 必须共用 `playOrder` | `different playOrder for same target` | 按目标缓存序号，序号集合保持 1..N 连续 |
| 大标题不得与首章共用同一目标 | 手机阅读器会将两条目录条目视为重复并丢弃其一 | 为无正文的大标题生成独立卷标题页 |
| 新建的 nav 不应挂进 spine | `OPF-096` | 仅登记 manifest，不写入 `itemref` |
| EPUB2 / EPUB3 混合合并需统一文档头 | `HTM-004` | 跨版本合并时重写 `DOCTYPE` 与 `charset` |
| `unique-identifier` 必须指向存在的 id | `NCX-001` | 导出时修正为第一个 `dc:identifier` 的 id |
| spine / navMap / nav 不得为空 | 阅读器无法打开 | 校验直接判为 error，不再将「0 项」标记为 ok |

### 3.5 TXT / DOCX 解析

- **TXT**：按 BOM 与探测顺序（UTF-8 → GB18030 → BIG5 → UTF-16，带 BOM 的 UTF-16 优先）解码并归一化换行；三种段落模式（每行 / 空行 / 缩进）与分章相互独立。
  分章方式三选一（`txtconv.SplitRules`）：**智能识别**、按字数均分、整段不切分。

  **智能识别（默认）**不需要任何参数：程序把 7 条候选标题族（`第N章` / `卷N+章N` / `N.` / `(N)` /
  `Chapter N` / `第N話` / 纯卷分组）各切一遍，用**五维结构评分**挑出最像一本书的那套：

  | 维度 | 权重 | 判据 |
  |---|---|---|
  | 序号连续性 | 0.35 | `第1、2、3…章` 有没有跳号——最强信号 |
  | 章节字数均匀度 | 0.20 | 作者不会让一章 200 字、下一章 5 万字 |
  | 章节数合理性 | 0.15 | 通常 1500~8000 字/章 |
  | 标题写法一致性 | 0.15 | 同一本书不会一半 `第X章` 一半 `Chapter X` |
  | 正文覆盖率 | 0.15 | 切完不能把大段文字丢掉 |

  两道过滤保证不误判：**标题形态判别**（强信号如 `第N章` 行尾带 `！？` 照样认；弱信号如 `1.` 行内
  有句读标点则视为正文）、**序号单调性**（同一骨架内求最长严格递增子序列，正文里的「他翻开第2章看了看」
  会被剔除）。识别不到任何标题时自动回退为按字数均分。

  「高级选项」里可以填自定义正则覆盖智能识别——只在自动识别确实不对时才需要。
- **DOCX**：将 `.docx` 视作 ZIP 读取 `word/document.xml`，不依赖第三方库。标题层级取自 `w:pStyle`
  （沿 `basedOn` 链匹配 `Heading N` / `标题 N`）或 `w:outlineLvl`；列表读取 `numbering.xml` 的 `numFmt`
  以判定 ul/ol；图片经 `a:blip r:embed` 定位关系目标后抽出，尺寸按 `wp:extent`（EMU / 9525）换算为像素。

### 3.6 LLM 辅助切分（可选）

本地规则存在两类无法以正则解决的误差：**误判**（正文中「第三章的内容他至今没写完」被当作标题）与
**漏判**（仅凭排版区分的短标题「一、初见」）。该部分交由大模型处理，但不使其读取全文：

1. 先运行本地规则，得到基线标题集合 `marks`；
2. `llmseg.build_candidates` 生成候选：基线全部 + 弱候选（被空行包围、后接缩进正文的短行，或以中文序号起头的短行）；
   `scope=auto` 时，仅当本地未识别出任何标题才查找弱候选；
3. 按 `batch`（默认 40 条）与字面上限分批请求，模型仅返回 `[{"i":3,"head":true,"lv":2,"t":"第一章 夜雨"}]`；
4. `parse_decisions` 容错解析（去除代码围栏 / 截取首个 JSON / 兼容 `{序号:标题}` / 逐行兜底）；
5. 合并回 `marks`，随后**原样交回 `txtconv`** 完成切段与段落归并，正文不经过模型；
6. 护栏：结果为空、标题数偏离基线超过 `guard_ratio`（默认 3 倍）时整体回退；
   任何异常（无密钥 / 超时 / 5xx / 无法解析）均回退至本地结果，并在 `stats["llm"]` 中说明原因。

接口向后兼容：`split_chapters(..., llm=None)`；`llm=None` 时行为与本功能不存在时完全一致。

```python
import llmseg, txtconv
cfg = llmseg.LLMOptions.load()          # 读 %APPDATA%\ChapFlow\llm.json
cfg.enabled = True
chapters, stats = txtconv.split_chapters(text, "书名", llm=cfg)
print(llmseg.summarize(stats.get("llm")))   # 模型 deepseek-chat、候选 128、确认 120、补漏 6
```

配置项（JSON 或环境变量，环境变量前缀 `CHAPFLOW_LLM_`，兼容 `OPENAI_*` / `DEEPSEEK_*`）：

| 键 | 默认 | 说明 |
|---|---|---|
| `enabled` | `false` | 总开关；关闭时完全不联网 |
| `provider` / `protocol` | `openai` / `openai_chat` | 本地 Ollama 填 `ollama`；也支持 `openai_responses` / `anthropic_messages` |
| `base_url` | `https://api.deepseek.com` | 服务地址（自动补 `/v1/chat/completions`）；**只接受 `http(s)://`**，其它协议会被判为不可用 |
| `model` | `deepseek-chat` | 模型名 |
| `api_key` | 空 | 也可用 `CHAPFLOW_LLM_API_KEY` / `OPENAI_API_KEY` / `DEEPSEEK_API_KEY`；落盘经 DPAPI 加密 |
| `timeout` / `max_retries` | `60` / `2` | 单次请求超时；每批最多尝试次数（第 2 次起切换为严格 JSON 模式） |
| `batch` / `max_candidates` | `40` / `300` | 每批候选条数；弱候选上限 |
| `scope` | `auto` | `auto` / `refine`（仅复核）/ `augment`（同时查找漏判） |
| `fallback` | `true` | 失败时回退本地规则；关闭则直接报错 |
| `guard_ratio` | `3.0` | 标题数偏离基线的容忍倍数 |

布尔项（`enabled` / `fallback`）接受 `true/false`、`1/0`、`on/off`、`yes/no` 及对应字符串写法；
手改配置写成 `"enabled": "false"` 也会正确理解为「关闭」。单次响应体上限 2 MB。

### 3.7 合并

被并入书籍的全部条目整体迁移至 `merged/bN/` 之下，书内相对链接因此无需改写即可继续工作。
跨书引用（`../` 超出本节子树的部分）在复制时按新旧路径映射重写；manifest id 冲突时加 `bN-` 前缀。
主书的元数据、封面与语言保持不变。

### 3.8 校验与修复

`validate_bytes(data)` 对**导出结果**执行结构检查，返回 `[{"level": "ok"|"warn"|"error", "text": ...}]`：

- `mimetype` 是否为首条、是否以 `STORE` 存储、有无 extra field
- manifest 引用的文件是否存在（远程资源只登记、不校验存在性）、**id 是否重复或缺失**、**同一文件是否被重复登记**
- spine 的 `idref` 是否可解析、**是否为空**
- 包内是否存在**未登记到 manifest 的文件**（mimetype / META-INF / OPF 自身除外）
- `nav.xhtml` 是否存在、`toc` 导航链接是否可达、**是否至少有一条**
- `toc.ncx` 节点是否均带 `content`、`playOrder` 是否连续、链接是否可达、**navMap 是否为空**
- EPUB3 的 `dcterms:modified` 格式、`unique-identifier` 是否指向存在的 `dc:identifier`
- 必填 `dc:title` / `dc:language` / `dc:identifier` 是否为**非空文本**（空的 `<dc:title/>` 会被 EPUBCheck 判 RSC-005）
- 封面标记（`meta name="cover"`）是否指向存在的条目
- spine / manifest 里的正文文档能否被**严格 XML 解析**（坏 XML 与 `&nbsp;` 这类未定义实体都会让阅读器整章空白，宽松解析器看不出来）

修复（`Session.repair_plan()` 列出可修项，`Session.repair()` 一次修完，整批只占一步撤销）：

| 层 | 修复内容 |
|---|---|
| 目录层 | 移除悬空条目、移除空大标题、给「卷正文页缺失」的卷摘掉链接并降级为纯分组（**子章全部保留**，导出时该卷仍会补一页卷标题页）、补卷标题页 |
| 清单层 | 移除失效条目、合并重复登记（spine / 封面引用跟着并入）、重复或缺失的 id 重新编号（spine 上第 k 个同名引用跟着改）、清理无效 spine 引用、修正唯一标识、补登记未入清单的文件 |
| 元数据 | 必填字段缺失或为空时补默认值（书名取文件名、语言 zh、标识符 `urn:uuid:…`），清理指向不存在条目的封面标记 |
| 正文层 | 坏 XML 清洗恢复：HTML 命名实体转字符、裸 `&` 转义、空元素补自闭合（`<br>` → `<br/>`）、剔除控制字符；洗不动的保留原样并点名，绝不静默丢内容 |

导出层兜底：`export(prune_broken=True)`（默认）仍会清理失效 manifest 项与 spine 引用、修正唯一标识——不点修复按钮直接导出也不会留下这几类残渣。

可选规范级复核：`run_epubcheck(path)` 调用本地 `tools/epubcheck-*/epubcheck.jar`（需 Java 11+），返回结构与前述校验一致。

### 3.9 章节编号

编号识别仅匹配标题开头：`第X章 / 第X节 / 第X回 / 第X篇`（中文或阿拉伯数字）与 `Chapter N`。
解析结果保留「编号 + 单位 + 剩余文字」三段。重排**只替换数字**：单位（章 / 节 / 回）与标题文字都不动，
只有显式指定编号风格（如强制「第X章」）时才统一单位。

**标题中的分隔符会被一并规范**：`第二章.俾斯麦` → `第二章 俾斯麦`（`.` `．` `·` `、` `，` `：` `-` 等
一律替换为**一个空格**）。原本以空格分隔者保持原样，使用全角空格的书不会被改写。

| 规则 | 说明 |
|---|---|
| 范围 | 整书连续编号 / 每个大标题独立编号 / 仅处理指定大标题 |
| 统计对象 | 仅统计**叶子章节**。「有正文 + 子章」的可点击卷按卷处理，不计为一章 |
| 特殊章节 | 序章 / 前言 / 楔子 / 后记 / 附录 / 番外 等开头者不参与编号，既不占号也不补号 |
| 缺号 | 相邻两个带编号章节中，后者编号 > 前者 + 1，中间的号即为缺号 |
| 乱序 / 重复 | 后者编号 ≤ 前者，分别记为乱序或重复 |
| 重排 | 范围内常规章节按目录顺序编号 1..N；编号风格默认沿用出现最多的写法，可强制指定 |
| 独立编号 | 编号单元按大标题切分（部→卷→章按卷划分），各卷 1..N 互不影响；散章按出现位置单独成段 |
| 补号 | 仅在显式开启时执行：无编号章节按位置补为 `第N章 原标题`，分隔符沿用书中已有的写法 |

### 3.10 版本升级（EPUB2 → EPUB3）

升级并非独立的转换器，而是**以 EPUB3 为目标规格重新导出**：复用同一条 `export_epub` 管线，
将 `target_version="3.0"` 传入即可。

| 改动 | 说明 |
|---|---|
| `package@version` | `2.0` → `3.0` |
| `nav.xhtml` | EPUB2 无 nav，按当前目录重新生成并标记 `properties="nav"` |
| `dcterms:modified` | 缺失则新增，存在则刷新为当前时间 |
| 正文文档头 | XHTML 1.1 DOCTYPE 与 `http-equiv` charset 统一改写为 HTML5 |
| 封面 | `<meta name="cover">` 指向的图片补 `properties="cover-image"` |
| `toc.ncx` | 保留，以兼容仅识别 NCX 的旧阅读器 |

升级结果另存为新文件，原文件与当前会话不受影响。

### 3.10b EPUB 3 标准化（独立按钮）

「标准化」是校验报告底部的独立按钮，固定在 **「关闭」左侧**（不在主工具栏 / 菜单里）。
它只出现在报告对话框：校验 / 导出 / 保存 / 升级的报告底部都有，按钮始终显示为
「标准化为 EPUB 3」。点击后在后台线程执行，完成后自动重新校验：有改动时日志逐条列出变更
（日志摘要「已标准化为 EPUB 3（N 项）」），已是标准结构时提示无需改动；空目录等无法标准化时
引擎抛出中文错误并弹窗说明。它不另存文件，而是在当前会话内一次性把整本书规范到 EPUB 3
（整批改动 = 一步撤销，可 Ctrl+Z），真正写盘仍走「保存」或「导出」。

计划（`Session.standardize_plan()`）只读试算；执行（`Session.standardize()`）与计划共用同一套
草稿改写逻辑，计划里列的与真正做掉的一致；对产物再跑一次计划为空（幂等）。
**校验 / 导出主流程不预先计算计划**——它要把整本 XHTML 解析并规范化一遍，大书上会拖慢校验；
只有显式传入计划时报告才展示计划卡片与项数（CLI `--dry-run`、API、测试）。

| 层面 | 规范内容 |
|---|---|
| package | `version="3.0"`、OPF 命名空间、`xml:lang`、`unique-identifier` 指向真实存在的 `dc:identifier`、自定义 `property` 前缀补 `prefix` 声明 |
| 元数据 | 必填项（书名/语言/标识符）缺失或为空时补默认值；语言标签规范为 BCP 47（`zh_CN`→`zh-CN`）；日期规范为 ISO 8601；清理空/失效元素；`opf:file-as` / `opf:role` / `opf:event` 迁移为 EPUB 3 `meta refines`；`calibre:series(_index)` → `belongs-to-collection` + `collection-type` + `group-position`；`calibre:rating` 与带 `content` 的 `meta property` 改为合法写法；非法 `urn:uuid` 确定性改写为合法 UUID；`dcterms:modified` 补全/刷新为 UTC 格式 |
| manifest | 移除指向缺失文件的条目、合并重复登记、规范 href 转义、修正媒体类型、重编非法/缺失/重复 id 并同步 spine / refines / cover / fallback 引用、补登记未入清单文件、清理未定义 `properties`、按内容扫描补全 `nav` / `cover-image` / `svg` / `mathml` / `scripted` / `remote-resources`；错标 `nav` 的章节不会被当成目录覆盖，而是剥离错标另建真正的 nav |
| spine | 去掉悬空与重复 `itemref`、校验 `linear`，缺 spine 或为空时按 manifest/正文补齐顺序 |
| guide / nav / NCX | `guide` 迁移为 `landmarks`（只指向 spine 内文档，避免 RSC-011）；没有 nav 时新建 `nav.xhtml`（含 toc 与 landmarks）；已有 nav 统一 HTML5 文档头与目录；NCX 缺失、UID 不一致或结构损坏时重建，否则保留原样 |
| 正文文档 | 全部 XHTML：HTML5 `<!DOCTYPE html>`、`xmlns`、`xmlns:epub`（用到时）、`xml:lang`/`lang`、`<meta charset="utf-8"/>`、必填 `<title>`、缺失的 head/body、内联 SVG / MathML 命名空间；坏 XML（`&nbsp;` 等实体、布尔属性）先清洗再规范化 |
| 文件与容器 | 文件名含空白时改名（EPUB 3 警告 PKG-010）并同步 manifest / nav / NCX / 正文 / CSS / SVG 的全部引用（存在 `encryption.xml` 时跳过改名以免破坏 DRM/字体混淆）；`container.xml` 版本与 rootfile 媒体类型规范化 |
| 安全边界 | 无法解析的正文保持原样并在警告里点名，不静默丢内容；目录为空或没有可入 spine 的正文时判为「无法标准化」并说明原因，不改会话、不占撤销步 |

CLI：`python src/chapflow.py standardize 书.epub --dry-run` 查看计划（`--dry-run` 不写盘）；
去掉 `--dry-run` 即执行并写回（`-o` 可另存），`--epubcheck` 追加 EPUBCheck 复核。

### 3.11 元数据编辑

`Session.metadata()` 返回当前值，`update_metadata(values, cover_bytes=...)` 写回 OPF，改动进入撤销栈。

| 字段 | 写入位置 |
|---|---|
| 书名 / 作者 / 语言 / 出版方 / 日期 / 简介 | 对应 `dc:*` 元素 |
| 排序名 / 排序作者 | EPUB3：`<meta refines="#title" property="file-as">`；EPUB2：`opf:file-as` 属性 |
| 标识符 | `unique-identifier` 指向的 `dc:identifier` |
| 标签 | 多个 `dc:subject`（顿号或逗号分隔） |
| 丛书 / 丛书编号 / 评分 | `calibre:series` / `calibre:series_index` / `calibre:rating` |
| 封面 | 同扩展名直接覆盖；更换格式则新建文件、移除旧项，并更新 `cover-image` 与 `meta name="cover"` |

更新只作用于 `values` 里出现的键：未出现的字段保持原值。书名 / 语言是 EPUB 必填项，
已有标识符时也不能清空——这些情况直接报错（不会把书改成空书名）；出版方 / 日期 / 简介等可选字段传空值会**移除元素**，
而不是留一个空的 `<dc:*/>`（后者会被 EPUBCheck 判 RSC-005）。

注意：导出时 OPF 从 `book.opf_text` 重新解析，写入后必须同步 `book.opf_text`；
撤销快照保存的亦为该文本，恢复时重新解析。

### 3.12 界面层

PySide6 + Qt Widgets + QSS。样式集中于 `ui/tokens.py`（颜色 / 尺寸 / 字体）与 `ui/theme.py`（QSS 生成）；
图标为 `assets/icons/*.svg`，运行时替换颜色后由 `QSvgRenderer` 渲染。

- 目录树以 `QAbstractItemModel` 映射 `Node` 树，`QStyledItemDelegate` 自绘选中、悬停与数量徽标；
  拖放经 `dropMimeData` 处理，最终调用 `Session.move`。
- 打开、合并、校验、导出均通过线程池（`QThreadPool` + `QRunnable`）在后台线程执行，不阻塞界面；线程对象用完即回收。
- 阅读器以 `QTextBrowser` 渲染章节，`loadResource` 通过 `epub:/<包内路径>` 直接返回图片字节，不写入临时文件；`<script>` 一律剥离。
- 阅读器中点击「编辑正文」即可修改正文：本章正文按段落展开为纯文本（段间以空行分隔）；保存时若段落数不变，
  则逐段替换文字，并按原有比例把新文字分回段内的行内标签（加粗、斜体、图片原位保留）；段落数变化时，纯文字章节重建 `<body>`，含图片或表格的章节
  拒绝修改并说明原因。改动写入会话的 `new_files`，与其他编辑共用同一条撤销栈。
- 分章面板只有三个选项（智能识别 / 按字数均分 / 整段不切分），默认智能识别。次要开关（LLM 辅助、
  高级选项里的自定义正则）排在选项同一行的最右侧，不单独占行：面板恒为「一行选项 + 一行说明」，
  三种切法等高，切换时下方内容不跳动。面板记忆上次设置。
- 转换 / 追加对话框的「章节预览」支持多选后按 Delete 删除识别错误的章节（右键可恢复全部），
  删除仅影响本次生成，原文件不变。
- 主界面左侧为「预览」列：选中章节即就地渲染正文，标题栏显示字数，并可一键切换至阅读器；
  字数气泡仅在该章有正文时出现，空状态不保留占位。
- 「打开」按钮在已打开书籍后转为灰色次要样式，仍可点击以打开另一本书，仅在读盘期间临时禁用。
- 目录面板标题行右侧提供「展开 / 收起」：一键展开全部层级，或收拢至仅显示一级条目（仅改变展开状态，不修改数据）。
- 工具栏按「打开 ｜ 生成/合并书 ｜ 加正文 ｜ 整理目录」四段排布，段间以细竖线分隔；
  自左至右对应「来源 → 导入 → 调整结构」的操作顺序。
- 书籍信息（封面、元数据、结构统计）不常驻主界面，由工具栏右侧「书籍信息」打开。
  该页面默认只读；点击底部「编辑」后数据就地变为可编辑、按钮变为「保存」，保存即写回会话（可撤销）
  并自动退回只读，避免查看统计与修改元数据需在两个窗口之间切换。
- **保存到原文件**前先执行一次试运行校验：若发现问题则不写入任何字节，仅提示「已取消，原文件未改动」。
- **导出、另存为、校验（dry-run）都不改动会话状态**：卷标题页由 `export_epub` 在目录副本上按需补齐，
  所以点一次「校验」或「另存为」不会凭空产生无法撤销的未保存改动。

---

## 4. 代码说明

> **接手代码前先读 [`agent.md`](agent.md)**：那是给后续维护者（人或 AI）的项目导览，
> 含数据流、文件地图、必须遵守的约定、常见改动配方与已知陷阱清单。
> 本节只做目录与接口速查。

### 4.1 目录结构

```
src/
├── chapflow.py        引擎与 CLI（约 5.5k 行）：ZIP/XML 读写、目录模型、导出、校验、修复、合并
├── xmldom.py          轻量 XML DOM（保真解析与序列化，约 356 行）
├── txtconv.py         TXT 解析：编码嗅探、标题识别、切分、段落重建
├── docxconv.py        DOCX(OOXML) 解析与 XHTML 渲染
├── llmseg.py          LLM 辅助切分：配置、候选生成、裁决、护栏（纯标准库）
├── chapflow_gui.py    GUI 入口
└── ui/
    ├── main_window.py 主窗口与交互
    ├── models.py      ChapterTreeModel（QAbstractItemModel）+ 过滤代理
    ├── widgets.py     卡片、统计行、封面、日志、空状态、委托
    ├── dialogs.py     追加章节 / 新建章节 / 格式转换 / 合并 / 校验报告 / 编号 / 书籍信息 / 关于
    ├── reader.py      内置阅读器（可编辑正文）
    ├── theme.py       浅色 QSS
    ├── tokens.py      颜色、尺寸、字体令牌
    ├── icons.py       SVG 图标加载与绘制回退
    ├── splitmem.py    分章规则预设与记忆
    └── fonts.py       字体解析与中文回退
tests/                 样本生成、引擎断言、界面断言、审计断言、截图脚本
assets/                应用图标（多尺寸 PNG / ICO）与 SVG 图标
docs/                  功能清单、GUI 设计对照、GUI 接口契约、界面文案规范
```

### 4.2 主要文件职责

| 文件 | 职责 |
|---|---|
| `chapflow.py` | `EpubBook`、`Node`、`Session`、`export_epub`、`validate_bytes`、`txt_to_epub` / `docx_to_epub` 与 CLI |
| `xmldom.py` | `X` 节点、`parse_xml`、`serialize_xml`、`get_loose`（忽略命名空间前缀取属性） |
| `txtconv.py` | `read_text_file`、`split_chapters`、`SplitRules`、`Chapter` |
| `llmseg.py` | `LLMOptions`、`build_candidates`、`refine_marks`、`parse_decisions`、`test_connection` |
| `docxconv.py` | `read_docx`、`render_blocks`、`wrap_xhtml` |
| `ui/main_window.py` | 菜单、工具栏、目录树、卡片、状态栏；将用户操作映射至 `Session` 方法 |
| `ui/dialogs.py` | 各业务对话框与报告对话框（含一键修复入口） |

### 4.3 关键接口

```python
import chapflow as CF

book = CF.EpubBook("book.epub")        # 只读解析：metadata / manifest / spine / toc
session = CF.Session("book.epub")      # 编辑会话：toc / new_files / 撤销栈

# 目录编辑（path 为 1 基下标，如 "1.2"）
session.rename("1.1", "新标题")
session.move("1.2", "end")             # "3" | "2.1" | "end" | "end:1"
session.delete("1.3", mode="auto", physical=True)   # mode: auto | promote | cascade
session.add_group("第二卷", at="end")
session.wrap_group(["1.1", "1.2"], "第一卷")

# 内容导入
session.append_txt("a.txt", group_title="番外", at="end",
                   split="auto", para_mode="line", encoding=None)
session.append_docx("b.docx", split_level=1, at="end", link_css=True)
session.merge_epubs(["b1.epub", "b2.epub"], group_each=True)

# 导出与校验
report = session.export("out.epub", sync_spine=True, sync_heading=False,
                        touch_modified=True, prune_broken=True)
issues = report["issues"]              # 与 validate_bytes 同构

# 编号与修复
plan = session.numbering_plan(scope="all", add_missing=False, per_group=False)
session.renumber(add_missing=True)
session.repair_plan()                  # 只读，列出可自动修复项
session.repair()                       # 仅修模型层，可撤销

# 直接转书
CF.txt_to_epub("a.txt", "a.epub", title="书名", author="作者")
CF.docx_to_epub("b.docx", "b.epub", split_level=1)
```

`session.export()` 返回的报告字段：

```python
{"bytes", "removed_files", "added_files", "created_nav", "created_ncx",
 "reordered_spine", "synced_headings", "pruned_manifest", "pruned_spine",
 "fixed_uid", "warnings", "issues"}
```

### 4.4 命令行

```bash
python src/chapflow.py info      book.epub [--json]
python src/chapflow.py tree      book.epub
python src/chapflow.py edit      book.epub --ops ops.json -o out.epub
python src/chapflow.py validate  book.epub [--epubcheck]
python src/chapflow.py append    book.epub a.txt --group 番外 -o out.epub
python src/chapflow.py fromtxt   a.txt -o a.epub [--split heading] [--size 4000]
python src/chapflow.py fromtxt   a.txt -o a.epub --pattern "^\\s*第[一二三四五六七八九十\\d]+章"
python src/chapflow.py fromdocx  b.docx -o b.epub [--split-level 2]
python src/chapflow.py merge     main.epub b1.epub b2.epub -o all.epub
python src/chapflow.py repair    book.epub -o fixed.epub
python src/chapflow.py numbering book.epub [--scope 2] [--add-missing] [--apply] -o out.epub
python src/chapflow.py upgrade   old.epub -o new.epub      # EPUB2 → EPUB3

# LLM 辅助切分（可选，失败自动回退本地规则）
python src/chapflow.py llm                                 # 查看当前接入配置
python src/chapflow.py llm --test                          # 实际发送一次请求验证连通性
python src/chapflow.py fromtxt  a.txt -o a.epub --llm --llm-model deepseek-chat
```

`edit` 的 `ops.json` 为按顺序执行的原子操作，任一失败即整批中止：

```json
[{"op": "rename",       "path": "1.1", "title": "新标题"},
 {"op": "move",         "path": "1.2", "to": "3"},
 {"op": "group_add",    "title": "第二卷", "at": "end"},
 {"op": "group_wrap",   "title": "第一卷", "paths": ["1.1", "1.2"]},
 {"op": "group_remove", "path": "3", "mode": "promote"},
 {"op": "delete",       "path": "2", "mode": "promote", "physical": false}]
```

单条操作亦可用命令行简写：`--op "rename 1.2 新标题"`、`--op "delete 2 --keep"`、`--op "wrap 第一卷 1.1 1.2"`。

---

## 5. 测试

```bash
python tests/make_fixtures.py    # 生成 EPUB / DOCX / TXT 样本（含脏数据样本）
python tests/run_tests.py        # 引擎断言 794 项
python tests/test_gui.py         # 界面断言 452 项（离屏运行）
python tests/test_llmseg.py      # LLM 切分断言 97 项（全走假客户端，不联网）
python tests/test_audit.py       # 边界与异常输入断言 202 项
```

| 套件 | 覆盖重点 |
|---|---|
| `run_tests.py` | 目录增删改移、nav / NCX / spine 三处一致性、TXT 与 DOCX 导入、合并与资源隔离、跨版本合并、校验与修复、NCX 重复目标、章节编号、EPUB2→3、元数据、书籍 IO（mmap 与流式导出） |
| `test_gui.py` | 打开、选择联动、改名、撤销 / 重做、上下移、搜索、新建大标题、追加 / 转换 / 合并对话框、阅读器、导出落盘、打开性能相关行为与空状态 |
| `test_audit.py` | XML 解析器健壮性（含畸形输入不死循环）、路径工具、失败操作的回滚、资源释放、空目录导出、TXT 边界、编号往返、合并异常、CLI 错误码、应用图标 |

`test_audit.py` 中可能导致死循环的用例以**子进程 + 超时**隔离，避免影响整个套件。

另可使用真实 `epubcheck-5.4.0` 复核产物：

```python
import chapflow
chapflow.run_epubcheck("out.epub")     # 需要 Java 11+
```

在 v1.0 上，改名 / 删除 / 追加 TXT / 追加 DOCX / TXT 转书 / DOCX 转书 / 合并 / EPUB2→3 / 修复
九条产线经 EPUBCheck 校验均为 **0 error 0 warn**。

---

## 6. 环境与边界

- **环境**：Windows 10/11；引擎 Python 3.8+，界面 Python 3.9+（本机于 3.15 验证）。
- **依赖**：引擎与 CLI 零依赖；界面需 `PySide6-Essentials`；EPUBCheck 需 Java 11+（可选）。
- **已知边界**：
  - 含 DRM / 字体混淆（存在 `META-INF/encryption.xml`）的书可打开编辑，但拒绝参与合并。
  - 目录全部删空后无法凭空补齐正文，此类导出会被校验判为 error（保存时直接取消，不修改原文件）。
  - 阅读器基于 `QTextBrowser`，不执行脚本，复杂 CSS 布局可能与浏览器渲染存在差异。
  - 正文中的交叉引用（如「见第 3 章」）不会随编号重排一并改写。

---

## 7. 版本

当前 **v1.4.0**。版本号见 `src/chapflow.py` 的 `__version__`，
也可通过 `python src/chapflow.py --version` 查看。

### 1.4.0（2026-12-22）

新增「标准化为 EPUB 3」：

- **引擎**：`Session.standardize_plan()`（只读计划）与 `Session.standardize()`（整批一步撤销），
  在 OPF/内容草稿上一次性规范 package、元数据、manifest、spine、guide→landmarks、nav、NCX、
  全部 XHTML 文档与 container.xml；文件名含空白时改名并同步所有引用；幂等、可撤销/重做，
  无法安全处理的项目保留原样并给出警告。
- **界面**：标准化按钮只在校验报告底部，固定在「关闭」左侧（不在主工具栏 / 菜单）；
  按钮始终显示「标准化为 EPUB 3」，点击后在后台线程执行并逐条记录变更（已是标准结构时
  提示无需改动；无法标准化时中文报错说明），完成后自动重新校验。校验 / 导出 / 保存 / 升级的
  报告都带此按钮。**校验不再预先计算标准化计划**，恢复原有响应速度（大书不再卡住一会）。
- **CLI**：`standardize`（别名 `std`），支持 `--dry-run`、`-o`、`--epubcheck`。
- **修复**：会话撤销快照纳入 `book.version / nav_path / ncx_path`，标准化可完整撤销/重做；
  导出时 nav / NCX 优先读取会话内改动（`new_files`），不再被原包旧内容覆盖；卷标题页
  在 EPUB 3 导出时即写成规范文档头，重开产物无需再次标准化。
- **崩溃修复**：工作线程（`Worker.run`）执行期间禁用自动循环 GC，结束后经信号交回主线程
  恢复并回收——主线程关闭报告对话框后，其 PySide 包装器只能在主线程析构，之前大书点
  「标准化」会在工作线程分配内存触发 GC 时 access violation 直接崩溃；报告关闭后在主线程
  `deleteLater()`。
- **回归**：引擎 794 / 界面 452 / 边界 202 / LLM 97 全绿；GUI 用例断言按钮位于「关闭」
  左侧（几何位置 + 间距）、已标准仍显示、阻塞置灰、主界面不再有标准化按钮、主流程不预计算计划；
  book2、book3 与合成「全毛病」样本标准化后 EPUBCheck 复核 0 error 0 warn。

### 1.3.5（2026-12-05）

一次全量代码审查后的修复批次（审查报告见仓库根目录 `ChapFlow-代码审查报告.md`）。

- 修复（数据丢失级）：**nav / toc.ncx 两条解析路径仍在用裸解码**，与 manifest 侧规则不一致。
  同一本书里 manifest 认得、目录认不得，修复器随即按错位的路径把整个目录条目当死链删掉，
  正文文件留在包里但没人引用、导出后目录全空。现在三条路径统一走 `resolve_entry()`，
  并新增 `EpubBook.href_space()` 作为唯一的「可用条目集合」入口。
- 安全网：`repair()` 若这一轮会把目录删到空，整轮放弃目录层改动并报 warn，绝不静默清空。
- 修复：**内部自检与 EPUBCheck 判定不一致**（内部 0 error、EPUBCheck 报 RSC-001）。
  新增 `resolve_strict()`，合规判定只用严格解析；容错解析仅用于打开别人的书。
  导出时自动把 href 规范成合法 URL，并在报告里说明改写了几个（不再让用户带着坏写法出门）。
- 修复：**「修复后自动重新检查」被静默丢弃**。`Worker.run()` 先 emit `done` 再 emit `finished`，
  而 `on_done` 里再次 `_run` 会撞上「上一个任务还在进行」直接返回。现在 `ok()` 先释放 worker 槽位。
- 修复：landmarks / page-list 里「在 spine 但不在 TOC」的合法页面（封面、版权页）被当死链删空。
  存活集合改用包内真实条目，不再用「目录里引用的文件」。
- 修复：`counts()` 缓存签名过粗，第三层以下的嵌套变化不失效，状态栏长期显示错误项数。
  改用结构版本号 `_structure_epoch`。
- 修复：两份媒体类型表内容不一致，`.avif / .bmp / .m4a` 等被误报「无法识别」并拒绝登记。
- 修复：覆盖保存与主线程读同一本书抢文件（WinError 5）。新增 `_BOOK_LOCK`，
  「松手 → 替换 → 重映射」整段持锁。
- 修复：阅读器里含 `%` / 空格 / `#` 的资源（图片）显示为空白——`QUrl.path()` 已解码一次，
  再拿去查 ZIP 表必然查不到。改用 `FullyEncoded` + 手工解码，并保留字面名回退。
- 性能：已压缩资源（jpg/png/mp4/woff…）导出改用 STORE，不再白烧 CPU 重压缩
  （60 MB 图文书 2075 ms → 365 ms，且不再有单条变大的情况）。
- 性能：导出直接写 `.tmp` 再从磁盘自检，峰值内存从 2× 输出降到 1×。
- 性能：`normalize_text()` 换 `str.translate`（8 M 字符 1820 ms → 392 ms，TXT 导入必经路径）。
- 性能：章节预览列表改委托绘制（2000 章 698 ms → 十余毫秒，不再建上万个控件）。
- 性能：`repair()` 不再在无动作时多算一遍完整计划；撤销栈上限按目录规模动态收紧
  （小书 100 步、大书 30 步，12000 节点最坏内存 179 MB → 54 MB）。
- 质量：补登记 id 以文件名为基名（`extra-封面`），不再全用 `extra` 线性试错。
- 质量：删除死机制 `dup_skipped`、13 处未使用 import。
- 回归：`run_tests.py` 新增 `[42] 全量审查修复回归`（24 项），`test_gui.py` 新增 worker 链路回归。
- 修复（打包）：**exe 启动即弹 `Could not create temporary directory!`**。此前认为是火绒 HIPS，
  实测后定位到真根因是 **Windows 完整性级别（MIC）**：exe 从 `%USERPROFILE%\Downloads`
  （带 `Mandatory Label\Low Mandatory Level:(OI)(CI)(NW)`）启动时，进程继承低完整性级别，
  在 `%LOCALAPPDATA%`（Medium）里 `CreateDirectory` 一律被拒；以管理员启动是 High IL
  所以能跑，退回普通权限又坏 —— 与「管理员启动一次就好了」的现象吻合。
  同一份 exe 字节换目录实测：Desktop（Medium）`rc=0`，Downloads（Low）`rc=-1`。
  现在由 `build_exe.py` 生成 `.spec` 并固定
  `runtime_tmpdir='%USERPROFILE%\AppData\LocalLow\ChapFlow\Runtime'` —— LocalLow 出厂即带
  Low 标签 + (NW)，低/中/高完整性三档全能写（完整性只禁「往上写」）；同时不在 `%TEMP%` 下
  （该值随权限漂到 `C:\WINDOWS\TEMP`），用 `%VAR%` 写法（引导器会 `ExpandEnvironmentStringsW`）。
  顺带纠正一处旧结论：引导器**会**逐级创建父目录，层数不是问题。
  新增回归闸门 `tests/verify_runtime_tmpdir.py`；`build_exe.bat` 由 `build_exe.py` 取代。

### 1.3.4（2026-12-05）

- 修复：**校验报告里「文件被重复登记」「文件未登记到 manifest」反复出现、点多少次修复都不消失**。
  根因是 href 与 ZIP 条目名不是可逆变换——补登记时把原始条目名直接写进 href，含 `%` 的文件名
  解码后指向另一个不存在的路径，于是"删条目 → 补条目"每轮循环一次。现在写入统一走 `href_for()`，
  读取统一走 `resolve_entry()`（解码结果不存在时退回字面名），并对 href 做规范化
  （字面 `%` → `%25`、字面 `#` → `%23`、空格 → `%20`），文件名本身从不改动。
- 修复：`repair()` 改为**修到不动点**：每轮复算计划并断言其严格缩小，不缩小就停手，把剩余项
  以「仍有 N 项无法自动修复」写进日志，不再出现"每次都提示修好了、实际没修掉"。
- 修复：`export_epub()` 的剪枝改用同一套解析口径，不再把 `repair()` 刚补登记的条目在写盘前剪掉。
- 修复：合并重复登记后残留的重复 `itemref` 一并去掉（EPUBCheck 判 RSC-005）。
- 校验：manifest 里同一个 href 被声明两次改为 error（对齐 EPUBCheck OPF-074）；新增
  「href 含空格/方括号/竖线」检测（对齐 RSC-020）。
- 界面：报告卡片徽章改为报「警告/错误条数」而不是行数（以前 3 个通过 + 2 个警告会显示「5 项警告」）；
  「修复 N 项并重新检查」现在真的就地修复 + 重新校验并刷新同一个对话框。
- 回归：`run_tests.py` 新增 `[41] href 与 ZIP 条目名必须可逆`（25 项断言）。

### 1.3.3（2026-11-19）

严格代码审查后的缺陷修复与稳定性加固，无新增功能，无接口变更。

- **阅读器 Esc**：合并重复按键处理，Esc 正确退出正文编辑且不再绕过未保存确认；所有关闭路径统一拦截。
- **TXT 编码**：修正无 BOM Big5 被误判为 UTF-16 的乱码问题；「引言 / 导言 / 绪论」纳入标题识别。
- **LLM 切分**：兜底解析行首锚定，正文里的 `i=2` 不再被当成决策吞掉标题；`base_url` 拒绝换行注入；错误响应体限流。
- **DOCX**：属性值改用 `escape_attr`，封堵元数据注入；畸形 `document.xml` 统一报可读错误。
- **追加章节**：LLM 预览改后台线程，可取消、不阻塞界面。
- **引擎**：远程 nav/NCX 链接不再误报致无法保存；合并与升级正确处理非 UTF-8 文档；修复不覆盖用户编辑；spine 重复 `idref` 不再丢失；CLI 补 `per_group` 并捕获 `OSError`；大目录导出性能改善。
- **XML**：属性值中的未知实体不再被双重转义；新增 512 层嵌套防御；`X.set()` 精确匹配。
- 回归：新增三个专项测试文件；`run_tests.py` 622 / `test_gui.py` 417 / `test_audit.py` 202 / `test_llmseg.py` 97 全绿；四条产线 EPUBCheck 0 error。

### 1.3.2（2026-11-14）

结构审查与缺陷修复，无新增功能，无接口变更。

- **修复会丢子章**：卷的正文页失效时降级为纯分组（导出补卷标题页），不再连子章一起丢弃。
- **导出改为只读**：`export` / 另存为 / 校验都不再改动会话状态，不会再凭空产生无法撤销的未保存改动。
- **修复不删远程资源**：`remote-resources` 条目不再被误判为缺失文件。
- **覆盖保存后重建索引**：保存后能立即查到新章节，再次导出不会按旧条目表打包。
- **自定义正则防卡死**：拒绝嵌套量词并把匹配文本截到标题长度，规则面板不再可能冻住界面。
- **外链判断大小写不敏感**；DOCX 包内绝对路径图片不再丢失；`close()` 后读正文不再抛异常。
- **LLM 配置纠错**：字符串布尔按语义解析、`base_url` 仅接受 http(s)、响应体 2 MB 上限、Ollama 按真实端口识别。
- 测试：`test_gui.py` 退出码归零；该版本新增 31 项回归断言（当时基线：引擎 608 / 界面 417 / 边界 202 / LLM 97；当前基线见 §5）。

### 1.3.1（2026-11-03）

功能审查修复（D1–D12、C1–C5）：元数据局部更新、正文编辑残留、修复误删子章、删除残渣、远程资源误判、
dry-run 与真实导出同源、DOCX 多级标题、编号单位、自检三项补齐、写盘重试。
