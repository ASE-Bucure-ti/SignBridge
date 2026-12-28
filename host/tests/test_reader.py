"""Real Qt event loop, no vendor DLL, PIN, browser or external service."""

import os
import subprocess
import sys
import threading
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtTest import QTest

from replay_safenet import make_request
from signbridge.gui import app as gui
from signbridge.utils.instance import InstanceLock


def probe_window(name):
    """New browser process: real Qt, real OS lock, fake middleware."""
    from _replay_host import SimulatedLibrary

    qt = gui.QApplication([])
    manager = gui.PKCS11Manager()
    manager.load = lambda: manager._libs.append(("test", SimulatedLibrary(1, True), ""))
    lock = InstanceLock(name, track_owner=True)
    with patch.object(gui, "InstanceLock", return_value=lock), \
            patch.object(gui, "PKCS11Manager", return_value=manager), \
            patch.object(gui.SignBridgeWindow, "_start_stdin_listener"):
        window = gui.SignBridgeWindow()
        if not window._owns_reader:
            assert not manager.is_loaded
            print("busy", lock.owner_pid())
        else:
            deadline = time.monotonic() + 3
            while not window._token_combo.count() and time.monotonic() < deadline:
                QTest.qWait(10)
            print("tokens", window._token_combo.count())
        window.close()
        qt.processEvents()


