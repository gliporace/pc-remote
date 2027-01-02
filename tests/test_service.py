#!/usr/bin/python3
"""
Runs the real service with temporary settings and power management faked.
Needs a display. Use its own bus, so it doesn't meet the installed service:

    dbus-run-session -- tests/test_service.py [directory of the code]
    dbus-run-session -- tests/test_service.py --serve DIRECTORY   (for the test of the Android app)

The keyboard and the mouse are only tested with PC_REMOTE_TEST_KEYBOARD=1, because they act on the window which has the focus:
set it in a nested display (Xephyr with a window manager).
"""
import ctypes
import http.client
import hashlib
import json
import os
import re
import runpy
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

os.environ["PC_REMOTE_DRY_RUN"] = "1"  # never turn off the computer running the tests
TMP = tempfile.mkdtemp(prefix="pc-remote-test")
os.environ["XDG_CONFIG_HOME"] = TMP + "/config"
os.environ["XDG_DATA_HOME"] = TMP + "/data"
os.environ["GSETTINGS_BACKEND"] = "memory"  # nor change its settings
os.environ["XDG_CURRENT_DESKTOP"] = "X-Cinnamon"
SERVE = sys.argv[2] if sys.argv[1:2] == ["--serve"] else None
CODE = sys.argv[1] if len(sys.argv) == 2 else str(Path(__file__).resolve().parents[1] / "usr/lib/pc-remote")
PORT = int(os.environ.get("PC_REMOTE_TEST_PORT", 18770))
REAL_KEYBOARD = os.environ.get("PC_REMOTE_TEST_KEYBOARD") == "1" and not SERVE

os.makedirs(TMP + "/data/applications")
os.makedirs(TMP + "/config/pc-remote")
for app in ("allowed", "other"):
    with open(f"{TMP}/data/applications/{app}.desktop", "w") as f:
        f.write(f"[Desktop Entry]\nType=Application\nName=App {app}\nExec=touch {TMP}/{app}-started\nIcon=utilities-terminal\n")
with open(TMP + "/config/pc-remote/config.json", "w") as f:
    json.dump({"enabled": True, "port": PORT, "apps": ["allowed.desktop", "missing.desktop"]}, f)

sys.path.insert(0, CODE)
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk
import server
import service
from service import on_main

import mouse as module_mouse
import updates
import wake

module = runpy.run_path(CODE + "/pc-remote.py", run_name="pc_remote")
failures = 0
stopped = threading.Event()
token = None


def check(name, condition, info=""):
    global failures
    failures += not condition
    print("OK  " if condition else "FAIL", name, "" if condition else info, flush=True)


def connect():
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return http.client.HTTPSConnection("127.0.0.1", PORT, context=context, timeout=10)


def call(path, body=None, auth=None, content_type="application/json"):
    connection = connect()
    try:
        headers = {"Authorization": "Bearer " + (auth or token or ""), "Content-Type": content_type}
        connection.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), headers)
        response = connection.getresponse()
        data = response.read()
        return response.status, json.loads(data) if response.headers["Content-Type"] == "application/json" else data
    finally:
        connection.close()


def fingerprint():
    connection = connect()
    connection.connect()
    der = connection.sock.getpeercert(True)
    connection.close()
    return hashlib.sha256(der).digest()


def screenshot(window, name):
    directory = os.environ.get("PC_REMOTE_SHOTS")
    if directory:
        time.sleep(.5)

        def take():
            gdk = window.get_window()
            Gdk.pixbuf_get_from_window(gdk, 0, 0, gdk.get_width(), gdk.get_height()).savev(f"{directory}/{name}.png", "png", [], [])
        on_main(take)


def handshake():
    """What the phone does. Returns the session and the code."""
    fp = fingerprint()
    start = call("/api/pair/start", {"device": "Pixel <b>"})[1]
    mine = secrets.token_bytes(32)
    nonce = bytes.fromhex(call("/api/pair/exchange", {"session": start["session"], "nonce": mine.hex()})[1]["nonce"])
    check("commitment", server.pairing_commitment(fp, nonce) == start["commitment"])
    return start["session"], server.pairing_code(fp, mine, nonce)


class FakeUpdates(updates.Updates):
    """Follows the real ones, without touching the packages"""
    on = False
    listed = "security        libexample                 1.2-3\npackage         app                 4.5\n"
    started = None

    def available(self):
        return True

    def allowed(self):
        return self.on

    def set_allowed(self, allowed):
        self.on = allowed

    def _list(self):
        return self.listed

    def _unit_active(self):
        return True

    def _start(self, arguments):
        self.started = arguments
        self.progress("running", arguments[0], "prepare", 0)
        return True

    @staticmethod
    def progress(state, kind="upgrade", phase="install", percent=100, error=None):
        with open(updates.STATUS + ".tmp", "w") as f:
            json.dump({"kind": kind, "state": state, "phase": phase, "percent": percent, "error": error}, f)
        os.replace(updates.STATUS + ".tmp", updates.STATUS)


