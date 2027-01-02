#!/usr/bin/python3
"""
PC Remote: lets paired phones start applications and turn off this computer.

There is a single process per user. "pc-remote --service" is started with the
session and stays in the background, "pc-remote" shows its settings. Closing
them leaves an icon in the panel, from which it can be opened again or quit.
"""
import gettext
import json
import os
import socket
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk

try:
    gi.require_version("XApp", "1.0")
    from gi.repository import XApp
except (ImportError, ValueError):
    XApp = None  # no icon in the panel then

from server import DeviceStore, Identity, Pairing, Server, write_private
from service import Announcer, Backend, find_app, local_address

APP = "pc-remote"
gettext.bindtextdomain(APP, str(Path(__file__).resolve().parents[2] / "share" / "locale"))
gettext.textdomain(APP)
_ = gettext.gettext

CONFIG_DIR = os.path.join(GLib.get_user_config_dir(), "pc-remote")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
AUTOSTART_PATH = os.path.join(GLib.get_user_config_dir(), "autostart", "pc-remote.desktop")
WEBSITE = "https://github.com/gliporace/pc-remote"
AUTOSTART = """[Desktop Entry]
Type=Application
Name=PC Remote
Exec=pc-remote --service
Icon=pc-remote
NoDisplay=true
"""


def version():
    """Next to the code in the package, at the top of the repository otherwise"""
    code = Path(__file__).resolve()
    for path in (code.with_name("VERSION"), code.parents[3] / "VERSION"):
        try:
            return path.read_text(encoding="ascii").strip()
        except OSError:
            pass
    return None


def load_config():
    config = {"enabled": False, "port": 8770, "apps": ["hypnotix.desktop"] if find_app("hypnotix.desktop") else []}
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            config.update(json.load(f))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        print("Could not read the settings:", e)
    return config


def is_autostart():
    """Whether it starts after the login. It can also be changed by the settings of the desktop."""
    entry = GLib.KeyFile()
    try:
        entry.load_from_file(AUTOSTART_PATH, GLib.KeyFileFlags.NONE)
    except GLib.Error:
        return False

    def get(key, default):
        try:
            return entry.get_boolean("Desktop Entry", key)
        except GLib.Error:
            return default
    return get("X-GNOME-Autostart-enabled", True) and not get("Hidden", False)


def bold(text):
    label = Gtk.Label(label=text, xalign=0)
    label.get_style_context().add_class("heading")
    return label


