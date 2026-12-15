# `Trpg is all you need` — 项目架构与日常维护指南

本工作台严格按 **四大业务板块 + 关于与维护中心** 解耦切分，方便日常独立维护、排查问题或接入 GitHub 版本管理。

## 一、目录与四大板块代码映射表

| 功能模块 | 日志标签 | 后端模块 (`backend/`) | 前端视图与样式 (`static/`) | 核心职责 |
| :--- | :--- | :--- | :--- | :--- |
| **板块一 · 群聊与个人会话提取** | `[studio.block1]` | `block1_qq_routes.py`<br>`../qq-trpg-mcp/server/qq_store.py` | `index.html` (`#block1`, `#autoSyncModal`)<br>`app.js` `[SECTION 1]`<br>`styles.css` `[SECTION 1]` | QQNT 9.9.x 群聊+个人私聊零注入读取、真实群/个人头像缓存、右键置顶、上限 48h 定时自动同步、海豹 `.log` 切片、40900 合并转发、群名片实时血条追踪 |
| **板块二 · 染色与双版导出** | `[studio.block2]` | `block2_render_routes.py`<br>`log_renderer.py` | `index.html` (`#block2`)<br>`app.js` `[SECTION 2]`<br>`styles.css` `[SECTION 2]` | 按群保存角色配色、场外括号过滤与白名单、GIF 魔数识别，一键导出双版 `.md`、单文件动图 `.html`、MHTML `.doc`、海豹 `.txt` |
| **板块三 · 写作、规则书库与多级世界书** | `[studio.block3]` | `block3_writing_routes.py`<br>`icon_manager.py` + `preset_icons.py` (`图标库/`) | `index.html` (`#block3`, `#appContextMenu`, `#iconLibraryModal`, `#iconCropEditorModal`)<br>`app.js` `[SECTION 3]`<br>`styles.css` `[SECTION 3]` | 默认「阅读」优先视图（阅读/编辑/双栏）、永久内置「规则书资料」（DND5/COC7th/无限/FU/匕首之心/写作学习资源）、自定义栏目与文件夹图标、16 款预设图标库、多档自动保存 |
| **板块四 · 挂载库、云文档与双引擎 AI** | `[studio.block4]` | `block4_ai_routes.py`<br>`cloud_doc_importer.py`<br>`agy_bridge.py`<br>`doc_ingestor.py` | `index.html` (`#rightStage`, `#cloudDocModal`)<br>`app.js` `[SECTION 4]`<br>`styles.css` `[SECTION 4]` | 可收起/展开的世界书与规则资料文件夹挂载、多平台云文档分享直读与腾讯多层智能文档递归提取、挂载 Log 选择栏、反重力 / DeepSeek Harness 双引擎流式对话 |
| **全局设置、关于与系统维护中心** | `[studio.about]`<br>`[studio.core]` | `about_routes.py`<br>`window_guard.py`<br>`icon_manager.py`<br>`version_info.py`<br>`logger_setup.py`<br>`state.py` | `index.html` (`#blockAbout`, `#studioSettingsModal`)<br>`app.js` `[SECTION 5]`<br>`styles.css` `[SECTION 5]` | 全局设置（纯白/黑夜/暖色三主题、自动保存档位、点×缩放最小化防误关）、自定义图标三端同步、联合创作项目介绍、GitHub 预留接口与分级运行日志 |

## 二、系统运行日志与排错说明

- **全量运行日志**：`system_logs/trpg_studio.log`（UTF-8 编码，单文件上限 5 MB，自动保留最近 5 个轮转备份）。
- **告警与异常日志**：`system_logs/error.log`（仅记录 `WARNING` / `ERROR` 级别及完整 Python Traceback）。
- **界面内实时查看**：点击左侧导航栏 **`ⓘ 关于`**，即可按板块（`BLOCK1` / `BLOCK2` / `BLOCK3` / `BLOCK4` / `ABOUT` / `ERROR`）实时筛选运行日志，或一键打开 `system_logs/` 目录。

## 三、发版、项目介绍同步与 GitHub 接口维护

- **项目介绍同步约定（重要）**：每当新增或变更任何板块功能时，编辑 `backend/version_info.py` 时须同时更新 `APP_VERSION`、`CHANGELOG_HISTORY` 以及 **`PROJECT_INTRO`（项目介绍与核心功能全景）**，前端「ⓘ 关于」面板中的项目介绍卡片会自动实时同步。
- 后续将仓库上传至 GitHub 后，可在「ⓘ 关于」页面直接填入 `https://github.com/<你的用户名>/<仓库名>` 并保存，系统会自动派生 `Issues` 反馈入口与 `Releases` 最新版本检查 API（保存在 `config/github_config.json`）。
