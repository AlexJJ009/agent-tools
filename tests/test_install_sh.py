"""End-to-end scripts/install.sh and setup/cc-switch.sh tests in isolated temporary HOME profiles."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapters.claude import install as claude_adapter  # noqa: E402
from scripts import install_skills as skills  # noqa: E402

FLAGS = ('--no-agent-core',)


def profile_env(home: Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith('XDG_')
        and k not in ('AGENT_TOOLS_INSTALL_ROOT', 'AGENT_TOOLS_SOURCE_ROOT', 'AGENT_TOOLS_HOME', 'PYTHONPATH')
    }
    fake = home / 'fake-bin'
    fake.mkdir(parents=True, exist_ok=True)
    claude = fake / 'claude'
    claude.write_text('#!/bin/sh\necho "claude 0.0.0-fixture"\n', encoding='utf-8')
    claude.chmod(0o755)
    env.update(
        HOME=str(home),
        PATH=f'{fake}{os.pathsep}{env["PATH"]}',
        CODEX_HOME=str(home / '.codex'),
        CC_SWITCH_DB_PATH=str(home / '.cc-switch/cc-switch.db'),
        TMUX_CONF=str(home / '.tmux.conf'),
        PYTHON_BIN=sys.executable,
    )
    return env


def snapshot(root: Path, skip=()) -> dict[str, tuple[str, str | bytes]]:
    return {
        str(p.relative_to(root)): ('link', os.readlink(p)) if p.is_symlink() else ('file', p.read_bytes())
        for p in sorted(root.rglob('*'))
        if (p.is_file() or p.is_symlink())
        and not any(part in skip for part in p.relative_to(root).parts)
        and '__pycache__' not in p.parts
    }


def make_clean_checkout(dest: Path) -> Path:
    """Copy the current working tree into a fresh, clean Git repository at `dest`."""
    listed = subprocess.run(
        ['git', '-C', str(ROOT), 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
        capture_output=True,
        check=True,
    )
    dest.mkdir(parents=True, exist_ok=True)
    for rel in (entry for entry in listed.stdout.decode('utf-8').split('\0') if entry):
        src = ROOT / rel
        if not src.exists() and not src.is_symlink():
            continue
        dst = dest / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            dst.symlink_to(os.readlink(src))
        elif src.is_file():
            shutil.copy2(src, dst)
    subprocess.run(['git', '-C', str(dest), 'init', '-q'], check=True)
    subprocess.run(['git', '-C', str(dest), 'config', 'user.name', 'Test'], check=True)
    subprocess.run(['git', '-C', str(dest), 'config', 'user.email', 'test@example.com'], check=True)
    subprocess.run(['git', '-C', str(dest), 'add', '-A'], check=True)
    subprocess.run(['git', '-C', str(dest), 'commit', '-q', '-m', 'fixture'], check=True)
    return dest.resolve()


class InstallScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo_tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._repo_tmp.cleanup)
        cls.checkout = make_clean_checkout(Path(cls._repo_tmp.name) / 'agent-tools')

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.home = self.base / 'home'
        (self.home / 'projects').mkdir(parents=True)
        self.core_dir = self.home / 'agent-core'
        self.core_source = self.core_dir / 'adapters/claude/CLAUDE.md'
        self.core_source.parent.mkdir(parents=True)
        self.core_source.write_text('# Core fixture\n', encoding='utf-8')
        self.env = profile_env(self.home)
        self.lib = self.home / '.local/lib/agent-tools'
        self.share = self.home / '.local/share/agent-tools'

    def run_install(self, *args, check=True, env=None):
        script = self.checkout / 'scripts/install.sh'
        result = subprocess.run(
            ['bash', str(script), *FLAGS, *args],
            env=env or self.env,
            text=True,
            capture_output=True,
            timeout=60,
        )
        if check:
            self.assertEqual(result.returncode, 0, result.stdout[-3000:] + result.stderr[-3000:])
        return result

    def checkout_status(self) -> str:
        run = subprocess.run(
            ['git', '-C', str(self.checkout), 'status', '--short'],
            capture_output=True,
            text=True,
            check=True,
        )
        return run.stdout.strip()

    def test_fresh_install_links_checkout_launchers_guard_and_skills_and_passes_check(self):
        installed = self.run_install()
        self.assertIn(f'Installed agent-tools at {self.lib} -> {self.checkout}', installed.stdout)
        self.assertIn('ci-watch: ', installed.stdout)
        self.assertIn('bash-guard: ', installed.stdout)
        self.assertTrue(self.lib.is_symlink())
        self.assertEqual(os.readlink(self.lib), str(self.checkout))
        self.assertFalse(self.share.exists())
        self.assertFalse(self.share.is_symlink())
        for launcher in ('agent-wt', 'ci-watch', 'claude-bash-guard', 'acp-bash-guard'):
            installed_launcher = self.home / '.local/bin' / launcher
            self.assertTrue(installed_launcher.is_symlink(), f'not symlink: {installed_launcher}')
            self.assertEqual(os.readlink(installed_launcher), str(self.lib / 'bin' / launcher))
            self.assertTrue(os.access(installed_launcher, os.X_OK))
        guard_link = self.home / '.local/lib/claude_guard'
        self.assertTrue(guard_link.is_symlink())
        self.assertEqual(os.readlink(guard_link), str(self.lib / 'claude_guard'))
        for name in skills.KEPT:
            self.assertEqual(os.readlink(self.home / '.agents/skills' / name), str(self.lib / 'skills' / name))
        self.assertEqual(self.run_install('--check').returncode, 0)
        via_symlink = subprocess.run(
            ['bash', str(self.lib / 'scripts/install.sh'), *FLAGS, '--check'],
            env=self.env,
            text=True,
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(via_symlink.returncode, 0, via_symlink.stdout + via_symlink.stderr)
        self.assertEqual(self.checkout_status(), '')
        before = snapshot(self.home)
        self.run_install()
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(self.checkout_status(), '')

    def test_in_place_install_dir_matching_checkout_skips_self_symlink(self):
        installed = self.run_install('--install-dir', str(self.checkout))
        self.assertIn(f'Installed agent-tools in {self.checkout}', installed.stdout)
        self.assertTrue(self.checkout.is_dir())
        self.assertFalse(self.checkout.is_symlink())
        self.assertEqual(os.readlink(self.home / '.local/bin/agent-wt'), str(self.checkout / 'bin/agent-wt'))
        self.assertEqual(self.run_install('--install-dir', str(self.checkout), '--check').returncode, 0)
        self.assertEqual(self.checkout_status(), '')

    def test_ancestor_symlink_install_dir_resolving_to_checkout_passes_install_and_check(self):
        alias_parent = self.base / 'checkout-parent-link'
        alias_parent.symlink_to(self.checkout.parent)
        alias_install = alias_parent / self.checkout.name
        self.assertFalse(alias_install.is_symlink())
        self.assertEqual(alias_install.resolve(), self.checkout)
        self.run_install('--install-dir', str(alias_install))
        self.assertEqual(self.run_install('--install-dir', str(alias_install), '--check').returncode, 0)
        self.assertEqual(os.readlink(self.home / '.local/bin/agent-wt'), str(alias_install / 'bin/agent-wt'))
        self.assertEqual(self.checkout_status(), '')

    def test_live_wsl_migration_upgrades_manifest_copy_rule_symlink_and_empty_share_dir(self):
        # Mirror live WSL pre-cutover state: plain manifest-copied ~/.local/lib/agent-tools,
        # rule symlink -> ~/.local/lib/agent-tools/claude/context.md, empty ~/.local/share/agent-tools/logs,
        # plain skill/guard dirs, launcher links, and agent-core fixture.
        (self.lib / 'claude').mkdir(parents=True)
        (self.lib / '.agent-tools-manifest.json').write_text('{"schema": "legacy", "files": {}}\n', encoding='utf-8')
        (self.lib / 'claude/context.md').write_text('# Agent Tools — Claude Code adapter\n\nold\n', encoding='utf-8')
        (self.lib / 'bin').mkdir(parents=True)
        (self.lib / 'bin/agent-wt').write_text('#!/bin/sh\n', encoding='utf-8')
        (self.lib / 'bin/agent-wt').chmod(0o755)

        rule = self.home / claude_adapter.RULE
        rule.parent.mkdir(parents=True)
        rule.symlink_to(self.lib / 'claude/context.md')

        (self.share / 'logs').mkdir(parents=True)

        plain_skill = self.home / '.claude/skills/pstack-poteto-mode'
        shutil.copytree(self.checkout / 'skills/pstack-poteto-mode', plain_skill)
        (self.home / '.agents/skills').mkdir(parents=True)
        (self.home / '.agents/skills/pstack-poteto-mode').symlink_to(plain_skill)
        (self.home / '.claude/skills/manage-worktrees').symlink_to(self.checkout / 'skills/manage-worktrees')
        (self.home / '.codex').mkdir(parents=True)

        (self.home / '.local/bin').mkdir(parents=True)
        (self.home / '.local/bin/agent-wt').symlink_to(self.lib / 'bin/agent-wt')

        plain_guard = self.home / '.local/lib/claude_guard'
        plain_guard.mkdir(parents=True)
        (plain_guard / '__init__.py').write_text('# legacy local copy\n', encoding='utf-8')

        settings = {'autoMemoryEnabled': True, 'hooks': {'PreToolUse': [{'matcher': 'Bash'}]}}
        (self.home / '.claude/settings.json').write_text(json.dumps(settings), encoding='utf-8')

        # Pre-migration --check must fail.
        pre_check = self.run_install('--claude-code', 'existing', '--check', check=False)
        self.assertNotEqual(pre_check.returncode, 0)

        # Run cutover install.
        self.run_install('--claude-code', 'existing')

        # 1. ~/.local/lib/agent-tools is now a symlink -> SOURCE_REAL; old plain copy backed up.
        self.assertTrue(self.lib.is_symlink())
        self.assertEqual(os.readlink(self.lib), str(self.checkout))
        lib_backups = list((self.home / '.agent-tools-backups').glob('agent-tools-2*'))
        self.assertEqual(len(lib_backups), 1)
        self.assertTrue((lib_backups[0] / '.agent-tools-manifest.json').is_file())
        self.assertTrue((lib_backups[0] / 'claude/context.md').is_file())

        # 2. Empty ~/.local/share/agent-tools/logs removed with no stale share dir left behind.
        self.assertFalse(self.share.exists())
        self.assertFalse(self.share.is_symlink())
        self.assertEqual(list((self.home / '.agent-tools-backups').glob('agent-tools-share-*')), [])

        # 3. ~/.claude/rules/agent-tools.md is a regular file with exact context; checkout stays clean.
        self.assertTrue(rule.is_file())
        self.assertFalse(rule.is_symlink())
        with patch.dict(os.environ, {'AGENT_TOOLS_INSTALL_ROOT': str(self.lib)}):
            expected_context = claude_adapter.context(self.home, self.core_source)
        self.assertEqual(rule.read_text(encoding='utf-8'), expected_context)
        self.assertIn(str(self.lib / 'shared/writing/reader-facing-contract.md'), rule.read_text(encoding='utf-8'))
        self.assertFalse((self.checkout / 'claude').exists())
        self.assertEqual(self.checkout_status(), '')

        # Launchers, guard, and all skills link via logical ~/.local/lib/agent-tools.
        for base in (self.home / '.agents/skills', self.home / '.claude/skills'):
            for name in skills.KEPT:
                self.assertEqual(os.readlink(base / name), str(self.lib / 'skills' / name))
        self.assertEqual(
            os.readlink(self.home / '.codex/skills/manage-worktrees'),
            str(self.lib / 'skills/manage-worktrees'),
        )
        for launcher in ('agent-wt', 'ci-watch', 'claude-bash-guard', 'acp-bash-guard'):
            self.assertEqual(os.readlink(self.home / '.local/bin' / launcher), str(self.lib / 'bin' / launcher))
        self.assertEqual(os.readlink(plain_guard), str(self.lib / 'claude_guard'))
        guard_backups = list((self.home / '.agent-tools-backups').glob('claude_guard-*'))
        self.assertEqual(len(guard_backups), 1)
        self.assertEqual((guard_backups[0] / '__init__.py').read_text(encoding='utf-8'), '# legacy local copy\n')

        # 4. Repeat install and --check both exit 0 and keep checkout clean.
        before = snapshot(self.home)
        self.run_install('--claude-code', 'existing')
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(self.run_install('--claude-code', 'existing', '--check').returncode, 0)
        self.assertEqual(self.checkout_status(), '')

    def test_non_empty_legacy_share_dir_is_backed_up_and_blocks_check_until_cleaned(self):
        self.run_install()
        (self.share / 'logs').mkdir(parents=True)
        (self.share / 'logs/old.log').write_text('legacy log\n', encoding='utf-8')
        (self.share / 'notes.txt').write_text('keep me\n', encoding='utf-8')

        check = self.run_install('--check', check=False)
        self.assertNotEqual(check.returncode, 0)
        self.assertIn('legacy directory still exists', check.stderr)

        self.run_install()
        self.assertFalse(self.share.exists())
        self.assertFalse(self.share.is_symlink())
        backups = list((self.home / '.agent-tools-backups').glob('agent-tools-share-*'))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / 'logs/old.log').read_text(encoding='utf-8'), 'legacy log\n')
        self.assertEqual((backups[0] / 'notes.txt').read_text(encoding='utf-8'), 'keep me\n')
        self.assertEqual(self.run_install('--check').returncode, 0)

    def test_check_fails_on_install_root_or_guard_link_drift(self):
        self.run_install()
        other = self.base / 'other-checkout'
        other.mkdir()
        self.lib.unlink()
        self.lib.symlink_to(other)
        bad_target = self.run_install('--check', check=False)
        self.assertNotEqual(bad_target.returncode, 0)
        self.assertIn('install root symlink drift', bad_target.stderr)

        self.lib.unlink()
        self.lib.mkdir()
        plain_dir = self.run_install('--check', check=False)
        self.assertNotEqual(plain_dir.returncode, 0)
        self.assertIn('install root is not a symlink', plain_dir.stderr)

        self.lib.rmdir()
        self.lib.symlink_to(self.checkout)
        self.assertEqual(self.run_install('--check').returncode, 0)

        (self.home / '.local/lib/claude_guard').unlink()
        self.assertNotEqual(self.run_install('--check', check=False).returncode, 0)

    def test_no_agent_wt_skips_agent_wt_and_ci_watch_launchers(self):
        installed = self.run_install('--no-agent-wt')
        for launcher in ('agent-wt', 'ci-watch'):
            self.assertFalse((self.home / '.local/bin' / launcher).exists())
            self.assertIn(f'{launcher} not installed (--no-agent-wt).', installed.stdout)
        for launcher in ('claude-bash-guard', 'acp-bash-guard'):
            self.assertTrue((self.home / '.local/bin' / launcher).is_symlink())
        self.assertEqual(self.run_install('--no-agent-wt', '--check').returncode, 0)

    def test_relative_or_retired_install_dir_is_refused_before_writes(self):
        for target in ('relative/path', str(self.share), str(self.share / 'nested')):
            with self.subTest(target=target):
                before = snapshot(self.home)
                result = self.run_install('--install-dir', target, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(snapshot(self.home), before)

    def test_cc_switch_setup_help_and_noop_flags(self):
        cc_switch_script = self.checkout / 'scripts/setup/cc-switch.sh'

        help_result = subprocess.run(
            ['bash', str(cc_switch_script), '--help'],
            env=self.env,
            text=True,
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(help_result.returncode, 0, help_result.stdout + help_result.stderr)
        for flag in ('--no-update', '--no-templates', '--no-sync'):
            self.assertIn(flag, help_result.stdout)

        before = snapshot(self.home)
        run_result = subprocess.run(
            ['bash', str(cc_switch_script), '--no-update', '--no-templates', '--no-sync'],
            env=self.env,
            text=True,
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(run_result.returncode, 0, run_result.stdout + run_result.stderr)
        self.assertIn('cc-switch update skipped (--no-update).', run_result.stdout)
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(self.checkout_status(), '')

    def test_cc_switch_setup_normalizes_codex_provider_templates_in_sqlite(self):
        cc_switch_script = self.checkout / 'scripts/setup/cc-switch.sh'
        db_path = self.home / '.cc-switch/cc-switch.db'
        db_path.parent.mkdir(parents=True, exist_ok=True)

        codex_template = '\n'.join([
            'model = "gpt-5.4"',
            'service_tier = "auto"',
            '',
            '[model_providers.custom]',
            'base_url = "https://example.invalid/codex"',
            'env_key = "OPENAI_API_KEY"',
            'requires_openai_auth = false',
            'supports_websockets = false',
            '',
            '[model_providers.secondary]',
            'base_url = "https://secondary.invalid/codex"',
            '',
        ])
        claude_payload = json.dumps({'config': 'untouched'})

        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                'CREATE TABLE providers ('
                'id TEXT PRIMARY KEY, '
                'app_type TEXT NOT NULL, '
                'settings_config TEXT NOT NULL, '
                'updated_at INTEGER NOT NULL'
                ')'
            )
            conn.execute(
                'INSERT INTO providers (id, app_type, settings_config, updated_at) VALUES (?, ?, ?, ?)',
                ('p-custom', 'codex', json.dumps({'config': codex_template}), 1),
            )
            conn.execute(
                'INSERT INTO providers (id, app_type, settings_config, updated_at) VALUES (?, ?, ?, ?)',
                ('p-claude', 'claude', claude_payload, 1),
            )
            conn.commit()
        finally:
            conn.close()

        run_result = subprocess.run(
            ['bash', str(cc_switch_script), '--no-update', '--no-sync'],
            env=self.env,
            text=True,
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(run_result.returncode, 0, run_result.stdout + run_result.stderr)
        self.assertIn('Normalized cc-switch Codex provider auth in 1 templates.', run_result.stdout)

        conn = sqlite3.connect(db_path)
        try:
            codex_row = conn.execute(
                "SELECT settings_config, updated_at FROM providers WHERE app_type='codex' AND id='p-custom'"
            ).fetchone()
            claude_row = conn.execute(
                "SELECT settings_config, updated_at FROM providers WHERE app_type='claude' AND id='p-claude'"
            ).fetchone()
        finally:
            conn.close()

        self.assertIsNotNone(codex_row)
        normalized_config = json.loads(codex_row[0])['config']
        parsed = tomllib.loads(normalized_config)
        self.assertEqual(parsed['model'], 'gpt-5.4')
        self.assertEqual(parsed['service_tier'], 'priority')
        self.assertEqual(parsed['model_context_window'], 500000)
        self.assertEqual(parsed['model_auto_compact_token_limit'], 430000)
        self.assertEqual(parsed['model_auto_compact_token_limit_scope'], 'total')
        self.assertEqual(parsed['model_providers']['custom']['base_url'], 'https://example.invalid/codex')
        self.assertIs(parsed['model_providers']['custom']['supports_websockets'], True)
        self.assertIs(parsed['model_providers']['custom']['requires_openai_auth'], True)
        self.assertNotIn('env_key', parsed['model_providers']['custom'])
        self.assertEqual(parsed['model_providers']['secondary']['base_url'], 'https://secondary.invalid/codex')
        self.assertIs(parsed['model_providers']['secondary']['supports_websockets'], True)
        self.assertNotIn('requires_openai_auth', parsed['model_providers']['secondary'])
        self.assertGreater(codex_row[1], 1)

        self.assertEqual(claude_row, (claude_payload, 1))

        # Re-running normalization is idempotent.
        rerun = subprocess.run(
            ['bash', str(cc_switch_script), '--no-update', '--no-sync'],
            env=self.env,
            text=True,
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(rerun.returncode, 0, rerun.stdout + rerun.stderr)
        self.assertNotIn('Normalized cc-switch Codex provider auth', rerun.stdout)
        conn = sqlite3.connect(db_path)
        try:
            codex_row_after = conn.execute(
                "SELECT settings_config, updated_at FROM providers WHERE app_type='codex' AND id='p-custom'"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(codex_row_after, codex_row)
        self.assertEqual(self.checkout_status(), '')


if __name__ == '__main__':
    unittest.main()
