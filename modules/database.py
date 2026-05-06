"""
Module 6: Database Management (database.py)
===========================================

Spec methods (Section 4.2 of PROJECT SPECIFICATIONS N°3):
    - create_tables()                        : Initialize schema
    - store_embedding(user_id, embedding)    : Save to DB
    - get_embeddings(user_id)                : Retrieve embeddings
    - delete_user(user_id)                   : Remove user
    - encrypt_database()                     : Apply encryption

Section 7.3 of the spec also literally specifies the secure-storage pattern:

    class SecureDatabase:
        def __init__(self, key):
            self.cipher = Fernet(key)
        def store_embedding(self, user_id, embedding):
            encrypted = self.cipher.encrypt(pickle.dumps(embedding))
        def retrieve_embedding(self, user_id):
            encrypted = ...
            return pickle.loads(self.cipher.decrypt(encrypted))

We implement that exact pattern below, plus the standard public API.
"""

import os
import sqlite3
import logging
from datetime import datetime, timezone

import numpy as np

from .encryption import CryptoEngine

logger = logging.getLogger(__name__)

DEFAULT_PATH = "data/facelock.db"

# A constant plaintext we encrypt with the master password and store
# in the metadata table. On re-open, we try to decrypt it; if that
# succeeds, the password is correct. This avoids storing the password
# itself anywhere on disk.
_VERIFIER_PLAINTEXT = b"FACELOCK_PASSWORD_VERIFIER_v1"


