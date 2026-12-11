"""Isolated unit and protocol tests for tools/connect_client.py; never touches real user configs."""
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

SPEC = importlib.util.spec_from_file_location('connect_client', Path(__file__).parents[1] / 'tools/connect_client.py')
connect = importlib.util.module_from_spec(SPEC)
sys.modules['connect_client'] = connect
SPEC.loader.exec_module(connect)


def _fake_install(tmp_path: Path) -> tuple[Path, Path]:
    py = tmp_path / 'runtime/bin/python'
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_text('#!/bin/sh\n')
    source = tmp_path / 'source'
    for name in connect.SKILLS:
        skill = source / 'skills' / name
        skill.mkdir(parents=True, exist_ok=True)
        (skill / 'SKILL.md').write_text(f'# {name}\n')
    return py, source


def test_codex_fresh_config_and_skill_links(tmp_path):
    py, source = _fake_install(tmp_path)
    cfg = tmp_path / 'codex/config.toml'
    skills = tmp_path / 'agents/skills'

    plan = connect.build_plan('codex', str(py), source, cfg, skills)
    assert not plan.already_configured
    assert plan.config_changed and not plan.config_exists
    assert plan.backup_path is None
    assert len(plan.skill_actions) == 3
    assert all(a['action'] == 'create' for a in plan.skill_actions)
    assert '+[mcp_servers.composerlint]' in plan.diff
    assert '~/.codex/skills' in ' '.join(plan.notes)

    result = connect.apply_plan(plan)
    assert result['backup_path'] is None
    assert len(result['applied_skills']) == 3
    parsed = tomllib.loads(cfg.read_text(encoding='utf-8'))
    assert parsed == {
        'mcp_servers': {
            'composerlint': {
                'command': str(py),
                'args': ['-B', '-m', 'composerlint.server'],
            }
        }
    }
    for name in connect.SKILLS:
        link = skills / name
        assert link.is_symlink()
        assert link.resolve() == (source / 'skills' / name).resolve()


def test_codex_merge_preserves_comments_other_servers_and_extra_keys_with_backup(tmp_path):
    py, source = _fake_install(tmp_path)
    cfg = tmp_path / 'codex/config.toml'
    cfg.parent.mkdir(parents=True)
    original = (
        '# User top comment\n'
        'model = "o3"\n\n'
        '[mcp_servers.other]\n'
        'command = "/usr/local/bin/other"\n'
        'args = ["--flag"]\n\n'
        '[mcp_servers.composerlint]\n'
        '# Keep my comment\n'
        'command = "/old/python"\n'
        'args = [\n'
        '  "-m",\n'
        '  "old.server",\n'
        ']\n'
        'startup_timeout_sec = 45\n'
        'env = { COMPOSERLINT_EXPORT_DIR = "/Users/example/Exports" }\n'
    )
    cfg.write_text(original, encoding='utf-8')
    skills = tmp_path / 'agents/skills'

    plan = connect.build_plan('codex', str(py), source, cfg, skills)
    assert plan.config_changed and plan.backup_path is not None
    result = connect.apply_plan(plan)

    backup = Path(result['backup_path'])
    assert backup.is_file()
    assert backup.read_text(encoding='utf-8') == original

    updated_text = cfg.read_text(encoding='utf-8')
    assert '# User top comment' in updated_text
    assert '# Keep my comment' in updated_text
    parsed = tomllib.loads(updated_text)
    assert parsed['model'] == 'o3'
    assert parsed['mcp_servers']['other'] == {'command': '/usr/local/bin/other', 'args': ['--flag']}
    assert parsed['mcp_servers']['composerlint'] == {
        'command': str(py),
        'args': ['-B', '-m', 'composerlint.server'],
        'startup_timeout_sec': 45,
        'env': {'COMPOSERLINT_EXPORT_DIR': '/Users/example/Exports'},
    }


def test_codex_idempotent_rerun_creates_no_second_backup(tmp_path):
    py, source = _fake_install(tmp_path)
    cfg = tmp_path / 'codex/config.toml'
    skills = tmp_path / 'agents/skills'

    connect.apply_plan(connect.build_plan('codex', str(py), source, cfg, skills))
    before_files = set(cfg.parent.iterdir())

    second = connect.build_plan('codex', str(py), source, cfg, skills)
    assert second.already_configured
    assert not second.config_changed
    assert second.diff == ''
    assert second.backup_path is None
    assert all(a['action'] == 'unchanged' for a in second.skill_actions)
    summary = connect.format_plan_summary(second)
    assert 'Status: Already configured' in summary
    assert f'Active command: {py}' in summary
    assert 'Active arguments: -B -m composerlint.server' in summary
    assert f'Skills directory: {skills}' in summary
    assert '->' in summary
    res = connect.apply_plan(second)
    assert res['already_configured'] and res['backup_path'] is None and res['applied_skills'] == []
    assert set(cfg.parent.iterdir()) == before_files


