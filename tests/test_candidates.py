import base64
import hashlib
import io
import json
from pathlib import Path
import sys
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import candidates


class CandidateTests(unittest.TestCase):
    def test_aoe_requires_the_pinned_official_asset_relation_not_install_script_metadata(self):
        pkg = "agent-of-empires-bin"
        component = {"lock_source": f"aur:{pkg}", "package": {"name": pkg}}
        target = {"version": "1.28.0-1", "ref": "a" * 40}
        url = "https://github.com/agent-of-empires/agent-of-empires/releases/download/v1.28.0/aoe-linux-amd64.tar.gz"
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            metadata = checkout / ".SRCINFO"
            with patch.object(candidates, "_checkout_aur", return_value=checkout):
                for source, pin, expected in ((url, "b" * 64, True),
                                              (url.replace("v1.28.0", "v1.27.0"), "b" * 64, False),
                                              (url, "SKIP", False)):
                    with self.subTest(source=source, pinned=expected):
                        metadata.write_text(f"pkgname = {pkg}\npkgver = 1.28.0\npkgrel = 1\n"
                                            f"source_x86_64 = aoe.tar.gz::{source}\nsha256sums_x86_64 = {pin}\n")
                        if expected:
                            self.assertEqual(candidates.resolve_aur(component, checkout, target)["ref"], target["ref"])
                        else:
                            with self.assertRaisesRegex(candidates.CandidateError, "matching official release asset"):
                                candidates.resolve_aur(component, checkout, target)

    def test_glab_resolves_through_the_official_arch_path(self):
        catalog = json.loads((Path(__file__).resolve().parents[1] / "references/catalog.json").read_text())
        candidates.validate_catalog(catalog)
        component = {**catalog["components"]["glab"], "id": "glab"}
        meta = {"pkgver": "1.2", "pkgrel": "3", "filename": "glab-1.2-3-x86_64.pkg.tar.zst"}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(candidates, "_json", return_value=meta) as query, \
                patch.object(candidates, "_verify_arch_package", return_value={"version": "1.2-3"}) as verify:
            self.assertEqual(candidates.resolve(component, Path(directory)), {"version": "1.2-3"})
        query.assert_called_once_with("https://archlinux.org/packages/extra/x86_64/glab/json/")
        self.assertEqual(verify.call_args.args[2:4], (meta["filename"], "1.2-3"))

    def test_fresh_trellis_and_old_beta_lock_keep_the_supported_prerelease_channel(self):
        catalog = json.loads((Path(__file__).resolve().parents[1] / 'references/catalog.json').read_text())
        component = catalog['components']['trellis-cli']
        raw = b'fixed trellis candidate'
        queried = []
        def metadata(url):
            queried.append(url)
            selector = url.rsplit('/', 1)[1]
            version = '0.7.1' if selector == 'latest' else '0.7.2-beta.19' if selector == '0.7.2-beta.19' else '0.7.2-beta.20'
            return {'name': '@pennixrv/trellis', 'version': version, 'dist': {
                'tarball': 'https://registry.npmjs.org/fixed.tgz',
                'integrity': 'sha512-' + base64.b64encode(hashlib.sha512(raw).digest()).decode()}}
        with tempfile.TemporaryDirectory() as directory, patch.object(candidates, '_json', side_effect=metadata), \
                patch.object(candidates.owned_files, 'download', side_effect=lambda url, path: path.write_bytes(raw)):
            fresh = candidates.resolve_npm(component, Path(directory))
            old = candidates.resolve_npm(component, Path(directory), {'source': component['lock_source'], 'version': '0.7.2-beta.19'})
        self.assertEqual(fresh['version'], '0.7.2-beta.20')
        self.assertEqual(old['version'], '0.7.2-beta.19')
        self.assertTrue(queried[0].endswith('/beta'))
        self.assertEqual(component['package']['tag'], catalog['components']['trellis-paseo-adapter']['package']['tag'])

    def test_base_vcs_sources_are_pinned_before_the_reviewed_recipe_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.SRCINFO').write_text('source = ohmyzsh::git+https://example.test/zsh.git#branch=master\nsource_x86_64 = https://example.test/fixed.tar.gz\n')
            result = subprocess.CompletedProcess([], 0, 'a'*40 + '\trefs/heads/master\n', '')
            with patch.object(candidates, '_run', return_value=result) as run:
                frozen = candidates.freeze_aur_sources(root)
            self.assertEqual(frozen['source'], ['ohmyzsh::git+https://example.test/zsh.git#commit=' + 'a'*40])
            self.assertEqual(frozen['source_x86_64'], ['https://example.test/fixed.tar.gz'])
            self.assertEqual(run.call_args.args[0], ['git', 'ls-remote', 'https://example.test/zsh.git', 'refs/heads/master', 'refs/heads/master^{}'])
            (root / '.SRCINFO').write_text('source = hg+https://example.test/source\n')
            with self.assertRaises(candidates.CandidateError):
                candidates.freeze_aur_sources(root)

    def test_architecture_independent_candidate_and_locked_recovery_use_any(self):
        component = {"lock_source": "arch:extra/example-data", "package": {"name": "example-data", "architecture": "any"}}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(candidates, "_json", return_value={"pkgver": "1.0", "pkgrel": "2", "filename": "example-data-1.0-2-any.pkg.tar.zst"}) as query, \
             patch.object(candidates, "_verify_arch_package", return_value={}) as verify:
            candidates.resolve_arch(component, Path(directory))
            self.assertEqual(query.call_args.args[0], "https://archlinux.org/packages/extra/any/example-data/json/")
            target = {"version": "2:1.0-2", "sha256": "a" * 64}
            candidates.resolve_arch(component, Path(directory), target)
            self.assertEqual(verify.call_args.args[2], "example-data-2:1.0-2-any.pkg.tar.zst")
            self.assertEqual(verify.call_args.args[3], "2:1.0-2")
            self.assertIn("/example-data/example-data-2:1.0-2-any.pkg.tar.zst", verify.call_args.args[4])
            self.assertEqual(candidates._filename("example-data-2:1.0-2-any.pkg.tar.zst", arch_package=True),
                             "example-data-2:1.0-2-any.pkg.tar.zst")
            with self.assertRaises(candidates.CandidateError):
                candidates._filename("../example-data-2:1.0-2-any.pkg.tar.zst", arch_package=True)

    def test_arch_dependency_exit_127_and_native_resolution_preview(self):
        component = {"lock_source": "arch:extra/example", "package": {"name": "example"}}
        with tempfile.TemporaryDirectory() as directory:
            def download(url, path):
                path.write_bytes(b"signed package")
            def run(command, **kwargs):
                if command[0] == "pacman-key":
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[1] == "-T":
                    return subprocess.CompletedProcess(command, 127, "missing-lib\n", "")
                self.assertEqual(command[:5], ["pacman", "-U", "--print", "--print-format", "%n %v %l"])
                return subprocess.CompletedProcess(command, 0, "missing-lib 1-1 https://mirror.test/lib.pkg\nexample 2-1 /tmp/example.pkg\n", "")
            with patch.object(candidates.owned_files, "download", side_effect=download), \
                 patch.object(candidates, "_arch_pkginfo", return_value=({"pkgname": "example", "pkgver": "2-1"}, ["missing-lib"], [])), \
                 patch.object(candidates, "_run", side_effect=run):
                with self.assertRaisesRegex(candidates.CandidateError, "uninstalled dependencies"):
                    candidates._verify_arch_package(component, Path(directory), "example.pkg", "2-1", "https://mirror.test/example.pkg", None)
                component["package"]["resolve_dependencies"] = True
                value = candidates._verify_arch_package(component, Path(directory), "example.pkg", "2-1", "https://mirror.test/example.pkg", None)
                self.assertIn("missing-lib 1-1", value["impact"])

    def test_collection_catalog_pin_is_used_without_resolving_mutable_head(self):
        commit = "b" * 40
        component = {"lock_source": "git:example/skills:collection.json", "collection_contract": {
            "directory": "pennix-skills", "source": {
                "repo": "example/skills", "ref": commit, "manifest": "collection.json"}}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "source.tar.gz"
            archive.write_bytes(b"fixed archive")
            checkout = root / "checkout"
            checkout.mkdir()
            (checkout / "collection.json").write_text(json.dumps({"schema": 1, "name": "pennix-skills"}))
            with patch.object(candidates, "_git_head", side_effect=AssertionError("mutable head queried")), \
                 patch.object(candidates, "_download_archive", return_value=(archive, "c" * 64)) as download, \
                 patch.object(candidates.owned_files, "extract", return_value=checkout):
                result = candidates.resolve_collection(component, root)
            self.assertEqual(commit, result["ref"])
            self.assertEqual(commit, download.call_args.args[1])

    @staticmethod
    def _archive_bytes(entries):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as archive:
            for name, value in entries:
                member = tarfile.TarInfo(name)
                member.size = len(value)
                archive.addfile(member, io.BytesIO(value))
        return output.getvalue()

    def test_beta_tag_resolves_context_mode_pennix_8_and_lock_digest(self):
        raw = b"context-mode pennix beta package"
        metadata = {"name": "@pennixrv/context-mode", "version": "1.0.169-pennix.8", "dist": {
            "tarball": "https://registry.test/context-mode.tgz",
            "integrity": "sha512-" + base64.b64encode(hashlib.sha512(raw).digest()).decode(),
        }}
        component = {"lock_source": "npm:@pennixrv/context-mode:beta", "package": {
            "name": "@pennixrv/context-mode", "registry": "https://registry.test/", "tag": "beta"}}
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(candidates, "_json", return_value=metadata) as query, \
                 patch.object(candidates.owned_files, "download", side_effect=lambda url, path: path.write_bytes(raw)):
                value = candidates.resolve_npm(component, Path(directory))
                locked = {"version": value["version"], "sha256": value["sha256"]}
                candidates.resolve_npm(component, Path(directory), locked)

        self.assertEqual(query.call_args_list[0].args[0], "https://registry.test/%40pennixrv%2Fcontext-mode/beta")
        self.assertEqual(value["version"], "1.0.169-pennix.8")
        self.assertEqual(value["source"], "npm:@pennixrv/context-mode:beta")
        self.assertEqual(value["sha256"], hashlib.sha256(raw).hexdigest())

    def test_npm_candidate_is_staged_and_both_registry_integrities_are_checked(self):
        raw = b"verified npm tarball"
        metadata = {"name": "example", "version": "2.0.0", "dist": {
            "tarball": "https://registry.test/example.tgz",
            "integrity": "sha512-" + base64.b64encode(hashlib.sha512(raw).digest()).decode(),
        }}
        component = {"lock_source": "npm:example:latest", "package": {
            "name": "example", "registry": "https://registry.test/", "tag": "latest"}}
        with tempfile.TemporaryDirectory() as directory:
            def fetch(url, path):
                self.assertEqual(url, "https://registry.test/example.tgz")
                path.write_bytes(raw)
            with patch.object(candidates, "_json", return_value=metadata) as query, \
                 patch.object(candidates.owned_files, "download", side_effect=fetch):
                value = candidates.resolve_npm(component, Path(directory))
                locked = {"version": "2.0.0", "sha256": value["sha256"]}
                candidates.resolve_npm(component, Path(directory), locked)
            self.assertEqual(query.call_args_list[0].args[0], "https://registry.test/example/latest")
            self.assertEqual(Path(value["path"]).read_bytes(), raw)
            self.assertEqual(value["sha256"], hashlib.sha256(raw).hexdigest())

    def test_locked_npm_candidate_rejects_digest_or_version_drift(self):
        raw = b"different tarball"
        metadata = {"name": "example", "version": "2.0.0", "dist": {
            "tarball": "https://registry.test/example.tgz",
            "integrity": "sha512-" + base64.b64encode(hashlib.sha512(raw).digest()).decode(),
        }}
        component = {"lock_source": "npm:example:latest", "package": {
            "name": "example", "registry": "https://registry.test/", "tag": "latest"}}
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(candidates, "_json", return_value=metadata), \
                 patch.object(candidates.owned_files, "download", side_effect=lambda url, path: path.write_bytes(raw)):
                with self.assertRaises(candidates.CandidateError):
                    candidates.resolve_npm(component, Path(directory), {"version": "2.0.0", "sha256": "0" * 64})
                with self.assertRaises(candidates.CandidateError):
                    candidates.resolve_npm(component, Path(directory), {"version": "1.0.0"})

    def test_exact_npm_prerelease_uses_registry_integrity_without_changing_default_tag(self):
        raw = b"verified prerelease"
        version = "0.7.1-beta.0"
        metadata = {"name": "@pennixrv/trellis", "version": version, "dist": {
            "tarball": "https://registry.test/package.tgz",
            "integrity": "sha512-" + base64.b64encode(hashlib.sha512(raw).digest()).decode(),
        }}
        component = {"lock_source": "npm:@pennixrv/trellis:latest", "package": {
            "name": "@pennixrv/trellis", "registry": "https://registry.test/", "tag": "latest"}}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(candidates, "_json", return_value=metadata) as query, \
             patch.object(candidates.owned_files, "download", side_effect=lambda url, path: path.write_bytes(raw)):
            value = candidates.resolve_npm(component, Path(directory), {"version": version})
            self.assertEqual(query.call_args.args[0], "https://registry.test/%40pennixrv%2Ftrellis/" + version)
            self.assertEqual(candidates.lock_entry(value), {
                "source": component["lock_source"], "version": version,
                "sha256": hashlib.sha256(raw).hexdigest(),
            })
            metadata["dist"]["integrity"] = "sha512-" + base64.b64encode(b"wrong").decode()
            with self.assertRaisesRegex(candidates.CandidateError, "integrity mismatch"):
                candidates.resolve_npm(component, Path(directory), {"version": version})
        self.assertEqual(component["package"]["tag"], "latest")

    def test_archive_digest_uses_the_same_lock_identity_as_file_digest(self):
        digest = "a" * 64
        candidate = {"source": "git:example/repo:runtime", "ref": "b" * 40, "sha256": digest}
        locked = candidates.lock_entry(candidate)
        self.assertEqual(locked["sha256"], digest)
        self.assertEqual(candidates._check_target(candidate, locked), candidate)

    def test_archive_json_accepts_standard_npm_root_and_prefixed_root(self):
        payload = json.dumps({"name": "example", "version": "2.0.0"}).encode()
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "package.tgz"
            archive.write_bytes(self._archive_bytes([("package/package.json", payload)]))
            self.assertEqual(candidates._archive_json(archive, "package/package.json")["version"], "2.0.0")

            archive.write_bytes(self._archive_bytes([("release/package/package.json", payload)]))
            self.assertEqual(candidates._archive_json(archive, "package/package.json")["name"], "example")

    def test_archive_json_rejects_duplicate_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            duplicate = self._archive_bytes([
                ("package/package.json", json.dumps({"name": "example", "version": "2.0.0"}).encode()),
                ("package/package.json", json.dumps({"name": "example", "version": "2.0.0"}).encode()),
            ])
            archive = Path(directory) / "duplicate.tgz"
            archive.write_bytes(duplicate)
            with self.assertRaises(candidates.CandidateError):
                candidates._archive_json(archive, "package/package.json")


if __name__ == "__main__":
    unittest.main()
