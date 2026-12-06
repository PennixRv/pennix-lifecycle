"""Plan-local query reuse and preparation feedback, using isolated processes."""
from contextlib import ExitStack
import copy
import io
import json
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import _engine as engine
import component_lock
import config_model
import pennix
import update_inventory


class PlanQueries(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pennix-plan-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "queries"
        self.version = self.root / "version"
        self.version.write_text("3.5")
        environment = patch.dict(os.environ, {
            "HOME": str(self.root), "CODEX_HOME": str(self.root / "codex"),
            "XDG_CONFIG_HOME": str(self.root / "config"), "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "PATH": str(self.bin) + ":/usr/bin", "QUERY_LOG": str(self.log),
            "FIXTURE_VERSION": str(self.version)})
        environment.start()
        self.addCleanup(environment.stop)
        script = """#!/usr/bin/python3
import os, sys, time
from pathlib import Path
name = Path(sys.argv[0]).name
with open(os.environ['QUERY_LOG'], 'a') as log:
    log.write(name + ' ' + ' '.join(sys.argv[1:]) + '\\n')
time.sleep(0.005)
version = Path(os.environ['FIXTURE_VERSION']).read_text()
print('tmux' if name == 'pacman' and sys.argv[1] in ('-Qoq', '-Qq') else 'tmux ' + version)
"""
        for name in ("tmux", "pacman"):
            path = self.bin / name
            path.write_text(script)
            path.chmod(0o700)
        self.component = {"id": "tmux", "delivery": "package", "probe": "tmux",
                          "version_args": ["-V"], "lock_source": "arch:tmux",
                          "package": {"source": "official", "name": "tmux"}}
        self.catalog = {"components": {"tmux": self.component}, "configuration_targets": {}}
        self.config = self.root / "workflow.config"
        self.config.write_text("fixture")
        self.lock = self.root / "components.lock.json"
        self.entry = {"source": "arch:tmux", "version": "3.5", "sha256": "a" * 64}
        component_lock.write(self.lock, {"schema": 1, "components": {"tmux": self.entry}},
                             {"tmux": "arch:tmux"})
        engine._write_package_receipt("tmux", self.component, "3.5")
        self.log.write_text("")
        self.selected = {"tmux"}
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.loads = self.stack.enter_context(patch.object(pennix, "_load", side_effect=self.load))
        self.stack.enter_context(patch.object(config_model, "selected_components",
                                              side_effect=lambda _: self.selected))
        self.stack.enter_context(patch.object(config_model, "config_value", side_effect=self.value))
        self.stack.enter_context(patch.object(config_model, "choice_value", return_value="off"))
        self.stack.enter_context(patch.object(pennix.paseo_service, "inspect", return_value="absent"))
        self.stack.enter_context(patch.object(pennix, "_relay_plan", return_value=None))
        self.stack.enter_context(patch.object(update_inventory, "arch", return_value={
            "state": "current", "installed": {"tmux": "3.5"}, "upgrades": [],
            "available": {"tmux": "3.5"}}))
        self.stack.enter_context(patch.object(pennix.paseo_plugins, "inventory", return_value={}))
        self.kconf = SimpleNamespace(syms={})

    def value(self, _, key):
        return {"PENNIX_CODEX_HOME": str(self.root / "codex"),
                "PENNIX_PASEO_HOME": str(self.root / "paseo"),
                "PENNIX_SECRETS_FILE": str(self.root / "secrets")}.get(key, "n")

    def load(self, args):
        args.kconf, args.config_path, args.codex_home = self.kconf, self.config, self.root / "codex"
        args.config_snapshot = self.config.read_bytes()
        args.component_lock = {"schema": 1, "components": {"tmux": self.entry}}
        args.component_lock_path = self.lock
        args.component_lock_snapshot = self.lock.read_bytes()
        return self.kconf, self.config, copy.deepcopy(self.catalog)

    def counts(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def measure(self):
        started = time.monotonic()
        report, value, _ = pennix._updates(pennix.parser().parse_args(["updates", "--json"]))
        return {"seconds": time.monotonic() - started, "loads": self.loads.call_count,
                "queries": self.counts(), "action": value["components"]["tmux"]["action"],
                "source_state": report["components"]["tmux"]["state"]}

    def test_one_identity_query_set_per_plan_and_one_load_per_inventory(self):
        with patch.object(pennix, "_plan", wraps=pennix._plan) as plan:
            measurement = self.measure()
        self.assertEqual(plan.call_count, 1)
        self.assertEqual(measurement["loads"], 1)
        self.assertEqual(measurement["action"], "keep")
        self.assertEqual(measurement["source_state"], "current")
        queries = self.counts()
        for query in ("tmux -V", "pacman -Q tmux", "pacman -Qn tmux"):
            self.assertEqual(queries.count(query), 1, queries)
        self.assertEqual(sum(line.startswith("pacman -Qoq ") for line in queries), 1)

    def test_next_plan_and_deselected_owned_package_are_rechecked(self):
        args = pennix.parser().parse_args(["plan", "--json"])
        first = pennix._plan(args)
        self.assertEqual(first["components"]["tmux"]["action"], "keep")
        self.log.write_text("")
        self.selected = set()
        second = pennix._plan(args)
        self.assertEqual(second["components"]["tmux"]["action"], "uninstall")
        self.assertEqual(self.counts().count("pacman -Q tmux"), 1)
        self.version.write_text("3.6")
        third = pennix._plan(args)
        self.assertEqual(third["components"]["tmux"]["action"], "keep")
        self.assertEqual(third["components"]["tmux"]["ownership"], "external")

    def test_query_scope_is_discarded_on_failure_and_never_used_by_a_writer(self):
        command = str(self.bin / "tmux")
        with self.assertRaisesRegex(RuntimeError, "fixture"):
            with engine.plan_queries():
                self.assertEqual(engine._version(self.component, command), "3.5")
                self.assertEqual(engine._version(self.component, command), "3.5")
                raise RuntimeError("fixture")
        self.version.write_text("3.6")
        self.assertEqual(engine._version(self.component, command), "3.6")
        self.assertEqual(engine._version(self.component, command), "3.6")
        self.assertEqual(self.counts().count("tmux -V"), 3)

    def test_apply_replans_before_writing_instead_of_reusing_approved_identity(self):
        args = pennix.parser().parse_args(["apply", "--json"])
        with patch.object(pennix, "_preflight_pending_owners",
                          side_effect=lambda *_: self.version.write_text("3.6")), \
                patch.object(pennix, "_apply_steps", return_value=[]), \
                patch.object(pennix, "_journal_for_apply") as journal, \
                patch.object(pennix.path_env, "plan", return_value={"action": "keep"}):
            def transaction(*_, create=False):
                self.assertFalse(create, "must reject drift before creating a journal")
                return None, False
            journal.side_effect = transaction
            with self.assertRaisesRegex(pennix.CliError, "资源或归属已变化"):
                pennix.cmd_apply(args)
        self.assertEqual(self.loads.call_count, 2)
        self.assertEqual(self.counts().count("pacman -Q tmux"), 2)
        self.assertIsNone(pennix.apply_journal.read())

    def test_functional_check_uses_the_catalog_from_its_one_fresh_plan(self):
        def value(kconf, key):
            return "y" if key == "PENNIX_FUNCTIONAL_CHECKS" else self.value(kconf, key)
        with patch.object(config_model, "config_value", side_effect=value), \
                patch.object(pennix.connection_owners, "functional_checks", return_value={}) as check, \
                patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(pennix.cmd_check(pennix.parser().parse_args(["check", "--json"])), 0)
        self.assertEqual(self.loads.call_count, 1)
        self.assertEqual(json.loads(stdout.getvalue())["components"]["tmux"]["action"], "keep")
        check.assert_called_once()


class PreparationOutput(unittest.TestCase):
    def test_real_package_child_noise_does_not_pollute_confirmed_json(self):
        code = '''
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import _engine as engine
import pennix
args = pennix.parser().parse_args(["update", "--all", "--confirm", "a" * 64, "--json"])
args.codex_home = Path.home() / "codex"
component = {"package": {"source": "npm", "name": "fixture"}}
def execute(args):
    result = engine.component_operation(args, {}, "fixture", component, "install")
    pennix._emit({"operation": "update", "result": result}, args.json)
    return 0
args.function = execute
with patch.object(pennix, "parser", return_value=SimpleNamespace(parse_args=lambda _: args)), \\
     patch.object(engine.host, "detect_host", return_value={"supported": True, "installers": {"npm": "npm"}}), \\
     patch.object(engine, "probe_component", side_effect=[("missing", None), ("match", "1"), ("match", "1")]), \\
     patch.object(engine, "package_owned", return_value=False), \\
     patch.object(engine, "_ensure_npm_prefix"), patch.object(engine, "_write_package_receipt"), \\
     patch.object(engine.host, "package_install_command", return_value=[
         sys.executable, "-c", "import sys; print('child stdout'); print('child stderr',file=sys.stderr)"]):
    raise SystemExit(pennix.main([]))
'''
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run([sys.executable, "-B", "-c", code, str(Path(pennix.__file__).parent)],
                env={**os.environ, "HOME": home, "CODEX_HOME": home + "/codex",
                     "XDG_STATE_HOME": home + "/state", "XDG_CONFIG_HOME": home + "/config"},
                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"operation": "update", "result": "changed"})
        self.assertIn("child stdout", result.stderr)
        self.assertIn("child stderr", result.stderr)

    def test_failed_stage_is_reported_as_unfinished_without_changing_the_error(self):
        import progress
        error = OSError("fixture")
        with patch("sys.stderr", new_callable=io.StringIO) as stderr:
            with self.assertRaises(OSError) as raised:
                with progress.stage("固定候选"):
                    raise error
        self.assertIs(raised.exception, error)
        self.assertIn("未完成", stderr.getvalue())

    def test_slow_stage_reports_before_completion_in_a_real_pty(self):
        master, slave = pty.openpty()
        code = (
            "import sys,time; from pathlib import Path; "
            f"sys.path.insert(0,{str(Path(pennix.__file__).parent)!r}); "
            "import paseo_service; "
            "from unittest.mock import patch; "
            "delay=lambda *a,**k: (time.sleep(0.4), "
            "type('Result',(),{'returncode':0,'stderr':''})())[1]; "
            "skills=lambda *a,**k: {'version':'1.0.0'}; "
            "patch.object(paseo_service.subprocess,'run',side_effect=delay).start(); "
            "patch.object(paseo_service,'skills',side_effect=skills).start(); "
            "paseo_service.preflight_candidate({'version':'1.0.0','path':'/fixture.tgz'}); "
            "print('finished')"
        )
        with tempfile.TemporaryDirectory() as home:
            process = subprocess.Popen([sys.executable, "-B", "-c", code], stdout=subprocess.PIPE,
                                       stderr=slave, env={**os.environ, "HOME": home})
            os.close(slave)
            try:
                ready, _, _ = select.select([master], [], [], 3)
                self.assertTrue(ready)
                first = os.read(master, 4096).decode()
                self.assertIn("Paseo", first)
                self.assertIsNone(process.poll(), first)
                stdout, _ = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 0)
                self.assertEqual(stdout, b"finished\n")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
                os.close(master)


if __name__ == "__main__":
    unittest.main()
