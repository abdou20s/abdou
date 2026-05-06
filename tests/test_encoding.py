"""
tests/test_encoding.py
======================

Tests for the embedding-comparison maths (cosine similarity).

We deliberately do NOT load the ArcFace model here — that takes
several seconds and ~200 MB of RAM, which is overkill for testing the
linear-algebra layer. Instead we use synthetic 512-D vectors and
verify the FaceEncoder.compare_embeddings() static method behaves
correctly.

Spec test cases touched:
    - Indirectly supports TC2 / TC3 by proving the matching maths
      itself is correct. The end-to-end auth tests live in
      test_authentication.py.

Run with:
    python -m unittest tests.test_encoding -v
"""

import unittest
import numpy as np

from modules.face_encoder import FaceEncoder


class TestCosineSimilarity(unittest.TestCase):
    """
    Properties of the cosine-similarity score:
        - identical vectors → similarity = 1.0
        - opposite vectors  → similarity = -1.0
        - orthogonal vectors → similarity = 0.0
        - normalisation invariance: scaling a vector doesn't change the
          score (that's why cosine similarity is preferred over dot
          product on raw embeddings).
    """

    def test_identical_vectors_score_1(self):
        """Two copies of the same vector must score exactly 1.0."""
        v = np.random.RandomState(42).randn(512).astype(np.float32)
        # The static method handles its own normalisation.
        score = FaceEncoder.compare_embeddings(v, v)
        # Floating-point: allow a tiny tolerance.
        self.assertAlmostEqual(score, 1.0, places=5)

    def test_opposite_vectors_score_minus_1(self):
        """A vector and its negation must score exactly -1.0."""
        v = np.random.RandomState(7).randn(512).astype(np.float32)
        score = FaceEncoder.compare_embeddings(v, -v)
        self.assertAlmostEqual(score, -1.0, places=5)

    def test_orthogonal_vectors_score_0(self):
        """
        Two orthogonal vectors must score 0.0. We construct an obvious
        orthogonal pair: e1 = [1,0,...,0], e2 = [0,1,0,...,0].
        """
        e1 = np.zeros(512, dtype=np.float32); e1[0] = 1.0
        e2 = np.zeros(512, dtype=np.float32); e2[1] = 1.0
        score = FaceEncoder.compare_embeddings(e1, e2)
        self.assertAlmostEqual(score, 0.0, places=6)

    def test_score_is_scale_invariant(self):
        """
        Cosine similarity ignores vector magnitudes — that's its
        defining property. Multiplying one vector by 100 must not
        change the score.
        """
        v1 = np.random.RandomState(1).randn(512).astype(np.float32)
        v2 = np.random.RandomState(2).randn(512).astype(np.float32)
        s_normal = FaceEncoder.compare_embeddings(v1, v2)
        s_scaled = FaceEncoder.compare_embeddings(v1 * 100.0, v2 * 0.01)
        self.assertAlmostEqual(s_normal, s_scaled, places=5)

    def test_none_inputs_return_zero(self):
        """
        compare_embeddings(None, x) should return 0.0 (not raise) so
        the watcher can chain calls without explicit None checks
        every time.
        """
        v = np.ones(512, dtype=np.float32)
        self.assertEqual(FaceEncoder.compare_embeddings(None, v), 0.0)
        self.assertEqual(FaceEncoder.compare_embeddings(v, None), 0.0)
        self.assertEqual(FaceEncoder.compare_embeddings(None, None), 0.0)


class TestEncoderConstruction(unittest.TestCase):
    """
    The encoder can be built in lazy mode without loading the model.
    Verifies that the lazy path works (used by tests + by
    cold-start optimisations elsewhere).
    """

    def test_lazy_construction_does_not_load_model(self):
        """
        FaceEncoder(lazy=True) must NOT load the ArcFace model. We
        check this by inspecting the private _app attribute — it
        stays None until load_model() is called.
        """
        encoder = FaceEncoder(lazy=True)
        # _app is the InsightFace handle. None = not loaded.
        self.assertIsNone(encoder._app,
                          "lazy=True should defer model loading")


if __name__ == "__main__":
    unittest.main()
