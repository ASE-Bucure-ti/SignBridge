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
        self.mock("InstanceLock").return_value.acquire.return_value = True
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
        self.release.set()
        self.wait_for(lambda: not w.isVisible())
        self.assertNotIn("open", self.timeline)
        self.callback.assert_called_once()
        self.assertEqual(self.callback.call_args.kwargs["error_code"], "CANCELLED_BY_USER")

    def test_disconnect_cancels_unconfirmed_request(self):
        self.win._on_disconnect()
        self.wait_for(lambda: not self.win.isVisible())
        self.callback.assert_called_once()
        self.assertNotIn("open", self.timeline)