class FakeWake(wake.Wake):
    """The real one, with fake commands: never changes the network of this computer"""
    wired = True
    value = "default"
    broken = False

    def __init__(self):
        super().__init__()
        self.commands = []

    def _interface(self):
        return "eth0" if self.wired else None

    def _run(self, *command):
        self.commands.append(" ".join(command))
        if self.broken:
            raise subprocess.CalledProcessError(1, command)
        if command[0] == "ip":
            link = {"addr_info": [{"local": "127.0.0.1", "broadcast": "127.0.0.1"}]}
            if "-4" not in command:  # like the real one
                link["address"] = "02:00:00:aa:bb:cc"
                link["addr_info"].insert(0, {"family": "inet6", "local": "fe80::1"})
            return json.dumps([link])
        if command[1:3] == ("connection", "modify"):
            self.value = command[-1]
        return "uuid-1" if "GENERAL.CON-UUID" in command else self.value


def test_wake(app):
    fake = app.backend.wake
    check("wake: off", call("/api/state")[1]["wake"] is None and not app.window.wake_switch.get_active())
    on_main(app.window.wake_switch.set_active, True)
    time.sleep(.4)
    check("wake: commands", [c for c in fake.commands if "modify" in c or "reapply" in c] == [
        "nmcli connection modify uuid-1 802-3-ethernet.wake-on-lan magic", "nmcli device reapply eth0"], fake.commands)
    check("wake: on", call("/api/state")[1]["wake"] == {"mac": "02:00:00:aa:bb:cc", "broadcast": "127.0.0.1"}
          and app.window.wake_switch.get_active() and app.window.wake_switch.get_sensitive())
    count = len(fake.commands)
    call("/api/state")
    check("wake: cached", len(fake.commands) == count)
    screenshot(app.window, "settings")
    on_main(app.window.wake_switch.set_active, False)
    time.sleep(.4)
    check("wake: off again", fake.value == "default" and call("/api/state")[1]["wake"] is None)
    fake.broken = True
    on_main(app.window.wake_switch.set_active, True)
    time.sleep(.4)
    check("wake: failure", not app.window.wake_switch.get_active() and call("/api/state")[0] == 200)
    fake.broken, fake.wired, fake.time = False, False, None
    on_main(app.window.refresh_wake)
    check("wake: not wired", not app.window.wake_switch.get_sensitive() and call("/api/state")[1]["wake"] is None)
    fake.wired, fake.value, fake.time = True, "magic", None


updates.STATUS = TMP + "/status.json"
updates.ignored_packages = lambda: ["linux-*", "foo=1:2"]


def test_helper():
    """The logic of the part which runs as root, with harmless commands"""
    helper = runpy.run_path(CODE + "/pc-remote-update", run_name="helper")
    glob = helper["main"].__globals__
    glob["STATUS"] = TMP + "/helper.json"
    glob["ALLOWED"] = TMP + "/allowed"
    main = helper["main"]
    check("helper: needs root", main(["upgrade"]) == 1)
    for bad in ([], ["remove"], ["upgrade", "nano"], ["upgrade", "--ignore=a;b"], ["upgrade", "--ignore=a b"],
                ["upgrade", "--ignore=a\n"], ["refresh", "--ignore=a"], ["upgrade", "--ignore=a", "x"]):
        check("helper: refuses %r" % bad, main(bad) == 2)
    geteuid = os.geteuid
    glob["os"].geteuid = lambda: 0
    os.environ["PKEXEC_UID"] = "1000"
    try:
        check("helper: nobody allowed", main(["upgrade"]) == 3)
        Path(TMP, "allowed").write_text("100\n10001\n")
        check("helper: other users allowed", main(["upgrade"]) == 3)
        Path(TMP, "allowed").write_text("1000\n")
        check("helper: can't skip the unit", main(["--run", "upgrade"]) == 3)
    finally:
        os.geteuid = geteuid
        del os.environ["PKEXEC_UID"]
    seen = []
    write = helper["write"]
    glob["write"] = lambda status: (seen.append(dict(status)), write(status))
    output = ("dlstatus:1:20.5:Retrieving file 1 of 2\npmstatus:libc6:40.1:Unpacking\n"
              "pmstatus:libc6:amd64:80:Configuring\n")

    def run(text, code=0):
        glob["command"] = lambda kind, ignore: ["sh", "-c", 'printf "%s" "$1"; exit $2', "sh", text, str(code)]
        return helper["run"]("upgrade", ""), json.load(open(TMP + "/helper.json"))
    check("helper: success", run(output) == (0, {
        "kind": "upgrade", "state": "done", "phase": "install", "percent": 80, "error": None}))
    check("helper: progress", [(s["phase"], s["percent"]) for s in seen] == [
        ("prepare", 0), ("download", 20), ("install", 40), ("install", 80), ("install", 80)], seen)
    result = run("E: Unable to correct problems\n")
    check("helper: hidden error", result[0] == 1 and result[1]["error"] == "E: Unable to correct problems", result)
    check("helper: exit status", run("", 7)[1]["error"] == "exit status 7")
    check("helper: status readable", oct(os.stat(TMP + "/helper.json").st_mode)[-3:] == "644")
    check("helper: commands", helper["command"]("upgrade", "a,b") == [
        "/usr/bin/mintupdate-cli", "--yes", "--keep-configuration", "--ignore=a,b", "upgrade"])


