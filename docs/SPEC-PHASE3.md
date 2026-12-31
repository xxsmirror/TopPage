# TopPage 三期（信息检索与提纯引擎）规格书

## 1. 架构定位与防臃肿红线
- 三期所有逻辑收敛在 `backend/plugins/`（`doc_indexer.py`、`web_search.py`）与 `backend/routers/knowledge.py`，继续复用 `toppage.db` 与 `backend/llm_client.py`。
- **绝不污染工作台搜索**：本地文档和调研报告的体量远大于项目台账，必须在搜索层做**结果去重与分组/范围切换**，防止单份 100 页 PDF 的命中切片把核心项目淹没。
- **零重依赖与超时防死**：网页正文抽取统一使用轻量 `trafilatura`（单页强制超时 3 秒，遇 Cloudflare/登录墙自动降级回退使用搜索摘要，绝不引入无头浏览器）。
- **无 Key 优雅降级**：若 `llm.pools.fast_text` 未配置有效 API Key，联网搜索与多网页对比仍可完成抓取、清洗与落盘，返回干净的原始提纯结果并提示待配置 Key。

---

## 2. 新增数据模型（`backend/db.py`）

```sql
-- 1. 知识文档总表（统一托管：本地白名单文档 + 联网调研报告 + 网页对比表）
CREATE TABLE IF NOT EXISTS knowledge_docs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_type        TEXT NOT NULL
                    CHECK (doc_type IN ('local_doc', 'web_report', 'web_compare')),
    title           TEXT NOT NULL,
    path            TEXT NOT NULL UNIQUE,           -- 本地绝对路径（报告存 data/reports/*.md）
    source_meta     TEXT NOT NULL DEFAULT '{}',     -- JSON：来源 URL、频道、标签等
    mtime           REAL NOT NULL DEFAULT 0,
    file_size       INTEGER NOT NULL DEFAULT 0,
    chunk_count     INTEGER NOT NULL DEFAULT 0,
    updated_at      TEXT NOT NULL
);

-- 2. 文档分块表（精确定位到 PDF 页码或文本段落）
CREATE TABLE IF NOT EXISTS doc_chunks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id          INTEGER NOT NULL REFERENCES knowledge_docs(id) ON DELETE CASCADE,
    chunk_index     INTEGER NOT NULL,
    locator         TEXT NOT NULL DEFAULT '',       -- 如 "P.12" 或 "段 3"
    content         TEXT NOT NULL
);
```

- **FTS5 同步规则**：每个 `doc_chunks` 写入 `search_fts`（`entity_type = 'doc_chunk'`，`entity_id = chunk.id`，`title = doc.title`，`body = chunk.content`）。删除或重扫 `knowledge_docs` 前，必须先查出其关联的 `doc_chunks.id` 并逐条执行 `delete_fts`，严防幽灵索引。
- **主搜索防淹没规则（`GET /api/search`）**：
  - 新增可选参数 `scope=all|workspace|knowledge`（默认 `all`）。
  - 返回 `doc_chunk` 命中时，按 `doc_id` 去重（每篇文档最多展示最相关的 1 条命中片段 + `locator` 定位标），避免单份长文档霸屏。

---

## 3. 新增配置段（追加至 `config.yaml`）

```yaml
knowledge:
  enabled: true
  local_roots: []                  # 用户配置的本地资料白名单目录，如 ["D:/Docs", "E:/Books"]
  allowed_exts: [".md", ".txt", ".pdf", ".docx"]
  ignore_dirs: [".git", "node_modules", "__pycache__", ".venv", "dist", "build"]
  max_file_size_mb: 20
  chunk_size: 1200                 # 纯文本/Word 分块字符数
  reports_dir: "data/reports"      # 联网调研与网页对比自动落盘目录

web_search:
  enabled: true
  provider: "tavily"               # searxng | tavily | serper | brave
  endpoint: ""                     # searxng 时填如 "[http://127.0.0.1:8080/search](http://127.0.0.1:8080/search)"
  api_key: "${TOPPAGE_SEARCH_KEY}" # searxng 可留空
  proxy: ""                        # 可选代理，留空回退读取 llm.proxy
  fetch_timeout_s: 3.0             # 单网页正文抓取硬超时
  max_fetch_pages: 5               # 深度模式最多并行抓取页数
  # 预设信源频道（治理 SEO 垃圾与跨语言检索）
  channels:
    default:
      label: "通用过滤"
      rewrite_en: false
      include_domains: []
      exclude_domains: ["csdn.net", "baijiahao.baidu.com", "360doc.com"]
    tech:
      label: "技术排错"
      rewrite_en: true
      include_domains: ["github.com", "stackoverflow.com", "reddit.com", "docs.python.org"]
      exclude_domains: []
    deep_read:
      label: "深度资料"
      rewrite_en: true
      include_domains: ["arxiv.org", "en.wikipedia.org", "plato.stanford.edu", "ourworldindata.org"]
      exclude_domains: []
```

---

## 4. 三期原子切片计划

