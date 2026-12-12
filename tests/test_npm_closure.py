"""The same approved npm tree must survive resolution, install and recovery."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import component_lock
import npm_closure
import owned_files


class NpmClosureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scope = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        self.scope.start()
        self.addCleanup(self.scope.stop)
        self.component = {"package": {"name": "example"}}
        self.integrity = "sha512-" + "A" * 86 + "=="
        self.registry = "https://registry.npmjs.org/"
        package = {"version": "1.2.3", "resolved": self.registry + "example/-/example-1.2.3.tgz",
                   "integrity": self.integrity}
        self.lock = {"lockfileVersion": 3, "packages": {
            "": {"dependencies": {"example": "1.2.3"}}, "node_modules/example": package,
            "node_modules/dependency": {**package, "resolved": self.registry + "dependency/-/dependency-1.2.3.tgz"},
        }}

    def resolve(self, dirname, expected=None):
        def output(_args, _registry, *, cwd):
            (cwd / "package-lock.json").write_text(json.dumps(self.lock))
        with patch.object(npm_closure, "_npm", side_effect=output):
            return npm_closure.resolve(self.component, "1.2.3", self.integrity, self.root / dirname, expected)

    def test_drift_needs_review_and_recorded_lock_recovery_does_not_resolve(self):
        approved = self.resolve("plan")
        digest = approved["npm_closure"]
        self.assertFalse((self.root / "state").exists())
        self.lock["packages"]["node_modules/dependency"]["version"] = "1.3.0"
        with self.assertRaisesRegex(npm_closure.ClosureError, "漂移"):
            self.resolve("confirm", digest)
        path = npm_closure._path(digest) / "lock.json"
        owned_files.replace(path, approved["npm_lock"], None)
        with patch.object(npm_closure, "_npm", side_effect=AssertionError("no new resolution")):
            self.assertEqual(npm_closure.resolve(self.component, "1.2.3", self.integrity,
                                                 self.root / "recover", digest), approved)
        self.assertEqual(npm_closure.persisted(self.component, {
            "version": "1.2.3", "npm_closure": digest}), approved)
        owned_files.replace(path, owned_files.json_bytes(self.lock), approved["npm_lock"])
        with self.assertRaisesRegex(npm_closure.ClosureError, "已改变"):
            npm_closure.persisted(self.component, {"version": "1.2.3", "npm_closure": digest})

    def test_installed_tree_requires_the_exact_platform_set_and_owner_link(self):
        approved = self.resolve("plan")
        tree = npm_closure._path(approved["npm_closure"]) / "tree"
        installed = {path: value for path, value in self.lock["packages"].items() if path}
        for path, value in installed.items():
            package = tree / path
            package.mkdir(parents=True)
            (package / "package.json").write_text(json.dumps({"version": value["version"]}))
        (tree / "node_modules/.package-lock.json").write_text(json.dumps({"packages": installed}))
        entry = self.root / "global-package"
        entry.symlink_to(tree / "node_modules/example")
        self.assertEqual(npm_closure.verify_link(entry, approved), tree / "node_modules/example")
        (tree / "node_modules/unreviewed").mkdir()
        with self.assertRaisesRegex(npm_closure.ClosureError, "实装 npm 包集合不同"):
            npm_closure.verify_link(entry, approved)
        entry.unlink()
        entry.symlink_to(tree / "node_modules/dependency")
        with self.assertRaisesRegex(npm_closure.ClosureError, "未指向"):
            npm_closure.verify_link(entry, approved)

    def test_frozen_closure_requires_integrities_and_registered_registry(self):
        self.lock["packages"]["node_modules/dependency"]["resolved"] = "https://example.com/untrusted.tgz"
        with self.assertRaisesRegex(npm_closure.ClosureError, "不在登记 Registry"):
            self.resolve("host")
        source = "npm:example:latest"
        empty = {"schema": 1, "components": {}}
        target = {"source": source, "version": "1.2.3", "sha256": "a" * 64, "npm_closure": "b" * 64}
        self.assertEqual(component_lock.set_entry(empty, "example", target, {"example": source})["components"]["example"], target)
        with self.assertRaises(component_lock.LockError):
            component_lock.set_entry(empty, "example", {**target, "npm_closure": "unknown"}, {"example": source})
