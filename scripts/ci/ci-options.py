#!/usr/bin/env python3
"""Inspect public CI options or resolve a local image preservation request."""
import argparse
import json
import os

OPTIONS = ('FINITE_CACHIX_WRITER', 'FINITE_REUSE_INVENTORY', 'FINITE_GRYPE_DB_CACHE')
ISO_CHANNELS_OPTION = 'FINITE_QUALIFIED_ISO_CHANNELS'
SOURCE_PROOF_OPTION = 'FINITE_SOURCE_PROOF_REUSE'
CHANNEL_PROFILES = {'finite': 'finite', 'finite-dev': 'finite-dev'}


def iso_channels(value):
    """Normalize the local preservation allowlist."""
    value = value or 'finite'
    if value == 'all':
        return tuple(sorted(CHANNEL_PROFILES))
    channels = tuple(item.strip() for item in value.split(','))
    if (not channels or len(channels) != len(set(channels))
            or any(channel not in CHANNEL_PROFILES for channel in channels)):
        raise ValueError('Expected supported channels or all for ' + ISO_CHANNELS_OPTION)
    return tuple(sorted(channels))


def flag(env, key):
    value = env.get(key) or 'false'
    if value not in ('true', 'false'):
        raise ValueError('Expected true or false for ' + key)
    return value


def options(env):
    result = {key: flag(env, key) for key in OPTIONS}
    mode = env.get(SOURCE_PROOF_OPTION) or 'off'
    if mode not in ('off', 'shadow', 'enabled'):
        raise ValueError('Expected off, shadow or enabled for ' + SOURCE_PROOF_OPTION)
    result[SOURCE_PROOF_OPTION] = mode
    return result


def iso_preservation_enabled(channel_or_profile, environ=None):
    if not isinstance(channel_or_profile, str):
        raise ValueError('ISO preservation requires one supported channel or profile')
    profiles = {profile: channel for channel, profile in CHANNEL_PROFILES.items()}
    channel = profiles.get(channel_or_profile, channel_or_profile)
    if channel not in CHANNEL_PROFILES:
        raise ValueError('ISO preservation requires one supported channel or profile')
    env = os.environ if environ is None else environ
    channels = iso_channels(env.get(ISO_CHANNELS_OPTION))
    return flag(env, 'FINITE_QUALIFIED_ISO_PRESERVATION') == 'true' and channel in channels


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--iso-preservation', metavar='CHANNEL_OR_PROFILE')
    args = parser.parse_args()
    if args.iso_preservation:
        print(str(iso_preservation_enabled(args.iso_preservation)).lower())
    else:
        print(json.dumps(options(os.environ), sort_keys=True))


if __name__ == '__main__':
    main()
