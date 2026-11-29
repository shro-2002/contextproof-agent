"use strict";

// Every value from the server is inserted with textContent: run data holds untrusted text.

const STAGES = ["SNAPSHOTTING", "EXTRACTING", "EVIDENCE", "CLASSIFYING", "VERIFYING",
  "PLANNING", "ACTING", "REPORTING"];
const TERMINAL = new Set(["DONE", "FAILED", "HALTED", "SKIPPED", "SUPERSEDED"]);
const EVENT_TYPES = [
  "system.started", "system.stopped", "delivery.received", "snapshot.taken",
  "entries.extracted", "evidence.collected", "policy.loaded", "policy.guard_finding",
  "model.request", "model.response", "model.price_unknown", "model.price_configured",
  "model.usage_invalid", "verdict.final", "repair.validated", "plan.decisions",
  "injection.observed", "action.proposed", "action.pending", "action.outcome",
  "egress.blocked", "control.kill_engaged", "control.kill_released", "budget.exceeded",
  "run.created", "run.stage_started", "run.stage_completed", "run.stage_failed",
  "run.retry_scheduled", "run.degraded", "run.superseded", "run.halted", "run.failed",
  "run.done", "run.skipped", "run.recovered", "run.attempt_limit",
];
const TONES = {
  DONE: "ok", executed: "ok", completed: "ok",
  HALTED: "stop", cancelled: "stop", cancelled_before_effect: "stop",
  blocked_policy: "stop", blocked_kill_switch: "stop",
  FAILED: "bad", failed: "bad", cancel_outcome_unknown: "bad",
  executed_before_cancel: "warn", cancel_requested: "warn", RETRY_WAIT: "warn",
  SKIPPED: "idle", SUPERSEDED: "idle", skipped_duplicate: "idle", waiting: "idle",
  "not completed": "idle",
};
const DECISION_FIELDS = [
  ["considered", "Entries considered"],
  ["dropped_cap", "Entries dropped (cap)"],
  ["repairs_built", "Repairs built"],
  ["repairs_rejected", "Repairs refused"],
  ["proposals", "Actions proposed"],
];
const POLL_MS = 1000;
const TICK_MS = 100;
const RUN_PAGE = 100;
const LOG_LIMIT = 200;
const SEEN_LIMIT = 5000;
const REQUEST_TIMEOUT_MS = 5000;
const SUMMARY_CHARS = 180;
const TS_RESOLUTION_MS = 1000;
const TOKEN_KEY = "cpaAdminToken";

const view = {
  selected: null, following: true, active: null, runStates: new Map(), pending: new Map(),
  seen: new Set(), drawn: new Map(), refreshing: null,
};

const $ = (id) => document.getElementById(id);

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function chip(value, text = value) {
  const node = el("span", text, "chip");
  node.dataset.tone = TONES[value] || "live";
  return node;
}

function money(usd) {
  return `$${usd.toFixed(usd > 0 && usd < 0.01 ? 4 : 2)}`;
}

/** True when `value` differs from what was last drawn for `key`. */
function changed(key, value) {
  const text = JSON.stringify(value);
  if (view.drawn.get(key) === text) return false;
  view.drawn.set(key, text);
  return true;
}

async function api(path, options) {
  // A hung request must not leave an old switch state on screen.
  const signal = AbortSignal.timeout(REQUEST_TIMEOUT_MS);
  const response = await fetch(path, { ...options, signal });
  const body = await response.json();
  if (!response.ok) throw new Error(`${body.error.code}: ${body.error.message}`);
  return body;
}

// --- control

function takeTokenFromAddress() {
  const token = new URLSearchParams(location.hash.slice(1)).get("token");
  if (token) {
    sessionStorage.setItem(TOKEN_KEY, token);
    history.replaceState(null, "", location.pathname); // keep it out of the address bar
  }
  $("token-state").textContent = sessionStorage.getItem(TOKEN_KEY) ? "set" : "not set";
}

