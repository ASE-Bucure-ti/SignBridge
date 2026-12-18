"""
PKCS#11 library + token/session manager.

Handles loading one **or more** vendor PKCS#11 shared libraries, enumerating
available tokens across all of them, and opening authenticated sessions.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import pkcs11
from pkcs11 import lib as pkcs11_lib_mod  # noqa: F401 – needed for type hints

from signbridge.config import get_pkcs11_library_paths
from signbridge.utils.logging_setup import get_logger

logger = get_logger("crypto.pkcs11_manager")

# C_GetSlotList / C_GetTokenInfo can block for a long time (or forever) when
# a vendor probes a reader owned by another middleware. Bound each probe so
# the UI can show results from fast libraries first.
DEFAULT_VENDOR_ENUM_TIMEOUT_S = 12.0


@dataclass(frozen=True)
class TokenSlot:
    """Only the signing worker needs the native handle; UI uses the snapshot."""

    vendor: str
    slot_id: int
    label: str
    slot: pkcs11.Slot


class PKCS11Manager:
    """
    High-level wrapper around the python-pkcs11 library.

    Supports loading **multiple** PKCS#11 vendor libraries simultaneously
    (e.g. SafeNet eToken + IDEMIA RO eID) and aggregating their slots.

    Lifecycle:
        mgr = PKCS11Manager()
        mgr.load()                    # auto-detects & loads all available libs
        slots = mgr.get_token_slots() # enumerate tokens from ALL libs
        session = mgr.open_session(slot, pin)
        ...
        session.close()
    """

    def __init__(self) -> None:
        # list of (vendor_name, pkcs11_lib, lib_path_str) for each loaded lib
        self._libs: list[tuple[str, pkcs11.lib, str]] = []  # type: ignore[type-arg]

        # Legacy single-lib fields (kept for backward-compat helpers)
        self._lib: Optional[pkcs11.lib] = None  # type: ignore[type-arg]
        self._lib_path: Optional[str] = None

        # Vendors whose native enumerate hung past the timeout — skip re-entry
        # for the rest of this process (PKCS#11 is not cancelable mid-call).
        self._hung_vendors: set[str] = set()
        self._probe_thread: threading.Thread | None = None

    # ── Loading ─────────────────────────────────────────────────────────

    def load(self, lib_path: str | None = None) -> None:
        """
        Load PKCS#11 shared library/libraries.

        Parameters
        ----------
        lib_path : str | None
            Explicit single-library path.  When None (default), all vendor
            libraries found on the system are loaded.
        """
        if lib_path is not None:
            self._load_single("Custom", lib_path)
            return

        detected = get_pkcs11_library_paths()
        if not detected:
            raise FileNotFoundError(
                "No PKCS#11 library found. "
                "Place a vendor library in host/libs/ or install the HSM middleware."
            )

        for vendor_name, path in detected:
            try:
                self._load_single(vendor_name, str(path))
            except Exception as exc:
                # One library failing shouldn't prevent the others from loading.
                logger.warning(
                    "Could not load PKCS#11 library %s (%s): %s",
                    vendor_name,
                    path,
                    exc,
                )

        if not self._libs:
            raise FileNotFoundError(
                "PKCS#11 libraries were detected but none could be loaded."
            )

    def _load_single(self, vendor_name: str, lib_path: str) -> None:
        """Load one PKCS#11 library and register it."""
        logger.info("Loading PKCS#11 library [%s]: %s", vendor_name, lib_path)
        loaded = pkcs11.lib(lib_path)
        self._libs.append((vendor_name, loaded, lib_path))

        # Keep ._lib pointing to the first successfully loaded library
        # so that legacy code using `is_loaded` / `_ensure_loaded` still works.
        if self._lib is None:
            self._lib = loaded
            self._lib_path = lib_path

        logger.info("PKCS#11 library [%s] loaded successfully", vendor_name)

    @property
    def is_loaded(self) -> bool:
        return len(self._libs) > 0

    @property
    def loaded_libraries(self) -> list[tuple[str, pkcs11.lib, str]]:  # type: ignore[type-arg]
        """Return a copy of (vendor_name, lib, path) for each loaded library."""
        return list(self._libs)

    # ── Token enumeration ───────────────────────────────────────────────

    @property
    def probe_active(self) -> bool:
        worker = self._probe_thread
        return worker is not None and worker.is_alive()

    def enumerate_library_slots(
        self,
        vendor_name: str,
        lib: pkcs11.lib,  # type: ignore[type-arg]
        *,
        timeout_s: float = DEFAULT_VENDOR_ENUM_TIMEOUT_S,
    ) -> list[TokenSlot]:
        """
        Enumerate token-present slots for a single vendor library.

        Runs the blocking PKCS#11 calls on a helper thread and abandons the
        wait after *timeout_s*.  A timed-out vendor is skipped for subsequent
        calls in this process (native PKCS#11 cannot be canceled).
        """
        if self.probe_active:
            return []
        if vendor_name in self._hung_vendors:
            logger.debug("[%s] Skipping enumerate (previous call timed out)", vendor_name)
            return []

        result: dict[str, object] = {"slots": None, "error": None}

        def _probe() -> None:
            started = time.monotonic()
            try:
                logger.debug("[%s] get_slots start", vendor_name)
                raw_slots = lib.get_slots(token_present=True)
                logger.info(
                    "[%s] Found %d slot(s) with tokens",
                    vendor_name,
                    len(raw_slots),
                )
                usable: list[TokenSlot] = []
                for slot in raw_slots:
                    try:
                        logger.debug("[%s] get_token start", vendor_name)
                        token = slot.get_token()
                        usable.append(TokenSlot(vendor_name, slot.slot_id, token.label.strip(), slot))
                    except Exception as exc:
                        logger.warning(
                            "  [%s] Slot %s: skipped (cannot read token: %s)",
                            vendor_name,
                            slot.slot_id,
                            exc,
                        )
                result["slots"] = usable
            except Exception as exc:
                result["error"] = exc
            finally:
                logger.info("[%s] Probe returned after %.0f ms", vendor_name,
                            (time.monotonic() - started) * 1000)

        worker = threading.Thread(
            target=_probe, daemon=True, name=f"pkcs11-enum-{vendor_name}"
        )
        self._probe_thread = worker
        worker.start()
        worker.join(timeout=timeout_s)

        if worker.is_alive():
            self._hung_vendors.add(vendor_name)
            logger.warning(
                "[%s] Slot enumeration timed out after %.1fs — "
                "skipping this vendor for the rest of the session",
                vendor_name,
                timeout_s,
            )
            return []

        if result["error"] is not None:
            logger.warning(
                "[%s] Failed to enumerate slots: %s",
                vendor_name,
                result["error"],
            )
            return []

        return list(result["slots"] or [])  # type: ignore[arg-type]

    def iter_token_slots(
        self,
        *,
        timeout_s: float = DEFAULT_VENDOR_ENUM_TIMEOUT_S,
        on_update: Callable[[list[TokenSlot]], None] | None = None,
        should_pause: Callable[[], bool] | None = None,
    ) -> list[pkcs11.Slot]:
        """
        Enumerate vendors **one after another** (not in parallel — concurrent
        PKCS#11 against the same PC/SC reader deadlocks).

        After each vendor, *on_update* is invoked with the cumulative slot
        list so the UI can show SafeNet tokens immediately while a slower
        library (e.g. IDEMIA) is still probing.

        If *should_pause* returns True (e.g. signing in progress), remaining
        vendors are deferred so we do not fight an active token session.
        """
        self._ensure_loaded()
        all_slots: list[TokenSlot] = []

        for vendor_name, lib, _lib_path in self._libs:
            # join(timeout) limits the wait, not the native operation. Don't
            # start a different vendor while a timed-out probe owns the reader.
            if self.probe_active:
                break
            if should_pause is not None and should_pause():
                logger.info(
                    "Deferring remaining PKCS#11 probes (session busy); "
                    "have %d slot(s) so far",
                    len(all_slots),
                )
                break

            slots = self.enumerate_library_slots(
                vendor_name, lib, timeout_s=timeout_s
            )
            all_slots.extend(slots)
            if on_update is not None:
                on_update(list(all_slots))

        logger.info("Total token slots across all libraries: %d", len(all_slots))
        return [entry.slot for entry in all_slots]

    def get_token_slots(self) -> list[pkcs11.Slot]:
        """
        Return all slots (with token present) from **every** loaded library.

        Slots from different vendor libraries are merged into a single list.
        Non-accessible slots (e.g. QSCD with restricted PIN) are skipped
        with a warning rather than raising an error.
        """
        return self.iter_token_slots()

    def get_all_slots(self) -> list[pkcs11.Slot]:
        """Return all slots (including empty) from every loaded library."""
        self._ensure_loaded()
        all_slots: list[pkcs11.Slot] = []
        for _, lib, _ in self._libs:
            all_slots.extend(lib.get_slots())
        return all_slots

    # ── Session management ──────────────────────────────────────────────

    def open_session(self, slot: pkcs11.Slot, pin: str) -> pkcs11.Session:
        """
        Open an authenticated (user) session on the given slot.

        Parameters
        ----------
        slot : pkcs11.Slot
            A slot obtained from get_token_slots().
        pin : str
            The token user PIN.
        """
        self._ensure_loaded()
        token = slot.get_token()
        logger.info("Opening session on token: %s", token.label.strip())
        session = token.open(user_pin=pin)
        logger.info("Session opened successfully")
        return session

    # ── Internal ────────────────────────────────────────────────────────

    def _ensure_loaded(self) -> None:
        if not self._libs:
            raise RuntimeError(
                "No PKCS#11 library loaded. Call load() first."
            )
