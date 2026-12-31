# TopPage 二期（全局输入管道）规格书

## 1. 架构定位与防臃肿边界
- 本期在 TopPage 现有底座内扩展，所有后台监听与处理逻辑收敛在 `backend/plugins/` 目录。
- **零重依赖铁律**：`TopPage` Conda 环境保持极轻。Slice 4 纯本地零新增重依赖；Slice 5 / 6 若涉及视觉/语音模型，优先走轻量 HTTP API 或由底座按需拉起独立子进程，严禁向主环境引入 PyTorch 等重型库。
- **数据隔离原则**：剪贴板高频流水独立建表（`clipboard_history`），不污染人工记录的 `notes` 表，但统一写入 `search_fts` 打通全局秒搜。

---

## 2. 新增数据模型与配置（Slice 4）

### SQLite 新增表（`backend/db.py`）
```sql
CREATE TABLE IF NOT EXISTS clipboard_history (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    content         TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    content_type    TEXT NOT NULL DEFAULT 'text'
                    CHECK (content_type IN ('text', 'url', 'json')),
    cleaned         INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);
---

---

## 5. 外部模型统一配置（供 Slice 5 / Slice 6 共用）

在 `config.yaml` 新增 `llm` 配置段（统一走标准 OpenAI 兼容 HTTP 协议，使用已有 `httpx` 发请求，不引入重型 SDK；支持本地代理网关或直连免费 API）：

```yaml
llm:
  proxy: ""                        # 全局可选代理，如 "http://127.0.0.1:7897"
  pools:
    fast_text:                     # 供 Slice 6 洗稿 & 三期极速搜索（强制低延迟、关思考）
      strategy: "round_robin"      # round_robin | fallback
      cooldown_s: 60
      strip_think_tags: true       # 出口强制剥离 <think>...</think>
      endpoints:
        - name: "free-node-1"
          base_url: "https://api.example1.com/v1"
          api_key: "${FREE_KEY_1}"
          model: "fast-model-a"
          timeout_s: 12
          extra_params:
            enable_thinking: false
        - name: "free-node-2"
          base_url: "https://api.example2.com/v1"
          api_key: "${FREE_KEY_2}"
          model: "fast-model-b"
          timeout_s: 12
          extra_params:
            reasoning_effort: "none"
        # 未来切 Mimir 时，把上面删掉，只留下面这一条即可：
        # - name: "mimir-gateway"
        #   base_url: "http://127.0.0.1:<mimir_port>/v1"
        #   api_key: "${MIMIR_KEY}"
        #   model: "fast-text-alias"
        #   timeout_s: 15
    vision:
      strategy: "fallback"
      cooldown_s: 60
      strip_think_tags: true
      endpoints:
        - name: "vision-1"
          base_url: "https://api.example.com/v1"
          api_key: "${VISION_KEY}"
          model: "vision-model"
          timeout_s: 30
          extra_params: {}
    stt:
      strategy: "fallback"
      cooldown_s: 60
      endpoints:
        - name: "stt-1"
          base_url: "https://api.example.com/v1"
          api_key: "${STT_KEY}"
          model: "whisper-large-v3-turbo"
          timeout_s: 20
```

- 统一封装 `backend/llm_client.py`：负责读取配置、解析 `${ENV_VAR}` 环境变量、处理代理与统一超时错误提示；所有 API Key 严禁写死在代码或打印到日志中。

---

## 6. Slice 5：截图即结构化（`backend/plugins/screenshot.py`）

### 核心链路
全局热键触发 → Windows DPI 感知全屏冻结框选 → 裁剪 PNG → 调用 `llm.vision` 转为干净结构化文本 → 自动写入系统剪贴板 + 归档入库 → 非阻塞轻提示。

### 关键配置（追加至 `config.yaml`）
```yaml
screenshot:
  enabled: true
  hotkey_capture: "alt+shift+s"
  default_mode: "auto"             # auto | ocr | table | explain_zh
