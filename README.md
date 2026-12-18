# 本地翻译工具

**桌面客户端方案**：Electron 客户端 + PyInstaller 打包的 FastAPI 后端。内置**规则词典解析**（ECDICT / CC-CEDICT，不经过 LLM 改写）、**可选挂载的向量库**（默认关闭）、**Markdown / DOCX 文档翻译**与 **Alt+D 划词翻译**（selection-hook）。
<img width="1168" height="985" alt="image" src="https://github.com/user-attachments/assets/71870041-dbcc-45d5-b892-baf6c5cc0f53" />
<img width="1428" height="563" alt="image" src="https://github.com/user-attachments/assets/506213bc-bfcf-4fbd-ade1-2b7b629b46cd" />

## 模型许可证
⚠️ 本项目可选拉取的 HY-MT1.5-1.8B 模型由第三方上传至 Ollama Hub，
原始模型采用 Tencent HY Community License，该许可证不适用于欧盟、英国和韩国地区。请自行确认使用合规性。

## 功能总览

| 功能 | 说明 |
| --- | --- |
| 中英互译 | 完整管道：字词级规则词典查询 + 文段级分块翻译 + 领域前缀注入 |
| 字词词典 | 独立面板：中文 jieba 分词、英文按单词拆分，多词并行查询；只渲染必要字段（词/音标/拼音/词性/义项/词形变化）；**两种模式**：`精确匹配`（无则无）/ `精确+向量兜底`（需挂载向量库） |
| 其他语种互译 | 仅文段翻译，语种名由前端输入替换，分块规则相同 |
| 文档翻译 | 批量上传 `.md` / `.txt` / `.docx`（或传本机路径）：Markdown 走结构感知切分管道（R1–R8），DOCX 按段落装箱翻译；译文保存到磁盘（上传 → `outputs/`，本机路径 → 源文件旁），前端弹窗展示保存路径 |
| 划词翻译 | Electron 客户端：任意应用选中文字后按 `Alt + D`，弹出迷你译文窗（译文自动复制到剪贴板）；基于 selection-hook 原生辅助功能 API，被动模式零轮询 |
| 向量库开关 | 页头一键手动挂载/卸载向量库（省内存）：卸载即时释放 Chroma 客户端与嵌入模型缓存 |
| 模型管理 | 前端"Ollama 模型管理"卡片：查看已安装/所需模型，一键 `ollama pull` 下载并显示进度；模型目录可用环境变量 `OLLAMA_MODELS` 自定义 |

## 总体架构

```
┌────────────────────────── Electron 客户端 ──────────────────────────┐
│  main.js（主进程）                                                    │
│    ├─ spawn translator-backend.exe --port 0   （仅管理自己的后端子进程）│
│    ├─ 解析 stdout: TRANSLATOR_PORT / "Uvicorn running on"            │
│    ├─ 主窗口 → http://127.0.0.1:<port>/     （后端托管前端，同源免 CORS）│
│    ├─ selection-hook（被动模式）+ Alt+D → 取选中文本                    │
│    └─ 弹窗窗口 → IPC → 主进程代发 /api/translate（file:// 无 CORS 问题）│
└─────────────────────────────────────────────────────────────────────┘
                              ▲ HTTP 127.0.0.1（不对局域网开放）
┌────────────────────── PyInstaller 后端 ─────────────────────────────┐
│  backend/run.py（对象式 uvicorn，禁止字符串形式启动）                   │
│    ├─ /api/translate   中英互译 / 任意语种 / 字词（规则词典，双模式）     │
│    ├─ /api/dict/lookup 多词并行查词典                                │
│    ├─ /api/translate/file  批量文件翻译（保存到磁盘）                   │
│    ├─ /api/ollama/*    模型列表 / 拉取 / 进度                         │
│    └─ 静态托管 frontend/dist（存在时）                                │
│  Ollama：系统级服务，不打包、不随应用退出                               │
└─────────────────────────────────────────────────────────────────────┘
```

### 中英互译（字词，规则解析，无 LLM 改写）

