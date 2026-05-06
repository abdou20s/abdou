"""
pipe_server.py - Named-pipe bridge between the C++ Credential Provider DLL
                 and the FaceLock Python recognition pipeline.

Architecture
------------
The C++ DLL (loaded into LogonUI.exe on the Secure Desktop) cannot
access the camera or the FaceLock database directly. Instead, when the
user clicks the FaceLock tile and Submit, the DLL opens this pipe and
sends a single ASCII message:

    "CHECK_FACE"

This script:
  1) Captures up to N frames from the webcam (~1 second worth)
  2) Runs detection + encoding on the frames that have a face
  3) Compares the averaged embedding to all enrolled profiles
  4) Replies "MATCH_SUCCESS" if any profile matches above the threshold
     "MATCH_FAIL" otherwise

It MUST run as a Windows Service so the pipe is reachable from the
Secure Desktop session. See `pipe_server.ps1` for the NSSM install.

Wire protocol
-------------
Request:  literal bytes "CHECK_FACE"
Response: literal bytes "MATCH_SUCCESS" or "MATCH_FAIL"

Both are written without a length prefix - the messages are short and
unambiguous, and the lock-screen flow only sends/receives one of each.

Pipe ACL
--------
The pipe is created with a security descriptor that allows the SYSTEM
account (which is what LogonUI runs as) full access. This is the only
configuration that lets the DLL call us from the Secure Desktop.

Master password
---------------
Embedded as a constant below. Same security tradeoff as the hardcoded
"2002" in the DLL: acceptable for a demo, replaceable later by DPAPI
or Windows Hello key-binding (see CREDENTIAL_PROVIDER_DESIGN.md).
"""

import os
import sys
import time
import logging
import threading
from pathlib import Path

# Embedded master password. EDIT THIS to match what you set during enrollment.
# This is the only "secret" the service holds in memory; it's used solely
# to decrypt the embeddings DB.
MASTER_PASSWORD = "123"

# Pipe configuration. Must match the pipe name the C++ DLL opens.
PIPE_NAME      = r"\\.\pipe\PKFacelockPipe"
PIPE_BUFSIZE   = 4096

# How many camera frames to grab per CHECK_FACE request.
FRAMES_PER_CHECK = 10

# How long to keep retrying camera reads inside a single check, in seconds.
CHECK_TIMEOUT_SEC = 2.0

# Add the project root to the import path so `modules.*` works when this
# is launched from any directory by NSSM.
PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))

# Configure logging BEFORE importing project modules so their startup
# messages also land in the logfile.
LOG_PATH = PROJECT_ROOT / "logs" / "pipe_server.log"
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    filename=str(LOG_PATH),
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s %(message)s",
)
logger = logging.getLogger("pipe_server")

# ---- project modules -------------------------------------------------- #
from modules.database       import Database
from modules.camera_handler import CameraHandler
from modules.face_detector  import FaceDetector
from modules.face_encoder   import FaceEncoder
from modules.authenticator  import FaceAuthenticator
from modules.audit_log      import AuditLog
import config


# =====================================================================
# Recognizer: wraps the existing pipeline behind a single check_face()
# =====================================================================

class Recognizer:
    """One-shot face check used by the pipe handler.

    Holds the open DB, encoder model, and camera handle for the lifetime
    of the service so that each request only pays the per-frame cost,
    not the model-load cost.
    """

    def __init__(self, master_password: str):
        logger.info("Recognizer: opening DB...")
        self.db = Database.open(master_password, path=config.DATABASE_PATH)

        logger.info("Recognizer: loading encoder model...")
        self.encoder = FaceEncoder()  # loads ArcFace lazily on first call

        self.detector = FaceDetector()
        self.auth     = FaceAuthenticator(self.db)
        self.audit    = AuditLog(self.db)

        # Camera is opened once and held. If it gets pulled out from
        # under us (USB unplug etc.), check_face() will detect and
        # transparently re-init.
        self.camera = CameraHandler()
        if not self.camera.initialize_camera(config.CAMERA_INDEX):
            logger.error("Recognizer: webcam could not be opened on startup.")
            # Don't crash the service; we'll retry per-request.

        users = list(self.db.list_users())
        logger.info(f"Recognizer ready. Enrolled profiles: {users}")

    # ------------------------------------------------------------------ #

    def check_face(self) -> bool:
        """Capture a few frames and return True if any of them matches an
        enrolled profile above the threshold. Logs the outcome to the
        audit log."""
        logger.info("check_face: starting capture...")

        # If the camera handle died, try once to reopen.
        if not self.camera.is_open:
            logger.warning("check_face: camera not open; retrying init...")
            self.camera.initialize_camera(config.CAMERA_INDEX)
            if not self.camera.is_open:
                logger.error("check_face: camera unavailable.")
                self.audit.record_event(
                    "face_check_fail",
                    details={"reason": "camera_unavailable"},
                )
                return False

        deadline = time.time() + CHECK_TIMEOUT_SEC
        match_user = None
        best_sim = 0.0

        for i in range(FRAMES_PER_CHECK):
            if time.time() > deadline:
                logger.info("check_face: deadline reached.")
                break

            frame = self.camera.capture_frame()
            if frame is None:
                continue

            boxes = self.detector.detect_faces(frame)
            if not boxes:
                continue  # no face in this frame; try the next

            embedding = self.encoder.encode_face(frame, hint_box=boxes[0])
            if embedding is None:
                continue

            user, sim = self.auth.authenticate(embedding)
            if user is not None:
                logger.info(f"check_face: matched '{user}' sim={sim:.3f}")
                if sim > best_sim:
                    best_sim = sim
                    match_user = user
                # Early exit: one good match is enough.
                if sim >= config.MATCH_THRESHOLD + 0.05:
                    break

        if match_user:
            self.audit.record_event(
                "face_check_success",
                user_id=match_user,
                similarity=round(best_sim, 3),
            )
            return True
        else:
            self.audit.record_event(
                "face_check_fail",
                details={"reason": "no_match"},
            )
            return False

    def close(self):
        try:    self.camera.release_camera()
        except Exception: pass
        try:    self.db.close()
        except Exception: pass


