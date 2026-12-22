"""Validate the transport fields in retained Native Stable ISO intents.

The recipient and ciphertext identifiers remain part of the historical record.
Reading that evidence requires no age key or live staging data.
"""
import re


REPOSITORY = 'closure-labs/finite'
REPOSITORY_ID = 1293375784
IMAGE = 'ghcr.io/' + REPOSITORY
ISO = 'finite-native-installer-finite-native.iso'
RECIPIENT = re.compile(r'age1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{58}')
HASH = re.compile(r'[0-9a-f]{64}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
REVISION = re.compile(r'[0-9a-f]{40}')
LIMIT = 16 * 1024**3
INTENT_NAME = 'native-stable-iso-intent'
INTENT_FILE = 'native-iso-intent.json'


def positive(value):
    return type(value) is int and 0 < value < 10**20


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def official_name(run, attempt):
    return f'native-production-iso-finite-native-{run}-{attempt}'


def checksums(iso, installation):
    return f'{iso}  {ISO}\n{installation}  installation.json\n'.encode()


def validate_intent(intent):
    keys = {'schema', 'kind', 'profile', 'image', 'sourceRevision', 'producerRun', 'qualificationAttempt',
            'promotionAttempt', 'isoSha256', 'installationSha256', 'artifactName', 'ciphertextArtifactId',
            'ciphertextArtifactDigest', 'previousDigest', 'recipient'}
    if (not isinstance(intent, dict) or set(intent) != keys or type(intent['schema']) is not int
            or intent['schema'] != 1 or intent['kind'] != 'native-stable-iso-intent' or intent['profile'] != 'finite-native'
            or not isinstance(intent['image'], str) or not intent['image'].startswith(IMAGE + '@')
            or not matches(DIGEST, intent['image'].removeprefix(IMAGE + '@'))
            or not matches(REVISION, intent['sourceRevision'])
            or not all(positive(intent[k]) for k in ('producerRun', 'qualificationAttempt',
                                                   'promotionAttempt', 'ciphertextArtifactId'))
            or intent['qualificationAttempt'] > intent['promotionAttempt']
            or not matches(HASH, intent['isoSha256']) or not matches(HASH, intent['installationSha256'])
            or intent['artifactName'] != official_name(intent['producerRun'], intent['qualificationAttempt'])
            or not matches(DIGEST, intent['ciphertextArtifactDigest'])
            or (intent['previousDigest'] != '' and not matches(DIGEST, intent['previousDigest']))
            or not matches(RECIPIENT, intent['recipient'])):
        raise ValueError('Invalid Native stable ISO intent')
    return intent
