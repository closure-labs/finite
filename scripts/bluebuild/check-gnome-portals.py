#!/usr/bin/env python3
"""Complete portal consent in the private Finite graphical fixture."""

from contextlib import suppress
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit
import uuid

from gi.repository import Gio, GLib

from gnome_portal_dialog import DialogChooser


PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"
FILE_CHOOSER = "org.freedesktop.portal.FileChooser"
SCREENCAST = "org.freedesktop.portal.ScreenCast"
SETTINGS = "org.freedesktop.portal.Settings"


def call(bus, interface, member, parameters=None, *, path=PORTAL_PATH):
    return bus.call_sync(
        PORTAL, path, interface, member, parameters, None,
        Gio.DBusCallFlags.NONE, 5000, None,
    ).unpack()


def request(bus, interface, member, signature, args, options, *, approve=None):
    token = "finite_" + uuid.uuid4().hex
    sender = bus.get_unique_name().removeprefix(":").replace(".", "_")
    path = f"{PORTAL_PATH}/request/{sender}/{token}"
    loop = GLib.MainLoop()
    response = []
    errors = []

    def answer(_bus, _sender, _path, _interface, _signal, parameters):
        response.append(parameters.unpack())
        loop.quit()

    def wait_expired():
        errors.append(f"{member} did not return a response")
        loop.quit()
        return GLib.SOURCE_REMOVE

    def act():
        try:
            if approve():
                return GLib.SOURCE_REMOVE
        except (GLib.Error, ValueError) as error:
            errors.append(str(error))
            loop.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    subscription = bus.signal_subscribe(
        PORTAL, REQUEST, "Response", path, None, Gio.DBusSignalFlags.NONE, answer,
    )
    sources = []
    handle = None
    try:
        payload = dict(options, handle_token=GLib.Variant("s", token))
        handle, = call(bus, interface, member, GLib.Variant(signature, (*args, payload)))
        if handle != path:
            raise ValueError(f"{member} returned an unexpected portal request handle")
        sources.append(GLib.timeout_add_seconds(20, wait_expired))
        if approve is not None:
            sources.append(GLib.timeout_add(250, act))
        loop.run()
        if errors:
            raise ValueError(errors[0])
        status, result = response[0]
        if status != 0:
            raise ValueError(f"{member} returned portal response {status}")
        return result
    finally:
        bus.signal_unsubscribe(subscription)
        for source_id in sources:
            source = loop.get_context().find_source_by_id(source_id)
            if source is not None:
                source.destroy()
        if handle == path and not response:
            with suppress(GLib.Error):
                call(bus, REQUEST, "Close", path=path)


def file_chooser(bus, dialogs):
    title = "Finite qualification file chooser"
    filename = "finite-portal-fixture.txt"
    with tempfile.TemporaryDirectory(prefix="finite-portal-", dir=Path.home()) as directory:
        result = request(
            bus, FILE_CHOOSER, "SaveFile", "(ssa{sv})", ("", title),
            {
                "current_folder": GLib.Variant("ay", os.fsencode(directory) + b"\0"),
                "current_name": GLib.Variant("s", filename),
            },
            approve=lambda: dialogs.accept(title, "Save"),
        )
        uris = result.get("uris", [])
        if len(uris) != 1:
            raise ValueError("The file chooser did not return one URI")
        selected = urlsplit(uris[0])
        if (selected.scheme != "file" or selected.netloc
                or Path(unquote(selected.path)).resolve() != (Path(directory) / filename).resolve()):
            raise ValueError("The file chooser returned a different fixture file")


def screen_cast(bus, dialogs, *, target_selector=None, caps=None):
    result = request(
        bus, SCREENCAST, "CreateSession", "(a{sv})", (),
        {"session_handle_token": GLib.Variant("s", "finite_" + uuid.uuid4().hex)},
    )
    path = result.get("session_handle", "")
    if not path.startswith(f"{PORTAL_PATH}/session/"):
        raise ValueError("The screen-cast portal returned an invalid session handle")
    try:
        request(
            bus, SCREENCAST, "SelectSources", "(oa{sv})", (path,),
            {"types": GLib.Variant("u", 1), "multiple": GLib.Variant("b", False)},
        )
        result = request(
            bus, SCREENCAST, "Start", "(osa{sv})", (path, ""), {},
            approve=lambda: dialogs.accept("Share Screen", "Share", allow_monitor_toggle=True),
        )
        streams = result.get("streams", [])
        if len(streams) != 1 or streams[0][0] <= 0:
            raise ValueError("The screen-cast portal did not return one PipeWire node")
        node, properties = streams[0]
        target = target_selector(node, properties) if target_selector else f"path={node}"
        reply, descriptors = bus.call_with_unix_fd_list_sync(
            PORTAL, PORTAL_PATH, SCREENCAST, "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (path, {})), GLib.VariantType.new("(h)"),
            Gio.DBusCallFlags.NONE, 5000, None, None,
        )
        fd = descriptors.get(reply.unpack()[0])
        try:
            # Retain only the byte-count proof. The frame lives in anonymous
            # memory until the probe closes the descriptor.
            frame = os.memfd_create("finite-portal-frame", os.MFD_CLOEXEC)
            try:
                pipeline = ["gst-launch-1.0", "-q", "pipewiresrc", f"fd={fd}", target, "num-buffers=1", "!"]
                if caps:
                    pipeline.extend([caps, "!"])
                pipeline.extend(["fdsink", f"fd={frame}", "sync=false"])
                subprocess.run(pipeline, pass_fds=(fd, frame), check=True, timeout=15, stdout=subprocess.DEVNULL)
                if os.fstat(frame).st_size == 0:
                    raise ValueError("PipeWire completed without delivering a frame")
            finally:
                os.close(frame)
        finally:
            os.close(fd)
    finally:
        with suppress(GLib.Error):
            call(bus, SESSION, "Close", path=path)


def main():
    if pwd.getpwuid(os.getuid()).pw_name != "finite-test" or os.environ.get("XDG_SESSION_TYPE") != "wayland":
        raise ValueError("Run the portal test in the private Wayland fixture account")
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    settings = Gio.Settings.new("org.gnome.desktop.interface")
    key = "toolkit-accessibility"
    previous = settings.get_user_value(key)
    if not settings.set_boolean(key, True):
        raise ValueError("Could not enable accessibility in the fixture account")
    Gio.Settings.sync()
    try:
        dialogs = DialogChooser(bus)
        file_chooser(bus, dialogs)
        screen_cast(bus, dialogs)
        color, = call(bus, SETTINGS, "ReadOne", GLib.Variant("(ss)", ("org.freedesktop.appearance", "color-scheme")))
        if color != 1:
            raise ValueError("The appearance portal did not report the fixture's dark color scheme")
    finally:
        if previous is None:
            settings.reset(key)
        else:
            settings.set_value(key, previous)
        Gio.Settings.sync()
    print(json.dumps({"status": "pass", "client": "host", "fileChooser": "saved-uri", "screenCast": "pipewire-frame",
                      "appearance": {"colorScheme": color}}, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (GLib.Error, OSError, subprocess.SubprocessError, ValueError) as error:
        sys.exit(f"GNOME portal qualification: {error}")
