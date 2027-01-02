"""What phones can do on this computer, and how they find it."""
import os
import socket
import threading
import time

from gi.repository import Gdk, Gio, GLib, Gtk

from keyboard import Keyboard
from mouse import Mouse
from server import API_VERSION, ApiError
from system_status import SystemStatus
from updates import Updates
from wake import Wake
from wallpaper import Wallpaper

SERVICE_TYPE = "_pcremote._tcp"
POWER_DELAY = 20  # seconds left to cancel, on the phone or on the computer
ICON_SIZE = 128

# Name of the action -> method of logind
POWER_ACTIONS = {"shutdown": "PowerOff", "restart": "Reboot", "suspend": "Suspend"}


def on_main(func, *args):
    """Run func in the GTK main loop and return its result"""
    done = threading.Event()
    outcome = {}

    def run():
        try:
            outcome["result"] = func(*args)
        except Exception as e:
            outcome["error"] = e
        done.set()
        return False

    GLib.idle_add(run)
    if not done.wait(15):
        raise ApiError(503, "busy")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]


def local_address():
    """The address of this computer on the local network"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            # Doesn't send anything, only selects the outgoing interface
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return None


def find_app(app_id):
    try:
        return Gio.DesktopAppInfo.new(app_id)
    except TypeError:  # not installed (anymore)
        return None


class Logind:
    """Power management. It's allowed without a password to the user in front of the computer."""

    def _call(self, method, args=None):
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        return bus.call_sync("org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager",
                             method, args, None, Gio.DBusCallFlags.NONE, 5000, None)

    def available(self):
        actions = []
        for action, method in POWER_ACTIONS.items():
            try:
                if self._call("Can" + method).unpack()[0] == "yes":
                    actions.append(action)
            except GLib.Error:
                pass
        return actions

    def run(self, action):
        self._call(POWER_ACTIONS[action], GLib.Variant("(b)", (False,)))


class FakePower:
    """Used by the tests, see PC_REMOTE_DRY_RUN"""

    def available(self):
        return list(POWER_ACTIONS)

    def run(self, action):
        print("DRY RUN:", action, flush=True)


