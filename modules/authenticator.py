"""
Module 4: Identity Management (authenticator.py / face_authenticator.py)
========================================================================

Spec methods (Section 4.2 of PROJECT SPECIFICATIONS N°3):
    - enroll_user(user_id, embeddings)   : Add new user
    - authenticate(embedding)            : Return user_id if match
    - delete_user(user_id)               : Remove from database
    - set_threshold(threshold)           : Adjust sensitivity

This module is the bridge between the encoder (which produces vectors)
and the database (which stores them encrypted). It contains the actual
"who is this person?" decision logic.
"""

import numpy as np
import logging

from modules.database import Database
from modules.face_encoder import FaceEncoder

logger = logging.getLogger(__name__)

# Cosine-similarity cutoff for ArcFace 512-D embeddings.
# 0.40 sits in the sweet spot between FAR (false acceptance) and FRR
# (false rejection) for office lighting. Tunable per-instance via
# set_threshold().
DEFAULT_THRESHOLD = 0.40


class FaceAuthenticator:
    """
    The class name in the spec (Section 4.2) is `FaceAuthenticator`.
    Section 8.1 imports it as `authenticator` from `modules/authenticator.py`.
    We expose both names for compatibility — see `Authenticator` alias below.
    """

    def __init__(self, db: Database, threshold: float = DEFAULT_THRESHOLD):
        """
        Bind the authenticator to an open database.

        Args:
            db        : An OPEN Database instance — caller has already
                        provided the master password and survived the
                        password-verification step. We do NOT manage
                        the password here; this class assumes the DB
                        is decrypt-ready.
            threshold : Cosine-similarity cutoff for a positive match.
        """
        self.db = db
        self._threshold = threshold

    # ── Spec API ───────────────────────────────────────────────────────── #

    def enroll_user(self, user_id: str, embeddings) -> bool:
        """
        Register a new user (or overwrite an existing one) by averaging
        a list of embedding samples into one robust profile vector.

        Why average? A single frame can have noise — bad expression,
        slight blur, weird lighting. The mean of N samples sits closer
        to the user's "true" embedding centroid and improves match
        quality at authentication time.

        After averaging, we re-normalise to unit length so the stored
        vector is directly comparable via cosine similarity.

        Args:
            user_id    : The string identifier for this profile (also
                         used as the AD username for login).
            embeddings : List of numpy vectors captured over several
                         frames during enrolment.

        Returns:
            True on success, False if no embeddings were supplied.
        """
        if not embeddings:
            logger.warning("enroll_user: no embeddings provided.")
            return False

        # Element-wise mean across all sample vectors.
        mean_emb = np.mean(embeddings, axis=0)
        # Re-normalise — the mean of unit vectors is generally NOT
        # unit-length, so we divide by its norm. Cosine similarity
        # only behaves nicely on unit vectors.
        n = np.linalg.norm(mean_emb)
        if n > 0:
            mean_emb = mean_emb / n
        # Store encrypted (the database handles encryption transparently).
        self.db.store_embedding(user_id, mean_emb, sample_count=len(embeddings))
        logger.info(f"enroll_user: '{user_id}' enrolled with {len(embeddings)} samples.")
        return True

    def authenticate(self, embedding: np.ndarray):
        """
        Identify a face by comparing its embedding against every stored
        profile.

        Algorithm (1-vs-N matching):
          1. Pull all stored profiles (decrypted) from the DB.
          2. Compute cosine similarity to each one.
          3. Pick the highest score.
          4. If that score ≥ threshold, return the corresponding user_id.
          5. Otherwise return None (= unknown / stranger).

        Args:
            embedding : The 512-D embedding from a freshly captured frame.

        Returns:
            (user_id, similarity) — the matched user_id is None when no
            profile clears the threshold, but `similarity` always
            reflects the best score we saw, which is useful for logging
            and for the debug overlay.
        """
        profiles = self.db.get_embeddings()         # all users, decrypted
        if not profiles:
            # No one is enrolled yet. Treat as "unknown".
            return None, 0.0

        if embedding is None:
            return None, 0.0

        # Linear scan over all profiles. With < 1 000 users this is
        # well under 1 ms per call (NumPy dot products are fast). For
        # bigger user bases you'd switch to FAISS or an inverted index.
        best_id, best_score = None, -1.0
        for uid, stored in profiles.items():
            score = FaceEncoder.compare_embeddings(embedding, stored)
            if score > best_score:
                best_score = score
                best_id = uid

        if best_score >= self._threshold:
            logger.info(f"authenticate: matched '{best_id}' (sim={best_score:.3f}).")
            return best_id, best_score

        logger.debug(f"authenticate: no match (best={best_score:.3f}).")
        return None, best_score

    def delete_user(self, user_id: str) -> bool:
        """
        Remove a user from the database — implements GDPR Art. 17,
        Right to Erasure.

        We delegate to Database.delete_user, which removes the row
        atomically. Once deleted, the encrypted embedding is gone for
        good (we never keep backups).

        Returns:
            True if a row was deleted, False if the user didn't exist.
        """
        return self.db.delete_user(user_id)

    def set_threshold(self, threshold: float) -> None:
        """
        Adjust how strict matching is.

        Higher threshold = stricter matching (fewer false acceptances,
        but may reject the legitimate user under bad lighting).
        Lower threshold = more lenient (recognises the owner more
        easily, but stranger faces have a higher chance of slipping
        through).

        Args:
            threshold : Float in [0.0, 1.0]. Anything outside is
                        rejected with ValueError so misconfiguration
                        fails loud.
        """
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("threshold must be in [0.0, 1.0]")
        self._threshold = float(threshold)
        logger.info(f"set_threshold: now {self._threshold:.3f}.")

    @property
    def threshold(self) -> float:
        """Read-only access to the current threshold."""
        return self._threshold

    # ── Convenience ────────────────────────────────────────────────────── #

    def list_users(self):
        """
        Return the list of enrolled user_ids. Used by the watcher to
        confirm at least one profile exists before starting, and by
        the dashboard to populate the user list view.
        """
        return self.db.list_users()

    # ── Backward-compatible aliases ───────────────────────────────────── #

    def enroll(self, user_id, embeddings):
        """Old name — kept for any legacy script still using enroll()."""
        return self.enroll_user(user_id, embeddings)

    def identify(self, embedding):
        """Old name — kept for any legacy script still using identify()."""
        return self.authenticate(embedding)


# Alias so the class is importable under both names mentioned in the spec.
Authenticator = FaceAuthenticator
