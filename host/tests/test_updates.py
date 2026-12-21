"""Offline updater tests. Never start a production installer or contact GitHub."""

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from packagers.release_manifest import manifest_payload, sign_manifest
from signbridge import updates


class UpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.key = Ed25519PrivateKey.generate()
        self.backup = Ed25519PrivateKey.generate()
        self.public = tuple(key.public_key().public_bytes_raw() for key in (self.key, self.backup))
        self.win = self.root / "SignBridge-Setup-1.10.0.exe"
        self.mac = self.root / "SignBridge-1.10.0.pkg"
        self.win.write_bytes(b"test fixture, not executable")
        self.mac.write_bytes(b"macOS fixture")
        payload = manifest_payload("1.10.0", {"Windows": self.win, "Darwin": self.mac}, 30)
        self.manifest = sign_manifest(self.key, payload)
        self.installer = self.win.read_bytes()
        self.check = updates.UpdateCheck(self.root / "cache", self.public, "Windows", "1.9.9")
        self.launch = self.replace("launch_installer")
        self.verify = self.replace("verify_publisher")
        self.fetch = self.replace("_download", side_effect=self.download)

    def replace(self, name, **kwargs):
        p = patch.object(updates, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def download(self, url, limit):
        if url == updates.FEED:
            return [self.manifest]
        return [self.installer[:3], self.installer[3:]]

    def test_windows_signed_upgrade_once_at_handoff(self):
        self.check.stage()
        path, release = self.check.ready
        self.assertEqual(release.name, self.win.name)
        self.assertEqual(self.fetch.call_args.args, (
            f"{updates.RELEASES}/download/v1.10.0/{self.win.name}", len(self.installer)))
        self.verify.assert_called_once_with(path, "Windows")
        self.launch.assert_not_called()
        self.check.handoff()
        self.check.handoff()
        self.check.stage()
        self.launch.assert_called_once_with(path, "Windows")
        self.assertEqual(self.fetch.call_count, 2)

    def test_mac_uses_only_mac_asset(self):
        self.check.system = "Darwin"
        self.installer = self.mac.read_bytes()
        self.check.stage()
        path, release = self.check.ready
        self.assertEqual(release.name, self.mac.name)
        self.check.handoff()
        self.launch.assert_called_once_with(path, "Darwin")

    def test_equal_or_downgrade(self):
        for installed in ("1.10.0", "1.11.0", "2.0.0"):
            self.assertIsNone(updates.verify_manifest(self.manifest, self.public, "Windows", installed))
        self.check.installed = "2.0.0"
        self.check.stage()
        self.fetch.assert_called_once()
        self.verify.assert_not_called()

    def test_wrong_key_or_modified_metadata(self):
        self.check.public_keys = (Ed25519PrivateKey.generate().public_key().public_bytes_raw(), self.public[1])
        self.check.stage()
        self.assertIsNone(self.check.ready)
        self.check.public_keys = self.public
        envelope = json.loads(self.manifest)
        payload = base64.b64decode(envelope["payload"]).replace(b"1.10.0", b"9.99.9")
        envelope["payload"] = base64.b64encode(payload).decode()
        self.manifest = json.dumps(envelope).encode()
        self.check.stage()
        self.assertIsNone(self.check.ready)
        self.verify.assert_not_called()

    def test_invalid_signature_by_platform(self):
        self.verify.side_effect = ValueError("Untrusted publisher")
        self.check.stage()
        self.check.handoff()
        self.verify.assert_called_once()
        self.launch.assert_not_called()

    def test_tampered_or_partial_download(self):
        for body in (b"x" * len(self.installer), b"", b"partial"):
            self.installer = body
            self.check.stage()
            self.check.handoff()
        self.verify.assert_not_called()
        self.launch.assert_not_called()

    def test_recovery_key_authorizes_both_platforms(self):
        payload = manifest_payload("1.10.0", {"Windows": self.win, "Darwin": self.mac}, 30)
        self.manifest = sign_manifest(self.backup, payload)
        self.check.stage()
        self.assertEqual(self.check.ready[1].name, self.win.name)
        mac = updates.verify_manifest(self.manifest, self.public, "Darwin", "1.9.9")
        self.assertEqual(mac.name, self.mac.name)

    def test_bundle_requires_distinct_well_formed_keys(self):
        with patch.object(updates, "is_frozen", return_value=True), \
                patch.object(updates.platform, "system", return_value="Windows"), \
                patch.object(updates, "resource_path", side_effect=lambda name: self.root / name), \
                patch.object(updates, "InstanceLock") as lock, \
                patch.object(updates.threading, "Thread") as worker, \
                patch.dict(os.environ, SIGNBRIDGE_NO_UPDATE="0"):
            (self.root / "release.pub").write_text(self.public[0].hex())
            self.assertIsNone(updates.start_check())
            backup = self.root / "release-backup.pub"
            for bad_value in (self.public[0].hex(), "not-a-key"):
                backup.write_text(bad_value)
                self.assertIsNone(updates.start_check())
            worker.assert_not_called()
            backup.write_text(self.public[1].hex())
            lock.return_value.acquire.side_effect = [True, False, OSError("unavailable")]
            self.assertEqual(updates.start_check().public_keys, self.public)
            self.assertIsNone(updates.start_check())
            self.assertIsNone(updates.start_check())
            lock.assert_called_with("SignBridge.NativeHost.Updater")
            worker.return_value.start.assert_called_once()

    def test_local_replacement_before_launch(self):
        self.check.stage()
        path, _ = self.check.ready
        path.write_bytes(b"x" * len(self.installer))
        self.check.handoff()
        self.launch.assert_not_called()

    def test_short_session_can_resume_after_a_fresh_signature_check(self):
        def disconnected():
            yield self.installer[:5]
            raise ConnectionError("host ended")

        self.fetch.side_effect = [[self.manifest], disconnected(), [self.manifest], [self.installer[5:]]]
        self.check.stage()
        self.assertIsNone(self.check.ready)
        self.verify.assert_not_called()
        second = updates.UpdateCheck(self.check.directory, self.public, "Windows", "1.9.9")
        second.stage()
        self.assertEqual(self.fetch.call_args.args[-1], 5)
        self.assertEqual(second.ready[0].read_bytes(), self.installer)
        self.verify.assert_called_once()
        second.handoff()
        self.launch.assert_called_once()

    def test_expiration_offline_and_malformed(self):
        with patch.object(updates.time, "time", return_value=4_000_000_000):
            self.check.stage()
        self.manifest = b"{"
        self.check.stage()
        self.fetch.side_effect = TimeoutError()
        self.check.stage()
        self.verify.assert_not_called()
        self.assertIsNone(self.check.ready)

    def test_linux_and_development_never_phone_home(self):
        with patch.object(updates, "is_frozen", return_value=True), \
                patch.object(updates.platform, "system", return_value="Linux"):
            self.assertIsNone(updates.start_check())
        self.assertIsNone(updates.start_check())
        self.fetch.assert_not_called()

    def test_version_syntax_cannot_choose_a_path(self):
        for value in ("../2.0", "1.0.1/evil", "2.0.0-beta", "1.01.3", "99999999.0.0"):
            with self.assertRaises(ValueError):
                updates.asset_name("Windows", value)


class PlatformTests(unittest.TestCase):
    def test_resume_requires_exact_range(self):
        with patch.object(updates.requests.Session, "get") as get:
            response = get.return_value.__enter__.return_value
            response.is_redirect = False
            response.status_code = 206
            response.headers = {"Content-Range": "bytes 3-7/8"}
            with self.assertRaises(ValueError):
                list(updates._download(updates.FEED, 8, 4))
            response.headers = {"Content-Range": "bytes 4-7/8"}
            response.iter_content.return_value = [b"mask"]
            self.assertEqual(list(updates._download(updates.FEED, 8, 4)), [b"mask"])
            self.assertEqual(get.call_args.kwargs["headers"]["Range"], "bytes=4-")

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_reject_unsigned_executable(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "unsigned.exe"
            path.write_bytes(b"Not an installer")
            with self.assertRaises(updates.subprocess.CalledProcessError):
                updates.verify_publisher(path, "Windows")

    def test_reject_cleartext_redirect(self):
        with patch.object(updates.requests.Session, "get") as get:
            first = get.return_value.__enter__.return_value
            first.is_redirect = True
            first.headers = {"Location": "http://github.com/unsafe"}
            with self.assertRaises(ValueError):
                list(updates._download(updates.FEED, 1024))
            get.assert_called_once()
