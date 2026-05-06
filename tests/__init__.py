"""
tests/ — automated test suite for FaceLock.

Run all tests with:
    python -m unittest discover -s tests -v

Test files map to the spec's test cases (Section 9.1):
    - test_detection.py      : TC4 (no-face → lock-absence trigger)
    - test_encoding.py       : embedding sanity + cosine similarity math
    - test_authentication.py : TC1, TC2, TC3, TC7, TC8 — enrolment,
                               authentication success/failure, multiple
                               users, encryption-at-rest verification.
"""
