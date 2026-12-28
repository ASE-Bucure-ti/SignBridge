"""Validate actual installer metadata, not just the build user's copy of the app."""

import argparse
import json
import os
import plistlib
import re
import stat
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from bundle import APP, HOST_PATH, IDENTIFIER, MIN_OS, NAME, REGISTRATIONS, ROOT


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_bom(bom):
    # Extraction as the build user can hide broken root-only modes (1.1.1).
    seen = set()
    apple_double = set()
    allowed = {"./Applications", "./Applications/SignBridge.app"}
    for folder in REGISTRATIONS:
        path = Path(folder) / (NAME + ".json")
        allowed.update("./" + str(p) for p in [path, *path.parents] if p != Path("."))
    for row in subprocess.check_output(["lsbom", bom], text=True).splitlines():
        name, mode, owner, *_ = row.split("\t")
        if name == ".":
            continue
        mode = int(mode, 8)
        require(owner == "0/0", f"Unexpected package owner: {name} ({owner})")
        base, _, filename = name.rpartition("/")
        if filename.startswith("._"):
            # macOS may include AppleDouble entries for extended attributes.
            # Only accept these if the corresponding real item is also present.
            apple_double.add(base + "/" + filename[2:])
            continue
        require(name in allowed or name.startswith("./Applications/SignBridge.app/"),
                f"Unexpected destination: {name}")
        seen.add(name)
        if stat.S_ISLNK(mode):
            require(name.startswith("./Applications/SignBridge.app/"), f"Unexpected link: {name}")
            continue
        expected = 0o755 if stat.S_ISDIR(mode) or mode & 0o111 or "/Contents/MacOS/" in name else 0o644
        require(stat.S_IMODE(mode) == expected, f"Unusable permissions: {name} ({mode:o})")
    require(apple_double <= seen, "Orphan AppleDouble entry")
    require("." + HOST_PATH in seen, "Host missing from installer receipt")
    require("./Applications/SignBridge.app/Contents/MacOS/SignBridge" in seen, "Missing Finder entry")
    for folder in REGISTRATIONS:
        require(f"./{folder}/{NAME}.json" in seen, f"Missing registration: {folder}")


def smoke(host, version):
    # Only a malformed, local frame. No real certificate, PIN or callback.
    with tempfile.TemporaryDirectory() as home:
        env = dict(os.environ, HOME=home, QT_QPA_PLATFORM="offscreen", SIGNBRIDGE_NO_UPDATE="1")
        reported = subprocess.check_output([host, "--version"], env=env, text=True, timeout=20)
        require(reported.strip() == f"SignBridge v{version}", f"Unexpected host: {reported}")
        body = b'{"requestId":"macos-install-probe","protocolVersion":"invalid"}'
        result = subprocess.run([host, "chrome-extension://hjfiglgfjnfceahiccedeimkgabclkpc/"],
                                input=struct.pack("<I", len(body)) + body, env=env, cwd=host.parent,
                                stdout=subprocess.PIPE, check=True, timeout=45)
        raw = result.stdout
        require(len(raw) > 4 and int.from_bytes(raw[:4], "little") == len(raw) - 4,
                "Native Messaging frame missing or stdout polluted")
        reply = json.loads(raw[4:])
        require(reply["requestId"] == "macos-install-probe" and reply["status"] == "error"
                and reply["errors"][0]["code"] == "UNSUPPORTED_VERSION", "Wrong protocol response")


def verify_targets(contents):
    # Check every extension, not only the bootloader. A Homebrew Python can
    # quietly turn a Sonoma-compatible app into one that requires macOS 27.
    limit = tuple(map(int, MIN_OS.split("."))) + (0,)
    for path in contents.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as f:
            if f.read(4).hex() not in ("cffaedfe", "cafebabe", "cafebabf"):
                continue
        commands = subprocess.check_output(["otool", "-arch", "arm64", "-l", path], text=True)
        minimum = re.search(r"cmd LC_(?:BUILD_VERSION|VERSION_MIN_MACOSX)\s+cmdsize \d+\s+"
                            r"(?:platform \S+\s+)?(?:minos|version) ([0-9.]+)", commands)
        require(minimum and tuple(map(int, minimum[1].split("."))) <= limit,
                f"Missing ARM64 target or requires a newer macOS than {MIN_OS}: {path}")


