import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import apply_journal
import owned_files
import taste
import pennix


def source():
    release = "2.1.0-pennix.1"
    return {"repository": "PennixRv/gpt-with-taste", "commit": "a" * 40, "release": release,
            "archive": f"https://github.com/PennixRv/gpt-with-taste/releases/download/v{release}/gpt-with-taste-{release}.tar.gz",
            "sha256": "b" * 64}


def plan():
    node = "/usr/bin/node"
    assets = {key: "test fixture\n" for key in taste.TARGETS}
    assets[taste.MARKET_ROOT + "/.agents/plugins/marketplace.json"] = json.dumps({
        "name": taste.MARKET, "plugins": [{"name": taste.KEY,
        "source": {"source": "local", "path": "./plugins/gpt-with-taste"},
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Developer Tools"}]})
    assets[taste.PLUGIN_ROOT + ".codex-plugin/plugin.json"] = json.dumps({
        "name": taste.KEY, "version": "0.1.1", "description": "fixture", "license": "MIT", "hooks": "./hooks/hooks.json"})
    hooks = {}
    for event, route in (("UserPromptSubmit", "user"), ("SubagentStart", "sub"), ("PostToolUse", "agent")):
        group = {"hooks": [{"type": "command",
            "command": f"'{node}' \"${{PLUGIN_ROOT}}/hooks/steer.mjs\" --route {route}", "timeout": 15}]}
        if route == "agent":
            group["matcher"] = taste.WAIT_MATCHER
        hooks[event] = [group]
    assets[taste.PLUGIN_ROOT + "hooks/hooks.json"] = json.dumps({"hooks": hooks})
    return {"schemaVersion": 1, "component": taste.KEY, "source": {
        "schemaVersion": 1, "release": source()["release"],
        "upstreamRepository": "NB-Corp/gpt-with-taste", "upstreamCommit": "c" * 40},
        "main": taste.MAIN, "sub": taste.SUB,
        "plugin": {"id": taste.PLUGIN, "marketplace": taste.MARKET, "root": taste.MARKET_ROOT, "version": "0.1.1"},
        "files": [{"path": key, "content": body, "sha256": taste.digest(body.encode())} for key, body in assets.items()]}


class TasteTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.home = Path(self.directory.name) / ".codex"
        self.home.mkdir(mode=0o700)
        self.env = patch.dict(os.environ, {"HOME": self.directory.name, "CODEX_HOME": str(self.home),
                                         "XDG_STATE_HOME": self.directory.name + "/state"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.desired = taste.parse_plan(plan(), source(), "/usr/bin/node")

    def test_installed_main_only_does_not_require_node(self):
        component = {"taste_contract": source()}
        record = {"desired": self.desired, "enabled": False}
        with patch.object(taste, "read_receipt", return_value=record), \
                patch.object(taste, "_assert_record"), \
                patch.object(taste, "_document", return_value=({"model_instructions_file": str(self.home / taste.MAIN)}, None)), \
                patch.object(taste.shutil, "which", side_effect=AssertionError("main-only does not need Node")):
            report = taste.inspect(component, self.home, enabled=False)
            self.assertEqual(report["state"], "match")
            self.assertTrue(report["available"])

    def test_inventory_uses_native_installed_list_and_keeps_remote_conflicts(self):
        with patch.object(taste.shutil, "which", return_value="/usr/bin/codex"):
            native = taste.Native(self.home)
        installed = {"marketplaces": [{"name": "remote", "plugins": [
            {"name": taste.KEY, "id": taste.KEY + "@foreign", "installed": True, "enabled": False}]}],
            "marketplaceLoadErrors": []}
        with patch.object(native, "call", return_value={"marketplaces": []}) as call, \
             patch.object(taste, "request", return_value=installed) as rpc:
            self.assertEqual(native.inventory(), {"market": False, "plugin": None,
                                                 "conflicts": [taste.KEY + "@foreign"]})
        call.assert_called_once_with("marketplace", "list")
        rpc.assert_called_once_with(native.binary, self.home, "plugin/installed", {"cwds": []})
        for malformed in ({}, {**installed, "marketplaceLoadErrors": [{"message": "unavailable"}]},
                          {**installed, "marketplaces": [{"plugins": [{"name": taste.KEY}]}]}):
            with patch.object(native, "call", return_value={"marketplaces": []}), \
                 patch.object(taste, "request", return_value=malformed):
                with self.assertRaises(taste.TasteError):
                    native.inventory()

    def begin(self, action="install"):
        step = {"id": taste.KEY + ":" + action, "component": taste.KEY, "action": action, "target": {"source": source()}}
        value = apply_journal.start("apply", None, "d" * 64, None, [step])
        value = taste.prepare_journal(value, step["id"])
        return apply_journal.started(value, step["id"])

    def test_full_plan_round_trip(self):
        self.assertEqual(taste.validate_desired(self.desired), self.desired)
        self.assertEqual(len(self.desired["files"]), 11)

    def test_plan_rejects_partial_extra_traversal_duplicate_and_tampered_assets(self):
        for mutation in ("missing", "extra", "traversal", "duplicate", "hash", "command", "version"):
            value = plan()
            if mutation == "missing":
                value["files"].pop()
            elif mutation == "extra":
                value["unknown"] = True
            elif mutation == "traversal":
                value["files"][0]["path"] = "../outside"
            elif mutation == "duplicate":
                value["files"][1] = value["files"][0]
            elif mutation == "hash":
                value["files"][0]["content"] += "changed"
            elif mutation == "command":
                item = next(i for i in value["files"] if i["path"].endswith("hooks/hooks.json"))
                item["content"] = item["content"].replace("--route user", "--route user; touch /tmp/not-allowed")
                item["sha256"] = taste.digest(item["content"].encode())
            else:
                value["plugin"]["version"] = "0.1.2"
            with self.subTest(mutation=mutation), self.assertRaises(taste.TasteError):
                taste.parse_plan(value, source(), "/usr/bin/node")

    def test_source_is_exact_and_not_latest(self):
        for field, value in (("repository", "someone/else"), ("commit", "master"), ("release", "latest"),
                             ("archive", "https://example.org/source.tar.gz"), ("sha256", "abc")):
            spec = source()
            spec[field] = value
            with self.subTest(field=field), self.assertRaises(taste.TasteError):
                taste.contract({"taste_contract": spec})

    def test_field_keys_preserve_periods_and_own_both_native_approval_segments(self):
        key = taste.PLUGIN + ":hooks/hooks.json:user_prompt_submit:0:0"
        for field in ("trusted_hash", "trusted_content_hash"):
            parts = ["hooks", "state", key, field]
            self.assertEqual(taste._parts(taste._field_key(parts)), parts)
        for parts in (["model_instructions_file"], ["plugins", "ponytail", "enabled"],
                      ["hooks", "state", key, "enabled"]):
            with self.assertRaises(taste.TasteError):
                taste._parts(taste._field_key(parts))

    def test_source_mismatch_fails_before_assets(self):
        self.begin()
        spec = source()
        spec["commit"] = "e" * 40
        with patch.object(taste, "source_plan") as resolver, self.assertRaises(taste.TasteError):
            taste.apply({"taste_contract": spec}, self.home, enabled=True)
        resolver.assert_not_called()
        self.assertFalse((self.home / "config.toml").exists())

    def test_native_write_uses_version_and_quoted_identity_not_toml_writer(self):
        raw = b'foreign = "keep"\n'
        owned_files.replace(self.home / "config.toml", raw, None)
        key = taste._field_key(["plugins", taste.PLUGIN, "enabled"])
        calls = []

        def rpc(binary, home, method, params):
            calls.append((method, params))
            if method == "config/read":
                return {"layers": [{"name": {"type": "user", "file": str(home / "config.toml")},
                                    "version": "native-opaque-version", "config": {"foreign": "keep"}}]}
            self.assertEqual(params["expectedVersion"], "native-opaque-version")
            self.assertEqual(params["edits"], [{"keyPath": f'"plugins".{json.dumps(taste.PLUGIN)}."enabled"',
                                              "value": True, "mergeStrategy": "replace"}])
            owned_files.replace(home / "config.toml", raw + f'[plugins."{taste.PLUGIN}"]\nenabled = true\n'.encode(), raw)
            return {"status": "ok"}

        with patch.object(taste, "request", side_effect=rpc), patch.object(taste.shutil, "which", return_value="/native/codex"):
            taste.write_fields(self.home, {key: None}, {key: True})
        self.assertEqual([method for method, _ in calls], ["config/read", "config/batchWrite"])

    def test_native_version_drift_or_foreign_composite_is_not_written(self):
        for foreign in (False, True):
            path = self.home / "config.toml"
            raw = b'foreign = "keep"\n'
            if foreign:
                raw += b'[hooks.state.other]\ntrusted_hash = "sha256:a/sha256:b"\n'
            owned_files.replace(path, raw, owned_files.read(path))
            doc, _ = taste._document(self.home)
            layer = doc.unwrap() if foreign else {}
            with patch.object(taste, "request", return_value={"layers": [{
                    "name": {"type": "user", "file": str(path)}, "version": "v", "config": layer}]}) as rpc, \
                 patch.object(taste.shutil, "which", return_value="/native/codex"):
                key = taste._field_key(["plugins", taste.PLUGIN, "enabled"])
                with self.assertRaises(taste.TasteError):
                    taste.write_fields(self.home, {key: None}, {key: True})
                self.assertEqual(rpc.call_count, 1)
                self.assertEqual(path.read_bytes(), raw)

    def test_immutable_intent_survives_crash_before_new_journal_reference(self):
        journal = self.begin()
        step = journal["steps"][0]
        old = {"fixture": "first"}
        journal = taste._save_intent(journal, step, old)
        step = journal["steps"][0]
        checkpoint = step["target"]["taste_intent"]
        with patch.object(apply_journal, "set_target", side_effect=RuntimeError("simulated crash")):
            with self.assertRaises(RuntimeError):
                taste._save_intent(journal, step, {"fixture": "second"})
        self.assertEqual(apply_journal.read()["steps"][0]["target"]["taste_intent"], checkpoint)
        self.assertEqual(owned_files.read_json(taste._intent_path(journal, step, checkpoint)), old)
        self.assertEqual(len(list(taste._intent_path(journal, step, checkpoint).parent.glob("taste-*.json"))), 2)

    def test_no_published_intent_is_not_completed_or_restored(self):
        journal = self.begin()
        step = journal["steps"][0]
        for resolution in ("completed", "restored"):
            with self.assertRaises(taste.TasteError):
                taste.recover(self.home, journal, step, resolution)
        result = taste.recover(self.home, journal, step, "not-started")
        self.assertFalse(result["desired_applied"])

    def test_active_main_and_sub_references_block_removal(self):
        for reference in (str(self.home / taste.MAIN), str(self.home / taste.SUB), taste.MAIN, taste.SUB):
            path = self.home / "config.toml"
            owned_files.replace(path, f'[profiles.example]\nmodel_instructions_file = {json.dumps(reference)}\n'.encode(),
                                owned_files.read(path))
            with self.assertRaises(taste.TasteError):
                taste._unused(self.home)

    def test_recovery_not_started_keeps_desired_step_pending(self):
        config = Path(self.directory.name) / "workflow.config"
        config.write_text("fixture\n")
        journal = apply_journal.start("apply", None, apply_journal.digest(config), None, [{
            "id": taste.KEY + ":install", "component": taste.KEY, "action": "install", "target": {"source": source()}}])
        journal = taste.prepare_journal(journal, journal["steps"][0]["id"])
        journal = apply_journal.started(journal, journal["steps"][0]["id"])
        args = SimpleNamespace(resolve="not-started", transaction=journal["transaction"],
                               step=journal["steps"][0]["id"], json=True,
                               component_lock_path=Path(self.directory.name) / "absent.lock")
        with patch.object(pennix, "_load", return_value=(None, config, {})), \
             patch.object(pennix.config_model, "config_value", return_value=str(self.home)), \
             patch.object(pennix, "_emit"):
            self.assertEqual(pennix.cmd_recover(args), 0)
        self.assertEqual(apply_journal.read()["steps"][0]["status"], "pending")

    def test_check_does_not_confuse_asset_match_with_main_availability(self):
        value = {"components": {taste.KEY: {"selected": True, "action": "keep", "state": "match", "available": False}},
                 "connections": {}}
        with patch.object(pennix, "_plan", return_value=value), patch.object(pennix, "_emit"), \
             patch.object(apply_journal, "read", return_value=None):
            self.assertEqual(pennix.cmd_check(SimpleNamespace(json=True)), 1)

    def test_apply_freezes_source_and_places_taste_before_main_writer(self):
        components = {taste.KEY: {"selected": True, "action": "install"},
                      "codex-config": {"selected": True, "action": "install"},
                      "base-environment": {"selected": False, "action": "keep"},
                      "paseo-autostart": {"selected": False, "action": "keep", "unit_state": "absent",
                                           "runtime": {"running": False}}}
        args = SimpleNamespace(component_lock={"components": {}})
        catalog = {"components": {taste.KEY: {"taste_contract": source()}, "codex-config": {}}}
        result = pennix._apply_steps({"components": components, "connections": {}}, args, catalog)
        self.assertEqual(result[0]["component"], taste.KEY)
        self.assertEqual(result[0]["target"], {"source": source()})
        self.assertEqual(result[1]["component"], "codex-config")

    def test_scoped_status_does_not_probe_unrelated_components_or_remote_connections(self):
        args = pennix.parser().parse_args(["status", "--component", taste.KEY, "--json"])
        with patch.object(pennix, "_load", return_value=(None, None, {"components": {taste.KEY: {}}})), \
             patch.object(pennix.config_model, "selected_components", return_value={taste.KEY}), \
             patch.object(pennix, "_component_status", return_value={"state": "match", "available": True}), \
             patch.object(pennix, "_plan") as broad, patch.object(pennix, "_emit") as emit:
            self.assertEqual(pennix.cmd_status(args), 0)
        broad.assert_not_called()
        emit.assert_called_once_with({"component": taste.KEY, "selected": True, "state": "match", "available": True}, True)


    @unittest.skipUnless(os.environ.get("PENNIX_TASTE_TEST_ARCHIVE"), "explicit committed candidate archive required")
    def test_real_native_full_disable_reenable_uninstall(self):
        archive = Path(os.environ["PENNIX_TASTE_TEST_ARCHIVE"]).resolve(strict=True)
        spec = json.loads((Path(__file__).resolve().parents[1] / "references/catalog.json").read_text())[
            "components"][taste.KEY]["taste_contract"]
        self.assertEqual(spec["commit"], os.environ["PENNIX_TASTE_TEST_COMMIT"])
        self.assertEqual(spec["sha256"], hashlib.sha256(archive.read_bytes()).hexdigest())
        original = b'foreign = "preserve"\n[features]\nhooks = true\n'
        owned_files.replace(self.home / "config.toml", original, None)

        def begin(action):
            value = apply_journal.start("apply", None, "d" * 64, None, [{
                "id": taste.KEY + ":" + action, "component": taste.KEY, "action": action, "target": {"source": spec}}])
            value = taste.prepare_journal(value, value["steps"][0]["id"])
            apply_journal.started(value, value["steps"][0]["id"])

        def finish():
            value = apply_journal.read()
            apply_journal.verified(value, value["steps"][0]["id"])
            apply_journal.clear()

        try:
            original_call = taste.Native.call

            def guarded_add(instance, *args):
                if args[:1] == ("add",):
                    doc, _ = taste._document(self.home)
                    states = taste._get(doc, ["hooks", "state"]) or {}
                    self.assertTrue(all(not key.startswith(taste.PLUGIN + ":")
                                        or not any(value.get(field) is not None for field in
                                                   ("trusted_hash", "trusted_content_hash"))
                                        for key, value in states.items()))
                return original_call(instance, *args)

            for enabled in (True, False, True):
                begin("install")
                with patch.object(taste.Native, "call", new=guarded_add):
                    self.assertEqual(taste.apply({"taste_contract": spec}, self.home, enabled=enabled, archive=archive), "changed")
                status = taste.inspect({"taste_contract": spec}, self.home, enabled=enabled)
                self.assertEqual(status["state"], "match")
                self.assertEqual(status["layers"]["trust"], "exact" if enabled else "not-required")
                self.assertFalse(status["available"])  # Main writer has not run.
                finish()
            begin("uninstall")
            self.assertEqual(taste.uninstall(self.home), "changed")
            finish()
            self.assertIsNone(taste.read_receipt(self.home))
            self.assertTrue(all(v is None for v in taste._asset_values(self.home).values()))
            doc, _ = taste._document(self.home)
            self.assertEqual(doc["foreign"], "preserve")
            self.assertTrue(doc["features"]["hooks"])
        finally:
            native = taste.Native(self.home)
            inventory = native.inventory()
            if inventory["plugin"]:
                native.call("remove", taste.PLUGIN)
            if inventory["market"]:
                native.call("marketplace", "remove", taste.MARKET)

    @unittest.skipUnless(os.environ.get("PENNIX_TASTE_TEST_ARCHIVE"), "explicit committed candidate archive required")
    def test_real_native_install_crash_gaps_restore_before_retry(self):
        archive = Path(os.environ["PENNIX_TASTE_TEST_ARCHIVE"]).resolve(strict=True)
        spec = json.loads((Path(__file__).resolve().parents[1] / "references/catalog.json").read_text())[
            "components"][taste.KEY]["taste_contract"]
        self.assertEqual(spec["commit"], os.environ["PENNIX_TASTE_TEST_COMMIT"])
        self.assertEqual(spec["sha256"], hashlib.sha256(archive.read_bytes()).hexdigest())
        points = ("intent-first", "intent-second", "journal-first", "journal-second",
                  "disabled", "first-asset", "last-asset", "market", "plugin", "trust", "receipt")
        for point in points:
            with self.subTest(point=point), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                    "HOME": directory, "CODEX_HOME": directory + "/.codex", "XDG_STATE_HOME": directory + "/state"}):
                home = Path(directory) / ".codex"
                home.mkdir(mode=0o700)
                original = b'foreign = "preserve"\n[features]\nhooks = true\n'
                owned_files.replace(home / "config.toml", original, None)
                value = apply_journal.start("apply", None, "d" * 64, None, [{
                    "id": taste.KEY + ":install", "component": taste.KEY, "action": "install", "target": {"source": spec}}])
                value = taste.prepare_journal(value, value["steps"][0]["id"])
                apply_journal.started(value, value["steps"][0]["id"])
                replace, call, rpc = owned_files.replace, taste.Native.call, taste.request
                counts = {"intent": 0, "journal": 0, "asset": 0, "write": 0}
                hit = []

                def crash(name):
                    if name == point:
                        hit.append(name)
                        raise RuntimeError("injected after durable mutation")

                def write(destination, content, before, **kwargs):
                    replace(destination, content, before, **kwargs)
                    if destination.name.startswith("taste-"):
                        counts["intent"] += 1
                        crash("intent-first" if counts["intent"] == 1 else "intent-second")
                    if destination == apply_journal.path() and b'"taste_intent"' in (content or b""):
                        counts["journal"] += 1
                        crash("journal-first" if counts["journal"] == 1 else "journal-second")
                    if destination in {home / key for key in taste.TARGETS}:
                        counts["asset"] += 1
                        if counts["asset"] == 1:
                            crash("first-asset")
                        if counts["asset"] == len(taste.TARGETS):
                            crash("last-asset")
                    if destination == taste.receipt_path():
                        crash("receipt")

                def native_call(instance, *args):
                    result = call(instance, *args)
                    if args[:2] == ("marketplace", "add"):
                        crash("market")
                    if args[:1] == ("add",):
                        crash("plugin")
                    return result

                def request(binary, target_home, method, params):
                    result = rpc(binary, target_home, method, params)
                    if method == "config/batchWrite":
                        counts["write"] += 1
                        crash("disabled" if counts["write"] == 1 else "trust")
                    return result

                try:
                    with patch.object(owned_files, "replace", side_effect=write), \
                         patch.object(taste.Native, "call", new=native_call), \
                         patch.object(taste, "request", side_effect=request):
                        with self.assertRaisesRegex(RuntimeError, "injected"):
                            taste.apply({"taste_contract": spec}, home, enabled=True, archive=archive)
                    self.assertEqual(hit, [point])
                    active = apply_journal.read()
                    step = active["steps"][0]
                    resolution = "restored" if step["target"].get("taste_intent") else "not-started"
                    result = taste.recover(home, active, step, resolution)
                    self.assertFalse(result["desired_applied"])
                    self.assertFalse(taste.Native(home).inventory()["market"])
                    self.assertIsNone(taste.read_receipt(home))
                    self.assertTrue(all(body is None for body in taste._asset_values(home).values()))
                    self.assertIsNone(taste._fields(home, {taste._field_key(["plugins", taste.PLUGIN, "enabled"])})[
                        taste._field_key(["plugins", taste.PLUGIN, "enabled"])])
                    doc, _ = taste._document(home)
                    self.assertEqual(doc["foreign"], "preserve")
                finally:
                    native = taste.Native(home)
                    inventory = native.inventory()
                    if inventory["plugin"]:
                        native.call("remove", taste.PLUGIN)
                    if inventory["market"]:
                        native.call("marketplace", "remove", taste.MARKET)


if __name__ == "__main__":
    unittest.main()
