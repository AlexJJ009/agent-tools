"""Install root separation, manifest sync, launcher/guard links, and layout checks in temporary profiles."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import install_layout as layout  # noqa: E402
from scripts import install_skills as skills  # noqa: E402

FLAGS = ('--no-agent-core',)


def profile_env(home):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('XDG_') and k not in ('AGENT_TOOLS_INSTALL_ROOT', 'AGENT_TOOLS_HOME', 'PYTHONPATH')}
    fake = home / 'fake-bin'
    fake.mkdir(parents=True, exist_ok=True)
    crontab = fake / 'crontab'
    crontab.write_text('#!/bin/sh\nif [ "$1" = "-l" ]; then cat "$HOME/test-crontab" 2>/dev/null; '
                       'else cat > "$HOME/test-crontab"; fi\n')
    crontab.chmod(0o755)
    claude = fake / 'claude'
    claude.write_text('#!/bin/sh\necho "claude 0.0.0-fixture"\n')
    claude.chmod(0o755)
    env.update(HOME=str(home), PATH=f'{fake}{os.pathsep}{env["PATH"]}', CODEX_HOME=str(home / '.codex'),
               CC_SWITCH_DB_PATH=str(home / '.cc-switch/cc-switch.db'), TMUX_CONF=str(home / '.tmux.conf'),
               PYTHON_BIN=sys.executable)
    return env


def snapshot(root, skip=()):
    return {str(p.relative_to(root)): ('link', os.readlink(p)) if p.is_symlink() else ('file', p.read_bytes())
            for p in sorted(root.rglob('*')) if (p.is_file() or p.is_symlink())
            and not any(part in skip for part in p.relative_to(root).parts) and '__pycache__' not in p.parts}


class SyncTreeTests(unittest.TestCase):
    def test_reinstall_deletes_only_previously_managed_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / 'install'
            v1 = {'a.txt': b'one', 'pkg/b.py': b'two', 'pkg/gone.py': b'old'}
            layout.sync_tree(dest, v1)
            (dest / 'pkg/user-notes.txt').write_text('mine')
            (dest / 'foreign').mkdir()
            (dest / 'foreign/x').write_text('kept')
            v2 = {'a.txt': b'one changed', 'pkg/b.py': b'two'}
            report = layout.sync_tree(dest, v2)
            self.assertFalse((dest / 'pkg/gone.py').exists())
            self.assertEqual((dest / 'a.txt').read_bytes(), b'one changed')
            self.assertEqual((dest / 'pkg/user-notes.txt').read_text(), 'mine')
            self.assertEqual((dest / 'foreign/x').read_text(), 'kept')
            self.assertEqual(report['removed'], ['pkg/gone.py'])
            self.assertEqual(report['updated'], ['a.txt'])
            self.assertEqual(sorted(report['unmanaged']), ['foreign/', 'pkg/user-notes.txt'])
            self.assertEqual(layout.read_manifest(dest), {k: layout.sha256(v) for k, v in v2.items()})
            again = layout.sync_tree(dest, v2)
            self.assertEqual((again['added'], again['updated'], again['removed']), ([], [], []))
            drift = layout.check_tree(dest, {**v2, 'a.txt': b'newer'})
            self.assertEqual(drift['changed'], ['a.txt'])

    def test_overlapping_roots_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / 'share/agent-tools'
            for install in (data, data / 'lib', data.parent):
                with self.subTest(install=install), self.assertRaisesRegex(ValueError, 'overlaps data root'):
                    layout.require_separate(install, data=data)
            self.assertEqual(layout.require_separate(Path(tmp) / 'lib/agent-tools', data=data), data.resolve())
            with self.assertRaisesRegex(ValueError, 'inside data root'):
                layout.require_separate(Path(tmp) / 'lib/agent-tools', source=data / 'src', data=data)


class ScriptRelocationTests(unittest.TestCase):
    def test_reinstall_repoints_old_cron_instruction_and_launcher_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'home'
            home.mkdir()
            env = profile_env(home)
            install = home / '.local/lib/agent-tools'
            data = home / '.local/share/agent-tools'
            (install / 'scripts').mkdir(parents=True)
            for name in layout.RELOCATED_SCRIPTS:
                (install / 'scripts' / name).write_text('new script')
            codex = home / '.codex'
            codex.mkdir()
            agents = codex / 'AGENTS.md'
            agents.write_text(f'bash {install}/install.sh --check\n'
                              f'preserve {install}/install.sh.backup\n')
            (home / 'test-crontab').write_text(f'17 * * * * {install}/install.sh --check\n'
                                              f'18 * * * * {data}/install.sh --check\n')
            launcher = home / '.local/bin/agent-tools-install'
            launcher.parent.mkdir(parents=True)
            launcher.symlink_to(install / 'install.sh')
            with patch.dict(os.environ, env, clear=True):
                updated = layout.repoint_script_consumers(ROOT, install, home)
                self.assertEqual(layout.repoint_script_consumers(ROOT, install, home), [])
            self.assertIn(str(agents), updated)
            self.assertIn(f'bash {install}/scripts/install.sh --check', agents.read_text())
            self.assertIn(f'preserve {install}/install.sh.backup', agents.read_text())
            self.assertEqual(launcher.resolve(), install / 'scripts/install.sh')
            cron = (home / 'test-crontab').read_text()
            self.assertEqual(cron.count(str(install / 'scripts/install.sh')), 2)


class InstallerLayoutTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.home = self.base / 'home'
        (self.home / 'projects').mkdir(parents=True)
        core = self.home / 'agent-core/adapters/claude/CLAUDE.md'
        core.parent.mkdir(parents=True)
        core.write_text('# Core fixture\n')
        self.env = profile_env(self.home)
        self.data = self.home / '.local/share/agent-tools'
        self.lib = self.home / '.local/lib/agent-tools'

    def run_install(self, *args, check=True, env=None):
        script = ROOT / 'scripts/install.sh'
        result = subprocess.run(['bash', str(script), *FLAGS, *args], env=env or self.env, text=True,
                                capture_output=True, timeout=60)
        if check:
            self.assertEqual(result.returncode, 0, result.stdout[-3000:] + result.stderr[-3000:])
        return result

    def test_fresh_install_links_all_launchers_guard_and_skills_and_passes_check(self):
        installed = self.run_install()
        self.assertIn('ci-watch: ', installed.stdout)
        self.assertIn('bash-guard: ', installed.stdout)
        self.assertTrue((self.lib / 'scripts/install.sh').is_file())
        self.assertTrue((self.lib / 'claude_guard/protocol.py').is_file())
        self.assertTrue((self.lib / layout.MANIFEST).is_file())
        self.assertEqual(layout.classify(self.data)['software'], [])
        for launcher in ('agent-wt', 'ci-watch', 'claude-bash-guard', 'acp-bash-guard'):
            installed_launcher = self.home / '.local/bin' / launcher
            self.assertTrue(installed_launcher.is_symlink(), f'not symlink: {installed_launcher}')
            self.assertEqual(installed_launcher.resolve(), self.lib / 'bin' / launcher)
            self.assertTrue(os.access(installed_launcher, os.X_OK))
        guard_link = self.home / '.local/lib/claude_guard'
        self.assertTrue(guard_link.is_symlink())
        self.assertEqual(os.readlink(guard_link), str(self.lib / 'claude_guard'))
        for name in skills.KEPT:
            self.assertEqual(os.readlink(self.home / '.agents/skills' / name), str(self.lib / 'skills' / name))
        self.assertEqual(self.run_install('--check').returncode, 0)
        before = snapshot(self.home)
        self.run_install()
        self.assertEqual(snapshot(self.home), before)

    def test_wsl_migration_replaces_plain_skill_and_backs_up_plain_claude_guard(self):
        # Simulate pre-refactor WSL state: plain ~/.claude/skills/pstack-poteto-mode directory,
        # ~/.agents/skills/pstack-poteto-mode pointing to it, and plain ~/.local/lib/claude_guard directory.
        plain_skill = self.home / '.claude/skills/pstack-poteto-mode'
        shutil.copytree(ROOT / 'skills/pstack-poteto-mode', plain_skill)
        (self.home / '.agents/skills').mkdir(parents=True)
        (self.home / '.agents/skills/pstack-poteto-mode').symlink_to(plain_skill)
        plain_guard = self.home / '.local/lib/claude_guard'
        plain_guard.mkdir(parents=True)
        (plain_guard / '__init__.py').write_text('# legacy local copy\n')
        (self.home / '.codex').mkdir(parents=True)

        self.run_install('--claude-code', 'existing')
        self.run_install('--claude-code', 'existing', '--check')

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
        self.assertEqual((guard_backups[0] / '__init__.py').read_text(), '# legacy local copy\n')
        # Breaking the claude_guard symlink must fail --check.
        plain_guard.unlink()
        self.assertNotEqual(self.run_install('--claude-code', 'existing', '--check', check=False).returncode, 0)

    def test_no_agent_wt_skips_agent_wt_and_ci_watch_launchers(self):
        installed = self.run_install('--no-agent-wt')
        for launcher in ('agent-wt', 'ci-watch'):
            self.assertFalse((self.home / '.local/bin' / launcher).exists())
            self.assertIn(f'{launcher} not installed (--no-agent-wt).', installed.stdout)
        # Bash guard launchers are still installed and pass --check with --no-agent-wt.
        for launcher in ('claude-bash-guard', 'acp-bash-guard'):
            self.assertTrue((self.home / '.local/bin' / launcher).is_symlink())
        self.assertEqual(self.run_install('--no-agent-wt', '--check').returncode, 0)

    def test_overlapping_install_dir_is_refused_before_writes(self):
        for target in (self.data, self.data / 'software', self.home / '.local/share'):
            with self.subTest(target=target):
                before = snapshot(self.home)
                result = self.run_install('--install-dir', str(target), check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('overlaps data root', result.stderr)
                self.assertEqual(snapshot(self.home), before)

    def test_data_root_software_migration_removes_released_and_archives_modified(self):
        # Seed software copies inside the data root alongside data and unknown files.
        self.data.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / 'README.md', self.data / 'README.md')
        with (self.data / 'README.md').open('a') as stream:
            stream.write('\nlocal note\n')
        (self.data / 'scripts').mkdir(parents=True)
        shutil.copy2(ROOT / 'scripts/install_layout.py', self.data / 'scripts/install_layout.py')
        (self.data / 'artifacts/t1').mkdir(parents=True)
        (self.data / 'artifacts/t1/out.txt').write_text('task output')
        (self.data / 'views').mkdir()
        (self.data / 'views/PRD.md').write_text('user view')
        data_before = snapshot(self.data / 'artifacts') | snapshot(self.data / 'views')

        check = self.run_install('--check', check=False)
        self.assertNotEqual(check.returncode, 0)
        self.assertIn('software_in_data_root', check.stdout)

        self.run_install()
        self.assertEqual(layout.classify(self.data)['software'], [])
        archived = list((self.data / 'archives').glob('legacy-install-*/README.md'))
        self.assertEqual(len(archived), 1)
        self.assertTrue(archived[0].read_text().endswith('local note\n'))
        self.assertEqual(snapshot(self.data / 'artifacts') | snapshot(self.data / 'views'), data_before)
        self.assertEqual(self.run_install('--check').returncode, 0)


if __name__ == '__main__':
    unittest.main()
