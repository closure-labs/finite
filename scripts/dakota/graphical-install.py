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


def install(ui, ready):
    disk = validate_ready(ready)
    def choice(screen):
        trial, button = screen.point("try bluefin"), screen.point("install bluefin")
        return trial and button and button[0] > trial[0] and abs(button[1] - trial[1]) <= 16

    welcome = ui.wait("installer-welcome", choice, timeout=240)
    ui.click(*welcome.point("install bluefin"))
    ui.pause(1)
    destination = ui.wait("installer-destination", lambda s: s.has("destination", "disk encryption",
                                                                   "secure boot") and row_point(s, disk))
    ui.click(*row_point(destination, disk))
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
    # The observer must first verify that installation finished, that the
    # key is valid and the exact MOK was queued. Require the live window to
    # survive the transfer. A login prompt or a black screen fails here.
    screen = ui.wait("installer-completion", lambda s: s.has("bluefin is installed", "recovery key")
                     and not s.has("destination") and not s.has("disk encryption"))
    ui.step("recovery-page-visible")
    if not screen.point("restart now"):
        ui.scroll_down()
        screen = ui.wait("installer-restart", lambda s: s.point("restart now"))
    ui.click(*screen.point("restart now"))
