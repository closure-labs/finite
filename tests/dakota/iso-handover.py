"""Exercise the live observer with simulated logind, process and account data."""
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

GUEST = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'scripts/dakota/qualify-iso-install.py'))
ENV = GUEST['install'].__globals__
ERROR = GUEST['QualificationError']
LIVE = ('live', 900, '/live')
WIZARD = ('gnome-initial-setup', 61142, '/wizard')
ACCOUNT = ('finite-desktop', 1000, '/desktop')
GREETER = dict(Active=True, Remote=False, Type='wayland', Seat=('seat0', '/seat'),
               User=(61142, '/user'), Class='greeter', Service='gdm-launch-environment')


class TestHandover(unittest.TestCase):
    def setUp(self):
        self.log = self.enterContext(redirect_stderr(StringIO()))
        self.receipt = Mock()
        self.active = Mock(return_value=True)
        self.owned = Mock(return_value=True)
        self.journal = Mock(return_value=Mock(returncode=0, stdout=b'private output'))
        self.enterContext(patch.dict(ENV, emit_receipt=self.receipt, service_active=self.active,
                                    owned_executable=self.owned))
        self.enterContext(patch.object(ENV['time'], 'sleep'))
        self.enterContext(patch.object(ENV['subprocess'], 'run', self.journal))
        dbus = Mock(DBusException=RuntimeError)
        self.seat = GUEST['Seat'](dbus)
        self.properties = self.seat.login.GetAll
        self.properties.return_value = GREETER
        self.rows = self.seat.login.ListSessions
        self.rows.return_value = [('c1', 61142, WIZARD[0], 'seat0', '/wizard')]

    def test_local_wayland_session_has_verified_greeter_and_uid(self):
        setup = GUEST['setup_session']
        self.assertEqual(setup(self.seat), 61142)
        for fields in [dict(Active=False), dict(Remote=True), dict(Type='tty'),
                       dict(Seat=('seat1', '/other')), dict(User=(1234, '/other'))]:
            self.properties.return_value = GREETER | fields
            with self.assertRaisesRegex(ERROR, '^setup-seat$'):
                setup(self.seat)
        for fields in [dict(Class='user'), dict(Service='gdm-password')]:
            self.properties.return_value = GREETER | fields
            with self.assertRaisesRegex(ERROR, '^setup-service$'):
                setup(self.seat)
        self.properties.return_value = GREETER
        self.rows.return_value = [('c1', 61142, WIZARD[0], '', '/manager')]
        with self.assertRaisesRegex(ERROR, '^setup-seat$'):
            setup(self.seat)

    def test_must_see_both_sessions_before_live_ends(self):
        for rows in [[[LIVE], [], [WIZARD]], [[LIVE], [WIZARD]], [[WIZARD]]]:
            with self.assertRaisesRegex(ERROR, '^handover-order$'):
                GUEST['handover'](Mock(sessions=Mock(side_effect=rows)))
        with patch.object(ENV['time'], 'monotonic', side_effect=[0, 0, 481]):
            with self.assertRaisesRegex(ERROR, '^handover-timeout$'):
                GUEST['handover'](Mock(sessions=Mock(return_value=[LIVE, WIZARD])))
        self.receipt.assert_not_called()

    def test_handover_proof_requires_stable_seat_and_retained_input(self):
        def verify():
            rows = [[LIVE], [LIVE, WIZARD], [WIZARD]] + [[WIZARD]] * 17
            with patch.object(self.seat, 'sessions', side_effect=rows), patch.dict(ENV, no_desktop_users=Mock()):
                GUEST['verify_setup'](self.seat)

        self.properties.side_effect = [GREETER] * 9 + [GREETER | dict(Active=False)] + [GREETER] * 7
        with self.assertRaisesRegex(ERROR, '^setup-seat$'):
            verify()
        self.properties.side_effect = None
        for marker in [b'meta_seat_native_reclaim_devices', b'meta_renderer_resume']:
            self.journal.return_value.stdout = b'private output ' + marker
            with self.assertRaisesRegex(ERROR, '^setup-input$'):
                verify()
        self.journal.return_value.returncode = 1
        with self.assertRaisesRegex(ERROR, '^setup-journal$'):
            verify()
        self.receipt.assert_not_called()
        self.journal.return_value = Mock(returncode=0, stdout=b'private output')
        verify()
        self.receipt.assert_called_once_with('FINITE_DAKOTA_SETUP_READY', {'displayHandover': True})
        self.assertNotIn('private', self.log.getvalue())

    def test_real_manager_shell_and_wizard_are_required(self):
        self.active.return_value = False
        with self.assertRaisesRegex(ERROR, '^setup-manager$'):
            GUEST['setup_ready'](61142)
        self.active.return_value = True
        for results, expected in [([False], 'setup-shell'), ([True, False], 'setup-executable')]:
            self.owned.side_effect = results
            with self.assertRaisesRegex(ERROR, '^' + expected + '$'):
                GUEST['setup_ready'](61142)
        with TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / '123').mkdir()
            binary = proc / 'wizard'
            binary.touch()
            (proc / '123/exe').symlink_to(binary)
            status = proc / '123/status'
            status.write_text('Uid:\t61142\t61142\t61142\t61142\n')
            self.assertTrue(GUEST['owned_executable'](61142, binary, proc))
            self.assertFalse(GUEST['owned_executable'](61142, status, proc))
            status.write_text('Uid:\t61142\t61142\t0\t61142\n')
            self.assertFalse(GUEST['owned_executable'](61142, binary, proc))

    def test_no_preexisting_home_or_account(self):
        check = GUEST['no_desktop_users']
        with TemporaryDirectory() as directory:
            passwd, home = Path(directory) / 'passwd', Path(directory) / 'home'
            live = 'live:x:900:900::/home/live:/bin/bash\n'
            passwd.write_text(live)
            check(passwd, home)
            for user in ['finite-desktop:x:1000', 'finite-desktop:x:800', 'other:x:30001']:
                passwd.write_text(live + user + ':30000::/var/empty:/usr/bin/false\n')
                with self.assertRaisesRegex(ERROR, '^existing-account$'):
                    check(passwd, home)
            passwd.write_text(live)
            home.symlink_to('missing')
            with self.assertRaisesRegex(ERROR, '^existing-account$'):
                check(passwd, home)

    def test_live_desktop_must_belong_to_new_account(self):
        self.rows.return_value = [('c2', 1000, ACCOUNT[0], 'seat0', '/desktop')]
        self.properties.return_value = GREETER | dict(User=(1000, '/desktop'), Service='gdm-password', Class='user')
        check = GUEST['account_session']
        check(self.seat, 1000)
        with self.assertRaisesRegex(ERROR, '^account-session$'):
            check(self.seat, 1001)
        self.properties.return_value['Service'] = 'gdm-autologin'
        with self.assertRaisesRegex(ERROR, '^account-session$'):
            check(self.seat, 1000)
        self.properties.return_value['Service'] = 'gdm-password'
        self.owned.return_value = False
        with self.assertRaisesRegex(ERROR, '^account-shell$'):
            check(self.seat, 1000)


if __name__ == '__main__':
    unittest.main()
