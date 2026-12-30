-- Harmless look-alike: exact 3 SPEC tables (FR-015) plus an index.
CREATE TABLE decisions (
    time REAL NOT NULL,
    rule TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('sent', 'held back', 'failed')),
    delayed INTEGER NOT NULL CHECK (delayed IN (0, 1)),
    active_step INTEGER NOT NULL,
    breaks_today INTEGER NOT NULL,
    next_break REAL
);

CREATE TABLE paused_days (
    day TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('paused', 'off'))
);

CREATE TABLE current_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    active_seconds REAL NOT NULL,
    last_input REAL NOT NULL,
    last_break_end REAL NOT NULL,
    paused_until REAL,
    last_why TEXT NOT NULL
);

CREATE INDEX idx_decisions_time ON decisions (time);
