"""
tests/test_authentication.py
============================

End-to-end tests covering the spec's authentication test cases.

Spec test cases (Section 9.1):
    TC1 - Enrollment: add new user with N samples → embedding stored,
          NO raw images saved on disk.
    TC2 - Authentication success: authorized user → match returned.
    TC3 - Authentication failure: unknown user → no match.
    TC7 - Multiple users: two profiles, both recognised.
    TC8 - Database encryption: raw .db file does not contain
          plaintext embedding bytes.

We use synthetic 512-D embedding vectors instead of running the real
ArcFace model — this keeps the tests fast (under one second total)
while still exercising the full enroll → store → encrypt → decrypt →
authenticate code path.

Run with:
    python -m unittest tests.test_authentication -v
"""

import os
import tempfile
import unittest
import numpy as np

from modules.database      import Database
from modules.authenticator import FaceAuthenticator


# ─────────────────────────────────────────────────────────────────────── #
#  Helpers                                                                #
# ─────────────────────────────────────────────────────────────────────── #

def _fake_embedding(seed: int) -> np.ndarray:
    """
    Produce a deterministic L2-normalised 512-D vector for testing.

    Using a seeded RandomState means each `seed` value gives a
    different but reproducible vector — perfect for simulating
    "person A" vs "person B" embeddings without the real model.
    """
    rng = np.random.RandomState(seed)
    v = rng.randn(512).astype(np.float32)
    # L2-normalise so the vector behaves like a real ArcFace output.
    return v / np.linalg.norm(v)


def _samples_around(seed: int, n: int = 5,
                    noise_std: float = 0.02) -> list:
    """
    Generate `n` slightly-perturbed copies of the same base embedding
    — simulating multiple frames of the same person captured during
    enrolment. The small Gaussian noise keeps them close on the unit
    sphere (cosine similarity ≈ 0.99).
    """
    base = _fake_embedding(seed)
    rng = np.random.RandomState(seed + 1)
    out = []
    for _ in range(n):
        v = base + noise_std * rng.randn(512).astype(np.float32)
        v /= np.linalg.norm(v)
        out.append(v)
    return out


# ─────────────────────────────────────────────────────────────────────── #
#  TC1 – Enrolment                                                        #
# ─────────────────────────────────────────────────────────────────────── #

class TestEnrollment(unittest.TestCase):
    """
    TC1: "Add new user with 5 frames → embedding stored, no images saved".

    We verify two things:
      1. After enrolment, the user appears in list_users().
      2. There are no JPEG/PNG files anywhere in the test data dir.
    """

    def setUp(self):
        # Each test gets a fresh temp directory so they can't see
        # each other's databases. The directory is auto-cleaned by
        # tearDown.
        self.tmpdir = tempfile.mkdtemp(prefix="facelock_test_")
        self.db_path = os.path.join(self.tmpdir, "test.db")
        self.db = Database.open("testpw-12345", path=self.db_path)
        self.auth = FaceAuthenticator(self.db)

    def tearDown(self):
        try:
            self.db.close()
        except Exception:
            pass
        # Remove the whole temp dir.
        for root, dirs, files in os.walk(self.tmpdir, topdown=False):
            for n in files:
                os.remove(os.path.join(root, n))
            for n in dirs:
                os.rmdir(os.path.join(root, n))
        os.rmdir(self.tmpdir)

    def test_tc1_enrollment_stores_embedding(self):
        """User must appear in the profile list after enrolment."""
        samples = _samples_around(seed=100, n=5)
        ok = self.auth.enroll_user("alice", samples)
        self.assertTrue(ok)
        self.assertIn("alice", self.auth.list_users())

    def test_tc1_no_images_saved(self):
        """
        Privacy requirement: no JPEG / PNG / BMP files anywhere in
        the data directory after enrolment. Only the .db file is
        allowed.
        """
        samples = _samples_around(seed=101, n=5)
        self.auth.enroll_user("bob", samples)

        for root, _, files in os.walk(self.tmpdir):
            for fname in files:
                lower = fname.lower()
                self.assertFalse(
                    lower.endswith((".jpg", ".jpeg", ".png", ".bmp")),
                    f"Unexpected image file written: {os.path.join(root, fname)}"
                )


