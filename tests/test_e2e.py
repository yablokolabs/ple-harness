"""End-to-end test: real WebSocket, real filesystem, scripted model.

The harness is started exactly as the evaluator starts it (a subprocess
listening on $PORT), the mock evaluator speaks serve protocol version 1, and
every `exec` runs in a real temporary directory. Three scenarios cover the
behaviour the writeup claims:

* happy path: the register closes and the summary says so,
* repair path: an open requirement is caught by code, sent back, and closed,
* honest path: a requirement that never gets met is reported as open instead of
  being quietly dropped.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mock_up  # noqa: E402

import websockets  # noqa: E402

INSTRUCTION = """Prepare the egress memo for the new store's loading dock.

Deliverable: out/memo.md, a markdown memo that states the egress clear width
required by spec.md clause 4.2 and the gross sales area. Cite the clause.
"""

SPEC = """# Store specification (excerpt)

## 4.2 Egress
The loading dock egress clear width shall be 1200 mm minimum.

## 5.1 Area
Gross sales area is 1800 m2.
"""

GOOD_MEMO = """# Egress memo — loading dock

Per spec.md clause 4.2, the egress clear width is 1200 mm minimum; the layout
provides 1250 mm.

Gross sales area: 1800 m2 (spec.md clause 5.1).
"""

BAD_MEMO = """# Egress memo — loading dock

The egress clear width looks adequate for the dock.

Gross sales area: 1800 m2.
"""

REGISTER_ROWS = [
    {
        "id": "R1",
        "requirement": "Egress clear width is at least 1200 mm per spec.md 4.2",
        "source": "spec.md",
        "locator": "4.2",
        "threshold": "1200",
        "unit": "mm",
        "deliverable": "out/memo.md",
        "verify": "number_present",
    },
    {
        "id": "R2",
        "requirement": "The memo exists at the path the task names",
        "source": "task",
        "locator": "",
        "threshold": "",
        "unit": "",
        "deliverable": "out/memo.md",
        "verify": "file_exists",
    },
    {
        "id": "R3",
        "requirement": "Gross sales area converts to the stated total",
        "source": "spec.md",
        "locator": "5.1",
        "threshold": "",
        "unit": "",
        "deliverable": "out/memo.md",
        "verify": "arithmetic",
        "expression": "1200*1.5",
        "expected": "1800",
    },
]


class HarnessE2E(unittest.IsolatedAsyncioTestCase):
    """Runs the harness as a subprocess against a mock evaluator."""

    async def run_task(self, first_text: str, fixed_text: str | None):
        """Runs one full task and returns (evaluator, script, final_message)."""
        workdir = tempfile.mkdtemp(prefix="ple-test-")
        with open(os.path.join(workdir, "spec.md"), "w") as handle:
            handle.write(SPEC)
        os.makedirs(os.path.join(workdir, "drawings"), exist_ok=True)
        with open(os.path.join(workdir, "drawings", "A5.csv"), "w") as handle:
            handle.write("sheet,item\nA5,dock\n")

        script = mock_up.Script(
            register_rows=REGISTER_ROWS,
            deliverable="out/memo.md",
            first_text=first_text,
            fixed_text=fixed_text,
        )
        evaluator = mock_up.MockEvaluator(workdir, INSTRUCTION)
        evaluator.workdir = workdir

        model_server, model_port = mock_up.start_model_server(script)
        serve_port = mock_up.free_port()
        process = mock_up.launch_harness(serve_port, model_port)
        try:
            await mock_up.wait_for_port(serve_port)
            async with websockets.connect(
                f"ws://127.0.0.1:{serve_port}", max_size=16 << 20, ping_interval=None
            ) as websocket:
                await asyncio.wait_for(evaluator.run_with(websocket), timeout=170)
        finally:
            process.terminate()
            try:
                output = process.communicate(timeout=15)[0]
            except Exception:  # noqa: BLE001
                process.kill()
                output = ""
            model_server.shutdown()
        self.assertIsNone(evaluator.error, f"harness sent error: {evaluator.error}\n{output}")
        self.assertIsNotNone(evaluator.done, f"no done frame\n{output}")
        memo_path = os.path.join(workdir, "out", "memo.md")
        memo = ""
        if os.path.exists(memo_path):
            with open(memo_path) as handle:
                memo = handle.read()
        return evaluator, script, evaluator.done["final_message"], memo

    async def test_happy_path_closes_the_register(self):
        """A correct deliverable closes every row and reports no open items."""
        evaluator, script, final, memo = await self.run_task(GOOD_MEMO, None)
        self.assertIn("1200", memo)
        self.assertIn("verified", final)
        self.assertNotIn("Open items", final)
        self.assertGreaterEqual(script.calls, 3, "register, work, and a summary call")
        self.assertGreaterEqual(evaluator.exec_count, 1, "intake must inspect the folder")
        self.assertTrue(evaluator.usage, "token usage must be reported")
        self.assertTrue(evaluator.logs, "progress must reach the run log")

    async def test_repair_path_catches_and_closes_an_open_row(self):
        """An unmet requirement is caught by code, sent back, then closed."""
        evaluator, script, final, memo = await self.run_task(BAD_MEMO, GOOD_MEMO)
        self.assertTrue(script.saw_repair, "the failing row must reach the model")
        self.assertIn("1200", memo, "the repair turn must change the file")
        self.assertNotIn("Open items", final)

    async def test_unmet_requirement_is_reported_not_hidden(self):
        """With no fix available, the summary reports the row as open."""
        evaluator, _, final, memo = await self.run_task(BAD_MEMO, None)
        self.assertNotIn("1200", memo)
        self.assertIn("Open items", final)
        self.assertIn("R1", final)
        self.assertIn("1200", final)


if __name__ == "__main__":
    unittest.main(verbosity=2)
