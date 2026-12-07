#!/usr/bin/env python3
"""Exercise candidate pull retries and the verification boundary without a registry."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/bluebuild/inspect-built.sh'
DIGEST = 'sha256:' + 'a' * 64
IMAGE = 'ghcr.io/closure-labs/finite@' + DIGEST
CANDIDATE = 'ghcr.io/closure-labs/finite:candidate-test'
BUILDER_DIGESTS = json.dumps({CANDIDATE: DIGEST})
LOCAL_IMAGE = 'a' * 12
MOCK = '''#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
with open('calls.jsonl', 'a') as log:
    log.write(json.dumps([name, *args]) + '\\n')
if name == 'timeout':
    sys.exit(subprocess.call(args[1:]))
elif name == 'skopeo':
    print(json.dumps({'Digest': os.environ['REGISTRY_DIGEST']}))
elif name == 'docker':
    if args[0] == 'pull':
        state = pathlib.Path('pull-attempts')
        attempt = int(state.read_text()) if state.exists() else 0
        state.write_text(str(attempt + 1))
        statuses = json.loads(os.environ['PULL_STATUSES'])
        sys.exit(statuses[min(attempt, len(statuses) - 1)])
    elif args[:2] == ['image', 'ls']:
        print(os.environ['LOCAL_IMAGE'])
    elif args[0] == 'inspect':
        print(json.dumps([{'Config': {'Labels': {
            'org.opencontainers.image.revision': 'local',
            'org.opencontainers.image.base.digest': os.environ['DIGEST'],
            'io.finite.profile': os.environ['PROFILE'],
            'io.finite.build-inputs': 'v1:' + 'b' * 64,
            'org.opencontainers.image.source': 'https://github.com/closure-labs/finite',
        }}}]))
elif name == 'cosign':
    sys.exit(int(os.environ.get('SIGNATURE_STATUS', '0')))
'''


class CandidatePull(unittest.TestCase):
    def run_inspection(self, statuses, signature_status=0, *, builder_digests=BUILDER_DIGESTS,
                       registry_digest=DIGEST, explicit_digest=None, profile='finite-dev', publish=True):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        bindir = root / 'bin'
        bindir.mkdir()
        for name in ['timeout', 'sleep', 'skopeo', 'docker', 'cosign']:
            tool = bindir / name
            tool.write_text(MOCK.replace('#!/usr/bin/env python3', '#!' + sys.executable, 1))
            tool.chmod(0o755)
        (root / '.bluebuild').mkdir()
        (root / f'.bluebuild/{profile}-publication.json').write_text(json.dumps({
            'profile': profile, 'tags': [profile],
            'digest': DIGEST, 'candidate': 'candidate-test',
            'buildIdentity': 'v1:' + 'b' * 64,
        }))
        if builder_digests is not None:
            (root / f'.bluebuild/{profile}-build-digests.json').write_text(builder_digests)
        env = dict(os.environ, PATH=str(bindir) + ':' + os.environ['PATH'],
                   DIGEST=DIGEST, PULL_STATUSES=json.dumps(statuses),
                   PROFILE=profile, REGISTRY_DIGEST=registry_digest, LOCAL_IMAGE=LOCAL_IMAGE,
                   SIGNATURE_STATUS=str(signature_status), GITHUB_SHA='local',
                   GITHUB_OUTPUT=str(root / 'github-output'))
        command = ['bash', str(SCRIPT), profile, profile, str(publish).lower()]
        if explicit_digest is not None:
            command.append(explicit_digest)
        result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=10)
        log = root / 'calls.jsonl'
        calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return root, result, calls

    def test_success_does_not_retry(self):
        root, result, calls = self.run_inspection([0])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c for c in calls if c[:2] == ['docker', 'pull']],
                         [['docker', 'pull', IMAGE]])
        self.assertFalse(any(c[0] == 'sleep' for c in calls))
        self.assertEqual((root / '.bluebuild/finite-dev-image-ref.txt').read_text(), IMAGE + '\n')
        self.assertEqual((root / 'github-output').read_text(), f'digest={DIGEST}\n')
        self.assertEqual([c[-1] for c in calls if c[0] == 'skopeo'], ['docker://' + CANDIDATE])
        runtime = next(c for c in calls if c[:2] == ['docker', 'run'])
        self.assertEqual(runtime[-2:], ['finite-dev', 'ghcr.io/closure-labs/finite'])

    def test_absent_or_invalid_builder_digest_stops_before_registry_access(self):
        for invalid in (None, '{', '{}', json.dumps({CANDIDATE + '-wrong': DIGEST}),
                        json.dumps({CANDIDATE: 'not-a-digest'}),
                        json.dumps({CANDIDATE: DIGEST, 'extra': DIGEST}),
                        BUILDER_DIGESTS + '\n' + BUILDER_DIGESTS):
            with self.subTest(invalid=invalid):
                root, result, calls = self.run_inspection([0], builder_digests=invalid)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('Missing or invalid BlueBuild digest', result.stderr)
                self.assertEqual(calls, [])
                self.assertFalse((root / 'github-output').exists())

    def test_moved_registry_tag_stops_before_immutable_pull(self):
        root, result, calls = self.run_inspection([0], registry_digest='sha256:' + 'b' * 64)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('differs from the BlueBuild digest', result.stderr)
        self.assertFalse(any(c[0] == 'docker' for c in calls))
        self.assertFalse((root / 'github-output').exists())

    def test_native_seal_uses_its_explicit_digest_without_builder_tag_lookup(self):
        root, result, calls = self.run_inspection([0], profile='finite-native', builder_digests=None,
                                                 explicit_digest=DIGEST)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[0] == 'skopeo' for c in calls))
        self.assertEqual([c for c in calls if c[:2] == ['docker', 'pull']], [['docker', 'pull', IMAGE]])
        self.assertEqual((root / 'github-output').read_text(), f'digest={DIGEST}\n')

    def test_unpublished_preview_uses_local_image_without_registry_or_builder_digest(self):
        root, result, calls = self.run_inspection([0], builder_digests=None, publish=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[0] == 'skopeo' or c[:2] == ['docker', 'pull'] for c in calls))
        self.assertEqual((root / '.bluebuild/finite-dev-image-ref.txt').read_text(), LOCAL_IMAGE + '\n')
        self.assertFalse((root / 'github-output').exists())

    def test_timeout_and_transient_failure_retry_the_same_digest(self):
        _, result, calls = self.run_inspection([124, 1, 0])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c for c in calls if c[:3] == ['timeout', '15m', 'docker']],
                         [['timeout', '15m', 'docker', 'pull', IMAGE]] * 3)
        self.assertEqual([c for c in calls if c[0] == 'sleep'], [['sleep', '10']] * 2)
        self.assertEqual(sum(c[0] == 'skopeo' for c in calls), 1)
        self.assertIn('timed out after 15m', result.stderr)
        self.assertIn('failed with exit code 1', result.stderr)
        verification = next(i for i, c in enumerate(calls) if c[:2] == ['docker', 'inspect'])
        last_pull = max(i for i, c in enumerate(calls) if c[:2] == ['docker', 'pull'])
        self.assertGreater(verification, last_pull)

    def test_exhausted_retries_stop_before_verification(self):
        for status in [124, 1]:
            with self.subTest(status=status):
                root, result, calls = self.run_inspection([status])
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(sum(c[:2] == ['docker', 'pull'] for c in calls), 3)
                self.assertEqual(sum(c[0] == 'sleep' for c in calls), 2)
                self.assertFalse(any(c[0] == 'cosign' or c[:2] in [
                    ['docker', 'inspect'], ['docker', 'run']] for c in calls))
                self.assertFalse((root / '.bluebuild/finite-dev-image-ref.txt').exists())
                self.assertIn('verification cannot continue', result.stderr)

    def test_candidate_inspection_does_not_claim_a_signature(self):
        root, result, calls = self.run_inspection([0], signature_status=1)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[0] == 'cosign' for c in calls))
        self.assertFalse((root / '.bluebuild/finite-dev-signature.json').exists())


if __name__ == '__main__':
    unittest.main()
