"""Wake-on-LAN: lets phones turn on this computer. It's a setting of the wired connection in NetworkManager."""
import json
import os
import subprocess
import threading
import time

SETTING = "802-3-ethernet.wake-on-lan"
CACHE = 30  # seconds


class Wake:
    def __init__(self):
        self.lock = threading.Lock()
        self.cached = None
        self.time = None

    @staticmethod
    def _run(*command):
        return subprocess.run(command, capture_output=True, text=True, timeout=10, check=True,
                              env={**os.environ, "LC_ALL": "C"}).stdout.strip()

    def _interface(self):
        """The wired interface which is in use, or None"""
        for route in json.loads(self._run("ip", "-j", "-4", "route", "show", "default") or "[]"):
            path = "/sys/class/net/" + route["dev"]
            if (os.path.exists(path + "/device/power/wakeup")  # it can wake up the computer
                    and not os.path.exists(path + "/wireless")):
                return route["dev"]
        return None

    def _connection(self, interface):
        return self._run("nmcli", "-g", "GENERAL.CON-UUID", "device", "show", interface)

    def _address(self, interface):
        """What phones need to wake up this computer"""
        link = json.loads(self._run("ip", "-j", "address", "show", "dev", interface))[0]
        broadcast = next((a["broadcast"] for a in link["addr_info"] if "broadcast" in a), None)
        return {"mac": link["address"], "broadcast": broadcast or "255.255.255.255"}

    def _read(self):
        try:
            interface = self._interface()
            connection = interface and self._connection(interface)
            if not connection:
                return {"supported": False, "address": None}
            enabled = "magic" in self._run("nmcli", "-g", SETTING, "connection", "show", connection)
            return {"supported": True, "address": self._address(interface) if enabled else None}
        except (OSError, subprocess.SubprocessError, ValueError, LookupError) as e:
            print("Could not read the settings of Wake-on-LAN:", e)
            return {"supported": False, "address": None}

    def get(self):
        """Returns whether it's supported and, when it's enabled, the address to wake up"""
        with self.lock:
            if self.time is None or time.monotonic() - self.time > CACHE:
                self.cached = self._read()
                self.time = time.monotonic()
            return self.cached

    def set_enabled(self, enabled):
        with self.lock:
            self.time = None
            try:
                interface = self._interface()
                connection = interface and self._connection(interface)
                if connection:
                    self._run("nmcli", "connection", "modify", connection, SETTING, "magic" if enabled else "default")
                    # Applies it without disconnecting. Otherwise it would start at the next connection.
                    self._run("nmcli", "device", "reapply", interface)
            except (OSError, subprocess.SubprocessError, ValueError) as e:
                print("Could not change the settings of Wake-on-LAN:", e, getattr(e, "stderr", ""))
