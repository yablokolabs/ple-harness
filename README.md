# ple-register

A submission harness for **Google – Agent Harness on Physical-Engineering's Last Exam** (PLE), the
85-task benchmark of long-horizon structural, civil, electrical, and mechanical engineering work.

The thesis this harness is built to test: **PLE failures are intent-retrieval failures, not reasoning
failures.** Models do the engineering arithmetic well enough; they lose points because a binding
requirement in an approval letter never reaches the memo, a value crosses from one drawing sheet to
another without its unit, or the agent declares done with a requirement still unclosed. Those are
bookkeeping failures, so the fix is bookkeeping — not more reasoning.

## How it works

Three concerns, each handled by whatever is best at it:

```
task prompt ──► 1. REGISTER (model)       every binding requirement extracted as data:
                 intake                     id, source file, sheet/clause, threshold, unit,
                 manifest + document        target deliverable, and a verifier
                 samples                    │
                                            ▼
                2. WORK (model + tools)   bash · read_file · write_file · list_files · MCP
                 register in context       builds the deliverables where the task asks
                                            │
                                            ▼
                3. CLOSURE (code)         deterministic re-check of every row against the files
                 register.check()          actually written. no model grades itself.
                                            │
                          ┌─────────────────┴─────────────────┐
                          ▼                                   ▼
                 failing rows → REPAIR round           all rows closed or rounds spent
                 fed back as new work items              → STOP GATE → done
```

Four verifiers, all of them scriptable without domain knowledge:

| verifier | what it proves |
| --- | --- |
| `file_exists` | the deliverable was written, at the path and in the format the task named |
| `number_present` | a mandated threshold actually appears in the deliverable, not just in chat |
| `arithmetic` | a stated value is reproduced by its own formula (sandboxed AST eval, no `eval`) |
| `manual` | needs a reader — reported as unverified rather than assumed done |

A `done` frame is sent only when the register closes or the repair rounds are spent, and the final
message always carries the verification table plus an **Open items** section. A stated open row scores
better than a silent omission: rubric graders read `final_message` alongside the deliverables.

## Files

| file | role |
| --- | --- |
| `serve.py` | entry point; serves `harness.solve` on `$PORT` |
| `harness.py` | intake, register, work loop, verify, repair, stop gate |
| `register.py` | register parsing, number/unit handling, verifiers, rendering |
| `taskbridge.py` | **vendored unmodified** from `google-research/ple` (Apache-2.0) — protocol v1 plumbing |
| `submission.yaml` | install/serve commands and the target `google-cloud/<id>` model |
| `tests/` | 15 unit tests + 3 end-to-end tests (mock evaluator + scripted model, real WebSocket, real filesystem) |

## Run the tests

No Docker, no dataset, and no API key are needed — the model and the evaluator are both mocked.

```bash
uv venv /tmp/plevenv --python 3.12
uv pip install --python /tmp/plevenv/bin/python -r requirements.txt
/tmp/plevenv/bin/python tests/test_register.py    # unit: parsing, numbers, verifiers
/tmp/plevenv/bin/python tests/test_e2e.py         # end-to-end: 3 scenarios
```

The end-to-end cases are the ones that matter:

1. **happy path** — the register closes and the summary says so;
2. **repair path** — an unmet requirement is caught by code, sent back, and closed;
3. **honest path** — a requirement that never gets met is reported as open instead of dropped.

## Run the real dev set

```bash
export HF_TOKEN=<your Hugging Face read token>   # accept the gated dataset terms first
uv tool install harbor==0.20.0 --with websockets
cp -r . ../ple-run && cd ../ple-check              # a clone of google-research/ple
uv run python -m kit check ../ple-run              # build, listen, smoke, MCP
uv run python eval/run.py ../ple-run               # 29 dev tasks → ../ple-run/artifacts/
uv run python -m kit artifacts ../ple-run
```

For a dev run on your own key, set `model_api` to `openai/<model>` / `gemini/<model>` /
`anthropic/<model>` locally and **switch it back to a `google-cloud/<id>` model before committing**;
the organizers allow exactly that and will re-score `artifacts/` with their own judge.

## Status

- Harness, tests, and manifest pass: `kit validate` → ok; `kit build` → bundle built;
  `serve.py` binds inside the built image and accepts a task; `kit check` passes the
  submission, build, listen, smoke and MCP steps, and stops only at the model step, which needs the
  `MODEL_PROXY_*` credentials that exist inside the evaluation environment.
- 17 register tests and 3 end-to-end tests pass.
- `artifacts/` holds four measured public dev tasks, exported by `eval/run.py`.

### Dev-set results (local model: `gemini-2.5-flash`)

| dev task | score | wall clock | input tokens | cached | output tokens | grader verdict |
| --- | --- | --- | --- | --- | --- | --- |
| `data-hall-device-takeoff` | 0.0696 | 489 s | 1,962,446 | 1,610,766 | 13,538 | partial credit |
| `roof-deck-design` | 0.0429 | 544 s | 2,253,246 | 1,933,036 | 24,157 | partial credit |
| `data-hall-mep-routing` | 0.000 | 357 s | 1,137,029 | 952,860 | 42,275 | `ERR_CLASH` (geometry) |
| `division-26-specifications` | 0.000 | 652 s | 2,520,378 | 2,146,790 | 14,746 | failed |

Mean over these four: **0.028**. Every run finished with `status: ok` — no harness errors, no
non-zero exits, no empty deliverables. These are dev-run numbers on a local model, not the
competition's `google-cloud/gemini-3.8-flash`, which is only reachable through the evaluation proxy.

## License

Apache-2.0 (`LICENSE`). `taskbridge.py` is Google LLC code, vendored unmodified — see `NOTICE`.
