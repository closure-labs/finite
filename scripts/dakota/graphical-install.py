"""Exercise Dakota's GTK installer with real keyboard and pointer events.

Only the host can send input. The guest's separate root observer establishes
the disk identity, installer state and exact embedded archives. Do not log
screens, OCR, D-Bus results, or the private unlock record.
"""


def validate_ready(ready):
    if ready not in ({"disk": "vda", "serial": "finite-dakota-target"},
                     {"disk": "vdb", "serial": "finite-dakota-target"}):
        raise ValueError("Missing disposable target proof for the installer UI")
    return ready["disk"]


def row_point(screen, disk):
    # The model of a virtio disk may be empty. The GTK row always shows
    # human_readable_size(64 * 1024**3) plus the kernel device name.
    if screen.has("vdb" if disk == "vda" else "vda"):
        return None
    return screen.point(disk) or screen.point("64gb") or screen.point("64 gb")


def welcome_button(screen):
    # GNOME may use the first click to focus the window. Never repeat
    # input at a stale coordinate or click the identically named title.
    if any(screen.has(label) for label in ("destination", "erase disk", "disk encryption", "cancel")):
        return None
    for trial in screen.points("try bluefin"):
        for button in screen.points("install bluefin"):
            if button[0] > trial[0] and abs(button[1] - trial[1]) <= 16:
                return button
    return None


def destination(ui, disk):
    seen = set()

    def disk_page(screen):
        if screen.has("erase disk") or screen.has("cancel"):
            raise RuntimeError("Unexpected confirmation before disk selection")
        # Only fixed labels leave the VM. Never print captured text, disk
        # contents or a screenshot, even when a layout is unrecognized.
        row = row_point(screen, disk)
        for label, found in (("destination-heading", screen.has("destination")), ("target-row", row),
                             ("encryption-row", screen.has("disk encryption")),
                             ("secure-boot-row", screen.has("secure boot"))):
            if found and label not in seen:
                ui.step("installer-" + label)
                seen.add(label)
        return screen.has("destination") and row

    screen = ui.wait("installer-welcome", welcome_button, timeout=240)
    ui.click(*welcome_button(screen))
    ui.pause(2)
    screen = ui.wait("installer-navigation", lambda s: disk_page(s) or welcome_button(s))
    if welcome_button(screen):
        ui.step("installer-welcome-still-visible")
        ui.click(*welcome_button(screen))
        ui.pause(1)
        screen = ui.wait("installer-destination", disk_page)
    else:
        ui.step("installer-destination")

    # The security group can be below the fold. Verify both settings
    # before selecting the disk, then re-locate the row after scrolling.
    if not screen.has("disk encryption", "secure boot"):
        ui.scroll("down", screen.point("destination"))
        settings = ui.wait("installer-security", lambda s: s.has("disk encryption", "secure boot")
                           and not s.has("erase disk") and not s.has("cancel"))
        ui.scroll("up", settings.point("secure boot"))
        screen = ui.wait("installer-target-after-scroll", disk_page)
    return row_point(screen, disk)


def install(ui, ready):
    disk = validate_ready(ready)
    ui.click(*destination(ui, disk))
    ui.pause(1)
    # The header action is above the disk list. Never use a matching word in
    # a subtitle, or send a blind Return to a destructive confirmation.
    def selected(screen):
        button, row = screen.point("install"), row_point(screen, disk)
        return screen.has("destination") and button and row and button[1] < row[1] and button[0] > screen.width / 2

    screen = ui.wait("installer-selected", selected)
    ui.click(*screen.point("install"))
    ui.pause(1)
    confirm = ui.wait("installer-confirm", lambda s: s.has("erase disk", "cancel")
                      and s.point("erase and install") and row_point(s, disk))
    if confirm.has("contains data") or confirm.has("will not be encrypted"):
        raise RuntimeError("Unexpected installer confirmation")
    ui.click(*confirm.point("erase and install"))
    ui.wait("installer-progress", lambda s: not s.has("erase disk") and not s.has("destination") and (
        s.has("installing bluefin") or s.has("bluefin is installed", "restart now")))
    ui.step("installation-started")


def restart(ui):
    # The observer has already verified the key and queued MOK. The fixed
    # restart bar stays visible even when the key is below the fold.
    def completion(screen):
        return (not screen.has("destination") and not screen.has("disk encryption")
                and screen.has("bluefin is installed", "restart now"))

    screen = ui.wait("installer-completion", completion)
    if not screen.has("recovery key"):
        ui.scroll("down", screen.point("bluefin is installed"))
        screen = ui.wait("installer-recovery", lambda s: s.has("recovery key", "restart now")
                         and not s.has("destination") and not s.has("disk encryption"))
    ui.step("recovery-page-visible")
    ui.click(*screen.point("restart now"))
