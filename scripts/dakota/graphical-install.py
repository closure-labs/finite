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


def shell_overlay(screen):
    # GNOME 51 can start in Overview. The newly created account can also
    # get a tour prompt even though the live account suppresses it.
    if screen.has("welcome to", "skip", "take tour"):
        return "tour"
    if screen.has("type to search"):
        return "overview"
    return None


def foreground(ui, label, ready, timeout=120):
    # A window preview can contain every label from the real installer.
    # Escape closes Overview or invokes Skip on the welcome dialog. Never
    # click through a modal or use a coordinate from the previous frame.
    def candidate(screen):
        return shell_overlay(screen) or ready(screen)

    dismissed = set()
    screen = ui.wait(label, candidate, timeout=timeout)
    while overlay := shell_overlay(screen):
        if overlay in dismissed:
            raise RuntimeError("GNOME Shell still obscures the installer")
        dismissed.add(overlay)
        ui.step("installer-dismiss-" + overlay)
        ui.keys("esc")
        ui.pause(1)
        # The compositor can repeat the pre-Escape frame. Wait for the
        # overlay to leave without sending more input. Once it has left,
        # seeing it again is a new obstruction, even after a blank frame.
        screen = ui.wait("installer-dismissed-" + overlay,
                         lambda s, old=overlay: shell_overlay(s) != old, timeout=15)
        if not candidate(screen):
            screen = ui.wait(label, candidate, timeout=timeout)
    return screen


def wait_unobscured(ui, label, ready):
    # Only a new session at launch or handover can need dismissal. Reject
    # overlays during navigation, confirmation and recovery.
    def check(screen):
        if shell_overlay(screen):
            raise RuntimeError("GNOME Shell obscures the active installer")
        return ready(screen)

    return ui.wait(label, check)


def welcome_button(screen):
    # GNOME may use the first click to focus the window. Never repeat
    # input at a stale coordinate or click the identically named title.
    if shell_overlay(screen) or any(screen.has(label) for label in (
            "destination", "erase disk", "disk encryption", "cancel")):
        return None
    for trial in screen.points("try finite"):
        for button in screen.points("install finite"):
            if button[0] > trial[0] and abs(button[1] - trial[1]) <= 16:
                return button
    return None


def automatic_unlock(screen):
    # The December installer also offers a passphrase. Leave the controls
    # untouched and require the displayed automatic option. The observer
    # independently checks GetUnlock and the installed guest checks the TPM.
    return (screen.has("unlock at startup", "automatically")
            and not screen.has("passphrase"))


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
                             ("automatic-unlock", automatic_unlock(screen)),
                             ("secure-boot-row", screen.has("secure boot"))):
            if found and label not in seen:
                ui.step("installer-" + label)
                seen.add(label)
        return screen.has("destination") and row

    # At small heights the welcome actions can be below the fold. Only
    # scroll over vendor welcome content and still require the paired buttons.
    screen = foreground(ui, "installer-launch", lambda s: welcome_button(s) or s.has(
        "welcome to finite", "try it for as long"), timeout=240)
    if not welcome_button(screen):
        ui.scroll("down", screen.point("welcome to finite"))
        screen = wait_unobscured(ui, "installer-welcome", welcome_button)
    else:
        ui.step("installer-welcome")
    ui.click(*welcome_button(screen))
    ui.pause(2)
    screen = wait_unobscured(ui, "installer-navigation", lambda s: disk_page(s) or welcome_button(s))
    if welcome_button(screen):
        ui.step("installer-welcome-still-visible")
        ui.click(*welcome_button(screen))
        ui.pause(1)
        screen = wait_unobscured(ui, "installer-destination", disk_page)
    else:
        ui.step("installer-destination")

    # The security group can be below the fold. Verify all three settings
    # before selecting the disk, then re-locate the row after scrolling.
    if not (screen.has("disk encryption", "secure boot") and automatic_unlock(screen)):
        ui.scroll("down", screen.point("destination"))
        settings = wait_unobscured(ui, "installer-security", lambda s: s.has("disk encryption", "secure boot")
                                   and automatic_unlock(s) and not s.has("erase disk") and not s.has("cancel"))
        ui.scroll("up", settings.point("secure boot"))
        screen = wait_unobscured(ui, "installer-target-after-scroll", disk_page)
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

    screen = wait_unobscured(ui, "installer-selected", selected)
    ui.click(*screen.point("install"))
    ui.pause(1)
    confirm = wait_unobscured(ui, "installer-confirm", lambda s: s.has("erase disk", "cancel")
                              and s.point("erase and install") and row_point(s, disk))
    if confirm.has("contains data") or confirm.has("will not be encrypted"):
        raise RuntimeError("Unexpected installer confirmation")
    ui.click(*confirm.point("erase and install"))
    # No second click or wait on the fleeting migration cover. The host
    # must get the observer's proof of installation and GDM handover next.
    ui.step("installer-erase-submitted")


def restart(ui):
    # The observer has verified the new user's session, key and queued MOK.
    def completion(screen):
        return (not screen.has("destination") and not screen.has("disk encryption")
                and screen.has("finite is installed", "restart now"))

    screen = foreground(ui, "installer-resumed", completion)
    ui.step("installer-completion")
    # The fixed restart bar stays visible even when the key is below the fold.
    if not screen.has("recovery key"):
        ui.scroll("down", screen.point("finite is installed"))
        screen = wait_unobscured(ui, "installer-recovery", lambda s: s.has("recovery key", "restart now")
                                 and not s.has("destination") and not s.has("disk encryption"))
    ui.step("recovery-page-visible")
    ui.click(*screen.point("restart now"))
