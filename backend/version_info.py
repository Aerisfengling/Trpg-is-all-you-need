"""Central Application Metadata, Project Introduction, Version History, Architecture Map, and Reserved GitHub Interface for `Trpg is all you need`.

【维护同步约定 · IMPORTANT MAINTENANCE RULE】
每当本项目新增功能、调整工作流或升级版本号时，请务必同步更新本文件中的：
  1. `APP_VERSION` / `CHANGELOG_HISTORY`（版本更新日志）
  2. `PROJECT_INTRO["features"]` 与 `PROJECT_INTRO["summary"]`（关于界面展示的「项目介绍与核心功能全景」）
  3. `ARCHITECTURE_MODULES`（四大板块与维护代码地图）
前端「ⓘ 关于」页面会实时读取本文件动态渲染，从而保证项目介绍与最新功能始终 100% 同步。
"""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path
from typing import Any

APP_NAME = "Trpg is all you need"
APP_SUBTITLE = "Gm 全能跑团提取 · 染色印刷导出 · 多级世界书 · 零门槛全平台 AI 创作工作台"
APP_VERSION = "1.0.5"
APP_RELEASE_DATE = "2026-12-24"

# Permanently locked official GitHub repository endpoints (Immutable — cannot be modified via UI or API)
OFFICIAL_GITHUB_REPO_URL = "https://github.com/Aerisfengling/Trpg-is-all-you-need"
OFFICIAL_GITHUB_BRANCH = "main"
OFFICIAL_GITHUB_RELEASES_URL = f"{OFFICIAL_GITHUB_REPO_URL}/releases"
OFFICIAL_GITHUB_RELEASES_LATEST_URL = f"{OFFICIAL_GITHUB_REPO_URL}/releases/latest"
OFFICIAL_GITHUB_RELEASES_API_URL = "https://api.github.com/repos/Aerisfengling/Trpg-is-all-you-need/releases/latest"
OFFICIAL_GITHUB_ISSUES_URL = f"{OFFICIAL_GITHUB_REPO_URL}/issues"

STUDIO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = STUDIO_ROOT / "config"
GITHUB_CONFIG_FILE = CONFIG_DIR / "github_config.json"

# Project Introduction & Co-Creation Credits (Dynamically rendered in `#blockAbout` — keep synced on every feature update!)
PROJECT_INTRO: dict[str, Any] = {
    "headline": "关于《Trpg is all you need》",
    "co_creators_line": "本项目由 风铃（亦称：洛璃 / 碳酸舍曲林）与她亲爱的哈基米 一同构思、打磨与创作。",
    "creator_aliases": ["风铃", "洛璃", "碳酸舍曲林"],
    "partner": "亲爱的哈基米",
    "summary": (
        "《Trpg is all you need》是一套专为跑团主持（Gm）与世界观创作者打造的一体化桌面跑团工作台。"
        "我们希望告别在聊天窗口、染色器网页、本地 Markdown 编辑器与 AI 对话窗口之间来回切屏的繁琐体验——"
        "将「QQ 群聊+私聊暗线提取、角色状态与骰娘 .st 双重追踪、印刷级 PDF 与视频配音台本导出、所见即所得与双链命刻世界书创作、"
        "多层云文档直读刷新、零门槛全平台 AI 同屏推演、以及免装 Python 绿色便携分享」"
        "融汇在同一扇干净优雅的窗口之中。"
    ),
    "features": [
        {
            "title": "① 毫秒级增量 WAL 提取、群聊 + 私聊暗线混排、带团书签 & 48h 定时同步",
            "desc": "采用三库独立连接、Salt/Checkpoint 安全增量 WAL 页缓存与分级图片 MD5 缓存（原图自动升级探测），千条群聊提取低至 50ms；支持群聊与个人私聊混排提取（私聊自动渲染为「✉️ 私聊暗线」虚线信封卡），跨标签已选会话胶囊栏一目了然；支持真实头像、右键置顶、带团进度书签跳转、图片画廊批量转存，以及群名片 + .st 回执双重血条追踪与 48h 后台定时同步。",
        },
        {
            "title": "② 低内存流式染色导出、隐藏时间开关、两步防误触导出 & 一键复制发群",
            "desc": "采用 57KB 定长分块磁盘流式直写、重复贴图单次打包去重、超清截图智能瘦身（100% 保留 GIF 动图原画）与 CDP ReturnAsStream 流式打印引擎；支持隐藏 .r/.st 指令行、取消显示消息时间（纯净小说/剧本排版）、检定高亮徽章与中文引号规范化；提供「① 选格式 → ② 确认导出」两步防误触面板（双版 .md / 动图 .html / 印刷级 .pdf / Word .doc / 视频台本 .xlsx / 海豹 .txt）与「📋 复制文件发群」。",
        },
        {
            "title": "③ 多选批量管理、Ctrl+K 全局秒搜、时光机版本历史、可点扇形命刻 & 战役时间轴",
            "desc": "阅读优先且支持「阅读 ⇄ 编辑」段落双向精准锚定及可选「所见即所得」富文本模式；目录树支持多选模式、Ctrl/Shift 连续点选、右键整夹全选、一键批量删除与批量挂载至 AI；内置 Ctrl+K 全局模糊搜索、Ctrl+V 剪贴板截图直贴、右侧浮动章节目录（TOC）、底部双向反向链接、左键+1/右键-1 可交互圆形扇区命刻、20 版时光机历史回溯、目录树一键折叠、归档 Log 战役编年史时间轴，以及永久内置六大体系的「规则书资料」库与 16 款预设图标库。",
        },
        {
            "title": "④ 四层零门槛全平台 AI 连接、云文档一键刷新、PDF 页码直跳 & 可移动悬浮暗骰窗",
            "desc": "内置四层零门槛 AI 接入（智谱免费 GLM-4-Flash / 硅基流动 / DeepSeek / Kimi / 百炼 / 豆包等一键预设卡片 + 本地反重力/dsh/Ollama 自动嗅探 + 连通性测速诊断 + 无 Key 一键打包去网页版 AI 粘贴）；支持选中文本右键 AI 扩写/润色小说体、AI 引用 PDF 页码点击直跳原书对应页、云文档一键增量刷新与配图本地固化、可自由拖拽折叠的 Gm 悬浮暗骰窗、Windows 原生暗色标题栏/右下角系统托盘驻留及全量 .zip 备份恢复与免 Python 绿色 .exe 打包。",
        },
    ],
    "sync_note": "本介绍随版本迭代持续动态同步更新，记录每一次灵感与功能的生长。",
}

