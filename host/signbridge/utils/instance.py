"""Exclusive access before loading any middleware, across browser processes."""

import os
from pathlib import Path


class InstanceLock:
    """Keep the handle until process exit. No stale PID file after a crash."""

    def __init__(self, name: str = "SignBridge.NativeHost") -> None:
        self.name = name
        self._handle = None
        self._release = None

    def acquire(self) -> bool:
        if self._handle is not None:
            return True
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
            kernel.CreateMutexW.restype = wintypes.HANDLE
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            # The Windows installer uses the same atomic create-or-defer gate.
            ctypes.set_last_error(0)
            handle = kernel.CreateMutexW(None, False, "Global\\" + self.name)
            error = ctypes.get_last_error()
            if not handle:
                if error == 5:  # Another Windows session owns the object.
                    return False
                raise ctypes.WinError(error)
            if error == 183:  # ERROR_ALREADY_EXISTS
                kernel.CloseHandle(handle)
                return False
            self._handle = handle
            self._release = kernel.CloseHandle
        else:
            import fcntl

            directory = Path.home() / ".signbridge"
            directory.mkdir(mode=0o700, exist_ok=True)
            fp = (directory / (self.name + ".lock")).open("a+b")
            try:
                fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                fp.close()
                if isinstance(exc, BlockingIOError):
                    return False
                raise
            self._handle = fp
            self._release = type(fp).close
        return True

    def close(self) -> None:
        if self._handle is not None:
            self._release(self._handle)
            self._handle = None
