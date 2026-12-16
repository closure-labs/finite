"""Check the administrator bridge with a harmless ID reporter, never a user package."""
import grp
import gzip
import hashlib
import json
import os
from pathlib import Path
import pwd
import stat
import subprocess
import tempfile


def require(condition):
    if not condition:
        raise RuntimeError("Password helper qualification failed")


def run(*args, user=None, expected=0):
    credentials = {} if user is None else dict(user=user.pw_uid, group=user.pw_gid, extra_groups=[])
    result = subprocess.run(args, cwd="/", capture_output=True, text=True, timeout=90,
                            env={"PATH": "/usr/bin", "HOME": user.pw_dir if user else "/root"},
                            **credentials)
    require(result.returncode == expected)
    return result.stdout.strip()


def check(work, identity):
    store = "/var/lib/finite-nix/bin/nix-store"
    tool = "/usr/libexec/finite/password-manager-setup"
    user = pwd.getpwnam("finite-nix-a")
    require(user.pw_uid > 0 and user.pw_gid > 0)
    name = "1Password-BrowserSupport"

    def add(directory, relative, data):
        path = work / directory / relative
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        path.chmod(0o755)
        return Path(run(store, "--add", work / directory))

    target = "share/1password/" + name
    package = add("fixture-package", target, identity)
    helper = package / target
    # Only the reviewed reporter is executable. The fixed helper reference
    # is inert data after the ELF, as required by the wrapper checks.
    wrapped = identity + os.fsencode(helper) + b"\0"
    wrapper = add("fixture-wrapper", "bin/" + name, wrapped)
    state = Path("/var/lib/finite/password-managers/1password")
    destination = state / wrapper.name / name
    requirement = dict(schema=1, manager="1password", package=str(package), helper=str(helper),
                       wrapper=str(wrapper / "bin" / name), hostPath=str(destination),
                       helperSha256=hashlib.sha256(identity).hexdigest(),
                       wrapperSha256=hashlib.sha256(wrapped).hexdigest())
    source = work / "foundation-password-managers.json"
    source.write_text(json.dumps(requirement))
    args = ["--requirement", run(store, "--add", source)]
    approve = ["--approve-package", package, "--approve-helper-sha256", requirement["helperSha256"],
               "--approve-wrapper-sha256", requirement["wrapperSha256"]]
    require(json.loads(run(tool, "inspect", *args, user=user)) == requirement)
    run(tool, "install", *args, *approve, user=user, expected=2)
    run(tool, "install", *args, *approve[:-1], "0" * 64, expected=2)
    require(not destination.exists())
    run(tool, "install", *args, *approve)
    require(json.loads(run(tool, "status", *args, user=user))["installed"] is True)
    group = grp.getgrnam("onepassword")
    require(group.gr_gid > 1000 and not group.gr_mem and group.gr_gid != user.pw_gid)
    info = destination.lstat()
    require((info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (0, group.gr_gid, 0o2755))
    require(destination.read_bytes() == wrapped)
    require(list(map(int, run(destination, user=user).split())) ==
            [user.pw_uid, user.pw_uid, user.pw_gid, group.gr_gid])
    for label, item in (("package", package), ("helper", package), ("wrapper", wrapper)):
        root = state / ".roots" / wrapper.name / label
        require(root.readlink() == item and str(root) in run(store, "--query", "--roots", item))
    run(tool, "remove", *args, *approve[-2:])
    require(not destination.exists())


if __name__ == "__main__":
    require(Path("/sys/class/dmi/id/product_serial").read_text().strip() == "finite-dakota-iso-begin")
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    with tempfile.TemporaryDirectory(dir="/tmp") as scratch:
        check(Path(scratch), gzip.decompress((credentials / "finite-qa-identity").read_bytes()))