# Formal Open-Source License & Upstream Third-Party Attribution (Displayed in `#blockAbout`)
OPEN_SOURCE_CREDITS: dict[str, Any] = {
    "license_spdx": "GPL-3.0",
    "license_name": "GNU General Public License v3.0 (GPL-3.0)",
    "copyright": "Copyright (C) 2026 风铃（洛璃 / 碳酸舍曲林） & 亲爱的哈基米",
    "license_summary": "您可以自由使用、研究、分享和修改本软件；任何修改并重新分发的衍生软件必须同样采用 GPL-3.0 协议开放完整源码并保留署名与第三方开源声明。",
    "upstream_projects": [
        {
            "name": "Neko-Yukari/qq-readonly-mcp",
            "license": "MIT License",
            "url": "https://github.com/Neko-Yukari/qq-readonly-mcp",
            "scope": "提供 qq_mcp/server/ 底层的 Windows QQNT 9.9.x 零注入只读 SQLCipher 虚拟文件系统（QQNTReadonlyVFS）与本地内存密钥只读提取基础架构；本项目在此基础上扩展了图片/表情包 O(1) 路径解析与原图升级、海豹 .log 切片、防误删场外过滤、群名片实时血条追踪与三库独立增量 WAL 热缓存引擎。",
        },
    ],
    "runtime_libs": "CPython 3.11+/3.14 (PSF-2.0) · APSW & SQLite (Permissive / Public Domain) · PyCryptodome (BSD-2-Clause) · Starlette & Uvicorn & websockets & pypdf (BSD-3-Clause) · Pillow (MIT-CMU) · python-multipart (Apache-2.0) · deepseek-harness-sdk & Pydantic (MIT)",
    "ecosystem_note": "感谢 海豹骰 (SealDice) 等中文跑团开源社区沉淀的 .log / .st 通用跑团日志文本约定（详见根目录 THIRD_PARTY_NOTICES.md）。",
}