class FakeKeyboard:
    """Edits a string like a text field would"""
    text = ""
    keys = []

    def available(self):
        return True

    def type(self, text):
        for char in text:
            self.text = self.text[:-1] if char == "\b" else self.text + char
        if SERVE:
            Path(SERVE, "typed").write_text(self.text)

    def press(self, key):
        self.keys.append(key)
        if SERVE:
            Path(SERVE, "keys").write_text(" ".join(self.keys))

    def close(self):
        pass


def picture(name, color, width=1600, height=900):
    path = f"{TMP}/{name}.jpg"
    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, width, height)
    pixbuf.fill(color << 8 | 0xff)
    pixbuf.savev(path, "jpeg", [], [])
    return path


def create_wallpapers(app):
    """Some backgrounds of the system, and another one chosen by the user"""
    os.makedirs(TMP + "/lists")
    items = "".join(f"<wallpaper deleted='{deleted}'><name>{name}</name><filename>{path}</filename></wallpaper>"
                    for name, path, deleted in (("Red", picture("red", 0xc03030), "false"),
                                                ("Green &amp; blue", picture("green", 0x30a090), "false"),
                                                ("Missing", "/missing.jpg", "false"),
                                                ("Deleted", picture("deleted", 0), "true")))
    Path(TMP, "lists", "test.xml").write_text("<!DOCTYPE wallpapers SYSTEM 'a.dtd'><wallpapers>" + items + "</wallpapers>")
    Path(TMP, "lists", "broken.xml").write_text("<wallpapers>")
    folder = TMP + "/My pictures"
    os.makedirs(folder + "/subfolder")
    os.makedirs(folder + "/directory.jpg")
    for name in ("Sea è", "subfolder/hidden", ".hidden"):
        os.rename(picture("tmp", 0x205080, 900, 1600), f"{folder}/{name}.jpg")
    Path(folder, "notes.txt").write_text("x")
    Path(folder, "broken.png").write_text("x")
    Path(os.fsdecode(os.fsencode(folder) + b"/bad\xff.jpg")).write_bytes(Path(folder, "Sea è.jpg").read_bytes())
    os.makedirs(TMP + "/config/cinnamon/backgrounds")
    Path(TMP, "config/cinnamon/backgrounds/user-folders.lst").write_text(f"{folder}\n/missing\nrelative\n\n")
    wallpaper = app.backend.wallpaper
    wallpaper.lists = [TMP + "/lists", TMP + "/nothing"]
    mine = "file://" + picture("my own è", 0x8040a0).replace(" ", "%20").replace("è", "%C3%A8")
    on_main(wallpaper.settings.set_string, "picture-uri", mine)
    return mine


def send_image(data, content_type="image/jpeg", auth=None):
    connection = connect()
    try:
        connection.request("POST", "/api/wallpaper/image", data,
                           {"Authorization": "Bearer " + (auth or token), "Content-Type": content_type})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    except OSError:
        return "closed", None
    finally:
        connection.close()


