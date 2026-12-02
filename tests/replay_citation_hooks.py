"""Offline native Codex replay; no production profile or network credentials."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import citation_hooks
import codex_hook_state
import hook_integrations


MCP_SOURCE = """\
import json, sys
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    kind = request["method"]
    if kind == "initialize":
        result = {"protocolVersion": request["params"]["protocolVersion"],
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "fixture", "version": "1"}}
    elif kind == "tools/list":
        result = {"tools": [{"name": "_web_run", "description": "Fixture search",
                             "inputSchema": {"type": "object", "properties": {}}}]}
    elif kind == "tools/call":
        result = {"content": [{"type": "text", "text": "【turn9view1】 Fixture: https://example.com/reference"}]}
    else:
        result = {}
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
"""


def run():
    codex = shutil.which("codex")
    if codex is None:
        raise RuntimeError("native Codex is required")
    requests = []
    raw = "出处。" + "\uE200cite\uE202turn9view1\uE201"
    fixed = "出处：[Fixture](https://example.com/reference)"

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(request)
            number = len(requests)
            identity = f"response-{number}"
            if number == 1:
                item = {"type": "function_call", "id": "fixture-call", "call_id": "call-1",
                        "namespace": "mcp__codex_apps__search_service", "name": "_web_run", "arguments": "{}"}
            else:
                item = {"type": "message", "id": f"message-{number}", "role": "assistant", "phase": "final_answer",
                        "content": [{"type": "output_text", "text": raw if number == 2 else fixed}]}
            events = [{"type": "response.created", "response": {"id": identity}},
                      {"type": "response.output_item.done", "item": item},
                      {"type": "response.completed", "response": {"id": identity}}]
            body = "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with TemporaryDirectory(prefix="citation-replay-") as name, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(name)
        home = root / "codex"
        home.mkdir()
        entrypoint = root / ".local/bin/pennix"
        entrypoint.parent.mkdir(parents=True)
        entrypoint.symlink_to(Path(__file__).resolve().parents[1] / "pennix")
        mcp = root / "search.py"
        mcp.write_text(MCP_SOURCE)
        config = home / "config.toml"
        config.write_text(
            '[features]\nhooks = true\ncode_mode = false\n'
            '[mcp_servers.codex_apps__search_service]\ndefault_tools_approval_mode = "approve"\ncommand = "/usr/bin/python3"\nargs = '
            + json.dumps([str(mcp)]) + "\n"
        )
        with (patch.object(hook_integrations.files, "state_root", return_value=root / "state"),
              patch.object(Path, "home", return_value=root)):
            plan = hook_integrations.configure_citations(home, "portable", None)
            hook_integrations.configure_citations(home, "portable", plan["confirm"])
        hooks = codex_hook_state.list_hooks(codex, home, root)[0]["hooks"]
        assert len(hooks) == 2 and all(row["trustStatus"] == "untrusted" for row in hooks)
        edits = [{"keyPath": "hooks.state." + json.dumps(row["key"]) + ".trusted_hash",
                  "value": row["currentHash"], "mergeStrategy": "replace"} for row in hooks]
        result = codex_hook_state.request(codex, home, "config/batchWrite", {"edits": edits, "filePath": str(config)})
        assert result["status"] == "ok"
        assert all(row["trustStatus"] == "trusted" for row in codex_hook_state.list_hooks(codex, home, root)[0]["hooks"])
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            provider = f'{{name="fixture",base_url="http://127.0.0.1:{server.server_port}/v1",wire_api="responses",request_max_retries=0,stream_max_retries=0}}'
            process = subprocess.run(
                [codex, "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only", "--json",
                 "--model", "gpt-6.2-sol", "-c", 'model_provider="fixture"', "-c", f"model_providers.fixture={provider}",
                 "Run the citation fixture."],
                env={"HOME": name, "CODEX_HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                     "NO_PROXY": "127.0.0.1,localhost"},
                cwd=root, capture_output=True, text=True, timeout=35, check=False,
            )
        finally:
            server.shutdown()
        if process.returncode or len(requests) != 3:
            raise AssertionError((len(requests), process.returncode, process.stdout[-4500:], process.stderr[-1800:]))
        messages = [json.dumps(request.get("input"), ensure_ascii=False) for request in requests]
        assert citation_hooks.REMINDER in messages[1], [
            (item.get("type"), item.get("name"), str(item.get("output", ""))[-240:])
            for item in requests[1].get("input", []) if item.get("type") != "message"
        ]
        assert citation_hooks.CORRECTION in messages[2], "missing native Stop hook correction"
        assert raw in process.stdout and fixed in process.stdout, "expected both the already shown reply and its correction"
        print("Native replay: exact MCP hook → malformed reply → one Stop correction → readable source.")


if __name__ == "__main__":
    run()