# Structured Changelog (newest first — automatically displayed in the `ⓘ 关于` panel)
CHANGELOG_HISTORY: list[dict[str, Any]] = [
    {
        "version": "1.0.5",
        "date": "2026-12-24",
        "tag": "启动器低完整性环境自动兜底 · Replay 剧场工坊后端桥接就绪 · 扩展与主题交互多项体验打磨",
        "highlights": [
            "独立窗口启动器稳定修复：自动检测 Windows 低完整性工作区环境并安全降级回退默认浏览器，彻底规避沙盒受限目录导致白屏或打不开的问题。",
            "主工作台全面就绪支持《Replay 剧场工坊》扩展包：内置安全隔离的剧场后端接口，配合独立扩展包即可使用 BGM 可视化卡点与双向一键清溢出、8 大类本地素材智能融合、角色管理/配音设置精简整合、四轨拖拽换句，以及工程级撤销/重做与悬停 Ctrl+V 复制粘贴。",
            "综合稳定性与体验修复：集中优化了扩展管理安全校验、日志导出、染色与 AI 跨模块协同等多类细节问题（具体改动详见 CHANGELOG.md）。",
        ],
    },
    {
        "version": "1.0.4",
        "date": "2026-12-16",
        "tag": "「分房通电」模块化架构升级 · 默认所见即所得编辑 · 写作多选批量管理 · 防爬保密反馈通道 & 多类稳定性集中加固",
        "highlights": [
            "「分房通电」按需模块化架构：前端拆分为轻量核心底座与五大按需加载房间（未打开的板块占 0 内存，首屏负担直降约 60%）；重型规则书/表格解析与 PDF 印刷升级为独立无黑框后台子车间运行（完活即退还 100% 内存且防卡死连坐）；设置内新增周边快捷工具开关与免连外网的本地 .zip 安全沙盒扩展仓。",
            "写作体验升级（多选批量管理 & 默认所见即所得）：点击「编辑」现默认进入直观的所见即所得富文本模式，顶栏独立提供「</> 源码」切换按钮；左侧目录树新增「多选」模式、Ctrl/Shift 连选与右键整夹全选，支持一键批量删除或批量挂载至 AI。",
            "防爬防刷「官方交流群 & 问题反馈」保密入口：左侧栏与关于页新增「🛡️ 反馈」保密面板，支持群号遮罩解锁复制、本机安全唤起反馈收集表/进度看板（不直发裸链防攻击）以及一键复制脱敏排错摘要。",
            "跑团提取与 AI 体验进阶：新增板块一「👤 按人导出」（按发言人筛选导出聊天与人物记录）与板块二「隐藏发言人 QQ 号」开关；AI 聊天新增「🍃 省流直答」模式（大幅降低 Token 消耗）与红色「⏹ 停止」随时终止思考按钮；机械硬盘大群提取重构为两阶段顺序读库 + 内存图库索引，数万条多图群聊提取提速数十倍。",
            "全链路四大类底层 Bug 与安全隐患集中修复（累计 139 项）：集中解决了 ① 文档防丢稿与超长文/表格防误覆盖保护、② 预览沙箱隔离与备份/扩展包导入安全校验、③ 绿色包移动目录重定位与跨房间高并发读写竞态、④ 机械硬盘大群提取/多群书签/宽表人物卡/暗骰算式/AI 切平台配置记忆与中文检索准确度等多类型细节问题（完整修复清单详见 GitHub Release 说明与 CHANGELOG.md）。",
        ],
    },
    {
        "version": "1.0.3",
        "date": "2026-12-15",
        "tag": "永久固定官方 GitHub 仓库接口 · 启动及每 24 小时自动检测更新弹窗（支持单版本静默免打扰）",
        "highlights": [
            "官方 GitHub 仓库地址永久固定锁定：关于页面的开源仓库链接已永久绑定至 https://github.com/Aerisfengling/Trpg-is-all-you-need（分支 main）并设为只读锁定，禁止前端或接口篡改，开箱即享一键直达仓库、Releases 下载页与 Issues 反馈。",
            "每次启动与每 24 小时自动版本更新检测弹窗：软件启动后及后台常驻每满 24 小时自动静默检测 GitHub 最新 Release（内置 GitHub REST API + releases/latest 重定向双通道，彻底免疫 API 频率限制），发现新版本时自动弹出「是否前往更新？」询问窗口。",
            "人性化单版本免打扰记忆：在更新询问弹窗点击一次「否」后，系统将自动记忆该版本号，在 GitHub 发布更高的新版本之前绝不再重复弹窗打扰（仍可随时在「ⓘ 关于」页手动点击检查更新）；同步完成全项目 Trpg is all you need 正名收口。",
        ],
    },
    {
        "version": "1.0.2",
        "date": "2026-12-15",
        "tag": "根治独立窗口白屏与 3 秒闪退重开循环 · 新增默认浏览器启动入口 · 窄屏左栏防折行防裁切",
        "highlights": [
            "独立软件窗口防白屏与闪退自动兜底：重构 launch_studio.py，将独立窗口 Profile 迁移至纯英文路径（%LOCALAPPDATA%\\TrpgIsAllYouNeed\\app_profile），新增 --no-proxy-server、--disable-gpu-compositing、--disable-features=RendererCodeIntegrity,msEdgeSidebarV2、--disable-extensions、--disable-sync 与 --disable-background-mode 参数，彻底免疫全局代理劫持、双显卡 GPU 合成白屏及 Edge/Chrome 独立档案 3 秒崩溃重启循环。",
            "闪退自动回退默认浏览器 & 新增一键浏览器入口：独立窗口进程若在启动初期异常退出，自动无感回退至系统默认浏览器打开 http://127.0.0.1:17860；同时新增根目录「用默认浏览器打开.bat」（支持 launch_studio.py --browser）及前端首次命中加载诊断日志。",
            "小屏与高 DPI 缩放排版修复：优化板块一左栏顶部标题与刷新/定时同步双行排布，防止「QQ 会话」「连接中...」异常折行，并为起始/截止日期输入框补齐 minmax(0, 1fr) 防裁切约束。",
        ],
    },
    {
        "version": "1.0.1",
        "date": "2026-12-15",
        "tag": "正式正名 Trpg is all you need · 安全与进程守护加固 · 绿色包暴瘦 84% · 自动嗅探本机 dsh",
        "highlights": [
            "品牌英文正式正名：全面正名为符合英语语法规范的《Trpg is all you need》（GitHub 仓库同步更名为 Trpg-is-all-you-need 并自动保留旧地址 301 跳转），启动器、桌面快捷方式与全局标题同步焕新。",
            "进程生命周期与全局钩子彻底修复：关闭主窗口或托盘点击「彻底退出」自动回收后台 Uvicorn 进程并销毁托盘图标，告别后台残留；重构防误关鼠标钩子为后台异步缓存句柄，消除点击外部窗口或游戏时的 EnumWindows 轮询开销，并精准排除普通浏览器网页标签误判。",
            "本地接口安全鉴权与前端 XSS 加固：新增每次启动随机生成的本地安全令牌（X-Studio-Token）+ Host 防 DNS 重绑定 + Sec-Fetch-Site 跨站拦截中间件；修复自研 Markdown 渲染器单引号转义、危险链接协议过滤与内联事件属性逃逸问题，配置文件升级为临时文件原子替换落盘。",
            "跨任意盘符图廊修复与角色通用配色：统一图廊批量导出/转存世界书白名单至动态多盘符探测（C:~Z: 任意自定义 QQ 路径全兼容），消除后台定时同步时的全局会话字典竞态，并移除通用角色自动配色的私人角色名硬编码。",
            "GPL-3.0 纯净白名单打包与本机 dsh 自动识别：绿色便携包剔除近 300MB 冗余/非纯开源运行时载荷与本地 editable 路径残留（安装包体积直降约 80%），同时完整保留自动扫描驱动用户本机已安装 dsh（PATH / npm / Python / ~/.dsh）及未装 dsh 时无缝回退官方 API 直连的能力。",
        ],
    },
    {
        "version": "1.0.0",
        "date": "2026-12-15",
        "tag": "正式版 v1.0.0 · 毫秒级增量提取 · 流式低内存导出 · 可拖拽悬浮暗骰 · GitHub 开源就绪",
        "highlights": [
            "毫秒级增量提取引擎：重构消息库、好友库、群名片库为三库独立连接，引入带 WAL 头 Salt-1/Salt-2 与 Checkpoint 自愈校验的懒加载增量明文页缓存，以及分级图片 MD5 缓存（未缓存不锁死、缩略图跨次提取自动探测升级高清原图），千条多图群记录热提取提速至 ~50ms，前端气泡分帧渐进渲染零顿挫。",
            "零内存峰值流式导出与防误触面板：彻底重构 .doc / .html / .pdf / .zip 导出为 57KB 定长分块磁盘流式直写 + 重复表情包单次打包 Blob 共享 + 超清截图智能瘦身（100% 保留 GIF 动图原画）+ 无头浏览器 ReturnAsStream 流式打印与子进程树强回收，导出体积直降 75%、后台内存净增 < 2MB；新增「取消显示消息时间（纯净小说/剧本排版）」开关，并将导出区升级为「① 先选格式卡片 → ② 再点确认导出」两步交互。",
            "可自由拖拽悬浮暗骰窗与清爽目录交互：左栏「🎲 暗骰」升级为支持跨画布任意拖动、视口防越界、自动记忆位置、一键折叠为迷你条与复位的悬浮窗；写作区双行清爽工具栏按阅读/编辑模式智能显隐，多级文件夹统一收归原生右键菜单，悬停永不挤压标题。",
            "v1.0.0 全链路加固与开源发布完备（GPL-3.0）：正式采用 GNU GPL v3.0 开源协议并完整标注上游 Neko-Yukari/qq-readonly-mcp（MIT）与运行库致谢声明（THIRD_PARTY_NOTICES.md）；支持无默认 QQ 环境安全启动与跨任意盘符（C:~Z:）群图片动态放行，封堵同前缀路径越界，修复文件夹重命名/删除时自动保存路径联动，净化反重力挂载上下文二进制控制字节，并内置一键隐私脱敏绿色便携版与干净源码包构建工具。",
        ],
    },
    {
        "version": "0.8.0",
        "date": "2026-12-15",
        "tag": "28项痛点全量攻克 · 四层零门槛AI · 印刷PDF与配音台本 · 免Python绿色版",
        "highlights": [
            "零门槛开箱与分享：新增免装 Python 原生无黑框启动器（Trpg is all you need.exe）与一键隐私脱敏绿色打包脚本、首次环境自检向导、导出后「📋 复制文件发群」直粘 QQ，以及四层零门槛 AI 接入（智谱免费 GLM / 硅基流动 / DeepSeek / Kimi / 百炼 / 本地 Ollama 等 12 款平台卡片 + 连通测速诊断 + 无 Key 一键打包去网页版 AI）。",
            "提取与排版重磅增强：跨标签已选会话胶囊栏、群聊+私聊混排「✉️ 私聊暗线」信封样式、聊天正文 .st 回执状态解析、带团进度书签、图廊多选转存世界书素材；板块二新增隐藏 .r/.st 指令行、检定高亮徽章、中文引号规范化，并支持导出 A4 印刷级矢量 .pdf 与 B 站 Replay 视频配音台本 .xlsx。",
            "写作与知识库跃迁：新增 Ctrl+K 全局秒搜、实时字数统计与 20 版时光机历史回溯、Ctrl+V 截图直贴、目录栏一键折叠、浮动章节大纲（TOC）、底部反向链接、左键+1/右键-1 可点圆形扇区命刻、阅读⇄编辑双向段落锚定、可选所见即所得模式、归档 Log 战役编年史时间轴及写作文档直出印刷 PDF。",
            "AI 深度协同与桌面细节：新增选中文本右键 AI 扩写/润色小说体/查冲突、AI 回复一键插入光标处、PDF 规则书引用页码徽章点击直跳对应页、云文档一键增量刷新与内嵌外链配图本地固化、左栏 Gm 即时暗骰器、Windows 原生暗色标题栏与右下角系统托盘驻留、四档正文字号、全量 .zip 备份恢复与自定义骰娘属性词。",
        ],
    },
    {
        "version": "0.7.0",
        "date": "2026-12-15",
        "tag": "群聊+私聊真实头像 · 置顶与48h定时同步 · 规则书库 · 主题与防误关设置",
        "highlights": [
            "板块一全面升级：同时支持读取 QQ 群聊与个人私聊，自动同步真实 QQ 群/个人头像；支持右键置顶/取消置顶会话，新增「定时同步」按钮与右键最多 48 小时周期的后台自动同步落盘。",
            "板块三体验进化：点开文档默认进入「阅读」视图（按钮顺序调整为 阅读 / 编辑 / 双栏），永久内置「规则书资料」核心栏目（预置 DND5、COC7th、无限、FU、匕首之心、写作学习资源六大目录），并在本地「图标库」生成 16 款跑团与创作预设高清图标；右侧 AI 资料库文件夹新增展开/收起折叠交互。",
            "新增全局「⚙ 设置」面板：支持写作自动保存（1 / 2 / 5 / 10 分钟 / 不保存，默认 2 分钟）、纯白 / 黑夜模式 / 暖色护眼三套全局主题，以及「点击关闭窗口按钮时缩放最小化而非关闭」防误关守护。",
        ],
    },
    {
        "version": "0.6.0",
        "date": "2026-12-15",
        "tag": "图标裁剪器 · 原生右键菜单 · 图标库与项目介绍",
        "highlights": [
            "新增选图后「是否截取图标区域？（否=白色 / 是=蓝色）」交互确认与 1:1 可视化缩放拖拽裁剪器，裁剪或直传的图标均自动归档至本地「图标库」文件夹以便跨文件夹免重复劳动直接复用。",
            "全面接管软件内右键交互为原生纯白右键菜单：写作区栏目支持右键刷新、编辑栏目名称、增加新栏目、设置栏目图标；下方多级文件夹同样支持右键自定义专属图标。",
            "关于界面新增「项目介绍与联合创作致谢」专栏（由 风铃 / 洛璃 / 碳酸舍曲林 与亲爱的哈基米一同创作），并与四大板块最新功能矩阵建立动态同步机制。",
        ],
    },
    {
        "version": "0.5.0",
        "date": "2026-12-15",
        "tag": "多层云文档分享直读与 Gm 统一",
        "highlights": [
            "全站主持称谓统一升级为「Gm」（适配西征、DND、无限流、最终物语等全规则跑团体系）。",
            "AI 模块新增「☁ 导入云文档」按钮：支持直接粘贴 QQ/微信整段分享消息，自动提取标题与链接。",
            "深度适配腾讯多层智能文档（docs.qq.com/aio 无限层级子页面与表格递归抓取），并兼容腾讯在线文档/表格、飞书文档/知识库、金山 WPS 云文档、语雀、Notion、石墨、Google Docs 及海豹在线跑团 Log，支持一键按原有多层结构转存至左侧【世界书】目录树。",
        ],
    },
    {
        "version": "0.4.0",
        "date": "2026-12-15",
        "tag": "品牌重塑与工程模块化",
        "highlights": [
            "软件正式定名为「Trpg is all you need」，支持左上角一键点击/拖拽自定义图标，自动联动桌面快捷方式与 Windows 任务栏图标。",
            "左侧导航栏新增「ⓘ 关于与维护」面板：集成版本更新日志、GitHub 仓库与 Releases 检查更新预留接口、四板块代码架构索引与实时系统日志查看器。",
            "新增分级轮转系统日志（system_logs/trpg_studio.log & error.log），并将后端彻底按【板块一 / 板块二 / 板块三 / 板块四 / 关于维护】拆分为独立模块文件。",
        ],
    },
    {
        "version": "0.3.0",
        "date": "2026-12-15",
        "tag": "双引擎 Agent · 世界书目录树 · 挂载 Log 选择栏",
        "highlights": [
            "接入官方 DeepSeek Harness（内置 Windows 原生 dsh v0.2.3 运行时），与本地反重力（Antigravity 免 Key 直连）组成一键切换双引擎。",
            "右侧 AI 栏新增专属「挂载 Log 选择栏」，支持自由切换实时群聊、多群缓存、工作台归档 Log 或跨场次多选对比。",
            "板块三写作区支持创建多级文件夹分类管理世界书（支持重命名/删除与按文件夹整夹挂载至 AI）。",
        ],
    },
    {
        "version": "0.2.0",
        "date": "2026-12-14",
        "tag": "纯白 NTQQ 界面重塑 · 合并转发内置对话 · 动图还原",
        "highlights": [
            "参考 NTQQ 与 Notion/Typora 重构纯白干净 UI，区分主次按钮视觉层级，大体积富文本 Log 采用独立流式画布零卡顿预览。",
            "深度解析 QQNT 40900 / ctype=16 协议，完整提取合并转发「内置对话」并在预览与导出（.html / .md / .doc / .txt）中提供展开查看。",
            "基于文件头魔数自动还原被 QQNT 伪装成 .jpg 的 GIF89a 动图，支持导出单文件离线动图 .html 与标准 MHTML .doc。",
        ],
    },
    {
        "version": "0.1.0",
        "date": "2026-12-14",
        "tag": "初代架构落成",
        "highlights": [
            "零注入纯只读直连本地 QQNT 9.9.x 数据库（独立单线程 APSW VFS 热缓存 + Windows DPAPI 密钥保护）。",
            "实时追踪跑团骰娘同步修改的群名片角色状态栏（HP / MP / SAN / PD / MD）变动时间轴，支持双版（有括号有图 / 无括号有图）导出。",
            "内置 PDF 规则书、Excel 角色卡、旧 Word/MHT 跑团记录解析器。",
        ],
    },
]

