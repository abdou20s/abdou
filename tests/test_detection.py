"""
tests/test_detection.py
=======================

Automated tests for the detector + the absence-locking policy.

Spec test cases covered:
    TC4 - "No face for 60 seconds → session locks"
          (we test the policy logic with a synthetic clock — a real
          60-second wait would make the suite painfully slow)

Plus a couple of detector sanity tests that don't need a real face:
    - detect_faces([]) on a black frame returns [].
    - The Haar cascade classifier loads successfully.

Run with:
    python -m unittest tests.test_detection -v
"""

import unittest
import numpy as np

from modules.face_detector import FaceDetector
from modules.session_policy import SessionPolicy, SessionPolicyConfig


class TestDetectorBasics(unittest.TestCase):
    """Sanity tests that don't require a real face image."""

    def setUp(self):
        # Constructed once per test method. The Haar cascade load
        # itself is verified by FaceDetector raising RuntimeError if
        # the XML can't be found, so reaching setUp's end is already
        # a passing sub-assertion.
        self.detector = FaceDetector()

    def test_blank_frame_has_no_faces(self):
        """
        A solid black 480×640 frame should yield zero detections.
        Anything else would mean the cascade is hallucinating faces
        on uniform regions — a clear regression.
        """
        # Standard webcam-sized BGR frame, all zeros.
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        boxes = self.detector.detect_faces(frame)
        self.assertEqual(boxes, [],
                         "Blank frame should produce no face boxes")

    def test_landmarks_match_face_count(self):
        """
        After detect_faces() runs, get_landmarks() must return one
        entry per detected face — they're paired by index downstream.
        """
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        boxes = self.detector.detect_faces(frame)
        landmarks = self.detector.get_landmarks()
        # Both should be empty for a blank frame.
        self.assertEqual(len(landmarks), len(boxes))


class TestAbsenceLockTrigger(unittest.TestCase):
    """
    TC4: "No face for N seconds → session locks".

    The spec says 60 s; we verify the *mechanism* with a much smaller
    timeout (1 s) driven by a synthetic clock so the test is fast.
    The same code path runs at any timeout.
    """

    def test_no_face_beyond_timeout_locks(self):
        """
        Feed the policy a sequence of "no face" observations. After
        the absence_timeout elapses on the synthetic clock, the
        policy must emit "lock_absence".
        """
        policy = SessionPolicy(SessionPolicyConfig(
            absence_timeout=1.0,
            stranger_grace=99.0,
            lock_on_stranger=False,
        ))

        # Initial observation at t=0 — owner just arrived, no lock.
        action, _ = policy.observe(identified_user="alice", now=0.0)
        self.assertEqual(action, "stay_open")

        # No-face frame at t=0.5 — still inside the timeout window.
        action, _ = policy.observe(identified_user=None, now=0.5)
        self.assertEqual(action, "stay_open")

        # No-face frame at t=1.5 — past the 1.0 s timeout.
        # This is the assertion the spec test case is built around.
        action, reason = policy.observe(identified_user=None, now=1.5)
        self.assertEqual(action, "lock_absence",
                         f"Expected lock_absence after timeout, got {action} ({reason})")

    def test_owner_resets_absence_timer(self):
        """
        If the owner reappears, the absence timer must reset — a
        subsequent gap shorter than the timeout must NOT trigger lock.
        """
        policy = SessionPolicy(SessionPolicyConfig(
            absence_timeout=1.0,
            stranger_grace=99.0,
        ))
        policy.observe("alice", now=0.0)
        policy.observe(None,    now=0.8)   # within timeout
        policy.observe("alice", now=0.9)   # owner back — reset
        # Another short gap — must still be stay_open.
        action, _ = policy.observe(None, now=1.5)
        self.assertEqual(action, "stay_open",
                         "Owner reappearance should reset the absence timer")


if __name__ == "__main__":
    unittest.main()
