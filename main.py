"""
main.py — FaceLock background session watcher.

Behaviour:
    • Watches the webcam.
    • Owner present → session stays open.
    • Stranger present > stranger_grace seconds → LOCK.
    • No face for absence_timeout seconds → LOCK.
    • While locked, camera is released; on Windows session-unlock event,
      the watcher resumes automatically.

Usage:
    python main.py                  # headless
    python main.py --debug          # show camera window
    python main.py --absence 4 --stranger-grace 2

Press Ctrl+C to stop.
"""

import sys
import time
import argparse
import getpass
import logging
import os

import cv2

from modules.camera_handler    import CameraHandler
from modules.face_detector     import FaceDetector
from modules.face_encoder      import FaceEncoder
from modules.authenticator     import FaceAuthenticator
from modules.database          import Database
from modules.system_controller import SystemController
from modules.session_policy    import SessionPolicy, SessionPolicyConfig
from modules.audit_log         import (
    AuditLog,
    EVENT_MATCH, EVENT_NO_MATCH, EVENT_LOCK_ABSENCE,
    EVENT_LOCK_STRANGER, EVENT_UNLOCK_DETECTED,
)

import config

# Make sure the log directory exists before logging.basicConfig opens
# its FileHandler — otherwise the first run would crash on a missing
# directory.
os.makedirs(config.LOG_DIR, exist_ok=True)