### Slice 7：本地文档内容级深搜（纯本地、零 API，优先执行）
- **后端（`backend/plugins/doc_indexer.py` + `backend/routers/knowledge.py`）**：
  1. 格式路由抽取器：`.md`/`.txt`（UTF-8/GBK 容错读取 + 按 `chunk_size` 切块）、`.pdf`（`pymupdf` 逐页抽取，`locator="P.{page}"`）、`.docx`（`python-docx` 抽段落与表格文本）。
  2. 增量扫描器：对比 `mtime` 与 `file_size`，未变更文件毫秒级跳过；超 `max_file_size_mb` 跳过并记日志；磁盘已删除文件自动清理 `knowledge_docs`、`doc_chunks` 及对应 `search_fts`。
  3. REST API：
     - `POST /api/knowledge/scan` -> 执行白名单目录增量扫描，返回新增/更新/跳过/清理统计与耗时。
     - `GET /api/knowledge/docs?doc_type=&limit=50` -> 列出已入库文档与调研报告。
     - `POST /api/knowledge/open/{doc_id}` -> 调用 Windows `os.startfile` 直接用系统默认程序打开原文件（或在资源管理器定位）。
     - `DELETE /api/knowledge/docs/{doc_id}` -> 从索引移除（仅删数据库索引，**绝不删用户原磁盘文件**；仅 `web_report`/`web_compare` 可选删报告文件）。
- **前端轻量接入（保持单屏无外层滚动条）**：
  1. 顶部搜索框下拉新增 `知识库` 徽标与页码/段落标签（如 `P.12`），支持点击直接「打开文件」。
  2. 在右侧抽屉新增 **「知识库」** Tab：展示已索引文档列表、类型筛选（本地文档 / 调研报告）、一键「扫描本地文档」按钮与移除索引按钮。
- **验收标准**：
  - `pytest` 覆盖：生成临时 `.txt` / `.md` / `.pdf` / `.docx` 样本，验证首次抽取与页码定位、二次扫描 `mtime` 跳过、按 `doc_id` 去重的 FTS5 与短词 `LIKE` 搜索、以及删文件后同步清干净 `search_fts`。
  - `npm run build` 零报错。

---

### Slice 8：定制 AI 联网搜索（双模式 + 跨语言 + 信源频道 + 自动沉淀）
- **后端（`backend/plugins/web_search.py` + `backend/routers/knowledge.py`）**：
  1. 多检索源适配器：统一实现 `searxng` / `tavily` / `serper` / `brave` 检索返回标准结构 `[{title, url, snippet, domain}]`，自动应用频道的 `include_domains` / `exclude_domains` 过滤。
  2. 跨语言改写：当频道 `rewrite_en=true` 且配置了 `fast_text` 池时，将中文提问改写为 1~2 条地道英文检索词并保留原始意图。
  3. **双模式执行**：
     - `fast`（极速模式）：仅基于标题 + 摘要调用 `llm_client` 的 `fast_text` 池生成带 `[1][2]` 角标的精炼回答。
     - `deep`（深度模式）：使用 `asyncio` 并发抓取前 `max_fetch_pages` 个网页，单页超时 `fetch_timeout_s` 秒，用 `trafilatura` 抽取干净正文（抓取失败自动回退该页摘要），综合输出带完整参考链接的结构化 Markdown 报告。
     - 无 Key 降级：若未配 LLM Key，跳过综合步骤直接返回清洗后的来源列表与正文摘录，标记 `degraded_no_llm: true`。
  4. **一键沉淀入库**：`POST /api/knowledge/save-report` 将调研结果保存为 `data/reports/YYYY-MM-DD_<slug>.md`，自动写入 `knowledge_docs`（`doc_type='web_report'`）并索引进 `search_fts`（同时支持前端一键转存并钉在桌面）。
  5. 核心 API：`POST /api/web/search`（请求体 `{"query", "mode": "fast"|"deep", "channel": "default"|"tech"|"deep_read", "auto_save": bool}`）与 `GET /api/web/channels`。
- **前端轻量接入**：
  - 在顶部工具栏增加「联网搜索」抽屉/弹层入口（保持主屏 3 槽位绝对克制）：输入问题、切换频道（通用过滤 / 技术排错 / 深度资料）与模式（极速 / 深度），展示带可点击引用链接的结果与「存入知识库」「钉在桌面」按钮。
- **验收标准**：
  - `pytest`（全 mock `httpx`）：验证频道域名黑白名单过滤、`trafilatura` 超时自动降级用摘要、`fast`/`deep` 双模式与无 Key 降级、以及报告自动落盘 `.md` 后可被 `GET /api/search` 立刻搜出。

---

### Slice 9：多网页横向提纯对比 + 桌面日常化收尾
- **多网页横向对比（`backend/plugins/web_search.py`）**：
  - `POST /api/web/compare`：接收 2~5 个 URL 及可选关注维度（如“核心参数与优缺点”），并行 `trafilatura` 抽取正文，调 `fast_text` 输出标准 Markdown 横向对比表与关键分歧点；支持一键存入知识库或钉成桌面悬浮条（无 Key 时返回各页提纯摘要便于手动对照）。
  - 在「联网搜索」弹层内增加一个 `多页对比` Tab，贴入多行 URL 即可触发。
- **日常化收尾（单实例锁 + 无黑框静默启动）**：
  - `backend/desktop.py` 启动前使用 Windows 原生互斥锁（`ctypes.windll.kernel32.CreateMutexW`）检测单实例：若 TopPage 已在运行，直接向已有实例发本地唤醒请求并退出新进程，彻底杜绝重复启动撞 `18420` 端口。
  - 根目录提供 `start_silent.vbs`（调用 `TopPage` 环境的 `pythonw.exe` 静默启动 `run_toppage.py`，全程无黑框）与简要开机自启说明。
- **验收标准**：
  - `pytest` 覆盖多 URL 并行抽取、单页失败容错、对比结果落盘入库与单实例锁逻辑。
  - 实测：双击 `start_silent.vbs` 无黑框静默启动缩进托盘，再次双击直接唤醒已有主窗而非报错。