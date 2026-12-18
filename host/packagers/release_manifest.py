"""Offline Ed25519 release approvals. Never run key generation or signing in CI."""

import argparse
import base64
import getpass
import hashlib
import json
import os
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HOST = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOST))

from signbridge.release_keys import read_release_key, read_release_pair
from signbridge.updates import CONTEXT, MAX_BYTES, asset_name, verify_manifest

PUBLIC = HOST / "release.pub"


def manifest_payload(version, artifacts, days):
    assets = {}
    for system, path in artifacts.items():
        name = asset_name(system, version)
        if path.name != name or not 0 < path.stat().st_size <= MAX_BYTES:
            raise ValueError(f"Expected {name} (1 to {MAX_BYTES} bytes)")
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        assets[name] = {"sha256": digest, "size": path.stat().st_size}
    if not assets or not 1 <= days <= 366:
        raise ValueError("Specify final installers and a validity of 1–366 days")
    data = {"schema": 1, "version": version, "expires": int(time.time()) + days * 86400, "assets": assets}
    return json.dumps(data, separators=(",", ":"), sort_keys=True).encode()


def sign_manifest(key, payload):
    return json.dumps({
        "payload": base64.b64encode(payload).decode(),
        "signature": base64.b64encode(key.sign(CONTEXT + payload)).decode(),
    }).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    identity = parser.add_mutually_exclusive_group(required=True)
    identity.add_argument("--key", type=Path, help="Encrypted PKCS8 key outside the repository")
    identity.add_argument("--piv", action="store_true", help="YubiKey Ed25519 PIV 9c")
    identity.add_argument("--fido", action="store_true", help="Dedicated OpenSSH Ed25519-SK identity")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, description in (("init", "Verify an existing hardware key or create an offline PEM"),
                              ("provision", "Create and test a dedicated hardware identity")):
        command = commands.add_parser(name, help=description)
        command.add_argument("--backup", action="store_true", help="Enroll the independent recovery key")
    commands.add_parser("pair", help="Enroll two FIDO2 devices in sequence")
    sign = commands.add_parser("sign")
    sign.add_argument("--backup", action="store_true", help="Sign with the recovery FIDO2 identity")
    sign.add_argument("version")
    sign.add_argument("--windows", type=Path)
    sign.add_argument("--macos", type=Path)
    sign.add_argument("--days", type=int, default=180)
    sign.add_argument("--output", type=Path, default=Path("signbridge-update.json"))
    args = parser.parse_args()
    if (args.key and args.key.resolve().is_relative_to(HOST.parent)) or not sys.stdin.isatty():
        parser.error("Run interactively and keep the private key outside this checkout")
    if args.command == "pair" and not args.fido:
        parser.error("Pair requires --fido")
    if args.fido and args.command != "sign":
        from packagers.release_fido import enroll
        if args.command == "pair":
            enroll(PUBLIC)
            if input("Remove the primary. Connect only the backup YubiKey, then type BACKUP: ") != "BACKUP":
                parser.error("Primary complete. Resume with --fido provision --backup")
            enroll(PUBLIC, backup=True)
        else:
            enroll(PUBLIC, backup=args.backup, resume=args.command == "init")
        return
    backup = PUBLIC.with_name("release-backup.pub")
    if args.command == "provision" and not args.piv:
        parser.error("Provisioning requires --piv")
    if args.command == "sign":
        if args.backup and not args.fido:
            parser.error("Use --backup only to select the recovery FIDO2 handle")
        if args.output.exists():
            parser.error("Refusing to overwrite an existing manifest")
        artifacts = {system: path for system, path in
                     (("Windows", args.windows), ("Darwin", args.macos)) if path}
        payload = manifest_payload(args.version, artifacts, args.days)
        trusted = read_release_pair(PUBLIC, backup)
    else:
        target = backup if args.backup else PUBLIC
        if target.exists() or target.is_symlink() or (args.key and args.key.exists()):
            parser.error("Refusing to overwrite an existing release identity")
        if not args.backup and backup.exists():
            parser.error("Unexpected recovery file; verify existing identities first")
        if args.backup and not PUBLIC.is_file():
            parser.error("Enroll the primary key first")
        trusted = (read_release_key(PUBLIC),) if args.backup else ()

    generated = None
    with ExitStack() as stack:
        if args.fido:
            from packagers.release_fido import FidoSigner
            key = FidoSigner(args.backup)
            if key.public != trusted[int(args.backup)]:
                parser.error("Wrong FIDO2 identity for this role")
        elif args.piv:
            try:
                from packagers.release_piv import generate_on_device, open_piv
            except ImportError as exc:
                parser.error(f"Use the dedicated YubiKey release environment: {exc}")
            if args.command == "provision":
                generated = generate_on_device("Backup" if args.backup else "Primary")
                print("Key generated. If interrupted, use --piv init on this device, not provision.")
            key = stack.enter_context(open_piv())
        else:
            key = pem_key(args)

        actual = key.public if args.fido else key.public_key().public_bytes_raw()
        if args.command != "sign":
            if actual in trusted or (generated is not None and generated != actual):
                parser.error("Duplicate key or card changed during enrollment")
            if args.piv:
                print("Public key in PIV 9c:", actual.hex())
                if generated is None and input("Verify the dedicated key independently. Type BIND: ") != "BIND":
                    parser.error("Binding cancelled")
                print("Confirm a random enrollment challenge, not a release.")
                key.prove_possession()
            with target.open("x", encoding="ascii", newline="\n") as f:
                f.write(actual.hex() + "\n")
            print("Verified. Only public key written to", target)
            return
        if actual not in trusted:
            parser.error("Wrong release identity")
        print(json.dumps(json.loads(payload), indent=2))
        if input("Match these hashes against the approved, OS-signed artifacts. Type APPROVE: ") != "APPROVE":
            parser.error("Approval cancelled")
        envelope = sign_manifest(key, payload)

    for system in artifacts:
        print(verify_manifest(envelope, (actual,), system, "0.0.0"))
    with args.output.open("xb") as f:
        f.write(envelope)


def pem_key(args):
    if args.command == "init":
        password = getpass.getpass("New offline key passphrase: ")
        if len(password) < 16 or password != getpass.getpass("Confirm passphrase: "):
            raise SystemExit("Use a matching passphrase of at least 16 characters")
        key = Ed25519PrivateKey.generate()
        encoded = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.BestAvailableEncryption(password.encode()))
        with os.fdopen(os.open(args.key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(encoded)
        return key
    key = serialization.load_pem_private_key(
        args.key.read_bytes(), password=getpass.getpass("Offline key passphrase: ").encode()
    )
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("Expected an Ed25519 private key")
    return key


if __name__ == "__main__":
    main()