```
输入 ──► 多词提取（中文 jieba / 英文分词）
     ──► 规则词典精确命中 ──► 渲染条目直接返回
     └─► exact 模式：没有就是没有（不查向量、不查模型）
         exact_vector 模式：向量 top-k 打底（需 kb.enabled=true）
                          └─► 均无结果 ──► 通用词典查询兜底
```

### Markdown 文档（R1–R8）

```
全文 ≤ trigger ──► 单块直译
     └─► R2 按标题切（H1→H6 自顶向下贪心，标题归属其后内容）
         R3 空行块边界装箱（累计 > target 断开，断点落在块边界）
         R4 均衡切点（句末 → 子句 → 字符硬切；inline code/URL/HTML/数学式/转义内的切点排除；
             list 优先按 item 切，表格按行切，代码 > hard_max 才切）
         R5 小块合并（标题必须与后继合并；无法合并 orphan 放行）
     ──► 逐块翻译（代码块默认不翻译原样保留；可并发按 index 严格有序拼装）
     ──► R7 按原始 separator 逐字节还原；译后校验行数/围栏/表格列数并给出警告
```

切分阶段内部断言 `reconstruct(chunks) == source` 逐字节成立。

### DOCX 文档

```
python-docx 读取（正文 + 表格单元格 + sdt 内容控件，按文档顺序）
     ──► 段落装箱分组（组 ≤ MAX；超长单段复用 R4 句末均衡切，译后拼回）
     ──► 逐组翻译（提示词强制行数一致；不匹配自动逐段重试；单组异常只降级该组）
     ──► 写回新文档：保留段落样式与首个 run 字符格式
         （含图片/形状/域的 run 一律跳过，纯图片段落不动，图像与对象完整保留）
     ──► xxx_translated.docx（保存到 outputs/ 或源文件旁边）
```

## 环境准备

1. **Python 3.10+ 与 uv**
2. **Ollama**：<https://ollama.com> 安装后拉取两个模型（也可在客户端"模型管理"里点按钮下载）：
   ```bash
   ollama pull demonbyron/HY-MT1.5-1.8B:latest
   ollama serve   # 保持运行（系统级服务，不随本应用退出）
   ```
   模型目录可用环境变量 `OLLAMA_MODELS` 指向自定义位置。
3. **依赖安装**（在项目根目录）：
   ```bash
   uv sync
   ```
   默认依赖仅含运行必需项（fastapi / uvicorn / jieba / python-docx 等）。
   `chromadb`、`sentence-transformers`、`torch` 为**可选依赖**（向量库默认关闭不安装）；
   启用向量库时：`uv pip install chromadb sentence-transformers`。
4. **词典**：`backend/data/cedict_ts.u8`（中→英）、`backend/data/ecdict.csv`（英→中）。
   首次运行把两份词典解析为 SQLite 索引库 `backend/data/cache/dict_index.sqlite`（约 8 秒，仅此一次），
   之后每次启动直接打开（毫秒级），**不再重复构建**；4 万条中文词条的 jieba 注入词表同样在构建期选好存入库内。
   - 自动失效：词典文件内容变化（内容指纹不符）或索引格式版本递增时，下次启动自动重建一次；删除该文件亦可强制重建。
   - 缓存与路径、时间戳无关：重新安装、换目录后依然有效。
   - 可手动预构建 / 强制重建：`uv run python backend/scripts/build_dict_index.py [--force]`。

## 向量库（可选，默认关闭）

- **页头手动开关**：主界面右上角"向量库：已关闭/已挂载"按钮，点击即挂载/卸载（运行时生效，无需重启）。卸载会即时释放 Chroma 客户端缓存与嵌入模型缓存（省内存）；未安装 chromadb 时按钮禁用并提示安装方式。
- 初始状态：`config.yaml -> kb.enabled`（默认 `false`），启动后可用页头开关随时覆盖（运行时状态优先于配置）。
- 关闭时：
  - 字词查询只走规则词典（`exact` 模式"没有就是没有"）；
  - 健康检查跳过 Chroma / 嵌入模型，不提示构建知识库；
  - 后端完全不加载 chromadb / torch（相应依赖可不安装）。