# Log to BOTH a file (audit trail) and stdout (live monitoring during
# development). The format includes timestamp, level, logger name and
# message — same layout as professional production code.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
    handlers=[
        logging.FileHandler(config.ACTIVITY_LOG),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger("facelock")


def parse_args():
    """
    Parse command-line arguments. All defaults come from config.py so
    a deployed install can be tuned without touching this file. The
    CLI flags exist mainly for the demo and for ad-hoc testing.
    """
    p = argparse.ArgumentParser(description="FaceLock session watcher")
    p.add_argument("--debug", action="store_true",
                   help="Show the camera window with overlays.")
    # Note: the default is now config.ABSENCE_TIMEOUT_SEC = 4.0 s,
    # tightened from the previous 8 s for faster lock-on-departure.
    p.add_argument("--absence",        type=float,
                   default=config.ABSENCE_TIMEOUT_SEC,
                   help="Seconds of owner absence before locking. "
                        "Default comes from config.py (currently 4 s).")
    p.add_argument("--stranger-grace", type=float,
                   default=config.STRANGER_GRACE_SEC,
                   help="Seconds an unknown face must persist before locking.")
    p.add_argument("--no-stranger-lock", action="store_true",
                   help="Disable the stranger-triggered lock.")
    p.add_argument("--encode-every",   type=int,
                   default=config.ENCODE_EVERY_N_FRAMES,
                   help="Run the encoder every N frames (CPU saver).")
    p.add_argument("--prevent-sleep",  action="store_true",
                   help="Tell Windows to keep the display awake.")
    return p.parse_args()


def draw_overlay(frame, boxes, identified, similarity, action, reason):
    """
    Render the debug overlay on a frame.

    Visual style:
      - Green box   = owner recognised, session stays open
      - Orange box  = no recent owner sighting, absence countdown running
      - Red box     = stranger detected, about to / has triggered lock
      - Status bar at the top shows the policy action and reason

    This is purely a visualisation helper — it never affects the
    locking decision, so it's safe to disable in production by simply
    not passing --debug.
    """
    # Action → BGR colour map. Note OpenCV uses BGR not RGB.
    color_map = {
        "stay_open":     (52, 199, 89),    # green
        "lock_absence":  (0, 149, 255),    # orange
        "lock_stranger": (48,  59, 255),   # red
    }
    color = color_map.get(action, (180, 180, 180))

    # Draw a labelled rectangle around every detected face.
    for (x, y, w, h) in boxes:
        cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
        if identified:
            label = f"{identified} ({similarity:.2f})"
        elif identified == "":
            label = f"unknown ({similarity:.2f})"
        else:
            label = "?"
        # Filled rectangle behind the text so it stays readable on any
        # background.
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
        cv2.rectangle(frame, (x, y - th - 10), (x + tw + 8, y), color, -1)
        cv2.putText(frame, label, (x + 4, y - 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)

    # Top status bar
    cv2.rectangle(frame, (0, 0), (frame.shape[1], 28), (30, 30, 30), -1)
    cv2.putText(frame, f"{action}: {reason}", (10, 19),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 1)
    return frame


def main():
    """
    Entry point. Sequence:
        1. Parse CLI args & read the master password.
        2. Open the encrypted database (verifies the password).
        3. Set up all subsystems: camera, detector, encoder, auth,
           system-controller, session policy, audit log.
        4. Register the unlock-event callback so the policy resets
           after the user logs back in.
        5. Enter the main watch loop.
    """
    args = parse_args()

    print("\n=== FaceLock — Session Watcher ===")
    # Read the master password. When launched by the scheduled task,
    # stdin is a pipe (the launcher script pipes the DPAPI-decrypted
    # password). When launched interactively, getpass reads from TTY.
    if sys.stdin.isatty():
        password = getpass.getpass("Master password: ")
    else:
        password = sys.stdin.readline().rstrip("\r\n")
    if not password:
        sys.exit("Password cannot be empty.")

    # Open the DB — this also verifies the password. Wrong password
    # raises ValueError, which we turn into a clean exit message.
    try:
        db = Database.open(password, path=config.DATABASE_PATH)
    except ValueError as e:
        sys.exit(f"[✗] {e}")

    # Sanity check: don't bother starting the watcher if no profiles
    # are enrolled yet — there'd be nothing to recognise.
    auth = FaceAuthenticator(db)
    if not auth.list_users():
        db.close()
        sys.exit("[!] No profiles enrolled. Run enroll.py first.")
    print(f"Enrolled users: {', '.join(auth.list_users())}\n")

    # ── Audit log: events + failed attempts ────────────────────────── #
    # The audit log is the GDPR/ISO-friendly record of who did what
    # when. We also use it for failed-attempt JPEG snapshots, all
    # encrypted on disk.
    audit = AuditLog(db)
    purged = audit.purge_expired()
    if purged:
        print(f"Purged {purged} expired failed-attempt(s) from disk.")

    # Build all the subsystems. Each one is independent — they
    # communicate only via the data passed through main().
    cam      = CameraHandler()
    detector = FaceDetector()
    encoder  = FaceEncoder()
    sysctrl  = SystemController(cooldown_seconds=config.LOCK_COOLDOWN_SEC)
    policy   = SessionPolicy(SessionPolicyConfig(
        absence_timeout = args.absence,
        stranger_grace  = args.stranger_grace,
        lock_on_stranger= not args.no_stranger_lock,
    ))

    # ── Register the unlock event handler (spec section 4.2) ─────────── #
    # When the user types their Windows password and the session
    # unlocks, we want to reset the absence timer so we don't
    # instantly re-lock based on stale data.
    def on_unlock():
        logger.info("Session unlocked — resetting policy state.")
        policy.reset_after_unlock()
        audit.record_event(EVENT_UNLOCK_DETECTED,
                           details="Windows session unlock detected by watcher.")

    sysctrl.on_session_unlock(on_unlock)

    # ── Optionally prevent sleep while watcher runs ─────────────────── #
    # If the user passes --prevent-sleep we ask Windows to keep the
    # display awake. Without this, the OS could put the screen / system
    # to sleep and we'd lose the camera feed.
    if args.prevent_sleep:
        sysctrl.prevent_sleep(True)

    if not cam.initialize_camera(config.CAMERA_INDEX):
        db.close()
        sys.exit("Could not open webcam.")

    # In debug mode, open a window to show the live camera feed and
    # the policy decisions. Useful for tuning thresholds.
    if args.debug:
        cv2.namedWindow("FaceLock — Debug", cv2.WINDOW_NORMAL)
        cv2.resizeWindow("FaceLock — Debug", 720, 480)

    print(f"Watching… absence={args.absence}s  stranger_grace={args.stranger_grace}s")
    print("(Ctrl+C to stop)\n")

    # last_id / last_sim cache the most recent recognition result so
    # we can keep showing the label between encoder runs (encoder
    # only runs every N frames for CPU savings).
    last_id, last_sim = None, 0.0
    frame_idx = 0
    try:
        # ── Main watch loop ───────────────────────────────────────── #
        while True:
            # If Windows is locked, we don't need the camera open —
            # release it and idle. The unlock-event watcher will fire
            # on_unlock() when the user comes back, which resets the
            # policy timers.
            if sysctrl.is_session_locked():
                if cam.is_open:
                    cam.release_camera()
                    logger.info("Session locked — pausing watcher.")
                time.sleep(2.0)
                continue
            else:
                # Re-open the camera if it was released during a lock.
                if not cam.is_open:
                    cam.initialize_camera(config.CAMERA_INDEX)

            # Grab a frame. None means the camera glitched — try again.
            frame = cam.capture_frame()
            if frame is None:
                time.sleep(0.1)
                continue

            # Step 1: detect faces (cheap — runs every frame).
            boxes = detector.detect_faces(frame)
            identified = None
            ran_encoder_this_frame = False
            if boxes:
                # We have at least one face. Default to "stranger"
                # (empty string) until the encoder confirms identity.
                identified = ""
                # Step 2: encode + authenticate (expensive — runs every
                # encode_every frames so it doesn't pin the CPU).
                if frame_idx % args.encode_every == 0:
                    emb = encoder.encode_face(frame, hint_box=boxes[0])
                    if emb is not None:
                        user_id, sim = auth.authenticate(emb)
                        last_id, last_sim = user_id, sim
                        ran_encoder_this_frame = True
                        # Record the recognition decision in the audit log.
                        if user_id:
                            audit.record_event(EVENT_MATCH,
                                               user_id=user_id, similarity=sim)
                        else:
                            audit.record_event(EVENT_NO_MATCH, similarity=sim)
                # Use the cached match (from this frame or a recent
                # one) so the overlay stays readable between encoder
                # runs.
                identified = last_id if last_id else ""
            else:
                # No face → flush the cached recognition so the next
                # face we see is freshly evaluated.
                last_id, last_sim = None, 0.0

            # Step 3: feed the observation into the policy and act.
            action, reason = policy.observe(identified)
            if action.startswith("lock_"):
                logger.warning(f"LOCK triggered: {reason}")
                sysctrl.lock_workstation(reason=action)

                # Audit the lock event itself.
                event_type = (EVENT_LOCK_STRANGER if action == "lock_stranger"
                              else EVENT_LOCK_ABSENCE)
                audit.record_event(event_type, details=reason)

                # On a stranger-triggered lock, capture the offending frame.
                # We save the WHOLE frame (not the cropped face) so the
                # admin can see context — useful for incident review.
                if action == "lock_stranger":
                    audit.record_failed_attempt(
                        frame, reason="lock_stranger",
                        best_match=None, best_score=last_sim,
                    )

            # Step 4 (optional): draw the debug overlay.
            if args.debug:
                disp = draw_overlay(frame.copy(), boxes,
                                    last_id if boxes else None, last_sim,
                                    action, reason)
                cv2.imshow("FaceLock — Debug", disp)
                # waitKey(1) also pumps the OS event queue — required
                # for the OpenCV window to be responsive.
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break

            frame_idx += 1

    except KeyboardInterrupt:
        # Ctrl+C is the normal shutdown path during interactive use.
        print("\nStopped by user.")
    finally:
        # Clean shutdown — order matters. Close the camera window
        # first so OpenCV doesn't hold X resources, then release the
        # camera, restore power management, stop the unlock watcher
        # thread, and close the DB.
        if args.debug:
            cv2.destroyAllWindows()
        cam.release_camera()
        if args.prevent_sleep:
            sysctrl.prevent_sleep(False)
        sysctrl.stop_watcher()
        db.close()
        print("FaceLock stopped cleanly.")


if __name__ == "__main__":
    main()
