"""Exercise the protected Dakota signing job's handoff checks without a signing key."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dependency_update

PATH = '.github/workflows/dakota-uki-candidate.yml'
SOURCE = (ROOT / PATH).read_text()
WORKFLOW = yaml.safe_load(SOURCE)
SIGN = WORKFLOW['jobs']['sign']
CHECK = next(step['run'] for step in SIGN['steps'] if step.get('id') == 'current')


class DakotaCandidate(unittest.TestCase):
    def test_signer_and_preflight_share_reviewable_github_actions(self):
        # Keep both jobs eligible for the existing strict dependency classifier.
        spans = dependency_update.action_spans(SOURCE, PATH)
        for name in ('step-security/harden-runner', 'actions/checkout'):
            pins = [span[3:] for span in spans if span[2] == name]
            self.assertEqual(len(pins), 2)
            self.assertEqual(pins[0], pins[1])
        prepare = WORKFLOW['jobs']['prepare']
        self.assertEqual(prepare['if'], SIGN['if'])
        shared = [step for step in SIGN['steps'] if step in prepare['steps']]
        self.assertEqual(shared, prepare['steps'][:6])

    def test_only_a_protected_manual_candidate_can_resolve_the_signing_key(self):
        self.assertEqual(WORKFLOW[True], {'workflow_dispatch': None})
        self.assertEqual(WORKFLOW['permissions'], {'contents': 'read'})
        self.assertEqual(set(WORKFLOW['jobs']), {'prepare', 'sign'})
        for job in WORKFLOW['jobs'].values():
            self.assertNotIn('permissions', job)
            for guard in ('github.ref_protected', "github.ref == 'refs/heads/main'",
                          "github.event_name == 'workflow_dispatch'",
                          'closure-labs/finite/.github/workflows/dakota-uki-candidate.yml@refs/heads/main'):
                self.assertIn(guard, job['if'])
        producer = WORKFLOW['jobs']['prepare']
        self.assertNotIn('environment', producer)
        self.assertNotIn('secrets.', json.dumps(producer))
        self.assertEqual(SIGN['needs'], 'prepare')
        self.assertEqual(SIGN['environment'], 'boot-signing')
        credentialed, = [step for step in SIGN['steps'] if 'secrets.' in json.dumps(step)]
        self.assertIn('finite-ci-secrets-run boot-signing', credentialed['run'])
        self.assertIn('--expected-bootable-root "$EXPECTED_ROOT"', credentialed['run'])
        self.assertNotIn('podman run', credentialed['run'])
        self.assertLess(SIGN['steps'].index(next(step for step in SIGN['steps'] if step.get('id') == 'current')),
                        SIGN['steps'].index(credentialed))
        download, = [s for s in SIGN['steps'] if 'actions/download-artifact@' in s.get('uses', '')]
        self.assertEqual(download['with']['artifact-ids'], '${{ needs.prepare.outputs.artifact-id }}')
        self.assertEqual(download['with']['digest-mismatch'], 'error')
        self.assertNotIn('github-token', download['with'])

    def test_reject_another_producer_attempt_run_or_revision(self):
        script = next(step['run'] for step in SIGN['steps'] if 'ARTIFACT_ID' in step.get('env', {}))
        valid = dict(ARTIFACT_ID='123', GITHUB_RUN_ID='30', PRODUCER_RUN='30', GITHUB_RUN_ATTEMPT='2',
                     PRODUCER_ATTEMPT='2', PRODUCER_REVISION='a' * 40, GITHUB_SHA='a' * 40)
        for overrides in ({}, {'ARTIFACT_ID': ''}, {'PRODUCER_RUN': '29'}, {'PRODUCER_ATTEMPT': '1'},
                          {'PRODUCER_REVISION': 'b' * 40}):
            with self.subTest(overrides=overrides):
                result = subprocess.run(['bash', '-euo', 'pipefail', '-c', script],
                                        env={**os.environ, **valid, **overrides})
                self.assertEqual(result.returncode == 0, not overrides)

    def test_current_main_root_hash_and_disposable_strict_verity_must_all_match(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            (temp / 'input/preflight/seal').mkdir(parents=True)
            archive = b'candidate fixture'
            (temp / 'input/root.oci.tar').write_bytes(archive)
            sha = hashlib.sha256(archive).hexdigest()
            (temp / 'gh').write_text('#!/bin/sh\nprintf "%s\\n" "$MAIN"\n')
            (temp / 'git').write_text('#!/bin/sh\necho 1780000000\n')
            for name in ('gh', 'git'):
                (temp / name).chmod(0o755)
            revision = 'a' * 40
            digest = 'b' * 128
            env = {**os.environ, 'PATH': str(temp) + os.pathsep + os.environ['PATH'],
                   'RUNNER_TEMP': directory, 'GITHUB_SHA': revision, 'MAIN': revision,
                   'ROOT_SHA256': sha, 'GITHUB_OUTPUT': str(temp / 'outputs')}
            receipt = dict(sourceArchiveSha256=sha, sourceRevision=revision, validationOnly=True,
                           profile='finite-dakota-foundation', bootableRootDigest=digest,
                           integrity=dict(strictVerity=True, validationOnly=True, bootableRootDigest=digest))
            for options, changes in (({'MAIN': 'c' * 40}, {}), ({'ROOT_SHA256': '0' * 64}, {}),
                                     ({}, {'sourceArchiveSha256': '0' * 64}), ({}, {'validationOnly': False}),
                                     ({}, {'integrity': {**receipt['integrity'], 'strictVerity': False}}),
                                     ({}, {'bootableRootDigest': 'c' * 128}), ({}, {})):
                (temp / 'input/preflight/seal/sealed.json').write_text(json.dumps({**receipt, **changes}))
                with self.subTest(options=options, changes=changes):
                    result = subprocess.run(['bash', '-euo', 'pipefail', '-c', CHECK], env={**env, **options},
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode == 0, not options and not changes, result.stderr)
            self.assertIn('root=' + digest, (temp / 'outputs').read_text().splitlines())


if __name__ == '__main__':
    unittest.main()
