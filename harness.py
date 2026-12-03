"""A register-first harness for Physical-Engineering's Last Exam (PLE).

Why this shape
--------------
Frontier models do the engineering arithmetic in these tasks reasonably well.
What they lose points on is bookkeeping across a project folder: a binding
requirement in the approval letter never reaching the memo, a value carried
from one sheet into another without its unit, a table that does not add up.
Those are not reasoning failures, so more reasoning does not fix them.

So the loop separates three concerns and gives each to whatever is best at it:

1. Extraction (model): read the instruction and the file manifest, emit a
   constraint register — every binding requirement with its source, locator,
   threshold, unit, and target deliverable.
2. Work (model + tools): build the deliverables with the register in context.
3. Closure (deterministic code): re-check each register row against the files
   actually written. Failing rows go back to the model as new work items. The
   model never grades its own work.

The stop gate is the point: `done` is sent only when the register is closed or
the repair rounds are spent, and the final message always reports what stayed
unverified. An honest open row scores better than a silent omission, because
the grader reads `final_message` alongside the deliverables.

Protocol, limits, and the vendored `taskbridge` module come from
google-research/ple (Apache-2.0).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import re
import sys
import time

import openai

import register
import taskbridge

MODEL = os.environ.get("MODEL_NAME") or "google-cloud/gemini-3.8-flash"
MAX_OUTPUT_TOKENS = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))
WORK_TURNS = int(os.environ.get("WORK_TURNS", "48"))
REPAIR_TURNS = int(os.environ.get("REPAIR_TURNS", "10"))
REPAIR_ROUNDS = int(os.environ.get("REPAIR_ROUNDS", "2"))
RESULT_CHARS = 16_000  # a longer tool result loses its middle
CONTEXT_CHARS = 700_000  # compact the conversation past this
MAX_MCP_TOOLS = 40

client = openai.AsyncOpenAI(max_retries=4, timeout=1800)

SYSTEM = """You are a licensed professional engineer producing a submittal package inside a Linux container \
with no internet access. Bash starts in {workdir}; your tools act inside the container.

Work like the engineer who signs the drawings, not like a chatbot:

1. READ BEFORE YOU COMPUTE. Every task ships project documents. Locate the governing documents first \
(specifications, approval or permit letters, drawings, geotechnical reports, schedules, workbooks, CAD), and \
read the sheets and clauses that the deliverable depends on. Nothing in your final answer may rest on a \
document you did not open.
2. CITE THE SOURCE. For every number that comes from a requirement rather than from your own calculation, \
name the document and the sheet, clause, cell, or line it came from.
3. COMPUTE WITH CODE, NOT IN YOUR HEAD. Write a script, run it, and use its output. Carry units through the \
calculation and convert explicitly at one place, never implicitly in the middle of an expression.
4. WRITE DELIVERABLES WHERE THE TASK ASKS, in the format it asks for. If it says a Word document, produce \
.docx; if it says IFC4, produce .ifc; if it names a path, use exactly that path. Then reopen what you wrote and \
check it against the request — a file that exists but is empty or truncated scores zero.
5. DO NOT STOP EARLY. A plausible memo that omits one binding requirement is worth less than a memo that \
states the requirement was checked and could not be met. Cover every row of the register.
6. FINISH WITH A SHORT SUMMARY: each deliverable, its path, the key results with units, and anything you could \
not verify."""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": (
                "Run a bash command in the task container (default 120 s, max 600 s). "
                "Each call is a fresh shell: cd and exports do not persist, files do. "
                "Returns exit code and combined stdout/stderr."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Command to run."},
                    "timeout_sec": {"type": "integer", "description": "Timeout, 1-600."},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file from the task container (up to 10 MB per call).",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": (
                "Create or overwrite a file in the task container. Parent folders are created. "
                "For binaries, write them from bash instead (python-docx, openpyxl, ifcopenshell)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files under a directory with sizes, newest first.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Defaults to the workdir."},
                    "pattern": {"type": "string", "description": "Optional find -name glob."},
                },
                "required": [],
            },
        },
    },
]

REGISTER_SYSTEM = """You are the lead engineer doing document intake on a project package before any design \
work starts. Read the task and the file manifest, then extract the binding requirements into a register.

