import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import apply_journal
import codex_config
import config_model
import pennix
import taste


class TasteScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.codex = self.home / ".codex"
        self.codex.mkdir(mode=0o700)
        env = patch.dict(os.environ, {"HOME": str(self.home), "CODEX_HOME": str(self.codex),
            "XDG_STATE_HOME": str(self.home / "state"), "XDG_CONFIG_HOME": str(self.home / "config")})
        env.start()
        self.addCleanup(env.stop)
        self.config = config_model.init()
        kconf, _ = config_model.load(str(self.config))
        codex_config.apply(self.codex / "config.toml", config_model.values(kconf))
        for key in ("PENNIX_COMPONENT_GPT_WITH_TASTE", "PENNIX_TASTE_HOOKS", "PENNIX_SYSTEM_UPGRADE"):
            kconf.syms[key].set_value("y")
        config_model.write(kconf, self.config)
        self.installed = False
        self.installs = 0
        self.original = pennix._run_component
        self.emit = self.enter(patch.object(pennix, "_emit"))
        self.enter(patch.object(pennix, "_plan", side_effect=AssertionError("no global preflight")))
        self.original_inspect = taste.inspect
        self.inspector = self.enter(patch.object(taste, "inspect", side_effect=self.inspect))
        self.runner = self.enter(patch.object(pennix, "_run_component", side_effect=self.run_component))

    def enter(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def inspect(self, component, home, *, enabled):
        return {"state": "match" if self.installed else "missing", "owned": self.installed,
                "available": self.installed and codex_config._get(
                    codex_config._read(home / "config.toml")[0], "model_instructions_file") == str(home / taste.MAIN)}

    def run_component(self, args, catalog, key, action, **kwargs):
        if key == taste.KEY:
            self.installs += 1
            self.installed = True
            return "installed"
        self.assertEqual((key, action), ("codex-config", "configure"))
        return self.original(args, catalog, key, action, **kwargs)

    def args(self, command="apply"):
        return pennix.parser().parse_args([command, "--component", taste.KEY,
                                           "--config", str(self.config), "--json"])

    def test_only_taste_and_main_despite_system_upgrade_and_idempotent(self):
        args = self.args("plan")
        self.assertEqual(pennix.cmd_plan(args), 0)
        value = self.emit.call_args.args[0]
        self.assertEqual(set(value["components"]), {taste.KEY, "codex-config"})
        self.assertEqual(value["side_effects"], {"system_upgrade": False})
        before = codex_config._read(self.codex / "config.toml")[0].unwrap()
        self.assertEqual(pennix.cmd_apply(self.args()), 0)
        after = codex_config._read(self.codex / "config.toml")[0].unwrap()
        self.assertEqual(after.pop("model_instructions_file"), str(self.codex / taste.MAIN))
        self.assertEqual(after, before)
        self.assertIsNone(apply_journal.read())
        self.assertEqual(pennix.cmd_apply(self.args()), 0)
        self.assertEqual(self.installs, 1)

    def test_retired_provider_records_allow_only_main_change(self):
        path = self.codex / "config.toml"
        kconf, _ = config_model.load(str(self.config))
        kconf.syms["PENNIX_COMPONENT_GPT_WITH_TASTE"].set_value("n")
        for key, value in {"MANAGED_TEMPLATE": "y", "PROVIDER_CUSTOM": "y", "PROVIDER_ID": "retired",
                           "PROVIDER_URL": "https://example.test/v1", "PROVIDER_NAME": "Fixture"}.items():
            kconf.syms[f"PENNIX_CODEX_{key}"].set_value(value)
        codex_config.apply(path, config_model.values(kconf))
        kconf.syms["PENNIX_CODEX_PROVIDER_ID"].set_value("active")
        values = config_model.values(kconf)
        codex_config.apply(path, values)
        record = codex_config._load_record(path)
        retired = {key: value for key, value in record["after"].items()
                   if key.startswith("model_providers.retired.")}
        self.assertTrue(retired)
        self.assertEqual(set(retired.values()), {None})
        self.assertEqual(codex_config.inspect(path, values)["state"], "current")
        kconf.syms["PENNIX_COMPONENT_GPT_WITH_TASTE"].set_value("y")
        kconf.syms["PENNIX_TASTE_HOOKS"].set_value("y")
        config_model.write(kconf, self.config)
        before = codex_config._read(path)[0].unwrap()
        self.assertEqual(pennix.cmd_plan(self.args("plan")), 0)
        self.assertEqual(pennix.cmd_apply(self.args()), 0)
        after = codex_config._read(path)[0].unwrap()
        self.assertEqual(after.pop("model_instructions_file"), str(self.codex / taste.MAIN))
        self.assertEqual(after, before)
        self.assertEqual(codex_config._load_record(path)["before"], {
            **record["before"], "model_instructions_file": None})
        self.assertEqual(pennix.cmd_apply(self.args()), 0)
        self.assertEqual(self.installs, 1)
        doc, _ = codex_config._read(path)
        codex_config._set(doc, "model_providers.retired.name", "External change")
        path.write_text(codex_config.dumps(doc))
        with self.assertRaisesRegex(codex_config.CodexConfigError, "外部漂移"):
            pennix.cmd_plan(self.args("plan"))

    def test_main_failure_keeps_same_transaction_and_requires_recovery(self):
        with patch.object(codex_config, "apply", side_effect=RuntimeError("write interrupted")):
            with self.assertRaisesRegex(RuntimeError, "write interrupted"):
                pennix.cmd_apply(self.args())
        active = apply_journal.read()
        self.assertEqual([s["status"] for s in active["steps"]], ["verified", "unknown"])
        with self.assertRaisesRegex(pennix.CliError, "recover"):
            pennix.cmd_apply(self.args())
        evidence = codex_config.recover(self.codex / "config.toml", active, active["steps"][1], "not-started")
        self.assertEqual(evidence["effect"], "none")
        apply_journal.rejected(apply_journal.read(), active["steps"][1]["id"], "none")
        self.assertEqual(pennix.cmd_apply(self.args()), 0)
        self.assertEqual(self.installs, 1)
        self.assertIsNone(apply_journal.read())

    def test_transaction_targets_inputs_scope_and_unknown_are_not_replayed(self):
        args = self.args()
        _, _, steps = pennix._scoped_taste_plan(args)
        active = pennix._open_transaction(args, "apply", taste.KEY, steps)
        pennix._check_scoped_taste_transaction(args, active, steps)
        for kind in ("source", "enabled", "component", "extra-step", "config", "lock", "unknown"):
            changed = copy.deepcopy(active)
            if kind == "source":
                changed["steps"][0]["target"]["source"]["commit"] = "0" * 40
            elif kind == "enabled":
                changed["steps"][0]["target"]["enabled"] = False
            elif kind == "component":
                changed["component"] = None
            elif kind == "extra-step":
                changed["steps"].append(copy.deepcopy(steps[0]))
            elif kind in ("config", "lock"):
                changed[kind + "_digest"] = "0" * 64
            else:
                changed["steps"][0]["status"] = "unknown"
            with self.subTest(kind=kind), self.assertRaises(pennix.CliError):
                pennix._check_scoped_taste_transaction(args, changed, steps)
        self.assertEqual(self.installs, 0)

    def test_unrelated_preferences_and_foreign_main_fail_before_install(self):
        kconf, _ = config_model.load(str(self.config))
        kconf.syms["PENNIX_CODEX_GOALS"].set_value("n")
        config_model.write(kconf, self.config)
        with self.assertRaisesRegex(codex_config.CodexConfigError, "其他 Codex"):
            pennix.cmd_apply(self.args())
        self.assertEqual(self.installs, 0)
        self.assertIsNone(apply_journal.read())

    def test_foreign_main_and_missing_config_ownership_fail_closed(self):
        path = self.codex / "config.toml"
        doc, _ = codex_config._read(path)
        doc["model_instructions_file"] = "/foreign/main.md"
        path.write_text(codex_config.dumps(doc))
        with self.assertRaises(codex_config.CodexConfigError):
            pennix.cmd_apply(self.args())
        codex_config._state_path().unlink()
        with self.assertRaisesRegex(codex_config.CodexConfigError, "既有受管"):
            pennix.cmd_apply(self.args())
        self.assertEqual(self.installs, 0)

    @unittest.skipUnless(os.environ.get("PENNIX_TASTE_TEST_ARCHIVE"), "explicit public release archive required")
    def test_real_native_scoped_install_and_repeat(self):
        self.inspector.side_effect = self.original_inspect
        self.runner.side_effect = self.original
        source_plan = taste.source_plan
        with patch.object(taste, "source_plan", side_effect=lambda component, archive=None:
                          source_plan(component, Path(os.environ["PENNIX_TASTE_TEST_ARCHIVE"]))):
            self.assertEqual(pennix.cmd_apply(self.args()), 0)
            self.assertIsNone(apply_journal.read())
            self.assertEqual(pennix.cmd_apply(self.args()), 0)
            self.assertEqual(self.emit.call_args.args[0]["results"][taste.KEY], "no-op")
            # Native uninstall is exercised by the full-owner test; this fixture's
            # temporary HOME owns all installed assets and registration.
