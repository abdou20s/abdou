"""
Module 5: System Control (system_controller.py)
===============================================

Spec methods (Section 4.2 of PROJECT SPECIFICATIONS N°3):
    - lock_workstation()  : Call Windows lock API
    - prevent_sleep()     : Simulate user activity (block monitor sleep)
    - check_inactivity()  : Return idle time
    - on_session_unlock() : Handle unlock event (callback registration)

Implementation notes:
    - Uses ctypes only — no extra installs.
    - On non-Windows the module imports cleanly; lock/sleep calls become
      printed simulations so the rest of the code is testable.
    - on_session_unlock() registers a callback that fires when the
      Windows session transitions from locked → unlocked. We detect
      this by watching OpenInputDesktop edges in a daemon thread, which
      avoids the complexity of WTSRegisterSessionNotification (that
      would need a Win32 message pump). The rising-edge detection is
      the same pattern used by tools like NirCmd's idle-watcher.
"""

import sys
import time
import threading
import logging
import platform
import ctypes
from ctypes import wintypes

logger = logging.getLogger(__name__)

# We still want this module to *import* cleanly on Linux/macOS so the
# unit tests can run anywhere. IS_WINDOWS gates the actual API calls.
IS_WINDOWS = platform.system() == "Windows"


# ──────────────────────────────────────────────────────────────────────── #
#  Win32 prototypes                                                        #
# ──────────────────────────────────────────────────────────────────────── #

if IS_WINDOWS:
    # We talk to two DLLs:
    #   user32.dll   — UI/session functions (LockWorkStation, etc.)
    #   kernel32.dll — process/timer functions (GetTickCount, etc.)
    _user32   = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32

    # Mirror the LASTINPUTINFO C struct from <winuser.h>. It carries the
    # tick count of the last keyboard or mouse event system-wide.
    class _LASTINPUTINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("dwTime", wintypes.DWORD),
        ]

    # Annotate the prototypes so ctypes does the right type conversions.
    _user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
    _user32.GetLastInputInfo.restype  = wintypes.BOOL
    _kernel32.GetTickCount.restype    = wintypes.DWORD
    _user32.LockWorkStation.restype   = wintypes.BOOL

    # SetThreadExecutionState flags — used by prevent_sleep(). These
    # are bit flags from <winbase.h> that tell Windows "the system is
    # in use, please don't sleep / dim the display".
    ES_CONTINUOUS        = 0x80000000
    ES_SYSTEM_REQUIRED   = 0x00000001
    ES_DISPLAY_REQUIRED  = 0x00000002
    ES_AWAYMODE_REQUIRED = 0x00000040

    _kernel32.SetThreadExecutionState.argtypes = [wintypes.DWORD]
    _kernel32.SetThreadExecutionState.restype  = wintypes.DWORD


# ──────────────────────────────────────────────────────────────────────── #
#  Public class                                                            #
# ──────────────────────────────────────────────────────────────────────── #

