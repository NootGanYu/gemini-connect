"""Launch PowerShell 7 with its own Windows job and inherited desktop-app policy."""
from contextlib import ExitStack
import ctypes
from ctypes import wintypes
import msvcrt
import subprocess
import sys

import win32api
import win32con
import win32event
import win32job
import win32process


class StartupInfoEx(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
        ("lpAttributeList", ctypes.c_void_p),
    ]


class ProcessInfo(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
    ]


HANDLE_LIST = 0x20002
JOB_LIST = 0x2000D
DESKTOP_APP_POLICY = 0x20012
DISABLE_PROCESS_TREE_BREAKAWAY = 2
EXTENDED_STARTUPINFO_PRESENT = 0x80000


def check(success):
    if not success:
        raise ctypes.WinError(ctypes.get_last_error())


def run(name, argv):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    with ExitStack() as cleanup:
        job = win32job.OpenJobObject(win32job.JOB_OBJECT_ASSIGN_PROCESS, False, name)
        cleanup.callback(job.Close)
        owner = win32api.GetCurrentProcess()
        streams = []
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            handle = win32api.DuplicateHandle(
                owner, msvcrt.get_osfhandle(stream.fileno()), owner, 0, True, win32con.DUPLICATE_SAME_ACCESS,
            )
            cleanup.callback(handle.Close)
            streams.append(int(handle))
        # Only the three standard streams may be inherited. The bridge owns the job.
        attributes = (
            (HANDLE_LIST, (wintypes.HANDLE * 3)(*streams)),
            (JOB_LIST, wintypes.HANDLE(int(job))),
            (DESKTOP_APP_POLICY, wintypes.DWORD(DISABLE_PROCESS_TREE_BREAKAWAY)),
        )
        size = ctypes.c_size_t()
        kernel.InitializeProcThreadAttributeList(None, len(attributes), 0, ctypes.byref(size))
        if not size.value:
            raise ctypes.WinError(ctypes.get_last_error())
        buf = ctypes.create_string_buffer(size.value)
        check(kernel.InitializeProcThreadAttributeList(buf, len(attributes), 0, ctypes.byref(size)))
        cleanup.callback(kernel.DeleteProcThreadAttributeList, buf)
        for key, value in attributes:
            check(kernel.UpdateProcThreadAttribute(
                buf, 0, key, ctypes.byref(value), ctypes.c_size_t(ctypes.sizeof(value)), None, None,
            ))
        startup = StartupInfoEx()
        startup.cb = ctypes.sizeof(startup)
        startup.dwFlags = subprocess.STARTF_USESTDHANDLES
        startup.hStdInput, startup.hStdOutput, startup.hStdError = streams
        startup.lpAttributeList = ctypes.addressof(buf)
        process = ProcessInfo()
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
        check(kernel.CreateProcessW(
            wintypes.LPCWSTR(argv[0]), command, None, None, True,
            EXTENDED_STARTUPINFO_PRESENT | subprocess.CREATE_NO_WINDOW,
            None, None, ctypes.byref(startup), ctypes.byref(process),
        ))
        win32api.CloseHandle(process.hThread)
        cleanup.callback(win32api.CloseHandle, process.hProcess)
        win32event.WaitForSingleObject(process.hProcess, win32event.INFINITE)
        return win32process.GetExitCodeProcess(process.hProcess)


if __name__ == "__main__":
    sys.exit(run(sys.argv[1], sys.argv[2:]))