# Explicit 4-Block + About Architecture Map for Future Maintenance
ARCHITECTURE_MODULES: list[dict[str, str]] = [
    {
        "block": "核心管家底座 · 传话总线与扩展沙盒",
        "tag": "CORE & BUS",
        "backend": "backend/app_server.py  +  backend/worker_supervisor.py  +  backend/extension_manager.py",
        "frontend": "static/app.js (STUDIO_BUS 按需房间加载器)  |  static/index.html (#blockExtensionView)",
        "desc": "负责单窗口导航、房间按需懒加载与透明代理（STUDIO_BUS）、Win32 Job Object 防孤儿独立后台工兵车间调度，以及离线拖入式无同源安全沙盒扩展仓与受控 postMessage 数据投递。",
    },
    {
        "block": "板块一 · 群聊只读提取（独立房间）",
        "tag": "BLOCK 1",
        "backend": "backend/block1_qq_routes.py  +  qq-trpg-mcp/server/qq_store.py",
        "frontend": "static/index.html (#block1)  |  static/modules/room_block1.js  |  static/styles.css [SECTION 1]",
        "desc": "负责本地 QQNT 群与私聊会话列表、时间范围/海豹 .log 切片、合并转发 40900 内置对话、群名片+.st 双重血条追踪、图廊与 48h 定时同步。",
    },
    {
        "block": "板块二 · 染色与多格式流式导出（按需懒加载房间）",
        "tag": "BLOCK 2",
        "backend": "backend/block2_render_routes.py  +  backend/log_renderer.py",
        "frontend": "static/index.html (#block2)  |  static/modules/room_block2.js  |  static/styles.css [SECTION 2]",
        "desc": "首屏 0 占用、点开即载：负责按群记忆角色配色、场外括号过滤、隐藏时间/指令小说清洗，流式导出双版 .md、动图 .html、印刷 PDF、Word .doc、配音台本 .xlsx 与海豹 .txt。",
    },
    {
        "block": "板块三 · 写作、多选与多级世界书（按需懒加载房间）",
        "tag": "BLOCK 3",
        "backend": "backend/block3_writing_routes.py  +  backend/icon_manager.py (图标库)",
        "frontend": "static/index.html (#block3)  |  static/modules/room_block3.js  |  static/styles.css [SECTION 3]",
        "desc": "首屏 0 占用、点开或按 Ctrl+K 即载：负责多级世界书目录树、多选批量删除、阅读/编辑/双栏/所见即所得、可点圆形扇区命刻、20 版时光机历史与战役时间轴。",
    },
    {
        "block": "板块四 · 挂载库、云文档与全平台 AI（独立房间）",
        "tag": "BLOCK 4",
        "backend": "backend/block4_ai_routes.py  +  backend/cloud_doc_importer.py  +  backend/agy_bridge.py  +  backend/doc_ingestor.py",
        "frontend": "static/index.html (#rightStage, #cloudDocModal)  |  static/modules/room_block4.js  |  static/styles.css [SECTION 4]",
        "desc": "负责多层云文档递归直读刷新、挂载 Log 选择栏、世界书整夹挂载、独立子车间规则书/表格解析，以及 12 平台零门槛 AI 流式对话与一键写回。",
    },
    {
        "block": "关于、图标裁剪器与保密社区中心（按需懒加载房间）",
        "tag": "ABOUT & LOGS",
        "backend": "backend/about_routes.py  +  backend/icon_manager.py  +  backend/logger_setup.py  +  backend/version_info.py",
        "frontend": "static/index.html (#blockAbout, #communityPortalModal)  |  static/modules/room_about.js",
        "desc": "首屏 0 占用、按需点亮：负责 1:1 图标裁剪画布与三端图标同步、防爬混淆官方交流群与问题反馈保密弹窗、永久锁定 GitHub 自动更新与分级系统日志排错。",
    },
]


