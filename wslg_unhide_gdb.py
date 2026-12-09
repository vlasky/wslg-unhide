# Runs inside gdb, attached to WSLg's weston (system distro).
#
# Finds Wayland windows that were minimized when the RDP client (msrdc.exe) reconnected.
# rdp_rail_peer_context_free() frees every window's RAIL state on disconnect, and
# rdp_rail_sync_window_status() recreates windows only for views in compositor->view_list,
# which excludes the shell's minimized_layer. Such windows end up with no RDP window, so
# they have no taskbar button and cannot be restored from Windows.
#
# For each stranded window this gives it a live output if its monitor was removed, does what
# rdp_rail_sync_window_status() would have done (rdp_rail_create_window for the surface and
# its subsurfaces, plus an icon request), then unminimizes it through the shell
# (shell_backend_request_window_restore). Child views in the minimized layer (popups) are
# left alone; they come back with their window.
#
# Struct offsets come from a JSON file that the wrapper derives from the weston source at the
# running commit. verify_offsets() checks them against the operands in the running binary's
# machine code, and surfaces are cross-checked through libwayland before anything is called
# on them.
#
# Parameters come from gdb convenience variables: $dry_run (1 = report only), $out_path,
# $offsets_path. Output lines starting with ERROR:/FAILED: mean failure, RETRY: means weston
# was busy and the wrapper should attach again.

import json
import re

import gdb

with open(gdb.parse_and_eval("$offsets_path").string()) as f:
    OFF = json.load(f)
SURFACE_RESOURCE = OFF["weston_surface.resource"]
SURFACE_COMPOSITOR = OFF["weston_surface.compositor"]
SURFACE_WIDTH = OFF["weston_surface.width"]
SURFACE_HEIGHT = OFF["weston_surface.height"]
SURFACE_BACKEND_STATE = OFF["weston_surface.backend_state"]
SURFACE_ROLE_NAME = OFF["weston_surface.role_name"]
SURFACE_SUBSURFACE_LIST = OFF["weston_surface.subsurface_list"]
SUBSURFACE_SURFACE = OFF["weston_subsurface.surface"]
SUBSURFACE_PARENT_LINK = OFF["weston_subsurface.parent_link"]
VIEW_SURFACE = OFF["weston_view.surface"]
VIEW_LAYER_LINK = OFF["weston_view.layer_link"]
VIEW_GEOMETRY_X = OFF["weston_view.geometry.x"]
VIEW_GEOMETRY_Y = OFF["weston_view.geometry.y"]
SHSURF_SHELL = OFF["shell_surface.shell"]
SHELL_MINIMIZED_VIEW_LIST = OFF["desktop_shell.minimized_layer.view_list"]
RAIL_WINDOW_ID = OFF["weston_surface_rail_state.window_id"]
RAIL_SHOWSTATE = OFF["weston_surface_rail_state.showState"]
RAIL_SHOWSTATE_REQUESTED = OFF["weston_surface_rail_state.showState_requested"]
RAIL_ERROR = OFF["weston_surface_rail_state.error"]
SURFACE_OUTPUT = OFF["weston_surface.output"]
COMPOSITOR_OUTPUT_LIST = OFF["weston_compositor.output_list"]
OUTPUT_LINK = OFF["weston_output.link"]
OUTPUT_X = OFF["weston_output.x"]
OUTPUT_Y = OFF["weston_output.y"]
OUTPUT_WIDTH = OFF["weston_output.width"]
OUTPUT_HEIGHT = OFF["weston_output.height"]
DISPLAY_RUN = (
    0x8  # struct wl_display.run (libwayland-server), checked in verify_offsets()
)
RDP_WINDOW_HIDE = 0
RDP_WINDOW_SHOW_MINIMIZED = 2

MAX_OBJECT_ID = 400  # object ids probed per client when looking for a desktop surface
MAX_LIST = 10000

dry_run = int(gdb.parse_and_eval("$dry_run")) != 0
out_path = gdb.parse_and_eval("$out_path").string()
log = []


class Busy(Exception):
    """weston was not idle in its event loop when gdb attached."""


def ev(expr):
    return int(gdb.parse_and_eval(expr))


def ptr(addr):
    return ev(f"*(unsigned long*){addr}")


def u32(addr):
    return ev(f"*(unsigned int*){addr}")


def i32(addr):
    return ev(f"*(int*){addr}")


def f32(addr):
    return float(gdb.parse_and_eval(f"*(float*){addr}"))


def u8(addr):
    return ev(f"*(unsigned char*){addr}")


def cstr(addr):
    return gdb.parse_and_eval(f"(const char*){addr}").string() if addr else None


