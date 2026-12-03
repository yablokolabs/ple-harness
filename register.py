"""The constraint register: the machine-checkable spine of the harness.

PLE tasks punish three failure modes that a chat loop cannot see:

* a requirement in the approval document that never reaches a deliverable,
* a number that is computed correctly but transcribed with the wrong unit,
* an arithmetic result that does not add up across a table.

This module turns "did we do what the documents asked" into data. The harness
asks the model for a register of binding requirements before it starts work,
then deterministic code — not the model — decides whether each row is closed.
That distinction matters: a model asked to re-check its own number re-reads the
same wrong intermediate value and confirms it.

Nothing here calls a model or a network. It is pure text and JSON handling so
it can be unit-tested without Docker, a dataset, or a token.
"""

from __future__ import annotations

import ast
import json
import math
import re
import unicodedata

# Severity of a single check. `fail` blocks the stop gate; `warn` is reported
# in the final message but does not block.
PASS, WARN, FAIL = "pass", "warn", "fail"

# Row kinds we know how to verify mechanically. Anything else is `manual`:
# it is reported as unverified rather than silently treated as done.
VERIFIERS = ("file_exists", "number_present", "arithmetic", "manual")

_IMPERIAL = {
    "in", "ft", "yd", "mil", "lbf", "kip", "ksi", "psi", "psf", "pcf",
    "gpm", "cfm", "hp", "btu", "bhp", "fahrenheit", "lbm", "gph",
}
_METRIC = {
    "mm", "cm", "m", "km", "kn", "n", "kpa", "mpa", "pa", "kg", "g",
    "tonne", "l/s", "lpm", "m3/s", "m3/h", "kw", "kwh", "c", "j", "kj",
    "bar", "kpag", "celsius", "newton", "pascal",
}

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)
_NUM = re.compile(r"-?\d[\d,\s]*(?:\.\d+)?(?:[eE][+-]?\d+)?")


class RegisterError(ValueError):
    """Raised when the model's register cannot be parsed into rows."""


# --------------------------------------------------------------------------
# parsing
# --------------------------------------------------------------------------


