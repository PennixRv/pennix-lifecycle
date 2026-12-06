"""Offline npm closure, public SDK and platform preparation measurements."""
import base64
from contextlib import ExitStack
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import candidates
import paseo_service


def archive(files):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as output:
        for name, content in sorted(files.items()):
            data = content.encode()
            info = tarfile.TarInfo("package/" + name)
            info.size, info.mode, info.mtime = len(data), 0o755 if name.endswith("cli.js") else 0o644, 0
            output.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue(), mtime=0)


class PreparationStages(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pennix-stages-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        npm = shutil.which("npm")
        if npm is None or shutil.which("node") is None:
            self.skipTest("offline npm/SDK fixture requires npm and node")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        wrapper = self.bin / "npm"
        wrapper.write_text(f"#!/bin/sh\nexec {npm} \"$@\" --offline --update-notifier=false --fund=false\n")
        wrapper.chmod(0o700)
        environment = patch.dict(os.environ, {"HOME": str(self.root),
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"]})
        environment.start()
        self.addCleanup(environment.stop)
        client = "node_modules/@getpaseo/client/"
        server = "node_modules/@getpaseo/server/"
        self.paseo = archive({
            "package.json": json.dumps({"name": "@getpaseo/cli", "version": "1.0.0", "type": "module",
                "bin": {"paseo": "cli.js"},
                "dependencies": {"@getpaseo/client": "1.0.0", "@getpaseo/server": "1.0.0"},
                "bundledDependencies": ["@getpaseo/client", "@getpaseo/server"]}),
            "cli.js": "#!/usr/bin/env node\n",
            client + "package.json": json.dumps({"name": "@getpaseo/client", "version": "1.0.0",
                "type": "module", "exports": {"./node": "./node.js"}}),
            client + "node.js": "export function createHostClient() { return {"
                "connect(){},close(){},getLastServerInfoMessage(){},"
                "getAgentSkillsStatus(){},saveAgentSkillsSelection(){}}; }",
            server + "package.json": json.dumps({"name": "@getpaseo/server", "version": "1.0.0",
                "type": "module", "exports": {"./daemon-control": "./control.js"}}),
            server + "control.js": "\n".join("export function " + name + "() {}" for name in (
                "readDaemonInstance", "waitForDaemonReady", "readLocalCredentialForTarget",
                "isSameDaemonInstance", "stopDaemonInstance")),
            server + "dist/server/skills/paseo/SKILL.md": "# Offline fixture\n"})
        self.path = self.root / "paseo.tgz"
        self.path.write_bytes(self.paseo)
        self.candidate = {"version": "1.0.0", "path": str(self.path),
                          "sha256": hashlib.sha256(self.paseo).hexdigest()}
        platform_name = "@pennixrv/codegraph-linux-x64"
        self.artifacts = {
            "@pennixrv/codegraph": archive({"package.json": json.dumps({
                "name": "@pennixrv/codegraph", "version": "1.0.0",
                "optionalDependencies": {platform_name: "1.0.0"}})}),
            platform_name: archive({"package.json": json.dumps({
                "name": platform_name, "version": "1.0.0", "os": ["linux"], "cpu": ["x64"]})})}

    def measure(self):
        times = {}
        run, resolve = subprocess.run, candidates.resolve_npm

        def timed_run(command, **kwargs):
            stage = "sdk" if "paseo-skills.mjs" in command[1] else "closure"
            started = time.monotonic()
            try:
                return run(command, **kwargs)
            finally:
                times[stage] = time.monotonic() - started

        def metadata(url):
            name = candidates.urllib.parse.unquote(candidates.urllib.parse.urlsplit(url).path[1:].rsplit("/", 1)[0])
            return {"name": name, "version": "1.0.0", "dist": {
                "tarball": "https://registry.npmjs.org/" + name,
                "integrity": "sha512-" + base64.b64encode(
                    hashlib.sha512(self.artifacts[name]).digest()).decode()}}

        def download(url, destination):
            name = url.removeprefix("https://registry.npmjs.org/")
            Path(destination).write_bytes(self.artifacts[name])

        def timed_resolve(component, *args):
            started = time.monotonic()
            try:
                return resolve(component, *args)
            finally:
                name = component["package"]["name"]
                times["platform" if name.endswith("linux-x64") else "main"] = time.monotonic() - started

        with ExitStack() as stack:
            stack.enter_context(patch.object(paseo_service.subprocess, "run", side_effect=timed_run))
            paseo_service.preflight_candidate(self.candidate)
            stack.enter_context(patch.object(candidates, "_json", side_effect=metadata))
            stack.enter_context(patch.object(candidates.owned_files, "download", side_effect=download))
            stack.enter_context(patch.object(candidates, "resolve_npm", side_effect=timed_resolve))
            workspace = self.root / "codegraph"
            workspace.mkdir()
            result = candidates.resolve_codegraph({"lock_source": "npm:@pennixrv/codegraph:latest",
                "package": {"name": "@pennixrv/codegraph"}}, workspace)
        return {"seconds": times, "paseo_sha256": self.candidate["sha256"],
                "platform_pair_sha256": result["sha256"]}

    def test_offline_closure_and_native_sdk_keep_the_fixed_artifact(self):
        measured = self.measure()
        self.assertEqual(set(measured["seconds"]), {"closure", "sdk", "main", "platform"})
        self.assertTrue(all(seconds > 0 for seconds in measured["seconds"].values()))
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), measured["paseo_sha256"])
        self.assertFalse((self.root / ".local").exists())


if __name__ == "__main__":
    unittest.main()
