# 🎲 Trpg is all you need (`v1.0.5`)

> **Gm 全能跑团提取 · 低内存流式染色印刷导出 · 多级世界书 · 零门槛全平台 AI 创作工作台**  
> 本项目由 **风铃（亦称：洛璃 / 碳酸舍曲林）** 与她 **亲爱的哈基米** 一同构思、打磨与创作。

---

## ✨ 项目简介

《**Trpg is all you need**》是一套专为桌面角色扮演游戏主持（**Gm**）与世界观创作者打造的一体化 Windows 桌面跑团工作台。告别在 QQ 聊天窗、网页染色器、本地 Markdown 编辑器、云文档网页与 AI 窗口之间来回切屏的割裂体验，将以下四大核心工作流融汇在同一扇纯白干净的独立软件窗口中：

1. **① 毫秒级 QQNT 群聊 + 私聊暗线提取 & 双重血条追踪**
   - **零注入纯只读**：直连本机 Windows QQNT 9.9.x 数据库（不修改、不注入 QQ 客户端，密钥采用本机 Windows DPAPI 加密保护），支持任意盘符自定义 `nt_db` 路径。
   - **增量极速提取**：三库独立连接 + 带 WAL `Salt/Checkpoint` 自愈校验的懒加载增量页缓存 + 分级图片 MD5 缓存（缩略图自动探测升级原图），千条多图群聊热提取仅需 **~50ms**。
   - **跑团深度特性**：支持群聊与个人私聊混排提取（私聊自动渲染为「✉️ 私聊暗线」虚线信封卡）、海豹 `.log on ~ .log end` 自动切片、合并转发内置对话展开、群名片实时数值 + 正文 `.st` 回执双重血条变动时间轴、带团进度书签、图廊批量转存世界书素材，以及最高 **48 小时**后台定时自动同步。

2. **② 零内存峰值流式染色排版 & 六格式导出（含印刷级 PDF 与视频配音台本）**
   - **57KB 分块流式直写**：彻底告别多图大团导出占满内存卡顿，重复表情包单次打包 `Blob` 共享渲染，4K 超清截图智能瘦身同时 **100% 保留 GIF 动图原画不掉帧**。
   - **跑团小说级清洗**：按群自动记忆角色配色，支持隐藏 `.r/.st` 原始指令行、**取消显示消息时间（纯净小说/剧本排版）**、大成功/大失败检定高亮徽章、中文引号与省略号一键规范化。
   - **「① 选格式 → ② 确认导出」防误触面板**：支持导出 **双版本 `.md`**（有括号有图 + 无括号有图）、**单文件离线动图网页 `.html`**、**A4 印刷级矢量 `.pdf`**、**标准 Word 文档 `.docx`**（原生 OOXML 格式，内嵌压缩图片且无外链，支持直接导回染色台与剧场工坊）、**B 站 Replay 视频配音分镜工程表 `.xlsx`** 与 **海豹标准 `.txt`**，并提供 **「📋 复制文件发群」** 一键置入剪贴板直粘 QQ。

3. **③ 多模块写作、多级世界书、可交互扇形命刻 & 战役编年史**
   - **沉浸阅读与创作**：阅读优先（`阅读 | 编辑 | 双栏` + 双向段落滚动锚定 + 双击段落直跳编辑 + 可选「✨ 所见即所得」模式），配备 `Ctrl + K` 全局秒搜、`Ctrl + V` 剪贴板截图直贴、右侧浮动大纲（TOC）、底部双向反向链接与 **20 版时光机历史版本回溯**。
   - **可交互圆形命刻与内置规则库**：输入 `### 【命刻】事件名 0 / 6` 自动渲染可点击 SVG 扇形命刻（左键 `+1` / 右键 `-1` 自动保存）；永久内置 **「规则书资料」** 核心栏目（预置 `DND5`、`COC7th`、`无限`、`FU`、`匕首之心`、`写作学习资源` 六大目录）与 **16 款跑团预设图标库**；内置可任意拖拽折叠的 **「🎲 Gm 即时暗骰悬浮窗」**（支持 `d4~d100`、匕首之心希望/恐惧双 `d12` 与自定义表达式）。

4. **④ 四层零门槛全平台 AI 主持副手 & 多层云文档分享直读**
   - **零门槛 AI 接入**：内置 **智谱清言 GLM（`glm-4-flash` 永久免费）**、硅基流动、DeepSeek 官方 API、DeepSeek Harness (`dsh`)、Kimi、阿里云百炼 Qwen、豆包、本地 Ollama / LM Studio、反重力 Antigravity 与 Gemini 共 12 款预设卡片，支持一键测速诊断；没有 API Key 也可一键 **「📋 打包去网页AI」**。
   - **多层云文档直读与刷新**：支持直接粘贴腾讯多层智能文档 (`docs.qq.com/aio` 无限层嵌套子页面递归提取)、腾讯在线表格/文档、飞书、WPS 金山文档、语雀、Notion、Google Docs 与海豹在线 Log 分享信息，支持一键增量刷新、配图本地固化与转存世界书目录树。
   - **PDF 页码直跳与划词润色**：AI 引用 `[PDF:规则书.pdf#p142]` 点击徽章直跳 PDF 第 142 页；编辑器选中文本右键即可调用 AI 扩写描写、润色成小说体或核查世界书设定冲突。

