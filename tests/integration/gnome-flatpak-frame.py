"""Stage and run a one-frame Wayland client for gnome-flatpak.sh."""

import os
from pathlib import Path
import socket
import struct
import sys


def stage():
    """Copy only this client's isolated interpreter and imported stdlib modules."""
    modules = tuple(sys.modules.values())
    import shutil

    app = Path("app/files")
    shutil.copyfile(__file__, app / "frame.py")
    shutil.copy(sys.executable, app / "bin/python3")
    stdlib = Path(os.__file__).parent
    target = app / "lib" / stdlib.name
    (target / "lib-dynload").mkdir(parents=True)
    for module in modules:
        source = Path(getattr(module, "__file__", "") or "")
        if source.is_relative_to(stdlib):
            dest = target / source.relative_to(stdlib)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)


def words(*values):
    return struct.pack("=" + "I" * len(values), *values)


def string(value):
    data = value + b"\0"
    return words(len(data)) + data + bytes(-len(data) % 4)


def draw(client, app):
    # Use version 1 of the Wayland core and stable xdg-shell protocols.
    # A display sync alone does not require a surface or a rendered buffer.
    messages = client.makefile("rb")
    names = {}

    def send(obj, opcode, data=b"", fd=None):
        header = struct.pack("=IHH", obj, opcode, len(data) + 8)
        extra = [] if fd is None else [(socket.SOL_SOCKET, socket.SCM_RIGHTS, words(fd))]
        if client.sendmsg([header, data], extra) != len(data) + 8:
            raise RuntimeError("Short Wayland request")

    def wait(obj, opcode):
        while True:
            target, op, size = struct.unpack("=IHH", messages.read(8))
            if size < 8 or size % 4:
                raise ValueError("Invalid Wayland event")
            data = messages.read(size - 8)
            if len(data) != size - 8 or (target, op) == (1, 0):
                raise RuntimeError("Wayland server error")
            if (target, op) == (obj, opcode):
                return data
            if (target, op) == (2, 0):  # wl_registry.global
                name, length = struct.unpack_from("=II", data)
                names[data[8:8 + length - 1]] = name
            if (target, op) == (6, 0):  # xdg_wm_base.ping
                send(6, 3, data)

    send(1, 1, words(2))  # get_registry
    send(1, 0, words(3))  # sync
    wait(3, 0)
    for obj, interface in enumerate((b"wl_compositor", b"wl_shm", b"xdg_wm_base"), 4):
        send(2, 0, words(names[interface]) + string(interface) + words(1, obj))
    send(4, 0, words(7))  # wl_surface
    send(6, 2, words(8, 7))  # xdg_surface
    send(8, 1, words(9))  # xdg_toplevel
    send(9, 2, string(b"Finite Flatpak check"))
    send(9, 3, string(app.encode()))
    send(7, 6)  # initial commit
    send(8, 4, wait(8, 0))  # acknowledge xdg_surface.configure

    width, height = 144, 88
    pixels = b"\xd4\x83\x24\xff" * (width * height)
    with os.fdopen(os.memfd_create("finite-probe"), "wb") as pool:
        pool.write(pixels)
        pool.flush()
        send(5, 0, words(10, len(pixels)), pool.fileno())
    send(10, 0, words(11, 0, width, height, width * 4, 1))  # XRGB8888 buffer
    send(7, 1, words(11, 0, 0))  # attach
    send(7, 2, words(0, 0, width, height))  # damage
    send(7, 3, words(12))  # frame
    send(7, 6)  # commit
    struct.unpack("=I", wait(12, 0))  # wl_callback.done for this frame


def check(app, marker, network):
    if not (os.environ["FLATPAK_ID"] == app and Path("/.flatpak-info").is_file()
            and Path("/proc/self/exe").samefile("/app/bin/python3")
            and os.readlink("/proc/self/ns/net") != network
            and not any(map(os.path.exists, (marker, "/nix/store", "/var/home/nix", "/home/linuxbrew")))):
        raise RuntimeError("Flatpak isolation check failed")
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(8)
        client.connect(os.path.join(os.environ["XDG_RUNTIME_DIR"], os.environ["WAYLAND_DISPLAY"]))
        draw(client, app)
    print(app + " frame")


if __name__ == "__main__":
    if sys.argv[1:] == ["--stage"]:
        stage()
    else:
        check(*sys.argv[1:])