def run(cmd):
    gdb.execute(cmd, to_string=True)


# Function names are not unique across weston's libraries (set_minimized is in both
# rdprail-shell.so and libweston-desktop), so every function is resolved within its library
# and called through its address.
LIBS = {
    "shell": "/rdprail-shell.so",
    "rdp": "/rdp-backend.so",
    "desktop": "/libweston-desktop-9.so.0",
    "weston": "/libweston-9.so.0",
    "wayland": "/libwayland-server.so.0",
    "libc": "/libc.so.6",
}
FUNCS = {
    "set_minimized": "shell",
    "get_shell_surface": "shell",
    "shell_backend_request_window_icon": "shell",
    "shell_backend_request_window_restore": "shell",
    "rdp_rail_create_window": "rdp",
    "rdp_rail_sync_window_status": "rdp",
    "weston_surface_is_desktop_surface": "desktop",
    "weston_compositor_wake": "weston",
    "weston_compositor_damage_all": "weston",
    "weston_compositor_schedule_repaint": "weston",
    "weston_output_move": "weston",
    "weston_output_set_position.part": "weston",
    "weston_view_set_position": "weston",
    "weston_view_update_transform": "weston",
    "wl_display_run": "wayland",
    "wl_display_get_client_list": "wayland",
    "wl_client_from_link": "wayland",
    "wl_client_get_object": "wayland",
    "wl_client_get_credentials": "wayland",
    "wl_resource_get_class": "wayland",
    "wl_resource_get_user_data": "wayland",
    "wl_resource_get_client": "wayland",
    "malloc": "libc",
    "free": "libc",
}
ADDR = {}


def resolve_functions():
    ranges = {}
    for line in gdb.execute("info sharedlibrary", to_string=True).splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0].startswith("0x"):
            for key, suffix in LIBS.items():
                if parts[-1].endswith(suffix):
                    ranges[key] = (int(parts[0], 16), int(parts[1], 16))
    for name, lib in FUNCS.items():
        if lib not in ranges:
            raise RuntimeError(f"library {LIBS[lib]} not loaded in weston")
        lo, hi = ranges[lib]
        out = gdb.execute(f"info functions ^{name}$", to_string=True)
        hits = {
            int(w, 16)
            for w in out.split()
            if w.startswith("0x") and lo <= int(w, 16) < hi
        }
        if len(hits) != 1:
            raise RuntimeError(
                f"{name}: expected one definition in {LIBS[lib]}, found {len(hits)}"
            )
        ADDR[name] = hits.pop()


def fn(name, ret, *args):
    """Expression calling function `name` (resolved per library) with C return type `ret`."""
    sig = ", ".join(["unsigned long"] * len(args))
    return f"(({ret}(*)({sig})){ADDR[name]})({', '.join(str(a) for a in args)})"


def call(name, *args):
    run("call (void)" + fn(name, "void", *args))


def check_idle():
    """Only act when weston's main thread is blocked in epoll_wait inside its event loop.

    Anywhere else (inside malloc, halfway through a list update or an RDP paint), calling
    weston's functions could corrupt its state.
    """
    frames = []
    frame = gdb.selected_frame()
    while frame is not None and len(frames) < 3:
        frames.append(frame)
        frame = frame.older()
    names = [f.name() or "?" for f in frames]
    if names != ["epoll_wait", "wl_event_loop_dispatch", "wl_display_run"]:
        raise Busy("weston main thread not idle: " + " <- ".join(names))
    return frames[2]


