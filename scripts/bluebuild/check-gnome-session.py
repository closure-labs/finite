#!/usr/bin/env python3
"""Observe a logged-in Finite GNOME desktop as its unprivileged user."""

import argparse
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import xml.etree.ElementTree as ET


def command(*args, env=None):
    result = subprocess.run(args, capture_output=True, text=True, timeout=10, env=env)
    if result.returncode:
        raise ValueError(f"{Path(args[0]).name} exited {result.returncode}: {result.stderr.strip()[:1000]}")
    return result.stdout.strip()


def login_session(uid):
    required = {
        "User": str(uid), "Class": "user", "Type": "wayland", "Seat": "seat0",
        "Remote": "no", "Active": "yes", "State": "active",
    }
    sessions = []
    for line in command("loginctl", "list-sessions", "--no-legend", "--no-pager").splitlines():
        session_id, session_uid, *_ = line.split()
        if session_uid != str(uid):
            continue
        rows = command(
            "loginctl", "show-session", "--all", *[f"--property={key}" for key in (*required, "Service")],
            "--", session_id,
        )
        properties = dict(row.split("=", 1) for row in rows.splitlines())
        if all(properties.get(key) == value for key, value in required.items()) and properties.get(
            "Service"
        ) in ("gdm-autologin", "gdm-password"):
            sessions.append({"id": session_id, **properties})
    if len(sessions) != 1:
        raise ValueError("Expected one active local GDM Wayland session for this user on seat0")
    return sessions[0]


def gnome_shell_pid(uid):
    prefix = (
        "busctl", "--user", "--timeout=5", "call", "org.freedesktop.DBus",
        "/org/freedesktop/DBus", "org.freedesktop.DBus",
    )
    shell = ("s", "org.gnome.Shell")
    if command(*prefix, "GetConnectionUnixUser", *shell) != f"u {uid}":
        raise ValueError("GNOME Shell on the user bus belongs to another user")
    match = re.fullmatch(r"u ([1-9][0-9]*)", command(*prefix, "GetConnectionUnixProcessID", *shell))
    if match is None or Path(f"/proc/{match[1]}/comm").read_text().strip() != "gnome-shell":
        raise ValueError("The gnome-shell process does not own the GNOME Shell bus name")
    return int(match[1])


def wayland_roundtrip(connection):
    # wl_display.sync creates callback object 2 on this new client connection.
    # The compositor must reply with wl_callback.done, not just accept a socket.
    connection.sendall(struct.pack("=III", 1, 12 << 16, 2))
    with connection.makefile("rb") as messages:
        header = messages.read(8)
        if len(header) != 8 or struct.unpack("=II", header) != (2, 12 << 16) or len(messages.read(4)) != 4:
            raise ValueError("GNOME Shell did not acknowledge the Wayland client sync request")


def check_wayland(uid, shell_pid, runtime, display):
    if not re.fullmatch(r"wayland-[0-9]+", display):
        raise ValueError("The GNOME user manager has no local Wayland display")
    endpoint = runtime / display
    if not endpoint.is_socket() or endpoint.stat().st_uid != uid:
        raise ValueError("The user manager's Wayland display is not a socket owned by the desktop user")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(4)
        connection.connect(str(endpoint))
        credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("=3i"))
        pid, peer_uid, _ = struct.unpack("=3i", credentials)
        if (pid, peer_uid) != (shell_pid, uid):
            raise ValueError("The Wayland socket is served by a different process than the GNOME bus owner")
        wayland_roundtrip(connection)


def check_foundation(expected, image, configuration):
    bundled = json.loads((image / "foundation-source.json").read_text())
    lock = json.loads((configuration / "flake.lock").read_text())
    foundation_node = lock["nodes"][lock["root"]]["inputs"]["foundation"]
    locked = lock["nodes"][foundation_node]["locked"]
    for source, identity in (("image", bundled), ("activated Home Manager input", locked)):
        if any(identity.get(key) != value for key, value in expected.items()):
            raise ValueError(f"Foundation revision or hash differs from the expected source in the {source}")
    profile = json.loads((configuration / "profile.json").read_text())
    if profile.get("schema") != 3 or profile.get("foundation") != "finite" or "developer" not in profile.get("roles", []):
        raise ValueError("Home Manager did not activate the Finite Developer selection")


