#!/usr/bin/env python3
"""Skip unready release work before tool installation or product downloads."""
import argparse
import json
import os

from github_api import get_metadata
from release_readiness import PREFIX, REPOSITORY, eligible_build, read_build_run, release_status, root_version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-selection', action='store_true')
    parser.add_argument('--build-run')
    args = parser.parse_args()
    status = release_status(root_version(), bot=os.environ.get('FINITE_REVIEW_BOT_LOGIN'))
    ready = status['state'] == 'unprepared'
    if ready and args.build_run:
        run = read_build_run(args.build_run)
        producer_id, attempt = run['id'], run['run_attempt']
        job_pages = get_metadata(PREFIX + f'/actions/runs/{producer_id}/attempts/{attempt}/jobs?per_page=100',
                                 collection='jobs')
        artifact_pages = get_metadata(PREFIX + f'/actions/runs/{producer_id}/artifacts?per_page=100',
                                      collection='artifacts')
        jobs = [job for page in job_pages for job in page['jobs']]
        artifacts = [item for page in artifact_pages for item in page['artifacts']]
        active_run = None
        if (os.environ.get('GITHUB_WORKFLOW_REF') == REPOSITORY + '/.github/workflows/build.yml@refs/heads/main'
                and os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('GITHUB_REPOSITORY') == REPOSITORY
                and os.environ.get('GITHUB_JOB') == 'prepare-release' and os.environ.get('GITHUB_REF') == 'refs/heads/main'
                and str(producer_id) == os.environ.get('GITHUB_RUN_ID') and run['status'] == 'in_progress'):
            active_run = (str(producer_id), os.environ['GITHUB_RUN_ATTEMPT'])
        if not eligible_build(run, jobs, artifacts, os.environ['GITHUB_SHA'], active_run=active_run):
            raise ValueError('Release needs both successful same-revision qualifications and preserved ISOs')
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        print('ready=' + str(ready).lower(), file=output)
        if ready and args.build_run:
            print(f'producer={producer_id}/{attempt}', file=output)
        if args.build_selection and ready:
            print('checks=true\nnix=false\nprofiles=["finite","finite-dev"]', file=output)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        summary.write('### Release readiness\n\n' + status['reason'] + '\n')
    print(json.dumps(status))
    if not args.build_selection and status['state'] == 'recovery':
        raise ValueError(status['reason'])


if __name__ == '__main__':
    main()
