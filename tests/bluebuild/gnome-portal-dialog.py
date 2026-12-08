#!/usr/bin/env python3
"""Exercise AT-SPI target selection from a bounded accessible tree."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("gnome_portal_dialog", ROOT / "scripts/bluebuild/gnome_portal_dialog.py")
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)

APP = (":1.1", "/portal")
WINDOW = (":1.1", "/portal/request")
BUTTON = (":1.1", "/portal/request/button")
TOGGLE = (":1.1", "/portal/request/monitor")
READY = PROBE.VISIBLE | PROBE.SENSITIVE


class MissingPeer(Exception):
    pass


class FixtureChooser(PROBE.DialogChooser):
    def __init__(self):
        self.a11y_bus = SimpleNamespace(is_closed=lambda: False)
        self.session_bus = object()
        self.glib = SimpleNamespace(Error=MissingPeer)
        self.monitor_attempt = None
        self.parents = {PROBE.REGISTRY: [APP], APP: [WINDOW], WINDOW: [BUTTON]}
        self.roles = {WINDOW: 23, BUTTON: PROBE.BUTTON, TOGGLE: PROBE.TOGGLE}
        self.names = {WINDOW: "File chooser qualification", BUTTON: "Open"}
        self.states = {WINDOW: PROBE.VISIBLE, BUTTON: READY, TOGGLE: READY}
        self.clicked = []

    def _process(self, bus, name, deadline):
        if bus is self.session_bus and name == PROBE.BACKENDS[2]:
            return 20  # Nautilus is the GNOME FileChooser backend on this host.
        if bus is self.a11y_bus:
            return 20 if name == APP[0] else 99
        raise MissingPeer()

    def _children(self, node, deadline):
        return self.parents.get(node, [])

    def _name(self, node, deadline):
        return self.names.get(node, "")

    def _read(self, node, method, reply, deadline):
        assert (method, reply) == ("GetRole", "(u)")
        return self.roles[node]

    def _state(self, node, deadline):
        return self.states[node]

    def _click(self, node, deadline):
        self.clicked.append(node)
        return True


class DialogSelection(unittest.TestCase):
    def setUp(self):
        self.chooser = FixtureChooser()

    def test_exact_visible_named_button_and_backends_only(self):
        unrelated = (":1.5", "/other")
        self.chooser.parents[PROBE.REGISTRY].append(unrelated)
        self.chooser.parents[unrelated] = [(unrelated[0], "/other/same_title")]
        self.assertFalse(self.chooser.accept("File chooser", "Open"))
        self.assertFalse(self.chooser.accept("File chooser qualification", "open"))
        self.chooser.states[BUTTON] = PROBE.SENSITIVE
        self.assertFalse(self.chooser.accept("File chooser qualification", "Open"))
        self.chooser.states[BUTTON] = READY
        self.assertTrue(self.chooser.accept("File chooser qualification", "Open"))
        self.assertEqual(self.chooser.clicked, [BUTTON])

    def test_ambiguous_matching_controls_do_not_click(self):
        duplicate = (APP[0], "/another_button")
        self.chooser.parents[WINDOW].append(duplicate)
        self.chooser.roles[duplicate] = PROBE.BUTTON
        self.chooser.names[duplicate] = "Open"
        self.chooser.states[duplicate] = READY
        self.assertFalse(self.chooser.accept("File chooser qualification", "Open"))
        self.assertEqual(self.chooser.clicked, [])

    def prepare_screencast(self):
        self.chooser.names.update({WINDOW: "Share Screen", BUTTON: "Share"})
        self.chooser.parents[WINDOW].append(TOGGLE)
        self.chooser.states[BUTTON] = PROBE.VISIBLE

    def test_monitor_toggle_requires_opt_in_and_is_attempted_once(self):
        self.prepare_screencast()
        self.assertFalse(self.chooser.accept("Share Screen", "Share"))
        self.assertEqual(self.chooser.clicked, [])
        self.assertFalse(self.chooser.accept("Share Screen", "Share", allow_monitor_toggle=True))
        self.assertFalse(self.chooser.accept("Share Screen", "Share", allow_monitor_toggle=True))
        self.assertEqual(self.chooser.clicked, [TOGGLE])
        self.chooser.states[BUTTON] = READY
        self.assertTrue(self.chooser.accept("Share Screen", "Share", allow_monitor_toggle=True))
        self.assertEqual(self.chooser.clicked, [TOGGLE, BUTTON])

    def test_pressed_or_multiple_monitor_toggles_are_ignored(self):
        self.prepare_screencast()
        self.chooser.states[TOGGLE] |= PROBE.TOGGLED
        self.assertFalse(self.chooser.accept("Share Screen", "Share", allow_monitor_toggle=True))
        duplicate = (APP[0], "/another_monitor")
        self.chooser.parents[WINDOW].append(duplicate)
        self.chooser.roles[duplicate] = PROBE.TOGGLE
        self.chooser.states[duplicate] = READY
        self.assertFalse(self.chooser.accept("Share Screen", "Share", allow_monitor_toggle=True))
        self.assertEqual(self.chooser.clicked, [])

    def test_accessible_limits_fail_before_clicking(self):
        self.chooser.parents[WINDOW].extend((APP[0], f"/node{index}") for index in range(PROBE.MAX_NODES))
        self.assertFalse(self.chooser.accept("File chooser qualification", "Open"))
        self.assertEqual(self.chooser.clicked, [])


if __name__ == "__main__":
    unittest.main()
