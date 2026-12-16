"""Apply Finite display names in the pinned Dakota ISO source before BuildStream."""
from pathlib import Path
import sys


# Match only display strings. The installer still enrolls Bluefin's key and
# uses the original D-Bus names, desktop ID, live UID and handover code.
LABELS = {
    '../build.py': (':Bluefin Live:/home/live:',),
    'data/org.projectbluefin.Installer.desktop': (
        'Name=Install Bluefin\n',
        'Comment=Install Bluefin on this computer\n',
    ),
    'ui/disk-selector.ui': (
        '>Install Bluefin<',
        '>Bluefin is installed on the disk you choose. Everything on that disk is erased.<',
    ),
    'ui/install-or-live.ui': ('>Try Bluefin<', '>Install Bluefin<', '>Welcome to Bluefin<'),
    'ui/installer-window.ui': ('>Install Bluefin<',),
    'ui/status-display.ui': ('>Installing Bluefin<', '>Keep Using Bluefin<'),
    'ui/installer.py': (
        '_("Installing Bluefin erases everything on {disk}.")',
        '_("Bluefin keeps installing in the background.")',
        '_("Bluefin Is Installed")',
        '_("Everything Bluefin comes with is installed.")',
        '_("Bluefin tries again the next time it starts with a network connection.")',
        '_("Installing Bluefin")',
        '_("Next, create your account. Bluefin keeps installing in the background.")',
    ),
}


def brand(installer):
    changes = {name: [(label, label.replace('Bluefin', 'Finite')) for label in labels]
               for name, labels in LABELS.items()}
    # The Finite image ships one square PNG here. Keep Dakota's icon
    # generator, runtime output path and desktop application ID intact.
    changes['icon.py'] = [
        ('LOGOS = "/usr/share/ublue-os/bluefin-logos"', 'LOGOS = "/usr/share/finite/branding"'),
        ('FALLBACK = "chicken.png"', 'FALLBACK = "finite.png"'),
    ]
    if any(p.is_symlink() for p in (installer, installer / 'ui', installer / 'data')):
        raise ValueError('Unexpected installer directory link')
    updates = {}
    for name, replacements in changes.items():
        source = installer / name
        if source.is_symlink() or not source.is_file():
            raise ValueError(f'Expected regular Dakota source {name}')
        text = source.read_bytes()
        for original, replacement in replacements:
            if text.count(original.encode()) != 1:
                raise ValueError(f'Review changed Dakota display strings in {name}')
            text = text.replace(original.encode(), replacement.encode())
        updates[source] = text
    # Validate every input before modifying the disposable checkout.
    for source, text in updates.items():
        source.write_bytes(text)


if __name__ == '__main__':
    brand(Path(sys.argv[1]))
