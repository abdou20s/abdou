"""
Module: Session Policy (session_policy.py)
==========================================
Pure decision logic — given a stream of identification results, when
should we lock?

Inputs the policy sees, frame by frame:
    - identified_user   : owner_id (str) → owner is here
                          ""               → unknown face is here
                          None             → no face at all

The policy emits one of three actions:
    - "stay_open"
    - "lock_absence"   : owner has been absent too long
    - "lock_stranger"  : an unknown face has been seen continuously

This module is intentionally pure: it doesn't import system controllers,
cameras, or databases. That makes it trivial to unit-test with synthetic
sequences of observations, and keeps the locking *policy* separated from
the locking *mechanism*.
"""

import time
import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass
class SessionPolicyConfig:
    """
    Tunable parameters for the policy. Defaults match config.py.

    absence_timeout : seconds with no owner sighting before we lock.
    stranger_grace  : seconds an unknown face must be continuously
                      visible before we lock (prevents false positives
                      on momentary detection glitches).
    lock_on_stranger: feature flag — turn off to disable the
                      stranger-trigger entirely.
    """
    absence_timeout: float = 4.0
    stranger_grace:  float = 3.0
    lock_on_stranger: bool = True


class SessionPolicy:
    def __init__(self, config: SessionPolicyConfig):
        self.config = config
        # _last_seen_owner is a monotonic timestamp that gets refreshed
        # every time we see the owner. The "absence" countdown is just
        # (now - _last_seen_owner).
        self._last_seen_owner = time.monotonic()
        # _stranger_streak_start tracks how long we've been continuously
        # seeing an unknown face. Reset to None whenever the streak
        # breaks (owner shows up, or no face at all).
        self._stranger_streak_start = None

    def observe(self, identified_user, now: float = None):
        """
        Feed one observation into the policy and get back the action
        the watcher should take.

        Args:
            identified_user :
                str  → user id of the matched profile (owner present)
                ""   → unknown face detected (stranger)
                None → no face in the frame at all
            now : Optional injected clock for unit tests. When omitted
                  we use time.monotonic(). Tests pass a fake clock so
                  they can simulate "10 s elapsed" without sleeping.

        Returns:
            (action, reason) tuple where action ∈
            {"stay_open", "lock_absence", "lock_stranger"} and reason
            is a short human-readable string for logging / overlay.
        """
        now = now if now is not None else time.monotonic()

        # ── Case 1: owner is present ───────────────────────────────── #
        # Refresh the "last seen owner" timestamp and clear the
        # stranger streak. Anything else → stay open.
        if identified_user:
            self._last_seen_owner = now
            self._stranger_streak_start = None
            return "stay_open", f"owner '{identified_user}' present"

        # ── Case 2: an unknown face is in the frame ────────────────── #
        # Note the empty-string sentinel — distinct from None.
        if identified_user == "":
            if self.config.lock_on_stranger:
                # Start the streak if this is the first stranger frame,
                # otherwise compute how long it's been going.
                if self._stranger_streak_start is None:
                    self._stranger_streak_start = now
                streak = now - self._stranger_streak_start
                # Long-enough continuous stranger → lock.
                if streak >= self.config.stranger_grace:
                    return ("lock_stranger",
                            f"unknown face present for {streak:.1f}s")
                # Otherwise we're still in the grace window.
                return "stay_open", f"stranger streak {streak:.1f}s"

        # ── Case 3: no face at all ─────────────────────────────────── #
        # Reset the stranger streak so a brief gap in detection doesn't
        # keep building up a fake stranger duration.
        if identified_user is None:
            self._stranger_streak_start = None

        # Fall-through: check how long the owner has been absent.
        # This branch runs both for "no face" and for "stranger but
        # lock_on_stranger=False".
        absence = now - self._last_seen_owner
        if absence >= self.config.absence_timeout:
            return "lock_absence", f"owner absent for {absence:.1f}s"
        return "stay_open", f"absence {absence:.1f}s"

    def reset_after_unlock(self, now: float = None):
        """
        Called when the Windows session transitions from locked →
        unlocked. We reset both timers so the policy doesn't
        immediately re-lock based on stale "owner absent for 4 s"
        data from before the lock.

        The user just unlocked Windows by typing their password; from
        the policy's point of view that's effectively a fresh start.
        """
        now = now if now is not None else time.monotonic()
        self._last_seen_owner = now
        self._stranger_streak_start = None
        logger.info("Policy state reset after unlock.")
