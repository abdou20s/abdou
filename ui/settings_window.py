"""
ui/settings_window.py
=====================

Settings / configuration panel for FaceLock.

Spec reference: Section 3.2, Student 4 — "Develop settings panel
(Configuration options)".

The settings exposed here:
    - Absence timeout      (how long without owner before lock)
    - Stranger grace       (how long an unknown face can stay)
    - Match threshold      (cosine-similarity cutoff)
    - Lock-on-stranger flag
    - Encode-every-N-frames

The panel also lists currently enrolled profiles and offers a
delete button per user (GDPR Art. 17 — Right to Erasure).

Settings written here are persisted by re-writing config.py — we
take the existing config module, replace the relevant assignment
lines, and write the result back. This keeps the persistence story
boringly simple (no extra YAML/JSON file).
"""

import os
import sys
import re
import logging

try:
    import customtkinter as ctk
    _HAS_CTK = True
except ImportError:
    import tkinter as ctk  # type: ignore
    _HAS_CTK = False

import tkinter as tk
from tkinter import messagebox, simpledialog

from modules.database      import Database
from modules.authenticator import FaceAuthenticator
import config

logger = logging.getLogger(__name__)

# Absolute path to config.py — we write back to the same file we
# import from so changes survive across runs.
_CONFIG_PATH = os.path.abspath(config.__file__)


