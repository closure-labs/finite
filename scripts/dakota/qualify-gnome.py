#!/usr/bin/python3
"""Drive the first-login picker and observe the live Dakota GNOME desktop."""

from contextlib import suppress
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import shutil
import subprocess
import sys
import tempfile

from gi.repository import Gio, GioUnix, GLib

from gnome_portal_dialog import DialogChooser, REGISTRY, WINDOW_ROLES, is_visible


HELPERS = Path(__file__).resolve().parent
SESSION = runpy.run_path(str(HELPERS / "check-gnome-session.py"))
PORTALS = runpy.run_path(str(HELPERS / "check-gnome-portals.py"))
IMAGE = Path("/usr/share/finite")


class FirstLoginDialog(DialogChooser):
    """Find the role chooser by the actual Zenity process and exact dialog title."""

    def _dialogs(self, title, deadline):
        matches = []
        for app in self._children(REGISTRY, deadline):
            try:
                process = self._process(self.a11y_bus, app[0], deadline)
                arguments = Path(f"/proc/{process}/cmdline").read_bytes().split(b"\0")
            except (GLib.Error, OSError):
                continue
            if b"--checklist" not in arguments or b"--title=Configure Finite" not in arguments:
                continue
            for window in self._children(app, deadline):
                if (window[0] == app[0] and self._name(window, deadline) == title
                        and self._read(window, "GetRole", "(u)", deadline) in WINDOW_ROLES
                        and is_visible(self._state(window, deadline))):
                    matches.append(window)
        return matches


def graphical_session():
    uid = os.getuid()
    if uid != 39901 or pwd.getpwuid(uid).pw_name != "finite-qa-a" or os.geteuid() != uid:
        raise ValueError("Run the GNOME probe as the unprivileged qualification user")
    session = SESSION["login_session"](uid)
    if session["Service"] != "gdm-autologin":
        raise ValueError("The disposable GNOME account did not log in through GDM")
    runtime = Path(f"/run/user/{uid}")
    if os.environ.get("XDG_RUNTIME_DIR") != str(runtime) or not (runtime / "bus").is_socket():
        raise ValueError("The graphical user manager has no matching D-Bus runtime")
    if SESSION["command"]("systemctl", "--user", "is-active", "graphical-session.target") != "active":
        raise ValueError("The user manager has no active graphical session target")
    shell_pid = SESSION["gnome_shell_pid"](uid)
    display = os.environ.get("WAYLAND_DISPLAY", "")
    SESSION["check_wayland"](uid, shell_pid, runtime, display)
    return {**session, "shellPid": shell_pid, "waylandDisplay": display, "clientRoundTrip": True}


def choose_minimal(bus):
    dialogs = FirstLoginDialog(bus)
    loop = GLib.MainLoop()
    accepted = False

    def accept():
        nonlocal accepted
        accepted = dialogs.accept("Configure Finite", "OK")
        if accepted:
            loop.quit()
        return not accepted

    def expire():
        loop.quit()
        return GLib.SOURCE_REMOVE

    sources = [GLib.timeout_add(250, accept), GLib.timeout_add_seconds(75, expire)]
    try:
        loop.run()
    finally:
        for source_id in sources:
            source = loop.get_context().find_source_by_id(source_id)
            if source is not None:
                source.destroy()
    if not accepted:
        raise ValueError("Could not accept the default choices in the actual Finite role picker")


def foundation():
    config = Path.home() / ".config/home-manager"
    profile = json.loads((config / "profile.json").read_text())
    expected = json.loads((IMAGE / "foundation-source.json").read_text())
    lock = json.loads((config / "flake.lock").read_text())
    locked = lock["nodes"][lock["nodes"][lock["root"]]["inputs"]["foundation"]]["locked"]
    if (profile.get("schema") != 3 or profile.get("foundation") != "bluefin-gnomeos"
            or profile.get("roles") != [] or profile.get("identity", {}).get("username") != "finite-qa-a"
            or any(locked.get(key) != expected[key] for key in ("rev", "narHash"))):
        raise ValueError("The graphical first-login service did not activate the pinned minimal profile")
    generation = (Path.home() / ".local/state/home-manager/gcroots/current-home").resolve(strict=True)
    if generation.parent != Path("/nix/store") or not os.access(generation / "activate", os.X_OK):
        raise ValueError("The graphical login left no active Home Manager generation")
    if SESSION["command"](str(generation / "home-path/bin/foundation-session")) != "wayland":
        raise ValueError("Foundation does not detect the live Wayland session")
    return {"revision": expected["rev"], "narHash": expected["narHash"], "generation": str(generation),
            "role": "minimal", "firstLogin": "gnome-user-service", "selection": "role-picker"}


