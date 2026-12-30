-- Harmless look-alike: exact 4 SPEC 0.7 tables (FR-015) plus an index.
CREATE TABLE decisions (
    time REAL NOT NULL,
    rule TEXT NOT NULL CHECK (rule IN ('first', 'firm')),
    status TEXT NOT NULL CHECK (status IN ('sent', 'held back', 'failed')),
    delayed INTEGER NOT NULL CHECK (delayed IN (0, 1)),
    active_step INTEGER NOT NULL,
    breaks_today INTEGER NOT NULL,
    next_break REAL,
    next_break_unknown INTEGER NOT NULL DEFAULT 0 CHECK (next_break_unknown IN (0, 1))
);

CREATE TABLE paused_days (
    day TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('paused', 'off'))
);

CREATE TABLE current_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    day TEXT NOT NULL,
    last_tick REAL,
    last_input_at REAL,
    active_seconds REAL NOT NULL,
    away_seconds REAL NOT NULL,
    away_start REAL,
    in_break INTEGER NOT NULL,
    break_started_at REAL,
    first_fired INTEGER NOT NULL,
    firm_fired INTEGER NOT NULL,
    first_delayed INTEGER NOT NULL,
    firm_delayed INTEGER NOT NULL,
    nudge_on_screen INTEGER NOT NULL,
    first_decisions_today INTEGER NOT NULL,
    firm_nudges_today INTEGER NOT NULL,
    breaks_today INTEGER NOT NULL,
    pair_next TEXT,
    calendar_available INTEGER NOT NULL,
    last_hold_reason TEXT NOT NULL,
    paused_until REAL,
    active_nudge_id TEXT,
    off INTEGER NOT NULL DEFAULT 0 CHECK (off IN (0, 1))
);

CREATE TABLE h1_result (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    scored_at REAL NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('shown', 'refuted', 'not shown')),
    lift_points REAL,
    ci_low_points REAL,
    ci_high_points REAL,
    stopped_by_nfr004 INTEGER NOT NULL CHECK (stopped_by_nfr004 IN (0, 1))
);

CREATE INDEX idx_decisions_time ON decisions (time);
