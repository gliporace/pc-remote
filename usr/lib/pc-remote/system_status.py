"""Health of the computer, read from /proc and /sys."""
import glob
import os
import shutil
import threading
import time

# Drivers of the sensors inside the most common processors
CPU_SENSORS = ("k10temp", "coretemp", "zenpower", "cpu_thermal")


def read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().strip()


def temperature():
    """Temperature of the processor in °C, or None"""
    for wanted in CPU_SENSORS:
        for directory in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
            try:
                if read(directory + "/name") == wanted:
                    return round(int(read(directory + "/temp1_input")) / 1000)
            except (OSError, ValueError):
                pass
    return None


def memory():
    values = {}
    for line in read("/proc/meminfo").splitlines():
        name, value = line.split(":", 1)
        values[name] = int(value.split()[0]) * 1024
    return {"used": values["MemTotal"] - values["MemAvailable"], "total": values["MemTotal"]}


def disks():
    result = []
    devices = set()
    for path in ("/", "/home"):
        try:
            device = os.stat(path).st_dev
            if device not in devices:  # /home is often in the same partition
                devices.add(device)
                usage = shutil.disk_usage(path)
                result.append({"path": path, "used": usage.total - usage.free, "total": usage.total})
        except OSError:
            pass
    return result


def restart_needed():
    """Whether a kernel was installed after the computer was turned on"""
    if os.path.exists("/run/reboot-required"):  # not on Linux Mint
        return True
    try:
        started = next(int(line.split()[1]) for line in read("/proc/stat").splitlines() if line.startswith("btime "))
        return any(os.stat(path).st_ctime > started for path in glob.glob("/boot/vmlinuz-*"))
    except (OSError, StopIteration):
        return False


class CpuUsage:
    """Usage of the processor between two calls"""

    def __init__(self):
        self.lock = threading.Lock()
        self.last = self._sample()
        self.time = time.monotonic()
        self.percent = None

    @staticmethod
    def _sample():
        values = [int(v) for v in read("/proc/stat").splitlines()[0].split()[1:9]]
        return sum(values), values[3] + values[4]  # total, idle

    def get(self):
        with self.lock:
            now = time.monotonic()
            if now - self.time > 0.8:  # several phones may be asking
                total, idle = self._sample()
                elapsed = total - self.last[0]
                if elapsed > 0:
                    self.percent = round(100 * (1 - (idle - self.last[1]) / elapsed))
                self.last, self.time = (total, idle), now
            return self.percent


class SystemStatus:
    def __init__(self):
        self.cpu = CpuUsage()

    def get(self):
        return {
            "cpu": self.cpu.get(),
            "temperature": temperature(),
            "memory": memory(),
            "disks": disks(),
            "uptime": int(float(read("/proc/uptime").split()[0])),
        }
