"""Exercise the optional signed Dakota inventory using offline OCI and SPDX fixtures."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import dakota_vendor_inventory as vendor


PIN = {'image': vendor.VENDOR, 'repository': vendor.REPOSITORY, 'digest': 'sha256:' + 'a' * 64,
       'nativeDigest': 'sha256:' + '9' * 64, 'release': 'stable-20261217',
       'revision': 'b' * 40, 'certificateIdentity': vendor.SIGNER, 'issuer': vendor.ISSUER}
PILOT = {'baseManifest': PIN['nativeDigest'], 'baseRelease': PIN['release'],
         'qualificationMerge': 'c' * 40, 'tag': 'finite-gnome-pilot-123-1'}
SUBJECT = {'mediaType': vendor.OCI, 'digest': PIN['digest'], 'size': 27570}


def encoded(value):
    return json.dumps(value).encode()


def descriptor(raw, media):
    return {'mediaType': media, 'size': len(raw), 'digest': 'sha256:' + hashlib.sha256(raw).hexdigest()}


def package(key, name, locator, version=None):
    item = {'SPDXID': 'SPDXRef-' + key, 'name': name,
            'externalRefs': [{'referenceCategory': 'OTHER', 'referenceType': 'bst-element',
                              'referenceLocator': locator}]}
    if version is not None:
        item['versionInfo'] = version
    return item


def edge(left, kind, right):
    return {'spdxElementId': 'SPDXRef-' + left, 'relationshipType': kind, 'relatedSpdxElement': 'SPDXRef-' + right}


def inventory():
    kernel = 'core/linux-fdsdk.bst'
    headers = 'freedesktop-sdk.bst:bootstrap/linux-headers.bst'
    return {'name': 'dakota', 'spdxVersion': 'SPDX-2.3', 'SPDXID': 'SPDXRef-DOCUMENT',
            'documentNamespace': vendor.REPOSITORY + '/sbom/' + PIN['revision'],
            'creationInfo': {'creators': ['Tool: buildstream-sbom', 'Organization: projectbluefin']},
            'packages': [package('oci-bluefin.bst', 'bluefin', 'oci/bluefin.bst'),
                         package('kernel', 'kernel', kernel), package('kernel-0', 'linux', kernel, '7.3.9'),
                         package('headers', 'headers', headers), package('headers-0', 'linux', headers, '6.18.41')],
            'relationships': [edge('DOCUMENT', 'DESCRIBES', 'oci-bluefin.bst'),
                              edge('oci-bluefin.bst', 'DEPENDS_ON', 'kernel'),
                              edge('kernel', 'GENERATED_FROM', 'kernel-0'),
                              edge('kernel', 'DEPENDS_ON', 'headers'),
                              edge('headers', 'GENERATED_FROM', 'headers-0')]}


class VendorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        self.env = {'HOME': directory.name, 'PATH': '/bin', 'GH_TOKEN': 'unused', 'GITHUB_TOKEN': 'unused'}
        self.raw = encoded(inventory())
        self.layer = descriptor(self.raw, vendor.SPDX)
        self.manifest = {'mediaType': vendor.OCI, 'schemaVersion': 2, 'artifactType': vendor.SPDX,
                         'subject': SUBJECT, 'layers': [self.layer]}
        self.reference = {**descriptor(encoded(self.manifest), vendor.OCI), 'artifactType': vendor.SPDX}
        self.discovery = {**SUBJECT, 'referrers': [self.reference]}
        self.calls = []

    def call(self, args, **kwargs):
        self.calls.append(args)
        self.assertEqual(kwargs['env'], {'HOME': str(self.output), 'PATH': '/bin'})
        self.assertEqual(kwargs['cwd'], str(self.output))
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
        self.assertTrue(kwargs['check'])
        self.assertLessEqual(kwargs['timeout'], 180)
        if args[0] == 'cosign':
            return
        response = {'discover': encoded(self.discovery), 'manifest': encoded(self.manifest), 'blob': self.raw}
        kwargs['stdout'].write(response[args[1]])

    def verify(self, pin=PIN):
        with patch.object(vendor.subprocess, 'run', side_effect=self.call):
            return vendor.verify(pin, self.env, self.output, PILOT)

    def test_signed_attachment_and_exact_blob_are_verified_without_registry_paths_or_tokens(self):
        report = self.verify()
        manifest = vendor.VENDOR + '@' + self.reference['digest']
        self.assertEqual(self.calls, [
            ['oras', 'discover', '--format', 'json', '--depth', '1', '--artifact-type', vendor.SPDX,
             vendor.VENDOR + '@' + PIN['digest']],
            ['cosign', 'verify', '--certificate-identity',
             'https://github.com/projectbluefin/dakota/.github/workflows/publish.yml@refs/heads/testing',
             '--certificate-oidc-issuer', 'https://token.actions.githubusercontent.com', manifest],
            ['oras', 'manifest', 'fetch', '--output', '-', manifest],
            ['oras', 'blob', 'fetch', '--output', '-', vendor.VENDOR + '@' + self.layer['digest']]])
        self.assertEqual((self.output / 'vendor.spdx.json').read_bytes(), self.raw)
        self.assertEqual(json.loads((self.output / 'vendor-inventory.json').read_bytes()), report)
        self.assertFalse(report['authorizesPublication'])
        self.assertEqual(report['release'], PILOT['tag'])
        self.assertEqual(report['qualificationMerge'], PILOT['qualificationMerge'])
        self.assertEqual(report['nativeDigest'], PILOT['baseManifest'])
        self.assertEqual(report['sha256'], hashlib.sha256(self.raw).hexdigest())
        self.assertEqual(report['manifestDigest'], self.reference['digest'])
        self.assertEqual(report['versions'], {'linux': '7.3.9'})
        self.assertEqual((report['packages'], report['elements'], report['sources']), (5, 3, 2))

    def test_vendor_evidence_follows_the_exact_finite_tag_and_image(self):
        image = vendor.FINITE_IMAGE
        with patch.dict(PILOT, schema=3, channel='rc', tag='v2026.12.24.1-rc.1', nativeImage=image):
            with self.assertRaises(ValueError):
                self.verify({**PIN, 'nativeImage': image + '-gnome'})
            with patch.dict(PILOT, channel='stable'), self.assertRaises(ValueError):
                self.verify({**PIN, 'nativeImage': image})
            self.assertFalse(self.calls)
            report = self.verify({**PIN, 'nativeImage': image})
            self.assertEqual(report['release'], PILOT['tag'])
            self.assertFalse(report['authorizesPublication'])

    def test_untrusted_pin_never_selects_another_registry_or_signer(self):
        for field in PIN:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.verify({**PIN, field: 'other'})
        self.assertFalse(self.calls)

    def test_failed_signature_stops_before_fetch(self):
        original = self.call
        def reject(args, **kwargs):
            if args[0] == 'cosign':
                raise subprocess.CalledProcessError(1, args)
            return original(args, **kwargs)
        with patch.object(self, 'call', side_effect=reject), self.assertRaises(subprocess.CalledProcessError):
            self.verify()
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(list(self.output.iterdir()))

    def test_discovery_is_a_hint_only(self):
        for update in ({'digest': 'sha256:' + 'c' * 64}, {'size': True}, {'referrers': []},
                       {'referrers': [self.reference] * 2}, {'referrers': [None]}):
            with patch.dict(self.discovery, update), self.assertRaises(ValueError):
                self.verify()
        for update in ({'artifactType': 'other'}, {'mediaType': 'other'}, {'digest': 'stable'},
                       {'size': vendor.MAX_MANIFEST + 1}, {'size': -1}, {'urls': ['https://example.test']}):
            with patch.dict(self.reference, update), self.assertRaises(ValueError):
                self.verify()
        self.assertTrue(all(args[:2] == ['oras', 'discover'] for args in self.calls))

    def test_signed_manifest_must_bind_one_bounded_spdx_layer_and_the_exact_subject(self):
        for change in ({'subject': {**SUBJECT, 'digest': 'sha256:' + 'c' * 64}},
                       {'subject': {**SUBJECT, 'size': 1}}, {'schemaVersion': 2.0},
                       {'mediaType': 'another'}, {'artifactType': 'another'}, {'layers': []},
                       {'layers': [self.layer] * 2}, {'layers': [{**self.layer, 'mediaType': 'other'}]},
                       {'layers': [{**self.layer, 'size': vendor.MAX_SBOM + 1}]},
                       {'layers': [{**self.layer, 'data': 'untrusted'}]}):
            with patch.dict(self.manifest, change), patch.dict(
                    self.reference, descriptor(encoded(self.manifest), vendor.OCI)), self.assertRaises(ValueError):
                self.verify()
        self.assertFalse(any(args[1] == 'blob' for args in self.calls))
        self.assertFalse(list(self.output.iterdir()))

    def test_registry_substitution_and_incomplete_download_never_yield_a_receipt(self):
        with patch.dict(self.reference, digest='sha256:' + 'c' * 64), self.assertRaises(ValueError):
            self.verify()
        for value in (self.raw[:-1], self.raw + b' ', self.raw.replace(b'7.3.9', b'7.3.8')):
            with patch.object(self, 'raw', value), self.assertRaises(ValueError):
                self.verify()
        self.assertFalse(list(self.output.iterdir()))

    def test_wrong_source_graph_identity_and_disconnected_or_duplicate_packages_fail(self):
        original = inventory()
        for change in ({'spdxVersion': 'SPDX-2.2'}, {'documentNamespace': 'other'}, {'creationInfo': {}},
                       {'name': 'dakota-nvidia'}, {'packages': []}, {'packages': original['packages'] * 2},
                       {'relationships': original['relationships'][1:]},
                       {'relationships': original['relationships'][:-1]}):
            with self.assertRaises(ValueError):
                vendor.summarize({**original, **change}, PIN['revision'])
        wrong = deepcopy(original)
        wrong['relationships'][0]['relatedSpdxElement'] = 'SPDXRef-kernel'
        with self.assertRaises(ValueError):
            vendor.summarize(wrong, PIN['revision'])
        wrong = deepcopy(original)
        wrong['packages'][2]['externalRefs'][0]['referenceLocator'] = 'other.bst'
        with self.assertRaises(ValueError):
            vendor.summarize(wrong, PIN['revision'])


if __name__ == '__main__':
    unittest.main()