class Backend:
    """Called from the threads of the server"""

    def __init__(self, config, on_pending, on_update):
        self.config = config
        self.power_control = FakePower() if os.environ.get("PC_REMOTE_DRY_RUN") else Logind()
        self.on_pending = on_pending  # called with (action, name of the phone), or None when it's over
        self.on_update = on_update  # called with (kind, name of the phone) when a phone starts one
        self.updates = Updates()
        self.system = SystemStatus()
        self.wake = Wake()
        self.keyboard = Keyboard()
        self.mouse = Mouse()
        self.wallpaper = Wallpaper(on_main)
        self.pending = None
        self.timer = 0
        self.icons = {}

    def _app(self, app_id):
        # Only what was chosen on this computer
        app = find_app(app_id) if app_id in self.config["apps"] else None
        if app is None:
            raise ApiError(404, "not_found")
        return app

    def get_state(self, permissions):
        apps = []
        if "apps" in permissions:
            for app_id in list(self.config["apps"]):
                app = find_app(app_id)
                if app is not None:
                    apps.append({"id": app_id, "name": app.get_display_name()})
        pending = self.pending
        return {
            "name": socket.gethostname(),
            "apps": apps,
            "power": self.power_control.available() if "power" in permissions else [],
            "pending": None if pending is None else {
                "action": pending["action"],
                "remaining": max(0, round(pending["time"] - time.monotonic())),
            },
            "system": self.system.get(),
            "updates": self.updates.get() if "updates" in permissions else None,
            "wake": self.wake.get()["address"] if "power" in permissions else None,
            # These are None if this computer can't do it
            "keyboard": "keyboard" in permissions if self.keyboard.available() else None,
            "mouse": "keyboard" in permissions if self.mouse.available() else None,
            "wallpaper": "wallpaper" in permissions if self.wallpaper.available() else None,
        }

    def get_icon(self, app_id):
        app = self._app(app_id)
        if app_id not in self.icons:
            self.icons[app_id] = on_main(self._load_icon, app)
        if self.icons[app_id] is None:
            raise ApiError(404, "not_found")
        return self.icons[app_id]

    def _load_icon(self, app):
        icon = app.get_icon()
        info = icon and Gtk.IconTheme.get_default().lookup_by_gicon(icon, ICON_SIZE, Gtk.IconLookupFlags.FORCE_SIZE)
        if not info:
            return None
        try:
            ok, data = info.load_icon().save_to_bufferv("png", [], [])
            return bytes(data) if ok else None
        except GLib.Error:
            return None

    def launch(self, app_id):
        on_main(self._launch, self._app(app_id))

    def _launch(self, app):
        context = Gdk.Display.get_default().get_app_launch_context()
        context.set_timestamp(Gdk.CURRENT_TIME)
        try:
            app.launch([], context)
        except GLib.Error as e:
            print("Could not start %s: %s" % (app.get_id(), e.message))
            raise ApiError(500, "launch_failed")

    def update(self, kind, phone):
        if self.pending is not None:
            raise ApiError(409, "already_pending")
        self.updates.start(kind)
        if kind == "upgrade":
            GLib.idle_add(self.on_update, phone)

    # Power

    def power(self, action, phone):
        if action not in POWER_ACTIONS:
            raise ApiError(400, "bad_request")
        if action not in self.power_control.available():
            raise ApiError(409, "not_available")
        if self.updates.running():
            raise ApiError(409, "updating")  # it would leave the packages half installed
        on_main(self._schedule, action, phone)

    def _schedule(self, action, phone):
        if self.pending is not None:
            raise ApiError(409, "already_pending")
        if action == "suspend":
            # Nothing is lost. Only wait for the answer to reach the phone.
            GLib.timeout_add(1000, self._run, action)
            return
        self.pending = {"action": action, "time": time.monotonic() + POWER_DELAY}
        self.timer = GLib.timeout_add_seconds(POWER_DELAY, self._expired)
        self.on_pending(action, phone)

    def _expired(self):
        self.timer = 0
        action = self.pending["action"]
        self.pending = None
        self.on_pending(None, None)
        self._run(action)
        return False

    def _run(self, action):
        try:
            self.power_control.run(action)
        except GLib.Error as e:
            print("Could not %s: %s" % (action, e.message))
        return False

    def cancel_power(self):
        on_main(self.cancel_power_on_main)

    def cancel_power_on_main(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        if self.pending is not None:
            self.pending = None
            self.on_pending(None, None)


class Announcer:
    """Announces the server through Avahi, so that phones find it by themselves"""

    def __init__(self, port, fingerprint):
        self.port = port
        self.fingerprint = fingerprint
        self.bus = None
        self.group = None
        # Also announces again when Avahi is restarted
        self.watch = Gio.bus_watch_name(Gio.BusType.SYSTEM, "org.freedesktop.Avahi", Gio.BusNameWatcherFlags.AUTO_START,
                                        self._appeared, self._vanished)

    def _call(self, path, interface, method, args=None):
        return self.bus.call_sync("org.freedesktop.Avahi", path, "org.freedesktop.Avahi." + interface,
                                  method, args, None, Gio.DBusCallFlags.NONE, 3000, None)

    def _appeared(self, bus, _name, _owner):
        self.bus = bus
        name = socket.gethostname()
        # A unique name: computers often share the same hostname
        service = "%s (%s)" % (name[:50], self.fingerprint[:4])
        text = [t.encode() for t in ("api=%d" % API_VERSION, "id=" + self.fingerprint, "name=" + name)]
        try:
            self.group = self._call("/", "Server", "EntryGroupNew").unpack()[0]
            # -1: all the interfaces, 0: IPv4
            self._call(self.group, "EntryGroup", "AddService", GLib.Variant(
                "(iiussssqaay)", (-1, 0, 0, service, SERVICE_TYPE, "", "", self.port, text)))
            self._call(self.group, "EntryGroup", "Commit")
        except GLib.Error as e:
            # Not fatal, the address can be typed on the phone
            print("Could not announce the service:", e.message)

    def _vanished(self, _bus, _name):
        self.group = None

    def stop(self):
        Gio.bus_unwatch_name(self.watch)
        if self.group is not None:
            try:
                self._call(self.group, "EntryGroup", "Free")
            except GLib.Error:
                pass
            self.group = None