def labels(home, configuration):
    paths = {"home": home.resolve(strict=True), "config": configuration.resolve(strict=True)}
    return {
        name: os.getxattr(path, "security.selinux").decode().rstrip("\0")
        for name, path in paths.items()
    }


def check_desktop_settings():
    appearance = {
        key: command("gsettings", "get", "org.gnome.desktop.interface", key)
        for key in ("color-scheme", "accent-color")
    }
    portal = ET.fromstring(command(
        "gdbus", "introspect", "--session", "--xml", "--dest", "org.freedesktop.portal.Desktop",
        "--object-path", "/org/freedesktop/portal/desktop",
    ))
    for interface, method in (("FileChooser", "OpenFile"), ("ScreenCast", "CreateSession")):
        if portal.find(f"./interface[@name='org.freedesktop.portal.{interface}']/method[@name='{method}']") is None:
            raise ValueError(f"The desktop portal does not expose {interface}.{method}")
    return appearance


def observe(receipt, expected):
    uid = os.getuid()
    if uid == 0 or os.geteuid() != uid:
        raise ValueError("Run the probe unprivileged as the desktop user")
    receipt["session"] = login_session(uid)
    runtime = Path(f"/run/user/{uid}")
    if os.environ.get("XDG_RUNTIME_DIR") != str(runtime) or not (runtime / "bus").is_socket():
        raise ValueError("The probe is outside the real user runtime and session bus")
    if command("systemctl", "--user", "is-active", "graphical-session.target") != "active":
        raise ValueError("The user manager has no active graphical session target")
    shell_pid = gnome_shell_pid(uid)
    display = os.environ.get("WAYLAND_DISPLAY", "")
    check_wayland(uid, shell_pid, runtime, display)
    receipt["session"].update(shellPid=shell_pid, waylandDisplay=display, clientRoundTrip=True)
    receipt["bootId"] = Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    enforcement = command("/usr/sbin/getenforce")
    kernel = Path("/sys/fs/selinux/enforce").read_text().strip()
    if enforcement != "Enforcing" or kernel != "1":
        raise ValueError("SELinux must be enforcing in userspace and the kernel")
    receipt["selinux"] = {"mode": enforcement, "kernelEnforce": 1}

    home = Path.home()
    configuration = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "home-manager"
    state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state")
    check_foundation(expected, Path("/usr/share/finite"), configuration)
    generation = (state / "home-manager/gcroots/current-home").resolve(strict=True)
    if generation.parent != Path("/nix/store") or not os.access(generation / "activate", os.X_OK):
        raise ValueError("Home Manager has no active retained Nix generation")
    session_detector = generation / "home-path/bin/foundation-session"
    if command(str(session_detector)) != "wayland":
        raise ValueError("The installed Foundation session detector disagrees with the GDM Wayland session")
    receipt["foundation"] = {**expected, "generation": str(generation), "preset": "finite", "role": "developer"}
    receipt["selinux"]["contexts"] = labels(home, configuration)
    receipt["desktop"] = {
        "gnomeAppearance": check_desktop_settings(),
        "portalInterfaces": ["FileChooser.OpenFile", "ScreenCast.CreateSession"],
        "applicationLaunch": "not-assessed",
        "portalTransactions": "not-assessed",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-rev", required=True)
    parser.add_argument("--expected-nar-hash", required=True)
    arguments = parser.parse_args()
    expected = {"rev": arguments.expected_rev, "narHash": arguments.expected_nar_hash}
    receipt = {"schema": 1, "status": "pass"}
    try:
        if not re.fullmatch(r"[0-9a-f]{40}", expected["rev"]) or not re.fullmatch(
            r"sha256-[A-Za-z0-9+/]{43}=", expected["narHash"]
        ):
            raise ValueError("Expected a full Foundation commit and SHA-256 NAR hash")
        observe(receipt, expected)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, ET.ParseError) as error:
        receipt.update(status="error", error=str(error))
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