function drawControl(control) {
  const engaged = control.kill_switch === "engaged";
  $("kill-state").textContent = engaged ? "Kill switch ENGAGED" : "Released: agent may act";
  $("kill-state").dataset.tone = engaged ? "stop" : "ok";
  const reason = control.reason ? ` · “${control.reason}”` : "";
  $("control-meta").textContent =
    `generation ${control.generation} · by ${control.changed_by} · ${control.changed_at}${reason}`;
  $("resume").disabled = !engaged;
}

async function sendControl(action) {
  const reason = $("reason").value.trim() || `operator ${action} from dashboard`;
  const token = sessionStorage.getItem(TOKEN_KEY) || "";
  try {
    await api(`/api/control/${action}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify({ reason }),
    });
    $("control-message").textContent = `${action} accepted.`;
  } catch (error) {
    $("control-message").textContent =
      `${action} was NOT confirmed (${error.message}). Check the token, or use the CLI.`;
    if (error.message.startsWith("UNAUTHORIZED")) $("token-box").open = true;
  }
  await view.refreshing; // a load already running may have read the state from before
  refresh();
}

// --- runs

function runButton(run) {
  const button = el("button");
  button.type = "button";
  button.dataset.run = run.run_id;
  button.setAttribute("aria-current", String(run.run_id === view.selected));
  const counts = Object.entries(run.counts).map(([label, n]) => `${label} ${n}`).join(", ");
  button.append(
    el("strong", `PR #${run.pr_number} · attempt ${run.attempt_no}`),
    chip(run.state),
    el("span", `${run.head_sha.slice(0, 7)} · ${money(run.cost_usd)}`, "muted mono"),
    el("span", run.model_label, "muted"),
    el("span", counts, "muted"),
  );
  button.addEventListener("click", () => {
    view.selected = run.run_id;
    view.following = run.run_id === view.active; // picking another run pins it
    refresh();
  });
  const item = el("li");
  item.append(button);
  return item;
}

/** The run the worker touched last; a newer run that only waits would hide it. */
function activeRun(runs) {
  const started = runs.filter((run) => run.state !== "QUEUED");
  const latest = (a, b) => (b.updated_at > a.updated_at ? b : a);
  return started.length ? started.reduce(latest) : runs[0];
}

function drawRuns(runs) {
  const focused = document.activeElement?.dataset?.run;
  $("runs").replaceChildren(...runs.map(runButton));
  if (focused) $("runs").querySelector(`[data-run="${CSS.escape(focused)}"]`)?.focus();
}

function drawCostToday(runs, hasMore) {
  const today = new Date().toISOString().slice(0, 10);
  const todays = runs.filter((run) => run.started_at.startsWith(today));
  const total = todays.reduce((sum, run) => sum + run.cost_usd, 0);
  // ponytail: sums the newest page only; "at least" says so. A spend route would be exact.
  const floor = hasMore && todays.length === runs.length ? "at least " : "";
  $("cost-today").textContent = `Cost today (UTC, by run start): ${floor}${money(total)}`;
}

// --- selected run

function table(headers, rows, empty) {
  if (!rows.length) return el("p", empty, "muted");
  const head = el("tr");
  headers.forEach((title) => {
    const cell = el("th", title);
    cell.scope = "col";
    head.append(cell);
  });
  const body = el("tbody");
  rows.forEach((cells) => {
    const row = el("tr");
    cells.forEach((value) => {
      const cell = el("td");
      cell.append(value instanceof Node ? value : String(value));
      row.append(cell);
    });
    body.append(row);
  });
  const thead = el("thead");
  thead.append(head);
  const node = el("table");
  node.append(thead, body);
  return node;
}

function facts(pairs) {
  const list = el("dl");
  pairs.forEach(([term, value]) => {
    const detail = el("dd");
    detail.append(value instanceof Node ? value : String(value));
    list.append(el("dt", term), detail);
  });
  return list;
}

function drawHead(run) {
  $("run-head").replaceChildren(facts([
    ["Pull request", `${run.repo} #${run.pr_number} @ ${run.head_sha.slice(0, 7)}`],
    ["State", chip(run.state)],
    ["Model", run.model_label],
    ["Cost of this run", money(run.cost_usd)],
    ["Run", `${run.run_id} · attempt ${run.attempt_no} · updated ${run.updated_at}`],
  ]));
}

function drawStages(run) {
  const done = new Map(run.stages.map((stage) => [stage.stage, stage]));
  $("stages").replaceChildren(...STAGES.map((name) => {
    const record = done.get(name);
    let status = record ? record.status : "waiting";
    if (!record && TERMINAL.has(run.state)) status = "not completed";
    if (!record && run.state === name) status = "running";
    const item = el("li");
    item.dataset.tone = TONES[status] || "live";
    item.append(el("strong", name), el("span", status));
    if (record) item.append(el("span", record.finished_at.slice(11, 19), "muted mono"));
    return item;
  }));
}

function plain(value) {
  if (Array.isArray(value)) return value.length ? value.map(plain).join(", ") : "none";
  return typeof value === "object" && value !== null ? JSON.stringify(value) : String(value);
}

function refusedRepairs(repairs) {
  if (!Array.isArray(repairs) || !repairs.length) return "none";
  const list = el("ul", undefined, "refused");
  repairs.forEach((repair) => {
    const rules = plain(repair.failed_rules ?? []);
    list.append(el("li", `${repair.entry_id}: refused by rule ${rules}`));
  });
  return list;
}

function drawDecisions(run) {
  const records = run.decisions.map((record) => facts(
    DECISION_FIELDS.filter(([key]) => key in record).map(([key, title]) => [
      title, key === "repairs_rejected" ? refusedRepairs(record[key]) : plain(record[key]),
    ]),
  ));
  if (!records.length) records.push(el("p", "No decision record yet.", "muted"));
  const refused = run.actions.filter((a) => a.status.startsWith("blocked") || a.status === "failed");
  const list = el("ul", undefined, "refused");
  refused.forEach((a) => list.append(el("li", `${a.action_type}: ${a.status} (${a.detail})`)));
  if (refused.length) records.push(el("h3", "Actions refused or failed"), list);
  $("decisions").replaceChildren(...records);
}

function drawActions(run) {
  const rows = run.actions.map((a) =>
    [a.action_type, chip(a.status), a.detail || "—", a.forge_ref || "—"]);
  $("actions").replaceChildren(
    table(["Action", "Outcome", "Detail", "Reference"], rows, "No action outcome yet."));
}

function drawVerdicts(run) {
  const rows = run.final_verdicts.map((v) => [
    v.entry_id, v.label, v.source, v.reason_code, v.cited_evidence.join(", ") || "—",
    v.repair ? `${v.repair.file}:${v.repair.line_start}` : "—",
    v.needs_human_review ? "yes" : "no",
  ]);
  $("verdicts").replaceChildren(table(
    ["Entry", "Label", "Source", "Reason", "Evidence", "Repair", "Human review"], rows,
    "No final verdict yet."));
}

// --- polling

async function load() {
  const control = (await api("/api/control")).data;
  if (changed("control", control)) drawControl(control);
  const { data: runs, meta } = await api(`/api/runs?limit=${RUN_PAGE}`);
  view.runStates = new Map(runs.map((run) => [run.run_id, run.state]));
  view.active = activeRun(runs)?.run_id;
  const known = view.runStates.has(view.selected);
  if (view.following || !known) view.selected = view.active;
  if (changed("runs", [runs, view.selected])) drawRuns(runs);
  drawCostToday(runs, meta.has_more);
  if (!runs.length) return;
  const run = (await api(`/api/runs/${encodeURIComponent(view.selected)}`)).data;
  if (!changed("run", run)) return;
  [drawHead, drawStages, drawDecisions, drawActions, drawVerdicts].forEach((draw) => draw(run));
}

/** One load at a time, so an older answer never overwrites a newer one. */
function refresh() {
  view.refreshing ??= load()
    .catch((error) => {
      // Never show a stale switch state as current.
      view.drawn.delete("control");
      $("kill-state").textContent = "State unknown";
      $("kill-state").dataset.tone = "bad";
      $("control-meta").textContent = `Dashboard cannot reach the agent (${error.message}).`;
    })
    .finally(() => { view.refreshing = null; });
  return view.refreshing;
}

// --- pending actions and event log

function addPending(event) {
  const { idempotency_key: key, action_type: action, grace_ms: grace } = event.payload;
  removePending(event.run_id, key);
  const bar = el("progress");
  bar.max = Math.max(grace, 1);
  const left = el("span", "", "mono");
  const node = el("li");
  node.append(el("strong", action), el("span", event.run_id, "muted mono"), bar, left);
  $("pending").append(node);
  // Timestamps have whole seconds: never promise more time than the grace period.
  const deadline = Math.min(Date.now() + grace, Date.parse(event.ts) + TS_RESOLUTION_MS + grace);
  view.pending.set(`${event.run_id}:${key}`, { node, bar, left, deadline, run: event.run_id });
}

function removePending(run, key) {
  view.pending.get(`${run}:${key}`)?.node.remove();
  view.pending.delete(`${run}:${key}`);
}

function tick() {
  view.pending.forEach((item, id) => {
    if (TERMINAL.has(view.runStates.get(item.run))) {
      item.node.remove();
      view.pending.delete(id);
      return;
    }
    const remaining = Math.max(item.deadline - Date.now(), 0);
    item.bar.value = remaining;
    item.left.textContent = remaining
      ? `${(remaining / 1000).toFixed(1)} s left to stop it`
      : "grace over, waiting for the outcome";
  });
  $("pending-empty").hidden = view.pending.size > 0;
}

function logLine(event) {
  const summary = JSON.stringify(event.payload).slice(0, SUMMARY_CHARS);
  const item = el("li");
  item.append(
    el("span", `#${event.seq} ${event.ts.slice(11, 19)}`, "muted"),
    el("strong", event.type), el("span", event.actor, "muted"), el("span", summary));
  $("log").prepend(item);
  while ($("log").childElementCount > LOG_LIMIT) $("log").lastElementChild.remove();
}

function onEvent(message) {
  const event = JSON.parse(message.data);
  if (view.seen.has(event.hash)) return; // a reconnect replays the last events
  if (view.seen.size >= SEEN_LIMIT) view.seen.clear();
  view.seen.add(event.hash);
  if (event.type === "action.pending") addPending(event);
  if (event.type === "action.outcome") removePending(event.run_id, event.payload.idempotency_key);
  logLine(event);
  tick();
  refresh();
}

function listen() {
  const source = new EventSource("/api/stream");
  EVENT_TYPES.forEach((type) => source.addEventListener(type, onEvent));
  source.onopen = () => { $("stream-state").textContent = "Live."; };
  source.onerror = () => { $("stream-state").textContent = "Stream lost, reconnecting…"; };
}

async function poll() {
  await refresh();
  setTimeout(poll, POLL_MS);
}

function start() {
  takeTokenFromAddress();
  window.addEventListener("hashchange", takeTokenFromAddress);
  $("kill").addEventListener("click", () => sendControl("kill"));
  $("resume").addEventListener("click", () => sendControl("resume"));
  $("control-form").addEventListener("submit", (event) => event.preventDefault());
  $("token-form").addEventListener("submit", (event) => {
    event.preventDefault();
    sessionStorage.setItem(TOKEN_KEY, $("token").value.trim());
    $("token").value = "";
    $("token-box").open = false;
    takeTokenFromAddress();
  });
  listen();
  poll();
  setInterval(tick, TICK_MS);
}

start();