@pytest.mark.parametrize(
    'bad_toml',
    [
        '[mcp_servers.composerlint\ncommand = "broken"\n',
        'mcp_servers = { other = { command = "x" } }\n',
        '[mcp_servers]\ncomposerlint = { command = "/old", args = [] }\n',
        'mcp_servers = "not-a-table"\n',
    ],
)
def test_codex_malformed_or_inline_toml_refuses_without_writes(tmp_path, bad_toml):
    py, source = _fake_install(tmp_path)
    cfg = tmp_path / 'codex/config.toml'
    cfg.parent.mkdir(parents=True)
    cfg.write_text(bad_toml, encoding='utf-8')
    with pytest.raises(connect.ConnectError):
        connect.build_plan('codex', str(py), source, cfg, tmp_path / 'skills')
    assert cfg.read_text(encoding='utf-8') == bad_toml


def test_codex_skills_refuses_non_symlink_and_updates_stale_symlink(tmp_path):
    py, source = _fake_install(tmp_path)
    cfg = tmp_path / 'codex/config.toml'
    skills = tmp_path / 'custom-codex-skills'
    (skills / 'composer-review').mkdir(parents=True)
    with pytest.raises(connect.ConnectError, match='non-symlink'):
        connect.build_plan('codex', str(py), source, cfg, skills)

    # Remove blocking directory and place a stale symlink instead.
    (skills / 'composer-review').rmdir()
    old_target = tmp_path / 'old-skill'
    old_target.mkdir()
    (skills / 'composer-review').symlink_to(old_target)

    plan = connect.build_plan('codex', str(py), source, cfg, skills)
    by_name = {a['skill']: a for a in plan.skill_actions}
    assert by_name['composer-review']['action'] == 'update'
    assert by_name['composer-import']['action'] == 'create'
    connect.apply_plan(plan)
    assert (skills / 'composer-review').resolve() == (source / 'skills/composer-review').resolve()


def test_claude_desktop_fresh_merge_backup_and_idempotent(tmp_path):
    py, source = _fake_install(tmp_path)
    cfg = tmp_path / 'Claude/claude_desktop_config.json'

    # Fresh creation
    plan1 = connect.build_plan('claude-desktop', str(py), source, cfg)
    assert plan1.config_changed and plan1.backup_path is None
    assert any('SKILL.md' in note for note in plan1.notes)
    connect.apply_plan(plan1)
    assert json.loads(cfg.read_text(encoding='utf-8')) == {
        'mcpServers': {'composerlint': {'command': str(py), 'args': ['-B', '-m', 'composerlint.server']}}
    }

    # Merge into existing config with other servers & extra keys
    existing = {
        'globalShortcut': 'Alt+Space',
        'mcpServers': {
            'filesystem': {'command': 'npx', 'args': ['-y', 'fs']},
            'composerlint': {'command': '/old/python', 'args': [], 'env': {'COMPOSERLINT_EXPORT_DIR': '/tmp/x'}},
        },
    }
    raw_existing = json.dumps(existing, indent=2) + '\n'
    cfg.write_text(raw_existing, encoding='utf-8')
    plan2 = connect.build_plan('claude-desktop', str(py), source, cfg)
    assert plan2.config_changed and plan2.backup_path is not None
    res2 = connect.apply_plan(plan2)
    assert Path(res2['backup_path']).read_text(encoding='utf-8') == raw_existing
    merged = json.loads(cfg.read_text(encoding='utf-8'))
    assert merged['globalShortcut'] == 'Alt+Space'
    assert merged['mcpServers']['filesystem'] == {'command': 'npx', 'args': ['-y', 'fs']}
    assert merged['mcpServers']['composerlint'] == {
        'command': str(py),
        'args': ['-B', '-m', 'composerlint.server'],
        'env': {'COMPOSERLINT_EXPORT_DIR': '/tmp/x'},
    }

    # Idempotent re-run creates no second backup
    before = set(cfg.parent.iterdir())
    plan3 = connect.build_plan('claude-desktop', str(py), source, cfg)
    assert plan3.already_configured and not plan3.config_changed and plan3.backup_path is None
    connect.apply_plan(plan3)
    assert set(cfg.parent.iterdir()) == before


@pytest.mark.parametrize('bad_json', ['{broken', '[]', '{"mcpServers": "nope"}', '{"mcpServers": {"composerlint": []}}'])
def test_claude_desktop_malformed_json_refuses_without_writes(tmp_path, bad_json):
    py, source = _fake_install(tmp_path)
    cfg = tmp_path / 'Claude/claude_desktop_config.json'
    cfg.parent.mkdir(parents=True)
    cfg.write_text(bad_json, encoding='utf-8')
    with pytest.raises(connect.ConnectError):
        connect.build_plan('claude-desktop', str(py), source, cfg)
    assert cfg.read_text(encoding='utf-8') == bad_json


