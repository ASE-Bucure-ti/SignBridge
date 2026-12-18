"""Exercise the offline approval CLI without any USB or production key access."""

import io
import sys
import tempfile
import unittest
from contextlib import nullcontext
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from packagers import release_manifest as release


class ReleaseFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.public = root / "release.pub"
        self.output = root / "update.json"
        self.installer = root / "SignBridge-Setup-1.1.0.exe"
        self.installer.write_bytes(b"test fixture")
        self.args = ["sign", "1.1.0", "--windows", str(self.installer), "--output", str(self.output)]
        self.enterContext(patch.object(release, "PUBLIC", self.public))
        self.enterContext(patch.object(sys, "stdin", Mock(isatty=lambda: True)))
        self.enterContext(patch.object(sys, "stdout", io.StringIO()))
        self.enterContext(patch.object(sys, "stderr", io.StringIO()))

    def cli(self, *args, answer="APPROVE"):
        with patch.object(sys, "argv", ["release_manifest.py", *args]), \
                patch("builtins.input", return_value=answer):
            release.main()

    def check_manifest(self):
        result = release.verify_manifest(self.output.read_bytes(), bytes.fromhex(self.public.read_text()),
                                         "Windows", "1.0.0")
        self.assertEqual(result.name, self.installer.name)


class ReleaseTests(ReleaseFixture):
    def test_encrypted_pem_roundtrip_and_nonreplacement(self):
        key = self.public.with_name("test.pem")
        with patch("getpass.getpass", return_value="temporary test phrase only"):
            self.cli("--key", str(key), "init")
            self.assertIn(b"ENCRYPTED PRIVATE KEY", key.read_bytes())
            with self.assertRaises(SystemExit):
                self.cli("--key", str(key), "init")
            self.cli("--key", str(key), *self.args)
            self.check_manifest()


@unittest.skipUnless(find_spec("yubikit"), "Run in the isolated release environment")
class PivTests(ReleaseFixture):
    def setUp(self):
        from packagers import release_piv as piv

        super().setUp()
        self.piv = piv
        self.key = Ed25519PrivateKey.generate()
        self.session = Mock(spec=piv.PivSession)
        for method in (self.session.get_pin_metadata, self.session.get_puk_metadata,
                       self.session.get_management_key_metadata):
            method.return_value.default_value = False
        self.slot = self.session.get_slot_metadata.return_value
        self.slot.key_type = piv.KEY_TYPE.ED25519
        self.slot.public_key = self.key.public_key()
        self.slot.pin_policy = piv.PIN_POLICY.ALWAYS
        self.slot.touch_policy = piv.TOUCH_POLICY.ALWAYS
        self.session.sign.side_effect = lambda slot, kind, data, digest: self.key.sign(data)
        device = Mock()
        device.open_connection.return_value = nullcontext()
        self.enterContext(patch.object(piv, "list_all_devices", return_value=[(device, None)]))
        self.enterContext(patch.object(piv, "PivSession", return_value=self.session))
        self.pin = self.enterContext(patch("getpass.getpass", return_value="test input"))

    def test_bind_without_pin_then_verify_approved_signature(self):
        self.cli("--piv", "init", answer="BIND")
        self.pin.assert_not_called()
        self.session.sign.assert_not_called()
        self.cli("--piv", *self.args)
        self.check_manifest()
        self.session.verify_pin.assert_called_once()
        self.session.sign.assert_called_once()
        slot, kind, data, digest = self.session.sign.call_args.args
        self.assertEqual((slot, kind, digest), (self.piv.SLOT.SIGNATURE, self.piv.KEY_TYPE.ED25519, None))
        self.assertTrue(data.startswith(release.CONTEXT))

    def test_refuse_wrong_card_or_cancel_before_pin(self):
        self.cli("--piv", "init", answer="BIND")
        with self.assertRaises(SystemExit):
            self.cli("--piv", *self.args, answer="CANCEL")
        self.slot.public_key = Ed25519PrivateKey.generate().public_key()
        with self.assertRaises(SystemExit):
            self.cli("--piv", *self.args)
        self.pin.assert_not_called()
        self.session.sign.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_reject_weak_policies(self):
        for attr, value in (("pin_policy", self.piv.PIN_POLICY.ONCE),
                            ("touch_policy", self.piv.TOUCH_POLICY.NEVER)):
            with patch.object(self.slot, attr, value), self.assertRaises(SystemExit):
                self.cli("--piv", "init", answer="BIND")
        self.assertFalse(self.public.exists())

    def test_pin_failure_is_not_retried(self):
        self.cli("--piv", "init", answer="BIND")
        self.session.verify_pin.side_effect = self.piv.InvalidPinError(2)
        with self.assertRaises(SystemExit):
            self.cli("--piv", *self.args)
        self.session.verify_pin.assert_called_once()
        self.session.sign.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_invalid_signature_not_written(self):
        self.cli("--piv", "init", answer="BIND")
        self.session.sign.side_effect = None
        self.session.sign.return_value = bytes(64)
        with self.assertRaises(InvalidSignature):
            self.cli("--piv", *self.args)
        self.assertFalse(self.output.exists())
