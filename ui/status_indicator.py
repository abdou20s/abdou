"""
ui/status_indicator.py
======================

Minimal "always on top" status indicator window.

Spec reference: Section 3.2, Student 4 — a status display the user
can glance at to confirm the watcher is doing its job.

What it shows:
    - Whether the activity log file exists and is being written to.
    - Recent events (last 10) parsed from logs/activity.log.
    - A coloured dot — green if the watcher recently logged something,
      red if the log is silent for too long (likely the watcher has
      stopped).

This window does NOT control the watcher (it doesn't start/stop it);
it's purely an observer. We keep it simple and decoupled so it can
run on a different schedule than the watcher itself.
"""

import os
import sys
import time
import logging

try:
    import customtkinter as ctk
    _HAS_CTK = True
except ImportError:
    import tkinter as ctk  # type: ignore
    _HAS_CTK = False

import tkinter as tk

import config

logger = logging.getLogger(__name__)

# How long without any new log line before we flip the dot to red.
# 30 s is a reasonable heuristic — the watcher logs at least every
# few seconds during normal operation.
_STALE_AFTER_SEC = 30.0

# How often the indicator polls the log file. 1 Hz is plenty.
_POLL_INTERVAL_MS = 1000


class StatusIndicator:
    """
    Compact monitor window for the watcher's activity log.
    """

    def __init__(self, master):
        """
        Args:
            master : Tk root.
        """
        self.master = master
        self.master.title("FaceLock — Status")
        self.master.geometry("440x320")

        # Try to keep this window pinned above other windows. Best-effort
        # — Tk doesn't guarantee always-on-top across all platforms,
        # but this works on Windows.
        try:
            self.master.attributes("-topmost", True)
        except tk.TclError:
            pass

        self._build_widgets()
        # Kick off the periodic refresh.
        self._tick()

    # ── Widget construction ───────────────────────────────────────────── #

    def _build_widgets(self):
        """
        Layout:
            ┌──────────────────────────────────────┐
            │  ●  FaceLock is active               │   ← header
            │  Last activity: 2.3 s ago            │
            ├──────────────────────────────────────┤
            │  17:42:01  match  abdou (sim=0.84)   │
            │  17:42:06  no_match (sim=0.18)       │   ← scrolling log
            │  17:42:09  lock_absence ...          │
            └──────────────────────────────────────┘
        """
        Label = ctk.CTkLabel if _HAS_CTK else tk.Label

        # Header frame: status dot + summary line
        header = (ctk.CTkFrame(self.master) if _HAS_CTK
                  else tk.Frame(self.master))
        header.pack(fill="x", padx=10, pady=10)

        # Canvas hosts a single circle that we recolor each tick.
        self.dot = tk.Canvas(header, width=20, height=20, highlightthickness=0)
        self.dot_id = self.dot.create_oval(2, 2, 18, 18, fill="grey",
                                           outline="")
        self.dot.pack(side="left", padx=(4, 8))

        self.status_text = Label(header, text="Initialising…")
        self.status_text.pack(side="left")

        self.last_seen_text = Label(self.master, text="")
        self.last_seen_text.pack(anchor="w", padx=14)

        # Body: scrolling event list. We use a plain tk.Text widget
        # in disabled (read-only) mode and rewrite its content each
        # tick — simpler than a Listbox for free-form lines.
        self.body = tk.Text(self.master, height=12, state="disabled",
                            font=("Consolas", 9))
        self.body.pack(fill="both", expand=True, padx=10, pady=10)

    # ── Periodic refresh ──────────────────────────────────────────────── #

    def _tick(self):
        """
        Poll the activity log: read its last few lines, update the
        timestamp / dot / event list. Re-schedules itself.
        """
        log_path = config.ACTIVITY_LOG
        last_lines, last_mtime = self._tail(log_path, n=10)

        # Update the dot + summary.
        if last_mtime is None:
            self._set_dot("grey")
            self.status_text.configure(text="No log file found.")
            self.last_seen_text.configure(
                text=f"Expected at: {log_path}"
            )
        else:
            age = time.time() - last_mtime
            if age <= _STALE_AFTER_SEC:
                self._set_dot("#34c759")   # green
                self.status_text.configure(text="FaceLock is active")
            else:
                self._set_dot("#ff3b30")   # red
                self.status_text.configure(text="Watcher appears stopped")
            self.last_seen_text.configure(
                text=f"Last log line: {age:.1f}s ago"
            )

        # Refresh the body text. We re-enable the widget briefly to
        # rewrite it, then disable it again so the user can't type
        # into it.
        self.body.configure(state="normal")
        self.body.delete("1.0", "end")
        for line in last_lines:
            self.body.insert("end", line + "\n")
        # Auto-scroll to the bottom — most recent events are most
        # relevant.
        self.body.see("end")
        self.body.configure(state="disabled")

        # Reschedule.
        self.master.after(_POLL_INTERVAL_MS, self._tick)

    def _set_dot(self, fill_color: str):
        """Recolor the status dot canvas item."""
        self.dot.itemconfig(self.dot_id, fill=fill_color)

    @staticmethod
    def _tail(path: str, n: int = 10):
        """
        Read the last n lines of a text file plus its modification
        time. Returns ([lines], mtime) on success, ([], None) if
        the file is missing or unreadable.

        We avoid loading the entire file into memory in case the log
        grows large — read 16 KB from the end, which comfortably
        contains the last 10 lines for any realistic log format.
        """
        if not os.path.isfile(path):
            return [], None
        try:
            mtime = os.path.getmtime(path)
            size = os.path.getsize(path)
            with open(path, "rb") as f:
                f.seek(max(0, size - 16384))
                tail = f.read().decode("utf-8", errors="replace")
            lines = tail.splitlines()
            return lines[-n:], mtime
        except OSError:
            return [], None


# ─────────────────────────────────────────────────────────────────────── #
#  Standalone launcher                                                    #
# ─────────────────────────────────────────────────────────────────────── #

def main():
    """
    Entry point for `python -m ui.status_indicator`.

    Unlike the other UI windows, this one doesn't need the master
    password — it only reads the plain-text activity log, which
    contains no biometric data.
    """
    if _HAS_CTK:
        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")
        root = ctk.CTk()
    else:
        root = tk.Tk()

    StatusIndicator(root)
    root.mainloop()


if __name__ == "__main__":
    main()
