"""=============================================================================
`Trpg is all you need` — 免装 Python 绿色便携发布版一键打包器 (`build_portable_release.py`)
=============================================================================
解决痛点 #01（朋友电脑没装 Python 如何双击即用 & 绝对不泄露作者个人世界书/聊天记录/密钥）：
  1. 自动提取当前虚拟环境对应的基础 Python 解释器核心 + 已安装的第三方依赖 (`runtime/`)，清除 `pyvenv.cfg` 硬编码路径，让没有装 Python 的 Windows 10/11 电脑解压即可离线运行；
  2. 使用 Windows 内置 `.NET Framework csc.exe` 编译零黑框原生启动器 `Trpg is all you need.exe`；
  3. 严格执行【白名单隐私脱敏】：
     - 保留：`backend/`、`static/`、`qq_mcp/server/`、16 款预设高清图标库、以及「规则书资料」永久内置六大标准体系空目录 (`DND5 / COC7th / 无限 / FU / 匕首之心 / 写作学习资源`)；
     - 彻底剥离：作者个人 `workspace/lore` 世界书、`logs` 跑团记录、`drafts` 草稿、`assets/qq_avatars` 头像缓存、`uploads_*` 上传文件、`config/agy_settings.json` 加密 API Key、`qq_chat_prefs.json`、`group_profiles.json`、`keys_*.json` 数据库密钥缓存与 `system_logs/`！

用法：
  - 仅校验脱敏清单与运行时结构（极速预检，不拷贝大文件）：
      python build_portable_release.py --dry-run
  - 生成完整免装 Python 绿色版文件夹（默认输出到 `dist_portable/Trpg is all you need`）：
      python build_portable_release.py
  - 生成完整绿色版并自动压缩为可发群友的 `.zip`：
      python build_portable_release.py --zip
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

STUDIO_ROOT = Path(__file__).resolve().parent
if str(STUDIO_ROOT) not in sys.path:
    sys.path.insert(0, str(STUDIO_ROOT))

from backend.preset_icons import PRESET_SPECS, ensure_preset_icons  # noqa: E402
from backend.state import BUILTIN_RULEBOOK_SUBFOLDERS  # noqa: E402
from backend.version_info import APP_NAME, APP_VERSION  # noqa: E402

CSC_CANDIDATES = [
    Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
    Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
]

# Files NEVER allowed in any distributed package (Defense-in-Depth privacy blacklist)
PRIVACY_FORBIDDEN_PATTERNS = (
    "ai_settings.json",
    "agy_settings.json",
    "ls_session_dpapi.json",
    ".runtime_token",
    "qq_chat_prefs.json",
    "group_profiles.json",
    "uploads_index.json",
    "studio_settings.json",
    "extensions_state.json",
    "github_config.json",
    "parsed_cache",
    "all_keys.json",
    "sender_index.sqlite",
    ".sqlite",
    "keys_",
    "trpg_studio.log",
    "error.log",
    "__editable__",
    "tts_config.json",
    "extension_data",
)

# Pure open-source runtime package whitelist (`GPL-3.0` compatible: MIT / BSD / Apache-2.0 / PSF-2.0 ONLY;
# excludes `deepseek_harness_runtime*`, `google*`, `pytest*`, `pywin32*`, `cryptography*`, and dev tools!)
PORTABLE_ALLOWED_PKG_PREFIXES = (
    "starlette",
    "uvicorn",
    "anyio",
    "sniffio",
    "idna",
    "h11",
    "click",
    "colorama",
    "typing_extensions",
    "typing_inspection",
    "annotated_types",
    "multipart",
    "python_multipart",
    "pil",
    "pillow",
    "websockets",
    "crypto",
    "pycryptodome",
    "apsw",
    "pypdf",
    "deepseek_harness",
    "deepseek_harness_sdk",
    "pydantic",
    "pydantic_core",
    "edge_tts",
    "aiohappyeyeballs",
    "aiohttp",
    "aiosignal",
    "attr",
    "attrs",
    "frozenlist",
    "multidict",
    "propcache",
    "yarl",
    "certifi",
    "tabulate",
    "srt",
)

PORTABLE_EXCLUDED_PKG_PREFIXES = (
    "deepseek_harness_runtime",
    "cryptography",
    "google",
    "pytest",
    "_pytest",
    "pluggy",
    "pywin32",
    "win32",
    "pythonwin",
    "__editable__",
)


def _is_whitelisted_site_package(name: str) -> bool:
    low = name.lower()
    if low.endswith(".pth") or any(low.startswith(ex) for ex in PORTABLE_EXCLUDED_PKG_PREFIXES):
        return False
    for p in PORTABLE_ALLOWED_PKG_PREFIXES:
        if low == p or low == f"{p}.py" or low.startswith((f"{p}-", f"{p}.cp", f"{p}.abi")):
            return True
    return False


def find_csc_compiler() -> Path | None:
    for p in CSC_CANDIDATES:
        if p.is_file():
            return p
    return None


def resolve_base_python_home() -> Path:
    """Locate the base Python installation directory behind the current interpreter or venv."""
    base_prefix = Path(getattr(sys, "base_prefix", sys.prefix)).resolve()
    if (base_prefix / "python.exe").is_file():
        return base_prefix
    cfg = Path(sys.executable).resolve().parent.parent / "pyvenv.cfg"
    if cfg.is_file():
        for ln in cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
            if ln.strip().lower().startswith("home"):
                val = ln.split("=", 1)[1].strip()
                if Path(val, "python.exe").is_file():
                    return Path(val).resolve()
    return Path(sys.executable).resolve().parent


def resolve_mcp_server_dir() -> Path:
    for cand in (
        STUDIO_ROOT / "qq_mcp" / "server",
        STUDIO_ROOT.parent / "qq-trpg-mcp" / "server",
    ):
        if (cand / "qq_store.py").is_file():
            return cand.resolve()
    raise FileNotFoundError("未找到 qq_mcp/server 或 qq-trpg-mcp/server 目录")


def compile_native_exe(cs_path: Path, out_exe: Path, ico_path: Path) -> None:
    csc = find_csc_compiler()
    if not csc:
        raise RuntimeError("未找到 Windows 内置 .NET Framework csc.exe 编译器")
    out_exe.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(csc),
        "/nologo",
        "/optimize+",
        "/target:winexe",
        f"/out:{out_exe}",
        f"/win32icon:{ico_path}",
        "/r:System.Windows.Forms.dll",
        str(cs_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not out_exe.is_file():
        raise RuntimeError(f"编译 .exe 启动器失败: {res.stdout}\n{res.stderr}")


def copy_embedded_python_runtime(dst_runtime: Path) -> int:
    """Bundle standalone Python interpreter + stdlib + venv site-packages into `dst_runtime/`."""
    base_home = resolve_base_python_home()
    venv_site = Path(sys.prefix).resolve() / "Lib" / "site-packages"
    base_site = base_home / "Lib" / "site-packages"
    active_site = venv_site if venv_site.is_dir() else base_site

    dst_runtime.mkdir(parents=True, exist_ok=True)
    copied = 0

    # 1. Core executables & DLLs (`python.exe`, `pythonw.exe`, `python3*.dll`, `vcruntime*.dll`)
    for item in base_home.iterdir():
        if item.is_file() and item.suffix.lower() in {".exe", ".dll", ".pyd", ".cat", ".manifest"}:
            if item.name.lower().startswith(("python", "vcruntime", "libcrypto", "libssl", "libffi", "sqlite")):
                shutil.copy2(item, dst_runtime / item.name)
                copied += 1

    # 2. DLLs folder (excluding heavy Tcl/Tk GUI unused by headless/web studio)
    src_dlls = base_home / "DLLs"
    if src_dlls.is_dir():
        dst_dlls = dst_runtime / "DLLs"
        dst_dlls.mkdir(parents=True, exist_ok=True)
        for item in src_dlls.iterdir():
            if item.is_file() and not item.name.lower().startswith(("tcl", "tk", "_tkinter")):
                shutil.copy2(item, dst_dlls / item.name)
                copied += 1

    # 3. Standard Library (`Lib/`, skipping `test`, `tkinter`, `idlelib`, `turtledemo`, `site-packages`, `__pycache__`)
    skip_stdlib = {"site-packages", "test", "tests", "tkinter", "idlelib", "turtledemo", "ensurepip", "__pycache__"}
    src_lib = base_home / "Lib"
    dst_lib = dst_runtime / "Lib"
    for root, dirs, files in os.walk(src_lib):
        rel = Path(root).relative_to(src_lib)
        if rel.parts and rel.parts[0] in skip_stdlib:
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if d not in skip_stdlib]
        target_dir = dst_lib / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for fn in files:
            if fn.endswith((".pyc", ".pyo")):
                continue
            shutil.copy2(Path(root) / fn, target_dir / fn)
            copied += 1

    # 4. Pure open-source third-party runtime packages (`Lib/site-packages`, strict GPL-3.0-compatible whitelist!)
    dst_sp = dst_lib / "site-packages"
    dst_sp.mkdir(parents=True, exist_ok=True)
    for item in active_site.iterdir():
        if not _is_whitelisted_site_package(item.name):
            continue
        target_p = dst_sp / item.name
        if item.is_dir():
            shutil.copytree(
                item,
                target_p,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )
            copied += 1
        elif item.is_file():
            shutil.copy2(item, target_p)
            copied += 1

    # Ensure NO `pyvenv.cfg` exists so portable `runtime\pythonw.exe` is 100% self-contained!
    (dst_runtime / "pyvenv.cfg").unlink(missing_ok=True)
    return copied


def build_release(out_root: Path, make_zip: bool = False, dry_run: bool = False, keep_custom_icon: bool = False) -> dict[str, object]:
    # Pre-build Gate: Dual-repo core `.py` SHA256 sync check (fail-fast if Studio vs qq-trpg-mcp drifted)
    from scripts.check_dual_repo_sync import check_dual_repo_sync

    sync_res = check_dual_repo_sync()
    if not sync_res.get("ok"):
        diff_desc = "; ".join(
            f"{d['file']}({d.get('reason')}: studio={d.get('studio_sha256','-')} vs mcp={d.get('standalone_sha256','-')})"
            for d in (sync_res.get("diffs") or [])
        )
        raise RuntimeError(
            f"双仓库版本一致性校验红灯拦停！发现核心文件漂移: {diff_desc}。"
            "请先运行 `python scripts/check_dual_repo_sync.py` 核对差异，确认后可加 `--sync-from-studio` 同步再打包。"
        )

    base_home = resolve_base_python_home()
    mcp_server_dir = resolve_mcp_server_dir()
    cs_file = STUDIO_ROOT / "config" / "launcher_win32.cs"
    csc = find_csc_compiler()

    preset_filenames = [fn for fn, *_rest in PRESET_SPECS]
    builtin_rule_dirs = [rel for rel, _ic in BUILTIN_RULEBOOK_SUBFOLDERS]

    plan = {
        "app_name": APP_NAME,
        "version": APP_VERSION,
        "dual_repo_sync": sync_res.get("status", "ok"),
        "base_python_home": str(base_home),
        "mcp_server_dir": str(mcp_server_dir),
        "csc_compiler": str(csc) if csc else "",
        "output_dir": str((out_root / APP_NAME).resolve()),
        "preset_icons_count": len(preset_filenames),
        "builtin_rulebook_folders": builtin_rule_dirs,
        "privacy_stripped": list(PRIVACY_FORBIDDEN_PATTERNS) + ["workspace/lore/*", "workspace/logs/*", "workspace/drafts/*", "workspace/assets/*"],
    }
    if dry_run:
        return {"ok": True, "dry_run": True, **plan}

    pkg_dir = out_root / APP_NAME
    if pkg_dir.exists():
        shutil.rmtree(pkg_dir)
    pkg_dir.mkdir(parents=True, exist_ok=True)

    # 1. Copy clean application source (`backend/`, `static/`, `launch_studio.py`, `启动跑团工作台.bat`, docs)
    shutil.copytree(
        STUDIO_ROOT / "backend",
        pkg_dir / "backend",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    shutil.copytree(STUDIO_ROOT / "static", pkg_dir / "static")
    for root_fn in ("launch_studio.py", "启动跑团工作台.bat", "用默认浏览器打开.bat", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "requirements.txt", "CHANGELOG.md", "ARCHITECTURE.md", ".gitignore"):
        src_f = STUDIO_ROOT / root_fn
        if src_f.is_file():
            shutil.copy2(src_f, pkg_dir / root_fn)

    # 2. Copy `qq-trpg-mcp/server` into `qq_mcp/server` (excluding any `keys_*.json` DPAPI key cache!)
    shutil.copytree(
        mcp_server_dir,
        pkg_dir / "qq_mcp" / "server",
        ignore=shutil.ignore_patterns(
            "__pycache__",
            "*.pyc",
            "keys_*.json",
            "all_keys.json",
            "sender_index.sqlite*",
            "*.sqlite*",
            "*.db",
            "*.log",
        ),
    )
    (pkg_dir / "qq_mcp" / "__init__.py").write_text("", encoding="utf-8")
    if (STUDIO_ROOT / "qq_mcp" / "LICENSE").is_file():
        shutil.copy2(STUDIO_ROOT / "qq_mcp" / "LICENSE", pkg_dir / "qq_mcp" / "LICENSE")

    # 3. Prepare clean `config/` + neutral default emblem icon (unless `--keep-custom-icon` is explicitly passed)
    (pkg_dir / "config").mkdir(parents=True, exist_ok=True)
    shutil.copy2(cs_file, pkg_dir / "config" / "launcher_win32.cs")
    if keep_custom_icon and (STUDIO_ROOT / "config" / "app_icon.ico").is_file():
        for ic_fn in ("app_icon.ico", "app_icon.png"):
            if (STUDIO_ROOT / "config" / ic_fn).is_file():
                shutil.copy2(STUDIO_ROOT / "config" / ic_fn, pkg_dir / "config" / ic_fn)
    else:
        from backend.icon_manager import ICO_SIZES, _bleed_rgb_into_transparent_pixels, _generate_default_emblem

        default_im = _bleed_rgb_into_transparent_pixels(_generate_default_emblem(512))
        default_im.resize((256, 256)).save(pkg_dir / "config" / "app_icon.png", format="PNG")
        default_im.save(pkg_dir / "config" / "app_icon.ico", format="ICO", sizes=ICO_SIZES)

    # 4. Seed ONLY the 16 built-in preset icons in `图标库/` (no personal uploaded photos!)
    ensure_preset_icons(pkg_dir / "图标库")

    # 5. Create empty workspace modules + permanent built-in `规则书资料` 6 standard subfolders + starter welcome note
    for mod in ("lore", "rulebooks", "drafts", "characters", "clocks", "logs", "assets", "uploads_raw", "uploads_parsed"):
        (pkg_dir / "workspace" / mod).mkdir(parents=True, exist_ok=True)
    (pkg_dir / "extensions").mkdir(parents=True, exist_ok=True)
    (pkg_dir / "extensions" / ".keep").write_text("Optional sandboxed extension bay for Trpg is all you need.\n", encoding="utf-8")
    for rb_rel, _ic in BUILTIN_RULEBOOK_SUBFOLDERS:
        rb_dir = pkg_dir / "workspace" / rb_rel
        rb_dir.mkdir(parents=True, exist_ok=True)
        (rb_dir / ".keep").write_text("Permanent built-in rulebook folder for Trpg is all you need.\n", encoding="utf-8")
    (pkg_dir / "workspace" / "drafts" / "欢迎使用_快速上手指南.md").write_text(
        f"# 欢迎使用《{APP_NAME}》 (v{APP_VERSION})\n\n"
        "- **免装 Python 开箱即用**：双击根目录的 `Trpg is all you need.exe` 即可无黑框打开独立工作台窗口。\n"
        "- **零门槛连接 AI**：点击右侧 AI 栏顶部的「设置」，推荐点选 **智谱清言 GLM（`glm-4-flash` 永久免费）** 或 **硅基流动 / DeepSeek** 卡片粘贴 Key；若不想注册任何 Key，也可直接点发送键旁的 **「📋 打包去网页AI」**！\n"
        "- **内置技巧**：按 `Ctrl + K` 全局秒搜设定；在编辑器直接 `Ctrl + V` 粘贴截图；点击下方命刻左键 `+1` / 右键 `-1`：\n\n"
        "### 【命刻】初探跑团工作台 `1 / 6`\n",
        encoding="utf-8",
    )

    # 6. Compile native windowless `Trpg is all you need.exe`
    compile_native_exe(
        cs_path=pkg_dir / "config" / "launcher_win32.cs",
        out_exe=pkg_dir / f"{APP_NAME}.exe",
        ico_path=pkg_dir / "config" / "app_icon.ico",
    )

    # 7. Bundle embedded Python runtime (`runtime/`)
    runtime_files = copy_embedded_python_runtime(pkg_dir / "runtime")

    # 8. Cold-import smoke gate BEFORE final privacy audit (blocks broken builds!)
    portable_py = pkg_dir / "runtime" / "python.exe"
    if not portable_py.is_file():
        raise RuntimeError(f"成品包缺少内置解释器: {portable_py}")
    smoke_code = (
        "import sys; sys.path.insert(0, '.'); "
        "import backend.app_server; "
        "import backend.replay_studio; "
        "assert len(backend.replay_studio.REPLAY_STUDIO_ROUTES) > 0, 'REPLAY_STUDIO_ROUTES empty'; "
        "import edge_tts; "
        "import qq_mcp.server.qq_store; "
        "import qq_mcp.server.sender_index; "
        "import qq_mcp.server.crypto_vfs; "
        "import qq_mcp.server.media_resolver; "
        "print('COLD_IMPORT_OK')"
    )
    smoke_env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONPATH", "PYTHONHOME")}
    smoke_env["PYTHONNOUSERSITE"] = "1"
    smoke_env["PYTHONDONTWRITEBYTECODE"] = "1"
    smoke_res = subprocess.run(
        [str(portable_py), "-I", "-B", "-c", smoke_code],
        cwd=str(pkg_dir),
        env=smoke_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if smoke_res.returncode != 0 or "COLD_IMPORT_OK" not in (smoke_res.stdout or ""):
        raise RuntimeError(
            f"成品包冷导入冒烟门禁失败 (rc={smoke_res.returncode}):\n"
            f"STDOUT:\n{smoke_res.stdout}\nSTDERR:\n{smoke_res.stderr}"
        )

    # 8.5 Post-smoke cleanup & final privacy audit: strip any runtime/smoke side-effects
    smoke_logs_dir = pkg_dir / "system_logs"
    if smoke_logs_dir.exists():
        shutil.rmtree(smoke_logs_dir, ignore_errors=True)
    smoke_ext_data_dir = pkg_dir / "config" / "extension_data"
    if smoke_ext_data_dir.exists():
        shutil.rmtree(smoke_ext_data_dir, ignore_errors=True)
    for cache_dir in list(pkg_dir.rglob("__pycache__")):
        if cache_dir.is_dir():
            shutil.rmtree(cache_dir, ignore_errors=True)
    for p in list(pkg_dir.rglob("*")):
        if p.is_file() and (
            p.suffix.lower() in {".pyc", ".pyo"}
            or any(pat in p.name.lower() for pat in PRIVACY_FORBIDDEN_PATTERNS)
        ):
            p.unlink()

    zip_path_str = ""
    if make_zip:
        zip_p = out_root / f"{APP_NAME}_v{APP_VERSION}_Windows免安装绿色版.zip"
        with zipfile.ZipFile(zip_p, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fp in pkg_dir.rglob("*"):
                if fp.is_file():
                    zf.write(fp, fp.relative_to(out_root).as_posix())
        # Post-zip hard privacy assertion gate: guarantee ZERO forbidden files in the archive
        with zipfile.ZipFile(zip_p, "r") as zf:
            leaked = [
                name
                for name in zf.namelist()
                if any(pat in Path(name).name.lower() for pat in PRIVACY_FORBIDDEN_PATTERNS)
                or "/system_logs/" in f"/{name.lower()}"
                or "/extension_data/" in f"/{name.lower()}"
            ]
        if leaked:
            zip_p.unlink(missing_ok=True)
            raise RuntimeError(f"ZIP 成品隐私门禁拦截到敏感文件残留: {leaked}")
        zip_path_str = str(zip_p.resolve())

    return {
        "ok": True,
        "dry_run": False,
        "package_dir": str(pkg_dir.resolve()),
        "exe_path": str((pkg_dir / f"{APP_NAME}.exe").resolve()),
        "runtime_files": runtime_files,
        "zip_path": zip_path_str,
    }


def build_clean_github_source_repo(out_repo_dir: Path) -> dict[str, object]:
    """Generate a 100% privacy-sanitized, self-contained GitHub source repository folder (~2 MB, zero runtime/personal data)."""
    mcp_server_dir = resolve_mcp_server_dir()
    if out_repo_dir.exists():
        shutil.rmtree(out_repo_dir)
    out_repo_dir.mkdir(parents=True, exist_ok=True)

    shutil.copytree(
        STUDIO_ROOT / "backend",
        out_repo_dir / "backend",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    shutil.copytree(STUDIO_ROOT / "static", out_repo_dir / "static")
    for root_fn in (
        "launch_studio.py",
        "启动跑团工作台.bat",
        "用默认浏览器打开.bat",
        "build_portable_release.py",
        "README.md",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "requirements.txt",
        "CHANGELOG.md",
        "ARCHITECTURE.md",
        ".gitignore",
    ):
        src_f = STUDIO_ROOT / root_fn
        if src_f.is_file():
            shutil.copy2(src_f, out_repo_dir / root_fn)

    (out_repo_dir / "qq_mcp").mkdir(parents=True, exist_ok=True)
    (out_repo_dir / "qq_mcp" / "__init__.py").write_text("", encoding="utf-8")
    if (STUDIO_ROOT / "qq_mcp" / "LICENSE").is_file():
        shutil.copy2(STUDIO_ROOT / "qq_mcp" / "LICENSE", out_repo_dir / "qq_mcp" / "LICENSE")
    shutil.copytree(
        mcp_server_dir,
        out_repo_dir / "qq_mcp" / "server",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "keys_*.json", "all_keys.json", "*.db", "*.log"),
    )

    (out_repo_dir / "config").mkdir(parents=True, exist_ok=True)
    shutil.copy2(STUDIO_ROOT / "config" / "launcher_win32.cs", out_repo_dir / "config" / "launcher_win32.cs")

    ensure_preset_icons(out_repo_dir / "图标库")
    for rb_rel, _ic in BUILTIN_RULEBOOK_SUBFOLDERS:
        rb_dir = out_repo_dir / "workspace" / rb_rel
        rb_dir.mkdir(parents=True, exist_ok=True)
        (rb_dir / ".keep").write_text("Permanent built-in rulebook folder for Trpg is all you need.\n", encoding="utf-8")
    (out_repo_dir / "extensions").mkdir(parents=True, exist_ok=True)
    (out_repo_dir / "extensions" / ".keep").write_text("Optional sandboxed extension bay for Trpg is all you need.\n", encoding="utf-8")

    for p in out_repo_dir.rglob("*"):
        if p.is_file() and any(pat in p.name.lower() for pat in PRIVACY_FORBIDDEN_PATTERNS):
            p.unlink()

    total_files = sum(1 for p in out_repo_dir.rglob("*") if p.is_file())
    return {
        "source_repo_dir": str(out_repo_dir.resolve()),
        "source_repo_files": total_files,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build zero-Python privacy-sanitized portable release & clean GitHub source repo")
    parser.add_argument("--out", default=str(STUDIO_ROOT.parent / "dist_portable"), help="Output parent folder")
    parser.add_argument("--zip", action="store_true", help="Also create a distributable .zip archive for GitHub Releases")
    parser.add_argument("--source-repo", action="store_true", help="Also generate a clean privacy-sanitized GitHub source repo directory")
    parser.add_argument("--dry-run", action="store_true", help="Verify build manifest without copying runtime files")
    parser.add_argument("--keep-custom-icon", action="store_true", help="Keep current custom app icon instead of neutral emblem")
    args = parser.parse_args()

    import json

    out_p = Path(args.out)
    res = build_release(out_p, make_zip=args.zip, dry_run=args.dry_run, keep_custom_icon=args.keep_custom_icon)
    if args.source_repo and not args.dry_run:
        res.update(build_clean_github_source_repo(out_p / "GitHub_Clean_Repo"))
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
