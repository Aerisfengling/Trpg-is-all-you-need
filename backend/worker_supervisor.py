"""=============================================================================
【独立后台小车间总管 · WORKER SUPERVISOR】按需子进程隔离与防孤儿守护 (`backend/worker_supervisor.py`)
=============================================================================
设计目标（对应「分房通电改造 · 办法 1」）：
  1. 平时 0 常驻子进程、0 额外内存；仅在解析大型规则书/Office 文档、印刷长篇 PDF 或未来压制 Replay 视频时按需拉起；
  2. 任务结束子进程立即退出，吃掉的数百 MB 堆内存 100% 归还系统，且彻底避开主服务 GIL 卡顿与异常连坐崩溃；
  3. 严格防孤儿进程与零黑框：
     - 统一使用 `CREATE_NO_WINDOW (0x08000000)` 杜绝任何命令行黑框闪烁；
     - Windows 内核级 `Job Object` (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) 绑定（完整 64 位 `ctypes` 签名），
       哪怕主程序遭断电/任务管理器强杀，操作系统内核也会在 0ms 内自动回收所有子进程；
     - 双重保险：超时自动 `taskkill /F /T` 杀进程树 + 注册 `window_guard` 优雅退出钩子。
"""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import weakref

from backend.logger_setup import get_block_logger

log = get_block_logger("core")

STUDIO_ROOT = Path(__file__).resolve().parent.parent
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JobObjectExtendedLimitInformation = 9


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _resolve_consoleless_python_exe() -> str:
    """Resolve `python.exe` (paired with `CREATE_NO_WINDOW`) even when parent runs under `pythonw.exe`."""
    cur = Path(sys.executable).resolve()
    if cur.name.lower() == "pythonw.exe":
        sibling = cur.with_name("python.exe")
        if sibling.is_file():
            return str(sibling)
    return str(cur)