def verify_offsets():
    """Check the source-derived offsets against the running binary's machine code.

    Each offset must appear in an instruction whose form pins down what it accesses: a load
    from the register that holds the surface argument under the x86-64 calling convention, a
    compare or store with a known constant, or a lea of a list head. Offset 0 fields
    (weston_surface.resource, weston_view.surface) cannot be checked this way; surfaces are
    cross-checked at runtime instead (checked_surface()).
    """
    o = {k: f"{v:#x}" for k, v in OFF.items()}
    o["display.run"] = f"{DISPLAY_RUN:#x}"
    minimized = f"0x{RDP_WINDOW_SHOW_MINIMIZED:x}"
    expected = {
        "set_minimized": {  # surface in %rdi
            "surface->backend_state": rf"mov\s+{o['weston_surface.backend_state']}\(%rdi\),%r",
            "rail_state->showState": rf"mov\s+{o['weston_surface_rail_state.showState']}\(%\w+\),%e",
            "rail_state->showState_requested = MINIMIZED": (
                rf"movl\s+\${minimized},{o['weston_surface_rail_state.showState_requested']}\(%"
            ),
            "shsurf->shell": rf"mov\s+{o['shell_surface.shell']}\(%\w+\),%r",
            "&view->layer_link": rf"lea\s+{o['weston_view.layer_link']}\(%\w+\),%",
            "&shell->minimized_layer.view_list": (
                rf"lea\s+{o['desktop_shell.minimized_layer.view_list']}\(%\w+\),%rdi"
            ),
        },
        "shell_backend_request_window_restore": {
            "rail_state->showState == MINIMIZED": (
                rf"cmpl\s+\${minimized},{o['weston_surface_rail_state.showState']}\(%"
            ),
        },
        "rdp_rail_create_window": {  # surface in %rsi
            "surface->compositor": rf"mov\s+{o['weston_surface.compositor']}\(%rsi\),%r",
            "surface->backend_state": rf"mov\s+{o['weston_surface.backend_state']}\(%rsi\),%r",
            "surface->width": rf"mov\s+{o['weston_surface.width']}\(%rsi\),%",
            "surface->height": rf"mov\s+{o['weston_surface.height']}\(%rsi\),%",
            "surface->role_name (to strcmp)": rf"mov\s+{o['weston_surface.role_name']}\(%\w+\),%rdi",
            "rail_state->window_id = window_id": (
                rf"mov\s+%eax,{o['weston_surface_rail_state.window_id']}\(%"
            ),
            "rail_state->error = true": rf"movb\s+\$0x1,{o['weston_surface_rail_state.error']}\(%",
            "surface->output (to to_client_coordinate)": (
                rf"mov\s+{o['weston_surface.output']}\(%\w+\),%rsi"
            ),
        },
        "rdp_rail_sync_window_status": {
            "&surface->subsurface_list": rf"lea\s+{o['weston_surface.subsurface_list']}\(%\w+\),%",
            "container_of(parent_link)": rf"lea\s+-{o['weston_subsurface.parent_link']}\(%",
            "sub->surface (to create_window)": (
                rf"mov\s+{o['weston_subsurface.surface']}\(%\w+\),%rsi"
            ),
        },
        "weston_compositor_schedule_repaint": {  # compositor in %rdi
            "&compositor->output_list": rf"lea\s+{o['weston_compositor.output_list']}\(%rdi\)",
            "container_of(output->link)": rf"lea\s+-{o['weston_output.link']}\(%",
        },
        "weston_view_set_position": {  # view in %rdi, x in %xmm0, y in %xmm1
            "view->geometry.x == x": rf"ucomiss\s+{o['weston_view.geometry.x']}\(%rdi\),%xmm0",
            "view->geometry.y == y": rf"ucomiss\s+{o['weston_view.geometry.y']}\(%rdi\),%xmm1",
        },
        "weston_output_move": {  # output in %rdi, x in %esi, y in %edx
            "output->x = x": rf"mov\s+%esi,{o['weston_output.x']}\(%rdi\)",
            "output->y = y": rf"mov\s+%edx,{o['weston_output.y']}\(%rdi\)",
        },
        "weston_output_set_position.part": {  # region init: width, height are args 4, 5
            "output->width": rf"mov\s+{o['weston_output.width']}\(%\w+\),%ecx",
            "output->height": rf"mov\s+{o['weston_output.height']}\(%\w+\),%r8d",
        },
        "wl_display_run": {
            "display kept in %rbx": r"mov\s+%rdi,%rbx",
            "wl_display->run": rf"{o['display.run']}\(%rbx\)",
        },
    }
    missing = []
    for func, patterns in expected.items():
        asm = gdb.execute(f"disassemble {ADDR[func]}", to_string=True)
        missing += [
            f"{func}: {name}"
            for name, pat in patterns.items()
            if not re.search(pat, asm)
        ]
    if missing:
        raise RuntimeError(
            "offsets do not match the running binary: " + "; ".join(missing)
        )


def wl_list(head, max_items=MAX_LIST):
    node = ptr(head + 8)  # wl_list.next
    n = 0
    while node != head:
        if n >= max_items:
            raise RuntimeError(f"list at {head:#x} longer than {max_items}")
        yield node
        node = ptr(node + 8)
        n += 1


def client_pid(client, buf):
    call("wl_client_get_credentials", client, buf, buf + 4, buf + 8)
    return i32(buf)


