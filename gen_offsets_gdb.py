# Runs inside gdb on objects compiled with -g from weston-mirror: rdprail-shell/shell.c, plus
# libweston-desktop/surface.c and xdg-shell.c (loaded with add-symbol-file) for the private
# libweston-desktop structs. Writes the struct offsets wslg_unhide_gdb.py needs as JSON to
# $out_path.
import json

import gdb

FIELDS = [
    ("weston_surface", "resource"),
    ("weston_surface", "compositor"),
    ("weston_surface", "width"),
    ("weston_surface", "height"),
    ("weston_surface", "backend_state"),
    ("weston_surface", "role_name"),
    ("weston_surface", "subsurface_list"),
    ("weston_surface", "output"),
    ("weston_compositor", "output_list"),
    ("weston_output", "link"),
    ("weston_output", "x"),
    ("weston_output", "y"),
    ("weston_output", "width"),
    ("weston_output", "height"),
    ("weston_subsurface", "surface"),
    ("weston_subsurface", "parent_link"),
    ("weston_view", "surface"),
    ("weston_view", "layer_link"),
    ("weston_view", "geometry.x"),
    ("weston_view", "geometry.y"),
    ("shell_surface", "shell"),
    ("desktop_shell", "minimized_layer.view_list"),
    ("weston_surface_rail_state", "window_id"),
    ("weston_surface_rail_state", "showState"),
    ("weston_surface_rail_state", "showState_requested"),
    ("weston_surface_rail_state", "error"),
    # visible windows (--wake)
    ("weston_compositor", "view_list"),
    ("weston_view", "link"),
    # libweston-desktop private structs (--wake)
    ("weston_desktop_surface", "implementation"),
    ("weston_desktop_surface", "implementation_data"),
    ("weston_desktop_surface_implementation", "set_activated"),
    ("weston_desktop_surface_implementation", "committed"),
    ("weston_desktop_surface_implementation", "get_activated"),
    ("weston_desktop_xdg_toplevel", "base.configure_list"),
    ("weston_desktop_xdg_toplevel", "pending.state.activated"),
    ("weston_desktop_xdg_toplevel", "next.state"),
    ("weston_desktop_xdg_toplevel", "next.state.activated"),
    ("weston_desktop_xdg_toplevel", "current.state"),
    ("weston_desktop_xdg_toplevel", "current.state.activated"),
]

offsets = {}
for struct, field in FIELDS:
    expr = f"(unsigned long)&((struct {struct} *)0)->{field}"
    offsets[f"{struct}.{field}"] = int(gdb.parse_and_eval(expr))

with open(gdb.parse_and_eval("$out_path").string(), "w") as f:
    json.dump(offsets, f, indent=1, sort_keys=True)
