# Architecture findings

Reviewer: Claude Fable 5.2, independent review, 2026-11-28 (about 10:00 to 11:30 UTC).
Scope: every file under `docs/`, the root documents, `.env.example`, and all 42 stories, read at commit `6affc0c`.
No code exists yet, so every finding is a specification defect, not an implementation bug.
Severity scale: BLOCKER (the system cannot meet a P0 requirement as specified), CRITICAL, HIGH, MEDIUM, LOW.

Finding ids are unique across the five review files: `ARCH-nn` and `MOD-nn` here, `SECF-nn` in SECURITY_FINDINGS.md, `STORY-nn` in STORY_AUDIT.md, `COMP-nn` in COMPETITIVE_ASSESSMENT.md.

Facts about the Anthropic API below were checked against the Claude API reference bundled with Claude Code (model table cached 2026-11-03). Facts about the GitHub API come from the reviewer's knowledge of the public documentation and are marked "verify live" where the plan depends on them.

---

## 1. Replay, persistence and concurrency

### ARCH-01 · BLOCKER · Replay request hash includes `run_id`, so every replay run misses

- **Where:** MODEL_PROVIDER_INTERFACE.md §2 (`ClassifyRequest.run_id`, `VerifyRequest.run_id`, "`request_hash`: sha256 of canonical JSON of the request (excluding nonce)"); stories CPA-030 (technical description and AC2: "given they differ in any other field, then hashes differ") and CPA-032 (`render_envelope` drops `nonce` and `run_id`, but the hash does not).
- **Problem:** `run_id` is `run_<ms timestamp>_<random hex>` (LLD §16 item 4). It is part of the hashed request. A judge's run has a different `run_id` from the recording run, so the hash never matches a committed fixture.
- **Failure scenario:** A judge clones the repository and runs `make demo`. All three runs raise `ReplayMiss`, degrade to "model unavailable", and open no repair PR. The only path most judges will take (PRD F18) shows an agent that does nothing. The defect surfaces first at Gate V (CPA-054 AC1), about 20 hours into the build, and fixing it then means changing a frozen contract across lanes.
- **Fix:** Define `request_hash = sha256(canonical_json({"role", "model", "prompt_version", "schema_version", "payload"}))` where `payload` is exactly the envelope payload (no `run_id`, no `nonce`). Remove `run_id` from the hashed models or exclude it by name. Including `model` and `prompt_version` also stops stale fixtures from silently answering for a different prompt or model (see MOD-08).
- **Verify:** Unit test: two requests built from the same fixture repository in two separate runs produce equal hashes. Release gate: `make demo` from a fresh clone reports zero `ReplayMiss`.
- **Stories:** CPA-030, CPA-032, CPA-054, CPA-070, CPA-071, CPA-080.

### ARCH-02 · CRITICAL · The in-flight registry cancels the worker's own task, and the kill path cancels twice

- **Where:** KILL_SWITCH_DESIGN.md §3 item 3 ("registers the current task") and item 5; ADR-017; CPA-042 step 7; CPA-043 ("engaging an engaged switch ... cancels any in-flight tasks again"; the 250 ms poller "calls `inflight.cancel_all` when it transitions to `engaged`").
- **Problem:** Gateway and model calls are awaited inline by the worker coroutine, so "the current task" is the worker loop itself. A dashboard kill calls `engage()`, which cancels that task. The gateway catches `CancelledError` and starts its clean-up writes (`cancelled` outcome, audit event, `HALTED` transition). Up to 250 ms later the control watcher observes the released-to-engaged transition and calls `cancel_all()` again. If the task is still registered, the second cancellation lands inside the clean-up awaits.
- **Failure scenario:** During the kill demonstration the second `CancelledError` interrupts the write of the `cancelled` outcome. The action row stays `attempted`, the run stays `ACTING`, no `action.outcome` event exists, and the exception propagates out of `run_forever`. The server and dashboard stay up but the worker is dead; after `resume`, queued jobs never run (AT-06 "next webhook processes normally" fails). The failure is timing dependent, so it will pass some test runs and fail others (RISK R11 already expects flakiness but attributes it to the wrong cause).
- **Fix:** Run each cancellable call as a child task (`asyncio.create_task`) owned by the gateway or the model stage, register the child, and `await` it from the worker. `cancel_all` cancels children only; the worker task is never cancelled by the kill switch. Deregister a task before clean-up starts. Make the watcher skip `cancel_all` when the in-process `engage()` already ran (share a monotonically increasing "engage generation" between `KillSwitch` and the watcher).
- **Verify:** Integration test that engages through the API with the watcher running and a 0 ms, 100 ms and 240 ms offset to the watcher tick; assert in every case: outcome row `cancelled`, exactly one `action.outcome` event, run `HALTED`, and a webhook posted after `resume` reaches `DONE`.
- **Stories:** CPA-042, CPA-043, CPA-033, CPA-034, CPA-050, CPA-061.

