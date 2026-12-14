"""Generate an inert schema-4 seed using the bundled Foundation's pure rules."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import hashlib


def csv(value):
    return value.split(",") if value else []


def parser(*, profile_only=False):
    description = "Export a validated schema-4 profile without cloud-init media." if profile_only else __doc__
    result = argparse.ArgumentParser(description=description)
    for name in ("foundation", "user", "output"):
        result.add_argument("--" + name, required=True)
    for name in ("roles", "packages", "capabilities"):
        result.add_argument("--" + name, default="", help="Comma-separated selections")
    for name in ("hardware", "system", "form-factor", "cpu", "gpus", "model"):
        result.add_argument("--" + name)
    for name in ("camera", "fingerprint"):
        result.add_argument("--" + name, action=argparse.BooleanOptionalAction, default=None)
    return result


def run(command, **kwargs):
    return subprocess.run(command, check=True, text=True, **kwargs)


def normalize(args, validator, catalog_file):
    if not validator.is_file():
        raise ValueError("The selected schema-4 Foundation has no bundled profile generator")
    catalog = json.loads(catalog_file.read_text())
    descriptor = json.loads((validator.parent / "profile-capabilities.json").read_text())
    if not isinstance(catalog, dict) or not isinstance(descriptor, dict):
        raise ValueError("Invalid Foundation writer metadata")
    if (type(catalog.get("schema")) is not int or catalog["schema"] != 4
            or type(catalog.get("profileSchema")) is not int or catalog["profileSchema"] != 4
            or descriptor.get("writeSchema") != 4 or 4 not in descriptor.get("initializeSchemas", [])
            or 4 not in descriptor.get("normalizeSchemas", [])
            or 4 not in descriptor.get("catalogSchemas", [])
            or catalog.get("profileCapabilities") != descriptor):
        raise ValueError("Catalog does not match the bundled schema-4 Foundation writer")
    profile = {"schema": 4, "foundation": args.foundation,
               "roles": csv(args.roles), "packages": csv(args.packages), "capabilities": csv(args.capabilities),
               "identity": {"username": args.user, "homeDirectory": "/var/home/" + args.user}}
    if args.hardware is not None:
        profile["hardware"] = args.hardware
    host = {field: getattr(args, field) for field in ("system", "cpu", "model", "camera", "fingerprint")
            if getattr(args, field) is not None}
    if args.form_factor is not None:
        host["formFactor"] = args.form_factor
    if args.gpus is not None:
        host["gpus"] = csv(args.gpus)
    with tempfile.TemporaryDirectory(prefix="finite-seed-profile-") as temporary:
        profile_file, host_file = (Path(temporary) / name for name in ("profile.json", "host.json"))
        profile_file.write_text(json.dumps(profile))
        host_file.write_text(json.dumps(host))
        result = run(["nix-instantiate", "--store", "dummy://", "--eval", "--strict", "--json", str(validator),
                      "--argstr", "profileFile", str(profile_file), "--argstr", "hostFile", str(host_file)],
                     stdout=subprocess.PIPE)
        canonical = json.loads(result.stdout)["profile"]
    foundations = catalog.get("foundations", {})
    hardware = catalog.get("hardware", {})
    if (not isinstance(foundations, dict) or args.foundation not in foundations
            or not isinstance(hardware, dict) or canonical["hardware"] not in hardware):
        raise ValueError("Profile is incompatible with the selected Finite image catalog")
    for field in ("roles", "packages", "capabilities"):
        available = catalog.get(field, {})
        if not isinstance(available, dict) or any(name not in available for name in canonical[field]):
            raise ValueError("Profile selects " + field + " outside the Finite image catalog")
    return canonical


def yaml(value):
    return run(["yq", "-P"], input=json.dumps(value), stdout=subprocess.PIPE).stdout


def create(args, validator, catalog_file, *, profile_only=False):
    output = Path(args.output)
    if output.exists() or output.is_symlink():
        raise ValueError("Output already exists: " + str(output))
    profile = normalize(args, validator, catalog_file)
    contents = yaml(profile)
    with tempfile.TemporaryDirectory(prefix="finite-seed-") as temporary:
        stage = Path(temporary)
        (stage / "profile.yaml").write_text(contents)
        names = ["profile.yaml"]
        if not profile_only:
            user_data = "#cloud-config\n" + yaml({"preserve_hostname": True, "ssh_pwauth": False,
                "write_files": [{"path": "/etc/finite/home-profiles/" + args.user + ".yaml",
                                 "permissions": "0644", "content": contents}]})
            (stage / "user-data").write_text(user_data)
            digest = hashlib.sha256(user_data.encode()).hexdigest()[:16]
            (stage / "meta-data").write_text(yaml({"instance-id": "finite-" + digest, "local-hostname": "finite"}))
            run(["xorriso", "-as", "mkisofs", "-quiet", "-V", "cidata", "-J", "-R", "-o", str(stage / "seed.iso"),
                 str(stage / "user-data"), str(stage / "meta-data")])
            names += ["user-data", "meta-data", "seed.iso"]
        output.mkdir(mode=0o755, parents=True)
        created = output.stat(follow_symlinks=False)
        try:
            for name in names:
                shutil.copyfile(stage / name, output / name)
                (output / name).chmod(0o644)
        except BaseException:
            # Only remove the directory this invocation exclusively created.
            try:
                current = output.lstat()
            except FileNotFoundError:
                pass
            else:
                if (current.st_dev, current.st_ino) == (created.st_dev, created.st_ino):
                    shutil.rmtree(output)
            raise
    if profile_only:
        print("Profile exported; import profile.yaml with finite-home-init --profile as the matching target account.", file=sys.stderr)
        return
    print("Seed generated; cloud-init is disabled by default on Finite. This ISO is inert unless an administrator "
          "explicitly enables full provisioning. Prefer importing profile.yaml with finite-home-init --profile.", file=sys.stderr)


def main(validator, catalog_file, argv, *, profile_only=False):
    args = parser(profile_only=profile_only).parse_args(argv)
    try:
        create(args, validator, catalog_file, profile_only=profile_only)
    except (ValueError, OSError, TypeError, KeyError, subprocess.CalledProcessError) as error:
        print(("Finite profile export: " if profile_only else "Finite seed: ") + str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit("Run finite-cloud-init to generate a seed")
    raise SystemExit(main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]))
