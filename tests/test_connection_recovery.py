"""L05: exact connection tails and effective configuration in isolated homes."""
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import _engine as engine
import apply_journal
import candidates
import config_model
import connection_owners
import native_integrations
import owned_files
import pennix
import update_inventory


class ConnectionRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        env = patch.dict(os.environ, {"HOME": str(self.root), "CODEX_HOME": str(self.root / "codex"),
            **{f"XDG_{key}_HOME": str(self.root / key.lower()) for key in ("CONFIG", "STATE", "DATA", "CACHE")}})
        env.start()
        self.addCleanup(env.stop)
        self.config = config_model.init()
        self.kconf, _ = config_model.load(str(self.config))
        self.home = self.root / "codex"
        self.home.mkdir()
        self.kconf.syms["PENNIX_CODEX_HOME"].set_value(str(self.home))
        config_model.write(self.kconf, self.config)

    def siyuan_helper(self):
        helper = self.root / ".agents/skills/pennix-skills/pennix-siyuan-knowledge/scripts/mcp_headers.py"
        helper.parent.mkdir(parents=True)
        helper.write_text('print(\'{"url":"http://127.0.0.1:6806/mcp"}\')\n')
        return helper

    def test_siyuan_reports_both_local_effects_and_preserves_foreign_fields(self):
        self.siyuan_helper()
        spec = {"values": {}, "secrets": {}}
        with patch.object(connection_owners, "_command", return_value=["fixture-owner"]), \
                patch.object(connection_owners, "_run",
                    return_value={"state": "current", "owned": True, "effect": "none"}):
            self.assertEqual(connection_owners.apply_target("siyuan", spec, self.kconf,
                self.home, self.root / "secrets", "configure"), "changed")
            self.assertEqual(connection_owners.apply_target("siyuan", spec, self.kconf,
                self.home, self.root / "secrets", "configure"), "no-op")
        path = self.home / "config.toml"
        path.write_text(path.read_text() + '\n[mcp_servers.siyuan.env]\nEXTERNAL = "keep"\n')
        with patch.object(connection_owners, "_command", return_value=["fixture-owner"]), \
                patch.object(connection_owners, "_run",
                    return_value={"state": "absent", "owned": False, "effect": "none"}):
            self.assertEqual(connection_owners.apply_target("siyuan", spec, self.kconf,
                self.home, self.root / "secrets", "unconfigure"), "changed")
        status = native_integrations.inspect("siyuan", self.home, enabled=False)
        self.assertEqual((status["state"], status["owned"]), ("external", False))
        self.assertIn('EXTERNAL = "keep"', path.read_text())
        self.assertNotIn("http_headers_helper", path.read_text())

    def test_unconfigure_recovery_accepts_only_withdrawn_ownership_and_retained_external_fields(self):
        self.siyuan_helper()
        native_integrations.apply("siyuan", self.home)
        path = self.home / "config.toml"
        path.write_text(path.read_text() + '\n[mcp_servers.siyuan.env]\nEXTERNAL = "keep"\n')
        native_integrations.unconfigure("siyuan", self.home)
        active = apply_journal.start("apply", None, apply_journal.digest(self.config), None, [
            {"id": "connection:siyuan:unconfigure", "component": "connection:siyuan",
             "action": "unconfigure", "target": {}}])
        apply_journal.unknown(active, "connection:siyuan:unconfigure")
        args = pennix.parser().parse_args(["recover", "--transaction", active["transaction"],
            "--step", "connection:siyuan:unconfigure", "--resolve", "completed", "--json"])
        with patch.object(connection_owners, "inspect_target", return_value={"state": "missing", "owned": False}), \
                patch.object(pennix, "_emit"):
            self.assertEqual(pennix.cmd_recover(args), 0)
        self.assertIsNone(apply_journal.read())
        self.assertIn('EXTERNAL = "keep"', path.read_text())

    def test_second_owner_failure_keeps_unknown_in_the_same_journal(self):
        step = {"id": "connection:siyuan:configure", "component": "connection:siyuan",
                "action": "configure", "target": {}}
        active = apply_journal.start("apply", None, apply_journal.digest(self.config), None, [step])
        with patch.object(connection_owners, "_command", return_value=["fixture-owner"]), \
                patch.object(connection_owners, "_run",
                    return_value={"state": "current", "owned": True, "effect": "changed"}), \
                patch.object(native_integrations, "apply", side_effect=OSError("second owner failed")):
            with self.assertRaisesRegex(OSError, "second owner"):
                pennix._journal_mutate(active, step["id"], lambda:
                    connection_owners.apply_target("siyuan", {"values": {}, "secrets": {}},
                        self.kconf, self.home, self.root / "secrets", "configure"))
        saved = apply_journal.read()
        self.assertEqual(saved["transaction"], active["transaction"])
        self.assertEqual(saved["steps"][0]["status"], "unknown")
        self.assertFalse(apply_journal.complete(saved))

    def test_metadata_timeout_blocks_only_the_siyuan_target(self):
        self.siyuan_helper()
        native_integrations.apply("siyuan", self.home)
        before = (self.home / "config.toml").read_bytes()
        spec = {"select": "SELECT", "owner": "fixture", "component": "owner",
                "command": ["fixture-owner"], "values": {}, "secrets": {}}
        catalog = {"configuration_targets": {"siyuan": spec, "other": spec}}
        with patch.object(config_model, "config_value", side_effect=lambda _, key: "y" if key == "SELECT" else "n"), \
                patch.object(connection_owners, "_command", return_value=["fixture-owner"]), \
                patch.object(connection_owners, "_run", return_value={"state": "current", "owned": True}), \
                patch.object(native_integrations.subprocess, "run",
                    side_effect=subprocess.TimeoutExpired(["fixture", "--metadata"], 15)):
            result = connection_owners.plan(self.kconf, catalog, self.home, self.root / "secrets")
        self.assertEqual(result["siyuan"]["action"], "blocked")
        self.assertEqual(result["other"]["action"], "keep")
        self.assertEqual((self.home / "config.toml").read_bytes(), before)

    def test_connection_input_digest_is_frozen_and_mismatch_is_rejected_before_native_write(self):
        inputs = connection_owners._desired_digest("fixture", {"url": "https://one.invalid"}, {})
        value = {"components": {"paseo-autostart": {"selected": False, "action": "keep", "runtime": {}}},
                 "side_effects": {"path": {"action": "keep"}}, "connections": {"fixture": {
                     "selected": True, "action": "configure", "inputs_digest": inputs}}}
        steps = pennix._apply_steps(value, SimpleNamespace(), {"components": {}})
        self.assertEqual(steps[0]["target"], {"inputs_digest": inputs})
        with patch.object(connection_owners, "_command", return_value=["fixture-owner"]), \
                patch.object(connection_owners, "_inputs", return_value=({"url": "https://two.invalid"}, {})), \
                patch.object(connection_owners, "_run") as run:
            with self.assertRaisesRegex(connection_owners.ConnectionError, "冻结候选") as error:
                connection_owners.apply_target("fixture", {}, self.kconf, self.home, self.root / "secrets",
                    "configure", expected_inputs_digest=inputs)
        self.assertEqual(error.exception.effect, "none")
        run.assert_not_called()

    def update_fixture(self, stack, key="cch-status"):
        args = pennix.parser().parse_args(["update", key, "--json"])
        target = {"source": "npm:fixture:latest", "version": "1.0.0", "sha256": "a" * 64}
        args.component_lock = {"components": {key: target}}
        args.component_lock_path = self.root / "components.lock.json"
        args.component_lock_path.write_text("fixed lock")
        component = {"delivery": "package", "lock_source": target["source"], "package": {"source": "npm"}}
        catalog = {"components": {key: component}, "configuration_targets": {"tail": {}}}
        stack.enter_context(patch.object(pennix, "_load", return_value=(self.kconf, self.config, catalog)))
        stack.enter_context(patch.object(config_model, "selected_components", return_value={key}))
        stack.enter_context(patch.object(config_model, "config_value", return_value=str(self.home)))
        stack.enter_context(patch.object(engine, "package_preflight"))
        stack.enter_context(patch.object(pennix, "_component_status",
            return_value={"state": "match", "ownership": "lifecycle"}))
        resolve = stack.enter_context(patch.object(candidates, "resolve", return_value=target))
        emit = stack.enter_context(patch.object(pennix, "_emit"))
        return args, target, resolve, emit

    def test_current_package_resumes_only_the_frozen_pending_connection(self):
        with ExitStack() as stack:
            args, target, resolve, emit = self.update_fixture(stack)
            active = apply_journal.start("update", "cch-status", apply_journal.digest(self.config),
                apply_journal.digest(args.component_lock_path), [
                    {"id": "cch-status:upgrade", "component": "cch-status", "action": "upgrade", "target": target},
                    {"id": "connection:tail:configure", "component": "connection:tail",
                     "action": "configure", "target": {"expected_sha256": "b" * 64}}])
            apply_journal.verified(active, "cch-status:upgrade")
            install = stack.enter_context(patch.object(pennix, "_run_component"))
            apply = stack.enter_context(patch.object(connection_owners, "apply_target", return_value="changed"))
            self.assertEqual(pennix.cmd_update(args), 0)
            install.assert_not_called()
            apply.assert_called_once()
            self.assertEqual(apply.call_args.kwargs["expected_sha256"], "b" * 64)
            self.assertEqual(apply.call_args.kwargs["operation_id"],
                             active["transaction"] + ":connection:tail:configure")
            self.assertEqual(resolve.call_args.args[2], target)
            self.assertIsNone(apply_journal.read())
            self.assertNotEqual(emit.call_args.args[0]["status"], "no-op")

    def test_unknown_connection_and_changed_package_candidate_preserve_original_transaction(self):
        for changed in (False, True):
            with self.subTest(changed=changed), ExitStack() as stack:
                args, target, resolve, _ = self.update_fixture(stack)
                active = apply_journal.start("update", "cch-status", apply_journal.digest(self.config),
                    apply_journal.digest(args.component_lock_path), [
                        {"id": "cch-status:upgrade", "component": "cch-status", "action": "upgrade", "target": target},
                        {"id": "connection:tail:configure", "component": "connection:tail",
                         "action": "configure", "target": {}}])
                active = apply_journal.verified(active, "cch-status:upgrade")
                apply_journal.unknown(active, "connection:tail:configure")
                before = apply_journal.path().read_bytes()
                if changed:
                    resolve.return_value = {**target, "sha256": "b" * 64}
                apply = stack.enter_context(patch.object(connection_owners, "apply_target"))
                with self.assertRaises(pennix.CliError):
                    pennix.cmd_update(args)
                apply.assert_not_called()
                self.assertEqual(apply_journal.path().read_bytes(), before)
                # Each subcase owns an independent fixture home/journal.
                apply_journal.path().unlink()

    def test_single_codex_upgrade_with_active_catalog_stops_before_confirmation_or_write(self):
        (self.home / "config.toml").write_text('model_catalog_json = "/synthetic/catalog.json"\n')
        with ExitStack() as stack:
            args, target, resolve, _ = self.update_fixture(stack, "codex-cli")
            resolve.return_value = {**target, "version": "2.0.0", "sha256": "b" * 64}
            stack.enter_context(patch("sys.stdin.isatty", return_value=True))
            stack.enter_context(patch("sys.stdout.isatty", return_value=True))
            start = stack.enter_context(patch.object(pennix, "_start_transaction"))
            install = stack.enter_context(patch.object(pennix, "_run_component"))
            with self.assertRaisesRegex(pennix.CliError, "活动模型目录"):
                pennix.cmd_update(args)
            start.assert_not_called()
            install.assert_not_called()
            self.assertIsNone(apply_journal.read())
            self.assertIn("synthetic", (self.home / "config.toml").read_text())

    def test_apply_admission_requires_an_actual_selected_catalog_checkpoint(self):
        path = self.home / "config.toml"
        path.write_text('model_catalog_json = "/synthetic/catalog.json"\n')
        args = SimpleNamespace(codex_home=self.home, kconf=self.kconf, component_lock={"components": {}})
        service = {"selected": False, "unit_state": "absent", "action": "keep", "run": False}
        value = {"components": {"codex-cli": {"selected": True, "action": "upgrade"},
            "codex-config": {}, "paseo-autostart": service}, "connections": {}}
        catalog = {"components": {"codex-cli": {}, "codex-config": {}}, "configuration_targets": {}}
        for selected, checkpoint in [(False, True), (True, False), (True, True)]:
            value["components"]["codex-config"] = {
                "selected": selected, "action": "keep", "catalog_checkpoint": checkpoint}
            with self.subTest(selected=selected, checkpoint=checkpoint):
                if selected and checkpoint:
                    pennix._validate_apply_plan(args, value, catalog)
                else:
                    with self.assertRaisesRegex(pennix.CliError, "活动模型目录"):
                        pennix._validate_apply_plan(args, value, catalog)
        path.write_text('foreign = "keep"\n')
        value["components"]["codex-config"] = {"selected": False}
        pennix._validate_apply_plan(args, value, catalog)

    def test_config_init_json_is_parseable_and_plain_output_stays_a_path(self):
        script = Path(pennix.__file__)
        for options in ([], ["--json"]):
            result = subprocess.run([sys.executable, "-B", str(script), "config", "init", *options],
                capture_output=True, text=True, check=True, env=dict(os.environ), timeout=30)
            self.assertEqual(json.loads(result.stdout)["config"] if options else result.stdout.strip(),
                             str(self.config))

    def test_empty_xdg_uses_home_and_relative_xdg_is_rejected_without_writing(self):
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": ""}):
            self.assertEqual(config_model.config_path(), self.root / ".config/pennix/workflow.config")
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": "relative"}):
            with self.assertRaises(owned_files.OwnershipError):
                config_model.init()
        self.assertFalse((Path.cwd() / "relative").exists())

    def test_external_npm_refusal_never_changes_user_prefix(self):
        component = {"delivery": "package", "package": {"source": "npm", "name": "fixture", "prefix": "$HOME/.local"}}
        with patch.object(engine.host, "detect_host", return_value={"supported": True, "installers": {"npm": "npm"}}), \
                patch.object(engine, "probe_component", return_value=("match", "1.0.0")), \
                patch.object(engine, "package_owned", return_value=False), \
                patch.object(engine, "package_identity"), \
                patch.object(engine, "_ensure_npm_prefix") as prefix:
            with self.assertRaisesRegex(engine.BootstrapError, "external"):
                engine.component_operation(SimpleNamespace(codex_home=self.home), {}, "fixture", component, "install")
        prefix.assert_not_called()

    def test_private_inventory_and_resolver_share_tag_filename_and_inner_package_identity(self):
        component = {"lock_source": "github-release:fixture/repo:pkg-*.tgz", "package": {
            "name": "fixture", "asset": {"repo": "fixture/repo", "name_prefix": "pkg-", "suffix": ".tgz"}}}
        release = {"tagName": "v1.2.3", "assets": [{"name": "pkg-1.2.3.tgz"}]}
        def download(command, **_):
            raw = json.dumps({"name": "fixture", "version": inner}).encode()
            with tarfile.open(command[-1], "w:gz") as output:
                info = tarfile.TarInfo("package/package.json")
                info.size = len(raw)
                output.addfile(info, io.BytesIO(raw))
            return subprocess.CompletedProcess(command, 0, "", "")
        with patch.object(candidates, "_gh_release", return_value=release), \
                patch.object(candidates, "_run", side_effect=download):
            inner = "1.2.3"
            inventory = update_inventory.available(component, None, {})
            resolved = candidates.resolve_release(component, self.root)
            self.assertEqual((inventory["version"], inventory["ref"]), (resolved["version"], resolved["ref"]))
            release["tagName"] = "v1.2.4"
            for operation in (lambda: update_inventory.available(component, None, {}),
                              lambda: candidates.resolve_release(component, self.root)):
                with self.assertRaisesRegex(candidates.CandidateError, "身份不一致"):
                    operation()
            release["tagName"] = "v1.2.3"
            inner = "1.2.4"
            with self.assertRaisesRegex(candidates.CandidateError, "package identity"):
                candidates.resolve_release(component, self.root)
            for invalid in (None, [{"name": None}], ["pkg-1.2.3.tgz"]):
                release["assets"] = invalid
                for operation in (lambda: update_inventory.available(component, None, {}),
                                  lambda: candidates.resolve_release(component, self.root)):
                    with self.assertRaisesRegex(candidates.CandidateError, "格式无效"):
                        operation()