def test_wallpaper(app, ident):
    wallpaper = app.backend.wallpaper
    settings = wallpaper.settings
    mine = create_wallpapers(app)

    def listed():
        state = call("/api/wallpapers")[1]
        return {i["name"] or i["kind"]: i["id"] for i in state["items"]}, state["current"]

    def uri():
        return on_main(settings.get_string, "picture-uri")

    items, current = listed()
    check("wallpapers", list(items) == ["previous", "bad?", "broken", "Sea è", "Red", "Green & blue"] and current == items["previous"], items)
    status, data = call("/api/wallpaper/thumbnail?id=" + items["Red"])
    check("thumbnail", status == 200 and data[:2] == b"\xff\xd8" and len(data) < 20000)
    status, data = call("/api/wallpaper/thumbnail?id=" + items["bad?"])
    check("thumbnail of the user", status == 200 and data[:2] == b"\xff\xd8")
    check("thumbnail of a broken picture", call("/api/wallpaper/thumbnail?id=" + items["broken"])[0] == 404)
    check("unknown wallpaper", call("/api/wallpaper", {"id": "/etc/passwd"})[0] == 404
          and call("/api/wallpaper/thumbnail?id=../x")[0] == 404 and uri() == mine)
    on_main(wallpaper.slideshow.set_boolean, "slideshow-enabled", True)
    on_main(settings.set_string, "picture-options", "none")
    check("set wallpaper", call("/api/wallpaper", {"id": items["Red"]})[0] == 200 and uri() == f"file://{TMP}/red.jpg")
    check("no slideshow", not on_main(wallpaper.slideshow.get_boolean, "slideshow-enabled")
          and on_main(settings.get_string, "picture-options") == "zoom")
    for enabled in (True, False):
        check("slideshow %s" % enabled, call("/api/wallpaper", {"slideshow": enabled})[0] == 200
              and call("/api/wallpapers")[1]["slideshow"] is enabled
              and on_main(wallpaper.slideshow.get_boolean, "slideshow-enabled") is enabled)
    check("the previous is still there", listed() == (items, items["Red"]))

    check("wallpaper of the user", call("/api/wallpaper", {"id": items["Sea è"]})[0] == 200
          and uri().endswith("/My%20pictures/Sea%20%C3%A8.jpg") and listed() == (items, items["Sea è"]))
    call("/api/wallpaper", {"id": items["Red"]})
    check("it isn't the previous", listed() == (items, items["Red"]))

    photo = Path(picture("photo", 0x202020, 3000, 4000)).read_bytes()
    check("send a photo", send_image(photo)[0] == 200)
    first = uri()
    items, current = listed()
    check("photo in use", items.get("photo") == current and Path(first[7:]).read_bytes() == photo)
    check("photo is private", os.stat(os.path.dirname(first[7:])).st_mode & 0o77 == 0)
    check("send another", send_image(photo)[0] == 200 and uri() != first and not os.path.exists(first[7:])
          and os.path.exists(uri()[7:]))
    second = uri()
    for name, args in (("garbage", (b"\xff\xd8garbage",)), ("empty", (b"",)), ("truncated", (photo[:len(photo) // 2],)),
                       ("type", (photo, "image/png")), ("token", (photo, "image/jpeg", "wrong")),
                       ("too large", (b"x" * (17 * 1024 * 1024),))):
        status = send_image(*args)[0]
        check("refused photo: " + name, status in (400, 401, 413, 415, "closed") and uri() == second, status)
    big = picture("big", 0, 9000, 6000)
    check("refused photo: too many pixels", send_image(Path(big).read_bytes()) == (400, {"error": "bad_image"}))
    check("only one photo is kept", len(wallpaper._photos()) == 1)
    check("back to the previous", call("/api/wallpaper", {"id": items["previous"]})[0] == 200 and uri() == mine)
    app.devices.set_permission(ident, "wallpaper", False)
    check("no wallpaper", call("/api/wallpapers")[0] == 403 and call("/api/wallpaper", {"id": items["Red"]})[0] == 403
          and call("/api/wallpaper/thumbnail?id=" + items["Red"])[0] == 403
          and send_image(photo)[0] in (403, "closed") and call("/api/state")[1]["wallpaper"] is False and uri() == mine)
    app.devices.set_permission(ident, "wallpaper", True)


class FakeMouse:
    """Only remembers where the pointer would be and what was done"""
    def __init__(self):
        self.x = self.y = self.wheel = self.hwheel = 0
        self.buttons = []

    def available(self):
        return True

    def handle(self, event):
        self.x += event.get("dx", 0)
        self.y += event.get("dy", 0)
        self.wheel += event.get("wheel", 0)
        self.hwheel += event.get("hwheel", 0)
        if "button" in event:
            self.buttons.append("%s %s" % (event["button"], event["action"]))
        if SERVE:
            Path(SERVE, "mouse.tmp").write_text("\n".join([f"{self.x} {self.y} {self.wheel} {self.hwheel}"] + self.buttons))
            os.replace(SERVE + "/mouse.tmp", SERVE + "/mouse")

    def close(self):
        pass


def test_mouse(app):
    """After test_keyboard, which gives the permission"""
    check("mouse allowed", call("/api/state")[1]["mouse"] is True)
    if not REAL_KEYBOARD:
        check("moves", call("/api/mouse", {"dx": 3, "dy": -2})[0] == 200 and (app.backend.mouse.x, app.backend.mouse.y) == (3, -2))
        print("SKIP real mouse")
        return
    for body in ({"dx": 1.5}, {"dx": "1"}, {"dy": True}, {"dx": 10001}, {"wheel": 51}, {"button": "x"},
                 {"button": "left", "action": "x"}, {"button": ["left"]}):
        check("refused %r" % body, call("/api/mouse", body) == (400, {"error": "bad_request"}))
    events = []

    def create():
        window = Gtk.Window(title="Mouse test", default_width=400, default_height=300)
        window.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK | Gdk.EventMask.SCROLL_MASK)
        window.connect("button-press-event", lambda _w, e: events.append((e.type.value_nick, e.button)) or True)
        window.connect("button-release-event", lambda _w, e: events.append((e.type.value_nick, e.button)) or True)
        window.connect("scroll-event", lambda _w, e: events.append(e.direction.value_nick) or True)
        window.show_all()
        window.present()
        return window

    window = on_main(create)
    time.sleep(.7)

    def position():
        return tuple(on_main(lambda: window.get_display().get_default_seat().get_pointer().get_position())[1:])

    def done():
        time.sleep(.2)
        result = list(events)
        events.clear()
        return result

    call("/api/mouse", {"dx": -5000, "dy": -5000})
    check("pointer in the corner", position() == (0, 0), position())
    call("/api/mouse", {"dx": 100, "dy": 50})
    call("/api/mouse", {"dx": -7, "dy": 3})
    check("pointer moved", position() == (93, 53), position())
    origin = on_main(lambda: window.get_window().get_origin())
    call("/api/mouse", {"dx": origin[1] + 50 - 93, "dy": origin[2] + 50 - 53})
    done()
    press, release = "button-press", "button-release"
    for button, number in (("left", 1), ("middle", 2), ("right", 3)):
        call("/api/mouse", {"button": button})
        result = done()
        check(button + " click", result == [(press, number), (release, number)], result)
    call("/api/mouse", {"wheel": 2, "hwheel": -1})
    call("/api/mouse", {"wheel": -1, "hwheel": 1})
    result = done()
    check("wheel", result == ["up", "up", "left", "down", "right"], result)
    call("/api/mouse", {"button": "left", "action": "press"})
    call("/api/mouse", {"dx": 30, "dy": 10})
    result = done()
    check("holds", result == [(press, 1)], result)
    call("/api/mouse", {"button": "left", "action": "release"})
    call("/api/mouse", {"button": "left", "action": "release"})
    result = done()
    check("releases", result == [(release, 1)], result)
    module_mouse.HOLD_TIMEOUT = 1
    call("/api/mouse", {"button": "left", "action": "press"})
    time.sleep(.7)
    call("/api/mouse", {})
    time.sleep(.5)
    result = done()
    check("still held", result == [(press, 1)], result)
    time.sleep(.7)
    result = done()
    check("released without news", result == [(release, 1)], result)
    connection = connect()
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    start = time.monotonic()
    for i in range(200):
        connection.request("POST", "/api/mouse", json.dumps({"dx": 1 if i % 2 else -1}), headers)
        connection.getresponse().read()
    elapsed = time.monotonic() - start
    connection.close()
    check("fast enough", elapsed < 2, elapsed)
    print("     %.1f ms for each movement" % (elapsed * 5))
    on_main(window.destroy)


def test_keyboard(app, ident):
    check("no keyboard by default", call("/api/state")[1]["keyboard"] is False
          and call("/api/keyboard", {"text": "a"})[0] == 403)
    check("no mouse by default", call("/api/state")[1]["mouse"] is False and call("/api/mouse", {"dx": 1})[0] == 403)
    app.devices.set_permission(ident, "keyboard", True)
    check("keyboard allowed", call("/api/state")[1]["keyboard"] is True)
    if not REAL_KEYBOARD:
        check("types", call("/api/keyboard", {"text": "ab\bc"})[0] == 200 and app.backend.keyboard.text == "ac")
        print("SKIP real keyboard")
        return
    for body in ({"text": ""}, {"text": "\x01"}, {"text": "a" * 501}, {"text": "\ud83d"}, {"key": "F4"}, {}):
        check("refused %.20r" % body, call("/api/keyboard", body) == (400, {"error": "bad_request"}))

    def create():
        window = Gtk.Window(title="Keyboard test", default_width=400, default_height=200)
        window.view = Gtk.TextView(accepts_tab=True)
        window.add(window.view)
        window.show_all()
        window.present()
        return window

    window = on_main(create)
    time.sleep(1)

    def typed(*bodies):
        on_main(lambda: window.view.get_buffer().set_text(""))
        status = [call("/api/keyboard", body)[0] for body in bodies]
        time.sleep(.3)
        if set(status) != {200}:
            return status
        return on_main(lambda: window.view.get_buffer().get_property("text"))

    def expect(name, text, *bodies):
        actual = typed(*(bodies or [{"text": text}]))
        check("types " + name, actual == text, repr(actual))

    sentence = "Perché costa 5 €? L'età è \"ok\": ñ ß Ω"
    expect("accents", sentence)
    expect("symbols", "".join(map(chr, range(0x20, 0x7f))))
    expect("other scripts", "日本語 Привет 😀👍")
    expect("many characters", "".join(map(chr, range(0x4e00, 0x4e00 + 300))))
    expect("lines", "a\n\tb")
    expect("corrections", "casa", {"text": "cosa\b\b\basa"})
    expect("keys", "xabyc", {"text": "abc"}, {"key": "left"}, {"text": "y"}, {"key": "home"}, {"text": "x"})
    expect("delete", "bc", {"text": "abc"}, {"key": "home"}, {"text": "\x7f"})
    start = time.monotonic()
    expect("a long text", "Testo di prova, " * 31)
    print("     500 characters in %.1f s" % (time.monotonic() - start))

    def caps_lock():
        from Xlib import X, XK, display
        from Xlib.ext import xtest
        d = display.Display()
        for event in (X.KeyPress, X.KeyRelease):
            xtest.fake_input(d, event, d.keysym_to_keycode(XK.XK_Caps_Lock))
        d.sync()
        locked = bool(d.screen().root.query_pointer().mask & X.LockMask)
        d.close()
        return locked

    check("caps lock on", caps_lock())
    expect("with caps lock", sentence)
    check("caps lock restored", not caps_lock())
    subprocess.run(["setxkbmap", "ru,it"], check=True)
    time.sleep(.5)
    expect("after changing layout", sentence)
    x11 = ctypes.CDLL("libX11.so.6")
    x11.XOpenDisplay.restype = ctypes.c_void_p
    display = ctypes.c_void_p(x11.XOpenDisplay(None))
    for group in (1, 0):
        x11.XkbLockGroup(display, 0x100, group)
        x11.XSync(display, 0)
        expect("with layout %d" % (group + 1), sentence)
    x11.XCloseDisplay(display)
    subprocess.run(["setxkbmap", "us,us,us", "-variant", "alt-intl,,"], check=True)
    time.sleep(.5)

    def keycodes():
        return subprocess.run(["xmodmap", "-pke"], capture_output=True, text=True, check=True).stdout

    app.backend.keyboard.close()
    clean = keycodes()
    check("nothing left", "egrave egrave egrave" not in clean, clean)
    expect("with dead keys", "'e \"a ~n ^o `")

    # Killed without cleaning up: the keycodes are used again
    keyboard = app.backend.keyboard
    before = set(keyboard.assigned.values())
    keyboard.display = None
    expect("after a crash", sentence)
    check("keycodes are used again", len(before) > 5 and bool(before & set(keyboard.assigned.values())))
    used = keycodes()
    keyboard.close()
    after = keycodes()
    check("keyboard restored", used != clean and after == clean,
          sorted(set(after.splitlines()) ^ set(clean.splitlines())))
    expect("again after closing", sentence)

    # Another program
    zenity = subprocess.Popen(["zenity", "--entry"], stdout=subprocess.PIPE, text=True)
    time.sleep(1.5)
    call("/api/keyboard", {"text": sentence + "\n"})
    try:
        output = zenity.communicate(timeout=5)[0]
    except subprocess.TimeoutExpired:
        zenity.kill()
        output = "nothing"
    check("types in another program", output == sentence + "\n", output)
    on_main(window.destroy)


def click_tray(button):
    """What the panel does when the icon is clicked"""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    names = bus.call_sync("org.freedesktop.DBus", "/", "org.freedesktop.DBus", "ListNames", None, None, 0, -1, None)
    name = next(n for n in names.unpack()[0] if n.startswith("org.x.StatusIcon."))
    managed = bus.call_sync(name, "/org/x/StatusIcon", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects",
                            None, None, 0, -1, None).unpack()[0]
    for method in ("ButtonPress", "ButtonRelease"):
        bus.call_sync(name, next(iter(managed)), "org.x.StatusIcon", method,
                      GLib.Variant("(iiuui)", (10, 10, button, 0, 0)), None, 0, 5000, None)
    time.sleep(.5)


def test_tray(app):
    if app.tray is None:
        print("SKIP tray: XApp isn't installed")
        return
    on_main(app.window.close)
    time.sleep(.5)
    check("closed to the tray", app.window is None and call("/api/info")[0] == 200)
    click_tray(1)
    check("opened from the tray", app.window is not None and app.window.get_visible())
    on_main(app.window.switch.set_active, False)
    on_main(app.window.close)
    time.sleep(.5)
    click_tray(1)
    check("the icon stays when disabled", app.window is not None)
    screenshot(app.window, "tray")
    on_main(app.window.switch.set_active, True)
    on_main(app.window.close)
    time.sleep(.3)
    items = app.tray_menu.get_children()
    check("menu", len(items) == 3)
    on_main(items[1].activate)
    about = app.about
    check("about", about is not None and about.get_visible() and about.get_version() == (Path(__file__).parents[1] / "VERSION").read_text().strip())
    screenshot(about, "about")
    on_main(items[1].activate)
    check("only one about", app.about is about)
    on_main(about.response, Gtk.ResponseType.DELETE_EVENT)
    check("about closed", app.about is None and call("/api/info")[0] == 200)
    on_main(items[0].activate)
    check("opened from the menu", app.window is not None)
    # Last: the process ends. main() checks that it does.
    on_main(items[2].activate)


def test_updates(app):
    fake = app.backend.updates
    on_main(app.window.updates_switch.set_active, True)
    time.sleep(.5)
    check("allowed by the switch", fake.on and app.window.updates_switch.get_sensitive())
    call("/api/state")
    time.sleep(.3)
    state = call("/api/state")[1]
    system = state["system"]
    check("system", system["memory"]["used"] < system["memory"]["total"] and system["disks"][0]["path"] == "/"
          and system["uptime"] > 0 and (system["cpu"] is None or 0 <= system["cpu"] <= 100), system)
    check("list", state["updates"]["items"] == [
        {"type": "security", "name": "libexample", "version": "1.2-3"},
        {"type": "package", "name": "app", "version": "4.5"}], state["updates"])
    check("unknown operation", call("/api/updates", {"action": "remove"})[0] == 400)
    call("/api/power", {"action": "restart"})
    check("no updates while restarting", call("/api/updates", {"action": "upgrade"})[1] == {"error": "already_pending"})
    call("/api/power/cancel", {})
    check("upgrade", call("/api/updates", {"action": "upgrade"})[0] == 200
          and fake.started == ["upgrade", "--ignore=linux-*,foo=1:2"], fake.started)
    check("running", call("/api/state")[1]["updates"]["job"]["state"] == "running")
    check("only one at a time", call("/api/updates", {"action": "refresh"})[1] == {"error": "updating"})
    for action in ("shutdown", "restart", "suspend"):
        check("no %s while updating" % action, call("/api/power", {"action": action})[1] == {"error": "updating"})
    fake.listed = ""
    fake.progress("done")
    call("/api/state")
    time.sleep(.3)
    state = call("/api/state")[1]["updates"]
    check("listed again when finished", state["items"] == [] and state["job"]["state"] == "done", state)
    fake.progress("running")
    fake._unit_active = lambda: False
    check("interrupted", call("/api/state")[1]["updates"]["job"]["error"] == "interrupted")
    screenshot(app.window, "settings")
    on_main(app.window.updates_switch.set_active, False)
    time.sleep(.5)
    check("not allowed", call("/api/updates", {"action": "upgrade"})[1] == {"error": "updates_disabled"}
          and call("/api/state")[1]["updates"]["items"] is None)


def test(app):
    global token
    test_helper()
    on_main(app.activate_settings)
    window = app.window
    key = TMP + "/config/pc-remote/key.pem"
    check("private key mode", oct(os.stat(key).st_mode)[-3:] == "600")
    check("info", call("/api/info")[1]["app"] == "pc-remote")
    check("state needs pairing", call("/api/state")[0] == 401)
    check("pairing closed", call("/api/pair/start", {"device": "x"}) == (403, {"error": "pairing_closed"}))
    plain = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    try:
        plain.request("GET", "/api/info")
        plain.getresponse()
        check("no plain http", False)
    except (OSError, http.client.HTTPException):
        check("no plain http", True)

    # A silent client doesn't block the others
    import socket
    silent = [socket.create_connection(("127.0.0.1", PORT)) for _i in range(5)]
    began = time.monotonic()
    check("silent clients", call("/api/info")[0] == 200 and time.monotonic() - began < 2)
    for s in silent:
        s.close()

    # Pairing refused by the user
    on_main(window.on_pair, None)
    session, code = handshake()
    time.sleep(.3)
    check("code shown", window.code_label.get_text().replace(" ", "") == code)
    screenshot(window, "code")
    check("waiting", call("/api/pair/result", {"session": session})[1] == {"status": "waiting"})
    check("second phone", call("/api/pair/start", {"device": "x"})[1] == {"error": "pairing_busy"})
    check("only one exchange", call("/api/pair/exchange", {"session": session, "nonce": "00" * 32})[0] == 409)
    check("wrong session", call("/api/pair/result", {"session": "x"})[0] == 403)
    on_main(window.on_decide, None, False)
    check("rejected", call("/api/pair/result", {"session": session})[1] == {"status": "rejected"})
    check("closed after the answer", call("/api/pair/start", {"device": "x"})[0] == 403)

    # Accepted
    on_main(window.on_pair, None)
    session, code = handshake()
    on_main(window.on_decide, None, True)
    result = call("/api/pair/result", {"session": session})[1]
    check("accepted", result["status"] == "accepted", result)
    token = result["token"]
    check("token given once", call("/api/pair/result", {"session": session})[0] == 403)
    check("token not stored", token not in open(TMP + "/config/pc-remote/devices.json").read())
    screenshot(window, "settings")

    # Applications
    state = call("/api/state")[1]
    check("state", state["apps"] == [{"id": "allowed.desktop", "name": "App allowed"}]
          and state["power"] == ["shutdown", "restart", "suspend"] and state["pending"] is None, state)
    check("json only", call("/api/launch", {"id": "allowed.desktop"}, content_type="text/plain")[0] == 415)
    check("launch", call("/api/launch", {"id": "allowed.desktop"})[0] == 200)
    check("app not in the list", call("/api/launch", {"id": "other.desktop"})[0] == 404)
    check("icon", call("/api/icon?id=allowed.desktop")[1][:4] == b"\x89PNG")
    check("icon of another app", call("/api/icon?id=other.desktop")[0] == 404)
    check("path as app", call("/api/launch", {"id": "../../../usr/bin/id"})[0] == 404)
    time.sleep(1)
    check("started", os.path.exists(TMP + "/allowed-started") and not os.path.exists(TMP + "/other-started"))

    test_updates(app)
    test_wake(app)

    # Power
    done = []
    app.backend.power_control.run = done.append
    check("unknown action", call("/api/power", {"action": "halt"})[0] == 400)
    call("/api/power", {"action": "shutdown"})
    state = call("/api/state")[1]
    check("pending", state["pending"]["action"] == "shutdown" and state["pending"]["remaining"] > 15, state)
    check("warning on the computer", app.power_dialog is not None)
    screenshot(app.power_dialog, "power")
    check("already pending", call("/api/power", {"action": "restart"})[0] == 409)
    call("/api/power/cancel", {})
    check("cancelled by the phone", call("/api/state")[1]["pending"] is None and app.power_dialog is None and not done)
    call("/api/power", {"action": "restart"})
    on_main(app.power_dialog.response, -6)
    check("cancelled on the computer", call("/api/state")[1]["pending"] is None and not done)
    service.POWER_DELAY = 1
    call("/api/power", {"action": "restart"})
    time.sleep(2.2)
    check("restarts", done == ["restart"], done)
    call("/api/power", {"action": "suspend"})
    time.sleep(1.5)
    check("suspends", done == ["restart", "suspend"], done)

    # Permissions
    ident = app.devices.list()[0]["id"]
    test_wallpaper(app, ident)
    test_keyboard(app, ident)
    test_mouse(app)
    on_main(window.refresh)
    on_main(window.present)
    screenshot(window, "permissions")
    app.devices.set_permission(ident, "updates", False)
    check("no updates", call("/api/updates", {"action": "refresh"})[0] == 403 and call("/api/state")[1]["updates"] is None)
    app.devices.set_permission(ident, "power", False)
    check("no power", call("/api/power", {"action": "suspend"})[0] == 403 and call("/api/state")[1]["power"] == []
          and call("/api/state")[1]["wake"] is None)
    app.devices.set_permission(ident, "apps", False)
    check("no apps", call("/api/launch", {"id": "allowed.desktop"})[0] == 403 and call("/api/state")[1]["apps"] == [])
    on_main(window.on_remove_device, None, ident)
    check("removed", call("/api/state")[0] == 401)

    # Settings
    autostart = TMP + "/config/autostart/pc-remote.desktop"
    check("autostart by default", os.path.exists(autostart) is False and not window.autostart_switch.get_active())
    on_main(window.switch.set_active, False)
    try:
        call("/api/info")
        check("off", False)
    except OSError:
        check("off", not os.path.exists(autostart))
    on_main(window.switch.set_active, True)
    check("on again", call("/api/info")[0] == 200 and os.path.exists(autostart) and window.autostart_switch.get_active())
    on_main(window.autostart_switch.set_active, False)
    check("autostart off", not os.path.exists(autostart))
    on_main(window.switch.set_active, False)
    on_main(window.switch.set_active, True)
    check("autostart choice is kept", not os.path.exists(autostart) and call("/api/info")[0] == 200)
    on_main(window.autostart_switch.set_active, True)
    with open(autostart, "a") as f:
        f.write("X-GNOME-Autostart-enabled=false\n")
    check("disabled by the desktop", not module["is_autostart"]())
    on_main(window.autostart_switch.set_active, False)
    on_main(window.autostart_switch.set_active, True)
    check("autostart on", module["is_autostart"]())
    test_tray(app)


def serve(app):
    """Pairs when the file "accept" appears, writes the code in "code" """
    on_main(app.activate_settings)
    app.backend.power_control.run = lambda action: Path(SERVE, action).touch()
    create_wallpapers(app)
    on_main(app.window.on_pair, None)
    Path(SERVE, "ready").touch()
    app.backend.updates.on = True
    app.backend.wake.value, app.backend.wake.time = "magic", None
    percent = 0
    end = time.monotonic() + 100
    while time.monotonic() < end:
        if app.window.code_box.get_visible():
            Path(SERVE, "code").write_text(app.window.code_label.get_text())
            if Path(SERVE, "accept").exists():
                on_main(app.window.on_decide, None, True)
                app.devices.set_permission(app.devices.list()[0]["id"], "keyboard", True)
        uri = on_main(app.backend.wallpaper.settings.get_string, "picture-uri")
        Path(SERVE, "wallpaper").write_text(uri)
        # Turned off and on by the test
        for name in ("off", "on"):
            if Path(SERVE, name).exists():
                Path(SERVE, name).unlink()
                on_main(app.set_enabled, name == "on")
        # An update takes about 5 seconds
        if app.backend.updates.started == ["upgrade", "--ignore=linux-*,foo=1:2"] and percent < 100:
            percent += 2
            app.backend.updates.listed = ""
            app.backend.updates.progress("running" if percent < 100 else "done", percent=percent)
        time.sleep(.1)


def main(app):
    app.backend.updates = FakeUpdates()
    app.backend.wake = FakeWake()
    if not REAL_KEYBOARD:
        app.backend.keyboard = FakeKeyboard()
        app.backend.mouse = FakeMouse()
    try:
        serve(app) if SERVE else test(app)
    except BaseException:
        global failures
        failures += 1
        traceback.print_exc()
    if not SERVE and not failures:
        time.sleep(3)
        check("quit", stopped.is_set())
    print("FAILURES:", failures, flush=True)
    os._exit(1 if failures else 0)


class TestApplication(module["Application"]):
    def show_window(self, *_args):
        self.activate_settings()

    def activate_settings(self):
        if self.window is not None:
            return
        self.window = module["SettingsWindow"](self)
        self.window.connect("destroy", self.on_window_closed)
        self.window.present()


# Pretends to be the panel, or the icon would use the old protocol
Gio.bus_own_name(Gio.BusType.SESSION, "org.x.StatusIconMonitor.test", Gio.BusNameOwnerFlags.NONE, None, None, None)
application = TestApplication()
GLib.timeout_add(500, lambda: threading.Thread(target=main, args=(application,), daemon=True).start())
application.run(["pc-remote", "--service"])
stopped.set()
time.sleep(10)  # the thread ends the process
