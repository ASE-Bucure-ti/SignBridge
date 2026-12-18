"""Replay one inline text request per native host process against a loopback server."""

import argparse
import base64
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def make_request(base, cert_id):
    object_id = str(uuid.uuid4())
    return {
        "protocolVersion": "1.0",
        "requestId": str(uuid.uuid4()),
        "appId": "SignBridge LOCAL TEST ONLY",
        "cert": {"certId": cert_id},
        "metadata": {},
        "objectGroups": [{
            "dataType": "text",
            "mode": "inline",
            "objects": [{
                "id": object_id,
                "content": {"encoding": "utf8", "value": f"SignBridge TEST ONLY {object_id}"},
            }],
            "upload": {"uploadUrl": f"{base}/upload/<objectId>", "signedContentType": "string"},
            "callbacks": {"onSuccess": f"{base}/success", "onError": f"{base}/error"},
        }],
    }


class Backend(BaseHTTPRequestHandler):
    """Keep only delivery metadata, never the signature, certificate or response body."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.connection.settimeout(5)
        request = self.server.request_data
        oid = request["objectGroups"][0]["objects"][0]["id"]
        route = self.path.removeprefix("/api/DigitalSign/")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                raise ValueError
            data = self.rfile.read(length)
            if route == f"upload/{oid}":
                if self.headers.get_content_type() != "text/plain" or not base64.b64decode(data, validate=True):
                    raise ValueError
                time.sleep(self.server.upload_ms / 1000)
                self.server.events.append(("upload", length))
            elif route in ("success", "error"):
                payload = json.loads(data)
                if payload["requestId"] != request["requestId"] or payload["objectId"] != oid:
                    raise ValueError
                if route == "success" and (
                    payload["status"] != "completed" or payload["uploadResult"]["statusCode"] != 200
                ):
                    raise ValueError
                time.sleep(self.server.callback_ms / 1000)
                self.server.events.append((route, payload["status"]))
            else:
                self.send_error(404)
                return
        except (ValueError, KeyError, TypeError):
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"OK")


def trial(server, args, cert_id, case):
    server.events = []
    server.upload_ms = 0 if case == "fast" else args.upload_ms
    server.callback_ms = 0 if case == "fast" else args.callback_ms
    base = f"http://127.0.0.1:{server.server_port}/api/DigitalSign"
    server.request_data = make_request(base, cert_id)
    body = json.dumps(server.request_data, separators=(",", ":")).encode()
    frame = struct.pack("<I", len(body)) + body
    cmd = [
        sys.executable, str(Path(__file__).with_name("_replay_host.py")),
        str(args.click_ms), str(args.probe_ms), str(args.eid_ms),
    ]
    env = dict(os.environ, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
    if args.hardware:
        cmd.append("--hardware")
    else:
        if args.reader_only:
            cmd.append("--reader-only")
        env["QT_QPA_PLATFORM"] = "offscreen"
    # The hardware run is manually approved and closed; never kill a live token operation.
    # connectNative keeps stdin open through the operation. communicate(input=...)
    # closes it immediately, simulating a browser disconnect instead.
    timeout = None if args.hardware or args.reader_only else 45 + (args.click_ms + args.upload_ms + args.callback_ms) / 1000
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors,
    ) as result:
        result.stdin.write(frame)
        result.stdin.flush()
        try:
            result.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if not (args.hardware or args.reader_only):
                result.kill()
            raise
        errors.seek(0)
        stderr = errors.read()
    reports = [line for line in stderr.splitlines() if line.startswith(b"REPLAY ")]
    if result.returncode or not reports:
        if not (args.hardware or args.reader_only):
            sys.stderr.buffer.write(stderr)
        raise RuntimeError(f"Host exited without a clean report (code {result.returncode})")
    report = json.loads(reports[-1][7:])
    print(f"{case}: HTTP={server.events} {json.dumps(report)}", flush=True)
    if (
        report["status"] != "ok" or len(server.events) != 2
        or report["timed_out_vendors"]
        or (args.reader_only and report["selected_vendor"] != "SafeNet eToken")
        or report["active_at_exit"] or report["scan_after_result_ms"] or report["scans_after_click"]
        or server.events[0][0] != "upload" or server.events[1] != ("success", "completed")
        or (not args.hardware and server.events[0][1] != 344)
    ):
        sys.exit("Incomplete signing cycle; stopping. Do not count this as a clean trial.")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["compare", "fast", "current"], default="compare")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--gap-ms", type=int, default=0, help="Pause between rounds, after host exit")
    parser.add_argument("--upload-ms", type=int, default=1300)
    parser.add_argument("--callback-ms", type=int, default=1300)
    parser.add_argument("--click-ms", type=int, default=1500, help="Synthetic Sign click after GUI setup")
    parser.add_argument("--probe-ms", type=int, default=700, help="First token read per simulated scan")
    parser.add_argument("--eid-ms", type=int, default=700, help="Simulated second library scan")
    devices = parser.add_mutually_exclusive_group()
    devices.add_argument("--hardware", action="store_true", help="Manual signing with a real test token")
    devices.add_argument("--reader-only", action="store_true", help="Real scans, no login, fake signing")
    args = parser.parse_args()
    timings = (args.click_ms, args.probe_ms, args.eid_ms, args.upload_ms, args.callback_ms, args.gap_ms)
    if args.repeat < 1 or min(timings) < 0:
        parser.error("Use positive repeat counts and nonnegative timings.")
    cert_id = "SIMULATED"
    if args.hardware:
        if args.mode == "compare":
            parser.error("Select a single --mode for manual hardware trials.")
        print("REAL SIGNATURES on synthetic test text. Use a test token. Enter the PIN only in SignBridge.")
        cert_id = input("Test certificate SHA-1 thumbprint: ").strip().replace(" ", "")
        if not re.fullmatch("[a-fA-F0-9]{40}", cert_id):
            parser.error("Expected a 40-digit SHA-1 thumbprint.")
    cases = ("fast", "current") if args.mode == "compare" else (args.mode,)
    totals = {case: Counter() for case in cases}
    with ThreadingHTTPServer(("127.0.0.1", 0), Backend) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for index in range(args.repeat):
                if index and args.gap_ms:
                    time.sleep(args.gap_ms / 1000)
                for case in cases:
                    report = trial(server, args, cert_id, case)
                    totals[case].update(
                        trials=1, post_result_scan=int(bool(report["scan_after_result_ms"])),
                        active_at_exit=int(bool(report["active_at_exit"])),
                    )
        finally:
            server.shutdown()
    print("Totals:", json.dumps(totals))


if __name__ == "__main__":
    main()
