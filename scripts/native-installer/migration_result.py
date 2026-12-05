"""Validate the exact-production workstation-layout Btrfs receipt."""

STRESS_VARIANTS = {'none/whole', 'none/odd', 'tight/whole', 'tight/odd'}
RECOVERY = {
    'shrink-fault': {'before-gpt-change'},
    'efi-fault': {'before-gpt-change', 'partitioned', 'staged-readback', 'efi-recovered'},
    'selector-fault': {'before-gpt-change', 'partitioned', 'staged-readback', 'native-armed'},
}
BOOT_FLAGS = ('secureBoot', 'selinuxEnforcing', 'encryptedRoot', 'sharedHome', 'sharedNix')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_stress(stress):
    variants = stress.get('variants')
    require(stress.get('sizeMiB') == 256 and stress.get('failures') == []
            and stress.get('kernelCorruptionReports') == 0 and stress.get('kernelCorruptionReportsBefore') == 0
            and isinstance(variants, dict) and variants.keys() == STRESS_VARIANTS
            and all(row == {'rounds': 6, 'verityCorrupt': 0, 'controlCorrupt': 0}
                    for row in variants.values()),
            'Production Btrfs verity probe failed or did not complete cleanly')


def verify_rescue(record, checkpoints, kernel):
    require(record.keys() == checkpoints | {'rescue-boot', 'shutdown'}
            and record['rescue-boot']['kernelRelease'] == kernel
            and record['shutdown']['kernelCorruptionReports'] == 0,
            'Missing production migration checkpoints or clean rescue kernel receipt')
    if 'staged-readback' in checkpoints:
        objects = record['staged-readback']['objects']
        require(type(objects) is int and objects > 0, 'Missing cold staged-object readback')


def verify_production_result(report, proof):
    require(report.get('schema') == 1 and report.get('validationOnly') is False
            and all(report.get(key) == proof[key] for key in (
                'image', 'profile', 'sourceRevision', 'producerRun', 'producerAttempt',
                'artifact', 'bootCertificateDerSha256'))
            and report.get('nativeRootDigest') == proof['bootableRootDigest']
            and report.get('guestMemoryMiB') == report.get('hostReserveMiB') == 3072
            and report.get('vcpu') == 2, 'Production Btrfs receipt differs from the verified seal or guest limits')
    verify_stress(report['verityStress'])
    kernel = report['nativeKernelRelease']
    verify_rescue(report['legacyFixture'], {'legacy-created'}, kernel)
    require(report['recovery'].keys() == RECOVERY.keys(), 'Missing Btrfs migration recovery cases')
    for phase, checkpoints in RECOVERY.items():
        verify_rescue(report['recovery'][phase], checkpoints, kernel)
    staged = report['staged']
    verify_rescue(staged, {'before-gpt-change', 'partitioned', 'staged-readback', 'native-armed'}, kernel)
    boots = report['boots']
    require(boots.keys() == RECOVERY.keys() | {'legacyBefore', 'nativeBootNext', 'legacyAfter'}
            and len({boot['bootId'] for boot in boots.values()}) == len(boots)
            and all(all(boot.get(flag) is True for flag in BOOT_FLAGS) for boot in boots.values()),
            'Production Btrfs receipt lacks distinct verified boots and preserved state')
    native, original = boots['nativeBootNext'], boots['legacyBefore']
    require(native['native'] is True and native['rootSubvolume'] == '/root-native'
            and native['bootCurrent'] == staged['native-armed']['bootNext']
            and native['unlockKeyslot'] == 'alternate'
            and native['kernelRelease'] == kernel
            and native['installedUkiSha256'] in {uki['sha256'] for uki in proof['ukis']}
            and 'composefs.digest=v1-sha512-12:' + proof['bootableRootDigest']
            in native['preflight']['cmdline'].split(),
            'Native Btrfs boot differs from the independently verified sealed root and UKI')
    require(native['bootOrder'] == original['bootOrder']
            and all(boot['native'] is False and boot['rootSubvolume'] == '/root'
                    and boot['bootCurrent'] == original['bootCurrent']
                    and boot['bootOrder'] == original['bootOrder']
                    for name, boot in boots.items() if name != 'nativeBootNext'),
            'Production migration did not return to the original legacy boot')
