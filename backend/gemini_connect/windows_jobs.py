"""Contain a Windows command and all descendants in a kill-on-close job."""
import base64
import os
import shutil
import subprocess
import sys
import uuid

import win32api
import win32con
import win32event
import win32job


def environment():
    keys = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "TEMP", "TMP",
            "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
            "PROGRAMFILES(X86)", "PSMODULEPATH", "HOMEDRIVE", "HOMEPATH")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    return env | {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}


def supervisor_python():
    """Return an interpreter PowerShell waits for when it runs the job guard.

    pythonw.exe is a GUI-subsystem binary: PowerShell starts it and returns
    without waiting, so $LASTEXITCODE stays empty and the guard gives up with
    exit code 125 before any user command runs. The desktop app launches this
    package through pythonw.exe, so prefer the console interpreter next to it.
    """
    executable = sys.executable
    stem, extension = os.path.splitext(executable)
    if extension.casefold() == ".exe" and stem.casefold().endswith("w"):
        console = stem[:-1] + extension
        if os.path.isfile(console):
            return console
    return executable


def powershell_job(command):
    binary = shutil.which("pwsh") or shutil.which("powershell.exe")
    if not binary:
        raise FileNotFoundError("PowerShell is required to run commands.")
    name = "GeminiConnect-" + uuid.uuid4().hex
    stopping = win32event.CreateEvent(None, True, False, name + "-stopping")
    python = supervisor_python().replace("'", "''")
    # Store execution aliases can start pwsh through a broker outside the
    # launcher's job. Enrol the interpreter identified by its own $PID first.
    payload = base64.b64encode(command.encode("utf-8")).decode("ascii")
    script = (
        f"& '{python}' -I -m gemini_connect.windows_jobs --join-shell {name} $PID\n"
        "if (!$? -or $LASTEXITCODE -ne 0) { [Console]::Error.WriteLine('Cannot supervise PowerShell.'); exit 125 }\n"
        "[Console]::OutputEncoding = $OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
        f"$source = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload}'))\n"
        ". ([ScriptBlock]::Create($source))\n"
        "if (!$?) { if ($LASTEXITCODE) { exit $LASTEXITCODE }; exit 1 }"
    )
    argv = [binary, "-NoProfile", "-NonInteractive", "-Command", script]
    if os.path.basename(binary).casefold() == "pwsh.exe":
        # A Store shell can start in a different job hierarchy from its launcher.
        # Assign the shell at creation and keep its descendants in that tree.
        job = create_kill_on_close_job(name)
        return PowerShellJob(job, stopping), [
            sys.executable, "-I", "-m", "gemini_connect.windows_shell", name, *argv,
        ]
    job, wrapped = contained(argv, name)
    return PowerShellJob(job, stopping), wrapped


class PowerShellJob:
    def __init__(self, job, stopping):
        self.job = job
        self.stopping = stopping

    def terminate(self):
        # Close admission before termination, including during broker startup.
        win32event.SetEvent(self.stopping)
        win32job.TerminateJobObject(self.job, 1)

    def active_processes(self):
        info = win32job.QueryInformationJobObject(self.job, win32job.JobObjectBasicAccountingInformation)
        return info["ActiveProcesses"]

    def close(self):
        self.job.Close()
        self.stopping.Close()


def join_shell(name, pid):
    job = win32job.OpenJobObject(win32job.JOB_OBJECT_ASSIGN_PROCESS | win32job.JOB_OBJECT_QUERY, False, name)
    gate = win32event.OpenEvent(win32con.SYNCHRONIZE, False, name + "-stopping")
    process = win32api.OpenProcess(
        win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE | win32con.PROCESS_QUERY_INFORMATION, False, pid
    )
    try:
        if not win32job.IsProcessInJob(process, job):
            win32job.AssignProcessToJobObject(job, process)
        if not win32job.IsProcessInJob(process, job) or win32event.WaitForSingleObject(gate, 0) != win32event.WAIT_TIMEOUT:
            raise RuntimeError("PowerShell job is stopping or membership could not be verified.")
    finally:
        process.Close()
        gate.Close()
        job.Close()


def create_kill_on_close_job(name):
    job = win32job.CreateJobObject(None, name)
    info_class = win32job.JobObjectExtendedLimitInformation
    limits = win32job.QueryInformationJobObject(job, info_class)
    limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, info_class, limits)
    return job


def contained(argv, name=None):
    name = name or "GeminiConnect-" + uuid.uuid4().hex
    job = create_kill_on_close_job(name)
    # This trusted child joins the job before it starts any user code. If the
    # parent closes its handle during startup, opening the job fails closed.
    return job, [sys.executable, "-I", "-m", "gemini_connect.windows_jobs", name, *argv]


if __name__ == "__main__":
    if sys.argv[1] == "--join-shell":
        join_shell(sys.argv[2], int(sys.argv[3]))
        sys.exit(0)
    handle = win32job.OpenJobObject(win32job.JOB_OBJECT_ASSIGN_PROCESS, False, sys.argv[1])
    win32job.AssignProcessToJobObject(handle, win32api.GetCurrentProcess())
    handle.Close()
    sys.exit(subprocess.call(sys.argv[2:], stdin=subprocess.DEVNULL))
