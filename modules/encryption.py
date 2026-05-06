"""
Module: Encryption (encryption.py)
==================================
Cryptographic operations for FaceLock.

    - Fernet (AES-128-CBC + HMAC-SHA256 authentication)
    - PBKDF2-HMAC-SHA256, 480 000 iterations (OWASP 2023)
    - Master password is NEVER stored. Only a 128-bit random salt persists.

Compliance:
    - GDPR Art. 32 (security of processing) → embeddings encrypted at rest.
    - ISO 27001 A.10.1 (cryptographic controls) → audited primitives.
    - ISO 27018 → no cloud transmission; all crypto is local.
"""

import os
import base64
import logging
import pickle
import numpy as np

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

logger = logging.getLogger(__name__)

# OWASP 2023 minimum recommended iterations for PBKDF2-SHA256. Higher
# values make brute-force attacks slower at the cost of slightly slower
# password verification (~300 ms on a typical laptop, which is fine
# because we only verify once per process start).
_KDF_ITERATIONS = 480_000

# 16 bytes = 128 bits of salt entropy. More than enough to make
# rainbow tables infeasible — every database has its own salt, so an
# attacker would have to PBKDF2-derive every password guess from
# scratch for each target.
_SALT_LENGTH = 16


class CryptoEngine:
    def __init__(self, fernet: Fernet, salt: bytes):
        # Construct via the from_password() classmethod, never directly.
        # This keeps the construction story consistent: salt must be
        # supplied / generated, then the engine is built around it.
        self._fernet = fernet
        self._salt = salt

    @staticmethod
    def generate_salt() -> bytes:
        """
        Produce a fresh 16-byte cryptographic salt from the OS RNG.

        os.urandom is the cross-platform secure RNG — on Linux it
        reads /dev/urandom, on Windows it calls BCryptGenRandom.
        """
        return os.urandom(_SALT_LENGTH)

    @classmethod
    def from_password(cls, password: str, salt: bytes) -> "CryptoEngine":
        """
        Derive an encryption key from a password and salt, then return
        a ready-to-use CryptoEngine.

        Algorithm:
            raw_key = PBKDF2-HMAC-SHA256(password, salt, 480 000 rounds, 32 B)
            fernet_key = base64.urlsafe_b64encode(raw_key)
            engine = Fernet(fernet_key)

        Why PBKDF2 and not a direct hash? Direct hashes (e.g. SHA-256
        of the password) are way too fast — an attacker with a stolen
        DB could try billions of password guesses per second. PBKDF2
        with 480k rounds slows them to a few thousand guesses per
        second per CPU core, which buys real protection.

        Args:
            password : The user's master password (plaintext, never stored).
            salt     : The per-database 16-byte salt (stored in the DB).
        """
        if not password:
            raise ValueError("Master password cannot be empty.")
        if len(salt) != _SALT_LENGTH:
            raise ValueError(f"Salt must be {_SALT_LENGTH} bytes, got {len(salt)}.")

        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,                    # 32 bytes = 256-bit key material
            salt=salt,
            iterations=_KDF_ITERATIONS,
        )
        raw_key = kdf.derive(password.encode("utf-8"))

        # Fernet keys must be base64 url-safe. The library is opinionated
        # about that — passing raw bytes raises ValueError.
        fernet_key = base64.urlsafe_b64encode(raw_key)
        return cls(Fernet(fernet_key), salt)

    @property
    def salt(self) -> bytes:
        """Read-only access to the salt — useful for diagnostics."""
        return self._salt

    def encrypt_embedding(self, embedding: np.ndarray) -> bytes:
        """
        Serialise a numpy embedding with pickle, then encrypt with
        Fernet (AES-128-CBC + HMAC-SHA256 authentication).

        Pickle is fine here because:
          - We only ever load pickles we wrote ourselves.
          - The pickle is wrapped inside Fernet, so an attacker can't
            inject a malicious pickle without first breaking AES.

        Returns:
            A bytes blob (Fernet token) ready to write to SQLite.
        """
        plaintext = pickle.dumps(embedding, protocol=pickle.HIGHEST_PROTOCOL)
        return self._fernet.encrypt(plaintext)

    def decrypt_embedding(self, ciphertext: bytes) -> np.ndarray:
        """
        Inverse of encrypt_embedding: Fernet-decrypt, then unpickle.

        Raises:
            InvalidToken if the ciphertext was tampered with or the
            password is wrong (which Fernet detects via its HMAC tag —
            it won't return garbage plaintext, it raises).
        """
        try:
            plaintext = self._fernet.decrypt(ciphertext)
        except InvalidToken:
            logger.error("Decryption failed — wrong password or corrupted data.")
            raise
        return pickle.loads(plaintext)

    def verify_password(self, sample_ciphertext: bytes) -> bool:
        """
        Try to decrypt a known-format ciphertext (the password
        verifier blob stored at DB creation). If decryption succeeds,
        the password is correct; if it raises InvalidToken, it isn't.

        We use this instead of comparing password hashes, because
        Fernet decryption already does the right thing: it includes
        an HMAC step that fails atomically on bad keys. No need to
        roll our own comparison.
        """
        try:
            self._fernet.decrypt(sample_ciphertext)
            return True
        except InvalidToken:
            return False

    # ── Generic byte helpers (used for failed-attempt JPEGs) ──────────── #

    def encrypt_bytes(self, data: bytes) -> bytes:
        """
        Encrypt arbitrary bytes (e.g. a JPEG file from a failed
        recognition attempt). Used by the audit log so that even
        the snapshot images are protected at rest.
        """
        return self._fernet.encrypt(data)

    def decrypt_bytes(self, ciphertext: bytes) -> bytes:
        """
        Decrypt arbitrary bytes. Raises InvalidToken on bad password
        or tampered data — same contract as decrypt_embedding.
        """
        return self._fernet.decrypt(ciphertext)
