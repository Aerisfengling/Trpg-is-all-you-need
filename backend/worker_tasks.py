"""=============================================================================
【独立后台小车间 · WORKER TASKS】子进程重体力活执行入口 (`backend/worker_tasks.py`)
=============================================================================
由 `backend/worker_supervisor.py` 按需拉起（无黑框 `CREATE_NO_WINDOW` + Win32 Job Object 防孤儿绑定），
任务执行完毕立刻退出进程，将解析大型 PDF/Office 文档、无头印刷 PDF 或未来压制 Replay 视频吃掉的
数百 MB 内存 100% 归还操作系统，且绝不占用主界面 Python GIL 或连累主服务崩溃。

调用约定：
  python.exe -m backend.worker_tasks <input_json_path> <output_json_path>
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import traceback
from typing import Any

STUDIO_ROOT = Path(__file__).resolve().parent.parent
for _cand in (
    STUDIO_ROOT,
    STUDIO_ROOT.parent / "qq-trpg-mcp",
    STUDIO_ROOT / "qq_mcp",
):
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))


def _task_ping(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "pong": True,
        "worker_pid": __import__("os").getpid(),
        "echo": payload.get("echo", ""),
    }


def _task_ingest_document(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse heavy PDF / DOCX / XLSX / DOC / TXT in an isolated subprocess.
    If `output_md_path` is provided, writes extracted text directly to disk so multi-MB text never bloats IPC."""
    from backend.doc_ingestor import ingest_file

    src = Path(str(payload["file_path"])).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"待解析文件不存在: {src.name}")

    parsed = ingest_file(src)
    out_md_raw = str(payload.get("output_md_path") or "").strip()
    return_text = bool(payload.get("return_text", not bool(out_md_raw)))

    if out_md_raw:
        out_md = Path(out_md_raw).resolve()
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(parsed["text"], encoding="utf-8")

    res: dict[str, Any] = {
        "doc_kind": parsed["doc_kind"],
        "page_count": parsed["page_count"],
        "char_count": parsed["char_count"],
        "line_count": parsed["line_count"],
        "preview": parsed["preview"],
    }
    if return_text:
        res["text"] = parsed["text"]
    return res


def _task_render_pdf(payload: dict[str, Any]) -> dict[str, Any]:
    """Run headless Chromium A4 vector PDF stream printing in an isolated worker process."""
    from backend.log_renderer import render_html_file_to_pdf_file_async

    html_p = Path(str(payload["html_path"])).resolve()
    out_pdf_p = Path(str(payload["out_pdf_path"])).resolve()
    doc_title = str(payload.get("doc_title") or "跑团文档")
    if not html_p.is_file():
        raise FileNotFoundError("待打印的临时 HTML 文件不存在")
    out_pdf_p.parent.mkdir(parents=True, exist_ok=True)
    written_bytes = asyncio.run(render_html_file_to_pdf_file_async(html_p, out_pdf_p, doc_title=doc_title))
    return {"written_bytes": int(written_bytes), "out_pdf_path": str(out_pdf_p)}


_TASK_DISPATCH = {
    "ping": _task_ping,
    "ingest_document": _task_ingest_document,
    "render_pdf": _task_render_pdf,
}


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        return 2
    in_path = Path(argv[1])
    out_path = Path(argv[2])
    try:
        req = json.loads(in_path.read_text(encoding="utf-8"))
        task_name = str(req.get("task") or "").strip()
        payload = req.get("payload") if isinstance(req.get("payload"), dict) else {}
        fn = _TASK_DISPATCH.get(task_name)
        if fn is None:
            raise ValueError(f"未知的后台工兵任务类型: {task_name}")
        result = fn(payload)
        out_path.write_text(json.dumps({"ok": True, "result": result}, ensure_ascii=False), encoding="utf-8")
        return 0
    except Exception as exc:
        err_obj = {
            "ok": False,
            "error": str(exc),
            "error_type": type(exc).__name__,
            "trace": traceback.format_exc()[-1200:],
        }
        try:
            out_path.write_text(json.dumps(err_obj, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
