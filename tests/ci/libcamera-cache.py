"""Exercise weekly Nix pin changes and the camera cache trust boundary offline."""
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
writer = import_module('libcamera-cache')
cache, shared = writer.cache, writer.shared
REV = 'a' * 40
# Evaluated from the Dec 15 and Dec 21 weekly locks against the same expression.
OUT = '/nix/store/nqqkfr9p2594xa2i0ibyr4svk5zpzqzq-' + writer.NAME
OLD = '/nix/store/cmlls753d3sh2dpy2y05vc5vnb5aiwqk-' + writer.NAME + '.drv'
NEW = '/nix/store/x39lhxpxrg9n8d4aczxk7m9444x0hgrq-' + writer.NAME + '.drv'
ITEM = dict(drvPath=NEW, outputPath=OUT)
PATHS = {OUT: dict(narHash='sha256-' + 'x' * 43 + '=', narSize=200, references=[])}


class LibraryCache(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.outputs = self.tmp / 'outputs'
        self.enterContext(patch.dict(os.environ, dict(
            GITHUB_SHA=REV, GITHUB_REPOSITORY='closure-labs/finite', GITHUB_ACTIONS='true',
            GITHUB_EVENT_NAME='push', GITHUB_REF='refs/heads/main', GITHUB_REF_PROTECTED='true',
            GITHUB_WORKFLOW_REF=writer.WORKFLOW, GITHUB_OUTPUT=str(self.outputs),
            GITHUB_STEP_SUMMARY=str(self.tmp / 'summary'), RUNTIME_PROVIDER='libcamera'), clear=True))

    def test_only_protected_misses_can_upload_with_an_independent_clean_reader(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/libcamera-cache.yml').read_text())
        self.assertEqual(set(workflow[True]), {'push', 'workflow_dispatch'})
        self.assertIsNone(workflow[True]['workflow_dispatch'])
        trigger = workflow[True]['push']
        self.assertEqual(trigger['branches'], ['main'])
        self.assertTrue({'flake.lock', 'lib/mk-pkgs.nix', writer.NIX[-1],
                         'scripts/dakota/xps9350-webcam/patches/libcamera-0.8.0-stop.patch'} <= set(trigger['paths']))
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        build, verify = workflow['jobs']['cache'], workflow['jobs']['verify']
        self.assertIn('github.ref_protected', build['if'])
        self.assertEqual(verify['needs'], 'cache')
        for job in (build, verify):
            self.assertFalse(job['steps'][0]['with']['persist-credentials'])
            self.assertEqual(job['steps'][1].get('with', {}).get('cache-mode', 'none'), 'none')
        upload = build['steps'][-1]
        self.assertEqual(json.dumps(workflow).count('secrets.'), 1)
        self.assertEqual(upload['if'], "steps.prepare.outputs.miss == 'true'")
        self.assertEqual(upload['env']['FINITE_CACHIX_TOKEN'], '${{ secrets.CACHIX_AUTH_TOKEN }}')
        self.assertEqual(upload['run'], 'python3 scripts/ci/libcamera-cache.py push')
        self.assertEqual(verify['steps'][-1]['env']['LIBCAMERA_DIGEST'], '${{ needs.cache.outputs.digest }}')
        self.assertEqual(verify['steps'][-1]['run'], 'python3 scripts/ci/libcamera-cache.py verify')

    def test_exact_protected_revision_and_credential_boundary(self):
        with patch.object(cache, 'query', return_value=REV):
            for key, bad in [('GITHUB_REPOSITORY', 'other/finite'), ('GITHUB_EVENT_NAME', 'pull_request'),
                             ('GITHUB_REF', 'refs/heads/dev'), ('GITHUB_REF_PROTECTED', 'false'),
                             ('GITHUB_SHA', 'e' * 40), ('GITHUB_WORKFLOW_REF', 'other')]:
                with patch.dict(os.environ, {key: bad}), self.assertRaisesRegex(ValueError, 'protected'):
                    writer.boundary('prepare')
            with self.assertRaisesRegex(ValueError, 'credential'):
                writer.boundary('push')
            with patch.dict(os.environ, FINITE_CACHIX_TOKEN='fixture', GITHUB_EVENT_NAME='workflow_dispatch'):
                writer.boundary('push')
                for mode in ('prepare', 'verify'):
                    with self.assertRaisesRegex(ValueError, 'credential'):
                        writer.boundary(mode)
                with patch.dict(os.environ, COSIGN_PRIVATE_KEY='fixture'), self.assertRaises(ValueError):
                    writer.boundary('push')

    def test_qualification_expression_only_and_unambiguous_misses(self):
        with patch.object(cache, 'query', return_value=json.dumps(ITEM)) as query:
            self.assertEqual(writer.identity(), ITEM)
            command = query.call_args.args[0]
            self.assertEqual(command[command.index('--file')+1], 'scripts/dakota/xps9350-webcam/ci-libcamera.nix')
            for wrong in (dict(ITEM, drvPath=OUT), dict(ITEM, outputPath=OUT + '-dev'),
                          dict(ITEM, outputPath=OUT.replace(writer.NAME, 'intel_cvs.ko')), dict(ITEM, extra=OUT)):
                query.return_value = json.dumps(wrong)
                with self.assertRaisesRegex(ValueError, 'derivation'):
                    writer.identity()
            for answer, miss in [('', False), (OUT, True)]:
                query.return_value = answer
                self.assertEqual(writer.missing(OUT), miss)
            query.return_value = OUT + '-unknown'
            with self.assertRaisesRegex(ValueError, 'response'):
                writer.missing(OUT)

    def test_only_reviewed_single_file_can_be_cached(self):
        directory = self.tmp / 'output'
        directory.mkdir()
        library = directory / writer.LIBRARY
        library.write_bytes(b'fixture')
        with self.assertRaisesRegex(ValueError, 'bytes changed'):
            writer.check_library(directory)
        digest = hashlib.sha256(b'fixture').hexdigest()
        with patch.object(writer, 'SHA256', digest):
            self.assertEqual(writer.check_library(directory), digest)
            extra = directory / 'module.ko'
            extra.write_bytes(b'fixture')
            with self.assertRaisesRegex(ValueError, 'standalone'):
                writer.check_library(directory)
            extra.rename(self.tmp / 'outside')
            library.unlink()
            library.symlink_to(self.tmp / 'outside')
            with self.assertRaisesRegex(ValueError, 'standalone'):
                writer.check_library(directory)

    def test_forbid_additional_roots_references_and_oversize(self):
        other = OUT.replace('nqqk', 'aaaa')
        for paths in ({OUT: dict(PATHS[OUT], references=[OUT])},
                      {OUT: dict(PATHS[OUT], references=[other]), other: PATHS[OUT]},
                      {OUT: dict(PATHS[OUT], narSize=writer.MAX_BYTES+1)}):
            with patch.object(cache, 'query', return_value=json.dumps(paths)), self.assertRaises(ValueError):
                writer.receipt(ITEM)

    def test_reader_requires_finite_signature_and_cannot_build(self):
        result = dict(drvPath=NEW, outputs={'out': OUT})
        with (patch.object(writer.subprocess, 'check_output', return_value=json.dumps([result])) as build,
              patch.object(shared, 'verify_signatures') as verify,
              patch.object(Path, 'exists', return_value=True) as exists):
            with self.assertRaisesRegex(ValueError, 'fresh'):
                writer.realize(ITEM, substitute=True)
            build.assert_not_called()
            exists.return_value = False
            writer.realize(ITEM, substitute=False)
            self.assertIn(shared.UPSTREAM, build.call_args.args[0])
            self.assertNotIn(cache.CACHE, build.call_args.args[0])
            verify.assert_not_called()
            writer.realize(ITEM, substitute=True)
            args = build.call_args.args[0]
            for key, value in [('substituters', cache.CACHE), ('--max-jobs', '0'), ('builders', ''),
                               ('require-sigs', 'true'), ('netrc-file', '/dev/null')]:
                self.assertEqual(args[args.index(key)+1], value)
            verify.assert_called_once_with([ITEM])
            verify.side_effect = ValueError('signature')
            with self.assertRaisesRegex(ValueError, 'signature'):
                writer.realize(ITEM, substitute=True)
            for bad in (dict(result, drvPath=OLD), dict(result, outputs={'out': OUT + '-dev'}), dict(result, cpuUser=1)):
                build.return_value = json.dumps([bad])
                with self.assertRaisesRegex(ValueError, 'realization'):
                    writer.realize(ITEM, substitute=True)

    def test_weekly_updates_can_reuse_bytes_but_never_an_old_receipt(self):
        with (patch.object(writer, 'boundary'), patch.object(writer, 'identity', return_value=ITEM) as identity,
              patch.object(writer, 'missing', return_value=True) as missing,
              patch.object(writer, 'realize') as realize, patch.object(shared, 'push') as upload,
              patch.object(cache, 'query', return_value=json.dumps(PATHS)) as query,
              patch.object(writer, 'check_library', return_value=writer.SHA256) as check):
            writer.run('prepare')
            realize.assert_called_once_with(ITEM, substitute=False)
            digest, miss = self.outputs.read_text().splitlines()
            self.assertEqual(miss, 'miss=true')
            os.environ['LIBCAMERA_DIGEST'] = digest.split('=')[1]
            realize.reset_mock()
            identity.return_value = dict(ITEM, drvPath=OLD)
            with self.assertRaisesRegex(ValueError, 'changed'):
                writer.run('push')
            identity.return_value = ITEM
            with patch.dict(os.environ, GITHUB_SHA='b' * 40), self.assertRaisesRegex(ValueError, 'changed'):
                writer.run('push')
            query.return_value = json.dumps({OUT: dict(PATHS[OUT], narSize=201)})
            with self.assertRaisesRegex(ValueError, 'changed'):
                writer.run('push')
            query.return_value = json.dumps(PATHS)
            check.side_effect = ValueError('bytes changed')
            with self.assertRaisesRegex(ValueError, 'bytes changed'):
                writer.run('push')
            upload.assert_not_called()
            check.side_effect = None
            writer.run('push')
            realize.assert_not_called()
            upload.assert_called_once_with([ITEM], dict(bytes=200, pathCount=1, paths=PATHS))
            writer.run('verify')
            realize.assert_called_once_with(ITEM, substitute=True)
            missing.return_value = False
            identity.return_value = dict(ITEM, drvPath=OLD)
            writer.run('prepare')
            realize.assert_called_with(identity.return_value, substitute=True)
            self.assertEqual(self.outputs.read_text().splitlines()[-1], 'miss=false')
            self.assertNotEqual(self.outputs.read_text().splitlines()[-2], digest)


if __name__ == '__main__':
    unittest.main()
