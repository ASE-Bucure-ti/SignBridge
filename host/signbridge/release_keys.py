"""Pinned release keys and the fixed OpenSSH Ed25519-SK/SSHSIG v1 profile."""

import base64
import hashlib
import re
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

SK = b"sk-ssh-ed25519@openssh.com"
APPLICATION = b"ssh:signbridge-release"
RELEASE_NAMESPACE = b"signbridge-release-v1"
ENROLL_NAMESPACE = b"signbridge-enrollment-v1"


def field(value: bytes) -> bytes:
    return len(value).to_bytes(4, "big") + value


def sk_blob(raw: bytes) -> bytes:
    return field(SK) + field(raw) + field(APPLICATION)


def parse_sk_public(line: bytes) -> bytes:
    parts = line.split()
    if len(parts) < 2 or parts[0] != SK:
        raise ValueError("Expected an OpenSSH Ed25519-SK public key")
    blob = base64.b64decode(parts[1], validate=True)
    start = len(field(SK)) + 4
    raw = blob[start:start + 32]
    if len(raw) != 32 or blob != sk_blob(raw):
        raise ValueError("Not an Ed25519-SK key for the dedicated SignBridge application")
    return blob


def read_release_key(path: Path) -> bytes:
    line = path.read_bytes().strip()
    if re.fullmatch(b"[0-9a-f]{64}", line):
        return bytes.fromhex(line.decode("ascii"))
    blob = parse_sk_public(line)
    if line != SK + b" " + base64.b64encode(blob):
        raise ValueError("Unexpected metadata in release trust file")
    return blob


def read_release_pair(primary: Path, backup: Path) -> tuple[bytes, bytes]:
    keys = read_release_key(primary), read_release_key(backup)
    if keys[0] == keys[1] or len(keys[0]) != len(keys[1]):
        raise ValueError("Expected distinct release keys of the same type")
    return keys


def verify_sk(blob: bytes, signature: bytes, message: bytes, namespace: bytes) -> None:
    """OpenSSH PROTOCOL.sshsig + PROTOCOL.u2f, without a subprocess on clients.

    Only one algorithm, application, hash and wire format are accepted. Match
    the entire fixed prefix against a *local* key, not a key chosen by the feed.
    """
    start = len(field(SK)) + 4
    raw = blob[start:start + 32]
    if len(raw) != 32 or blob != sk_blob(raw):
        raise InvalidSignature
    parameters = field(namespace) + field(b"") + field(b"sha512")
    inner = field(SK) + (64).to_bytes(4, "big")
    # The only variable bytes are the 64-byte signature and 5 bytes of
    # authenticator data (user presence/verification flags and counter).
    prefix = (b"SSHSIG\x00\x00\x00\x01" + field(blob) + parameters
              + (len(inner) + 69).to_bytes(4, "big") + inner)
    if len(signature) != len(prefix) + 69 or not signature.startswith(prefix):
        raise InvalidSignature
    auth = signature[-5:]
    if auth[0] != 0x05:  # user presence AND user verification; no extensions
        raise InvalidSignature
    signed = b"SSHSIG" + parameters + field(hashlib.sha512(message).digest())
    data = hashlib.sha256(APPLICATION).digest() + auth + hashlib.sha256(signed).digest()
    Ed25519PublicKey.from_public_bytes(raw).verify(signature[-69:-5], data)
