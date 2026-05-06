"""
Module 3: Feature Extraction (face_encoder.py)
==============================================

Spec methods (Section 4.2 of PROJECT SPECIFICATIONS N°3):
    - load_model()                        : Initialize pre-trained model
    - encode_face(face_image)             : Return 128/512-D embedding
    - compare_embeddings(emb1, emb2)      : Return similarity score

Note: the spec says "128D embedding" because face_recognition (dlib) uses
128 dimensions. We use InsightFace/ArcFace, which produces 512-D
embeddings — a more accurate, modern model. The dimensionality is
implementation detail; what matters is that compare_embeddings returns
a similarity score and the encoder produces vectors that match.
"""

import numpy as np
import logging

logger = logging.getLogger(__name__)


class FaceEncoder:
    def __init__(self, lazy: bool = False):
        """
        Construct an encoder.

        Args:
            lazy : If True, defer model loading until load_model() is
                   called explicitly. Useful for tests that don't need
                   the model (loading ArcFace takes ~2 s and uses
                   ~200 MB of RAM). Default False — match the spec's
                   "Initialize pre-trained model" behaviour, so the
                   model is ready to use immediately after construction.
        """
        # _app holds the InsightFace FaceAnalysis instance. None until
        # load_model() succeeds.
        self._app = None
        if not lazy:
            self.load_model()

    # ── Spec API ───────────────────────────────────────────────────────── #

    def load_model(self) -> bool:
        """
        Load the pre-trained ArcFace model into memory.

        We use InsightFace because it ships:
          - a state-of-the-art ArcFace ResNet-50 backbone,
          - its own internal face detector (RetinaFace),
          - L2-normalised 512-D embeddings out of the box.

        This is idempotent — calling it twice is a no-op so the watcher
        can defensively call load_model() before each frame without
        paying the load cost twice.

        Returns:
            True on success, False if the model files are missing or
            the install is broken (in which case we log the error and
            leave self._app as None — encode_face will then return None
            for every input, which the watcher handles gracefully).
        """
        if self._app is not None:
            return True
        try:
            # Import is local on purpose — InsightFace and onnxruntime
            # are heavy imports (~1 s). Doing it here keeps "import
            # face_encoder" cheap for tests.
            from insightface.app import FaceAnalysis

            # CPUExecutionProvider = run on CPU (no CUDA needed).
            # ctx_id=0 picks the first available device; det_size sets
            # the resolution at which the internal detector works.
            self._app = FaceAnalysis(providers=["CPUExecutionProvider"])
            self._app.prepare(ctx_id=0, det_size=(640, 640))
            logger.info("FaceEncoder: ArcFace model loaded.")
            return True
        except Exception as e:
            logger.error(f"FaceEncoder: failed to load model — {e}")
            self._app = None
            return False

    def encode_face(self, face_image, hint_box=None):
        """
        Produce a 512-D L2-normalised embedding for the most prominent
        face in the supplied image.

        Args:
            face_image : BGR frame (the full image works best —
                         InsightFace runs its own internal detector
                         for accuracy. Passing a full frame gives the
                         detector context to find the face cleanly).
            hint_box   : Optional (x, y, w, h) bounding box, used to
                         pick the right face when multiple people are
                         in frame.

        Returns:
            numpy.ndarray of shape (512,) on success, or None if no
            face was detected by the internal RetinaFace detector.
        """
        # Defensive load — if someone constructed us with lazy=True
        # but forgot to call load_model(), we recover instead of
        # crashing.
        if self._app is None:
            self.load_model()
            if self._app is None:
                return None

        # InsightFace returns a list of face objects — each has .bbox,
        # .embedding, .age, .gender, etc. We only care about embedding.
        faces = self._app.get(face_image)
        if not faces:
            logger.debug("encode_face: no face detected.")
            return None

        # If the caller hinted at a specific face (the one our Haar
        # detector found), prefer the InsightFace box closest to the
        # hint. Otherwise just take the first/biggest face.
        if hint_box is not None and len(faces) > 1:
            face = self._closest_face(faces, hint_box)
        else:
            face = faces[0]

        emb = face.embedding
        # InsightFace embeddings are already L2-normalised, but we
        # normalise again defensively. Cost is negligible (one numpy
        # division) and it guards against any future model swap that
        # might return un-normalised vectors.
        norm = np.linalg.norm(emb)
        if norm > 0:
            emb = emb / norm
        return emb

    @staticmethod
    def compare_embeddings(emb1: np.ndarray, emb2: np.ndarray) -> float:
        """
        Cosine similarity between two embeddings.

        Math: for L2-normalised vectors, cosine similarity is just the
        dot product. Range is [-1, 1]:
            1.0  → identical direction (same face)
            0.0  → orthogonal (unrelated faces)
           -1.0  → opposite direction (rare with face embeddings)

        Args:
            emb1, emb2 : Two embeddings of equal dimension.

        Returns:
            A float similarity score. Returns 0.0 if either input is
            None, so the caller can safely chain calls without checking.
        """
        if emb1 is None or emb2 is None:
            return 0.0
        # Re-normalise both inputs in case the caller forgot. The
        # +1e-12 prevents division by zero on the (impossible) case
        # of an all-zero embedding.
        a = emb1 / (np.linalg.norm(emb1) + 1e-12)
        b = emb2 / (np.linalg.norm(emb2) + 1e-12)
        return float(np.dot(a, b))

    # ── Internal helpers ──────────────────────────────────────────────── #

    @staticmethod
    def _closest_face(faces, hint_box):
        """
        From a list of InsightFace results, return the one whose centre
        is closest to the centre of `hint_box`. Used to disambiguate
        when multiple people are in frame and we already know (from
        our cheap Haar detector) which one we wanted.
        """
        hx, hy, hw, hh = hint_box
        cx, cy = hx + hw / 2, hy + hh / 2

        best, best_dist = faces[0], float("inf")
        for f in faces:
            # InsightFace boxes are stored as (x1, y1, x2, y2) — corner
            # form, not (x, y, w, h). Compute centre accordingly.
            bx1, by1, bx2, by2 = f.bbox
            fx, fy = (bx1 + bx2) / 2, (by1 + by2) / 2
            d = (cx - fx) ** 2 + (cy - fy) ** 2
            if d < best_dist:
                best, best_dist = f, d
        return best

    # ── Backward-compatible alias ─────────────────────────────────────── #

    def encode(self, full_frame, hint_box=None):
        """Old name — kept so any test code still using encode() works."""
        return self.encode_face(full_frame, hint_box)
