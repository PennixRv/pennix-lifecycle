"""Exercise the native SDK bridge through real module resolution and subprocess IO."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest


BRIDGE = Path(__file__).resolve().parents[1] / "scripts/paseo-skills.mjs"


class PaseoSdkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cli = self.root / "cli"
        self.cli.mkdir()
        (self.cli / "package.json").write_text(json.dumps({"name": "@getpaseo/cli", "version": "1.2.3"}))
        self.executable = self.cli / "paseo"
        self.executable.write_text("#!/bin/sh\nexit 1\n")
        self.executable.chmod(0o700)
        self.home = self.root / "home"
        self.client = self.module("client", {".": "./index.js", "./node": "./node.js"})
        self.server = self.module("server", {"./daemon-control": "./index.js"})
        for name in ("paseo", "new-native-skill"):
            skill = self.server / "dist/server/skills" / name
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("native payload\n")
        self.instance = {"pid": 123, "serverId": "instance", "listen": "127.0.0.1:1"}
        (self.server / "index.js").write_text(f"""
const instance = {json.dumps(self.instance)};
export async function readDaemonInstance() {{ return instance; }}
export async function waitForDaemonReady() {{ return instance; }}
export function readLocalCredentialForTarget() {{ return 'local'; }}
export function isSameDaemonInstance(a,b) {{ return a?.pid === b?.pid && a?.serverId === b?.serverId; }}
export function stopDaemonInstance() {{ throw new Error('must not stop an existing instance'); }}
""")
        self.executable.write_text(f"#!/bin/sh\nprintf '%s' '{json.dumps({**self.instance, 'home':str(self.home), 'daemonVersion':'9.0.0'})}'\n")
        (self.client / "node.js").write_text("""
export function createHostClient() { return {
  connect: async () => {}, close: async () => {},
  getAgentSkillsStatus: async () => {}, saveAgentSkillsSelection: async () => {},
  listAgentQueue: async () => ({held:false,items:[]}),
  listAgentBackgroundWork: async () => [],
  getLastServerInfoMessage: () => ({serverId:'instance',version:'9.0.0',features:{agentMessageQueue:true,agentBackgroundWork:true}})
}; }
""")

    def module(self, name, exports):
        root = self.cli / "node_modules" / "@getpaseo" / name
        root.mkdir(parents=True)
        (root / "package.json").write_text(json.dumps({"name": f"@getpaseo/{name}",
            "version": "2.0.0", "type": "module", "exports": exports}))
        return root

    def run_bridge(self, action):
        return subprocess.run(["node", str(BRIDGE), action, str(self.executable), str(self.home)],
                              capture_output=True, text=True, timeout=10)

    def test_unfamiliar_versions_use_callable_public_exports(self):
        result = self.run_bridge("probe")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["version"], "1.2.3")
        self.assertEqual(json.loads(result.stdout)["available"], ["new-native-skill", "paseo"])
        (self.client / "node.js").write_text("export const createHostClient = null;\n")
        result = self.run_bridge("probe")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("compatibility", result.stderr)

    def test_owner_socket_does_not_fall_back_to_network_or_read_legacy_credentials(self):
        module = self.server / "index.js"
        original = module.read_text().replace("export function readLocalCredentialForTarget() { return 'local'; }", "")
        owner = "unix:///fixture.sock"
        (self.client / "index.js").write_text("""
export function createPaseoApi() { return { dispose:async()=>{},
workspaces:{list:async()=>({entries:[],pageInfo:{nextCursor:null}})}, agents:{
  list:async()=>({entries:[],pageInfo:{nextCursor:null}})
}}; }
""")
        (self.client / "node.js").write_text("""
export function parseHostTarget(value) {
  return value.startsWith('unix://') ? {kind:'socket',socketPath:value.slice(7)} : {kind:'socket'};
}
export function createHostClient(host, config) {
  if (host !== 'unix:///fixture.sock' || 'localCredential' in config) throw new Error();
  return {connect:async()=>{}, close:async()=>{}, getLastServerInfoMessage:()=>({serverId:'instance'})};
}
""")
        for endpoint in (owner, "127.0.0.1:1", None):
            with self.subTest(endpoint=endpoint):
                instance = {**self.instance, "ownerEndpoint": endpoint} if endpoint else self.instance
                module.write_text(original.replace(json.dumps(self.instance), json.dumps(instance)))
                result = self.run_bridge("inspect")
                if endpoint == owner:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout)["state"], "inspected")
                else:
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("connection", result.stderr)

    def test_inspection_streams_all_pages_and_detects_late_delegation(self):
        for opened in (False, True):
            (self.client / "index.js").write_text(f"""
