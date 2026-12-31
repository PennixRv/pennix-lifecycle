"""Preview admission uses isolated inputs and the same owners as execution."""
import copy
from contextlib import ExitStack
import hashlib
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
import host
import owned_files
import paseo_plugins
import pennix
import release_owner
import update_inventory


class PreviewAdmissionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = patch.dict(os.environ, {
            "HOME": str(self.root), "CODEX_HOME": str(self.root / "codex"),
            "XDG_STATE_HOME": str(self.root / "state"), "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data")})
        environment.start()
        self.addCleanup(environment.stop)
        self.component = {"id": "trellis-cli", "delivery": "package", "probe": "trellis",
                          "lock_source": "npm:@pennixrv/trellis:beta",
                          "package": {"source": "npm", "name": "@pennixrv/trellis", "prefix": "$HOME/.local"}}
        self.catalog = {"components": {"trellis-cli": self.component}, "configuration_targets": {}}
        self.config = self.root / "workflow.config"
        self.config.write_text("fixture config")
        self.kconf = SimpleNamespace(syms={})

    def load(self, args):
        args.kconf, args.config_path, args.codex_home = self.kconf, self.config, self.root / "codex"
        args.component_lock = {"schema": 1, "components": {}}
        args.component_lock_path = self.root / "components.lock.json"
        args.component_lock_sources = {"trellis-cli": self.component["lock_source"]}
        return self.kconf, self.config, copy.deepcopy(self.catalog)

    def plan_patches(self, stack, *, state="missing", installers=None):
        stack.enter_context(patch.object(pennix, "_load", side_effect=self.load))
        stack.enter_context(patch.object(config_model, "selected_components", return_value={"trellis-cli"}))
        def value(_, name):
            return {"PENNIX_CODEX_HOME": str(self.root / "codex"),
                    "PENNIX_PASEO_HOME": str(self.root / "paseo"),
                    "PENNIX_SECRETS_FILE": str(self.root / "secrets"),
                    "PENNIX_ADOPT_EXISTING_PACKAGES": "y"}.get(name, "n")
        stack.enter_context(patch.object(config_model, "config_value", side_effect=value))
        stack.enter_context(patch.object(config_model, "choice_value", return_value="off"))
        stack.enter_context(patch.object(pennix, "_component_status",
            side_effect=lambda *_: {"state": state, "ownership": "external"}))
        stack.enter_context(patch.object(engine, "package_lock_migration", return_value=None))
        stack.enter_context(patch.object(pennix.paseo_service, "inspect", return_value="absent"))
        stack.enter_context(patch.object(pennix, "_relay_plan", return_value=None))
        stack.enter_context(patch.object(host, "detect_host", return_value={
            "supported": True, "installers": {"npm": "npm"} if installers is None else installers}))

    def test_missing_installer_is_blocked_in_plan_and_before_apply_journal(self):
        with ExitStack() as stack:
            self.plan_patches(stack, installers={})
            start = stack.enter_context(patch.object(pennix, "_start_transaction"))
            args = pennix.parser().parse_args(["apply", "--json"])
            item = pennix._plan(args)["components"]["trellis-cli"]
            self.assertEqual((item["state"], item["action"]), ("blocked", "blocked"))
            self.assertIn("npm", item["detail"])
            with self.assertRaisesRegex(pennix.CliError, "组件预检失败"):
                pennix.cmd_apply(args)
            start.assert_not_called()
            self.assertIsNone(apply_journal.read())

    def test_scoped_npm_install_uses_only_its_owner_then_is_noop_without_tty(self):
        installed = False
        candidate = {"source": self.component["lock_source"], "version": "1.0.0", "sha256": "a" * 64}
        original_load = self.load

        def load(args):
            result = original_load(args)
            args.component_lock = pennix.component_lock.read(args.component_lock_path, args.component_lock_sources)
            return result

        def install(args, catalog, key, action, **kwargs):
            nonlocal installed
            self.assertEqual((key, action), ("trellis-cli", "install"))
            self.assertEqual(kwargs["candidate"], candidate)
            self.assertEqual([step["id"] for step in apply_journal.read()["steps"]], ["trellis-cli:install"])
            installed = True
            return "changed"

        with ExitStack() as stack:
            stack.enter_context(patch.object(pennix, "_load", side_effect=load))
            stack.enter_context(patch.object(config_model, "selected_components", return_value={"trellis-cli", "paseo-cli"}))
            stack.enter_context(patch.object(config_model, "config_value", return_value=str(self.root / "secrets")))
            stack.enter_context(patch.object(engine, "package_preflight"))
            stack.enter_context(patch.object(engine, "probe_component",
                side_effect=lambda *_: ("match", "1.0.0") if installed else ("missing", "")))
            stack.enter_context(patch.object(engine, "package_owned", side_effect=lambda *_a, **_kw: installed))
            stack.enter_context(patch.object(candidates, "resolve", return_value=candidate))
            owner = stack.enter_context(patch.object(pennix, "_run_component", side_effect=install))
            full = stack.enter_context(patch.object(pennix, "_plan", side_effect=AssertionError("unrelated full plan")))
            stack.enter_context(patch.object(pennix, "_emit"))
            args = pennix.parser().parse_args(["apply", "--component", "trellis-cli", "--json"])
            self.assertEqual(pennix.cmd_apply(args), 0)
            self.assertEqual(json.loads(args.component_lock_path.read_text())["components"]["trellis-cli"],
                             candidates.lock_entry(candidate))
            self.assertIsNone(apply_journal.read())
            self.assertEqual(pennix.cmd_apply(args), 0)
            owner.assert_called_once()
            full.assert_not_called()

    def test_scoped_install_rejects_external_arch_unready_dependencies_and_unknown_transaction(self):
        candidate = {"source": self.component["lock_source"], "version": "1.0.0", "sha256": "a" * 64}
        with ExitStack() as stack:
            self.plan_patches(stack)
            stack.enter_context(patch.object(engine, "package_preflight"))
            probe = stack.enter_context(patch.object(engine, "probe_component", return_value=("external", "1.0.0")))
            resolve = stack.enter_context(patch.object(candidates, "resolve", return_value=candidate))
            args = pennix.parser().parse_args(["apply", "--component", "trellis-cli", "--json"])
            with self.assertRaisesRegex(pennix.CliError, "拒绝现有状态"):
                pennix.cmd_apply(args)
            resolve.assert_not_called()
            probe.return_value = ("missing", "")
            with patch.object(engine, "_package_receipt", return_value={"version": "old"}):
                with self.assertRaisesRegex(pennix.CliError, "拒绝现有状态"):
                    pennix.cmd_apply(args)
            with patch.dict(pennix.DEPENDENCIES, {"trellis-cli": {"paseo-cli"}}):
                with self.assertRaisesRegex(pennix.CliError, "依赖未选择"):
                    pennix.cmd_apply(args)
            self.component["package"]["source"] = "official"
            with self.assertRaisesRegex(pennix.CliError, "仅用于 npm"):
                pennix.cmd_apply(args)
            self.component["package"]["source"] = "npm"
            pennix._scoped_package_plan(args)
            owned_files.bind_target(args.codex_home, register=True)
            active = apply_journal.start("apply", "trellis-cli", apply_journal.digest(self.config), None,
                [{"id": "trellis-cli:install", "component": "trellis-cli", "action": "install",
                  "target": candidates.lock_entry(candidate)}])
            apply_journal.unknown(active, "trellis-cli:install")
            with self.assertRaisesRegex(pennix.CliError, "结果未知"):
                pennix.cmd_apply(args)
            self.assertEqual(apply_journal.read()["steps"][0]["status"], "unknown")

    def test_scoped_install_resumes_only_pending_native_configuration(self):
        self.component["native_config"] = {"owner": "codegraph", "select": "PENNIX_CODEGRAPH"}
        installed = False
        fail_config = True
        original_load = self.load
        candidate = {"source": self.component["lock_source"], "version": "1.0.0", "sha256": "a" * 64}

        def load(args):
            result = original_load(args)
            args.component_lock = pennix.component_lock.read(args.component_lock_path, args.component_lock_sources)
            return result

        def operate(_args, _catalog, _key, action, **_kw):
            nonlocal installed
            if action == "install":
                installed = True
            elif fail_config:
                raise pennix.ComponentPreflightError("native owner not ready")
            return "changed"

        with ExitStack() as stack:
            stack.enter_context(patch.object(pennix, "_load", side_effect=load))
            stack.enter_context(patch.object(config_model, "selected_components", return_value={"trellis-cli"}))
            stack.enter_context(patch.object(config_model, "config_value",
                side_effect=lambda _, name: "y" if name == "PENNIX_CODEGRAPH" else str(self.root / "secrets")))
            stack.enter_context(patch.object(engine, "package_preflight"))
            stack.enter_context(patch.object(engine, "probe_component",
                side_effect=lambda *_: ("match", "1.0.0") if installed else ("missing", "")))
            stack.enter_context(patch.object(engine, "package_owned", side_effect=lambda *_a, **_kw: installed))
            stack.enter_context(patch.object(pennix, "_component_status", return_value={"state": "absent"}))
            stack.enter_context(patch.object(candidates, "resolve", return_value=candidate))
            owner = stack.enter_context(patch.object(pennix, "_run_component", side_effect=operate))
            stack.enter_context(patch.object(pennix, "_emit"))
            args = pennix.parser().parse_args(["apply", "--component", "trellis-cli", "--json"])
            with self.assertRaisesRegex(pennix.ComponentPreflightError, "native owner not ready"):
                pennix.cmd_apply(args)
            active = apply_journal.read()
            self.assertEqual([step["status"] for step in active["steps"]], ["verified", "pending"])
            self.config.write_text("changed input")
            with self.assertRaisesRegex(pennix.CliError, "输入已变化"):
                pennix.cmd_apply(args)
            self.assertEqual(apply_journal.read(), active)
            self.config.write_text("fixture config")
            fail_config = False
            self.assertEqual(pennix.cmd_apply(args), 0)
            self.assertEqual([call.args[3] for call in owner.call_args_list], ["install", "configure", "configure"])
            self.assertIsNone(apply_journal.read())

    def test_adoption_freezes_current_source_and_verifies_installed_bytes(self):
        root = self.root / ".local/lib/node_modules/@pennixrv/trellis"
        root.mkdir(parents=True)
        raw = b'{"name":"@pennixrv/trellis","version":"1.0.0"}'
        (root / "package.json").write_bytes(raw)
        archive = self.root / "package.tgz"
        with tarfile.open(archive, "w:gz") as output:
            info = tarfile.TarInfo("package/package.json")
            info.size = len(raw)
            output.addfile(info, io.BytesIO(raw))
        candidate = {"source": self.component["lock_source"], "version": "1.0.0",
                     "path": str(archive), "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}
        identity = {"manager": "npm", "name": "@pennixrv/trellis", "version": "1.0.0"}
        with ExitStack() as stack:
            self.plan_patches(stack, state="match")
            stack.enter_context(patch.object(engine, "package_identity", return_value=identity))
            resolve = stack.enter_context(patch.object(candidates, "resolve", return_value=candidate))
            stack.enter_context(patch.object(candidates, "resolve_npm", resolve))
            args = pennix.parser().parse_args(["plan", "--json"])
            value = pennix._plan(args)
            self.assertIn("no second exact-package confirmation",
                          value["side_effects"]["system_upgrade_approval"])
            item = value["components"]["trellis-cli"]
            self.assertEqual(item["action"], "adopt")
            self.assertEqual(item["candidate_target"], candidates.lock_entry(candidate))
            resolve.assert_called_once()
            self.assertEqual(resolve.call_args.args[2], {"version": "1.0.0"})
            steps = pennix._apply_steps(value, args, self.catalog)
            self.assertEqual(steps[0]["target"], item["candidate_target"])
            self.assertFalse((self.root / "components.lock.json").exists())
            (root / "package.json").write_text("external edit")
            item = pennix._plan(args)["components"]["trellis-cli"]
            self.assertEqual(item["action"], "blocked")
            self.assertIn("installed files differ", item["detail"])
            self.assertFalse((self.root / "components.lock.json").exists())
            (root / "package.json").write_bytes(raw)
            self.kconf.syms["PENNIX_ADOPT_EXISTING_PACKAGES"] = SimpleNamespace(tri_value=2)
            stack.enter_context(patch.object(engine, "probe_component", return_value=("match", "1.0.0")))
            stack.enter_context(patch.object(engine, "package_owned", return_value=False))
            stack.enter_context(patch.object(pennix, "_delegation_preflight"))
            stack.enter_context(patch.object(pennix.path_env, "apply", return_value="no-op"))
            native = stack.enter_context(patch.object(engine.subprocess, "run",
                                                      side_effect=AssertionError("adoption must not install")))
            stack.enter_context(patch.object(pennix, "_emit"))
            args = pennix.parser().parse_args(["apply", "--json"])
            self.assertEqual(pennix.cmd_apply(args), 0)
            self.assertEqual(json.loads(args.component_lock_path.read_bytes())["components"]["trellis-cli"],
                             candidates.lock_entry(candidate))
            self.assertEqual(engine._package_receipt("trellis-cli", self.component)["version"], "1.0.0")
            self.assertIsNone(apply_journal.read())
            native.assert_not_called()
        with patch.object(engine, "package_identity", return_value=identity):
            with self.assertRaisesRegex(engine.BootstrapError, "接管证明"):
                engine.verify_package_adoption(
                    {**self.component, "package": {"source": "aur", "name": "example"}}, candidate)

    def test_full_review_rejects_blocked_connections_and_missing_dependencies_before_noop(self):
        service = {"selected": False, "action": "keep", "unit_state": "absent", "run": False}
        for selected, connections, message in [
                ({"context-mode": {"selected": True, "action": "keep"}}, {}, "依赖未选择"),
                ({}, {"fixture": {"selected": True, "action": "blocked", "detail": "policy disabled"}}, "连接预检失败")]:
            with self.subTest(message=message):
                catalog = {"components": {"context-mode": {}},
                           "configuration_targets": {"fixture": {"component": "context-mode"}}}
                value = {"components": {**selected, "paseo-autostart": service},
                         "connections": connections, "side_effects": {}}
                # The connection owner exists; its blocked state, not a missing selection, is decisive.
                if connections:
                    value["components"]["context-mode"] = {"selected": True, "action": "keep"}
                    value["components"]["codex-cli"] = {"selected": True, "action": "keep"}
                with patch.object(pennix, "_apply_steps", side_effect=AssertionError("must not sign steps")):
                    with self.assertRaisesRegex(pennix.CliError, message):
                        pennix._reviewed_update_steps(value, SimpleNamespace(), catalog)
                self.assertIsNone(apply_journal.read())

    def test_selected_copilot_connections_prevent_host_uninstall_before_writes(self):
        self.catalog["configuration_targets"] = {
            "copilot-codegraph": {"component": "codegraph-cli", "host": "copilot-cli", "select": "CG"}}
        for enabled, owned in (("y", False), ("n", True)):
            with self.subTest(enabled=enabled), patch.object(pennix, "_load", side_effect=self.load), \
                    patch.object(config_model, "selected_components", return_value=set()), \
                    patch.object(config_model, "config_value", side_effect=lambda _, key:
                                 enabled if key == "CG" else str(self.root / key)), \
                    patch.object(pennix.connection_owners, "inspect_target",
                                 return_value={"state": "current", "owned": owned}), \
                    patch.object(pennix, "_open_transaction") as start:
                with self.assertRaisesRegex(pennix.CliError, "破坏已选择依赖"):
                    pennix.cmd_uninstall(pennix.parser().parse_args([
                        "uninstall", "copilot-cli", "--confirm", "copilot-cli"]))
                start.assert_not_called()

    def test_aur_source_maintenance_is_visible_without_claiming_built_or_installed(self):
        component = {"lock_source": "aur:example", "package": {"source": "aur", "name": "example"}}
        checkout = self.root / "aur-source"
        checkout.mkdir()
        (checkout / ".SRCINFO").write_text("pkgname = example\npkgver = 1\npkgrel = 1\n")
        for metadata, maintainer, orphaned, out_of_date in [
                ({"Maintainer": "fixture", "OutOfDate": None}, "fixture", False, None),
                ({"Maintainer": None, "OutOfDate": None}, None, True, None),
                ({"Maintainer": "fixture", "OutOfDate": 123}, "fixture", False, 123),
                ({}, "unknown", "unknown", "unknown"),
                ({"OutOfDate": 123}, "unknown", "unknown", 123),
                ({"Maintainer": "fixture"}, "fixture", False, "unknown")]:
            info = {"Name": "example", "Version": "1-1", **metadata}
            with self.subTest(metadata=metadata), \
                    patch.object(candidates, "_json", return_value={"results": [info]}), \
                    patch.object(candidates, "_git_head", return_value="a" * 40), \
                    patch.object(candidates, "_checkout_aur", return_value=checkout) as stage:
                item = update_inventory.available(component, {}, {})
                maintenance = item["maintenance"]
                self.assertEqual((maintenance["maintainer"], maintenance["orphaned"],
                                  maintenance["out_of_date"]), (maintainer, orphaned, out_of_date))
                self.assertIn("not a built or installed", maintenance["evidence"])
                self.assertNotIn("maintenance", candidates.lock_entry(item))
                selected = candidates.resolve_aur(component, self.root)
                self.assertEqual(selected["maintenance"], maintenance)
                self.assertIn(json.dumps(maintenance, sort_keys=True), selected["impact"])
                self.assertEqual(candidates.lock_entry(selected), candidates.lock_entry(item))
                stage.assert_called_once_with("example", "a" * 40, self.root)
                # A reviewed fixed target does not require a new RPC query.
                with patch.object(candidates, "_json", side_effect=AssertionError("no live RPC")):
                    self.assertEqual(candidates.resolve_aur(component, self.root, item)["maintenance"],
                                     maintenance)
                    locked = candidates.resolve_aur(component, self.root, candidates.lock_entry(item))
                    self.assertEqual(locked["maintenance"]["orphaned"], "unknown")

    def test_aur_maintenance_is_observation_not_lock_identity_and_still_rechecked(self):
        component = {"delivery": "package", "lock_source": "aur:example",
                     "package": {"source": "aur", "name": "example"}}
        catalog = {"components": {"example": component}}
        plan = {"components": {"example": {"state": "match", "ownership": "lifecycle"}},
                "connections": {}}
        info = {"Name": "example", "Version": "1-1", "Maintainer": None, "OutOfDate": 123}
        system = {"state": "current", "installed": {}, "upgrades": []}
        with patch.object(candidates, "_json", return_value={"results": [info]}), \
                patch.object(candidates, "_git_head", return_value="a" * 40) as head, \
                patch.object(update_inventory, "arch", return_value=system):
            item = update_inventory.available(component, {}, system)
            locks = {"example": candidates.lock_entry(item)}
            report = update_inventory.inspect(catalog, {"example"}, locks, plan, system_upgrade=False)
            self.assertEqual(report["components"]["example"]["state"], "current")
            args = SimpleNamespace(update_review={"system": system, "available": {"example": item}},
                                   component_lock={"components": locks})
            pennix._verify_update_candidates(args, catalog)
            head.return_value = "b" * 40
            report = update_inventory.inspect(catalog, {"example"}, locks, plan, system_upgrade=False)
            self.assertEqual(report["components"]["example"]["state"], "update")
            with self.assertRaisesRegex(pennix.CliError, "来源候选在确认期间改变"):
                pennix._verify_update_candidates(args, catalog)
            head.return_value = "a" * 40
            with patch.object(candidates, "_json", return_value={"results": [{**info, "OutOfDate": None}]}):
                report = update_inventory.inspect(catalog, {"example"}, locks, plan, system_upgrade=False)
                self.assertEqual(report["components"]["example"]["state"], "current")
                with self.assertRaisesRegex(pennix.CliError, "来源候选在确认期间改变"):
                    pennix._verify_update_candidates(args, catalog)

    def test_aur_invalid_identity_and_fixed_source_mismatch_still_reject(self):
        component = {"lock_source": "aur:example", "package": {"source": "aur", "name": "example"}}
        invalid = [{}, {"results": {}}, {"results": []}, {"results": [None]},
                   {"results": [{"Name": "different", "Version": "1-1"}]}]
        invalid.extend({"results": [{"Name": "example", "Version": version}]}
                       for version in (None, 2, "", " "))
        invalid.extend({"results": [{"Name": "example", "Version": "1-1", **metadata}]}
                       for metadata in ({"Maintainer": 123}, {"OutOfDate": "bad-timestamp"}))
        for info in invalid:
            with self.subTest(info=info), patch.object(candidates, "_json", return_value=info), \
                    patch.object(candidates, "_checkout_aur") as stage:
                with self.assertRaisesRegex(candidates.CandidateError, "metadata unavailable"):
                    update_inventory.available(component, {}, {})
                with self.assertRaisesRegex(candidates.CandidateError, "metadata unavailable"):
                    candidates.resolve_aur(component, self.root)
                stage.assert_not_called()
        checkout = self.root / "aur-source"
        checkout.mkdir()
        target = {"version": "1-1", "ref": "a" * 40}
        with patch.object(candidates, "_json", side_effect=AssertionError("no live RPC")), \
                patch.object(candidates, "_checkout_aur", return_value=checkout) as stage:
            with self.assertRaisesRegex(candidates.CandidateError, "identity is incomplete"):
                candidates.resolve_aur(component, self.root, {**target, "ref": "bad-ref"})
            stage.assert_not_called()
            for name, version in [("different", "1"), ("example", "2")]:
                (checkout / ".SRCINFO").write_text(
                    f"pkgname = {name}\npkgver = {version}\npkgrel = 1\n")
                with self.subTest(name=name, version=version), \
                        self.assertRaisesRegex(candidates.CandidateError, "RPC and fixed .SRCINFO differ"):
                    candidates.resolve_aur(component, self.root, target)

    def test_aur_helper_prerequisites_reject_before_clone_or_install(self):
        with patch.object(host, "package_managers", return_value={}), \
                patch.object(host.os, "getuid", return_value=1000), \
                patch.object(host.shutil, "which", return_value="/fixture/tool"), \
                patch.object(host.subprocess, "run",
                             return_value=subprocess.CompletedProcess([], 127)) as run:
            with self.assertRaisesRegex(RuntimeError, "base-devel/git"):
                host.ensure_aur_helper({"repo": "https://aur.archlinux.org/yay-bin.git", "ref": "a" * 40})
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], ["pacman", "-T", "base-devel", "git"])

    def test_fixed_arch_lane_uses_executor_admission_not_legacy_aur_helper(self):
        component = {"package": {"source": "aur"}}
        with patch.object(host, "detect_host", return_value={"supported": True, "installers": {}}), \
                patch.object(host, "aur_helper_preflight", side_effect=RuntimeError("missing legacy helper")) as helper:
            engine.package_preflight(component, native_arch=True)
            helper.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "missing legacy helper"):
                engine.package_preflight(component)
        self.component.update(lock_source="aur:fixture", package={"source": "aur", "name": "fixture"})
        with ExitStack() as stack:
            self.plan_patches(stack, installers={})
            helper = stack.enter_context(patch.object(host, "aur_helper_preflight",
                                                      side_effect=RuntimeError("missing legacy helper")))
            exact = pennix._plan(pennix.parser().parse_args(["update", "--all", "--plan"]))
            self.assertEqual(exact["components"]["trellis-cli"]["action"], "install")
            helper.assert_not_called()
            legacy = pennix._plan(pennix.parser().parse_args(["apply"]))
            self.assertEqual(legacy["components"]["trellis-cli"]["action"], "blocked")

    def test_unknown_kernel_evidence_never_defaults_to_supported_native(self):
        with patch.object(host, "read_os_release", return_value={"ID": "arch"}), \
                patch.object(host, "read_kernel_markers", return_value=""), \
                patch.object(host.platform, "machine", return_value="x86_64"):
            value = host.detect_host(which=lambda _: None)
            self.assertFalse(value["supported"])
            self.assertEqual(value["environment"], "unknown")

    def test_release_transport_failure_and_bad_version_have_distinct_next_steps(self):
        for code, output, message in [
                (6, "https://github.com/PennixRv/pennix-lifecycle/releases/latest", "公开发行查询失败"),
                (0, "https://github.com/PennixRv/pennix-lifecycle/releases/tag/not-a-version", "版本格式无效")]:
            with self.subTest(code=code), patch.object(candidates, "_run",
                    return_value=subprocess.CompletedProcess([], code, output)), \
                    patch.object(owned_files, "download") as download:
                with self.assertRaisesRegex(release_owner.ReleaseError, message):
                    release_owner.latest()
                download.assert_not_called()

    def test_update_help_names_taste_and_keeps_legacy_review_separate(self):
        output = io.StringIO()
        with patch("sys.stdout", output), self.assertRaises(SystemExit) as exit:
            pennix.parser().parse_args(["update", "--help"])
        self.assertEqual(exit.exception.code, 0)
        self.assertIn("gpt-with-taste", output.getvalue())
        self.assertIn("TTY", output.getvalue())
        with self.assertRaisesRegex(pennix.CliError, "没有可重审"):
            pennix.cmd_update_all(pennix.parser().parse_args(["update", "--all", "--review-system-changes"]))

    def test_plugin_update_issues_confirmation_only_for_actionable_state(self):
        spec = {"url": "https://example.invalid/plugin.git"}
        self.catalog["paseo_plugins"] = {"fixture-plugin": spec}
        desired = {"ref": "a" * 40, "enabled": True, "settings": {}}
        before = {"server": "fixture-server",
                  "plugin": {"ref": "b" * 40, "enabled": True, "registry": None, "settings": {}}}
        for state, profile, expected in [
                ("unselected", {}, "blocked"),
                ("current", {"fixture-plugin": desired}, "no-op"),
                ("update", {"fixture-plugin": desired}, "review-required")]:
            with self.subTest(state=state), ExitStack() as stack:
                stack.enter_context(patch.object(paseo_plugins, "profile_path", return_value=self.root / "profile"))
                stack.enter_context(patch.object(paseo_plugins, "load_profile", return_value=(b"{}", profile)))
                stack.enter_context(patch.object(config_model, "config_value", return_value=str(self.root / "paseo")))
                stack.enter_context(patch.object(paseo_plugins, "Native", return_value=lambda *_, **__: before))
                stack.enter_context(patch.object(paseo_plugins, "inspect", return_value=state))
                start = stack.enter_context(patch.object(pennix, "_start_transaction"))
                emit = stack.enter_context(patch.object(pennix, "_emit"))
                args = SimpleNamespace(plugin_action="update", component="fixture-plugin", confirm=None, json=True)
                self.assertEqual(paseo_plugins.command(args, self.load, pennix._verify_inputs,
                    pennix._write_lock, start, emit), 0)
                result = emit.call_args.args[0]
                self.assertEqual(result["status"], expected)
                self.assertEqual("confirm" in result, state == "update")
                if state != "unselected":
                    self.assertEqual(result["plugins"]["fixture-plugin"]["server"], "fixture-server")
                start.assert_not_called()

    def test_targeted_update_reviews_and_rechecks_the_actual_connection_steps(self):
        for key in ("context-mode", "codegraph-cli"):
            for answer in ("no", "yes", "changed", "non-tty"):
                with self.subTest(component=key, answer=answer), ExitStack() as stack:
                    component = {**self.component, "id": key}
                    target = {"source": component["lock_source"], "version": "2", "sha256": "b" * 64}
                    previous = {**target, "version": "1", "sha256": "a" * 64}
                    spec = {"host": "copilot-cli", "component": key, "select": "CONNECTION"}
                    catalog = {"components": {key: component}, "configuration_targets": {"copilot-target": spec}}
                    def load(args):
                        self.load(args)
                        args.component_lock["components"][key] = previous
                        return self.kconf, self.config, catalog
                    stack.enter_context(patch.object(pennix, "_load", side_effect=load))
                    stack.enter_context(patch.object(config_model, "selected_components", return_value={key}))
                    stack.enter_context(patch.object(config_model, "config_value", return_value="y"))
                    stack.enter_context(patch.object(engine, "package_preflight"))
                    stack.enter_context(patch.object(pennix, "_component_status",
                                                     return_value={"state": "match", "ownership": "lifecycle"}))
                    resolve = stack.enter_context(patch.object(candidates, "resolve", return_value=target))
                    stack.enter_context(patch("sys.stdin.isatty", return_value=answer != "non-tty"))
                    stack.enter_context(patch("sys.stdout.isatty", return_value=answer != "non-tty"))
                    validate = stack.enter_context(patch.object(pennix.connection_owners, "validate_target"))
                    emit = stack.enter_context(patch.object(pennix, "_emit"))
                    start = stack.enter_context(patch.object(pennix, "_start_transaction",
                                                             side_effect=RuntimeError("write boundary")))
                    def confirm(_):
                        preview = emit.call_args.args[0]
                        self.assertEqual([s["component"] for s in preview["steps"]],
                                         [key, "connection:copilot-target"])
                        self.assertIn("更新后包的原生模板", preview["impact"])
                        if answer == "changed":
                            validate.side_effect = pennix.connection_owners.ConnectionError("policy changed")
                        return "no" if answer == "no" else "yes"
                    stack.enter_context(patch("builtins.input", side_effect=confirm))
                    args = pennix.parser().parse_args(["update", key, "--json"])
                    if answer == "non-tty":
                        with self.assertRaisesRegex(pennix.CliError, "交互式终端"):
                            pennix.cmd_update(args)
                        resolve.assert_called_once()
                        start.assert_not_called()
                    elif answer == "no":
                        self.assertEqual(pennix.cmd_update(args), 1)
                        start.assert_not_called()
                    elif answer == "changed":
                        with self.assertRaisesRegex(pennix.connection_owners.ConnectionError, "policy changed"):
                            pennix.cmd_update(args)
                        start.assert_not_called()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "write boundary"):
                            pennix.cmd_update(args)
                        self.assertEqual(start.call_args.args[3], emit.call_args.args[0]["steps"])
                    self.assertIsNone(apply_journal.read())
