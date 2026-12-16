"""Check the patched, pinned Dakota installer before building the ISO.

Run the actual callbacks with stand-ins for GTK, D-Bus and disk operations.
The graphical VM test separately exercises the compiled resources and logind.
"""
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET


def decorator(*args, **kwargs):
    return lambda function: function


class Transition(unittest.TestCase):
    def setUp(self):
        self.glib = Mock()
        gtk = Mock(Button=object, Box=object, Template=Mock(side_effect=decorator, Callback=decorator))
        adw = Mock(AlertDialog=object, Application=object, ApplicationWindow=object,
                   NavigationPage=object, ActionRow=object)
        service = Mock(Object=object, method=decorator, signal=decorator)
        self.dbus = Mock(DBusException=Exception, service=service)
        with patch.dict(sys.modules, {
            'dbus': self.dbus, 'dbus.service': service, 'dbus.mainloop': Mock(),
            'dbus.mainloop.glib': Mock(), 'disks': Mock(), 'origin': Mock(),
            'gi': Mock(), 'gi.repository': Mock(GLib=self.glib, Gtk=gtk, Adw=adw),
        }):
            self.daemon = runpy.run_path(str(SOURCE / 'daemon.py'))['Installer']
            self.ui = runpy.run_path(str(SOURCE / 'ui/installer.py'))

    def test_no_handover_during_progress(self):
        self.assertFalse(hasattr(self.daemon, 'HandOver'))
        for name in ('daemon.py', 'ui/installer.py'):
            source = (SOURCE / name).read_text()
            self.assertNotIn('terminate-user', source)
            self.assertNotIn('HandOver', source)
        app = Mock()
        application = self.ui['InstallerApp']
        app._on_progress = lambda *args: application._on_progress(app, *args)
        application.start_install(app, Mock())
        for step, progress in [('Preparing', 0.1), ('Moving', 0.6), ('Done', 1.0)]:
            app.installer.on_progress(step, progress)
            app._status_content.StepLabel.set_label.assert_called_with(step)
        self.glib.timeout_add_seconds.assert_not_called()
        app.win.RestartBar.set_visible.assert_not_called()
        app.installer.restart.assert_not_called()

    def test_explicit_restart_and_optional_key(self):
        window = ET.parse(SOURCE / 'ui/installer-window.ui')
        bar = window.find(".//child[@type='bottom']/object[@id='RestartBar']")
        self.assertEqual(bar.findtext("property[@name='visible']"), 'False')
        self.assertEqual(bar.findtext(".//property[@name='label']"), 'Restart Now')
        self.assertEqual(bar.find(".//signal[@name='clicked']").get('handler'), 'clicked_restart')
        self.assertNotIn('Keep Using Bluefin', (SOURCE / 'ui/status-display.ui').read_text())
        for key, queued, warning in [('example', True, ''), ('', False, ''), ('', False, 'MOK failed')]:
            app = Mock()
            app.installer.status.return_value = ('finished', 'Done', 1.0, key, queued, warning)
            self.ui['InstallerApp']._on_finished(app)
            page = app._status_content
            page.RecoveryKey.set_label.assert_called_once_with(key)
            page.RecoveryKeyDisplay.set_visible.assert_called_once_with(bool(key))
            if queued or warning:
                page.SecureBootNote.set_visible.assert_called_once_with(True)
            app.win.RestartBar.set_visible.assert_called_once_with(True)
            app.installer.restart.assert_not_called()
            app.win.get_application.return_value = app
            self.ui['InstallerWindow'].clicked_restart(app.win)
            app.installer.restart.assert_called_once_with()

    def test_inhibitor_lifetime(self):
        for failure in ('inhibit', 'prepare', 'move', None):
            with self.subTest(failure=failure):
                installer = Mock(_state='preparing')
                installer._prepare.return_value = ('esp', 'root', 'target')
                manager = Mock()
                manager.Inhibit.return_value.take.return_value = 37
                self.dbus.Interface.return_value = manager
                if failure == 'inhibit':
                    manager.Inhibit.side_effect = OSError()
                elif failure == 'prepare':
                    installer._prepare.side_effect = OSError()
                elif failure == 'move':
                    installer._move.side_effect = OSError()
                worker = self.daemon._install
                with patch.dict(worker.__globals__, os=Mock(), log=Mock(), start_flatpak_preinstall=Mock()) as env:
                    worker(installer, 'disk', True, True)
                    if failure == 'inhibit':
                        installer._prepare.assert_not_called()
                        env['os'].close.assert_not_called()
                    else:
                        env['os'].close.assert_called_once_with(37)
                if failure:
                    self.assertEqual(installer._failed.call_args.kwargs, {'can_retry': failure != 'move'})
                else:
                    installer._failed.assert_not_called()
                    installer._move.assert_called_once_with('esp', 'root', 'target', True)
                    self.assertEqual(installer._state, 'finished')


if __name__ == '__main__':
    SOURCE = Path(sys.argv.pop(1))
    unittest.main()