- 挂载前准备（一次性）：
  ```bash
  uv pip install chromadb sentence-transformers
  # 放置嵌入模型到 config.yaml -> paths.bge_model（默认 backend/models/bge-small-zh）
  uv run python backend/scripts/build_kb.py            # 增量构建（幂等）
  ```
- 字词查询选择 `精确 + 向量兜底` 模式：规则精确先行，未命中走向量 top-k，均无结果由模型兜底。

## 开发模式启动

```bash
# 1. 后端（对象式 uvicorn 启动，禁止字符串形式）
uv run python backend/run.py --port 8000
#    --port 0 表示动态端口（Electron 客户端场景）

# 2. 前端（另开终端，Vite 开发服务器代理 /api 到 8000）
cd frontend && npm install && npm run dev    # http://localhost:5173
# 或直接由后端托管构建产物：先 npm run build，再访问 http://127.0.0.1:8000

# 3. Electron 客户端（另开终端；未找到打包后端时自动回退到 uv run 源码启动）
cd client && npm install && npm start
```

健康检查：`GET /api/health`（前端顶部状态条），检查 Ollama 可达性与模型；向量库挂载时追加 Chroma / 嵌入模型检查。

## 客户端与打包

### 1. 打包后端（PyInstaller）

```bat
packaging\build_backend.bat
```

产物：`backend-dist\translator-backend\`（one-dir，含 `data\` 词典、`frontend\dist\` 前端与 `config.yaml`）。

- 入口 `backend/run.py` 以 **app 对象**传给 `uvicorn.Config`（字符串形式在打包后会报 *Error loading ASGI app*）；
- 所有文件读取经 `backend/app/paths.py` 的 `resource_path()`（exe 目录 → `_MEIPASS` → 项目根）；
- 启动输出 `TRANSLATOR_PORT=<port>` 与 `Uvicorn running on ...` 供 Electron 解析；
- 仅监听 `127.0.0.1`；刻意排除 torch / chromadb 等重型依赖（向量库默认关闭）；
- **词典索引库随包携带**：打包脚本先执行 `backend/scripts/build_dict_index.py --force`，产物
  `data\cache\dict_index.sqlite` 进入安装包，客户端**首次启动即免构建**。运行时按以下顺序取用索引库：
  1. exe 旁 `data\cache\dict_index.sqlite`（可写，词典更新后就地重建）；
  2. 安装目录不可写（如 Program Files）时改用 `%LOCALAPPDATA%\local-translator\cache\`；
  3. 以上都没有有效缓存时，读取随包内置的只读副本 `_internal\data\cache\dict_index.sqlite`；
  4. 均不可用才现场构建（约 8 秒）。

### 2. 打包客户端（Electron）

```bash
cd client
npm install
npm run dist        # electron-builder → client/release/*.exe（NSIS 安装包）
```

- `main.js` 在 `app.whenReady()` 中 spawn 后端 exe（`--port 0`），解析 stdout 确认端口后再加载主窗口；
- 端口经 IPC 传递，弹窗渲染进程不直接发 HTTP（主进程代发，规避 `file://` 的 CORS）；
- `webSecurity` 保持默认开启；后端仅监听 `127.0.0.1`，CORS 白名单仅 Vite 开发端口；
- 退出时只 kill 自己 spawn 的后端子进程，**绝不 kill Ollama**（系统级服务，可能被其他应用共用）。

### 3. 划词翻译（Alt+D）

- 依赖 `selection-hook`（预编译二进制，免编译）：被动模式下按 `Alt+D` 主动调用 `getCurrentSelection()` 取选中文本；
- 弹窗跟随鼠标出现，失焦自动收起；译文自动写入剪贴板，可直接 Ctrl+V 粘贴；
- 少数不支持辅助功能 API 的程序会自动走剪贴板兜底（库内建）。

## API

