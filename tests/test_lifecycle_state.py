"""Regression checks for truthful plans, package ownership and owner ordering."""
import copy
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import _engine as engine
import config_model
import connection_owners
import pennix


class LifecycleStateTests(unittest.TestCase):
    def test_restart_postcondition_requires_native_health_or_verified_expected_stop(self):
        healthy = {"state": "current", "running": True, "healthy": True, "daemon_version": "1.2.3"}
        self.assertTrue(pennix.paseo_service.restart_postcondition(healthy, "1.2.3", was_running=True))
        for change in ({"state": "unknown"}, {"healthy": False}, {"daemon_version": "other"},
                       {"running": False}, {"healthy": None}):
            self.assertFalse(pennix.paseo_service.restart_postcondition({**healthy, **change}, "1.2.3", was_running=True))
        stopped = {"state": "current", "running": False, "stopped_verified": True}
        self.assertTrue(pennix.paseo_service.restart_postcondition(stopped, "1.2.3", was_running=False))
        self.assertFalse(pennix.paseo_service.restart_postcondition(stopped, "1.2.3", was_running=True))
        self.assertFalse(pennix.paseo_service.restart_postcondition(
            {**stopped, "stopped_verified": False}, "1.2.3", was_running=False))
        self.assertFalse(pennix.paseo_service.restart_postcondition(healthy, "1.2.3", was_running=False))

    def test_apply_finishes_only_observed_service_step_without_replaying_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "workflow.config"
            lock = root / "components.lock.json"
            config.write_text("unchanged config")
            lock.write_text("unchanged lock")
            args = SimpleNamespace(json=True, component_lock_path=lock)
            service = {"selected": True, "action": "keep", "unit_state": "current",
                       "runtime": {"state": "current", "healthy": True},
                       "paseo_config": {"state": "current"}}
            value = {"config": str(config), "components": {
                "paseo-autostart": service, "unrelated": {"action": "blocked"}}}
            steps = [
                {"id": "paseo-config:configure", "component": "paseo-config",
                 "action": "configure", "target": {}},
                {"id": "paseo-autostart:install", "component": "paseo-autostart",
                 "action": "service", "target": {"restart_daemon": False}},
            ]
            with patch.object(pennix.apply_journal, "path", return_value=root / "journal.json"):
                active = pennix.apply_journal.start("apply", None,
                    pennix.apply_journal.digest(config), pennix.apply_journal.digest(lock), steps)
                active = pennix.apply_journal.verified(active, steps[0]["id"])
                active = pennix.apply_journal.unknown(active, steps[1]["id"])
                before = (root / "journal.json").read_bytes()
                for field in ("unit_state", "runtime", "paseo_config"):
                    changed = copy.deepcopy(value)
                    changed["components"]["paseo-autostart"][field] = (
                        "absent" if field == "unit_state" else {"state": "pending"})
                    self.assertFalse(pennix._finish_observed_paseo_apply(args, changed))
                    self.assertEqual((root / "journal.json").read_bytes(), before)
                lock.write_text("changed lock")
                with self.assertRaisesRegex(pennix.CliError, "配置或锁已改变"):
                    pennix._finish_observed_paseo_apply(args, value)
                self.assertEqual((root / "journal.json").read_bytes(), before)
                lock.write_text("unchanged lock")
                with patch.object(pennix, "_plan", return_value=value), \
                     patch.object(pennix, "_emit") as emit, \
                     patch.object(pennix, "_load") as load, \
                     patch.object(pennix.paseo_service, "apply") as apply_service:
                    self.assertEqual(pennix.cmd_apply(args), 0)
                load.assert_not_called()
                apply_service.assert_not_called()
                emit.assert_called_once_with({"operation": "apply", "results": {
                    "paseo-autostart": "verified-current"}}, True)
                self.assertIsNone(pennix.apply_journal.read())

    def test_observed_service_does_not_finish_other_unknown_steps(self):
        service = {"selected": True, "action": "keep", "unit_state": "current",
                   "runtime": {"state": "current"}, "paseo_config": {"state": "current"}}
        value = {"components": {"paseo-autostart": service}}
        for steps in [
            [{"id": "another:install", "component": "another", "action": "install", "status": "unknown"}],
            [{"id": "paseo-autostart:install", "component": "paseo-autostart",
              "action": "service", "status": "unknown"}],
        ]:
            with patch.object(pennix.apply_journal, "read", return_value={
                    "command": "apply", "steps": steps}), \
                 patch.object(pennix.apply_journal, "verified") as verified, \
                 patch.object(pennix.apply_journal, "clear") as clear:
                self.assertFalse(pennix._finish_observed_paseo_apply(SimpleNamespace(), value))
            verified.assert_not_called()
            clear.assert_not_called()

    def test_component_routes_are_closed_and_uninstall_is_the_reverse_order(self):
        catalog = engine.load_catalog(Path(__file__).resolve().parents[1] / "references/catalog.json")
        routable = {key for key, item in catalog["components"].items() if item.get("delivery") != "state"}
        self.assertEqual(set(pennix.APPLY_ORDER), routable)
        self.assertEqual(len(pennix.APPLY_ORDER), len(set(pennix.APPLY_ORDER)))
        self.assertEqual(pennix._reverse_uninstall_order(catalog), list(reversed(pennix.APPLY_ORDER)))

    def test_retained_document_collection_keeps_markitdown_until_its_reference_is_gone(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(Path, "home", return_value=Path(directory)):
            root = Path(directory)
            args = SimpleNamespace(codex_home=root / "codex")
            catalog = {"components": {"pennix-skills": {"collection_contract": {"directory": "pennix-skills"}}}}
            skill = root / ".agents/skills/pennix-skills/docx/SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("Use the `markitdown` Python runtime.")
            self.assertTrue(pennix._markitdown_in_use(args, catalog))
            skill.write_text("Use the supported replacement runtime.")
            self.assertFalse(pennix._markitdown_in_use(args, catalog))

    def test_check_rejects_pending_connections_and_external_packages(self):
        value = {"components": {"package": {"selected": True, "action": "keep", "state": "match"}},
                 "connections": {"service": {"selected": True, "action": "keep", "state": "current"}}}
        args = SimpleNamespace(json=True)
        for group, key, field, changed in [("components", "package", "action", "blocked"),
                                            ("connections", "service", "state", "missing"),
                                            ("connections", "service", "action", "configure")]:
            current = copy.deepcopy(value)
            current[group][key][field] = changed
            with patch.object(pennix, "_plan", return_value=current), patch.object(pennix, "_emit"), \
                 patch.object(pennix.apply_journal, "read", return_value=None):
                self.assertEqual(pennix.cmd_check(args), 1)
        with patch.object(pennix, "_plan", return_value=value), patch.object(pennix, "_emit"), \
             patch.object(pennix.apply_journal, "read", return_value=None):
            self.assertEqual(pennix.cmd_check(args), 0)

    def test_paseo_config_is_journaled_after_cli_and_before_service_restart(self):
        target = {"source": "npm:@getpaseo/cli:latest", "version": "0.14.0", "sha256": "a" * 64}
        value = {"components": {
            "paseo-cli": {"selected": True, "action": "upgrade"},
            "paseo-autostart": {
                "selected": True, "action": "start", "mode": "login", "run": True,
                "listen": "127.0.0.1:6767",
                "runtime": {"running": True},
                "paseo_config": {"restart_required": True},
            },
        }, "connections": {}}
        args = SimpleNamespace(component_lock={"components": {"paseo-cli": target}})
        catalog = {"components": {"paseo-cli": {"package": {"source": "npm"}}}}
        steps = pennix._apply_steps(value, args, catalog)
        ids = [step["id"] for step in steps]
        self.assertLess(ids.index("paseo-cli:upgrade"), ids.index("paseo-config:configure"))
        self.assertLess(ids.index("paseo-config:configure"), ids.index("paseo-autostart:start"))
        self.assertEqual(steps[-1]["target"]["restart_daemon"], True)

    def test_plan_routes_paseo_first_skills_install_to_native_configuration(self):
        kconf = SimpleNamespace()
        values = {
            "PENNIX_CODEX_HOME": "/tmp/codex", "PENNIX_PASEO_RUN": "y",
            "PENNIX_PASEO_LISTEN": "127.0.0.1:6767", "PENNIX_PASEO_HOME": "/tmp/paseo",
            "PENNIX_PASEO_RELAY": "n", "PENNIX_SECRETS_FILE": "/tmp/secrets.json",
            "PENNIX_FUNCTIONAL_CHECKS": "n", "PENNIX_SYSTEM_UPGRADE": "n",
        }
        catalog = {"components": {}, "configuration_targets": {}}
        args = SimpleNamespace(component_lock={"components": {}})
        config_status = {"state": "pending", "restart_required": False,
                         "skills_sync": {"state": "not-installed"}}
        with patch.object(pennix, "_load", return_value=(kconf, Path("/tmp/workflow.config"), catalog)), \
             patch.object(config_model, "selected_components", return_value=set()), \
             patch.object(config_model, "config_value", side_effect=lambda _kconf, key: values[key]), \
             patch.object(config_model, "choice_value", return_value="login"), \
             patch.object(pennix.paseo_service, "inspect", return_value="current"), \
             patch.object(pennix.paseo_service, "runtime", return_value={"state": "current", "running": False}), \
             patch.object(pennix.paseo_service, "observe", return_value=config_status), \
             patch.object(pennix, "_relay_plan", return_value=None), \
             patch.object(pennix.connection_owners, "plan", return_value={}):
            result = pennix._plan(args)
        self.assertEqual(result["components"]["paseo-autostart"]["action"], "configure")
        self.assertIn("首次安装", result["components"]["paseo-autostart"]["detail"])
        self.assertEqual(
            result["components"]["paseo-autostart"]["paseo_config"]["skills_sync"]["state"],
            "not-installed",
        )

    def test_apply_blocks_uninstalled_paseo_skills_before_creating_journal(self):
        value = {"components": {
            "paseo-autostart": {"selected": True, "action": "blocked", "detail": "Skills 首次安装"},
        }, "connections": {}, "side_effects": {}}
        args = SimpleNamespace(component_lock={"components": {}}, json=True)
        catalog = {"components": {}}
        args.catalog = catalog
        with patch.object(pennix, "_plan", return_value=value), \
             patch.object(pennix, "_load", return_value=(SimpleNamespace(), Path("/tmp/config"), catalog)), \
             patch.object(pennix, "_journal_for_apply") as journal, \
             patch.object(pennix, "_run_component") as run_component:
            with self.assertRaisesRegex(pennix.CliError, "首次安装"):
                pennix.cmd_apply(args)
        journal.assert_not_called()
        run_component.assert_not_called()

    def test_apply_ignores_blocked_unselected_paseo_service_for_unrelated_components(self):
        value = {"components": {
            "unrelated-component": {"selected": True, "action": "keep"},
            "paseo-autostart": {
                "selected": False, "action": "blocked", "detail": "外部 unit 未由 Lifecycle 管理",
                "run": False, "unit_state": "external",
            },
        }, "connections": {}, "side_effects": {}}
        args = SimpleNamespace(component_lock={"components": {}}, json=True)
        catalog = {"components": {}}
        args.catalog = catalog

        class ApplyStepsReached(Exception):
            pass

        with patch.object(pennix, "_plan", return_value=value), \
             patch.object(pennix, "_load", return_value=(SimpleNamespace(), Path("/tmp/config"), catalog)), \
             patch.object(pennix, "_apply_steps", side_effect=ApplyStepsReached):
            with self.assertRaises(ApplyStepsReached):
                pennix.cmd_apply(args)

    def test_plan_blocks_unowned_active_paseo_unit_before_apply(self):
        kconf = SimpleNamespace()
        values = {
            "PENNIX_CODEX_HOME": "/tmp/codex", "PENNIX_PASEO_RUN": "y",
            "PENNIX_PASEO_LISTEN": "127.0.0.1:6767", "PENNIX_PASEO_HOME": "/tmp/paseo",
            "PENNIX_PASEO_RELAY": "n", "PENNIX_SECRETS_FILE": "/tmp/secrets.json",
            "PENNIX_FUNCTIONAL_CHECKS": "n", "PENNIX_SYSTEM_UPGRADE": "n",
        }
        catalog = {"components": {}, "configuration_targets": {}}
        args = SimpleNamespace(component_lock={"components": {}})
        runtime = {"state": "start-required", "running": True, "enabled": True,
                   "active": True, "linger": False, "daemon_version": "0.14.0"}
        with patch.object(pennix, "_load", return_value=(kconf, Path("/tmp/workflow.config"), catalog)), \
             patch.object(config_model, "selected_components", return_value=set()), \
             patch.object(config_model, "config_value", side_effect=lambda _kconf, key: values[key]), \
             patch.object(config_model, "choice_value", return_value="login"), \
             patch.object(pennix.paseo_service, "inspect", return_value="absent"), \
             patch.object(pennix.paseo_service, "runtime", return_value=runtime), \
             patch.object(pennix.paseo_service, "observe", return_value={"state": "pending"}), \
             patch.object(pennix, "_relay_plan", return_value=None), \
             patch.object(pennix.connection_owners, "plan", return_value={}):
            result = pennix._plan(args)
        service = result["components"]["paseo-autostart"]
        self.assertEqual(service["action"], "blocked")
        self.assertIn("未由 Lifecycle 管理", service["detail"])

    def test_apply_preflights_paseo_before_creating_journal_and_rejects_lock_mismatch(self):
        target = {"source": "npm:@getpaseo/cli:latest", "version": "0.13.0", "sha256": "a" * 64}
        value = {"config": "/tmp/workflow.config", "components": {
            "paseo-cli": {"selected": True, "action": "install"},
            "paseo-autostart": {
                "selected": True, "action": "keep", "state": "current", "unit_state": "absent",
                "mode": "login", "run": True, "listen": "127.0.0.1:6767",
                "runtime": {"state": "current", "running": False},
            },
        }, "connections": {}, "side_effects": {}}
        args = SimpleNamespace(json=True, component_lock={"components": {"paseo-cli": target}},
                               component_lock_path=Path("/tmp/components.lock"))
        kconf = SimpleNamespace(syms={})
        catalog = {"components": {"paseo-cli": {"package": {"source": "npm"}}}}
        candidate = {"candidate": True}
        wrong_target = {"source": target["source"], "version": "0.14.0", "sha256": "b" * 64}
        journal_calls = []

        def journal(_args, _value, _steps, *, create=False):
            journal_calls.append(create)
            if create:
                raise AssertionError("journal created before Paseo lock validation")
            return None, False

        def plan(_args):
            _args.kconf = kconf
            _args.catalog = catalog
            return value

        with patch.object(pennix, "_plan", side_effect=plan), \
             patch.object(pennix, "_load", return_value=(kconf, Path("/tmp/workflow.config"), catalog)), \
             patch.object(pennix, "_ensure_dependencies"), \
             patch.object(pennix, "_ensure_connection_dependencies"), \
             patch.object(pennix, "_journal_for_apply", side_effect=journal), \
             patch.object(pennix.paseo_service, "preflight_candidate"), \
             patch.object(pennix.paseo_service, "preflight") as preflight, \
             patch.object(pennix.config_model, "config_value", return_value="/tmp/paseo"), \
             patch.object(pennix.candidates, "resolve", return_value=candidate), \
             patch.object(pennix.candidates, "lock_entry", return_value=wrong_target), \
             patch.object(pennix, "_run_component") as run_component:
            with self.assertRaisesRegex(pennix.CliError, "journal 精确目标不一致"):
                pennix.cmd_apply(args)
        preflight.assert_called_once()
        self.assertEqual(journal_calls, [False])
        run_component.assert_not_called()

    def test_apply_refuses_to_resume_legacy_journal_without_paseo_config_step(self):
        value = {"config": "/tmp/workflow.config", "components": {
            "paseo-cli": {"selected": True, "action": "keep"},
            "paseo-autostart": {"selected": True, "action": "keep", "run": True,
                                 "mode": "login", "unit_state": "current",
                                 "runtime": {"running": False}},
        }, "connections": {}, "side_effects": {}}
        args = SimpleNamespace(json=True, component_lock={"components": {}},
                               component_lock_path=Path("/tmp/components.lock"), kconf=SimpleNamespace(syms={}),
                               catalog={"components": {"paseo-cli": {}}})
        active = {"steps": [{"id": "paseo-autostart:service", "status": "pending"}]}
        with patch.object(pennix, "_plan", return_value=value), \
             patch.object(pennix, "_load", return_value=(args.kconf, Path("/tmp/workflow.config"),
                                                           {"components": {"paseo-cli": {}}})), \
             patch.object(pennix, "_ensure_dependencies"), \
             patch.object(pennix, "_ensure_connection_dependencies"), \
             patch.object(pennix, "_apply_steps", return_value=[]), \
             patch.object(pennix, "_journal_for_apply", return_value=(active, True)), \
             patch.object(pennix.paseo_service, "preflight") as preflight:
            with self.assertRaisesRegex(pennix.CliError, "缺少 Paseo 配置步骤"):
                pennix.cmd_apply(args)
        preflight.assert_not_called()

    def test_plugin_version_and_source_are_required(self):
        component = {"lock_source": "codex-marketplace:example", "_lock_target": {"source": "codex-marketplace:example", "version": "5.3.2", "ref": "a" * 40},
                     "plugin": {"id": "ponytail@ponytail", "marketplace": {"source": "https://example.test/plugin.git"}}}
        with patch.object(engine, "_plugin_snapshot", side_effect=[
                {"source": "codex-marketplace:example", "version": "5.3.1", "ref": "a" * 40},
                {"source": "codex-marketplace:example", "version": "5.3.2", "ref": "a" * 40}]) as snapshot:
            self.assertEqual(engine._plugin_status(component, Path("/tmp/codex"))[0], "outdated")
            self.assertEqual(engine._plugin_status(component, Path("/tmp/codex"))[0], "match")
            self.assertEqual(snapshot.call_count, 2)

    def test_plugin_tree_allows_only_codex_marketplace_install_marker(self):
        root = Path("/tmp/marketplace")
        for output, expected in (("", True), ("?? .codex-marketplace-install.json\n", True),
                                 ("?? local-plugin.json\n", False), (" M .codex-plugin/plugin.json\n", False)):
            with self.subTest(output=output), patch.object(engine.subprocess, "run",
                    return_value=SimpleNamespace(returncode=0, stdout=output)):
                self.assertEqual(engine._plugin_tree_clean(root), expected)

    def test_static_collection_operation_forwards_the_exact_candidate(self):
        candidate = {"ref": "a" * 40, "sha256": "b" * 64, "path": "/tmp/candidate.tar.gz"}
        args = SimpleNamespace(codex_home=Path("/tmp/codex"), candidate=candidate)
        component = {"delivery": "collection"}
        with patch.object(engine, "_operate_collection", return_value="changed") as operate:
            self.assertEqual(engine.static_operation(args, "pennix-skills", component, "upgrade"), "changed")
        operate.assert_called_once_with(component, args.codex_home, "upgrade", candidate=candidate)

    def test_unknown_update_cannot_retry_on_version_match_alone(self):
        active = {"steps": [{"id": "pennix-skills:upgrade", "status": "unknown"}]}
        with patch.object(pennix.apply_journal, "step", return_value=active["steps"][0]), \
             patch.object(pennix.apply_journal, "retry", return_value={"retried": True}) as retry:
            with self.assertRaisesRegex(pennix.CliError, "recover"):
                pennix._retry_unknown_update(active, "pennix-skills:upgrade", "match")
            retry.assert_not_called()
        with patch.object(pennix.apply_journal, "step", return_value=active["steps"][0]), \
             patch.object(pennix.apply_journal, "retry") as retry:
            with self.assertRaisesRegex(pennix.CliError, "recover"):
                pennix._retry_unknown_update(active, "pennix-skills:upgrade", "drifted")
            retry.assert_not_called()

    @patch.object(engine, "package_preflight")
    def test_codegraph_update_requires_previous_main_proof_before_confirmation(self, _preflight):
        old = {'source': 'npm:@pennixrv/codegraph:latest', 'version': '1.6.2-pennix.4', 'sha256': 'a' * 64}
        new = {**old, 'version': '1.6.2-pennix.5', 'sha256': 'b' * 64, 'path': '/fixed/new'}
        args = pennix.parser().parse_args(['update', 'codegraph-cli', '--version', new['version'],
                                         '--codegraph-artifacts', '/fixed/published', '--json'])
        args.component_lock = {'components': {'codegraph-cli': old}}
        args.component_lock_path = Path('/tmp/components.lock')
        component = {'delivery': 'package', 'package': {'source': 'npm', 'name': '@pennixrv/codegraph', 'prefix': '$HOME/.local'},
                     'native_config': {'owner': 'codegraph', 'select': 'PENNIX_CODEGRAPH'}}
        with patch.object(pennix, '_load', return_value=(SimpleNamespace(), Path('/tmp/workflow.config'), {'components': {'codegraph-cli': component}})), \
             patch.object(config_model, 'selected_components', return_value={'codegraph-cli'}), \
             patch.object(config_model, 'config_value', return_value='/tmp/codex'), \
             patch.object(pennix.apply_journal, 'read', return_value=None), \
             patch.object(pennix, '_component_status', return_value={'state': 'update-required'}), \
             patch.object(engine, 'probe_component', return_value=('blocked', None)), \
             patch.object(engine, 'package_owned', return_value=False), \
             patch.object(engine, 'codegraph_main_owned', return_value=True) as ownership, \
             patch.object(engine, 'verify_npm_archive') as verify, \
             patch.object(pennix.candidates, 'resolve', return_value=new) as resolve, \
             patch.object(pennix.candidates, 'codegraph_previous_main', return_value={**old, 'path': '/fixed/old'}) as previous, \
             patch.object(pennix.sys.stdin, 'isatty', return_value=True), \
             patch.object(pennix.sys.stdout, 'isatty', return_value=True), \
             patch('builtins.input', return_value='no'), patch.object(pennix, '_emit'):
            self.assertEqual(pennix.cmd_update(args), 1)
            self.assertEqual(resolve.call_args.args[0]['_codegraph_artifacts'], Path('/fixed/published'))
            self.assertEqual(previous.call_args.args[2], old)
            self.assertEqual(verify.call_args.args[1], Path('/fixed/old'))
            verify.side_effect = engine.BootstrapError('main files differ')
            with self.assertRaisesRegex(pennix.CliError, 'main files differ'):
                pennix.cmd_update(args)
            ownership.return_value = False
            resolve.reset_mock()
            with self.assertRaisesRegex(pennix.CliError, 'blocked'):
                pennix.cmd_update(args)
            resolve.assert_not_called()

    @patch.object(engine, "package_preflight")
    def test_update_pins_exact_npm_version_and_refuses_retargeting_a_pending_transaction(self, _preflight):
        version = "0.7.1-beta.0"
        target = {"source": "npm:@pennixrv/trellis:latest", "version": version, "sha256": "b" * 64}
        args = pennix.parser().parse_args(["update", "trellis-cli", "--version", version, "--json"])
        args.component_lock = {"components": {"trellis-cli": target}}
        args.component_lock_path = Path("/tmp/components.lock")
        component = {"delivery": "package", "package": {"source": "npm"}}
        catalog = {"components": {"trellis-cli": component}}
        with patch.object(pennix, "_load", return_value=(SimpleNamespace(), Path("/tmp/workflow.config"), catalog)), \
             patch.object(config_model, "selected_components", return_value={"trellis-cli"}), \
             patch.object(config_model, "config_value", return_value="/tmp/codex"), \
             patch.object(pennix.apply_journal, "read", return_value=None), \
             patch.object(pennix, "_component_status", return_value={"state": "match", "ownership": "lifecycle"}), \
             patch.object(pennix.sys.stdin, "isatty", return_value=False), \
             patch.object(pennix.sys.stdout, "isatty", return_value=False), \
             patch.object(pennix.candidates, "resolve", return_value=target) as resolve, \
             patch.object(pennix, "_emit"):
            self.assertEqual(pennix.cmd_update(args), 0)
            self.assertEqual(resolve.call_args.args[2], {"version": version})
            args.version = None
            self.assertEqual(pennix.cmd_update(args), 0)
            self.assertIsNone(resolve.call_args.args[2])
            for invalid in ("latest", "beta", "^0.7.1", "0.7", "0.7.1 || 1.0.0", "0.7.1-", "00.7.1"):
                args.version = invalid
                with self.subTest(version=invalid), self.assertRaisesRegex(pennix.CliError, "精确 npm 版本"):
                    pennix.cmd_update(args)
            args.version = version
            component["package"]["source"] = "pypi"
            with self.assertRaisesRegex(pennix.CliError, "仅支持 npm"):
                pennix.cmd_update(args)
            component["package"]["source"] = "npm"
            active = {"command": "update", "component": "trellis-cli", "config_digest": "config",
                      "lock_digest": "config", "steps": [
                          {"id": "trellis-cli:upgrade", "status": "pending",
                           "target": {**target, "version": "0.7.1-beta.1"}},
                      ]}
            with patch.object(pennix.apply_journal, "read", return_value=active), \
                 patch.object(pennix.apply_journal, "digest", return_value="config"), \
                 patch.object(pennix.apply_journal, "complete", return_value=False), \
                 patch.object(pennix.apply_journal, "clear") as clear:
                with self.assertRaisesRegex(pennix.CliError, "已确认目标不一致"):
                    pennix.cmd_update(args)
                clear.assert_not_called()
            self.assertEqual(resolve.call_count, 2)

    @patch.object(engine, "package_preflight")
    def test_update_refuses_verified_restart_receipt_with_mismatched_daemon(self, _preflight):
        target = {"source": "npm:@getpaseo/cli:latest", "version": "0.14.0", "sha256": "b" * 64}
        active = {"command": "update", "component": "paseo-cli", "config_digest": "config",
                  "lock_digest": "lock", "steps": [
                      {"id": "paseo-cli:upgrade", "status": "verified", "target": target},
                      {"id": "paseo-daemon:restart", "status": "verified",
                       "target": {"mode": "login", "was_running": True}},
                  ]}
        args = SimpleNamespace(component="paseo-cli", config=Path("/tmp/workflow.config"),
                               component_lock_path=Path("/tmp/components.lock"),
                               component_lock={"components": {"paseo-cli": target}},
                               component_lock_sources={}, json=True)
        kconf = SimpleNamespace()
        component = {"delivery": "package", "package": {"source": "npm"}}
        catalog = {"components": {"paseo-cli": component}}
        candidate = {"impact": "test"}
        with ExitStack() as stack, \
             patch.object(pennix, "_load", return_value=(kconf, Path("/tmp/workflow.config"), catalog)), \
             patch.object(config_model, "selected_components", return_value={"paseo-cli"}), \
             patch.object(pennix.apply_journal, "read", return_value=active), \
             patch.object(pennix, "_component_status", return_value={"state": "match", "ownership": "lifecycle"}), \
             patch.object(pennix.candidates, "resolve", return_value=candidate), \
             patch.object(pennix.candidates, "lock_entry", return_value=target), \
             patch.object(config_model, "config_value", side_effect=lambda _kconf, key:
                          {"PENNIX_CODEX_HOME": "/tmp/codex", "PENNIX_PASEO_HOME": "/tmp/paseo",
                           "PENNIX_PASEO_PLUGIN_PROFILE": "", "PENNIX_PASEO_RUN": "y",
                           "PENNIX_PASEO_LISTEN": "127.0.0.1:6767"}[key]), \
             patch.object(config_model, "choice_value", return_value="login"), \
             patch.object(pennix.shutil, "which", return_value="/tmp/paseo-cli"), \
             patch.object(pennix.paseo_service, "runtime") as runtime, \
             patch.object(pennix.paseo_service, "preflight_candidate"), \
             patch.object(pennix.paseo_service, "preflight"), \
             patch.object(pennix.paseo_service, "assert_no_active_work"), \
             patch.object(pennix.paseo_service, "restart") as restart, \
             patch.object(pennix, "_emit") as emit:
            digest = stack.enter_context(patch.object(pennix.apply_journal, "digest"))
            complete = stack.enter_context(patch.object(pennix.apply_journal, "complete", return_value=False))
            verified = stack.enter_context(patch.object(pennix.apply_journal, "verified"))
            clear = stack.enter_context(patch.object(pennix.apply_journal, "clear"))
            for state, error in (
                ({"state": "current", "running": True, "healthy": True, "daemon_version": "0.13.0"},
                 "restart 回执与当前版本不一致"),
                ({"state": "start-required", "running": True, "healthy": False, "daemon_version": "0.14.0"},
                 "版本相同但原生健康"),
                ({"state": "current", "running": False, "stopped_verified": True, "daemon_version": None},
                 "当前停止状态与审批不符"),
                ({"state": "current", "running": False, "stopped_verified": False, "daemon_version": "0.14.0"},
                 "当前停止状态与审批不符"),
            ):
                digest.side_effect = ["config", "lock"]
                runtime.return_value = state
                with self.subTest(state=state), self.assertRaisesRegex(pennix.CliError, error):
                    pennix.cmd_update(args)
            restart.assert_not_called()
            verified.assert_not_called()
            clear.assert_not_called()
            active["steps"][1]["target"]["was_running"] = False
            runtime.return_value = {
                "state": "current", "running": True, "healthy": True, "daemon_version": "0.13.0"}
            digest.side_effect = ["config", "lock"]
            with self.assertRaisesRegex(pennix.CliError, "当前运行状态与审批不符"):
                pennix.cmd_update(args)
            restart.assert_not_called()
            active["steps"][1]["target"]["was_running"] = True
            runtime.return_value = {
                "state": "current", "running": True, "healthy": True, "daemon_version": target["version"]}
            digest.side_effect = ["config", "lock"]
            complete.side_effect = [False, True]
            verified.return_value = active
            self.assertEqual(pennix.cmd_update(args), 0)
            restart.assert_not_called()
            clear.assert_called_once()
            self.assertEqual(emit.call_args.args[0]["status"], "recovered")

    @patch.object(engine, "package_preflight")
    def test_update_restarts_daemon_after_verified_cli_upgrade(self, _preflight):
        target = {"source": "npm:@getpaseo/cli:latest", "version": "0.14.0", "sha256": "b" * 64}
        active = {"command": "update", "component": "paseo-cli", "config_digest": "config",
                  "lock_digest": "old-lock", "steps": [
                      {"id": "paseo-cli:upgrade", "component": "paseo-cli", "action": "upgrade",
                       "status": "verified", "target": target},
                      {"id": "paseo-daemon:restart", "component": "paseo-daemon", "action": "restart", "status": "pending",
                       "target": {"mode": "login", "was_running": True}},
                  ]}
        args = SimpleNamespace(component="paseo-cli", config=Path("/tmp/workflow.config"),
                               component_lock_path=Path("/tmp/components.lock"),
                               component_lock={"components": {"paseo-cli": target}},
                               component_lock_sources={}, json=True)
        kconf = SimpleNamespace()
        component = {"delivery": "package", "package": {"source": "npm"}}
        catalog = {"components": {"paseo-cli": component}}
        candidate = {"impact": "test"}
        old_runtime = {"state": "current", "running": True, "daemon_version": "0.13.0"}

        def mutate(value, step_id, action):
            if step_id == "paseo-cli:upgrade":
                return value, "resumed"
            return value, action()

        with ExitStack() as stack, \
             patch.object(pennix, "_load", return_value=(kconf, Path("/tmp/workflow.config"), catalog)), \
             patch.object(config_model, "selected_components", return_value={"paseo-cli"}), \
             patch.object(pennix, "_component_status", return_value={"state": "match", "ownership": "lifecycle"}), \
             patch.object(pennix.candidates, "resolve", return_value=candidate), \
             patch.object(pennix.candidates, "lock_entry", return_value=target), \
             patch.object(config_model, "config_value", side_effect=lambda _kconf, key:
                          {"PENNIX_CODEX_HOME": "/tmp/codex", "PENNIX_PASEO_HOME": "/tmp/paseo",
                           "PENNIX_PASEO_PLUGIN_PROFILE": "/tmp/plugin-profile.json", "PENNIX_PASEO_RUN": "y",
                           "PENNIX_PASEO_LISTEN": "127.0.0.1:6767"}[key]), \
             patch.object(config_model, "choice_value", return_value="login"), \
             patch.object(pennix.shutil, "which", return_value="/tmp/paseo-cli"), \
             patch.object(pennix.paseo_service, "runtime", side_effect=[old_runtime, old_runtime]) as runtime, \
             patch.object(pennix.paseo_service, "preflight_candidate") as candidate_preflight, \
             patch.object(pennix.paseo_service, "preflight") as preflight, \
             patch.object(pennix.paseo_service, "assert_no_active_work") as busy_check, \
             patch.object(pennix.paseo_service, "restart", return_value={
                 "state": "current", "running": True, "healthy": True, "daemon_version": "0.14.0"}) as restart, \
             patch.object(pennix, "_journal_mutate", side_effect=mutate), \
             patch.object(pennix, "_run_component") as run_component:
            stack.enter_context(patch.object(pennix.apply_journal, "read", return_value=active))
            digest = stack.enter_context(patch.object(pennix.apply_journal, "digest", side_effect=["config", "new-lock"]))
            clear = stack.enter_context(patch.object(pennix.apply_journal, "clear"))
            emit = stack.enter_context(patch.object(pennix, "_emit"))
            self.assertEqual(pennix.cmd_update(args), 0)
            candidate_preflight.assert_called_once_with(candidate, plugins_required=True)
            preflight.assert_called_once()
            busy_check.assert_called_once()
            restart.assert_called_once_with(Path("/tmp/paseo-cli"), Path("/tmp/paseo"), "login")
            run_component.assert_not_called()
            clear.assert_called_once()
            self.assertEqual(emit.call_count, 2)
            self.assertEqual(emit.call_args_list[0].args[0]["steps"], [
                {key: step[key] for key in ("id", "component", "action", "target")} for step in active["steps"]])
            self.assertEqual(emit.call_args.args[0]["status"], "resumed")
            for stopped in (True, False):
                digest.side_effect = ["config", "new-lock"]
                runtime.side_effect = [old_runtime, (
                    {"state": "current", "running": False, "stopped_verified": True} if stopped else old_runtime)]
                restart.reset_mock()
                restart.return_value = {"state": "start-required", "running": True,
                                        "healthy": False, "daemon_version": target["version"]}
                clear.reset_mock()
                with self.subTest(stopped=stopped), self.assertRaises(pennix.paseo_service.PaseoServiceError):
                    pennix.cmd_update(args)
                clear.assert_not_called()
                if stopped:
                    restart.assert_not_called()

    def test_package_lock_migration_accepts_legacy_pacman_receipt_version(self):
        component = {"delivery": "package", "lock_source": "arch:extra/tmux",
                     "package": {"source": "official", "name": "tmux"}, "probe": "tmux"}
        receipt = {"source": "official", "name": "tmux", "version": "3.8"}
        with patch.object(engine, "_package_receipt", return_value=receipt), \
             patch.object(engine, "package_identity", return_value={"manager": "pacman", "name": "tmux",
                                                                     "version": "3.8-1", "command": "/usr/bin/tmux"}), \
             patch.object(engine, "_version", return_value="3.8"):
            self.assertEqual(engine.package_lock_migration("tmux", component),
                             {"source": "arch:extra/tmux", "version": "3.8-1"})
            self.assertTrue(engine.package_owned("tmux", component, "3.8-1"))

    def test_plugin_operation_refreshes_same_source_marketplace(self):
        component = {"lock_source": "codex-marketplace:example", "_candidate_target": {"source": "codex-marketplace:example", "version": "5.3.2", "ref": "b" * 40},
                     "plugin": {"id": "ponytail@ponytail",
                     "marketplace": {"name": "ponytail", "source": "https://example.test/plugin.git",
                                      "ref": "b" * 40}}}
        marketplace = {"name": "ponytail", "root": "/tmp/marketplace", "marketplaceSource": {
            "sourceType": "git", "source": "https://example.test/plugin.git"}}
        with patch.object(engine.shutil, "which", return_value="codex"), \
             patch.object(engine, "_plugin_status", side_effect=[("match", "5.3.2"), ("match", "5.3.2")]), \
             patch.object(engine, "_plugin_owned", return_value=True), \
             patch.object(engine, "_plugin_snapshot", return_value={"source": "codex-marketplace:example", "version": "5.3.2", "ref": "b" * 40}), \
             patch.object(engine, "_write_plugin_receipt") as receipt, \
             patch.object(engine, "_plugin_tree_clean", return_value=True), \
             patch.object(engine.subprocess, "run") as run:
            run.side_effect = [
                SimpleNamespace(returncode=0, stdout=json.dumps({"marketplaces": [marketplace]})),
                SimpleNamespace(returncode=0, stdout=json.dumps({"installed": [{"pluginId": "ponytail@ponytail"}]})),
                SimpleNamespace(returncode=0),
                SimpleNamespace(returncode=0),
                SimpleNamespace(returncode=0),
            ]
            self.assertEqual(engine._plugin_operation("ponytail-plugin", component, Path("/tmp/codex"), "upgrade"), "changed")
            self.assertEqual(run.call_args_list[2].args[0][:5],
                             ["codex", "plugin", "marketplace", "remove", "ponytail"])
            self.assertEqual(run.call_args_list[1].args[0],
                             ["codex", "plugin", "list", "--marketplace", "ponytail", "--json"])
            receipt.assert_called_once()

    def test_marketplace_scope_blocks_foreign_results_and_shared_removal(self):
        market = {"name": "ponytail", "source": "https://example.test/plugin", "managed_plugin": "ponytail@ponytail"}
        native = {**market, "root": "/tmp/marketplace", "marketplaceSource": {"source": market["source"]}}
        for plugin, detail in [("other@other", "超出指定 Marketplace"), ("other@ponytail", "禁止移除共享登记")]:
            with self.subTest(plugin=plugin), patch.object(engine, "_plugin_tree_clean", return_value=True), \
                 patch.object(engine.subprocess, "run", side_effect=[
                     SimpleNamespace(returncode=0, stdout=json.dumps({"marketplaces": [native]})),
                     SimpleNamespace(returncode=0, stdout=json.dumps({"installed": [{"pluginId": plugin}]}))
                 ]) as run:
                with self.assertRaisesRegex(engine.BootstrapError, detail):
                    engine._prepare_plugin_marketplace("codex", Path("/tmp/codex"), market)
                self.assertEqual(run.call_count, 2)

    def test_only_copilot_update_accepts_takeover(self):
        parsed = pennix.parser().parse_args(["update", "copilot-cli", "--takeover", "--confirm", "review"])
        self.assertTrue(parsed.takeover)
        with patch.object(pennix, "_load") as load:
            for argv in (["update", "codex-cli", "--takeover"], ["update", "--all", "--takeover"],
                         ["update", "copilot-cli", "--takeover", "--version", "1.0.116"]):
                with self.subTest(argv=argv), self.assertRaisesRegex(pennix.CliError, "仅用于"):
                    pennix.cmd_update(pennix.parser().parse_args(argv))
            load.assert_not_called()

    def test_copilot_takeover_never_starts_without_current_confirmation_and_rollback(self):
        takeover = pennix.copilot_takeover
        args = SimpleNamespace(confirm=None, json=True, config_path=Path("/tmp/config"),
                               component_lock_path=Path("/tmp/lock"), component_lock={"components": {}})
        component = {"lock_source": takeover.SOURCE, "package": {"source": "aur", "name": takeover.PACKAGE}}
        with patch.object(takeover.apply_journal, "read", return_value=None), \
             patch.object(takeover.apply_journal, "digest", side_effect=lambda path: str(path)), \
             patch.object(takeover.owned_files, "target_identity", return_value={"fixture": True}), \
             patch.object(engine, "_package_receipt", return_value=None), \
             patch.object(engine, "package_identity", return_value={"version": takeover.OLD["version"]}), \
             patch.object(takeover, "staged", return_value=(Path("/not-used"), {"/usr/bin/copilot": "fixture"}, [])), \
             patch.object(takeover, "installed", return_value=True) as installed, \
             patch.object(takeover, "hooks", return_value={}), patch.object(takeover, "run") as run, \
             patch.object(pennix, "_start_transaction") as start, patch.object(pennix, "_emit") as emit:
            def command():
                return takeover.command(args, component, emit, pennix._verify_inputs, start,
                                        pennix._journal_mutate, pennix._write_lock)
            self.assertEqual(command(), 0)
            self.assertRegex(emit.call_args.args[0]["confirm"], r"^[0-9a-f]{64}$")
            args.confirm = "stale"
            with self.assertRaisesRegex(engine.BootstrapError, "重新预览"):
                command()
            installed.return_value = False
            with self.assertRaisesRegex(engine.BootstrapError, "退回载荷"):
                command()
            start.assert_not_called()
            run.assert_not_called()

    def test_copilot_takeover_recovery_checks_other_locks_and_never_replays(self):
        import hashlib

        takeover = pennix.copilot_takeover
        config = Path("/tmp/config")
        lock = {"schema": 1, "components": {"other": {"ref": "reviewed"}}}
        plan = {"candidate": takeover.NEW, "previous": takeover.OLD, "identity": {"fixture": True},
                "config": "config", "lock": "original",
                "other_locks": hashlib.sha256(takeover.owned_files.json_bytes(lock)).hexdigest(),
                "target_files": {}}
        args = SimpleNamespace(config_path=config, json=True,
                               component_lock={"schema": 1, "components": {**lock["components"],
                                                                           takeover.COMPONENT: takeover.NEW}},
                               confirm=hashlib.sha256(takeover.owned_files.json_bytes(plan)).hexdigest())
        step = {"target": plan, "status": "unknown"}
        active = {"command": "update", "component": takeover.COMPONENT, "steps": [step]}
        with tempfile.TemporaryDirectory() as db, \
             patch.object(takeover.apply_journal, "step", return_value=step), \
             patch.object(takeover.apply_journal, "read", return_value=active), \
             patch.object(takeover.apply_journal, "digest", return_value="config"), \
             patch.object(takeover.apply_journal, "verified"), patch.object(takeover.apply_journal, "clear") as clear, \
             patch.object(takeover.owned_files, "target_identity", return_value={"fixture": True}), \
             patch.object(takeover, "installed", return_value=True), patch.object(takeover, "run", return_value=db) as run, \
             patch.object(takeover, "reserve_record") as reserve, patch.object(pennix, "_emit") as emit:
            self.assertEqual(takeover.resume(args, {}, active, emit, lambda _: None, None), 0)
            run.assert_called_once_with(["pacman-conf", "DBPath"], text=True)
            reserve.assert_called_once()
            clear.assert_called_once()
            args.component_lock["components"]["other"] = {"ref": "drifted"}
            with self.assertRaisesRegex(engine.BootstrapError, "锁已变化"):
                takeover.resume(args, {}, active, emit, lambda _: None, None)
            self.assertEqual(run.call_count, 1)

    def test_plugin_uninstall_uses_the_requested_codex_home(self):
        component = {"lock_source": "codex-marketplace:example",
                     "plugin": {"id": "ponytail@ponytail",
                                 "marketplace": {"name": "ponytail", "source": "https://example.test/plugin.git"}}}
        with patch.object(engine.shutil, "which", return_value="codex"), \
             patch.object(engine, "_plugin_status", side_effect=[("match", "5.3.2"), ("missing", None)]), \
             patch.object(engine, "_plugin_owned", return_value=True), \
             patch.object(engine, "_remove_plugin_receipt"), \
             patch.object(engine.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(engine._plugin_operation("ponytail-plugin", component, Path("/tmp/target-codex"), "uninstall"), "changed")
        self.assertEqual(run.call_args.kwargs["env"]["CODEX_HOME"], "/tmp/target-codex")

    def test_rolling_packages_compare_native_full_versions(self):
        component = {"delivery": "package", "probe": "codex", "_lock_target": {"version": "0.1.0-2"}}
        with patch.object(engine, "_command", return_value="codex"), patch.object(engine, "_version", return_value="0.1.0"), \
             patch.object(engine, "package_identity", return_value={"version": "0.1.0-1"}):
            self.assertEqual(engine.probe_component(component)[0], "outdated")

    def test_adoption_does_not_skip_requested_update(self):
        component = {"delivery": "package", "approved_version": "2.0.0", "probe": "test",
                     "package": {"source": "official", "name": "test"}}
        kconf = SimpleNamespace(syms={"PENNIX_ADOPT_EXISTING_PACKAGES": SimpleNamespace(tri_value=2)})
        args = SimpleNamespace(codex_home=Path("/tmp/codex"), kconf=kconf, explicit_update=True)
        with patch.object(engine.host, "detect_host", return_value={"supported": True, "installers": {"official": "pacman"}}), \
             patch.object(engine, "probe_component", side_effect=[("outdated", "1.0.0"), ("match", "2.0.0"), ("match", "2.0.0")]), \
             patch.object(engine, "package_owned", return_value=False), patch.object(engine, "package_identity"), \
             patch.object(engine, "_write_package_receipt") as receipt, patch.object(engine.subprocess, "run") as run:
            run.return_value = SimpleNamespace(returncode=0)
            self.assertEqual(engine.component_operation(args, {}, "test", component, "upgrade"), "changed")
            self.assertEqual(run.call_args.args[0], ["sudo", "pacman", "-S", "--needed", "--noconfirm", "test"])
            self.assertEqual(receipt.call_args.args[-1], "2.0.0")

    def test_connection_preflight_defers_only_missing_selected_owner(self):
        spec = {"select": "PENNIX_TARGET_FIXTURE", "component": "pennix-skills", "owner": "fixture", "command": ["missing-owner"],
                "values": {}, "secrets": {}}
        with patch.object(connection_owners, "_command", side_effect=connection_owners.ConnectionError("missing")), \
             patch.object(connection_owners.config_model, "config_value", return_value="y"):
            result = connection_owners.plan(None, {"configuration_targets": {"fixture": spec}}, Path("/tmp/codex"),
                                            Path("/tmp/secrets"), installing={"pennix-skills"})["fixture"]
            self.assertEqual(result["state"], "pending-owner")
            self.assertEqual(result["action"], "configure")
            with patch.object(connection_owners, "_secret_payload", side_effect=connection_owners.secret_store.SecretError("missing secret")):
                result = connection_owners.plan(None, {"configuration_targets": {"fixture": spec}}, Path("/tmp/codex"),
                                                Path("/tmp/secrets"), installing={"pennix-skills"})["fixture"]
                self.assertEqual(result["action"], "blocked")

    def test_functional_request_must_run_and_failures_are_not_success(self):
        spec = {"configuration_targets": {"service": {"functional_command": [sys.executable, "-c", "pass"]}}}
        connections = {"service": {"selected": True, "action": "keep"}}
        self.assertEqual(connection_owners.functional_checks(spec, connections, Path("/tmp/codex"))["service"]["state"], "passed")
        spec["configuration_targets"]["service"]["functional_command"][-1] = "raise SystemExit(1)"
        self.assertEqual(connection_owners.functional_checks(spec, connections, Path("/tmp/codex"))["service"]["state"], "failed")
        del spec["configuration_targets"]["service"]["functional_command"]
        self.assertEqual(connection_owners.functional_checks(spec, connections, Path("/tmp/codex"))["service"]["state"], "blocked")

    def test_windsurf_probe_requires_the_known_declaration_in_a_complete_response(self):
        candidate = {"path": "example.py", "start_line": 1, "end_line": 2, "reason": "local_range_validated"}
        report = {"status": "complete", "truncated": False, "candidates": [candidate]}
        connections = {"windsurf": {"selected": True, "action": "keep"}}
        for response, want in (
                (report, "passed"), ({**report, "candidates": []}, "failed"),
                ({**report, "status": "truncated", "truncated": True}, "failed"),
                ({**report, "candidates": [{**candidate, "start_line": 2}]}, "failed")):
            with self.subTest(response=response):
                spec = {"configuration_targets": {"windsurf": {
                    "functional_command": [sys.executable, "-c", "print(" + repr(json.dumps(response)) + ")"]}}}
                result = connection_owners.functional_checks(spec, connections, Path("/tmp/codex"))
                self.assertEqual(result["windsurf"]["state"], want)

    def test_all_uninstall_checks_owned_connections_before_any_mutation(self):
        args = SimpleNamespace(all=True, confirm_all="ALL", component=None)
        catalog = {"components": {}, "configuration_targets": {"service": {}}}
        with patch.object(pennix, "_load", return_value=(None, Path("/tmp/config"), catalog)), \
             patch.object(config_model, "config_value", return_value="/tmp/codex"), \
             patch.object(pennix, "_plan", return_value={"components": {}}), \
             patch.object(connection_owners, "inspect_target", return_value={"owned": True, "state": "invalid"}), \
             patch.object(connection_owners, "apply_target") as apply, \
             patch.object(pennix, "_run_component") as run:
            with self.assertRaises(pennix.CliError):
                pennix.cmd_uninstall(args)
            apply.assert_not_called()
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
