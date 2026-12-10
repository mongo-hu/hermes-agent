"""Run a private reporting subprocess with a deadline and owned-tree cleanup.

Windows Job membership survives an early parent exit, unlike a later PID tree
lookup. No user browser or unrelated worker is ever assigned to this Job.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from typing import Any, Callable


class BoundedProcessCancelled(Exception):
    """The caller cancelled a private reporting process."""


class _WindowsJob:
    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes
        class Limits(ctypes.Structure):
            _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                        ("flags", wintypes.DWORD), ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t),
                        ("active_limit", wintypes.DWORD), ("affinity", ctypes.c_size_t),
                        ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]
        class Extended(ctypes.Structure):
            _fields_ = [("basic", Limits), ("io", ctypes.c_uint64 * 6),
                        ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t)]
        class Accounting(ctypes.Structure):
            _fields_ = [("user", ctypes.c_int64), ("kernel", ctypes.c_int64),
                        ("period_user", ctypes.c_int64), ("period_kernel", ctypes.c_int64),
                        ("faults", wintypes.DWORD), ("total", wintypes.DWORD),
                        ("active", wintypes.DWORD), ("terminated", wintypes.DWORD)]
        self.ctypes, self.Accounting = ctypes, Accounting
        self.assigned = False
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.api.CreateJobObjectW.restype = wintypes.HANDLE
        self.api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.api.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.api.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = Extended()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def assign(self, process: subprocess.Popen[str]) -> None:
        if not self.api.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise self.ctypes.WinError(self.ctypes.get_last_error())
        self.assigned = True

    def resume(self, process: subprocess.Popen[str]) -> None:
        """Resume only our still-suspended primary thread after Job assignment.

        Popen closes CreateProcess's primary-thread handle. A read-only thread
        snapshot recovers it; no code in this process has run or spawned a child.
        Verify ownership again after opening the handle before resuming it.
        """
        from ctypes import wintypes
        ctypes, api = self.ctypes, self.api
        class ThreadEntry(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD),
                        ("thread_id", wintypes.DWORD), ("process_id", wintypes.DWORD),
                        ("base_priority", wintypes.LONG), ("priority_delta", wintypes.LONG),
                        ("flags", wintypes.DWORD)]
        api.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        api.Thread32First.argtypes = api.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
        api.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        api.OpenThread.restype = wintypes.HANDLE
        api.GetProcessIdOfThread.argtypes = [wintypes.HANDLE]
        api.GetProcessIdOfThread.restype = wintypes.DWORD
        api.ResumeThread.argtypes = [wintypes.HANDLE]
        api.ResumeThread.restype = wintypes.DWORD
        snapshot = api.CreateToolhelp32Snapshot(0x00000004, 0)  # TH32CS_SNAPTHREAD
        if snapshot == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            entry = ThreadEntry()
            entry.size = ctypes.sizeof(entry)
            found = api.Thread32First(snapshot, ctypes.byref(entry))
            threads = []
            while found:
                if entry.process_id == process.pid:
                    threads.append(entry.thread_id)
                entry.size = ctypes.sizeof(entry)
                found = api.Thread32Next(snapshot, ctypes.byref(entry))
            if len(threads) != 1:
                raise OSError("Private suspended process has no unique primary thread")
        finally:
            api.CloseHandle(snapshot)
        thread = api.OpenThread(0x0002 | 0x0800, False, threads[0])  # SUSPEND_RESUME | QUERY_LIMITED_INFORMATION
        if not thread:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self.assigned or api.GetProcessIdOfThread(thread) != process.pid:
                raise OSError("Private primary thread ownership could not be verified")
            previous = api.ResumeThread(thread)
            if previous == 0xFFFFFFFF:
                raise ctypes.WinError(ctypes.get_last_error())
            if previous != 1:
                raise OSError("Private primary thread has an unexpected suspend count")
        finally:
            api.CloseHandle(thread)

    def terminate(self) -> dict[str, Any]:
        requested = bool(self.api.TerminateJobObject(self.handle, 1))
        active = None
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            accounting = self.Accounting()
            if not self.api.QueryInformationJobObject(self.handle, 1, self.ctypes.byref(accounting), self.ctypes.sizeof(accounting), None):
                break
            active = accounting.active
            if not active:
                break
            time.sleep(0.01)
        return {"method": "windows_private_job", "tree_termination_requested": requested,
                "remaining_owned_processes": active}

    def close(self) -> None:
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None


def _stop_tree(process: subprocess.Popen[str], job: _WindowsJob | None) -> dict[str, Any]:
    started = time.perf_counter()
    if job is not None and job.assigned:
        result = job.terminate()
    else:
        requested = False
        try:
            if sys.platform != "win32":
                # The private session remains addressable even after its leader exits.
                os.killpg(process.pid, signal.SIGKILL)
                requested = True
            elif process.poll() is None:
                stopped = subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         timeout=2, check=False, creationflags=subprocess.CREATE_NO_WINDOW)
                requested = stopped.returncode == 0
        except (OSError, subprocess.SubprocessError):
            pass
        result = {"method": "private_process_group" if sys.platform != "win32" else "windows_taskkill_tree",
                  "tree_termination_requested": requested}
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass
    return {**result, "worker_exited": process.poll() is not None,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3)}


def run_bounded(argv: list[str], *, input: str | None = None, timeout: float,
                cancelled: Callable[[], bool] | None = None,
                on_tick: Callable[[], None] | None = None, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    """Capture a private child; timeout/cancel cleans descendants, including early exit.

    TimeoutExpired and BoundedProcessCancelled carry a ``cleanup`` summary.
    The execution deadline excludes bounded cleanup (normally milliseconds;
    at most one second for Job accounting and one second to reap its leader).

    Windows starts the primary thread suspended, assigns the private Job and
    only then resumes it. This also contains venv redirectors which can spawn
    the actual interpreter before Python code reaches an stdin handshake.
    """
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    started = time.monotonic()
    kwargs.pop("capture_output", None)
    kwargs.setdefault("text", True)
    kwargs.setdefault("encoding", "utf-8")
    kwargs.setdefault("errors", "replace")
    if sys.platform == "win32":
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW | 0x00000004  # CREATE_SUSPENDED
    else:
        kwargs.pop("creationflags", None)
        kwargs["start_new_session"] = True
    # Refuse an unprotected Windows launch if Job creation fails. The display
    # preflight caller converts that environment error to its conservative rule.
    job = _WindowsJob() if sys.platform == "win32" else None
    process = None
    stopped = False
    try:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
        if job is not None:
            job.assign(process)
            job.resume(process)
        pending_input = input
        while True:
            remaining = timeout - (time.monotonic() - started)
            if cancelled is not None and cancelled():
                raise BoundedProcessCancelled()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, timeout)
            poll = bool(cancelled or on_tick)
            try:
                stdout, stderr = process.communicate(input=pending_input, timeout=min(remaining, 0.2) if poll else remaining)
                if on_tick is not None:
                    try:
                        on_tick()
                    except Exception:
                        pass
                return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
            except subprocess.TimeoutExpired:
                pending_input = None
                if on_tick is not None:
                    try:
                        on_tick()
                    except Exception:
                        pass
                if not poll:
                    raise
    except BaseException as exc:
        if process is not None:
            exc.cleanup = _stop_tree(process, job)
            stopped = True
        raise
    finally:
        if process is not None and not stopped:
            _stop_tree(process, job)
        if job is not None:
            job.close()
        if process is not None and process.poll() is not None:
            for name in ("stdin", "stdout", "stderr"):
                stream = getattr(process, name)
                reader = getattr(process, name + "_thread", None)
                if reader is not None and reader.is_alive():
                    reader.join(timeout=0.1)
                    if reader.is_alive():
                        continue
                if stream is not None:
                    stream.close()