A requirement is binding when the deliverable can fail for missing it: a permit condition, a code clause a \
reviewer will cite, a stated capacity or dimension, a mandated format or path, a required figure or table, a \
"shall"/"must"/"confirm"/"submit" instruction. Do not invent requirements the documents do not support, and do \
not restate the whole task back.

Reply with JSON only, no prose and no code fence:

{
  "requirements": [
    {
      "id": "R1",
      "requirement": "what must be true, in one sentence, with its subject and its criterion",
      "source": "file the requirement comes from, exactly as the manifest names it",
      "locator": "sheet, clause, cell, or line",
      "threshold": "the number, if the requirement has one, as digits only",
      "unit": "unit for that number, or empty",
      "deliverable": "absolute container path the requirement lands in",
      "verify": "file_exists | number_present | arithmetic | manual",
      "expression": "for arithmetic only: numbers and + - * / ( ) that reproduce the value",
      "expected": "for arithmetic only: the value the expression should equal"
    }
  ]
}

Set verify to what a script with no domain knowledge could honestly confirm. Use number_present only when the \
threshold must appear in the deliverable; use manual when only a reader can judge it. Six to twenty rows is \
usually right: cover every deliverable, every mandated format, and every requirement carrying a number."""


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


async def solve(session) -> str:
    """Runs one task: intake, register, work, verify, repair, stop gate.

    Args:
      session: A connected `taskbridge.Session` for the task.

    Returns:
      The final message, which `taskbridge` sends with `done`.
    """
    started = time.monotonic()
    await session.log(f"harness: model={MODEL} workdir={session.workdir}")

    manifest, excerpt = await intake(session)
    mcp = await McpTools.build(session)
    tools = TOOLS + mcp.schema()

    rows, register_error = await build_register(session, manifest, excerpt)
    await session.log(f"harness: register rows={len(rows)} error={register_error or 'none'}")

    messages = [
        {"role": "system", "content": SYSTEM.format(workdir=session.workdir)},
        {"role": "user", "content": _first_message(session, manifest, excerpt, rows)},
    ]

    await run_turns(session, messages, tools, mcp, WORK_TURNS, deadline=0.45)
    files = await read_deliverables(session, rows)
    checks = (
        register.check(rows, files)
        + register.unit_warnings(files)
        + await schema_checks(session, rows)
    )

    for round_no in range(1, REPAIR_ROUNDS + 1):
        failing = [c for c in checks if c["severity"] == register.FAIL]
        if not failing or not _time_left(session, 240):
            break
        await session.log(
            f"harness: repair round {round_no} with {len(failing)} open requirements"
        )
        messages.append({
            "role": "user",
            "content": _repair_message(failing, rows),
        })
        await run_turns(session, messages, tools, mcp, REPAIR_TURNS, deadline=0.12)
        files = await read_deliverables(session, rows)
        checks = (
            register.check(rows, files)
            + register.unit_warnings(files)
            + await schema_checks(session, rows)
        )

    summary = await summarize(session, rows, checks, register_error, started)
    await session.log(
        f"harness: done in {time.monotonic() - started:.0f} s, "
        f"{sum(1 for c in checks if c['severity'] == register.PASS)}/"
        f"{len([c for c in checks if c['verifier'] != 'unit_consistency'])} verified"
    )
    return summary


# --------------------------------------------------------------------------
# intake
# --------------------------------------------------------------------------


async def intake(session) -> tuple[str, str]:
    """Lists the project folder and samples the documents that look governing.

    The model cannot read a 50-file package in one prompt, so this returns a
    manifest (path, size, type) plus short excerpts of the files most likely to
    hold requirements — approval and permit letters, specifications, READMEs —
    and a keyword index pointing at the rest.

    Args:
      session: Active task session.

    Returns:
      `(manifest, excerpt)` strings, each truncated to what one prompt can hold.
    """
    script = (
        "cd {wd} 2>/dev/null; "
        "echo '=== FILES ==='; "
        "find . -maxdepth 4 -type f -printf '%s\\t%p\\n' 2>/dev/null "
        "| sort -k2 | head -400; "
        "echo '=== COUNT ==='; find . -type f 2>/dev/null | wc -l; "
        "echo '=== EXT ==='; find . -type f 2>/dev/null "
        "| sed 's/.*\\.//' | tr 'A-Z' 'a-z' | sort | uniq -c | sort -rn | head -20; "
        "echo '=== KEYWORD INDEX ==='; "
        "grep -rliE 'shall|must|requirement|submit|deliverable|confirm|permit|code' "
        "--include='*.md' --include='*.txt' --include='*.csv' --include='*.json' "
        "--include='*.yaml' --include='*.yml' . 2>/dev/null | head -30"
    ).format(wd=session.workdir)

    try:
        result = await session.exec(script, timeout_sec=180)
        manifest = result.get("output") or ""
    except (taskbridge.TaskError, taskbridge.Cancelled):
        manifest = ""

    excerpt = ""
    probe = (
        "cd {wd} 2>/dev/null; for f in $(ls -S *.md *.txt README* 2>/dev/null | head -6); do "
        "echo \"--- $f ---\"; head -c 2500 \"$f\"; echo; done"
    ).format(wd=session.workdir)
    with contextlib.suppress(taskbridge.TaskError, taskbridge.Cancelled):
        found = await session.exec(probe, timeout_sec=120)
        excerpt = (found.get("output") or "")[:12_000]
    return manifest[:20_000], excerpt


async def build_register(session, manifest: str, excerpt: str):
    """Asks the model for the constraint register, with one corrective retry.

    Args:
      session: Active task session.
      manifest: File listing from `intake`.
      excerpt: Sampled document text from `intake`.

    Returns:
      `(rows, error)`. On total failure `rows` holds one manual fallback row so
      the rest of the loop still runs and the failure is visible in the final
      message instead of vanishing.
    """
    messages = [
        {"role": "system", "content": REGISTER_SYSTEM},
        {"role": "user", "content": (
            f"TASK\n{session.instruction[:9000]}\n\n"
            f"FILE MANIFEST\n{manifest}\n\n"
            f"DOCUMENT SAMPLES\n{excerpt or '(none)'}"
        )},
    ]
    last_error = "register was never built"
    for attempt in (1, 2):
        try:
            reply = await call_model(session, messages, tools=None)
            text = reply.get("content") or ""
        except Exception as exc:  # noqa: BLE001 - a failed call must not end the task
            last_error = f"{type(exc).__name__}: {exc}"
            await session.log(f"harness: register call failed: {last_error[:300]}")
            break
        try:
            return register.parse_register(text), None
        except register.RegisterError as exc:
            last_error = str(exc)
            await session.log(f"harness: register parse failed ({last_error}); retrying")
            messages.append({"role": "assistant", "content": text[:4000]})
            messages.append({"role": "user", "content": (
                f"That was not usable: {last_error}. Reply with the JSON object only, "
                "under 20000 characters, no code fence."
            )})
    fallback = [{
        "id": "R0", "requirement": "deliver the artifact the task names, in the "
        "format it names", "source": "task instruction", "locator": "",
        "threshold": "", "unit": "", "deliverable": "", "expression": "",
        "expected": "", "verify": "manual", "index": 0,
    }]
    return fallback, last_error


def _first_message(session, manifest: str, excerpt: str, rows: list[dict]) -> str:
    """Builds the opening work message: task, register, and intake evidence."""
    return (
        f"TASK\n{session.instruction}\n\n"
        f"CONSTRAINT REGISTER (every row is graded; close each one)\n"
        f"{register.prompt_block(rows)}\n\n"
        f"FILE MANIFEST\n{manifest}\n\n"
        f"DOCUMENT SAMPLES\n{excerpt or '(none)'}\n\n"
        "Start by confirming the register against the documents; correct a row in "
        "your own notes if the documents say something different, and say so in "
        "the final summary. Then produce the deliverables at the paths the task "
        "asks for."
    )


def _repair_message(failing: list[dict], rows: list[dict]) -> str:
    """Builds the repair turn describing exactly which requirements are open."""
    by_id = {row["id"]: row for row in rows}
    lines = []
    for c in failing[:20]:
        row = by_id.get(c["id"], {})
        target = row.get("deliverable") or "the deliverable"
        lines.append(
            f"- {c['id']}: {c['requirement']} | target {target} | "
            f"mechanism: {c['detail']}"
        )
    return (
        "A deterministic check of the files you wrote found these register rows "
        "still open:\n" + "\n".join(lines) + "\n\n"
        "Close them. Either change the deliverable so the requirement is met and "
        "evidenced, or state explicitly in the deliverable and summary why it "
        "cannot be met. Do not describe the fix in chat only — the check reads "
        "the files. Then reply with a short summary of what changed."
    )


# --------------------------------------------------------------------------
# model and tool loop
# --------------------------------------------------------------------------


async def call_model(session, messages: list[dict], tools=None, effort=True) -> dict:
    """Calls the model once and reports token usage to the evaluator.

    Args:
      session: Active task session (for usage accounting).
      messages: Conversation in OpenAI chat format.
      tools: Tool schemas, or `None` for a plain-text call.

    Returns:
      The assistant message as a plain dict with `content` and `tool_calls`.
    """
    kwargs = {
        "model": MODEL,
        "messages": islice_messages(messages),
        "max_tokens": MAX_OUTPUT_TOKENS,
    }
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    reasoning = os.environ.get("REASONING_EFFORT")
    if effort and reasoning:
        kwargs["reasoning_effort"] = reasoning
    backoff = (5, 20, 45, 90)
    for attempt in range(len(backoff) + 1):
        try:
            response = await client.chat.completions.create(**kwargs)
            break
        except openai.APIError as exc:
            # A rate limit or an overloaded provider is the common case here and
            # it clears on its own; a short retry spends the task budget on the
            # same request instead of finishing the work.
            if attempt == len(backoff):
                raise
            await session.log(f"harness: model error ({str(exc)[:200]}), retrying")
            await asyncio.sleep(backoff[attempt])
    usage = getattr(response, "usage", None)
    if usage is not None:
        with contextlib.suppress(Exception):
            await session.usage(
                model=MODEL,
                input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                output_tokens=getattr(usage, "completion_tokens", 0) or 0,
                cache_read_tokens=(
                    getattr(getattr(usage, "prompt_tokens_details", None),
                            "cached_tokens", 0) or 0
                ),
            )
    return to_dict(response.choices[0].message)


def islice_messages(messages: list[dict]) -> list[dict]:
    """Returns the conversation, compacting old tool output when it grows.

    Args:
      messages: Full conversation.

    Returns:
      A shallow copy holding the same messages with older tool results elided,
      so long runs stay inside the context window without losing the task or
      the register.
    """
    size = sum(len(json.dumps(m)) for m in messages)
    if size <= CONTEXT_CHARS:
        return list(messages)
    out = list(messages)
    for message in out[2:]:
        if message.get("role") == "tool" and len(message.get("content") or "") > 400:
            message["content"] = (
                message["content"][:200]
                + "\n[... older tool output elided to stay inside the context window]"
            )
            size -= 2000
            if size <= CONTEXT_CHARS:
                break
    return out


def extras(obj, skip: tuple[str, ...] = ()) -> dict:
    """Returns provider-specific fields that must be echoed back unchanged.

    Gemini attaches a thought signature to every tool call in
    `extra_content.google.thought_signature` and rejects the conversation on the
    next request if it is missing, so these cannot simply be rebuilt.
    """
    found = getattr(obj, "model_extra", None) or {}
    return {k: v for k, v in found.items() if v is not None and k not in skip}


def to_dict(message) -> dict:
    """Converts an SDK assistant message into the dict the next request needs."""
    out = {"role": "assistant", "content": message.content or ""}
    out.update(extras(message, skip=("role", "content", "tool_calls")))
    calls = []
    for call in getattr(message, "tool_calls", None) or []:
        item = {
            "id": call.id,
            "type": "function",
            "function": {
                "name": call.function.name,
                "arguments": call.function.arguments or "{}",
            },
        }
        item.update(extras(call, skip=("id", "type", "function")))
        calls.append(item)
    if calls:
        out["tool_calls"] = calls
    return out


async def run_turns(session, messages, tools, mcp, max_turns: int, deadline: float) -> None:
    """Runs tool-calling turns until the model stops, budget runs out, or cap.

    Args:
      session: Active task session.
      messages: Conversation, appended in place.
      tools: Tool schemas including MCP tools.
      mcp: MCP tool dispatcher.
      max_turns: Maximum model calls in this phase.
      deadline: Fraction of the remaining task time kept for later phases.
    """
    for _ in range(max_turns):
        if not _time_left(session, reserve=_reserve_seconds(session, deadline)):
            await session.log("harness: stopping work early to keep wrap-up time")
            return
        try:
            message = await call_model(session, messages, tools)
        except Exception as exc:  # noqa: BLE001 - report, do not crash the task
            await session.log(f"harness: model call failed: {type(exc).__name__}: {exc}")
            return
        messages.append(message)
        calls = message.get("tool_calls") or []
        if not calls:
            return
        for call in calls:
            result = await dispatch(session, mcp, call)
            messages.append({
                "role": "tool",
                "tool_call_id": call["id"],
                "content": result,
            })


def seconds(value, default: float, cap: float) -> float:
    """Coerces a model-supplied timeout into seconds, tolerating NaN and junk."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed <= 0:
        return default
    return min(parsed, cap)


