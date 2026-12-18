"""Offline Ed25519-SK interoperability tests. Never access a real authenticator."""

import base64
import hashlib
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from packagers import release_fido as fido
from packagers import release_manifest as cli
from signbridge import release_keys as keys
from signbridge.updates import verify_manifest


def field(data):
    return len(data).to_bytes(4, "big") + data


class SimulatedSK:
    def __init__(self):
        self.key = Ed25519PrivateKey.generate()
        self.raw = self.key.public_key().public_bytes_raw()
        self.blob = field(keys.SK) + field(self.raw) + field(keys.APPLICATION)

    def sign(self, message, namespace=keys.RELEASE_NAMESPACE, flags=5):
        params = field(namespace) + field(b"") + field(b"sha512")
        ssh_message = b"SSHSIG" + params + field(hashlib.sha512(message).digest())
        auth = bytes([flags]) + (172).to_bytes(4, "big")
        data = hashlib.sha256(keys.APPLICATION).digest() + auth + hashlib.sha256(ssh_message).digest()
        packet = field(keys.SK) + field(self.key.sign(data)) + auth
        return b"SSHSIG" + (1).to_bytes(4, "big") + field(self.blob) + params + field(packet)


def armor(signature):
    return (b"-----BEGIN SSH SIGNATURE-----\n" + base64.encodebytes(signature)
            + b"-----END SSH SIGNATURE-----\n")


class FidoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.primary = SimulatedSK()
        self.backup = SimulatedSK()
        self.trusted = self.primary.blob, self.backup.blob
        self.win = self.root / "SignBridge-Setup-1.1.0.exe"
        self.win.write_bytes(b"test installer")
        self.payload = cli.manifest_payload("1.1.0", {"Windows": self.win}, 1)

    def test_both_keys_and_no_raw_fallback(self):
        for token in (self.primary, self.backup):
            manifest = cli.sign_manifest(token, self.payload)
            self.assertEqual(verify_manifest(manifest, self.trusted, "Windows", "1.0.0").version, "1.1.0")
            with self.assertRaises(InvalidSignature):
                verify_manifest(cli.sign_manifest(token.key, self.payload), self.trusted, "Windows", "1.0.0")

    def test_reject_wrong_domain_touch_only_and_bad_packets(self):
        sign = self.primary.sign
        for packet in (sign(b"x", keys.ENROLL_NAMESPACE), sign(b"x", flags=1), sign(b"x", flags=4),
                       self.backup.sign(b"x"), sign(b"y"), sign(b"x")[:-1], sign(b"x") + b"extra"):
            with self.assertRaises(InvalidSignature):
                keys.verify_sk(self.primary.blob, packet, b"x", keys.RELEASE_NAMESPACE)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "OpenSSH required for independent verification")
    def test_openssh_verifies_fixture(self):
        path = self.root / "challenge.sig"
        path.write_bytes(armor(self.primary.sign(self.payload)))
        subprocess.run(["ssh-keygen", "-Y", "check-novalidate", "-n", keys.RELEASE_NAMESPACE.decode(),
                        "-s", str(path)], input=self.payload, check=True, capture_output=True)

    def test_reject_ssh_login_key_and_mixed_pair(self):
        login = field(keys.SK) + field(self.primary.raw) + field(b"ssh:")
        with self.assertRaises(ValueError):
            keys.parse_sk_public(keys.SK + b" " + base64.b64encode(login))
        a, b = self.root / "release.pub", self.root / "release-backup.pub"
        a.write_bytes(keys.SK + b" " + base64.b64encode(self.primary.blob))
        b.write_text(self.backup.raw.hex())
        with self.assertRaises(ValueError):
            keys.read_release_pair(a, b)

    def test_enroll_resume_and_sign_on_two_devices(self):
        # Only local test files are created. Simulate the OpenSSH operations.
        host = self.root / "repo" / "host"
        host.mkdir(parents=True)
        public = host / "release.pub"
        handles = (self.root / "main-sk", self.root / "backup-sk")
        active = [self.primary, "A"]

        def keygen(*args):
            token, tag = active
            if "-t" in args:
                self.assertIn("verify-required", args)
                self.assertIn("application=ssh:signbridge-release", args)
                path = Path(args[-1])
                path.touch(exist_ok=False)
                path.with_suffix(".pub").write_bytes(
                    keys.SK + b" " + base64.b64encode(token.blob) + b" signbridge-release:" + tag.encode())
            else:
                message = Path(args[-1])
                namespace = args[args.index("-n") + 1].encode()
                message.with_suffix(".sig").write_bytes(armor(token.sign(message.read_bytes(), namespace)))

        with patch.object(fido, "identity", side_effect=lambda backup: handles[int(backup)]), \
                patch.object(fido, "device_tag", side_effect=lambda: active[1]), \
                patch.object(fido, "run_keygen", side_effect=keygen), \
                patch("builtins.input", return_value="GENERATE") as prompt, \
                patch("sys.stdout", new_callable=io.StringIO):
            # An interrupted touch must not publish a key or require regeneration.
            with patch.object(fido, "ssh_sign", side_effect=SystemExit("Cancelled")):
                with self.assertRaises(SystemExit):
                    fido.enroll(public)
            self.assertTrue(handles[0].exists())
            self.assertFalse(public.exists())
            with self.assertRaisesRegex(SystemExit, "Local handle already exists"):
                fido.enroll(public)
            fido.enroll(public, resume=True)
            prompt.assert_called_once()
            with self.assertRaises(SystemExit):
                fido.enroll(public)
            with self.assertRaises(SystemExit):
                fido.enroll(public, backup=True)
            active[:] = self.backup, "B"
            fido.enroll(public, backup=True)
            self.assertEqual(keys.read_release_pair(public, host / "release-backup.pub"), self.trusted)
            self.assertNotIn(b"signbridge-release:", public.read_bytes())
            output = self.root / "signbridge-update.json"
            args = ["release_manifest.py", "--fido", "sign", "--backup", "1.1.0",
                    "--windows", str(self.win), "--output", str(output)]
            prompt.return_value = "APPROVE"
            with patch.object(cli, "PUBLIC", public), patch.object(sys, "argv", args), \
                    patch.object(sys.stdin, "isatty", return_value=True):
                cli.main()
            manifest = output.read_bytes()
            release = verify_manifest(manifest, self.trusted, "Windows", "1.0.0")
            self.assertEqual(release.version, "1.1.0")
            self.assertEqual(release.sha256, hashlib.sha256(self.win.read_bytes()).hexdigest())
            with self.assertRaises(InvalidSignature):
                verify_manifest(manifest, (self.primary.blob,), "Windows", "1.0.0")
