import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import citation_hooks
import hook_integrations


MARKER = "\uE200cite\uE202turn9view1\uE202turn9view2\uE201"


class OutputTest(unittest.TestCase):
    def test_search_reminder_applies_only_to_canonical_successful_search(self):
        event = {"hook_event_name": "PostToolUse", "tool_name": citation_hooks.TOOL,
                 "tool_response": {"content": [{"type": "text", "text": "【turn9view1】 https://example.com/private-fixture"}]}}
        output = citation_hooks.handle(event)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PostToolUse")
        self.assertIn("pennix-agent-output-quality", output["additionalContext"])
        self.assertNotIn("private-fixture", output["additionalContext"])
        self.assertEqual(citation_hooks.handle({**event, "tool_name": "mcp__other__web_run"}), {})
        self.assertEqual(citation_hooks.handle({**event, "tool_response": {"isError": True}}), {})

    def test_one_stop_correction_only_for_portable_prose(self):
        event = {"hook_event_name": "Stop", "stop_hook_active": False,
                 "last_assistant_message": "**证据**。" + MARKER}
        self.assertEqual(citation_hooks.handle(event, portable=True)["decision"], "block")
        self.assertEqual(citation_hooks.handle(event), {})
        self.assertEqual(citation_hooks.handle({**event, "stop_hook_active": True}, portable=True), {})
        for text in (f"`{MARKER}`", f"``文字 `{MARKER}``` \n``",
                     f"```text\n{MARKER}\n```", f"> ~~~~\n> {MARKER}\n> ~~~~",
                     f"1. ```text\n   {MARKER}\n   ```",
                     f"    {MARKER}", "[来源](https://example.com) 和 `turn9view1`",
                     ":codex-file-citation{path=example.md}"):
            with self.subTest(text=repr(text)):
                self.assertEqual(citation_hooks.handle({**event, "last_assistant_message": text}, portable=True), {})
        self.assertEqual(citation_hooks.handle({**event, "last_assistant_message": f"`例子` 正文 {MARKER}"},
                                               portable=True)["decision"], "block")


class OwnerTest(unittest.TestCase):
    def test_legacy_registration_migrates_to_entrypoint_that_survives_release_switch(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, "home", return_value=Path(folder)):
            root = Path(folder)
            home = root / "codex"
            home.mkdir()
            (home / "config.toml").write_text("[features]\nhooks = true\n")
            entry = root / ".local/bin/pennix"
            entry.parent.mkdir(parents=True)
            old = root / "old"
            new = root / "new"
            launcher = Path(__file__).resolve().parents[1] / "pennix"
            for release in (old, new):
                (release / "scripts").mkdir(parents=True)
                shutil.copy2(launcher, release / "pennix")
                shutil.copy2(citation_hooks.__file__, release / "scripts")
            entry.symlink_to(old / "pennix")
            with patch.object(hook_integrations.files, "state_root", return_value=root / "state"):
                old_command = ["/usr/bin/python3", str(old / "scripts/citation_hooks.py")]
                with patch.object(hook_integrations, "_citation_entrypoint", return_value=old_command):
                    plan = hook_integrations.configure_citations(home, "portable", None)
                    hook_integrations.configure_citations(home, "portable", plan["confirm"])
                plan = hook_integrations.configure_citations(home, "portable", None)
                hook_integrations.configure_citations(home, "portable", plan["confirm"])
                command = shlex.split(plan["entries"]["Stop"][0]["hooks"][0]["command"])
                self.assertEqual(command, [str(entry), "__codex-citation-hook", "portable"])
                self.assertEqual(json.loads((home / "hooks.json").read_text())["hooks"], plan["entries"])
                staged = entry.with_name(".pennix.next")
                staged.symlink_to(new / "pennix")
                staged.replace(entry)
                shutil.rmtree(old)
                event = {"hook_event_name": "Stop", "stop_hook_active": False, "last_assistant_message": MARKER}
                replay = subprocess.run(command, input=json.dumps(event), text=True, capture_output=True, check=True,
                                        env={**os.environ, "HOME": str(root)}, timeout=5)
                self.assertEqual(json.loads(replay.stdout)["decision"], "block")
                self.assertEqual(hook_integrations.configure_citations(home, "portable", None)["status"], "no-op")

    def test_activation_and_rollback_preserve_foreign_entries(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            home = root / "codex"
            home.mkdir()
            with patch.object(hook_integrations.files, "state_root", return_value=root / "state"):
                config = home / "config.toml"
                config.write_text("[features]\nhooks = true\n")
                hooks = home / "hooks.json"
                foreign = {"hooks": [{"type": "command", "command": "foreign"}]}
                hooks.write_text(json.dumps({"hooks": {"Stop": [foreign]}}))
                plan = hook_integrations.configure_citations(home, "portable", None)
                self.assertEqual(json.loads(hooks.read_bytes()), {"hooks": {"Stop": [foreign]}})
                with self.assertRaisesRegex(hook_integrations.HookError, "过期"):
                    hook_integrations.configure_citations(home, "portable", "incorrect")
                self.assertEqual(hook_integrations.configure_citations(home, "portable", plan["confirm"])["status"], "changed")
                installed = json.loads(hooks.read_bytes())
                self.assertEqual(installed["hooks"]["Stop"][0], foreign)
                self.assertEqual(len(installed["hooks"]["Stop"]), 2)
                self.assertEqual(len(installed["hooks"]["PostToolUse"]), 1)
                self.assertEqual(hook_integrations.configure_citations(home, "portable", None)["status"], "no-op")
                installed["hooks"]["Stop"].append(foreign)
                hooks.write_text(json.dumps(installed))
                rollback = hook_integrations.configure_citations(home, "off", None)
                hook_integrations.configure_citations(home, "off", rollback["confirm"])
                self.assertEqual(json.loads(hooks.read_bytes()), {"hooks": {"Stop": [foreign, {"hooks": []}, foreign]}})
                self.assertEqual(config.read_text(), "[features]\nhooks = true\n")


if __name__ == "__main__":
    unittest.main()