class WorkerSupervisor:
    """Manages ephemeral, memory-reclaiming background worker subprocesses with Win32 Job Object protection."""

    def __init__(self, max_concurrency: int = 2) -> None:
        self._max_concurrency = max(1, int(max_concurrency))
        self._sems_by_loop: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = weakref.WeakKeyDictionary()
        self._lock = threading.RLock()
        self._active_pids: set[int] = set()
        self._total_completed = 0
        self._total_failed = 0
        self._last_task_name = ""
        self._last_elapsed_ms = 0.0
        self._shutting_down = False
        self._job_handle: int | None = None
        self._k32: Any = None
        self._init_win32_job_object()

    def _init_win32_job_object(self) -> None:
        if sys.platform != "win32":
            return
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            k32.CreateJobObjectW.restype = wintypes.HANDLE

            k32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            k32.SetInformationJobObject.restype = wintypes.BOOL

            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE

            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL

            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL

            h_job = k32.CreateJobObjectW(None, None)
            if not h_job:
                return
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = k32.SetInformationJobObject(
                h_job,
                JobObjectExtendedLimitInformation,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                k32.CloseHandle(h_job)
                return
            self._k32 = k32
            self._job_handle = int(h_job)
        except Exception as exc:
            log.warning("初始化 Win32 Job Object 防孤儿守护略过: %s", exc)

    def _bind_pid_to_job(self, pid: int) -> bool:
        if sys.platform != "win32" or not self._job_handle or not self._k32 or pid <= 0:
            return False
        PROCESS_SET_QUOTA = 0x0100
        PROCESS_TERMINATE = 0x0001
        h_proc = self._k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, int(pid))
        if not h_proc:
            return False
        try:
            return bool(self._k32.AssignProcessToJobObject(wintypes.HANDLE(self._job_handle), h_proc))
        finally:
            self._k32.CloseHandle(h_proc)

    def _kill_pid_tree_sync(self, pid: int) -> None:
        if pid <= 0:
            return
        try:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW,
                    timeout=5,
                )
            else:
                os.kill(pid, 9)
        except Exception:
            pass

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        sem = self._sems_by_loop.get(loop)
        if sem is None:
            sem = asyncio.Semaphore(self._max_concurrency)
            self._sems_by_loop[loop] = sem
        return sem

    def get_status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            active_cnt = len(self._active_pids)
            return {
                "active_workers": active_cnt,
                "max_concurrency": self._max_concurrency,
                "resident_idle_ram_mb": 0,
                "state_label": f"干活中 ({active_cnt} 个小工兵运行中)" if active_cnt else "空闲睡眠中（0 常驻内存）",
                "job_object_guarded": bool(self._job_handle),
                "total_completed": self._total_completed,
                "total_failed": self._total_failed,
                "last_task_name": self._last_task_name,
                "last_elapsed_ms": round(self._last_elapsed_ms, 1),
            }

    async def run_task(
        self,
        task_name: str,
        payload: dict[str, Any],
        timeout_sec: float = 120.0,
    ) -> dict[str, Any]:
        """Run `task_name` inside an isolated ephemeral Python worker subprocess and return its `result` dict."""
        if self._shutting_down:
            raise RuntimeError("工作台正在关闭，已停止拉起新的后台工兵任务")

        sem = self._get_semaphore()
        async with sem:
            t0 = time.perf_counter()
            py_exe = _resolve_consoleless_python_exe()
            tmp_dir = Path(tempfile.mkdtemp(prefix="trpg_worker_"))
            in_file = tmp_dir / "req.json"
            out_file = tmp_dir / "res.json"
            proc: asyncio.subprocess.Process | None = None
            pid = 0
            try:
                req_json = json.dumps({"task": task_name, "payload": payload}, ensure_ascii=False)
                await asyncio.to_thread(in_file.write_text, req_json, "utf-8")
                env = os.environ.copy()
                env["PYTHONUTF8"] = "1"
                env["PYTHONDONTWRITEBYTECODE"] = "1"

                proc = await asyncio.create_subprocess_exec(
                    py_exe,
                    "-m",
                    "backend.worker_tasks",
                    str(in_file),
                    str(out_file),
                    cwd=str(STUDIO_ROOT),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                    creationflags=CREATE_NO_WINDOW,
                )
                pid = int(proc.pid or 0)
                if pid > 0:
                    self._bind_pid_to_job(pid)
                    with self._lock:
                        self._active_pids.add(pid)

                try:
                    _stdout, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
                except asyncio.TimeoutError:
                    await asyncio.to_thread(self._kill_pid_tree_sync, pid)
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except Exception:
                        pass
                    raise TimeoutError(f"后台独立工兵执行「{task_name}」超时 ({int(timeout_sec)}s)，已安全终止该子车间，主程序不受影响")
                except asyncio.CancelledError:
                    await asyncio.to_thread(self._kill_pid_tree_sync, pid)
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except Exception:
                        pass
                    raise

                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                if not out_file.is_file():
                    err_tail = (stderr_bytes or b"").decode("utf-8", errors="replace").strip()[-400:]
                    raise RuntimeError(
                        f"后台独立工兵异常退出 (code={proc.returncode}){': ' + err_tail if err_tail else ''}"
                    )

                raw_out = await asyncio.to_thread(out_file.read_text, "utf-8")
                resp = json.loads(raw_out)
                if not resp.get("ok"):
                    raise RuntimeError(str(resp.get("error") or "后台工兵任务失败"))

                with self._lock:
                    self._total_completed += 1
                    self._last_task_name = task_name
                    self._last_elapsed_ms = elapsed_ms
                log.info("独立小工兵完成任务 [%s] (pid=%d, %.1fms，内存已随进程退出释放)", task_name, pid, elapsed_ms)
                return resp["result"]
            except Exception:
                with self._lock:
                    self._total_failed += 1
                    self._last_task_name = task_name
                raise
            finally:
                if pid > 0:
                    with self._lock:
                        self._active_pids.discard(pid)
                    if proc is not None and proc.returncode is None:
                        await asyncio.to_thread(self._kill_pid_tree_sync, pid)
                        try:
                            await asyncio.wait_for(proc.wait(), timeout=2.0)
                        except Exception:
                            pass
                await asyncio.to_thread(shutil.rmtree, tmp_dir, True)

    def shutdown_sync(self) -> None:
        """Terminate all running worker subprocesses immediately during studio shutdown."""
        self._shutting_down = True
        with self._lock:
            pids = list(self._active_pids)
            self._active_pids.clear()
            job_h = self._job_handle
            self._job_handle = None
        for pid in pids:
            self._kill_pid_tree_sync(pid)
        if sys.platform == "win32" and job_h and self._k32:
            try:
                # Closing a Job Object handle with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE immediately terminates all bound processes!
                self._k32.CloseHandle(wintypes.HANDLE(job_h))
            except Exception:
                pass


WORKER_SUPERVISOR = WorkerSupervisor(max_concurrency=2)
