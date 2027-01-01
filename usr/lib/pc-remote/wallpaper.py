"""Changes the background of the desktop (Cinnamon only)"""
import glob
import hashlib
import os
import secrets
import threading
import xml.etree.ElementTree as ElementTree

from gi.repository import GdkPixbuf, Gio, GLib

from server import ApiError, write_private

SCHEMA = "org.cinnamon.desktop.background"
MAX_PIXELS = 50_000_000
THUMBNAIL_SIZE = 400
MAX_USER_ITEMS = 1000


def identifier(path):
    return hashlib.sha256(path.encode("utf-8", "surrogateescape")).hexdigest()[:16]


class Wallpaper:
    """
    Phones only see what the background settings of Cinnamon show (the backgrounds installed in the
    system and the folders of the user), the last photo they sent and the background there was before.
    """

    def __init__(self, run):
        self.run = run  # runs a function in the main thread
        self.lock = threading.Lock()
        self.directory = os.path.join(GLib.get_user_data_dir(), "pc-remote", "wallpapers")
        self.previous = os.path.join(self.directory, "previous")
        self.lists = [os.path.join(d, "cinnamon-background-properties") for d in GLib.get_system_data_dirs()]
        self.folders = [os.path.join(GLib.get_user_config_dir(), "cinnamon", "backgrounds", "user-folders.lst"),
                        os.path.join(GLib.get_home_dir(), ".cinnamon", "backgrounds", "user-folders.lst")]
        self.types = {mime for f in GdkPixbuf.Pixbuf.get_formats() for mime in f.get_mime_types()}
        self.thumbnails = {}
        source = Gio.SettingsSchemaSource.get_default()
        cinnamon = "X-Cinnamon" in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")
        self.settings = self.slideshow = None
        if cinnamon and source and source.lookup(SCHEMA, True):
            self.settings = Gio.Settings.new(SCHEMA)
            if source.lookup(SCHEMA + ".slideshow", True):
                self.slideshow = Gio.Settings.new(SCHEMA + ".slideshow")

    def available(self):
        return self.settings is not None

    def _current(self):
        try:
            return GLib.filename_from_uri(self.settings.get_string("picture-uri"))[0]
        except GLib.Error:
            return None

    def _system(self):
        """Path -> name of the backgrounds of the system"""
        found = {}
        for directory in self.lists:
            for path in sorted(glob.glob(os.path.join(glob.escape(directory), "*.xml"))):
                try:
                    root = ElementTree.parse(path).getroot()
                except (OSError, ElementTree.ParseError) as e:
                    print("Could not read %s: %s" % (path, e))
                    continue
                for item in root.iter("wallpaper"):
                    filename = (item.findtext("filename") or "").strip()
                    if item.get("deleted") != "true" and filename not in found and os.path.isfile(filename):
                        found[filename] = (item.findtext("name") or "").strip()
        return found

    def _user(self):
        """The pictures in the folders chosen in the settings of Cinnamon, without their subfolders"""
        listed = next((f for f in self.folders if os.path.exists(f)), None)
        if listed is None:
            return []
        found = []
        try:
            with open(listed, encoding="utf-8", errors="surrogateescape") as f:
                folders = [line.rstrip("\n") for line in f]
        except OSError:
            return []
        for folder in folders:
            try:
                names = sorted(os.listdir(folder), key=str.lower) if os.path.isabs(folder) else []
            except OSError:  # removed, or on a disk which isn't connected
                continue
            for name in names:
                path = os.path.join(folder, name)
                if (not name.startswith(".") and Gio.content_type_guess(name.encode("utf-8", "replace").decode(), None)[0] in self.types
                        and path not in found and os.path.isfile(path)):
                    found.append(path)
                    if len(found) == MAX_USER_ITEMS:
                        return found
        return found

    def _photos(self):
        return glob.glob(os.path.join(glob.escape(self.directory), "*.jpg"))

    def _previous(self):
        try:
            with open(self.previous, encoding="utf-8", errors="surrogateescape") as f:
                path = f.read()
            return path if os.path.isfile(path) else None
        except OSError:
            return None

    def _items(self):
        """Path -> (kind, name)"""
        system = self._system()
        photos = self._photos()
        user = [path for path in self._user() if path not in system]
        items = {}
        current = self.run(self._current)
        for path in (current, self._previous()):
            if path and path not in system and path not in photos and path not in user and os.path.isfile(path):
                items[path] = ("previous", "")
        for path in photos:
            items[path] = ("photo", "")
        for path in user:
            # Names may have invalid characters, which JSON can't have
            name = os.path.splitext(os.path.basename(path))[0]
            items[path] = ("user", name.encode("utf-8", "replace").decode())
        for path, name in system.items():
            items[path] = ("system", name)
        return items, current

    def _find(self, ident):
        for path in self._items()[0]:
            if identifier(path) == ident:
                return path
        raise ApiError(404, "not_found")

    def _need(self):
        if not self.available():
            raise ApiError(409, "not_available")

    def get(self):
        self._need()
        items, current = self._items()
        return {
            "items": [{"id": identifier(path), "kind": kind, "name": name} for path, (kind, name) in items.items()],
            "current": identifier(current) if current in items else None,
            "slideshow": self.run(self.slideshow.get_boolean, "slideshow-enabled") if self.slideshow else None,
        }

    def get_thumbnail(self, ident):
        self._need()
        if ident not in self.thumbnails:
            path = self._find(ident)
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, THUMBNAIL_SIZE, THUMBNAIL_SIZE, True)
                pixbuf = pixbuf.apply_embedded_orientation() or pixbuf
                ok, data = pixbuf.save_to_bufferv("jpeg", ["quality"], ["80"])
            except GLib.Error:
                raise ApiError(404, "not_found")
            self.thumbnails[ident] = bytes(data)
        return self.thumbnails[ident]

    def set(self, ident):
        self._need()
        with self.lock:
            self._apply(self._find(ident))

    def set_slideshow(self, enabled):
        """The one of the desktop, with the pictures and the delay chosen in its settings"""
        self._need()
        if self.slideshow is None:
            raise ApiError(409, "not_available")
        with self.lock:
            if enabled:
                self._remember()
            self.run(self._set_slideshow, enabled)

    def _set_slideshow(self, enabled):
        self.slideshow.set_boolean("slideshow-enabled", enabled)
        Gio.Settings.sync()

    def set_photo(self, data):
        """Uses a photo sent by a phone, which replaces the one sent before"""
        self._need()
        self._check(data)
        with self.lock:
            old = self._photos()
            os.makedirs(self.directory, mode=0o700, exist_ok=True)
            # Another name, or the desktop wouldn't notice the change
            path = os.path.join(self.directory, secrets.token_hex(8) + ".jpg")
            try:
                with open(path, "xb") as f:
                    f.write(data)
                self._apply(path)
            except OSError as e:
                print("Could not save the photo:", e.strerror)
                raise ApiError(500, "internal")
            for photo in old:
                os.remove(photo)
                self.thumbnails.pop(identifier(photo), None)

    def _check(self, data):
        """Only valid JPEG images, of a reasonable size"""
        loader = GdkPixbuf.PixbufLoader.new_with_type("jpeg")
        size = []

        def prepared(loader, width, height):
            size.append(width * height)
            loader.set_size(1, 1)  # only to check it, without using much memory

        loader.connect("size-prepared", prepared)
        valid = False
        try:
            valid = loader.write(data)
        except GLib.Error:
            pass
        try:
            valid = loader.close() and valid
        except GLib.Error:
            valid = False
        # The decoder accepts images which are cut, filling them with gray
        if not valid or not data.endswith(b"\xff\xd9") or not size or size[0] > MAX_PIXELS:
            raise ApiError(400, "bad_image")

    def _remember(self, path=None):
        """Before using path: a background chosen on the computer couldn't be found again from the phone"""
        current = self.run(self._current)
        if current and current != path and not any(current in known for known in (self._system(), self._user(), self._photos())):
            write_private(self.previous, current)

    def _apply(self, path):
        self._remember(path)
        self.run(self._set, GLib.filename_to_uri(path, None))

    def _set(self, uri):
        if self.slideshow is not None and self.slideshow.get_boolean("slideshow-enabled"):
            self.slideshow.set_boolean("slideshow-enabled", False)  # it would change it again
        self.settings.set_string("picture-uri", uri)
        if self.settings.get_string("picture-options") == "none":
            self.settings.set_string("picture-options", "zoom")
        Gio.Settings.sync()
