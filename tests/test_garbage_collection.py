import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import hook_integrations
import pennix
import scratch
import system_gc
import workflow_gc


class GarbageCollectionTest(unittest.TestCase):
    def setUp(self):
        workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(workspace)
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.home / "cache"),
                                                  "XDG_STATE_HOME": str(self.home / "state"),
                                                  "CODEX_THREAD_ID": "current-session"}))

    def test_same_user_links_preserved_without_deleting_any_payload(self):
        key, directory = scratch.make(None)
        path = Path(directory)
        keep = self.home / "my-report"
        keep.write_text("keep")
        (path / "temp").write_text("could remove")
        os.link(keep, path / "hardlink")
        with self.assertRaisesRegex(scratch.ScratchError, "链接"):
            scratch.finish(key)
        self.assertEqual(keep.read_text(), "keep")
        self.assertTrue((path / "temp").exists())
        (path / "hardlink").unlink()
        (path / "symlink").symlink_to(keep)
        with self.assertRaisesRegex(scratch.ScratchError, "链接"):
            scratch.finish(key)
        (path / "symlink").unlink()
        self.assertEqual(scratch.finish(key), "removed")
        self.assertEqual(scratch.finish(key), "absent")

    def test_lease_and_read_only_hook(self):
        key, directory = scratch.make(None)
        with scratch.lease(scratch.location(key), exclusive=False):
            with self.assertRaisesRegex(scratch.ScratchError, "仍有使用者"):
                scratch.finish(key)
        event = {"session_id": "current-session", "hook_event_name": "Stop"}
        self.assertTrue(scratch.hook(event).get("systemMessage"))
        self.assertEqual(scratch.hook({**event, "session_id": "other"}), {})
        self.assertTrue(Path(directory).is_dir())
        self.assertEqual(scratch.finish(key), "removed")

    def test_real_run_retains_failure_and_removes_success(self):
        self.assertEqual(scratch.main(["run", "--", "/bin/sh", "-c", 'touch "$PENNIX_SCRATCH/test"']), 0)
        self.assertEqual(list(scratch.entries()), [])
        self.assertEqual(scratch.main(["run", "--", "/bin/sh", "-c", 'touch "$PENNIX_SCRATCH/test"; exit 9']), 9)
        entry, = scratch.entries()
        self.assertEqual(entry["state"], "open")
        self.assertTrue((scratch.location(entry["id"]) / "files/test").exists())

    def test_terminal_relocation_does_not_match_other_projects_or_no_go(self):
        tasks = self.home / "project" / ".trellis/tasks"
        initial = tasks / "in_progress/same-task"
        initial.mkdir(parents=True)
        data = {"id": "demo", "status": "in_progress"}
        (initial / "task.json").write_text(json.dumps(data))
        (initial / "task.json").chmod(0o600)
        key, directory = scratch.make(scratch.task_identity(initial, completed=False))
        (Path(directory) / "temp").touch()
        with self.assertRaises(scratch.ScratchError):
            scratch.finish(key)
        final = tasks / "completed/2026-12/same-task"
        final.parent.mkdir(parents=True)
        initial.rename(final)
        data.update(status="completed", meta={"task_workflow": {"closeout_disposition": "no_go"}})
        (final / "task.json").write_text(json.dumps(data))
        with self.assertRaisesRegex(scratch.ScratchError, "没有成功交付"):
            scratch.completed(final)
        data["meta"]["task_workflow"]["closeout_disposition"] = "delivery_ready"
        (final / "task.json").write_text(json.dumps(data))
        other = self.home / "other" / ".trellis/tasks/completed/2026-12/same-task"
        other.mkdir(parents=True)
        (other / "task.json").write_text(json.dumps(data))
        (other / "task.json").chmod(0o600)
        self.assertEqual(scratch.completed(other), {})
        self.assertEqual(scratch.completed(final), {key: "removed"})

    def test_cache_cli_keeps_frozen_and_unknown_objects(self):
        cache = self.home / "cache/pennix-lifecycle"
        (cache / "model-catalog-candidates").mkdir(parents=True)
        evidence = cache / "unknown"
        evidence.write_text("keep")
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(pennix.main(["cache", "clean", "--yes", "--json"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["would_remove"], [])
        self.assertIn("冻结", result["retained"]["model-catalog-candidates"])
        self.assertEqual(evidence.read_text(), "keep")
        self.assertEqual(workflow_gc.collect()["mode"], "read-only")

    def test_hook_projection_preserves_other_stop_handler(self):
        home = self.home / "codex"
        home.mkdir()
        (home / "config.toml").write_text("[features]\nhooks = true\n")
        foreign = {"hooks": [{"type": "command", "command": "/usr/bin/true"}]}
        initial = {"hooks": {"Stop": [foreign]}}
        (home / "hooks.json").write_text(json.dumps(initial))
        review = hook_integrations.configure(home, "scratch", "reminder", None)
        self.assertEqual(json.loads((home / "hooks.json").read_text()), initial)
        hook_integrations.configure(home, "scratch", "reminder", review["confirm"])
        self.assertEqual(json.loads((home / "hooks.json").read_text())["hooks"]["Stop"][0], foreign)
        off = hook_integrations.configure(home, "scratch", "off", None)
        hook_integrations.configure(home, "scratch", "off", off["confirm"])
        self.assertEqual(json.loads((home / "hooks.json").read_text()), initial)

    def test_external_cache_path_not_used_for_writes(self):
        with patch.object(system_gc, "probe", return_value={"state": "observed", "result": str(self.home / "docs")}):
            with self.assertRaises(system_gc.CleanupError):
                system_gc.apply_user("go")

    def test_pacman_confirmation_is_bound_to_the_current_candidates(self):
        cache = self.home / "pkg"
        cache.mkdir()
        candidate = cache / "demo-1-1-x86_64.pkg.tar.zst.part"
        complete = cache / "demo-1-1-x86_64.pkg.tar.zst"
        candidate.write_text("partial")
        complete.write_text("complete")
        reviewed = {candidate.name: system_gc.pacman_identity(candidate.lstat())}
        candidate.write_text("changed")
        observed = {candidate.name: system_gc.pacman_identity(candidate.lstat())}
        with (patch.object(system_gc, "CACHE", cache),
              patch.object(system_gc, "pacman_plan", return_value=observed),
              patch.object(system_gc, "pacman_lock", side_effect=nullcontext),
              patch.object(os, "geteuid", return_value=0),
              patch.object(Path, "read_text", return_value="ID=arch")):
            with self.assertRaisesRegex(system_gc.CleanupError, "候选已改变"):
                system_gc.pacman_main([system_gc.pacman_review(reviewed)])
            self.assertTrue(candidate.exists())
            self.assertEqual(system_gc.pacman_main([system_gc.pacman_review(observed)])["state"], "executed")
        self.assertFalse(candidate.exists())
        self.assertEqual(complete.read_text(), "complete")


if __name__ == "__main__":
    unittest.main()
