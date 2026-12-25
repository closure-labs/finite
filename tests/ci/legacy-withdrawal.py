"""Offline fixed-endpoint withdrawal inventory tests. No approval or mutation path."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import legacy_withdrawal as plan

PIN = json.loads((ROOT / 'sources/dakota.json').read_bytes())
REPO = dict(id=1293375784, full_name='closure-labs/finite')


def release(number, tag, **extra):
    row = dict(id=number, tag_name=tag, immutable=True, draft=False, prerelease=False,
               published_at='2026-12-21T00:00:00Z', url=f'{plan.API}{plan.REPO}/releases/{number}')
    return {**row, **extra}


def version(package, number, digest, *names):
    return dict(id=number, name=digest, url=f'{plan.API}{plan.PACKAGES}{package}/versions/{number}',
                metadata=dict(package_type='container', container=dict(tags=list(names))))


class Inventory(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('No subprocess')))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('No network')))
        self.enterContext(patch.object(plan, 'PAGE', 2))
        self.primary = plan.PACKAGES + 'finite'
        self.previous = plan.PACKAGES + 'finite-gnome'
        self.latest = plan.REPO + '/releases/latest'
        self.rows = [
            release(1, 'finite-0.8.5'), release(2, 'finite-dev-0.8.5'),
            release(3, 'finite-0.8.2-dev', draft=True, published_at=None, immutable=False),
            release(4, 'finite-gnome-pilot-123-2', prerelease=True), release(5, 'v2026.12.24.1'),
            release(6, 'finite-finite-next-0.8.0'), release(7, 'v0.6.0'),
        ]
        self.digest = 'sha256:' + 'a' * 64
        self.versions = [
            version('finite', 9, self.digest, 'stable', 'latest', 'finite-vintage', 'finite'),
            version('finite', 11, 'sha256:' + 'b' * 64, 'finite-dev', 'finite-vintage-dev'),
            version('finite', 13, 'sha256:' + 'c' * 64, 'finite-native', 'finite-native-dev'),
            version('finite', 15, 'sha256:' + 'd' * 64),
            version('finite', 17, 'sha256:' + 'e' * 64, 'sha256-' + 'c' * 64 + '.sig'),
        ]
        self.api = {plan.REPO: REPO, self.latest: self.rows[1]}
        self.pages(plan.REPO + '/releases', self.rows)
        for number, (name, versions) in enumerate([
                ('finite', self.versions), ('finite-gnome', [version('finite-gnome', 21, PIN['nativeDigest'], 'stable')])], 1):
            self.api[plan.PACKAGES + name] = dict(id=number, name=name, package_type='container', repository=REPO,
                                                  owner=dict(login='closure-labs'), version_count=len(versions))
            self.pages(plan.PACKAGES + name + '/versions', versions)

    def pages(self, endpoint, rows):
        for offset in range(0, len(rows) + 1, plan.PAGE):
            self.api[f'{endpoint}?per_page={plan.PAGE}&page={offset // plan.PAGE + 1}'] = rows[offset:offset + plan.PAGE]

    def read(self, endpoint, *, missing=False):
        self.assertEqual(missing, endpoint == self.latest)
        self.assertIn(endpoint, self.api)
        result = self.api[endpoint]
        if isinstance(result, Exception):
            raise result
        return result

    def inventory(self):
        result = plan.inventory(self.read)
        self.assertEqual(result['status'], 'held')
        self.assertIs(result['authorizesWithdrawal'], False)
        self.assertTrue(all(any(term in check for check in result['independentChecksRequired'])
                            for term in ('public-audit', 'stable', 'latest', 'scheduled', 'administrator')))
        return result

    def test_exact_release_id_tag_and_draft_preserved_while_latest_is_held(self):
        github = self.inventory()['github']
        self.assertEqual(github['latest'], dict(id=2, tag='finite-dev-0.8.5'))
        rows = github['releases']
        self.assertEqual([r['id'] for r in rows], list(range(1, 8)))
        self.assertEqual([r['kind'] for r in rows], ['vintage'] * 3 + ['gnome-pilot', 'protected-or-unclassified',
                                                                    'prior-channel-layout', 'early-release'])
        self.assertIn('github-latest', rows[1]['holds'])
        self.assertIn('not-published', rows[2]['holds'])
        self.assertIn('immutability-unverified', rows[2]['holds'])
        with patch.dict(self.api, {self.latest: self.rows[4]}):
            self.assertEqual(self.inventory()['github']['latest']['id'], 5)

    def test_every_tag_reconciles_to_one_complete_version_group(self):
        result = self.inventory()
        self.assertFalse(result['gaps'])
        shared = result['packages']['finite']
        self.assertEqual(shared['tagToVersionId']['latest'], shared['tagToVersionId']['stable'])
        self.assertEqual(shared['tagToVersionId']['finite-native'], 13)
        self.assertEqual(len(shared['versions']), len(self.versions))
        self.assertIn('protected-or-unrecognized-tags', shared['versions'][0]['holds'])
        self.assertIn('signature-or-attestation-reference', shared['versions'][2]['holds'])
        self.assertIn('untagged-or-referenced-manifest', shared['versions'][3]['holds'])
        old = result['packages']['finite-gnome']
        self.assertEqual(old['tagToVersionId'], {'stable': 21})
        self.assertIn('pinned-base', old['versions'][0]['references'])

    def test_denied_missing_or_partial_packages_never_imply_absence(self):
        with patch.dict(self.api, {self.primary: plan.GitHubReadError('private context')}):
            result = self.inventory()
            self.assertNotIn('finite', result['packages'])
            self.assertNotIn('private context', json.dumps(result))
            self.assertIn('finite:package-administrator-read-required', result['gaps'])
        with patch.dict(self.api[self.primary], version_count=7):
            self.assertNotIn('finite', self.inventory()['packages'])
        with patch.dict(self.versions[0]['metadata']['container'], tags=['stable']):
            self.assertIn('latest', self.inventory()['packages']['finite']['missingAliases'])

    def test_duplicate_cross_package_and_conflicting_ids_or_tags_discard_mapping(self):
        for change in [dict(id=True), dict(id=9), dict(name=self.digest), dict(url=self.versions[0]['url']),
                       dict(metadata=deepcopy(self.versions[0]['metadata'])), dict(name='bad')]:
            with patch.dict(self.versions[1], change):
                self.assertNotIn('finite', self.inventory()['packages'])
        with patch.dict(self.api[self.primary], repository=dict(REPO, id=7)):
            self.assertNotIn('finite', self.inventory()['packages'])
        with patch.dict(self.rows[0], tag_name=self.rows[1]['tag_name']):
            self.assertNotIn('github', self.inventory())

    def test_historical_decision_digests_are_references_only(self):
        with patch.object(plan, 'references', return_value={self.digest: {'finite-0.8.3'}}):
            self.assertIn('finite-0.8.3', self.inventory()['packages']['finite']['versions'][0]['references'])

    def test_cli_has_no_success_or_execution_mode(self):
        for gaps, code in [([], 1), (['missing-read'], 2)]:
            with patch.object(plan, 'inventory', return_value=dict(gaps=gaps)), patch.object(sys, 'argv', ['plan']), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(plan.main(), code)


if __name__ == '__main__':
    unittest.main()
