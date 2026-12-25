#!/usr/bin/env python3
"""The backport watcher proposes retirement only on released, proven behaviour."""
import hashlib
import http.client
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


watch = load('native_backport_watch', 'scripts/ci/native-backport-watch.py')
reproducer = load('completed_resume_416', 'tests/nix/completed-resume-416.py')
impact = load('impact_selector', 'scripts/ci/impact.py')
vm = load('vm_selector', 'scripts/ci/vm-selection.py')
native = load('native_selector', 'scripts/ci/native-nix-selection.py')

PIN = {'version': '3.24.2', 'nativeBackport': {'revision': 'f' * 40, 'patchSha256': 'a' * 64}}
# Synthetic sources: only the properties the content proof looks for.
UNFIXED = '''
enum HttpStatus { NotFound = 404 };
if (writtenToSink > 0 && acceptRanges) resume();
'''
FIXED = UNFIXED + '''
enum { RangeNotSatisfiable = 416 };
else if (name == "content-range") {
    if (splitPrefix(rest, "bytes */")) total = parse(rest);
}
return httpStatus == RangeNotSatisfiable && total == writtenToSink;
'''


def release(tag, published, **extra):
    return {'tag_name': tag, 'published_at': published, 'draft': False, 'prerelease': False, **extra}


class Upstream:
    """Fixture API, source and binary; records which proofs were attempted."""

    def __init__(self, *, issue='open', pull='open', merged=False, releases=(), source=UNFIXED,
                 receipt=None):
        closed = '2026-12-01T10:00:00Z'
        self.replies = {
            'repos/DeterminateSystems/nix-src/issues/750': {
                'state': issue, 'state_reason': 'completed' if issue == 'closed' else None,
                'closed_at': closed if issue == 'closed' else None},
            'repos/NixOS/nix/pulls/17084': {'state': 'open', 'merged': False},
            'repos/NixOS/nix/pulls/16722': {
                'state': pull, 'merged': merged, 'merged_at': closed if merged else None,
                'closed_at': closed if pull == 'closed' else None},
            'repos/DeterminateSystems/nix-src/releases?per_page=30': list(releases),
        }
        self.text, self.receipt, self.calls = source, receipt, []
        self.directory = tempfile.TemporaryDirectory()
        self.script = Path(self.directory.name) / 'reproducer.py'
        self.script.write_text('import json, sys\nreceipt = json.loads(' + repr(json.dumps(receipt)) + ')\n'
                               'print(json.dumps(receipt))\n'
                               'sys.exit(0 if receipt and receipt.get("status") == "pass" else 1)\n')

    def get_json(self, endpoint):
        self.calls.append(endpoint.split('/')[-1].split('?')[0])
        return self.replies[endpoint]

    def source(self, tag):
        self.calls.append('source:' + tag)
        return self.text

    def resolve(self, tag):
        self.calls.append('binary:' + tag)
        return '/released/bin'

    def run(self, pin=PIN):
        try:
            return watch.watch(pin, get_json=self.get_json, source=self.source, resolve=self.resolve,
                               reproducer=self.script)
        finally:
            self.directory.cleanup()


def receipt(status='pass', version='3.25.0'):
    return {'schema': 1, 'status': status, 'binary': '/nix/store/' + 'a' * 32 + '-determinate-nix/bin/nix',
            'version': f'nix-prefetch-url (Determinate Nix {version}) 2.36.0', 'payloadBytes': 262144,
            'ranges': [None, 'bytes=262144-'], 'exitStatus': 0 if status == 'pass' else 1,
            'delivered': status == 'pass', 'stderr': []}


LATER = [release('v3.25.0', '2026-12-08T10:00:00Z'), release('v3.24.3', '2026-11-18T22:01:46Z')]


