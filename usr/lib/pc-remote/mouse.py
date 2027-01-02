"""Moves the pointer of this computer from a phone. Needs X11, like the keyboard."""
import threading

from keyboard import Display, x11_available
from server import ApiError

if Display is not None:
    from Xlib import X
    from Xlib.error import ConnectionClosedError, DisplayError
    from Xlib.ext import xtest

BUTTONS = {"left": 1, "middle": 2, "right": 3}
ACTIONS = ("click", "press", "release")
MAX_MOVE = 10000
MAX_WHEEL = 50
HOLD_TIMEOUT = 5  # seconds without news from the phone


class Mouse:
    def __init__(self):
        self.lock = threading.Lock()
        self.display = None
        self.held = set()
        self.timer = None

    def available(self):
        return x11_available()

    def handle(self, event):
        """Moves, then turns the wheel (up and right are positive), then uses the button"""
        def number(name, limit):
            value = event.get(name, 0)
            if type(value) is not int or abs(value) > limit:
                raise ApiError(400, "bad_request")
            return value

        dx, dy = number("dx", MAX_MOVE), number("dy", MAX_MOVE)
        wheel, hwheel = number("wheel", MAX_WHEEL), number("hwheel", MAX_WHEEL)
        button, action = event.get("button"), event.get("action", "click")
        if button is not None and (button not in list(BUTTONS) or action not in ACTIONS):
            raise ApiError(400, "bad_request")
        if not self.available():
            raise ApiError(409, "not_available")
        with self.lock:
            try:
                if self.display is None:
                    self.held = set()
                    self.display = Display()
                if dx or dy:
                    xtest.fake_input(self.display, X.MotionNotify, True, x=dx, y=dy)
                for count, positive, negative in ((wheel, 4, 5), (hwheel, 7, 6)):
                    for _i in range(abs(count)):
                        self._button(positive if count > 0 else negative, "click")
                if button is not None:
                    self._button(BUTTONS[button], action)
                self.display.sync()
            except (DisplayError, ConnectionClosedError, OSError) as e:
                print("Could not move the pointer:", type(e).__name__)
                self.display = None
                raise ApiError(503, "busy")
            self._watch()

    def _button(self, number, action):
        if action != "release":
            xtest.fake_input(self.display, X.ButtonPress, number)
            self.held.add(number)
        if action != "press" and number in self.held:
            xtest.fake_input(self.display, X.ButtonRelease, number)
            self.held.discard(number)

    def _watch(self):
        """If the phone disappears while it holds a button, the computer would be unusable"""
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if self.held:
            self.timer = threading.Timer(HOLD_TIMEOUT, self.release)
            self.timer.daemon = True
            self.timer.start()

    def release(self):
        with self.lock:
            if self.display is None:
                return
            try:
                for number in list(self.held):
                    self._button(number, "release")
                self.display.sync()
            except (ConnectionClosedError, OSError):
                self.display = None

    def close(self):
        self.release()
        with self.lock:
            if self.timer is not None:
                self.timer.cancel()
            if self.display is not None:
                self.display.close()
                self.display = None
