"""
ui/ — Graphical user interface package for FaceLock.

Provides windows that wrap the CLI tools (enroll.py, main.py)
in a friendlier interface:

    - dashboard.py         : Central control hub to launch all components.
    - enrollment_window.py : Add a new face profile interactively.
    - settings_window.py   : Tune timeouts, threshold, and view profiles.
    - status_indicator.py  : Small system-tray-style status window
                             showing whether the watcher is running
                             and what it last saw.

The dashboard can be launched directly:
    python -m ui.dashboard

Or each module can be launched directly:
    python -m ui.enrollment_window
    python -m ui.settings_window
    python -m ui.status_indicator
"""
