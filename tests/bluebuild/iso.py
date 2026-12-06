#!/usr/bin/env python3
"""Exercise the ISO boundary without downloading images or running containers."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest

import yaml

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/bluebuild/iso.sh'
DIGEST = 'sha256:' + 'a' * 64
PLATFORM_MANIFEST = '{"schemaVersion":2}'
PLATFORM_DIGEST = 'sha256:' + hashlib.sha256(PLATFORM_MANIFEST.encode()).hexdigest()
INDEX_MANIFEST = json.dumps({'schemaVersion': 2, 'manifests': [
    {'digest': PLATFORM_DIGEST, 'platform': {'os': 'linux', 'architecture': 'amd64'}},
]})
INDEX_DIGEST = 'sha256:' + hashlib.sha256(INDEX_MANIFEST.encode()).hexdigest()
MOCK = '''#!/usr/bin/env python3
import hashlib,json,os,sys,pathlib
name=pathlib.Path(sys.argv[0]).name
args=sys.argv[1:]
with open('calls.jsonl','a') as f: f.write(json.dumps([name,*args])+'\\n')
if name=='cosign':
 assert args[0:2]==['verify','--new-bundle-format=false']
 if os.environ.get('BAD_SIGNATURE'): sys.exit(1)
 print('[]')
elif name=='skopeo':
 if args[0]=='--override-os':
  assert args[:4]==['--override-os','linux','--override-arch','amd64']
  args=args[4:]
  assert args[:2]==['copy','--preserve-digests'] and args[-1].startswith('oci-archive:')
 if args[0]=='list-tags': print('{"Tags": ["finite"]}')
 elif args[0]=='inspect':
  digest=os.environ['DIGEST']
  if os.environ.get('MOVED_CHANNEL') and args[-1].endswith(':finite'): digest='sha256:'+'b'*64
  if '--format' in args: print(digest)
  elif '--raw' in args:
   sys.stdout.write(os.environ['PLATFORM_MANIFEST'] if args[-1].startswith('oci-archive:') else os.environ['INDEX_MANIFEST'])
  else: print(json.dumps({'Digest':digest,'Labels':{'io.finite.profile':'finite-dev' if os.environ.get('MISMATCH_PROFILE') else os.environ['IMAGE_PROFILE'],'ostree.linux':'7.3.6-300.fc45.x86_64'}}))
elif name=='sudo':
 if args[:2]==['docker','run']:
  assert 'IMAGE_SIGNED=true' in args and 'VERSION=45' in args
  flags={a.split('=',1)[0]:a.split('=',1)[1] for a in args if '=' in a}
  assert flags['IMAGE_SRC']=='oci-archive:/img_src/predecessor.tar:'+flags['IMAGE_TAG']
  hook=next(a.split(':',1)[0] for a in args if 'lorax_templates/scripts/post/install_configure_upgrades' in a)
  assert "bootc switch --mutate-in-place --enforce-container-sigpolicy --transport registry 'ghcr.io/closure-labs/finite@"+os.environ['DIGEST']+"'" in pathlib.Path(hook).read_text()
  output=next(a.split(':',1)[0] for a in args if a.endswith(':/build-container-installer/build'))
  path=pathlib.Path(output)/pathlib.Path(flags['ISO_NAME']).name
 else:
  assert args[0:2]==['bluebuild','generate-iso']
  assert args[args.index('--run-driver')+1]=='docker'
  assert args[args.index('--variant')+1]=='kinoite'
  assert args[-2]=='image' and ':i' in args[-1] and '@' not in args[-1]
  path=pathlib.Path(args[args.index('--output-dir')+1])/args[args.index('--iso-name')+1]
 path.write_bytes(b'fixture ISO')
elif name=='docker':
 if args[0]=='build':
  assert pathlib.Path(args[args.index('--file')+1]).is_file()
  assert pathlib.Path(args[-1],'install_finite_fstab').is_file()
 elif args[0]=='inspect':
  if '--format' in args: print('sha256:'+'c'*64)
  else:
   lock=json.loads(pathlib.Path('sources/bluebuild-installer.json').read_text())
   print(json.dumps([{'Config':{'Labels':{'org.opencontainers.image.version':lock['version'],'org.opencontainers.image.revision':'wrong' if os.environ.get('BAD_INSTALLER_LABEL') else lock['revision']}}}]))
 elif args[0]=='run':
  if os.environ.get('BAD_INSTALLER_CLEANUP'): sys.exit(1)
  if 'sha256sum' in args:
   value=(json.loads(pathlib.Path('sources/installer-security.json').read_text())['derSha256'] if args[-1].endswith('sb_pubkey.der') else hashlib.sha256(pathlib.Path('files/installer/install_finite_fstab').read_bytes()).hexdigest())
   print(('bad' if os.environ.get('BAD_INSTALLER_HOOK') else value)+'  hook')
'''

class IsoBoundary(unittest.TestCase):
    def run_iso(self, channel='finite', mode='registry', **extra):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        bindir = root / 'bin'
        bindir.mkdir()
        for name in ['cosign','skopeo','sudo','docker']:
            tool = bindir / name
            tool.write_text(MOCK.replace("#!/usr/bin/env python3", "#!" + sys.executable, 1))
            tool.chmod(0o755)
        (root/'sources').mkdir()
        (root/'sources/installer-security.json').write_text((SCRIPT.parents[2]/'sources/installer-security.json').read_text())
        (root/'sources/bluebuild-installer.json').write_text((SCRIPT.parents[2]/'sources/bluebuild-installer.json').read_text())
        shutil.copytree(SCRIPT.parents[2]/'files/installer', root/'files/installer')
        env = dict(os.environ, PATH=str(bindir)+':'+os.environ['PATH'], DIGEST=DIGEST,
                   GITHUB_ACTIONS='true', GITHUB_REPOSITORY='closure-labs/finite',
                   GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='2', GITHUB_SHA='d'*40)
        env.update(IMAGE_PROFILE='finite' if channel == 'latest' else channel)
        if mode == 'pilot-archive':
            ref = 'refs/heads/diagnostic'
            env.update(PROFILE=channel, DIGEST=INDEX_DIGEST, FINITE_PREDECESSOR_DIGEST=INDEX_DIGEST,
                GITHUB_RUN_ATTEMPT='1', GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REF=ref,
                GITHUB_WORKFLOW_REF='closure-labs/finite/.github/workflows/bootability-pilot.yml@' + ref,
                INDEX_MANIFEST=INDEX_MANIFEST, PLATFORM_MANIFEST=PLATFORM_MANIFEST)
        env.update(extra)
        result = subprocess.run(['bash',str(SCRIPT),channel,env['DIGEST'],mode],cwd=root,env=env,capture_output=True,text=True)
        log = root / 'calls.jsonl'
        calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return root,result,calls

    def test_verified_digest_uses_unique_tag_and_records_channel(self):
        root,result,calls=self.run_iso()
        self.assertEqual(result.returncode,0,result.stderr)
        record=json.loads((root/'.bluebuild/iso/installation.json').read_text())
        self.assertEqual(record['image'],'ghcr.io/closure-labs/finite@'+DIGEST)
        self.assertRegex(record['installationTag'],r':i[a-f0-9]{16}$')
        self.assertLessEqual(len('finite-x86_64-'+record['installationTag'].split(':')[-1]),32)
        self.assertEqual(record['updateChannel'],'ghcr.io/closure-labs/finite:finite')
        self.assertEqual(record['installer']['version'],'v1.5.0')
        self.assertIn('@sha256:',record['installer']['resolvedImage'])
        build=next(c for c in calls if c[:2]==['docker','build'])
        self.assertEqual(build[build.index('--build-arg')+1],'INSTALLER='+record['installer']['resolvedImage'])
        self.assertEqual(build[build.index('--tag')+1],record['installer']['cliAlias'])
        self.assertEqual(record['installer']['postInstallHook']['sha256'],hashlib.sha256((root/'files/installer/install_finite_fstab').read_bytes()).hexdigest())
        self.assertEqual(record['installer']['finiteRevision'],'d'*40)
        self.assertFalse(any(c[:2]==['docker','push'] for c in calls))
        copy=next(c for c in calls if c[:2]==['skopeo','copy'])
        self.assertIn('--preserve-digests',copy)
        self.assertIn('--all',copy)
        self.assertTrue((root/'.bluebuild/iso/SHA256SUMS').is_file())

    def test_pilot_is_read_only_and_binds_the_signed_predecessor_origin(self):
        root, result, calls = self.run_iso('finite-dev', mode='pilot-archive')
        self.assertEqual(result.returncode, 0, result.stderr)
        record = json.loads((root / '.bluebuild/iso/installation.json').read_text())
        self.assertTrue(record['pilotOnly'])
        self.assertEqual(record['image'], 'ghcr.io/closure-labs/finite@' + INDEX_DIGEST)
        self.assertEqual(record['installationTag'], record['image'])
        copy, = [call for call in calls if call[0] == 'skopeo' and 'copy' in call]
        self.assertTrue(copy[-1].startswith('oci-archive:'))
        self.assertFalse(any(call[:2] in (['skopeo', 'list-tags'], ['docker', 'push']) for call in calls))

    def test_pilot_rejects_unbound_manifest_and_wrong_context(self):
        for extra in ({'PLATFORM_MANIFEST': '{}'}, {'INDEX_MANIFEST': '{}'},
                      {'BAD_SIGNATURE': '1'}, {'GITHUB_REF': 'refs/heads/main'},
                      {'FINITE_PREDECESSOR_DIGEST': DIGEST}):
            with self.subTest(extra=extra):
                _, result, calls = self.run_iso(mode='pilot-archive', **extra)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(call[0] == 'sudo' for call in calls))

    def test_both_current_images_have_product_iso_names(self):
        for channel in ('finite', 'finite-dev', 'latest'):
            with self.subTest(channel=channel):
                root, result, _ = self.run_iso(channel)
                self.assertEqual(result.returncode, 0, result.stderr)
                name = 'finite' if channel == 'latest' else channel
                self.assertTrue((root / '.bluebuild/iso' / (name + '.iso')).is_file())

    def test_historical_profile_is_only_an_exact_same_foundation_predecessor(self):
        for channel, historical in (('finite', 'bluefin-generic'), ('finite-dev', 'bluefin-dx-generic')):
            with self.subTest(channel=channel):
                root, result, _ = self.run_iso(channel, IMAGE_PROFILE=historical,
                    PROFILE=channel, FINITE_PREDECESSOR_DIGEST=DIGEST)
                self.assertEqual(result.returncode, 0, result.stderr)
                installation = json.loads((root / '.bluebuild/iso/installation.json').read_text())
                self.assertEqual(installation['profile'], historical)
                self.assertTrue((root / '.bluebuild/iso' / (channel + '.iso')).is_file())
                for values in ({}, {'PROFILE': channel, 'FINITE_PREDECESSOR_DIGEST': 'sha256:' + 'b' * 64},
                               {'PROFILE': 'finite-dev' if channel == 'finite' else 'finite', 'FINITE_PREDECESSOR_DIGEST': DIGEST}):
                    _, rejected, calls = self.run_iso(channel, IMAGE_PROFILE=historical, **values)
                    self.assertNotEqual(rejected.returncode, 0)
                    self.assertFalse(any(c[0] in ('sudo', 'docker') or c[:2] == ['skopeo', 'copy'] for c in calls))

    def test_bad_signature_never_copies_or_builds(self):
        _,result,calls=self.run_iso(BAD_SIGNATURE='1')
        self.assertNotEqual(result.returncode,0)
        self.assertFalse(any(c[:2]==['skopeo','copy'] or c[0]=='sudo' for c in calls))
        self.assertFalse(any(c[0]=='docker' for c in calls))

    def test_installer_must_match_its_lock_and_retain_the_policy_loader(self):
        for failure in ['BAD_INSTALLER_LABEL','BAD_INSTALLER_CLEANUP']:
            with self.subTest(failure=failure):
                _,result,calls=self.run_iso(**{failure:'1'})
                self.assertNotEqual(result.returncode,0)
                self.assertFalse(any(c[:2] in [['skopeo','copy'],['docker','build']] or c[0]=='sudo' for c in calls))

    def test_installer_hook_must_match_the_reviewed_source(self):
        _,result,calls=self.run_iso(BAD_INSTALLER_HOOK='1')
        self.assertNotEqual(result.returncode,0)
        self.assertFalse(any(c[:2]==['skopeo','copy'] or c[0]=='sudo' for c in calls))

    def test_moved_channel_keeps_the_requested_verified_digest(self):
        root,result,calls=self.run_iso(MOVED_CHANNEL='1')
        self.assertEqual(result.returncode,0,result.stderr)
        record=json.loads((root/'.bluebuild/iso/installation.json').read_text())
        self.assertEqual(record['image'],'ghcr.io/closure-labs/finite@'+DIGEST)
        self.assertFalse(any(c[:2]==['skopeo','inspect'] and c[-1].endswith(':finite') for c in calls))

    def test_wrong_profile_never_copies_or_builds(self):
        _,result,calls=self.run_iso(MISMATCH_PROFILE='1')
        self.assertNotEqual(result.returncode,0)
        self.assertFalse(any(c[:2]==['skopeo','copy'] or c[0]=='sudo' for c in calls))


class IsoArtifactSelection(unittest.TestCase):
    def download(self, artifacts, **extra):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        tool = root / 'gh'
        tool.write_text('#!' + sys.executable + '\n' + '''
import json, os, pathlib, sys
args = sys.argv[1:]
if args[0] == 'api':
    if '/artifacts?' in args[-1]:
        if os.environ.get('ARTIFACT_API_FAILURE'):
            sys.exit(1)
        assert '--paginate' in args and '--slurp' in args
        print(os.environ['ARTIFACTS'])
    else:
        run = {'path': '.github/workflows/iso.yml', 'conclusion': 'success',
               'head_branch': 'main', 'head_sha': os.environ['GITHUB_SHA'],
               'head_repository': {'full_name': os.environ['GITHUB_REPOSITORY']}}
        run.update(json.loads(os.environ.get('RUN_OVERRIDE', '{}')))
        print(json.dumps(run))
else:
    assert args[:2] == ['run', 'download']
    pathlib.Path('download.json').write_text(json.dumps(args))
''')
        tool.chmod(0o755)
        workflow = yaml.safe_load((SCRIPT.parents[2] / '.github/workflows/vm-acceptance.yml').read_text())
        command = next(step['run'] for step in workflow['jobs']['vm']['steps']
                       if step.get('name') == 'Download verified ISO artifact')
        env = dict(os.environ, PATH=str(root) + ':' + os.environ['PATH'],
                   GITHUB_REPOSITORY='closure-labs/finite', GITHUB_SHA='d' * 40, ISO_RUN='123',
                   ARTIFACTS=json.dumps(artifacts), **extra)
        result = subprocess.run(['bash', '-euo', 'pipefail', '-c', command],
                                cwd=root, env=env, capture_output=True, text=True)
        selected = json.loads((root / 'download.json').read_text()) if (root / 'download.json').exists() else None
        return result, selected

    def artifact(self, attempt, *, channel='finite', expired=False, run='123'):
        return {'name': f'finite-iso-{channel}-{run}-{attempt}', 'expired': expired}

    def test_reruns_select_highest_available_attempt_across_pages(self):
        pages = [{'artifacts': [self.artifact(2), self.artifact(99, run='456')]},
                 {'artifacts': [self.artifact(10), self.artifact(11, expired=True),
                                {'name': 'unrelated', 'expired': False}]}]
        result, selected = self.download(pages)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(selected, ['run', 'download', '123', '--name', 'finite-iso-finite-123-10',
                                    '--dir', '.bluebuild/iso'])

    def test_missing_expired_and_ambiguous_evidence_cannot_download(self):
        for artifacts in [[], [self.artifact(1, expired=True)],
                          [self.artifact(1), self.artifact(2, channel='finite-dev')]]:
            with self.subTest(artifacts=artifacts):
                result, selected = self.download([{'artifacts': artifacts}])
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(selected)

    def test_failed_artifact_api_cannot_download(self):
        result, selected = self.download([{'artifacts': [self.artifact(1)]}], ARTIFACT_API_FAILURE='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(selected)

    def test_untrusted_run_cannot_download(self):
        for override in [{'path': '.github/workflows/build.yml'}, {'conclusion': 'failure'},
                         {'head_branch': 'feature'}, {'head_sha': 'a' * 40},
                         {'head_repository': {'full_name': 'other/finite'}}]:
            with self.subTest(override=override):
                result, selected = self.download([{'artifacts': [self.artifact(1)]}],
                                                 RUN_OVERRIDE=json.dumps(override))
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(selected)


if __name__=='__main__': unittest.main()