def _reserve_seconds(session, fraction: float) -> float:
    """Returns how many seconds to hold back before later phases."""
    left = session.time_left()
    if left is None:
        return 0.0
    return max(0.0, left * fraction) if fraction < 1 else fraction


def _time_left(session, reserve: float) -> bool:
    """Reports whether the task still has more than `reserve` seconds left."""
    left = session.time_left()
    return left is None or left > reserve


async def dispatch(session, mcp, call: dict) -> str:
    """Executes one tool call and returns its clipped, model-facing result."""
    name = call.get("function", {}).get("name", "")
    raw = call.get("function", {}).get("arguments") or "{}"
    try:
        args = json.loads(raw)
        if not isinstance(args, dict):
            raise TypeError("arguments are not a JSON object")
    except (TypeError, ValueError) as exc:
        return f"error: bad arguments ({exc}); send the call again with valid JSON"
    try:
        if name == "bash":
            result = await session.exec(
                args.get("command") or "true",
                timeout_sec=seconds(args.get("timeout_sec"), 120, 600),
            )
            tail = " [output truncated]" if result.get("truncated") else ""
            return clip(f"exit {result.get('exit_code')}{tail}\n{result.get('output') or ''}")
        if name == "read_file":
            data = await session.read_file(args.get("path") or "")
            return clip(data.decode("utf-8", "replace"))
        if name == "write_file":
            path = args.get("path") or ""
            size = await session.write_file(path, args.get("content") or "")
            return f"wrote {size} bytes to {path}"
        if name == "list_files":
            return await list_files(session, args)
        if name.startswith("mcp__"):
            return await mcp.call(name, args)
        return f"error: no tool named {name}"
    except taskbridge.TaskError as exc:
        return f"error: the container refused that call: {exc}"
    except taskbridge.Cancelled:
        return "error: the task was cancelled before this call finished"


