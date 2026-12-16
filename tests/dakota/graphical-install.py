"""Drive the same OCR geometry and state transitions as the QMP host."""
import base64
import contextlib
from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2] / "scripts/dakota"
DRIVER = runpy.run_path(str(ROOT / "graphical-install.py"))
SCREEN = runpy.run_path(str(ROOT / "graphical-console.py"))
OBSERVER = runpy.run_path(str(ROOT / "qualify-iso-install.py"))
HARNESS = runpy.run_path(str(ROOT / "qualify-dakota-iso.py"))
READY = dict(disk="vda", serial="finite-dakota-target")


def page(*labels):
    return SCREEN["Screen"](1280, 800, [
        [(word, 2*x-10, 2*y-5, 2*x+10, 2*y+5) for word in SCREEN["words"](label)]
        for label, x, y in labels])


WELCOME = page(("Install Finite", 640, 60), ("Try Finite", 520, 480), ("Install Finite", 750, 480))
DISKS = [("Install", 1000, 60), ("Destination", 300, 120), ("Disk Encryption", 400, 340),
         ("Unlock at Startup", 400, 400), ("Automatically", 760, 400), ("Secure Boot", 340, 465)]
DEST = page(*DISKS, ("64GB · vda", 400, 200))
DIALOG = [("Erase Disk?", 640, 320), ("Cancel", 550, 470), ("Erase and Install", 720, 470)]
DISK = ("Installing Finite erases everything on Disk (64GB, vda).", 640, 390)
CONFIRM = page(*DIALOG, DISK)
PROGRESS = page(("Installing Finite", 640, 260))
SUCCESS = [("Finite Is Installed", 640, 190), ("Restart Now", 640, 680)]
RECOVERY = page(*SUCCESS, ("Recovery Key", 640, 320))
TOUR = [("Welcome to Finite", 640, 340), ("Skip", 520, 485), ("Take Tour", 760, 485)]
OVERVIEW = ("Type to search", 640, 35)


class Console:
    def __init__(self, *frames):
        self.frames = iter(frames)
        self.clicks = []
        self.events = []
        self.scrolls = []
        self.keystrokes = []
        self.waits = []

    def wait(self, label, predicate, timeout=120):
        self.waits.append((label, timeout))
        for frame in self.frames:
            if predicate(frame):
                return frame
        raise TimeoutError(label)

    def click(self, x, y):
        self.clicks.append((x, y))

    def step(self, label):
        self.events.append(label)

    def pause(self, _):
        pass

    def scroll(self, direction, point):
        self.scrolls.append((direction, point))

    def keys(self, *keys):
        self.keystrokes.append(keys)


