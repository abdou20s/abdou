"""
ui/enrollment_window.py
=======================

Graphical enrolment interface — the GUI counterpart of enroll.py.

Spec reference: Section 3.2, Student 4 — "Create enrollment interface
(User-friendly enrollment UI)".

Behaviour:
    1. Ask for a profile name and the master password.
    2. Show a live webcam preview with a face-detection overlay.
    3. Click "Capture Sample" 10 times (or use the keyboard) to
       collect embeddings. The HUD shows progress.
    4. Click "Save Profile" to encrypt + store the averaged embedding.

This window calls the same Database / FaceAuthenticator API the CLI
script uses, so enrolments made here are interchangeable with those
made via `python enroll.py`.
"""

import sys
import threading
import logging

import cv2
from PIL import Image, ImageTk

# customtkinter is the recommended UI framework per spec Section 5.1.
# We fall back to plain tkinter if customtkinter isn't installed, so
# this script still launches on a minimal environment.
try:
    import customtkinter as ctk
    _HAS_CTK = True
except ImportError:
    import tkinter as ctk  # type: ignore
    _HAS_CTK = False

import tkinter as tk
from tkinter import messagebox, simpledialog

from modules.camera_handler import CameraHandler
from modules.face_detector  import FaceDetector
from modules.face_encoder   import FaceEncoder
from modules.authenticator  import FaceAuthenticator
from modules.database       import Database
import config

logger = logging.getLogger(__name__)


