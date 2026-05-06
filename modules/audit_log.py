"""
Module: Audit Log (audit_log.py)
================================
Append-only event log + failed-attempt capture.

The audit log lives in two SQLite tables (created by Database._create_schema):
    - events            : every match/lock/unlock the watcher sees
    - failed_attempts   : every unauthorised face capture (with encrypted JPEG)

Failed-attempt images are saved to data/failed_attempts/<uuid>.jpg.enc as
Fernet-encrypted blobs (same key as the embeddings DB). On startup the
purge_expired() helper deletes any record older than the retention window.

Privacy / GDPR mapping:
    - Authorised users  → only embeddings (Art. 5(1)(c) data minimization)
    - Failed attempts   → image+embedding stored as a SECURITY LOG (not as
                          biometric processing). Justified under
                          Art. 6(1)(f) — legitimate interest in incident
                          review. Auto-deleted after the configured TTL.
"""

import os
import uuid
import sqlite3
import logging
import json
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np

logger = logging.getLogger(__name__)

# Default location for encrypted JPEG blobs (relative to project root).
FAILED_DIR = os.path.join("data", "failed_attempts")

# Retention period for failed attempts (per design decision: 30 days).
DEFAULT_RETENTION_DAYS = 30


# ──────────────────────────────────────────────────────────────────────── #
#  Event types                                                              #
# ──────────────────────────────────────────────────────────────────────── #

EVENT_MATCH            = "match"             # face matched a known user
EVENT_NO_MATCH         = "no_match"          # face seen but didn't match anyone
EVENT_LOCK_ABSENCE     = "lock_absence"      # locked: owner was absent too long
EVENT_LOCK_STRANGER    = "lock_stranger"     # locked: stranger detected
EVENT_UNLOCK_DETECTED  = "unlock_detected"   # Windows session unlock observed
EVENT_DASHBOARD_LOGIN  = "dashboard_login"   # admin logged into dashboard
EVENT_DASHBOARD_DENIED = "dashboard_denied"  # dashboard login rejected


# ──────────────────────────────────────────────────────────────────────── #
#  AuditLog class                                                           #
# ──────────────────────────────────────────────────────────────────────── #

