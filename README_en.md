# Local Translation Tool  
**Desktop Client Solution**: Electron client + FastAPI backend packaged with PyInstaller. Features **rule-based dictionary parsing** (ECDICT / CC-CEDICT, no LLM rewriting), **optional-mounted vector libraries** (disabled by default), **Markdown / DOCX document translation**, and **Alt+D word-selection translation** (selection-hook).  

## Feature Overview  
| Function | Description |
| --- | --- |
| Chinese-English Translation | Complete pipeline: word-level rule dictionary lookup + block-level segment translation + domain-specific prefix injection |
| Word Dictionary | Independent panel: Chinese jieba-style segmentation, English word splitting for parallel queries; only rendering necessary fields (word/phonetic/pinyin/part of speech/meaning/grammatical form); **two modes**: `Exact match` (no match found) / `Exact + vector fallback` (requires mounted vector library)** |
| Other Language Translations | Only segment-level translation, language names replaced by front-end input; same rules for segments |
| Document Translation | Batch upload `.md` / `.txt` / `.docx` (or local path): Markdown processed via structured segmentation pipeline (R1–R8), DOCX translated per paragraph; translations saved to disk (`outputs/`, local path next to source file); front-end pop-up shows save path |
| Word-Selection Translation | Electron client: Select text and press `Alt + D` to open a mini-translation window (translations copied to clipboard); native accessibility API based on selection-hook, passive mode with zero polling |
| Vector Library Switching | One-click manual mounting/unmounting of vector libraries at the page header (memory-saving): Uninstallation releases Chroma client and embedding model caches instantly |
| Model Management | Front-end "Ollama Model Management" card: View installed/required models, `ollama pull` for download with progress updates; Model directory can be customized via environment variable `OLLAMA_MODELS` |


## Overall Architecture
```  
┌────────────────────────── Electron Client ──────────────────────────┐  
│ main.js (Main Process)                                                    │  
│    ├─ spawn translator-backend.exe --port 0   （Only manages its own backend child process）│  
│    ├─ Parses stdout: TRANSLATOR_PORT / "Uvicorn running on"            │  
│    ├─ Main window → http://127.0.0.1:<port>/     （Backend hosts the frontend, with CORS-free access for the same origin）│  
│    ├─ selection-hook (Passive mode) + Alt+D → Selects selected text                    │  
│    └─ Popup window → IPC → Main Process sends /api/translate (file:// without CORS issues)│  
└─────────────────────────────────────────────────────────────────────┐  
                              ▲ HTTP 127.0.0.1 (Not open to local networks)  
┌────────────────────── PyInstaller Backend ─────────────────────────────┐  
│ backend/run.py (Object-based uvicorn, string-based startup is disabled)                   │  
│    ├─ /api/translate     Chinese-English translation / Any language / Words (Rule-based dictionary, dual mode)     │  
│    ├─ /api/dict/lookup  Parallel dictionary lookups for multiple words                                │  
│    ├─ /api/translate/file  Batch file translations (Saved to disk)                   │  
│    ├─ /api/ollama/*     Model list / Fetching / Progress                         │  
│    └─ Static hosting frontend/dist (Available)                                │  
Ollama: System-level service, not packaged and does not exit with the application                               │  
└─────────────────────────────────────────────────────────────┐  
```

### Chinese-English Translation (Words, rule-based parsing, no LLM rewriting)
```  
Input ──► Multi-word extraction (Chinese jieba / English tokenization)  
     ──► Exact match with the rule dictionary ──► Rendered entries returned directly  
     └─► exact mode: Nothing means nothing (No vector or model checks)  
         exact_vector mode: Top-k vectors as a basis (Requires kb.enabled=true)  
                          └─► No results found ──► General dictionary lookup for fallback  
```