export function createPaseoApi() {{ return {{ dispose: async () => {{}},
workspaces:{{list:async()=>({{entries:[],pageInfo:{{nextCursor:null}}}})}}, agents: {{
  list: async (options) => {{
    if (!options.includeArchived || !options.includeBackground || options.limit !== 100) throw new Error();
    const offset = Number(options.cursor ?? 0), end = Math.min(offset + 100, 1301);
    return {{ entries: Array.from({{length:end-offset}}, (_,i) => ({{agent:{{
      id:String(offset+i), status:offset+i===1300 && {str(opened).lower()} ? 'idle' : 'closed',
      labels:offset+i===1300 ? {{'trellis.attempt':'last'}} : {{}}, activeTurn:null
    }}}})), pageInfo:{{nextCursor:end===1301 ? null : String(end)}} }};
  }}
}} }}; }}
""")
            result = self.run_bridge("inspect")
            self.assertEqual(result.returncode, 0, result.stderr)
            reply = json.loads(result.stdout)
            self.assertEqual(reply["agents_scanned"], 1301)
            self.assertIs(reply["delegations_open"], opened)
            self.assertLess(len(result.stdout), 1024)

    def test_workspace_setup_is_checked_without_blocking_ordinary_empty_workspaces(self):
        original = (self.client / "node.js").read_text()
        for status in ("running", "completed", "failed", "blocked", "unknown"):
            (self.client / "node.js").write_text(original.replace(
                "connect: async () => {},", "connect: async () => {},"
                "fetchWorkspaceSetupStatus:async(id)=>({workspaceId:id,snapshot:{status:" +
                json.dumps(status) + "}}),"))
            (self.client / "index.js").write_text("""
export function createPaseoApi() { return {dispose:async()=>{},
  agents:{list:async()=>({entries:[],pageInfo:{nextCursor:null}})},
  workspaces:{list:async(options)=>{
    if(!options.includeBackground || !options.filter.includeInternal || options.page.limit!==100) throw Error();
    return {entries:[{id:'setup-only',workspaceKind:'worktree'},{id:'ordinary',workspaceKind:'directory'}],
      pageInfo:{nextCursor:null}};
  }}
}; }
""")
            result = self.run_bridge("inspect")
            if status == "unknown":
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                value = json.loads(result.stdout)
                self.assertEqual(value["workspaces_scanned"], 2)
                self.assertEqual(value["agents_scanned"], 0)
                self.assertIs(value["workspace_setup_open"], status == "running")
                self.assertFalse(value["delegations_open"])

    def test_workspace_pagination_cannot_hide_late_setup_or_claim_complete_on_a_repeated_page(self):
        for repeated in (False, True):
            (self.client / "index.js").write_text(f"""
export function createPaseoApi() {{ return {{dispose:async()=>{{}},
  agents:{{list:async()=>({{entries:[],pageInfo:{{nextCursor:null}}}})}},
  workspaces:{{list:async(options)=>{{
    const offset=Number(options.page.cursor ?? 0), end=Math.min(offset+100,201);
    return {{entries:Array.from({{length:end-offset}},(_,i)=>({{id:String(offset+i),
      workspaceKind:'directory',setupStatus:offset+i===200?'running':null}})),
      pageInfo:{{nextCursor:{str(repeated).lower()}?'repeat':end===201?null:String(end)}}}};
  }}}}
}}; }}
""")
            result = self.run_bridge("inspect")
            if repeated:
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                response = json.loads(result.stdout)
                self.assertEqual(response["workspaces_scanned"], 201)
                self.assertTrue(response["workspace_setup_open"])

    def test_incomplete_or_repeating_pages_never_report_success(self):
        for page in ({"entries": [], "pageInfo": {}},
                     {"entries": [], "pageInfo": {"nextCursor": "repeat"}},
                     {"entries": [{"id": "unknown", "status": "idle"}], "pageInfo": {"nextCursor": None}}):
            (self.client / "index.js").write_text("export function createPaseoApi() { return {"
                "dispose:async()=>{}, workspaces:{list:async()=>({entries:[],pageInfo:{nextCursor:null}})},"
                "agents:{list:async()=> (" + json.dumps(page) + ")}}; }\n")
            result = self.run_bridge("inspect")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")

    def test_closed_delegation_still_requires_empty_queue_and_background_work(self):
        (self.client / "index.js").write_text("""