async def list_files(session, args: dict) -> str:
    """Lists a directory, used to keep the model oriented after writes."""
    path = args.get("path") or session.workdir
    pattern = args.get("pattern")
    cmd = f"find {sh(path)} -maxdepth 3 -type f -printf '%10s  %p\\n' 2>/dev/null | sort -k2"
    if pattern:
        cmd = (
            f"find {sh(path)} -type f -name {sh(pattern)} "
            "-printf '%10s  %p\\n' 2>/dev/null | sort -k2"
        )
    result = await session.exec(cmd + " | head -200", timeout_sec=60)
    return clip(result.get("output") or "(nothing)")


def sh(text: str) -> str:
    """Single-quotes `text` for safe use in a shell command."""
    return "'" + str(text).replace("'", "'\\''") + "'"


def clip(text: str) -> str:
    """Keeps the head and tail of a long tool result, dropping the middle."""
    if len(text) <= RESULT_CHARS:
        return text
    half = RESULT_CHARS // 2
    return (
        f"{text[:half]}\n[... {len(text) - RESULT_CHARS} characters of output cut ...]\n"
        f"{text[-half:]}"
    )


class McpTools:
    """The task's MCP servers, exposed to the model as namespaced tools.

    A task may serve documents, spreadsheets, email, or CAD as MCP tool
    catalogs of several hundred entries. They are listed once at intake and
    only the first `MAX_MCP_TOOLS` are exposed, with shortened descriptions, so
    the catalog cannot crowd the context window.
    """

    def __init__(self):
        self.clients: dict[str, taskbridge.MCPClient] = {}
        self.tools: dict[str, tuple[str, str]] = {}  # exposed name -> (server, tool)

    @classmethod
    async def build(cls, session) -> "McpTools":
        """Initializes each task MCP server and records its tool catalog.

        Args:
          session: Active task session carrying `mcp_servers`.

        Returns:
          A populated `McpTools`. Servers that fail to answer are skipped and
          logged; the harness then works without them.
        """
        self = cls()
        for server in session.mcp_servers:
            name = str(server.get("name") or "")
            url = str(server.get("url") or "")
            if not name or not url:
                continue
            try:
                client = taskbridge.MCPClient(session, url, client="ple-register-harness")
                await client.initialize()
                listed = await client.list_tools()
            except Exception as exc:  # noqa: BLE001 - MCP is optional per task
                await session.log(f"harness: MCP server {name} unavailable: {exc}"[:300])
                continue
            self.clients[name] = client
            for tool in listed:
                if len(self.tools) >= MAX_MCP_TOOLS:
                    break
                exposed = f"mcp__{_slug(name)}__{_slug(tool['name'])}"[:64]
                self.tools[exposed] = (name, tool["name"])
            await session.log(f"harness: MCP {name} offered {len(listed)} tools")
        return self

    def schema(self) -> list[dict]:
        """Returns OpenAI tool schemas for the exposed MCP tools."""
        out = []
        for exposed, (server, tool) in self.tools.items():
            out.append({
                "type": "function",
                "function": {
                    "name": exposed,
                    "description": (
                        f"[{server}] call {tool}"
                    )[:300],
                    "parameters": {"type": "object", "properties": {}},
                },
            })
        return out

    async def call(self, exposed: str, args: dict) -> str:
        """Invokes one MCP tool and returns its result as text."""
        server, tool = self.tools[exposed]
        try:
            result = await self.clients[server].call_tool(tool, args)
        except Exception as exc:  # noqa: BLE001 - surface, do not crash
            return f"error: {tool} on {server} failed: {type(exc).__name__}: {exc}"
        return clip(json.dumps(result, default=str))


