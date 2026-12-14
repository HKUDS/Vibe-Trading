"""Execute explicitly configured legacy Python scripts inside a required sandbox."""

from __future__ import annotations

import json
from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from hashlib import sha256

from src.agent.tools import BaseTool
from src.config.accessor import get_env_config
from src.config.paths import get_runtime_root
from src.product.tool_policy import ToolPolicy
from src.tools.redaction import redact_text
from src.tools.sandbox import (
    SandboxSettings, build_landlock_spec, enumerate_protected_runtime_paths, sandbox_command,
)

from .handoffs import _bytes, _inside, _relative


@dataclass(frozen=True)
class _RoleSandbox(SandboxSettings):
    source_run: Path | None = None
    allow_worker: bool = False

    def profile_text(self, workspace: Path) -> str:
        profile = super().profile_text(workspace)
        hidden = json.dumps(str(self.source_run.resolve()))
        profile += f"(deny file-read* (subpath {hidden}))\n(deny file-write* (subpath {hidden}))\n"
        return profile if self.allow_worker else profile + "(deny process-fork)\n"

    def landlock_spec(self, workspace: Path) -> dict:
        hidden = {p.resolve() for p in enumerate_protected_runtime_paths(self.runtime_root)}
        hidden.add(self.source_run.resolve())
        return build_landlock_spec(hidden=hidden, writable=[workspace.resolve()], network=False,
                                   private_tmp=workspace.resolve() / '.tmp')

    def command_argv(self, command: str, workspace: Path):
        argv, profile = super().command_argv(command, workspace)
        if self.resolved_backend() == 'bwrap':
            at = argv.index('--chdir')
            argv[at:at] = ['--tmpfs', str(self.source_run.resolve())]
        return argv, profile


