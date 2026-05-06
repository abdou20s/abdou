"""
ui/dashboard.py
===============

Central hub for the FaceLock system. Provides a user-friendly way
to launch all the individual components (Watcher, Enrollment, Settings,
and Status Indicator) without needing to use the command line.
"""

import sys
import subprocess
import os
import logging

try:
    import customtkinter as ctk
    _HAS_CTK = True
except ImportError:
    import tkinter as ctk  # type: ignore
    _HAS_CTK = False

import tkinter as tk
from tkinter import messagebox

logger = logging.getLogger(__name__)


class DashboardWindow:
    def __init__(self, master):
        self.master = master
        self.master.title("FaceLock — Dashboard")
        self.master.geometry("450x450")
        self.master.resizable(False, False)

        # Track running processes
        self.watcher_process = None

        self._build_widgets()

    def _build_widgets(self):
        # Top banner
        title_font = ctk.CTkFont(size=24, weight="bold") if _HAS_CTK else ("Arial", 24, "bold")
        
        banner = ctk.CTkFrame(self.master) if _HAS_CTK else tk.Frame(self.master)
        banner.pack(fill="x", padx=20, pady=(20, 10))
        
        title_lbl = ctk.CTkLabel(banner, text="FaceLock Control Panel", font=title_font) if _HAS_CTK else tk.Label(banner, text="FaceLock Control Panel", font=title_font)
        title_lbl.pack(pady=10)

        subtitle_lbl = ctk.CTkLabel(self.master, text="Select an action below to manage the system.") if _HAS_CTK else tk.Label(self.master, text="Select an action below to manage the system.")
        subtitle_lbl.pack(pady=(0, 20))

        # Buttons Frame
        btn_frame = ctk.CTkFrame(self.master, fg_color="transparent") if _HAS_CTK else tk.Frame(self.master)
        btn_frame.pack(fill="both", expand=True, padx=40)

        Button = ctk.CTkButton if _HAS_CTK else tk.Button

        # Button configurations
        self.btn_watcher = Button(btn_frame, text="Start Watcher (Main System)", command=self.toggle_watcher, height=40)
        self.btn_watcher.pack(fill="x", pady=8)

        btn_enroll = Button(btn_frame, text="Enroll New Profile", command=self.launch_enrollment, height=40)
        btn_enroll.pack(fill="x", pady=8)

        btn_settings = Button(btn_frame, text="System Settings", command=self.launch_settings, height=40)
        btn_settings.pack(fill="x", pady=8)

        btn_status = Button(btn_frame, text="View Watcher Status", command=self.launch_status, height=40)
        btn_status.pack(fill="x", pady=8)
        
        # Bottom exit button
        btn_exit = Button(self.master, text="Exit Dashboard", command=self.close, fg_color="gray", hover_color="darkgray") if _HAS_CTK else tk.Button(self.master, text="Exit Dashboard", command=self.close)
        btn_exit.pack(pady=20)

        # Check process status periodically
        self.master.after(1000, self._check_watcher_status)

    def _get_python_exe(self):
        """Return the current python executable (usually python or python.exe)."""
        return sys.executable

    def _get_project_root(self):
        """Return the root directory of the project."""
        return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

    def toggle_watcher(self):
        """Starts or stops the main.py watcher process."""
        if self.watcher_process is not None and self.watcher_process.poll() is None:
            # It's currently running, ask to stop it. Wait, killing a console process on Windows cleanly is tricky.
            # We will just tell the user to close the console window manually.
            messagebox.showinfo("FaceLock", "The watcher is currently running in a separate terminal window.\nPlease close that terminal window to stop it.")
        else:
            # Start the watcher
            try:
                # We open it in a new console window so the user can type the master password.
                creationflags = subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0
                main_py_path = os.path.join(self._get_project_root(), "main.py")
                
                self.watcher_process = subprocess.Popen(
                    [self._get_python_exe(), main_py_path],
                    cwd=self._get_project_root(),
                    creationflags=creationflags
                )
                self.btn_watcher.configure(text="Watcher is Running (Click for info)")
            except Exception as e:
                messagebox.showerror("Error", f"Failed to start Watcher: {e}")

    def _check_watcher_status(self):
        """Poll the watcher process to see if it ended."""
        if self.watcher_process is not None:
            if self.watcher_process.poll() is not None:
                # Process died or was closed
                self.watcher_process = None
                if _HAS_CTK:
                    self.btn_watcher.configure(text="Start Watcher (Main System)")
                else:
                    self.btn_watcher.config(text="Start Watcher (Main System)")
        
        self.master.after(1000, self._check_watcher_status)

    def _launch_python_script(self, script_name, title):
        """Launch a project script and show a useful error if it fails."""
        try:
            creationflags = subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0
            script_path = os.path.join(self._get_project_root(), script_name)
            subprocess.Popen(
                [self._get_python_exe(), script_path],
                cwd=self._get_project_root(),
                creationflags=creationflags,
            )
        except Exception as e:
            messagebox.showerror("Error", f"Failed to start {title}: {e}")

    def _launch_python_module(self, module_name, title):
        """Launch a project module and show a useful error if it fails."""
        try:
            creationflags = subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0
            subprocess.Popen(
                [self._get_python_exe(), "-m", module_name],
                cwd=self._get_project_root(),
                creationflags=creationflags,
            )
        except Exception as e:
            messagebox.showerror("Error", f"Failed to start {title}: {e}")

    def launch_enrollment(self):
        # The CLI enrollment flow is the known-good camera path. It needs
        # a console for the profile/password prompts and OpenCV key controls.
        self._launch_python_script("enroll.py", "Enrollment")

    def launch_settings(self):
        self._launch_python_module("ui.settings_window", "Settings")

    def launch_status(self):
        self._launch_python_module("ui.status_indicator", "Status")

    def close(self):
        self.master.destroy()


def main():
    if _HAS_CTK:
        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")
        root = ctk.CTk()
    else:
        root = tk.Tk()

    DashboardWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
