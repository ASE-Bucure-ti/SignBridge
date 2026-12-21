"""Exercise the real Inno gate and launch flags with a disposable text file only."""

import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

HOST = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOST))

from signbridge import updates


def main():
    compiler = Path(os.environ["ProgramFiles(x86)"]) / "Inno Setup 6/ISCC.exe"
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / "installed"
        target.mkdir()
        dest = target / "version.txt"
        dest.write_text("1.1.0")
        image = target / "SignBridge.exe"
        shutil.copyfile(os.environ["COMSPEC"], image)
        (root / "version.txt").write_text("1.1.1")
        name = "SignBridge.Test." + uuid.uuid4().hex
        script = root / "test.iss"
        script.write_text(fr"""
#define ReaderGate "Global\{name}"
#define MyAppExeName "SignBridge.exe"
[Setup]
AppId={name}
AppName=SignBridge Installer Test
AppVersion=1.1.1
DefaultDirName={target}
UsePreviousAppDir=no
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline
Uninstallable=no
CreateUninstallRegKey=no
CloseApplications=no
RestartApplications=no
OutputDir={root}
OutputBaseFilename=test
[Files]
Source: "version.txt"; DestDir: "{{app}}"; Flags: ignoreversion
[Code]
#include "{HOST / 'packagers/windows/reader-lock.iss'}"
""", encoding="utf-8-sig")
        subprocess.run([compiler, "/Q", script], check=True)
        code = ("from signbridge.utils.instance import InstanceLock; import sys; "
                "gate = InstanceLock(sys.argv[1]); print(gate.acquire(), flush=True); input()")
        with patch.object(updates, "_windows_scope", return_value="/CURRENTUSER"):
            with subprocess.Popen([sys.executable, "-B", "-c", code, name], cwd=HOST,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as holder:
                try:
                    assert holder.stdout.readline().strip() == "True"
                    blocked = updates.launch_installer(root / "test.exe", "Windows")
                    assert blocked.wait(timeout=25) != 0 and dest.read_text() == "1.1.0"
                    print("Busy: previous installation preserved")
                finally:
                    holder.communicate("\n", timeout=10)
            # A mapped image without a reader mutex models a host stuck in teardown.
            with subprocess.Popen([image, "/d", "/q", "/k", "echo ready"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True) as lingering:
                try:
                    assert lingering.stdout.readline().strip() == "ready"
                    blocked = updates.launch_installer(root / "test.exe", "Windows")
                    assert blocked.wait(timeout=25) != 0 and dest.read_text() == "1.1.0"
                    assert lingering.poll() is None
                    print("Reader free, image in use: previous installation preserved")
                finally:
                    lingering.communicate("exit\n", timeout=10)
            allowed = updates.launch_installer(root / "test.exe", "Windows")
            assert allowed.wait(timeout=25) == 0 and dest.read_text() == "1.1.1"
            print("Idle: updated sandbox marker from 1.1.0 to 1.1.1")


if __name__ == "__main__":
    main()
