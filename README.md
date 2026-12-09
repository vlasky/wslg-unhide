# wslg-unhide

Brings back WSLg windows that have vanished from the Windows taskbar after sleep, closing the
lid, undocking or a display change, without restarting the app.

## The problem

A Linux GUI app under WSLg keeps running, but its window is no longer on screen or in the
taskbar, and nothing on the Windows side can bring it back. Typically this happens after the
laptop sleeps or is undocked with the window minimised.

## Cause

WSLg shows Linux windows through an RDP connection: `msrdc.exe` on Windows talks to Weston in
the WSLg system distro, and each Linux window has a matching window on the Windows side. When
that connection drops and comes back (for example after sleep or closing the lid), Weston rebuilds
the Windows-side windows. In the WSLg Weston build (weston-mirror, checked at `a7e35fd`, WSLg
1.0.79, and still the same at `7fbf693`):

1. On disconnect, `rdp_rail_peer_context_free()` destroys every window's RAIL state
   (`rdp_rail_destroy_window()` frees it and sets `surface->backend_state = NULL`).
1. On reconnect, `rdp_rail_sync_window_status()` recreates windows only for views in
   `compositor->view_list`.
1. A minimised window's view sits in the shell's `minimized_layer`, which is never added to the
   compositor's layer list, so it is not in `view_list` and gets no new window.

The window then has no taskbar button, so Windows cannot restore it, and the shell's own restore
path returns early because the RAIL state is gone.

Reported upstream as [microsoft/wslg#1538](https://github.com/microsoft/wslg/issues/1538).

## What the tool does

`wslg-unhide` attaches `gdb` to Weston in the WSLg system distro. For every surface in the
minimised layer that has no Windows-side window, it does what Weston's reconnect code does for
visible windows: it recreates the window for the surface and its subsurfaces
(`rdp_rail_create_window`) and requests its icon. It then unminimises the window through the
shell (`shell_backend_request_window_restore`). The window comes back restored, not minimised.

If the window's monitor was removed while it was minimised (undocking), Weston leaves it where
it was, because it repositions only visible windows, and its surface may still point at the
destroyed output. Restored as it is, such a window is off every monitor: it has a taskbar
button but cannot be reached. The tool first moves it onto the first remaining monitor, as the
shell does for visible windows, so that it comes back somewhere you can see and click it. Popups
and other child views in the minimised layer are left alone: they come back with their
window.

Safeguards:

- It acts only when Weston's main thread is idle in its event loop (`epoll_wait` inside
  `wl_event_loop_dispatch` inside `wl_display_run`); otherwise it detaches and tries again, up to
  5 times.
- Weston's binaries ship without debug info, so the struct offsets are derived from the
  weston-mirror source at the exact commit WSLg reports in `/mnt/wslg/versions.txt`, compiled
  with `-g`, and cached under `~/.cache/wslg-unhide/`. Before anything else, each offset is
  checked against an instruction in the running Weston's machine code that uses it (for
  example, a load from the register holding the surface argument, or a store of a known
  constant). The two offsets that are 0 cannot be checked that way; instead, each surface is
  cross-checked through libwayland before anything is called on it. In testing, changing any
  one of the 26 offsets used for restoring windows made the tool refuse to run; changing any of
  the 13 used by `--wake` made it either refuse or skip the window. These checks make a wrong offset after a
  WSL update very unlikely to go unnoticed, but they are not a proof.
- Functions are resolved within their own library and called by address, because some names
  exist in more than one of Weston's libraries.
- `gdb` runs with `unwindonsignal`, so a fault inside a called function is unwound rather than
  left pending in Weston.

## Usage

```
wslg-unhide --dry-run   # list stranded windows, change nothing
wslg-unhide             # restore them
wslg-unhide --wake      # wake windows that ignore clicks after being restored (see below)
wslg-unhide --clean     # delete the cached offsets (rebuilt on the next run)
```

`--dry-run` lists windows that `--wake` would fix as `STUCK`.

Cached offsets for older Weston builds are deleted automatically when a new build is cached.

All Linux GUI windows freeze for a second or two while `gdb` is attached.

