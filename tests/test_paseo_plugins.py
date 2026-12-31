import json
import os
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import apply_journal
import owned_files
import paseo_plugins
import pennix


class PaseoPluginsTests(unittest.TestCase):
    def test_first_load_requires_enabled_reviewed_defaults(self):
        catalog = json.loads((Path(__file__).resolve().parents[1] / "references/catalog.json").read_bytes())
        for key, spec in catalog["paseo_plugins"].items():
            desired = {"ref": "f" * 40, "enabled": True, "settings": deepcopy(spec.get("initial_settings", {}))}
            paseo_plugins.assert_initial_settings(key, spec, desired)
            desired["enabled"] = False
            with self.assertRaisesRegex(paseo_plugins.PluginError, "首次加载前"):
                paseo_plugins.assert_initial_settings(key, spec, desired)
            desired["enabled"] = True
            desired["settings"]["unreviewed"] = {}
            with self.assertRaisesRegex(paseo_plugins.PluginError, "首次加载前"):
                paseo_plugins.assert_initial_settings(key, spec, desired)
        spec = catalog["paseo_plugins"]["paseo-chat-polish"]
        settings = paseo_plugins.migrated_settings(spec["initial_settings"], "introduce-user-markdown")
        settings = paseo_plugins.migrated_settings(settings, "introduce-composer")
        settings = paseo_plugins.migrated_settings(settings, "introduce-bubble")
        paseo_plugins.assert_initial_settings("paseo-chat-polish", spec,
            {"ref": spec["bubble_migration"]["to"], "enabled": True, "settings": settings})

    def test_disabled_plugin_receives_settings_before_enable(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                "HOME": directory, "XDG_STATE_HOME": directory}):
            key, ref = "fixture-plugin", "a" * 40
            state = {"server": "one", "plugin": {"ref": ref, "path": "git", "registry": None,
                "enabled": False, "status": "disabled",
                "settings": {"notify": {"values": None, "revision": "missing"}}}}
            desired = {"ref": ref, "enabled": True, "settings": {"notify": {"enabled": False}}}
            target = {"fingerprint": "approved", "before": deepcopy(state), "desired": desired,
                      "previous_lock": None, "previous_receipt": None}
            args = SimpleNamespace(plugin_profile_digest="approved", component_lock_sources={key: "paseo-git:fixture"},
                                   component_lock={"schema": 1, "components": {}})
            actions = []
            def native(_key, operation="inspect", previous=None, **data):
                if operation != "inspect":
                    self.assertEqual(previous, state)
                    actions.append(operation)
                    if operation == "settings":
                        self.assertFalse(state["plugin"]["enabled"])
                        state["plugin"]["settings"]["notify"] = {"values": data["values"], "revision": "saved"}
                    elif operation == "enable":
                        self.assertEqual(paseo_plugins.values(state["plugin"]), desired["settings"])
                        state["plugin"].update(enabled=True, status="running")
                return deepcopy(state)
            native.home = Path(directory)
            def start(_args, command, component, steps):
                return apply_journal.start(command, component, "b" * 64, None, steps)
            paseo_plugins.execute(args, key, "configure", target, native, lambda _: None, lambda _: None, start)
            self.assertEqual(actions, ["settings", "enable"])
            self.assertIsNone(apply_journal.read())

    def test_reviewed_retained_queue_barrier_precedes_snapshot(self):
        bridge = Path(__file__).resolve().parents[1] / "scripts/paseo-plugins.mjs"
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            checkout = home / "plugins/fixture-plugin/00000000-0000-0000-0000-000000000001/checkout"
            checkout.mkdir(parents=True)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()
            git("init", "-q")
            (checkout / "settings.ts").write_text("reviewed\n")
            git("add", "settings.ts")
            git("-c", "user.name=fixture", "-c", "user.email=fixture@example.test", "commit", "-qm", "fixture")
            revision, blob = git("rev-parse", "HEAD"), git("rev-parse", "HEAD:settings.ts")
            plugin = {"id": "fixture-plugin", "path": str(checkout), "enabled": True, "status": "running",
                      "installation": {"currentRevision": revision,
                      "identity": {"kind": "git", "remote": "https://example.test/plugin.git", "pluginPath": "."}}}
            program = """
import {managePlugins} from BRIDGE;
const plugin=PLUGIN;
let barrier=false;
const client={getDaemonConfig:async()=>({config:{pluginsEnabled:true}}),
getPluginSourceStatus:async()=>{barrier=true;return [plugin]},
listPlugins:async()=>{if(!barrier)throw Error('snapshot before barrier');return [plugin]},
getPluginCatalog:async()=>[{id:plugin.id}]};
for(const name of ['invokePluginRpc','installPluginSource','previewPluginUpdates',
  'applyPluginUpdates','removePlugin','enablePlugin','disablePlugin'])
  client[name]=()=>{throw Error('recovery must not mutate')};
console.log(JSON.stringify(await managePlugins(client,HOME,STATUS)));
""".replace("BRIDGE", json.dumps(bridge.as_uri())).replace("PLUGIN", json.dumps(plugin)).replace("HOME", json.dumps(str(home)))
            request = {"id": "fixture-plugin", "action": "prove-retained", "url": plugin["installation"]["identity"]["remote"],
                       "blocks": [], "settingsContract": {"settings.ts": blob}}
            def invoke(version):
                return subprocess.run(["node", "--input-type=module", "-e",
                    program.replace("STATUS", json.dumps({"serverId": "fixture", "daemonVersion": version}))],
                    input=json.dumps(request), capture_output=True, text=True, timeout=15)
            for version in ("0.21.1", "0.23.2"):
                result = invoke(version)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["plugin"]["ref"], revision)
            self.assertIn("queue barrier unavailable", invoke("0.23.3").stderr)
            (checkout.parent.parent / "unaccounted").mkdir()
            self.assertIn("unaccounted plugin generation", invoke("0.23.2").stderr)

    def test_update_keeps_cleanup_warning_out_of_plugin_identity_and_in_archived_journal(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                "HOME": directory, "XDG_STATE_HOME": directory, "CODEX_HOME": str(Path(directory) / "codex")}):
            home = Path(directory)
            key = "paseo-session-insights"
            old, new = "a" * 40, "b" * 40
            source = "paseo-git:https://example.test/plugin.git"
            before = {"server": "one", "plugin": {"ref": old, "path": "old", "registry": None,
                      "enabled": True, "status": "running", "settings": {}}}
            after = {"server": "one", "plugin": {**before["plugin"], "ref": new, "path": "new"}}
            desired = {"ref": new, "enabled": True, "settings": {}}
            args = SimpleNamespace(plugin_profile_digest="frozen", component_lock={"schema": 1, "components": {
                key: {"source": source, "ref": old}}}, component_lock_sources={key: source})
            target = {"fingerprint": "frozen", "desired": desired, "before": before,
                      "previous_lock": args.component_lock["components"][key], "previous_receipt": None}
            transactions = []
            def start(_args, command, component, steps):
                active = apply_journal.start(command, component, "c" * 64, None, steps)
                transactions.append(active["transaction"])
                return active
            def native(_key, operation="inspect", previous=None, **data):
                if operation == "inspect":
                    return deepcopy(before)
                self.assertEqual(operation, "update")
                self.assertEqual(previous, before)
                self.assertEqual(data["ref"], new)
                return {**deepcopy(after), "warning": "old generation cleanup failed"}
            native.home = home
            warning = {"operation": "update", "message": "old generation cleanup failed"}
            result = paseo_plugins.execute(args, key, "update", target, native,
                                           lambda _: None, lambda _: None, start)
            self.assertEqual(result, [warning])
            archived = owned_files.read_json(home / "pennix-lifecycle/transactions" / f"{transactions[0]}.json")
            self.assertEqual(archived["steps"][0]["observed"]["warnings"], [warning])
            self.assertEqual(archived["steps"][0]["target"]["confirmed"], after)
            self.assertIsNone(apply_journal.read())

    def test_native_bridge_preserves_successful_update_cleanup_warning(self):
        bridge = Path(__file__).resolve().parents[1] / "scripts/paseo-plugins.mjs"
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            checkout = home / "plugins/fixture-plugin/source"
            checkout.mkdir(parents=True)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()
            git("init", "-q")
            (checkout / "settings.ts").write_text("reviewed settings\n")
            git("add", "settings.ts")
            git("-c", "user.name=fixture", "-c", "user.email=fixture@example.test", "commit", "-qm", "old")
            old = git("rev-parse", "HEAD")
            blob = git("rev-parse", "HEAD:settings.ts")
            git("-c", "user.name=fixture", "-c", "user.email=fixture@example.test",
                "commit", "--allow-empty", "-qm", "new")
            new = git("rev-parse", "HEAD")
            git("checkout", "--detach", old)
            plugin = {"id": "fixture-plugin", "path": str(checkout), "enabled": True, "status": "running",
                      "installation": {"currentRevision": old, "identity": {
                          "kind": "git", "remote": "https://example.test/plugin.git", "pluginPath": "."}}}
            program = (
                "import {managePlugins} from " + json.dumps(bridge.as_uri()) + ";"
                "import {execFileSync} from 'node:child_process';"
                "const plugin=" + json.dumps(plugin) + ";"
                "const proposal={target:{commit:" + json.dumps(new) + "},expected:{revision:" + json.dumps(old) +
                ",identity:plugin.installation.identity}};"
                "const client={getDaemonConfig:async()=>({config:{pluginsEnabled:true}}),"
                "listPlugins:async()=>[plugin],previewPluginUpdates:async()=>[{id:plugin.id,outcome:'update',proposal}],"
                "applyPluginUpdates:async()=>{execFileSync('git',['-C',plugin.path,'checkout','--detach',proposal.target.commit]);"
                "plugin.installation.currentRevision=proposal.target.commit;"
                "return [{id:plugin.id,outcome:'updated',warning:'old generation cleanup failed'}]}};"
                "for(const name of ['invokePluginRpc','installPluginSource','removePlugin','enablePlugin','disablePlugin'])"
                "client[name]=()=>{throw Error('unexpected mutation')};"
                "console.log(JSON.stringify(await managePlugins(client," + json.dumps(str(home)) +
                ",{serverId:'fixture'})));")
            before = {"server": "fixture", "plugin": {"path": str(checkout), "enabled": True,
                      "status": "running", "ref": old, "registry": None, "settings": {}}}
            request = {"id": "fixture-plugin", "action": "update", "url": plugin["installation"]["identity"]["remote"],
                       "blocks": [], "settingsContract": {"settings.ts": blob}, "before": before, "ref": new}
            result = subprocess.run(["node", "--input-type=module", "-e", program],
                                    input=json.dumps(request), capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            response = json.loads(result.stdout)
            self.assertEqual(response["warning"], "old generation cleanup failed")
            self.assertEqual(response["plugin"]["ref"], new)

    def test_release_recovery_never_replays_lost_runtime_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            with patch.dict(os.environ, {"HOME": directory, "XDG_STATE_HOME": directory,
                                         "CODEX_HOME": str(home / "codex")}):
                key = "paseo-session-insights"
                spec = {"url": "https://example.test/plugin.git", "settings": {}}
                old, new = "a" * 40, "b" * 40
                source = f"paseo-git:{spec['url']}"
                previous_lock = {"source": source, "ref": old}
                desired = {"ref": new, "enabled": True, "settings": {}}
                profile = home / "plugins.json"
                profile.write_bytes(owned_files.json_bytes({"schema": 1, "plugins": {key: desired}}))
                config = home / "workflow.config"
                config.write_text("fixture")
                lock = home / "components.lock.json"
                lock.write_text("fixture lock")
                before = {"server": "same", "plugin": {"path": "old", "ref": old, "registry": None,
                          "enabled": True, "status": "running", "settings": {}}}
                after = {"server": "same", "plugin": {**before["plugin"], "path": "new", "ref": new}}
                receipt = paseo_plugins._receipt({"ref": old, "enabled": True, "settings": {}}, "same", home)
                receipt_path = paseo_plugins._receipt_path(key)
                owned_files.replace(receipt_path, owned_files.json_bytes(receipt), None)
                target = {"fingerprint": paseo_plugins.profile_digest(profile.read_bytes()),
                          "desired": desired, "before": before, "previous_receipt": apply_journal.digest(receipt_path),
                          "previous_lock": previous_lock,
                          "pending": {"operation": "update", "data": {"ref": new}, "before": before}}
                step = {"id": f"{key}:paseo-plugins", "component": key, "action": "update", "target": target}
                active = apply_journal.start("paseo-plugins", key, apply_journal.digest(config),
                                             apply_journal.digest(lock), [step])
                active = apply_journal.started(active, step["id"])
                args = SimpleNamespace(plugin_action="release-recover", confirm=active["transaction"], json=True,
                                       config_path=config, component_lock_path=lock,
                                       component_lock={"schema": 1, "components": {key: previous_lock}},
                                       component_lock_sources={key: source})
                output = []
                catalog = {"paseo_plugins": {key: spec}}
                with patch.object(paseo_plugins, "profile_path", return_value=profile), \
                        patch.object(paseo_plugins.config_model, "config_value", return_value=str(home)), \
                        patch.object(paseo_plugins, "Native") as native:
                    owner = native.return_value
                    owner.home = home
                    def recover():
                        return paseo_plugins.command(args, lambda _: (None, config, catalog),
                            lambda _: None, lambda _: None, None, lambda result, _: output.append(result))
                    for observed in (before, after):
                        owner.return_value = observed
                        raw = apply_journal.path().read_bytes()
                        self.assertEqual(recover(), 2)
                        self.assertEqual(apply_journal.path().read_bytes(), raw)
                        self.assertEqual(output[-1]["state"], "unknown")
                    args.plugin_action = "retain-previous"
                    with self.assertRaisesRegex(paseo_plugins.PluginError, "未证明同一旧安装"):
                        recover()
                    self.assertEqual(apply_journal.path().read_bytes(), raw)
                    owner.return_value = before
                    self.assertEqual(recover(), 0)
                    self.assertIsNone(apply_journal.read())
                    closed = owned_files.read_json(home / "pennix-lifecycle/transactions" / f"{active['transaction']}.json")
                    self.assertEqual(closed["steps"][0]["observed"]["outcome"], "retained-previous")
                    self.assertEqual(closed["steps"][0]["observed"]["update_completion"], "unproven")
                    self.assertEqual(closed["steps"][0]["target"], target)
                    self.assertEqual(owned_files.read_json(receipt_path), receipt)
                    self.assertEqual(lock.read_text(), "fixture lock")
                    active = apply_journal.start("paseo-plugins", key, apply_journal.digest(config),
                                                 apply_journal.digest(lock), [step])
                    active = apply_journal.started(active, step["id"])
                    args.confirm = active["transaction"]
                    args.plugin_action = "release-recover"
                    owner.return_value = after
                    apply_journal.set_target(active, step["id"], {**target, "pending": None, "confirmed": after})
                    self.assertEqual(recover(), 0)
                    self.assertIsNone(apply_journal.read())
                    self.assertEqual(output[-1]["state"], "verified")
                    self.assertTrue(all(call.args in {(key, "inspect-recovery"), (key, "prove-retained")}
                                        and call.kwargs == {"server": "same"}
                                        for call in owner.call_args_list))

    def test_native_bridge_checks_blobs_for_exact_compatible_refs(self):
        bridge = Path(__file__).resolve().parents[1] / "scripts/paseo-plugins.mjs"
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            checkout = home / "plugins/fixture-plugin/source"
            checkout.mkdir(parents=True)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()
            git("init", "-q")
            (checkout / "settings.ts").write_text("reviewed settings\n")
            git("add", "settings.ts")
            git("-c", "user.name=fixture", "-c", "user.email=fixture@example.test",
                "commit", "-qm", "fixture")
            revision = git("rev-parse", "HEAD")
            blob = git("rev-parse", "HEAD:settings.ts")
            program = (
                "import {managePlugins} from " + json.dumps(bridge.as_uri()) + ";"
                "const plugin=" + json.dumps({"id": "fixture-plugin", "path": str(checkout),
                    "enabled": True, "status": "running", "installation": {"currentRevision": revision,
                    "identity": {"kind": "git", "remote": "https://example.test/plugin.git", "pluginPath": "."}}}) + ";"
                "const client={getDaemonConfig:async()=>({config:{pluginsEnabled:true}}),"
                "listPlugins:async()=>[plugin]};"
                "for(const name of ['invokePluginRpc','installPluginSource','previewPluginUpdates',"
                "'applyPluginUpdates','removePlugin','enablePlugin','disablePlugin'])"
                "client[name]=()=>{throw Error('inspect must not mutate')};"
                "console.log(JSON.stringify(await managePlugins(client," + json.dumps(str(home)) +
                ",{serverId:'fixture'})));")
            request = {"id": "fixture-plugin", "action": "inspect",
                       "url": "https://example.test/plugin.git", "blocks": [],
                       "settingsContract": {"settings.ts": "0" * 40},
                       "settingsUpgrade": {"ref": "a" * 40, "refs": [revision],
                                           "contract": {"settings.ts": blob}}}
            def invoke():
                return subprocess.run(["node", "--input-type=module", "-e", program],
                    input=json.dumps(request), capture_output=True, text=True, timeout=15)
            result = invoke()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["plugin"]["ref"], revision)
            request["settingsUpgrade"]["refs"] = ["b" * 40]
            result = invoke()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("plugin settings contract changed", result.stderr)
            request["settingsUpgrade"] = {"ref": revision, "contract": {"settings.ts": blob}}
            self.assertEqual(invoke().returncode, 0)
            next_ref = "b" * 40
            request["composerReleases"] = {
                revision: {"minDaemon": "0.18.2", "contract": {"settings.ts": blob}},
                next_ref: {"minDaemon": "0.20.0", "contract": {"settings.ts": "0" * 40}},
            }
            request["settingsUpgrade"]["contract"]["settings.ts"] = "0" * 40
            self.assertEqual(invoke().returncode, 0)
            for version, allowed in ((None, False), ("0.18.1", False), ("0.18.2-rc.1", False),
                                     ("0.18.2", True), ("0.19.0", True), ("1.0.0", True)):
                request["requireVersion"] = revision
                actual = program.replace("serverId:'fixture'", "serverId:'fixture', daemonVersion:" + json.dumps(version))
                result = subprocess.run(["node", "--input-type=module", "-e", actual],
                    input=json.dumps(request), capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                response = json.loads(result.stdout)
                if allowed:
                    self.assertEqual(response["plugin"]["ref"], revision)
                else:
                    self.assertEqual(response, {"requiresDaemonVersion": "0.18.2", "daemonVersion": version})
            request["requireVersion"] = next_ref
            for version, allowed in (("0.19.1", False), ("0.20.0", True), ("0.20.3", True)):
                actual = program.replace("serverId:'fixture'", "serverId:'fixture', daemonVersion:" + json.dumps(version))
                result = subprocess.run(["node", "--input-type=module", "-e", actual],
                    input=json.dumps(request), capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                response = json.loads(result.stdout)
                if allowed:
                    self.assertEqual(response["plugin"]["ref"], revision)
                else:
                    self.assertEqual(response, {"requiresDaemonVersion": "0.20.0", "daemonVersion": version})

    def test_composer_successor_is_compatible_only_with_the_reviewed_predecessor(self):
        catalog = json.loads((Path(__file__).resolve().parents[1] / "references/catalog.json").read_bytes())
        spec = catalog["paseo_plugins"]["paseo-chat-polish"]
        migration = spec["composer_migration"]
        previous = migration["to"]
        current, = migration["compatible_to"]
        self.assertTrue(paseo_plugins.registry_matches(spec, {"ref": current, "registry": spec["adopt_registry"]}))
        self.assertTrue(paseo_plugins.registry_matches(spec, {"ref": spec["adopt_ref"],
                                                              "registry": spec["adopt_registry"]}))
        self.assertFalse(paseo_plugins.registry_matches(spec, {"ref": previous, "registry": spec["adopt_registry"]}))
        self.assertFalse(paseo_plugins.registry_matches(spec, {"ref": current, "registry": {"id": "unknown"}}))
        self.assertEqual(paseo_plugins.settings_shape(spec, previous),
                         paseo_plugins.settings_shape(spec, current))
        for source, target in ((previous, current), (current, previous)):
            self.assertIsNone(paseo_plugins.migration_direction(spec, source, target))
        for unreviewed in (migration["from"], "c" * 40):
            for source, target in ((unreviewed, current), (current, unreviewed)):
                with self.assertRaises(paseo_plugins.PluginError):
                    paseo_plugins.migration_direction(spec, source, target)

    def test_exact_compatible_polish_ref_preserves_settings_and_rollback(self):
        catalog = json.loads((Path(__file__).resolve().parents[1] / "references/catalog.json").read_bytes())
        spec = catalog["paseo_plugins"]["paseo-chat-polish"]
        migration = spec["user_markdown_migration"]
        previous, current = migration["to"], migration["compatible_to"][0]
        self.assertEqual(paseo_plugins.settings_shape(spec, previous),
                         paseo_plugins.settings_shape(spec, current))
        for source, target in ((previous, current), (current, previous)):
            self.assertIsNone(paseo_plugins.migration_direction(spec, source, target))
        self.assertEqual(paseo_plugins.migration_direction(spec, migration["from"], current),
                         "introduce-user-markdown")
        self.assertEqual(paseo_plugins.migration_direction(spec, current, migration["from"]),
                         "remove-user-markdown")
        with self.assertRaises(paseo_plugins.PluginError):
            paseo_plugins.migration_direction(spec, "f" * 40, current)
        self.assertNotIn("userMarkdown", paseo_plugins.settings_shape(spec, "f" * 40)["timeline"])
        with patch.object(paseo_plugins.subprocess, "run") as native:
            native.return_value = SimpleNamespace(stdout='{"plugin":null}')
            with patch.object(paseo_plugins.shutil, "which", side_effect=lambda name: "/usr/bin/" + name):
                paseo_plugins.Native(Path("/fixture"), catalog["paseo_plugins"])("paseo-chat-polish")
            request = json.loads(native.call_args.kwargs["input"])
            self.assertEqual(set(request["settingsUpgrade"]["refs"]), {previous, current})
            self.assertEqual(request["settingsUpgrade"]["contract"], migration["settings_contract"])

    def test_phone_notify_native_bridge_retains_reviewed_exact_settings_contracts(self):
        catalog = json.loads((Path(__file__).resolve().parents[1] / "references/catalog.json").read_bytes())
        registered = catalog["paseo_plugins"]
        key = "phone-notify"
        previous = "744e2976d90c0c2de76e37912e013ba3ba5d56f2"
        latest = "cbdb37d7baf3cf59376c32449e4f95fa8b86068a"
        with patch.object(paseo_plugins.subprocess, "run") as native, \
             patch.object(paseo_plugins.shutil, "which", side_effect=lambda name: "/usr/bin/" + name):
            native.return_value = SimpleNamespace(stdout='{"plugin":null}')
            paseo_plugins.Native(Path("/fixture"), registered)(key)
        request = json.loads(native.call_args.kwargs["input"])
        self.assertEqual(request["settingsContractsByRef"], registered[key]["settings_contract_by_ref"])
        self.assertNotEqual(request["settingsContractsByRef"][latest]["index.server.ts"],
                            request["settingsContract"]["index.server.ts"])
        self.assertEqual(request["settingsContractsByRef"][latest], request["settingsContractsByRef"][previous])
        self.assertEqual(paseo_plugins.settings_shape(registered[key], latest), registered[key]["settings"])
        for source, target in ((previous, latest), (latest, previous)):
            self.assertIsNone(paseo_plugins.migration_direction(registered[key], source, target))

    def test_chat_polish_transition_accepts_only_reviewed_ref_pair_and_preserved_settings(self):
        catalog = json.loads((Path(__file__).resolve().parents[1] / "references/catalog.json").read_bytes())
        spec = catalog["paseo_plugins"]["paseo-chat-polish"]
        old, new = (spec["user_markdown_migration"][key] for key in ("from", "to"))
        forward = paseo_plugins.migration_direction(spec, old, new)
        rollback = paseo_plugins.migration_direction(spec, new, old)
        old_settings = {"timeline": {"userMessages": "full"}, "theme": {"name": "fixture"}}
        new_settings = paseo_plugins.migrated_settings(old_settings, forward)
        self.assertEqual(new_settings["timeline"], {"userMessages": "full", "userMarkdown": "on"})
        self.assertEqual(paseo_plugins.migrated_settings(new_settings, rollback), old_settings)
        self.assertNotIn("userMarkdown", old_settings["timeline"])
        with self.assertRaisesRegex(paseo_plugins.PluginError, "不支持这一对提交"):
            paseo_plugins.migration_direction(spec, "f" * 40, new)

        def observed(ref, settings):
            return {"plugin": {"ref": ref, "registry": None, "enabled": True, "status": "running",
                               "settings": {key: {"values": value} for key, value in settings.items()}}}

        self.assertTrue(paseo_plugins._satisfies("update", observed(new, new_settings),
                        {"ref": new, "migration": forward}, observed(old, old_settings)))
        new_settings["theme"]["name"] = "altered"
        self.assertFalse(paseo_plugins._satisfies("update", observed(new, new_settings),
                         {"ref": new, "migration": forward}, observed(old, old_settings)))

    def test_composer_transition_preserves_only_the_reviewed_settings(self):
        spec = json.loads((Path(__file__).resolve().parents[1] /
                           "references/catalog.json").read_bytes())["paseo_plugins"]["paseo-chat-polish"]
        source, target = (spec["composer_migration"][key] for key in ("from", "to"))
        forward = paseo_plugins.migration_direction(spec, source, target)
        rollback = paseo_plugins.migration_direction(spec, target, source)
        old = {"timeline": {"userMarkdown": "off", "userMessages": "full"}, "theme": {"name": "fixture"}}
        new = paseo_plugins.migrated_settings(old, forward)
        self.assertEqual(new["timeline"], {**old["timeline"], **paseo_plugins.COMPOSER_DEFAULTS})
        self.assertEqual(old, paseo_plugins.migrated_settings(new, rollback))
        with self.assertRaisesRegex(paseo_plugins.PluginError, "不支持这一对提交"):
            paseo_plugins.migration_direction(spec, spec["user_markdown_migration"]["to"], target)
        shape = paseo_plugins.settings_shape(spec, target)["timeline"]
        self.assertTrue(paseo_plugins.valid_values(-2.5, shape["uiTracking"]))
        for bad in (True, -5.01, 11, float("nan"), float("inf")):
            self.assertFalse(paseo_plugins.valid_values(bad, shape["uiTracking"]))

        def observed(ref, settings):
            return {"plugin": {"ref": ref, "registry": None, "enabled": True, "status": "running",
                               "settings": {key: {"values": value} for key, value in settings.items()}}}

        transition = {"ref": target, "migration": forward}
        self.assertTrue(paseo_plugins._satisfies("update", observed(target, new), transition, observed(source, old)))
        self.assertTrue(paseo_plugins._satisfies("update", observed(source, old),
                        {"ref": source, "migration": rollback}, observed(target, new)))
        new["timeline"]["uiTracking"] = 5
        self.assertTrue(paseo_plugins._satisfies("update", observed(target, new), transition, observed(source, old)))
        new["timeline"]["userMarkdown"] = "on"
        self.assertFalse(paseo_plugins._satisfies("update", observed(target, new), transition, observed(source, old)))

    def test_bubble_transition_is_exact_and_preserves_every_old_setting(self):
        spec = json.loads((Path(__file__).resolve().parents[1] /
                           "references/catalog.json").read_bytes())["paseo_plugins"]["paseo-chat-polish"]
        source, target = (spec["bubble_migration"][key] for key in ("from", "to"))
        forward = paseo_plugins.migration_direction(spec, source, target)
        rollback = paseo_plugins.migration_direction(spec, target, source)
        old = {"theme": {"name": "custom"}, "timeline": {"userMarkdown": "off", "uiTracking": -2}}
        new = paseo_plugins.migrated_settings(old, forward)
        self.assertEqual(new, {**old, "theme": {**old["theme"], "bubble": ""}})
        self.assertEqual(paseo_plugins.migrated_settings(new, rollback), old)
        self.assertNotIn("bubble", paseo_plugins.settings_shape(spec, source)["theme"])
        shape = paseo_plugins.settings_shape(spec, target)["theme"]["bubble"]
        self.assertTrue(paseo_plugins.valid_values("#aB0123", shape))
        self.assertTrue(paseo_plugins.valid_values("", shape))
        self.assertFalse(paseo_plugins.valid_values("#abc", shape))
        self.assertFalse(paseo_plugins.valid_values(None, shape))
        for other in (spec["composer_migration"]["to"], "f" * 40):
            for pair in ((other, target), (target, other)):
                with self.assertRaisesRegex(paseo_plugins.PluginError, "不支持这一对提交"):
                    paseo_plugins.migration_direction(spec, *pair)

        self.assertIn("9050dc726c6383cf3c4d6a626e4e58b3c4f0465f", spec["bubble_migration"]["compatible_to"])
        for successor in spec["bubble_migration"]["compatible_to"]:
            self.assertEqual(paseo_plugins.settings_shape(spec, successor), paseo_plugins.settings_shape(spec, target))
            self.assertEqual(paseo_plugins.composer_releases(spec)[successor], spec["bubble_migration"])
            for pair in ((target, successor), (successor, target)):
                direction = paseo_plugins.migration_direction(spec, *pair)
                self.assertIsNone(direction)
                self.assertEqual(paseo_plugins.migrated_settings(new, direction), new)
            for other in (source, spec["composer_migration"]["to"], "f" * 40):
                for pair in ((other, successor), (successor, other)):
                    with self.assertRaisesRegex(paseo_plugins.PluginError, "不支持这一对提交"):
                        paseo_plugins.migration_direction(spec, *pair)

    def test_catalog_plugin_can_be_updated_and_is_optional_when_capturing(self):
        catalog = json.loads((Path(__file__).resolve().parents[1] / "references/catalog.json").read_bytes())
        specs = catalog["paseo_plugins"]
        key = "paseo-session-insights"
        args = pennix.parser().parse_args(["paseo-plugins", "update", key])
        self.assertEqual(args.component, key)
        self.assertFalse(specs[key]["capture_required"])
        states = {name: {"plugin": {"ref": "a" * 40, "enabled": True, "status": "running",
                                    "settings": {}}} for name in specs if name != key}
        states[key] = {"plugin": None}
        outputs = []
        with patch.object(paseo_plugins, "Native", return_value=lambda name: states[name]), \
                patch.object(paseo_plugins.config_model, "config_value", return_value="/fixture"):
            paseo_plugins.command(SimpleNamespace(plugin_action="capture"),
                                  lambda _: (None, None, catalog), None, None, None,
                                  lambda data, _: outputs.append(data))
        self.assertEqual(set(outputs[0]["plugins"]), set(specs) - {key})

    def test_reconcile_accepts_exact_external_polish_settings_without_running_an_upgrade(self):
        catalog = json.loads((Path(__file__).resolve().parents[1] / "references/catalog.json").read_bytes())
        key = "paseo-chat-polish"
        spec = catalog["paseo_plugins"][key]
        old = spec["bubble_migration"]["compatible_to"][0]
        new = "9050dc726c6383cf3c4d6a626e4e58b3c4f0465f"

        def sample(shape):
            if isinstance(shape, dict):
                return {name: sample(value) for name, value in shape.items()}
            return {"on-off": "off", "strings": [], "tracking": 0, "hex-or-empty": ""}.get(shape, "fixture")

        settings = sample(paseo_plugins.settings_shape(spec, new))
        accepted = {"ref": old, "enabled": True, "settings": deepcopy(settings)}
        settings["timeline"]["selectionCopy"] = "on"
        desired = {"ref": new, "enabled": True, "settings": settings}
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, {"HOME": directory, "XDG_STATE_HOME": directory,
                                        "CODEX_HOME": str(Path(directory) / "codex")}):
            home = Path(directory)
            profile = home / "plugins.json"
            profile.write_bytes(owned_files.json_bytes({"schema": 1, "plugins": {key: desired}}))
            config = home / "workflow.config"
            config.write_text("fixture config")
            lock_path = home / "components.lock.json"
            source = f"paseo-git:{spec['url']}"
            lock = {"source": source, "ref": old}
            lock_path.write_bytes(owned_files.json_bytes({"schema": 1, "components": {key: lock}}))
            receipt_path = paseo_plugins._receipt_path(key)
            old_receipt = paseo_plugins._receipt(accepted, "same", home)
            owned_files.replace(receipt_path, owned_files.json_bytes(old_receipt), None)
            state = {"server": "same", "plugin": {"ref": new, "enabled": True, "status": "running",
                "registry": None, "settings": {name: {"values": deepcopy(value), "revision": "live"}
                                              for name, value in settings.items()}}}
            args = SimpleNamespace(plugin_action="reconcile", component=key, confirm=None, json=True,
                config_path=config, component_lock_path=lock_path, component_lock_sources={key: source},
                component_lock={"schema": 1, "components": {key: lock}})
            outputs = []
            with patch.object(paseo_plugins, "profile_path", return_value=profile), \
                    patch.object(paseo_plugins.config_model, "config_value", return_value=str(home)), \
                    patch.object(paseo_plugins, "Native") as native:
                owner = native.return_value
                owner.home = home
                def inspect(*_, **kwargs):
                    self.assertNotIn("before", kwargs)
                    return deepcopy(state)
                owner.side_effect = inspect
                def start(_, command, component, steps):
                    return apply_journal.start(command, component, apply_journal.digest(config),
                                               apply_journal.digest(lock_path), steps)
                def run():
                    return paseo_plugins.command(args, lambda _: (None, config, catalog), lambda _: None,
                        lambda _: lock_path.write_bytes(owned_files.json_bytes(args.component_lock)),
                        start, lambda value, _: outputs.append(value))
                args.plugin_action = "update"
                with self.assertRaisesRegex(paseo_plugins.PluginError, "版本切换须保留"):
                    run()
                args.plugin_action = "reconcile"
                state["plugin"]["settings"]["timeline"]["values"]["selectionCopy"] = "off"
                with self.assertRaisesRegex(paseo_plugins.PluginError, "版本切换须保留"):
                    run()
                state["plugin"]["settings"]["timeline"]["values"]["selectionCopy"] = "on"
                state["server"] = "foreign"
                with self.assertRaisesRegex(paseo_plugins.PluginError, "归属与锁"):
                    run()
                state["server"] = "same"
                self.assertEqual(run(), 0)
                self.assertEqual(outputs[-1]["status"], "review-required")
                preview = outputs[-1]["plugins"][key]
                self.assertEqual(preview["home"], str(home))
                self.assertEqual(preview["server"], "same")
                self.assertIn("全部工作区", preview["maintenance_scope"])
                self.assertEqual(owned_files.read_json(receipt_path), old_receipt)
                args.confirm = outputs[-1]["confirm"]
                self.assertEqual(run(), 0)
                self.assertEqual(owned_files.read_json(receipt_path),
                                 paseo_plugins._receipt(desired, "same", home))
                self.assertEqual(args.component_lock["components"][key]["ref"], new)
                self.assertIsNone(apply_journal.read())
                self.assertTrue(all(len(call.args) <= 2 and (len(call.args) == 1 or call.args[1] == "inspect")
                                    for call in owner.call_args_list))

    def test_cutover_recovers_after_native_remove_without_replaying_remove(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            with patch.dict(os.environ, {"HOME": directory, "XDG_STATE_HOME": directory,
                                          "CODEX_HOME": str(home / "codex")}):
                ref = "a" * 40
                plugin = {
                    "ref": ref, "path": "registry", "registry": {"id": "reviewed"},
                    "enabled": True, "status": "running",
                    "settings": {"timeline": {"values": {"images": "large"}, "revision": "old"}},
                }
                before = {"server": "one", "plugin": plugin}
                state = deepcopy(before)
                actions = []

                def rpc(key, action="inspect", previous=None, **data):
                    nonlocal state
                    if action == "inspect":
                        return deepcopy(state)
                    self.assertEqual(previous, state)
                    actions.append(action)
                    if action == "remove":
                        state = {"server": "one", "plugin": None, "residue": False}
                        raise paseo_plugins.PluginError("connection lost after remove")
                    if action == "install":
                        state = {"server": "one", "plugin": {**plugin, "registry": None, "path": "git"}}
                    if action == "settings":
                        state["plugin"]["settings"][data["block"]] = {"values": data["values"], "revision": "new"}
                    return deepcopy(state)

                rpc.home = home
                key = "paseo-chat-polish"
                source = "paseo-git:https://example.com/plugin.git"
                args = SimpleNamespace(plugin_profile_digest="approved", component_lock_sources={key: source},
                                       component_lock={"schema": 1, "components": {}})
                target = {"fingerprint": "approved", "previous_lock": None, "previous_receipt": None,
                          "before": before, "desired": {"ref": ref, "enabled": True,
                                                       "settings": {"timeline": {"images": "small"}}}}

                def start(_, command, component, steps):
                    return apply_journal.start(command, component, "b" * 64, None, steps)

                with self.assertRaisesRegex(paseo_plugins.PluginError, "connection lost"):
                    paseo_plugins.execute(args, key, "adopt", target, rpc, lambda _: None, lambda _: None, start)
                pending = apply_journal.read()
                self.assertEqual(pending["steps"][0]["target"]["pending"]["operation"], "remove")

                state["residue"] = True
                with self.assertRaisesRegex(paseo_plugins.PluginError, "中断现场"):
                    paseo_plugins.execute(args, key, "adopt", target, rpc, lambda _: None, lambda _: None, start)
                self.assertEqual(actions, ["remove"])
                state["residue"] = False
                paseo_plugins.execute(args, key, "adopt", target, rpc, lambda _: None, lambda _: None, start)
                self.assertEqual(actions, ["remove", "install", "settings"])
                self.assertIsNone(apply_journal.read())
                self.assertTrue(paseo_plugins.matches(state["plugin"], target["desired"]))
                self.assertEqual(args.component_lock["components"][key]["ref"], ref)
                receipt = owned_files.read_json(home / "pennix-lifecycle/paseo-plugins" / f"{key}.json")
                self.assertEqual(receipt["accepted"], target["desired"])

    def test_unknown_profile_fields_rejected(self):
        catalog_path = Path(__file__).resolve().parents[1] / "references/catalog.json"
        catalog = json.loads(catalog_path.read_bytes())["paseo_plugins"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "paseo.json"
            key = "phone-notify"
            spec = catalog[key]
            profile = {"schema": 1, "plugins": {key: {"ref": "a" * 40, "enabled": True,
                       "settings": {"notify": {name: True for name in spec["settings"]["notify"]}}}}}
            path.write_bytes(owned_files.json_bytes(profile))
            self.assertEqual(paseo_plugins.load_profile(path, catalog)[1], profile["plugins"])
            profile["plugins"][key]["settings"]["notify"]["token"] = "unexpected"
            path.write_bytes(owned_files.json_bytes(profile))
            with self.assertRaises(paseo_plugins.PluginError):
                paseo_plugins.load_profile(path, catalog)
            with patch.object(paseo_plugins, "profile_path", return_value=path), \
                    patch.object(paseo_plugins, "Native", side_effect=AssertionError("bad profile must not connect")):
                self.assertEqual(paseo_plugins.inventory(None, {"paseo_plugins": catalog}, {})["profile"]["state"],
                                 "blocked")

    def test_published_annotated_tag_resolves_to_commit(self):
        spec = {"url": "https://github.com/organisation/plugin.git"}
        tag, commit = "f" * 40, "c" * 40
        release = SimpleNamespace(stdout="https://github.com/organisation/plugin/releases/tag/v1.2.3")
        result = SimpleNamespace(stdout=f"{tag}\trefs/tags/v1.2.3\n{commit}\trefs/tags/v1.2.3^{{}}\n")
        with patch.object(paseo_plugins.subprocess, "run", side_effect=[release, result]):
            self.assertEqual(paseo_plugins.latest_release(spec), {"tag": "v1.2.3", "ref": commit})
