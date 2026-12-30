"""Exact drift acceptance and the independent Paseo autostart contract."""
import hashlib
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
import _engine as engine
import apply_journal
import candidates
import component_lock
import connection_owners
import config_model
import owned_files
import path_env
import paseo_service
import pennix


class ConvergenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.env = patch.dict(os.environ, {"HOME": str(self.root), "XDG_STATE_HOME": str(self.root / "state"),
                                         "XDG_CONFIG_HOME": str(self.root / "config")})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.component = {"delivery": "package", "lock_source": "aur:example-bin", "probe": "example",
                          "package": {"source": "aur", "name": "example-bin"}}
        self.old = {"source": "aur:example-bin", "version": "1.0-1"}
        self.identity = {"manager": "pacman", "name": "example-bin", "version": "2.0-1", "command": "/usr/bin/example"}
        self.receipt = {"schema": 1, "component": "example", "source": "aur", "name": "example-bin", "version": "1.0"}
        self.receipt_path = engine._package_receipt_path("example")
        owned_files.replace(self.receipt_path, owned_files.json_bytes(self.receipt), None)

    def test_package_candidate_requires_old_receipt_lock_source_and_native_owner(self):
        with patch.object(engine, "package_identity", return_value=self.identity), patch.object(engine, "_version", return_value="2.0"):
            target, identity, receipt = engine.reconcile_candidate("example", self.component, self.root, self.old)
            self.assertEqual(target, {"source": self.old["source"], "version": "2.0-1"})
            self.assertEqual(identity["probe_version"], "2.0")
            self.assertEqual(receipt, self.receipt)
            for old in ({"source": "aur:other", "version": "1.0-1"}, {**self.old, "version": "0.1-1"}):
                with self.assertRaises(engine.BootstrapError):
                    engine.reconcile_candidate("example", self.component, self.root, old)
            self.receipt_path.unlink()
            with self.assertRaises(engine.BootstrapError):
                engine.reconcile_candidate("example", self.component, self.root, self.old)

    def test_pandoc_legacy_lua_receipt_needs_same_upstream_and_real_package_owner(self):
        raw = 'pandoc 3.11\nFeatures: +server +lua\nScripting engine: Lua 5.4\n'
        component = {'delivery':'package','lock_source':'arch:extra/pandoc-cli',
                     'package':{'source':'official','name':'pandoc-cli'},'version_args':['--version']}
        old = {'source':component['lock_source'],'version':'3.11-73'}
        identity = {'manager':'pacman','name':'pandoc-cli','version':'3.11-76','command':'/usr/bin/pandoc'}
        receipt = {'schema':1,'component':'pandoc','source':'official','name':'pandoc-cli','version':'5.4'}
        self.assertEqual(engine.normalize_version(raw), '3.11')
        with patch.object(engine,'_package_receipt',return_value=receipt), \
                patch.object(engine,'package_identity',return_value=identity), \
                patch.object(engine.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=raw,stderr='')):
            target, actual, _ = engine.reconcile_candidate('pandoc',component,self.root,old)
            self.assertEqual(target['version'],'3.11-76')
            self.assertEqual(actual['probe_version'],'3.11')
            for bad in ['5.3', 'untrusted']:
                with patch.object(engine,'_package_receipt',return_value={**receipt,'version':bad}), self.assertRaises(engine.BootstrapError):
                    engine.reconcile_candidate('pandoc',component,self.root,old)
            with self.assertRaises(engine.BootstrapError):
                engine.reconcile_candidate('pandoc',component,self.root,{**old,'version':'3.10-73'})
            with patch.object(engine,'package_identity',return_value={**identity,'version':'3.12-1'}), self.assertRaises(engine.BootstrapError):
                engine.reconcile_candidate('pandoc',component,self.root,old)

    def test_package_diagnostics_preserve_old_management_when_native_package_changed(self):
        component = {**self.component, "_lock_target": self.old, "native_config": {"owner": "example"}}
        with patch.object(engine, "package_identity", return_value=self.identity):
            status = pennix._package_diagnostics("example", component, "outdated")
        self.assertTrue(status["managed_record"])
        self.assertEqual(status["receipt_version"], "1.0")
        self.assertEqual(status["observed_identity"]["version"], "2.0-1")
        self.assertEqual(status["locked_identity"]["version"], "1.0-1")
        self.assertEqual(status["mismatch_reason"], "observed_identity_differs_from_lock")

    def test_libreoffice_build_number_receipt_needs_same_upstream_probe_and_native_files(self):
        component = {"delivery": "package", "lock_source": "arch:extra/libreoffice-fresh",
                     "package": {"source": "official", "name": "libreoffice-fresh"}}
        old = {"source": component["lock_source"], "version": "26.8.3-2"}
        identity = {"manager": "pacman", "name": "libreoffice-fresh", "version": "26.8.3-3",
                    "command": "/usr/lib/libreoffice/program/soffice"}
        receipt = {"version": "26.8.3.1"}
        with patch.object(engine, "_package_receipt", return_value=receipt), \
                patch.object(engine, "package_identity", return_value=identity), \
                patch.object(engine, "_version", return_value="26.8.3.1"), \
                patch.object(engine.subprocess, "run", return_value=SimpleNamespace(returncode=0, stderr="")):
            target, _, _ = engine.reconcile_candidate("libreoffice", component, self.root, old)
            self.assertEqual(target["version"], "26.8.3-3")
            for changed in [{"version": "26.8.4-1"}, {"name": "other-package"}]:
                with patch.object(engine, "package_identity", return_value={**identity, **changed}), \
                        self.assertRaises(engine.BootstrapError):
                    engine.reconcile_candidate("libreoffice", component, self.root, old)
            with patch.object(engine, "_package_receipt", return_value={"version": "26.8.3.2"}), \
                    self.assertRaises(engine.BootstrapError):
                engine.reconcile_candidate("libreoffice", component, self.root, old)
            with patch.object(engine.subprocess, "run", return_value=SimpleNamespace(returncode=1, stderr="altered")), \
                    self.assertRaisesRegex(engine.BootstrapError, "native package files"):
                engine.reconcile_candidate("libreoffice", component, self.root, old)

    def run_reconcile(self, *, fail_lock=False, confirmation=None, component_id="example", candidate=None):
        config = self.root / "workflow.config"
        lock = self.root / "components.lock.json"
        if not config.exists():
            config.write_text("same input")
            component_lock.write(lock, {"schema": 1, "components": {component_id: self.old}}, {component_id: self.old["source"]})
        args = SimpleNamespace(component=component_id, json=True)
        def load(_args):
            args.config_path = config
            args.component_lock_path = lock
            args.component_lock_sources = {component_id: self.old["source"]}
            args.component_lock = component_lock.read(lock, args.component_lock_sources)
            return SimpleNamespace(), config, {"components": {component_id: self.component}}
        replace = owned_files.replace
        def write(path, content, before, **kwargs):
            if path == lock and fail_lock:
                raise OSError("synthetic partial lock failure")
            return replace(path, content, before, **kwargs)
        with patch.object(pennix, "_load", side_effect=load), \
             patch.object(pennix.config_model, "selected_components", return_value={component_id}), \
             patch.object(pennix.config_model, "config_value", return_value=str(self.root)), \
             patch.object(engine, "package_identity", return_value=self.identity), \
             patch.object(engine, "_version", return_value=self.identity.get("probe_version", "2.0")), \
             patch.object(candidates, "resolve", return_value=candidate) as resolve, \
             patch.object(candidates, "resolve_npm", resolve), \
             patch.object(sys.stdin, "isatty", return_value=True), patch.object(sys.stdout, "isatty", return_value=True), \
             patch("builtins.input", side_effect=confirmation or (lambda _: "yes")), \
             patch.object(pennix, "_emit"), patch.object(owned_files, "replace", side_effect=write):
            try:
                return pennix.cmd_reconcile(args)
            finally:
                if candidate is not None:
                    self.npm_target = resolve.call_args.args[2]

    def test_paseo_reconcile_requires_old_proof_and_exact_archive_on_resume(self):
        key, name = "paseo-cli", "@getpaseo/cli"
        source = f"npm:{name}:latest"
        prefix = self.root / "prefix"
        package = prefix / "lib/node_modules" / name
        package.mkdir(parents=True)
        manifest = package / "package.json"
        manifest.write_text('{"name":"@getpaseo/cli","version":"0.20.3"}')
        command = package / "cli.js"
        exact_bytes = "verified CLI"
        command.write_text(exact_bytes)
        archive = self.root / "paseo.tgz"
        with tarfile.open(archive, "w:gz") as bundle:
            for path in (manifest, command):
                bundle.add(path, arcname=f"package/{path.name}")

        self.component = {"id": key, "delivery": "package", "lock_source": source,
                          "package": {"source": "npm", "name": name, "prefix": str(prefix)}}
        self.old = {"source": source, "version": "0.19.1", "sha256": "a" * 64}
        self.identity = {"manager": "npm", "name": name, "version": "0.20.3", "command": str(command),
                         "probe_version": "0.20.3"}
        receipt = {"schema": 1, "component": key, "source": "npm", "name": name, "version": self.old["version"],
                   "target": owned_files.target_identity()}
        self.receipt_path = engine._package_receipt_path(key)
        target = {"source": source, "version": "0.20.3", "sha256": "b" * 64}
        candidate = {**target, "path": str(archive)}
        with self.assertRaisesRegex(pennix.CliError, "same-target previous receipt"):
            self.run_reconcile(component_id=key, candidate=candidate)
        self.assertIsNone(apply_journal.read())
        owned_files.replace(self.receipt_path, owned_files.json_bytes(receipt), None)

        def tamper(_):
            command.write_text("changed after preview")
            return "yes"

        with self.assertRaisesRegex(pennix.CliError, "differ from the fixed archive"):
            self.run_reconcile(component_id=key, candidate=candidate, confirmation=tamper)
        self.assertIsNone(apply_journal.read())
        self.assertEqual(owned_files.read_json(self.receipt_path), receipt)
        command.write_text(exact_bytes)

        with self.assertRaisesRegex(OSError, "partial lock"):
            self.run_reconcile(component_id=key, candidate=candidate, fail_lock=True)
        active = apply_journal.read()
        self.assertEqual(active["steps"][0]["status"], "unknown")
        self.assertEqual(self.npm_target, {"version": target["version"]})
        command.write_text("changed before recovery")
        with self.assertRaisesRegex(pennix.CliError, "differ from the fixed archive"):
            self.run_reconcile(component_id=key, candidate=candidate)
        self.assertEqual(apply_journal.read(), active)
        self.assertEqual(self.npm_target, target)
        command.write_text(exact_bytes)
        self.assertEqual(self.run_reconcile(component_id=key, candidate=candidate), 0)
        self.assertIsNone(apply_journal.read())
        lock = self.root / "components.lock.json"
        self.assertEqual(component_lock.read(lock, {key: source})["components"][key], target)
        self.assertEqual(owned_files.read_json(self.receipt_path), {**receipt, "version": target["version"]})
        self.assertEqual(command.read_text(), exact_bytes)
        with self.assertRaisesRegex(engine.BootstrapError, "supports only"):
            engine.reconcile_candidate("not-paseo", self.component, self.root, self.old, npm_candidate=candidate)

    def test_reconcile_recovers_partial_receipt_lock_without_installing(self):
        with self.assertRaisesRegex(OSError, "partial lock"):
            self.run_reconcile(fail_lock=True)
        self.assertEqual(apply_journal.read()["steps"][0]["status"], "unknown")
        self.assertEqual(owned_files.read_json(self.receipt_path)["version"], "2.0")
        self.assertEqual(self.run_reconcile(), 0)
        self.assertIsNone(apply_journal.read())
        self.assertEqual(json.loads((self.root / "components.lock.json").read_text())["components"]["example"]["version"], "2.0-1")

    def test_pnpm_reconcile_and_frozen_adoption_use_exact_arch_version(self):
        key = "pnpm"
        source, version = "arch:extra/pnpm", "12.28.0-1"
        self.component = {"delivery": "package", "lock_source": source, "probe": "pnpm",
                          "package": {"source": "official", "name": key}}
        self.old = {"source": source, "version": version}
        self.identity = {"manager": "pacman", "name": key, "version": version, "command": "/usr/bin/pnpm"}
        receipt_path = engine._package_receipt_path(key)
        receipt = {"schema": 1, "component": key, "source": "official", "name": key, "version": "12.28.0"}
        owned_files.replace(receipt_path, owned_files.json_bytes(receipt), None)
        self.assertEqual(self.run_reconcile(component_id=key), 0)
        self.assertEqual(owned_files.read_json(receipt_path)["version"], version)

        config = self.root / "workflow.config"
        lock = self.root / "components.lock.json"
        lock_before = lock.read_bytes()
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root)}), \
                patch.object(config_model, "selected_components", return_value={key}), \
                patch.object(config_model, "config_value", side_effect=lambda _, name:
                             str(self.root) if name == "PENNIX_CODEX_HOME" else "y"), \
                patch.object(engine, "_command", return_value="/usr/bin/pnpm"), \
                patch.object(engine, "_version", side_effect=AssertionError("do not dispatch project pnpm")), \
                patch.object(pennix, "_run_component", side_effect=AssertionError("do not install")):
            for status in ("pending", "unknown"):
                with self.subTest(status=status):
                    before = owned_files.read(receipt_path, private=True)
                    owned_files.replace(receipt_path, owned_files.json_bytes(receipt), before)
                    frozen = self.old if status == "pending" else {**self.old, "sha256": "a" * 64}
                    active = apply_journal.start("apply", None, apply_journal.digest(config),
                        apply_journal.digest(lock), [{"id": "pnpm:adopt", "component": key,
                                                     "action": "adopt", "target": frozen}])
                    if status == "unknown":
                        apply_journal.unknown(active, "pnpm:adopt")
                    args = SimpleNamespace(resolve="completed", transaction=active["transaction"],
                        step="pnpm:adopt", json=True, component_lock_path=lock, component_lock_sources={key: source},
                        component_lock=component_lock.read(lock, {key: source}))
                    scope = object(), config, {"components": {key: self.component}}
                    with patch.object(pennix, "_load", return_value=scope), patch.object(pennix, "_emit"):
                        with patch.object(engine, "package_identity", return_value={**self.identity, "version": "12.28.0-2"}):
                            with self.assertRaisesRegex(pennix.CliError, "实装不等于冻结目标"):
                                pennix.cmd_recover(args)
                        self.assertEqual(apply_journal.read()["steps"][0]["status"], status)
                        with patch.object(engine, "package_identity", return_value=self.identity):
                            self.assertEqual(pennix.cmd_recover(args), 0)
                    self.assertIsNone(apply_journal.read())
                    self.assertEqual(owned_files.read_json(receipt_path)["version"], version)
                    self.assertEqual(lock.read_bytes(), lock_before)

    def test_recover_finishes_changed_lock_checkpoint_in_one_call(self):
        config = self.root / "workflow.config"
        lock = self.root / "components.lock.json"
        config.write_text("same input")
        sources = {"example": self.old["source"]}
        component_lock.write(lock, {"schema": 1, "components": {"example": self.old}}, sources)
        target = {**self.old, "version": "2.0-1"}
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root)}):
            active = apply_journal.start("update", "example", apply_journal.digest(config),
                apply_journal.digest(lock), [{"id": "example:upgrade", "component": "example",
                "action": "upgrade", "target": target}])
        apply_journal.unknown(active, "example:upgrade")
        args = SimpleNamespace(json=True, resolve="completed", transaction=active["transaction"],
            step="example:upgrade", component_lock_path=lock, component_lock_sources=sources,
            component_lock=component_lock.read(lock, sources))
        with patch.object(pennix, "_load", return_value=(object(), config, {"components": {"example": self.component}})), \
             patch.object(config_model, "config_value", return_value=str(self.root)), \
             patch.object(pennix, "_component_status", return_value={"state": "match", "ownership": "lifecycle"}), \
             patch.object(pennix, "_emit"):
            self.assertEqual(pennix.cmd_recover(args), 0)
        self.assertIsNone(apply_journal.read())
        self.assertEqual(component_lock.read(lock, sources)["components"]["example"], target)

    def test_confirmation_drift_stops_before_journal_or_receipt_change(self):
        def confirm(_):
            (self.root / "workflow.config").write_text("concurrent input")
            return "yes"
        with self.assertRaisesRegex(pennix.CliError, "确认期间"):
            self.run_reconcile(confirmation=confirm)
        self.assertIsNone(apply_journal.read())
        self.assertEqual(owned_files.read_json(self.receipt_path), self.receipt)

    def test_recover_missing_official_package_uses_frozen_target_and_upgrade_gate(self):
        self._recover_missing_arch_package('official')

    def test_recover_missing_aur_package_uses_frozen_target_and_upgrade_gate(self):
        self._recover_missing_arch_package('aur')

    def test_recover_missing_plugin_replays_frozen_native_install(self):
        config, lock = self.root / "workflow.config", self.root / "components.lock.json"
        config.write_text("same input")
        source = "codex-marketplace:https://example.invalid/marketplace.git:example@marketplace"
        sources = {"example": source}
        component = {"delivery": "plugin", "lock_source": source, "plugin": {"id": "example@marketplace"}}
        target = {"source": source, "version": "1.0", "ref": "a" * 40}
        component_lock.write(lock, {"schema": 1, "components": {}}, sources)
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root)}):
            active = apply_journal.start("apply", None, apply_journal.digest(config), apply_journal.digest(lock), [
                {"id": "example:install", "component": "example", "action": "install", "target": target}])
        apply_journal.unknown(active, "example:install")
        args = SimpleNamespace(json=True, resolve="completed", transaction=active["transaction"],
                               step="example:install", component_lock_path=lock, component_lock_sources=sources,
                               component_lock=component_lock.read(lock, sources))
        with patch.object(pennix, "_load", return_value=(object(), config, {"components": {"example": component}})), \
             patch.object(config_model, "config_value", return_value=str(self.root)), \
             patch.object(engine, "probe_component", return_value=("match", None)) as probe, \
             patch.object(pennix.candidates, "resolve", return_value=target) as resolve, \
             patch.object(pennix, "_run_component") as install, \
             patch.object(pennix, "_component_status", return_value={"state": "match"}), \
             patch.object(engine, "_plugin_owned", side_effect=lambda *_: install.called), \
             patch.object(pennix, "_emit"):
            with self.assertRaises(pennix.CliError):
                pennix.cmd_recover(args)
            install.assert_not_called()
            self.assertEqual(apply_journal.step(apply_journal.read(), "example:install")["status"], "unknown")
            probe.return_value = ("missing", None)
            self.assertEqual(pennix.cmd_recover(args), 0)
            self.assertEqual(resolve.call_args.args[2], target)
            self.assertEqual(install.call_args.args[3], "install")
            self.assertIsNone(apply_journal.read())
            self.assertEqual(component_lock.read(lock, sources)["components"]["example"], target)

    def _recover_missing_arch_package(self, source):
        config, lock = self.root/'workflow.config', self.root/'components.lock.json'
        config.write_text('same input')
        sources = {'example': 'arch:extra/example' if source == 'official' else 'aur:example'}
        component = {'delivery': 'package', 'package': {'source': source, 'name': 'example'}}
        target = {'source': sources['example'], 'version': '2.0-1', 'sha256': 'a'*64}
        if source == 'aur':
            target['ref'] = 'b'*40
        component_lock.write(lock, {'schema': 1, 'components': {}}, sources)
        for upgraded, absent in [(False, True), (True, False), (True, True)]:
            with self.subTest(upgraded=upgraded, absent=absent), patch.dict(os.environ,
                    {'XDG_STATE_HOME': str(self.root/f'state-{upgraded}-{absent}')}):
                with patch.dict(os.environ, {'CODEX_HOME': str(self.root)}):
                    active = apply_journal.start('apply', None, apply_journal.digest(config), apply_journal.digest(lock), [
                        {'id': 'system-upgrade', 'component': 'system', 'action': 'upgrade', 'target': {}},
                        {'id': 'example:install', 'component': 'example', 'action': 'install', 'target': target}])
                if upgraded:
                    active = apply_journal.verified(active, 'system-upgrade', {})
                apply_journal.unknown(active, 'example:install')
                args = SimpleNamespace(json=True, resolve='completed', transaction=active['transaction'],
                    step='example:install', component_lock_path=lock, component_lock_sources=sources,
                    component_lock=component_lock.read(lock, sources))
                with patch.object(pennix, '_load', return_value=(object(), config, {'components': {'example': component}})), \
                     patch.object(config_model, 'config_value', return_value=str(self.root)), \
                     patch.object(engine, 'package_absent', return_value=absent), \
                     patch.object(pennix.candidates, 'resolve', return_value={'path': '/verified'}) as resolve, \
                     patch.object(pennix, '_run_component') as install, \
                     patch.object(pennix, '_component_status', side_effect=lambda *_: {'state': 'match', 'ownership': 'lifecycle' if install.called else 'external'}), \
                     patch.object(pennix, '_emit'):
                    if upgraded and absent:
                        self.assertEqual(pennix.cmd_recover(args), 0)
                        self.assertEqual(resolve.call_args.args[2], target)
                        self.assertEqual(install.call_args.args[3], 'install')
                        self.assertIsNone(apply_journal.read())
                        self.assertEqual(component_lock.read(lock, sources)['components']['example'], target)
                    else:
                        with self.assertRaises(pennix.CliError): pennix.cmd_recover(args)
                        install.assert_not_called()
                        self.assertEqual(apply_journal.step(apply_journal.read(), 'example:install')['status'], 'unknown')

    def test_resume_refuses_new_installed_identity(self):
        with self.assertRaises(OSError):
            self.run_reconcile(fail_lock=True)
        self.identity["version"] = "3.0-1"
        with self.assertRaisesRegex(pennix.CliError, "实际身份"):
            self.run_reconcile()
        self.assertIsNotNone(apply_journal.read())

    def test_windsurf_owner_inputs_do_not_read_central_secret(self):
        spec = {"values": {}, "secrets": {"api_key": "windsurf.api_key"}}
        with patch.object(connection_owners.config_model, "config_value", return_value="y"), \
             patch.object(connection_owners.secret_store, "get", side_effect=AssertionError("central secret read")):
            self.assertEqual(connection_owners._inputs("windsurf", spec, object(), self.root), ({"credential_mode": "owner"}, {}))

    def test_plugin_reconcile_reads_installed_cache_independently_of_old_marketplace(self):
        source = "https://example.test/ponytail.git"
        component = {"lock_source": "codex-marketplace:fixture", "plugin": {
            "id": "ponytail@ponytail", "marketplace": {"name": "ponytail", "source": source}}}
        market = self.root / "market"
        cache = self.root / "plugins/cache/ponytail/ponytail/5.3.3"
        for path, version in ((market, "5.3.2"), (cache, "5.3.3")):
            (path / ".codex-plugin").mkdir(parents=True)
            (path / ".codex-plugin/plugin.json").write_text(json.dumps({"name": "ponytail", "version": version}))
        installed = [{"pluginId": "ponytail@ponytail", "enabled": True, "version": "5.3.3", "source": {"url": source}}]
        dirty = False
        def native(args, **_kwargs):
            if args[0] == "git":
                text = ("?? changed.txt\n" if dirty else "") if "status" in args else ("a" if args[2] == str(market) else "b") * 40
            elif args[1:3] == ["plugin", "list"]:
                text = json.dumps({"installed": installed})
            else:
                text = json.dumps({"marketplaces": [{"name": "ponytail", "root": str(market), "marketplaceSource": {"source": source}}]})
            return SimpleNamespace(returncode=0, stdout=text, stderr="")
        with patch.object(engine.shutil, "which", return_value="/usr/bin/codex"), patch.object(engine.subprocess, "run", side_effect=native):
            self.assertIsNone(engine._plugin_snapshot(component, self.root))
            self.assertEqual(engine._plugin_snapshot(component, self.root, installed_only=True)["ref"], "b" * 40)
            dirty = True
            self.assertIsNone(engine._plugin_snapshot(component, self.root, installed_only=True))
            dirty = False
            installed.append({"pluginId": "another@ponytail"})
            self.assertIsNone(engine._plugin_snapshot(component, self.root, installed_only=True))

    def test_plugin_alignment_uses_only_native_exact_ref_and_checks_failure(self):
        component = {"plugin": {"id": "ponytail@ponytail", "marketplace": {"name": "ponytail", "source": "https://example.test/p.git"}}}
        target = {"source": "codex-marketplace:fixture", "version": "5.3.3", "ref": "b" * 40}
        with patch.object(engine, "_plugin_snapshot", side_effect=[None, target, target]), \
             patch.object(engine, "_prepare_plugin_marketplace"), patch.object(engine.shutil, "which", return_value="codex"), \
             patch.object(engine.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            engine.align_plugin(component, self.root, target)
        self.assertEqual(run.call_args_list[0].args[0], ["codex", "plugin", "marketplace", "add", "https://example.test/p.git", "--ref", "b" * 40, "--json"])
        self.assertEqual(run.call_args_list[1].args[0], ["codex", "plugin", "add", "ponytail@ponytail", "--json"])
        with patch.object(engine, "_plugin_snapshot", side_effect=[None, target]), \
             patch.object(engine, "_prepare_plugin_marketplace"), patch.object(engine.shutil, "which", return_value="codex"), \
             patch.object(engine.subprocess, "run", return_value=SimpleNamespace(returncode=1)):
            with self.assertRaisesRegex(engine.BootstrapError, "journal retained"):
                engine.align_plugin(component, self.root, target)

    def test_stopped_daemon_is_compatible_with_enabled_autostart(self):
        paseo, home = self.root / "paseo", self.root / "paseo-home"
        replies = [SimpleNamespace(returncode=0, stdout=json.dumps({"pid": None, "home": str(home)}), stderr=""),
                   SimpleNamespace(returncode=0, stdout="LoadState=loaded\nUnitFileState=enabled\nActiveState=inactive\nResult=success\n", stderr="")]
        with patch.object(paseo_service.subprocess, "run", side_effect=replies):
            state = paseo_service.runtime(paseo, home, "login", False)
        self.assertEqual(state["state"], "current")
        self.assertFalse(state["running"])
        with patch.object(paseo_service, "_config_get", side_effect=[(True, "127.0.0.1:6767"), (True, {"mode": "all"})]), \
             patch.object(paseo_service, "skills", return_value={"available": ["paseo", "future-native-skill"]}), \
             patch.object(paseo_service, "_managed_skills", return_value=["paseo", "future-native-skill"]):
            observed = paseo_service.observe(paseo, home, "127.0.0.1:6767", "1.0", state)
        self.assertEqual(observed["state"], "current")
        self.assertEqual(observed["versions"]["state"], "not_run")
        self.assertFalse(observed["restart_required"])

    def test_bus_failure_is_unknown_not_disabled(self):
        replies = [SimpleNamespace(returncode=0, stdout='{"pid":null}', stderr=""),
                   SimpleNamespace(returncode=1, stdout="", stderr="Failed to connect to bus")]
        with patch.object(paseo_service.subprocess, "run", side_effect=replies):
            self.assertEqual(paseo_service.runtime(self.root / "paseo", self.root, "login", False)["state"], "unknown")

    def test_plan_keeps_stopped_login_autostart_and_existing_path(self):
        path = config_model.init(str(self.root / "workflow.config"), defconfig=str(
            Path(__file__).resolve().parents[1] / "config/defconfig-wsl"))
        kconf, _ = config_model.load(str(path))
        args = SimpleNamespace(component_lock={"components": {}})
        state = {"state": "current", "running": False, "healthy": False, "enabled": True}
        observed = {"state": "current", "restart_required": False, "skills_sync": {"state": "current"}}
        path_env.apply(str(self.root / ".local"))
        with patch.object(pennix, "_load", return_value=(kconf, path, {"components": {}})), \
             patch.object(paseo_service, "inspect", return_value="current"), \
             patch.object(paseo_service, "runtime", return_value=state), \
             patch.object(paseo_service, "observe", return_value=observed), \
             patch.object(pennix, "_relay_plan", return_value=None), \
             patch.object(connection_owners, "plan", return_value={}):
            plan = pennix._plan(args)
        self.assertEqual(plan["components"]["paseo-autostart"]["action"], "keep")
        self.assertFalse(plan["components"]["paseo-autostart"]["run"])
        self.assertEqual(plan["side_effects"]["path"]["action"], "keep")

    def test_legacy_unit_is_recognized_and_migrates_without_stopping_independent_daemon(self):
        paseo, home = self.root / "paseo", self.root / "paseo-home"
        paseo.touch()
        unit = paseo_service.unit_path()
        legacy = paseo_service._legacy_unit(paseo, home).encode()
        owned_files.replace(unit, legacy, None)
        receipt = {"schema": 1, "paseo": str(paseo), "home": str(home),
                   "unit_digest": hashlib.sha256(legacy).hexdigest()}
        owned_files.replace(paseo_service._receipt_path(), owned_files.json_bytes(receipt), None)
        self.assertEqual(paseo_service.inspect(paseo, home), "migration-required")
        runtime = {"state": "current", "running": True, "healthy": True, "enabled": True, "active": False}
        with patch.object(paseo_service, "runtime", return_value=runtime), \
             patch.object(paseo_service, "_systemctl") as systemctl, patch.object(paseo_service, "_run_daemon") as daemon:
            paseo_service.apply("login", paseo, home, "127.0.0.1:6767", False)
        daemon.assert_not_called()
        self.assertEqual([call.args for call in systemctl.call_args_list], [("daemon-reload",)])
        self.assertEqual(paseo_service.inspect(paseo, home), "current")
        with patch.object(paseo_service, "runtime", return_value=runtime), \
             patch.object(paseo_service, "_systemctl") as systemctl, patch.object(paseo_service, "_run_daemon") as daemon:
            paseo_service.apply("off", paseo, home, "127.0.0.1:6767", False)
        daemon.assert_not_called()
        self.assertNotIn("--now", str(systemctl.call_args_list))

    def test_native_restart_never_proxies_through_systemd_or_revives_stopped_daemon(self):
        for running in (False, True):
            state = {"state": "current", "running": running, "healthy": running}
            with patch.object(paseo_service, "runtime", return_value=state), \
                 patch.object(paseo_service, "assert_no_active_work"), \
                 patch.object(paseo_service, "_run_daemon") as daemon, patch.object(paseo_service, "_systemctl") as systemctl:
                paseo_service.restart(self.root / "paseo", self.root, "login")
            systemctl.assert_not_called()
            self.assertEqual(daemon.call_count, int(running))

    def test_active_legacy_migration_guards_work_and_recovers_partial_stop(self):
        paseo, home = self.root / "paseo", self.root / "paseo-home"
        paseo.touch()
        unit = paseo_service.unit_path()
        legacy = paseo_service._legacy_unit(paseo, home).encode()
        owned_files.replace(unit, legacy, None)
        owned_files.replace(paseo_service._receipt_path(), owned_files.json_bytes({
            "schema": 1, "paseo": str(paseo), "home": str(home),
            "unit_digest": hashlib.sha256(legacy).hexdigest()}), None)
        state = {"state": "current", "running": True, "healthy": True,
                 "enabled": True, "active": True, "pid": os.getpid()}
        group = Path(f"/proc/{os.getpid()}/cgroup").read_text().splitlines()[0].split(":", 2)[-1]
        with patch.object(paseo_service, "runtime", return_value=state), \
             patch.object(paseo_service.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=group)), \
             patch.object(paseo_service, "assert_no_active_work", side_effect=paseo_service.PaseoServiceError("active work")), \
             patch.object(paseo_service, "_systemctl") as systemctl:
            with self.assertRaisesRegex(paseo_service.PaseoServiceError, "active work"):
                paseo_service.apply("login", paseo, home, "127.0.0.1:6767", False)
            systemctl.assert_not_called()
        def control(*args):
            if args[0] == "stop":
                raise paseo_service.PaseoServiceError("partial stop failure")
        with patch.object(paseo_service, "runtime", return_value=state), \
             patch.object(paseo_service.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=group)), \
             patch.object(paseo_service, "assert_no_active_work"), \
             patch.object(paseo_service, "_systemctl", side_effect=control) as systemctl:
            with self.assertRaisesRegex(paseo_service.PaseoServiceError, "恢复失败"):
                paseo_service.apply("login", paseo, home, "127.0.0.1:6767", False)
        self.assertNotIn(("start", unit.stem), [call.args for call in systemctl.call_args_list])
        self.assertEqual(unit.read_bytes(), legacy)


if __name__ == "__main__":
    unittest.main()
