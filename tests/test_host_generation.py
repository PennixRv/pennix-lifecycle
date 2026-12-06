"""L03: isolate Hook scope, lossy native writes and running-generation evidence."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import apply_journal
import citation_hooks
import codegraph_integration as graph
import hook_integrations as hooks
import paseo_plugins
import relay_owner as relay


class HostGenerationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        env = patch.dict(os.environ, {"HOME": str(self.root), "CODEX_HOME": str(self.root / "codex"),
            **{f"XDG_{key}_HOME": str(self.root / key.lower()) for key in ("STATE", "CONFIG", "DATA", "CACHE")}})
        env.start()
        self.addCleanup(env.stop)

    def test_hook_groups_never_transfer_foreign_handlers_or_their_trust(self):
        home = self.root / "codex"
        home.mkdir()
        (home / "config.toml").write_text('[features]\nhooks = true\n')
        foreign = {"type": "command", "command": "echo foreign"}
        for key, entry, marked in [
                ("codex-citations", hooks.desired("codex-citations")["PostToolUse"][0],
                 lambda entry: hooks._marked("codex-citations", entry)),
                ("aoe", hooks.desired("aoe")["SessionStart"][0],
                 lambda entry: hooks._marked("aoe", entry)),
                ("codegraph", {"hooks": [{"type": "command",
                    "command": "/fixture/codegraph prompt-hook --agent codex"}]}, graph.marked)]:
            mixed = {**entry, "hooks": [*entry["hooks"], foreign]}
            before = {"SessionStart": [mixed]}
            with self.subTest(owner=key), self.assertRaisesRegex(hooks.HookError, "共组"):
                hooks.preserve_foreign_trust(home, before, {}, marked)
        self.assertFalse(graph.marked({"hooks": [{"command": "echo codegraph prompt-hook --agent codex"}]}))
        self.assertFalse(hooks._marked("aoe", {"hooks": [{"command": "echo aoe-hooks"}]}))
        plan = hooks.configure_citations(home, "portable", None)
        self.assertEqual(plan["projection"]["after"]["hooks"], plan["entries"])
        self.assertIn("native trust review", plan["projection"]["trust"])
        hooks.configure_citations(home, "portable", plan["confirm"])
        self.assertEqual(hooks.inspect("codex-citations", home)["state"], "current")

    def test_aoe_without_instance_is_quiet_but_real_callback_failure_is_actionable(self):
        command = shlex.split(hooks.desired("aoe")["SessionStart"][0]["hooks"][0]["command"])
        callback = self.root / "callback"
        callback.write_text("#!/bin/sh\nexit 7\n")
        callback.chmod(0o700)
        for instance, binary, status, message in [
                ("", "", 0, ""), ("one", "", 1, "AOE_HOOK_BIN"),
                ("one", str(callback), 7, "inspect the AoE instance")]:
            with self.subTest(instance=instance, binary=bool(binary)):
                result = subprocess.run(command, capture_output=True, text=True, timeout=5,
                    env={**os.environ, "AOE_INSTANCE_ID": instance, "AOE_HOOK_BIN": binary})
                self.assertEqual(result.returncode, status)
                self.assertEqual(result.stdout, "")
                self.assertIn(message, result.stderr)
                if not instance:
                    self.assertEqual(result.stderr, "")

    def test_aoe_withdrawal_preserves_duplicate_foreign_trust_slots_and_retired_peon_data(self):
        home = self.root / "codex"
        home.mkdir()
        config = home / "config.toml"
        config.write_text("[features]\nhooks = true\n")
        hooks.apply("aoe", home)
        document = json.loads((home / "hooks.json").read_bytes())
        foreign = {"hooks": [{"type": "command", "command": "foreign"}]}
        document["hooks"]["SessionStart"].extend([foreign, foreign])
        (home / "hooks.json").write_text(json.dumps(document))
        with config.open("a") as output:
            for index in (1, 2):
                key = f"{home / 'hooks.json'}:session_start:{index}:0"
                output.write(f'\n[hooks.state.{json.dumps(key)}]\ntrusted_hash = "sha256:{"a" * 64}"\n')
        before = config.read_bytes()
        retired = self.root / "peon/sounds/sample"
        retired.parent.mkdir(parents=True)
        retired.write_bytes(b"preserved retired sound")
        hooks.apply("aoe", home, remove=True)
        self.assertEqual(json.loads((home / "hooks.json").read_bytes())["hooks"]["SessionStart"],
                         [{"hooks": []}, foreign, foreign])
        self.assertEqual(config.read_bytes(), before)
        self.assertEqual(retired.read_bytes(), b"preserved retired sound")

    def test_stop_requests_one_followup_without_rewriting_the_displayed_message(self):
        displayed = "已显示的正文。" + "\uE200cite\uE202turn9view1\uE201"
        event = {"hook_event_name": "Stop", "stop_hook_active": False, "last_assistant_message": displayed}
        self.assertEqual(citation_hooks.handle(event, portable=True)["decision"], "block")
        self.assertEqual(event["last_assistant_message"], displayed)
        self.assertEqual(citation_hooks.handle({**event, "stop_hook_active": True}, portable=True), {})
        self.assertEqual(citation_hooks.handle({**event,
            "last_assistant_message": f"> ~~~~text\n> {displayed}\n> ~~~~"}, portable=True), {})

    def plugin_case(self, enabled=False):
        key = "fixture-plugin"
        source = "paseo-git:https://example.test/plugin.git"
        before = {"server": "one", "plugin": {"ref": "a" * 40, "path": "fixture",
            "registry": None, "enabled": enabled, "status": "running" if enabled else "disabled",
            "settings": {"notify": {"values": {"enabled": False}, "revision": "old"}}}}
        desired = {"ref": "a" * 40, "enabled": enabled, "settings": {"notify": {"enabled": True}}}
        args = SimpleNamespace(plugin_profile_digest="approved", component_lock_sources={key: source},
                               component_lock={"schema": 1, "components": {}})
        target = {"fingerprint": "approved", "previous_lock": None, "previous_receipt": None,
                  "before": before, "desired": desired}
        return key, args, target

    def start_plugin(self, args, command, key, steps):
        return apply_journal.start(command, key, "b" * 64, None, steps)

    def test_disabled_settings_lost_receipt_recovers_without_ever_enabling(self):
        key, args, target = self.plugin_case()
        state = deepcopy(target["before"])
        actions = []
        def native(key, action="inspect", previous=None, **data):
            if action == "inspect":
                return deepcopy(state)
            self.assertEqual(previous, state)
            actions.append(action)
            self.assertEqual(action, "settings")
            self.assertFalse(state["plugin"]["enabled"])
            state["plugin"]["settings"][data["block"]] = {"values": data["values"], "revision": "new"}
            raise paseo_plugins.PluginError("lost settings receipt after persistence")
        native.home = self.root
        execute = lambda: paseo_plugins.execute(args, key, "apply", target, native,
            lambda _: None, lambda _: None, self.start_plugin)
        with self.assertRaisesRegex(paseo_plugins.PluginError, "lost settings receipt"):
            execute()
        execute()
        self.assertEqual(actions, ["settings"])
        self.assertFalse(state["plugin"]["enabled"])
        self.assertEqual(state["plugin"]["status"], "disabled")
        self.assertIsNone(apply_journal.read())

    def test_opaque_runtime_update_never_replays_or_claims_rollback_from_old_list(self):
        key, args, target = self.plugin_case(enabled=True)
        target["desired"]["ref"] = "b" * 40
        state = deepcopy(target["before"])
        actions = []
        def native(key, action="inspect", previous=None, **data):
            if action == "inspect":
                return deepcopy(state)
            self.assertEqual(action, "update")
            actions.append(action)
            # U01: the actual runtime changed, while listPlugins still returns the old installation.
            raise paseo_plugins.PluginError("activation completed; persistence failed")
        native.home = self.root
        execute = lambda: paseo_plugins.execute(args, key, "update", target, native,
            lambda _: None, lambda _: None, self.start_plugin)
        with self.assertRaisesRegex(paseo_plugins.PluginError, "persistence failed"):
            execute()
        for ref in ("a" * 40, "b" * 40):
            state["plugin"]["ref"] = ref
            with self.subTest(list_ref=ref), self.assertRaisesRegex(paseo_plugins.PluginError, "运行代.*回执丢失"):
                execute()
        self.assertEqual(actions, ["update"])
        self.assertIsNotNone(apply_journal.read())
        self.assertFalse(paseo_plugins._receipt_path(key).exists())
        self.assertEqual(args.component_lock["components"], {})

    def test_acknowledged_disabled_version_update_does_not_enable_the_plugin(self):
        key, args, target = self.plugin_case()
        target["desired"].update(ref="b" * 40, settings={"notify": {"enabled": False}})
        state = deepcopy(target["before"])
        actions = []
        def native(key, action="inspect", previous=None, **data):
            if action != "inspect":
                actions.append(action)
                self.assertEqual(action, "update")
                self.assertFalse(state["plugin"]["enabled"])
                state["plugin"]["ref"] = data["ref"]
            return deepcopy(state)
        native.home = self.root
        paseo_plugins.execute(args, key, "update", target, native,
                              lambda _: None, lambda _: None, self.start_plugin)
        self.assertEqual(actions, ["update"])
        self.assertFalse(state["plugin"]["enabled"])
        self.assertIsNone(apply_journal.read())
        self.assertEqual(args.component_lock["components"][key]["ref"], "b" * 40)

    def test_native_disabled_settings_use_the_same_envelope_and_revision_without_rpc(self):
        home = self.root / "paseo"
        checkout = home / "plugins/fixture-plugin/source"
        checkout.mkdir(parents=True)
        def git(*args):
            return subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()
        git("init", "-q")
        (checkout / "settings.ts").write_text("reviewed schema version 1")
        git("add", "settings.ts")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
        settings = home / "plugin-settings/fixture-plugin/notify.json"
        settings.parent.mkdir(parents=True)
        settings.write_text('{"version":1,"values":{"enabled":false}}')
        settings.chmod(0o600)
        plugin = {"id": "fixture-plugin", "path": str(checkout), "enabled": False, "status": "disabled",
                  "installation": {"currentRevision": git("rev-parse", "HEAD"),
                      "identity": {"kind": "git", "remote": "https://example.test/plugin.git", "pluginPath": "."}}}
        bridge = Path(__file__).resolve().parents[1] / "scripts/paseo-plugins.mjs"
        program = (
            "import {managePlugins} from " + json.dumps(bridge.as_uri()) + ";"
            "const client={getDaemonConfig:async()=>({config:{pluginsEnabled:true}}),"
            "listPlugins:async()=>[" + json.dumps(plugin) + "],getPluginCatalog:async()=>[]};"
            "for(const name of ['invokePluginRpc','installPluginSource','previewPluginUpdates',"
            "'applyPluginUpdates','removePlugin','enablePlugin','disablePlugin'])"
            "client[name]=()=>{throw Error('disabled settings must not invoke or enable a plugin')};"
            "console.log(JSON.stringify(await managePlugins(client," + json.dumps(str(home)) +
            ",{serverId:'fixture'})));")
        request = {"id": plugin["id"], "action": "inspect", "url": "https://example.test/plugin.git",
                   "blocks": ["notify"], "settingsContract": {"settings.ts": git("rev-parse", "HEAD:settings.ts")}}
        def invoke(program=program):
            return subprocess.run(["node", "--input-type=module", "-e", program], input=json.dumps(request),
                                  text=True, capture_output=True, timeout=15)
        result = invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        before = json.loads(result.stdout)
        self.assertEqual(before["plugin"]["settings"]["notify"]["revision"],
                         hashlib.sha256(settings.read_bytes()).hexdigest())
        request.update(action="settings", before=before, block="notify", values={"enabled": True})
        denied = invoke(program.replace("getPluginCatalog:async()=>[]",
                                        'getPluginCatalog:async()=>[{id:"fixture-plugin"}]'))
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("runtime not verified", denied.stderr)
        self.assertFalse(json.loads(settings.read_bytes())["values"]["enabled"])
        original = settings.read_bytes()
        concurrent = '{"version":1,"values":{"enabled":true}}'
        racing = ("import {writeFileSync} from 'node:fs'; let reads=0;" + program).replace(
            "getPluginCatalog:async()=>[]",
            "getPluginCatalog:async()=>{if(++reads===2)writeFileSync(" +
            json.dumps(str(settings)) + "," + json.dumps(concurrent) + ");return []}")
        rejected = invoke(racing)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("settings changed after planning", rejected.stderr)
        self.assertEqual(settings.read_text(), concurrent)
        settings.write_bytes(original)
        result = invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        after = json.loads(result.stdout)
        self.assertFalse(after["plugin"]["enabled"])
        self.assertEqual(after["plugin"]["status"], "disabled")
        self.assertEqual(json.loads(settings.read_bytes()), {"version": 1, "values": {"enabled": True}})
        self.assertEqual(after["plugin"]["settings"]["notify"]["revision"],
                         hashlib.sha256(settings.read_bytes()).hexdigest())

    def relay_case(self):
        home = self.root / "paseo"
        home.mkdir()
        (home / "server-id").write_text("fixture-server")
        (home / "server-id").chmod(0o600)
        target = {"nas_id": "a" * 64, "router_id": "b" * 64, "uid": "0", "resource": relay.MAP_PATH}
        return home, target

    def test_relay_lost_add_binds_original_object_but_does_not_invent_ownership(self):
        home, target = self.relay_case()
        journal = apply_journal.start("apply", None, "c" * 64, None, [
            {"id": "paseo-relay:install", "component": "paseo-relay", "action": "install", "target": {}}])
        apply_journal.started(journal, "paseo-relay:install")
        calls = []
        def remote(action, server, *aliases, expected=None):
            calls.append((action, expected))
            if action == "identity":
                return target
            self.assertEqual(expected, target)
            if action == "add":
                raise relay.RelayError("write completed; SSH timed out")
            return "present"
        with patch.object(relay, "_ssh", side_effect=remote):
            with self.assertRaisesRegex(relay.RelayError, "不能补造新归属"):
                relay.ensure(home)
        self.assertEqual([action for action, _ in calls], ["identity", "add", "inspect"])
        self.assertFalse(relay._state_path().exists())
        frozen = apply_journal.read()["steps"][0]["target"]["remote"]
        self.assertEqual(frozen, {"server_id": "fixture-server", "target": target})
        with patch.object(relay, "_ssh", side_effect=relay.RelayError("alias now targets another NAS")) as remote:
            with self.assertRaises(relay.RelayError):
                relay.ensure(home, nas_ssh="changed-alias")
            self.assertTrue(all(call.kwargs["expected"] == target for call in remote.call_args_list))

    def test_relay_lost_remove_only_clears_ownership_after_same_object_is_absent(self):
        home, target = self.relay_case()
        relay._write_record("fixture-server", target)
        raw = relay._state_path().read_bytes()
        with patch.object(relay, "_ssh", side_effect=["removed", "present"]):
            with self.assertRaisesRegex(relay.RelayError, "保留归属"):
                relay.remove(home)
        self.assertEqual(relay._state_path().read_bytes(), raw)
        for observed in ("present", "absent"):
            def remote(action, server, *aliases, expected=None):
                self.assertEqual(expected, target)
                if action == "remove":
                    raise relay.RelayError("lost remove receipt")
                return observed
            with self.subTest(observed=observed), patch.object(relay, "_ssh", side_effect=remote) as native:
                if observed == "present":
                    with self.assertRaisesRegex(relay.RelayError, "保留归属"):
                        relay.remove(home)
                    self.assertEqual(relay._state_path().read_bytes(), raw)
                else:
                    self.assertEqual(relay.remove(home), "verified-absent")
                    self.assertFalse(relay._state_path().exists())
                self.assertEqual([call.args[0] for call in native.call_args_list], ["remove", "inspect"])

    def test_relay_acknowledgement_still_requires_same_object_readback(self):
        home, target = self.relay_case()
        for observed in ("absent", "present"):
            def remote(action, server, *aliases, expected=None):
                if action == "identity":
                    return target
                self.assertEqual(expected, target)
                return "added" if action == "add" else observed
            with self.subTest(observed=observed), patch.object(relay, "_ssh", side_effect=remote):
                if observed == "absent":
                    with self.assertRaisesRegex(relay.RelayError, "读回未确认"):
                        relay.ensure(home)
                    self.assertFalse(relay._state_path().exists())
                else:
                    self.assertEqual(relay.ensure(home), "owned")
                    self.assertEqual(relay._record()["target"], target)

if __name__ == "__main__":
    unittest.main()
