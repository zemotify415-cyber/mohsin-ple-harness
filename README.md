# mohsin-ple-harness

Entry by **Mohsin Abid** (Kaggle: mohsinabid7) for Google's
*Agent Harness on Physical-Engineering's Last Exam* on Kaggle
(deadline 5 Jan 2027, 23:59 UTC).

An open-source autonomous agent harness paired with
`google-cloud/claude-opus-5-5`. It is built on the competition's
`custom-openai` sample submission (Apache-2.0, Google LLC; attribution
headers retained in `serve.py` / `taskbridge.py`), which already provides
MCP tool discovery, streaming, prompt-cache marks for Claude, context
compaction, retries and deadline management. This entry adds a
verification-centred workflow on top.

## Architecture

```
task ──► preflight (deterministic, no model call)
           │  workdir inventory injected into the instruction
           ▼
         worker agent  (max reasoning effort, full tools + MCP)
           │  engineering prompt: deliverable contract first, draft early,
           │  compute with code, units/codes/assumptions, validate by
           │  reopening, independent recomputation
           ▼
         deliverable check (deterministic)
           │  paths named in the instruction tested for existence
           ▼
         verifier agent (fresh conversation, read-only tools, medium effort)
           │  recomputes key numbers from inputs; replies PASS or GAPS
           ├── PASS ──────────────────────────────► done (worker summary)
           └── GAPS ─► worker fix round ─► re-verify (max 2 fix rounds)
```

Design decisions:

- **Deliverable contract first.** Graders inspect exact paths/formats, so
  the worker prompt forces extraction of the contract (paths, formats,
  required fields/units, tolerances) before any work, an early complete
  draft, and a final check against the contract.
- **Independent verification, not self-review.** The verifier starts with a
  fresh conversation (task + worker summary only), read-only tools
  (`bash`, `read_file`, and MCP tools whose names look read-only; mutating
  MCP calls are refused in code), and must recompute key numbers from the
  inputs rather than trust the worker. It replies `PASS` or a numbered
  `GAPS` list; gaps go back to the worker (same conversation, full context)
  for up to two fix rounds.
- **Deterministic checks around the model.** Before the first model call
  the harness inventories the workdir itself and injects the listing,
  saving exploration turns. After the worker finishes, file paths named in
  the instruction are extracted and tested for existence; missing ones are
  handed to the verifier and the fix round.
- **Time budgeting.** The worker gets the first 80% of the task budget;
  ~20% is reserved for verify+fix. Each verifier pass is capped at that
  share of the total budget, model streams and bash commands are cut at
  phase boundaries, and the wrap-up summary is scheduled to end before the
  reserved share begins. Short tasks (< 15 min, e.g. smoke/cancel tests)
  skip verification entirely.
- **Cost awareness.** Worker at maximum reasoning effort, verifier at
  `medium`; Claude prompt-cache marks on system prompt + newest message
  (from the sample); usage reported per call. Ranking is score-vs-cost
  Pareto, so verification spend is capped and only buys fix rounds when
  gaps are found.
- **Fail-safe.** Any preflight/verifier failure falls back to the worker's
  summary; verification can never crash or lose a finished task.
- **Context.** `COMPACT_AT_TOKENS=400000`: Opus 5.5 is large-context and
  compaction summaries lose engineering detail, so compaction is deferred;
  the sample's context-full remedy still compacts earlier if the endpoint
  window turns out smaller.

Tunables (env in `submission.yaml`): `VERIFY_SHARE` (0.20),
`MAX_FIX_ROUNDS` (2), `VERIFIER_EFFORT` (medium), `VERIFY` (1),
`VERIFY_MIN_TASK_SEC` (900), plus the sample's `MAX_OUTPUT_TOKENS`,
`COMPACT_AT_TOKENS`, `REASONING_EFFORT`.

## Files

| File | Purpose |
|---|---|
| `serve.py` | Worker/verifier/fix orchestration, prompts, preflight, tools, MCP, compaction |
| `taskbridge.py` | Competition WebSocket protocol (from the sample, unchanged) |
| `requirements.txt` | Pinned `openai` + `websockets` |
| `submission.yaml` | Model, install/serve commands, env |
| `LICENSE` | Apache-2.0 |
| `tests/` | Mock end-to-end tests (fake session + stubbed model client) |

## Running the checks / dev set

From the competition repository (`google-research/ple`), with Docker + uv
and a model proxy for local `google-cloud/*` runs
(see that repo's `docs/models.md`):

```bash
uv run python -m kit check ../my-harness
uv run python eval/run.py ../my-harness     # writes artifacts/
uv run python -m kit artifacts ../my-harness
```

## Status (honest)

- Harness v1 written and mock-tested locally (`tests/test_harness.py`:
  worker → verifier GAPS → fix → verifier PASS, immediate PASS, verifier
  failure fallback, short-task skip, path extraction, read-only MCP guard).
- **Not yet run** against the real kit/dev set: no Docker/uv or API keys on
  the build machine, so `artifacts/` has **not** been generated yet and no
  dev scores exist. That is the next phase (GitHub Actions or a Docker
  host + model proxy), after which `artifacts/` will be committed with the
  harness in one commit for the Kaggle Writeup submission.
