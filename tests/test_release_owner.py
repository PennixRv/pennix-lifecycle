from pathlib import Path
import os
import tempfile
import unittest
import hashlib
import json
import tarfile
import subprocess
import signal
from unittest.mock import patch

import sys
import runpy
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_owner


def make_release(root: Path, version: str) -> Path:
    root.mkdir()
    (root / "VERSION").write_text(version + "\n", encoding="ascii")
    (root / "pennix").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (root / "pennix").chmod(0o700)
    for directory in ("scripts", "references", "config", "templates"):
        path = root / directory
        path.mkdir()
        (path / "owned").write_text(version, encoding="ascii")
    return root


class ReleaseOwnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.old = {key: os.environ.get(key) for key in ("HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "CODEX_HOME")}
        os.environ["HOME"] = str(self.home)
        os.environ["CODEX_HOME"] = str(self.home / ".codex")
        os.environ["XDG_DATA_HOME"] = str(self.home / ".local/share")
        os.environ["XDG_STATE_HOME"] = str(self.home / ".local/state")
        self.original_home = Path.home
        Path.home = lambda: self.home

    def tearDown(self):
        Path.home = self.original_home
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    def test_standard_install_refuses_older_source_but_explicit_rollback_uses_it(self):
        new = make_release(self.home / "new", "1.2.0")
        old = make_release(self.home / "old", "1.1.9")
        self.assertEqual(release_owner.install(new), "installed 1.2.0")
        entry = self.home / ".local/bin/pennix"
        before = entry.resolve()
        with self.assertRaisesRegex(release_owner.ReleaseError, "禁止隐式降级"):
            release_owner.install(old)
        self.assertEqual(entry.resolve(), before)
        self.assertEqual(release_owner.install(old, rollback=True), "installed 1.1.9")
        self.assertEqual(entry.resolve().parent.name, "1.1.9")

    def test_tool_uninstall_preserves_live_auth_and_hook_consumers_until_their_owners_withdraw(self):
        release_owner.install(make_release(self.home / "source", "1.0.0"))
        home = self.home / ".codex"
        home.mkdir()
        entry = self.home / ".local/bin/pennix"
        config = home / "config.toml"
        config.write_text(f'[model_providers.fixture.auth]\ncommand = "{entry}"\nargs = ["secrets", "codex-token"]\n')
        with self.assertRaisesRegex(release_owner.ReleaseError, "原生命令消费者"):
            release_owner.uninstall()
        self.assertTrue(entry.exists())
        self.assertFalse(release_owner._switch_path().exists())
        config.write_text('[model_providers.fixture.auth]\ncommand = "/external/token-helper"\n')
        hooks = home / "hooks.json"
        hooks.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": f'"{entry}" __scratch-hook'}
        ]}]}}))
        with self.assertRaisesRegex(release_owner.ReleaseError, "原生命令消费者"):
            release_owner._uninstall()
        self.assertTrue(entry.exists())
        script = entry.resolve().parent / "scripts/citation_hooks.py"
        for command in (f'/usr/bin/python3 "{script}"', f'/usr/bin/python3 -B "{script}"',
                        f'env python3 "{script}"'):
            hooks.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
                {"type": "command", "command": command}
            ]}]}}))
            with self.assertRaisesRegex(release_owner.ReleaseError, "原生命令消费者"):
                release_owner._uninstall()
            self.assertTrue(entry.exists())
        hooks.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": "echo pennix"}
        ]}]}}))
        self.assertEqual(release_owner.uninstall(), "uninstalled")

    def test_tool_uninstall_preserves_unreadable_config_and_checks_registered_custom_home(self):
        release_owner.install(make_release(self.home / "source", "1.0.0"))
        home = self.home / "custom-codex"
        home.mkdir()
        release_owner.owned_files.bind_target(home, register=True)
        config = home / "config.toml"
        config.write_text("[broken")
        with self.assertRaisesRegex(release_owner.ReleaseError, "原生配置无法核验"):
            release_owner.uninstall()
        config.write_text('command = "pennix"\n')
        with self.assertRaisesRegex(release_owner.ReleaseError, "原生命令消费者"):
            release_owner.uninstall()
        self.assertTrue((self.home / ".local/bin/pennix").exists())

    def test_staged_recovery_dispatches_without_installing_or_invoking_old_entry(self):
        old = make_release(self.home / "old", "1.0.0")
        release_owner.install(old)
        entry = self.home / ".local/bin/pennix"
        active = entry.resolve().parent
        installer = Path(release_owner.__file__).with_name("install_tool.py")
        transaction = "a" * 32
        with patch.object(sys, "argv", [str(installer), "recover", transaction]), \
                patch.object(release_owner.runtime_environment, "verify"), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 2)) as run, \
                patch.object(release_owner, "_install", side_effect=AssertionError("must not switch tools")):
            with self.assertRaises(SystemExit) as status:
                runpy.run_path(str(installer), run_name="__main__")
        self.assertEqual(status.exception.code, 2)
        run.assert_called_once_with([active / ".runtime/bin/python", "-E", "-B", str(installer.with_name("pennix.py")),
                                     "paseo-plugins", "release-recover", "--confirm", transaction, "--json"], check=False)
        config = str(self.home / "original.config")
        options = ["--config", config, "--step", "pnpm:adopt"]
        with patch.object(sys, "argv", [str(installer), "recover", transaction, *options]), \
                patch.object(release_owner.runtime_environment, "verify"), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            with self.assertRaises(SystemExit) as status:
                runpy.run_path(str(installer), run_name="__main__")
        self.assertEqual(status.exception.code, 0)
        run.assert_called_once_with([active / ".runtime/bin/python", "-E", "-B", str(installer.with_name("pennix.py")),
                                     "recover", "--transaction", transaction, *options, "--resolve", "completed",
                                     "--json"], check=False)
        self.assertEqual(entry.resolve().parent, active)

    def test_upgrade_keeps_only_active_release_and_uninstall_removes_it(self):
        first = make_release(self.home / "source-1", "1.0.0")
        self.assertEqual(release_owner.install(first), "installed 1.0.0")
        entry = self.home / ".local/bin/pennix"
        self.assertEqual(entry.resolve(), self.home / ".local/share/pennix-lifecycle/releases/1.0.0/pennix")

        second = make_release(self.home / "source-2", "1.0.1")
        self.assertEqual(release_owner.install(second), "installed 1.0.1")
        releases = self.home / ".local/share/pennix-lifecycle/releases"
        self.assertEqual([path.name for path in releases.iterdir()], ["1.0.1"])
        self.assertEqual(release_owner.uninstall(), "uninstalled")
        self.assertFalse(entry.exists())
        self.assertFalse(releases.exists())

    def test_public_update_checks_archive_then_uses_existing_atomic_switch(self):
        release_owner.install(make_release(self.home/'old', '1.0.0'))
        source = make_release(self.home/'new', '1.0.1')
        archive = self.home/'payload.tar.gz'
        with tarfile.open(archive, 'w:gz') as out:
            out.add(source, arcname='pennix-lifecycle')
        raw = archive.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        name = 'pennix-lifecycle-1.0.1.tar.gz'
        target = {'version':'1.0.1','name':name,'url':'https://github.com/PennixRv/pennix-lifecycle/releases/download/v1.0.1/'+name,
                  'digest':'sha256:'+digest}
        def download(url, destination, **_):
            destination.write_bytes((digest+'  '+name+'\n').encode() if url.endswith('.sha256') else raw)
        with patch.object(release_owner.owned_files, 'download', side_effect=download):
            self.assertEqual(release_owner.update(target), 'installed 1.0.1')
            self.assertEqual(release_owner.update(target), 'current 1.0.1')
        releases, entry = release_owner._locations()
        self.assertEqual(entry.resolve().parent.name, '1.0.1')
        self.assertEqual([p.name for p in releases.iterdir()], ['1.0.1'])

    def test_cached_official_rollback_rejects_truncation_and_restores_the_exact_release(self):
        release_owner.install(make_release(self.home / "active", "1.0.1"))
        _, entry = release_owner._locations()
        before = entry.resolve()
        old = make_release(self.home / "previous", "1.0.0")
        archive = self.home / "pennix-lifecycle-1.0.0.tar.gz"
        with tarfile.open(archive, "w:gz") as out:
            out.add(old, arcname="pennix-lifecycle")
        raw = archive.read_bytes()
        target = {"version": "1.0.0", "name": archive.name, "digest": "sha256:" + hashlib.sha256(raw).hexdigest()}
        with patch.object(release_owner.owned_files, "download", side_effect=AssertionError("archive already supplied")):
            archive.write_bytes(raw[:-16])
            with self.assertRaisesRegex(release_owner.ReleaseError, "摘要不一致"):
                release_owner.update(target, rollback=True, local_archive=archive)
            self.assertEqual(entry.resolve(), before)
            self.assertEqual(release_owner.transaction_status()["state"], "idle")
            archive.write_bytes(raw)
            self.assertEqual(release_owner.update(target, rollback=True, local_archive=archive), "installed 1.0.0")
        self.assertEqual(entry.resolve().parent.name, "1.0.0")
        self.assertEqual(release_owner.transaction_status()["state"], "idle")

    def test_public_discovery_works_without_authenticated_api_and_freezes_digest(self):
        url = 'https://github.com/PennixRv/pennix-lifecycle/releases/tag/v1.0.1'
        def download(address, destination, **_):
            self.assertEqual(address, 'https://github.com/PennixRv/pennix-lifecycle/releases/download/v1.0.1/pennix-lifecycle-1.0.1.tar.gz.sha256')
            destination.write_text('a'*64+'  pennix-lifecycle-1.0.1.tar.gz\n')
        with patch.object(release_owner.candidates, '_json', side_effect=AssertionError('API must not be used')), \
                patch.object(release_owner.candidates, '_run', return_value=subprocess.CompletedProcess([],0,url,'')) as run, \
                patch.object(release_owner.owned_files,'download', side_effect=download):
            target = release_owner.latest()
            self.assertEqual(target['digest'], 'sha256:'+'a'*64)
            self.assertIn('https://github.com/PennixRv/pennix-lifecycle/releases/latest', run.call_args.args[0])
        with patch.object(release_owner.candidates, '_run', return_value=subprocess.CompletedProcess([],0,'https://foreign.invalid/tag/v1.0.1','')):
            with self.assertRaises(release_owner.ReleaseError): release_owner.latest()

    def test_drifted_active_release_blocks_replacement(self):
        first = make_release(self.home / "source-1", "1.0.0")
        release_owner.install(first)
        current = (self.home / ".local/bin/pennix").resolve().parent
        (current / "references/owned").write_text("user change", encoding="utf-8")
        second = make_release(self.home / "source-2", "1.0.1")
        with self.assertRaises(release_owner.ReleaseError):
            release_owner.install(second)
        self.assertEqual((self.home / ".local/bin/pennix").resolve().parent, current)

    @unittest.skipUnless(hasattr(os, 'fork'), 'SIGKILL recovery targets POSIX')
    def test_sigkill_around_link_and_receipt_switch_recovers_with_fixed_new_release(self):
        for boundary in ['before-link', 'after-link', 'before-receipt', 'after-receipt']:
            with self.subTest(boundary=boundary):
                first = make_release(self.home / ('old-' + boundary), '1.0.0')
                second = make_release(self.home / ('new-' + boundary), '1.0.1')
                release_owner.install(first)
                releases, entry = release_owner._locations()
                replace = os.replace
                owned_replace = release_owner.owned_files.replace

                def switch(src, dst, *args, **kwargs):
                    if Path(dst) == entry and boundary == 'before-link':
                        os.kill(os.getpid(), signal.SIGKILL)
                    result = replace(src, dst, *args, **kwargs)
                    if Path(dst) == entry and boundary == 'after-link':
                        os.kill(os.getpid(), signal.SIGKILL)
                    return result

                def write(path, content, *args, **kwargs):
                    if path == release_owner._receipt_path() and boundary == 'before-receipt':
                        os.kill(os.getpid(), signal.SIGKILL)
                    result = owned_replace(path, content, *args, **kwargs)
                    if path == release_owner._receipt_path() and boundary == 'after-receipt':
                        os.kill(os.getpid(), signal.SIGKILL)
                    return result

                pid = os.fork()
                if pid == 0:
                    with patch.object(os, 'replace', side_effect=switch), patch.object(release_owner.owned_files, 'replace', side_effect=write):
                        release_owner.install(second)
                    os._exit(99)
                _, status = os.waitpid(pid, 0)
                self.assertTrue(os.WIFSIGNALED(status))
                self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
                self.assertTrue(release_owner._switch_path().exists())
                with self.assertRaisesRegex(release_owner.ReleaseError, '固定新发行'):
                    release_owner.install(first)
                self.assertEqual(release_owner.install(second), 'current 1.0.1')
                self.assertEqual(release_owner._active_target(entry, releases), releases / '1.0.1')
                self.assertFalse(release_owner._switch_path().exists())
                self.assertEqual(release_owner.uninstall(), 'uninstalled')

    def test_inactive_complete_releases_are_cleaned_after_switch(self):
        release_owner.install(make_release(self.home / "source-1", "1.0.0"))
        releases = self.home / ".local/share/pennix-lifecycle/releases"
        make_release(releases / "0.9.0", "0.9.0")
        release_owner.install(make_release(self.home / "source-2", "1.0.1"))
        self.assertEqual([item.name for item in releases.iterdir()], ["1.0.1"])

    @unittest.skipUnless(hasattr(os, "fork"), "durable uninstall restart requires POSIX")
    def test_uninstall_restarts_before_and_after_each_durable_boundary(self):
        points = ["before-intent", "after-intent", "before-rename", "after-rename",
                  "before-unlink", "after-unlink", "before-receipt", "after-receipt",
                  "before-delete", "partial-delete", "after-delete", "before-clear", "after-clear"]
        for point in points:
            with self.subTest(point=point):
                release_owner.install(make_release(self.home / ("source-" + point), "1.0.0"))
                releases, entry = release_owner._locations()
                tombstone = releases / ".remove-1.0.0"
                replace, write = os.replace, release_owner.owned_files.replace
                unlink, remove = Path.unlink, release_owner.shutil.rmtree

                def write_crash(path, content, *args, **kwargs):
                    name = ("clear" if content is None else "intent") if path == release_owner._switch_path() else (
                        "receipt" if path == release_owner._receipt_path() and content is None else "")
                    if point == "before-" + name:
                        os._exit(73)
                    result = write(path, content, *args, **kwargs)
                    if point == "after-" + name:
                        os._exit(73)
                    return result

                def rename_crash(src, dst, *args, **kwargs):
                    if Path(dst) == tombstone and point == "before-rename":
                        os._exit(73)
                    result = replace(src, dst, *args, **kwargs)
                    if Path(dst) == tombstone and point == "after-rename":
                        os._exit(73)
                    return result

                def unlink_crash(path, *args, **kwargs):
                    if path == entry and point == "before-unlink":
                        os._exit(73)
                    result = unlink(path, *args, **kwargs)
                    if path == entry and point == "after-unlink":
                        os._exit(73)
                    return result

                def delete_crash(path, *args, **kwargs):
                    if Path(path) == tombstone:
                        if point == "before-delete":
                            os._exit(73)
                        if point == "partial-delete":
                            (tombstone / "scripts/owned").unlink()
                            os._exit(73)
                    result = remove(path, *args, **kwargs)
                    if Path(path) == tombstone and point == "after-delete":
                        os._exit(73)
                    return result

                pid = os.fork()
                if pid == 0:
                    with patch.object(release_owner.owned_files, "replace", side_effect=write_crash), \
                            patch.object(os, "replace", side_effect=rename_crash), \
                            patch.object(Path, "unlink", unlink_crash), \
                            patch.object(release_owner.shutil, "rmtree", side_effect=delete_crash):
                        release_owner.uninstall()
                    os._exit(99)
                _, status = os.waitpid(pid, 0)
                self.assertEqual(os.waitstatus_to_exitcode(status), 73)
                self.assertIn(release_owner.uninstall(), {"absent", "uninstalled"})
                self.assertFalse(entry.exists() or entry.is_symlink())
                self.assertFalse(tombstone.exists())
                self.assertFalse(release_owner._receipt_path().exists())
                self.assertFalse(release_owner._switch_path().exists())

    def test_uninstall_does_not_overwrite_changed_tombstone_entry_or_receipt(self):
        release_owner.install(make_release(self.home / "source", "1.0.0"))
        releases, entry = release_owner._locations()
        with patch.object(release_owner.shutil, "rmtree", side_effect=OSError("interrupted deletion")):
            with self.assertRaises(OSError):
                release_owner.uninstall()
        tombstone = releases / ".remove-1.0.0"
        changed = tombstone / "scripts/owned"
        original = changed.read_bytes()
        changed.write_text("external")
        with self.assertRaisesRegex(release_owner.ReleaseError, "外部修改"):
            release_owner.uninstall()
        self.assertEqual(changed.read_text(), "external")
        changed.write_bytes(original)
        entry.write_text("external command")
        with self.assertRaisesRegex(release_owner.ReleaseError, "外部文件"):
            release_owner.uninstall()
        self.assertEqual(entry.read_text(), "external command")
        entry.unlink()
        release_owner.owned_files.replace(release_owner._receipt_path(),
            release_owner.owned_files.json_bytes({"schema": 1, "version": "9.0.0",
                "path": "external", "digest": "external"}), None)
        with self.assertRaisesRegex(release_owner.ReleaseError, "归属记录"):
            release_owner.uninstall()
        self.assertTrue(tombstone.exists())

    def test_missing_entry_without_uninstall_intent_does_not_report_absent(self):
        release_owner.install(make_release(self.home / "source", "1.0.0"))
        releases, entry = release_owner._locations()
        receipt = release_owner._receipt_path().read_bytes()
        entry.unlink()
        with self.assertRaisesRegex(release_owner.ReleaseError, "没有同次卸载意图"):
            release_owner.uninstall()
        self.assertEqual(release_owner._receipt_path().read_bytes(), receipt)
        self.assertTrue((releases / "1.0.0/pennix").exists())

    def test_standalone_owner_resumes_when_cli_and_private_runtime_are_unavailable(self):
        release_owner.install(make_release(self.home / "source", "1.0.0"))
        with patch.object(release_owner.shutil, "rmtree", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                release_owner.uninstall()
        _, entry = release_owner._locations()
        self.assertFalse(entry.exists() or entry.is_symlink())
        script = Path(__file__).resolve().parents[1] / "scripts/install_tool.py"
        command = [sys.executable, "-B", "-S", str(script), "uninstall"]
        rejected = subprocess.run(command, text=True, capture_output=True, timeout=10)
        self.assertEqual(rejected.returncode, 2)
        self.assertTrue(release_owner._switch_path().exists())
        completed = subprocess.run([*command, "--yes"], text=True, capture_output=True, timeout=10)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "uninstalled")
        self.assertFalse(release_owner._switch_path().exists())

    def test_standalone_uninstall_preserves_an_unfinished_component_journal(self):
        release_owner.install(make_release(self.home / "source", "1.0.0"))
        release_owner.apply_journal.start("apply", None, "a" * 64, None, [{
            "id": "example:install", "component": "example", "action": "install", "target": {}}])
        with self.assertRaisesRegex(release_owner.ReleaseError, "未完成 lifecycle 事务"):
            release_owner.uninstall()
        self.assertTrue((self.home / ".local/bin/pennix").exists())
        self.assertIsNone(release_owner.owned_files.read_json(release_owner._switch_path()))

    @unittest.skipUnless(hasattr(os, "fork"), "durable cleanup restart requires POSIX")
    def test_active_release_survives_partial_old_cleanup_and_same_release_resumes(self):
        old = make_release(self.home / "old", "1.0.0")
        new = make_release(self.home / "new", "1.0.1")
        release_owner.install(old)
        releases, entry = release_owner._locations()
        remove = release_owner.shutil.rmtree

        def interrupt(path, *args, **kwargs):
            if Path(path) == releases / "1.0.0":
                (Path(path) / "scripts/owned").unlink()
                os._exit(73)
            return remove(path, *args, **kwargs)

        pid = os.fork()
        if pid == 0:
            with patch.object(release_owner.shutil, "rmtree", side_effect=interrupt):
                release_owner.install(new)
            os._exit(99)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 73)
        self.assertEqual(release_owner._active_target(entry, releases), releases / "1.0.1")
        self.assertTrue(release_owner._switch_path().exists())
        with self.assertRaisesRegex(release_owner.ReleaseError, "固定新发行"):
            release_owner.install(old)
        self.assertEqual(release_owner.install(new), "current 1.0.1")
        self.assertEqual([item.name for item in releases.iterdir()], ["1.0.1"])
        self.assertFalse(release_owner._switch_path().exists())

    def test_cleanup_resume_preserves_changed_old_files_and_new_active_release(self):
        release_owner.install(make_release(self.home / "old", "1.0.0"))
        new = make_release(self.home / "new", "1.0.1")
        with patch.object(release_owner.shutil, "rmtree", side_effect=OSError("cleanup interrupted")):
            with self.assertRaisesRegex(release_owner.ReleaseError, "新发行已生效"):
                release_owner.install(new)
        releases, entry = release_owner._locations()
        changed = releases / "1.0.0/scripts/owned"
        changed.write_text("external")
        with self.assertRaisesRegex(release_owner.ReleaseError, "外部修改"):
            release_owner.install(new)
        self.assertEqual(changed.read_text(), "external")
        self.assertEqual(release_owner._active_target(entry, releases), releases / "1.0.1")
        self.assertTrue(release_owner._switch_path().exists())

    def test_unknown_resource_in_inactive_release_blocks_before_switch(self):
        release_owner.install(make_release(self.home / "source-1", "1.0.0"))
        releases = self.home / ".local/share/pennix-lifecycle/releases"
        stale = make_release(releases / "0.9.0", "0.9.0")
        (stale / "user-data").write_text("keep")
        with self.assertRaises(release_owner.ReleaseError):
            release_owner.install(make_release(self.home / "source-2", "1.0.1"))
        self.assertEqual((self.home / ".local/bin/pennix").resolve().parent.name, "1.0.0")
        self.assertTrue((stale / "user-data").exists())

    def test_old_installations_without_receipts_are_removed_only_after_switch(self):
        releases, entry = release_owner._locations()
        releases.mkdir(parents=True)
        entry.parent.mkdir(parents=True)
        for version in ("0.1.1", "0.1.6"):
            old = make_release(releases / version, version)
            (old / "VERSION").unlink()
            for name in (".gitignore", "README.md", "bootstrap.sh"):
                (old / name).write_text("old installation\n")
            (old / "tests").mkdir()
        entry.symlink_to(releases / "0.1.6/pennix")
        release_owner.install(make_release(self.home / "source", "0.2.0"))
        self.assertEqual(entry.resolve().parent.name, "0.2.0")
        self.assertEqual([item.name for item in releases.iterdir()], ["0.2.0"])

    def test_old_installation_with_extra_content_is_not_adopted(self):
        releases, entry = release_owner._locations()
        releases.mkdir(parents=True)
        entry.parent.mkdir(parents=True)
        old = make_release(releases / "0.1.6", "0.1.6")
        (old / "user-data").write_text("keep")
        entry.symlink_to(old / "pennix")
        with self.assertRaises(release_owner.ReleaseError):
            release_owner.install(make_release(self.home / "source", "0.2.0"))
        self.assertEqual(entry.resolve().parent, old)
        self.assertTrue((old / "user-data").exists())


if __name__ == "__main__":
    unittest.main()