export function createPaseoApi() { return {dispose:async()=>{},
workspaces:{list:async()=>({entries:[],pageInfo:{nextCursor:null}})}, agents:{list:async()=> ({
  entries:[{id:'closed',status:'closed',labels:{'trellis.attempt':'old'},activeTurn:null}],
  pageInfo:{nextCursor:null}
})}}; }
""")
        original = (self.client / "node.js").read_text()
        for before, after in (
            ("held:false,items:[]", "held:true,items:[{id:'queued'}]"),
            ("async () => [],", "async () => [{id:'writer'}],"),
        ):
            with self.subTest(after=after):
                (self.client / "node.js").write_text(original.replace(before, after))
                result = self.run_bridge("inspect")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(json.loads(result.stdout)["delegations_open"])
        for before, after in (
            ("agentMessageQueue:true", "agentMessageQueue:false"),
            ("held:false,items:[]", "held:false"),
            ("listAgentBackgroundWork:", "missingBackgroundMethod:"),
        ):
            with self.subTest(after=after):
                (self.client / "node.js").write_text(original.replace(before, after))
                result = self.run_bridge("inspect")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")

    def test_verified_runtime_only_close_keeps_queue_and_daemon_work_checks(self):
        metadata = self.cli / "package.json"
        agent = {"id": "closed", "status": "closed", "archivedAt": None,
                 "activeTurn": None, "labels": {"trellis.attempt": "bound"}}

        def listing(value):
            (self.client / "index.js").write_text("export function createPaseoApi() { return {"
                "dispose:async()=>{}, workspaces:{list:async()=>({entries:[],pageInfo:{nextCursor:null}})},"
                "agents:{list:async()=> (" +
                json.dumps({"entries": [value], "pageInfo": {"nextCursor": None}}) + ")}}; }\n")

        fixture = (self.client / "node.js").read_text()
        for version in ("0.19.1", "0.21.1", "0.21.3", "0.22.4", "0.23.2", "0.20.3"):
            metadata.write_text(json.dumps({"name": "@getpaseo/cli", "version": version}))
            native = fixture.replace("version:'9.0.0'", f"version:'{version}'")
            unavailable = native.replace("listAgentBackgroundWork: async () => []",
                "listAgentBackgroundWork: async () => { throw new Error('Background work inventory is unavailable'); }")
            listing(agent)
            (self.client / "node.js").write_text(unavailable)
            result = self.run_bridge("inspect")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(json.loads(result.stdout)["delegations_open"])
            (self.client / "node.js").write_text(unavailable.replace(
                "held:false,items:[]", "held:true,items:[{id:'still-queued'}]"))
            result = self.run_bridge("inspect")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout)["delegations_open"])
            (self.client / "node.js").write_text(unavailable)
            for change in ({"archivedAt": "archived"}, {"internal": True}, {"backgroundWork": {"count": 1}},
                           {"activeTurn": {"turnId": "active"}}):
                listing({**agent, **change})
                result = self.run_bridge("inspect")
                if change.get("activeTurn"):
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(json.loads(result.stdout)["delegations_open"])
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, "")
            listing({**agent, "backgroundWork": {"count": 1, "runningCount": 0}})
            (self.client / "node.js").write_text(native.replace(
                "listAgentBackgroundWork: async () => []",
                "listAgentBackgroundWork: async () => [{id:'registered-service'}]"))
            result = self.run_bridge("inspect")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout)["delegations_open"])
        listing(agent)
        (self.client / "node.js").write_text(unavailable.replace(
            "Background work inventory is unavailable", "RPC timeout"))
        self.assertNotEqual(self.run_bridge("inspect").returncode, 0)
        (self.client / "node.js").write_text(unavailable)
        listing(agent)
        metadata.write_text(json.dumps({"name": "@getpaseo/cli", "version": "0.19.2"}))
        result = self.run_bridge("inspect")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
