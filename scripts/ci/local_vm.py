"""Local VM receipts are validation-only and never authorize production promotion."""
import os
import re


def validate_context(document, env=None):
    env = os.environ if env is None else env
    event = env.get('GITHUB_EVENT_NAME')
    ref = env.get('GITHUB_REF')
    canary_ref = 'refs/heads/qualification/bluebuild-cli-canary'
    canary_workflow = 'closure-labs/finite/.github/workflows/bluebuild-cli-canary.yml@' + canary_ref
    cli_canary = (event == 'push' and ref == canary_ref and document.get('profile') == 'finite'
                  and env.get('GITHUB_WORKFLOW_REF') == canary_workflow)
    if (env.get('GITHUB_ACTIONS') != 'true' or env.get('GITHUB_REPOSITORY') != 'closure-labs/finite'
            or not (event in ('pull_request', 'merge_group') or cli_canary)
            or ref == 'refs/heads/main'
            or env.get('FINITE_LOCAL_VM_VALIDATION') != 'true'):
        raise ValueError('Local VM validation requires an isolated premerge or BlueBuild canary runner')
    if (document.get('localValidation') is not True
            or document.get('profile') not in ('finite', 'finite-dev')
            or document.get('sourceRevision') != env.get('GITHUB_SHA')
            or not re.fullmatch('[0-9a-f]{40}', document.get('sourceRevision', ''))
            or not re.fullmatch(r'local-image@sha256:[0-9a-f]{64}', document.get('image', ''))
            or not re.fullmatch(r'localhost/finite-validation:[a-z0-9-]+', document.get('installationTag', ''))):
        raise ValueError('Invalid local VM identity')
    return document