class AuditLog:
    """
    Owns audit-log writes and reads. Constructed from a Database object so
    it shares the SQLite connection and the CryptoEngine.
    """

    def __init__(self, database, failed_dir: str = FAILED_DIR,
                 retention_days: int = DEFAULT_RETENTION_DAYS):
        self.db = database
        self.failed_dir = failed_dir
        self.retention_days = retention_days
        os.makedirs(self.failed_dir, exist_ok=True)

    # ── Event log writes ──────────────────────────────────────────────── #

    def record_event(self, event_type: str, user_id: str = None,
                     similarity: float = None, details=None) -> None:
        """
        Append a row to the events table.

        Args:
            event_type : one of EVENT_* constants
            user_id    : owner ID for match events, attempted user for failures
            similarity : cosine score, if applicable
            details    : free-form dict (will be JSON-encoded) or string
        """
        ts = datetime.now(timezone.utc).isoformat()
        if isinstance(details, dict):
            details = json.dumps(details)
        self.db.conn.execute(
            "INSERT INTO events (timestamp, event_type, user_id, similarity, details) "
            "VALUES (?, ?, ?, ?, ?)",
            (ts, event_type, user_id, similarity, details),
        )
        self.db.conn.commit()
        logger.debug(f"Event recorded: {event_type} user={user_id} sim={similarity}")

    # ── Failed-attempt capture ────────────────────────────────────────── #

    def record_failed_attempt(self, frame: np.ndarray, reason: str,
                              best_match: str = None,
                              best_score: float = None) -> str:
        """
        Save a failed-attempt frame to disk (Fernet-encrypted) and record
        a row in failed_attempts.

        Returns the relative image path (or "" if image saving failed).
        """
        ts = datetime.now(timezone.utc).isoformat()
        rel_path = ""

        if frame is not None:
            try:
                ok, jpeg_bytes = cv2.imencode(".jpg", frame,
                                              [cv2.IMWRITE_JPEG_QUALITY, 85])
                if ok:
                    encrypted = self.db.crypto.encrypt_bytes(jpeg_bytes.tobytes())
                    fname = f"{uuid.uuid4().hex}.jpg.enc"
                    full_path = os.path.join(self.failed_dir, fname)
                    with open(full_path, "wb") as f:
                        f.write(encrypted)
                    rel_path = os.path.join(self.failed_dir, fname).replace("\\", "/")
                else:
                    logger.warning("cv2.imencode failed; failed-attempt image not saved.")
            except Exception as e:
                logger.exception(f"Could not save failed-attempt image: {e}")

        self.db.conn.execute(
            "INSERT INTO failed_attempts "
            "(timestamp, image_path, best_match_user, best_score, reason) "
            "VALUES (?, ?, ?, ?, ?)",
            (ts, rel_path or None, best_match, best_score, reason),
        )
        self.db.conn.commit()

        logger.info(
            f"Failed attempt recorded: reason={reason} best_match={best_match} "
            f"score={best_score} img={rel_path or 'NONE'}"
        )
        return rel_path

    # ── Reads (used by the dashboard) ────────────────────────────────── #

    def recent_events(self, limit: int = 200, event_type: str = None) -> list:
        """Return the most recent events, optionally filtered by type."""
        if event_type:
            rows = self.db.conn.execute(
                "SELECT id, timestamp, event_type, user_id, similarity, details "
                "FROM events WHERE event_type = ? "
                "ORDER BY id DESC LIMIT ?",
                (event_type, limit),
            ).fetchall()
        else:
            rows = self.db.conn.execute(
                "SELECT id, timestamp, event_type, user_id, similarity, details "
                "FROM events ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            dict(id=r[0], timestamp=r[1], event_type=r[2],
                 user_id=r[3], similarity=r[4], details=r[5])
            for r in rows
        ]

    def recent_failed_attempts(self, limit: int = 100) -> list:
        rows = self.db.conn.execute(
            "SELECT id, timestamp, image_path, best_match_user, best_score, reason "
            "FROM failed_attempts ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            dict(id=r[0], timestamp=r[1], image_path=r[2],
                 best_match_user=r[3], best_score=r[4], reason=r[5])
            for r in rows
        ]

    def get_failed_attempt_image(self, attempt_id: int) -> bytes:
        """
        Decrypt and return the JPEG bytes for one failed-attempt record.
        Returns None if missing or undecryptable.
        """
        row = self.db.conn.execute(
            "SELECT image_path FROM failed_attempts WHERE id = ?",
            (attempt_id,),
        ).fetchone()
        if not row or not row[0]:
            return None
        try:
            with open(row[0], "rb") as f:
                return self.db.crypto.decrypt_bytes(f.read())
        except FileNotFoundError:
            logger.warning(f"Failed attempt {attempt_id}: image file missing.")
            return None
        except Exception as e:
            logger.exception(f"Could not decrypt failed-attempt image: {e}")
            return None

    # ── Retention / housekeeping ──────────────────────────────────────── #

    def purge_expired(self) -> int:
        """
        Delete failed-attempt rows + JPEG files older than retention_days.
        Returns the number of records purged. Run at startup.
        """
        cutoff = (datetime.now(timezone.utc) -
                  timedelta(days=self.retention_days)).isoformat()
        rows = self.db.conn.execute(
            "SELECT id, image_path FROM failed_attempts WHERE timestamp < ?",
            (cutoff,),
        ).fetchall()
        deleted = 0
        for row_id, path in rows:
            if path and os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
            self.db.conn.execute(
                "DELETE FROM failed_attempts WHERE id = ?", (row_id,))
            deleted += 1
        self.db.conn.commit()
        if deleted:
            logger.info(f"Purged {deleted} failed attempt(s) older than "
                        f"{self.retention_days} days.")
        return deleted

    # ── Stats (for dashboard summary) ─────────────────────────────────── #

    def stats(self, hours: int = 24) -> dict:
        """Return counts of each event type in the last N hours."""
        cutoff = (datetime.now(timezone.utc) -
                  timedelta(hours=hours)).isoformat()
        rows = self.db.conn.execute(
            "SELECT event_type, COUNT(*) FROM events "
            "WHERE timestamp > ? GROUP BY event_type",
            (cutoff,),
        ).fetchall()
        out = {r[0]: r[1] for r in rows}

        # Also add failed-attempts count
        cur = self.db.conn.execute(
            "SELECT COUNT(*) FROM failed_attempts WHERE timestamp > ?",
            (cutoff,),
        ).fetchone()
        out["failed_attempts"] = cur[0] if cur else 0
        return out