class SettingsWindow:
    """
    Top-level configuration window. Reads current values from config,
    lets the user edit them, and writes them back when "Save" is
    clicked.
    """

    def __init__(self, master, db: Database):
        """
        Args:
            master : Tk root or Toplevel that owns this window.
            db     : Open encrypted Database (used for the profile list).
        """
        self.master = master
        self.master.title("FaceLock — Settings")
        self.master.geometry("520x540")
        self.db = db
        self.auth = FaceAuthenticator(db)

        # Tk variable holders — one per editable setting. Bound to
        # the entry widgets, read on Save.
        self.var_absence  = tk.DoubleVar(value=config.ABSENCE_TIMEOUT_SEC)
        self.var_stranger = tk.DoubleVar(value=config.STRANGER_GRACE_SEC)
        self.var_thresh   = tk.DoubleVar(value=config.MATCH_THRESHOLD)
        self.var_encode_n = tk.IntVar   (value=config.ENCODE_EVERY_N_FRAMES)
        self.var_lock_str = tk.BooleanVar(value=config.LOCK_ON_STRANGER)

        self._build_widgets()
        self._refresh_user_list()

    # ── Widget construction ───────────────────────────────────────────── #

    def _build_widgets(self):
        """
        Build the layout. We use a simple grid of label+entry rows,
        followed by the user list and a button row.
        """
        Label  = ctk.CTkLabel  if _HAS_CTK else tk.Label
        Entry  = ctk.CTkEntry  if _HAS_CTK else tk.Entry
        Button = ctk.CTkButton if _HAS_CTK else tk.Button

        # Section 1: timing settings
        section1 = (ctk.CTkFrame(self.master) if _HAS_CTK
                    else tk.LabelFrame(self.master, text=" Locking behaviour "))
        section1.pack(fill="x", padx=12, pady=8)

        # Each row pairs a description label with a value entry. We use
        # .grid() inside the section frame for clean column alignment.
        rows = [
            ("Absence timeout (seconds)",   self.var_absence),
            ("Stranger grace (seconds)",    self.var_stranger),
            ("Match threshold (0.0 – 1.0)", self.var_thresh),
            ("Encode every N frames",       self.var_encode_n),
        ]
        for i, (text, var) in enumerate(rows):
            Label(section1, text=text).grid(row=i, column=0, sticky="w",
                                            padx=8, pady=4)
            Entry(section1, textvariable=var, width=80).grid(row=i, column=1,
                                                             sticky="e",
                                                             padx=8, pady=4)

        # Lock-on-stranger toggle — checkbutton instead of entry.
        Checkbutton = ctk.CTkCheckBox if _HAS_CTK else tk.Checkbutton
        Checkbutton(section1, text="Lock when stranger appears",
                    variable=self.var_lock_str).grid(row=len(rows), column=0,
                                                     columnspan=2, sticky="w",
                                                     padx=8, pady=4)

        # Section 2: enrolled profiles
        section2 = (ctk.CTkFrame(self.master) if _HAS_CTK
                    else tk.LabelFrame(self.master, text=" Enrolled profiles "))
        section2.pack(fill="both", expand=True, padx=12, pady=8)

        # We use a plain tk.Listbox here even in customtkinter mode —
        # ctk doesn't ship its own list widget, and Listbox is fine.
        self.user_list = tk.Listbox(section2, height=8)
        self.user_list.pack(fill="both", expand=True, padx=8, pady=(8, 4))

        Button(section2, text="Delete selected profile",
               command=self.delete_selected).pack(pady=(0, 8))

        # Bottom: Save / Cancel
        bottom = (ctk.CTkFrame(self.master) if _HAS_CTK
                  else tk.Frame(self.master))
        bottom.pack(fill="x", padx=12, pady=8)

        Button(bottom, text="Save",   command=self.save).pack(side="right",
                                                              padx=4)
        Button(bottom, text="Cancel", command=self.close).pack(side="right",
                                                               padx=4)

    # ── Profile list management ───────────────────────────────────────── #

    def _refresh_user_list(self):
        """
        Reload the listbox from the database. Called at startup and
        after any deletion.
        """
        self.user_list.delete(0, "end")
        for uid in self.auth.list_users():
            self.user_list.insert("end", uid)

    def delete_selected(self):
        """
        Remove the currently selected user. Confirmation dialog first
        — deletion is permanent.
        """
        sel = self.user_list.curselection()
        if not sel:
            return
        user_id = self.user_list.get(sel[0])
        if not messagebox.askyesno(
            "FaceLock",
            f"Delete profile '{user_id}'?\n\n"
            "This permanently removes the encrypted embedding "
            "(GDPR Art. 17 — right to erasure)."
        ):
            return
        if self.auth.delete_user(user_id):
            messagebox.showinfo("FaceLock", f"'{user_id}' deleted.")
            self._refresh_user_list()
        else:
            messagebox.showerror("FaceLock", "Deletion failed.")

    # ── Save / cancel ─────────────────────────────────────────────────── #

    def save(self):
        """
        Validate all fields, then rewrite config.py with the new values.

        We do a simple regex-based replace rather than parsing+rewriting
        the whole AST — config.py is a flat key=value file so this is
        safe. The validation rejects out-of-range values before we
        touch the file.
        """
        try:
            absence  = float(self.var_absence.get())
            stranger = float(self.var_stranger.get())
            thresh   = float(self.var_thresh.get())
            enc_n    = int(self.var_encode_n.get())
            lock_str = bool(self.var_lock_str.get())
        except (tk.TclError, ValueError):
            messagebox.showerror("FaceLock", "Numeric fields must be numbers.")
            return

        if absence <= 0 or stranger < 0:
            messagebox.showerror("FaceLock",
                                 "Timeouts must be positive numbers.")
            return
        if not 0.0 <= thresh <= 1.0:
            messagebox.showerror("FaceLock",
                                 "Threshold must be between 0.0 and 1.0.")
            return
        if enc_n < 1:
            messagebox.showerror("FaceLock", "Encode-every-N must be ≥ 1.")
            return

        # Mapping of config-name → new value, used to drive the
        # rewrite below.
        replacements = {
            "ABSENCE_TIMEOUT_SEC":   repr(absence),
            "STRANGER_GRACE_SEC":    repr(stranger),
            "MATCH_THRESHOLD":       repr(thresh),
            "ENCODE_EVERY_N_FRAMES": str(enc_n),
            "LOCK_ON_STRANGER":      str(lock_str),
        }

        with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
            text = f.read()

        # For each setting, find the assignment line and replace just
        # its right-hand side. The regex anchors to start-of-line and
        # the variable name to avoid touching anything inside comments.
        for key, new_value in replacements.items():
            pattern = re.compile(
                rf"^({re.escape(key)}\s*=\s*).*$",
                re.MULTILINE,
            )
            text = pattern.sub(rf"\g<1>{new_value}", text)

        with open(_CONFIG_PATH, "w", encoding="utf-8") as f:
            f.write(text)

        messagebox.showinfo("FaceLock",
                            "Settings saved.\nRestart the watcher to apply.")
        self.close()

    def close(self):
        """Tear down the window. The DB is closed by the launcher."""
        try:
            self.db.close()
        except Exception:
            pass
        self.master.destroy()


# ─────────────────────────────────────────────────────────────────────── #
#  Standalone launcher                                                    #
# ─────────────────────────────────────────────────────────────────────── #

def main():
    """
    Entry point for `python -m ui.settings_window`.

    Mirrors the enrollment_window launcher: ask for the password,
    open the DB, then show the panel.
    """
    if _HAS_CTK:
        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")
        root = ctk.CTk()
    else:
        root = tk.Tk()

    root.withdraw()
    password = simpledialog.askstring(
        "FaceLock", "Master password:", parent=root, show="*",
    ) or ""
    if not password:
        sys.exit(0)

    try:
        db = Database.open(password, path=config.DATABASE_PATH)
    except ValueError as e:
        messagebox.showerror("FaceLock", str(e))
        sys.exit(1)

    root.deiconify()
    SettingsWindow(root, db)
    root.mainloop()


if __name__ == "__main__":
    main()
