"""Exclusive access before loading any middleware, across browser processes."""

import os
from contextlib import suppress
from pathlib import Path


class InstanceLock:
    """The OS handle is authoritative. The optional per-user PID is diagnostic only."""

    def __init__(self, name: str = "SignBridge.NativeHost", *, track_owner: bool = False) -> None:
        self.name = name
        self._handle = None
        self._release = None
        self._pid_path = Path.home() / ".signbridge" / (name + ".pid") if track_owner else None

    def owner_pid(self) -> int | None:
        """May be stale or absent (crash, older host, installer, other user)."""
        if self._pid_path is not None:
            with suppress(OSError, ValueError):
                with self._pid_path.open("rb") as fp:
                    value = fp.read(11)
                if len(value) <= 10 and value.isdigit():
                    return int(value)
        return None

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
        if self._pid_path is not None:
            with suppress(OSError):
                self._pid_path.parent.mkdir(mode=0o700, exist_ok=True)
                self._pid_path.unlink(missing_ok=True)
                with self._pid_path.open("x", encoding="ascii") as fp:
                    fp.write(str(os.getpid()))
        return True

    def close(self) -> None:
        if self._handle is not None:
            # Remove our hint before another process can publish its own.
            if self._pid_path is not None:
                with suppress(OSError):
                    self._pid_path.unlink(missing_ok=True)
            released = self._release(self._handle)
            if os.name == "nt" and not released:
                import ctypes
                raise ctypes.WinError(ctypes.get_last_error())
            self._handle = None
