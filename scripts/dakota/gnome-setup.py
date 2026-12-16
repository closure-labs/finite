"""Drive GNOME Initial Setup and GDM on the private Dakota VM display.

The host submits account input after GDM takes over the seat, then signs
in on the installed disk. Guest checks must separately prove the handover,
Wayland desktop, account identity and Foundation activation.
"""
import re


ACCOUNT = 'finite-desktop'


def _identity(frame):
    # OCR can join the two words where GNOME draws the hyphen.
    return frame.point('finite desktop') or frame.point('finitedesktop')


def _secret(ui, password):
    # Only accept the disposable host-generated hex value. Neither the frame
    # nor a QMP exception containing keyboard input belongs in the CI log.
    if not isinstance(password, str) or not re.fullmatch(r'[0-9a-f]{24}', password):
        raise ValueError('Invalid disposable GNOME input')
    try:
        ui.type_text(password)
    except Exception:
        raise RuntimeError('Could not type private GNOME input') from None


def _page(ui, name, predicate, timeout=120):
    def check(frame):
        if frame.has('account setup could not start') or frame.has('installation failed'):
            raise RuntimeError('Dakota failed during graphical handover')
        if frame.has('setup failed') or frame.has('passwords do not match'):
            raise RuntimeError('GNOME Initial Setup rejected the account')
        # Setup can start while the live screen is still transitioning.
        # Only enter data on a wizard page free of the installer or cover.
        if any(frame.has(label) for label in ('starting account setup', 'installing finite',
                                              'disk encryption', 'recovery key', 'restart now')):
            return False
        return predicate(frame)

    return ui.wait(name, check, timeout=timeout)


def _next(ui):
    # GIS 51.1 gis-assistant.c defines _Next. Its blue button is not
    # consistently legible to OCR. Always gate on the following page.
    ui.keys('alt', 'n')


def _password_page(frame):
    return (frame.has('set a password for') and bool(_identity(frame))
            and not frame.has('about you') and not frame.has('enterprise login'))


def _summary(frame):
    return frame.has('setup complete') and (frame.has('all done') or frame.has('ready to be used'))


def initial_setup(ui, password):
    """Create the account during Dakota's offline handover to GNOME 51.1."""
    # GIS rotates its greeting every five seconds. Identify the persistent
    # language chooser instead, after the observer verified the active seat.
    _page(ui, 'gis-language', lambda s: s.has('english') and (
        s.has('united states') or s.has('deutsch')) and not s.has('typing'), timeout=600)
    _next(ui)
    _page(ui, 'gis-keyboard', lambda s: s.has('typing', 'keyboard layout'))
    _next(ui)
    # The offline guest has no Wi-Fi adapter, so GIS omits Network.
    _page(ui, 'gis-privacy', lambda s: s.has('privacy', 'location services'))
    _next(ui)
    zone = _page(ui, 'gis-time-zone', lambda s: s.has('time zone', 'search'))
    # CcTimezoneMap picks the nearest city. A point in the map avoids
    # depending on network geolocation or the text completion popover.
    ui.click(zone.width // 2, zone.height * 3 // 5)
    ui.pause(1)
    _next(ui)

    _page(ui, 'gis-account', lambda s: s.has('about you') and (
        s.has('parental controls') or s.has('username') or s.has('full name')))
    # GIS focuses Full Name. The pinned generate_username() preserves '-'.
    ui.type_text(ACCOUNT)
    ui.pause(2)  # wait for the debounced local account validation
    _next(ui)
    _page(ui, 'gis-password', _password_page)
    # GNOME's own tests/openqa/tests/gnome_welcome.pm uses this tab order:
    # password, reveal toggle, confirmation.
    _secret(ui, password)
    ui.keys('tab')
    ui.keys('tab')
    _page(ui, 'gis-confirmation', _password_page)
    _secret(ui, password)
    ui.pause(2)
    _next(ui)
    ui.step('gis-password-submitted')
    _page(ui, 'gis-summary', _summary)
    # GIS starts saving the account asynchronously when this page appears.
    # _Start Using becomes sensitive only on completion. Never continue on a
    # visible save error or treat the summary itself as a successful login.
    for _ in range(30):
        ui.pause(2)
        frame = ui.screen()
        if frame.has('setup failed'):
            raise RuntimeError('GNOME Initial Setup could not save the account')
        if not _summary(frame):
            continue
        ui.keys('alt', 's')
        ui.pause(2)
        frame = ui.screen()
        if frame.has('setup failed'):
            raise RuntimeError('GNOME Initial Setup could not save the account')
        if not _summary(frame):
            ui.step('gis-start-submitted')
            return
    raise TimeoutError('GNOME Initial Setup did not leave the summary')


def login(ui, password):
    """Select the GIS account from the GDM list and submit one login."""
    user = ui.wait('gdm-user', lambda s: s.has('not listed') and bool(_identity(s)), timeout=600)
    ui.click(*_identity(user))
    ui.wait('gdm-password', lambda s: bool(_identity(s)) and not s.has('not listed')
            and not s.has('set a password') and s.gdm_password())
    _secret(ui, password)
    ui.keys('ret')
    ui.step('gdm-login-submitted')