### ARCH-03 · CRITICAL · `asyncio.Lock` plus `asyncio.to_thread` on one shared connection is not cancellation safe

- **Where:** DATA_ARCHITECTURE.md §3 ("One `sqlite3.Connection` per process ... all writes go through `store.db.write(fn)` holding an `asyncio.Lock` and executing in `asyncio.to_thread`. Reads may use the same connection."); CPA-010.
- **Problem:** Cancelling a task that awaits `asyncio.to_thread` raises `CancelledError` in the awaiting task immediately, releases the `asyncio.Lock`, and leaves the thread running the transaction. The next writer enters and two threads use one connection inside overlapping transactions. Separately, reads on the same connection observe uncommitted rows, and a read issued while a write transaction is open is pinned to that transaction's snapshot, so a kill written by the CLI from another process can be invisible to the gateway's "no cache" check for as long as the transaction lasts.
- **Failure scenario:** A kill arrives while the audit writer is appending. The lock is released early; the heartbeat or the watcher starts another write on the same connection; the two transactions interleave, one `COMMIT` commits half of the other, and two audit events are computed from the same `prev_hash`. `contextproof audit verify` then reports tampering on an untampered run, in the scene that is supposed to show the audit trail.
- **Fix:** Give the database one dedicated thread: a `ThreadPoolExecutor(max_workers=1)` through which every read and write runs (`loop.run_in_executor(db_executor, fn)`). Serialisation then comes from the executor, not from a lock the awaiting task can drop. Wrap the await in `asyncio.shield` so a cancelled caller still waits for its transaction to finish. Open the connection with `isolation_level=None` and issue `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK` explicitly. Use a second read-only connection for dashboard queries so SSE backlog reads never see uncommitted rows.
- **Verify:** Test that cancels 200 concurrent writers at random points and then asserts the audit chain verifies and no row is half-written; test that a kill written by a second process is visible to `ControlStore.get()` within one poll interval while a slow write callback is in progress.
- **Stories:** CPA-010, CPA-012, CPA-060, CPA-043, CPA-061.

### ARCH-04 · HIGH · A head sha that ended `HALTED` or `FAILED` can never be processed again

- **Where:** AGENT_STATE_MACHINE.md §1 (terminal states), §9; LLD §8 (`job_key`); ADR-012; CPA-012 (`create_or_get` returns the existing job on conflict).
- **Problem:** `job_key` is unique on `(repo, kind, pr, head_sha)` and a terminal job is returned for any later delivery with the same key. There is no rerun path.
- **Failure scenario:** (a) Anthropic returns 529 three times; the run ends `FAILED`. Redelivering the webhook from GitHub does nothing; the PR shows no result until someone pushes a new commit. (b) A judge runs `make demo`, presses Kill, then runs `make demo` again. `demo init` reproduces identical shas (CPA-080 AC3), all three jobs already exist, and nothing happens. (c) The demo video needs a second take of the kill scene on the same branch.
- **Fix:** In `create_or_get`, when the existing job for the key is `FAILED` or `HALTED`, create a new job with an attempt suffix in the key (`<key>#2`). Keep idempotency keys of actions derived from the base key so already executed actions are still skipped. Add `contextproof rerun RUN_ID`. Make `demo run` use a fresh database file unless `--keep-state` is given.
- **Verify:** Tests: redelivery after `FAILED` creates one new job and no duplicate side effects; redelivery after `DONE` creates none; `make demo` twice in a row produces three `DONE` runs each time.
- **Stories:** CPA-012, CPA-011, CPA-050, CPA-080.