def test_symlinked_config_target_refused(tmp_path):
    py, source = _fake_install(tmp_path)
    real = tmp_path / 'real.json'
    real.write_text('{}', encoding='utf-8')
    link = tmp_path / 'link.json'
    link.symlink_to(real)
    with pytest.raises(connect.ConnectError, match='Symlinked'):
        connect.build_plan('claude-desktop', str(py), source, link)


def test_dry_run_and_interactive_decline_never_write(tmp_path, monkeypatch):
    py, source = _fake_install(tmp_path)
    cfg = tmp_path / 'codex/config.toml'
    skills = tmp_path / 'agents/skills'

    assert connect.main([
        '--client', 'codex', '--python', str(py), '--source', str(source),
        '--config-path', str(cfg), '--skills-dir', str(skills), '--dry-run',
    ]) == 0
    assert not cfg.exists() and not skills.exists()

    for answer in ('n', '', 'yes please'):
        monkeypatch.setattr('builtins.input', lambda prompt, ans=answer: ans)
        assert connect.main([
            '--client', 'codex', '--python', str(py), '--source', str(source),
            '--config-path', str(cfg), '--skills-dir', str(skills),
        ]) == 0
        assert not cfg.exists() and not skills.exists()


@pytest.mark.parametrize('client', ['codex', 'claude-desktop'])
def test_json_protocol_cancel_mismatch_toctou_and_approve(tmp_path, client):
    py, source = _fake_install(tmp_path)
    cfg = tmp_path / ('codex/config.toml' if client == 'codex' else 'Claude/claude_desktop_config.json')
    skills = tmp_path / 'agents/skills'
    helper = str(Path(__file__).parents[1] / 'tools/connect_client.py')
    base_cmd = [
        sys.executable, '-I', '-B', helper, '--json',
        '--client', client, '--python', str(py), '--source', str(source),
        '--config-path', str(cfg),
    ]
    if client == 'codex':
        base_cmd += ['--skills-dir', str(skills)]

    # 1. Cancel writes nothing
    p = subprocess.Popen(base_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    plan_event = json.loads(p.stdout.readline())
    assert plan_event['protocol'] == 1 and plan_event['type'] == 'plan' and not plan_event['already_configured']
    p.stdin.write('{"action":"cancel"}\n'); p.stdin.flush()
    final_event = json.loads(p.stdout.readline())
    p.wait(timeout=5)
    assert p.returncode == 0 and final_event['type'] == 'cancelled'
    assert not cfg.exists()

    # 2. Forged plan_id refuses
    p = subprocess.Popen(base_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    _ = json.loads(p.stdout.readline())
    p.stdin.write('{"action":"approve","plan_id":"forged"}\n'); p.stdin.flush()
    err_event = json.loads(p.stdout.readline())
    p.wait(timeout=5)
    assert p.returncode == 1 and err_event['type'] == 'error'
    assert not cfg.exists()

    # 3. TOCTOU: file modified between plan and approve refuses
    p = subprocess.Popen(base_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    plan_event = json.loads(p.stdout.readline())
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('model = "changed"\n' if client == 'codex' else '{"other": 1}\n', encoding='utf-8')
    p.stdin.write(json.dumps({'action': 'approve', 'plan_id': plan_event['plan_id']}) + '\n'); p.stdin.flush()
    err_event = json.loads(p.stdout.readline())
    p.wait(timeout=5)
    assert p.returncode == 1 and err_event['type'] == 'error' and 'changed after preview' in err_event['message']

    # 4. Valid approve applies cleanly with backup
    p = subprocess.Popen(base_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    plan_event = json.loads(p.stdout.readline())
    assert plan_event['backup_path'] is not None
    p.stdin.write(json.dumps({'action': 'approve', 'plan_id': plan_event['plan_id']}) + '\n'); p.stdin.flush()
    done_event = json.loads(p.stdout.readline())
    p.wait(timeout=5)
    assert p.returncode == 0 and done_event['type'] == 'complete' and not done_event['already_configured']
    assert Path(done_event['backup_path']).is_file()
    if client == 'codex':
        assert len(done_event['applied_skills']) == 3


def test_gemini_cli_merges_settings_and_preserves_other_keys(tmp_path):
    py, source = _fake_install(tmp_path)
    cfg = tmp_path / 'gemini/settings.json'
    cfg.parent.mkdir(parents=True)
    original = json.dumps({
        'theme': 'dark',
        'selectedAuthType': 'oauth-personal',
        'mcpServers': {'other': {'command': '/usr/bin/other', 'args': ['--stdio']}},
    }, indent=2) + '\n'
    cfg.write_text(original, encoding='utf-8')

    plan = connect.build_plan('gemini-cli', str(py), source, cfg)
    assert plan.config_changed and plan.backup_path is not None and plan.skill_actions == []
    res = connect.apply_plan(plan)
    assert Path(res['backup_path']).read_text(encoding='utf-8') == original
    merged = json.loads(cfg.read_text(encoding='utf-8'))
    assert merged['theme'] == 'dark' and merged['selectedAuthType'] == 'oauth-personal'
    assert merged['mcpServers']['other'] == {'command': '/usr/bin/other', 'args': ['--stdio']}
    assert merged['mcpServers']['composerlint'] == {'command': str(py), 'args': ['-B', '-m', 'composerlint.server']}

    again = connect.build_plan('gemini-cli', str(py), source, cfg)
    assert again.already_configured
    summary = connect.format_plan_summary(again)
    assert f'Active command: {py}' in summary and 'Active arguments: -B -m composerlint.server' in summary


def test_cursor_fresh_and_idempotent(tmp_path):
    py, source = _fake_install(tmp_path)
    cfg = tmp_path / 'cursor/mcp.json'
    plan = connect.build_plan('cursor', str(py), source, cfg)
    assert plan.config_changed and plan.backup_path is None
    connect.apply_plan(plan)
    assert json.loads(cfg.read_text(encoding='utf-8')) == {
        'mcpServers': {'composerlint': {'command': str(py), 'args': ['-B', '-m', 'composerlint.server']}}
    }
    assert connect.build_plan('cursor', str(py), source, cfg).already_configured


def test_kimi_code_honors_env_and_merges(tmp_path, monkeypatch):
    py, source = _fake_install(tmp_path)
    kimi_home = tmp_path / 'kimi-home'
    monkeypatch.setenv('KIMI_CODE_HOME', str(kimi_home))
    plan = connect.build_plan('kimi-code', str(py), source)
    assert plan.config_path == kimi_home / 'mcp.json'
    connect.apply_plan(plan)
    assert json.loads((kimi_home / 'mcp.json').read_text(encoding='utf-8')) == {
        'mcpServers': {'composerlint': {'command': str(py), 'args': ['-B', '-m', 'composerlint.server']}}
    }
    assert connect.build_plan('kimi-code', str(py), source).already_configured


def test_workbuddy_honors_env_merges_mcp_and_links_skills(tmp_path, monkeypatch):
    py, source = _fake_install(tmp_path)
    cb_dir = tmp_path / 'codebuddy-cfg'
    monkeypatch.setenv('CODEBUDDY_CONFIG_DIR', str(cb_dir))
    cb_dir.mkdir(parents=True)
    existing = json.dumps({'mcpServers': {'existing': {'command': '/bin/true', 'args': []}}}, indent=2) + '\n'
    (cb_dir / '.mcp.json').write_text(existing, encoding='utf-8')

    plan = connect.build_plan('workbuddy', str(py), source)
    assert plan.config_path == cb_dir / '.mcp.json'
    assert plan.skills_dir == cb_dir / 'skills'
    assert len(plan.skill_actions) == 3
    assert '~/.workbuddy/mcp.json' in ' '.join(plan.notes)
    res = connect.apply_plan(plan)
    assert Path(res['backup_path']).read_text(encoding='utf-8') == existing
    assert len(res['applied_skills']) == 3
    merged = json.loads((cb_dir / '.mcp.json').read_text(encoding='utf-8'))
    assert merged['mcpServers']['existing'] == {'command': '/bin/true', 'args': []}
    assert merged['mcpServers']['composerlint'] == {'command': str(py), 'args': ['-B', '-m', 'composerlint.server']}
    for name in connect.SKILLS:
        assert (cb_dir / 'skills' / name).resolve() == (source / 'skills' / name).resolve()

    again = connect.build_plan('workbuddy', str(py), source)
    assert again.already_configured
    summary = connect.format_plan_summary(again)
    assert f'Active command: {py}' in summary and f'Skills directory: {cb_dir / "skills"}' in summary

    # Non-symlink user folder in skills dir must refuse
    (cb_dir / 'skills' / 'composer-edit').unlink()
    (cb_dir / 'skills' / 'composer-edit').mkdir()
    with pytest.raises(connect.ConnectError, match='non-symlink'):
        connect.build_plan('workbuddy', str(py), source)


def test_mcp_json_snippet_format(tmp_path):
    py, _ = _fake_install(tmp_path)
    parsed = json.loads(connect.mcp_json_snippet(str(py)))
    assert parsed == {
        'mcpServers': {'composerlint': {'command': str(py), 'args': ['-B', '-m', 'composerlint.server']}}
    }
