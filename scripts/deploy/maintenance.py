"""WeCom-only retention. Dry-run is the default; Python 3.6+."""
import argparse
import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path('/var/lib/wecom-deploy')
HOME = Path(__file__).resolve().parent
PROJECTS = {'test': '/www/wwwroot/wecom-ops-console', 'production': '/home/xr/wecom-ops-console'}
SERVICE = 'wecom-ops-console'
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
SHA = re.compile(r'[0-9a-f]{40}')
ARCHIVE = re.compile(r'([0-9a-f]{40})-[0-9a-f]{32}')
MARKER = '.wecom-maintenance-owned'
DAY = 86400


@contextlib.contextmanager
def locked(path, shared=False, blocking=False):
    import fcntl
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'r+') as file:
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(file, mode | (0 if blocking else fcntl.LOCK_NB))
        yield


def release_lock():
    return locked(ROOT/'maintenance.lock', shared=True, blocking=True)


def command(*args):
    return subprocess.check_output(args, stderr=subprocess.PIPE, universal_newlines=True).strip()


def state(env):
    data = json.loads((ROOT/env/'current.json').read_text())
    for key in ('image_id', 'previous_image_id'):
        if not DIGEST.fullmatch(data.get(key, '')):
            raise ValueError('Missing valid current/rollback image IDs')
    for key in ('commit', 'previous_commit'):
        if not SHA.fullmatch(data.get(key, '')):
            raise ValueError('Missing valid current/rollback commits')
    return data


def remember(env, data=None):
    data = data or state(env)
    directory = ROOT/env/'managed-images'
    directory.mkdir(mode=0o700, exist_ok=True)
    for key in ('image_id', 'previous_image_id'):
        (directory/data[key][7:]).touch(mode=0o600, exist_ok=True)


def owned_path(path, parent, kind):
    try:
        mode = path.lstat()
    except FileNotFoundError:
        return False
    check = stat.S_ISDIR if kind == 'dir' else stat.S_ISREG
    return mode.st_uid == 0 and check(mode.st_mode) and path.resolve().parent == parent.resolve()


def removable_image(info, image, protected, referenced):
    tags = set(info.get('RepoTags') or []) - {'<none>:<none>'}
    digests = set(info.get('RepoDigests') or []) - {'<none>@<none>'}
    return (info.get('Id') == image and image not in protected and
            image not in referenced and not tags and not digests)


def referenced_images():
    containers = command('docker', 'ps', '-aq', '--no-trunc').splitlines()
    if not containers:
        return set()
    return set(command('docker','inspect','--format','{{.Image}}',*containers).splitlines())


def inspect_image(image):
    try:
        return json.loads(command('docker','image','inspect',image))[0]
    except subprocess.CalledProcessError as exc:
        if 'No such image' in (exc.stderr or '') or 'No such object' in (exc.stderr or ''):
            return None
        raise


def active_legacy(project):
    # Also protect receivers started before the shared lock was installed.
    for line in command('ps','-eo','pid=,args=').splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or int(parts[0]) == os.getpid():
            continue
        args = parts[1]
        if args.startswith(('/usr/bin/python3 '+str(HOME/'receive.py')+' ',
                            'python3 '+str(HOME/'receive.py')+' ',
                            '/bin/bash '+str(project/'deploy.sh'),
                            'bash '+str(project/'deploy.sh'))):
            return True
    return False


def checked_state(env, project):
    data = state(env)
    live = command('docker','inspect','--format','{{.Image}} {{.State.Health.Status}}',SERVICE)
    if live != data['image_id']+' healthy':
        raise ValueError('Live application is unhealthy or differs from the deployment record')
    if command('git','-C',str(project),'rev-parse','HEAD') != data['commit']:
        raise ValueError('Git checkout differs from the deployment record')
    return data


def expired_archives(public, data, now):
    if not public.is_dir() or public.is_symlink():
        return []
    candidates = [p for p in public.iterdir() if ARCHIVE.fullmatch(p.name) and owned_path(p,public,'dir')]
    latest = set(sorted(candidates,key=lambda p:p.stat().st_mtime,reverse=True)[:2])
    keep_commits = {data['commit'], data['previous_commit']}
    return [p for p in candidates if p not in latest and ARCHIVE.fullmatch(p.name).group(1) not in keep_commits
            and now-p.stat().st_mtime > 8*DAY
            and all(item.name in {'release.tar','release.tar.part'} and owned_path(item,p,'file')
                    and now-item.stat().st_mtime > 8*DAY for item in p.iterdir())]


