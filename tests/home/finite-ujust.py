"""Exercise the real pinned Foundation updater with no network or desktop activation."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
adapter = runpy.run_path(str(ROOT / 'files/dakota/iso/ujust'))
source = Path(os.environ['FINITE_TEST_FOUNDATION_SOURCE'])
sys.path.insert(0, str(source / 'scripts'))
import home


class Dispatch(unittest.TestCase):
    def test_only_explicit_update_runs_after_dakota_success(self):
        for verb in ('update', 'upgrade'):
            events = []
            def vendor(argv):
                events.append(argv)
                return Mock(returncode=0)
            with (patch.object(os, 'geteuid', return_value=1000),
                  patch.object(subprocess, 'run', side_effect=vendor) as run,
                  patch.dict(adapter['main'].__globals__, update=lambda: events.append('foundation'))):
                adapter['main']([verb])
                self.assertEqual(events, [['/usr/bin/ujust', verb], 'foundation'])
                run.side_effect = None
                run.return_value.returncode = 31
                with self.assertRaises(SystemExit) as stopped:
                    adapter['main']([verb])
                self.assertEqual(stopped.exception.code, 31)
                self.assertEqual(events.count('foundation'), 1)
        with patch.object(os, 'geteuid', return_value=0), patch.object(subprocess, 'run') as run:
            with self.assertRaises(SystemExit):
                adapter['main'](['update'])
            run.assert_not_called()

    def test_other_recipes_and_flags_are_passed_through(self):
        for args in ([], ['--show', 'update'], ['--dry-run', 'upgrade'], ['other', 'foo bar']):
            with patch.object(os, 'execv', side_effect=SystemExit) as dispatch, self.assertRaises(SystemExit):
                adapter['main'](args)
            dispatch.assert_called_once_with('/usr/bin/ujust', ['/usr/bin/ujust', *args])


class PersonalFlake(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = directory / 'home-manager'
        self.root.mkdir()
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=str(directory)))
        self.enterContext(patch.object(subprocess, 'run', side_effect=AssertionError('Unexpected subprocess')))
        self.target = json.loads((ROOT / 'sources/foundation.json').read_bytes())
        self.target['lastModified'] = 2
        self.branch = self.target['upstreamBranch']
        self.old = {**self.target, 'version': '0.6.0', 'upstreamBranch': 'release-0.6',
                    'lastModified': 1, 'rev': 'a' * 40}
        self.graph = {'root': 'root', 'nodes': {'root': {}}, 'version': 7}
        self.flake = self.root / 'flake.nix'
        self.flake.write_text('''{
  inputs = {
    foundation.url = "github:closure-labs/foundation/release-0.6";
    personal.url = "github:example/personal";
  };
}
''')
        self.pin(self.old, 'release-0.6', self.root)
        home.write_json(self.root / 'profile.json', {'schema': 4})
        home.write_json(self.root / 'foundation.json', self.old)
        home.write_json(self.root / 'finite-template.json', {'generator': 'finite-home-init', 'schema': 1})
        (self.root / 'customize.nix').write_text('# my settings')
        self.enterContext(patch.object(home, 'delivery_data'))
        self.resolve = self.enterContext(patch.object(home, 'tack_source', return_value={'rev': self.target['rev']}))
        self.ci = self.enterContext(patch.object(home, 'require_ci', return_value=self.target['upstreamCI']))
        self.enterContext(patch.object(home, 'immutable_data', return_value=(self.target, self.graph)))
        self.compare = self.enterContext(patch.object(home, 'github_api', return_value={
            'status': 'ahead', 'merge_base_commit': {'sha': self.old['rev']}}))
        self.enterContext(patch.object(home, 'previous_generation', return_value=None))
        self.enterContext(patch.object(home, 'build', return_value='generation'))
        self.enterContext(patch.object(home, 'select_browser_helper', side_effect=lambda path: path))
        self.enterContext(patch.object(home, 'prepare_generation'))
        self.activate = Mock()

        def execute(argv, **kwargs):
            if argv[:3] == ['nix', 'flake', 'lock']:
                stage = Path(argv[-1].removeprefix('path:'))
                self.assertIn(self.target['rev'], (stage / 'flake.nix').read_text())
                self.pin(self.target, self.target['rev'], stage)
            else:
                self.assertEqual(argv[:3], ['nh', 'home', 'switch'])
                self.activate()
        self.enterContext(patch.object(home, 'run', side_effect=execute))

    def pin(self, info, ref, dest):
        lock = home.consumer_lock(self.graph, info, ref)
        lock['nodes']['root']['inputs']['personal'] = 'extra'
        lock['nodes']['extra'] = {'locked': {'type': 'github', 'rev': 'e' * 40}, 'original': {}}
        home.write_json(dest / 'flake.lock', lock)

    def follow(self):
        adapter['follow'](home, self.root, self.branch)

    def test_release_hop_then_noop_with_personal_settings_intact(self):
        initial = self.flake.read_text()
        self.follow()
        self.resolve.assert_called_once_with(self.branch)
        self.compare.assert_called_once_with(f"compare/{self.old['rev']}...{self.target['rev']}")
        self.assertGreaterEqual(self.ci.call_count, 2)
        self.assertEqual(self.flake.read_text(), initial.replace('release-0.6', self.branch))
        self.assertEqual(home.foundation_node(self.root)['original']['ref'], self.branch)
        self.assertEqual(home.foundation_node(self.root)['locked']['rev'], self.target['rev'])
        self.assertEqual(home.installed_info(self.root)['upstreamBranch'], self.branch)
        self.assertEqual(home.read_json(self.root / 'flake.lock')['nodes']['extra']['locked']['rev'], 'e' * 40)
        self.assertEqual((self.root / 'customize.nix').read_text(), '# my settings')
        self.follow()
        self.activate.assert_called_once()

    def test_non_forward_and_activation_failure_leave_original_flake(self):
        initial = home.tree_digest(self.root)
        self.compare.return_value = {'status': 'diverged'}
        with self.assertRaisesRegex(ValueError, 'forward'):
            self.follow()
        self.assertEqual(home.tree_digest(self.root), initial)
        self.compare.return_value = {'status': 'ahead', 'merge_base_commit': {'sha': self.old['rev']}}
        self.activate.side_effect = RuntimeError('generation failed')
        with self.assertRaisesRegex(RuntimeError, 'generation failed'):
            self.follow()
        self.assertEqual(home.tree_digest(self.root), initial)

    def test_customized_input_or_explicit_pin_is_never_retargeted(self):
        self.flake.write_text(self.flake.read_text().replace('release-0.6', 'my-fork'))
        with self.assertRaisesRegex(ValueError, 'customized'):
            self.follow()
        self.resolve.reset_mock()
        for ref in ('v0.6.0', 'main', 'release-10.0', 'b' * 40):
            self.pin(self.old, ref, self.root)
            self.follow()
        self.resolve.assert_not_called()
        self.activate.assert_not_called()


if __name__ == '__main__':
    unittest.main()