def _slug(text: str) -> str:
    """Reduces `text` to lowercase word characters for a tool name."""
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_") or "tool"


# --------------------------------------------------------------------------
# deliverables, summary, stop gate
# --------------------------------------------------------------------------


async def read_deliverables(session, rows: list[dict]) -> dict[str, str]:
    """Reads the text of every declared deliverable that exists.

    Only register-named paths plus obvious artifact extensions are read, so the
    verifier never has to pull a multi-megabyte CAD file into memory.

    Args:
      session: Active task session.
      rows: Register rows naming deliverable paths.

    Returns:
      Mapping of container path to decoded text.
    """
    wanted = {row["deliverable"] for row in rows if row["deliverable"]}
    probe = "cd {wd} 2>/dev/null; find . -type f -printf '%p\\n' 2>/dev/null | head -300".format(
        wd=session.workdir
    )
    with contextlib.suppress(taskbridge.TaskError, taskbridge.Cancelled):
        found = await session.exec(probe, timeout_sec=90)
        for line in (found.get("output") or "").splitlines():
            path = line.strip()
            if path and os.path.splitext(path)[1].lower() in TEXT_EXTENSIONS:
                wanted.add(os.path.join(session.workdir, path.lstrip("./")))
    files = {}
    for path in sorted(wanted):
        if not path:
            continue
        try:
            data = await session.read_file(path)
        except (taskbridge.TaskError, taskbridge.Cancelled):
            continue
        if len(data) > 2 << 20:
            data = data[: 2 << 20]
        files[path] = data.decode("utf-8", "replace")
    return files


