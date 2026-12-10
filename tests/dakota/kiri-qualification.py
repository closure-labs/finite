#!/usr/bin/env python3
"""Exercise strict socket and concurrent-runtime evidence without the VM."""

import importlib.util
import ipaddress
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch


SOURCE = Path(__file__).resolve().parents[2] / 'scripts/dakota/qualify-kiri.py'
SPEC = importlib.util.spec_from_file_location('qualify_kiri', SOURCE)
KIRI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(KIRI)
DOCKER_ID = '1' * 64
KIRI_ID = '2' * 64


class QualificationTests(unittest.TestCase):
    def test_container_must_be_running_only_on_own_socket(self):
        inspect = json.dumps({'Id': DOCKER_ID, 'State': {'Running': True},
                              'NetworkSettings': {'Networks': {'bridge': {'IPAddress': '172.17.0.2'}}}})
        client = Mock(return_value='finite-docker:65534')
        with patch.object(KIRI, 'capture', side_effect=[inspect, '404']) as capture:
            self.assertEqual(KIRI.check_container(client, KIRI.DOCKER_SOCKET, KIRI.KIRI_SOCKET, DOCKER_ID,
                                                  'finite-docker'), ipaddress.ip_address('172.17.0.2'))
        self.assertIn(str(KIRI.DOCKER_SOCKET), capture.call_args_list[0].args)
        self.assertIn(str(KIRI.KIRI_SOCKET), capture.call_args_list[1].args)
        self.assertEqual(client.call_args.args[:4], ('exec', DOCKER_ID, '/bin/busybox', 'sh'))
        for status in ('200', '500'):
            with (self.subTest(status=status), patch.object(KIRI, 'capture', side_effect=[inspect, status]),
                  self.assertRaisesRegex(ValueError, 'unexpectedly owns')):
                KIRI.check_container(client, KIRI.DOCKER_SOCKET, KIRI.KIRI_SOCKET, DOCKER_ID, 'finite-docker')

    def test_both_fixtures_start_before_observation_and_are_cleaned_up(self):
        events = []

        def start(_, rootfs, name):
            events.append(name)
            self.assertEqual(rootfs, Path('/fixture/rootfs.tar'))
            return DOCKER_ID if name.endswith('-docker') else KIRI_ID

        def observe(_, socket, other, container, __):
            self.assertEqual(events[:2], ['finite-kiri-qa-docker', 'finite-kiri-qa-kiri'])
            self.assertNotEqual(socket, other)
            events.append(container)

        networks = [ipaddress.ip_network('172.17.0.0/16'), ipaddress.ip_network('172.18.0.0/16')]
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(KIRI, 'fixture_container', side_effect=start),
              patch.object(KIRI, 'check_container', side_effect=observe),
              patch.object(KIRI, 'check_bridge', side_effect=networks),
              patch.object(KIRI, 'capture', return_value='') as capture):
            evidence = KIRI.exercise_engines(Path('/fixture/bin'), Path('/fixture/rootfs.tar'), Path(tmp),
                                            '29.1.2', '0.3.0')
        self.assertEqual(events[2:], [DOCKER_ID, KIRI_ID])
        self.assertEqual(evidence['docker']['bridgeSubnet'], '172.17.0.0/16')
        self.assertEqual(evidence['kiri']['containerId'], KIRI_ID)
        self.assertEqual([call.args[4] for call in capture.call_args_list],
                         [f'unix://{KIRI.KIRI_SOCKET}'] * 2 + [f'unix://{KIRI.DOCKER_SOCKET}'] * 2)
        self.assertEqual([call.args[5:7] for call in capture.call_args_list],
                         [('container', 'rm'), ('image', 'rm')] * 2)

    def test_default_bridge_has_to_contain_the_live_address(self):
        client = Mock(return_value='[{"Subnet":"172.17.0.0/16"}]')
        with self.assertRaisesRegex(ValueError, 'does not match'):
            KIRI.check_bridge(client, ipaddress.ip_address('172.18.0.2'))


if __name__ == '__main__':
    unittest.main()
