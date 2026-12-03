"""Serves the register-first harness on `$PORT` (PLE serve protocol, version 1).

The evaluator starts this once per task and connects over WebSocket; all the
work happens in `harness.solve`. Keeping this file thin means the entry point
can be smoke-tested without a model.
"""

import harness
import taskbridge


def main() -> None:
    """Runs the WebSocket server until the evaluator closes the task."""
    taskbridge.run(harness.solve)


if __name__ == "__main__":
    main()
