# OS-specific requirements

## Windows 10 / 11

- **Works out of the box:** capture (mss, or dxcam with DXGI Desktop Duplication), input (`SendInput` via ctypes), windows (user32/DWM), clipboard and the panic hotkey (`RegisterHotKey`).
- **DPI awareness:** ScreenLink calls `SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)` at startup. Capture, window rectangles and cursor positions are then all in **physical pixels**, so clicks land correctly on 125 %, 150 % and mixed-DPI multi-monitor setups.
- **UIPI / elevation:** input and window moves don't reach elevated windows unless ScreenLink itself runs as Administrator. The secure desktop (UAC prompts, Ctrl+Alt+Del, lock screen) can't be captured or controlled; capture errors there are retried automatically.
- **Virtual desktops:** Windows has no public API to switch to desktop *N*. ◀ ▶ sends `Ctrl+Win+Left/Right`. Moving a window to another virtual desktop isn't supported (`to_workspace` returns an error). Windows on other desktops are "cloaked" and hidden from the list.
- **dxcam notes:** it captures one output per instance (monitor 0, "all monitors", falls back to mss). Some hybrid-GPU laptops can only duplicate the output attached to the active GPU; if `capture` errors appear, force `--capture-backend mss`.
- **Firewall:** allow Python on Private networks for LAN use.

## macOS 12+

- **Two permissions are required.** In System Settings → Privacy & Security, enable both for the app that runs Python (Terminal, iTerm, VS Code…), then **restart that app**:
  - **Screen Recording**: without it, frames contain only the wallpaper and the menu bar.
  - **Accessibility**: without it, input and window control silently do nothing.
- Input uses `pynput`, and window management uses AppleScript via System Events (`osascript`). Window ids are `pid:index`, so refresh the list before acting.
- Optional: `pip install pyobjc-framework-Cocoa` gives exact work areas (excluding the menu bar and Dock) for snapping.
- Hotkeys from a Windows/Linux controller: `input.hotkey` maps `ctrl+…` to `cmd+…` on a Mac host, so `ctrl+c` copies. Raw `input.key` events are passed through unchanged.
- Spaces: ◀ ▶ sends `Ctrl+Left/Right`. Enable "Move left/right a space" in Keyboard → Shortcuts → Mission Control.
- Retina: mss and pynput both use points, so mapping stays consistent. The stream resolution is in points unless mss captures at native scale for your setup.
- The panic hotkey uses `pynput` and also needs Accessibility (or Input Monitoring on recent macOS).

## Linux

### X11 (Xorg): full support

```bash
sudo apt install wmctrl xdotool x11-utils xclip      # Debian/Ubuntu
sudo dnf install wmctrl xdotool xprop xclip          # Fedora
```

- Capture: mss (XShm). Input and the panic hotkey: pynput (XTest).
- Windows: wmctrl/xdotool with any EWMH window manager (GNOME on Xorg, KDE/X11, XFCE, Cinnamon, MATE).
- Workspaces: full support. List with `wmctrl -d`, switch to an index, move a window to a workspace.
- Clipboard: xclip or xsel.

### Wayland: limited by design

Wayland compositors don't let ordinary applications read the screen, inject input or move other apps' windows.

- **Capture:** mss sees only XWayland windows, or a black screen. A full solution needs the xdg-desktop-portal ScreenCast API plus PipeWire, which this project doesn't implement.
- **Input:** pynput can't inject into native Wayland apps.
- **Windows:** wmctrl lists only XWayland windows.
- **Clipboard:** works through `wl-clipboard` (`wl-copy` / `wl-paste`).

**Recommended:** log in with "Ubuntu on Xorg" / "Plasma (X11)" on the login screen. To check which session you're in, run `echo $XDG_SESSION_TYPE`. ScreenLink prints a warning on Wayland.

### Headless or remote Linux

Run a virtual X server (`Xvfb :1 -screen 0 1920x1080x24 &` and `export DISPLAY=:1`) or use `--synthetic` for testing.
