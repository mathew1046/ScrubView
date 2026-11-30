#!/usr/bin/env python3
"""Host-side CI-gated deployment. Run from systemd, never from untrusted PRs."""
import datetime
import fcntl
import json
import os
from pathlib import Path
import subprocess
import urllib.request

REPO = Path('/home/ubuntu/scrubview')
STATE = Path('/home/ubuntu/.local/state/scrubview-deploy')
BACKUPS = Path('/home/ubuntu/scrubview-backups')
ORIGIN = 'https://scrubview.mathewjoseph.xyz'

def run(*args, capture=False):
    result = subprocess.run(args, cwd=REPO, check=True, text=True,
                            stdout=subprocess.PIPE if capture else None, umask=0o022)
    return result.stdout.strip() if capture else ''

def get(path):
    with urllib.request.urlopen(ORIGIN + path, timeout=30) as response:
        return response.read()

def main():
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = (STATE / 'lock').open('w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print('Deployment already running', flush=True)
        return
    run('git', 'fetch', 'origin', 'main')
    sha = run('git', 'rev-parse', 'origin/main', capture=True)
    marker = STATE / 'deployed-sha'
    if marker.exists() and marker.read_text().strip() == sha:
        print('Already deployed: ' + sha, flush=True)
        return
    runs = json.loads(run('gh', 'api', 'repos/mathew1046/ScrubView/actions/workflows/ci.yml/runs?branch=main&event=push&per_page=30', capture=True))['workflow_runs']
    latest = next((r for r in runs if r['head_sha'] == sha), None)
    if not latest or latest['status'] != 'completed' or latest['conclusion'] != 'success':
        print('Waiting for successful push CI on ' + sha, flush=True)
        return
    if run('git', 'branch', '--show-current', capture=True) != 'main':
        raise RuntimeError('Deployment checkout must stay on main')
    if run('git', 'status', '--porcelain', '--untracked-files=no', capture=True):
        raise RuntimeError('Refusing to overwrite tracked local changes')
    if os.statvfs(REPO).f_bavail * os.statvfs(REPO).f_frsize < 3 * 1024**3:
        raise RuntimeError('Less than 3 GiB free; refusing build')
    BACKUPS.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup = BACKUPS / (stamp + '.dump')
    with backup.open('xb') as output:
        os.chmod(backup, 0o600)
        subprocess.run(['docker', 'compose', 'exec', '-T', 'db', 'pg_dump', '-U', 'scrubview', '-d', 'scrubview', '-Fc'], cwd=REPO, stdout=output, check=True)
    if backup.stat().st_size == 0:
        raise RuntimeError('Empty database backup')
    # Reject local-ahead/diverged branches, including an unapproved local commit.
    run('git', 'merge-base', '--is-ancestor', 'HEAD', sha)
    run('git', 'merge', '--ff-only', sha)
    assert run('git', 'rev-parse', 'HEAD', capture=True) == sha
    run('docker', 'compose', 'config', '--quiet')
    # Ignored build input; embedded into the served artifact for independent verification.
    exclude = REPO / '.git/info/exclude'
    if '/web/public/deployment.json' not in exclude.read_text():
        with exclude.open('a') as output:
            output.write('\n/web/public/deployment.json\n')
    version = {'sha': sha, 'built_at': stamp, 'ci_run': latest['html_url']}
    (REPO / 'web/public/deployment.json').write_text(json.dumps(version) + '\n')
    # Build before replacing any running containers. Never delete persistent volumes.
    run('docker', 'compose', 'build')
    # Recheck the remote tip immediately before changing running services.
    run('git', 'fetch', 'origin', 'main')
    if run('git', 'rev-parse', 'origin/main', capture=True) != sha:
        print('Candidate superseded; keeping running services unchanged', flush=True)
        return
    assert run('git', 'rev-parse', 'HEAD', capture=True) == sha
    import shutil
    releases = Path('/home/ubuntu/scrubview-releases')
    releases.mkdir(exist_ok=True, mode=0o755)
    cases = releases / sha / 'cases'
    if not cases.exists():
        staging = releases / (sha + '.staging')
        if staging.exists():
            shutil.rmtree(staging)
        shutil.copytree(REPO / 'web/public/cases', staging / 'cases')
        staging.rename(cases.parent)
    # Compose merges volume mounts by container target; this overrides only case data.
    override = REPO / 'compose.override.yaml'
    if '/compose.override.yaml' not in exclude.read_text():
        with exclude.open('a') as output:
            output.write('\n/compose.override.yaml\n')
    mounts = {service: {'volumes': [{'type': 'bind', 'source': str(cases), 'target': '/srv/cases', 'read_only': True}]} for service in ('api', 'web')}
    temporary_override = REPO / 'compose.override.yaml.tmp'
    temporary_override.write_text(json.dumps({'services': mounts}) + '\n')
    temporary_override.replace(override)
    run('docker', 'compose', 'config', '--quiet')
    run('docker', 'compose', 'up', '-d', '--no-build', '--wait', '--wait-timeout', '180')
    assert b'<div id="root">' in get('/'), 'Public frontend missing'
    actual = json.loads(get('/deployment.json'))
    assert actual['sha'] == sha, 'Public artifact SHA mismatch'
    for case in ('kidney', 'liver', 'chest', 'demo-001'):
        assert json.loads(get('/cases/' + case + '/manifest.json'))['case_id'] == case
    # Read-only API check, no session creation or paid provider use.
    import urllib.error
    try:
        get('/api/session')
        raise RuntimeError('Expected cookie-free API session to return 404')
    except urllib.error.HTTPError as error:
        assert error.code == 404
        assert json.load(error)['detail'] == 'Start a demo session first.'
    temporary = STATE / 'deployed-sha.tmp'
    temporary.write_text(sha + '\n')
    temporary.replace(marker)
    # Retain at most 10 backups made by this controller, plus any manual backups.
    backups = sorted(BACKUPS.glob('????????T??????Z.dump'))
    for old in backups[:-10]:
        old.unlink()
    print('DEPLOYED AND VERIFIED ' + sha + ' ' + ORIGIN, flush=True)

if __name__ == '__main__':
    main()
