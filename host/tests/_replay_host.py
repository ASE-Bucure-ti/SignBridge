"""Single-use child of replay_safenet.py. All instrumentation dies with this process."""

import argparse
import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from signbridge.gui import app as gui


class SimulatedLibrary:
    """Every scan has the same cost, regardless of signing state or proximity to exit."""

    def __init__(self, delay_ms, has_token):
        self.delay = delay_ms / 1000
        self.has_token = has_token

    def get_slots(self, *, token_present):
        if not self.has_token:
            time.sleep(self.delay)
            return []
        token = SimpleNamespace(
            label="SIMULATED", manufacturer_id="test", model="test",
            open=lambda user_pin: SimpleNamespace(close=lambda: None),
        )
        first_read = True

        def get_token():
            nonlocal first_read
            if first_read:
                time.sleep(self.delay)
                first_read = False
            return token

        return [SimpleNamespace(slot_id=0, get_token=get_token)]


class SimulatedKey:
    def __getitem__(self, attribute):
        return 0  # RSA

    def sign(self, digest, *, mechanism):
        return bytes(256)  # exercise the host's base64 encoder, not actual cryptography


def now():
    return time.perf_counter_ns() // 1_000_000


class Trace:
    def __init__(self):
        self.start = now()
        self.click = None
        self.done = None
        self.status = "no result"
        self.scans = []
        self.started_scans = []
        self.active = {}
        self.timed_out = set()
        self.scanned_vendors = set()
        self.selected_vendor = None

    @contextmanager
    def call(self, name):
        thread = threading.get_ident()
        self.active[thread] = (name, now())
        try:
            yield
        finally:
            del self.active[thread]

    def exit(self, code):
        # Snapshot at the real run_gui exit boundary, not when the callback arrives.
        active = self.active.copy()
        end = now()
        report = {
            "status": self.status,
            "scanned_vendors": sorted(self.scanned_vendors),
            "selected_vendor": self.selected_vendor,
            "timed_out_vendors": sorted(self.timed_out),
            "click_ms": self.click - self.start if self.click is not None else None,
            "sign_to_result_ms": self.done - self.click if self.done and self.click else None,
            "result_to_exit_ms": end - self.done if self.done else None,
            "scans_before_click": len([ms for ms in self.started_scans if self.click and ms < self.click]),
            "scans_after_click": len([ms for ms in self.started_scans if self.click and ms >= self.click]),
            "scan_after_result_ms": self.scans,
            "active_at_exit": [{"call": name, "elapsed_ms": end - start} for name, start in active.values()],
        }
        print("REPLAY", json.dumps(report), file=sys.stderr, flush=True)
        os._exit(code)


class ObservedLibrary:
    def __init__(self, name, library, trace):
        self.name, self.library, self.trace = name, library, trace

    def get_slots(self, *, token_present):
        self.trace.started_scans.append(now())
        self.trace.scanned_vendors.add(self.name)
        if self.trace.done is not None:
            self.trace.scans.append([self.name, now() - self.trace.done])
        with self.trace.call(f"{self.name}.get_slots"):
            slots = self.library.get_slots(token_present=token_present)
        return [self.observe_slot(slot) for slot in slots]

    def observe_slot(self, slot):
        def get_token():
            with self.trace.call(f"{self.name}.get_token"):
                return slot.get_token()

        return SimpleNamespace(slot_id=slot.slot_id, get_token=get_token)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("click_ms", type=int)
    parser.add_argument("probe_ms", type=int)
    parser.add_argument("eid_ms", type=int)
    devices = parser.add_mutually_exclusive_group()
    devices.add_argument("--hardware", action="store_true")
    devices.add_argument("--reader-only", action="store_true")
    args = parser.parse_args()
    trace = Trace()

    class Manager(gui.PKCS11Manager):
        def load(self):
            trace.timed_out = self._hung_vendors
            if args.hardware or args.reader_only:
                super().load()
            else:
                self._libs = [
                    ("SafeNet", SimulatedLibrary(args.probe_ms, True), ""),
                    ("IDEMIA", SimulatedLibrary(args.eid_ms, False), ""),
                ]
            self._libs = [(name, ObservedLibrary(name, lib, trace), path) for name, lib, path in self._libs]

        def open_session(self, slot, pin):
            if args.reader_only:
                # No call to token.open(), login or private-key operations.
                if trace.active:
                    raise RuntimeError("Overlapping native reader calls")
                return SimpleNamespace(close=lambda: None)
            return super().open_session(slot, pin)

    class Window(gui.SignBridgeWindow):
        def _setup_token_refresh(self):
            trace.start = now()
            super()._setup_token_refresh()
            if not args.hardware:
                self._click = gui.QTimer(self)
                self._click.setTimerType(gui.Qt.TimerType.PreciseTimer)
                self._click.setSingleShot(True)
                self._click.timeout.connect(self._simulate_user)
                self._click.start(args.click_ms)

        def _simulate_user(self):
            if not self._sign_btn.isEnabled():
                trace.status = "not ready at click time"
                self.close()
                return
            if args.reader_only and self._token_combo.currentData().vendor != "SafeNet eToken":
                trace.status = "SafeNet eToken not selected"
                self.close()
                return
            self._pin_input.setText("simulated")
            self._sign_btn.click()

        def _on_sign_clicked(self):
            trace.click = now()
            trace.selected_vendor = getattr(self._token_combo.currentData(), "vendor", None)
            super()._on_sign_clicked()

        def _on_signing_complete(self, response):
            trace.done = now()
            trace.status = response["status"]
            super()._on_signing_complete(response)

    if not args.hardware:
        gui.find_certificate_by_id = lambda session, cert_id: SimpleNamespace(subject_cn="test")
        gui.find_private_key = lambda session, cert: SimulatedKey()
    gui.PKCS11Manager = Manager
    gui.SignBridgeWindow = Window
    gui.os = SimpleNamespace(_exit=trace.exit)  # intercept only gui.run_gui, not global os._exit
    gui.run_gui()


if __name__ == "__main__":
    main()