def report(action, target):
    print('{} {}'.format(action,target),flush=True)


def remove_path(path, kind, apply):
    report('REMOVE' if apply else 'WOULD_REMOVE',path)
    if apply:
        if kind == 'dir':
            if not shutil.rmtree.avoids_symlink_attacks:
                raise RuntimeError('Safe directory removal is unavailable')
            shutil.rmtree(str(path))
        else:
            path.unlink()


def clean(env, apply=False, images_only=False):
    project=Path(PROJECTS[env])
    try:
        with locked(ROOT/'maintenance.lock'), locked(project/'.pipeline-build.lock'), locked(project/'.pipeline-deploy.lock'):
            if active_legacy(project):
                report('SKIP','release receiver or legacy deploy active')
                return
            clean_locked(env, project, apply, images_only)
    except BlockingIOError:
        report('SKIP','release or maintenance lock busy')


def clean_locked(env, project, apply, images_only):
    data=checked_state(env,project)
    config=json.loads((HOME/'maintenance-config.json').read_text())[env]
    if apply: remember(env,data)
    ledger=ROOT/env/'managed-images'
    images=set(config['seed_images'])
    if ledger.is_dir():
        images.update('sha256:'+p.name for p in ledger.iterdir() if re.fullmatch(r'[0-9a-f]{64}',p.name))
    before=shutil.disk_usage('/').free
    stopped=config.get('failed_container')
    if stopped and not images_only:
        result=subprocess.run(['docker','container','inspect',stopped],stdout=subprocess.PIPE,stderr=subprocess.PIPE,universal_newlines=True)
        if result.returncode==0:
            item=json.loads(result.stdout)[0]
            if item['Id']==stopped and item['State']['Status']=='exited' and not item['Mounts'] and item['Config']['Cmd']==['/bin/sh','-c','npx vite build']:
                report('REMOVE_CONTAINER' if apply else 'WOULD_REMOVE_CONTAINER',stopped)
                if apply: command('docker','container','rm',stopped)
    for image in sorted(images):
        if not DIGEST.fullmatch(image): raise ValueError('Invalid managed image ID')
        current=checked_state(env,project)
        protected={current['image_id'],current['previous_image_id']}
        if image in protected: continue
        info=inspect_image(image)
        if info is None: continue
        if not removable_image(info,image,protected,referenced_images()):
            report('KEEP_TAGGED_OR_REFERENCED',image)
            continue
        report('REMOVE_IMAGE' if apply else 'WOULD_REMOVE_IMAGE',image)
        if apply:
            try: command('docker','image','rm','--no-prune',image)
            except subprocess.CalledProcessError:
                report('SKIP','Docker refused removal of '+image)
    if not images_only:
        now=time.time()
        for name in config['audited_tmp']:
            if not re.fullmatch(r'wecom-[A-Za-z0-9_.-]+',name): raise ValueError('Invalid audited temp name')
            path=Path('/tmp')/name
            kind='dir' if path.is_dir() else 'file'
            if owned_path(path,Path('/tmp'),kind) and now-path.stat().st_mtime>2*DAY:
                remove_path(path,kind,apply)
        parent=Path('/var/tmp')
        for path in parent.glob('wecom-release-*'):
            marker=path/MARKER
            if (re.fullmatch(r'wecom-release-[a-z0-9_]{8}',path.name) and owned_path(path,parent,'dir')
                and owned_path(marker,path,'file') and marker.read_text()==env
                and now-max(path.stat().st_mtime,marker.stat().st_mtime)>2*DAY):
                remove_path(path,'dir',apply)
        if env=='test':
            for path in expired_archives(project/'data/uploads/pipeline-releases',data,now):
                remove_path(path,'dir',apply)
        for path in (ROOT/env).glob('*.log'):
            if re.fullmatch(r'(?:build|deploy)-[0-9a-f]{40}\.log',path.name) and owned_path(path,ROOT/env,'file') and now-path.stat().st_mtime>30*DAY:
                remove_path(path,'file',apply)
    checked_state(env,project)
    report('ROOT_FREE_BEFORE_BYTES',before)
    report('ROOT_FREE_AFTER_BYTES',shutil.disk_usage('/').free)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('environment',choices=sorted(PROJECTS))
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    clean(args.environment,args.apply)
