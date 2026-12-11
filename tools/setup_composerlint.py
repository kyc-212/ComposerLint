#!/usr/bin/env python3
"""Consent-first macOS ARM64 setup using official prebuilt wheels. Standard library only.

No application or client settings are edited. All mutable installer state lives
under an exclusively owned prefix; the printed MCP command selects it.
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

if sys.platform != 'win32':
    import fcntl

ROOT = Path(__file__).resolve().parents[1]
OFFICIAL_WHEEL = 'verovio-6.3.0-cp310-abi3-macosx_13_0_arm64.whl'
OFFICIAL_HASH = 'c842f5d21d31c3d47e835e07565a9b8623b78feef527affe149ceadd9ecaa55a'
OFFICIAL_URL = ('https://files.pythonhosted.org/packages/6b/0b/'
                '42e560df4051b8c05407162ba117eb14b44f011e84818acc4c2065161d87/' + OFFICIAL_WHEEL)
EVENT = None


def status(stage, message):
    if EVENT:
        EVENT('progress', stage=stage, message=message)
    else:
        print(message, flush=True)


class SetupError(Exception):
    pass


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def checked(path, expected):
    if Path(path).is_symlink() or not Path(path).is_file() or digest(path) != expected:
        raise SetupError(f'Integrity check failed: {path}. Preserve it for inspection; do not re-pin automatically.')


def safe_path(path):
    """Reject symlinked writable destinations, including existing ancestors."""
    path = Path(os.path.abspath(path))
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise SetupError(f'Symlinked setup destination refused: {parent}')
    return path


def private_dir(path):
    safe_path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise SetupError(f'Setup directory must be owned by you and private (mode 700): {path}')


def write_json(path, value):
    safe_path(path)
    fd, temporary = tempfile.mkstemp(prefix='.setup-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def clean_env():
    # Prevent implicit Python downloads, alternate indexes, compiler injection,
    # credentials in logs, or request/client settings from interfering with setup.
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ('UV_', 'PIP_', 'PYTHON', 'COMPOSERLINT_', 'CMAKE_', 'SKBUILD_', 'DYLD_'))
        and k not in {'VIRTUAL_ENV', 'CONDA_PREFIX', 'CC', 'CXX', 'CFLAGS',
                     'CXXFLAGS', 'CPPFLAGS', 'LDFLAGS', 'ARCHFLAGS', 'SDKROOT',
                     'MACOSX_DEPLOYMENT_TARGET', 'VEROVIO_BUILD_VERSION'}}
    env.update(PYTHONDONTWRITEBYTECODE='1', UV_PYTHON_DOWNLOADS='never')
    return env


def run(command, *, env=None, log=None, capture=False, timeout=1800):
    command = [str(item) for item in command]
    if log:
        log.write('\n$ ' + shlex.join(command) + '\n')
        log.flush()
    try:
        process = subprocess.Popen(command, cwd=ROOT, env=env or clean_env(),
                                   stdin=subprocess.DEVNULL, text=True, start_new_session=True,
                                   stdout=subprocess.PIPE if capture else log,
                                   stderr=subprocess.PIPE if capture else subprocess.STDOUT)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SetupError(f'Could not complete {command[0]}: {exc}') from exc
    if process.returncode:
        detail = (stderr or '')[-1500:] if capture else 'See setup.log for diagnostics.'
        raise SetupError(f'Command failed ({process.returncode}): {shlex.join(command)}\n{detail}')
    return stdout if capture else None


def preflight(full):
    errors = []
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        errors.append('Run setup as your normal user, without sudo.')
    if sys.version_info[:2] != (3, 12) or platform.python_implementation() != 'CPython':
        raise SetupError('Use CPython 3.12 (COMPOSERLINT_SETUP_PYTHON selects its executable).')
    if sys.platform != 'darwin' or platform.machine() != 'arm64':
        errors.append('Only native macOS Apple Silicon is supported; Intel/Rosetta, Linux and Windows are unverified.')
    uv = shutil.which('uv')
    if not uv:
        errors.append('Install uv yourself following https://docs.astral.sh/uv/getting-started/installation/.')
    else:
        print('uv:', run([uv, '--version'], capture=True, timeout=15).strip())
    print('Platform:', platform.platform(), '| Python:', platform.python_version(), sys.executable)
    for name in ('uv.lock', 'pyproject.toml', 'requirements-viewer.txt',
                 'tests/test_xml_tie_order.py', 'tests/test_renderer_packaging_equivalence.py',
                 'tests/fixtures/basic.musicxml', 'tools/installation_smoke.py',
                 'tools/connect_client.py'):
        if not (ROOT / name).is_file():
            errors.append(f'Incomplete source distribution: missing {name}')
    for name in ('composer-import', 'composer-review', 'composer-edit'):
        if not (ROOT / 'skills' / name / 'SKILL.md').is_file():
            errors.append(f'Missing authoritative Skill: {name}')
    if errors:
        raise SetupError('\n'.join(dict.fromkeys(errors)))
    return uv


def recipe(full):
    paths = [ROOT / name for name in ('pyproject.toml', 'uv.lock', 'requirements-viewer.txt', 'install.sh')]
    for directory in ('src', 'tools', 'skills', 'tests'):
        paths.extend(p for p in (ROOT / directory).rglob('*') if p.is_file()
                     and '__pycache__' not in p.parts and p.suffix != '.pyc')
    identity = {'full': full, 'python': str(Path(sys.executable).resolve()),
                'python_hash': digest(Path(sys.executable).resolve()),
                'platform': platform.platform(),
                'files': {str(p.relative_to(ROOT)): digest(p) for p in sorted(paths)}}
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


class OfficialRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme != 'https' or parsed.hostname != 'files.pythonhosted.org':
            raise SetupError('Unexpected upstream download redirect refused.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_artifact(prefix, name, url, expected, offline):
    target = prefix / name
    if target.exists() or target.is_symlink():
        checked(target, expected)
        return target
    if offline:
        raise SetupError(f'Offline artifact missing: {target}. Supply the exact reviewed material, then retry.')
    partial = prefix / (name + '.download')
    safe_path(partial)
    try:
        opener = urllib.request.build_opener(OfficialRedirects)
        with opener.open(url, timeout=60) as response, partial.open('xb') as output:
            total = 0
            while block := response.read(1024 * 1024):
                total += len(block)
                if total > 16 * 1024 * 1024:
                    raise SetupError('Artifact download exceeded its size limit.')
                output.write(block)
        checked(partial, expected)
        os.replace(partial, target)
    finally:
        if partial.exists():
            partial.unlink()
    print('Verified upstream artifact stored at:', target)
    return target


class Installer:
    def __init__(self, prefix, uv, offline, identity):
        self.prefix, self.uv, self.offline, self.identity = prefix, uv, offline, identity
        self.env = clean_env()
        self.env['UV_CACHE_DIR'] = str(prefix / 'uv-cache')
        self.log = None

    def uv_run(self, *args, env=None):
        command = [self.uv, '--no-config', '--no-progress', '--no-python-downloads']
        if self.offline:
            command.append('--offline')
        return run(command + list(args), env=env or self.env, log=self.log)

    def environment(self, name):
        destination = self.prefix / name
        if not destination.exists():
            self.uv_run('venv', '--python', sys.executable, destination)
        if destination.is_symlink() or not (destination / 'pyvenv.cfg').is_file():
            raise SetupError(f'Invalid managed environment: {destination}; use a fresh --prefix.')
        return destination / 'bin/python'

    def core(self):
        status('dependencies', 'Installing/checking locked ComposerLint dependencies…')
        python = self.environment('runtime')
        env = dict(self.env, UV_PROJECT_ENVIRONMENT=str(self.prefix / 'runtime'))
        # Inexact intentionally retains separately pinned official Verovio.
        # Hatchling is supplied from uv.lock, avoiding unlocked isolated-build deps.
        self.uv_run('sync', '--locked', '--inexact', '--no-install-project', '--no-build', env=env)
        self.uv_run('sync', '--locked', '--inexact', '--no-editable', '--no-build-isolation', env=env)
        return python

    def renderer(self, python):
        status('official_renderer', 'Verifying/installing official PyPI Verovio 6.3.0 wheel…')
        official = self.prefix / 'official'
        private_dir(official)
        download_artifact(official, OFFICIAL_WHEEL, OFFICIAL_URL, OFFICIAL_HASH, self.offline)
        self.uv_run('pip', 'install', '--python', python, '--require-hashes', '--only-binary', ':all:',
                    '--no-index', '--find-links', official, '-r', ROOT / 'requirements-viewer.txt')
        return None

    def smoke(self, python, full):
        status('verification', 'Checking analysis, MCP discovery and renderer behavior…')
        run([python, '-I', '-B', ROOT / 'tools/installation_smoke.py'], env=self.env, log=self.log, timeout=180)
        if full:
            run([python, '-I', '-B', '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
                 ROOT / 'tests/test_xml_tie_order.py',
                 ROOT / 'tests/test_renderer_packaging_equivalence.py'],
                env=self.env, log=self.log, timeout=180)

    def install(self, full):
        self.log = (self.prefix / 'setup.log').open('a')
        try:
            python = self.core()
            if full:
                self.renderer(python)
            self.smoke(python, full)
            write_json(self.prefix / 'complete.json', dict(recipe=self.identity, full=full))
            connection_instructions(python, full)
        finally:
            self.log.close()


def connection_instructions(python, full):
    print('\nSetup passed. Connect ComposerLint to your AI client:')
    print('\nOptional one-command setup (shows exact diff, creates backup, asks for approval):')
    print('  Supported --client values: codex, claude-desktop, gemini-cli, cursor, kimi-code, workbuddy')
    print('  Example: ', shlex.join([str(python), '-I', '-B', str(ROOT / 'tools/connect_client.py'),
                                    '--client', 'codex', '--python', str(python), '--source', str(ROOT)]))
    print('  (Add --dry-run to preview without writing.)')
    print('\nOr configure a local stdio MCP server manually (works for DeepSeek-powered and any standard MCP app):')
    print('Command:', python)
    print('Arguments: -B -m composerlint.server')
    if full:
        print('Full notation/editing setup installed (official Verovio 6.3.0 in runtime environment).')
    else:
        print('Text-analysis-only setup; notation/editing renderer was not installed.')
    print('Keep your existing configuration/data/export overrides if you use them.')
    print('Restart or reconnect your MCP client and start a fresh session (open this source folder for project-local Skill discovery).')
    print('Verify version 0.2.0 and the actual 18-tool inventory after connection.')
    print('Skills: skills/composer-import, skills/composer-review, skills/composer-edit.')
    print('Project discovery links under .agents/skills must target ../../skills/<name>.')
    print('If extraction omitted links, recreate only those three missing links manually; see docs/INSTALL.md.')
    print('No AI client settings are changed without your approval.')


def describe_plan(mode, offline, prefix):
    print('\nPlan:', 'FULL viewer/editing setup' if mode == 'full' else 'TEXT ANALYSIS ONLY')
    print('Destination (private environment, cached wheel, logs):', prefix)
    print('Install unchanged uv.lock dependencies, including locked pytest/Hatchling for verification/building.')
    print('Exact package versions/download hashes are listed in uv.lock (no dependency upgrades).')
    print('Package source: https://pypi.org/simple and hash-pinned files.pythonhosted.org artifacts.')
    if mode == 'full':
        print('Install official prebuilt Verovio 6.3.0 wheel into the single runtime environment (requirements-viewer.txt hash).')
        print('Official wheel:', OFFICIAL_URL)
        print('Verify deferred cross-voice ties, warning refusal and source mapping with xml_tie_order + official Verovio.')
        print('No Apple Command Line Tools, C++ compilation, separate renderer venv or renderer manifest needed.')
    print('No Python/uv installation, administrator access, client-setting edits, or export operations.')
    print('Network:', 'FORBIDDEN; missing cached materials fail.' if offline else 'approved missing artifacts may be downloaded.')


def consent(mode, offline, prefix):
    describe_plan(mode, offline, prefix)
    return input('Approve these installations/configuration changes? [y/N] ').strip().lower() in {'y', 'yes'}


def protocol_main(mode, offline, base):
    """JSON-lines v1. No writes/downloads before a matching approval on stdin.

    Installer consent only. This endpoint has no MusicXML approval/export powers.
    """
    global EVENT
    output = sys.stdout
    def emit(kind, **fields):
        output.write(json.dumps(dict(protocol=1, type=kind, **fields)) + '\n')
        output.flush()
    previous_event = EVENT
    EVENT = emit
    def interrupted(signum, frame):
        raise KeyboardInterrupt()
    prior_signal = signal.signal(signal.SIGTERM, interrupted)
    try:
        with contextlib.redirect_stdout(sys.stderr):
            uv = preflight(mode == 'full')
            identity = recipe(mode == 'full')
            if not base.is_absolute() or '..' in base.parts or not base.parent.is_dir():
                raise SetupError('Installation base must have an existing absolute parent.')
            base = safe_path(base)
            prefix = base / identity[:16]
            with contextlib.redirect_stdout(io.StringIO()) as text:
                describe_plan(mode, offline, prefix)
            plan = dict(plan_id=identity, mode=mode, prefix=str(prefix), description=text.getvalue())
            emit('plan', **plan)
            line = sys.stdin.readline(8193)
            if len(line) > 8192:
                raise SetupError('Oversized consent message.')
            answer = json.loads(line) if line.strip() else {}
            if answer.get('action') == 'cancel' or not answer:
                emit('cancelled', message='Cancelled before installation; no changes made.')
                return 0
            if answer != dict(action='approve', plan_id=identity):
                raise SetupError('Consent does not match the reviewed installation plan.')
            if recipe(mode == 'full') != identity:
                raise SetupError('Installation recipe changed after review; review a fresh plan.')
            os.umask(0o077)
            private_dir(base)
            with owned_prefix(prefix, identity):
                Installer(prefix, uv, offline, identity).install(mode == 'full')
            emit('complete', python=str(prefix / 'runtime/bin/python'),
                 manifest=None,
                 source=str(ROOT), arguments=['-B', '-m', 'composerlint.server'],
                 log=str(prefix / 'setup.log'))
        return 0
    except KeyboardInterrupt:
        emit('cancelled', message='Setup cancelled. No successful installation is claimed; retry to revalidate retained work.')
        return 130
    except (SetupError, OSError, ValueError, KeyError) as exc:
        emit('error', message=str(exc), fallback='docs/INSTALL.md')
        return 1
    finally:
        EVENT = previous_event
        signal.signal(signal.SIGTERM, prior_signal)


@contextlib.contextmanager
def owned_prefix(prefix, identity):
    safe_path(prefix)
    owner = prefix / 'owner.json'
    if prefix.exists():
        if not owner.is_file() or owner.is_symlink() or json.loads(owner.read_text()) != {'recipe': identity}:
            raise SetupError('Existing destination is unrelated or belongs to a different recipe; choose a fresh --prefix.')
    private_dir(prefix)
    fd = os.open(prefix / 'setup.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SetupError('Another setup is using this destination; wait for it to finish.') from exc
        if not owner.exists():
            write_json(owner, {'recipe': identity})
        yield
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['full', 'text'], help='otherwise ask interactively')
    parser.add_argument('--check', action='store_true', help='read-only readiness/integrity inspection; no network')
    parser.add_argument('--offline', action='store_true', help='strictly prohibit network acquisition')
    parser.add_argument('--prefix', type=Path, help='new private absolute setup directory (existing parent required)')
    parser.add_argument('--json', action='store_true', help='JSON-lines v1 frontend; waits for plan-bound consent on stdin')
    parser.add_argument('--installation-base', type=Path, help='frontend-owned parent for stable recipe environments')
    args = parser.parse_args(argv)
    if args.json:
        if not args.mode or not args.installation_base or args.prefix or args.check:
            parser.error('--json requires --mode and --installation-base, without --prefix/--check')
        return protocol_main(args.mode, args.offline, args.installation_base)
    mode = args.mode
    if mode is None and not args.check:
        choice = input('ComposerLint: [1] Full installation [2] Text analysis only [3] Cancel: ').strip()
        mode = {'1': 'full', '2': 'text'}.get(choice)
        if mode is None:
            print('Cancelled; no changes made.')
            return 0
    mode = mode or 'full'
    prefix = None
    try:
        uv = preflight(mode == 'full')
        identity = recipe(mode == 'full')
        base = ROOT / '.composerlint-setup'
        prefix = args.prefix or base / identity[:16]
        if not prefix.is_absolute() or '..' in prefix.parts:
            raise SetupError('--prefix must be absolute without parent traversal.')
        safe_path(prefix)
        if args.check:
            complete = prefix / 'complete.json'
            if not complete.is_file() or complete.is_symlink() or json.loads(complete.read_text()) != dict(recipe=identity, full=mode == 'full'):
                raise SetupError('No completed matching installation here. Run setup (or select its --mode/--prefix).')
            python = prefix / 'runtime/bin/python'
            run([python, '-I', '-B', '-c', 'from importlib.metadata import version; '
                 'assert version("composerlint")=="0.2.0"; '
                 + ('assert version("verovio")=="6.3.0"' if mode == 'full' else 'print("Core package present")')], capture=True)
            print('Read-only check passed:', prefix)
            return 0
        if not consent(mode, args.offline, prefix):
            print('Cancelled; no changes made.')
            return 0
        os.umask(0o077)
        if args.prefix:
            if not prefix.parent.is_dir():
                raise SetupError('The --prefix parent must already exist.')
        else:
            private_dir(base)
        with owned_prefix(prefix, identity):
            Installer(prefix, uv, args.offline, identity).install(mode == 'full')
        return 0
    except (SetupError, OSError, ValueError, KeyError) as exc:
        print(f'\nSetup stopped: {exc}', file=sys.stderr)
        if prefix:
            print(f'Log (if installation started): {prefix / "setup.log"}', file=sys.stderr)
        print('Retry the same command after resolving the problem. Existing exports/settings are preserved.\n'
              'Manual fallback: docs/INSTALL.md.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (EOFError, KeyboardInterrupt):
        print('\nCancelled/interrupted. Retry the same command; no success is claimed.', file=sys.stderr)
        sys.exit(130)
