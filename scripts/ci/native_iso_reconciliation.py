"""Validate retained Native Stable publication identities in decision records."""
import re

from decision_controller import REPOSITORY


PROFILE = 'finite-native'
HASH = re.compile(r'[0-9a-f]{64}')
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
IMAGE = re.compile(re.escape('ghcr.io/' + REPOSITORY) + r'@sha256:[0-9a-f]{64}')


def positive(value):
    return type(value) is int and value > 0


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def media_name(run, attempt):
    return f'native-production-iso-{PROFILE}-{run}-{attempt}'


def validate_publication(payload):
    keys = {'schema', 'profile', 'image', 'sourceRevision', 'producerRun', 'qualificationAttempt',
            'promotionAttempt', 'isoSha256', 'artifactId', 'artifactName', 'artifactDigest'}
    if (not isinstance(payload, dict) or set(payload) != keys or type(payload['schema']) is not int
            or payload['schema'] != 1 or payload['profile'] != PROFILE
            or not matches(IMAGE, payload['image']) or not matches(SHA, payload['sourceRevision'])
            or not all(positive(payload[key]) for key in ('artifactId', 'producerRun',
                                                        'qualificationAttempt', 'promotionAttempt'))
            or payload['promotionAttempt'] < payload['qualificationAttempt']
            or payload['artifactName'] != media_name(payload['producerRun'], payload['qualificationAttempt'])
            or not matches(HASH, payload['isoSha256']) or not matches(DIGEST, payload['artifactDigest'])):
        raise ValueError('Invalid exact Native stable ISO publication')
    return payload