| 接口 | 说明 |
| --- | --- |
| `POST /api/translate` | 入参 `{text, domain, direction?, src_lang?, dst_lang?, term_mode?}`；`term_mode`: `exact`（默认）/ `exact_vector`；返回 `{result, direction, chunks, terms, warnings}` |
| `POST /api/dict/lookup` | 字词词典：入参 `{text, term_mode?}`，多词并行规则查询；返回 `{rendered, terms, entries}`；exact 模式未命中直接返回空，exact_vector 未命中降级向量近似条目 |
| `POST /api/translate/file` | 批量文件翻译：上传模式 multipart 附一个或多个 `files`（译文存 `files.output_dir`）；或 `local_paths` 传本机路径（译文存源文件旁）。返回 `{results: [{filename, status, saved_as, chunks, warnings, detail}]}`，单文件失败不影响其他 |
| `GET /api/ollama/models` | 已安装模型 + 配置所需模型清单（含安装状态） |
| `POST /api/ollama/pull` | 入参 `{model}`，后台执行 `ollama pull`，重复请求返回 409 |
| `GET /api/ollama/pull-status` | 拉取进度：`{running, model, log, error}` |
| `GET /api/kb/status` | 向量库状态：`{enabled, chromadb_installed, collections}` |
| `POST /api/kb/toggle` | 入参 `{enabled}`，运行时挂载/卸载向量库（卸载释放缓存）；未安装 chromadb 返回 400 |
| `GET /api/health` | Ollama 就绪状态；向量库挂载时追加 Chroma / bge 检查；返回 `vector_enabled` |
| `GET /api/state/domain` | 前端最后一次填写的领域（默认复用） |

## 配置

全部参数集中在 `config.yaml`：模型名、路径、阈值、top-k、温度、重试、热键、设备（cuda/cpu）等，均无硬编码。

- `kb.enabled` —— 向量库挂载开关（默认 `false`）
- `word.term_mode` —— 字词查询默认模式：`exact` / `exact_vector`
- `chunking: trigger/max/min/unit` —— 纯文本分块阈值（810/800/100/500）
- `chunking: target/hard_max/code_translate` —— Markdown 装箱目标 650、代码硬切阈值 3200、代码块 none=不翻译
- `files: max_upload_mb / output_dir` —— 上传上限与译文输出目录

## 分块算法

统一计数口径 `count_units`：中文按字符、英文按单词、混排相加，忽略空白标点。

**纯文本**（`chunker.py`，文段翻译通用）：≤ trigger 不分块；按行打包 ≤ max；行组超限按句号均匀切（递归 + 无句号硬切兜底）；小块合并（孤立放行）；按 `sep_after` 逐字符还原排版。

**Markdown**（`md_chunker.py`）：结构感知管道 R1–R8，见上文；要点：标题优先于空行、切点排除 inline 结构、跨块结构补全（列表前缀/表头/代码围栏）、`reconstruct == source` 逐字节不变式。

**DOCX**（`docx_pipe.py`）：段落为原子单位装箱；提示词强制输出行数 = 段落数，不匹配时自动逐段重试；写回保留段落样式，图片/形状/域完整跳过。

单元测试（53 个用例：纯文本分块边界、Markdown 各规则的还原不变式、词典解析 / 渲染 / 前缀建议、
索引缓存生命周期（只构建一次、词典变更与损坏自动重建、只读副本与不可写目录回退、并发首次加载）、向量检索契约）：

```bash
uv run pytest tests/ -v
```

## 异常与降级

- Ollama 未启动/模型未拉取：`/api/health` 与"模型管理"卡片给出明确提示；`ollama pull` 失败保留日志与退出码。
- 字词兜底查询使用段落模型（`para_model`，gemma3:1b 等独立字词模型配置已移除）。
- 大模型调用失败自动重试（次数/退避可配），仍失败则该块返回 `原文 + [翻译失败]` 标记，不整体崩溃。
- 字词查询：`exact` 模式词典未收录即返回"未收录"；`exact_vector` 模式规则未命中 → 向量 top-k 兜底（未挂载向量库时为空）→ 模型通用查询兜底。
- DOCX 逐组翻译行数不匹配时逐段重试，仍失败保留原文段落；单组异常只降级该组。
- Markdown 译后校验（行数/围栏成对/表格列数）只产生警告并随响应返回前端展示，不中断翻译。
- 空输入/纯空白：API 400；日志分级，检索/翻译/分块关键链路可追踪。
