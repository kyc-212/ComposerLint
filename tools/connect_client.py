#!/usr/bin/env python3
"""Consent-first MCP client connector for ComposerLint.

Supports Codex, Claude Desktop, Gemini CLI, Cursor, Kimi Code, and WorkBuddy.
Uses only the Python 3.12 standard library. Never modifies any client config
without showing the exact target path(s), backup path, and diff/actions and
receiving explicit user approval.
"""
import argparse
import copy
from dataclasses import dataclass
from datetime import datetime
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ('composer-import', 'composer-review', 'composer-edit')
SERVER_NAME = 'composerlint'
SERVER_ARGS = ['-B', '-m', 'composerlint.server']
SUPPORTED_CLIENTS = ('codex', 'claude-desktop', 'gemini-cli', 'cursor', 'kimi-code', 'workbuddy')
CLIENT_LABELS = {
    'codex': 'Codex',
    'claude-desktop': 'Claude Desktop',
    'gemini-cli': 'Gemini CLI',
    'cursor': 'Cursor',
    'kimi-code': 'Kimi Code',
    'workbuddy': 'WorkBuddy',
}
_CODEX_SECTION_RE = re.compile(
    r'^\s*\[\s*mcp_servers\s*\.\s*(?:composerlint|"composerlint"|\'composerlint\')\s*\]\s*(?:#.*)?$'
)
_TOML_HEADER_RE = re.compile(r'^\s*\[')
_KEY_ASSIGN_RE = re.compile(r'^(\s*)(command|args)\s*=')


class ConnectError(Exception):
    pass


