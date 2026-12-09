-- =============================================================================
-- TaskForge ledger — SQLite schema v1
-- =============================================================================
-- Design rule (the "single spine" rule):
--   Every state mutation writes its row(s) AND appends one or more rows to
--   `event`, inside the SAME transaction. State tables are a projection that
--   keeps reads O(1); `event` is the append-only source of truth that the
--   offline consumers (Skill Evolution, Evaluation) replay.
--
--   Never write to `task` / `task_run` / `step` / `attempt` outside
--   Ledger._tx + Ledger._emit. If you do, the spine lies and the eval numbers
--   stop meaning anything.
--
-- Identity chain (see README "task_id -> checkpoint_id"):
--   task_id -> run_id -> thread_id -> checkpoint_id
--   thread_id is DERIVED, not stored-and-hoped-for:
--       thread_id = "tf-" || task_id || "-r" || run.attempt_no
--   so after a crash the worker recomputes it from the ledger and re-attaches
--   to the upstream LangGraph checkpoint namespace without any extra state.
-- =============================================================================

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- task: the unit of USER intent. Survives runs, worker restarts, and retries.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS task (
    task_id       TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    goal          TEXT NOT NULL,
    status        TEXT NOT NULL,              -- pending|running|succeeded|failed|cancelled
    tags          TEXT NOT NULL DEFAULT '[]', -- json array
    external_key  TEXT UNIQUE,                -- caller-supplied idempotency key (may be NULL)
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    finished_at   TEXT
);

-- ---------------------------------------------------------------------------
-- task_run: one execution attempt of a task. A task may have many runs
-- (rerun after failure, replay for evaluation). One run == one thread.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS task_run (
    run_id        TEXT PRIMARY KEY,
    task_id       TEXT NOT NULL REFERENCES task(task_id) ON DELETE CASCADE,
    attempt_no    INTEGER NOT NULL,           -- 1-based, per task
    status        TEXT NOT NULL,              -- pending|running|succeeded|failed|interrupted|cancelled
    thread_id     TEXT NOT NULL,              -- upstream checkpoint namespace (derived)
    plan          TEXT NOT NULL DEFAULT '[]', -- json snapshot of the plan handed to the worker
    checkpoint_id TEXT,                       -- latest checkpoint observed on thread_id
    created_at    TEXT NOT NULL,
    started_at    TEXT,
    finished_at   TEXT,
    error         TEXT,
    UNIQUE (task_id, attempt_no)
);

-- ---------------------------------------------------------------------------
-- step: a node of the plan. `status` is the scheduling state machine.
-- `attempt_count` is the number of dispatches, used for retry budgeting.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS step (
    step_id       TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL REFERENCES task_run(run_id) ON DELETE CASCADE,
    seq           INTEGER NOT NULL,           -- 1-based order in the plan
    name          TEXT NOT NULL,              -- stable identity used by depends_on
    kind          TEXT NOT NULL,              -- agent|tool|noop
    status        TEXT NOT NULL,              -- pending|ready|running|succeeded|failed|skipped
    depends_on    TEXT NOT NULL DEFAULT '[]', -- json array of step NAMES
    input         TEXT NOT NULL DEFAULT '{}', -- json
    output        TEXT,                       -- json
    attempt_count INTEGER NOT NULL DEFAULT 0,
    checkpoint_id TEXT,                       -- last successful checkpoint for this step
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    started_at    TEXT,
    finished_at   TEXT,
    error         TEXT,
    UNIQUE (run_id, seq),
    UNIQUE (run_id, name)
);

-- ---------------------------------------------------------------------------
-- attempt: one dispatch of one step. This is the row a crash leaves dirty.
-- An attempt is opened (status=running) and MUST be closed by exactly one of
-- succeeded|failed|interrupted. `recover()` sweeps open attempts on boot.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS attempt (
    attempt_id    TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL REFERENCES task_run(run_id) ON DELETE CASCADE,
    step_id       TEXT NOT NULL REFERENCES step(step_id) ON DELETE CASCADE,
    attempt_no    INTEGER NOT NULL,           -- 1-based, per step
    status        TEXT NOT NULL,              -- running|succeeded|failed|interrupted
    thread_id     TEXT NOT NULL,              -- duplicated for forensic queries
    checkpoint_in TEXT,                       -- checkpoint the attempt resumed FROM
    checkpoint_out TEXT,                      -- checkpoint the attempt produced
    output        TEXT,
    error         TEXT,
    tokens        INTEGER NOT NULL DEFAULT 0,
    duration_ms   INTEGER NOT NULL DEFAULT 0,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    UNIQUE (step_id, attempt_no)
);

-- ---------------------------------------------------------------------------
-- event: THE SPINE. Append-only, monotonically ordered, never updated.
-- Every consumer (skill evolution, evaluation, dashboards) reads it forward
-- from its own cursor. Writes never touch it directly; Ledger._emit does.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS event (
    event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    type       TEXT NOT NULL,                 -- task.created, step.started, attempt.interrupted, ...
    task_id    TEXT,
    run_id     TEXT,
    step_id    TEXT,
    attempt_id TEXT,
    payload    TEXT NOT NULL DEFAULT '{}'     -- json
);

CREATE INDEX IF NOT EXISTS idx_event_task    ON event(task_id, event_id);
CREATE INDEX IF NOT EXISTS idx_event_run     ON event(run_id, event_id);
CREATE INDEX IF NOT EXISTS idx_event_type    ON event(type, event_id);
CREATE INDEX IF NOT EXISTS idx_step_run      ON step(run_id, seq);
CREATE INDEX IF NOT EXISTS idx_attempt_step  ON attempt(step_id, attempt_no);
CREATE INDEX IF NOT EXISTS idx_run_task      ON task_run(task_id, attempt_no);

-- ---------------------------------------------------------------------------
-- consumer_cursor: where each offline consumer stopped reading the spine.
-- A consumer may replay: it is allowed to re-read, only asked to be idempotent.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS consumer_cursor (
    consumer      TEXT PRIMARY KEY,
    last_event_id INTEGER NOT NULL DEFAULT 0,
    updated_at    TEXT NOT NULL
);