### Markdown Documentation (R1–R8)
```  
Full text ≤ Trigger ──► Direct translation of individual blocks  
     └─► R2: Hierarchical division by title (H1→H6 top-down greedy approach, titles attributed to subsequent content)  
         R3: Empty line block boundaries for packing (Cumulative > target breaks occur at block boundaries)  
         R4: Balanced cut points (End of sentence → Sub-sentence → Character hard cuts; Excludes inline code/URLs/HTML/Math expressions/escaped characters;  
             List prioritizes item-based division, tables by row, code > hard_max before cutting)  
         R5: Small block merging (Titles must merge with subsequent blocks; Orphan blocks are left unmerged)  
     ──► Block-by-block translation (Code blocks remain unchanged; Can be concurrently assembled in strict order based on index)  
     ──► R7: Byte-by-byte restoration using the original separator; Post-translation checks for line count/围栏/table columns with warnings  
```

Internal assertion at the cutting stage: `reconstruct(chunks) == source` holds true byte by byte.  

### DOCX Documentation
```  
python-docx Reads (Main text + Table cells + sdt content controls, in document order)  
     ──► Paragraph grouping (Groups ≤ MAX; Reuses long paragraphs for R4 end-of-sentence balancing, then reassembled post-translation)  
     ──► Group-by-group translation (Forced consistent line length with hint words; Automatically retries if mismatches; Downgrades only the affected group in case of errors)  
     ──► Writes back to a new document: Preserves paragraph styles and first run character format  
         (Runs containing images/ shapes/ domains are skipped; Pure image paragraphs remain unchanged, images and objects are fully preserved)  
     ──► xxx_translated.docx (Saved to outputs/ or next to the source file)  
```


## Environment Preparation
1. **Python 3.10+ and uv**
2. **Ollama**: <https://ollama.com> Install it, then pull two models (you can also download them by clicking on "Models" in the client):
   ```bash
   ollama pull demonbyron/HY-MT1.5-1.8B:latest
   ollama serve   # Keep running (system-level service, does not exit with this application)
   ```
   The model directory can be pointed to a custom location using the environment variable `OLLAMA_MODELS`.
3. **Dependency Installation** (in the project root directory):
   ```bash
   uv sync
   ```
   The default dependencies only include necessary items for running (fastapi/uvicorn/jieba/python-docx, etc.).
   `chromadb`, `sentence_transformers`, and `torch` are **optional dependencies** (vector libraries are disabled by default).
   When using vector libraries: `uv pip install chromadb sentence_transformers`.
4. **Dictionaries**: `backend/data/cedict_ts.u8` (Chinese to English), `backend/data/ecdict.csv` (English to Chinese).
   The first run parses both dictionaries into the SQLite index database `backend/data/cache/dict_index.sqlite` (about 8 seconds, only once).
   Subsequent starts open directly (in milliseconds), **no re-building required**. The 40,000 Chinese entries in jieba's vocabulary are also stored in the database during construction.
   - Automatic invalidation: When the dictionary file content changes (content fingerprint does not match) or the index format version increases, it is automatically rebuilt the next time; deleting the file can also force a rebuild.
   - Caching and path/timestamps do not matter: It remains valid even after reinstalling or changing directories.
   - Manual pre-building/forced rebuilding is possible: `uv run python backend/scripts/build_dict_index.py [--force]`.
5. **Vector Libraries** (optional, disabled by default)
   - **Manual switching of vector libraries**: The button "Vector Libraries: Disabled/Mounted" in the top right corner of the main interface allows mounting/unmounting (effective during runtime, no restart required). Unmounting immediately releases Chroma client cache and embedded model cache (memory-saving); the button is disabled if chromadb is not installed, and instructions for installation are provided.
   - Initial state: `config.yaml -> kb.enabled` (default `false`). The page header switch can be used to override this setting after startup (runtime status takes precedence over configuration).
   - When disabled:
     - Word queries only use the regular dictionary (`exact` mode "nothing found if not found");
     - Health checks skip Chroma/embedded models, no prompt for building knowledge bases;
     - The backend does not load chromadb/torch at all (corresponding dependencies may not be installed).
   - Preparation before mounting (once only):
   ```bash
   uv pip install chromadb sentence_transformers
   # Place the embedded model in config.yaml -> paths.bge_model (default: backend/models/bge-small-zh)
   uv run python backend/scripts/build_kb.py            # Incremental build (idempotent)
   ```
   - Word queries use `exact + vector fallback` mode: First, the regular dictionary is used; if not found, the vector top-k results are used. If neither provides a result, the model is used.