class EnrollmentWindow:
    """
    Top-level enrolment window. Wraps the same pipeline as enroll.py
    but presents it through a tkinter / customtkinter GUI.
    """

    def __init__(self, master, db: Database):
        """
        Build the window and wire up all subsystems.

        Args:
            master : The Tk root (or Toplevel) that owns this window.
            db     : An already-open encrypted Database instance —
                     the caller is responsible for password entry.
        """
        self.master = master
        self.master.title("FaceLock — Enrollment")
        self.master.geometry("780x620")

        # Pipeline subsystems. encoder.load_model() runs in __init__
        # so we pop a brief progress hint while it loads.
        self.cam      = CameraHandler()
        self.detector = FaceDetector()
        self.encoder  = FaceEncoder()
        self.auth     = FaceAuthenticator(db)
        self.db       = db

        # State
        self.embeddings = []                 # collected sample vectors
        self.target     = config.ENROLLMENT_SAMPLES
        self._running   = False              # camera-loop alive flag
        self._photo     = None               # ImageTk reference holder

        self._build_widgets()
        self._start_camera()

    # ── Widget construction ───────────────────────────────────────────── #

    def _build_widgets(self):
        """
        Lay out the window contents:
          - Top: profile name entry + status label
          - Middle: live camera preview
          - Bottom: capture / save / cancel buttons + progress text
        """
        # ── Top bar: profile name input ───────────────────────────── #
        top = (ctk.CTkFrame(self.master) if _HAS_CTK
               else tk.Frame(self.master))
        top.pack(fill="x", padx=12, pady=8)

        Label = ctk.CTkLabel if _HAS_CTK else tk.Label
        Entry = ctk.CTkEntry if _HAS_CTK else tk.Entry

        Label(top, text="Profile name:").pack(side="left", padx=(0, 6))
        self.name_entry = Entry(top, width=200)
        self.name_entry.pack(side="left")

        # ── Camera preview ───────────────────────────────────────── #
        # tkinter's Label can display an Image — we update it in a
        # background thread driven by the camera-handler.
        self.video_label = tk.Label(self.master, bg="black")
        self.video_label.pack(padx=12, pady=8, fill="both", expand=True)

        # ── Bottom controls ───────────────────────────────────────── #
        bottom = (ctk.CTkFrame(self.master) if _HAS_CTK
                  else tk.Frame(self.master))
        bottom.pack(fill="x", padx=12, pady=8)

        Button = ctk.CTkButton if _HAS_CTK else tk.Button

        self.capture_btn = Button(bottom, text="Capture Sample (Space)",
                                  command=self.capture_sample)
        self.capture_btn.pack(side="left", padx=(0, 6))

        self.save_btn = Button(bottom, text="Save Profile",
                               command=self.save_profile, state="disabled")
        self.save_btn.pack(side="left", padx=(0, 6))

        self.cancel_btn = Button(bottom, text="Cancel", command=self.close)
        self.cancel_btn.pack(side="right")

        self.status_label = Label(self.master,
                                  text=f"0 / {self.target} samples captured")
        self.status_label.pack(pady=(0, 8))

        # Keyboard shortcuts mirror the CLI: Space captures, Esc cancels.
        self.master.bind("<space>", lambda _e: self.capture_sample())
        self.master.bind("<Escape>", lambda _e: self.close())
        self.master.protocol("WM_DELETE_WINDOW", self.close)

    # ── Camera loop ───────────────────────────────────────────────────── #

    def _start_camera(self):
        """
        Open the webcam in a background thread so the Tk main loop stays
        responsive during the warmup period (can take 1-4 s with retries).
        """
        self.status_label.configure(
            text="Camera initialising — please wait…"
        )
        import threading
        t = threading.Thread(target=self._open_camera_thread, daemon=True)
        t.start()

    def _open_camera_thread(self):
        """
        Runs on a daemon thread. Opens and warms up the camera, then
        schedules _start_frame_loop back on the main thread.
        """
        ok = self.cam.initialize_camera(config.CAMERA_INDEX)
        # All Tk calls must be on the main thread — use after().
        self.master.after(0, self._start_frame_loop, ok)

    def _start_frame_loop(self, camera_ok: bool):
        """
        Called on the main thread once camera init is done.
        Starts the preview loop if the camera is open, otherwise closes.
        """
        if not camera_ok:
            messagebox.showerror(
                "FaceLock",
                "Could not open webcam.\nIs another app using it?"
            )
            self.close()
            return
        self._running = True
        self._update_frame()

    def _update_frame(self):
        """
        Grab a single frame, draw the detection overlay, push it into
        the preview Label, then schedule ourselves again in 33 ms
        (~30 fps).
        """
        if not self._running:
            return

        frame = self.cam.capture_frame()
        if frame is not None:
            # Detect faces and draw coloured bounding boxes.
            boxes = self.detector.detect_faces(frame)

            # ── HUD overlay (mirrors CLI enroll.py draw_hud) ────────── #
            color = (0, 220, 0) if boxes else (0, 100, 255)  # green / orange
            for (x, y, w, h) in boxes:
                cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
            # Dark status bar across the top of the frame.
            cv2.rectangle(frame, (0, 0), (frame.shape[1], 50), (30, 30, 30), -1)
            status_txt = "Face: " + ("DETECTED" if boxes else "NOT FOUND")
            cv2.putText(frame, status_txt, (10, 32),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.75, color, 2)
            sample_txt = f"Samples: {len(self.embeddings)}/{self.target}  (Capture / Save)"
            cv2.putText(frame, sample_txt, (260, 32),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.60, (200, 200, 200), 1)
            # ─────────────────────────────────────────────────────────── #

            # OpenCV uses BGR, PIL/Tk use RGB — convert before display.
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            img = Image.fromarray(rgb)
            # Hold a reference to the PhotoImage on self — without
            # this, Python garbage-collects the image and Tk shows
            # a blank label.
            self._photo = ImageTk.PhotoImage(image=img)
            self.video_label.configure(image=self._photo)

            # Update the bottom status label with detection + sample count.
            n = len(self.embeddings)
            det_status = "✔ Face detected" if boxes else "✘ No face detected"
            self.status_label.configure(
                text=f"{det_status}   |   {n} / {self.target} samples captured"
            )

        # 33 ms ≈ 30 fps — matches the typical webcam frame rate.
        self.master.after(33, self._update_frame)

    # ── Button handlers ──────────────────────────────────────────────── #

    def capture_sample(self):
        """
        Triggered by the "Capture Sample" button or the Space key.

        Flow:
            1. Pull the current frame from the camera.
            2. Run the detector — abort if no face is present.
            3. Run the encoder to produce a 512-D embedding.
            4. Append it to the in-memory list.
            5. Update the progress label and enable Save once we have
               the configured number of samples.
        """
        frame = self.cam.capture_frame()
        if frame is None:
            return

        boxes = self.detector.detect_faces(frame)
        if not boxes:
            messagebox.showwarning("FaceLock", "No face detected — try again.")
            return

        emb = self.encoder.encode_face(frame, hint_box=boxes[0])
        if emb is None:
            messagebox.showwarning("FaceLock",
                                   "Encoder couldn't read this frame. Retry.")
            return

        self.embeddings.append(emb)
        n = len(self.embeddings)
        # Status label is continuously updated by _update_frame's HUD;
        # just enable Save once we have enough samples.
        if n >= self.target:
            self.save_btn.configure(state="normal")

    def save_profile(self):
        """
        Triggered by the "Save Profile" button. Validates the name,
        averages the embeddings, and stores the encrypted result.
        """
        user_id = self.name_entry.get().strip()
        if not user_id:
            messagebox.showerror("FaceLock", "Please enter a profile name.")
            return
        if len(self.embeddings) < self.target:
            messagebox.showerror("FaceLock",
                                 f"Need {self.target} samples first.")
            return

        ok = self.auth.enroll_user(user_id, self.embeddings)
        if ok:
            messagebox.showinfo("FaceLock",
                                f"Profile '{user_id}' saved (encrypted).")
            self.close()
        else:
            messagebox.showerror("FaceLock", "Save failed — see log.")

    # ── Shutdown ──────────────────────────────────────────────────────── #

    def close(self):
        """
        Stop the camera loop, release the camera, close the DB, and
        destroy the window. Called from the Cancel button, the X
        close-box, and the Escape key.
        """
        self._running = False
        try:
            self.cam.release_camera()
        except Exception:
            pass
        try:
            self.db.close()
        except Exception:
            pass
        self.master.destroy()


# ─────────────────────────────────────────────────────────────────────── #
#  Standalone launcher                                                    #
# ─────────────────────────────────────────────────────────────────────── #

def _ask_password(parent) -> str:
    """
    Pop a small modal asking for the master password. Returns the
    password string, or an empty string if the user cancels.
    """
    return simpledialog.askstring(
        "FaceLock",
        "Master password:",
        parent=parent,
        show="*",
    ) or ""


def main():
    """
    Entry point for `python -m ui.enrollment_window`.

    Sets up the Tk root, asks for the master password, opens the
    encrypted database, then launches the enrolment window.
    """
    if _HAS_CTK:
        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")
        root = ctk.CTk()
    else:
        root = tk.Tk()

    # Prompt for the master password before opening the camera —
    # if the password is wrong we don't want to have already grabbed
    # the webcam.
    root.withdraw()           # hide the root briefly while asking
    password = _ask_password(root)
    if not password:
        sys.exit(0)

    try:
        db = Database.open(password, path=config.DATABASE_PATH)
    except ValueError as e:
        messagebox.showerror("FaceLock", str(e))
        sys.exit(1)

    root.deiconify()           # show the main window now
    EnrollmentWindow(root, db)
    root.mainloop()


if __name__ == "__main__":
    main()
