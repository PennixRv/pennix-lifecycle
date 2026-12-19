"""Optional real-owner contract test, always using a fresh home and local port."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import config_model
import paseo_plugins
import relay_owner


@unittest.skipUnless(os.environ.get("PENNIX_TEST_PASEO_CLI"), "pinned native Paseo CLI not selected")
class PaseoNativeTests(unittest.TestCase):
    def test_first_install_repeat_and_temporary_instance_cleanup(self):
        executable = str(Path(os.environ["PENNIX_TEST_PASEO_CLI"]).absolute())
        adapter = Path(__file__).resolve().parents[1] / "scripts/paseo-skills.mjs"
        with tempfile.TemporaryDirectory(prefix="pennix-native-contract-") as directory:
            root = Path(directory)
            home = root / "paseo"
            env = {"PATH": "/usr/bin:/bin", "HOME": directory, "CODEX_HOME": str(root / "nondefault-codex"),
                   **{f"XDG_{name}_HOME": str(root / name.lower()) for name in ("CONFIG", "STATE", "DATA", "CACHE")}}
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            result = subprocess.run([executable, "daemon", "config", "set", "daemon.listen", f"127.0.0.1:{port}",
                                     "--string", "--home", str(home), "--json"], env=env, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 0)
            for _ in range(2):
                result = subprocess.run(["node", str(adapter), "install", executable, str(home)],
                                        env=env, capture_output=True, text=True, timeout=150)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(json.loads(result.stdout)["temporary_daemon"])
                for target in (".agents", ".claude"):
                    for name in json.loads(result.stdout)["installed"]:
                        self.assertTrue((root / target / "skills" / name / "SKILL.md").is_file())
                status = subprocess.run([executable, "daemon", "status", "--home", str(home), "--json"],
                                        env=env, capture_output=True, text=True, timeout=20)
                self.assertEqual(status.returncode, 0)
                self.assertIsNone(json.loads(status.stdout)["pid"])
            self.assertFalse((root / "nondefault-codex").exists())
            with patch.dict(os.environ, env, clear=True):
                baseline = relay_owner._daemon_values(Path(executable), home)
                self.assertIs(baseline['daemon.relay.enabled'], False)
                self.assertTrue(all(value is relay_owner._MISSING for key,value in baseline.items()
                                    if key != 'daemon.relay.enabled'))
                self.assertEqual(relay_owner.configure_daemon(Path(executable), home,
                    'relay.test:443', 'public.test:443', True, True), 'changed')
                self.assertEqual(relay_owner.configure_daemon(Path(executable), home,
                    'relay.test:443', 'public.test:443', True, True), 'no-op')
                self.assertEqual(relay_owner.unconfigure_daemon(Path(executable), home), 'changed local relay configuration')
                self.assertEqual(relay_owner._daemon_values(Path(executable), home), baseline)
                self.assertFalse(relay_owner.daemon_owned(home))

    @unittest.skipUnless(os.environ.get("PENNIX_TEST_PASEO_CLI_PREVIOUS"), "previous pinned Paseo CLI not selected")
    def test_chat_polish_composer_update_requires_live_daemon_and_round_trips(self):
        previous = Path(os.environ["PENNIX_TEST_PASEO_CLI_PREVIOUS"]).absolute()
        current = Path(os.environ["PENNIX_TEST_PASEO_CLI"]).absolute()
        source = Path(__file__).resolve().parents[1]
        catalog = json.loads((source / "references/catalog.json").read_bytes())["paseo_plugins"]
        key = "paseo-chat-polish"
        migration = catalog[key]["composer_migration"]
        with tempfile.TemporaryDirectory(prefix="pennix-native-polish-") as directory:
            root = Path(directory)
            home = root / "paseo"
            profile = root / "profile.json"
            env = {"PATH": f"{previous.parent}:/usr/bin:/bin", "HOME": directory, "LANG": "C.UTF-8",
                   **{f"XDG_{name}_HOME": str(root / name.lower()) for name in ("CONFIG", "STATE", "DATA", "CACHE")}}

            def run(command, *args, succeeds=True):
                result = subprocess.run([str(command), *args], env=env, cwd=root, text=True,
                                        capture_output=True, timeout=240)
                if succeeds:
                    self.assertEqual(result.returncode, 0, result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                return result

            def daemon(executable, action, *args):
                return run(executable, "daemon", action, *args, "--home", str(home), "--json")

            def lifecycle(*args, succeeds=True):
                return run(source / "pennix", *args, "--config", str(config), "--json", succeeds=succeeds)

            def declare(desired):
                profile.write_text(json.dumps({"schema": 1, "plugins": {key: desired}}))

            def apply(action):
                preview = json.loads(lifecycle("paseo-plugins", action, key).stdout)
                lifecycle("paseo-plugins", action, key, "--confirm", preview["confirm"])

            def installed():
                with patch.dict(os.environ, env, clear=True):
                    return paseo_plugins.Native(home, catalog)(key)["plugin"]

            with patch.dict(os.environ, env, clear=True):
                config = config_model.init()
                kconf, _ = config_model.load(str(config))
                kconf.syms["PENNIX_COMPONENT_PASEO_CLI"].set_value("y")
                kconf.syms["PENNIX_PASEO_HOME"].set_value(str(home))
                kconf.syms["PENNIX_PASEO_PLUGIN_PROFILE"].set_value(str(profile))
                config_model.write(kconf, config)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            daemon(previous, "config", "set", "daemon.listen", f"127.0.0.1:{port}", "--string")
            daemon(previous, "config", "set", "pluginsEnabled", "true")
            daemon(previous, "start", "--timeout", "45")
            try:
                self.assertEqual(json.loads(daemon(previous, "status").stdout)["daemonVersion"], "0.18.1")
                with patch.dict(os.environ, env, clear=True):
                    native = paseo_plugins.Native(home, catalog)
                    before = native(key)
                    plugin = native(key, "install", before, ref=migration["from"])["plugin"]
                old = {"ref": migration["from"], "enabled": plugin["enabled"], "settings": paseo_plugins.values(plugin)}
                declare(old)
                apply("adopt")
                old["settings"]["timeline"]["userMarkdown"] = "off"
                declare(old)
                preview = json.loads(lifecycle("paseo-plugins", "apply").stdout)
                lifecycle("paseo-plugins", "apply", "--confirm", preview["confirm"])
                new = {"ref": migration["to"], "enabled": old["enabled"],
                       "settings": paseo_plugins.migrated_settings(old["settings"], "introduce-composer")}
                declare(new)
                # A newer CLI connected to the older daemon is still blocked.
                env["PATH"] = f"{current.parent}:/usr/bin:/bin"
                result = lifecycle("paseo-plugins", "update", key, succeeds=False)
                self.assertIn(">= 0.18.2", result.stderr)
                self.assertIn("0.18.1", result.stderr)
                self.assertTrue(paseo_plugins.matches(installed(), old))
                self.assertEqual(json.loads(lifecycle("recover").stdout)["state"], "idle")
            finally:
                daemon(previous, "stop")
            daemon(current, "start", "--timeout", "45")
            try:
                self.assertEqual(json.loads(daemon(current, "status").stdout)["daemonVersion"], "0.18.2")
                for desired in (new, old, new):
                    declare(desired)
                    apply("update")
                    self.assertTrue(paseo_plugins.matches(installed(), desired))
                    self.assertEqual(json.loads(lifecycle("recover").stdout)["state"], "idle")
            finally:
                daemon(current, "stop")

    @unittest.skipUnless(os.environ.get("PENNIX_TEST_PASEO_CLI_0203"), "Paseo 0.20.3 not selected")
    def test_chat_polish_same_settings_release_round_trips(self):
        self.chat_polish_release_round_trips("PENNIX_TEST_PASEO_CLI_0203", "0.20.3")

    @unittest.skipUnless(os.environ.get("PENNIX_TEST_PASEO_CLI_0212"), "Paseo 0.21.2 not selected")
    def test_chat_polish_bubble_release_round_trips(self):
        self.chat_polish_release_round_trips("PENNIX_TEST_PASEO_CLI_0212", "0.21.2")

    @unittest.skipUnless(os.environ.get("PENNIX_TEST_PASEO_CLI_0216"), "Paseo 0.21.6 not selected")
    def test_chat_polish_bubble_compatible_release_round_trips(self):
        self.chat_polish_release_round_trips("PENNIX_TEST_PASEO_CLI_0216", "0.21.6")

    @unittest.skipUnless(os.environ.get("PENNIX_TEST_PASEO_CLI_0220"), "Paseo 0.22.0 not selected")
    def test_chat_polish_owner_socket_release_round_trips(self):
        self.chat_polish_release_round_trips("PENNIX_TEST_PASEO_CLI_0220", "0.22.0")

    def chat_polish_release_round_trips(self, variable, version):
        executable = Path(os.environ[variable]).absolute()
        source = Path(__file__).resolve().parents[1]
        catalog = json.loads((source / "references/catalog.json").read_bytes())["paseo_plugins"]
        key = "paseo-chat-polish"
        spec = catalog[key]
        bubble = version == "0.21.2"
        if bubble:
            before_ref, after_ref = (spec["bubble_migration"][key] for key in ("from", "to"))
        elif version in {"0.21.6", "0.22.0"}:
            before_ref = spec["bubble_migration"]["to"]
            after_ref, = spec["bubble_migration"]["compatible_to"]
        else:
            before_ref = spec["composer_migration"]["to"]
            after_ref, = spec["composer_migration"]["compatible_to"]
        with tempfile.TemporaryDirectory(prefix="pennix-native-polish-release-") as directory:
            root = Path(directory)
            home, profile = root / "paseo", root / "profile.json"
            env = {"PATH": f"{executable.parent}:/usr/bin:/bin", "HOME": directory, "LANG": "C.UTF-8",
                   **{f"XDG_{name}_HOME": str(root / name.lower()) for name in ("CONFIG", "STATE", "DATA", "CACHE")}}

            def run(command, *args, succeeds=True):
                result = subprocess.run([str(command), *args], env=env, cwd=root, text=True,
                                        capture_output=True, timeout=240)
                if succeeds:
                    self.assertEqual(result.returncode, 0, result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                return result

            def daemon(action, *args):
                return run(executable, "daemon", action, *args, "--home", str(home), "--json")

            def lifecycle(*args, succeeds=True):
                return run(source / "pennix", *args, "--config", str(config), "--json", succeeds=succeeds)

            def declare(ref, enabled, settings):
                desired = {"ref": ref, "enabled": enabled, "settings": settings}
                profile.write_text(json.dumps({"schema": 1, "plugins": {key: desired}}))
                return desired

            def apply(action, *component):
                preview = json.loads(lifecycle("paseo-plugins", action, *component).stdout)
                lifecycle("paseo-plugins", action, *component, "--confirm", preview["confirm"])
                self.assertEqual(json.loads(lifecycle("recover").stdout)["state"], "idle")

            with patch.dict(os.environ, env, clear=True):
                config = config_model.init()
                kconf, _ = config_model.load(str(config))
                kconf.syms["PENNIX_COMPONENT_PASEO_CLI"].set_value("y")
                kconf.syms["PENNIX_PASEO_HOME"].set_value(str(home))
                kconf.syms["PENNIX_PASEO_PLUGIN_PROFILE"].set_value(str(profile))
                config_model.write(kconf, config)
                native = paseo_plugins.Native(home, catalog)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            daemon("config", "set", "daemon.listen", f"127.0.0.1:{port}", "--string")
            daemon("config", "set", "pluginsEnabled", "true")
            daemon("start", "--timeout", "45")
            try:
                status = json.loads(daemon("status").stdout)
                self.assertEqual(status["daemonVersion"], version)
                pid = status["pid"]
                with patch.dict(os.environ, env, clear=True):
                    plugin = native(key, "install", native(key), ref=before_ref)["plugin"]
                settings = paseo_plugins.values(plugin)
                declare(before_ref, True, settings)
                apply("adopt", key)
                settings["theme"]["name"] = "Isolated settings sample"
                settings["timeline"].update(userMarkdown="off", mentions="off", uiTracking=-2.5)
                declare(before_ref, True, settings)
                apply("apply")
                next_settings = paseo_plugins.migrated_settings(
                    settings, paseo_plugins.migration_direction(spec, before_ref, after_ref))
                wrong = {**next_settings, "timeline": {**next_settings["timeline"], "mentions": "on"}}
                declare(after_ref, True, wrong)
                failure = lifecycle("paseo-plugins", "update", key, succeeds=False)
                self.assertIn("保留已验收的", failure.stderr)
                with patch.dict(os.environ, env, clear=True):
                    self.assertTrue(paseo_plugins.matches(native(key)["plugin"],
                                                           {"ref": before_ref, "enabled": True, "settings": settings}))
                for enabled in ((True,) if bubble else (True, False)):
                    if not enabled:
                        declare(before_ref, False, settings)
                        apply("apply")
                    for ref in ((after_ref, before_ref, after_ref) if bubble else (after_ref, before_ref)):
                        expected = declare(ref, enabled, next_settings if ref == after_ref else settings)
                        apply("update", key)
                        with patch.dict(os.environ, env, clear=True):
                            self.assertTrue(paseo_plugins.matches(native(key)["plugin"], expected))
                        status = json.loads(lifecycle("paseo-plugins", "check").stdout)
                        self.assertEqual(status["plugins"][key]["state"], "current")
                self.assertEqual(json.loads(daemon("status").stdout)["pid"], pid)
            finally:
                daemon("stop")