# ─────────────────────────────────────────────────────────────────────── #
#  TC2 / TC3 – Authentication success / failure                           #
# ─────────────────────────────────────────────────────────────────────── #

class TestAuthentication(unittest.TestCase):
    """
    TC2: authorized user → session unlocks (i.e. authenticate returns
         the user id).
    TC3: unknown user → session remains locked (authenticate returns
         None).
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="facelock_test_")
        self.db_path = os.path.join(self.tmpdir, "test.db")
        self.db = Database.open("testpw-12345", path=self.db_path)
        self.auth = FaceAuthenticator(self.db, threshold=0.40)
        # Pre-enrol Alice with seed 200.
        self.auth.enroll_user("alice", _samples_around(seed=200, n=5))

    def tearDown(self):
        self.db.close()
        for root, dirs, files in os.walk(self.tmpdir, topdown=False):
            for n in files:
                os.remove(os.path.join(root, n))
            for n in dirs:
                os.rmdir(os.path.join(root, n))
        os.rmdir(self.tmpdir)

    def test_tc2_authentication_success(self):
        """
        A new sample drawn from the same 'person' as enrolment (same
        seed, fresh noise) must match.
        """
        # Same base seed as enrolment, slightly different noise.
        probe = _samples_around(seed=200, n=1, noise_std=0.03)[0]
        user_id, sim = self.auth.authenticate(probe)
        self.assertEqual(user_id, "alice",
                         f"Expected match 'alice', got {user_id} (sim={sim:.3f})")
        # Sanity: the score should be high.
        self.assertGreater(sim, 0.40)


# Module-level functions matching the names referenced in README.md
# ("test_tc3_authentication_failure", "test_tc7_multiple_users", etc.)
# These wrap the unittest-style classes above so the spec mapping
# stays exactly as documented.

class TestAuthFailureAndMulti(unittest.TestCase):
    """TC3 + TC7 — kept in their own class so the table in README maps."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="facelock_test_")
        self.db_path = os.path.join(self.tmpdir, "test.db")
        self.db = Database.open("testpw-12345", path=self.db_path)
        self.auth = FaceAuthenticator(self.db, threshold=0.40)

    def tearDown(self):
        self.db.close()
        for root, dirs, files in os.walk(self.tmpdir, topdown=False):
            for n in files:
                os.remove(os.path.join(root, n))
            for n in dirs:
                os.rmdir(os.path.join(root, n))
        os.rmdir(self.tmpdir)

    def test_tc3_authentication_failure(self):
        """
        TC3: a probe from a totally different 'person' (different seed)
        must NOT match the enrolled user.
        """
        # Enrol Alice (seed 300).
        self.auth.enroll_user("alice", _samples_around(seed=300, n=5))
        # Probe with a very different person (seed 999).
        probe = _fake_embedding(seed=999)
        user_id, sim = self.auth.authenticate(probe)
        self.assertIsNone(
            user_id,
            f"Stranger should not match (got '{user_id}' sim={sim:.3f})"
        )

    def test_tc7_multiple_users(self):
        """
        TC7: enrol two users; each one's probe must match itself,
        not the other.
        """
        self.auth.enroll_user("alice", _samples_around(seed=400, n=5))
        self.auth.enroll_user("bob",   _samples_around(seed=500, n=5))

        # Alice probe → must match Alice.
        alice_probe = _samples_around(seed=400, n=1, noise_std=0.03)[0]
        uid, sim = self.auth.authenticate(alice_probe)
        self.assertEqual(uid, "alice")

        # Bob probe → must match Bob.
        bob_probe = _samples_around(seed=500, n=1, noise_std=0.03)[0]
        uid, sim = self.auth.authenticate(bob_probe)
        self.assertEqual(uid, "bob")