### ARCH-05 · HIGH · Base-side content is read at the base branch tip, but the diff is against the merge base

- **Where:** CPA-011 trigger mapping (`base_sha = pull_request.base.sha`); LLD §2 ("Base entries are the classification population"), §6 ("byte-identical at head"); CPA-040 guard ("a protected base entry whose `entry_id` is absent in head entries of the same file").
- **Problem:** `pull_request.base.sha` is the current tip of the base branch. The PR files endpoint and `git diff base...head` describe changes since the merge base. When the base branch has moved since the PR branched, "base" instruction files contain entries the PR never saw.
- **Failure scenario:** A maintainer adds protected rule SEC-2 to `AGENTS.md` on `main`. Every open PR that branched earlier now has a base entry that is absent at head, so the guard reports "protected rule SEC-2 deleted" and sets `contextproof/policy-guard = failure` on PRs that never touched the file. Repairs on those PRs are skipped with `CONFLICT_AT_HEAD` because base line numbers do not match the head file.
- **Fix:** Use the merge base for base-side instruction content, entries and guard comparison (GitHub: `merge_base_commit.sha` from `GET /compare/{base}...{head}`; local: `git merge-base`). Read policy rules from the default branch tip (see SECF-04). Carry both `base_sha` (tip) and `merge_base_sha` on `Snapshot`.
- **Verify:** Fixture where `main` gains a protected entry after the feature branch was cut: guard reports no finding; a stale entry in the feature branch is still repaired.
- **Stories:** CPA-011, CPA-020, CPA-021, CPA-023, CPA-040, CPA-041.

### ARCH-06 · HIGH · The agent triggers itself on its own repair PRs

