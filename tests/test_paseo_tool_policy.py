import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import owned_files
import paseo_tool_policy as policy
from paseo_service import PaseoServiceError


class PaseoToolPolicyTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("paseo"), "native Paseo SDK unavailable")
    def test_native_validation_on_disk_ownership_and_rollback(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                "HOME": directory, "XDG_STATE_HOME": directory + "/state"}):
            home = Path(directory)
            config = home / "config.json"
            before = {"daemon": {"listen": "127.0.0.1:9899"}, "agents": {"providers": {
                "codex": {"paseoTools": {"disabledTools": ["send_agent_prompt"]}},
                "claude": {"paseoTools": {"disabledTools": ["create_agent"]}},
                "opencode": {},
            }}}
            owned_files.replace(config, owned_files.json_bytes(before), None)
            values = {"PENNIX_PASEO_HOME": directory, "PENNIX_PASEO_MANAGED_PROVIDER_TOOLS": "y",
                      "PENNIX_PASEO_MANAGED_PROVIDER_IDS": "codex claude"}
            with patch.object(policy.config_model, "config_value", side_effect=lambda _, key: values[key]):
                def run(confirm=None):
                    return policy.run(None, Path(shutil.which("paseo")), confirm, "test")

                preview = run()
                self.assertEqual(preview["changes"], {"codex": "add"})
                with self.assertRaises(PaseoServiceError):
                    run("not-the-review")
                self.assertEqual(json.loads(config.read_bytes()), before)
                result = run(preview["confirm"])
                self.assertEqual(result["reload"], "manual")
                after = json.loads(config.read_bytes())
                self.assertEqual(after["daemon"], before["daemon"])
                self.assertEqual(after["agents"]["providers"]["codex"]["paseoTools"]["disabledTools"],
                                 ["send_agent_prompt", "create_agent"])
                self.assertEqual(run()["state"], "no-op")
                tampered = json.loads(config.read_bytes())
                tampered["agents"]["providers"]["codex"]["paseoTools"]["disabledTools"].append("archive_agent")
                owned_files.replace(config, owned_files.json_bytes(tampered), config.read_bytes())
                with self.assertRaisesRegex(PaseoServiceError, "外部改动"):
                    run()
                self.assertEqual(json.loads(config.read_bytes()), tampered)
                owned_files.replace(config, owned_files.json_bytes(after), config.read_bytes())
                values["PENNIX_PASEO_MANAGED_PROVIDER_TOOLS"] = "n"
                withdraw = run()
                self.assertEqual(withdraw["changes"], {"codex": "remove"})
                run(withdraw["confirm"])
                self.assertEqual(json.loads(config.read_bytes()), before)

    def test_duplicate_configuration_key_is_not_normalized_away(self):
        with self.assertRaisesRegex(PaseoServiceError, "持久配置无效"):
            policy._decode_object(b'{"agents": {}, "agents": {}}', "持久配置")

    @unittest.skipUnless(shutil.which("paseo"), "native Paseo SDK unavailable")
    def test_confirmed_builtin_adds_only_its_missing_override_and_withdraws_it(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                "HOME": directory, "XDG_STATE_HOME": directory + "/state"}):
            home = Path(directory)
            config = home / "config.json"
            before = {"daemon": {"listen": "127.0.0.1:9899"}, "agents": {}}
            owned_files.replace(config, owned_files.json_bytes(before), None)
            values = {"PENNIX_PASEO_HOME": directory, "PENNIX_PASEO_MANAGED_PROVIDER_TOOLS": "y",
                      "PENNIX_PASEO_MANAGED_PROVIDER_IDS": "codex"}
            native_response = subprocess.CompletedProcess([], 0, b'[{"provider":"codex"}]', b"")
            real_run = subprocess.run

            def command(args, **kwargs):
                return native_response if args[1:3] == ["provider", "ls"] else real_run(args, **kwargs)

            with patch.object(policy.config_model, "config_value", side_effect=lambda _, key: values[key]), \
                    patch.object(policy.subprocess, "run", side_effect=command):
                def run(confirm=None):
                    return policy.run(None, Path(shutil.which("paseo")), confirm, "test")

                preview = run()
                run(preview["confirm"])
                self.assertEqual(json.loads(config.read_bytes())["agents"], {"providers": {
                    "codex": {"paseoTools": {"disabledTools": ["create_agent"]}},
                }})
                values["PENNIX_PASEO_MANAGED_PROVIDER_IDS"] = "unknown-id"
                with self.assertRaisesRegex(PaseoServiceError, "未登记"):
                    run()
                values["PENNIX_PASEO_MANAGED_PROVIDER_TOOLS"] = "n"
                run(run()["confirm"])
                self.assertEqual(json.loads(config.read_bytes()), before)
