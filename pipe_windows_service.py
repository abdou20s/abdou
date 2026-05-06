"""
Windows service wrapper for pipe_server.py.

This lets FaceLock run the named-pipe recognizer as a real Windows
service without NSSM. It requires pywin32, which is listed in
requirements.txt.
"""

import os
import site
import sys
import time
import threading
from pathlib import Path

import win32event
import win32service
import win32serviceutil
import servicemanager

PROJECT_ROOT = Path(__file__).resolve().parent
os.chdir(PROJECT_ROOT)
sys.path.insert(0, str(PROJECT_ROOT))

LOG_DIR = PROJECT_ROOT / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
_stdout_log = open(LOG_DIR / "pipe_service_stdout.log", "a", buffering=1, encoding="utf-8")
_stderr_log = open(LOG_DIR / "pipe_service_stderr.log", "a", buffering=1, encoding="utf-8")
sys.stdout = _stdout_log
sys.stderr = _stderr_log

# The service runs as LocalSystem, but most lab installs use packages from
# the project owner's user site, e.g. C:\Users\abder\AppData\Roaming\Python.
# Add that site explicitly so service imports match terminal imports.
try:
    project_user_home = PROJECT_ROOT.parents[2]
    user_site = (
        project_user_home
        / "AppData"
        / "Roaming"
        / "Python"
        / f"Python{sys.version_info.major}{sys.version_info.minor}"
        / "site-packages"
    )
    if user_site.exists():
        site.addsitedir(str(user_site))
except Exception:
    pass


class FaceLockPipeServerService(win32serviceutil.ServiceFramework):
    _svc_name_ = "FaceLockPipeServer"
    _svc_display_name_ = "FaceLock Face Recognition Pipe Server"
    _svc_description_ = (
        "Named-pipe bridge between FaceLockCP and the Python recognition pipeline."
    )

    def __init__(self, args):
        super().__init__(args)
        self.stop_event = win32event.CreateEvent(None, 0, 0, None)
        self.worker = None
        self.recognizer = None

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        win32event.SetEvent(self.stop_event)
        try:
            if self.recognizer is not None:
                self.recognizer.close()
        except Exception:
            pass

    def SvcDoRun(self):
        servicemanager.LogInfoMsg("FaceLockPipeServer starting")

        self.worker = threading.Thread(
            target=self._run_pipe_server,
            daemon=True,
        )
        self.worker.start()

        while True:
            rc = win32event.WaitForSingleObject(self.stop_event, 1000)
            if rc == win32event.WAIT_OBJECT_0:
                break
            if self.worker is not None and not self.worker.is_alive():
                raise RuntimeError("pipe_server worker exited unexpectedly")
            time.sleep(0.1)

        servicemanager.LogInfoMsg("FaceLockPipeServer stopped")

    def _run_pipe_server(self):
        import pipe_server

        self.recognizer = pipe_server.Recognizer(pipe_server.MASTER_PASSWORD)
        pipe_server.serve_forever(self.recognizer)


if __name__ == "__main__":
    win32serviceutil.HandleCommandLine(FaceLockPipeServerService)
