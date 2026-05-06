"""
face_authenticator.py — alias module.

The spec's Section 4.2 calls this file `face_authenticator.py`, while
Section 8.1's project structure calls it `authenticator.py`. Both names
should work, so this file simply re-exports the implementation.
"""

from .authenticator import FaceAuthenticator, Authenticator, DEFAULT_THRESHOLD

__all__ = ["FaceAuthenticator", "Authenticator", "DEFAULT_THRESHOLD"]
