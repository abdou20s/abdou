"""
enroll.py - Register a new face profile in the encrypted database.

Usage:
    python enroll.py

This script registers a face profile in the FaceLock encrypted database.
The user account itself is managed separately in Active Directory (or
locally) by an administrator. FaceLock matches face profiles to user
accounts purely by username string match - if you enroll a profile
named 'abdou' here, the watcher will recognise that face as 'abdou',
and you can log in to Windows as FACELOCK\\abdou using your AD password.

Workflow:
    1. Admin creates the user in AD (e.g. New-ADUser ... in PowerShell
       on the domain controller).
    2. User runs this script to enroll their face under the same name.
    3. User logs into Windows as FACELOCK\\<name> normally.
    4. The watcher (main.py) recognises their face and locks/unlocks
       the session based on presence.
"""

import sys
import logging
import getpass

import cv2

from modules.camera_handler import CameraHandler
from modules.face_detector  import FaceDetector
from modules.face_encoder   import FaceEncoder
from modules.authenticator  import FaceAuthenticator
from modules.database       import Database

import config

# Enrolment doesn't tee its log to stdout (unlike main.py) because
# we have a live OpenCV window and we don't want noisy stdout
# competing with the keyboard prompts.
logging.basicConfig(
    filename=config.ACTIVITY_LOG, level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
)

WINDOW = "FaceLock - Enrollment  |  SPACE = capture  |  Q = save  |  ESC = abort"


# ---------------------------------------------------------------- #
#  HUD overlay                                                     #
# ---------------------------------------------------------------- #

def draw_hud(frame, boxes, n, target):
    """
    Render the heads-up display for the enrolment window.

    Shows:
      - "Face: DETECTED" or "Face: NOT FOUND" depending on cascade output
      - Sample counter (n / target) so the user knows how many more
        captures they need
      - A green box around the detected face (or no box if none)

    Returns the frame with overlay drawn on top — caller passes a
    .copy() so we don't mutate the original.
    """
    # Green when a face is found, orange when nothing is detected —
    # immediate visual feedback for the user.
    color = (0, 220, 0) if boxes else (0, 100, 255)
    for (x, y, w, h) in boxes:
        cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
    # Status bar across the top of the frame.
    cv2.rectangle(frame, (0, 0), (frame.shape[1], 50), (30, 30, 30), -1)
    txt = "Face: " + ("DETECTED" if boxes else "NOT FOUND")
    cv2.putText(frame, txt, (10, 32),
                cv2.FONT_HERSHEY_SIMPLEX, 0.75, color, 2)
    cv2.putText(frame, f"Samples: {n}/{target}  (SPACE / Q)",
                (260, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.65,
                (200, 200, 200), 1)
    return frame


# ---------------------------------------------------------------- #
#  Main                                                            #
# ---------------------------------------------------------------- #

def main():
    """
    Interactive enrolment flow:
        1. Ask for the profile name (= AD username) and master password.
        2. Open the encrypted DB (creating it if this is the first run).
        3. Open the webcam and show a live preview.
        4. User presses SPACE to capture each sample (target = 10).
        5. User presses Q to save once all samples are collected.
           ESC aborts without saving.

    The actual face encoding and storage happen via FaceAuthenticator
    and Database — this script is just the user interface layer.
    """
    print()
    print("=== FaceLock - Enrollment ===")
    user_id = input("Profile name: ").strip()
    if not user_id:
        sys.exit("Name cannot be empty.")

    # getpass hides the typed characters in the terminal — same as
    # entering a sudo password.
    password = getpass.getpass("FaceLock master password: ")
    if not password:
        sys.exit("Master password cannot be empty.")

    # Open the DB. ValueError = wrong password (re-enrolling against
    # an existing DB). For a brand-new DB this will set up the salt
    # and verifier blobs automatically.
    try:
        db = Database.open(password, path=config.DATABASE_PATH)
    except ValueError as e:
        sys.exit(f"[X] {e}")

    # Build the rest of the pipeline. encoder.load_model() runs in the
    # constructor — it takes ~2 s, so the prompt below printed before
    # the model finishes loading is intentional UX (gives the user
    # something to read while the model loads).
    cam      = CameraHandler()
    detector = FaceDetector()
    encoder  = FaceEncoder()
    auth     = FaceAuthenticator(db)

    if not cam.initialize_camera(config.CAMERA_INDEX):
        db.close()
        sys.exit("Could not open webcam.")

    print(f"\nWebcam ready. Capture {config.ENROLLMENT_SAMPLES} samples.\n")

    # Collect embeddings here — never the raw frames. Frames live only
    # in RAM; once we encode them, the bytes are dropped on the next
    # loop iteration.
    embeddings = []
    cv2.namedWindow(WINDOW, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(WINDOW, 800, 520)

    saved = False
    while True:
        frame = cam.capture_frame()
        if frame is None:
            continue
        boxes = detector.detect_faces(frame)
        # Show the HUD on every frame (~30 fps), even when the user
        # isn't pressing keys. This gives them live feedback that the
        # detector is working before they start capturing.
        cv2.imshow(WINDOW, draw_hud(frame.copy(), boxes,
                                    len(embeddings),
                                    config.ENROLLMENT_SAMPLES))
        # waitKey(1) returns the pressed key code, or 255 if no key
        # was pressed in the last 1 ms. & 0xFF strips the high bits
        # for cross-platform consistency.
        key = cv2.waitKey(1) & 0xFF

        if key == ord(" "):
            # SPACE = capture a sample. Refuse if no face is in frame.
            if not boxes:
                print("  [!] No face detected.")
                continue
            emb = encoder.encode_face(frame, hint_box=boxes[0])
            if emb is None:
                # InsightFace's internal detector occasionally disagrees
                # with our Haar detector. Just ask the user to retry.
                print("  [!] Encoder failed. Try again.")
                continue
            embeddings.append(emb)
            print(f"  [OK] Sample {len(embeddings)} captured.")
        elif key == ord("q"):
            # Q = save. Only allowed once we have the configured number
            # of samples — partial enrolments would produce a less
            # robust profile.
            if len(embeddings) < config.ENROLLMENT_SAMPLES:
                print(f"  [!] Need {config.ENROLLMENT_SAMPLES} samples "
                      f"(have {len(embeddings)}).")
                continue
            # The authenticator averages all samples and stores the
            # encrypted result.
            auth.enroll_user(user_id, embeddings)
            print(f"\n[OK] Profile '{user_id}' saved (encrypted).")
            saved = True
            break
        elif key == 27:  # ESC
            # Abort without saving — useful if the user noticed a
            # bad sample and wants to start over.
            print("\nCancelled.")
            break

    # Always release resources, whether we saved or aborted.
    cv2.destroyAllWindows()
    cam.release_camera()
    db.close()

    if saved:
        print()
        print(f"You can now log into Windows and the watcher (main.py)")
        print(f"will recognise '{user_id}' from the camera feed.")


if __name__ == "__main__":
    main()
