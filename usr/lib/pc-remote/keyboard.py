"""Types on this computer what is written on a phone. Needs X11: Wayland doesn't let programs do it."""
import os
import threading
import time

from server import ApiError

try:
    from Xlib import X, XK, Xatom
    from Xlib.display import Display
    from Xlib.error import ConnectionClosedError, DisplayError
    from Xlib.ext import xtest
except ImportError:
    Display = None

MAX_TEXT = 500
KEY_DELAY = .008  # some programs lose keys which come faster
REMAP_DELAY = .1  # for the programs to notice that the keys have changed

# Control characters which can be in the text
CONTROLS = {"\b": "BackSpace", "\t": "Tab", "\n": "Return", "\x1b": "Escape", "\x7f": "Delete"}
KEYS = {"left": "Left", "right": "Right", "up": "Up", "down": "Down", "home": "Home", "end": "End"}


def x11_available():
    return Display is not None and bool(os.environ.get("DISPLAY")) and os.environ.get("XDG_SESSION_TYPE") != "wayland"


def char_keysym(char):
    code = ord(char)
    return code if 0x20 <= code <= 0x7e or 0xa0 <= code <= 0xff else 0x1000000 | code


class Keyboard:
    """
    The layout of the real keyboard may not have a character, or need a combination of keys for it.
    So characters are assigned to keycodes which no key uses, and those are pressed.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.display = None
        self.assigned = {}  # keysym -> keycode, the least recently used first

    def available(self):
        return x11_available()

    def type(self, text):
        if not text or len(text) > MAX_TEXT or any(
                c not in CONTROLS and (not c.isprintable() and c not in "\u00a0\u200d") or 0xd800 <= ord(c) < 0xe000 for c in text):
            raise ApiError(400, "bad_request")
        self._run([CONTROLS.get(c) or char_keysym(c) for c in text])

    def press(self, key):
        if key not in KEYS:
            raise ApiError(400, "bad_request")
        self._run([KEYS[key]])

    def close(self):
        """Leaves the keyboard as it was"""
        with self.lock:
            if self.display is not None:
                try:
                    for keycode in self.assigned.values():
                        self._assign(keycode, X.NoSymbol)
                    self.display.screen().root.delete_property(self.property)
                    self.display.sync()
                    self.display.close()
                except (ConnectionClosedError, OSError):
                    pass
                self.display = None
                self.assigned = {}

    def _run(self, keys):
        if not self.available():
            raise ApiError(409, "not_available")
        with self.lock:
            try:
                if self.display is None:
                    self._connect()
                self._type(keys)
            except (DisplayError, ConnectionClosedError, OSError) as e:
                print("Could not type:", type(e).__name__)
                self.display = None
                raise ApiError(503, "busy")

    def _connect(self):
        self.display = Display()
        self.property = self.display.intern_atom("_PC_REMOTE_KEYCODES")
        self.assigned = {}
        # Free the keycodes left by an instance which was killed
        old = self.display.screen().root.get_full_property(self.property, Xatom.CARDINAL)
        mapping = self._mapping()
        for keycode in old.value if old else ():
            if len(set(mapping.get(keycode, ())) - {X.NoSymbol}) == 1:
                self._assign(keycode, X.NoSymbol)

    def _mapping(self):
        first = self.display.display.info.min_keycode
        rows = self.display.get_keyboard_mapping(first, self.display.display.info.max_keycode - first + 1)
        self.width = len(rows[0])
        return {first + i: list(row) for i, row in enumerate(rows)}

    def _type(self, keys):
        mapping = self._mapping()
        # Changing the layout also resets what was assigned
        self.assigned = {k: c for k, c in self.assigned.items() if mapping[c][0] == k}
        free = [c for c, row in mapping.items() if c > 8 and not any(row)]
        if not free and not self.assigned:
            raise ApiError(409, "not_available")
        controls = {}
        for name in {k for k in keys if isinstance(k, str)}:
            keysym = XK.string_to_keysym(name)
            keycode = next((c for c, row in mapping.items() if row[0] == keysym), None)
            if keycode is None:
                raise ApiError(409, "not_available")
            controls[name] = keycode

        caps = bool(self.display.screen().root.query_pointer().mask & X.LockMask)
        caps_key = next((c for c, row in mapping.items() if row[0] == XK.XK_Caps_Lock), None)
        if caps and caps_key:
            self._press(caps_key)
        try:
            position = 0
            while position < len(keys):
                # As many as fit in the available keycodes, assigned together
                part, needed = position, []
                while part < len(keys):
                    key = keys[part]
                    if not isinstance(key, str) and key not in needed:
                        if len(needed) == len(free) + len(self.assigned):
                            break
                        needed.append(key)
                    part += 1
                self._prepare(needed, free)
                for key in keys[position:part]:
                    self._press(controls[key] if isinstance(key, str) else self.assigned[key])
                position = part
        finally:
            if caps and caps_key:
                self._press(caps_key)

    def _prepare(self, needed, free):
        new = [k for k in needed if k not in self.assigned]
        for keysym in needed:
            if keysym in self.assigned:
                self.assigned[keysym] = self.assigned.pop(keysym)  # now the most recent
        if not new:
            return
        if len(new) > len(free):
            time.sleep(REMAP_DELAY)  # programs may still have to read the keys pressed before
        for keysym in new:
            keycode = free.pop() if free else self.assigned.pop(next(iter(self.assigned)))
            self._assign(keycode, keysym)
            self.assigned[keysym] = keycode
        self.display.screen().root.change_property(self.property, Xatom.CARDINAL, 32, list(self.assigned.values()))
        self.display.sync()
        time.sleep(REMAP_DELAY)

    def _assign(self, keycode, keysym):
        # The same at every level, so that Shift and the current layout don't matter
        self.display.change_keyboard_mapping(keycode, [[keysym] * self.width])

    def _press(self, keycode):
        xtest.fake_input(self.display, X.KeyPress, keycode)
        xtest.fake_input(self.display, X.KeyRelease, keycode)
        self.display.sync()
        time.sleep(KEY_DELAY)
