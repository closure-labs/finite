#!/usr/bin/env python3
"""Offline edge cases for the live GNOME Wayland guest probe."""

import importlib.util
import json
from pathlib import Path
import socket
import struct
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("gnome_session", ROOT / "scripts/bluebuild/check-gnome-session.py")
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)


class GnomeSession(unittest.TestCase):
    def test_local_gdm_wayland_session(self):
        properties = {
            "User": "1000", "Class": "user", "Type": "wayland", "Seat": "seat0",
            "Remote": "no", "Active": "yes", "State": "active", "Service": "gdm-autologin",
        }
        sessions = "2 1000 finite seat0 tty2"

        def session_rows(fields):
            return "\n".join(f"{key}={value}" for key, value in fields.items())

        with patch.object(PROBE, "command", side_effect=[sessions, session_rows(properties)]):
            self.assertEqual(PROBE.login_session(1000), {"id": "2", **properties})
        for fields in ({"Type": "x11"}, {"Service": "sshd"}, {"Remote": "yes"}, {"Active": "no"}):
            with self.subTest(fields=fields), patch.object(
                PROBE, "command", side_effect=[sessions, session_rows({**properties, **fields})]
            ), self.assertRaisesRegex(ValueError, "Expected one active local GDM Wayland"):
                PROBE.login_session(1000)

    def test_wayland_callback_requires_valid_reply(self):
        for reply in (struct.pack("=III", 2, 12 << 16, 0), struct.pack("=III", 1, 12 << 16, 0), b""):
            with self.subTest(reply=reply):
                client, compositor = socket.socketpair()
                with client, compositor:
                    client.settimeout(1)
                    compositor.sendall(reply)
                    compositor.shutdown(socket.SHUT_WR)
                    if reply == struct.pack("=III", 2, 12 << 16, 0):
                        PROBE.wayland_roundtrip(client)
                        self.assertEqual(compositor.recv(12), struct.pack("=III", 1, 12 << 16, 2))
                    else:
                        with self.assertRaisesRegex(ValueError, "did not acknowledge"):
                            PROBE.wayland_roundtrip(client)

    def test_provenance_requires_bundled_and_locked_foundation(self):
        expected = {"rev": "a" * 40, "narHash": "sha256-" + "a" * 43 + "="}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = root / "image"
            config = root / "config"
            image.mkdir()
            config.mkdir()
            lock = {
                "root": "root",
                "nodes": {"root": {"inputs": {"foundation": "foundation"}}, "foundation": {"locked": expected.copy()}},
            }
            (image / "foundation-source.json").write_text(json.dumps(expected))
            (config / "profile.json").write_text(json.dumps({"schema": 3, "foundation": "finite", "roles": ["developer"]}))
            (config / "flake.lock").write_text(json.dumps(lock))
            PROBE.check_foundation(expected, image, config)
            lock["nodes"]["foundation"]["locked"]["rev"] = "b" * 40
            (config / "flake.lock").write_text(json.dumps(lock))
            with self.assertRaisesRegex(ValueError, "Home Manager input"):
                PROBE.check_foundation(expected, image, config)
            (image / "foundation-source.json").write_text(json.dumps({"rev": expected["rev"]}))
            with self.assertRaisesRegex(ValueError, "in the image"):
                PROBE.check_foundation(expected, image, config)


if __name__ == "__main__":
    unittest.main()