class SystemController:
    """
    Wraps the Win32 calls FaceLock needs.

    Args:
        cooldown_seconds : Minimum gap between lock_workstation() calls.
                           Without this, a brief detection flicker could
                           call LockWorkStation many times per second.
    """

    def __init__(self, cooldown_seconds: float = 3.0):
        self._cooldown = cooldown_seconds
        self._last_lock_attempt = 0.0      # monotonic timestamp of last lock
        self._sleep_blocked = False        # are we currently blocking sleep?
        self._simulation_mode = not IS_WINDOWS

        # Plumbing for the on_session_unlock() callback system.
        self._unlock_callbacks = []          # functions to invoke on unlock
        self._watch_thread = None            # the polling thread
        self._watch_stop = threading.Event() # set to signal the thread to stop
        self._previous_locked_state = False  # used for rising-edge detection

        if self._simulation_mode:
            logger.warning(
                "SystemController in SIMULATION mode (not Windows). "
                "Real lock/sleep/idle calls will print instead of executing."
            )

    # ── Spec API ───────────────────────────────────────────────────────── #

    def lock_workstation(self, reason: str = "unspecified") -> bool:
        """
        Lock the Windows session immediately — equivalent to Win+L.

        We add a cooldown gate: if we just locked less than `cooldown`
        seconds ago, the call is silently skipped. This protects against
        the watcher firing several times during the brief moment when
        the lock screen is appearing (no face → "absence" trigger →
        another lock call → ...).

        Args:
            reason : Free-text label for logging — typically the
                     SessionPolicy action ("lock_absence" / "lock_stranger").

        Returns:
            True if the lock command was issued, False if the call was
            suppressed by the cooldown window or failed at the Win32
            level.
        """
        now = time.monotonic()
        if now - self._last_lock_attempt < self._cooldown:
            logger.debug(f"Lock skipped (cooldown). reason={reason}")
            return False
        self._last_lock_attempt = now

        # Off-Windows: just log what would have happened. This keeps
        # the rest of the code path runnable in a Linux dev VM.
        if self._simulation_mode:
            print(f"[SIM] lock_workstation()  reason={reason}")
            return True

        # The actual Win32 call. Returns non-zero on success, zero on
        # failure (in which case GetLastError tells us why).
        ok = bool(_user32.LockWorkStation())
        if ok:
            logger.info(f"Workstation locked. reason={reason}")
        else:
            err = ctypes.get_last_error()
            logger.error(f"LockWorkStation failed (Win32 err={err}).")
        return ok

    def prevent_sleep(self, enable: bool = True) -> bool:
        """
        Tell Windows to keep the system and display awake while the
        watcher is running.

        Why this matters: without it, the screen would dim and Windows
        would sleep after its idle timeout — and we'd lose the camera
        feed (the OS kills the video session). FaceLock can't watch
        the camera if the OS is asleep.

        prevent_sleep(True)  → block sleep + display-off until released.
        prevent_sleep(False) → restore normal power management.

        Implemented via SetThreadExecutionState — the same call that
        OS-level utilities like PowerToys Awake use. No keyboard/mouse
        simulation hack is needed; this is the documented Microsoft API
        for the use case.
        """
        if self._simulation_mode:
            print(f"[SIM] prevent_sleep(enable={enable})")
            self._sleep_blocked = enable
            return True

        if enable:
            # ES_CONTINUOUS    = the state stays set until we clear it
            # ES_SYSTEM_REQUIRED  = don't sleep the system
            # ES_DISPLAY_REQUIRED = don't turn the screen off
            flags = (ES_CONTINUOUS
                     | ES_SYSTEM_REQUIRED
                     | ES_DISPLAY_REQUIRED)
        else:
            # Just ES_CONTINUOUS resets to default behaviour.
            flags = ES_CONTINUOUS

        prev = _kernel32.SetThreadExecutionState(flags)
        ok = prev != 0
        if ok:
            self._sleep_blocked = enable
            logger.info(f"prevent_sleep: enabled={enable} (prev=0x{prev:x}).")
        else:
            logger.error("SetThreadExecutionState returned 0 — call failed.")
        return ok

    def check_inactivity(self) -> float:
        """
        How many seconds since the last keyboard or mouse event,
        system-wide?

        Note: FaceLock's primary trigger is *visual* absence, not idle
        input — but this method is part of the spec and is genuinely
        useful as a secondary signal (e.g. "user hasn't typed in 30 s
        AND face not visible → lock confidence is high").

        Returns:
            Seconds idle. 0.0 in simulation mode (we have no input
            events to read on Linux dev machines).
        """
        if self._simulation_mode:
            return 0.0

        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not _user32.GetLastInputInfo(ctypes.byref(info)):
            return 0.0
        # Subtract the tick count of the last input from the current
        # tick count. dwTime wraps after ~49 days, but we never run
        # that long uninterrupted, so we don't bother handling overflow.
        millis = _kernel32.GetTickCount() - info.dwTime
        return millis / 1000.0

    def on_session_unlock(self, callback) -> None:
        """
        Register a callback to be invoked whenever the Windows session
        transitions from LOCKED → UNLOCKED.

        Why we need this: when Windows locks (whether by us or by the
        user pressing Win+L), the camera goes idle and our policy
        timers go stale. After unlock, the watcher needs to reset its
        absence timer so it doesn't immediately re-lock.

        The callback runs on a daemon thread and takes no arguments.
        Calling on_session_unlock() multiple times registers multiple
        callbacks; all of them fire on each unlock event.

        Implementation detail: a single watcher thread polls
        is_session_locked() at 1 Hz and emits a callback on the rising
        edge of (was_locked → is_unlocked). This is the simplest robust
        approach without a Win32 message pump (which would otherwise
        require WTSRegisterSessionNotification + window message loop).
        """
        if not callable(callback):
            raise TypeError("callback must be callable")
        self._unlock_callbacks.append(callback)
        self._ensure_watcher_running()
        logger.info("on_session_unlock: callback registered.")

    # ── Lock-state helpers ────────────────────────────────────────────── #

    def is_session_locked(self) -> bool:
        """
        Best-effort check: is the current session currently locked?

        The standard trick is OpenInputDesktop — when Windows is on the
        Secure Desktop (the lock/login screen), our process is on the
        regular user desktop and OpenInputDesktop fails. We use that
        failure as our "session is locked" signal.

        Returns:
            True if the session appears locked, False otherwise (or
            on any error / non-Windows).
        """
        if self._simulation_mode:
            return False
        try:
            DESKTOP_SWITCHDESKTOP = 0x0100
            hdesk = _user32.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
            if hdesk == 0:
                # Open failed → we're not on the input desktop → locked.
                return True
            _user32.CloseDesktop(hdesk)
            return False
        except Exception as e:
            logger.debug(f"is_session_locked: {e}")
            return False

    # ── Internal: unlock-event watcher thread ─────────────────────────── #

    def _ensure_watcher_running(self):
        """
        Start the unlock-detection thread if it isn't already running.
        Idempotent — calling twice doesn't spawn two threads.
        """
        if self._watch_thread is not None and self._watch_thread.is_alive():
            return
        self._watch_stop.clear()
        # daemon=True means the thread won't keep the process alive —
        # Ctrl+C / sys.exit() will still terminate cleanly.
        self._watch_thread = threading.Thread(
            target=self._watch_loop, daemon=True, name="FaceLock-UnlockWatcher"
        )
        self._watch_thread.start()

    def _watch_loop(self):
        """
        Background loop: poll the lock state once per second and fire
        every registered callback when we detect a locked → unlocked
        transition.
        """
        # Initialise to current state so we don't fire spuriously on
        # startup (we only want to detect *transitions*, not initial
        # state).
        self._previous_locked_state = self.is_session_locked()
        while not self._watch_stop.is_set():
            try:
                locked = self.is_session_locked()
                if self._previous_locked_state and not locked:
                    # Rising edge: locked → unlocked
                    logger.info("Session unlock detected — firing callbacks.")
                    # Iterate over a copy so a callback that modifies
                    # the list (rare but possible) doesn't break
                    # iteration.
                    for cb in list(self._unlock_callbacks):
                        try:
                            cb()
                        except Exception as e:
                            logger.exception(
                                f"on_session_unlock callback raised: {e}"
                            )
                self._previous_locked_state = locked
            except Exception as e:
                logger.debug(f"watcher loop: {e}")
            # Wait up to 1 s, but wake immediately if stop is signalled.
            self._watch_stop.wait(1.0)

    def stop_watcher(self):
        """
        Stop the unlock-event watcher thread cleanly. Called on
        shutdown so the process can exit without dangling threads.
        """
        self._watch_stop.set()
        if self._watch_thread is not None:
            self._watch_thread.join(timeout=2.0)

    # ── Backward-compatible alias ─────────────────────────────────────── #

    def idle_seconds(self) -> float:
        """Older name kept for any code still using idle_seconds()."""
        return self.check_inactivity()