def parse_semver_tuple(ver_str: str) -> tuple[int, ...]:
    """Parse version string like 'v1.0.3' into comparable integer tuple `(1, 0, 3)`."""
    s = str(ver_str or "").strip().lstrip("vV")
    if not s:
        return (0, 0, 0)
    nums = [int(p) for p in re.findall(r"\d+", s.split("-")[0])]
    if not nums:
        return (0, 0, 0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums[:4])


def load_github_config() -> dict[str, Any]:
    """Return permanently locked official GitHub repository & update-check configuration."""
    return {
        "repo_url": OFFICIAL_GITHUB_REPO_URL,
        "branch": OFFICIAL_GITHUB_BRANCH,
        "releases_url": OFFICIAL_GITHUB_RELEASES_URL,
        "releases_api_url": OFFICIAL_GITHUB_RELEASES_API_URL,
        "issues_url": OFFICIAL_GITHUB_ISSUES_URL,
        "author": "Aerisfengling",
        "license": "GPL-3.0",
        "locked": True,
    }


def save_github_config(updates: dict[str, Any] | None = None) -> dict[str, Any]:
    """GitHub repository URL is permanently locked in v1.0.3+; modifications are disallowed."""
    return load_github_config()


def _probe_latest_tag_via_html_redirect() -> tuple[str, str]:
    """Rate-limit-free fallback: follow `github.com/.../releases/latest` 302 redirect to `.../releases/tag/vX.Y.Z`."""
    opener = urllib.request.build_opener()
    req = urllib.request.Request(
        OFFICIAL_GITHUB_RELEASES_LATEST_URL,
        headers={"User-Agent": f"TrpgIsAllYouNeed-Updater/{APP_VERSION}"},
    )
    with opener.open(req, timeout=7) as resp:
        final_url = str(resp.geturl() or "")
    m = re.search(r"/releases/tag/([^/?#]+)", final_url)
    if m:
        raw_tag = urllib.request.unquote(m.group(1)).strip()
        return raw_tag.lstrip("vV"), final_url
    return "", OFFICIAL_GITHUB_RELEASES_URL