```

### 工程实现要求
1. **零重依赖截图框选**：
   - 使用 `Pillow.ImageGrab.grab(all_screens=True)` 抓取全屏底图，配合 Python 标准库 `tkinter` 弹出无边框置顶全屏遮罩层实现鼠标拖拽框选（按 `Esc` 或右键取消，选区小于 `10x10` 像素忽略）。
   - 框选前确保进程已启用 Windows Per-Monitor DPI 感知，防止高分屏缩放导致坐标偏移。
2. **结构化 Prompt 预设（4 种模式）**：
   - `auto`（默认）：自动判断截图内容——表格输出标准 Markdown 表格、数学公式输出 LaTeX、代码输出代码块、普通文本输出干净纯文本，严禁附带“好的，这是识别结果”等废话。
   - `ocr`：纯文字高精度提取，自动修正断行。
   - `table`：强制输出规范 Markdown 表格。
   - `explain_zh`：提取核心内容并给出简洁中文解释（适合英文报错/文档段落）。
3. **写回与沉淀**：
   - 识别结果直接写回系统剪贴板（通知 `clipboard.py` 避免触发无意义的 URL 清洗循环）。
   - 同步写入 `notes` 表（`source='plugin'`，标题前缀 `[截图]`）并更新 `search_fts`，方便在 TopPage 搜出历史截图内容或一键钉在桌面。
   - 识别开始与完成通过托盘气泡或轻量提示音反馈，不强抢主窗口焦点。
4. **REST API（`backend/routers/plugins.py`）**：
   - `POST /api/plugins/screenshot/trigger` -> 请求体 `{"mode": "auto"}`，支持在主界面或托盘手动触发并切换默认模式。
   - `GET /api/plugins/status` -> 返回 Slice 5 / 6 配置状态（是否已填 API Key、当前模式、当前热键）。

### 验收标准
- 单元测试（mock `httpx`）：验证不同 `mode` 的请求体构造、Markdown 代码围栏清理、未配置 `api_key` 时的优雅报错提示、以及结果正确入库 `notes` 与 `search_fts`。
- 实测：按 `Alt+Shift+S` 框选屏幕任意表格/英文报错，1~3 秒后直接 `Ctrl+V` 即可贴出干净结构化文本，且在 TopPage 顶部搜索框能搜到该条记录。

---

## 7. Slice 6：按住说话 → 语音洗稿直出（`backend/plugins/voice.py`）

### 核心链路
全局热键录音 → 内存生成 16kHz 单声道 WAV → 调用 `llm.stt` 转录 → 调用 `llm.polish` 去口水词洗稿 → **不抢焦点直接向当前光标处自动粘贴** → 归档入库。

### 新增轻量依赖（仅此 1 个）
- `sounddevice`（Windows 预编译轮子自带 PortAudio，免编译，录音写进内存 `io.BytesIO` 配合标准库 `wave` 生成 16kHz 16-bit Mono WAV，不产生磁盘垃圾文件）。

### 关键配置（追加至 `config.yaml`）
```yaml
voice:
  enabled: true
  hotkey_record: "alt+r"           # 按住说话，松开结束（也支持 toggle 模式）
  trigger_mode: "hold"             # hold（按住说话） | toggle（按一次开始，再按停止）
  max_duration_s: 60               # 单次最长录音保护
  min_duration_ms: 400             # 低于 0.4 秒视为误触直接丢弃
  polish_enabled: true
  default_style: "clean"           # clean（去口水词顺句） | en（译为地道英文） | bullet（整理为要点）
  auto_paste: true                 # 处理完自动向当前光标发送 Ctrl+V
```

### 工程实现要求（防踩坑红线）
1. **免全局钩子的“按住说话”实现**：
   - 继续使用 `RegisterHotKey` 监听热键按下；在 `hold` 模式下，热键触发开始录音后，后台循环每 30ms 调用一次 Windows 原生 `ctypes.windll.user32.GetAsyncKeyState(vk)` 检测按键松开即停止录音，彻底避开高权限键盘钩子卡顿。
2. **绝不抢占目标窗口焦点**：
   - 录音/洗稿状态指示器（可选极小底部状态条）必须带 Windows `WS_EX_NOACTIVATE | WS_EX_TOPMOST` 属性，或仅通过轻提示音 + 托盘图标状态变化反馈，**绝对不能把焦点从用户正在打字的编辑器/浏览器抢走**。
3. **安全自动上屏（`auto_paste`）**：
   - 将洗稿后的文本写入剪贴板（标记跳过剪贴板自动清洗），延迟 `50ms` 后通过 Windows `SendInput` 模拟发送 `Ctrl+V` 直接上屏。
   - 若用户关闭 `polish_enabled` 或洗稿 API 超时，自动降级直接输出原始转录文本，保证话不会白说。
4. **沉淀与 API**：
   - 每次有效语音结果写入 `notes`（`source='plugin'`，标题前缀 `[语音]`）并同步 `search_fts`。
   - 在 `backend/routers/plugins.py` 提供 `POST /api/plugins/voice/config` 用于切换洗稿风格（`clean` / `en` / `bullet`）与开关 `polish_enabled`。
   - 在主界面顶部或抽屉提供一个极简「输入管道设置」入口，可直观切换截图模式与语音洗稿风格（不破坏单屏无滚动条布局）。

### 验收标准
- 单元测试（mock 音频流与 `httpx`）：验证短于 `400ms` 误触丢弃、WAV 头格式（16kHz/mono/16bit）、洗稿超时自动降级回原始转录文本、以及结果入库检索。
- 实测：在任意输入框（浏览器/VS Code/微信）把光标点进去，按住 `Alt+R` 随口说一段带“嗯、那个”的长句，松手 1~2 秒后干净带标点的成品直接出现在光标处。