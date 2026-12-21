"""Signed stable releases. No update parameters are accepted from the browser."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from signbridge.config import APP_VERSION, is_frozen, resource_path
from signbridge.release_keys import RELEASE_NAMESPACE, read_release_pair, verify_sk
from signbridge.utils.instance import InstanceLock
from signbridge.utils.logging_setup import get_logger

logger = get_logger("updates")
RELEASES = "https://github.com/ASE-Bucure-ti/SignBridge/releases"
FEED = RELEASES + "/latest/download/signbridge-update.json"
CONTEXT = b"SignBridge stable release v1\0"
MAX_BYTES = 512 * 1024 * 1024
INTERVAL = 24 * 3600


def version_tuple(value: str) -> tuple[int, ...]:
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", value):
        raise ValueError("Expected a stable major.minor.patch version")
    return tuple(map(int, value.split(".")))


def asset_name(system: str, version: str) -> str:
    version_tuple(version)
    return {"Windows": f"SignBridge-Setup-{version}.exe",
            "Darwin": f"SignBridge-{version}.pkg"}[system]


@dataclass(frozen=True)
class Release:
    version: str
    name: str
    size: int
    sha256: str
    expires: int


def verify_manifest(raw: bytes, public_keys: tuple[bytes, ...], system: str, installed: str) -> Release | None:
    if len(raw) > 16384:
        raise ValueError("Manifest too large")
    envelope = json.loads(raw)
    payload = base64.b64decode(envelope["payload"], validate=True)
    signature = base64.b64decode(envelope["signature"], validate=True)
    # Only the installed keys are trusted. Neither the feed nor the browser
    # selects the key or supplies new trust material.
    for public_key in public_keys:
        try:
            if len(public_key) == 32:
                Ed25519PublicKey.from_public_bytes(public_key).verify(signature, CONTEXT + payload)
            else:
                verify_sk(public_key, signature, CONTEXT + payload, RELEASE_NAMESPACE)
            break
        except InvalidSignature:
            continue
    else:
        raise InvalidSignature("Untrusted release")
    data = json.loads(payload)
    if data["schema"] != 1 or type(data["expires"]) is not int or data["expires"] <= time.time():
        raise ValueError("Incompatible or expired update")
    version = data["version"]
    if version_tuple(version) <= version_tuple(installed):
        return None
    name = asset_name(system, version)
    entry = data["assets"].get(name)
    if entry is None:
        return None
    if type(entry["size"]) is not int or not 0 < entry["size"] <= MAX_BYTES:
        raise ValueError("Invalid update size")
    if not re.fullmatch("[0-9a-f]{64}", entry["sha256"]):
        raise ValueError("Invalid digest")
    return Release(version, name, entry["size"], entry["sha256"], data["expires"])


def _download(url: str, limit: int, offset: int = 0):
    deadline = time.monotonic() + 180
    total = offset
    headers = {"Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    with requests.Session() as session:
        session.trust_env = False  # never send .netrc credentials on redirects
        for _ in range(5):
            parsed = urlparse(url)
            if parsed.scheme != "https" or parsed.netloc not in {
                "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com",
            }:
                raise ValueError("Unexpected update origin")
            with session.get(url, headers=headers, stream=True, allow_redirects=False, timeout=(4, 8)) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    continue
                if offset:
                    expected = f"bytes {offset}-{limit - 1}/{limit}"
                    if response.status_code != 206 or response.headers.get("Content-Range") != expected:
                        raise ValueError("Cannot resume this download")
                elif response.status_code != 200:
                    raise ValueError(f"Update server status {response.status_code}")
                for block in response.iter_content(128 * 1024):
                    total += len(block)
                    if total > limit or time.monotonic() > deadline:
                        raise ValueError("Update exceeded download limits")
                    yield block
                return
    raise ValueError("Too many update redirects")


def verify_publisher(path: Path, system: str) -> None:
    """Also require OS trust; the Ed25519 signature alone isn't an OS signature."""
    if system == "Windows":
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        check = r"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = "$PSHOME\Modules"
Import-Module Microsoft.PowerShell.Security
$sig = Get-AuthenticodeSignature -LiteralPath $env:SIGNBRIDGE_PACKAGE
if ($sig.Status -ne 'Valid' -or $null -eq $sig.TimeStamperCertificate) { exit 1 }
$name = $sig.SignerCertificate.GetNameInfo('SimpleName', $false)
if ($name -ne 'Academia de Studii Economice din Bucuresti') { exit 1 }
"""
        subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", check],
                       env=dict(os.environ, SIGNBRIDGE_PACKAGE=str(path)), check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=30,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif system == "Darwin":
        # The signed manifest pins the exact notarized package bytes.
        subprocess.run(["/usr/sbin/spctl", "--assess", "--type", "install", str(path)],
                       check=True, timeout=30, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    else:
        raise ValueError("Use the system package manager")


def _windows_scope() -> str:
    import winreg

    # Never silently switch a managed/machine installation to per-user.
    uninstall = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{8A2E4F6B-1C3D-4E5F-9A7B-2D8E6F0A1B3C}_is1"
    for root, option in ((winreg.HKEY_CURRENT_USER, "/CURRENTUSER"), (winreg.HKEY_LOCAL_MACHINE, "/ALLUSERS")):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(root, uninstall, 0, winreg.KEY_READ | view) as key:
                    location = Path(winreg.QueryValueEx(key, "InstallLocation")[0])
                    if location.resolve() == Path(sys.executable).resolve().parent:
                        return option
            except FileNotFoundError:
                continue
    raise ValueError("Not an Inno Setup installation")


def launch_installer(path: Path, system: str) -> subprocess.Popen:
    if system == "Windows":
        command = [str(path), _windows_scope(), "/SILENT", "/NORESTART", "/NOCLOSEAPPLICATIONS",
                   "/NORESTARTAPPLICATIONS", "/SUPPRESSMSGBOXES"]
    elif system == "Darwin":
        command = ["/usr/bin/open", str(path)]  # Installer asks for administrator approval.
    else:
        raise ValueError("Unsupported installer")
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, close_fds=True, cwd=str(path.parent))


class UpdateCheck:
    """Keep staging exclusive through handoff, independently of the token reader."""

    def __init__(self, directory: Path, public_keys: tuple[bytes, ...], system: str, installed: str):
        self.directory = directory
        self.public_keys = public_keys
        self.system = system
        self.installed = installed
        self.ready: tuple[Path, Release] | None = None
        self.staging_lock = InstanceLock("SignBridge.NativeHost.Updater")

    def stage(self) -> None:
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            stamp = self.directory / "checked"
            # Allow a small filesystem/clock skew, not a future date that
            # could suppress checks indefinitely.
            if stamp.exists() and -60 <= time.time() - stamp.stat().st_mtime < INTERVAL:
                return
            # A short signing window may end during download. Re-fetch a signed
            # manifest on the next launch before resuming the exact same digest.
            for old in self.directory.glob("stage-*"):
                if old.stat().st_mtime < time.time() - INTERVAL:
                    shutil.rmtree(old, ignore_errors=True)
            manifest = b"".join(_download(FEED, 16384))
            update = verify_manifest(manifest, self.public_keys, self.system, self.installed)
            if not update:
                stamp.touch()
                return
            folder = self.directory / ("stage-" + update.sha256)
            folder.mkdir(mode=0o700, exist_ok=True)
            path = folder / update.name
            partial = path.with_suffix(".part")
            if folder.is_symlink() or partial.is_symlink() or path.is_symlink():
                raise ValueError("Unexpected link in update staging directory")
            url = f"{RELEASES}/download/v{update.version}/{update.name}"
            if not path.exists():
                offset = partial.stat().st_size if partial.exists() else 0
                if offset < update.size:
                    try:
                        blocks = _download(url, update.size, offset) if offset else _download(url, update.size)
                        with partial.open("ab" if offset else "wb") as target:
                            for chunk in blocks:
                                target.write(chunk)
                    except ValueError:
                        partial.unlink(missing_ok=True)
                        raise
                partial.replace(path)
            if not self._valid(path, update):
                path.unlink(missing_ok=True)
                raise ValueError("Invalid installer digest or size")
            verify_publisher(path, self.system)
            self.ready = path, update
            logger.info("Verified update v%s", update.version)
        except Exception as exc:
            # Do not log redirected URLs (may have temporary query credentials).
            logger.warning("Update check skipped: %s", type(exc).__name__)

    @staticmethod
    def _valid(path: Path, update: Release) -> bool:
        if update.expires <= time.time() or path.is_symlink() or path.stat().st_size != update.size:
            return False
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest() == update.sha256

    def handoff(self) -> None:
        if self.ready is None:
            return
        path, update = self.ready
        self.ready = None
        try:
            if not self._valid(path, update):
                raise ValueError("Staged package changed")
            launch_installer(path, self.system)
            (self.directory / "checked").touch()
            logger.info("Started installer for v%s", update.version)
        except Exception as exc:
            logger.warning("Update deferred: %s", type(exc).__name__)


def start_check() -> UpdateCheck | None:
    system = platform.system()
    if not is_frozen() or system not in ("Windows", "Darwin") or os.getenv("SIGNBRIDGE_NO_UPDATE") == "1":
        return None
    try:
        keys = read_release_pair(resource_path("release.pub"), resource_path("release-backup.pub"))
    except (OSError, ValueError):
        logger.warning("Missing or invalid release keys; updates disabled for this build")
        return None
    check = UpdateCheck(Path.home() / ".signbridge" / "updates", keys, system, APP_VERSION)
    # A previous window can still be downloading into the same .part file or
    # launching setup after returning the reader. Only skip the update, not signing.
    try:
        if not check.staging_lock.acquire():
            logger.info("Another host is handling updates")
            return None
    except OSError as exc:
        logger.warning("Update lock unavailable: %s", exc)
        return None
    threading.Thread(target=check.stage, name="update-check", daemon=True).start()
    return check
