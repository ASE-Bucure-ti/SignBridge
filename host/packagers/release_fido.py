"""Operator-only OpenSSH security-key enrollment and signing. No PIN handling."""

import base64
import hashlib
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidSignature

from signbridge.release_keys import (
    APPLICATION, ENROLL_NAMESPACE, RELEASE_NAMESPACE, SK, parse_sk_public,
    read_release_key, verify_sk,
)


def device_tag():
    # Use YubiKit only to prevent accidental enrollment of the same physical
    # token twice. The actual FIDO operations are performed by OpenSSH.
    from ykman.device import list_all_devices
    from yubikit.core.smartcard import SmartCardConnection
    from yubikit.management import CAPABILITY, TRANSPORT

    devices = list_all_devices([SmartCardConnection])
    if len(devices) != 1:
        raise SystemExit("Connect exactly one YubiKey with USB FIDO2 and CCID enabled.")
    _, info = devices[0]
    if not info.serial or not info.config.enabled_capabilities.get(TRANSPORT.USB, 0) & CAPABILITY.FIDO2:
        raise SystemExit("Cannot identify a USB YubiKey with FIDO2 enabled.")
    print(f"YubiKey ending in {str(info.serial)[-4:]}, firmware {info.version}")
    # Only the local OpenSSH .pub comment carries this marker, never the bundle.
    return hashlib.sha256(f"SignBridge hardware {info.serial}".encode()).hexdigest()


def identity(backup):
    role = "backup" if backup else "primary"
    return Path.home() / ".ssh" / f"signbridge-release-{role}-sk"


def run_keygen(*args):
    if not sys.stdin.isatty() or not sys.stdout.isatty() or os.getenv("CI"):
        raise SystemExit("Use a private interactive console, not CI.")
    exe = shutil.which("ssh-keygen")
    if not exe:
        raise SystemExit("Install OpenSSH with Ed25519-SK support.")
    # Keep the PIN and passphrase prompts entirely inside OpenSSH.
    if subprocess.run([exe, *args], check=False).returncode:
        raise SystemExit("OpenSSH stopped. Do not reset the token or overwrite the handle.")


def public_identity(handle):
    parts = handle.with_suffix(".pub").read_bytes().strip().split()
    if len(parts) != 3 or not parts[2].startswith(b"signbridge-release:"):
        raise SystemExit("Missing SignBridge hardware marker on the local public key.")
    return parse_sk_public(b" ".join(parts[:2])), parts[2].split(b":", 1)[1].decode("ascii")


def ssh_sign(handle, blob, message, namespace=RELEASE_NAMESPACE):
    with tempfile.TemporaryDirectory(prefix="signbridge-approval-") as directory:
        path = Path(directory) / "message"
        path.write_bytes(message)
        run_keygen("-Y", "sign", "-f", str(handle), "-n", namespace.decode("ascii"),
                   "-O", "hashalg=sha512", str(path))
        lines = path.with_suffix(".sig").read_bytes().splitlines()
    if not lines or lines[0] != b"-----BEGIN SSH SIGNATURE-----" or lines[-1] != b"-----END SSH SIGNATURE-----":
        raise SystemExit("Invalid SSHSIG armor.")
    signature = base64.b64decode(b"".join(lines[1:-1]), validate=True)
    try:
        verify_sk(blob, signature, message, namespace)
    except InvalidSignature:
        raise SystemExit("Signature not accepted. Check the device, PIN verification and touch.") from None
    return signature


class FidoSigner:
    def __init__(self, backup):
        self.handle = identity(backup)
        self.public, tag = public_identity(self.handle)
        if device_tag() != tag:
            raise SystemExit("Wrong YubiKey for this role. No signing attempted.")

    def sign(self, message):
        return ssh_sign(self.handle, self.public, message)


def enroll(primary, *, backup=False, resume=False):
    target = primary.with_name("release-backup.pub") if backup else primary
    handle = identity(backup)
    local_public = handle.with_suffix(".pub")
    if target.exists() or target.is_symlink():
        raise SystemExit(f"{target.name} already exists. Refusing to overwrite it.")
    if handle.parent.resolve().is_relative_to(primary.resolve().parent.parent):
        raise SystemExit("Keep the security-key handle outside the repository.")
    if not backup and primary.with_name("release-backup.pub").exists():
        raise SystemExit("Unexpected recovery key. Check the existing identities first.")
    if backup and not primary.is_file():
        raise SystemExit("Complete the primary enrollment first.")
    if handle.is_symlink() or local_public.is_symlink():
        raise SystemExit("Refusing linked key files.")
    tag = device_tag()
    if backup:
        first, first_tag = public_identity(identity(False))
        if first != read_release_key(primary) or tag == first_tag:
            raise SystemExit("Use the matching primary files and a DIFFERENT YubiKey for recovery.")
    role = "backup" if backup else "primary"
    if not resume:
        if handle.exists() or local_public.exists():
            raise SystemExit("Local handle already exists. Use --fido init to verify it; do not overwrite.")
        print(f"Create the {role} SignBridge FIDO2 credential. Keep only this YubiKey connected.")
        print("Use your FIDO2 PIN when requested. A file passphrase is separate from the PIN.")
        if input("Type GENERATE to continue: ") != "GENERATE" or device_tag() != tag:
            raise SystemExit("Cancelled or device changed.")
        handle.parent.mkdir(mode=0o700, exist_ok=True)
        run_keygen("-q", "-t", "ed25519-sk", "-O", "application=" + APPLICATION.decode("ascii"),
                   "-O", "verify-required", "-C", "signbridge-release:" + tag, "-f", str(handle))
    if not handle.is_file() or not local_public.is_file():
        raise SystemExit("Missing local OpenSSH handle or public key.")
    signer = FidoSigner(backup)
    if backup and signer.public == first:
        raise SystemExit("Duplicate key.")
    print("Confirm a random enrollment challenge (not an update). PIN and touch may be requested again.")
    ssh_sign(handle, signer.public, secrets.token_bytes(32), ENROLL_NAMESPACE)
    with target.open("xb") as out:
        out.write(SK + b" " + base64.b64encode(signer.public) + b"\n")
    print(f"Verified {role} key: {target.name}. Back up the OpenSSH handle and its .pub file privately.")
