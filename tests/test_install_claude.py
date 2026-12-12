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
        self.assertEqual(os.readlink(self.home / adapter.RULE), str(self.lib / 'claude/context.md'))
        self.assertEqual(os.readlink(self.home / '.claude/CLAUDE.md'), str(self.core_source.resolve()))
        context = (self.lib / 'claude/context.md').read_text()
        self.assertIn(str(self.lib / 'shared/writing/reader-facing-contract.md'), context)
        before = self.snapshot()
        self.assertEqual(self.install()['status'], 'checked')
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(adapter.check(self.home, self.core)['skills'], len(skills.KEPT))
        self.assertEqual(adapter.remove(self.home)['status'], 'removed')
        for name in skills.KEPT:
            self.assertFalse((self.home / '.claude/skills' / name).is_symlink())
        self.assertFalse((self.lib / 'claude/context.md').exists())
        self.assertFalse((self.home / adapter.RULE).is_symlink())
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
        self.write(checkout / 'scripts/install_layout.py', '# layout marker\n')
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
        self.assertIn(f'@{self.core_source.resolve()}\n', (self.lib / 'claude/context.md').read_text())
        self.assertEqual(os.readlink(global_view), str(existing))
        self.assertEqual((existing.read_bytes(), self.core_source.read_bytes()), (before_user, before_core))
        adapter.remove(self.home)
        self.assertEqual(os.readlink(global_view), str(existing))

    def test_core_linked_global_context_gets_no_duplicate_import(self):
        (self.home / '.claude').mkdir(exist_ok=True)
        (self.home / '.claude/CLAUDE.md').symlink_to(self.core_source)
        self.install()
        self.assertNotIn('@', (self.lib / 'claude/context.md').read_text())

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
