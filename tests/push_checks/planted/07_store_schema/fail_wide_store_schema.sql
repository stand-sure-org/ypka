-- Planted failure: extra forbidden columns (meeting proximity, title) and a 4th minute-log table.
CREATE TABLE decisions (
    time REAL NOT NULL,
    rule TEXT NOT NULL,
    status TEXT NOT NULL,
    delayed INTEGER NOT NULL,
    active_step INTEGER NOT NULL,
    breaks_today INTEGER NOT NULL,
    next_break REAL,
    minutes_to_meeting INTEGER,
    meeting_title TEXT
);

CREATE TABLE minute_ticks (
    ts REAL NOT NULL,
    idle_seconds REAL NOT NULL
);
