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
    identity.add_argument("--piv", action="store_true", help="Existing YubiKey Ed25519 PIV 9c; init only reads its public key")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    sign = commands.add_parser("sign")
    sign.add_argument("version")
    sign.add_argument("--windows", type=Path)
    sign.add_argument("--macos", type=Path)
    sign.add_argument("--days", type=int, default=180)
    sign.add_argument("--output", type=Path, default=Path("signbridge-update.json"))
    args = parser.parse_args()
    if (args.key and args.key.resolve().is_relative_to(HOST.parent)) or not sys.stdin.isatty():
        parser.error("Run interactively and keep the private key outside this checkout")
    if args.command == "init" and (PUBLIC.exists() or (args.key and args.key.exists())):
        parser.error("Refusing to overwrite an existing release identity")
    if args.command == "sign":
        if args.output.exists():
            parser.error("Refusing to overwrite an existing manifest")
        artifacts = {system: path for system, path in
                     (("Windows", args.windows), ("Darwin", args.macos)) if path}
        payload = manifest_payload(args.version, artifacts, args.days)
        public = bytes.fromhex(PUBLIC.read_text(encoding="ascii").strip())

    with ExitStack() as stack:
        if args.piv:
            try:
                from packagers.release_piv import open_piv
            except ImportError as exc:
                parser.error(f"Use the dedicated YubiKey release environment: {exc}")
            key = stack.enter_context(open_piv())
        else:
            key = pem_key(args)

        actual = key.public_key().public_bytes_raw()
        if args.command == "init":
            if args.piv:
                print("Public key in PIV 9c:", actual.hex())
                if input("Verify the dedicated release key independently. Type BIND: ") != "BIND":
                    parser.error("Binding cancelled")
            with PUBLIC.open("x", encoding="ascii") as f:
                f.write(actual.hex() + "\n")
            print("Verify recovery arrangements. Review and commit ONLY", PUBLIC)
            return
        if actual != public:
            parser.error("Wrong release identity")
        print(json.dumps(json.loads(payload), indent=2))
        if input("Match these hashes against the approved, OS-signed artifacts. Type APPROVE: ") != "APPROVE":
            parser.error("Approval cancelled")
        envelope = sign_manifest(key, payload)

    for system in artifacts:
        print(verify_manifest(envelope, public, system, "0.0.0"))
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
