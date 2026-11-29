-- DATA_ARCHITECTURE section 2. Applied once, in one transaction, by store/migrate.py.
CREATE TABLE schema_version (version INTEGER NOT NULL);

CREATE TABLE deliveries (
  delivery_id   TEXT PRIMARY KEY,
  event         TEXT NOT NULL,
  repo          TEXT NOT NULL,
  received_at   TEXT NOT NULL,
  payload_json  TEXT NOT NULL,
  outcome       TEXT NOT NULL CHECK (outcome IN ('enqueued','duplicate','ignored','rejected')),
  job_id        TEXT REFERENCES jobs(job_id),
  received_count   INTEGER NOT NULL DEFAULT 1,
  last_received_at TEXT
);

CREATE TABLE jobs (
  job_id          TEXT PRIMARY KEY,
  job_key         TEXT NOT NULL,
  attempt_no      INTEGER NOT NULL DEFAULT 1,
  repo            TEXT NOT NULL,
  pr_number       INTEGER NOT NULL,
  trigger_json    TEXT NOT NULL,
  state           TEXT NOT NULL CHECK (state IN ('QUEUED','SNAPSHOTTING','EXTRACTING','EVIDENCE','CLASSIFYING','VERIFYING','PLANNING','ACTING','REPORTING','RETRY_WAIT','DONE','FAILED','HALTED','SKIPPED','SUPERSEDED')),
  resume_stage    TEXT,
  attempt         INTEGER NOT NULL DEFAULT 0,
  next_attempt_at TEXT,
  reason_code     TEXT,
  cost_usd        REAL NOT NULL DEFAULT 0,
  created_at      TEXT NOT NULL,
  started_at      TEXT,
  updated_at      TEXT NOT NULL,
  UNIQUE (job_key, attempt_no)
);
CREATE INDEX idx_jobs_state_next ON jobs(state, next_attempt_at);
CREATE INDEX idx_jobs_repo_pr ON jobs(repo, pr_number, created_at);

CREATE TABLE stage_results (
  job_id      TEXT NOT NULL REFERENCES jobs(job_id),
  stage       TEXT NOT NULL,
  status      TEXT NOT NULL CHECK (status IN ('completed','failed')),
  output_json TEXT NOT NULL,
  started_at  TEXT NOT NULL,
  finished_at TEXT NOT NULL,
  attempt     INTEGER NOT NULL,
  PRIMARY KEY (job_id, stage)
);

CREATE TABLE model_calls (
  call_id       TEXT PRIMARY KEY,
  job_id        TEXT NOT NULL REFERENCES jobs(job_id),
  role          TEXT NOT NULL CHECK (role IN ('classify','verify')),
  provider      TEXT NOT NULL,
  model         TEXT NOT NULL,
  request_hash  TEXT NOT NULL,
  input_tokens  INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  cost_usd      REAL NOT NULL DEFAULT 0,
  outcome       TEXT NOT NULL CHECK (outcome IN ('reserved','ok','retryable_error','permanent_error','refusal','truncated','schema_error','replay_miss','budget_exceeded','price_unknown','cancelled')),
  started_at    TEXT NOT NULL,
  finished_at   TEXT,
  dispatched    INTEGER -- NULL legacy (never rewritten), 0 reserved only, 1 handed to the SDK
);
CREATE INDEX idx_model_calls_day ON model_calls(started_at);

CREATE TABLE actions (
  idempotency_key TEXT PRIMARY KEY,
  job_id          TEXT NOT NULL REFERENCES jobs(job_id),
  action_type     TEXT NOT NULL,
  params_json     TEXT NOT NULL,
  status          TEXT NOT NULL CHECK (status IN ('attempted','executed','skipped_duplicate','blocked_policy','blocked_kill_switch','failed','cancelled','cancel_requested','cancelled_before_effect','executed_before_cancel','cancel_outcome_unknown')),
  sent            INTEGER NOT NULL DEFAULT 0,
  detail          TEXT NOT NULL DEFAULT '',
  forge_ref       TEXT,
  attempted_at    TEXT NOT NULL,
  finished_at     TEXT
);

CREATE TABLE control_state (
  id          INTEGER PRIMARY KEY CHECK (id = 1),
  kill_switch TEXT NOT NULL CHECK (kill_switch IN ('engaged','released')),
  generation  INTEGER NOT NULL DEFAULT 0,
  reason      TEXT,
  changed_at  TEXT NOT NULL,
  changed_by  TEXT NOT NULL CHECK (changed_by IN ('operator','breaker','startup'))
);

CREATE TABLE audit_events (
  seq          INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT,
  ts           TEXT NOT NULL,
  actor        TEXT NOT NULL,
  type         TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  prev_hash    TEXT NOT NULL,
  hash         TEXT NOT NULL
);
CREATE INDEX idx_audit_run ON audit_events(run_id, seq);
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;

CREATE TABLE local_pull_requests (
  pr_number   INTEGER PRIMARY KEY AUTOINCREMENT,
  repo        TEXT NOT NULL,
  head        TEXT NOT NULL,
  base        TEXT NOT NULL,
  title       TEXT NOT NULL,
  body        TEXT NOT NULL,
  state       TEXT NOT NULL DEFAULT 'open',
  opened_by   TEXT NOT NULL CHECK (opened_by IN ('human','agent')),
  created_at  TEXT NOT NULL
);
CREATE TABLE local_comments (
  comment_id  INTEGER PRIMARY KEY AUTOINCREMENT,
  repo TEXT NOT NULL, pr_number INTEGER NOT NULL, marker TEXT NOT NULL, body TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (repo, pr_number, marker)
);
CREATE TABLE local_statuses (
  repo TEXT NOT NULL, sha TEXT NOT NULL, context TEXT NOT NULL,
  state TEXT NOT NULL, description TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY (repo, sha, context)
);
