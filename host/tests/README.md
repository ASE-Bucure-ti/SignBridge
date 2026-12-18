# Local replay: SignBridge token refresh at shutdown

Run from `host/` with the normal host dependencies (`requirements.txt`). No build,
browser extension, installed native host, client logs or production endpoints required.

```powershell
.\venv\Scripts\python.exe -m unittest discover -s tests -v
.\venv\Scripts\python.exe tests\replay_safenet.py --repeat 4
.\venv\Scripts\python.exe tests\windows_handoff.py
```

`windows_handoff.py` requires Inno Setup 6. It compiles a throwaway installer for
a text marker, with the same mutex logic and launch flags but an isolated mutex
name, temporary destination and no browser registration. It never runs a release.

Each replay round starts two separate host processes, one request per process:

- `fast`: current host, loopback HTTP with no added latency.
- `current`: current host, 1,300 ms upload delay and 1,300 ms callback delay.

Stopping the timer is now production behaviour. A trial fails if any new probe
starts after click, any native probe is active at exit, or HTTP delivery differs.
`scans_before_click` counts per-library scans, not timer ticks.

The parent sends a length-prefixed native message with a single 57-byte synthetic
text in `objectGroups`. It checks the Base64 `text/plain` upload and the success
callback (including both IDs) on `127.0.0.1` only. The real Qt event loop, 5 s
refresh timer, 2 s auto-close, host parser, signing workflow and HTTP code run.
By default the GUI runs offscreen, the key returns dummy bytes (344 bytes after
Base64), and **no vendor DLL is loaded**. There is no simulated failure state
carried from one process to the next.

The original log provides total processing time, not the actual split between
upload and callback, exact click times or duration of each PKCS#11 call. Delays
are test inputs, not measured server or driver performance. The fake first
library delays its first token read on each scan; the second takes time to
enumerate and produces no usable token.

## Vary one factor

```powershell
# Two normal refresh ticks before the simulated click; slower first token read.
.\venv\Scripts\python.exe tests\replay_safenet.py --click-ms 11000 --probe-ms 880 --eid-ms 50 --upload-ms 1100 --callback-ms 1500

# Same HTTP latency as the default, but different click timing or faster probes.
.\venv\Scripts\python.exe tests\replay_safenet.py --mode current --click-ms 2900
.\venv\Scripts\python.exe tests\replay_safenet.py --mode current --probe-ms 80 --eid-ms 80

# No artificial HTTP latency; can a late click still overlap shutdown?
.\venv\Scripts\python.exe tests\replay_safenet.py --mode fast --click-ms 3600

# Negative control: inject a scan longer than the 12 s timeout. Expect nonzero
# exit, timed_out_vendors=["SafeNet"], an error callback and no upload.
.\venv\Scripts\python.exe tests\replay_safenet.py --mode current --probe-ms 12600 --click-ms 16000
```

`scan_after_result_ms` lists scans starting after the GUI receives the result,
with times relative to that result. `active_at_exit` samples `get_slots` and
`get_token` calls immediately before `run_gui()` invokes `os._exit`. A scan can
finish before shutdown. An unfinished call is not proof that the next process
will encounter a frozen driver. `timed_out_vendors` reports actual host timeouts
in this process. An incomplete trial stops the replay, including when the click
was too early for token detection.

## Optional: confirm on a real test token

For **read-only** hardware checks, use an idle test reader. The following uses
the vendor libraries to detect the token but replaces session opening and signing;
it never supplies a PIN to hardware. The sign click and loopback requests are simulated.
The trial requires SafeNet eToken to be selected and reports the scanned vendor
names, not token labels or serial numbers. Any vendor timeout fails the trial.
Run the two commands sequentially, with no other signing operation active.

```powershell
.\venv\Scripts\python.exe tests\replay_safenet.py --reader-only --mode current --click-ms 27200 --upload-ms 440 --callback-ms 470
.\venv\Scripts\python.exe tests\replay_safenet.py --reader-only --mode compare --repeat 10 --click-ms 1800 --gap-ms 500
```

### Real signatures (separate, opt-in)

Use a dedicated test workstation and a **test** token, not a live signing session.
This mode creates real signatures over `SignBridge TEST ONLY <random UUID>`.
Only the loopback server receives them; it does not log or save their contents.
The terminal asks for the test certificate's SHA-1 thumbprint. Enter the PIN
only in the normal SignBridge window. Each signature requires manual approval.

```powershell
.\venv\Scripts\python.exe tests\replay_safenet.py --hardware --mode fast --repeat 10 --gap-ms 9000
.\venv\Scripts\python.exe tests\replay_safenet.py --hardware --mode current --repeat 10 --gap-ms 9000
```

Keep the token, reader, middleware versions, enabled libraries and click timing
comparable. `--gap-ms` is measured from process exit, not from the callback.
In hardware mode `--click-ms`, `--probe-ms` and `--eid-ms` have no effect.
If detection fails, wait for the 12 s timeout per library, then close the window.
Compare the previous `active_at_exit` with the next `timed_out_vendors`.
Stop at a failure, verify the reader is working again before changing modes,
and repeat in reverse order. A failure after clean exits in both modes weakens
the post-sign refresh hypothesis.
