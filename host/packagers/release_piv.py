"""Optional offline release signer. Never provision or overwrite a PIV slot."""

import getpass
import warnings
from contextlib import contextmanager

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from ykman.device import list_all_devices
from yubikit.core import InvalidPinError
from yubikit.core.smartcard import ApduError, SmartCardConnection, SW
from yubikit.piv import KEY_TYPE, PIN_POLICY, SLOT, TOUCH_POLICY, PivSession


@contextmanager
def open_piv():
    devices = list_all_devices([SmartCardConnection])
    if len(devices) != 1:
        raise SystemExit("Connect exactly one USB YubiKey with PIV enabled.")
    device, _ = devices[0]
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
        if any(m.default_value for m in (session.get_pin_metadata(), session.get_puk_metadata(),
                                         session.get_management_key_metadata())):
            raise SystemExit("Configure non-default PIV PIN, PUK and management key before use.")
        self._public = slot.public_key
        if not isinstance(self._public, Ed25519PublicKey):
            raise SystemExit("Invalid Ed25519 key in PIV 9c.")

    def public_key(self):
        return self._public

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
        print("Touch the YubiKey to approve the release.", flush=True)
        return self.session.sign(SLOT.SIGNATURE, KEY_TYPE.ED25519, message, None)