# =====================================================================
# Pipe loop: accept one connection at a time, handle one request, repeat
# =====================================================================

def _build_security_attributes():
    """Build a SECURITY_ATTRIBUTES that lets SYSTEM and Administrators connect.

    LogonUI runs as SYSTEM, so without this it cannot reach our pipe
    even though the pipe lives on the same machine -- session-0 isolation
    blocks the cross-session call.

    SDDL string:
        D:                       (DACL follows)
        (A;;GA;;;SY)             Allow Generic All to SYstem
        (A;;GA;;;BA)             Allow Generic All to Builtin Administrators
        (A;;GRGW;;;IU)           Allow local Interactive Users to test the pipe

    The IU grant is only for this local prototype so you can run a pipe
    probe from your desktop session. Remove it for a hardened deployment.
    """
    import win32security
    sd = win32security.SECURITY_DESCRIPTOR()
    sd.SetSecurityDescriptorDacl(
        1,
        win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GRGW;;;IU)", 1
        ).GetSecurityDescriptorDacl(),
        0,
    )
    sa = win32security.SECURITY_ATTRIBUTES()
    sa.SECURITY_DESCRIPTOR = sd
    sa.bInheritHandle = False
    return sa


def serve_forever(recognizer: Recognizer):
    """Run the pipe accept loop. One client at a time -- the lock screen
    only ever has one DLL talking to us."""
    import win32pipe, win32file, pywintypes, winerror

    sa = _build_security_attributes()
    logger.info(f"serve_forever: creating pipe {PIPE_NAME}")

    while True:
        try:
            handle = win32pipe.CreateNamedPipe(
                PIPE_NAME,
                win32pipe.PIPE_ACCESS_DUPLEX,
                (
                    win32pipe.PIPE_TYPE_BYTE
                    | win32pipe.PIPE_READMODE_BYTE
                    | win32pipe.PIPE_WAIT
                    | win32pipe.PIPE_REJECT_REMOTE_CLIENTS
                ),
                4,                # tolerate a stale/test client while LogonUI retries
                PIPE_BUFSIZE,     # out buffer
                PIPE_BUFSIZE,     # in buffer
                0,                # default timeout
                sa,
            )
        except pywintypes.error as e:
            logger.exception(f"serve_forever: CreateNamedPipe failed: {e}")
            time.sleep(1.0)
            continue

        try:
            win32pipe.ConnectNamedPipe(handle, None)
            logger.info("serve_forever: client connected.")
            _handle_one_request(handle, recognizer)
        except pywintypes.error as e:
            # Swallow per-client errors; broken pipes etc. shouldn't
            # take the service down.
            logger.warning(f"serve_forever: per-client error: {e}")
        finally:
            try:    win32file.FlushFileBuffers(handle)
            except Exception: pass
            try:    win32pipe.DisconnectNamedPipe(handle)
            except Exception: pass
            try:    win32file.CloseHandle(handle)
            except Exception: pass


def _handle_one_request(handle, recognizer: Recognizer):
    """Read one request, dispatch, write one response, return."""
    import win32file, pywintypes
    try:
        rc, data = win32file.ReadFile(handle, PIPE_BUFSIZE)
        if rc != 0:
            logger.warning(f"_handle_one_request: ReadFile rc={rc}")
            return
        request = bytes(data).decode("ascii", errors="replace").strip()
    except pywintypes.error as e:
        logger.warning(f"_handle_one_request: read failed: {e}")
        return

    logger.info(f"_handle_one_request: request={request!r}")

    if request != "CHECK_FACE":
        # Unknown command. Reply MATCH_FAIL so we never accidentally
        # auth somebody by replying SUCCESS to garbage.
        _write_response(handle, "MATCH_FAIL")
        return

    try:
        ok = recognizer.check_face()
    except Exception:
        logger.exception("_handle_one_request: check_face raised")
        _write_response(handle, "MATCH_FAIL")
        return

    _write_response(handle, "MATCH_SUCCESS" if ok else "MATCH_FAIL")


def _write_response(handle, text: str):
    import win32file
    try:
        win32file.WriteFile(handle, text.encode("ascii"))
    except Exception as e:
        logger.warning(f"_write_response: write failed: {e}")


# =====================================================================
# Entry point
# =====================================================================

def main():
    logger.info("=== pipe_server starting ===")
    if MASTER_PASSWORD == "CHANGE_ME_TO_YOUR_FACELOCK_PASSWORD":
        logger.error(
            "MASTER_PASSWORD is still the placeholder. Edit pipe_server.py "
            "and set MASTER_PASSWORD to your actual FaceLock master password "
            "before running this as a service."
        )
        sys.exit(2)

    try:
        recognizer = Recognizer(MASTER_PASSWORD)
    except Exception:
        logger.exception("Recognizer init failed.")
        sys.exit(1)

    try:
        serve_forever(recognizer)
    except KeyboardInterrupt:
        logger.info("KeyboardInterrupt - shutting down.")
    finally:
        recognizer.close()


if __name__ == "__main__":
    main()