class TestGraphicalInstall(unittest.TestCase):
    def test_clicks_only_the_lower_welcome_action_then_the_selected_disk_and_explicit_confirmation(self):
        ui = Console(WELCOME, DEST, DEST, CONFIRM, RECOVERY)
        DRIVER["install"](ui, READY)
        self.assertEqual(ui.clicks, [(750, 480), (400, 200), (1000, 60), (720, 470)])
        DRIVER["restart"](ui)
        self.assertEqual(ui.events[-3:], ["installer-erase-submitted", "installer-completion", "recovery-page-visible"])
        self.assertFalse(ui.scrolls)
        self.assertEqual(ui.clicks[-1], (640, 680))
        self.assertFalse(ui.keystrokes)

    def test_fast_migration_requires_observer_evidence_before_setup(self):
        # No progress or cover frame between confirmation and the wizard.
        # A stale confirmation, blank screen or completion cannot supply the
        # handover proof or cause a second erase attempt.
        for stale in (CONFIRM, page(), RECOVERY, PROGRESS):
            ui = Console(WELCOME, DEST, DEST, CONFIRM, stale)
            guest = Mock()
            guest.installer_receipt.side_effect = [READY, {"displayHandover": False}]
            console = {"open_console": lambda *a, **kw: contextlib.nullcontext(ui)}
            setup = Mock()
            with self.assertRaisesRegex(ValueError, "graphical handover"):
                HARNESS["graphical_install"](guest, None, console, DRIVER, {"initial_setup": setup}, object())
            guest.installer_receipt.assert_called_with("FINITE_DAKOTA_SETUP_READY", timeout=600)
            setup.assert_not_called()
            self.assertIs(next(ui.frames), stale)
            self.assertEqual(ui.clicks.count((720, 470)), 1)
            self.assertFalse(ui.keystrokes)

    def test_unbranded_installer_is_not_the_finite_installer(self):
        ui = Console(page(("Try Bluefin", 520, 480), ("Install Bluefin", 750, 480)))
        with self.assertRaises(TimeoutError):
            DRIVER["install"](ui, READY)
        self.assertFalse(ui.clicks)
        ui = Console(page(("Bluefin Is Installed", 640, 190),
                          ("Recovery Key", 640, 320), ("Restart Now", 640, 680)))
        with self.assertRaises(TimeoutError):
            DRIVER["restart"](ui)
        self.assertFalse(ui.clicks)

    def test_refuse_passphrase_or_missing_automatic_unlock_before_selecting_disk(self):
        rows = [*DISKS[:4], DISKS[-1], ("64GB · vda", 400, 200)]
        for frame in (page(*rows), page(*rows, ("With a Passphrase", 740, 400)),
                      page(*rows, DISKS[4], ("Confirm Passphrase", 600, 430))):
            ui = Console(WELCOME, frame, frame)
            with self.assertRaises(TimeoutError):
                DRIVER["install"](ui, READY)
            self.assertEqual(ui.clicks, [(750, 480)])

    def test_skip_the_tour_once_and_reacquire_the_actual_completion_page(self):
        modal = page(*TOUR, *SUCCESS, ("Recovery Key", 640, 320))
        moved = page(("Finite Is Installed", 600, 160), ("Recovery Key", 600, 300),
                     ("Restart Now", 590, 610))
        for delay in ((), (modal, modal), (modal, page())):
            ui = Console(modal, *delay, moved)
            DRIVER["restart"](ui)
            self.assertEqual(ui.keystrokes, [("esc",)])
            self.assertEqual(ui.clicks, [(590, 610)])
            self.assertIn(("installer-dismissed-tour", 15), ui.waits)
        for wrong in (PROGRESS, DEST, page()):
            ui = Console(modal, wrong)
            with self.assertRaises(TimeoutError):
                DRIVER["restart"](ui)
            self.assertEqual(ui.keystrokes, [("esc",)])
            self.assertFalse(ui.clicks)
        ui = Console(page(*TOUR[:-1]))
        with self.assertRaises(TimeoutError):
            DRIVER["restart"](ui)
        self.assertFalse(ui.keystrokes)
        self.assertFalse(ui.clicks)

    def test_never_click_overview_previews_or_send_repeated_escape_to_a_stuck_dialog(self):
        preview = page(OVERVIEW, ("Try Finite", 530, 360), ("Install Finite", 700, 360))
        ui = Console(preview, preview, WELCOME, DEST, DEST, CONFIRM)
        DRIVER["install"](ui, READY)
        self.assertEqual(ui.keystrokes, [("esc",)])
        self.assertEqual(ui.clicks[0], (750, 480))
        ui = Console(page(*TOUR, OVERVIEW), page(OVERVIEW, *SUCCESS), RECOVERY)
        DRIVER["restart"](ui)
        self.assertEqual(ui.keystrokes, [("esc",), ("esc",)])
        self.assertEqual(ui.clicks, [(640, 680)])
        for stuck in (page(*TOUR, *SUCCESS), page(OVERVIEW, *SUCCESS)):
            ui = Console(stuck, stuck, stuck)
            with self.assertRaisesRegex(TimeoutError, "installer-dismissed-"):
                DRIVER["restart"](ui)
            self.assertEqual(ui.keystrokes, [("esc",)])
            self.assertFalse(ui.clicks)
            ui = Console(stuck, page(), stuck, RECOVERY)
            with self.assertRaisesRegex(RuntimeError, "still obscures"):
                DRIVER["restart"](ui)
            self.assertEqual(ui.keystrokes, [("esc",)])
            self.assertFalse(ui.clicks)

    def test_overlay_returning_during_recovery_or_confirmation_stops_input(self):
        modal = page(*TOUR, *SUCCESS, ("Recovery Key", 640, 320))
        ui = Console(modal, page(*SUCCESS), modal, RECOVERY)
        with self.assertRaisesRegex(RuntimeError, "obscures the active installer"):
            DRIVER["restart"](ui)
        self.assertEqual(ui.keystrokes, [("esc",)])
        self.assertFalse(ui.clicks)
        self.assertNotIn("recovery-page-visible", ui.events)
        preview = page(OVERVIEW, *DIALOG, DISK)
        ui = Console(WELCOME, DEST, DEST, preview, CONFIRM)
        with self.assertRaisesRegex(RuntimeError, "obscures the active installer"):
            DRIVER["install"](ui, READY)
        self.assertFalse(ui.keystrokes)
        self.assertEqual(ui.clicks, [(750, 480), (400, 200), (1000, 60)])
        self.assertNotIn("installer-erase-submitted", ui.events)

    def test_focus_click_rechecks_the_current_welcome_button_once(self):
        moved = page(("Try Finite", 500, 400), ("Install Finite", 710, 400))
        ui = Console(WELCOME, moved, DEST, DEST, CONFIRM)
        DRIVER["install"](ui, READY)
        self.assertEqual(ui.clicks, [(750, 480), (710, 400), (400, 200), (1000, 60), (720, 470)])
        ui = Console(WELCOME, moved, WELCOME)
        with self.assertRaises(TimeoutError):
            DRIVER["install"](ui, READY)
        self.assertEqual(ui.clicks, [(750, 480), (710, 400)])

    def test_short_welcome_still_requires_the_real_pair_of_actions(self):
        clipped = page(("Install Finite", 640, 60), ("Welcome to Finite", 640, 215),
                       ("Try it for as long as you like, or install it now.", 640, 295))
        ui = Console(clipped, WELCOME, DEST, DEST, CONFIRM)
        DRIVER["install"](ui, READY)
        self.assertEqual(ui.scrolls, [("down", (640, 215))])
        self.assertEqual(ui.clicks[0], (750, 480))
        for bad in (clipped, CONFIRM, DEST, page()):
            ui = Console(clipped, bad)
            with self.assertRaises(TimeoutError):
                DRIVER["install"](ui, READY)
            self.assertFalse(ui.clicks)

    def test_scrolling_rechecks_the_target_before_input(self):
        top = page(*DISKS[:-1], ("64GB · vda", 400, 200))
        security = page(*DISKS[2:])
        moved = page(*DISKS[:2], ("vda", 385, 188))
        ui = Console(WELCOME, top, security, moved, moved, CONFIRM)
        DRIVER["install"](ui, READY)
        self.assertEqual(ui.scrolls, [("down", (300, 120)), ("up", (340, 465))])
        self.assertEqual(ui.clicks[1], (385, 188))
        for invalid in (page(*DISKS[:2], ("64GB · vdb", 385, 188)), page()):
            ui = Console(WELCOME, top, security, invalid)
            with self.assertRaises(TimeoutError):
                DRIVER["install"](ui, READY)
            self.assertEqual(ui.clicks, [(750, 480)])

    def test_no_input_when_confirmation_appears_early_or_security_is_incomplete(self):
        ui = Console(WELCOME, CONFIRM)
        with self.assertRaises(RuntimeError):
            DRIVER["install"](ui, READY)
        self.assertEqual(ui.clicks, [(750, 480)])
        for setting in DISKS[2:]:
            ui = Console(WELCOME, page(*DISKS[:2], ("vda", 400, 200)), page(setting))
            with self.assertRaises(TimeoutError):
                DRIVER["install"](ui, READY)
            self.assertEqual(ui.clicks, [(750, 480)])

    def test_recovery_key_below_the_fold_is_required_before_restart(self):
        ui = Console(page(*SUCCESS), page(("Recovery Key", 600, 300), ("Restart Now", 600, 650)))
        DRIVER["restart"](ui)
        self.assertEqual(ui.scrolls, [("down", (640, 190))])
        self.assertEqual(ui.clicks, [(600, 650)])
        ui = Console(page(*SUCCESS), page(*SUCCESS))
        with self.assertRaises(TimeoutError):
            DRIVER["restart"](ui)
        self.assertFalse(ui.clicks)
        self.assertNotIn("recovery-page-visible", ui.events)

    def test_unverified_device_has_no_input(self):
        for value in ({}, {**READY, "serial": "other"}, {**READY, "disk": "nvme0n1"}):
            ui = Console()
            with self.assertRaises(ValueError):
                DRIVER["install"](ui, value)
            self.assertFalse(ui.clicks)

    def test_fail_closed_on_title_only_wrong_disk_and_missing_security_rows(self):
        for ui in (Console(page(("Try Finite", 520, 480), ("Install Finite", 640, 60))),
                   Console(WELCOME, page(*DISKS, ("64GB · vdb", 400, 200))),
                   Console(WELCOME, page(*DISKS[:-1], ("vda", 400, 200)))):
            with self.assertRaises(TimeoutError):
                DRIVER["install"](ui, READY)
            self.assertLessEqual(len(ui.clicks), 1)

    def test_refuse_dangerous_or_ambiguous_confirmation(self):
        for frame in (page(*DIALOG, DISK, ("This disk contains data", 630, 365)),
                      page(*DIALOG, DISK, ("The new system will not be encrypted", 640, 420)),
                      page(*DIALOG, ("64GB, vdb", 640, 390)), page(*DIALOG[:-1], DISK)):
            ui = Console(WELCOME, DEST, DEST, frame)
            with self.assertRaises((RuntimeError, TimeoutError)):
                DRIVER["install"](ui, READY)
            self.assertEqual(len(ui.clicks), 3)

    def test_missing_completion_or_key_stops_before_restart(self):
        for frame in (page(), page(("Finite login", 100, 70)), PROGRESS, page(*SUCCESS),
                      page(*DISKS, ("Finite is installed on the disk you choose", 550, 260),
                           ("Recovery key", 450, 360))):
            ui = Console(frame)
            with self.assertRaises(TimeoutError):
                DRIVER["restart"](ui)
            self.assertFalse(ui.clicks)

    def test_guest_observes_without_installing_or_restarting(self):
        daemon = Mock(spec_set=["GetStatus"])
        daemon.GetStatus.return_value = ("installing", "", 0, "", False, "")
        OBSERVER["wait_for_request"](daemon)
        daemon.GetStatus.return_value = ("finished", "", 1, "invalid", True, "")
        with self.assertRaisesRegex(OBSERVER["QualificationError"], "recovery-key"):
            OBSERVER["recovery_key"](daemon)
        daemon.GetStatus.return_value = ("failed", "", 0, "", False, "private")
        with self.assertRaisesRegex(OBSERVER["QualificationError"], "^install-stopped$"):
            OBSERVER["wait_for_request"](daemon)

    def test_graphical_observer_can_wait_for_gdm_without_blocking_multi_user_target(self):
        for graphical, kind in ((True, "exec"), (False, "oneshot")):
            args = HARNESS["credentials"]("observer", "run", stock_installed=True, graphical=graphical)
            service = base64.b64decode(args[1].split("service=", 1)[1]).decode()
            self.assertIn(f"Type={kind}\n", service)
            self.assertIn("After=finite-nix-first-boot.service", service)


if __name__ == "__main__":
    unittest.main()