def terminal():
    app = GioUnix.DesktopAppInfo.new("com.mitchellh.ghostty.desktop")
    executable = "/usr/bin/ghostty"
    if app is None or shutil.which(app.get_executable()) != executable:
        raise ValueError("The GNOME Ghostty launcher does not resolve to Dakota's stock application")
    command = 'test -t 0 && test "$(command -v nix)" = /usr/bin/nix && '
    command += 'nix store ping --store daemon > "$1" 2>&1 && /usr/bin/sleep 5'
    with tempfile.TemporaryDirectory(prefix="finite-gnome-terminal-", dir=os.environ["XDG_RUNTIME_DIR"]) as scratch:
        store = Path(scratch) / "store-ping"
        trace = Path(scratch) / "wayland.log"
        with trace.open("w") as output:
            run = subprocess.run([executable, "--gtk-single-instance=false", "-e", "/usr/bin/bash", "-lc",
                                  command, "finite-gnome-terminal", str(store)],
                                 env={**os.environ, "WAYLAND_DEBUG": "client"}, stdout=output,
                                 stderr=subprocess.STDOUT, timeout=45)
        screen = trace.read_text(errors="replace")
        ping = store.read_text(errors="replace") if store.exists() else ""
    if (run.returncode != 0 or not re.search(r"^Store URL: daemon$", ping, re.MULTILINE)
            or not re.search(r"xdg_surface[@#][0-9]+\.configure\(", screen)
            or not re.search(r"wl_surface[@#][0-9]+\.attach\(wl_buffer[@#][0-9]+", screen)):
        print(screen[-6000:], file=sys.stderr)
        print(ping[-2000:], file=sys.stderr)
        raise ValueError("Stock Ghostty did not attach a Wayland window buffer and ping the Nix daemon from its login shell")
    print("Stock Ghostty attached a Wayland buffer and reached the Nix daemon from its login shell.", file=sys.stderr)
    return {"application": "Ghostty", "executable": executable, "nix": "/usr/bin/nix",
            "daemon": True, "waylandWindowBuffer": True}


def pipewire_target(node, properties):
    serial = properties.get("pipewire-serial")
    if serial is None:
        # GNOME's version-5 portal reports a node ID. Read that node's
        # metadata to get its stable serial. Frame access still uses the
        # restricted FD returned by OpenPipeWireRemote.
        graph = json.loads(SESSION["command"]("/usr/bin/pw-dump", str(node)))
        matches = [row["info"]["props"] for row in graph
                   if row.get("id") == node and row.get("type") == "PipeWire:Interface:Node"]
        if len(matches) != 1:
            raise ValueError(f"Portal node {node} is missing from the PipeWire registry")
        serial = matches[0].get("object.serial")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", str(serial)) or int(serial) >= 2**64:
        raise ValueError(f"Portal node {node} has no valid PipeWire object serial")
    print(f"Portal screencast selected PipeWire node {node}, serial {serial}.", file=sys.stderr)
    return f"target-object={serial}"


def portal_transactions(bus):
    # A completed screencast verifies the renderer through a PipeWire frame.
    dialogs = DialogChooser(bus)
    PORTALS["file_chooser"](bus, dialogs)
    print("The GNOME file chooser portal returned the expected save URI.", file=sys.stderr)
    try:
        PORTALS["screen_cast"](bus, dialogs, target_selector=pipewire_target, caps="video/x-raw")
    except (GLib.Error, OSError, subprocess.SubprocessError, ValueError):
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["journalctl", "--user", "-b", "--no-pager", "-n", "60",
                            "-u", "pipewire.service", "-u", "wireplumber.service",
                            "-u", "xdg-desktop-portal-gnome.service"], stdout=sys.stderr, timeout=10)
        raise
    return {"fileChooser": "saved-uri", "screenCast": "pipewire-frame"}


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"picker", "observe"}:
        raise ValueError("Expected picker or observe")
    session = graphical_session()
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    if sys.argv[1] == "picker":
        choose_minimal(bus)
        return
    print(json.dumps({"schema": 1, "status": "pass", "session": session, "foundation": foundation(),
                      "terminal": terminal(), "portals": portal_transactions(bus)}, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (GLib.Error, KeyError, OSError, subprocess.SubprocessError, ValueError) as error:
        sys.exit(f"Dakota GNOME qualification: {error}")
