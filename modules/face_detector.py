"""
Module 2: Face Detection & Alignment (face_detector.py)
=======================================================

Spec methods (Section 4.2 of PROJECT SPECIFICATIONS N°3):
    - detect_faces(frame) : Return bounding boxes
    - align_face(face)    : Normalize rotation/scale
    - get_landmarks()     : Extract facial landmarks

Implementation:
    - Detection: OpenCV Haar cascade (CPU, no extra installs).
    - Landmarks: OpenCV eye cascade — gives us two eye centres, which is
      enough for the standard "rotate so the eye line is horizontal"
      alignment algorithm. Real production would use 5-point or
      68-point landmark models, but this satisfies the spec and is
      genuinely useful for the encoder.
    - Alignment: Affine warp (rotate + scale + translate) so that the
      eyes land on fixed pixel positions. This is what FaceNet/ArcFace
      papers call "face alignment" and it measurably improves embedding
      quality under tilted poses.
"""

import cv2
import numpy as np
import logging

logger = logging.getLogger(__name__)

# Paths to the pre-trained Haar cascade XML files that ship with OpenCV.
# These are the classic Viola-Jones detectors from 2001 — fast on CPU,
# no GPU required, and good enough for "is there a frontal face here".
_FACE_CASCADE = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
_EYE_CASCADE  = cv2.data.haarcascades + "haarcascade_eye.xml"

# Reference layout for aligned faces (FaceNet-style 112x112 output).
# By forcing the eyes to the same pixel positions every time, we make
# the embedding rotation-invariant and dramatically improve match
# quality across tilted / off-axis poses.
_ALIGNED_SIZE   = (112, 112)
_LEFT_EYE_DST   = (38, 42)   # where the LEFT eye should land in the output
_RIGHT_EYE_DST  = (74, 42)   # where the RIGHT eye should land


