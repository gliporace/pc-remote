"""Updates of the system. The work which needs root is done by pc-remote-update."""
import json
import os
import subprocess
import threading
import time

from gi.repository import Gio

from server import ApiError
from system_status import restart_needed

LIBRARY = "/usr/lib/pc-remote/"
MINTUPDATE = "/usr/bin/mintupdate-cli"
ALLOWED = "/etc/pc-remote/updates-allowed"
STATUS = "/run/pc-remote/status.json"
LIST_LIFETIME = 15 * 60  # seconds


def ignored_packages():
    """What the user chose to ignore in the Update Manager. Root doesn't see these settings."""
    source = Gio.SettingsSchemaSource.get_default()
    if source is None or source.lookup("com.linuxmint.updates", True) is None:
        return []
    return Gio.Settings(schema_id="com.linuxmint.updates").get_strv("blacklisted-packages")


class Updates:
    def __init__(self):
        self.lock = threading.Lock()
        self.items = None  # None until the first check
        self.checked = 0
        self.checking = False
        self.was_running = False

    # Replaced by the tests

    def available(self):
        return os.path.exists(MINTUPDATE)

    def allowed(self):
        try:
            with open(ALLOWED, encoding="ascii") as f:
                return str(os.getuid()) in f.read().split()
        except OSError:
            return False

    def _list(self):
        return subprocess.run([MINTUPDATE, "list"], capture_output=True, text=True, timeout=120, check=True).stdout

    def _start(self, arguments):
        if os.environ.get("PC_REMOTE_DRY_RUN"):
            print("DRY RUN:", arguments, flush=True)
            return True
        return subprocess.run(["pkexec", "--disable-internal-agent", LIBRARY + "pc-remote-update"] + arguments,
                              capture_output=True, timeout=30).returncode == 0

    def _unit_active(self):
        return subprocess.run(["systemctl", "is-active", "--quiet", "pc-remote-update"], timeout=10).returncode == 0

    def set_allowed(self, allowed):
        """Asks for the password of an administrator. Blocks until it's typed."""
        subprocess.run(["pkexec", LIBRARY + "pc-remote-admin", "enable" if allowed else "disable"])

    # State

    def job(self):
        """The current operation or the last one since the computer was turned on"""
        try:
            with open(STATUS, encoding="utf-8") as f:
                job = json.load(f)
        except (OSError, ValueError):
            return None
        if job["state"] == "running" and not self._unit_active():
            # It may have finished in the meantime
            with open(STATUS, encoding="utf-8") as f:
                job = json.load(f)
            if job["state"] == "running":
                job.update(state="failed", error="interrupted")
        return job

    def running(self):
        job = self.job()
        return job is not None and job["state"] == "running"

    def get(self):
        if not self.available():
            return None
        allowed = self.allowed()
        job = self.job() if allowed else None
        running = job is not None and job["state"] == "running"
        with self.lock:
            if self.was_running and not running:
                self.checked = 0
            self.was_running = running
            old = self.checked == 0 or time.monotonic() - self.checked > LIST_LIFETIME
            if allowed and old and not running and not self.checking:
                self.checking = True
                threading.Thread(target=self._check, daemon=True).start()
            return {
                "allowed": allowed,
                "checking": self.checking,
                "items": self.items if allowed else None,
                "job": job,
                "restart_needed": restart_needed(),
            }

    def _check(self):
        items = None
        try:
            items = []
            for line in self._list().splitlines():
                parts = line.split()
                if len(parts) == 3:
                    items.append({"type": parts[0], "name": parts[1], "version": parts[2]})
        except (OSError, subprocess.SubprocessError) as e:
            print("Could not list the updates:", e)
            items = None
        with self.lock:
            self.items = items
            self.checked = time.monotonic()
            self.checking = False

    def start(self, kind):
        if kind not in ("refresh", "upgrade"):
            raise ApiError(400, "bad_request")
        if not self.available() or not self.allowed():
            raise ApiError(409, "updates_disabled")
        if self.running():
            raise ApiError(409, "updating")
        arguments = [kind]
        ignored = ",".join(ignored_packages()) if kind == "upgrade" else ""
        if ignored:
            arguments.append("--ignore=" + ignored)
        try:
            started = self._start(arguments)
        except (OSError, subprocess.SubprocessError) as e:
            print("Could not start the updates:", e)
            started = False
        if not started:
            raise ApiError(500, "update_failed")
        with self.lock:
            self.was_running = True