6. **Development Mode Startup**
   ```bash
   # 1. Backend (object-based uvicorn startup, no string form)
   uv run python backend/run.py --port 8000
   #    --port 0 indicates a dynamic port (for Electron client scenario)
    
   # 2. Frontend (open another terminal, use Vite development server to proxy /api to 8000)
   cd frontend && npm install && npm run dev    # http://localhost:5173
   # Or directly host build products by the backend: first npm run build, then access http://127.0.0.1:8000
    
   # 3. Electron client (open another terminal; automatically revert to uv run source code startup if no backend is found)
   cd client && npm install && npm start
   ```
7. **Health Check**: `GET /api/health` (top status bar of the frontend) to check Ollama accessibility and models. Additional checks for Chroma/embedded models are added when vector libraries are mounted.


## Client and Packaging
### 1. Packaging the Backend (PyInstaller)
```bat
packaging\build_backend.bat
```
Product: `backend-dist\translator-backend\` (one-dir, including `data\` dictionary, `frontend\dist\` frontend, and `config.yaml`).
- The entry point `backend/run.py` passes the **app object** to `uvicorn.Config` (a string form will report *Error loading ASGI app* after packaging).
- All file reads are done through `backend/app/paths.py`'s `resource_path()` (from the exe directory → `_MEIPASS` → project root).
- The startup output `TRANSLATOR_PORT=<port>` and `Uvicorn running on ...` are used by Electron for parsing.
- It only listens on `127.0.0.1`; heavy dependencies like torch/chromadb are deliberately excluded (vector libraries are disabled by default).
- **Dictionary index library is included with the package**: The packaging script first executes `backend/scripts/build_dict_index.py --force`. The product `data\cache\dict_index.sqlite` is included in the installation package. Clients can start **for the first time without building**. During runtime, the index library is used in the following order:
  1. `data\cache\dict_index.sqlite` next to the exe (can be written; rebuilt locally after dictionary updates).
  2. If the installation directory cannot be written (e.g., Program Files), use `%LOCALAPPDATA%\local-translator\cache\`.
  3. If no valid cache exists above, read the built-in read-only copy `_internal\data\cache\dict_index.sqlite`.
  4. Build a new one if none of the above are available (about 8 seconds).
### 2. Packaging the Client (Electron)
```bash
cd client
npm install
npm run dist        # electron-builder → client/release/*.exe (NSIS installation package)
```
- `main.js` spawns the backend exe (`--port 0`) in `app.whenReady()`, and loads the main window after confirming the port from stdout.
- Ports are transmitted via IPC. The popup rendering process does not send HTTP requests directly (handled by the main process to avoid CORS issues with `file://`).
- `webSecurity` is kept enabled by default. The backend only listens on `127.0.0.1`, and the CORS whitelist includes only Vite development ports.
- When exiting, only kill the backend process it spawned; **never kill Ollama** (a system-level service that may be shared with other applications).
### 3. Word Translation (Alt+D)
- It relies on `selection-hook` (precompiled binary, no compilation required): In passive mode, pressing `Alt+D` actively calls `getCurrentSelection()` to get the selected text.
- The popup appears as the mouse moves; it retracts automatically if out of focus. The translation is automatically copied to the clipboard, which can be directly pasted using Ctrl+V.
- Programs that do not support accessibility APIs will use the clipboard as a fallback (built-in in the library).
## API
| Interface | Description |
| --- | --- |
| `POST /api/translate` | Input parameters: `{text, domain, direction?, src_lang?, dst_lang?, term_mode?}`. `term_mode`: `exact` (default)/`exact_vector`. Return value: `{result, direction, chunks, terms, warnings}` |
| `POST /api/dict/lookup` | Word dictionary query: Input parameters: `{text, term_mode?}`. Multiple words are queried in parallel. Return value: `{rendered, terms, entries}`. If the `exact` mode fails, an empty result is returned; if `exact_vector` fails, a vector-based approximation is returned |
| `POST /api/translate/file` | Batch file translation: Upload mode requires multipart and one or more `files` (translations stored in `files.output_dir`), or use `local_paths` to specify local paths (translations stored next to the source files). Return value: `{results: [{filename, status, saved_as, chunks, warnings, detail}]}`. Failure of a single file does not affect others |
| `GET /api/ollama/models` | List of installed models plus their installation status |
| `POST /api/ollama/pull` | Input parameter: `{model}`. The backend executes `ollama pull`. Repeated requests will return 409 |
| `GET /api/ollama/pull-status` | Progress check: `{running, model, log, error}` |
| `GET /api/kb/status` | Status of the vector library: `{enabled, chromadb_installed, collections}` |
| `POST /api/kb/toggle` | Input parameter: `{enabled}`. Mount/unmount the vector library during runtime (uninstalling releases cache); returns 400 if chromadb is not installed |
| `GET /api/health` | Status of Ollama; additional checks for Chroma/bge when the vector library is mounted. Return value: `vector_enabled` |
| `GET /api/state/domain` | The last domain filled in by the frontend (default reuse) |


