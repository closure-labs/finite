"""Choose the exact test portal dialog through the active GNOME accessibility bus."""

from collections import deque
from time import monotonic


ACCESSIBLE = "org.a11y.atspi.Accessible"
ACTION = "org.a11y.atspi.Action"
REGISTRY = ("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root")
BUS_DAEMON = ("org.freedesktop.DBus", "/org/freedesktop/DBus")
# In current GNOME the FileChooser portal can delegate its window to Nautilus.
BACKENDS = (
    "org.freedesktop.impl.portal.desktop.gnome",
    "org.freedesktop.impl.portal.desktop.gtk",
    "org.gnome.Nautilus",
)

# org.a11y.atspi.Accessible.GetRole and GetState numeric values.
WINDOW_ROLES = {16, 23, 69}  # dialog, frame, window
BUTTON = 43
TOGGLE = 62
DEFUNCT = 1 << 6
SENSITIVE = 1 << 24
VISIBLE = (1 << 25) | (1 << 30)  # showing and visible
TOGGLED = (1 << 4) | (1 << 20)  # checked or pressed
# File lists and menus do not contain the portal's confirmation controls.
CONTENT_ROLES = {31, 33, 34, 55, 65}  # list, menu, menu bar, table, tree
MAX_NODES = 160
SCAN_SECONDS = 0.7
CALL_TIMEOUT_MS = 150


class ScanIncomplete(Exception):
    """The current poll could not inspect the applicable controls safely."""


def is_visible(state):
    return state & VISIBLE == VISIBLE and not state & DEFUNCT


class DialogChooser:
    """Poll one exact, visible portal dialog without synthesizing pointer input."""

    def __init__(self, session_bus):
        from gi.repository import Gio, GLib

        self.gio = Gio
        self.glib = GLib
        self.session_bus = session_bus
        self.a11y_bus = None
        self.connecting = False
        self.monitor_attempt = None

    def _call(self, bus, node, interface, method, reply, deadline, args=None):
        timeout = min(int((deadline - monotonic()) * 1000), CALL_TIMEOUT_MS)
        if timeout <= 0:
            raise ScanIncomplete()
        return bus.call_sync(
            *node, interface, method, args, self.glib.VariantType.new(reply),
            self.gio.DBusCallFlags.NONE, timeout, None,
        ).unpack()[0]

    def _open_bus(self, deadline):
        if self.connecting:
            return
        address = self._call(
            self.session_bus, ("org.a11y.Bus", "/org/a11y/bus"),
            "org.a11y.Bus", "GetAddress", "(s)", deadline,
        )
        if not address.startswith("unix:") or ";" in address:
            raise ScanIncomplete()

        cancel = self.gio.Cancellable()
        timeout = self.glib.timeout_source_new(750)

        def expire(*_):
            cancel.cancel()
            return self.glib.SOURCE_REMOVE

        def connected(_source, result, *_):
            timeout.destroy()
            self.connecting = False
            try:
                self.a11y_bus = self.gio.DBusConnection.new_for_address_finish(result)
                self.a11y_bus.set_exit_on_close(False)
            except self.glib.Error:
                self.a11y_bus = None

        timeout.set_callback(expire)
        timeout.attach(self.glib.MainContext.get_thread_default() or self.glib.MainContext.default())
        self.connecting = True
        flags = (self.gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                 | self.gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
        self.gio.DBusConnection.new_for_address(address, flags, None, cancel, connected)

    def _process(self, bus, name, deadline):
        return self._call(
            bus, BUS_DAEMON, BUS_DAEMON[0], "GetConnectionUnixProcessID", "(u)", deadline,
            self.glib.Variant("(s)", (name,)),
        )

    def _read(self, node, method, reply, deadline):
        return self._call(self.a11y_bus, node, ACCESSIBLE, method, reply, deadline)

    def _name(self, node, deadline):
        return self._call(
            self.a11y_bus, node, "org.freedesktop.DBus.Properties", "Get", "(v)", deadline,
            self.glib.Variant("(ss)", (ACCESSIBLE, "Name")),
        )

    def _state(self, node, deadline):
        states = self._read(node, "GetState", "(au)", deadline)
        return states[0] if states else 0

    def _children(self, node, deadline):
        return self._read(node, "GetChildren", "(a(so))", deadline)

    def _click(self, node, deadline):
        action = self._call(
            self.a11y_bus, node, ACTION, "GetName", "(s)", deadline, self.glib.Variant("(i)", (0,)),
        )
        if action not in {"click", "activate"}:
            return False
        return self._call(
            self.a11y_bus, node, ACTION, "DoAction", "(b)", deadline, self.glib.Variant("(i)", (0,)),
        )

    def _dialogs(self, title, deadline):
        processes = set()
        for name in BACKENDS:
            try:
                processes.add(self._process(self.session_bus, name, deadline))
            except self.glib.Error:
                # An alternate backend may have no owner in this session.
                continue
        if not processes:
            return []

        matches = set()
        apps = self._children(REGISTRY, deadline)
        if len(apps) > MAX_NODES:
            raise ScanIncomplete()
        for app in apps:
            try:
                process = self._process(self.a11y_bus, app[0], deadline)
            except self.glib.Error:
                continue  # An unrelated application can quit during a scan.
            if process not in processes:
                continue
            for window in self._children(app, deadline):
                if (window[0] == app[0] and self._name(window, deadline) == title
                        and self._read(window, "GetRole", "(u)", deadline) in WINDOW_ROLES
                        and is_visible(self._state(window, deadline))):
                    matches.add(window)
        return sorted(matches)

    def _controls(self, dialog, button_name, allow_toggle, deadline):
        queue = deque(self._children(dialog, deadline))
        seen = {dialog}
        buttons, toggles = [], []
        while queue:
            if len(seen) + len(queue) > MAX_NODES:
                raise ScanIncomplete()
            node = queue.popleft()
            if node in seen or node[0] != dialog[0]:
                continue
            seen.add(node)
            role = self._read(node, "GetRole", "(u)", deadline)
            if role == BUTTON and self._name(node, deadline) == button_name:
                state = self._state(node, deadline)
                if is_visible(state):
                    buttons.append((node, state))
            elif role == TOGGLE and allow_toggle:
                state = self._state(node, deadline)
                if is_visible(state):
                    toggles.append((node, state))
            elif role not in WINDOW_ROLES | CONTENT_ROLES | {BUTTON, TOGGLE}:
                queue.extend(self._children(node, deadline))
        return buttons, toggles

    def accept(self, title, button_name, *, allow_monitor_toggle=False):
        """Return true after the named button accepts; false while the caller should poll."""
        deadline = monotonic() + SCAN_SECONDS
        try:
            if self.a11y_bus is None or self.a11y_bus.is_closed():
                self._open_bus(deadline)
                return False
            dialogs = self._dialogs(title, deadline)
            if len(dialogs) != 1:
                return False
            dialog = dialogs[0]
            allow_toggle = allow_monitor_toggle and (title, button_name) == ("Share Screen", "Share")
            buttons, toggles = self._controls(dialog, button_name, allow_toggle, deadline)
            if len(buttons) != 1:
                return False
            button, state = buttons[0]
            if state & SENSITIVE:
                return self._click(button, deadline)
            if len(toggles) == 1:
                toggle, state = toggles[0]
                if state & SENSITIVE and not state & TOGGLED and self.monitor_attempt != (dialog, toggle):
                    self.monitor_attempt = (dialog, toggle)
                    self._click(toggle, deadline)
            return False
        except (ScanIncomplete, self.glib.Error):
            # The desktop may still be starting, or a window disappeared during this poll.
            return False
