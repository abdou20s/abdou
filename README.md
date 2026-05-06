# 🔒 FaceLock

Real-time facial recognition for Python with **encrypted local biometric storage** and **automatic Windows session locking**.

This implementation matches the structure required by **PROJECT SPECIFICATIONS N°3** (Section 4 modules, Section 8 directory layout, Section 9 tests).

> **Lock side:** fully implemented — owner-absence and stranger-presence both trigger `LockWorkStation`.
> **Unlock side:** the watcher resumes after the user logs back in via the standard Windows lock screen. Replacing the lock screen with a face-unlock requires a **C++ Credential Provider DLL**, which is documented in the project report but out of scope for the Python prototype (per teacher's note: "no Winlogon modification, no DLL injection").

---

## Quick Start

```bash
pip install -r requirements.txt

# CLI
python enroll.py            # register your face
python main.py              # run the watcher (background)

# GUI
python -m ui.enrollment_window
python -m ui.settings_window
```

Useful flags for the watcher:

```bash
python main.py --debug                        # show camera window with overlays
python main.py --absence 8 --stranger-grace 2 # tighter timeouts for demo
python main.py --no-stranger-lock             # disable stranger-triggered locking
python main.py --prevent-sleep                # ask Windows to keep display awake
```

---

## Project Layout (matches spec Section 8.1)

```
Facelock/
├── main.py
├── enroll.py
├── config.py                  # central tunables
├── requirements.txt
├── README.md
├── modules/
│   ├── __init__.py
│   ├── camera_handler.py
│   ├── face_detector.py
│   ├── face_encoder.py
│   ├── authenticator.py
│   ├── face_authenticator.py  # alias filename per spec section 4.2
│   ├── database.py
│   ├── system_controller.py
│   ├── encryption.py
│   ├── audit_log.py           # event log + failed-attempt capture
│   └── session_policy.py
├── dashboard/                 # Flask web dashboard (admin-only)
│   ├── app.py                 # routes
│   ├── ad_query.py            # LDAP queries against AD
│   ├── auth.py                # login + admin gate
│   ├── templates/             # users, activity, failed-attempts, login
│   └── static/style.css
├── ui/
│   ├── __init__.py
│   ├── enrollment_window.py
│   ├── settings_window.py
│   └── status_indicator.py
├── scripts/                   # PowerShell deployment for Active Directory
│   ├── 01-on-DC/              # Run on the Windows Server (Domain Controller)
│   │   └── setup_ad_user.ps1
│   └── 02-on-client/          # Run on the Windows 10 host
│       ├── 00_preflight_check.ps1
│       ├── 01_join_domain.ps1
│       ├── 02_configure_autologon.ps1
│       ├── 03_test_camera.ps1
│       └── 04_install_facelock_startup.ps1
├── docs/                      # Deployment + architecture documentation
│   └── AD_DEPLOYMENT.md
├── data/
│   └── facelock.db            # auto-created (encrypted)
├── logs/
│   └── activity.log
└── tests/
    ├── test_detection.py
    ├── test_encoding.py
    └── test_authentication.py
```

## Deploying on Windows 10 with Active Directory

The recommended deployment is **Option B**: a Windows 10 host (where FaceLock and the webcam live) joined to an Active Directory domain (running on a separate Windows Server VM).

The full step-by-step guide is in **`docs/AD_DEPLOYMENT.md`**. Summary:

| Step | Where | Script |
|---|---|---|
| 1 | Windows Server VM (DC) | `scripts/01-on-DC/setup_ad_user.ps1` |
| 2 | Windows 10 host | `scripts/02-on-client/00_preflight_check.ps1` |
| 3 | Windows 10 host | `scripts/02-on-client/01_join_domain.ps1` (then reboot) |
| 4 | Windows 10 host | `scripts/02-on-client/03_test_camera.ps1` |
| 5 | Windows 10 host (as abdou) | `python enroll.py` |
| 6 | Windows 10 host (as abdou) | `scripts/02-on-client/02_configure_autologon.ps1` |
| 7 | Windows 10 host (as abdou) | `scripts/02-on-client/04_install_facelock_startup.ps1` |
| 8 | Windows 10 host (as abdou) | `scripts/02-on-client/05_install_dashboard.ps1` |
| 9 | Reboot — demo time |

Each script is idempotent, validates inputs before touching the system, and supports a `-Uninstall` flag to roll back cleanly.

---

## Module-to-spec map

Every method named in PROJECT SPECIFICATIONS N°3 Section 4.2 is implemented:

| Spec module | Spec method | Implementation |
|---|---|---|
| `camera_handler.py` | `initialize_camera()` | ✅ `CameraHandler.initialize_camera` |
| | `capture_frame()` | ✅ `CameraHandler.capture_frame` |
| | `release_camera()` | ✅ `CameraHandler.release_camera` |
| | `adjust_exposure()` | ✅ `CameraHandler.adjust_exposure` |
| `face_detector.py` | `detect_faces(frame)` | ✅ `FaceDetector.detect_faces` |
| | `align_face(face)` | ✅ `FaceDetector.align_face` |
| | `get_landmarks()` | ✅ `FaceDetector.get_landmarks` |
| `face_encoder.py` | `load_model()` | ✅ `FaceEncoder.load_model` |
| | `encode_face(image)` | ✅ `FaceEncoder.encode_face` |
| | `compare_embeddings(a, b)` | ✅ `FaceEncoder.compare_embeddings` |
| `face_authenticator.py` | `enroll_user(uid, embs)` | ✅ `FaceAuthenticator.enroll_user` |
| | `authenticate(emb)` | ✅ `FaceAuthenticator.authenticate` |
| | `delete_user(uid)` | ✅ `FaceAuthenticator.delete_user` |
| | `set_threshold(t)` | ✅ `FaceAuthenticator.set_threshold` |
| `system_controller.py` | `lock_workstation()` | ✅ `SystemController.lock_workstation` |
| | `prevent_sleep()` | ✅ `SystemController.prevent_sleep` |
| | `check_inactivity()` | ✅ `SystemController.check_inactivity` |
| | `on_session_unlock()` | ✅ `SystemController.on_session_unlock` |
| `database.py` | `create_tables()` | ✅ `Database.create_tables` |
| | `store_embedding(uid, e)` | ✅ `Database.store_embedding` |
| | `get_embeddings(uid?)` | ✅ `Database.get_embeddings` |
| | `delete_user(uid)` | ✅ `Database.delete_user` |
| | `encrypt_database()` | ✅ `Database.encrypt_database` |

---

## Test plan (matches spec Section 9.1)

| TC | Spec description | Where it lives | Type |
|---|---|---|---|
| TC1 | Enrollment with 5 frames; embedding stored, no images saved | `test_authentication.TestEnrollment` | Automated |
| TC2 | Authorized user in good light → session unlocks | `test_authentication.TestAuthentication.test_tc2_authentication_success` | Automated |
| TC3 | Unknown user → session remains locked | `test_authentication.test_tc3_authentication_failure` | Automated |
| TC4 | No face for 60 s → session locks | `test_detection.test_no_face_beyond_timeout_locks` | Automated |
| TC5 | Different lighting | Manual — see "Manual tests" below | Manual |
| TC6 | User with/without glasses | Manual — see "Manual tests" below | Manual |
| TC7 | Multiple users — both recognised | `test_authentication.test_tc7_multiple_users` | Automated |
| TC8 | Database encryption — embeddings unreadable | `test_authentication.test_tc8_raw_db_does_not_contain_embedding_bytes` | Automated |

Run the automated tests:

```bash
python -m unittest discover -s tests -v
```

### Manual tests

**TC5 (lighting).** Enrol your face under normal office light. Then run the watcher and try:
1. Reduce the room light to roughly 30 % of original.
2. Increase to roughly 150 %.
3. Run with strong side-lighting from a window.

In each condition, confirm that `main.py --debug` still shows your name with a similarity score above the threshold (default 0.40). Note the lowest similarity you observed in your report.

**TC6 (accessories).** Enrol without glasses. Then run the watcher with:
1. Glasses on.
2. A baseball cap.
3. A medical mask covering nose + mouth (recognition will fail — note this in the report as a known limitation).

---

## Compliance Mapping (spec Section 7)

| Standard | Requirement | Implementation |
|---|---|---|
| GDPR Art. 5(1)(c) | Data minimization | Only 512-D embeddings, never raw images |
| GDPR Art. 5(1)(e) | Storage limitation | Raw frames discarded after encoding |
| GDPR Art. 5(1)(f) | Integrity & confidentiality | AES-128-CBC + HMAC authentication |
| GDPR Art. 17 | Right to erasure | `auth.delete_user(uid)` |
| GDPR Art. 32 | Security of processing | Encrypted at rest, no transmission |
| ISO 27001 A.10.1 | Cryptographic controls | PBKDF2-SHA256 (480 000 iterations) + Fernet |
| ISO 27018 | No cloud processing | 100 % local |

---

## Known limitations

- **No biometric unlock** — replacing the Windows password prompt requires a C++ Credential Provider DLL. The lock side is full implemented; unlock is intentionally left to standard Windows authentication, in line with the teacher's instruction "no Winlogon modification, no DLL injection".
- **No anti-spoofing** — a printed photo of the owner currently fools recognition. Adding blink-based liveness detection is the next planned iteration.
- **Single-user-session machine** — RDP / Fast User Switching are not specifically handled.
- **Eye-cascade landmarks** — alignment uses OpenCV's eye Haar cascade. This works on most frontal faces but can miss eyes under heavy tilt or occlusion. A 5-point landmark model would be more robust.