def check_tree(root, version):
    app = root / "Applications/SignBridge.app"
    contents = app / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    require(info["CFBundleIdentifier"] == IDENTIFIER and info["CFBundleExecutable"] == "SignBridge"
            and info["LSMinimumSystemVersion"] == MIN_OS
            and info["CFBundleShortVersionString"] == version and not info.get("LSBackgroundOnly"),
            "Invalid Finder bundle")
    subprocess.run(["codesign", "--verify", "--strict", "--deep", app], check=True)
    host = root / HOST_PATH.lstrip("/")
    for path in [host, contents / "MacOS/SignBridge",
                 *(contents / "Frameworks" / name for name in
                   ("libcrypto.1.1.dylib", "libeToken.dylib", "libidplug-pkcs11.dylib"))]:
        subprocess.run(["lipo", "-verify_arch", "arm64", path], check=True)
    for key in ("release.pub", "release-backup.pub"):
        require((contents / "Frameworks" / key).read_bytes() == (ROOT / key).read_bytes(),
                f"Bundled update key mismatch: {key}")
    for folder, family in REGISTRATIONS.items():
        manifest = json.loads((root / folder / (NAME + ".json")).read_bytes())
        expected = ({"allowed_extensions": ["signbridge@ase.ro"]} if family == "firefox" else
                    {"allowed_origins": ["chrome-extension://hjfiglgfjnfceahiccedeimkgabclkpc/"]})
        require(manifest == {"type": "stdio", "name": NAME, "path": HOST_PATH,
                             "description": "SignBridge", **expected}, f"Invalid manifest: {folder}")
    smoke(host, version)


def verify(pkg, version):
    with tempfile.TemporaryDirectory() as tmp:
        expanded = Path(tmp) / "contents"
        subprocess.run(["pkgutil", "--expand-full", pkg, expanded], check=True)
        distribution = ET.parse(expanded / "Distribution")
        require(distribution.find("options").get("hostArchitectures") == "arm64"
                and distribution.find(".//os-version").get("min") == MIN_OS,
                "Installer must enforce Apple Silicon and the minimum supported macOS")
        component = expanded / "component.pkg"
        require(not (component / "Scripts").exists(), "Unexpected installer scripts")
        meta = ET.parse(component / "PackageInfo").getroot()
        require(meta.get("identifier") == IDENTIFIER and meta.get("version") == version
                and meta.get("relocatable") == "false" and meta.get("install-location") == "/",
                "Unexpected package identifier, version or relocation policy")
        verify_bom(component / "Bom")
        copy = component / "Payload/Applications/SignBridge.app"
        for src in APP.rglob("*"):
            dst = copy / src.relative_to(APP)
            if src.is_symlink():
                require(dst.is_symlink() and os.readlink(src) == os.readlink(dst), f"Link changed: {src}")
            elif src.is_file():
                require(not dst.is_symlink() and src.read_bytes() == dst.read_bytes(), f"Changed: {src}")
        verify_targets(copy / "Contents")
        check_tree(component / "Payload", version)
    print("Verified package: root:wheel, modes, signatures, ARM64, keys, manifests and stdio.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pkg", type=Path)
    parser.add_argument("version")
    parser.add_argument("--installed", action="store_true")
    args = parser.parse_args()
    if args.installed:
        require(os.getuid() != 0, "Run the installed host test without sudo")
        subprocess.run(["spctl", "--assess", "--type", "install", args.pkg], check=True)
        receipt = plistlib.loads(subprocess.check_output(["pkgutil", "--pkg-info-plist", IDENTIFIER]))
        require(receipt["pkg-version"] == args.version, "Installed receipt version mismatch")
        for exe in ("SignBridge", "SignBridgeHost"):
            relative = Path("Contents/MacOS") / exe
            installed = Path("/Applications/SignBridge.app") / relative
            require(installed.stat().st_uid == 0 and installed.read_bytes() == (APP / relative).read_bytes(),
                    f"Installed executable differs from the approved build: {exe}")
        check_tree(Path("/"), args.version)
        print("Installed host started successfully without root and replied over Native Messaging.")
    else:
        verify(args.pkg, args.version)
