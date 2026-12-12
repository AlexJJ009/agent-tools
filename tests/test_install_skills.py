"""Discovery links for all shipped Agent Tools skills, in temporary profiles."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import install_skills as skills  # noqa: E402


class LinkSkillsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.install = self.home / '.local/lib/agent-tools'
        self.base = self.home / '.agents/skills'
        for name in skills.KEPT:
            self.write(self.install / 'skills' / name / 'SKILL.md', f'# {name}\n')

    @staticmethod
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def test_kept_contains_all_twenty_shipped_skills(self):
        self.assertEqual(len(skills.KEPT), 20)
        self.assertIn('manage-worktrees', skills.KEPT)
        pstack = [n for n in skills.KEPT if n.startswith('pstack-')]
        self.assertEqual(len(pstack), 13)
        for name in skills.KEPT:
            self.assertTrue((ROOT / 'skills' / name / 'SKILL.md').is_file(), f'missing in repo: {name}')

    def test_fresh_link_is_idempotent_and_points_into_install_root(self):
        first = skills.link_skills(self.home, self.base, self.install)
        self.assertEqual(sorted(first['linked']), sorted(skills.KEPT))
        for name in skills.KEPT:
            self.assertEqual(os.readlink(self.base / name), str(self.install / 'skills' / name))
        second = skills.link_skills(self.home, self.base, self.install)
        self.assertEqual((second['linked'], second['removed'], second['preserved']), ([], [], []))
        self.assertEqual(skills.check_links(self.home, self.base, self.install), [])

    def test_owned_links_repointed_real_dirs_replaced_or_backed_up_foreign_links_kept(self):
        bundle = self.home / '.local/share/agent-tools/learning-workflow/skills'
        self.write(bundle / 'academic-writing/SKILL.md', 'old')
        self.base.mkdir(parents=True)
        (self.base / 'academic-writing').symlink_to(bundle / 'academic-writing')
        # Legacy symlink from ~/.agents/skills/pstack-* -> ~/.claude/skills/pstack-* must repoint cleanly.
        claude_pstack = self.home / '.claude/skills/pstack-poteto-mode'
        self.write(claude_pstack / 'SKILL.md', '# pstack-poteto-mode\n')
        (self.base / 'pstack-poteto-mode').symlink_to(claude_pstack)
        # Symlink pointing into an agent-tools git checkout (like live WSL manage-worktrees) must repoint cleanly.
        checkout = self.home / 'projects/agent-tools'
        self.write(checkout / 'scripts/install_skills.py', '# installer marker\n')
        self.write(checkout / 'skills/manage-worktrees/SKILL.md', '# checkout copy\n')
        (self.base / 'manage-worktrees').symlink_to(checkout / 'skills/manage-worktrees')
        # Dangling retired link removed.
        (self.base / 'knowledge-deposition-doc').symlink_to(self.home / 'gone-bundle/knowledge-deposition-doc')
        # Foreign symlink preserved.
        foreign = self.home / 'mine/teaching-dag-builder'
        self.write(foreign / 'SKILL.md', 'mine')
        (self.base / 'teaching-dag-builder').symlink_to(foreign)
        # Byte-identical real directory replaced with symlink without backup.
        self.write(self.base / 'task-routing/SKILL.md', '# task-routing\n')
        # Locally modified real directory backed up to ~/.agent-tools-backups/ before linking.
        self.write(self.base / 'retrieval-practice/SKILL.md', 'modified local copy')
        # Retired real directory and foreign retired symlink stay untouched.
        self.write(self.base / 'cleaner/SKILL.md', 'a real retired directory')
        unrelated = self.home / 'elsewhere/work-report'
        self.write(unrelated / 'SKILL.md', 'foreign link target')
        (self.base / 'work-report').symlink_to(unrelated)

        result = skills.link_skills(self.home, self.base, self.install)
        self.assertEqual(os.readlink(self.base / 'academic-writing'), str(self.install / 'skills/academic-writing'))
        self.assertEqual(os.readlink(self.base / 'pstack-poteto-mode'), str(self.install / 'skills/pstack-poteto-mode'))
        self.assertEqual(os.readlink(self.base / 'manage-worktrees'), str(self.install / 'skills/manage-worktrees'))
        self.assertEqual(os.readlink(self.base / 'task-routing'), str(self.install / 'skills/task-routing'))
        self.assertEqual(os.readlink(self.base / 'retrieval-practice'), str(self.install / 'skills/retrieval-practice'))
        self.assertFalse((self.base / 'knowledge-deposition-doc').is_symlink())
        self.assertEqual(result['preserved'], ['teaching-dag-builder'])
        self.assertEqual(os.readlink(self.base / 'teaching-dag-builder'), str(foreign))
        self.assertEqual(len(result['backed_up']), 1)
        backup = Path(result['backed_up'][0])
        self.assertEqual(backup.parent, self.home / '.agent-tools-backups')
        self.assertTrue(backup.name.startswith('retrieval-practice-'))
        self.assertEqual((backup / 'SKILL.md').read_text(encoding='utf-8'), 'modified local copy')
        # No backup created for identical directory.
        self.assertEqual(list((self.home / '.agent-tools-backups').glob('task-routing-*')), [])
        self.assertTrue((self.base / 'cleaner/SKILL.md').is_file())
        self.assertTrue((self.base / 'work-report').is_symlink())

    def test_prune_retired_covers_the_codex_skills_directory(self):
        codex = self.home / '.codex/skills'
        codex.mkdir(parents=True)
        (codex / 'codex-win11-patch-safety').symlink_to(self.install / 'skills/codex-win11-patch-safety')
        (codex / 'manage-worktrees').symlink_to(self.install / 'skills/manage-worktrees')
        self.assertEqual(skills.prune_retired(self.home, codex, self.install), ['codex-win11-patch-safety'])
        self.assertTrue((codex / 'manage-worktrees').is_symlink())

    def test_cli_links_agents_claude_and_codex_and_checks_all(self):
        (self.home / '.claude/skills/pstack-poteto-mode').mkdir(parents=True)
        self.write(self.home / '.claude/skills/pstack-poteto-mode/SKILL.md', '# pstack-poteto-mode\n')
        (self.home / '.agents/skills').mkdir(parents=True)
        (self.home / '.agents/skills/pstack-poteto-mode').symlink_to(
            self.home / '.claude/skills/pstack-poteto-mode'
        )
        (self.home / '.codex').mkdir(parents=True)

        env = {
            **os.environ,
            'HOME': str(self.home),
            'CODEX_HOME': str(self.home / '.codex'),
            'AGENT_TOOLS_INSTALL_ROOT': str(self.install),
        }
        run = subprocess.run(
            [sys.executable, str(ROOT / 'scripts/install_skills.py')],
            env=env, text=True, capture_output=True, check=False,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        payload = json.loads(run.stdout)
        self.assertEqual(payload['status'], 'installed')
        for base in (self.home / '.agents/skills', self.home / '.claude/skills'):
            for name in skills.KEPT:
                self.assertEqual(os.readlink(base / name), str(self.install / 'skills' / name))
        self.assertEqual(
            os.readlink(self.home / '.codex/skills/manage-worktrees'),
            str(self.install / 'skills/manage-worktrees'),
        )
        check = subprocess.run(
            [sys.executable, str(ROOT / 'scripts/install_skills.py'), '--check'],
            env=env, text=True, capture_output=True, check=False,
        )
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertEqual(json.loads(check.stdout)['status'], 'pass')

        # Break Codex link -> --check must report drift.
        (self.home / '.codex/skills/manage-worktrees').unlink()
        bad = subprocess.run(
            [sys.executable, str(ROOT / 'scripts/install_skills.py'), '--check'],
            env=env, text=True, capture_output=True, check=False,
        )
        self.assertEqual(bad.returncode, 1)
        self.assertEqual(json.loads(bad.stdout)['status'], 'drift')

    def test_missing_source_is_refused_before_any_write(self):
        (self.install / 'skills/task-routing/SKILL.md').unlink()
        with self.assertRaisesRegex(ValueError, 'skill source missing'):
            skills.link_skills(self.home, self.base, self.install)
        self.assertFalse(self.base.exists())

    def test_target_directory_outside_profile_is_refused(self):
        with tempfile.TemporaryDirectory() as other, self.assertRaisesRegex(ValueError, 'escapes profile'):
            skills.link_skills(self.home, Path(other) / 'skills', self.install)

    def test_check_reports_changed_link(self):
        skills.link_skills(self.home, self.base, self.install)
        (self.base / 'task-routing').unlink()
        (self.base / 'task-routing').symlink_to(self.home)
        self.assertEqual(skills.check_links(self.home, self.base, self.install), ['task-routing'])

    def test_install_root_returns_logical_path_without_resolving_symlink_and_rejects_relative(self):
        checkout = self.home / 'checkout'
        checkout.mkdir()
        link = self.home / '.local/lib/agent-tools-symlink'
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(checkout)
        with patch.dict(os.environ, {'AGENT_TOOLS_INSTALL_ROOT': str(link)}):
            self.assertEqual(skills.install_root(self.home), link)
        with patch.dict(os.environ, {'AGENT_TOOLS_INSTALL_ROOT': 'relative/path'}):
            with self.assertRaisesRegex(ValueError, 'must be absolute'):
                skills.install_root(self.home)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('AGENT_TOOLS_INSTALL_ROOT', None)
            self.assertEqual(skills.install_root(self.home), self.home / '.local/lib/agent-tools')


if __name__ == '__main__':
    unittest.main()