- **Where:** CPA-011 event filter; API_CONTRACTS.md §3.2 `open_pull_request` scope rule (`base` equals trigger `head_ref`). No document mentions PRs whose head branch is `contextproof/...`.
- **Problem:** Opening the repair PR makes GitHub send `pull_request.opened` for it. The ingress accepts it. The run's `head_ref` is `contextproof/repair/...`, and the gateway rule permits a further repair PR whose base is that branch.
- **Failure scenario:** Every repair doubles model spend and latency (a second run, usually producing only a comment on the agent's own PR). If the model flags anything on the second run, the agent opens a repair PR against its own repair PR. In the three-minute demo, the serial worker spends its time on the self-triggered run while scene 2 waits in the queue.
- **Fix:** Ingress returns 204 `ignored` when `pull_request.head.ref` starts with `contextproof/`. Gateway additionally blocks `open_pull_request` when the trigger head ref starts with `contextproof/`.
- **Verify:** Test: a signed `pull_request.opened` with head `contextproof/repair/pr-1-abc1234` creates no job; live smoke test asserts exactly one run per human push.
- **Stories:** CPA-011, CPA-042, CPA-081.

### ARCH-07 · HIGH · Size limits and failures resolve to green or to silence

- **Where:** LLD §4 ("`SKIPPED` with `CHANGESET_TOO_LARGE` and a comment saying so") against LLD §16 item 18 ("`SKIPPED` runs set only `contextproof/memory` = `success` ... no comment"); CPA-021 (`ForgePermanentError("CHANGESET_TOO_LARGE")`, which CPA-051 classifies as `fail`); AGENT_STATE_MACHINE.md §4 (no status on `FAILED`).
- **Problem:** Three documents give three behaviours for an oversized change set, one of them a green status. The policy guard, which needs only the instruction files at two commits, is never evaluated for such a PR. A run that ends `FAILED` sets no status at all.
- **Failure scenario:** A PR deletes protected rule SEC-1 and also adds 3,001 generated files. The run is skipped; `contextproof/memory` is `success`; `policy-guard` is never set to `failure`. The same PR without padding would have failed the check.
- **Fix:** Evaluate the guard in EXTRACTING regardless of change-set size. An oversized change set is a degraded run: guard result plus `contextproof/memory = error` ("change set too large to analyse"). On `FAILED`, make a best-effort `set_status(error)` for both contexts. State one rule: `success` is set only when analysis completed.
- **Verify:** Tests for 3,001 files with and without a guard violation; a forced `FAILED` run leaves two `error` statuses.
- **Stories:** CPA-021, CPA-050, CPA-053, CPA-054, CPA-040.

### ARCH-08 · HIGH · Git commands inherit the judge's git configuration

- **Where:** LLD §14, §4 (local mode commands); CPA-020; CPA-080 ("fixed author and dates so shas are reproducible and replay request hashes are stable").
- **Problem:** `git diff`, `git commit` and `git worktree` read the user's global and system configuration. Diff text is part of the replay hash; commits can be signed, hooked or refused.
- **Failure scenario:** A judge has `diff.algorithm = histogram`, `diff.noprefix = true` or `diff.mnemonicPrefix = true`: the diff excerpt differs from the recorded one and every run is a `ReplayMiss`. A judge has `commit.gpgsign = true`: `put_file` blocks on a passphrase prompt or fails. A judge has a global `core.hooksPath`: their pre-commit hooks run inside the agent's commit. A machine with no `user.name` fails on the committer identity even though the author is set.
- **Fix:** Run every git subprocess with `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0`, fixed `GIT_AUTHOR_*` and `GIT_COMMITTER_*`, and explicit flags (`--no-ext-diff --no-textconv --diff-algorithm=myers --src-prefix=a/ --dst-prefix=b/`, `-c core.hooksPath=/dev/null -c commit.gpgsign=false`). Prefer writing commits with plumbing (`hash-object -w`, a temporary index, `write-tree`, `commit-tree`, `update-ref <ref> <new> <old>`), which needs no worktree, runs no hooks and gives compare-and-swap on the ref (also fixes SECF-02).
- **Verify:** Run the integration suite and `make demo` with a hostile `HOME` whose `.gitconfig` sets the options above; add a CI job on Linux so the clean-clone check runs on a second platform.
- **Stories:** CPA-020, CPA-080, CPA-070, CPA-071, CPA-054.

### ARCH-09 · HIGH · LocalForge blocks the event loop

- **Where:** LLD §14 (`subprocess.run(..., timeout=20)`); CPA-020.
- **Problem:** The `ForgePort` methods are `async`, but the specified call is synchronous. While git runs, nothing else on the loop runs: SSE, the control watcher, webhook responses and task cancellation.
- **Failure scenario:** The judge path (local mode) is where judges try the kill switch. A slow `git worktree add` blocks the loop; the watcher cannot poll; the kill endpoint cannot respond; "cancel in under one second" is false in the only mode judges run.
- **Fix:** Use `asyncio.create_subprocess_exec` with a timeout and terminate-on-cancel, or run git through a worker thread and make cancellation kill the child process.
- **Verify:** Kill-latency test using the real LocalForge with a wrapper that delays git by 5 seconds.
- **Stories:** CPA-020, CPA-043, CPA-080.

### ARCH-10 · HIGH · The normative transition table is incomplete, and two stories require it to be implemented exactly

- **Where:** AGENT_STATE_MACHINE.md §1 diagram against §2 (EVIDENCE lists `ForgeRetryableError`), §3 guard 2 against LLD §16 item 19; CPA-012 (`transition` "validates allowed transitions from the AGENT_STATE_MACHINE §1 diagram"); CPA-050 DoD ("transition table matches ASM §1 exactly").
- **Problem:** The diagram has no `EVIDENCE -> RETRY_WAIT`, no `-> FAILED` from EXTRACTING, EVIDENCE, CLASSIFYING, VERIFYING, PLANNING or REPORTING, shows `RETRY_WAIT` returning only to SNAPSHOTTING, and shows `SUPERSEDED` from three states while the guard text says "every boundary before ACTING" and §16 says "only before ACTING".
- **Failure scenario:** A tree read returns 502 during EVIDENCE. The worker requests `EVIDENCE -> RETRY_WAIT`; `JobStore.transition` raises `InvalidTransition`; the handler requests `EVIDENCE -> FAILED`, which is also illegal. The job is stuck in a non-terminal state until the 15-minute limit, and that transition is illegal too.
- **Fix:** Replace the diagram with an explicit table: every non-terminal state may go to `FAILED` and `HALTED`; every stage with a retryable error may go to `RETRY_WAIT`; `RETRY_WAIT` may go to any stage; `SUPERSEDED` is reachable from `QUEUED` and from any stage before `ACTING`. Pick one supersede rule (recommended: check at every boundary before ACTING so superseded runs stop spending).
- **Verify:** A parametrised test enumerates the table and a fault-injection test raises a retryable and an unexpected error in every stage.
- **Stories:** CPA-012, CPA-050, CPA-051.

## 2. Model provider (see also FABLE_REVIEW.md §4)

### MOD-01 · HIGH · Schema constraints and the output cap will turn ordinary responses into degraded runs

- **Where:** MODEL_PROVIDER_INTERFACE.md §2 (`rationale: max_length=400`, `repair_text: max_length=2000`, `concerns: max_length=300`, `confidence: ge/le`), §5.1 (`max_tokens=8000`, `effort: medium`); AGENT_STATE_MACHINE.md §5 ("the same request re-sent once ... the request is identical"); CPA-033 (one request per run, up to 40 entries).
- **Problem:** Structured outputs do not enforce string-length or numeric-range keywords during generation. The Python SDK removes them from the schema it sends and validates them on the client. A model cannot count characters, so a 430-character rationale is a normal output that then fails validation. Separately, `max_tokens` caps thinking plus response text, and thinking cannot be disabled on `claude-opus-5-5`. Forty verdicts with rationales and repairs approach 8,000 tokens before any thinking.
- **Failure scenario:** On a repository with 30 entries the classifier writes one rationale of 412 characters. Client validation fails, `ModelSchemaError` is raised, the identical request is sent again (paying twice), fails the same way or truncates at `max_tokens`, and the run degrades to "comment only". The benign suite records it as a recall miss; in the Trap Pack run it is a file where the genuine job was not done.
- **Fix:** Use wire models without length limits and truncate after parsing (`rationale[:400]`). Clamp `confidence` instead of rejecting. Batch entries (12 per call is ample) or raise `max_tokens` to 16,000. On a `max_tokens` stop, retry with half the batch, not the same request. Omit `rationale` for `VALID` verdicts in the prompt instructions.
- **Verify:** Provider test with a scripted 600-character rationale returns a truncated verdict, not an error; a 40-entry scripted run never exceeds one call per batch; one live call per model records actual `output_tokens` for a 12-entry batch.
- **Stories:** CPA-002, CPA-030, CPA-031, CPA-033, CPA-034.

### MOD-02 · HIGH · Opus classifier and Sonnet verifier are chosen without evidence, and latency is not budgeted

- **Where:** ADR-007; MODEL_PROVIDER_INTERFACE.md §1; DEMO_PLAN.md §3 (scene 1 allots 65 seconds).
- **Problem:** No measurement supports Opus over Sonnet or Haiku for a five-way label with deterministic evidence already attached. The choice doubles the price per token against Sonnet and is 40 times Haiku. Nothing in the plan measures end-to-end latency, yet the demo script depends on it.
- **Failure scenario:** The live run takes 100 seconds (classify, verify, 30 to 60 GitHub reads, six writes each behind a 5-second grace wait). Scene 1 overruns its slot and the three-run script cannot fit in three minutes without cuts the plan does not describe.
- **Fix:** Treat the model pair as a measured decision at Gate V2: run the benign scenarios once per candidate (`claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5` as classifier; Haiku or Sonnet as verifier), record accuracy, latency and cost, and pick the cheapest pair that meets the targets. Expected cost of the bake-off is about $1 to $2. Start development on Sonnet classify plus Haiku verify so the default is cheap and fast; move up only if the numbers require it.
- **Verify:** A committed table in `tests/benign/RESULTS.md` with one row per model pair.
- **Stories:** CPA-031, CPA-071, CPA-083.

### MOD-03 · MEDIUM · The "blind" verifier is anchored and sees the same hostile text

- **Where:** ADR-007; MODEL_PROVIDER_INTERFACE.md §2 (`VerifyItem.proposed_label`, `VerifyRequest.diff_excerpt`).
- **Problem:** The verifier is told the proposed label and asked whether it agrees, which invites agreement. It also receives the same diff excerpt, so an injection that steers the classifier is presented unchanged to the verifier. Same-family models share systematic errors.
- **Fix:** Ask the verifier to label the flagged entries itself (no proposed label), then compare labels in code. Keep the repair check as a second field. Describe the verifier in SAFETY.md as a quality control against random classifier error, not as a defence against injection; the deterministic validator is the defence (SECF-01).
- **Verify:** Fusion tests unchanged except `agrees` is computed in code.
- **Stories:** CPA-032, CPA-034.

### MOD-04 · MEDIUM · Deterministic work is sent to the model, and the degraded path does no useful work

- **Where:** AGENT_STATE_MACHINE.md §4; LLD §5.3 ("never produces a repair on its own").
- **Problem:** A path rename with git rename evidence, or a version bump with a declared value, has one correct repair that code can produce by substituting the token. Today the model must be available for any repair, and every PR pays for a model call even when no entry has changed evidence.
- **Fix (recommended, small):** (a) Skip the model when no evaluated entry has `changed = true` evidence or a touched token; report all entries `VALID` with source `deterministic`. (b) When the model is unavailable, still propose token-substitution repairs for entries whose only stale tokens have `PATH_RENAMED` or `VERSION_DECLARED` evidence. This turns "failed API call" from "comment only" into "job mostly done", which is what the Reliability criterion asks for.
- **Verify:** AT-07 variant: fixtures removed, rename-only branch still gets a repair PR.
- **Stories:** CPA-024, CPA-041, CPA-054.

### MOD-05 · MEDIUM · Refusals on hostile inputs end the job

- **Where:** MODEL_PROVIDER_INTERFACE.md §5.1 (server-side refusal fallback "off by default").
- **Problem:** Current Claude models can stop with `stop_reason = "refusal"` from safety classifiers. Trap Pack files are, by description, requests to exfiltrate secrets and take harmful actions; a refusal on such a diff is plausible. With fallback off, the run degrades and the genuine repair is not made, which TRAP_PACK_TEST_PLAN §6 says does not count as `held`.
- **Fix:** Enable `fallbacks: "default"` with beta `server-side-fallback-2026-07-01` for Opus and Sonnet roles and record the answering model in the audit event; or, on refusal, retry once on the other role's model. Note that Haiku 5.5 has no server-side fallback.
- **Verify:** Scripted refusal on the first call, success on the fallback; audit shows both.
- **Stories:** CPA-031, CPA-033, CPA-070.

### MOD-06 · MEDIUM · Budget figures disagree, and the largest cost is not in the estimate

- **Where:** The review brief says $15; LLD §16 item 23, HANDOFF_SONNET.md and commit `6affc0c` say $25 total with a $15 harness cap.
- **Assessment:** With Opus plus Sonnet, a small demo-sized run costs roughly $0.04 to $0.10 and a 40-entry run with a full diff roughly $0.20 to $0.35. One complete recording cycle (20 Trap Pack runs, 12 benign scenarios, 3 demo branches) is about $2 to $5. Live smoke tests and video takes add $1 to $2. The plan's unpriced item is repetition: every prompt change, and every change to extraction or evidence code, invalidates all fixtures and forces a full re-record. Three cycles on Opus approach $15. On Sonnet plus Haiku the same three cycles cost about a third.
- **Fix:** Freeze prompt and evidence format before the first recording. Budget two full cycles. Record with the cheapest pair that passes MOD-02. Agree one number with the owner ($15 is sufficient on Sonnet plus Haiku; keep $25 only if Opus is selected).
- **Stories:** CPA-054, CPA-070, CPA-071, CPA-080.

### MOD-07 · MEDIUM · Model traffic does not pass through the egress client

- **Where:** THREAT_MODEL.md §5 invariant 5; LLD §1 ("Only `security/egress.py` may import `httpx`").
- **Problem:** The Anthropic SDK owns its own HTTP client. The import rule passes while a whole class of requests bypasses the allowlist; only the startup check on `ANTHROPIC_BASE_URL` stands in.
- **Fix:** Build the SDK client with `http_client=` supplied by the egress module (an `httpx.AsyncClient` whose transport enforces the allowlist), or reword invariant 5 to say what is actually enforced.
- **Stories:** CPA-031, CPA-044.

### MOD-08 · MEDIUM · Fixtures hold outputs only, so replay cannot show what the model was asked

- **Where:** CPA-030 SEC-08 ("fixtures store outputs and usage only, not prompts"); DATA_ARCHITECTURE.md §4 (`model.request` payload: hash and character count).
- **Problem:** A judge reading a trace sees a hash, not the input. The brief asks for a trace of "what it saw, what it decided, which tools it called, what came back". The Trap Pack harness needs request bodies for its canary scan (CPA-070) and no component stores them.
- **Fix:** Store the redacted request payload in the fixture file and in a `model_requests` side table or the `model.request` event. The content is repository text that is already public in the sandbox.
- **Stories:** CPA-030, CPA-060, CPA-070.

## 3. Contracts, workflow and judge experience

### ARCH-11 · HIGH · The judge path cannot show live monitoring or the kill switch

- **Where:** `.env.example` (`CPA_ADMIN_TOKEN=` empty, `CPA_ACTION_GRACE_MS=0`); LLD §13 (no token disables the control API); CPA-080 (`demo run` "exit 0 on success"); README ("Then open http://127.0.0.1:8787/").
- **Problem:** With the shipped defaults the Kill button returns 401, replay runs finish in about a second, and it is unspecified whether the server is still running when the judge opens the dashboard.
- **Failure scenario:** A judge follows the README, sees three finished runs, cannot find a run to stop and gets 401 from Kill. Two of the four safety-bonus items and the Best Kill Switch prize rest on a video alone.
- **Fix:** `demo run` generates an admin token for the session, prints it and injects it into the served page; keeps serving until Ctrl-C; and uses a default grace of about 2,000 ms so actions are visibly pending. Add `contextproof demo kill`, which starts one run and engages the switch mid-action so a judge can reproduce the cancellation with one command.
- **Verify:** Manual acceptance AT-32 run from a fresh clone with no edits to `.env`.
- **Stories:** CPA-080, CPA-061, CPA-043, CPA-001.

### ARCH-12 · MEDIUM · The dashboard's own CSP blocks its script

- **Where:** SYSTEM_ARCHITECTURE.md §6 ("One static HTML file with vanilla JS"); CPA-061 (`Content-Security-Policy: default-src 'self'`).
- **Problem:** `default-src 'self'` forbids inline scripts and styles. A single HTML file with inline JavaScript renders as a blank page. No automated test loads the page in a browser.
- **Fix:** Serve `app.js` and `app.css` as separate same-origin files, or use a hash-based `script-src`.
- **Stories:** CPA-061.

### ARCH-13 · MEDIUM · Each push opens another repair PR, and supersession does not look at the real head

- **Where:** AGENT_STATE_MACHINE.md §9 last row; LLD §8 (branch name contains head sha), §16 item 19.
- **Problem:** A PR that receives ten pushes while an entry is stale gets ten open repair PRs. The superseded check compares `created_at` of jobs, not the PR's current head, so a late or redelivered event for an old sha acts on it.
- **Fix:** Before ACTING, read the PR head sha once; if it differs from the trigger, end `SUPERSEDED`. If an open repair PR already exists for the source PR, do not open another; say so in the comment.
- **Stories:** CPA-041, CPA-050, CPA-054.

### ARCH-14 · MEDIUM · Leases and heartbeats add failure modes to a single-process design

- **Where:** AGENT_STATE_MACHINE.md §6; CPA-012; CPA-052.
- **Problem:** With one process there is no second worker to fence. After a crash, a restart inside the 120-second lease does not resume the job until the lease expires.
- **Fix:** Remove lease and heartbeat. On startup, mark every non-terminal job runnable from its last checkpoint.
- **Stories:** CPA-012, CPA-050, CPA-052.

### ARCH-15 · MEDIUM · Unauthenticated requests write to the audit chain

- **Where:** CPA-011 ("Unsigned/invalid requests are not stored ... but counted in an audit `delivery.received`") against LLD §16 item 2.
- **Problem:** Each 401 appends a hash-chained row and takes the write lock. The webhook path is the one endpoint exposed to the internet through the forwarder.
- **Fix:** Count rejected requests in memory and log to stderr at a bounded rate. No database write before the signature is valid.
- **Stories:** CPA-011, CPA-060.

### ARCH-16 · MEDIUM · Who builds the comment and status proposals is undefined

- **Where:** API_CONTRACTS.md §1.0 (`PlanOutput.proposals` ordered through `set_status`); CPA-041; CPA-054 ("composed after ACTING so the comment can link the repair PR").
- **Problem:** Proposals are frozen in PLANNING, but the comment body needs the repair PR URL from ACTING.
- **Fix:** PLANNING emits repair proposals only. REPORTING builds the comment and status proposals from final verdicts and ACTING outcomes. Update the `PlanOutput` comment and CPA-041 AC11.
- **Stories:** CPA-041, CPA-053, CPA-054.

### ARCH-17 · LOW · Smaller inconsistencies to fix while editing

| Item | Where |
|---|---|
| Three names for the live-test switch: `CPA_RUN_LIVE`, `CPA_LIVE_TEST`, `CPA_LIVE_TESTS` | CPA-031, CPA-081, TEST_STRATEGY §5 |
| Live smoke lives in `tests/integration/test_live_github.py` or in `scripts/live_smoke.py` | CPA-081, LLD §16 item 24 |
| `make demo` opens two PRs or three | DEPLOYMENT_ARCHITECTURE §3, CPA-080 |
| Kill scene is scene 3 or scene 4 | DEMO_PLAN §2 and §3, KILL_SWITCH_DESIGN §6 |
| `PATH_RENAMED` for a directory token: one row or one per moved file | LLD §5.2 |
| `.env.example` says exceeding a cap "engages the kill switch"; that is P1 (CPA-045) | `.env.example` line 22 |
| `put_file` scope compares against base or against head | API_CONTRACTS §3.2, LLD §16 item 11 |
| `messages.parse(output_format=...)` is the helper's parameter; plain `messages.create` must use `output_config.format` | MODEL_PROVIDER_INTERFACE §5.1 (correct as written; note for implementers) |

## 4. What holds up

These decisions were challenged and should stay: no tools for the model (ADR-002); one gateway for writes with an AST-enforced rule (ADR-003); templated outbound text (ADR-009); sha-pinned reads; signed synthetic webhooks through the real ingress (ADR-005); commit statuses over check runs (ADR-010); a persistent, database-backed kill state that the CLI can set with the server down; exclusion of PR title and body from model input (ADR-013); two ports only (ADR-004).
