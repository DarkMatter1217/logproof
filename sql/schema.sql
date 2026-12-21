-- LogProof database schema.
-- Loaded automatically by the Postgres container on first start
-- (docker-compose mounts this file into docker-entrypoint-initdb.d).

-- Templates mined by Drain3 from the message part of each line.
-- loghub_event is filled by a cross-check against Loghub's 29 templates.
CREATE TABLE IF NOT EXISTS templates (
    template_id   INTEGER PRIMARY KEY,
    template      TEXT    NOT NULL,
    n_lines       BIGINT  NOT NULL DEFAULT 0,
    loghub_event  TEXT
);

-- One row per line of HDFS.log. line_id is the 1-based line number in the
-- file, so it never changes between runs.
CREATE TABLE IF NOT EXISTS lines (
    line_id      BIGINT    PRIMARY KEY,
    ts           TIMESTAMP NOT NULL,
    pid          INTEGER   NOT NULL,
    level        TEXT      NOT NULL,
    component    TEXT      NOT NULL,
    content      TEXT      NOT NULL,
    block_id     TEXT      NOT NULL,
    template_id  INTEGER   NOT NULL
);
CREATE INDEX IF NOT EXISTS lines_block_idx ON lines (block_id, line_id);

-- Labels from preprocessed/anomaly_label.csv, one row per block.
CREATE TABLE IF NOT EXISTS labels (
    block_id  TEXT PRIMARY KEY,
    label     TEXT NOT NULL CHECK (label IN ('Normal', 'Anomaly'))
);

-- One row per block session, built from lines and joined with labels.
CREATE TABLE IF NOT EXISTS sessions (
    block_id       TEXT      PRIMARY KEY,
    first_line_id  BIGINT    NOT NULL,
    last_line_id   BIGINT    NOT NULL,
    first_ts       TIMESTAMP NOT NULL,
    last_ts        TIMESTAMP NOT NULL,
    n_lines        INTEGER   NOT NULL,
    is_anomaly     BOOLEAN   NOT NULL,
    event_seq      INTEGER[] NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_first_ts_idx ON sessions (first_ts, first_line_id);

-- Train/test assignment for each split strategy.
CREATE TABLE IF NOT EXISTS splits (
    split_name  TEXT NOT NULL CHECK (split_name IN ('chronological', 'random')),
    block_id    TEXT NOT NULL REFERENCES sessions (block_id),
    part        TEXT NOT NULL CHECK (part IN ('train', 'test')),
    PRIMARY KEY (split_name, block_id)
);

-- One row per trained detector (also logged to MLflow).
CREATE TABLE IF NOT EXISTS detector_runs (
    run_id         TEXT        PRIMARY KEY,
    model          TEXT        NOT NULL,
    features       TEXT        NOT NULL,
    split_name     TEXT        NOT NULL,
    params         JSONB       NOT NULL,
    metrics        JSONB       NOT NULL,
    mlflow_run_id  TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Test-set predictions for each detector run.
CREATE TABLE IF NOT EXISTS predictions (
    run_id     TEXT             NOT NULL REFERENCES detector_runs (run_id) ON DELETE CASCADE,
    block_id   TEXT             NOT NULL,
    score      DOUBLE PRECISION NOT NULL,
    predicted  BOOLEAN          NOT NULL,
    PRIMARY KEY (run_id, block_id)
);

-- Every LLM call is cached so the same request is never paid for twice.
CREATE TABLE IF NOT EXISTS llm_cache (
    cache_key      TEXT        PRIMARY KEY,
    provider       TEXT        NOT NULL,
    model          TEXT        NOT NULL,
    request        JSONB       NOT NULL,
    response       TEXT        NOT NULL,
    input_tokens   INTEGER,
    output_tokens  INTEGER,
    latency_ms     INTEGER,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One explanation per session, variant and model.
-- Variants: plain, cited, cited_checked, cited_repaired.
CREATE TABLE IF NOT EXISTS explanations (
    explanation_id  BIGSERIAL   PRIMARY KEY,
    block_id        TEXT        NOT NULL,
    variant         TEXT        NOT NULL,
    provider        TEXT        NOT NULL,
    model           TEXT        NOT NULL,
    prompt_version  TEXT        NOT NULL,
    raw_output      TEXT        NOT NULL,
    valid_json      BOOLEAN     NOT NULL,
    retries         INTEGER     NOT NULL DEFAULT 0,
    input_tokens    INTEGER,
    output_tokens   INTEGER,
    latency_ms      INTEGER,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (block_id, variant, model, prompt_version)
);

-- Claims inside an explanation, with the checker's verdict.
CREATE TABLE IF NOT EXISTS claims (
    claim_id        BIGSERIAL PRIMARY KEY,
    explanation_id  BIGINT    NOT NULL REFERENCES explanations (explanation_id) ON DELETE CASCADE,
    position        INTEGER   NOT NULL,
    claim           TEXT      NOT NULL,
    cited_line_ids  BIGINT[]  NOT NULL DEFAULT '{}',
    verdict         TEXT      NOT NULL CHECK (verdict IN ('supported', 'unsupported', 'unverifiable')),
    reasons         JSONB     NOT NULL DEFAULT '[]',
    kept            BOOLEAN   NOT NULL
);

-- State of the replay worker, one row (id = 1). Read by the demo page.
CREATE TABLE IF NOT EXISTS stream_status (
    id                INTEGER          PRIMARY KEY CHECK (id = 1),
    running           BOOLEAN          NOT NULL,
    lines_read        BIGINT           NOT NULL DEFAULT 0,
    last_line_id      BIGINT,
    sessions_closed   BIGINT           NOT NULL DEFAULT 0,
    sessions_flagged  BIGINT           NOT NULL DEFAULT 0,
    rate_target       DOUBLE PRECISION,
    rate_actual       DOUBLE PRECISION,
    mean_decision_ms  DOUBLE PRECISION,
    current_log_ts    TIMESTAMP,
    started_at        TIMESTAMPTZ      NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ      NOT NULL DEFAULT now()
);

-- Sessions the replay worker has closed and scored.
CREATE TABLE IF NOT EXISTS stream_sessions (
    block_id       TEXT             PRIMARY KEY,
    first_line_id  BIGINT           NOT NULL,
    last_line_id   BIGINT           NOT NULL,
    n_lines        INTEGER          NOT NULL,
    score          DOUBLE PRECISION NOT NULL,
    flagged        BOOLEAN          NOT NULL,
    closed_log_ts  TIMESTAMP        NOT NULL,
    decision_ms    DOUBLE PRECISION NOT NULL,
    closed_at      TIMESTAMPTZ      NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS stream_sessions_flagged_idx ON stream_sessions (flagged, closed_at DESC);

-- Human judgements used to measure the checker's precision and recall.
CREATE TABLE IF NOT EXISTS hand_labels (
    claim_id         BIGINT      PRIMARY KEY REFERENCES claims (claim_id) ON DELETE CASCADE,
    supported        BOOLEAN     NOT NULL,
    labeled_by       TEXT        NOT NULL,
    note             TEXT,
    labeled_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