## Configuration  
All parameters are located in `config.yaml`: model name, path, thresholds, top-k, temperature, retries, hotkeys, device (cuda/cpu), etc. None of these parameters are hard-coded.  
- `kb.enabled` — Switch for vector library mounting (default: `false`).  
- `word.term_mode` — Default mode for word queries: `exact` / `exact_vector`.  
- `chunking: trigger/max/min/unit` — Threshold for plain text chunking (810/800/100/500).  
- `chunking: target/hard_max/code_translate` — Markdown packing target 650, code hard cut-off threshold 3200; no translation for code blocks.  
- `files: max Upload_mb / output_dir` — Maximum upload size and output directory.  

## Chunking Algorithm  
A unified counting unit: For Chinese text, it counts by characters; for English text, it counts by words. Mixed texts are added together, ignoring spaces and punctuation.  
**Plain Text** (`chunker.py`): No chunking below `trigger`; packed by lines up to `max`. If the line group exceeds the limit, it is evenly divided by periods (recursive processing with hard cut-off for periods); isolated chunks are allowed to pass through; layout is restored character by `sep_after`.  
**Markdown** (`md_chunker.py`): The pipeline recognizes structures R1–R8. Key points: Headers take precedence over blank lines; inline structures are excluded from cuts; cross-block structures are filled in (list prefixes/table headers/code fences); `reconstruct == source` ensures byte consistency.  
**DOCX** (`docx_pipe.py`): Paragraphs are packed as atomic units; hint words force output line count to match paragraph numbers. If mismatched, it retries segment by segment; the written back retains paragraph styles, with images/ shapes/domains skipped completely.  
Unit tests (53 cases): Plain text chunking boundaries, restoration of Markdown rules, dictionary parsing/rendering/prefix suggestions. Index cache lifecycle: Only built once; dictionaries are automatically rebuilt if changed or damaged; read-only copies and non-writable directories are backed up; concurrent initial loading. Vector retrieval contracts:  
```bash  
uv run pytest tests/ -v  
```
## Exceptions and Downgrading  
- Ollama not started/model not pulled: Clear hints provided via `/api/health` and "Model Management" card; logs and exit codes retained for `ollama pull` failures.  
- Word queries using paragraph models (`para_model`, independent word models like gemma3:1b have been removed).  
- Large model calls retry automatically (with configurable retries/backoff); if still failed, the block returns a marker of `"Original + [Translation Failed]"` without crashing the entire system.  
- Word queries: If the `exact` mode dictionary does not contain a word, it returns "Not Found"; if the `exact_vector` mode rule is not matched → vector top-k fallback (empty if no vector library mounted) → general model fallback.  
- DOCX retries segment by segment when translation line numbers don’t match; if still failed, the original paragraph is retained.  
- Markdown post-translation validation (number of lines/paired fences/list column count) only generates warnings and returns them to the frontend for display without interrupting translation.  
- Empty input/blank text: API 400 error; logs are categorized; retrieval/translation/chunking key links are traceable.