---

## 🚀 快速开始

### 方式一：普通玩家 / Gm 免装 Python 绿色便携版（推荐）
1. 前往仓库右侧 **[Releases](https://github.com/Aerisfengling/Trpg-is-all-you-need/releases)** 下载最新的 `Trpg-is-all-you-need_v1.0.5_Windows_Portable.zip`（或中文同名免安装绿色版 `.zip`）并完整解压到任意目录；
2. 双击目录中的 **`Trpg is all you need.exe`** 即可无黑框打开独立工作台窗口（若个别电脑显卡/杀软限制独立窗口，将自动回退或双击 **`用默认浏览器打开.bat`** 在常用浏览器中使用；软件支持启动及每 24 小时自动检测 GitHub 新版本提醒）。

### 🧩 可选扩展：Replay 剧场工坊独立插件包
- 如需在工作台内一键制作跑团视频 / 配音剧场，可在 **[Releases](https://github.com/Aerisfengling/Trpg-is-all-you-need/releases)** 额外下载 **`Replay-Studio_Extension_v1.0.5.zip`**；
- 打开工作台左侧 **「⚙ 设置」→ 展开「🧩 功能模块开关与本地扩展仓」**，将该 `.zip` 压缩包直接拖入安装区（或点击 **「+ 导入扩展包 (.zip)」**）即可一键挂载，无需解压、免外网下载（内置免费 `edge-tts` 配音引擎，若从源码运行请确保已执行 `pip install -r requirements.txt`）。

### 方式二：开发者从源码运行（Windows 10 / 11 + Python 3.11+）
```powershell
git clone https://github.com/Aerisfengling/Trpg-is-all-you-need.git
cd Trpg-is-all-you-need
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python launch_studio.py
```

### 一键打包免装 Python 绿色发布版（自动执行白名单隐私脱敏）
```powershell
python build_portable_release.py --zip --source-repo
```
打包器会自动剥离所有个人世界书、聊天记录、缓存头像、DPAPI 加密 API Key 与本地数据库密钥缓存，输出 100% 零隐私残留的便携发布包与干净源码目录。

---

## 🗂️ 四大板块模块化维护地图

| 模块 | 后端文件 | 前端分区 |
| :--- | :--- | :--- |
| **板块一 · QQ 会话只读提取** | `backend/block1_qq_routes.py` + `qq_mcp/server/` | `static/index.html (#block1)` · `static/app.js [SECTION 1]` |
| **板块二 · 染色与流式多格式导出** | `backend/block2_render_routes.py` + `backend/log_renderer.py` | `static/index.html (#block2)` · `static/app.js [SECTION 2]` |
| **板块三 · 写作、世界书与图标库** | `backend/block3_writing_routes.py` + `backend/icon_manager.py` | `static/index.html (#block3)` · `static/app.js [SECTION 3]` |
| **板块四 · 云文档挂载与全平台 AI** | `backend/block4_ai_routes.py` + `backend/cloud_doc_importer.py` + `backend/agy_bridge.py` | `static/index.html (#rightStage)` · `static/app.js [SECTION 4]` |
| **关于、主题托盘与系统日志** | `backend/about_routes.py` + `backend/window_guard.py` + `backend/version_info.py` | `static/index.html (#blockAbout)` · `system_logs/` |

---

## 🙏 致谢与第三方开源声明

- **核心上游基础架构致谢**：本项目 `qq_mcp/server/` 模块中的 Windows QQNT (`9.9.x`) 零注入只读 SQLCipher 虚拟文件系统（`QQNTReadonlyVFS`）与本地内存密钥只读提取基础架构源自 **[Neko-Yukari/qq-readonly-mcp](https://github.com/Neko-Yukari/qq-readonly-mcp)**（`MIT License`）。在此基础上，本项目扩展了本地图片/表情包 `O(1)` 落盘路径解析与原图自动升级、海豹骰 `.log` 切片、防误删动作台词的场外过滤、实时群名片血条追踪，以及三库独立增量 WAL 热缓存引擎。
- **开源运行库与跑团生态致谢**：感谢 `CPython`、`APSW` & `SQLite`、`PyCryptodome`、`Starlette`、`Uvicorn`、`Pillow`、`pypdf`、`python-multipart`、`websockets` 等开源基础设施，以及 **[海豹骰 (SealDice)](https://github.com/sealdice/sealdice-core)** 等中文跑团社区沉淀的通用 `.log` / `.st` 文本规范。
- 完整的第三方组件版权与许可证全文请参阅 **[THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)** 与 [`qq_mcp/LICENSE`](./qq_mcp/LICENSE)。

---

## 📄 开源协议

Copyright (C) 2026 **风铃（亦称：洛璃 / 碳酸舍曲林）** & **亲爱的哈基米**

本项目基于 **[GNU General Public License v3.0 (GPL-3.0)](./LICENSE)** 开源发布。任何基于本项目源码修改并重新分发的衍生软件，均须同样以 `GPL-3.0` 协议完整开放源代码并保留原作者署名与上游第三方开源声明（[`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md)）。
