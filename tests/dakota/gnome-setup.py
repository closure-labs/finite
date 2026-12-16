"""Offline tests of the private GNOME UI input sequence and its fail-closed guards."""
import contextlib
import io
from pathlib import Path
import re
import runpy
import secrets
import unittest

SETUP = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'scripts/dakota/gnome-setup.py'))
PAGES = (
    'English United States Deutsch',
    'Typing Select your keyboard layout or an input method.',
    'Privacy Location Services',
    'Time Zone You can also search for a city to set it yourself.',
    'About You Set up parental controls for this user',
)
PASSWORD = 'Set a Password for finite-desktop'
COMPLETE = 'Setup Complete All done! Finite is ready to be used.'
LOGIN = 'finite-desktop Not listed?'
PROMPT = 'finite-desktop Password'


class Frame:
    width, height = 1280, 800

    def __init__(self, text):
        self.words = re.findall('[a-z0-9]+', text.lower())

    def has(self, *phrases):
        text = ' ' + ' '.join(self.words) + ' '
        return all(' ' + phrase + ' ' in text for phrase in phrases)

    def point(self, phrase):
        return (500, 350) if self.has(phrase) else None

    def gdm_password(self):
        return self.has('password')


class Console:
    def __init__(self, *frames):
        self.frames = iter(frames)
        self.actions = []

    def wait(self, label, predicate, timeout=120):
        for _ in range(timeout):
            frame = self.screen()
            if predicate(frame):
                self.step(label)
                return frame
        raise TimeoutError(label)

    def screen(self):
        return Frame(next(self.frames, ''))

    def keys(self, *keys):
        self.actions.append(keys)

    def click(self, x, y):
        self.actions.append((x, y))

    def type_text(self, text):
        self.actions.append('account' if text == SETUP['ACCOUNT'] else 'private')

    def step(self, name):
        self.actions.append(name)

    def pause(self, seconds):
        pass


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.password = secrets.token_hex(12)

    def test_gis_from_full_name_through_async_summary(self):
        ui = Console(*PAGES, PASSWORD, PASSWORD, COMPLETE, COMPLETE, COMPLETE, COMPLETE, '')
        SETUP['initial_setup'](ui, self.password)
        self.assertEqual(ui.actions, [
            'gis-language', ('alt', 'n'), 'gis-keyboard', ('alt', 'n'),
            'gis-privacy', ('alt', 'n'), 'gis-time-zone', (640, 480), ('alt', 'n'),
            'gis-account', 'account', ('alt', 'n'), 'gis-password', 'private', ('tab',), ('tab',),
            'gis-confirmation', 'private', ('alt', 'n'), 'gis-password-submitted', 'gis-summary',
            ('alt', 's'), ('alt', 's'), 'gis-start-submitted',
        ])

    def test_gis_language_uses_the_chooser_during_a_rotating_greeting(self):
        for chooser in ('Willkommen Deutsch English', 'Bienvenue English United States'):
            ui = Console(chooser, *PAGES[1:], PASSWORD, PASSWORD, COMPLETE, COMPLETE, '')
            SETUP['initial_setup'](ui, self.password)
            self.assertEqual(ui.actions[:3], ['gis-language', ('alt', 'n'), 'gis-keyboard'])
        for wrong in ('Welcome English', 'Typing English United States', 'Starting account setup ' + PAGES[0]):
            ui = Console(wrong)
            with self.assertRaisesRegex(TimeoutError, 'gis-language'):
                SETUP['initial_setup'](ui, self.password)
            self.assertFalse(ui.actions)

    def test_no_password_on_unexpected_page_or_other_account(self):
        for wrong in ('', 'Set a Password for live', 'Password', PASSWORD + ' Enterprise Login'):
            with self.subTest(page=wrong):
                ui = Console(*PAGES, wrong)
                with self.assertRaises(TimeoutError):
                    SETUP['initial_setup'](ui, self.password)
                self.assertNotIn('private', ui.actions)

    def test_no_password_when_installer_overlaps_or_reports_failed_handover(self):
        for overlay in ('Starting account setup', 'Installing Finite', 'Recovery Key', 'Restart Now'):
            ui = Console(*PAGES, PASSWORD + ' ' + overlay)
            with self.assertRaises(TimeoutError):
                SETUP['initial_setup'](ui, self.password)
            self.assertNotIn('private', ui.actions)
        for error in ('Account Setup Could Not Start', 'Installation Failed'):
            ui = Console(*PAGES, error)
            with self.assertRaisesRegex(RuntimeError, 'graphical handover'):
                SETUP['initial_setup'](ui, self.password)
            self.assertNotIn('private', ui.actions)

    def test_failed_or_stuck_summary_is_not_login(self):
        for outcome in (['Setup Failed'], [COMPLETE, 'Setup Failed'], [COMPLETE] * 64):
            with self.assertRaises((TimeoutError, RuntimeError)):
                ui = Console(*PAGES, PASSWORD, PASSWORD, *outcome)
                SETUP['initial_setup'](ui, self.password)
            self.assertNotIn('gis-start-submitted', ui.actions)

    def test_gdm_requires_account_then_prompt(self):
        ui = Console('', LOGIN, LOGIN, PROMPT)
        SETUP['login'](ui, self.password)
        self.assertEqual(ui.actions, [
            'gdm-user', (500, 350), 'gdm-password', 'private', ('ret',), 'gdm-login-submitted',
        ])
        for blocked in ((PROMPT,), ('live Not listed?', PROMPT), (LOGIN, PASSWORD),
                        (LOGIN, 'live Password'), (LOGIN, LOGIN), (LOGIN, 'finite-desktop')):
            ui = Console(*blocked)
            with self.assertRaises(TimeoutError):
                SETUP['login'](ui, self.password)
            self.assertNotIn('private', ui.actions)

    def test_input_errors_cannot_expose_typed_value(self):
        ui = Console(LOGIN, PROMPT)

        def fail(text):
            raise ValueError(text)

        ui.type_text = fail
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            with self.assertRaises(RuntimeError) as failure:
                SETUP['login'](ui, self.password)
        self.assertTrue(failure.exception.__suppress_context__)
        self.assertNotIn(self.password, output.getvalue() + str(failure.exception))

    def test_invalid_disposable_input_rejected(self):
        ui = Console(LOGIN, PROMPT)
        with self.assertRaises(ValueError):
            SETUP['login'](ui, self.password + '\n')
        self.assertNotIn('private', ui.actions)


if __name__ == '__main__':
    unittest.main()