class FaceDetector:
    def __init__(self):
        # Load both cascades into memory once (loading is slow, classifying
        # is fast). If either XML is missing we fail loud at construction
        # time rather than silently producing bad results later.
        self._face_cascade = cv2.CascadeClassifier(_FACE_CASCADE)
        self._eye_cascade  = cv2.CascadeClassifier(_EYE_CASCADE)
        if self._face_cascade.empty():
            raise RuntimeError(f"Could not load face cascade: {_FACE_CASCADE}")
        if self._eye_cascade.empty():
            raise RuntimeError(f"Could not load eye cascade: {_EYE_CASCADE}")

        # Cache the most recent landmarks so get_landmarks() can be called
        # right after detect_faces() without re-running the eye cascade
        # (which is the most expensive step in this class).
        self._last_landmarks = []
        logger.info("FaceDetector ready (Haar cascade + eye landmarks).")

    # ── Spec API ───────────────────────────────────────────────────────── #

    def detect_faces(self, frame) -> list:
        """
        Find every frontal face in a frame.

        Args:
            frame : BGR image from the webcam (numpy array).

        Returns:
            A list of (x, y, w, h) bounding boxes — one per face found.
            Empty list if the frame contains no detectable face.

        Side effect:
            Computes and caches the eye landmarks for each face so a
            subsequent call to get_landmarks() is free.
        """
        # Haar works on greyscale. We also equalise the histogram, which
        # spreads out the intensity range — this is the cheapest and most
        # effective trick for making detection work under bad lighting
        # (very dark or very washed-out frames).
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.equalizeHist(gray)

        # detectMultiScale is the classifier's main entry point.
        #   scaleFactor=1.1  : try faces 10% bigger each pyramid level
        #   minNeighbors=5   : a candidate needs 5 overlapping detections
        #                      to be kept (higher = fewer false positives)
        #   minSize=(80, 80) : ignore anything smaller than 80×80 px
        #                      (faces that small are too far away to enrol)
        faces = self._face_cascade.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=5, minSize=(80, 80)
        )

        # Convert numpy ints → plain ints for cleaner downstream tracing.
        boxes = [(int(x), int(y), int(w), int(h)) for (x, y, w, h) in faces]

        # Pre-compute landmarks for every detected face so the caller
        # can grab them immediately via get_landmarks().
        self._last_landmarks = [
            self._extract_landmarks(gray, box) for box in boxes
        ]
        return boxes

    def get_landmarks(self) -> list:
        """
        Return facial landmarks for the faces from the most recent
        detect_faces() call.

        Each entry is a dict:
            {
                "left_eye":  (x, y) | None,
                "right_eye": (x, y) | None,
                "bbox":      (x, y, w, h),
            }

        Returning a list (one entry per face) keeps the indexing
        consistent with the box list returned by detect_faces() — the
        face at index i has its landmarks at index i.
        """
        # Return a copy so the caller can't accidentally mutate our cache.
        return list(self._last_landmarks)

    def align_face(self, frame, face_box=None, landmarks=None):
        """
        Crop and align one face from the frame so the eyes are
        horizontal and at fixed pixel positions in a 112×112 output
        image.

        Why bother aligning? ArcFace was trained on aligned faces, so
        feeding it a tilted face directly gives a noticeably worse
        embedding. Spending a few milliseconds rotating the face is
        free accuracy.

        Args:
            frame      : BGR frame from the webcam.
            face_box   : (x, y, w, h). If omitted, detect_faces() is
                         called and the first face is used.
            landmarks  : Optional pre-computed landmark dict for this
                         face. If omitted, we re-compute from the gray
                         frame.

        Returns:
            Aligned 112×112 BGR image, or None if alignment fails
            entirely (e.g. an empty frame).
        """
        # Resolve the box and landmarks if the caller didn't pass them.
        if face_box is None:
            boxes = self.detect_faces(frame)
            if not boxes:
                return None
            face_box  = boxes[0]
            landmarks = self._last_landmarks[0]
        elif landmarks is None:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            gray = cv2.equalizeHist(gray)
            landmarks = self._extract_landmarks(gray, face_box)

        l_eye = landmarks.get("left_eye")
        r_eye = landmarks.get("right_eye")
        if l_eye is None or r_eye is None:
            # Eye cascade didn't find both eyes — the face is too tilted,
            # too small, or partly occluded. Falling back to a plain
            # crop+resize is still better than failing outright.
            logger.debug("align_face: eyes not found, falling back to crop.")
            x, y, w, h = face_box
            crop = frame[y:y + h, x:x + w]
            if crop.size == 0:
                return None
            return cv2.resize(crop, _ALIGNED_SIZE)

        # We need a 2D affine transform that maps the source eye points
        # to fixed destination eye points. cv2.getAffineTransform requires
        # 3 source/destination point pairs — eye-pair plus one extra
        # reference pinned perpendicular to the eye line.
        src_pts = np.float32([l_eye, r_eye])
        dst_pts = np.float32([_LEFT_EYE_DST, _RIGHT_EYE_DST])

        # Midpoints between the eyes, source and destination.
        src_mid = (src_pts[0] + src_pts[1]) / 2
        dst_mid = (dst_pts[0] + dst_pts[1]) / 2

        # Inter-eye distance — used to normalise the perpendicular offset.
        eye_dist_src = np.linalg.norm(src_pts[1] - src_pts[0])
        eye_dist_dst = np.linalg.norm(dst_pts[1] - dst_pts[0])

        # Unit vector along the eye line (right − left), then rotate it
        # 90° to get the perpendicular. We do this in both source and
        # destination spaces.
        sv = (src_pts[1] - src_pts[0]) / max(eye_dist_src, 1e-3)
        dv = (dst_pts[1] - dst_pts[0]) / max(eye_dist_dst, 1e-3)
        sp = np.float32([-sv[1], sv[0]])     # rotate 90° CCW
        dp = np.float32([-dv[1], dv[0]])

        # Third point = midpoint shifted 30 px down the perpendicular.
        # 30 px is arbitrary — any non-zero offset works to pin the
        # transform; this is just a comfortable distance.
        src_pts3 = np.float32([src_pts[0], src_pts[1], src_mid + 30 * sp])
        dst_pts3 = np.float32([dst_pts[0], dst_pts[1], dst_mid + 30 * dp])

        # Compute and apply the affine transform.
        M = cv2.getAffineTransform(src_pts3, dst_pts3)
        aligned = cv2.warpAffine(
            frame, M, _ALIGNED_SIZE, flags=cv2.INTER_LINEAR
        )
        return aligned

    # ── Internal helpers ──────────────────────────────────────────────── #

    def _extract_landmarks(self, gray_frame, face_box: tuple) -> dict:
        """
        Find the centres of the left and right eyes inside a face
        bounding box.

        Returns a dict; the eye keys are None if the eye cascade could
        not find both eyes (it does miss on heavily tilted or occluded
        faces — that's why align_face() has a fallback path).
        """
        x, y, w, h = face_box
        # Restrict the eye search to the upper 60% of the face — eyes
        # never appear in the bottom 40%, and excluding the mouth/nose
        # area dramatically reduces false positives (the eye cascade
        # famously triggers on nostrils sometimes).
        roi = gray_frame[y:y + int(h * 0.6), x:x + w]

        # minNeighbors=8 here is intentionally stricter than for the
        # face cascade — we'd rather miss an eye than place it wrong.
        eyes = self._eye_cascade.detectMultiScale(
            roi, scaleFactor=1.1, minNeighbors=8, minSize=(15, 15)
        )

        result = {"bbox": face_box, "left_eye": None, "right_eye": None}
        if len(eyes) < 2:
            # Need at least two detections to call them "left" and
            # "right". Return None for both rather than guess.
            return result

        # Pick the two largest eye boxes — these are the most confident
        # detections. Tiny detections are usually false positives on
        # eyebrows or shadows.
        eyes = sorted(eyes, key=lambda e: e[2] * e[3], reverse=True)[:2]
        # Sort the chosen pair left-to-right by their x coordinate.
        eyes = sorted(eyes, key=lambda e: e[0])

        # Translate eye centres back into full-frame coordinates by
        # adding the face-box origin.
        (lx, ly, lw, lh), (rx, ry, rw, rh) = eyes[0], eyes[1]
        result["left_eye"]  = (x + lx + lw // 2, y + ly + lh // 2)
        result["right_eye"] = (x + rx + rw // 2, y + ry + rh // 2)
        return result

    # ── Backward-compatible aliases ───────────────────────────────────── #

    def detect(self, frame):
        """Old name — kept so any test code still using detect() works."""
        return self.detect_faces(frame)

    def draw_boxes(self, frame, boxes, color=(0, 255, 0), thickness=2):
        """
        Convenience helper: draw the given bounding boxes on a copy
        of the frame. Used by the debug overlay in main.py.
        """
        for (x, y, w, h) in boxes:
            cv2.rectangle(frame, (x, y), (x + w, y + h), color, thickness)
        return frame
