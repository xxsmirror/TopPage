# TopPage — Agent 协作与工程红线

## 1. 项目定位
TopPage 是 Windows 本地个人中控台，核心设计哲学是**顺应人类工作记忆上限**：
- **前台工作记忆区**：硬约束永远不超过 3 个活跃槽位（Slot 1 / 2 / 3）。
- **后台隐形冷库**：承接所有长尾项目、Conda 环境与瞬时草稿，通过 SQLite FTS5 秒搜按需拉起。

## 2. 运行环境与技术栈
- **操作系统**：Windows
- **Python 环境**：Conda 环境 `TopPage`（Python 3.11）。所有后端命令必须在 `TopPage` 环境下执行。
- **后端**：FastAPI + uvicorn (`127.0.0.1:18420`) + SQLite (`WAL` 模式 + `FTS5`)。
- **桌面壳**：`pywebview`（Edge WebView2）+ `pystray`（系统托盘）+ 全局热键。
- **前端**：React + TypeScript + Vite + Tailwind CSS（位于 `frontend/`，构建产物由 FastAPI 托管）。

## 3. 绝对不可违反的工程铁律
1. **3 槽位数据库级硬约束**：前台最多 3 个 `active` 项目，必须由 SQLite 的 `CHECK` 与 `UNIQUE` 约束强制保证，禁止仅在前端隐藏。推入第 4 个项目时必须走原子置换（降级某槽或合并为子动作）。
2. **底座极轻原则**：禁止在 `TopPage` 环境中引入重型依赖（如 PyTorch、Playwright、重型中文分词库）。未来重型能力一律通过独立子进程挂载。
3. **搜索策略**：SQLite FTS5 统一使用内置 `trigram` 分词器；当查询词长度小于 3 个字符时，后端自动降级走 `LIKE` 兜底，保证中英文 1~2 字也能命中。
4. **视觉红线**：前端必须遵循 `docs/rules/frontend.md`（博朗工业哑光金属色板：画布 `#E6E8EB` / 卡片 `#F3F4F6` / 深炭黑主字 `#1C1F23` / 硬件橙 `#D9531E`），**严禁使用纯黑深色模式**。
5. **配置驱动**：扫描目录、忽略黑名单、端口、快捷键全部从 `config.yaml` 读取，严禁硬编码本机绝对路径。

## 4. 切片开发工作流（必须严格遵守）
- 每次只执行用户指定的单个 Slice，**禁止越界提前开发下一片功能**。
- 详细需求与接口契约见 `docs/SPEC.md`（一期基线）、`docs/SPEC-PHASE2.md`（二期扩展）与 `docs/SPEC-PHASE3.md`（三期扩展）。
- 每个 Slice 结束前必须跑通对应的自动化验收（`pytest` / `npm run build`），验收通过后汇报变更清单，等待用户确认并执行 Git Commit。