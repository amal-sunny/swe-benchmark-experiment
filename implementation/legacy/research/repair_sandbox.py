"""Context-managed native Docker environment, base+A restoration and cleanup.

No task-workspace policy, submission interception, patch capture or replay lives
here. The caller must run the guarded runtime_imports before entering this helper.
"""
from __future__ import annotations

import base64
from copy import deepcopy
import json
import re
import shlex
import subprocess

from .common import digest, require


# Fixed setup only. Patch/base/path are encoded argv data, never shell or Python
# source. No archived files are mounted or written into the task workspace.
_RESTORE = """
import base64, hashlib, json, subprocess, sys
root, base, encoded = sys.argv[1:]
patch = base64.b64decode(encoded, validate=True)
git = ['git', '-C', root]
def run(args, **kwargs):
    return subprocess.run(git + args, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, **kwargs).stdout
assert not run(['status', '--porcelain', '--untracked-files=all']).strip(), 'dirty image'
run(['checkout', '--detach', base])
assert run(['rev-parse', 'HEAD']).decode().strip() == base, 'base mismatch'
assert not run(['status', '--porcelain', '--untracked-files=all']).strip(), 'dirty base'
if patch:
    run(['apply', '--binary', '-'], input=patch)
print('REPAIR_SETUP_V1 ' + json.dumps({'base_commit': base,
    'A_sha256': hashlib.sha256(patch).hexdigest(), 'clean_base': True,
    'A_applied': True}, sort_keys=True, separators=(',', ':')))
"""


def load_native_environment():
    """Lazy: Mini's no-dotenv runtime guard must already have run in the caller."""
    from minisweagent.environments.docker import DockerEnvironment
    return DockerEnvironment


class RepairSandbox:
    """Own one ordinary native environment; synchronously remove it on exit.

    Pass ``environment`` itself to the agent. All native execution, permissions,
    default timeouts and COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT handling are intact.
    Only the archived image reference is replaced by its verified local image ID.
    """

    def __init__(self, image, base, patch, environment_config):
        require(isinstance(image, str) and re.fullmatch(r'sha256:[0-9a-f]{64}', image),
                'repair requires a pinned local image ID')
        require(isinstance(base, str) and re.fullmatch(r'[0-9a-f]{40}', base), 'invalid base')
        require(isinstance(patch, bytes) and isinstance(environment_config, dict), 'invalid restore inputs')
        self.config = deepcopy(environment_config)
        self.config['image'] = image
        # Do not let an archived explicit pull policy turn setup into provisioning.
        args = self.config.get('run_args', ['--rm'])
        require(isinstance(args, list) and all(isinstance(arg, str) for arg in args)
                and not any(arg == '--pull' or (arg.startswith('--pull=') and arg != '--pull=never')
                            for arg in args), 'archive must use native local-image startup')
        self.base, self.patch = base, patch
        self.environment = None
        self.checks = []

    def __enter__(self):
        try:
            executable = self.config.get('executable', 'docker')
            # A missing image is a setup failure, not permission to pull/download.
            inspected = subprocess.run([executable, 'image', 'inspect', self.config['image'],
                                        '--format', '{{.Id}}'], capture_output=True,
                                       text=True, timeout=self.config.get('pull_timeout', 120))
            local = inspected.returncode == 0 and inspected.stdout.strip() == self.config['image']
            self.checks.append({'kind': 'local_image', 'image_id': self.config['image'], 'succeeded': local})
            require(local, 'pinned image is not local')
            self.environment = load_native_environment()(**deepcopy(self.config))
            self.restore()
            return self
        except BaseException:
            self.cleanup()
            raise

    def restore(self):
        env = self.environment
        payload = base64.b64encode(self.patch).decode('ascii')
        root = self.config.get('cwd', '/')
        command = shlex.join(['python', '-I', '-S', '-c', _RESTORE, root, self.base, payload])
        expected = {'base_commit': self.base, 'A_sha256': digest(self.patch),
                    'clean_base': True, 'A_applied': True}
        # Native execute checks stdout for submission. Fixed setup emits only this
        # known status/hash record, never Git/patch stdout or the native sentinel.
        outcome = env.execute({'command': command}, cwd='/')
        succeeded = (outcome.get('returncode') == 0 and not outcome.get('exception_info')
                     and outcome.get('output', '').strip() ==
                     'REPAIR_SETUP_V1 ' + json.dumps(expected, sort_keys=True, separators=(',', ':')))
        self.checks.append({'kind': 'restore_A', **expected, 'succeeded': succeeded})
        require(succeeded, 'native base+A restoration failed')

    def cleanup(self):
        env = self.environment
        container_id = getattr(env, 'container_id', None)
        if container_id is None:
            return
        succeeded = False
        try:
            removed = subprocess.run([env.config.executable, 'rm', '-f', container_id],
                                     capture_output=True, text=True, timeout=60)
            succeeded = removed.returncode == 0
            if succeeded:
                # Disable native __del__'s asynchronous cleanup once removal is done.
                env.container_id = None
        finally:
            self.checks.append({'kind': 'cleanup', 'succeeded': succeeded,
                                'synchronous': True})
        require(succeeded, 'native container removal failed')

    def __exit__(self, *_):
        self.cleanup()
        return False
