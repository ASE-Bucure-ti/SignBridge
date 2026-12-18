"""Local PIV release signer. Only explicit interactive enrolment may create a key."""

import getpass
import os
import secrets
import subprocess
import sys
import tempfile
import warnings
from contextlib import contextmanager
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from ykman.device import list_all_devices
from yubikit.core import InvalidPinError
from yubikit.core.smartcard import ApduError, SmartCardConnection, SW
from yubikit.piv import KEY_TYPE, PIN_POLICY, SLOT, TOUCH_POLICY, PivSession


def single_device():
    devices = list_all_devices([SmartCardConnection])
    if len(devices) != 1:
        raise SystemExit("Connect exactly one USB YubiKey with PIV enabled.")
    return devices[0]


def require_configured(session):
    if any(m.default_value for m in (session.get_pin_metadata(), session.get_puk_metadata(),
                                     session.get_management_key_metadata())):
        raise SystemExit("Configure non-default PIV PIN, PUK and management key before use.")


def require_empty(session):
    require_configured(session)
    session.check_key_support(KEY_TYPE.ED25519, PIN_POLICY.ALWAYS, TOUCH_POLICY.ALWAYS, generate=True)
    for read, absent in ((session.get_slot_metadata, SW.REFERENCE_DATA_NOT_FOUND),
                         (session.get_certificate, SW.FILE_NOT_FOUND)):
        try:
            read(SLOT.SIGNATURE)
        except ApduError as exc:
            if exc.sw != absent:
                raise
        else:
            raise SystemExit("PIV 9c already has a key or certificate. No changes made.")


def generate_on_device(role):
    """Use ykman's own management authentication prompt, never a CLI secret."""
    if not sys.stdin.isatty() or not sys.stdout.isatty() or os.getenv("CI"):
        raise SystemExit("Run provisioning manually from a private interactive console.")
    device, info = single_device()
    if not info.serial:
        raise SystemExit("Cannot select the YubiKey unambiguously.")
    with device.open_connection(SmartCardConnection) as connection:
        require_empty(PivSession(connection))
    print(f"{role} YubiKey ending in {str(info.serial)[-4:]}: generate non-exportable Ed25519 in PIV 9c.")
    if input("Keep this device connected. Type GENERATE to continue: ") != "GENERATE":
        raise SystemExit("Cancelled. No changes made.")
    device, current = single_device()
    if current.serial != info.serial:
        raise SystemExit("YubiKey changed. No changes made.")
    with device.open_connection(SmartCardConnection) as connection:
        require_empty(PivSession(connection))
    ykman = Path(sys.executable).with_name("ykman.exe" if os.name == "nt" else "ykman")
    with tempfile.TemporaryDirectory() as directory:
        public = Path(directory) / "generated-public.pem"
        subprocess.run([str(ykman), "--device", str(info.serial), "piv", "keys", "generate",
                        "--algorithm", "ED25519", "--pin-policy", "ALWAYS", "--touch-policy", "ALWAYS",
                        "9c", str(public)], check=True)
        key = serialization.load_pem_public_key(public.read_bytes())
        if not isinstance(key, Ed25519PublicKey):
            raise SystemExit("Unexpected key type returned by YubiKey Manager.")
        return key.public_bytes_raw()


@contextmanager
def open_piv():
    device, _ = single_device()
    with device.open_connection(SmartCardConnection) as connection:
        yield PivSigner(PivSession(connection))


class PivSigner:
    """The only signing operation is a single raw Ed25519 signature on 9c."""

    def __init__(self, session):
        self.session = session
        try:
            slot = session.get_slot_metadata(SLOT.SIGNATURE)
        except ApduError as exc:
            if exc.sw == SW.REFERENCE_DATA_NOT_FOUND:
                raise SystemExit("PIV 9c is empty. Provision a dedicated key separately.") from None
            raise
        if (slot.key_type != KEY_TYPE.ED25519 or slot.pin_policy != PIN_POLICY.ALWAYS
                or slot.touch_policy != TOUCH_POLICY.ALWAYS):
            raise SystemExit("Require Ed25519 with PIN=ALWAYS and TOUCH=ALWAYS on PIV 9c.")
        require_configured(session)
        if not slot.generated:
            raise SystemExit("PIV 9c must contain a key generated directly on the device.")
        self._public = slot.public_key
        if not isinstance(self._public, Ed25519PublicKey):
            raise SystemExit("Invalid Ed25519 key in PIV 9c.")

    def public_key(self):
        return self._public

    def prove_possession(self):
        # This domain is distinct from release approvals. No installer is signed.
        challenge = b"SignBridge PIV enrollment v1\0" + secrets.token_bytes(32)
        self._public.verify(self.sign(challenge), challenge)

    def sign(self, message):
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            pin = getpass.getpass("PIV PIN (not SSH/FIDO or OpenPGP): ")
        if not pin:
            raise SystemExit("Signing cancelled.")
        try:
            self.session.verify_pin(pin)
        except InvalidPinError:
            raise SystemExit("PIV PIN rejected. Stopped without retrying.") from None
        finally:
            del pin
        print("Touch the YubiKey to confirm the signature.", flush=True)
        return self.session.sign(SLOT.SIGNATURE, KEY_TYPE.ED25519, message, None)
