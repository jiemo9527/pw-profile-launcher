import uuid
import subprocess, psutil, win32gui, win32process, win32job, win32event, win32api, win32con
from pathlib import Path
from contextlib import contextmanager
from routes import Problem


@contextmanager
def reserve(path):
    import hashlib

    key = hashlib.sha256(str(path).casefold().encode()).hexdigest()
    mutex = win32event.CreateMutex(None, False, "Local\\pw-" + key)
    try:
        if win32api.GetLastError() == 183:
            raise Problem("目录占用")
        for proc in psutil.process_iter(["name", "cmdline"]):
            if (proc.info["name"] or "").lower() not in ("chrome.exe", "msedge.exe"):
                continue
            args = proc.info["cmdline"] or []
            for i, arg in enumerate(args):
                if arg.startswith("--user-data-dir=") or (
                    arg == "--user-data-dir" and i + 1 < len(args)
                ):
                    directory = arg.split("=", 1)[1] if "=" in arg else args[i + 1]
                    if Path(directory.strip('"')).resolve() == path:
                        raise Problem("目录占用")
        yield
    finally:
        mutex.Close()


def launch(t, args):
    job = win32job.CreateJobObject(None, "Local\\pwjob-" + uuid.uuid4().hex)
    try:
        kind = win32job.JobObjectExtendedLimitInformation
        info = win32job.QueryInformationJobObject(job, kind)
        info["BasicLimitInformation"]["LimitFlags"] |= (
            win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        win32job.SetInformationJobObject(job, kind, info)
        process, thread, pid, _ = win32process.CreateProcess(
            args[0],
            subprocess.list2cmdline(args),
            None,
            None,
            False,
            win32process.CREATE_SUSPENDED,
            None,
            None,
            win32process.STARTUPINFO(),
        )
        try:
            try:
                win32job.AssignProcessToJobObject(job, process)
                win32process.ResumeThread(thread)
            except Exception:
                win32api.TerminateProcess(process, 1)
                raise
            t.pid = pid
            if win32event.WaitForSingleObject(process, 400) == 0:
                raise Problem("Chrome 启动失败")
            t.started_ok = True
            while not t.stop_event.wait(0.2):
                if win32event.WaitForSingleObject(process, 0) == 0:
                    return
                if t.route.failed:
                    raise Problem("代理已中断")

            def close(hwnd, _):
                if win32process.GetWindowThreadProcessId(hwnd)[
                    1
                ] == pid and win32gui.IsWindowVisible(hwnd):
                    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                return True

            win32gui.EnumWindows(close, None)
            win32event.WaitForSingleObject(process, 2200)
        finally:
            win32job.TerminateJobObject(job, 0)
            win32event.WaitForSingleObject(process, 1500)
            thread.Close()
            process.Close()
    finally:
        job.Close()