TEXT_EXTENSIONS = {
    ".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".py", ".html", ".xml",
    ".ifc", ".tsv", ".log",
}


IFC_CHECK = '''
import json
import sys

import ifcopenshell
import ifcopenshell.validate

try:
    model = ifcopenshell.open(sys.argv[1])
except Exception as exc:  # noqa: BLE001 - reported, not raised
    print(json.dumps({"open_error": str(exc)}))
    raise SystemExit(0)

logger = ifcopenshell.validate.json_logger()
ifcopenshell.validate.validate(model, logger)
rows = []
for item in logger.statements:
    if isinstance(item, dict):
        level = str(item.get("level", "")).lower()
        message = str(item.get("message", ""))
    else:
        level, message = "error", str(item)
    rows.append({"level": level, "message": " ".join(message.split())[:300]})
errors = [r for r in rows if r["level"] in ("error", "fatal")]
print(json.dumps({
    "errors": len(errors),
    "total": len(rows),
    "messages": [r["message"] for r in errors[:3]],
}))
'''

SCHEMA_PATH = "/tmp/.harness_ifc_check.py"


async def schema_checks(session, rows: list[dict]) -> list[dict]:
    """Validates binary deliverables with the container's own schema tools.

    A model file that fails its schema is not a near miss: the grader discards
    the whole deliverable, so the harness has to find that out itself and repair
    it rather than trust the model's claim that the file is finished.

    Args:
      session: Active task session.
      rows: Register rows naming deliverable paths.

    Returns:
      One check dictionary per distinct IFC deliverable.
    """
    paths = []
    for row in rows:
        path = (row.get("deliverable") or "").strip()
        if path.lower().endswith(".ifc") and path not in paths:
            paths.append(path)
    if not paths:
        return []
    try:
        await session.write_file(SCHEMA_PATH, IFC_CHECK)
    except (taskbridge.TaskError, taskbridge.Cancelled):
        return []
    results = []
    for path in paths[:3]:
        base = {
            "id": "SCHEMA",
            "requirement": f"{path} passes IFC4 schema (EXPRESS) validation",
            "source": "schema validator",
            "verifier": "ifc_schema",
        }
        try:
            result = await session.exec(
                f"python3 {SCHEMA_PATH} {sh(path)} 2>&1", timeout_sec=180
            )
        except (taskbridge.TaskError, taskbridge.Cancelled):
            results.append({**base, "severity": register.WARN,
                            "detail": "could not run the schema validator"})
            continue
        payload = None
        for line in reversed((result.get("output") or "").splitlines()):
            if line.startswith("{"):
                with contextlib.suppress(ValueError):
                    payload = json.loads(line)
                    break
        if payload is None:
            results.append({**base, "severity": register.WARN,
                            "detail": "the schema validator printed no verdict"})
        elif payload.get("open_error"):
            results.append({**base, "severity": register.FAIL,
                            "detail": f"cannot open it: {payload['open_error']}"})
        elif payload.get("errors"):
            results.append({**base, "severity": register.FAIL,
                            "detail": " ".join(payload.get("messages") or [])})
        else:
            results.append({**base, "severity": register.PASS,
                            "detail": f"{payload.get('total', 0)} validation messages, none an error"})
    return results


