# iPhone Mirroring for Linux

Your iPhone in a window on Linux, with mouse, trackpad and keyboard. It connects by itself and works with iOS 27. No Mac, no jailbreak, no app on the phone.

![Demo: the window connects to the phone, scrolls a Wikipedia page, then "linux mascot" is typed on the computer's keyboard and Tux comes up](docs/demo.gif)

*Real recording. The wait while it connects, about 8 seconds here, is shortened.*

- **Connects by itself.** It opens Control Center, picks this computer and enters the PIN. You only unlock the phone.
- **60 fps picture and sound** over AirPlay.
- **Live touch.** Drag, scroll and swipe with the mouse or two fingers on the trackpad.
- **Live typing.** Your keyboard acts as a hardware keyboard on the phone. Ctrl works as Command.
- **Touch reconnects by itself** when the link to the phone drops.

**Beta.** Tested on one setup: an iPhone 16 on iOS 27.0.1, Arch Linux with Hyprland, AMD graphics. Reports from other setups are welcome.

## Install

On Arch Linux:

```bash
git clone https://github.com/Glitch-spec266/iphone-mirror-linux
cd iphone-mirror-linux
./install.sh
```

The first run builds two programs from source and takes about 10 minutes. It asks for your password only for missing packages and system settings.

Then plug in the phone, unlock it, and run:

```bash
iphone-control setup       # trust this computer, turn on Developer Mode, optional Wi-Fi control
iphone-mirror              # or open "iPhone Mirroring" from your apps
```

The phone and the computer must be on the same network for the picture. The cable is only needed for setup if you turn on Wi-Fi control.

<details>
<summary>Other distributions (not tested)</summary>

Install these first, then run `./install.sh`: git, cmake, a C and C++ compiler, Rust 1.89 or newer, usbmuxd, Avahi, GTK 4 with PyGObject, GStreamer with the base, good, bad and libav plugins, and the development files of OpenSSL, libplist, D-Bus, X11 and GStreamer.

</details>

## Use

| You do | The phone does |
|---|---|
| Click, drag | Tap, drag |
| Scroll or swipe with two fingers | Scroll, turn pages |
| Swipe up from the bottom edge | Home Screen |
| Swipe sideways on the bottom edge | Previous or next app |
| Swipe down from the top right | Control Center |
| Swipe down from the rest of the top | Notification Center |
| Ctrl+C, Ctrl+V, Ctrl+A, Ctrl+Shift+Z | Command+C, V, A, Shift+Z on the phone |

The buttons under the picture are Home, Messages, paste this computer's clipboard, and connect again.

If your network blocks AirPlay, `iphone-mirror --backend screenshots` shows a few pictures a second without sound.

## Let your AI use it

A plugin for Claude Code: the AI taps, types and scrolls on your iPhone while you watch its pointer in the window. It can test your app, do small chores, or clean up the phone with `/iphone:cleanup` (big videos, look-alike photos, unused apps, tracking settings). It asks what may go before it deletes anything.

It works on Linux, macOS and Windows 11. **On macOS and Windows it is new and has not been tried on a real computer yet.** There the window is a page in Chrome, Edge or Safari for watching only, and it needs no AirPlay.

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/).
2. On Linux, run `./install.sh` as above. On macOS and Windows, install iphone-control and follow its setup:

   ```bash
   # macOS
   curl -fsSLo iphone-control-install.sh https://github.com/Derrors/iphone-control/releases/latest/download/install.sh && sh iphone-control-install.sh
   iphone-control
   ```

   ```powershell
   # Windows 11, in PowerShell, not as administrator. It also needs Apple's "Apple Devices" app from the Microsoft Store.
   irm https://github.com/Derrors/iphone-control/releases/latest/download/install.ps1 | iex
   iphone-control
   ```
3. In Claude Code: `/plugin install iphone --marketplace Glitch-spec266/iphone-mirror-linux`
4. For faster taps, set `IPHONE_CONTROL_TAP_KNOWN=1` in `~/.config/iphone-control/env` and run `iphone-control service restart`.

What the AI reads on your screen goes to the AI you use, so close private apps first.

## Limits

- The phone's language must be **English**: the app finds buttons in Control Center by name.
- The phone must stay unlocked, and its screen stays on.
- While the window is open, apps on the phone may not get the microphone or camera. Closing the window gives them back.
- Phone calls are not carried over.

## If something is wrong

```bash
iphone-mirror --doctor     # what is installed and running here
iphone-control doctor      # the link to the phone, with a fix for each problem
```

- **The phone does not find this computer:** same Wi-Fi? Some guest and campus networks block it. A firewall must allow incoming connections from your network.
- **It asks for the PIN again and again:** run `rm ~/.local/share/iphone-mirror/uxplay.*`, then connect again.
- **The picture breaks up in fast scenes:** `sysctl net.core.rmem_max` must show 4194304 or more.

## Security

- **Connect on networks you trust.** The AirPlay name is random for each computer, and the app refuses to connect when it sees two receivers with the same name. But while the window is open, others on the network can see the name, and someone who copies it in the second between that check and the tap could receive your screen.
- The PIN has 4 digits and stays the same, because iOS remembers it. Someone on your network who guesses it could show their own screen in your window while it waits for a phone. It gives no access to your phone.
- The PIN and pairing keys stay in `~/.local/share/iphone-mirror`, readable only by you.
- While the `iphone-control` service runs, programs under your user account can control the phone through it.

## Remove

```bash
rm -r ~/.local/share/iphone-mirror ~/.local/bin/iphone-mirror
rm ~/.local/share/applications/io.github.glitch_spec266.IphoneMirror.desktop
rm -f ~/.config/systemd/user/iphone-control.service.d/iphone-mirror.conf
sudo rm -f /etc/sysctl.d/60-iphone-mirror.conf
```

If the installer also set up `iphone-control` for you, run `iphone-control service uninstall` first, and delete `~/.local/bin/iphone-control` after.

## Credits

This app is the window and the automatic connection. The hard parts are the work of others:

- [UxPlay](https://github.com/FDH2/UxPlay) (GPL-3.0) receives AirPlay. The installer downloads its source and builds it as a separate program. A build newer than 1.73.7 is needed, because that release refuses PINs from iOS 27.
- [iphone-control](https://github.com/Derrors/iphone-control) (MIT) sends touches and keys. The installer builds a version newer than 0.5.5, because live typing was [added after that release](https://github.com/Derrors/iphone-control/pull/437).

Not affiliated with Apple. iPhone and AirPlay are trademarks of Apple Inc.

## License

[MIT](LICENSE). It covers the files in this repository, not UxPlay.
