# 第三方开源组件声明与上游致谢 (Third-Party Notices & Acknowledgments)

## 一、本项目版权与开源许可声明

**Trpg is all you need**  
Copyright (C) 2026 **风铃（亦称：洛璃 / 碳酸舍曲林）** & **亲爱的哈基米**

本项目整体采用 **[GNU General Public License v3.0 (GPL-3.0)](./LICENSE)** 协议开源发布：
- 您可以自由使用、研究、分享和修改本软件；
- 若您修改并重新分发本软件（或其包含本项目代码的衍生桌面端/程序包），**衍生作品必须同样以 `GPL-3.0` 协议完整开放源代码**，并保留原作者署名与本声明文件，禁止闭源套壳分发。

---

## 二、核心上游开源项目致谢（直接引用与扩展模块）

### 1. `Neko-Yukari/qq-readonly-mcp` (`MIT License`)
- **上游仓库**：https://github.com/Neko-Yukari/qq-readonly-mcp
- **使用范围**：本项目 `qq_mcp/server/` 目录下的 Windows QQNT (`9.9.x`) 零注入只读 SQLCipher 虚拟文件系统（`QQNTReadonlyVFS`）、本地内存密钥只读提取与 DPAPI 缓存基础架构（`crypto_vfs.py`、`qq_store.py`、`proto_40800.py`、`sender_index.py`、`mcp_server.py`、`cli.py`）源自 **Neko-Yukari** 开源的 `qq-readonly-mcp` 项目。
- **本项目在此基础上的扩展与修改**：新增了本地图片/表情包 `O(1)` 路径解析与高清原图自动升级（`media_resolver.py`）、海豹骰 `.log on ~ end` 自动切片、防误删动作台词的场外过滤、群名片角色状态栏实时追踪、跨任意盘符无 QQ 环境安全启动，以及三库独立生命周期 + WAL `Salt/Checkpoint` 自愈校验的毫秒级增量页缓存引擎。
- **上游原始许可证全文（MIT License）**：

```text
MIT License

Copyright (c) 2026

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## 三、运行时与打包依赖的开源组件声明

本项目的源码运行环境及 Windows 免安装绿色便携包（`runtime/`）使用了以下优秀的开源软件（均与 `GPL-3.0` 分发完全兼容，各组件版权归其各自作者所有）：

| 组件名称 | 用途简述 | 开源协议 | 项目主页 |
| :--- | :--- | :--- | :--- |
| **CPython (`3.11+ / 3.14`)** | 绿色便携包内置的 Python 官方解释器与标准库 | `PSF-2.0` (Python Software Foundation License v2) | https://www.python.org/ |
| **APSW** & **SQLite** | 自定义只读 SQLite VFS 虚拟文件系统底层驱动 | `OSI-Approved Permissive (MIT/BSD/Apache-2.0)` / `Public Domain` | https://github.com/rogerbinns/apsw |
| **PyCryptodome** | SQLCipher 数据库页 AES-256 只读内存解密 | `BSD-2-Clause` & `Unlicense` & `MIT` | https://github.com/Legrandin/pycryptodome |
| **Starlette** & **AnyIO** | 本地轻量异步 Web 路由与流式响应服务框架 | `BSD-3-Clause` / `MIT` | https://github.com/encode/starlette |
| **Uvicorn** (`Click` / `h11`) | 本地 ASGI 高性能服务容器 | `BSD-3-Clause` / `MIT` | https://github.com/encode/uvicorn |
| **websockets** | 本地异步通信与无头渲染控制组件 | `BSD-3-Clause` | https://github.com/python-websockets/websockets |
| **python-multipart** | 本地文件与图标上传表单流式解析 | `Apache-2.0` | https://github.com/Kludex/python-multipart |
| **Pillow (PIL Fork)** | 自定义图标裁剪转换、`.ico` 生成与超清静图流式瘦身 | `MIT-CMU` | https://github.com/python-pillow/Pillow |
| **pypdf** | 本地规则书 PDF 文本提取与页码定位解析 | `BSD-3-Clause` | https://github.com/py-pdf/pypdf |
| **deepseek-harness-sdk** & **Pydantic** | 纯 Python JSON-RPC 客户端（仅用于连接用户本机已安装的外部 `dsh` 命令行，**不包含亦不分发** `deepseek-harness-runtime-bin` 二进制载荷） | `MIT` | https://github.com/deepseek-ai/deepseek-harness |

> **纯净开源分发说明**：绿色便携版严格采用白名单构建，仅包含上述与 `GPL-3.0` 100% 兼容的纯开源组件（各组件的原始 `LICENSE` 均完整保留于 `runtime/Lib/site-packages/*.dist-info/licenses/` 中），不捆绑任何第三方闭源或专有二进制运行时。

---

## 四、跑团社区生态致谢

- 感谢 **[海豹骰 (SealDice)](https://github.com/sealdice/sealdice-core)** 等中文 TRPG 开源骰娘社区沉淀的 `.log on / .log end`、`.st`、`.r` 等跑团通用指令与标准文本日志约定（本项目仅实现日志文本格式的兼容解析与导出，未包含其代码）。
