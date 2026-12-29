"""Verify the permanent public Finite GNOME ISO parts without mounting the media."""
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
import resource
import shutil
import subprocess
import tempfile
from time import monotonic

import dakota_provider_evidence as providers
import dakota_release_transport as transport
from dakota_release_candidate import (COMMIT, MAX_EVIDENCE, MAX_PILOT, REPOSITORY, SHA,
                                      matches, object_json, require)


def download(asset, directory, public, deadline):
    # The authenticated inventory supplies only a numeric asset ID and a
    # validated filename. Fetch as a public user, with no GitHub credentials.
    size = asset['size']
    timeout = int(deadline - monotonic())
    require(timeout > 0, 'GNOME installer download budget exhausted')
    path = directory / asset['name']
    with path.open('xb') as output:
        result = subprocess.run([
            'curl', '--disable', '--fail', '--silent', '--location', '--max-redirs', '3',
            '--proto', '=https', '--proto-redir', '=https', '--connect-timeout', '30',
            '--max-filesize', str(size), '--header', 'Accept: application/octet-stream',
            f'https://api.github.com/repos/{REPOSITORY}/releases/assets/{asset["id"]}',
        ], cwd=public['HOME'], env=public, stdin=subprocess.DEVNULL, stdout=output,
            stderr=subprocess.DEVNULL, timeout=timeout,
            preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (size, size)))
    require(result.returncode == 0 and path.stat().st_size == size,
            'Could not fetch the exact public installer asset ' + asset['name'])


def verify_receipts(publication, pin, foundation, media, qualification):
    require(publication.get('nativeImage', transport.PILOT_IMAGE) == pin.get('nativeImage'),
            'Installer origin differs from the publication')
    revision = foundation.get('rev')
    require(matches(COMMIT, revision), 'Invalid qualified Foundation revision')
    providers.validate_foundation_media(media, revision)
    iso = publication['isoSha256']
    kit = media.get('nixPayloadSha256')
    upstream = media.get('upstream')
    require(type(media.get('schema')) is int and media['schema'] == 1
            and media.get('kind') == 'dakota-type1-live' and media.get('bootType') == 'Bls'
            and media.get('validationOnly') is True and matches(SHA, kit)
            and media.get('isoSha256') == iso and type(media.get('isoBytes')) is int
            and media['isoBytes'] == publication['isoSize']
            and media.get('imageOrigin') == pin['nativeImage'] + '@' + pin['nativeDigest']
            and media.get('manifestDigest') == pin['nativeDigest'] == publication['baseManifest']
            and media.get('sourceRevision') == pin['revision']
            and media.get('certificateDerSha256') == pin['bootCertificateDerSha256']
            and isinstance(upstream, dict) and all(upstream.get(key) == pin[key] for key in
                ('image', 'repository', 'release', 'revision', 'installerRevision'))
            and upstream.get('workflowRevision') == pin.get('workflowRevision', pin['revision'])
            and upstream.get('baseDigest') == pin['digest'],
            'GNOME media receipt differs from the qualified installer or source pin')
    results = qualification.get('providers')
    require(type(qualification.get('schema')) is int and qualification['schema'] == 2
            and qualification.get('isoSha256') == iso and qualification.get('kitSha256') == kit
            and isinstance(results, dict) and results.keys() == set(providers.PROVIDERS),
            'GNOME qualification lacks both providers for the exact ISO and embedded payload')
    # Historical public receipts remain bound to the attested asset hashes.
    allowed = (providers.FORWARD_SCHEMA,) if publication['schema'] == 3 else (3, 4, providers.STOCK_SCHEMA)
    schema = providers.recorded_schema(results, allowed)
    for provider, targets in results.items():
        require(isinstance(targets, dict) and targets.keys() == set(providers.TARGETS),
                'GNOME qualification requires stock and UKI evidence')
        for record in targets.values():
            require(isinstance(record, dict) and type(record.get('schema')) is int and record['schema'] == 1
                    and record.get('provider') == provider and record.get('kitSha256') == kit
                    and record.get('sourceRevision') == publication['sourceRevision']
                    and record.get('runId') == str(publication['producerRun'])
                    and matches(r'[1-9][0-9]{0,2}', record.get('runAttempt'))
                    and int(record['runAttempt']) <= publication['producerAttempt'],
                    'GNOME provider evidence differs from the attested producer')
        require(all(targets['uki'].get(key) is True for key in providers.UKI_CHECKS),
                'GNOME UKI qualification is incomplete')
        # The protected branch may already select a newer Foundation. Verify
        # desktop activation against the immutable qualification merge.
        stock = targets['stock'].get('result')
        providers.validate_stock(stock, provider, iso, kit, revision, schema=schema)
        for phase, boot in stock['bootTests'].items():
            source = pin['update'] if phase in providers.PRIOR_PHASES else pin
            require(boot.get('manifestDigest') == source['nativeDigest']
                    and all(boot.get(key) is True for key in ('secureBoot', 'shimValidated', 'mokEnrolled'))
                    and boot.get('missingVerityAllowed') is False
                    and isinstance(boot.get('bootFiles'), dict)
                    and boot['bootFiles'].get('initrdSha256') == source['nativeInitrdSha256']
                    and boot['bootFiles'].get('certificateDerSha256') == pin['bootCertificateDerSha256'],
                    'GNOME boot evidence differs from the qualified manifest or boot files')


def verify_installer(publication, pin, foundation, public):
    transport.validate_publication(publication)
    require(publication['schema'] in (2, 3), 'Installer audit requires schema 2 or 3 with embedded Nix')
    assets = publication['assets']
    require(publication['isoSize'] <= MAX_PILOT
            and all(item['size'] <= MAX_EVIDENCE for item in assets if item['name'] in transport.SUPPORT_ASSETS),
            'GNOME installer exceeds the qualification size limits')
    with tempfile.TemporaryDirectory(prefix='installer-', dir=public['HOME']) as temporary:
        directory = Path(temporary)
        require(shutil.disk_usage(directory).free >= sum(item['size'] for item in assets),
                'Insufficient disk space for the GNOME installer')
        started = monotonic()
        # Each curl needs a single-threaded caller for preexec_fn. Use two
        # spawned workers sharing one deadline and join before reading or
        # deleting any files, including when a transfer fails.
        with ProcessPoolExecutor(max_workers=2, mp_context=get_context('spawn')) as pool:
            transfers = [pool.submit(download, item, directory, public, started + 1800)
                         for item in sorted(assets, key=lambda item: -item['size'])]
            for transfer in transfers:
                transfer.result()
        downloaded = monotonic()
        print(f'Public installer downloads took {downloaded - started:.1f} s', flush=True)
        # This streams each part once into both the part and whole-ISO hashes
        # and verifies the complete, canonical SHA256SUMS without shelling out.
        checked = transport.local_inventory(directory, publication)
        require(all({**checked[item['name']], 'id': item['id']} == item for item in assets),
                'Downloaded GNOME installer inventory differs from the attestation')
        verify_receipts(publication, pin, foundation,
                        object_json((directory / 'iso-integrity.json').read_bytes()),
                        object_json((directory / 'dakota-iso-qualification.json').read_bytes()))
        print(f'Public installer integrity checks took {monotonic() - downloaded:.1f} s', flush=True)
    return (f'- Verified all {len(transport.asset_names(publication["isoSize"], schema=publication["schema"])[0])} public installer parts, '
            f'ISO SHA-256 `{publication["isoSha256"]}` and both providers at Foundation `{foundation["rev"]}`\n')