async def summarize(session, rows, checks, register_error, started) -> str:
    """Builds the final message: deliverables, verification, open items.

    Args:
      session: Active task session.
      rows: Register rows.
      checks: Verification results.
      register_error: Non-empty when the register could not be built.
      started: `time.monotonic()` at task start, for the runtime figure.

    Returns:
      The final message passed to the grader.
    """
    failures = [c for c in checks if c["severity"] == register.FAIL]
    warnings = [c for c in checks if c["severity"] == register.WARN]
    passed = [c for c in checks if c["severity"] == register.PASS]

    lines = [
        "# Summary",
        "",
        f"Register: {len(rows)} requirements, {len(passed)} verified mechanically, "
        f"{len(failures)} open, {len(warnings)} needing a reader's judgement. "
        f"Runtime {time.monotonic() - started:.0f} s.",
    ]
    if register_error:
        lines.append(
            f"\nThe machine-readable register could not be built "
            f"({register_error}); requirements were tracked from the task text only, "
            "so verification below is thin."
        )
    lines += [
        "",
        "## Verification of the register",
        "",
        register.render_table(checks),
        "",
    ]
    if failures:
        lines += [
            "## Open items — not verified",
            "",
            "These requirements were checked and could not be confirmed in the "
            "deliverables. They are reported rather than omitted:",
            "",
        ]
        lines += [f"- **{c['id']}** {c['requirement']} — {c['detail']}" for c in failures]
        lines.append("")
    if not failures:
        lines += [
            "Every requirement the register could check mechanically is closed.",
            "",
        ]
    listing = await read_deliverables(session, rows)
    if listing:
        lines += ["## Deliverables", ""]
        lines += [f"- `{path}`" for path in sorted(listing)]
    return "\n".join(lines)[:60_000]