def require_absolute(value: Path | str, label: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute() or '..' in path.parts:
        raise ConnectError(f'{label} must be an absolute path without parent traversal.')
    return path


def safe_path(path: Path) -> Path:
    """Reject symlinked writable destinations, including existing ancestors."""
    path = Path(os.path.abspath(path))
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise ConnectError(f'Symlinked destination refused: {parent}')
    return path


def default_codex_config() -> Path:
    codex_home = os.environ.get('CODEX_HOME')
    if codex_home:
        return require_absolute(codex_home, 'CODEX_HOME') / 'config.toml'
    return Path.home() / '.codex' / 'config.toml'


def default_codex_skills_dir() -> Path:
    return Path.home() / '.agents' / 'skills'


def default_claude_config() -> Path:
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'Claude' / 'claude_desktop_config.json'
    if sys.platform == 'win32':
        appdata = os.environ.get('APPDATA')
        base = require_absolute(appdata, 'APPDATA') if appdata else Path.home() / 'AppData' / 'Roaming'
        return base / 'Claude' / 'claude_desktop_config.json'
    xdg = os.environ.get('XDG_CONFIG_HOME')
    base = require_absolute(xdg, 'XDG_CONFIG_HOME') if xdg else Path.home() / '.config'
    return base / 'Claude' / 'claude_desktop_config.json'


def default_gemini_cli_config() -> Path:
    return Path.home() / '.gemini' / 'settings.json'


def default_cursor_config() -> Path:
    return Path.home() / '.cursor' / 'mcp.json'


def default_kimi_code_config() -> Path:
    kimi_home = os.environ.get('KIMI_CODE_HOME')
    if kimi_home:
        return require_absolute(kimi_home, 'KIMI_CODE_HOME') / 'mcp.json'
    return Path.home() / '.kimi-code' / 'mcp.json'


def _workbuddy_base() -> Path:
    config_dir = os.environ.get('CODEBUDDY_CONFIG_DIR')
    if config_dir:
        return require_absolute(config_dir, 'CODEBUDDY_CONFIG_DIR')
    return Path.home() / '.codebuddy'


def default_workbuddy_config() -> Path:
    return _workbuddy_base() / '.mcp.json'


def default_workbuddy_skills_dir() -> Path:
    return _workbuddy_base() / 'skills'


def mcp_json_snippet(python_path: str) -> str:
    """Standard mcpServers JSON block usable in DeepSeek-powered and other MCP clients."""
    payload = {
        'mcpServers': {
            SERVER_NAME: {
                'command': python_path,
                'args': list(SERVER_ARGS),
            }
        }
    }
    return json.dumps(payload, indent=2) + '\n'


def validate_python(value: str) -> str:
    path = require_absolute(value, '--python')
    if not path.is_file():
        raise ConnectError(f'Python interpreter does not exist: {path}')
    return str(path)


def validate_source(value: str | Path) -> Path:
    path = require_absolute(value, '--source')
    if not path.is_dir():
        raise ConnectError(f'ComposerLint source folder does not exist: {path}')
    for name in SKILLS:
        if not (path / 'skills' / name / 'SKILL.md').is_file():
            raise ConnectError(f'Missing authoritative Skill in source folder: skills/{name}/SKILL.md')
    return path


def _strip_composerlint_entry(parsed: dict, container_key: str, had_container: bool, had_entry: bool) -> dict:
    cleaned = copy.deepcopy(parsed)
    container = cleaned.get(container_key)
    if isinstance(container, dict) and SERVER_NAME in container:
        entry = container[SERVER_NAME]
        if isinstance(entry, dict):
            entry.pop('command', None)
            entry.pop('args', None)
            if not had_entry and not entry:
                container.pop(SERVER_NAME, None)
        if not had_container and not container:
            cleaned.pop(container_key, None)
    return cleaned


def merge_mcp_servers_json(
    existing_text: str | None,
    python_path: str,
    client_label: str = 'MCP client',
) -> tuple[str, bool]:
    if existing_text is None or not existing_text.strip():
        old_data: dict = {}
        had_container = False
        had_entry = False
    else:
        try:
            old_data = json.loads(existing_text)
        except json.JSONDecodeError as exc:
            raise ConnectError(f'Malformed JSON in {client_label} config: {exc}') from exc
        if not isinstance(old_data, dict):
            raise ConnectError(f'{client_label} config root must be a JSON object.')
        had_container = 'mcpServers' in old_data
        servers = old_data.get('mcpServers')
        if had_container and not isinstance(servers, dict):
            raise ConnectError(f'{client_label} config "mcpServers" must be a JSON object.')
        had_entry = isinstance(servers, dict) and SERVER_NAME in servers
        if had_entry and not isinstance(servers[SERVER_NAME], dict):
            raise ConnectError(f'{client_label} config "mcpServers.{SERVER_NAME}" must be a JSON object.')
        if (
            had_entry
            and servers[SERVER_NAME].get('command') == python_path
            and servers[SERVER_NAME].get('args') == SERVER_ARGS
        ):
            return existing_text, False

    updated = copy.deepcopy(old_data)
    servers = updated.setdefault('mcpServers', {})
    entry = dict(servers.get(SERVER_NAME, {}))
    entry['command'] = python_path
    entry['args'] = list(SERVER_ARGS)
    servers[SERVER_NAME] = entry

    new_text = json.dumps(updated, indent=2) + '\n'
    reparsed = json.loads(new_text)
    if (
        reparsed.get('mcpServers', {}).get(SERVER_NAME, {}).get('command') != python_path
        or reparsed.get('mcpServers', {}).get(SERVER_NAME, {}).get('args') != SERVER_ARGS
    ):
        raise ConnectError(f'Refusing write: merged {client_label} JSON failed validation.')
    if _strip_composerlint_entry(old_data, 'mcpServers', had_container, had_entry) != _strip_composerlint_entry(
        reparsed, 'mcpServers', had_container, had_entry
    ):
        raise ConnectError('Refusing write: JSON merge would alter unrelated configuration keys.')
    return new_text, True


def merge_claude_json(existing_text: str | None, python_path: str) -> tuple[str, bool]:
    return merge_mcp_servers_json(existing_text, python_path, 'Claude Desktop')


def _bracket_delta(line: str) -> int:
    """Count net '[' minus ']' outside TOML basic/literal strings and comments."""
    depth = 0
    in_double = False
    in_single = False
    escaped = False
    for ch in line:
        if in_double:
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_double = False
        elif in_single:
            if ch == "'":
                in_single = False
        else:
            if ch == '#':
                break
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            elif ch == '[':
                depth += 1
            elif ch == ']':
                depth -= 1
    return depth


def _update_toml_section(lines: list[str], start: int, end: int, python_path: str) -> list[str]:
    cmd_line = f'command = {json.dumps(python_path)}\n'
    args_line = f'args = {json.dumps(SERVER_ARGS)}\n'
    body = lines[start + 1 : end]
    out: list[str] = []
    replaced_cmd = False
    replaced_args = False
    idx = 0
    while idx < len(body):
        line = body[idx]
        match = _KEY_ASSIGN_RE.match(line)
        if match:
            indent, key = match.group(1), match.group(2)
            # Skip any multiline array continuation for args = [...]
            end_idx = idx
            if key == 'args':
                depth = _bracket_delta(line)
                while depth > 0 and end_idx + 1 < len(body):
                    end_idx += 1
                    depth += _bracket_delta(body[end_idx])
            if key == 'command' and not replaced_cmd:
                out.append(indent + cmd_line)
                replaced_cmd = True
            elif key == 'args' and not replaced_args:
                out.append(indent + args_line)
                replaced_args = True
            idx = end_idx + 1
            continue
        out.append(line)
        idx += 1

    # Insert missing keys before trailing blank lines of the section.
    insert_at = len(out)
    while insert_at > 0 and not out[insert_at - 1].strip():
        insert_at -= 1
    additions: list[str] = []
    if not replaced_cmd:
        additions.append(cmd_line)
    if not replaced_args:
        additions.append(args_line)
    out[insert_at:insert_at] = additions
    return lines[: start + 1] + out + lines[end:]


def merge_codex_toml(existing_text: str | None, python_path: str) -> tuple[str, bool]:
    section_block = (
        f'[mcp_servers.{SERVER_NAME}]\n'
        f'command = {json.dumps(python_path)}\n'
        f'args = {json.dumps(SERVER_ARGS)}\n'
    )
    if existing_text is None or not existing_text.strip():
        tomllib.loads(section_block)
        return section_block, True

    try:
        old_parsed = tomllib.loads(existing_text)
    except tomllib.TOMLDecodeError as exc:
        raise ConnectError(f'Malformed TOML in Codex config: {exc}') from exc

    had_container = 'mcp_servers' in old_parsed
    servers = old_parsed.get('mcp_servers')
    if had_container and not isinstance(servers, dict):
        raise ConnectError('Codex config "mcp_servers" must be a TOML table.')
    had_entry = isinstance(servers, dict) and SERVER_NAME in servers
    if had_entry and not isinstance(servers[SERVER_NAME], dict):
        raise ConnectError(f'Codex config "mcp_servers.{SERVER_NAME}" must be a TOML table.')
    if (
        had_entry
        and servers[SERVER_NAME].get('command') == python_path
        and servers[SERVER_NAME].get('args') == SERVER_ARGS
    ):
        return existing_text, False

    if not had_entry:
        separator = '' if existing_text.endswith('\n\n') else ('\n' if existing_text.endswith('\n') else '\n\n')
        candidate = existing_text + separator + section_block
        try:
            new_parsed = tomllib.loads(candidate)
        except tomllib.TOMLDecodeError as exc:
            raise ConnectError(
                'Cannot safely merge into inline or non-standard mcp_servers table; '
                f'update Codex config manually ({exc}).'
            ) from exc
    else:
        lines = existing_text.splitlines(keepends=True)
        if lines and not lines[-1].endswith('\n'):
            lines[-1] += '\n'
        headers = [i for i, line in enumerate(lines) if _CODEX_SECTION_RE.match(line)]
        if len(headers) != 1:
            raise ConnectError(
                'Existing mcp_servers.composerlint entry uses inline or dotted TOML syntax; '
                'update it manually to preserve formatting.'
            )
        start = headers[0]
        end = len(lines)
        for i in range(start + 1, len(lines)):
            if _TOML_HEADER_RE.match(lines[i]):
                end = i
                break
        candidate = ''.join(_update_toml_section(lines, start, end, python_path))
        try:
            new_parsed = tomllib.loads(candidate)
        except tomllib.TOMLDecodeError as exc:
            raise ConnectError(f'Refusing write: merged Codex TOML failed validation ({exc}).') from exc

    if (
        new_parsed.get('mcp_servers', {}).get(SERVER_NAME, {}).get('command') != python_path
        or new_parsed.get('mcp_servers', {}).get(SERVER_NAME, {}).get('args') != SERVER_ARGS
    ):
        raise ConnectError('Refusing write: merged Codex TOML did not match requested server settings.')
    if _strip_composerlint_entry(old_parsed, 'mcp_servers', had_container, had_entry) != _strip_composerlint_entry(
        new_parsed, 'mcp_servers', had_container, had_entry
    ):
        raise ConnectError('Refusing write: TOML merge would alter unrelated configuration keys.')
    return candidate, True


def plan_skills(source_dir: Path, skills_dir: Path) -> list[dict]:
    safe_path(skills_dir)
    actions: list[dict] = []
    for name in SKILLS:
        target = (source_dir / 'skills' / name).resolve()
        link_path = skills_dir / name
        if link_path.is_symlink():
            raw_dest = Path(os.readlink(link_path))
            resolved_dest = (link_path.parent / raw_dest).resolve() if not raw_dest.is_absolute() else raw_dest.resolve()
            if resolved_dest == target:
                actions.append(dict(skill=name, action='unchanged', link=str(link_path), target=str(target)))
            else:
                actions.append(
                    dict(skill=name, action='update', link=str(link_path), target=str(target), previous=str(raw_dest))
                )
        elif link_path.exists():
            raise ConnectError(f'Refusing to overwrite existing non-symlink file or directory: {link_path}')
        else:
            actions.append(dict(skill=name, action='create', link=str(link_path), target=str(target)))
    return actions


def plan_codex_skills(source_dir: Path, skills_dir: Path) -> list[dict]:
    return plan_skills(source_dir, skills_dir)


def next_backup_path(config_path: Path, timestamp: str | None = None) -> Path:
    stamp = timestamp or datetime.now().strftime('%Y%m%d-%H%M%S')
    base = f'{config_path.name}.composerlint-backup-{stamp}'
    candidate = config_path.parent / base
    counter = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = config_path.parent / f'{base}-{counter}'
        counter += 1
    return candidate


@dataclass
class ConnectionPlan:
    client: str
    python_path: str
    source_dir: Path
    config_path: Path
    skills_dir: Path | None
    config_exists: bool
    config_changed: bool
    old_text: str
    new_text: str
    diff: str
    backup_path: Path | None
    skill_actions: list[dict]
    already_configured: bool
    plan_id: str
    notes: list[str]


def _resolve_client_targets(
    client: str,
    config_path: Path | None,
    skills_dir: Path | None,
) -> tuple[Path, Path | None]:
    if client == 'codex':
        cfg = require_absolute(config_path, '--config-path') if config_path else default_codex_config()
        sk = require_absolute(skills_dir, '--skills-dir') if skills_dir else default_codex_skills_dir()
        return cfg, sk
    if client == 'workbuddy':
        cfg = require_absolute(config_path, '--config-path') if config_path else default_workbuddy_config()
        sk = require_absolute(skills_dir, '--skills-dir') if skills_dir else default_workbuddy_skills_dir()
        return cfg, sk
    default_fn = {
        'claude-desktop': default_claude_config,
        'gemini-cli': default_gemini_cli_config,
        'cursor': default_cursor_config,
        'kimi-code': default_kimi_code_config,
    }[client]
    cfg = require_absolute(config_path, '--config-path') if config_path else default_fn()
    return cfg, None


def _client_notes(client: str, validated_source: Path, target_skills: Path | None) -> list[str]:
    skill_files = ', '.join(str(validated_source / 'skills' / name / 'SKILL.md') for name in SKILLS)
    if client == 'codex':
        return [
            f'Codex Skills default to {target_skills} (official Agent Skills path). '
            'For older Codex installs, re-run with --skills-dir ~/.codex/skills.',
            'Restart Codex and start a fresh session to load ComposerLint and its 3 Skills.',
        ]
    if client == 'workbuddy':
        return [
            f'WorkBuddy Skills default to {target_skills} (honoring $CODEBUDDY_CONFIG_DIR). '
            'If your WorkBuddy desktop install uses ~/.workbuddy/, re-run with '
            '--config-path ~/.workbuddy/mcp.json --skills-dir ~/.workbuddy/skills.',
            'Restart WorkBuddy to load ComposerLint and its 3 Skills.',
        ]
    if client == 'claude-desktop':
        return [
            'Claude Desktop does not auto-discover ~/.agents/skills. '
            f'To use ComposerLint Skills in a Claude Project, attach: {skill_files}',
            'Restart Claude Desktop to load the ComposerLint MCP server.',
        ]
    label = CLIENT_LABELS[client]
    return [
        f'Restart {label} (or start a fresh session) to load the ComposerLint MCP server.',
        f'Authoritative Skill instructions are in: {skill_files}',
    ]


def build_plan(
    client: str,
    python_path: str,
    source_dir: Path,
    config_path: Path | None = None,
    skills_dir: Path | None = None,
) -> ConnectionPlan:
    if client not in SUPPORTED_CLIENTS:
        raise ConnectError(f'Unsupported client: {client}')
    validated_python = validate_python(python_path)
    validated_source = validate_source(source_dir)
    target_config, target_skills = _resolve_client_targets(client, config_path, skills_dir)

    safe_path(target_config)
    config_exists = target_config.exists()
    if config_exists and not target_config.is_file():
        raise ConnectError(f'Target config path is not a regular file: {target_config}')

    old_text = target_config.read_text(encoding='utf-8') if config_exists else ''
    existing_arg = old_text if config_exists else None

    if client == 'codex':
        new_text, config_changed = merge_codex_toml(existing_arg, validated_python)
    else:
        new_text, config_changed = merge_mcp_servers_json(existing_arg, validated_python, CLIENT_LABELS[client])

    skill_actions = plan_skills(validated_source, target_skills) if target_skills is not None else []
    notes = _client_notes(client, validated_source, target_skills)

    if config_changed:
        diff = ''.join(
            difflib.unified_diff(
                old_text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                fromfile=f'{target_config} (current)' if config_exists else '/dev/null',
                tofile=f'{target_config} (proposed)',
            )
        )
        backup_path = next_backup_path(target_config) if config_exists else None
    else:
        diff = ''
        backup_path = None

    skills_changed = any(item['action'] != 'unchanged' for item in skill_actions)
    already_configured = (not config_changed) and (not skills_changed)

    binding = {
        'client': client,
        'config_path': str(target_config),
        'config_exists': config_exists,
        'before_sha256': hashlib.sha256(old_text.encode('utf-8')).hexdigest(),
        'after_sha256': hashlib.sha256(new_text.encode('utf-8')).hexdigest(),
        'skill_actions': skill_actions,
    }
    plan_id = hashlib.sha256(json.dumps(binding, sort_keys=True).encode('utf-8')).hexdigest()

    return ConnectionPlan(
        client=client,
        python_path=validated_python,
        source_dir=validated_source,
        config_path=target_config,
        skills_dir=target_skills,
        config_exists=config_exists,
        config_changed=config_changed,
        old_text=old_text,
        new_text=new_text,
        diff=diff,
        backup_path=backup_path,
        skill_actions=skill_actions,
        already_configured=already_configured,
        plan_id=plan_id,
        notes=notes,
    )


def format_plan_summary(plan: ConnectionPlan) -> str:
    label = CLIENT_LABELS[plan.client]
    lines = [
        f'Client: {label}',
        f'Config file: {plan.config_path}',
    ]
    if plan.already_configured:
        lines.append('Status: Already configured — no file changes needed.')
        lines.append(f'Active command: {plan.python_path}')
        lines.append(f"Active arguments: {' '.join(SERVER_ARGS)}")
        if plan.skill_actions:
            lines.append(f'Skills directory: {plan.skills_dir}')
            for item in plan.skill_actions:
                lines.append(f"  - {item['skill']}: linked {item['link']} -> {item['target']}")
    else:
        if plan.config_changed:
            action = 'Update existing config' if plan.config_exists else 'Create new config'
            lines.append(f'Config action: {action}')
            if plan.backup_path:
                lines.append(f'Backup file: {plan.backup_path}')
        else:
            lines.append('Config action: Unchanged')
        if plan.skill_actions:
            lines.append(f'Skills directory: {plan.skills_dir}')
            for item in plan.skill_actions:
                if item['action'] == 'unchanged':
                    lines.append(f"  - {item['skill']}: unchanged ({item['link']} -> {item['target']})")
                elif item['action'] == 'create':
                    lines.append(f"  - {item['skill']}: link {item['link']} -> {item['target']}")
                else:
                    lines.append(
                        f"  - {item['skill']}: update link {item['link']} ({item['previous']} -> {item['target']})"
                    )
    for note in plan.notes:
        lines.append(f'Note: {note}')
    return '\n'.join(lines)


def _atomic_write_text(path: Path, text: str, mode: int | None) -> None:
    safe_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='.composerlint-connect-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp_name, mode if mode is not None else 0o600)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _atomic_symlink(link_path: Path, target: Path) -> None:
    safe_path(link_path.parent)
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if link_path.exists() and not link_path.is_symlink():
        raise ConnectError(f'Refusing to overwrite existing non-symlink file or directory: {link_path}')
    fd, tmp_name = tempfile.mkstemp(prefix='.composerlint-skill-', dir=link_path.parent)
    os.close(fd)
    os.unlink(tmp_name)
    try:
        os.symlink(str(target), tmp_name)
        os.replace(tmp_name, link_path)
    finally:
        if os.path.lexists(tmp_name):
            os.unlink(tmp_name)


def apply_plan(plan: ConnectionPlan) -> dict:
    # Re-verify live state before writing (prevents TOCTOU races).
    live = build_plan(plan.client, plan.python_path, plan.source_dir, plan.config_path, plan.skills_dir)
    if live.plan_id != plan.plan_id:
        raise ConnectError('Target config or Skills changed after preview; review a fresh plan before applying.')

    if plan.already_configured:
        return dict(
            client=plan.client,
            config_path=str(plan.config_path),
            backup_path=None,
            already_configured=True,
            applied_skills=[],
            notes=plan.notes,
        )

    actual_backup: Path | None = None
    if plan.config_changed:
        safe_path(plan.config_path)
        existing_mode: int | None = None
        if plan.config_path.exists():
            existing_mode = stat.S_IMODE(plan.config_path.stat().st_mode)
            actual_backup = next_backup_path(plan.config_path)
            safe_path(actual_backup)
            shutil.copy2(plan.config_path, actual_backup)
        _atomic_write_text(plan.config_path, plan.new_text, existing_mode)

    applied_skills: list[str] = []
    for item in plan.skill_actions:
        if item['action'] in ('create', 'update'):
            _atomic_symlink(Path(item['link']), Path(item['target']))
            applied_skills.append(item['link'])

    return dict(
        client=plan.client,
        config_path=str(plan.config_path),
        backup_path=str(actual_backup) if actual_backup else None,
        already_configured=False,
        applied_skills=applied_skills,
        notes=plan.notes,
    )


def protocol_main(args) -> int:
    """JSON-lines v1 consent protocol matching tools/setup_composerlint.py."""
    output = sys.stdout

    def emit(kind: str, **fields) -> None:
        output.write(json.dumps(dict(protocol=1, type=kind, **fields)) + '\n')
        output.flush()

    def interrupted(signum, frame):
        raise KeyboardInterrupt()

    prior_signal = signal.signal(signal.SIGTERM, interrupted)
    try:
        plan = build_plan(args.client, args.python, args.source, args.config_path, args.skills_dir)
        emit(
            'plan',
            plan_id=plan.plan_id,
            client=plan.client,
            config_path=str(plan.config_path),
            backup_path=str(plan.backup_path) if plan.backup_path else None,
            already_configured=plan.already_configured,
            diff=plan.diff,
            skill_actions=plan.skill_actions,
            summary=format_plan_summary(plan),
            notes=plan.notes,
        )
        line = sys.stdin.readline(8193)
        if len(line) > 8192:
            raise ConnectError('Oversized consent message.')
        answer = json.loads(line) if line.strip() else {}
        if answer.get('action') == 'cancel' or not answer:
            emit('cancelled', message='Cancelled before modifying client configuration.')
            return 0
        if answer != dict(action='approve', plan_id=plan.plan_id):
            raise ConnectError('Consent does not match the reviewed connection plan.')
        result = apply_plan(plan)
        emit('complete', **result)
        return 0
    except KeyboardInterrupt:
        emit('cancelled', message='Connection cancelled before completion.')
        return 130
    except (ConnectError, OSError, ValueError, KeyError) as exc:
        emit('error', message=str(exc))
        return 1
    finally:
        signal.signal(signal.SIGTERM, prior_signal)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description='Consent-first MCP client connector for ComposerLint.'
    )
    parser.add_argument('--client', required=True, choices=list(SUPPORTED_CLIENTS))
    parser.add_argument('--python', required=True, help='Absolute path to ComposerLint runtime/bin/python')
    parser.add_argument('--source', type=Path, default=ROOT, help='Absolute path to ComposerLint source folder')
    parser.add_argument('--config-path', type=Path, help='Override target client config file path')
    parser.add_argument(
        '--skills-dir',
        type=Path,
        help='Override user skills directory (Codex default: ~/.agents/skills, or ~/.codex/skills for older installs; '
             'WorkBuddy default: ~/.codebuddy/skills, or ~/.workbuddy/skills)',
    )
    parser.add_argument('--dry-run', action='store_true', help='Show exact plan and diff without writing anything')
    parser.add_argument('--json', action='store_true', help='JSON-lines v1 protocol for GUI frontends')
    args = parser.parse_args(argv)

    if args.json:
        if args.dry_run:
            parser.error('--json cannot be combined with --dry-run')
        return protocol_main(args)

    try:
        plan = build_plan(args.client, args.python, args.source, args.config_path, args.skills_dir)
        print('\n' + format_plan_summary(plan))
        if plan.diff:
            print('\nConfig diff:\n' + plan.diff, end='')
        if plan.already_configured or args.dry_run:
            if args.dry_run:
                print('\nDry run complete; no files were modified.')
            return 0
        answer = input('\nApprove these client config changes? [y/N] ').strip().lower()
        if answer not in {'y', 'yes'}:
            print('Cancelled; no client files were modified.')
            return 0
        result = apply_plan(plan)
        print('\nConnected ComposerLint successfully.')
        if result['backup_path']:
            print('Backup saved at:', result['backup_path'])
        if result['applied_skills']:
            print('Linked Skills:', ', '.join(result['applied_skills']))
        for note in result['notes']:
            print(note)
        return 0
    except (ConnectError, OSError, ValueError, KeyError) as exc:
        print(f'\nConnection stopped: {exc}', file=sys.stderr)
        print('Manual fallback: copy the interpreter command and arguments shown by setup.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (EOFError, KeyboardInterrupt):
        print('\nCancelled; no client files were modified.', file=sys.stderr)
        sys.exit(130)
