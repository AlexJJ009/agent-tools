"""Claude adapter installation tests in temporary profiles; no live profile or CLI writes."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapters.claude import install as adapter  # noqa: E402
from scripts import install_skills as skills  # noqa: E402


class ClaudeInstallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir()
        self.lib = self.home / '.local/lib/agent-tools'
        env = patch.dict(os.environ, {'AGENT_TOOLS_INSTALL_ROOT': str(self.lib)})
        env.start()
        self.addCleanup(env.stop)
        self.core = self.base / 'agent-core'
        self.core_source = self.core / 'adapters/claude/CLAUDE.md'
        self.write(self.core_source, '# Core fixture\n')
        for name in skills.KEPT:
            self.write(self.lib / 'skills' / name / 'SKILL.md', f'# {name}\n')
        self.write(self.lib / 'shared/writing/reader-facing-contract.md', '# Contract fixture\n')
        self.settings_path = self.home / '.claude/settings.json'
        self.foreign = {'env': {'ANTHROPIC_API_KEY': 'test-only'}, 'model': 'fixture',
                        'hooks': {'PreToolUse': [{'matcher': 'Bash',
                                                  'hooks': [{'type': 'command', 'command': 'claude-bash-guard'}]}]}}
        self.write(self.settings_path, json.dumps(self.foreign))

    @staticmethod
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def snapshot(self):
        return {str(p.relative_to(self.base)): ('link', os.readlink(p)) if p.is_symlink() else ('file', p.read_bytes())
                for p in self.base.rglob('*') if p.is_symlink() or p.is_file()}

    def install(self):
        return adapter.install(self.home, self.core)

    def test_install_check_idempotence_and_remove(self):
        self.assertEqual(self.install()['status'], 'updated')
        for name in skills.KEPT:
            self.assertEqual(os.readlink(self.home / '.claude/skills' / name), str(self.lib / 'skills' / name))
        rule = self.home / adapter.RULE
        self.assertTrue(rule.is_file())
        self.assertFalse(rule.is_symlink())
        self.assertFalse((self.lib / 'claude').exists())
        self.assertEqual(os.readlink(self.home / '.claude/CLAUDE.md'), str(self.core_source.resolve()))
        context = rule.read_text()
        self.assertIn(str(self.lib / 'shared/writing/reader-facing-contract.md'), context)
        before = self.snapshot()
        self.assertEqual(self.install()['status'], 'checked')
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(adapter.check(self.home, self.core)['skills'], len(skills.KEPT))
        self.assertEqual(adapter.check(self.home)['skills'], len(skills.KEPT))
        self.assertEqual(adapter.remove(self.home)['status'], 'removed')
        for name in skills.KEPT:
            self.assertFalse((self.home / '.claude/skills' / name).is_symlink())
        self.assertFalse(rule.exists())
        self.assertFalse(rule.is_symlink())
        for path in self.lib.glob('skills/*/SKILL.md'):
            self.assertTrue(path.is_file())

    def test_install_preserves_foreign_hooks_and_disables_memory(self):
        initial = deepcopy(self.foreign)
        initial['autoMemoryEnabled'] = True
        self.write(self.settings_path, json.dumps(initial))
        self.install()
        settings = adapter.read_settings(self.home)
        self.assertIs(settings['autoMemoryEnabled'], False)
        self.assertEqual(settings['env'], initial['env'])
        self.assertEqual(settings['model'], 'fixture')
        self.assertEqual(settings['hooks'], self.foreign['hooks'])
        settings['autoMemoryEnabled'] = True
        self.write(self.settings_path, json.dumps(settings))
        with self.assertRaisesRegex(ValueError, 'autoMemoryEnabled'):
            adapter.check(self.home, self.core)
        self.install()
        self.assertIs(adapter.read_settings(self.home)['autoMemoryEnabled'], False)

    def test_existing_real_skill_directories_are_replaced_or_backed_up(self):
        # Identical plain directory (like current WSL ~/.claude/skills/pstack-*) -> replaced cleanly.
        self.write(self.home / '.claude/skills/pstack-poteto-mode/SKILL.md', '# pstack-poteto-mode\n')
        # Modified plain directory -> backed up to ~/.agent-tools-backups/ before linking.
        self.write(self.home / '.claude/skills/task-routing/SKILL.md', 'user copy')
        self.install()
        self.assertEqual(
            os.readlink(self.home / '.claude/skills/pstack-poteto-mode'),
            str(self.lib / 'skills/pstack-poteto-mode'),
        )
        self.assertEqual(
            os.readlink(self.home / '.claude/skills/task-routing'),
            str(self.lib / 'skills/task-routing'),
        )
        backups = list((self.home / '.agent-tools-backups').glob('task-routing-*'))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / 'SKILL.md').read_text(), 'user copy')
        self.assertEqual(list((self.home / '.agent-tools-backups').glob('pstack-poteto-mode-*')), [])

    def test_checkout_skill_symlink_is_repointed_to_install_root(self):
        # Live WSL has ~/.claude/skills/manage-worktrees -> ~/projects/agent-tools/skills/manage-worktrees.
        checkout = self.base / 'checkout-agent-tools'
        self.write(checkout / 'scripts/install_skills.py', '# installer marker\n')
        self.write(checkout / 'skills/manage-worktrees/SKILL.md', '# checkout copy\n')
        (self.home / '.claude/skills').mkdir(parents=True, exist_ok=True)
        (self.home / '.claude/skills/manage-worktrees').symlink_to(checkout / 'skills/manage-worktrees')
        self.install()
        self.assertEqual(
            os.readlink(self.home / '.claude/skills/manage-worktrees'),
            str(self.lib / 'skills/manage-worktrees'),
        )
        self.assertEqual(adapter.check(self.home, self.core)['status'], 'checked')

    def test_foreign_skill_symlink_is_preserved_and_reported(self):
        foreign = self.home / 'custom/task-routing'
        self.write(foreign / 'SKILL.md', 'custom')
        (self.home / '.claude/skills').mkdir(parents=True, exist_ok=True)
        (self.home / '.claude/skills/task-routing').symlink_to(foreign)
        with self.assertRaisesRegex(ValueError, 'Claude skill links missing or changed: task-routing'):
            self.install()
        self.assertEqual(os.readlink(self.home / '.claude/skills/task-routing'), str(foreign))
        self.assertTrue((self.home / '.claude/skills/academic-writing').is_symlink())

    def test_unrelated_global_context_imports_core_without_writing_through_link(self):
        existing = self.base / 'user-context.md'
        self.write(existing, '# Existing private user context\n')
        global_view = self.home / '.claude/CLAUDE.md'
        global_view.symlink_to(existing)
        before_core, before_user = self.core_source.read_bytes(), existing.read_bytes()
        self.install()
        self.assertIn(f'@{self.core_source.resolve()}\n', (self.home / adapter.RULE).read_text())
        self.assertEqual(os.readlink(global_view), str(existing))
        self.assertEqual((existing.read_bytes(), self.core_source.read_bytes()), (before_user, before_core))
        adapter.remove(self.home)
        self.assertEqual(os.readlink(global_view), str(existing))

    def test_core_linked_global_context_gets_no_duplicate_import(self):
        (self.home / '.claude').mkdir(exist_ok=True)
        (self.home / '.claude/CLAUDE.md').symlink_to(self.core_source)
        self.install()
        self.assertNotIn('@', (self.home / adapter.RULE).read_text())

    def test_legacy_rule_symlink_upgrades_to_regular_file_and_cleans_non_git_target(self):
        legacy_target = self.lib / 'claude/context.md'
        self.write(legacy_target, '# Agent Tools — Claude Code adapter\n\nold\n')
        skills.link_skills(self.home, self.home / '.claude/skills', self.lib)
        rule = self.home / adapter.RULE
        rule.parent.mkdir(parents=True, exist_ok=True)
        rule.symlink_to(legacy_target)
        # Check fails while legacy symlink is still present.
        with self.assertRaisesRegex(ValueError, 'not a regular file'):
            adapter.check(self.home, self.core)
        self.assertEqual(self.install()['status'], 'updated')
        self.assertTrue(rule.is_file())
        self.assertFalse(rule.is_symlink())
        self.assertFalse(legacy_target.exists())
        self.assertFalse(legacy_target.parent.exists())
        self.assertEqual(adapter.check(self.home, self.core)['status'], 'checked')

    def test_remove_deletes_legacy_rule_symlink_and_non_git_target(self):
        legacy_target = self.lib / 'claude/context.md'
        self.write(legacy_target, '# Agent Tools — Claude Code adapter\n\nold\n')
        rule = self.home / adapter.RULE
        rule.parent.mkdir(parents=True, exist_ok=True)
        rule.symlink_to(legacy_target)
        adapter.remove(self.home)
        self.assertFalse(rule.is_symlink())
        self.assertFalse(legacy_target.exists())

    def test_check_fails_when_rule_content_drifts_or_header_is_missing(self):
        self.install()
        rule = self.home / adapter.RULE
        rule.write_text('# Agent Tools — Claude Code adapter\n\ntampered\n')
        with self.assertRaisesRegex(ValueError, 'managed Claude rule file changed'):
            adapter.check(self.home, self.core)
        # Header-only check (core=None) still passes while header matches, then fails without header.
        self.assertEqual(adapter.check(self.home)['status'], 'checked')
        rule.write_text('# Wrong header\n')
        with self.assertRaisesRegex(ValueError, 'managed Claude rule header missing'):
            adapter.check(self.home)

    def test_legacy_rule_symlink_inside_git_checkout_does_not_delete_checkout_file(self):
        checkout = self.base / 'git-checkout'
        (checkout / '.git').mkdir(parents=True)
        legacy_target = checkout / 'claude/context.md'
        self.write(legacy_target, '# keep inside git checkout\n')
        rule = self.home / adapter.RULE
        rule.parent.mkdir(parents=True, exist_ok=True)
        rule.symlink_to(legacy_target)
        self.install()
        self.assertTrue(rule.is_file())
        self.assertFalse(rule.is_symlink())
        self.assertEqual(legacy_target.read_text(), '# keep inside git checkout\n')

    def test_unmanaged_rule_file_symlink_and_directory_are_preserved_before_writes(self):
        rule = self.home / adapter.RULE
        foreign_file = self.base / 'foreign-rule.md'
        self.write(foreign_file, '# Agent Tools — Claude Code adapter\n\nforeign target\n')

        cases = [
            ('regular_file', lambda: self.write(rule, '# User custom rule\n')),
            ('foreign_symlink', lambda: (rule.parent.mkdir(parents=True, exist_ok=True), rule.symlink_to(foreign_file))),
            ('directory', lambda: (rule / 'nested.md').parent.mkdir(parents=True, exist_ok=True)),
        ]
        for label, seed in cases:
            with self.subTest(case=label):
                if rule.is_symlink() or rule.is_file():
                    rule.unlink()
                elif rule.is_dir():
                    rule.rmdir()
                seed()
                before = self.snapshot()
                with self.assertRaisesRegex(ValueError, 'unmanaged Claude file/directory preserved'):
                    self.install()
                self.assertEqual(self.snapshot(), before)
                adapter.remove(self.home)
                self.assertTrue(rule.exists() or rule.is_symlink())

    def test_install_root_symlink_keeps_logical_contract_path_and_does_not_dirty_checkout(self):
        checkout = self.base / 'agent-tools-repo'
        (checkout / '.git').mkdir(parents=True)
        for name in skills.KEPT:
            self.write(checkout / 'skills' / name / 'SKILL.md', f'# {name}\n')
        self.write(checkout / 'shared/writing/reader-facing-contract.md', '# Contract fixture\n')
        symlink_lib = self.home / '.local/lib/agent-tools-link'
        symlink_lib.parent.mkdir(parents=True, exist_ok=True)
        symlink_lib.symlink_to(checkout)
        with patch.dict(os.environ, {'AGENT_TOOLS_INSTALL_ROOT': str(symlink_lib)}):
            before_checkout = {str(p.relative_to(checkout)) for p in checkout.rglob('*')}
            self.assertEqual(self.install()['status'], 'updated')
            after_checkout = {str(p.relative_to(checkout)) for p in checkout.rglob('*')}
            self.assertEqual(after_checkout, before_checkout)
            rule_text = (self.home / adapter.RULE).read_text()
            self.assertIn(str(symlink_lib / 'shared/writing/reader-facing-contract.md'), rule_text)
            self.assertNotIn(str(checkout), rule_text)
            self.assertEqual(adapter.check(self.home, self.core)['status'], 'checked')

    def assert_refused_without_writes(self, message, break_input):
        break_input()
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, message):
            self.install()
        self.assertEqual(self.snapshot(), before)

    def test_missing_core_is_refused_before_any_write(self):
        self.assert_refused_without_writes('Agent Core Claude context missing', self.core_source.unlink)

    def test_missing_contract_is_refused_before_any_write(self):
        self.assert_refused_without_writes(
            'shared writing contract missing', (self.lib / 'shared/writing/reader-facing-contract.md').unlink)

    def test_missing_skill_source_is_refused_before_any_write(self):
        self.assert_refused_without_writes('skill source missing', (self.lib / 'skills/task-routing/SKILL.md').unlink)

    def test_settings_symlink_and_invalid_json_are_refused(self):
        self.settings_path.unlink()
        target = self.base / 'real-settings.json'
        target.write_text('{}')
        self.settings_path.symlink_to(target)
        with self.assertRaisesRegex(ValueError, 'settings symlink preserved'):
            self.install()
        self.assertEqual(target.read_text(), '{}')


if __name__ == '__main__':
    unittest.main()