class Application(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="org.pcremote.PCRemote", flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        GLib.set_prgname(APP)
        self.window = None
        self.server = None
        self.announcer = None
        self.held = False
        self.error = None
        self.power_dialog = None
        self.tray = None
        self.about = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        Gtk.Window.set_default_icon_name("pc-remote")
        self.config = load_config()
        self.identity = Identity(CONFIG_DIR)
        self.devices = DeviceStore(os.path.join(CONFIG_DIR, "devices.json"))
        self.pairing = Pairing(self.identity.fingerprint, self.devices,
                               lambda name, code: GLib.idle_add(self.on_code, name, code))
        self.backend = Backend(self.config, self.on_pending, self.on_update)
        if XApp is not None:
            self.tray = self.create_tray()
        self.apply()

    def do_command_line(self, command_line):
        if "--service" not in command_line.get_arguments()[1:]:
            self.show_window()
        return 0

    def show_window(self, *_args):
        if self.window is None:
            self.window = SettingsWindow(self)
            self.window.connect("destroy", self.on_window_closed)
        self.window.present()

    def create_tray(self):
        self.tray_menu = Gtk.Menu()
        for text, callback in ((_("Open"), self.show_window), (_("About..."), self.show_about), (_("Quit"), self.on_quit)):
            item = Gtk.MenuItem(label=text)
            item.connect("activate", callback)
            self.tray_menu.append(item)
        self.tray_menu.show_all()
        tray = XApp.StatusIcon()
        tray.set_name(APP)
        tray.set_icon_name("pc-remote-symbolic")  # takes the color of the panel
        tray.set_secondary_menu(self.tray_menu)
        tray.connect("activate", self.on_tray_activate)
        return tray

    def on_tray_activate(self, _tray, button, _time):
        if button == 1:  # the others open the menu
            self.show_window()

    def show_about(self, *_args):
        if self.about is None:
            self.about = self.create_about()
            self.about.connect("response", lambda dialog, _response: dialog.destroy())
            self.about.connect("destroy", self.on_about_closed)
        self.about.present()

    def on_about_closed(self, _dialog):
        self.about = None

    def create_about(self):
        address = local_address() if self.server is not None else None
        lines = [
            _("Control this computer from your phone"),
            "",
            _("Computer: %s") % socket.gethostname(),
            _("Address: %s") % ("%s:%d" % (address, self.config["port"])) if address else _("Disabled"),
            _("Paired phones: %d") % len(self.devices.list()),
        ]
        dialog = Gtk.AboutDialog(program_name="PC Remote", version=version(), comments="\n".join(lines),
                                 logo_icon_name="pc-remote", website=WEBSITE, website_label="github.com/gliporace/pc-remote",
                                 license_type=Gtk.License.GPL_3_0_ONLY)
        dialog.set_title(_("About PC Remote"))
        dialog.set_position(Gtk.WindowPosition.CENTER)
        return dialog

    def on_quit(self, *_args):
        """Really ends the process: phones can't control this computer until it's opened again"""
        self.backend.cancel_power_on_main()
        self.quit()

    def do_shutdown(self):
        self.stop_server()
        self.backend.keyboard.close()
        self.backend.mouse.close()
        Gtk.Application.do_shutdown(self)

    def on_window_closed(self, _window):
        self.window = None
        self.pairing.decide(False)
        self.pairing.close()

    def save(self):
        write_private(CONFIG_PATH, json.dumps(self.config))

    # Server

    def set_enabled(self, enabled):
        self.config["enabled"] = enabled
        self.save()
        if enabled and "autostart" not in self.config:
            self.set_autostart(True)  # what most people want, until they choose
        self.apply()

    def set_autostart(self, autostart):
        self.config["autostart"] = autostart
        self.save()
        if autostart:
            os.makedirs(os.path.dirname(AUTOSTART_PATH), exist_ok=True)
            with open(AUTOSTART_PATH, "w", encoding="utf-8") as f:
                f.write(AUTOSTART)
        elif os.path.exists(AUTOSTART_PATH):
            os.remove(AUTOSTART_PATH)

    def apply(self):
        """Starts or stops the server, according to the settings"""
        self.stop_server()
        self.error = None
        if self.config["enabled"]:
            port = self.config["port"]
            try:
                self.server = Server(port, self.identity, self.backend, self.devices, self.pairing)
                self.server.start()
                self.announcer = Announcer(port, self.identity.fingerprint)
            except OSError as e:
                self.error = _("Could not start on port %d: %s") % (port, e.strerror)
                print(self.error)
        # Without a window, the process lives as long as the server or until the user quits from the icon
        held = self.config["enabled"] or self.tray is not None
        if held and not self.held:
            self.hold()
        elif not held and self.held:
            self.release()
        self.held = held
        if self.tray is not None:
            self.tray.set_tooltip_text("PC Remote" if self.server is not None else "PC Remote (%s)" % _("Disabled"))

    def stop_server(self):
        self.pairing.close()
        if self.announcer is not None:
            self.announcer.stop()
            self.announcer = None
        if self.server is not None:
            self.server.stop()
            self.server = None

    # Events coming from the phones

    def on_code(self, name, code):
        if self.window is not None:
            self.window.show_code(name, code)
            self.window.present()
        else:
            self.pairing.decide(False)
        return False

    def on_pending(self, action, phone):
        """Tells whoever is in front of the computer that it's about to turn off"""
        if self.power_dialog is not None:
            self.power_dialog.destroy()
            self.power_dialog = None
        if action is None:
            return
        text = _("The computer is about to restart") if action == "restart" else _("The computer is about to turn off")
        dialog = Gtk.MessageDialog(message_type=Gtk.MessageType.WARNING, text=text)
        dialog.set_title("PC Remote")
        dialog.format_secondary_text(_("Requested by %s. Save your work, or cancel.") % phone)
        dialog.add_button(_("Cancel"), Gtk.ResponseType.CANCEL)
        dialog.connect("response", lambda *_args: self.backend.cancel_power_on_main())
        dialog.set_keep_above(True)
        dialog.stick()
        dialog.set_position(Gtk.WindowPosition.CENTER)
        dialog.show_all()
        self.power_dialog = dialog

    def on_update(self, phone):
        notification = Gio.Notification.new(_("Installing updates"))
        notification.set_body(_("Requested by %s. Don't turn off the computer.") % phone)
        self.send_notification("updates", notification)
        return False


class SettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="PC Remote", default_width=520, default_height=680)
        self.app = app
        self.timer = 0
        self.connect("destroy", lambda _w: self.stop_timer())

        css = Gtk.CssProvider()
        css.load_from_data(b".heading { font-weight: bold; } .code { font-size: 32px; font-weight: bold; }")
        Gtk.StyleContext.add_provider_for_screen(self.get_screen(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, border_width=18)
        scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scrolled.add(box)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.pack_start(scrolled, True, True, 0)
        self.add(page)

        # Service
        self.switch = Gtk.Switch(active=app.config["enabled"], valign=Gtk.Align.CENTER)
        self.switch.connect("notify::active", self.on_switch)
        row = Gtk.Box(spacing=12)
        row.pack_start(bold(_("Allow paired phones to control this computer")), True, True, 0)
        row.pack_start(self.switch, False, False, 0)
        box.pack_start(row, False, False, 0)
        self.status = Gtk.Label(xalign=0, wrap=True, selectable=True)
        box.pack_start(self.status, False, False, 0)
        self.autostart_switch = Gtk.Switch(active=is_autostart(), valign=Gtk.Align.CENTER)
        self.autostart_handler = self.autostart_switch.connect("notify::active", self.on_autostart_switch)
        row = Gtk.Box(spacing=12)
        row.pack_start(bold(_("Start automatically after login")), True, True, 0)
        row.pack_start(self.autostart_switch, False, False, 0)
        box.pack_start(row, False, False, 0)

        # Pairing
        self.pair_button = Gtk.Button(label=_("Pair a phone"), halign=Gtk.Align.START)
        self.pair_button.connect("clicked", self.on_pair)
        box.pack_start(self.pair_button, False, False, 0)
        self.pair_info = Gtk.Label(xalign=0, wrap=True, no_show_all=True)
        box.pack_start(self.pair_info, False, False, 0)
        self.code_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, no_show_all=True)
        self.code_label = Gtk.Label(xalign=0, visible=True)
        self.code_label.get_style_context().add_class("code")
        buttons = Gtk.Box(spacing=6, visible=True)
        for text, accept in ((_("Yes, pair it"), True), (_("No, it's different"), False)):
            button = Gtk.Button(label=text, visible=True)
            button.connect("clicked", self.on_decide, accept)
            buttons.pack_start(button, False, False, 0)
        self.code_box.pack_start(self.code_label, False, False, 0)
        self.code_box.pack_start(buttons, False, False, 0)
        box.pack_start(self.code_box, False, False, 0)

        # Phones
        box.pack_start(Gtk.Separator(), False, False, 0)
        box.pack_start(bold(_("Paired phones")), False, False, 0)
        self.devices_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.pack_start(self.devices_box, False, False, 0)

        # Updates
        self.updates_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.updates_handler = self.updates_switch.connect("notify::active", self.on_updates_switch)
        row = Gtk.Box(spacing=12)
        row.pack_start(bold(_("Allow phones to install updates")), True, True, 0)
        row.pack_start(self.updates_switch, False, False, 0)
        if app.backend.updates.available():
            box.pack_start(Gtk.Separator(), False, False, 0)
            box.pack_start(row, False, False, 0)
        self.refresh_updates()

        # Wake-on-LAN
        self.wake_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.wake_handler = self.wake_switch.connect("notify::active", self.on_wake_switch)
        self.wake_info = Gtk.Label(xalign=0, wrap=True)
        row = Gtk.Box(spacing=12)
        row.pack_start(bold(_("Allow phones to turn on this computer")), True, True, 0)
        row.pack_start(self.wake_switch, False, False, 0)
        box.pack_start(Gtk.Separator(), False, False, 0)
        box.pack_start(row, False, False, 0)
        box.pack_start(self.wake_info, False, False, 0)
        self.refresh_wake()

        # Applications
        box.pack_start(Gtk.Separator(), False, False, 0)
        box.pack_start(bold(_("Applications which can be started")), False, False, 0)
        self.apps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.pack_start(self.apps_box, False, False, 0)
        button = Gtk.Button(label=_("Add an application"), halign=Gtk.Align.START)
        button.connect("clicked", self.on_add_app)
        box.pack_start(button, False, False, 0)

        # Quit, always visible
        page.pack_start(Gtk.Separator(), False, False, 0)
        if app.tray is not None:
            text = _("Closing this window leaves PC Remote running, with an icon in the panel.")
        else:
            text = _("Closing this window leaves PC Remote running.")
        row = Gtk.Box(spacing=12, border_width=12)
        row.pack_start(Gtk.Label(label=text, xalign=0, wrap=True), True, True, 0)
        button = Gtk.Button(label=_("Quit"), valign=Gtk.Align.CENTER)
        button.connect("clicked", app.on_quit)
        row.pack_start(button, False, False, 0)
        page.pack_start(row, False, False, 0)

        self.show_all()
        self.refresh()

    def refresh(self):
        app = self.app
        if app.error is not None:
            self.status.set_text(app.error)
        elif app.server is not None:
            self.status.set_text(_("Address: %s") % ("%s:%d" % (local_address() or "?", app.config["port"])))
        else:
            self.status.set_text(_("Disabled"))
        self.pair_button.set_sensitive(app.server is not None)

        for child in self.devices_box.get_children() + self.apps_box.get_children():
            child.destroy()
        for device in app.devices.list():
            row = Gtk.Box(spacing=12)
            row.pack_start(Gtk.Label(label=device["name"], xalign=0), True, True, 0)
            row.pack_start(self.remove_button(self.on_remove_device, device["id"]), False, False, 0)
            self.devices_box.pack_start(row, False, False, 0)
            grid = Gtk.Grid(row_spacing=6, column_spacing=12)
            permissions = [("apps", _("Applications")), ("power", _("Turn off")), ("updates", _("Updates"))]
            if app.backend.keyboard.available():
                permissions.append(("keyboard", _("Keyboard and mouse")))
            if app.backend.wallpaper.available():
                permissions.append(("wallpaper", _("Background")))
            for i, (permission, text) in enumerate(permissions):
                check = Gtk.CheckButton(label=text, active=permission in device["permissions"])
                check.connect("toggled", self.on_permission, device["id"], permission)
                if permission == "keyboard":
                    check.set_tooltip_text(_("Lets this phone use any program, as if it were the keyboard and the mouse of this computer."))
                grid.attach(check, i % 3, i // 3, 1, 1)
            self.devices_box.pack_start(grid, False, False, 0)
        for app_id in app.config["apps"]:
            info = find_app(app_id)
            row = Gtk.Box(spacing=12)
            if info is not None and info.get_icon() is not None:
                row.pack_start(Gtk.Image.new_from_gicon(info.get_icon(), Gtk.IconSize.LARGE_TOOLBAR), False, False, 0)
            row.pack_start(Gtk.Label(label=info.get_display_name() if info else app_id, xalign=0), True, True, 0)
            row.pack_start(self.remove_button(self.on_remove_app, app_id), False, False, 0)
            self.apps_box.pack_start(row, False, False, 0)
        for box in (self.devices_box, self.apps_box):
            if not box.get_children():
                box.pack_start(Gtk.Label(label=_("None"), xalign=0), False, False, 0)
            box.show_all()

    def remove_button(self, callback, ident):
        button = Gtk.Button.new_from_icon_name("list-remove-symbolic", Gtk.IconSize.BUTTON)
        button.set_relief(Gtk.ReliefStyle.NONE)
        button.set_tooltip_text(_("Remove"))
        button.connect("clicked", callback, ident)
        return button

    def on_switch(self, switch, _param):
        self.end_pairing()
        self.app.set_enabled(switch.get_active())
        with self.autostart_switch.handler_block(self.autostart_handler):
            self.autostart_switch.set_active(is_autostart())
        self.refresh()

    def on_autostart_switch(self, switch, _param):
        self.app.set_autostart(switch.get_active())

    def refresh_updates(self):
        with self.updates_switch.handler_block(self.updates_handler):
            self.updates_switch.set_active(self.app.backend.updates.allowed())
        self.updates_switch.set_sensitive(True)
        return False

    def on_updates_switch(self, switch, _param):
        allowed = switch.get_active()
        switch.set_sensitive(False)  # until the password has been typed or refused

        def run():
            try:
                self.app.backend.updates.set_allowed(allowed)
            finally:
                GLib.idle_add(self.refresh_updates)

        threading.Thread(target=run, daemon=True).start()

    def refresh_wake(self):
        wake = self.app.backend.wake.get()
        with self.wake_switch.handler_block(self.wake_handler):
            self.wake_switch.set_active(wake["address"] is not None)
        self.wake_switch.set_sensitive(wake["supported"])
        if wake["supported"]:
            text = _("Wake-on-LAN must be enabled in the BIOS too. Then open this computer in the app once.")
        else:
            text = _("It needs a wired connection with Wake-on-LAN.")
        self.wake_info.set_text(text)
        return False

    def on_wake_switch(self, switch, _param):
        enabled = switch.get_active()
        switch.set_sensitive(False)

        def run():
            try:
                self.app.backend.wake.set_enabled(enabled)
                self.app.backend.wake.get()  # not in the main thread
            finally:
                GLib.idle_add(self.refresh_wake)

        threading.Thread(target=run, daemon=True).start()

    def on_permission(self, check, device_id, permission):
        self.app.devices.set_permission(device_id, permission, check.get_active())

    def on_remove_device(self, _button, device_id):
        self.app.devices.remove(device_id)
        self.refresh()

    # Pairing

    def stop_timer(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0

    def end_pairing(self, text=None):
        self.stop_timer()
        self.app.pairing.decide(False)
        self.app.pairing.close()
        self.code_box.hide()
        self.pair_info.set_visible(text is not None)
        self.pair_info.set_text(text or "")

    def on_pair(self, _button):
        self.end_pairing()
        self.app.pairing.open()
        self.pair_info.show()
        self.update_pairing()
        self.timer = GLib.timeout_add_seconds(1, self.update_pairing)

    def update_pairing(self):
        remaining = self.app.pairing.remaining()
        if remaining <= 0:
            self.timer = 0
            self.pair_info.set_text(_("The time is over."))
            return False
        self.pair_info.set_text(_("Open the app on your phone and choose this computer (%d seconds left).") % remaining)
        return True

    def show_code(self, name, code):
        self.stop_timer()
        self.pair_info.set_text(_("Does %s show this code?") % name)
        self.pair_info.show()
        self.code_label.set_text(code[:3] + " " + code[3:])
        self.code_box.show()

    def on_decide(self, _button, accept):
        self.app.pairing.decide(accept)
        self.end_pairing(_("The phone has been paired.") if accept else _("The phone wasn't paired."))
        self.refresh()

    # Applications

    def on_remove_app(self, _button, app_id):
        self.app.config["apps"].remove(app_id)
        self.app.save()
        self.refresh()

    def on_add_app(self, _button):
        dialog = Gtk.Dialog(title=_("Add an application"), transient_for=self, modal=True, default_width=420, default_height=520)
        dialog.add_buttons(_("Cancel"), Gtk.ResponseType.CANCEL, _("Add"), Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        search = Gtk.SearchEntry()
        listbox = Gtk.ListBox(activate_on_single_click=False)
        infos = [i for i in Gio.AppInfo.get_all() if i.should_show() and i.get_id() not in self.app.config["apps"]]
        for info in sorted(infos, key=lambda i: i.get_display_name().lower()):
            row = Gtk.ListBoxRow()
            row.app_id = info.get_id()
            row.name = info.get_display_name().lower()
            content = Gtk.Box(spacing=12, border_width=6)
            if info.get_icon() is not None:
                content.pack_start(Gtk.Image.new_from_gicon(info.get_icon(), Gtk.IconSize.LARGE_TOOLBAR), False, False, 0)
            content.pack_start(Gtk.Label(label=info.get_display_name(), xalign=0), True, True, 0)
            row.add(content)
            listbox.add(row)
        listbox.set_filter_func(lambda row: search.get_text().strip().lower() in row.name)
        search.connect("search-changed", lambda _entry: listbox.invalidate_filter())
        listbox.connect("row-activated", lambda *_args: dialog.response(Gtk.ResponseType.OK))
        scrolled = Gtk.ScrolledWindow()
        scrolled.add(listbox)
        area = dialog.get_content_area()
        area.set_spacing(6)
        area.pack_start(search, False, False, 0)
        area.pack_start(scrolled, True, True, 0)
        area.show_all()
        response = dialog.run()
        row = listbox.get_selected_row()
        if response == Gtk.ResponseType.OK and row is not None:
            self.app.config["apps"].append(row.app_id)
            self.app.save()
            self.refresh()
        dialog.destroy()


if __name__ == "__main__":
    sys.exit(Application().run(sys.argv))