class ReaderTests(unittest.TestCase):
    def test_cross_process_exclusion_and_exit(self):
        name = "SignBridge.Test." + uuid.uuid4().hex
        code = ("from signbridge.utils.instance import InstanceLock; import sys; "
                "lock = InstanceLock(sys.argv[1]); print(lock.acquire(), flush=True); input()")
        with subprocess.Popen([sys.executable, "-c", code, name], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as child:
            self.assertEqual(child.stdout.readline().strip(), "True")
            lock = InstanceLock(name)
            self.addCleanup(lock.close)
            self.assertFalse(lock.acquire())
            child.communicate("\n", timeout=10)
        self.assertTrue(lock.acquire())

    def test_timeout_does_not_start_next_vendor(self):
        pause = threading.Event()
        manager = gui.PKCS11Manager()
        slow = Mock()
        slow.get_slots.side_effect = lambda **kw: pause.wait(3) and []
        other = Mock()
        manager._libs = [("slow", slow, ""), ("other", other, "")]
        try:
            self.assertEqual(manager.iter_token_slots(timeout_s=0.05), [])
            self.assertTrue(manager.probe_active)
            self.assertEqual(manager.iter_token_slots(timeout_s=0.05), [])
            other.get_slots.assert_not_called()
            self.assertEqual(slow.get_slots.call_count, 1)
        finally:
            pause.set()
            manager._probe_thread.join(timeout=4)


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = gui.QApplication.instance() or gui.QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.read_threads = []
        self.timeline = []
        self.release = threading.Event()
        self.probing = threading.Event()
        self.detected = True
        self.block = False
        self.slot = SimpleNamespace(slot_id=1, get_token=self.read)
        library = SimpleNamespace(get_slots=lambda **kw: [self.slot] if self.detected else [])
        self.manager = gui.PKCS11Manager()
        self.manager.load = lambda: self.manager._libs.append(("test", library, ""))
        self.callback = self.mock("send_error_callback")
        self.mock("PKCS11Manager", return_value=self.manager)
        self.lock = InstanceLock("SignBridge.Test." + uuid.uuid4().hex, track_owner=True)
        self.addCleanup(self.lock.close)
        self.mock("InstanceLock", return_value=self.lock)
        self.update = self.mock("start_check").return_value
        self.mock("find_certificate_by_id", return_value=SimpleNamespace(subject_cn="fake"))
        self.mock("find_private_key", return_value=object())
        self.mock("process_request", return_value={"status": "ok"})
        stdin = patch.object(gui.SignBridgeWindow, "_start_stdin_listener")
        stdin.start()
        self.addCleanup(stdin.stop)
        self.win = gui.SignBridgeWindow()
        self.win.show()
        self.win._handle_message(make_request("http://127.0.0.1:1", "FAKE"))
        self.win._signals.signing_complete.connect(lambda r: self.timeline.append("done"))
        self.wait_for(self.win._sign_btn.isEnabled)

    def mock(self, name, **kwargs):
        p = patch.object(gui, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def tearDown(self):
        self.release.set()
        self.win.close()
        self.wait_for(lambda: not self.win.isVisible())
        self.win.deleteLater()
        self.qt.processEvents()

    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertTrue(predicate())

    def read(self):
        self.read_threads.append(threading.current_thread().name)
        if self.block:
            self.probing.set()
            self.release.wait(5)
        self.timeline.append("read")

        def open_session(**kwargs):
            self.timeline.append("open")
            return SimpleNamespace(close=lambda: self.timeline.append("closed"))

        return SimpleNamespace(label="SIMULATED", open=open_session)

    def add_eid(self):
        self.wait_for(lambda: not self.win._refresh_busy())
        library = Mock()
        library.get_slots.return_value = [
            SimpleNamespace(slot_id=1, get_token=lambda: SimpleNamespace(label="ADVANCED SIGNATURE PIN"))
        ]
        self.manager._libs.append(("IDEMIA RO eID", library, ""))
        return library

    def test_auto_refresh_and_sign_do_not_start_blocking_second_reader(self):
        eid = self.add_eid()
        eid.get_slots.side_effect = lambda **kw: self.release.wait(5) and []
        w = self.win
        reads = len(self.read_threads)
        w._refresh_btn.click()
        self.wait_for(lambda: len(self.read_threads) > reads and not w._refresh_busy())
        w._refresh_timer.start(40)
        self.wait_for(lambda: len(self.read_threads) > reads + 1)
        w._pin_input.setText("simulated")
        w._sign_btn.click()
        self.wait_for(lambda: "done" in self.timeline)
        eid.get_slots.assert_not_called()
        self.assertFalse(w._scan_all.isEnabled())
        self.assertIn("closed", self.timeline)
        self.callback.assert_not_called()

    def test_auto_discovery_falls_back_to_eid_without_a_signing_token(self):
        eid = self.add_eid()
        w = self.win
        self.detected = False
        w._refresh_btn.click()
        self.wait_for(lambda: w._token_combo.currentData().vendor == "IDEMIA RO eID")
        self.assertTrue(w._sign_btn.isEnabled())
        self.detected = True
        self.slot.get_token = lambda: SimpleNamespace(label="PKI Application (User PIN)")
        self.wait_for(lambda: not w._refresh_busy())
        w._refresh_btn.click()
        self.wait_for(lambda: eid.get_slots.call_count == 2 and not w._refresh_busy())
        self.assertEqual(w._token_combo.count(), 1)
        self.assertEqual(w._token_combo.currentData().vendor, "IDEMIA RO eID")

    def test_opt_in_preserves_selection_but_never_transfers_pin(self):
        eid = self.add_eid()
        w = self.win
        w._scan_all.click()
        self.wait_for(lambda: w._token_combo.count() == 2)
        w._pin_input.setText("first")
        w._token_combo.setCurrentIndex(1)
        self.assertEqual(w._pin_input.text(), "")
        w._pin_input.setText("second")
        w._refresh_timer.start(40)
        self.wait_for(lambda: eid.get_slots.call_count >= 3 and not w._refresh_busy())
        w._refresh_timer.stop()
        self.assertEqual(w._token_combo.currentData().vendor, "IDEMIA RO eID")
        self.assertEqual(w._pin_input.text(), "second")
        w._scan_all.click()
        self.wait_for(lambda: w._token_combo.count() == 1)
        self.assertEqual(w._token_combo.currentData().vendor, "test")
        self.assertEqual(w._pin_input.text(), "")

    def test_hotplug_before_click_and_drain_in_flight(self):
        w = self.win
        self.assertEqual(w._refresh_timer.interval(), 5000)
        self.assertTrue(w._refresh_timer.isActive())
        w._refresh_timer.start(40)
        self.detected = False
        self.wait_for(lambda: not w._sign_btn.isEnabled())
        self.detected = True
        self.wait_for(w._sign_btn.isEnabled)
        self.block = True
        self.wait_for(self.probing.is_set)
        w._pin_input.setText("simulated")
        w._sign_btn.click()
        self.assertFalse(w._refresh_timer.isActive())
        self.assertFalse(w._refresh_btn.isEnabled())
        w._on_tokens_refreshed([])
        self.assertEqual(w._token_combo.count(), 1)
        self.assertNotIn("open", self.timeline)
        self.release.set()
        self.wait_for(lambda: "done" in self.timeline)
        self.assertEqual(self.timeline[-3:], ["open", "closed", "done"])
        self.assertNotIn("MainThread", self.read_threads)
        reads = len(self.read_threads)
        w._refresh_tokens()
        QTest.qWait(120)
        self.assertEqual(len(self.read_threads), reads)
        self.callback.assert_not_called()

    def test_close_during_probe_does_not_sign_or_double_notify(self):
        w = self.win
        self.block = True
        w._refresh_timer.start(40)
        self.wait_for(self.probing.is_set)
        w._pin_input.setText("simulated")
        w._sign_btn.click()
        w.close()
        self.assertTrue(w.isVisible())
        self.assertTrue(w._owns_reader)
        self.release.set()
        self.wait_for(lambda: not w.isVisible())
        self.assertFalse(w._owns_reader)
        self.assertNotIn("open", self.timeline)
        self.callback.assert_called_once()
        self.assertEqual(self.callback.call_args.kwargs["error_code"], "CANCELLED_BY_USER")

    def test_disconnect_cancels_unconfirmed_request(self):
        self.win._on_disconnect()
        self.wait_for(lambda: not self.win.isVisible())
        self.callback.assert_called_once()
        self.assertNotIn("open", self.timeline)
        self.assertFalse(self.win._owns_reader)

    def second_window(self):
        code = ("import sys; sys.path.insert(0, 'tests'); "
                "from test_reader import probe_window; probe_window(sys.argv[1])")
        return subprocess.check_output(
            [sys.executable, "-B", "-c", code, self.lock.name], text=True, timeout=12,
        ).strip()

    def test_next_process_reads_token_while_first_host_lingers(self):
        closing = threading.Event()

        def close_session():
            closing.set()
            self.release.wait(15)
            self.timeline.append("closed")

        self.manager.open_session = Mock(return_value=SimpleNamespace(close=close_session))
        self.win._pin_input.setText("simulated")
        self.win._sign_btn.click()
        self.wait_for(closing.is_set)
        try:
            self.assertEqual(self.second_window(), f"busy {os.getpid()}")
        finally:
            self.release.set()
        self.wait_for(lambda: "done" in self.timeline)
        self.assertLess(self.timeline.index("closed"), self.timeline.index("done"))
        self.assertFalse(self.win._owns_reader)
        self.assertIsNone(self.lock.owner_pid())
        self.win.close()
        self.assertFalse(self.win.isVisible())
        # This process deliberately stays alive past closeEvent and before handoff.
        self.assertEqual(self.second_window(), "tokens 1")
        self.win.handoff_update()
        self.win.handoff_update()
        self.update.handoff.assert_called_once()
        self.callback.assert_not_called()

    def test_failed_session_close_retains_lock_and_skips_update(self):
        session = SimpleNamespace(close=Mock(side_effect=OSError("failed")))
        self.manager.open_session = Mock(return_value=session)
        self.win._pin_input.setText("simulated")
        self.win._sign_btn.click()
        self.wait_for(lambda: "done" in self.timeline)
        self.win.close()
        self.assertTrue(self.win._session_close_failed)
        self.assertTrue(self.win._owns_reader)
        self.win.handoff_update()
        self.update.handoff.assert_not_called()

    def test_expired_close_grace_never_releases_live_probe(self):
        self.block = True
        self.win._refresh_timer.start(40)
        self.wait_for(self.probing.is_set)
        with patch.object(gui, "DEFAULT_VENDOR_ENUM_TIMEOUT_S", 0):
            self.win.close()
            self.wait_for(lambda: not self.win.isVisible())
        self.assertTrue(self.win._owns_reader)
        self.win.handoff_update()
        self.update.handoff.assert_not_called()
        self.release.set()
        self.wait_for(lambda: not self.win._refresh_busy())