def find_shell(display):
    clients = ev(fn("wl_display_get_client_list", "unsigned long", display))
    for link in wl_list(clients):
        client = ev(fn("wl_client_from_link", "unsigned long", link))
        for oid in range(1, MAX_OBJECT_ID + 1):
            res = ev(fn("wl_client_get_object", "unsigned long", client, oid))
            if not res:
                continue
            if (
                cstr(ev(fn("wl_resource_get_class", "unsigned long", res)))
                != "wl_surface"
            ):
                continue
            surf = ev(fn("wl_resource_get_user_data", "unsigned long", res))
            if not surf or not ev(
                fn("weston_surface_is_desktop_surface", "unsigned char", surf)
            ):
                continue
            shsurf = ev(fn("get_shell_surface", "unsigned long", surf))
            if shsurf:
                return ptr(shsurf + SHSURF_SHELL), ptr(surf + SURFACE_COMPOSITOR)
    raise RuntimeError("no client has a desktop surface (no Linux GUI windows open?)")


def checked_surface(surf, compositor):
    """True if surf is a live weston_surface: right compositor, and its wl_resource maps back."""
    if ptr(surf + SURFACE_COMPOSITOR) != compositor:
        return False
    res = ptr(surf + SURFACE_RESOURCE)
    if not res or ev(fn("wl_resource_get_user_data", "unsigned long", res)) != surf:
        return False
    return cstr(ev(fn("wl_resource_get_class", "unsigned long", res))) == "wl_surface"


def minimized_views(shell):
    """(view, surface) pairs in the shell's minimized layer."""
    pairs = []
    for node in wl_list(shell + SHELL_MINIMIZED_VIEW_LIST):
        view = node - VIEW_LAYER_LINK
        pairs.append((view, ptr(view + VIEW_SURFACE)))
    return pairs


def minimized_surfaces(shell):
    return [surf for _, surf in minimized_views(shell)]


def outputs(compositor):
    return [node - OUTPUT_LINK for node in wl_list(compositor + COMPOSITOR_OUTPUT_LIST)]


def on_live_output(view, live):
    """True if the view's position is inside one of the live outputs, the same test the
    shell's shell_reposition_view_on_output_change() makes for visible views."""
    x = f32(view + VIEW_GEOMETRY_X)
    y = f32(view + VIEW_GEOMETRY_Y)
    for out in live:
        ox, oy = i32(out + OUTPUT_X), i32(out + OUTPUT_Y)
        if ox <= x < ox + i32(out + OUTPUT_WIDTH) and oy <= y < oy + i32(
            out + OUTPUT_HEIGHT
        ):
            return True
    return False


def rehome(view, surf, compositor):
    """Move the view onto a live output if its monitor was removed while it was minimized
    (undocking). Weston repositions and reassigns outputs only for visible views, so a
    minimized view keeps a position on the removed monitor, and its surface may keep a
    pointer to the destroyed output. Does what the shell does for visible views: move the
    view to the first output, then update its transform, which reassigns the output.
    Returns False if no live output can be assigned."""
    live = outputs(compositor)
    if not live:
        return False
    if ptr(surf + SURFACE_OUTPUT) in live and on_live_output(view, live):
        return True
    first = live[0]
    x = i32(first + OUTPUT_X) + i32(first + OUTPUT_WIDTH) // 4
    y = i32(first + OUTPUT_Y) + i32(first + OUTPUT_HEIGHT) // 4
    old = f"({f32(view + VIEW_GEOMETRY_X):.0f},{f32(view + VIEW_GEOMETRY_Y):.0f})"
    addr = ADDR["weston_view_set_position"]
    run(f"call ((void(*)(unsigned long, float, float)){addr})({view}, {x}.0, {y}.0)")
    call("weston_view_update_transform", view)
    log.append(
        f"surface={surf:#x}: was at {old}, off every monitor; moved to ({x},{y})"
    )
    return ptr(surf + SURFACE_OUTPUT) in outputs(compositor) and on_live_output(
        view, live
    )


def needs_window(surf):
    """Same test as rdp_rail_sync_window_status(): no RAIL state or no window id."""
    rail = ptr(surf + SURFACE_BACKEND_STATE)
    return not rail or u32(rail + RAIL_WINDOW_ID) == 0


def classify(surf):
    """'ok' (minimized with a taskbar window), 'stranded', 'hidden' (window exists but was never
    shown, e.g. after an interrupted run) or 'failed' (weston gave up on this window)."""
    rail = ptr(surf + SURFACE_BACKEND_STATE)
    if not rail:
        return "stranded"
    if u8(rail + RAIL_ERROR):
        return "failed"
    if u32(rail + RAIL_WINDOW_ID) == 0:
        return "stranded"
    if u32(rail + RAIL_SHOWSTATE) == RDP_WINDOW_HIDE:
        # RDP window created but never shown. A window minimized normally has showState
        # MINIMIZED, or still SHOW until the next repaint applies showState_requested.
        return "hidden"
    return "ok"