class Database:
    def __init__(self, conn: sqlite3.Connection, engine: CryptoEngine, path: str):
        # We never call __init__ directly from outside the module —
        # always use the open() class method, which handles the
        # password-verification dance.
        self._conn = conn
        self._engine = engine
        self.path = path

    @classmethod
    def open(cls, password: str, path: str = DEFAULT_PATH) -> "Database":
        """
        Open or create the encrypted FaceLock database.

        Two modes:
          - Brand-new file (no salt/verifier present): we generate a
            random salt, derive a key from the password, and persist
            both the salt and an encrypted verifier blob.
          - Existing file: we read the stored salt, re-derive the key,
            and decrypt the verifier to confirm the password is right.
            Wrong password → ValueError, so the caller can show a
            friendly error.

        Args:
            password : Master password — never stored, only used to
                       derive the encryption key via PBKDF2.
            path     : Path to the .db file.

        Returns:
            An open Database ready for use.
        """
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)

        conn = sqlite3.connect(path, check_same_thread=False)
        cls._create_schema(conn)

        # Check whether crypto metadata (salt + verifier) is already
        # present. This is more reliable than "does the file exist?"
        # because a previous half-completed run can leave an empty
        # file behind — we handle that case as if it were a fresh DB.
        rows = dict(conn.execute("SELECT key, value FROM metadata").fetchall())
        has_crypto = ("salt" in rows) and ("verifier" in rows)

        try:
            if not has_crypto:
                # First-run path: bootstrap the crypto material.
                engine = cls._initialise_crypto(conn, password)
                logger.info(f"Initialised encrypted database at {path}")
            else:
                # Re-open path: verify the password against the stored verifier.
                engine = cls._verify_crypto(conn, password)
                logger.info(f"Opened encrypted database at {path}")
        except Exception:
            conn.close()
            raise

        return cls(conn, engine, path)

    # ── Spec API ───────────────────────────────────────────────────────── #

    def create_tables(self) -> None:
        """
        Initialise the database schema if needed. Idempotent — running
        it on a populated DB is a no-op (every CREATE statement uses
        IF NOT EXISTS).
        """
        self._create_schema(self._conn)

    def store_embedding(self, user_id: str, embedding: np.ndarray,
                        sample_count: int = 1) -> None:
        """
        Save (or overwrite) a user's embedding in the database.

        The embedding is encrypted at write time using Fernet — there
        is no path in this code that writes a plaintext embedding to
        disk. This implements GDPR Art. 5(1)(f) (integrity &
        confidentiality) and matches the SecureDatabase pattern in
        Section 7.3 of the spec.

        Args:
            user_id      : Profile identifier string.
            embedding    : The 512-D vector to store.
            sample_count : How many frames the embedding was averaged
                           from — useful diagnostics / audit info.
        """
        # Encrypt the pickled numpy array. The result is base64
        # url-safe text starting with "gAAAAA..." (Fernet v1 token).
        blob = self._engine.encrypt_embedding(embedding)
        now = datetime.now(timezone.utc).isoformat()

        # UPSERT semantics — if the user already exists, we overwrite
        # their embedding (re-enrolment use case). created_at is set
        # to "now" only on first insert; updated_at is always "now".
        self._conn.execute(
            """
            INSERT INTO profiles (user_id, encrypted_embedding, sample_count,
                                  created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                encrypted_embedding = excluded.encrypted_embedding,
                sample_count        = excluded.sample_count,
                updated_at          = excluded.updated_at
            """,
            (user_id, blob, sample_count, now, now),
        )
        self._conn.commit()
        logger.info(f"Embedding stored (encrypted) for user '{user_id}'.")

    def get_embeddings(self, user_id: str = None):
        """
        Retrieve embedding(s) from the database, decrypted on the way out.

        Two modes:
          - user_id supplied → return one embedding, or None if the
            user doesn't exist.
          - user_id omitted  → return a dict {user_id: embedding} for
            every enrolled user. This is what the watcher uses to
            compare a fresh embedding against all profiles in one call.

        Args:
            user_id : if given, return one embedding (or None if missing).
                      If None, return a dict of all users.
        """
        if user_id is not None:
            row = self._conn.execute(
                "SELECT encrypted_embedding FROM profiles WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if row is None:
                return None
            try:
                return self._engine.decrypt_embedding(row[0])
            except Exception:
                # Could happen if a row was tampered with externally
                # or if the master password somehow changed mid-run.
                # Treat as "user has no usable profile" rather than
                # crashing the whole watcher.
                logger.warning(f"Could not decrypt profile '{user_id}'.")
                return None

        rows = self._conn.execute(
            "SELECT user_id, encrypted_embedding FROM profiles"
        ).fetchall()
        out = {}
        for uid, blob in rows:
            try:
                out[uid] = self._engine.decrypt_embedding(blob)
            except Exception:
                logger.warning(f"Could not decrypt profile '{uid}'. Skipped.")
        return out

    def delete_user(self, user_id: str) -> bool:
        """
        Remove a user's profile from the database.

        Implements GDPR Art. 17 — Right to Erasure. Once this returns
        True, the encrypted blob is gone from the SQLite file. The DB
        is auto-vacuumed by SQLite, so the bytes are eventually freed.

        Returns:
            True if a row was deleted, False if no such user existed.
        """
        cur = self._conn.execute(
            "DELETE FROM profiles WHERE user_id = ?", (user_id,)
        )
        self._conn.commit()
        if cur.rowcount > 0:
            logger.info(f"User '{user_id}' deleted (right to erasure).")
            return True
        return False

    def encrypt_database(self) -> bool:
        """
        Verify that every embedding currently in the DB is encrypted.

        In our design every embedding is encrypted at write time —
        plain-text storage isn't possible — so this method serves as
        an integrity check rather than an "encrypt now" operation. It
        walks every row and confirms the blob looks like a Fernet
        v1 token (starts with "gAAAAA").

        Returns:
            True if every row passes the check, False if any row is
            in an unexpected format (would indicate tampering or a
            bug).
        """
        rows = self._conn.execute(
            "SELECT user_id, encrypted_embedding FROM profiles"
        ).fetchall()
        ok = True
        for uid, blob in rows:
            # Fernet v1 tokens are base64-urlsafe-encoded and start
            # with the byte 0x80 (version 1), which after base64
            # encoding always produces "gAAAAA" as the prefix.
            if not blob or not blob.startswith(b"gAAAAA"):
                logger.error(f"Profile '{uid}' is not Fernet-encrypted!")
                ok = False
        if ok:
            logger.info(f"encrypt_database: all {len(rows)} profile(s) encrypted.")
        return ok

    # ── Convenience ────────────────────────────────────────────────────── #

    def list_users(self) -> list:
        """
        Return all enrolled user_ids, alphabetically sorted. Used by
        the watcher to confirm at least one profile exists at startup.
        """
        rows = self._conn.execute(
            "SELECT user_id FROM profiles ORDER BY user_id"
        ).fetchall()
        return [r[0] for r in rows]

    def close(self) -> None:
        """
        Close the underlying SQLite connection. Always call this on
        shutdown so SQLite flushes its WAL and releases file locks.
        """
        self._conn.close()

    # ── Accessors for audit_log and dashboard ─────────────────────────── #

    @property
    def conn(self) -> sqlite3.Connection:
        """
        Raw SQLite connection — only the audit_log and dashboard
        modules use this. The rest of the code goes through the
        spec API above.
        """
        return self._conn

    @property
    def crypto(self):
        """
        The CryptoEngine bound to this database. Used by the audit
        log to encrypt JPEG snapshots of failed-attempt frames.
        """
        return self._engine

    # ── Backward-compatible aliases ───────────────────────────────────── #

    def save_profile(self, user_id, embedding, sample_count=1):
        """Old name kept for compatibility."""
        return self.store_embedding(user_id, embedding, sample_count)

    def get_all(self):
        """Old name kept for compatibility."""
        return self.get_embeddings()

    def delete(self, user_id):
        """Old name kept for compatibility."""
        return self.delete_user(user_id)

    # ── Schema & crypto bootstrap ─────────────────────────────────────── #

    @staticmethod
    def _create_schema(conn: sqlite3.Connection):
        """
        Create all tables/indexes if they don't exist yet. Called both
        at first-run time and at every open() — being idempotent makes
        the schema upgrade path trivial.
        """
        conn.executescript(
            """
            -- The actual user enrolment data: one row per profile.
            CREATE TABLE IF NOT EXISTS profiles (
                user_id              TEXT PRIMARY KEY,
                encrypted_embedding  BLOB NOT NULL,
                sample_count         INTEGER NOT NULL DEFAULT 1,
                created_at           TEXT NOT NULL,
                updated_at           TEXT NOT NULL
            );

            -- Per-database crypto state: salt and verifier blob. Two rows
            -- only ('salt' and 'verifier'), plus future extensions.
            CREATE TABLE IF NOT EXISTS metadata (
                key   TEXT PRIMARY KEY,
                value BLOB NOT NULL
            );

            -- Append-only audit log of every interesting event.
            -- event_type ∈ {match, no_match, lock_absence, lock_stranger,
            --              unlock_detected, dashboard_login, dashboard_denied}
            CREATE TABLE IF NOT EXISTS events (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp   TEXT    NOT NULL,
                event_type  TEXT    NOT NULL,
                user_id     TEXT,
                similarity  REAL,
                details     TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_events_ts ON events(timestamp);
            CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type);

            -- Failed face-recognition attempts, with optional reference
            -- to an encrypted JPEG of the offending frame.
            -- image_path is RELATIVE to the FaceLock root; the file at that
            -- path is Fernet-encrypted (see CryptoEngine.encrypt_bytes).
            CREATE TABLE IF NOT EXISTS failed_attempts (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp         TEXT    NOT NULL,
                image_path        TEXT,
                best_match_user   TEXT,
                best_score        REAL,
                reason            TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_failed_ts ON failed_attempts(timestamp);
            """
        )
        conn.commit()

    @staticmethod
    def _initialise_crypto(conn: sqlite3.Connection, password: str) -> CryptoEngine:
        """
        First-time crypto bootstrap. Generates a random salt, derives
        the key from password+salt via PBKDF2, encrypts a constant
        verifier string, and stores both pieces in the metadata table.
        On re-open we use the stored salt and verify the password
        against the stored verifier.
        """
        salt = CryptoEngine.generate_salt()
        engine = CryptoEngine.from_password(password, salt)
        # _fernet is the underlying primitive — accessing it via the
        # underscore is fine here because Database and CryptoEngine
        # are designed as a tight pair.
        verifier_ct = engine._fernet.encrypt(_VERIFIER_PLAINTEXT)

        conn.execute("INSERT INTO metadata (key, value) VALUES (?, ?)", ("salt", salt))
        conn.execute(
            "INSERT INTO metadata (key, value) VALUES (?, ?)",
            ("verifier", verifier_ct),
        )
        conn.commit()
        return engine

    @staticmethod
    def _verify_crypto(conn: sqlite3.Connection, password: str) -> CryptoEngine:
        """
        Re-open path: check the supplied password against the stored
        verifier. Wrong password → ValueError so the caller can show
        a clean error message instead of a stack trace from somewhere
        deep in the encrypt/decrypt path.
        """
        rows = dict(conn.execute("SELECT key, value FROM metadata").fetchall())
        if "salt" not in rows or "verifier" not in rows:
            raise RuntimeError(
                "Database appears to be corrupted (missing salt or verifier)."
            )
        engine = CryptoEngine.from_password(password, rows["salt"])
        if not engine.verify_password(rows["verifier"]):
            raise ValueError("Wrong master password.")
        return engine
