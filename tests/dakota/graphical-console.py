"""Offline checks for the host side of the graphical Dakota console."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[2]
GUI = runpy.run_path(str(ROOT / "scripts/dakota/graphical-console.py"))


def token(word, x, y, line=1, block=1):
    return f"5\t1\t{block}\t1\t{line}\t1\t{x}\t{y}\t10\t10\t95\t{word}\n".encode()


def response(data):
    return json.dumps(data).encode() + b"\n"


class GraphicalConsoleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "screen.ppm"
        self.guest = SimpleNamespace(deadline=time.monotonic() + 30,
                                     check_failure=Mock(), read_console=Mock(return_value=True))
        self.channel = Mock()
        self.ui = GUI["Console"](self.guest, self.channel, self.path)

    def messages(self):
        return [json.loads(event.args[0]) for event in self.channel.write.call_args_list]

    def test_display_and_tablet_are_private(self):
        self.assertEqual(GUI["devices"](), [
            "-device", "virtio-vga,xres=1280,yres=800", "-device", "qemu-xhci,id=guiusb",
            "-device", "usb-tablet,bus=guiusb.0"])

    def test_malformed_frames_are_removed_before_ocr(self):
        raw = b"P6\n1 1\n255\n\x01\x02\x03"
        for data in (raw[:-1], raw + b"X", b"P6\n0 0\n255\n", b"P6\n65535 65535\n255\n",
                     b"P6\n1 1\n1\nabc", b"P5\n1 1\n255\nabc"):
            with self.subTest(data=data), patch("subprocess.check_output") as ocr:
                self.path.write_bytes(data)
                self.channel.readline.return_value = response({"return": {}})
                with self.assertRaises(RuntimeError):
                    self.ui.screen()
                self.assertFalse(self.path.exists())
                ocr.assert_not_called()

    def test_two_private_views_one_frame_and_only_fixed_step_label_logged(self):
        self.path.write_bytes(b"P6\n16 8\n255\n" + b"\x00\xff\x00\xff\x00\xff" * 64)
        self.channel.readline.side_effect = [response({"event": "DUMMY"}), response({"return": {}})]
        with patch("subprocess.check_output") as ocr, redirect_stdout(StringIO()) as output:
            ocr.side_effect = [token("Installer", 0, 0) + token("private!", 12, 0),
                               token("Next", 20, 4)]
            frame = self.ui.wait("installer-ready", lambda s: s.has("Installer", "next"))
        self.assertEqual(output.getvalue(), "Dakota graphical VM reached installer-ready\n")
        self.assertFalse(self.path.exists())
        self.assertEqual(self.messages(), [{"execute": "screendump", "arguments": {"filename": str(self.path)}}])
        self.assertTrue(frame.has("installer PRIVATE"))
        self.assertFalse(frame.has("private next"))
        self.assertFalse(frame.has("install"))
        self.assertEqual(frame.point("Next?"), (12, 4))
        self.assertEqual(ocr.call_count, 2)
        self.assertTrue(ocr.call_args_list[0].kwargs["input"].startswith(
            b"P5\n32 16\n255\n\x00\x00\xff\xff"))
        for invocation in ocr.call_args_list:
            self.assertEqual(invocation.args[0][1], "stdin")
            self.assertEqual(invocation.kwargs["stderr"], subprocess.DEVNULL)
        self.guest.check_failure.assert_called()
        self.guest.read_console.assert_called()

    def test_light_label_needs_matching_edges_on_the_same_row(self):
        for shade in (28, 132):  # Adwaita destructive and suggested actions
            row = bytes([shade]) * 8 + b"\xff" * 5 + bytes([shade]) * 8
            view = GUI["button_view"](len(row), row)
            self.assertEqual(view, b"\xff" * 8 + b"\x00" * 5 + b"\xff" * 8)
            self.assertEqual(GUI["button_view"](len(row), row[:-8] + b"\x38" * 8), b"\xff" * len(row))
            self.assertEqual(GUI["button_view"](10, row), b"\xff" * len(row))

    def test_installer_reads_midtone_rows_in_the_same_frame(self):
        self.ui.installer = True
        self.path.write_bytes(b"P6\n16 8\n255\n" + b"\x00\x32\x00\x00\xc8\x00" * 64)
        self.channel.readline.return_value = response({"return": {}})
        with patch("subprocess.check_output") as ocr:
            ocr.side_effect = [token("Destination", 0, 0), token("Install", 0, 0),
                               token("Disk", 0, 0) + token("Encryption", 12, 0)]
            frame = self.ui.screen()
        self.assertTrue(frame.has("destination", "disk encryption", "install"))
        self.assertFalse(frame.has("install disk"))
        self.assertEqual(len(self.messages()), 1)
        self.assertFalse(self.path.exists())
        self.assertEqual(ocr.call_count, 3)
        self.assertTrue(ocr.call_args_list[2].kwargs["input"].startswith(
            b"P5\n32 16\n255\n\x00\x00\xff\xff"))

    def test_ocr_geometry_and_lines(self):
        with patch("subprocess.check_output") as ocr:
            ocr.return_value = (
                token("Install", 10, 20) + token("Bluefin", 50, 20)
                + token("INSTALL", 150, 200, line=2) + token("Bluefin.", 190, 200, line=2)
                + token("Install", 152, 199, block=2) + token("Bluefin", 190, 200, block=2)
                + token("Try", 0, 180, line=3) + token("Bluefin", 270, 180, line=4)
                + token("outside", -5, 30, line=5) + token("clipped", 288, 295, line=6))
            frame = GUI["Screen"](150, 150, GUI["recognize"](150, 150, bytes(150 * 150)))
        self.assertEqual(frame.points("Install Bluefin"), [(17, 12), (87, 102)])
        self.assertEqual(frame.point("Install Bluefin"), (87, 102))
        self.assertFalse(frame.has("try bluefin"))
        self.assertIsNone(frame.point("outside"))
        self.assertIsNone(frame.point("clipped"))
        self.assertIsNone(frame.point(""))

    def test_gdm_field_fallback_scopes_ocr_to_the_center_line(self):
        frame = GUI["Screen"](1280, 800, [[("password", 0, 10, 30, 40)]], bytes(1280 * 800))
        with patch("subprocess.check_output") as ocr:
            ocr.return_value = token("Passphrase", 10, 10)
            self.assertFalse(frame.gdm_password())
            ocr.return_value = token("Password", 10, 10)
            self.assertTrue(frame.gdm_password())
            self.assertIn("7", ocr.call_args.args[0])
            self.assertTrue(ocr.call_args.kwargs["input"].startswith(b"P5\n620 114\n255\n"))

    def test_input_chords_and_absolute_coordinates(self):
        self.ui.pause = Mock()
        self.channel.readline.return_value = response({"return": {}})
        with self.assertRaises(ValueError):
            self.ui.click(0, 0)
        self.ui.size = 1280, 800
        with self.assertRaises(ValueError):
            self.ui.click(0, 800)
        with self.assertRaises(ValueError):
            self.ui.type_text("a\nb")
        self.channel.write.assert_not_called()
        self.ui.keys("alt", "n")
        self.ui.type_text("F-8, x")
        self.ui.click(639, 399)
        self.ui.scroll("down", (320, 200))
        self.ui.scroll("up", (100, 100))
        with self.assertRaises(ValueError):
            self.ui.scroll("left", (0, 0))
        messages = self.messages()
        self.assertEqual([[k["data"] for k in msg["arguments"]["keys"]] for msg in messages[:7]],
                         [["alt", "n"], ["shift", "f"], ["minus"], ["8"], ["comma"], ["spc"], ["x"]])
        events = [msg["arguments"]["events"] for msg in messages[7:]]
        self.assertEqual([event["data"]["value"] for event in events[0]], [16371, 16363])
        self.assertEqual([event["data"]["value"] for event in events[3]], [8204, 8212])
        self.assertEqual([(e["data"]["button"], e["data"]["down"])
                          for batch in events for e in batch if e["type"] == "btn"],
                         [("left", True), ("left", False)]
                         + [("wheel-down", True), ("wheel-down", False)] * 4
                         + [("wheel-up", True), ("wheel-up", False)] * 4)

    def test_guest_and_clock_fail_closed(self):
        self.guest.read_console.return_value = False
        with self.assertRaisesRegex(RuntimeError, "exited early"):
            self.ui.pause(10)
        self.guest.deadline = 0
        with self.assertRaisesRegex(RuntimeError, "deadline"):
            self.ui.keys("ret")
        self.channel.write.assert_not_called()

    def test_neither_ocr_nor_monitor_errors_echo_input(self):
        with redirect_stdout(StringIO()) as output:
            with self.assertRaises(ValueError):
                self.ui.step("bad\nlabel")
            with patch("subprocess.check_output", side_effect=subprocess.CalledProcessError(1, "private")):
                with self.assertRaisesRegex(RuntimeError, "^Graphical VM text recognition failed$"):
                    GUI["recognize"](2, 2, bytes(4))
            for error in (b"private\n", b"x" * 65536 + b"\n", response({"error": {"desc": "private"}})):
                self.channel.readline.return_value = error
                with self.assertRaises(RuntimeError) as check:
                    self.ui.type_text("private")
                self.assertNotIn("private", str(check.exception))
        self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