def create_windows(surf):
    """Recreate the RDP window for surf and its subsurfaces, as rdp_rail_sync_window_status()
    does for visible views. Returns the window id, or 0 on failure."""
    if needs_window(surf):
        call("rdp_rail_create_window", 0, surf)
        if needs_window(surf):
            return 0
        call("shell_backend_request_window_icon", surf)
        for node in wl_list(surf + SURFACE_SUBSURFACE_LIST):
            sub_surf = ptr(node - SUBSURFACE_PARENT_LINK + SUBSURFACE_SURFACE)
            if sub_surf != surf and needs_window(sub_surf):
                call("rdp_rail_create_window", 0, sub_surf)
    return u32(ptr(surf + SURFACE_BACKEND_STATE) + RAIL_WINDOW_ID)


def restore(surf, shell):
    rail = ptr(surf + SURFACE_BACKEND_STATE)
    # restore() unminimizes only if the RAIL state says minimized; a recreated one says hidden
    run(
        f"set var *(unsigned int*){rail + RAIL_SHOWSTATE} = {RDP_WINDOW_SHOW_MINIMIZED}"
    )
    call("shell_backend_request_window_restore", surf)
    # The RDP window really is hidden; saying so makes weston's next window update take the
    # hidden -> shown path, which also sends the window's min/max size to Windows.
    run(f"set var *(unsigned int*){rail + RAIL_SHOWSTATE} = {RDP_WINDOW_HIDE}")
    return surf not in minimized_surfaces(shell)


def main():
    resolve_functions()
    display_frame = check_idle()
    verify_offsets()
    display = int(display_frame.read_register("rbx"))
    if i32(display + DISPLAY_RUN) != 1:
        raise RuntimeError("wl_display_run frame found but display->run != 1")
    shell, compositor = find_shell(display)
    log.append(f"display={display:#x} shell={shell:#x} compositor={compositor:#x}")

    todo = []
    buf = ev(fn("malloc", "unsigned long", 16))
    try:
        for view, surf in minimized_views(shell):
            if not checked_surface(surf, compositor):
                raise RuntimeError(
                    f"minimized layer entry {surf:#x} is not a valid surface"
                )
            res = ptr(surf + SURFACE_RESOURCE)
            pid = client_pid(
                ev(fn("wl_resource_get_client", "unsigned long", res)), buf
            )
            role = cstr(ptr(surf + SURFACE_ROLE_NAME))
            size = f"{i32(surf + SURFACE_WIDTH)}x{i32(surf + SURFACE_HEIGHT)}"
            state = classify(surf)
            desc = f"surface={surf:#x} pid={pid} role={role} size={size}"
            if not ev(fn("get_shell_surface", "unsigned long", surf)):
                # a popup or other child view, moved here with its parent window
                log.append(f"child view, comes back with its window: {desc}")
            elif state == "ok":
                log.append(f"minimized, has taskbar window (ok): {desc}")
            elif state == "failed":
                log.append(
                    f"FAILED: weston marked this window as failed, cannot recreate it: {desc}"
                )
            else:
                log.append(f"{state.upper()}: {desc}")
                todo.append((view, surf))
    finally:
        call("free", buf)

    if not todo:
        log.append("nothing to do")
        return
    if dry_run:
        log.append(f"dry run: {len(todo)} window(s) left unchanged")
        return

    restored = 0
    for view, surf in todo:
        if surf not in minimized_surfaces(shell):
            log.append(
                f"surface={surf:#x}: already restored (child of a restored window)"
            )
            restored += 1
            continue
        if not rehome(view, surf, compositor):
            log.append(
                f"FAILED: surface={surf:#x}: could not move it onto a live monitor"
            )
            continue
        window_id = create_windows(surf)
        if not window_id:
            log.append(
                f"FAILED: surface={surf:#x}: could not create RDP window (client not connected?)"
            )
            continue
        if restore(surf, shell):
            log.append(f"surface={surf:#x}: restored as RDP window {window_id:#x}")
            restored += 1
        else:
            log.append(
                f"FAILED: surface={surf:#x}: RDP window {window_id:#x} created but restore failed"
            )
    call("weston_compositor_wake", compositor)
    call("weston_compositor_damage_all", compositor)
    log.append(f"restored {restored} of {len(todo)}")


try:
    main()
except Busy as e:
    log.append(f"RETRY: {e}")
except Exception as e:  # noqa: BLE001 - report any failure, then always detach (finally)
    log.append(f"ERROR: {e}")
finally:
    with open(out_path, "w") as f:
        f.write("\n".join(log) + "\n")
    gdb.execute("detach")
