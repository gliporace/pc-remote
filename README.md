# PC Remote

Start applications, type, move the mouse, change the background, install updates, see the status of your Linux computers and turn them on and off from an Android phone.

It's made of a small service for the desktop (Python and GTK, tested on Linux Mint 22.3 Cinnamon) and an Android app.

## Installation

There are no prebuilt packages: build them first, as described in [Development](#development).

- **Computer:** `sudo apt install ./dist/pc-remote_3.6_all.deb`
- **Phone** (Android 8 or later): copy `dist/pc-remote.apk` to the phone and open it.

## Usage

1. On the computer, open **PC Remote** from the menu, turn it on and choose the applications which can be started.
2. Press **Pair a phone**, then choose the computer in the app.
3. The phone and the computer show a code. If it's the same, accept on the computer.

Closing the window leaves PC Remote running, with an icon in the panel: click it to open the window again, or right-click it
to quit. After quitting, phones can't control the computer until PC Remote is opened again. It starts by itself when you log
in, unless you turn off **Start automatically after login**. In its window you can choose what each phone may do, or remove it.
To install updates from the phone, turn on **Allow phones to install updates**: it asks for the password of an administrator once.
The list is the one of Linux Mint's Update Manager, without the updates you ignore there.

### Keyboard and mouse

What you write on the phone is typed right away on the computer, in the window which is in use there. To allow it, tick
**Keyboard and mouse** under the name of the phone in the window of PC Remote: it's off until you choose it. Any character works,
whatever the layout of the keyboard. It needs an X11 session (the default one of Linux Mint) and `python3-xlib`.

The mouse screen works like the touchpad of a laptop:

- move one finger to move the pointer, tap to click, tap with two fingers for the right button
- move two fingers to scroll
- touch and hold, then move, to drag. Or hold the left button below and move with another finger

### Background

Choose one of the backgrounds of the computer, or send a photo of the phone. The list has the same folders as the background
settings of Cinnamon, which usually include your Pictures folder: remove it there if phones shouldn't see it. Subfolders aren't
included. The one there was before stays in the
list, to go back to it. Phones paired with a version before 3.3 need **Background** to be ticked under their name. It needs
Cinnamon. Choosing a background stops its slideshow, which can be started again from the app.

### Turning on the computer

It uses Wake-on-LAN, which needs a network cable. It depends on the hardware, so try it before relying on it:

1. Turn on **Allow phones to turn on this computer**, then open the computer in the app once.
2. Enable Wake-on-LAN in the BIOS/UEFI. It may be called *Wake on LAN*, *Power On By PCI-E* or *Resume by LAN*. Disable *ErP* and *Fast Boot*.
3. Suspend the computer from the app, wait half a minute and press **Turn on**. Then try again after turning it off.

The phone must be in the same network. After turning on, the app says that PC Remote doesn't answer until somebody logs in.

### Turning off

Before turning off or restarting, the computer shows a warning for 20 seconds. It can be cancelled there or on the phone.

If the phone can't reach the computer and the firewall is on, adapt the network to yours and run:

```bash
sudo ufw allow from 192.168.1.0/24 to any port 8770 proto tcp
```

## Limitations

- Everything but turning on needs you to be logged in on the computer.
- Applications start behind the lock screen if the computer is locked.
- Turning off closes the applications without saving.
- If somebody else is logged in too, the system may not allow turning off without a password: the buttons are hidden then.

- Updates need Linux Mint. Flatpak and Cinnamon spices aren't included, and updates which would remove packages are refused:
  use the Update Manager for them. Configuration files you changed are kept.
- “Restart needed” is only shown for new kernels.

## Security

- The connection is encrypted (TLS). Each computer has its own certificate, and the app only trusts the one it paired with.
- Pairing compares a code computed from the certificate, so somebody in the middle is noticed.
- Phones can only start the applications chosen on the computer, never other commands. The exception are those you allow to use
  the keyboard and the mouse: they can do anything you can, so only allow your own.
- What is typed from the phone isn't saved or logged.
- Phones allowed to change the background can see small versions of the pictures in the folders of Cinnamon's background
  settings, often your Pictures folder.
- It runs as your user. Only `pc-remote-update` runs as root, when updates are allowed. It can only refresh the list of
  packages and install updates, and checks by itself that an administrator allowed you.
- When updates are allowed, the other programs you run can start them without a password too.
- Wake-on-LAN has no authentication: when it's enabled, any device in your network can turn on the computer.
- It's meant for your local network: don't expose the port to the Internet.

## Development

- `usr/lib/pc-remote/server.py`: HTTPS/JSON server, pairing and paired phones
- `usr/lib/pc-remote/service.py`: applications, power management, Avahi announcement
- `usr/lib/pc-remote/pc-remote.py`: background process and settings window
- `usr/lib/pc-remote/keyboard.py`, `mouse.py`: type and move the pointer for the phones
- `usr/lib/pc-remote/wallpaper.py`: lists and changes the background (Cinnamon)
- `usr/lib/pc-remote/system_status.py`, `updates.py`, `wake.py`: status of the computer, updates, Wake-on-LAN
- `usr/lib/pc-remote/pc-remote-update`, `pc-remote-admin`: the parts which run as root, through polkit
- `android/`: Kotlin/Compose app

`./build-deb.sh` builds the package into `dist/` (requires `gettext`). The app requires JDK 17+ and the Android SDK 35:
run `cd android && ./gradlew assembleRelease`, then copy `app/build/outputs/apk/release/app-release.apk` to
`dist/pc-remote.apk`. It's signed with your local debug key (`~/.android/debug.keystore`): keep it to install updates.

`dbus-run-session -- tests/test_service.py` tests the service, without actually turning off the computer or installing updates.
See its first lines to test the keyboard too, in a nested display.

## License

GPL-3.0, see [LICENSE](LICENSE). Part of the code comes from
[Hypnotix Remote](https://github.com/gliporace/hypnotix-remote).
