"""Real S03 private owner + Lifecycle MCP owner, only in disposable homes."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import apply_journal
import config_model
import connection_owners as owners
import native_integrations as native
import owned_files
import pennix


ROOT = Path(__file__).resolve().parents[1]
PRODUCER = Path(os.environ.get("PENNIX_TEST_SIYUAN_OWNER",
    str(ROOT.parent / "pennix-skills/skills/pennix-siyuan-knowledge/scripts/connection.py")))
TOKEN = "SYNTHETIC_PRIVATE_PAIR_TOKEN"

# The wrapper injects process faults into the actual producer, not protocol replies.
PRODUCER_WRAPPER = r'''
import importlib.util, json, os, signal, sys, time
from pathlib import Path
spec = importlib.util.spec_from_file_location("fixture_siyuan_owner", Path(__file__).with_name("connection_owner.py"))
owner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(owner)
replace = owner.replace_private
def write(path, content, expected):
    replace(path, content, expected)
    label = "private:" + path.name
    if path == owner.operation_path() and content is not None:
        value = json.loads(content)
        label = "private:" + value["state"]
        if value.get("direction") == "restore":
            label += ":restore"
    if os.environ.get("PAIR_CRASH") == label:
        assert int(os.environ["FIXTURE_CONTROLLER_PID"]) == os.getppid()
        os.kill(os.getppid(), signal.SIGKILL)
        os._exit(91)
owner.replace_private = write
action = sys.argv[2]
timeout = os.environ.get("PAIR_PRIVATE_TIMEOUT")
marker = Path(os.environ["HOME"]) / "timeout-used"
if timeout and action in {"configure", "unconfigure", "complete", "restore"} and not marker.exists():
    marker.touch()
    if timeout == "before":
        time.sleep(10)
    result = owner.main()
    sys.stdout.flush()
    time.sleep(10)
    raise SystemExit(result)
raise SystemExit(owner.main())
'''

WORKER = r'''
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import apply_journal, config_model, connection_owners as owners, native_integrations as native, owned_files, pennix
os.environ["FIXTURE_CONTROLLER_PID"] = str(os.getpid())
original = owned_files.replace
fault = os.environ.get("PAIR_CRASH")
def replace(path, content, before, **kw):
    label = None
    if path == Path(os.environ["CODEX_HOME"]) / "config.toml":
        label = "mcp:config"
    elif path == native._receipt_path("siyuan"):
        label = "mcp:receipt"
    if label and fault == label + ":before":
        os._exit(91)
    original(path, content, before, **kw)
    if label and fault == label + ":after":
        os._exit(91)
    if path == native.siyuan.path() and content:
        label = "mcp:" + json.loads(content)["state"]
    elif path == apply_journal.path() and content:
        value = json.loads(content)
        pair = (value["steps"][0].get("observed") or {}).get("siyuan_pair")
        label = "journal:" + pair["phase"] if pair else None
    if label and fault == label:
        os._exit(91)
owned_files.replace = replace
run = owners.subprocess.run
def subprocess_run(command, **kw):
    if os.environ.get("PAIR_PRIVATE_TIMEOUT") and "lifecycle" in command and command[-2] != "inspect":
        kw["timeout"] = 0.3
    return run(command, **kw)
owners.subprocess.run = subprocess_run
kconf, _ = config_model.load()
spec = json.loads(pennix.CATALOG.read_text())["configuration_targets"]["siyuan"]
active = apply_journal.read()
step = active["steps"][0]
if len(sys.argv) > 2:
    import secret_store
    def forbidden_secret_read(*args, **kwargs):
        raise AssertionError("recovery must not reload credentials")
    secret_store.get = forbidden_secret_read
    args = pennix.parser().parse_args(["recover", "--transaction", active["transaction"],
        "--step", step["id"], "--resolve", sys.argv[2], "--json"])
    raise SystemExit(pennix.cmd_recover(args))
home = Path(os.environ["CODEX_HOME"])
secret = Path(config_model.config_value(kconf, "PENNIX_SECRETS_FILE"))
try:
    active, result = pennix._journal_mutate(active, step["id"], lambda:
        owners.apply_target("siyuan", spec, kconf, home, secret, step["action"],
            operation_id=active["transaction"] + ":" + step["id"],
            expected_inputs_digest=step["target"].get("inputs_digest")))
    print(json.dumps({"result": result}))
except owners.ConnectionError as error:
    print(str(error), file=sys.stderr)
    raise SystemExit(2)
'''


@unittest.skipUnless(PRODUCER.is_file() and PRODUCER.with_name("mcp_headers.py").is_file(),
    "real SiYuan producer required; set PENNIX_TEST_SIYUAN_OWNER to accepted connection.py")
class SiyuanPairTests(unittest.TestCase):
    @contextmanager
    def fixture(self, *, operation="configure", existing=False, seed_removal=True):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = {"HOME": directory, "CODEX_HOME": str(root / "codex"),
                   **{f"XDG_{key}_HOME": str(root / key.lower()) for key in ("CONFIG", "STATE", "DATA", "CACHE")},
                   "PYTHONDONTWRITEBYTECODE": "1"}
            with patch.dict(os.environ, env):
                self.root, self.home = root, root / "codex"
                self.helper_dir = root / ".agents/skills/pennix-skills/pennix-siyuan-knowledge/scripts"
                self.helper_dir.mkdir(parents=True)
                shutil.copy2(PRODUCER, self.helper_dir / "connection_owner.py")
                shutil.copy2(PRODUCER.with_name("mcp_headers.py"), self.helper_dir / "mcp_headers.py")
                (self.helper_dir / "connection.py").write_text(textwrap.dedent(PRODUCER_WRAPPER))
                self.config = config_model.init()
                self.kconf, _ = config_model.load()
                self.secret = root / "secrets/secrets.toml"
                self.secret.parent.mkdir(mode=0o700)
                self.secret.write_text('[siyuan]\napi_token = "' + TOKEN + '"\n')
                self.secret.chmod(0o600)
                for name, value in {
                    "PENNIX_CODEX_HOME": str(self.home), "PENNIX_SECRETS_FILE": str(self.secret),
                    "PENNIX_SIYUAN_URL": "https://new.invalid/mcp",
                    "PENNIX_SIYUAN_NOTEBOOK": "20261206000000-fixture",
                }.items():
                    self.kconf.syms[name].set_value(value)
                config_model.write(self.kconf, self.config)
                self.spec = json.loads(pennix.CATALOG.read_text())["configuration_targets"]["siyuan"]
                if existing or operation == "unconfigure" and seed_removal:
                    self.kconf.syms["PENNIX_SIYUAN_URL"].set_value("https://old.invalid/mcp")
                    owners.apply_target("siyuan", self.spec, self.kconf, self.home, self.secret,
                                        "configure", operation_id="seed")
                    self.kconf.syms["PENNIX_SIYUAN_URL"].set_value("https://new.invalid/mcp")
                    config_model.write(self.kconf, self.config)
                self.private_path = root / "config/pennix-siyuan/connection.json"
                self.private_before = owned_files.read(self.private_path, private=True)
                self.mcp_before = native.siyuan._current(native, self.home)
                payload = owners._payload("siyuan", self.spec, self.kconf, self.secret, operation)
                step = {"id": "connection:siyuan:" + operation, "component": "connection:siyuan",
                        "action": operation, "target": ({"inputs_digest": payload["desired_digest"]}
                                                       if operation == "configure" else {})}
                self.active = apply_journal.start("apply", None, apply_journal.digest(self.config), None, [step])
                self.step = self.active["steps"][0]
                self.request = {"target": "siyuan", "paired": True, "operation": operation,
                                "operation_id": self.active["transaction"] + ":" + step["id"]}
                if operation == "configure":
                    self.request["desired_digest"] = payload["desired_digest"]
                yield

    def run_worker(self, *, fault=None, resolution=None, timeout=None):
        env = dict(os.environ)
        if fault:
            env["PAIR_CRASH"] = fault
        if timeout:
            env["PAIR_PRIVATE_TIMEOUT"] = timeout
        result = subprocess.run([sys.executable, "-B", "-c", textwrap.dedent(WORKER), str(ROOT / "scripts"),
                                 *([resolution] if resolution else [])],
                                capture_output=True, text=True, env=env, timeout=20)
        self.assertNotIn(TOKEN, result.stdout + result.stderr)
        journal = apply_journal.read()
        if journal:
            self.assertNotIn(TOKEN, json.dumps(journal))
        return result

    def assert_pair(self, resolution):
        if resolution == "restored":
            self.assertEqual(owned_files.read(self.private_path, private=True), self.private_before)
            self.assertEqual(native.siyuan._current(native, self.home), self.mcp_before)
            self.assertEqual(apply_journal.read()["steps"][0]["status"], "pending")
            self.assertEqual(apply_journal.read()["steps"][0]["observed"]["effect"], "restored")
        elif self.request["operation"] == "configure":
            self.assertEqual(json.loads(self.private_path.read_text())["url"], "https://new.invalid/mcp")
            self.assertEqual(native._mcp_fields("siyuan", self.home)["url"], "https://new.invalid/mcp")
        else:
            self.assertFalse(self.private_path.exists())
            self.assertIsNone(native._read_receipt("siyuan"))
            self.assertEqual(native.siyuan._current(native, self.home)["mcp"],
                             self.mcp_before["receipt"]["baseline"] or None)

    def test_roundtrip_and_noop_use_real_paired_protocol(self):
        for operation in ("configure", "unconfigure"):
            with self.subTest(operation=operation), self.fixture(operation=operation):
                result = self.run_worker()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assert_pair("completed")
                private = owners._run(owners._command(self.spec, self.home), "inspect", self.request)
                self.assertEqual(private["transaction"]["state"], "completed")
                self.assertEqual(native.siyuan.observe(native, self.home, self.request)["state"], "completed")
                self.assertNotIn("before", native.siyuan.read())
                self.assertNotIn(TOKEN, (self.root / "config/pennix-siyuan/.pennix-lifecycle-operation.json").read_text())
                if operation == "configure":
                    apply_journal.clear()
                    self.assertEqual(owners.apply_target("siyuan", self.spec, self.kconf, self.home, self.secret,
                                                        "configure", operation_id="next-noop"), "no-op")

    def test_unconfigure_with_no_instance_is_a_real_paired_noop(self):
        with self.fixture(operation="unconfigure", seed_removal=False):
            result = self.run_worker()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["result"], "no-op")
            self.assertFalse(self.private_path.exists())
            self.assertFalse((self.home / "config.toml").exists())

    def test_policy_and_frozen_candidate_refuse_before_either_config_write(self):
        with self.fixture():
            self.home.mkdir()
            config = self.home / "config.toml"
            config.write_text('[mcp_servers.siyuan]\nenabled = false\n')
            before = config.read_bytes()
            result = self.run_worker()
            self.assertEqual(result.returncode, 2)
            self.assertEqual(config.read_bytes(), before)
            self.assertFalse(self.private_path.exists())
            self.assertFalse(native.siyuan.path().exists())
            self.assertEqual(apply_journal.read()["steps"][0]["status"], "pending")
            with self.assertRaisesRegex(owners.ConnectionError, "冻结候选"):
                owners.apply_target("siyuan", self.spec, self.kconf, self.home, self.secret, "configure",
                    operation_id=self.request["operation_id"], expected_inputs_digest="0" * 64)
            self.assertFalse(self.private_path.exists())

    def test_rejection_and_timeout_before_second_write_restore_both_and_allow_retry(self):
        for operation in ("configure", "unconfigure"):
            for error in (OSError("fixture second write rejected"),
                          subprocess.TimeoutExpired(["synthetic-mcp"], 1)):
                with self.subTest(operation=operation, error=type(error).__name__), self.fixture(
                        operation=operation, existing=True):
                    active = apply_journal.read()
                    with patch.object(native.siyuan, "write", side_effect=error):
                        with self.assertRaises(owners.ConnectionError) as failure:
                            pennix._journal_mutate(active, self.step["id"], lambda:
                                owners.apply_target("siyuan", self.spec, self.kconf, self.home, self.secret, operation,
                                    operation_id=self.request["operation_id"],
                                    expected_inputs_digest=self.request.get("desired_digest")))
                    self.assertEqual(failure.exception.effect, "restored")
                    self.assert_pair("restored")
                    result = self.run_worker()
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assert_pair("completed")
                    pair = apply_journal.read()["steps"][0]["observed"]["siyuan_pair"]
                    self.assertEqual(pair["attempt"], 1)
                    self.assertTrue(pair["request"]["operation_id"].endswith(".retry-1"))

    def test_timeout_after_second_write_reads_back_and_completes(self):
        with self.fixture(existing=True):
            write = native.siyuan.write
            def timed_out(*args, **kwargs):
                write(*args, **kwargs)
                raise subprocess.TimeoutExpired(["synthetic-mcp"], 1)
            with patch.object(native.siyuan, "write", side_effect=timed_out):
                active, result = pennix._journal_mutate(self.active, self.step["id"], lambda:
                    owners.apply_target("siyuan", self.spec, self.kconf, self.home, self.secret, "configure",
                        operation_id=self.request["operation_id"],
                        expected_inputs_digest=self.request["desired_digest"]))
            self.assertEqual(result, "changed")
            self.assert_pair("completed")
            self.assertTrue(apply_journal.complete(active))

    def test_real_private_process_timeout_before_and_after_effect(self):
        for timing in ("before", "after"):
            with self.subTest(timing=timing), self.fixture(existing=True):
                result = self.run_worker(timeout=timing)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assert_pair("restored")

    def test_crash_restart_at_every_joint_forward_checkpoint(self):
        points = [
            "journal:bound", "journal:prepared", "private:prepared", "private:writing",
            "private:connection.json", "private:.pennix-lifecycle.json", "private:pending",
            "journal:private-written", "mcp:prepared", "mcp:writing", "mcp:config:before",
            "mcp:config:after", "mcp:receipt:before", "mcp:receipt:after", "mcp:pending",
            "journal:written", "private:completed", "journal:private-completed",
            "mcp:completed", "journal:completed",
        ]
        for operation in ("configure", "unconfigure"):
            for point in points:
                with self.subTest(operation=operation, point=point), self.fixture(
                        operation=operation, existing=True):
                    result = self.run_worker(fault=point)
                    self.assertIn(result.returncode, (91, -signal.SIGKILL), result.stdout + result.stderr)
                    pair = apply_journal.read()["steps"][0]["observed"]["siyuan_pair"]
                    private = owners._run(owners._command(self.spec, self.home), "inspect", pair["request"])
                    resolution = ("completed" if private.get("transaction", {}).get("state") in {
                        "pending", "completed"} else "restored")
                    result = self.run_worker(resolution=resolution)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assert_pair(resolution)

    def test_compensation_crash_and_lost_reply_resume_same_operation(self):
        for operation in ("configure", "unconfigure"):
            for point in ("mcp:restoring", "mcp:restored", "private:writing:restore",
                          "private:restored:restore", "journal:restored"):
                with self.subTest(operation=operation, point=point), self.fixture(
                        operation=operation, existing=True):
                    self.assertEqual(self.run_worker(fault="journal:private-written").returncode, 91)
                    result = self.run_worker(fault=point, resolution="restored")
                    self.assertIn(result.returncode, (91, -signal.SIGKILL), result.stdout + result.stderr)
                    result = self.run_worker(resolution="restored")
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assert_pair("restored")

    def test_foreign_fields_survive_commit_and_compensation(self):
        for operation, resolution in (
                ("configure", "completed"), ("configure", "restored"),
                ("unconfigure", "completed"), ("unconfigure", "restored")):
            with self.subTest(operation=operation, resolution=resolution), self.fixture(
                    operation=operation, existing=True):
                self.assertEqual(self.run_worker(fault="journal:private-written").returncode, 91)
                path = self.home / "config.toml"
                path.write_text(path.read_text() + '\n[mcp_servers.siyuan.env]\nFOREIGN = "keep"\n')
                foreign_secret = "SYNTHETIC_FOREIGN_MCP_AUTH"
                path.write_text(path.read_text()
                    + f'\n[mcp_servers.siyuan.http_headers]\nAuthorization = "{foreign_secret}"\n')
                for receipt in (native._receipt_path("siyuan"),
                                self.private_path.with_name(".pennix-lifecycle.json")):
                    before = owned_files.read(receipt, private=True)
                    value = json.loads(before) if before is not None else {}
                    value["foreign"] = {"preserve": True}
                    owned_files.replace(receipt, owned_files.json_bytes(value), before)
                result = self.run_worker(resolution=resolution)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('FOREIGN = "keep"', path.read_text())
                self.assertIn(foreign_secret, path.read_text())
                self.assertNotIn(foreign_secret, result.stdout + result.stderr)
                journal = apply_journal.read()
                if journal:
                    self.assertNotIn(foreign_secret, json.dumps(journal))
                for receipt in (native._receipt_path("siyuan"),
                                self.private_path.with_name(".pennix-lifecycle.json")):
                    self.assertEqual(json.loads(receipt.read_text())["foreign"], {"preserve": True})
                self.assert_pair(resolution)

    def test_external_managed_conflict_blocks_without_overwriting_either_owner(self):
        for owner in ("private", "mcp", "policy"):
            with self.subTest(owner=owner), self.fixture(existing=True):
                self.assertEqual(self.run_worker(fault="journal:private-written").returncode, 91)
                if owner == "private":
                    value = json.loads(self.private_path.read_text())
                    value["api_token"] = "OTHER_SYNTHETIC_SECRET"
                    owned_files.replace(self.private_path, owned_files.json_bytes(value), self.private_path.read_bytes())
                elif owner == "mcp":
                    path = self.home / "config.toml"
                    path.write_text(path.read_text().replace("https://old.invalid", "https://foreign.invalid"))
                else:
                    path = self.home / "config.toml"
                    path.write_text(path.read_text().replace("[mcp_servers.siyuan]",
                        "[mcp_servers.siyuan]\nenabled = false"))
                before = [p.read_bytes() for p in (self.private_path, self.home / "config.toml",
                                                   native.siyuan.path())]
                for resolution in ("completed", "restored"):
                    result = self.run_worker(resolution=resolution)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("OTHER_SYNTHETIC_SECRET", result.stdout + result.stderr)
                    self.assertEqual(before, [p.read_bytes() for p in (
                        self.private_path, self.home / "config.toml", native.siyuan.path())])

    def test_wrong_operation_candidate_source_and_old_single_owner_are_rejected(self):
        with self.fixture(existing=True):
            self.assertEqual(self.run_worker(fault="journal:private-written").returncode, 91)
            command = owners._command(self.spec, self.home)
            before = self.private_path.read_bytes()
            for request in ({**self.request, "operation_id": "wrong"},
                            {**self.request, "operation": "unconfigure"},
                            {**self.request, "desired_digest": "0" * 64}):
                with self.subTest(request=request):
                    with self.assertRaises(owners.ConnectionError):
                        owners._run(command, "restore", request)
                    with self.assertRaises(owned_files.OwnershipError):
                        native.siyuan.settle(native, self.home, request, "restore")
            plain = owners._run(command, "inspect", {"target": "siyuan"})
            self.assertEqual(plain["state"], "pending")
            with self.assertRaises(owners.ConnectionError):
                owners._run(command, "unconfigure", {"target": "siyuan", "operation": "unconfigure",
                                                     "operation_id": "unpaired"})
            with self.assertRaises(native.NativeIntegrationError):
                native.apply("siyuan", self.home)
            changed = {**self.spec, "command": ["python3", str(self.helper_dir / "connection_owner.py")]}
            active = apply_journal.read()
            with self.assertRaisesRegex(owners.ConnectionError, "owner"):
                owners.recover_siyuan(changed, self.home, active, active["steps"][0], "completed")
            script = self.helper_dir / "connection.py"
            script.write_text(script.read_text() + "\n# a different producer source\n")
            with self.assertRaisesRegex(owners.ConnectionError, "owner"):
                owners.recover_siyuan(self.spec, self.home, active, active["steps"][0], "completed")
            self.assertEqual(self.private_path.read_bytes(), before)

    def test_unsafe_private_mcp_record_blocks_and_preserves_recovery(self):
        with self.fixture(existing=True):
            self.assertEqual(self.run_worker(fault="journal:private-written").returncode, 91)
            record = native.siyuan.path()
            before = record.read_bytes()
            record.chmod(0o644)
            result = self.run_worker(resolution="completed")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(record.read_bytes(), before)
            record.chmod(0o600)
            result = self.run_worker(resolution="restored")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assert_pair("restored")

    def test_recovery_uses_original_candidate_without_reloading_changed_secrets(self):
        with self.fixture(existing=True):
            self.assertEqual(self.run_worker(fault="journal:private-written").returncode, 91)
            self.secret.write_text('[siyuan]\napi_token = "LATER_SYNTHETIC_CANDIDATE"\n')
            result = self.run_worker(resolution="completed")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("LATER_SYNTHETIC_CANDIDATE", result.stdout + result.stderr)
            self.assertEqual(json.loads(self.private_path.read_text())["api_token"], TOKEN)
            values, secrets = owners._inputs("siyuan", self.spec, self.kconf, self.secret)
            new_digest = owners._desired_digest("siyuan", values, secrets)
            self.assertNotEqual(new_digest, self.request["desired_digest"])
            status = owners.inspect_target("siyuan", self.spec, self.home, new_digest)
            self.assertEqual(status["state"], "drifted")


if __name__ == "__main__":
    unittest.main()
