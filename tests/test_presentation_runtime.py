"""Offline state/ABI/font-boundary and legacy-consumer regression tests."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import presentation_runtime as runtime
import pennix


class PresentationRuntimeTests(unittest.TestCase):
    def test_font_selection_keeps_static_weights_not_duplicate_formats_or_variable(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as bundle:
            for name in ("ttf/MiSans-Regular.ttf", "ttf/MiSans-Bold.ttf", "otf/MiSans-Regular.otf",
                         "MiSans VF.ttf", "variable/JetBrainsMono[wght].ttf",
                         "__MACOSX/ttf/._MiSans-Regular.ttf", "web/MiSans.woff2"):
                bundle.writestr(name, name.encode())
        with zipfile.ZipFile(io.BytesIO(data.getvalue())) as bundle:
            self.assertEqual(set(runtime.font_files(bundle)), {"MiSans-Regular.ttf", "MiSans-Bold.ttf"})

    def test_old_collection_not_applicable_and_missing_or_foreign_runtime_has_no_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(runtime.files, "shared_root", return_value=root / "state"):
                self.assertEqual(runtime.inspect(root)["state"], "not_applicable")
                skill = root / "pennix-pptx"
                skill.mkdir()
                descriptor = {"contract_version": 1, "bundle_id": "test-pptx",
                              "engine_version": "7.4.0", "python_abi": "foreign-abi"}
                (skill / "backend.json").write_text(json.dumps(descriptor))
                self.assertEqual(runtime.inspect(root)["state"], "missing")
                (root / "state/presentation-runtimes/test-pptx").mkdir(parents=True)
                status = runtime.inspect(root)
                self.assertEqual(status["state"], "incompatible")
                self.assertNotIn("paths", status)
                (root / "state/presentation-runtimes/test-pptx").rmdir()
                with self.assertRaisesRegex(runtime.Error, "ABI"):
                    runtime.prepare({"presentation_runtime": {"bundle_id": "test-pptx"}}, root)
                descriptor["contract_version"] = 2
                (skill / "backend.json").write_text(json.dumps(descriptor))
                status = runtime.inspect(root)
                self.assertEqual(status["state"], "incompatible")
                self.assertNotIn("paths", status)
                with self.assertRaisesRegex(runtime.Error, "不受支持"):
                    runtime.prepare({}, root)

    def test_markitdown_protection_new_and_legacy_consumers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = SimpleNamespace(codex_home=root / "codex")
            catalog = {"components": {"pennix-skills": {}}}
            with patch.object(pennix.skill_collections, "_available_path", return_value=root):
                self.assertFalse(pennix._markitdown_in_use(args, catalog))
                for name in ("pennix-pptx", "pptx"):
                    path = root / name
                    path.mkdir()
                    (path / "SKILL.md").write_text("Uses managed MarkItDown")
                    self.assertTrue(pennix._markitdown_in_use(args, catalog))
                    (path / "SKILL.md").unlink()
                    path.rmdir()

    def test_sandbox_has_offline_boundary_and_explicit_font_config(self):
        command = runtime.sandbox(Path("/runtime"), Path("/selected"), ["/usr/bin/fc-match", "MiSans"])
        self.assertIn("--unshare-net", command)
        self.assertIn("--clearenv", command)
        self.assertIn("/runtime/fonts.conf", command)
        self.assertNotIn(str(Path.home()), command)


if __name__ == "__main__":
    unittest.main()