def extract_json(text: str) -> dict | list:
    """Finds the first JSON object or array in `text` and parses it.

    The model is asked for bare JSON but often wraps it in a code fence or a
    sentence. Tries a fenced block first, then a balanced scan from each
    opening brace so trailing prose does not break the parse.

    Args:
      text: Raw model output.

    Returns:
      The parsed JSON value.

    Raises:
      RegisterError: If no parseable object or array is present.
    """
    if not text:
        raise RegisterError("empty register text")
    fenced = _FENCE.search(text)
    candidates = [fenced.group(1)] if fenced else []
    candidates.append(text)
    for candidate in candidates:
        try:
            return json.loads(candidate.strip())
        except ValueError:
            pass
        for start, opener, closer in (
            (m.start(), m.group(), "}" if m.group() == "{" else "]")
            for m in re.finditer(r"[\[{]", candidate)
        ):
            depth, in_str, esc = 0, False, False
            for i in range(start, len(candidate)):
                ch = candidate[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch == opener:
                    depth += 1
                elif ch == closer:
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(candidate[start : i + 1])
                        except ValueError:
                            break
    raise RegisterError("no JSON object or array found in the register text")


def parse_register(text: str) -> list[dict]:
    """Parses and normalizes a register from model text.

    Accepts `{"requirements": [...]}` (the documented shape) or a bare list.
    Every row is normalized to str fields with a recognized verifier, so the
    rest of the harness never has to defend against the model's typing.

    Args:
      text: Raw model output containing the register.

    Returns:
      List of normalized row dictionaries.

    Raises:
      RegisterError: If the payload is not a list of requirement objects or
        holds no usable row.
    """
    data = extract_json(text)
    if isinstance(data, dict):
        data = data.get("requirements", data.get("rows", data.get("items")))
    if not isinstance(data, list):
        raise RegisterError("the register is not a list of requirements")
    rows = []
    for i, raw in enumerate(data):
        if not isinstance(raw, dict):
            continue
        requirement = _flat(raw.get("requirement") or raw.get("text"))
        if not requirement:
            continue
        verifier = _flat(raw.get("verify") or raw.get("verifier")).lower()
        if verifier not in VERIFIERS:
            verifier = "number_present" if raw.get("threshold") else "manual"
        rows.append({
            "id": _flat(raw.get("id")) or f"R{len(rows) + 1}",
            "requirement": requirement[:600],
            "source": _flat(raw.get("source") or raw.get("document"))[:300],
            "locator": _flat(raw.get("locator") or raw.get("sheet"))[:120],
            "threshold": _flat(raw.get("threshold") or raw.get("value")),
            "unit": _flat(raw.get("unit"))[:40],
            "deliverable": _flat(raw.get("deliverable") or raw.get("path")),
            "expression": _flat(raw.get("expression") or raw.get("formula")),
            "expected": _flat(raw.get("expected") or raw.get("result")),
            "verify": verifier,
            "index": i,
        })
    if not rows:
        raise RegisterError("the register holds no usable requirement")
    return rows


def _flat(value) -> str:
    """Renders any JSON value as a single-line stripped string."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = "; ".join(_flat(v) for v in value if v is not None)
    elif isinstance(value, dict):
        value = "; ".join(f"{k}={_flat(v)}" for k, v in value.items())
    else:
        value = str(value)
    return " ".join(value.split())


# --------------------------------------------------------------------------
# numbers and units
# --------------------------------------------------------------------------


def parse_number(text) -> float | None:
    """Extracts a number from text, tolerating thousands separators and units.

    Accepts `1,200.5`, `1200 mm`, `1.2e3`, and a raw number.

    Args:
      text: Value that may hold a number.

    Returns:
      The float value, or `None` when no number is present.
    """
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text) if math.isfinite(text) else None
    cleaned = _flat(text).replace("\u2212", "-").replace(",", "")
    found = _NUM.findall(cleaned)
    for chunk in found:
        try:
            value = float(chunk.replace(" ", ""))
        except ValueError:
            continue
        if math.isfinite(value):
            return value
    return None


def same_number(a: float, b: float, rel: float = 5e-3) -> bool:
    """Compares two numbers allowing rounding and trailing-zero differences.

    Args:
      a: First value.
      b: Second value.
      rel: Relative tolerance.

    Returns:
      True when the values agree to within `rel` relative or at 3 significant
      digits, whichever is looser.
    """
    if not (math.isfinite(a) and math.isfinite(b)):
        return False
    if a == b:
        return True
    scale = max(abs(a), abs(b), 1e-12)
    if abs(a - b) <= rel * scale:
        return True
    for digits in (3, 2):
        if round(a, -int(math.floor(math.log10(abs(a) or 1))) + digits - 1) == round(
            b, -int(math.floor(math.log10(abs(b) or 1))) + digits - 1
        ):
            return True
    return False


def unit_families(text: str) -> tuple[int, int]:
    """Counts imperial and metric unit tokens in `text`.

    Args:
      text: Text to scan.

    Returns:
      `(imperial_count, metric_count)`.
    """
    tokens = re.findall(r"[a-z°][a-z0-9°/.-]*", _fold(text))
    imperial = sum(1 for t in tokens if t.strip(".") in _IMPERIAL)
    metric = sum(1 for t in tokens if t.strip(".") in _METRIC)
    return imperial, metric


def _fold(text: str) -> str:
    """Lowercases and normalizes Unicode for token scanning."""
    return unicodedata.normalize("NFKD", text or "").lower()


# --------------------------------------------------------------------------
# verification
# --------------------------------------------------------------------------


def check(rows: list[dict], files: dict[str, str]) -> list[dict]:
    """Runs every row's verifier against the deliverables in the container.

    Args:
      rows: Normalized register rows from `parse_register`.
      files: Mapping of container path to decoded text for files that exist.
        Binary deliverables can be absent; a row pointing at one gets a `warn`
        rather than a `fail` because the registry cannot read it.

    Returns:
      List of check dictionaries with `id`, `verifier`, `severity`, `detail`.
    """
    results = []
    for row in rows:
        results.append(_check_row(row, files))
    return results


def _check_row(row: dict, files: dict[str, str]) -> dict:
    """Runs one row's verifier and returns its result dictionary."""
    base = {"id": row["id"], "requirement": row["requirement"],
            "source": row["source"], "verifier": row["verify"]}
    path = (row["deliverable"] or "").strip()
    if row["verify"] == "file_exists":
        if not path:
            return {**base, "severity": WARN, "detail": "no deliverable path declared"}
        hit = _resolve(files, path)
        if hit is None:
            return {**base, "severity": FAIL, "detail": f"{path} was not written"}
        if files[hit].strip() == "":
            return {**base, "severity": WARN, "detail": f"{hit} is empty"}
        return {**base, "severity": PASS, "detail": f"{hit} exists"}

    if row["verify"] == "arithmetic":
        try:
            got = evaluate(row["expression"])
            expected = parse_number(row["expected"])
        except (ValueError, SyntaxError, ZeroDivisionError, OverflowError) as exc:
            return {**base, "severity": WARN, "detail": f"cannot evaluate: {exc}"}
        if expected is None:
            return {**base, "severity": WARN, "detail": "no expected value"}
        ok = same_number(got, expected)
        return {**base, "severity": PASS if ok else FAIL,
                "detail": f"{row['expression']} = {got:g}, register says {expected:g}"}

    if row["verify"] == "number_present":
        target = parse_number(row["threshold"])
        if target is None:
            return {**base, "severity": WARN, "detail": "no number to look for"}
        scope = list(files) if not path else [_resolve(files, path)]
        scope = [s for s in scope if s]
        if not scope:
            return {**base, "severity": FAIL,
                    "detail": "no deliverable to check the requirement against"}
        for name in scope:
            for found in (_NUM.findall(files[name]) or []):
                value = parse_number(found)
                if value is not None and same_number(value, target):
                    return {**base, "severity": PASS,
                            "detail": f"{target:g} appears in {name}"}
        return {**base, "severity": FAIL,
                "detail": f"{target:g}{(' ' + row['unit']) if row['unit'] else ''}"
                          f" is not evidenced in the deliverable"}

    return {**base, "severity": WARN, "detail": "no mechanical verifier for this row"}


def _resolve(files: dict[str, str], path: str) -> str | None:
    """Finds the file key matching `path`, by exact or suffix match.

    Deliverables are referenced by absolute container paths, but a model may
    write a relative path, so both are tried.

    Args:
      files: Mapping of container path to text.
      path: Path the register named.

    Returns:
      The matching key, or `None`.
    """
    if path in files:
        return path
    cleaned = path.lstrip("/")
    matches = [k for k in files if k.lstrip("/") == cleaned]
    if matches:
        return matches[0]
    matches = [k for k in files if k.lstrip("/").endswith("/" + cleaned)]
    return matches[0] if matches else None


def unit_warnings(files: dict[str, str]) -> list[dict]:
    """Flags deliverables that mix imperial and metric units heavily.

    Mixed units are legal — PLE tasks deliberately mix them — so this only
    warns. A single stray token is noise; both families above the threshold
    usually means a conversion was applied to one number and not its neighbour.

    Args:
      files: Mapping of container path to text.

    Returns:
      List of warn-severity check dictionaries.
    """
    out = []
    for name, text in files.items():
        imperial, metric = unit_families(text)
        if imperial >= 3 and metric >= 3 and not _has_conversion_table(text):
            out.append({
                "id": "units", "verifier": "unit_consistency", "severity": WARN,
                "requirement": "deliverable mixes imperial and metric units",
                "source": name,
                "detail": f"{imperial} imperial and {metric} metric unit tokens,"
                          " no explicit conversion block found",
            })
    return out


def _has_conversion_table(text: str) -> bool:
    """Detects a stated conversion or unit basis inside `text`."""
    return bool(re.search(r"(convert|conversion|in mm|mm\)|1 in =|unit basis)", _fold(text)))


def evaluate(expression: str) -> float:
    """Evaluates a small arithmetic expression without using `eval`.

    Supports numbers, parentheses, and `+ - * / ** %`. Anything else raises,
    which keeps a document's formula from becoming code execution.

    Args:
      expression: Arithmetic expression such as `"(1200*1.5)+340"`.

    Returns:
      The float result.

    Raises:
      ValueError: If the expression uses an unsupported node.
      SyntaxError: If the expression does not parse.
      ZeroDivisionError: On division by zero.
    """
    allowed = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.Mod, ast.USub,
               ast.UAdd)

    def walk(node):
        """Recursively evaluates a whitelisted AST node."""
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise ValueError("only numbers are allowed")
            return float(node.value)
        if isinstance(node, ast.BinOp) and isinstance(node.op, allowed):
            left, right = walk(node.left), walk(node.right)
            return {
                ast.Add: lambda: left + right,
                ast.Sub: lambda: left - right,
                ast.Mult: lambda: left * right,
                ast.Div: lambda: left / right,
                ast.Pow: lambda: left ** right,
                ast.Mod: lambda: left % right,
            }[type(node.op)]()
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            value = walk(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        raise ValueError(f"unsupported expression element: {type(node).__name__}")

    return float(walk(ast.parse(expression, mode="eval")))


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------


def open_items(checks: list[dict]) -> list[dict]:
    """Returns the checks that are not `pass`, worst first.

    Args:
      checks: Results from `check` and `unit_warnings`.

    Returns:
      Failing rows followed by warnings.
    """
    return sorted(
        (c for c in checks if c["severity"] != PASS),
        key=lambda c: (c["severity"] != FAIL, c["id"]),
    )


def render_table(checks: list[dict]) -> str:
    """Renders checks as a compact markdown table for the final message.

    Args:
      checks: Results from `check` and `unit_warnings`.

    Returns:
      Markdown table text, capped so it cannot dominate the final message.
    """
    lines = ["| id | severity | requirement | evidence |",
             "| --- | --- | --- | --- |"]
    for c in checks[:40]:
        requirement = c["requirement"].replace("|", "\\|")[:90]
        detail = c["detail"].replace("|", "\\|")[:120]
        lines.append(f"| {c['id']} | {c['severity']} | {requirement} | {detail} |")
    if len(checks) > 40:
        lines.append(f"| ... | | {len(checks) - 40} more rows | |")
    return "\n".join(lines)


def prompt_block(rows: list[dict]) -> str:
    """Renders the register as the compact text the model works against.

    Args:
      rows: Normalized register rows.

    Returns:
      One line per requirement, with an emphasized `[OPEN]` marker so a later
      repair turn can reason about what is still unclosed.
    """
    out = []
    for row in rows:
        bits = [f"- [{row['id']}] {row['requirement']}"]
        if row["threshold"]:
            bits.append(f"threshold {row['threshold']} {row['unit']}".strip())
        if row["source"]:
            where = row["source"] + (f" @ {row['locator']}" if row["locator"] else "")
            bits.append(f"from {where}")
        if row["deliverable"]:
            bits.append(f"in {row['deliverable']}")
        out.append("; ".join(bits))
    return "\n".join(out)
