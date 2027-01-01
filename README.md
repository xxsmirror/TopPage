# TopPage v3.0

TopPage 是 Windows 本地个人中控台，遵循“前台 3 槽位 + 后台隐形冷库”的工作记忆模型：前台永远只保留最多 3 个活跃项目，其余项目、Conda 环境、知识库文档与输入管道统一收进右侧「管理抽屉」，通过统一搜索与一键同步按需拉起。

## 核心功能（v3.0 完整版）

- **3 槽位工作台**：SQLite 数据库级硬约束最多 3 个前台项目；推入第 4 个时支持替换指定槽位或合并为子动作，支持项目进度锚点与项目便签。
- **冷库与 Conda 雷达**：自动发现本地项目目录与 Conda 环境；支持一键打开终端（自动激活环境）、VS Code、启动命令；孤儿环境仅提供复制卸载命令，绝不自动删除。
- **统一搜索**：SQLite FTS5 `trigram` 检索项目 / 便签 / Conda / 剪贴板 / 知识库文档；1~2 字短词自动降级 `LIKE` 兜底，知识库命中按文档去重并显示页码 / 段落定位。
- **随手便签与剪贴板**：粘贴即自动保存、可钉为桌面悬浮便签；底部便签区支持 `.txt` 批量导入与拖拽；剪贴板历史自动记录并支持规则清洗与一键清洗粘贴。
- **本地知识库**：对 `config.yaml` 中白名单目录做增量扫描（按 `mtime` 毫秒级跳过未变更文件），支持 `.md` / `.txt` / `.pdf` / `.docx`，可按系统默认程序打开原文件，移除索引时保留磁盘原文件。
- **AI 联网搜索与多页对比**：支持多信源频道、极速 / 深度双模式与跨语言检索；2~5 个网页并行抓取对比；未配置模型密钥时自动降级返回摘录；结果可一键保存到知识库或钉在桌面。
- **输入管道**：框选截图识别（自动 / 纯文字 / 表格 / 中文解释）与语音洗稿（去口水词 / 地道英文 / 要点整理）。
- **统一同步**：`POST /api/sync` 一次完成项目 / Conda 扫描与知识库增量扫描；TopPage 启动就绪后会在后台静默同步一次，顶栏仅保留一个「同步」按钮用于手动刷新。
- **桌面壳与单实例**：`pywebview`（Edge WebView2）+ `pystray` 系统托盘 + 全局热键；Windows 原生互斥锁防止重复启动，再次启动会唤醒已有主窗口。

## 安装与启动

```powershell
# 1. 创建并激活 Conda 环境（Python 3.11）
conda create -n TopPage python=3.11 -y
conda activate TopPage

# 2. 安装后端运行依赖
pip install -r requirements.txt

# 3. 安装前端依赖并构建（首次或修改 frontend/ 后执行）
cd frontend
npm install
npm run build
cd ..

# 4. 启动 TopPage（桌面壳 + 本地服务 127.0.0.1:18420）
python run_toppage.py
```

也可以直接双击根目录的 `start_toppage.vbs`（无黑框启动并显示主窗口）。

前端构建（修改 `frontend/` 后执行）：

```powershell
cd frontend
npm run build
```

FastAPI 会自动托管 `frontend/dist`。

## Windows 开机自启（无黑框静默托盘）

1. 按 `Win + R`，输入 `shell:startup` 回车，打开当前用户的启动文件夹。
2. 右键 `start_silent.vbs` →「创建快捷方式」，把快捷方式拖入启动文件夹。
3. 之后开机将调用 `pythonw.exe` 静默启动 `run_toppage.py --minimized`，全程无黑框并直接缩进系统托盘。
4. 再次双击 `start_toppage.vbs` 或 `start_silent.vbs` 会唤醒已有主窗口，不会重复占用 `18420` 端口。

> `start_silent.vbs` / `start_toppage.vbs` 中已固定指向 `TopPage` 环境的 `pythonw.exe`；如迁移环境路径，请同步修改脚本中的 `pythonw` 变量。

## 全局热键与入口

| 功能 | 默认入口 |
| --- | --- |
| 显示 / 隐藏主窗口 | `Alt + Q`（备用 `Ctrl + Alt + Q`） |
| 剪贴板清洗并粘贴 | `Alt + Shift + V` |
| 框选截图识别 | `Alt + Shift + S` |
| 语音输入 | `Alt + R`（按住说话 / 松开结束） |
| 系统托盘 | 显示隐藏主窗、截图识别与模式、语音输入与风格、退出 |

## 配置说明（`config.yaml`）

所有扫描目录、忽略黑名单、端口、快捷键、知识库目录与模型池均在 `config.yaml` 中配置，支持热读取（修改后无需重启，点击顶栏「同步」即可生效）：

- `scanner`：项目扫描根目录、忽略目录、索引文件名。
- `knowledge`：本地资料白名单目录 `local_roots`、支持格式、分块大小、报告目录。
- `web_search`：检索服务商、频道黑白名单、抓取超时与页数。
- `llm`：`fast_text` / `vision` / `stt` 模型池，`api_key` 支持 `${ENV_VAR}` 环境变量引用。
- `clipboard` / `screenshot` / `voice` / `desktop` / `launcher`：插件开关、热键、窗口尺寸与启动器命令。

## 验收命令

```powershell
# 后端全量测试
conda run -n TopPage python -m pytest -q

# 前端类型检查与生产构建
cd frontend
npm run build
```
