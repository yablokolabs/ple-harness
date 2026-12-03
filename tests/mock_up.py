"""A local stand-in for the PLE evaluator and the model, for end-to-end tests.

The evaluator here speaks serve protocol version 1 over a real WebSocket and
runs `exec` in a real temporary directory, so a test exercises the same
code paths as grading: tool dispatch, file writes, deliverable reading, the
register check, and the `done` frame.

The model server is an OpenAI-compatible endpoint that plays a fixed script, so
runs are deterministic and cost nothing. It fails loudly rather than silently
returning prose when the script runs out, so a harness change that adds a model
call breaks the test instead of passing by luck.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def free_port() -> int:
    """Returns a TCP port that was free a moment ago."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def wait_for_port(port: int, timeout: float = 40.0) -> None:
    """Waits until something accepts TCP connections on `port`."""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.close()
            await writer.wait_closed()
            return
        except OSError:
            await asyncio.sleep(0.15)
    raise TimeoutError(f"nothing listened on port {port}")


# --------------------------------------------------------------------------
# scripted model
# --------------------------------------------------------------------------


class Script:
    """Plays a fixed sequence of assistant messages for a task.

    Turn decisions are made from the conversation itself: whether the register
    call is on the wire (no `tools` key), how many tool results have come back,
    and whether a repair turn has been issued.
    """

    def __init__(self, register_rows: list[dict], deliverable: str,
                 first_text: str, fixed_text: str | None = None):
        self.register_rows = register_rows
        self.deliverable = deliverable
        self.first_text = first_text
        self.fixed_text = fixed_text
        self.calls = 0
        self.saw_repair = False
        self.initial_done = False
        self.repair_done = False

    def respond(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Returns the assistant message this call should produce."""
        self.calls += 1
        messages = payload.get("messages") or []
        if "tools" not in payload:
            return {
                "role": "assistant",
                "content": "```json\n"
                + json.dumps({"requirements": self.register_rows})
                + "\n```",
            }
        repair = any(
            m.get("role") == "user" and "still open" in (m.get("content") or "")
            for m in messages
        )
        if repair:
            self.saw_repair = True
        if repair and self.fixed_text is not None and not self.repair_done:
            self.repair_done = True
            return self._write(self.fixed_text)
        if not repair and not self.initial_done:
            self.initial_done = True
            return self._write(self.first_text)
        return {"role": "assistant", "content": "Wrote the deliverable. Summary above."}

    def _write(self, text: str) -> dict[str, Any]:
        """Builds a `write_file` tool call for the deliverable."""
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": f"call_{self.calls}",
                "type": "function",
                "function": {
                    "name": "write_file",
                    "arguments": json.dumps({"path": self.deliverable, "content": text}),
                },
            }],
        }


def start_model_server(script: Script) -> tuple[ThreadingHTTPServer, int]:
    """Starts an OpenAI-compatible endpoint that answers from `script`."""

    class Handler(BaseHTTPRequestHandler):
        """Answers POST /v1/chat/completions from the script."""

        def do_POST(self) -> None:  # noqa: N802 - stdlib naming
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
            message = script.respond(payload)
            body = json.dumps({
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": payload.get("model", "test"),
                "choices": [{
                    "index": 0,
                    "message": {**message, "tool_calls": message.get("tool_calls")},
                    "finish_reason": "tool_calls" if message.get("tool_calls") else "stop",
                }],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                          "total_tokens": 120},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            """Silences the default per-request log line."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


# --------------------------------------------------------------------------
# mock evaluator
# --------------------------------------------------------------------------


class MockEvaluator:
    """Speaks serve protocol v1 and runs commands in `workdir`."""

    def __init__(self, workdir: str, instruction: str,
                 mcp_servers: list[dict] | None = None):
        self.workdir = workdir
        self.instruction = instruction
        self.mcp_servers = mcp_servers or []
        self.done: dict | None = None
        self.error: dict | None = None
        self.logs: list[str] = []
        self.usage: list[dict] = []
        self.exec_count = 0

    async def run_with(self, websocket) -> None:
        """Drives one task session over an open harness connection.

        Args:
          websocket: Client connection to the harness's `serve.py`.
        """
        await websocket.send(json.dumps({
            "type": "task",
            "protocol": 1,
            "session": "test-session",
            "instruction": self.instruction,
            "workdir": self.workdir,
            "limits": {
                "agent_timeout_sec": 300,
                "exec_timeout_sec": 60,
                "max_output_bytes": 100000,
                "max_write_bytes": 10000000,
            },
            "mcp_servers": self.mcp_servers,
        }))
        async for frame in websocket:
            message = json.loads(frame)
            kind = message.get("type")
            if kind in ("done", "error"):
                if kind == "done":
                    self.done = message
                else:
                    self.error = message
                return
            if kind == "log":
                self.logs.append(message.get("text", ""))
                continue
            if kind == "usage":
                self.usage.append(message)
                continue
            await websocket.send(json.dumps(await self.handle_request(message)))

    def resolve(self, path: str) -> str:
        """Resolves a container path the way the evaluator does.

        Absolute paths are honored; relative paths resolve against the workdir.

        Args:
          path: Path from a protocol request.

        Returns:
          A filesystem path on this machine.
        """
        return path if os.path.isabs(path) else os.path.join(self.workdir, path)

    async def handle_request(self, message: dict) -> dict:
        """Answers one protocol request the way the evaluator would."""
        kind, rid = message.get("type"), message.get("id")
        base = {"type": "result", "id": rid}
        try:
            if kind == "exec":
                proc = await asyncio.create_subprocess_shell(
                    message["command"],
                    cwd=self.workdir,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
                out, _ = await asyncio.wait_for(proc.communicate(),
                                                timeout=message.get("timeout_sec", 120))
                self.exec_count += 1
                return {**base, "ok": True, "exit_code": proc.returncode,
                        "output": out.decode("utf-8", "replace"), "truncated": False,
                        "timed_out": False}
            if kind == "read_file":
                with open(self.resolve(message["path"]), "rb") as handle:
                    data = handle.read()
                return {**base, "ok": True,
                        "content_b64": base64.b64encode(data).decode(),
                        "size": len(data), "truncated": False}
            if kind == "write_file":
                path = self.resolve(message["path"])
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                data = base64.b64decode(message.get("content_b64") or "")
                mode = "ab" if message.get("append") else "wb"
                with open(path, mode) as handle:
                    handle.write(data)
                return {**base, "ok": True, "size": os.path.getsize(path)}
            return {**base, "ok": False, "error": f"unsupported request type {kind}"}
        except Exception as exc:  # noqa: BLE001 - mirrors the evaluator's ok:false
            return {**base, "ok": False, "error": f"{type(exc).__name__}: {exc}"}


def launch_harness(port: int, model_port: int, extra_env: dict[str, str] | None = None):
    """Starts `serve.py` as the evaluator would and returns the process."""
    env = {
        **os.environ,
        "PORT": str(port),
        "MODEL_NAME": "google-cloud/gemini-3.8-flash",
        "OPENAI_BASE_URL": f"http://127.0.0.1:{model_port}/v1",
        "OPENAI_API_KEY": "test-key",
        "WORK_TURNS": "6",
        "REPAIR_TURNS": "4",
        "REPAIR_ROUNDS": "1",
        **(extra_env or {}),
    }
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return subprocess.Popen(
        [sys.executable, os.path.join(root, "serve.py")],
        cwd=root, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