def check_github_release_update() -> dict[str, Any]:
    """Query official locked GitHub Releases (`REST API` primary + `302 redirect` rate-limit fallback)."""
    cfg = load_github_config()
    local_tup = parse_semver_tuple(APP_VERSION)
    latest_tag = ""
    release_title = ""
    release_notes = ""
    html_url = OFFICIAL_GITHUB_RELEASES_URL

    try:
        req = urllib.request.Request(
            OFFICIAL_GITHUB_RELEASES_API_URL,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"TrpgIsAllYouNeed-Updater/{APP_VERSION}",
            },
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            rel = json.loads(resp.read().decode("utf-8"))
        latest_tag = str(rel.get("tag_name") or "").lstrip("vV").strip()
        release_title = str(rel.get("name") or "").strip()
        release_notes = str(rel.get("body") or "").strip()[:800]
        html_url = str(rel.get("html_url") or OFFICIAL_GITHUB_RELEASES_URL)
    except urllib.error.HTTPError as he:
        if he.code == 404:
            return {
                "ok": True,
                "configured": True,
                "locked": True,
                "current_version": APP_VERSION,
                "latest_version": APP_VERSION,
                "has_update": False,
                "release_url": OFFICIAL_GITHUB_RELEASES_URL,
                "message": f"已连通官方 GitHub 仓库（当前 v{APP_VERSION} 已是最新版本）。",
            }
        # Fallback to zero-rate-limit HTML redirect check (e.g. when shared IP hits GitHub API 403 rate limit)
        try:
            latest_tag, html_url = _probe_latest_tag_via_html_redirect()
        except Exception:
            return {
                "ok": False,
                "configured": True,
                "locked": True,
                "current_version": APP_VERSION,
                "error": f"GitHub 接口响应异常 (HTTP {he.code})",
            }
    except Exception as exc:
        try:
            latest_tag, html_url = _probe_latest_tag_via_html_redirect()
        except Exception:
            return {
                "ok": False,
                "configured": True,
                "locked": True,
                "current_version": APP_VERSION,
                "error": f"连接 GitHub 检查更新失败: {exc}",
            }

    if not latest_tag:
        return {
            "ok": True,
            "configured": True,
            "locked": True,
            "current_version": APP_VERSION,
            "latest_version": APP_VERSION,
            "has_update": False,
            "release_url": OFFICIAL_GITHUB_RELEASES_URL,
            "message": f"当前 v{APP_VERSION} 已是最新版本。",
        }

    remote_tup = parse_semver_tuple(latest_tag)
    has_upd = remote_tup > local_tup
    return {
        "ok": True,
        "configured": True,
        "locked": True,
        "current_version": APP_VERSION,
        "latest_version": latest_tag,
        "has_update": has_upd,
        "release_title": release_title or f"{APP_NAME} v{latest_tag}",
        "release_url": html_url,
        "release_notes": release_notes,
        "message": (
            f"发现新版本 v{latest_tag}（当前版本 v{APP_VERSION}），可前往官方 GitHub 下载更新！"
            if has_upd
            else f"当前 v{APP_VERSION} 已是最新版本（GitHub 最新 Release: v{latest_tag}）。"
        ),
    }