class LegacyPythonTool(BaseTool):
    """Preserve legacy Python-file calls through an isolated copy of authored files.

    Args:
        workspace: Role workspace holding authored scripts and explicit handoffs.
        policy: Host tool policy checked before every call.
        deadline: Parent role's absolute monotonic deadline.
        memory_limit_mb: Address-space ceiling where supported.
    """

    name = 'bash'
    description = 'Run a Python script file in an isolated copy of this role workspace, with no network.'
    is_readonly = False
    parameters = {
        'type': 'object', 'properties': {
            'command': {'type': 'string', 'description': 'python script.py followed by optional literal arguments.'},
        }, 'required': ['command'],
    }

    def __init__(self, workspace: Path, policy: ToolPolicy, deadline: float, memory_limit_mb: int):
        self.workspace = workspace.resolve()
        self.policy = policy
        self.deadline = deadline
        self.memory_limit_mb = memory_limit_mb

    def execute(self, **kwargs) -> str:
        """Run an allowed Python file and copy successful output bytes with hashes.

        Args:
            **kwargs: Legacy command and optional pinned run directory.

        Returns:
            Tool outcome, bounded logs, isolation controls and host-hashed artifacts.
        """
        try:
            if not self.policy.shell_tools_enabled:
                raise ValueError('Python script execution is disabled by the host shell policy')
            allowed, reason, arguments = self.policy('bash', kwargs)
            if not allowed:
                raise ValueError(reason)
            tokens = shlex.split(arguments.get('command', ''))
            if len(tokens) < 2 or tokens[0] not in {'python', 'python3', f'python{sys.version_info.major}.{sys.version_info.minor}'}:
                raise ValueError('Desk supports only python <relative-script.py> with literal arguments')
            script = str(_relative(tokens[1]))
            if not script.endswith('.py'):
                raise ValueError('Choose an authored Python script file')
            for token in tokens[2:]:
                if token in {';', '|', '&&', '||', '>', '>>', '<'} or '\x00' in token:
                    raise ValueError('Shell operators are not supported by Desk Python execution')
            maximum = get_env_config().swarm.swarm_handoff_max_file_bytes
            inputs = {}
            total = 0
            for path in self.workspace.rglob('*'):
                if not path.is_file() or path.is_symlink():
                    continue
                relative = str(path.relative_to(self.workspace))
                if any(part.startswith('.') for part in Path(relative).parts):
                    continue
                if relative.startswith('compute/'):
                    continue
                try:
                    _relative(relative)
                except ValueError:
                    continue
                raw = _bytes(_inside(self.workspace, relative, exists=True), maximum)
                total += len(raw)
                if total > maximum:
                    raise ValueError('Python input files exceed the role artifact budget')
                inputs[relative] = raw
            if script not in inputs:
                raise ValueError('The script must be an authored workspace file')
            timeout = self.deadline - monotonic()
            if timeout <= 0:
                raise ValueError('The role deadline has elapsed')
            with TemporaryDirectory(prefix='desk-python-') as directory:
                isolated = Path(directory).resolve()
                for name, raw in inputs.items():
                    target = _inside(isolated, name)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(raw)
                settings = _RoleSandbox(runtime_root=get_runtime_root(), enabled=True, network=False,
                                          swarm_mode='required', source_run=self.workspace.parent.parent).for_workspace(isolated)
                bootstrap = (
                    "import os,runpy,sys,resource\n"
                    f"resource.setrlimit(resource.RLIMIT_FSIZE,({maximum},{maximum}))\n"
                    + (f"resource.setrlimit(resource.RLIMIT_AS,({self.memory_limit_mb * 1024**2},)*2)\n"
                       if sys.platform != 'darwin' else '')
                    + "def _guard(event,args):\n"
                    " if event.startswith('socket.') or event in {'subprocess.Popen','os.system','os.fork','os.exec','os.posix_spawn'}:\n"
                    "  raise PermissionError('Desk script cannot open network connections or launch another process')\n"
                    "sys.addaudithook(_guard)\n"
                    "sys.argv=sys.argv[1:]\nsys.path.insert(0,os.getcwd())\nrunpy.run_path(sys.argv[0],run_name='__main__')\n"
                )
                argv, profile = sandbox_command('exec ' + shlex.join([sys.executable, '-I', '-B', '-c', bootstrap,
                                                                      script, *tokens[2:]]), isolated, settings)
                env = {'PATH': os.defpath, 'HOME': str(isolated), 'TMPDIR': str(isolated),
                       'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1', 'VECLIB_MAXIMUM_THREADS': '1'}
                try:
                    stdout = isolated / '.stdout'
                    stderr = isolated / '.stderr'
                    with stdout.open('wb') as out, stderr.open('wb') as err:
                        process = subprocess.Popen(argv, cwd=isolated, env=env, stdin=subprocess.DEVNULL,
                                                   stdout=out, stderr=err, start_new_session=True)
                        try:
                            code = process.wait(timeout=timeout)
                        except subprocess.TimeoutExpired:
                            try:
                                os.killpg(process.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                            process.wait()
                            raise ValueError('Desk Python script reached the role deadline') from None
                    artifacts = []
                    if code == 0:
                        total = 0
                        for path in sorted(isolated.rglob('*')):
                            if path.is_symlink() or not path.is_file():
                                continue
                            name = str(path.relative_to(isolated))
                            if any(part.startswith('.') for part in Path(name).parts):
                                continue
                            _relative(name)
                            raw = _bytes(path, maximum)
                            total += len(raw)
                            if total > maximum:
                                raise ValueError('Python outputs exceed the role artifact budget')
                            if inputs.get(name) == raw:
                                continue
                            target = _inside(self.workspace, name)
                            if target.exists() and target.read_bytes() != inputs.get(name):
                                raise ValueError('A workspace output changed while the script was running')
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_bytes(raw)
                            artifacts.append({'path': name, 'sha256': sha256(raw).hexdigest(), 'size': len(raw)})
                    return json.dumps({'status': 'ok' if code == 0 else 'error', 'exit_code': code,
                                       'stdout': redact_text(stdout.read_text(errors='replace')[:20000]),
                                       'stderr': redact_text(stderr.read_text(errors='replace')[:20000]),
                                       'artifacts': artifacts,
                                       'isolation': {'network': False, 'backend': settings.resolved_backend()}},
                                      ensure_ascii=False)
                finally:
                    if profile is not None:
                        profile.unlink(missing_ok=True)
        except (OSError, ValueError, RuntimeError) as exc:
            return json.dumps({'status': 'error', 'error': redact_text(str(exc))})
