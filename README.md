# Freefall for Windows

**说话，它就动手。** 一个 Windows 上的开源语音 + 屏幕智能体，复刻并扩展了 OpenAI Skydive / [freefall](https://github.com/walidboulanouar/freefall)（macOS）的核心体验：
按住热键说一句话，它看着你的屏幕，规划点击和按键，替你操作电脑。

可由 **OpenAI、Meta Muse、Google Gemini、Anthropic Claude、OpenRouter、通义千问、豆包、Ollama / LM Studio 本地模型、任意自定义 API** 驱动。

```mermaid
flowchart LR
    V["按住 Ctrl+Win 说话"] --> STT["语音识别"]
    STT --> I{"即时命令?"}
    I -->|"是：≈1ms，无需模型"| G
    I -->|否| P["规划模型（流式）"]
    S["截屏 + UIA 元素表（并行/预取）"] --> P
    P -->|"每写完一行立刻"| G["安全门"]
    G --> E["执行器 SendInput / UIA"]
    E --> W["你的电脑"]
    W -->|"画面稳定后"| S
    U["Esc 连按两次 / 你动鼠标"] -.->|"急停 / 接管"| E
```

## 快速开始

> 📖 **完整图文使用教程说明书**：[docs/GUIDE.md](docs/GUIDE.md)（含新手引导、小米 MiMo 语音配置、面板功能图解与急停接管指南）

需要 Windows 10 2004+ / Windows 11、Python 3.11+。

```powershell
.\install.bat          # 创建 .venv 并安装依赖（一次）
.\Freefall.bat         # 启动（托盘图标出现在右下角）
```

首次启动会打开设置：选模型提供方、粘贴 API Key（保存在 **Windows 凭据管理器**，不写入任何文件），保存即可。
没有 Key？选 **演示（无需 Key）**，它会打开记事本写一句问候。

需要自定义助手行为时，打开 **设置 → 行为**，可编辑“系统角色”和“操作规则”。规则会附加到系统提示词中，不会替换 Freefall 必需的操作协议和安全约束。行为页也提供“扫描开始菜单应用”按钮，刷新本机开始菜单应用缓存；扫描结果包含应用名称和 Windows 启动标识（AppID），供模型参考。

| 操作 | 方式 |
|---|---|
| 说话下指令 | **按住 `Ctrl+Win`** 说话，松开即执行（Win 键被吞掉，不会弹开始菜单） |
| 打字下指令 | `Ctrl+Shift+Space` 呼出输入框，或单击托盘图标 |
| 急停 | **`Esc` 连按两次**（1 秒内），松开所有按住的键 |
| 打断播报 | 单按 `Esc`，或再次按住说话 |
| 接管 | 驾驶模式下**连续点击鼠标左键**或按键盘，它立刻停手（移动鼠标不中断） |

## 功能

- **任意模型 + 原生 Computer Use**：
  - **原生 Computer Use 协议**：内置 `Gemini Computer Use`（`ENVIRONMENT_DESKTOP`）、`OpenAI Computer Use`（Responses API + `computer_use_preview`）、`Anthropic Computer Use`（`computer_20250124`），自动把原生工具动作流式转成 Freefall 命令。
  - **通用视觉模型 + Set-of-Mark (SoM) 视觉标注**：支持 OpenAI、Meta Muse、Google Gemini、Anthropic Claude、OpenRouter、通义千问、豆包、Ollama / LM Studio、任意自定义 API；自动在发给模型的截图副本上绘制 `#N` 控件编号，让非 Computer Use 专用模型也能精准操作。
- **Live 实时语音+看屏模式（接近 OpenAI Skydive）**：面板顶部一键点击 **● Live** 开启，无需按住热键：
  - **免热键持续聆听 (VAD)**：兼容任意模型（含 Meta Muse / 自定义 API / 本地模型），开口说话自动预取截屏与元素，停顿即执行。
  - **Gemini Live / OpenAI Realtime**：WebSocket 全双工实时语音 + 持续变化门控屏幕帧 + 原生 `act`/`find`/`task`/`say` 工具调用 + 实时语音回复直出扬声器。
- **强化的 Windows 桌面操控（商业级）**：
  - **独立视觉 Grounding 通道 + 2x 高清局部精修**：支持 `locate "描述"` / `point "..."`，可对接 UI-TARS / Qwen-VL / Dexter WebSocket 或复用主模型两阶段精修，专治游戏/Canvas/无 UIA 自绘界面。
  - **UI Automation 元素表**：每轮列出前台应用的可交互元素 `#N`，支持 `press #12`、`type #3 "..."`，直接调用控件的 Invoke/Toggle/Select/Value 模式。
  - **动作后即时自验证与技能记忆**：关键动作后自动比对局部像素与窗口变化，未生效 0.1s 内自动降级重试；成功路径自动沉淀为操作记忆，越用越快。
  - **隐私窗口遮罩 + 蓝色呼吸控制边框**：黑名单应用自动涂黑且拒读 UIA；操作任意桌面应用时窗口四周亮起蓝色呼吸流光边框与状态角标。
  - **WASAPI 环回自适应 AEC + 端侧极速 SenseVoice ASR**：实时消除电脑扬声器外放回声，支持一键下载 SenseVoice INT8 离线极速识别（<150ms），配合近场带通与 AGC 增益实现随时可打断、忽略语气词的 Live 语音体验。
  - **剪贴板高速输入与窗口管理**：中文与长文本自动经剪贴板 `Ctrl+V` 输入并还原原剪贴板（密码框除外），支持 `focus_window "标题"` 与 `clipboard` 读写。
- **MCP 服务器**：`python -m freefall_win mcp [--live]` 通过标准 stdio 暴露 `freefall_observe`、`freefall_act`、`freefall_run_task`、`freefall_windows`、`freefall_stop`，让 Claude Code / Cursor / Codex 直接操控 Windows。
- **四种模式**：演练（只规划不点击）/ 后台（元素命令走 UIA，像素操作后指针归位）/ 驾驶（真鼠标真键盘）/ 引导（只讲解、指向、画圈画箭头，绝不操作）。
- **可定制助手行为与本地应用发现**：在“设置 → 行为”编辑系统角色和操作规则；扫描并缓存开始菜单应用名称及 AppID。规划时向模型提供可见运行应用、窗口标题和进程路径，以及本地应用目录，指导其优先复用已运行应用、再选择本地应用，最后才考虑网页。
- **伴随光标**：每块屏幕一个透明、鼠标穿透、置顶的覆盖层，光标会飞到要操作的位置并拖尾；聆听时光环随音量起伏、思考时流光、暂停琥珀色、出错抖动、完成绿色落地。覆盖层通过 `WDA_EXCLUDEFROMCAPTURE` **不会出现在发给模型的截图里**。
- **即时命令（中英文）**：“打开记事本”“向下滚动 5”“下一个标签”“复制”“刷新”“按 ctrl+t”“输入 你好”“双击”“再来一次”……约 1 毫秒，不调模型。
- **语音**：识别支持 OpenAI / Groq Whisper / Gemini / 自定义兼容接口 / 本地 faster-whisper（离线）；回复用 Windows 系统语音离线朗读（中文自动选中文音色）。
- **安全门**：危险命令文本（`format c:`、`del /s`、`Remove-Item`、`rm -rf`、`iex`…）硬拒绝；点击目标经 UIA 读出真实控件名，是“发送/删除/支付/购买/提交”就弹确认胶囊；向密码框输入、Shift+Delete、会触发回车的多行文本都要确认。
- **耗时日志**：每轮的截屏、元素采集、首条命令、执行、总耗时写入本机 `%APPDATA%\FreefallWin\runs.jsonl`；任务历史在 `history.jsonl`。

## 设置与本地应用目录

- **系统角色**用于定义助手身份；**操作规则**用于补充操作偏好。两者会附加到内置系统提示词中，必要的命令协议和安全约束仍由 Freefall 保留。
- 点击“扫描开始菜单应用”会刷新 Windows 开始菜单应用缓存。缓存包含应用名称和 AppID（Windows 启动标识），不是对整块磁盘的 EXE 文件扫描。
- 规划时会将当前可见运行应用的进程名、窗口标题及可执行文件路径，以及本机开始菜单应用目录提供给模型参考。模型应优先复用匹配的运行中应用；否则选择本地应用，找不到合适应用时再考虑网页。
- **注意**：模型得到应用目录并不代表所有程序都能被唯一识别或启动；启动仍通过 Freefall 的 `open` 操作完成，执行动作仍受当前模式和安全门约束。

## 为什么快

1. **命令逐行执行**：模型还在写第二行，第一行已经点下去了。
2. **预取**：你按住说话的那一刻，就开始截屏、读元素、预热模型 TLS 连接；松手后直接开跑。
3. **并行观察**：截屏（mss/GDI，~20ms）与 UIA 一次跨进程 `FindAllBuildCache` 并行。
4. **画面稳定门**：动作后以 50ms 间隔比较 1/64 采样缩略图，屏幕一停就进入下一轮，而不是死等固定时长。
5. **只给最新一轮带图**：历史轮次只保留文本，控制延迟和费用。
6. **即时命令**：常见操作根本不走模型。

## 模型提供方

| 提供方 | 默认模型 | Key 环境变量（可替代设置里填写） |
|---|---|---|
| OpenAI | `gpt-6-luna` | `OPENAI_API_KEY` |
| Meta Muse | `muse-spark-1.3`（`https://api.meta.ai/v1`） | `MODEL_API_KEY` |
| Google Gemini | `gemini-3.5-flash` | `GEMINI_API_KEY` |
| Anthropic | `claude-haiku-5.5` | `ANTHROPIC_API_KEY` |
| OpenRouter | `anthropic/claude-haiku-5.5` | `OPENROUTER_API_KEY` |
| 通义千问 | `qwen3-vl-plus` | `DASHSCOPE_API_KEY` |
| 豆包（火山方舟） | `doubao-seed-1-6-vision-250815` | `ARK_API_KEY` |
| Ollama / LM Studio | 本地视觉模型 | 无需 |
| 自定义 API | 任意（选协议：OpenAI 兼容 / Anthropic / Gemini） | `FREEFALL_API_KEY` |

模型名可以在设置里直接改成任何名字。规划模型需要**支持图片输入**。

## 命令语法（模型输出）

```
move X Y            click X Y [left|right|middle] [xN]     double X Y
drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
press KEY[+KEY]     hold KEY | release KEY                  wait MS
hold mouse [btn]    release mouse                           open "记事本 / Downloads / https://..."
press #N            type #N "text"      focus #N             (UIA 元素)
inspect X Y W H     say "回复"          note "..."           done "总结"
point X Y "label" | point #N "label"   circle X Y R   arrow X1 Y1 X2 Y2   highlight X Y W H   clear
```

## 命令行

```powershell
.venv\Scripts\python -m freefall_win                    # 启动桌面应用（托盘）
.venv\Scripts\python -m freefall_win run "打开记事本写一首关于秋天的诗"           # 演练，不动电脑
.venv\Scripts\python -m freefall_win run "打开记事本写一首关于秋天的诗" --live    # 真执行（会先确认）
.venv\Scripts\python -m freefall_win run "..." --provider gemini --model gemini-3.5-flash --live
.venv\Scripts\python -m freefall_win doctor     # 自检：显示器、截屏、无障碍、麦克风、Key、模型连通
.venv\Scripts\python -m freefall_win elements   # 3 秒后列出前台窗口的 UIA 元素
```

## 什么会离开你的电脑

工作时：当前屏幕截图、你的指令、前台应用的界面文字（无障碍信息，**从不读取密码框**）发给你选择的模型；按住说话时的录音发给语音识别服务。没有遥测。想全部留在本机：Ollama / LM Studio + 本地 faster-whisper（`pip install faster-whisper`）。

## 打包成单个 exe

```powershell
.\build.bat     # PyInstaller -> dist\Freefall\Freefall.exe
```

## 与 macOS 版的对应

| freefall (macOS) | Freefall for Windows |
|---|---|
| ScreenCaptureKit | mss (GDI BitBlt) + 持续变化门控流 + 画面稳定门 |
| Accessibility (AX) | UI Automation（缓存批量查询）+ Set-of-Mark 视觉标注 |
| CGEvent | SendInput + 剪贴板高速输入 + 窗口管理 |
| Gemini / OpenAI Computer Use | 原生 Gemini / OpenAI / Anthropic Computer Use |
| Live 实时模式 | 免热键 VAD（全模型）+ Gemini Live + OpenAI Realtime |
| MCP 服务器 | `python -m freefall_win mcp`（零额外依赖 stdio） |
| 菜单栏 + ⌃Space | 托盘 + 按住 Ctrl+Win / 一键 Live |
| Keychain | Windows 凭据管理器 |
| macOS 语音 | SAPI 系统语音 / Live 实时语音 |

## 许可

MIT
