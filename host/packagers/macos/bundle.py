"""Build the Finder entry point, sign inside-out, and stage a script-free pkg."""

import argparse
import json
import os
import plistlib
import shutil
import stat
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
APP = ROOT / "dist/SignBridge.app"
CONTENTS = APP / "Contents"
HOST = CONTENTS / "MacOS/SignBridgeHost"
IDENTIFIER = "com.ase.signbridge"
MIN_OS = "14.0"  # Bundled libcrypto.1.1.dylib targets Sonoma.
HOST_PATH = "/Applications/SignBridge.app/Contents/MacOS/SignBridgeHost"
NAME = "com.ase.signer"
REGISTRATIONS = {
    # Brave also resolves the Chrome system location on macOS.
    "Library/Google/Chrome/NativeMessagingHosts": "chromium",
    "Library/Microsoft/Edge/NativeMessagingHosts": "chromium",
    "Library/Application Support/Mozilla/NativeMessagingHosts": "firefox",
}


def run(*args):
    subprocess.run(args, check=True)


def normalize(root):
    """Never follow bundle symlinks or make code writable by ordinary users."""
    for path in [root, *root.rglob("*")]:
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            if os.path.isabs(os.readlink(path)) or not path.resolve(strict=True).is_relative_to(root):
                raise ValueError(f"Invalid bundle link: {path}")
            continue
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise ValueError(f"Unexpected file type: {path}")
        path.chmod(0o755 if stat.S_ISDIR(mode) or mode & 0o111 else 0o644)


def prepare():
    # The signed app contains a fixed removal command, not a writable script
    # or any paths derived from the user's environment.
    source = ROOT / "build/Removal.swift"
    script = (HERE / "uninstall.sh").read_text(encoding="utf-8")
    source.write_text("let uninstallScript = " + json.dumps(script, ensure_ascii=False) + "\n",
                      encoding="utf-8")
    run("xcrun", "swiftc", "-O", "-target", f"arm64-apple-macos{MIN_OS}",
        HERE / "main.swift", source, "-o", CONTENTS / "MacOS/SignBridge")
    plist = CONTENTS / "Info.plist"
    info = plistlib.loads(plist.read_bytes())
    info["CFBundleExecutable"] = "SignBridge"
    info["LSMinimumSystemVersion"] = MIN_OS
    plist.write_bytes(plistlib.dumps(info))
    normalize(APP)
    sign(None)


def sign(identity):
    # Do not propagate the PKCS#11 host entitlement to the Finder app.
    args = ["codesign", "--force", "--options", "runtime", "--sign", identity or "-",
            "--timestamp" if identity else "--timestamp=none"]
    if identity:
        for key in ("release.pub", "release-backup.pub"):
            if (ROOT / key).read_bytes() != (CONTENTS / "Resources" / key).read_bytes():
                raise ValueError(f"Wrong update key: {key}")

        # PyInstaller already ad-hoc signs dependencies for local builds.
        for directory, _, files in os.walk(CONTENTS / "Frameworks", topdown=False):
            folder = Path(directory)
            for name in files:
                path = folder / name
                if path.is_symlink():
                    continue
                with path.open("rb") as f:
                    magic = f.read(4).hex()
                if magic in ("cffaedfe", "cafebabe", "cafebabf"):
                    run(*args, path)
            if folder.suffix in (".framework", ".app", ".xpc"):
                run(*args, folder)
    run(*args, "--entitlements", HERE / "SignBridge.entitlements", HOST)
    run(*args, APP)
    run("codesign", "--verify", "--deep", "--strict", APP)
    run("codesign", "--verify", "--strict", HOST)


def stage(directory):
    payload = directory / "payload"
    destination = payload / "Applications" / APP.name
    shutil.copytree(APP, destination, symlinks=True)
    for folder, family in REGISTRATIONS.items():
        manifest = {"name": NAME, "description": "SignBridge", "type": "stdio", "path": HOST_PATH}
        if family == "firefox":
            manifest["allowed_extensions"] = ["signbridge@ase.ro"]
        else:
            manifest["allowed_origins"] = ["chrome-extension://hjfiglgfjnfceahiccedeimkgabclkpc/"]
        path = payload / folder / (NAME + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    normalize(payload)
    # Browser manifests contain an absolute path. Never follow an old copy
    # moved by Finder to a different directory, volume or the Trash.
    component = {
        "RootRelativeBundlePath": "Applications/SignBridge.app",
        "BundleIsRelocatable": False,
        "BundleIsVersionChecked": True,
        "BundleHasStrictIdentifier": True,
        "BundleOverwriteAction": "upgrade",
    }
    (directory / "components.plist").write_bytes(plistlib.dumps([component]))
    requirements = {"arch": ["arm64"], "os": [MIN_OS]}
    (directory / "requirements.plist").write_bytes(plistlib.dumps(requirements))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "sign", "stage"))
    parser.add_argument("--directory", type=Path)
    options = parser.parse_args()
    if options.action == "prepare":
        prepare()
    elif options.action == "sign":
        sign(os.environ["DEVELOPER_ID_APP"])
    elif options.directory is not None:
        stage(options.directory)
    else:
        parser.error("stage requires --directory")