# ─────────────────────────────────────────────────────────────────────── #
#  TC8 – Database encryption (no plaintext embedding bytes on disk)       #
# ─────────────────────────────────────────────────────────────────────── #

class TestDatabaseEncryption(unittest.TestCase):
    """
    TC8: opening the .db file with a hex viewer must not reveal raw
    embedding bytes — they must be Fernet-encrypted at rest.
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="facelock_test_")
        self.db_path = os.path.join(self.tmpdir, "test.db")

    def tearDown(self):
        for root, dirs, files in os.walk(self.tmpdir, topdown=False):
            for n in files:
                os.remove(os.path.join(root, n))
            for n in dirs:
                os.rmdir(os.path.join(root, n))
        os.rmdir(self.tmpdir)

    def test_tc8_raw_db_does_not_contain_embedding_bytes(self):
        """
        Procedure:
          1. Enrol a user with a known embedding.
          2. Close the database (so the file is fully flushed).
          3. Read the .db file as raw bytes.
          4. Assert the embedding's raw float bytes are NOT present.

        We pick a distinctive byte pattern from the embedding to
        search for: 32 bytes from the middle of the vector. If those
        appear verbatim in the file, the embedding wasn't encrypted.
        """
        db = Database.open("testpw-XYZ-987", path=self.db_path)
        auth = FaceAuthenticator(db)

        # Use a known seed so we can reconstruct the bytes.
        embedding = _fake_embedding(seed=12345)
        auth.enroll_user("alice", [embedding])
        db.close()

        # Pick a recognisable 32-byte slice from the middle of the
        # raw embedding bytes. 32 bytes ≈ 8 float32s — random enough
        # not to collide accidentally with header bytes.
        raw_bytes = embedding.tobytes()
        needle = raw_bytes[200:232]

        with open(self.db_path, "rb") as f:
            file_bytes = f.read()

        self.assertNotIn(
            needle, file_bytes,
            "Embedding bytes appeared in the raw .db file — encryption is not working!"
        )

        # Stronger check: at least one Fernet token (starting with
        # 'gAAAAA') must be present.
        self.assertIn(
            b"gAAAAA", file_bytes,
            "Expected at least one Fernet token in the raw .db file"
        )

    def test_tc8_encrypt_database_method_returns_true(self):
        """
        The verification method on Database.encrypt_database() must
        return True for a freshly-enrolled DB (every blob is a valid
        Fernet token).
        """
        db = Database.open("pw", path=self.db_path)
        auth = FaceAuthenticator(db)
        auth.enroll_user("alice", [_fake_embedding(seed=1)])
        auth.enroll_user("bob",   [_fake_embedding(seed=2)])
        self.assertTrue(db.encrypt_database())
        db.close()


# ─────────────────────────────────────────────────────────────────────── #
#  Wrong-password protection                                              #
# ─────────────────────────────────────────────────────────────────────── #

class TestPasswordProtection(unittest.TestCase):
    """
    A wrong master password on re-open must raise ValueError.
    Not a numbered spec test case, but a critical security guarantee.
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="facelock_test_")
        self.db_path = os.path.join(self.tmpdir, "test.db")

    def tearDown(self):
        for root, dirs, files in os.walk(self.tmpdir, topdown=False):
            for n in files:
                os.remove(os.path.join(root, n))
            for n in dirs:
                os.rmdir(os.path.join(root, n))
        os.rmdir(self.tmpdir)

    def test_wrong_password_raises(self):
        # Create with one password.
        db = Database.open("correct-password", path=self.db_path)
        FaceAuthenticator(db).enroll_user("alice", [_fake_embedding(1)])
        db.close()
        # Re-open with a different password — must raise ValueError.
        with self.assertRaises(ValueError):
            Database.open("WRONG-password", path=self.db_path)


if __name__ == "__main__":
    unittest.main()
