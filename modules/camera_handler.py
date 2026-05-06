"""
Module 1: Camera Acquisition (camera_handler.py)
================================================

Spec methods (Section 4.2 of PROJECT SPECIFICATIONS N°3):
    - initialize_camera()  : Open webcam stream
    - capture_frame()      : Return current frame
    - release_camera()     : Clean shutdown
    - adjust_exposure()    : Handle lighting conditions

This module is a thin wrapper around OpenCV's VideoCapture. We isolate the
camera here so the rest of the code (detector, encoder, watcher) never
imports cv2 for camera access — that makes it trivial to swap the camera
backend later (e.g. for a unit test that feeds pre-recorded frames).

Windows / MSMF note:
    We use cv2.VideoCapture(index) with the default backend (MSMF on Windows).
    DirectShow (CAP_DSHOW) is NOT used because on many Windows 10/11 setups
    it refuses to open cameras by numeric index.

    MSMF occasionally spams "can't grab frame: -1072875772" during the first
    ~0.5 s after open (the driver is negotiating the pixel format). We handle
    this by:
      1. Retrying open up to 3 times if the first attempt immediately fails.
      2. Running a warmup loop that discards up to 20 frames right after open
         so the stream is stable before the first real read is returned.
      3. Auto-reopening if more than _MAX_CONSECUTIVE_FAILURES consecutive
         reads fail (recovers from transient mid-session losses).
"""

import os
import time

if os.name == "nt":
    # Avoid MSMF frame-grab failures on some Windows webcam drivers.
    os.environ.setdefault("OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS", "0")

import cv2
import logging

logger = logging.getLogger(__name__)


def _camera_backends():
    """Return OpenCV camera backends to try, in order."""
    if os.name == "nt":
        return [
            ("MSMF", cv2.CAP_MSMF),
            ("DSHOW", cv2.CAP_DSHOW),
            ("ANY", cv2.CAP_ANY),
        ]
    return [("ANY", cv2.CAP_ANY)]

# Number of warmup frames to read-and-discard right after opening the camera.
# MSMF on Windows typically needs 5-10 frames to stabilise the stream.
_WARMUP_FRAMES = 20

# How many consecutive failed cap.read() calls before we attempt to re-open.
_MAX_CONSECUTIVE_FAILURES = 30


class CameraHandler:
    def __init__(self):
        # Lazy initialisation — no camera resource is opened in __init__.
        # Call initialize_camera() explicitly so failure has a clear error path.
        self.cap = None
        self.is_open = False
        self._camera_id = 0
        self._consecutive_failures = 0

    # ── Spec API ───────────────────────────────────────────────────────── #

    def initialize_camera(self, camera_id: int = 0) -> bool:
        """
        Open the webcam stream for a given device index.

        Uses the default OpenCV backend (MSMF on Windows, V4L2 on Linux).
        After opening, discards a number of warmup frames so the MSMF
        stream is fully negotiated before callers start relying on frames.

        Retries up to 3 times with a 1-second delay between attempts —
        useful when the enrollment window is launched as a subprocess and
        the camera driver needs a moment to release from the parent process.

        Args:
            camera_id : 0 = built-in/default webcam, 1+ = external cameras.

        Returns:
            True if the camera opened and warmed up successfully, False otherwise.
        """
        self._camera_id = camera_id
        self._consecutive_failures = 0

        backends = _camera_backends()
        for attempt in range(1, 4):  # up to 3 tries
            for backend_name, backend_id in backends:
                logger.info(
                    f"Opening camera {camera_id} with {backend_name} "
                    f"(attempt {attempt}/3)..."
                )
                self.cap = cv2.VideoCapture(camera_id, backend_id)

                if not self.cap.isOpened():
                    self.cap.release()
                    self.cap = None
                    logger.warning(
                        f"Camera {camera_id} open failed with {backend_name} "
                        f"(attempt {attempt}/3)."
                    )
                    continue

                # A backend can report "open" but still fail every read.
                logger.info(
                    f"Camera {camera_id} opened with {backend_name}. "
                    f"Running {_WARMUP_FRAMES}-frame warmup..."
                )
                good = self._warmup()
                if good:
                    self.is_open = True
                    logger.info(f"Camera {camera_id} ready (backend={backend_name}).")
                    return True

                logger.warning(
                    f"Camera {camera_id} opened with {backend_name} but warmup "
                    f"failed (attempt {attempt}/3)."
                )
                self.cap.release()
                self.cap = None

            if attempt < 3:
                logger.warning(
                    f"Camera {camera_id}: all backends failed on attempt "
                    f"{attempt}/3. Retrying in 1 s..."
                )
                time.sleep(1.0)

        logger.error(f"Could not open camera {camera_id} after 3 attempts.")
        return False


    def _warmup(self) -> bool:
        """
        Read and discard up to _WARMUP_FRAMES frames.

        Returns True if at least one valid frame was received (meaning the
        stream is alive), False if every read failed (camera is unusable).
        """
        got_frame = False
        for _ in range(_WARMUP_FRAMES):
            ret, _ = self.cap.read()
            if ret:
                got_frame = True
            # Small sleep so we don't spin faster than the camera's frame rate.
            time.sleep(0.03)
        return got_frame

    def capture_frame(self):
        """
        Grab a single frame from the webcam.

        Returns:
            A BGR numpy array (height × width × 3) on success, or None if
            the camera is not open or the read failed.

        Recovery: after _MAX_CONSECUTIVE_FAILURES consecutive None returns,
        the camera is automatically re-opened (handles mid-session MSMF drops).
        """
        if not self.is_open or self.cap is None:
            return None

        ret, frame = self.cap.read()
        if ret:
            self._consecutive_failures = 0
            return frame

        # Transient read failure — count it.
        self._consecutive_failures += 1
        if self._consecutive_failures >= _MAX_CONSECUTIVE_FAILURES:
            logger.warning(
                f"Camera {self._camera_id}: "
                f"{self._consecutive_failures} consecutive read failures — "
                "attempting re-open."
            )
            self.cap.release()
            self.cap = None
            self.is_open = False
            time.sleep(0.5)
            self.initialize_camera(self._camera_id)

        return None

    def release_camera(self):
        """
        Release the webcam back to the operating system.

        Called on shutdown or when the Windows session locks. Failing to
        release leaves the device marked "in use" for other applications.
        """
        if self.is_open and self.cap is not None:
            self.cap.release()
            self.is_open = False
            logger.info("Camera released.")

    def adjust_exposure(self, value: float = 0.0) -> bool:
        """
        Adjust webcam exposure to handle difficult lighting conditions.

        Args:
            value : Desired exposure value, typically in [-7.0, 0.0] for
                    Windows cameras. 0.0 = camera default / auto-exposure.

        Returns:
            True if the camera accepted the change.
        """
        if not self.is_open or self.cap is None:
            return False

        ok = self.cap.set(cv2.CAP_PROP_EXPOSURE, value)
        if not ok:
            # Fallback: map [-7, 0] exposure onto [0, 0.5] brightness.
            ok = self.cap.set(
                cv2.CAP_PROP_BRIGHTNESS, max(0.0, 0.5 + value / 14.0)
            )

        if ok:
            logger.info(f"Exposure adjusted (value={value}).")
        else:
            logger.warning("Camera did not accept the exposure change.")
        return bool(ok)

    # ── Backward-compatible aliases ────────────────────────────────────── #

    def start(self, camera_id: int = 0) -> bool:
        return self.initialize_camera(camera_id)

    def read(self):
        return self.capture_frame()

    def stop(self):
        self.release_camera()
