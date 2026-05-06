"""
config.py — central configuration for FaceLock.

All tunables live here so the team can tweak behaviour without hunting
through multiple modules. Override at runtime via main.py CLI flags.
"""

import os

# ── Paths ─────────────────────────────────────────────────────────────── #
# DATA_DIR holds the encrypted SQLite database and any encrypted JPEGs of
# failed-recognition attempts. LOG_DIR holds plain-text activity logs that
# are safe to share (no biometric data — just timestamps and event types).
DATA_DIR       = "data"
LOG_DIR        = "logs"
DATABASE_PATH  = os.path.join(DATA_DIR, "facelock.db")
ACTIVITY_LOG   = os.path.join(LOG_DIR, "activity.log")

# ── Recognition ───────────────────────────────────────────────────────── #
# Cosine-similarity threshold for matching ArcFace 512-D embeddings.
#   0.50 = strict   (fewer false matches, more false rejections)
#   0.40 = balanced (default — good trade-off for office lighting)
#   0.30 = lenient  (more matches, but unrelated faces may slip through)
MATCH_THRESHOLD     = 0.40

# How many frames we capture during enrolment. We average all of them into
# a single robust embedding. More samples = more robust to small variations
# (slight head turns, blinks, expression changes), at the cost of a longer
# enrolment session.
ENROLLMENT_SAMPLES  = 10

# ── Session locking ───────────────────────────────────────────────────── #
# How many seconds the owner can be absent from the camera before we lock.
# Lower = stricter (locks faster when you walk away), higher = more forgiving
# (won't lock just because you turned to talk to a colleague).
# Updated from 8 s → 4 s for tighter security per user request.
ABSENCE_TIMEOUT_SEC = 4.0

# Grace period when an unknown face is detected before locking. We don't
# want to lock instantly on a false positive (e.g. a poster on the wall
# that briefly matches "face-shaped"). 3 s gives the detector time to
# stabilise on the face and confirm it really is a stranger.
STRANGER_GRACE_SEC  = 3.0

# Minimum time between two consecutive lock_workstation() calls. Without
# this, a brief flicker in detection could fire LockWorkStation many times
# per second. 3 s is plenty.
LOCK_COOLDOWN_SEC   = 3.0

# When True, an unrecognised face triggers a lock. When False, only owner
# absence locks the session (useful for shared workstations).
LOCK_ON_STRANGER    = True

# Run the encoder every N frames. Detection (cheap) still runs every frame
# so we don't miss a face entering the frame; encoding (expensive — runs
# the ArcFace neural network) only runs every Nth frame to keep CPU low.
# 5 = encode at ~6 Hz on a 30 fps webcam, plenty for authentication.
ENCODE_EVERY_N_FRAMES = 5

# ── Crypto ────────────────────────────────────────────────────────────── #
# PBKDF2 work factor. Each password verification runs this many SHA-256
# rounds, which makes brute-force attacks much slower. 480 000 is the
# OWASP 2023 minimum recommendation for SHA-256.
PBKDF2_ITERATIONS = 480_000
# Salt size for the password KDF. 16 bytes = 128 bits of entropy, more
# than enough to make rainbow-table attacks infeasible.
KDF_SALT_BYTES    = 16

# ── Camera ────────────────────────────────────────────────────────────── #
# Index of the webcam to open. 0 = default/built-in camera. Increase if
# the user has multiple cameras and wants a specific one.
CAMERA_INDEX = 0

# ── Active Directory (used by the dashboard) ──────────────────────────── #
# Override with env vars FACELOCK_AD_SERVER and FACELOCK_AD_DOMAIN_NETBIOS
# at runtime. These defaults match the lab setup in docs/AD_DEPLOYMENT.md.
AD_SERVER         = "192.168.106.133"
AD_DOMAIN_NETBIOS = "FACELOCK"
AD_DOMAIN_DNS     = "facelock.lan"

# ── Dashboard ─────────────────────────────────────────────────────────── #
# Bind only to localhost — the admin console must never be reachable from
# the network. Anyone wanting to inspect logs has to be physically at the
# machine (or tunnelling over SSH).
DASH_HOST = "127.0.0.1"
DASH_PORT = 5000