class Watch(unittest.TestCase):
    def assert_not_released(self, upstream, failed, calls):
        report = upstream.run()
        self.assertEqual((report['status'], report['tag'], report['version']), ('not-released', None, None))
        names = list(report['conditions'])
        self.assertEqual(names, ['upstreamClosed', 'laterRelease', 'contentProof', 'behaviourProof'])
        for name in names[:names.index(failed)]:
            self.assertTrue(report['conditions'][name]['met'], name)
        self.assertFalse(report['conditions'][failed]['met'])
        # Later conditions never run once an earlier one fails.
        for name in names[names.index(failed) + 1:]:
            self.assertEqual(report['conditions'][name], {'met': False, 'ran': False})
        self.assertEqual(upstream.calls, calls)
        self.assertIn('fix not released', report['summary'])
        self.assertNotIn('\n', report['summary'])
        return report

    def test_both_open(self):
        report = self.assert_not_released(Upstream(releases=LATER, source=FIXED, receipt=receipt()),
                                          'upstreamClosed', ['750', '16722'])
        self.assertIn('DeterminateSystems/nix-src#750 open, NixOS/nix#16722 open', report['summary'])

    def test_one_side_open_is_not_enough(self):
        for states in ({'issue': 'closed'}, {'pull': 'closed', 'merged': True}):
            with self.subTest(states=states):
                self.assert_not_released(Upstream(releases=LATER, source=FIXED, receipt=receipt(), **states),
                                         'upstreamClosed', ['750', '16722'] +
                                         (['17084'] if states.get('issue') == 'closed' else []))

    def test_alternative_merge_while_original_still_open(self):
        upstream = Upstream(issue='closed', releases=LATER, source=FIXED, receipt=receipt())
        upstream.replies['repos/NixOS/nix/pulls/17084'] = {'state': 'closed', 'merged': True}
        report = upstream.run()
        self.assertEqual(report['status'], 'released')
        self.assertIn('NixOS/nix#17084 merged', report['summary'])

    def test_closed_but_no_later_release(self):
        earlier = [release('v3.24.3', '2026-11-18T22:01:46Z'), release('v3.24.2', '2026-11-04T16:35:35Z')]
        candidates = (
            earlier, [],
            # Drafts, prereleases and non-release tags are not stable releases.
            earlier + [release('v3.25.0', '2026-12-08T10:00:00Z', draft=True),
                       release('v3.25.1', '2026-12-09T10:00:00Z', prerelease=True),
                       release('v3.25.0-rc1', '2026-12-08T10:00:00Z'), release('nightly', '2026-12-08T10:00:00Z')],
            # Published at the very second the issue closed is not "after".
            [release('v3.25.0', '2026-12-01T10:00:00Z')],
        )
        for releases in candidates:
            with self.subTest(releases=[item['tag_name'] for item in releases]):
                report = self.assert_not_released(
                    Upstream(issue='closed', pull='closed', merged=True, releases=releases, source=FIXED,
                             receipt=receipt()),
                    'laterRelease', ['750', '16722', 'releases'])
                self.assertIn('no stable nix-src release since the issue closed', report['summary'])

    def test_release_without_the_fix_in_source(self):
        partial = UNFIXED + 'enum { RangeNotSatisfiable = 416 };\n// Content-Range: bytes */N\n'
        for source in (UNFIXED, partial):
            with self.subTest(source=source[-30:]):
                report = self.assert_not_released(
                    Upstream(issue='closed', pull='closed', merged=True, releases=LATER, source=source,
                             receipt=receipt()),
                    'contentProof', ['750', '16722', 'releases', 'source:v3.25.0'])
                self.assertIn('equalsBytesWritten', report['conditions']['contentProof']['missing'])

    def test_released_with_fix(self):
        for pull in ({'merged': True}, {'merged': False}):  # Merged, or closed in favour of another fix.
            with self.subTest(pull=pull):
                upstream = Upstream(issue='closed', pull='closed', releases=LATER, source=FIXED,
                                    receipt=receipt(), **pull)
                report = upstream.run()
                self.assertEqual((report['status'], report['tag'], report['version']),
                                 ('released', 'v3.25.0', '3.25.0'))
                self.assertTrue(all(item['met'] for item in report['conditions'].values()))
                self.assertEqual(upstream.calls, ['750', '16722', 'releases', 'source:v3.25.0', 'binary:v3.25.0'])
                tokens = {match['token'] for match in report['conditions']['contentProof']['matches']}
                self.assertEqual(tokens, {name for name, _pattern in watch.TOKENS})
                body = watch.pull_request_body(report)
                for expected in ('`nativeBackport` to `null`', 'DeterminateSystems/nix-src#750 is closed',
                                 'NixOS/nix#16722 is ' + ('merged' if pull['merged'] else 'closed'),
                                 '`v3.25.0` published 2026-12-08T10:00:00Z', 'total == writtenToSink',
                                 'Determinate Nix 3.25.0', 'never merged', 'Manual cleanup',
                                 'Dakota pins', 'rejected-import tests', 'last consumer retires'):
                    self.assertIn(expected, body)

    def test_behaviour_proof_is_the_authority(self):
        closed = dict(issue='closed', pull='closed', merged=True, releases=LATER, source=FIXED)
        calls = ['750', '16722', 'releases', 'source:v3.25.0', 'binary:v3.25.0']
        # Source looks fixed but the binary still fails, proved nothing, proved
        # it for another version, or printed nothing usable.
        for result in (receipt('fail'), receipt('inconclusive'), receipt(version='3.24.3'), None):
            with self.subTest(result=result and (result['status'], result['version'])):
                report = self.assert_not_released(Upstream(receipt=result, **closed), 'behaviourProof', calls)
                self.assertTrue(report['conditions']['behaviourProof']['ran'])

    def test_unavailable_binary_is_not_a_proof(self):
        upstream = Upstream(issue='closed', pull='closed', merged=True, releases=LATER, source=FIXED,
                            receipt=receipt())

        def missing(_tag):
            raise RuntimeError('Released binary is not available from the cache')

        upstream.resolve = missing
        report = upstream.run()
        self.assertEqual(report['status'], 'not-released')
        self.assertIn('not available', report['conditions']['behaviourProof']['error'])

    def test_resolver_never_builds_and_rejects_other_references(self):
        source = (ROOT / 'scripts/ci/native-backport-watch.py').read_text()
        self.assertIn("'--max-jobs', '0'", source)
        self.assertIn("'--no-accept-flake-config'", source)
        for tag in ('main', 'v3.25', 'v3.25.0#x', '../v3.25.0', 'v3.25.0 --impure'):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                watch.resolve_binary(tag)

    def test_retired_or_undeclared_switch(self):
        upstream = Upstream()
        report = upstream.run({'version': '3.25.0', 'nativeBackport': None})
        self.assertEqual((report['status'], upstream.calls), ('retired', []))
        for pin in ({'version': '3.24.2'}, {'nativeBackport': 'yes'}):
            with self.subTest(pin=pin), self.assertRaises(ValueError):
                Upstream().run(pin)

    def test_unexpected_upstream_shapes_fail_closed(self):
        upstream = Upstream()
        upstream.replies['repos/DeterminateSystems/nix-src/issues/750'] = {'state': 'locked'}
        with self.assertRaises(ValueError):
            upstream.run()
        upstream = Upstream(issue='closed', pull='closed', releases=LATER)
        upstream.replies['repos/DeterminateSystems/nix-src/issues/750']['closed_at'] = None
        with self.assertRaises(ValueError):
            upstream.run()

    def test_report_outputs_remain_usable_before_and_after_retirement(self):
        for pin, status in ((PIN, 'not-released'), ({'nativeBackport': None}, 'retired')):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'output'
                config = Path(directory) / 'pin.json'
                config.write_text(json.dumps(pin))
                report = Upstream().run(pin)
                argv = ['watch', '--pin', str(config), '--github-output', str(output)]
                summary = Path(directory) / 'summary'
                with (patch.object(sys, 'argv', argv), patch.object(watch, 'watch', return_value=report),
                      patch.dict(watch.os.environ, GITHUB_STEP_SUMMARY=str(summary)), patch('builtins.print')):
                    self.assertEqual(watch.main(), 0)
                self.assertEqual(output.read_text(), f'status={status}\nreleased=false\nversion=\n')
                self.assertEqual(summary.read_text(), report['summary'] + '\n')

    def test_weekly_and_manual_checks_only_run_the_backport_watcher(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/update-determinate-nix.yml').read_text())
        self.assertEqual(set(workflow[True]), {'schedule', 'workflow_dispatch'})
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        self.assertEqual(list(workflow['jobs']), ['update'])
        checkout, setup, prepare, check = workflow['jobs']['update']['steps']
        self.assertTrue(checkout['uses'].startswith('actions/checkout@'))
        self.assertFalse(checkout['with']['persist-credentials'])
        self.assertEqual(setup['uses'], '$/.github/actions/setup-nix')
        self.assertEqual(setup['with'], {'job-profile': 'controller'})
        self.assertEqual(prepare['id'], 'updater-tools')
        self.assertIn('ci-source-update', prepare['run'])
        self.assertEqual(prepare['run'].count('nix build'), 1)
        self.assertNotIn('if', check)
        self.assertEqual(check['env'], {'GH_TOKEN': '${{ github.token }}',
                                        'UPDATE_TOOL': '${{ steps.updater-tools.outputs.update }}'})
        self.assertEqual(check['run'], '"${UPDATE_TOOL}/bin/finite-source-update" native-backport-watch')
        for forbidden in ('secrets.', 'MERGE_QUEUE', 'create-pull-request', 'ci-trusted-update',
                          'ci-github-actions-secrets', 'FINITE_RETIRE_NATIVE_BACKPORT'):
            self.assertNotIn(forbidden, json.dumps(workflow))


class Reproducer(unittest.TestCase):
    """The fixture server itself, without any Nix binary."""

    def exchange(self, server, headers):
        address = urlsplit(server.url)
        connection = http.client.HTTPConnection(address.hostname, address.port, timeout=10)
        self.addCleanup(connection.close)
        connection.request('GET', address.path, headers=headers)
        return connection.getresponse()

    def test_complete_body_without_terminator_then_416(self):
        payload = bytes(range(256)) * 300
        with reproducer.Server(payload) as server:
            first = self.exchange(server, {})
            self.assertEqual((first.status, first.getheader('Accept-Ranges'), first.getheader('Transfer-Encoding')),
                             (200, 'bytes', 'chunked'))
            # Every byte arrives, yet the transfer is incomplete.
            with self.assertRaises(http.client.IncompleteRead) as incomplete:
                first.read()
            self.assertEqual(hashlib.sha256(incomplete.exception.partial).digest(), hashlib.sha256(payload).digest())
            second = self.exchange(server, {'Range': f'bytes={len(payload)}-'})
            self.assertEqual((second.status, second.getheader('Content-Range'), second.read()),
                             (416, f'bytes */{len(payload)}', b''))
            partial = self.exchange(server, {'Range': 'bytes=076000-'})
            self.assertEqual((partial.status, partial.getheader('Content-Range'), partial.read()),
                             (206, f'bytes 76000-{len(payload) - 1}/{len(payload)}', payload[76000:]))
            self.assertEqual(server.ranges, [None, f'bytes={len(payload)}-', 'bytes=076000-'])

    def test_only_the_designed_exchange_is_a_verdict(self):
        designed = [None, 'bytes=10-']
        url = 'http://127.0.0.1:8150/completed-resume-416.bin'
        terminal = f"error: unable to download '{url}': HTTP error 416"
        self.assertEqual(reproducer.verdict(0, True, designed, 10, stderr='', url=url), 'pass')
        self.assertEqual(reproducer.verdict(1, False, designed, 10, stderr=terminal, url=url), 'fail')
        for returncode, delivered, ranges in ((0, True, [None]), (1, False, [None]), (0, False, designed),
                                              (1, True, designed), (0, True, [None, 'bytes=4-']),
                                              (1, False, [None, 'bytes=10-', 'bytes=10-']), (1, False, [])):
            with self.subTest(returncode=returncode, delivered=delivered, ranges=ranges):
                self.assertEqual(reproducer.verdict(returncode, delivered, ranges, 10, stderr=terminal, url=url),
                                 'inconclusive')

    def test_only_terminal_416_for_the_fixture_url_proves_the_bug(self):
        url = 'http://127.0.0.1:8150/completed-resume-416.bin'
        terminal = f"error: failed to download '{url}': HTTP error 416"
        designed = [None, 'bytes=10-']
        self.assertEqual(reproducer.verdict(1, False, designed, 10, stderr=terminal + '\n\n', url=url), 'fail')
        inconclusive = (
            (124, 'timed out after 120s'), (124, terminal), (-9, terminal),
            (1, 'error: Permission denied'), (1, 'error: HTTP error 416'),
            (1, terminal.replace(':8150/', ':8151/')), (1, terminal.replace('416', '4160')),
            (1, terminal.replace('error:', 'warning:', 1)),
            (1, terminal + '\nerror: No space left on device'),
        )
        for returncode, stderr in inconclusive:
            with self.subTest(returncode=returncode, stderr=stderr):
                self.assertEqual(reproducer.verdict(returncode, False, designed, 10, stderr=stderr, url=url),
                                 'inconclusive')


class Selection(unittest.TestCase):
    def test_watcher_files_are_not_image_inputs(self):
        for path in ('scripts/ci/native-backport-watch.py', 'tests/ci/native-backport-watch.py',
                     '.github/workflows/update-determinate-nix.yml'):
            with self.subTest(path=path):
                self.assertEqual(impact.classify([path]), {'checks': True, 'nix': False, 'profiles': []})
                self.assertFalse(vm.required([path]))
                self.assertFalse(native.required([path]))
        self.assertIn('scripts/ci/native-backport-watch.py', impact.QUALIFICATION_ONLY)

    def test_reproducer_follows_the_existing_nix_test_rule(self):
        # tests/ never selects an image by itself; tests/nix/ keeps the
        # existing conservative VM rule for Nix lifecycle changes.
        path = 'tests/nix/completed-resume-416.py'
        self.assertEqual(impact.classify([path])['profiles'], [])
        self.assertTrue(vm.required([path]))
        self.assertTrue(native.required([path]))

    def test_switch_file_still_takes_the_full_path(self):
        # A locally prepared switch still needs full qualification.
        path = 'sources/determinate-nix.json'
        self.assertEqual(impact.classify([path]), {'checks': True, 'nix': True, 'profiles': []})
        self.assertTrue(vm.required([path]))
        self.assertTrue(native.required([path]))


if __name__ == '__main__':
    unittest.main()
