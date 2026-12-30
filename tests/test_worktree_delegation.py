"""Shared-component replacement must preserve active delegated writers."""
import argparse
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pennix


class WorktreeDelegationTests(unittest.TestCase):
    def test_optional_catalog_owner_dependencies_and_scripts(self):
        catalog = json.loads((pennix.ROOT / "references/catalog.json").read_text())
        item = catalog["components"]["trellis-paseo-adapter"]
        self.assertEqual(item["package"]["name"], "@pennixrv/trellis-paseo-adapter")
        self.assertEqual(pennix.DEPENDENCIES["trellis-paseo-adapter"], {"trellis-cli", "paseo-cli"})
        self.assertEqual(item["project_init"], "not-applicable")
        self.assertEqual(set(item["package"]["allow_scripts"]), {"esbuild", "node-pty", "msgpackr-extract"})
        for key in ("pennix-skills", "pennix-skills-extra", "pennix-system-devel-skills"):
            self.assertEqual(catalog["components"][key]["owner"], "pennix", key)

    def test_node_requirement_applies_to_both_trellis_components(self):
        args = argparse.Namespace(kconf=None)
        for version in ("v20.19.0", "v22.15.9", "v22.16.0-rc.1", "unknown"):
            for component in ("trellis-cli", "trellis-paseo-adapter"):
                with self.subTest(version=version, component=component), \
                     patch.object(pennix.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, version + "\n", "")):
                    with self.assertRaisesRegex(pennix.CliError, "Node >=22.16.0"):
                        pennix._delegation_preflight(args, component, "install")
        pennix._delegation_preflight(args, "pnpm", "upgrade")

    def test_trellis_install_and_upgrade_require_sqlite_but_uninstall_only_checks_writers(self):
        args = argparse.Namespace(kconf=None)
        version = subprocess.CompletedProcess([], 0, "v22.16.0\n", "")
        for component in ("trellis-cli", "trellis-paseo-adapter"):
            with self.subTest(component=component), \
                 patch.object(pennix.config_model, "config_value", return_value="/unused"), \
                 patch.object(pennix, "_assert_paseo_homes_closed") as guard:
                with patch.object(pennix.subprocess, "run", side_effect=[
                        version, subprocess.CompletedProcess([], 0, "", "")]) as run:
                    pennix._delegation_preflight(args, component, "install")
                    self.assertIn("stmt.iterate()", run.call_args.args[0][-1])
                guard.assert_called_once_with(Path("/unused"), allow_stopped=True)
                with patch.object(pennix.subprocess, "run", side_effect=[
                        version, subprocess.CalledProcessError(1, ["node"])]):
                    with self.assertRaisesRegex(pennix.CliError, "SQLite"):
                        pennix._delegation_preflight(args, component, "upgrade")
                with patch.object(pennix.subprocess, "run") as run:
                    pennix._delegation_preflight(args, component, "uninstall")
                    run.assert_not_called()
                guard.assert_called_with(Path("/unused"), allow_stopped=False)

    def test_cli_owned_sdk_allows_multiple_ordinary_agents_without_optional_adapter(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(pennix.shutil, "which", side_effect=lambda name: "/native/paseo" if name == "paseo" else None) as which, \
             patch.object(pennix.paseo_service, "known_homes", side_effect=lambda home: {home}), \
             patch.object(pennix.config_model, "config_value", return_value=directory), \
             patch.object(pennix.subprocess, "run", return_value=subprocess.CompletedProcess(
                 [], 0, json.dumps({"pid": 123, "serverId": "daemon"}), "")):
            observed = {"identity": {"pid": 123, "server_id": "daemon", "home": directory},
                        "agents_scanned": 1201, "delegations_open": False,
                        "workspaces_scanned": 5, "workspace_setup_open": False}
            args = argparse.Namespace(kconf=None)
            with patch.object(pennix.paseo_service, "inspect_delegations", return_value=observed) as inspect:
                pennix._delegation_preflight(args, "codegraph-cli", "upgrade")
                inspect.assert_called_once_with(Path("/native/paseo"), Path(directory))
                self.assertNotIn(unittest.mock.call("trellis-paseo-adapter"), which.call_args_list)
                observed["delegations_open"] = True
                with self.assertRaisesRegex(pennix.CliError, "未关闭"):
                    pennix._delegation_preflight(args, "codegraph-cli", "upgrade")
                observed["delegations_open"] = False
                observed["workspace_setup_open"] = True
                with self.assertRaisesRegex(pennix.CliError, "初始化"):
                    pennix._delegation_preflight(args, "codegraph-cli", "upgrade")
                observed["workspace_setup_open"] = False
                for key, invalid in [("pid", 456), ("server_id", "other"), ("home", "/other")]:
                    original = observed["identity"][key]
                    observed["identity"][key] = invalid
                    with self.subTest(key=key), self.assertRaisesRegex(pennix.CliError, "不可核验"):
                        pennix._delegation_preflight(args, "codegraph-cli", "upgrade")
                    observed["identity"][key] = original
                observed.pop("delegations_open")
                with self.assertRaisesRegex(pennix.CliError, "不可核验"):
                    pennix._delegation_preflight(args, "codegraph-cli", "upgrade")
            with patch.object(pennix.paseo_service, "inspect_delegations",
                              side_effect=pennix.paseo_service.PaseoServiceError("SDK unavailable")), \
                 self.assertRaisesRegex(pennix.CliError, "不可核验"):
                pennix._delegation_preflight(args, "codegraph-cli", "upgrade")

    def test_known_historical_home_is_not_hidden_by_config_change(self):
        with tempfile.TemporaryDirectory() as directory:
            current = Path(directory) / "current"
            historical = Path(directory) / "historical"
            current.mkdir()
            historical.mkdir()

            def status(command, **_):
                home = command[command.index("--home") + 1]
                return subprocess.CompletedProcess(command, 0, json.dumps({
                    "pid": 123, "home": home, "serverId": "daemon"}), "")

            def inspected(executable, home):
                return {"identity": {"pid": 123, "server_id": "daemon", "home": str(home)},
                        "agents_scanned": 1, "delegations_open": home == historical,
                        "workspaces_scanned": 0, "workspace_setup_open": False}

            with patch.object(pennix.shutil, "which", return_value="/native/paseo"), \
                 patch.object(pennix.paseo_service, "known_homes", return_value={current, historical}), \
                 patch.object(pennix.subprocess, "run", side_effect=status), \
                 patch.object(pennix.paseo_service, "inspect_delegations", side_effect=inspected):
                with self.assertRaisesRegex(pennix.CliError, "未关闭"):
                    pennix._assert_paseo_homes_closed(current)

    def test_stopped_known_home_is_not_proof_that_persistent_queue_is_empty(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(pennix.shutil, "which", return_value="/native/paseo"), \
             patch.object(pennix.paseo_service, "known_homes", return_value={Path(directory)}), \
             patch.object(pennix.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, json.dumps({
                 "pid": None, "home": directory, "localDaemon": "stopped", "connectedDaemon": "not_probed"}), "")), \
             patch.object(pennix.paseo_service, "inspect_delegations") as native:
            with self.assertRaisesRegex(pennix.CliError, "持久队列"):
                pennix._assert_paseo_homes_closed(Path(directory))
            native.assert_not_called()

    def test_stopped_payload_replacement_does_not_require_an_online_queue_or_start_a_daemon(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(pennix.shutil, "which", return_value="/native/paseo"), \
             patch.object(pennix.paseo_service, "known_homes", return_value={Path(directory)}), \
             patch.object(pennix.config_model, "config_value", return_value=directory), \
             patch.object(pennix.paseo_service, "inspect_delegations") as native:
            stopped = {"pid": None, "home": directory, "localDaemon": "stopped", "connectedDaemon": "not_probed"}
            args = argparse.Namespace(kconf=None)
            with patch.object(pennix.subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 0, json.dumps(stopped), "")) as command, \
                 patch("sys.stderr", new_callable=io.StringIO) as warning:
                for operation in ("install", "upgrade"):
                    pennix._delegation_preflight(args, "paseo-cli", operation)
                self.assertIn("持久队列未核验", warning.getvalue())
                self.assertTrue(pennix._paseo_cli_execution_ready({"run": False, "runtime": {
                    "state": "current", "running": False, "stopped_verified": True}}))
                self.assertTrue(all(call.args[0][1:3] == ["daemon", "status"]
                                    for call in command.call_args_list))
                with self.assertRaisesRegex(pennix.CliError, "持久队列"):
                    pennix._delegation_preflight(args, "paseo-cli", "uninstall")
            for invalid in ({key: value for key, value in stopped.items() if key != "pid"},
                            {**stopped, "home": "/different"},
                            {**stopped, "connectedDaemon": "unreachable"}):
                with self.subTest(invalid=invalid), \
                     patch.object(pennix.subprocess, "run", return_value=subprocess.CompletedProcess(
                         [], 0, json.dumps(invalid), "")), \
                     self.assertRaisesRegex(pennix.CliError, "不可核验"):
                    pennix._delegation_preflight(args, "paseo-cli", "upgrade")
            native.assert_not_called()

    def test_configuration_switch_is_checked_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workflow.config"
            pennix.config_model.init(str(path))
            before = path.read_bytes()
            candidate = Path(directory) / "next.config"
            kconf, _ = pennix.config_model.load(str(path))
            kconf.syms["PENNIX_PASEO_HOME"].set_value(str(Path(directory) / "new-home"))
            pennix.config_model.write(kconf, candidate)
            args = pennix.parser().parse_args([
                "config", "init", "--force", "--defconfig", str(candidate), "--config", str(path)])
            with patch.object(pennix, "_assert_paseo_homes_closed",
                              side_effect=pennix.CliError("unclosed")) as guard:
                with self.assertRaisesRegex(pennix.CliError, "unclosed"):
                    pennix.cmd_config_init(args)
            guard.assert_called_once()
            self.assertEqual(path.read_bytes(), before)

    def test_interactive_edit_keeps_the_original_home_for_its_prewrite_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workflow.config"
            pennix.config_model.init(str(path))
            before = path.read_bytes()
            original, _ = pennix.config_model.load(str(path))
            original_home = Path(pennix.config_model.config_value(original, "PENNIX_PASEO_HOME")).resolve()

            def edit(candidate):
                candidate.syms["PENNIX_PASEO_HOME"].set_value(str(Path(directory) / "new-home"))
                candidate.write_config(".config")

            with patch.object(sys.stdin, "isatty", return_value=True), \
                 patch.object(sys.stdout, "isatty", return_value=True), \
                 patch.object(pennix.config_model.menuconfig, "menuconfig", side_effect=edit), \
                 patch.object(pennix, "_assert_paseo_homes_closed", side_effect=pennix.CliError("old home open")) as guard:
                with self.assertRaisesRegex(pennix.CliError, "old home open"):
                    pennix.config_model.edit(str(path), before_write=pennix._config_paseo_transition)
            guard.assert_called_once_with(original_home)
            self.assertEqual(path.read_bytes(), before)

    def test_live_instance_discovery_uses_only_native_process_home_and_receipt(self):
        service = pennix.paseo_service
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for pid, title, environment in (
                ("123", b"Paseo Daemon", b"PASEO_HOME=/old\0TOKEN=never-output\0"),
                ("124", b"Paseo Supervisor", b"PASEO_HOME=/old\0"),
                ("125", b"unrelated", b"PASEO_HOME=/ignore\0"),
            ):
                process = root / pid
                process.mkdir()
                (process / "cmdline").write_bytes(title + b"\0")
                (process / "environ").write_bytes(environment)
            with patch.object(service, "_receipt", return_value={"home": "/receipt"}):
                self.assertEqual(service.known_homes(Path("/current"), proc=root),
                                 {Path("/current"), Path("/old"), Path("/receipt")})
                (root / "123/environ").write_bytes(b"OTHER=x\0")
                with self.assertRaisesRegex(service.PaseoServiceError, "目录不可核验"):
                    service.known_homes(Path("/current"), proc=root)

if __name__ == "__main__":
    unittest.main()
