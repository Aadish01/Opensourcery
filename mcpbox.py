"""The one extra tool a writing model gets: run a command in the task's container. Speaks MCP on stdin and stdout.

Started by Claude Code or Codex as: mcpbox.py <data folder> <state file>. It can do nothing else.
"""
import json, sys, traceback
from pathlib import Path

import core, tasks

TOOL = {"name": "run", "description": "Run a shell command in a Linux container that holds a copy of the project in /src, already "
        "installed and without network. Your latest file edits are copied in first, and what the command changes in existing "
        "project files is copied back. Use it to run the tests near your change, format and build.",
        "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}


DELETE = {"name": "delete_file", "description": "Remove one file from the project. Use it instead of emptying a file, which leaves an "
          "empty file behind.", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}


def delete(state, path):
    """Only a file the project has, under the exact name git gives it, so nothing outside the folder can be named."""
    t = json.loads(state.read_text())["task"]
    if path not in tasks.listing(t):
        return f"{path} is not a file of the project. Give its path from the project's top folder."
    (tasks.paths(t)[1] / path).unlink()
    return f"deleted {path}"


def call(state, command):
    s = json.loads(state.read_text())
    t = s["task"]
    if s["box"]:
        tasks.BOXES[tasks.box(t)] = s["box"]
    try:
        return tasks.run_in_box(t, s["recipe"], command)
    finally:
        s["box"] = tasks.BOXES.get(tasks.box(t), {})
        state.write_text(json.dumps(s))


def main(data, state):
    core.DATA = Path(data)
    out, sys.stdout = sys.stdout, sys.stderr      # nothing but the protocol may reach the model
    for line in sys.stdin:
        m = json.loads(line)
        if m.get("id") is None:
            continue
        method, reply = m.get("method"), {}
        if method == "initialize":
            reply["result"] = {"protocolVersion": m["params"].get("protocolVersion", "2025-06-18"),
                               "capabilities": {"tools": {}}, "serverInfo": {"name": "box", "version": "1"}}
        elif method in ("tools/list", "ping"):
            reply["result"] = {"tools": [TOOL, DELETE]} if method == "tools/list" else {}
        elif method == "tools/call":
            try:
                p, args = Path(state), m["params"]["arguments"]
                text, bad = delete(p, str(args["path"])) if m["params"].get("name") == "delete_file" else call(p, str(args["command"])), False
            except Exception as e:
                traceback.print_exc()
                text, bad = f"could not run it: {e}", True
            reply["result"] = {"content": [{"type": "text", "text": text}], "isError": bad}
        else:
            reply["error"] = {"code": -32601, "message": "unknown method"}
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], **reply}), file=out, flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:3])
