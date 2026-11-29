#!/usr/bin/env python3
"""The operator migration's plan, guards and carry-over, without touching disks."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


migrate = load('migrate_native', 'scripts/workstation/migrate-native.py')
capture = load('capture_identity', 'scripts/workstation/capture-migration-identity.py')
steps, layout = migrate.steps, migrate.layout
DISK = '/dev/nvme0n1'
IDENTITY = {
    'schema': 1, 'hostname': 'host', 'bootOrder': '0007,0006', 'bootCurrent': '0007',
    'rootUuid': '3c4bdf7e-d569-458c-936d-0d53bde9a37a', 'rootflags': 'rootflags=subvol=root',
    'homeOptions': 'compress=zstd:1', 'diskById': '/dev/disk/by-id/nvme-EXAMPLE',
    'account': {'name': 'op', 'uid': 1000, 'gid': 1000, 'group': 'op', 'comment': 'Op', 'shell': '/bin/bash',
                'home': '/var/home/op', 'passwordHash': '$y$j9T$salt$hash',
                'groups': [['docker', 947], ['wheel', 10]], 'subuid': ['op:524288:65536'], 'subgid': []},
}


def dump(entries):
    return {'partitiontable': {'device': DISK, 'label': 'gpt', 'unit': 'sectors', 'sectorsize': 512, 'id': 'D',
                               'partitions': [{'node': layout.partition(DISK, n), 'start': s, 'size': e - s,
                                               'type': kind, 'uuid': f'U{n}'} for n, (s, e, kind) in entries.items()]}}


class MigrateNative(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_partition_names_cover_nvme_and_the_rehearsal_disk(self):
        self.assertEqual(layout.partition('/dev/nvme0n1', 9), '/dev/nvme0n1p9')
        self.assertEqual(layout.partition('/dev/vdb', 9), '/dev/vdb9')

    def test_planned_sizes_match_the_measured_workstation_geometry(self):
        with patch.object(steps, 'payload_offset', return_value=16777216):
            self.assertEqual(migrate.shrunk_bytes(), (504953307136, 986368000))
        # The same numbers the rehearsed shrink derives from the open mapping.
        self.assertEqual(layout.shrink_sizes(16777216, 509315383296), (986368000, 504953307136))
        self.assertEqual(layout.DISK_SECTORS * layout.SECTOR_BYTES, 512110190592)

    def test_layout_detection_refuses_anything_unrecorded(self):
        for name, entries in (('legacy', layout.LEGACY), ('native', layout.NATIVE)):
            with patch.object(steps, 'table', return_value=dump(entries)):
                self.assertEqual(migrate.gpt_state(DISK), name)
        moved = {**layout.LEGACY, 8: (5425152, 1000214527, layout.LINUX)}
        with patch.object(steps, 'table', return_value=dump(moved)), self.assertRaises(ValueError):
            migrate.gpt_state(DISK)

    def test_native_table_keeps_identity_and_adds_only_xbootldr(self):
        text = layout.native_table(DISK, dump(layout.LEGACY))
        self.assertIn('label-id: D', text)
        self.assertIn('/dev/nvme0n1p8 : start=5425152, size=986400768, type=' + layout.ROOT + ', uuid=U8', text)
        self.assertIn('/dev/nvme0n1p9 : start=991825920, size=8388608, type=' + layout.XBOOTLDR + '\n', text)

    def test_hardware_tokens_in_the_luks_header_are_refused(self):
        migrate.require_passphrase_only(json.dumps({'keyslots': {'0': {}, '1': {}}, 'tokens': {}}))
        migrate.require_passphrase_only(json.dumps({'tokens': {'0': {'type': 'systemd-recovery'}}}))
        for kind in ('systemd-fido2', 'systemd-tpm2'):
            with self.assertRaisesRegex(ValueError, kind):
                migrate.require_passphrase_only(json.dumps({'tokens': {'0': {'type': kind}}}))

    def test_identity_must_be_complete(self):
        (self.root / 'identity.json').write_text(json.dumps(IDENTITY))
        self.assertEqual(migrate.load_identity(self.root)['account']['name'], 'op')
        (self.root / 'identity.json').write_text(json.dumps(dict(IDENTITY, bootOrder='7,6')))
        with self.assertRaises(ValueError):
            migrate.load_identity(self.root)

    def test_older_esp_loader_entries_are_found_and_retired(self):
        esp = self.root
        (esp / 'loader/entries').mkdir(parents=True)
        (esp / 'loader/entries/finite-trial.conf').write_text('title trial\n')
        (esp / 'loader/loader.conf').write_text('default finite-trial.conf\ntimeout 10\neditor no\n')
        self.assertEqual(steps.esp_entries(esp), (['loader/entries/finite-trial.conf'], ['default finite-trial.conf']))
        migrate.retire_esp_entries(esp)
        self.assertEqual(steps.esp_entries(esp), ([], []))
        self.assertEqual((esp / 'loader/loader.conf').read_text(), 'timeout 10\neditor no\n')

    def test_an_unreadable_installed_object_stops_staging(self):
        objects = self.root / 'composefs/objects/ab'
        with patch.object(steps, 'DROP_CACHES', self.root / 'drop'):
            with self.assertRaisesRegex(ValueError, 'no composefs object store'):
                steps.verify_objects(self.root)
            objects.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, 'object store is empty'):
                steps.verify_objects(self.root)
            (objects / 'good').write_bytes(b'x' * 3_000_000)
            self.assertEqual(steps.verify_objects(self.root), 1)
            self.assertEqual((self.root / 'drop').read_text(), '3\n')
            (objects / 'bad').write_bytes(b'y')

            def failing(item, *args, **kwargs):
                if item.name == 'bad':
                    raise OSError(5, 'Input/output error')
                return open(item, *args, **kwargs)

            with patch.object(Path, 'open', autospec=True, side_effect=failing):
                with self.assertRaisesRegex(ValueError, '1 of 2 installed objects.*ab/bad: Input/output'):
                    steps.verify_objects(self.root)

    def test_every_existing_boot_directory_is_protected(self):
        for name in ('fedora', 'refind', 'BOOT', 'finite-systemd', 'finite', 'Linux'):
            (self.root / 'EFI' / name).mkdir(parents=True)
        self.assertEqual(steps.existing_efi(self.root), ['EFI/BOOT', 'EFI/fedora', 'EFI/finite-systemd', 'EFI/refind'])

    def test_home_mount_keeps_compression_and_is_added_once(self):
        (self.root / 'etc').mkdir()
        (self.root / 'etc/fstab').write_text('PARTUUID=a /efi vfat umask=0077 0 0\n')
        steps.add_home(self.root, IDENTITY['rootUuid'], 'compress=zstd:1')
        self.assertIn(f'UUID={IDENTITY["rootUuid"]} /var/home btrfs subvol=/home,compress=zstd:1 0 0\n',
                      (self.root / 'etc/fstab').read_text())
        with self.assertRaises(ValueError):
            steps.add_home(self.root, IDENTITY['rootUuid'])

    def test_groups_come_from_the_image_and_missing_ones_are_reported(self):
        (self.root / 'etc').mkdir()
        (self.root / 'usr/lib').mkdir(parents=True)
        (self.root / 'etc/group').write_text('op:x:1000:\n')
        (self.root / 'usr/lib/group').write_text('wheel:x:10:\n')
        with patch.object(migrate, 'process') as process:
            missing = migrate.merge_groups(self.root, IDENTITY['account'])
        self.assertEqual(missing, ['docker'])
        self.assertIn('wheel:x:10:\n', (self.root / 'etc/group').read_text())
        process.assert_called_once_with('usermod', '--root', self.root, '--append', '--groups', 'wheel', 'op')

    def test_subordinate_ids_replace_the_new_default_range(self):
        (self.root / 'etc').mkdir()
        (self.root / 'etc/subuid').write_text('other:100000:65536\nop:165536:65536\n')
        migrate.set_subordinate(self.root, IDENTITY['account'])
        self.assertEqual((self.root / 'etc/subuid').read_text(), 'other:100000:65536\nop:524288:65536\n')
        self.assertFalse((self.root / 'etc/subgid').exists())

    def test_installer_helpers_load_from_any_working_directory(self):
        directory = self.root / 'libexec'
        directory.mkdir()
        (directory / 'finite_mok.py').write_text('VALUE = 7\n')
        (directory / 'tool').write_text('from finite_mok import VALUE\n')
        with patch.object(sys, 'path', list(sys.path)):
            self.assertEqual(steps.load_installer(directory / 'tool')['VALUE'], 7)
        sys.modules.pop('finite_mok', None)

    def test_capture_requires_the_explicit_legacy_grub_boot(self):
        base = ['ostree=/ostree/boot.0/x', 'root=UUID=' + IDENTITY['rootUuid'], 'rw']
        self.assertEqual(capture.legacy_root([*base, 'rootflags=subvol=root']),
                         (IDENTITY['rootUuid'], 'rootflags=subvol=root'))
        for command_line in (base, [*base, 'rootflags=subvol=root', 'finite.boot-trial=1'],
                             [*base, 'rootflags=subvol=other']):
            with self.assertRaises(ValueError):
                capture.legacy_root(command_line)

    def test_capture_reads_firmware_home_options_and_subvolumes(self):
        self.assertEqual(capture.firmware(['BootCurrent: 0007', 'BootOrder: 0007,0006']), ('0007,0006', '0007'))
        with self.assertRaises(ValueError):
            capture.firmware(['BootCurrent: 0007', 'BootOrder: 0007', 'BootNext: 0002'])
        uuid = IDENTITY['rootUuid']
        fstab = f'UUID={uuid} /home btrfs subvol=home,compress=zstd:1,x-systemd.device-timeout=0 0 0\n'
        self.assertEqual(capture.home_options(fstab, uuid), 'compress=zstd:1')
        listing = 'ID 256 gen 9 top level 5 path home\nID 257 gen 9 top level 5 path root\n' \
                  'ID 258 gen 9 top level 5 path var\nID 300 gen 9 top level 257 path root/x\n'
        self.assertEqual(capture.top_level_subvolumes(listing), ['home', 'root', 'var'])


if __name__ == '__main__':
    unittest.main()
