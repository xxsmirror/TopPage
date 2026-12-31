# TopPage Handoff（v3.0）

## 当前状态

- 版本：**v3.0**（一期核心底座 + 二期插件扩展 + 三期信息检索与提纯引擎 + 收官 Polish Slice）
- 数据库表结构与已有核心 API 契约保持稳定，Polishing 未改动底层表结构。
- 最近验收：`pytest` 全量通过（含 `/api/sync` 与短词检索知识库用例），`npm run build` 零报错。

## 已完成能力

1. **核心底座**：3 槽位硬约束、项目 / Conda 扫描、统一 FTS5 搜索、随手便签与悬浮置顶窗、`.txt` 导入、冷库抽屉。
2. **插件层**：剪贴板历史与规则清洗、截图识别（4 模式）、语音洗稿（3 风格）、统一模型池客户端。
3. **三期能力**：本地文档知识库增量索引（`.md` / `.txt` / `.pdf` / `.docx`）、AI 联网搜索（频道 + 双模式 + 跨语言 + 无 Key 降级）、多网页横向对比、报告保存知识库。
4. **日常化收尾**：单实例互斥锁与唤醒、`start_silent.vbs` 无黑框静默启动、统一 `POST /api/sync`（启动后台静默同步一次 + 顶栏单一「同步」按钮）、管理抽屉 4 Tab 收敛、短词 `LIKE` 检索覆盖知识库并按 `doc_id` 去重。

## 关键文件

- 后端入口与统一同步：`backend/app.py`（`run_sync`、`POST /api/sync`、启动后台同步线程）
- 数据库：`backend/db.py`（WAL + FTS5 trigram，表结构未变）
- 扫描与索引：`backend/scanner.py`、`backend/plugins/doc_indexer.py`
- 搜索：`backend/routers/search.py`（FTS + 1~2 字 `LIKE` 兜底 + `doc_chunk` 按文档去重）
- 联网搜索 / 对比：`backend/plugins/web_search.py`、`backend/routers/knowledge.py`
- 桌面壳：`backend/desktop.py`、`run_toppage.py`、`start_silent.vbs`、`start_toppage.vbs`
- 前端主屏：`frontend/src/components/MainView.tsx`
- 管理抽屉：`frontend/src/components/ColdDrawer.tsx`（冷库项目 / Conda 雷达 / 知识库文档 / 输入管道设置）
- 便签与剪贴板：`frontend/src/components/DraftsPanel.tsx`、`TxtImportZone.tsx`、`ClipboardDrawer.tsx`
- 联网搜索弹层：`frontend/src/components/WebSearchModal.tsx`

## 启动与开机自启

- 前台运行：`conda activate TopPage && python run_toppage.py`
- 静默启动：双击 `start_silent.vbs`（`pythonw.exe run_toppage.py --minimized`，无黑框缩进托盘）
- 开机自启：`Win + R` → `shell:startup`，将 `start_silent.vbs` 快捷方式放入启动文件夹
- 唤醒已有实例：双击 `start_toppage.vbs`（或再次运行 `start_silent.vbs`），单实例锁会唤醒主窗口并退出新进程
- 注意：`start_silent.vbs` 与 `start_toppage.vbs` 中的 `pythonw` 路径固定为 `TopPage` 环境，迁移环境时需同步修改

## 配置与运维要点

- 所有目录、黑名单、端口、热键、知识库目录与模型池均从 `config.yaml` 读取，热读取生效。
- 顶栏仅保留：TopPage 标识 + 统一搜索框 + 「同步」「联网搜索」「管理抽屉」三个按钮。
- 所有低频配置与列表收进右侧「管理抽屉」4 个 Tab；`.txt` 导入固定在底部「随手便签」区标题栏右侧。
- 孤儿 Conda 环境只提供复制卸载命令，绝不自动删除；知识库移除索引不删原文件。
- 模型 API Key 支持 `${ENV_VAR}` 引用，错误信息与状态接口不泄露密钥。

## 验收命令

```powershell
conda run -n TopPage python -m pytest -q
cd frontend
npm run build
```

## 后续注意

- 新增功能继续保持“顶栏 3 按钮 + 管理抽屉 4 Tab”的信息架构，避免多模块拼装感回归。
- 新增配置项统一放入 `config.yaml`，新增功能补充单元测试，保持全量 `pytest` 与 `npm run build` 零报错。
