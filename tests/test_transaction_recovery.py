"""Restart at durable boundaries; every filesystem target is under an isolated HOME."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import apply_journal
import codex_config
import component_lock
import owned_files
import pennix


class TransactionRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "codex"
        self.home.mkdir()
        env = patch.dict(os.environ, {"HOME": str(self.root), "CODEX_HOME": str(self.home),
                                     "XDG_STATE_HOME": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)
        self.config = self.root / "workflow.config"
        self.config.write_text("fixture")
        self.lock = component_lock.path_for(self.config)
        self.target = {"source": "npm:example:latest", "version": "1.0", "sha256": "b" * 64}
        self.previous = {**self.target, "sha256": "a" * 64}
        self.sources = {"example": self.target["source"]}
        self.before = {"schema": 1, "components": {"example": self.previous}}
        component_lock.write(self.lock, self.before, self.sources)

    def args(self, active, resolution="completed"):
        return SimpleNamespace(transaction=active["transaction"], step=active["steps"][0]["id"],
            resolve=resolution, json=True, config_path=self.config, codex_home=self.home,
            component_lock_path=self.lock, component_lock_sources=self.sources,
            component_lock=component_lock.read(self.lock, self.sources),
            component_lock_snapshot=self.lock.read_bytes())

    def journal(self, component="example", action="upgrade", target=None):
        return apply_journal.start("update", component, apply_journal.digest(self.config),
            apply_journal.digest(self.lock), [{"id": component + ":" + action, "component": component,
                "action": action, "target": self.target if target is None else target}])

    def recover(self, args, components):
        with patch.object(pennix, "_load", return_value=(None, self.config, {"components": components})), \
                patch.object(pennix.config_model, "config_value", return_value=str(self.home)), \
                patch("sys.stdout", new_callable=io.StringIO):
            return pennix.cmd_recover(args)

    def test_tool_release_pending_does_not_invent_a_component_transaction(self):
        owned_files.replace(pennix.release_owner._switch_path(), owned_files.json_bytes({
            "schema": 1, "operation": "runtime", "version": "1.2.3"}), None)
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(pennix.cmd_recover(SimpleNamespace(resolve=None, json=True)), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["state"], "idle")
        self.assertIsNone(result["transaction"])
        self.assertEqual(result["tool_transaction"], {"state": "pending", "operation": "runtime",
                         "version": "1.2.3", "recover_with": "bootstrap.sh install --release v1.2.3"})
        plan = {"components": {}, "connections": {}}
        with patch.object(pennix, "_plan", return_value=plan), patch.object(pennix, "_emit"):
            self.assertEqual(pennix.cmd_check(SimpleNamespace(json=True)), 1)

    def test_collection_dependency_preflight_records_no_effect_before_any_owner_write(self):
        active = self.journal("pennix-skills")
        component = {"delivery": "collection", "presentation_runtime": {"fixture": True}}
        catalog = {"components": {"pennix-skills": component,
                                 **{key: {} for key in ("markitdown", "libreoffice", "poppler")}}}
        args = self.args(active)
        with patch.object(pennix, "_verify_inputs"), patch.object(pennix, "_delegation_preflight"), \
                patch.object(pennix, "_component_status", return_value={"state": "outdated"}), \
                patch.object(owned_files, "bind_target") as writer:
            with self.assertRaisesRegex(pennix.ComponentPreflightError, "前置未就绪"):
                pennix._journal_mutate(active, "pennix-skills:upgrade",
                    lambda: pennix._run_component(args, catalog, "pennix-skills", "upgrade"))
        writer.assert_not_called()
        step = pennix.apply_journal.read()["steps"][0]
        self.assertEqual((step["status"], step["observed"]), ("pending", {"effect": "none"}))

    def test_delegation_guard_records_pending_without_running_the_package_writer(self):
        active = self.journal("trellis-cli")
        with patch.object(pennix, "_verify_inputs"), \
                patch.object(pennix, "_delegation_preflight", side_effect=pennix.CliError("open delegation")), \
                patch.object(pennix.owner_engine, "component_operation") as writer:
            with self.assertRaisesRegex(pennix.CliError, "open delegation"):
                pennix._journal_mutate(active, "trellis-cli:upgrade", lambda:
                    pennix._run_component(self.args(active), {}, "trellis-cli", "upgrade"))
            writer.assert_not_called()
        self.assertEqual(apply_journal.read()["steps"][0]["status"], "pending")
        self.assertEqual(apply_journal.read()["steps"][0]["observed"],
                         {"trellis_package_writer": "may-have-run", "effect": "none"})

    def test_trellis_upgrade_requires_exact_previous_package_and_pre_writer_evidence(self):
        key = "trellis-cli"
        name = "@pennixrv/trellis"
        source = f"npm:{name}:beta"
        self.target = {**self.target, "source": source, "version": "2.0.0"}
        previous = {**self.previous, "source": source, "version": "1.0.0"}
        self.sources = {key: source}
        before = {"schema": 1, "components": {key: previous}}
        component_lock.write(self.lock, before, self.sources)
        step_id = f"{key}:upgrade"
        active = self.journal(key)
        with patch.object(apply_journal, "observe", side_effect=SystemExit), \
                patch.object(pennix.owner_engine, "component_operation") as writer:
            with self.assertRaises(SystemExit):
                pennix._journal_mutate(active, step_id, writer)
            writer.assert_not_called()
        active = apply_journal.read()
        self.assertEqual(active["steps"][0]["observed"], {"trellis_package_writer": "not-entered"})
        step = active["steps"][0]
        archive = self.root / "previous.tgz"
        prefix = self.root / "prefix"
        package = prefix / "lib/node_modules" / name
        package.mkdir(parents=True)
        body = json.dumps({"name": name, "version": previous["version"]}).encode()
        with tarfile.open(archive, "w:gz") as bundle:
            entry = tarfile.TarInfo("package/package.json")
            entry.size = len(body)
            bundle.addfile(entry, io.BytesIO(body))
        metadata = package / "package.json"
        metadata.write_bytes(body)
        component = {"lock_source": source, "delivery": "package", "probe": "trellis",
                     "package": {"source": "npm", "name": name, "prefix": str(prefix)}}
        identity = {"manager": "npm", "name": name, "version": previous["version"]}
        receipt = {"version": previous["version"]}
        with patch.object(pennix.owner_engine, "package_identity", return_value=identity) as native, \
                patch.object(pennix.owner_engine, "_package_receipt", return_value=receipt) as owner, \
                patch.object(pennix.candidates, "resolve", return_value={"path": archive}), \
                patch.object(pennix.candidates, "lock_entry", return_value=previous) as fixed:
            for failure, mock, value in (
                    ("实装 npm 包与旧锁不同", native, {**identity, "version": "2.0.0"}),
                    ("旧包归属回执缺失", owner, None),
                    ("官方 npm 旧工件与原锁不符", fixed, {**previous, "sha256": "c" * 64})):
                original = mock.return_value
                mock.return_value = value
                with self.assertRaisesRegex(pennix.CliError, failure):
                    self.recover(self.args(active, "not-started"), {key: component})
                self.assertEqual(apply_journal.read()["steps"][0], step)
                mock.return_value = original
            metadata.write_bytes(b"tampered")
            with self.assertRaisesRegex(pennix.CliError, "installed files differ"):
                self.recover(self.args(active, "not-started"), {key: component})
            self.assertEqual(apply_journal.read()["steps"][0], step)
            metadata.write_bytes(body)
            for mode in ("pre-writer", "possible-writer", "legacy-unknown"):
                with self.subTest(mode=mode):
                    if mode == "possible-writer":
                        active = apply_journal.started(apply_journal.read(), step_id,
                            observed={"trellis_package_writer": "may-have-run"})
                        with self.assertRaisesRegex(pennix.CliError, "不能释放 unknown"):
                            self.recover(self.args(active, "not-started"), {key: component})
                        self.assertEqual(apply_journal.read(), active)
                        continue
                    if mode == "legacy-unknown":
                        active = apply_journal.started(apply_journal.read(), step_id, observed={})
                        active = apply_journal.rejected(active, step_id, "unknown")
                    self.assertEqual(self.recover(self.args(active, "not-started"), {key: component}), 0)
        recovered = apply_journal.read()
        self.assertEqual(recovered["transaction"], active["transaction"])
        self.assertEqual(recovered["steps"][0]["status"], "pending")
        self.assertEqual(recovered["steps"][0]["target"], self.target)
        self.assertEqual(component_lock.read(self.lock, self.sources), before)

    def test_aur_pre_writer_and_legacy_recovery_do_not_replay_or_change_the_lock(self):
        key, name = "codex-cli", "openai-codex-bin"
        source = f"aur:{name}"
        self.previous = {"source": source, "version": "0.177.4-1"}
        self.target = {"source": source, "version": "0.178.0-1", "ref": "a" * 40}
        self.sources = {key: source}
        before = {"schema": 1, "components": {key: self.previous}}
        component_lock.write(self.lock, before, self.sources)
        active = self.journal(key)
        step_id = f"{key}:upgrade"
        component = {"lock_source": source, "delivery": "package", "probe": "codex",
                     "package": {"source": "aur", "name": name}}
        identity = {"manager": "pacman", "name": name, "version": "0.177.4-1", "probe_version": "0.177.4"}
        receipt = {"version": "0.177.4", "target": owned_files.target_identity()}
        with patch.object(pennix.owner_engine, "arch_reconcile_identity", return_value=identity), \
                patch.object(pennix.owner_engine, "_package_receipt", return_value=receipt), \
                patch.object(pennix.update_inventory, "run", return_value=SimpleNamespace(returncode=0, stderr="")), \
                patch.object(pennix.arch_recovery, "verify_legacy_aur_no_writer") as audit, \
                patch.object(pennix, "_run_component") as writer:
            active = apply_journal.started(active, step_id, observed={"aur_package_writer": "may-have-run"})
            with self.assertRaisesRegex(pennix.CliError, "不能证明未进入"):
                self.recover(self.args(active, "not-started"), {key: component})
            self.assertEqual(apply_journal.read(), active)
            active = apply_journal.started(active, step_id, observed={"aur_package_writer": "not-entered"})
            self.assertEqual(self.recover(self.args(active, "not-started"), {key: component}), 0)
            audit.assert_not_called()
            active = apply_journal.started(apply_journal.read(), step_id, observed={})
            active = apply_journal.rejected(active, step_id, "unknown")
            audit.side_effect = pennix.arch_recovery.ArchCommitError("missing audit")
            with self.assertRaisesRegex(pennix.CliError, "missing audit"):
                self.recover(self.args(active, "not-started"), {key: component})
            self.assertEqual(apply_journal.read(), active)
            audit.side_effect = None
            self.assertEqual(self.recover(self.args(active, "not-started"), {key: component}), 0)
            audit.assert_called_with(name, "0.177.4-1")
            writer.assert_not_called()
        self.assertEqual(apply_journal.read()["steps"][0]["status"], "pending")
        self.assertEqual(apply_journal.read()["steps"][0]["target"], self.target)
        self.assertEqual(component_lock.read(self.lock, self.sources), before)

    def test_legacy_aur_log_requires_previous_install_and_rejects_incomplete_writes(self):
        name = "openai-codex-bin"
        installed = ("[2026-12-13T02:54:53+0000] [ALPM] upgraded "
                     f"{name} (0.175.0-1 -> 0.177.4-1)\n")
        unrelated = "[2026-12-16T02:10:32+0000] [ALPM] upgraded pnpm (12.28.0-1 -> 12.29.0-1)\n"
        attempted = ("[2026-12-16T02:35:59+0000] [PACMAN] Running "
                     f"'pacman -U --needed /tmp/pennix-update/aur-source/{name}-0.178.0-1-x86_64.pkg.tar.zst'\n")
        same_version_write = (f"[2026-12-16T02:35:59+0000] [ALPM] reinstalled {name} (0.177.4-1)\n")
        verify = pennix.arch_recovery.legacy_aur_log_anchor
        stamp = int(pennix.arch_recovery.datetime.fromisoformat("2026-12-13T02:54:53+00:00").timestamp())
        verify(installed + unrelated, name, "0.177.4-1", stamp)
        for log in (unrelated, installed + installed, installed + attempted, installed + same_version_write):
            with self.subTest(log=log), self.assertRaises(pennix.arch_recovery.ArchCommitError):
                verify(log, name, "0.177.4-1", stamp)

    def test_direct_aur_write_fence_distinguishes_build_from_package_commit(self):
        key = "codex-cli"
        step_id = f"{key}:upgrade"
        active = self.journal(key)
        catalog = {"components": {key: {"delivery": "package", "package": {"source": "aur"}}}}

        def package_writer(args, *_):
            observed = lambda: apply_journal.step(apply_journal.read(), step_id)["observed"]
            self.assertEqual(observed()["aur_package_writer"], "not-entered")
            args.before_aur_install()
            self.assertEqual(observed()["aur_package_writer"], "may-have-run")
            raise KeyboardInterrupt()

        with patch.object(pennix, "_verify_inputs"), patch.object(pennix, "_delegation_preflight"), \
                patch.object(pennix.owned_files, "bind_target"), patch.object(pennix.owner_engine, "component_operation",
                                                                           side_effect=package_writer):
            with self.assertRaises(KeyboardInterrupt):
                pennix._journal_mutate(active, step_id, lambda: pennix._run_component(
                    self.args(active), catalog, key, "upgrade", candidate={"path": "/not-used"}))
        self.assertEqual(apply_journal.read()["steps"][0]["observed"],
                         {"effect": "unknown", "aur_package_writer": "may-have-run"})

    def test_direct_aoe_upgrade_preserves_the_writer_fence_with_its_pending_native_tail(self):
        key = "aoe"
        step_id = key + ":upgrade"
        steps = [{"id": step_id, "component": key, "action": "upgrade", "target": self.target},
                 {"id": key + ":configure", "component": key, "action": "configure", "target": {}}]
        active = apply_journal.start("update", key, apply_journal.digest(self.config), apply_journal.digest(self.lock), steps)
        catalog = {"components": {key: {"delivery": "package", "package": {"source": "aur"},
                    "native_config": {"owner": key, "select": "PENNIX_AOE_HOOKS"}}}}

        def package_writer(args, *_):
            self.assertEqual(apply_journal.step(apply_journal.read(), step_id)["observed"]["aur_package_writer"], "not-entered")
            args.before_aur_install()
            self.assertEqual(apply_journal.step(apply_journal.read(), step_id)["observed"]["aur_package_writer"], "may-have-run")
            raise KeyboardInterrupt()

        with patch.object(pennix, "_verify_inputs"), patch.object(pennix, "_delegation_preflight"), \
                patch.object(pennix.owned_files, "bind_target"), \
                patch.object(pennix.owner_engine, "component_operation", side_effect=package_writer):
            with self.assertRaises(KeyboardInterrupt):
                pennix._journal_mutate(active, step_id, lambda: pennix._run_component(
                    self.args(active), catalog, key, "upgrade", candidate={"path": "/not-used"}))
        self.assertTrue(pennix._is_direct_aur_upgrade(apply_journal.read(), apply_journal.read()["steps"][0], catalog))
        apply_journal.started(apply_journal.read(), key + ":configure")
        self.assertFalse(pennix._is_direct_aur_upgrade(apply_journal.read(), apply_journal.read()["steps"][0], catalog))

    def test_aoe_not_started_recovery_preserves_the_pending_native_tail(self):
        key, name = "aoe", "aoe"
        source = f"aur:{name}"
        self.previous = {"source": source, "version": "1.0-1"}
        self.target = {"source": source, "version": "2.0-1", "ref": "a" * 40}
        self.sources = {key: source}
        before = {"schema": 1, "components": {key: self.previous}}
        component_lock.write(self.lock, before, self.sources)
        steps = [{"id": key + ":upgrade", "component": key, "action": "upgrade", "target": self.target},
                 {"id": key + ":configure", "component": key, "action": "configure", "target": {}}]
        active = apply_journal.start("update", key, apply_journal.digest(self.config), apply_journal.digest(self.lock), steps)
        active = apply_journal.started(active, key + ":upgrade", observed={"aur_package_writer": "not-entered"})
        component = {"lock_source": source, "delivery": "package", "probe": key,
                     "package": {"source": "aur", "name": name},
                     "native_config": {"owner": key, "select": "PENNIX_AOE_HOOKS"}}
        identity = {"manager": "pacman", "name": name, "version": "1.0-1", "probe_version": "1.0"}
        receipt = {"version": "1.0", "target": owned_files.target_identity()}
        with patch.object(pennix.owner_engine, "arch_reconcile_identity", return_value=identity), \
                patch.object(pennix.owner_engine, "_package_receipt", return_value=receipt), \
                patch.object(pennix.update_inventory, "run", return_value=SimpleNamespace(returncode=0, stderr="")), \
                patch.object(pennix, "_run_component") as writer:
            self.assertEqual(self.recover(self.args(active, "not-started"), {key: component}), 0)
            writer.assert_not_called()
        recovered = apply_journal.read()
        self.assertEqual([step["status"] for step in recovered["steps"]], ["pending", "pending"])
        self.assertEqual(recovered["steps"][1], active["steps"][1])
        self.assertEqual(component_lock.read(self.lock, self.sources), before)

    def test_native_configuration_can_be_acknowledged_after_effect_without_replaying_it(self):
        key = "example"
        self.before["components"][key] = self.target
        component_lock.write(self.lock, self.before, self.sources)
        steps = [{"id": key + ":install", "component": key, "action": "install", "target": self.target},
                 {"id": key + ":configure", "component": key, "action": "configure", "target": {}}]
        active = apply_journal.start("apply", key, apply_journal.digest(self.config), apply_journal.digest(self.lock), steps)
        active = apply_journal.verified(active, key + ":install")
        active = apply_journal.started(active, key + ":configure")
        args = self.args(active)
        args.step = key + ":configure"
        component = {"delivery": "package", "native_config": {"owner": "codegraph", "select": "PENNIX_CODEGRAPH"}}
        with patch.object(pennix, "_load", return_value=(None, self.config, {"components": {key: component}})), \
                patch.object(pennix.config_model, "config_value", side_effect=lambda _, name:
                    "y" if name == "PENNIX_CODEGRAPH" else str(self.home)), \
                patch.object(pennix.config_model, "selected_components", return_value={key}), \
                patch.object(pennix.owner_engine, "probe_component", return_value=("match", "1.0")), \
                patch.object(pennix.owner_engine, "package_owned", return_value=True), \
                patch.object(pennix.native_integrations, "inspect", return_value={"state": "drifted", "owned": True}) as inspect, \
                patch.object(pennix, "_run_component", side_effect=AssertionError("unknown mutation must not replay")), \
                patch("sys.stdout", new_callable=io.StringIO):
            with self.assertRaisesRegex(pennix.CliError, "后置条件未证明"):
                pennix.cmd_recover(args)
            self.assertEqual(apply_journal.read(), active)
            inspect.return_value = {"state": "current", "owned": True}
            self.assertEqual(pennix.cmd_recover(args), 0)
            self.assertIsNone(apply_journal.read())

    @unittest.skipUnless(hasattr(os, "fork"), "durable restart requires POSIX")
    def test_lock_write_and_checkpoint_restart_at_every_publication(self):
        for operation in ("intent", "lock", "checkpoint", "verified"):
            for boundary in ("before", "after"):
                with self.subTest(operation=operation, boundary=boundary):
                    component_lock.write(self.lock, self.before, self.sources)
                    active = self.journal()
                    args = self.args(active)
                    args.component_lock = {"schema": 1, "components": {"example": self.target}}
                    prepare, write = apply_journal.prepare_lock, owned_files.replace
                    checkpoint, verified = apply_journal.checkpoint_lock, apply_journal.verified

                    def interrupt(name, call, *values, **kwargs):
                        if name == operation and boundary == "before":
                            os._exit(73)
                        result = call(*values, **kwargs)
                        if name == operation and boundary == "after":
                            os._exit(73)
                        return result

                    pid = os.fork()
                    if pid == 0:
                        with patch.object(apply_journal, "prepare_lock",
                                side_effect=lambda *a, **k: interrupt("intent", prepare, *a, **k)), \
                                patch.object(owned_files, "replace", side_effect=lambda path, *a, **k:
                                    interrupt("lock", write, path, *a, **k) if path == self.lock else write(path, *a, **k)), \
                                patch.object(apply_journal, "checkpoint_lock",
                                    side_effect=lambda *a, **k: interrupt("checkpoint", checkpoint, *a, **k)), \
                                patch.object(apply_journal, "verified",
                                    side_effect=lambda *a, **k: interrupt("verified", verified, *a, **k)):
                            pennix._journal_mutate(active, args.step, lambda: pennix._write_lock(args))
                        os._exit(99)
                    _, status = os.waitpid(pid, 0)
                    self.assertEqual(os.waitstatus_to_exitcode(status), 73)
                    saved = apply_journal.read()
                    same = apply_journal.recover_lock(saved, self.lock)
                    self.assertEqual(same["transaction"], active["transaction"])
                    self.assertEqual(same["lock_digest"], apply_journal.digest(self.lock))
                    self.assertNotIn("lock_write", same["steps"][0]["observed"] or {})
                    self.assertEqual(self.lock.read_bytes(), owned_files.json_bytes(
                        self.before if operation == "intent" or operation == "lock" and boundary == "before"
                        else args.component_lock))
                    if not apply_journal.complete(same):
                        apply_journal.verified(same, args.step)
                    apply_journal.clear()

    def test_lock_intent_survives_failure_but_rejects_external_bytes_or_other_path(self):
        active = apply_journal.started(self.journal(), "example:upgrade")
        args = self.args(active)
        args.component_lock = {"schema": 1, "components": {"example": self.target}}
        with patch.object(apply_journal, "checkpoint_lock", side_effect=OSError("lost checkpoint")):
            with self.assertRaises(OSError):
                pennix._journal_mutate(apply_journal.rejected(active, args.step, "none"),
                    args.step, lambda: pennix._write_lock(args))
        active = apply_journal.read()
        self.assertIn("lock_write", active["steps"][0]["observed"])
        with self.assertRaises(apply_journal.JournalError):
            apply_journal.recover_lock(active, self.root / "other.lock")
        self.lock.write_bytes(b"external")
        with self.assertRaises(apply_journal.JournalError):
            apply_journal.recover_lock(active, self.lock)
        self.assertEqual(self.lock.read_bytes(), b"external")
        self.assertEqual(apply_journal.read(), active)

    def test_owned_same_version_npm_must_match_frozen_archive_bytes(self):
        prefix = self.root / "prefix"
        installed = prefix / "lib/node_modules/example"
        installed.mkdir(parents=True)
        package_json = b'{"name":"example","version":"1.0"}'
        (installed / "package.json").write_bytes(package_json)
        (installed / "bin.js").write_bytes(b"old artifact")
        archive = self.root / "target.tgz"
        with tarfile.open(archive, "w:gz") as bundle:
            for name, raw in {"package.json": package_json, "bin.js": b"desired artifact"}.items():
                info = tarfile.TarInfo("package/" + name)
                info.size = len(raw)
                bundle.addfile(info, io.BytesIO(raw))
        active = apply_journal.started(self.journal(), "example:upgrade")
        component = {"delivery": "package", "package": {"source": "npm", "name": "example"}}
        with patch.object(pennix, "_component_status", return_value={"state": "match", "ownership": "lifecycle"}), \
                patch.object(pennix.owner_engine, "_prefix", return_value=prefix), \
                patch.object(pennix.candidates, "resolve", return_value={"path": str(archive)}) as resolve:
            with self.assertRaisesRegex(pennix.owner_engine.BootstrapError, "differ"):
                self.recover(self.args(active), {"example": component})
            self.assertEqual(component_lock.read(self.lock, self.sources), self.before)
            self.assertEqual(apply_journal.read()["steps"][0]["status"], "started")
            (installed / "bin.js").write_bytes(b"desired artifact")
            self.assertEqual(self.recover(self.args(active), {"example": component}), 0)
            self.assertIsNone(apply_journal.read())
            self.assertEqual(component_lock.read(self.lock, self.sources)["components"]["example"], self.target)
            self.assertEqual(resolve.call_args.args[2], self.target)

    def test_codex_only_completed_is_verified_not_started_and_restored_remain_pending(self):
        for resolution in ("not-started", "restored", "completed"):
            with self.subTest(resolution=resolution):
                path = self.home / "config.toml"
                path.write_text('model = "before"\nforeign = "keep"\n')
                active = self.journal("codex-config", "configure", {})
                active = codex_config.prepare_journal(active, "codex-config:configure")
                apply_journal.started(active, "codex-config:configure")
                if resolution != "not-started":
                    record = owned_files.json_bytes({"schema": 3, "path": str(path),
                        "before": {"model": "before"}, "after": {"model": "after"}})
                    codex_config._commit(path, path.read_bytes(),
                        b'model = "after"\nforeign = "keep"\n', None, record)
                active = apply_journal.read()
                self.assertEqual(self.recover(self.args(active, resolution), {}), 0)
                saved = apply_journal.read()
                if resolution == "completed":
                    self.assertIsNone(saved)
                    self.assertIn('model = "after"', path.read_text())
                    continue
                self.assertEqual(saved["steps"][0]["status"], "pending")
                self.assertFalse(apply_journal.complete(saved))
                self.assertIn('model = "before"', path.read_text())
                self.assertIn('foreign = "keep"', path.read_text())
                # Settle only this fixture before creating the next independent transaction.
                apply_journal.verified(saved, "codex-config:configure")
                apply_journal.clear()

    def test_generic_not_started_is_not_a_successful_install(self):
        active = self.journal()
        self.assertEqual(self.recover(self.args(active, "not-started"), {}), 0)
        self.assertEqual(apply_journal.read()["steps"][0]["status"], "pending")
        self.assertFalse(apply_journal.complete(apply_journal.read()))

    def test_explicit_safe_rejection_close_does_not_claim_desired_state_was_applied(self):
        active = self.journal()
        args = self.args(active, "not-started")
        args.close_rejected = True
        self.assertEqual(self.recover(args, {}), 0)
        self.assertIsNone(apply_journal.read())
        archived = owned_files.read_json(owned_files.state_root() / "transactions" / (active["transaction"] + ".json"))
        self.assertFalse(apply_journal.complete(archived))
        self.assertEqual(archived["steps"][0]["observed"]["effect"], "none")

    def test_static_writes_can_recover_after_effect_before_verified_without_replay(self):
        engine = pennix.owner_engine
        component = {"delivery": "static"}
        for key in ("codex-agents", "tmux-config"):
            for operation in ("install", "uninstall"):
                with self.subTest(key=key, operation=operation):
                    if operation == "uninstall":
                        with patch.object(engine, "_template", return_value="exact static template\n"):
                            engine._operate_static(key, self.home, component, "install")
                    active = self.journal(key, operation, {})
                    args = self.args(active)
                    engine_args = SimpleNamespace(codex_home=self.home)
                    with patch.object(pennix, "_verify_inputs"), patch.object(pennix, "_delegation_preflight"), \
                            patch.object(pennix, "_args_for_engine", return_value=engine_args), \
                            patch.object(engine, "_template", return_value="exact static template\n"), \
                            patch.object(apply_journal, "verified", side_effect=KeyboardInterrupt):
                        with self.assertRaises(KeyboardInterrupt):
                            pennix._journal_mutate(active, active["steps"][0]["id"],
                                lambda: pennix._run_component(args, {"components": {key: component}}, key, operation))
                    interrupted = apply_journal.read()
                    self.assertEqual(interrupted["steps"][0]["status"], "started")
                    self.assertTrue(interrupted["steps"][0]["target"]["static_files"])
                    with patch.object(engine, "_operate_static", side_effect=AssertionError("must not replay")):
                        self.assertEqual(self.recover(self.args(interrupted), {key: component}), 0)
                    self.assertIsNone(apply_journal.read())
                    if operation == "install":
                        with patch.object(engine, "_template", return_value="exact static template\n"):
                            engine._operate_static(key, self.home, component, "uninstall")

    def test_verified_static_rejection_can_be_closed_later_after_rechecking_the_original_bytes(self):
        for resolution in ("restored", "not-started"):
            active = self.journal("codex-agents", "install", {"static_protocol": 1,
                "static_files": [{"path": str(self.home / "AGENTS.md"), "before": None, "after": "c" * 64}]})
            apply_journal.started(active, "codex-agents:install")
            self.assertEqual(self.recover(self.args(apply_journal.read(), resolution),
                                         {"codex-agents": {"delivery": "static"}}), 0)
            saved = apply_journal.read()
            args = self.args(saved, resolution)
            args.close_rejected = True
            target = self.home / "AGENTS.md"
            target.write_text("external change")
            with self.assertRaisesRegex(pennix.owner_engine.BootstrapError, "原写入的完整前值"):
                self.recover(args, {"codex-agents": {"delivery": "static"}})
            self.assertEqual(apply_journal.read(), saved)
            target.unlink()
            self.assertEqual(self.recover(args, {"codex-agents": {"delivery": "static"}}), 0)
            self.assertIsNone(apply_journal.read())

    def test_static_unknown_or_changed_bytes_do_not_release_the_fence(self):
        engine = pennix.owner_engine
        active = self.journal("codex-agents", "install", {"static_protocol": 1,
            "static_files": [{"path": str(self.home / "AGENTS.md"), "before": None, "after": "c" * 64}]})
        active = apply_journal.started(active, active["steps"][0]["id"])
        (self.home / "AGENTS.md").write_text("unrelated changed bytes")
        before = apply_journal.path().read_bytes()
        for resolution in ("completed", "restored", "not-started"):
            with self.assertRaises(engine.BootstrapError):
                self.recover(self.args(active, resolution), {"codex-agents": {"delivery": "static"}})
            self.assertEqual(apply_journal.path().read_bytes(), before)
        self.assertEqual((self.home / "AGENTS.md").read_text(), "unrelated changed bytes")

    def test_equal_manual_agents_remain_external_until_explicit_adoption(self):
        engine = pennix.owner_engine
        path = self.home / "AGENTS.md"
        path.write_text("same template\n")
        with patch.object(engine, "_template", return_value="same template\n"):
            self.assertEqual(engine._static_state("codex-agents", self.home, {}), "drifted")
            for action in ("install", "upgrade", "uninstall"):
                with self.assertRaises(engine.BootstrapError):
                    engine._operate_static("codex-agents", self.home, {}, action)
                self.assertEqual(path.read_text(), "same template\n")
                self.assertFalse(engine._agents_receipt(path).exists())
            engine._operate_static("codex-agents", self.home, {}, "upgrade",
                                   hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(engine._static_state("codex-agents", self.home, {}), "current")
            engine._operate_static("codex-agents", self.home, {}, "uninstall")
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