## Requirements

- WSL with WSLg, x86_64.
- In your distro, only the first time for each Weston build: `git`, `gcc`, `gdb`,
  `wayland-scanner`, `pkg-config`, `wayland-protocols`, and the headers for wayland-server,
  pixman-1 and xkbcommon
  (`sudo apt install git gcc gdb pkg-config libwayland-bin libwayland-dev wayland-protocols libpixman-1-dev libxkbcommon-dev`).
- In the WSLg system distro: `gdb`. The tool installs it with `tdnf` if it is missing. The
  system distro is reset by `wsl --shutdown`, so this does not persist.

## Tested

- WSL 3.0.5.0, WSLg 1.0.79 (Weston `a7e35fd`), Windows 11 25H2 (build 26200), Chrome 158 with
  `--ozone-platform=wayland`.
- Reproduced by minimising the window and then forcing a reconnect by killing the WSLg
  `msrdc.exe`; the window was stranded, and `wslg-unhide` restored it. The same calls, made by hand
  in `gdb`, recovered a window stranded by undocking and closing the lid overnight.
- After the restore, maximising, restoring and resizing the window from Windows worked normally.
- A window that was maximised before it was minimised came back maximised.
- `--wake`: a maximised Chrome window, minimised and restored from the taskbar so that it
  ignored clicks, was listed as `STUCK`, and after `--wake` responded to clicks while still
  maximised.
- Also restored a window after undocking and forcing a reconnect, with only the laptop screen
  left. That window came back off-screen (Weston had it at (218,68); the only monitor covered
  (917,1080)-(2837,2280)), which is why the tool now moves such windows first. A later run of
  the same steps did not reproduce it: the window was minimised on the Windows side, but Weston
  did not have it minimised, so the reconnect recreated it as a normal window and the tool had
  nothing to do.
- Tested the code that moves a window back onto a monitor by recreating the off-screen case
  directly: with Chrome minimised and only the laptop screen connected, its view was moved to
  (218,68) with gdb and a reconnect forced. The tool reported the window off every monitor,
  moved it to (1397,1380), and restored it; Windows placed it at (320,200) on the laptop
  screen (the same position, scaled), and it responded to clicks.
- Not tested: a real undock that leaves a minimised window off-screen (the case above was
  recreated by hand), X11 (Xwayland) apps, other Wayland apps,
  windows with subsurfaces or popups, several stranded windows at once, and the retry path
  when Weston is busy.

## Risks

Calling functions inside a live compositor is intrusive. If Weston crashed, every Linux GUI app
would lose its display connection and exit. The checks above are there to make that unlikely,
not impossible. Use `--dry-run` first if in doubt.

Do not kill `wslg-unhide` or its `gdb` while it runs: if `gdb` dies in the middle of a call into
Weston, Weston is left inside a call frame set up by `gdb` and will probably crash (not tested). A run normally takes a
couple of seconds.

The restored window may not have keyboard focus until you click it.

## Windows that ignore clicks after a restore (`--wake`)

A separate bug, [microsoft/wslg#1539](https://github.com/microsoft/wslg/issues/1539): with Chrome
on Wayland (`--ozone-platform=wayland`), a window that was maximised, minimised and then
restored ignores clicks, whether it was restored by this tool or simply from the taskbar.
When the window is minimised, Chrome acknowledges the "deactivated" configure without
committing a new frame. libweston-desktop then compares later state changes with the stale
committed state rather than the acknowledged one, so it decides that activating the window
again needs no configure, and Chrome never learns it is active. The fix is
[microsoft/weston-mirror#185](https://github.com/microsoft/weston-mirror/pull/185).

`wslg-unhide --wake` finds visible windows in that state and makes Weston compare with the
acknowledged state, as the fix does; if the window should be active, Weston then sends the
configure it is missing. Clicking the window activates it again, and it stays maximised. The
libweston-desktop offsets it uses are checked against the functions each window actually
uses, so a window with a different layout (such as the legacy xdg-shell-v6 protocol) is
skipped. Without the tool, un-maximising the window (or dragging it by its title bar) also
makes it respond.
