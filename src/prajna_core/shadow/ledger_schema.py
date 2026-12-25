"""One canonical SQLite schema for existing Shadow reader/writer namespaces."""

import sqlite3
from contextlib import closing


def initialize_shadow_ledger_schema(db, *, pending_real, rehearsal_controls, named_controls, forward_drill):
        session_schema = """
                CREATE TABLE IF NOT EXISTS sessions (
                    day TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS no_rewrite BEFORE UPDATE ON sessions
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow day'); END;
                CREATE TRIGGER IF NOT EXISTS no_erase BEFORE DELETE ON sessions
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow day'); END;
            """
        if pending_real:
            pending_schema = """CREATE TABLE IF NOT EXISTS pending_forward_identity (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pending_forward_approval (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pending_forward_revocation (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pending_forward_data_grants (
                    authorization_id TEXT PRIMARY KEY NOT NULL, purpose TEXT NOT NULL CHECK
                        (purpose IN ('personal_real_forward_data_only','personal_real_forward_historical_warmup_only')),
                    fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pending_forward_data_revoked (
                    authorization_id TEXT PRIMARY KEY NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS real_forward_activation (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS real_forward_openings (
                    day TEXT PRIMARY KEY NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS real_forward_closings (
                    day TEXT PRIMARY KEY NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS no_pending_session_insert BEFORE INSERT ON sessions
                WHEN NOT EXISTS (SELECT 1 FROM real_forward_activation)
                    OR NOT EXISTS (SELECT 1 FROM real_forward_closings WHERE day=NEW.day)
                BEGIN SELECT RAISE(ABORT, 'Pending account cannot execute a session'); END;
                CREATE TRIGGER IF NOT EXISTS no_unactivated_real_opening BEFORE INSERT ON real_forward_openings
                WHEN NOT EXISTS (SELECT 1 FROM real_forward_activation)
                BEGIN SELECT RAISE(ABORT, 'Real opening requires activation'); END;
                CREATE TRIGGER IF NOT EXISTS no_unopened_real_closing BEFORE INSERT ON real_forward_closings
                WHEN NOT EXISTS (SELECT 1 FROM real_forward_openings WHERE day=NEW.day)
                BEGIN SELECT RAISE(ABORT, 'Real closing requires opening'); END;
                """
            trigger_sql = []
            for table in ("pending_forward_identity", "pending_forward_approval", "pending_forward_revocation",
                          "pending_forward_data_grants", "pending_forward_data_revoked",
                          "real_forward_activation", "real_forward_openings", "real_forward_closings"):
                trigger_sql.append(f"""CREATE TRIGGER IF NOT EXISTS no_{table}_rewrite BEFORE UPDATE ON {table}
                    BEGIN SELECT RAISE(ABORT, 'Immutable pending forward authority'); END;
                    CREATE TRIGGER IF NOT EXISTS no_{table}_erase BEFORE DELETE ON {table}
                    BEGIN SELECT RAISE(ABORT, 'Immutable pending forward authority'); END;
                    """)
            # A first interruption cannot expose a half-created authority
            # schema; a genuine empty database can be recovered by a fresh,
            # explicitly confirmed opening.
            db.executescript("BEGIN EXCLUSIVE;" + session_schema + pending_schema + "".join(trigger_sql) + "COMMIT;")
            return
        db.executescript(session_schema)
        if rehearsal_controls:
            db.execute("""CREATE TABLE IF NOT EXISTS control (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), paused INTEGER NOT NULL CHECK (paused IN (0,1))
                )""")
        if named_controls:
            db.executescript("""CREATE TABLE IF NOT EXISTS account_approval (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS named_account_identity (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS no_identity_rewrite BEFORE UPDATE ON named_account_identity
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow account identity'); END;
                CREATE TRIGGER IF NOT EXISTS no_identity_erase BEFORE DELETE ON named_account_identity
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow account identity'); END;
                CREATE TABLE IF NOT EXISTS named_shadow_grant (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS named_shadow_grant_revoked (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), payload TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS no_grant_rewrite BEFORE UPDATE ON named_shadow_grant
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow data grant'); END;
                CREATE TRIGGER IF NOT EXISTS no_grant_erase BEFORE DELETE ON named_shadow_grant
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow data grant'); END;
                CREATE TRIGGER IF NOT EXISTS no_grant_revocation_rewrite BEFORE UPDATE ON named_shadow_grant_revoked
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow data grant revocation'); END;
                CREATE TRIGGER IF NOT EXISTS no_grant_revocation_erase BEFORE DELETE ON named_shadow_grant_revoked
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow data grant revocation'); END;
                CREATE TRIGGER IF NOT EXISTS no_approval_rewrite BEFORE UPDATE ON account_approval
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow account approval'); END;
                CREATE TRIGGER IF NOT EXISTS no_approval_erase BEFORE DELETE ON account_approval
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow account approval'); END;
                """)
        if forward_drill:
            db.executescript("""CREATE TABLE IF NOT EXISTS forward_timing_attempts (
                    sequence INTEGER PRIMARY KEY, advance_id TEXT UNIQUE NOT NULL, fingerprint TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS no_forward_timing_rewrite BEFORE UPDATE ON forward_timing_attempts
                BEGIN SELECT RAISE(ABORT, 'Immutable synthetic forward timing attempt'); END;
                CREATE TRIGGER IF NOT EXISTS no_forward_timing_erase BEFORE DELETE ON forward_timing_attempts
                BEGIN SELECT RAISE(ABORT, 'Immutable synthetic forward timing attempt'); END;
                """)
            db.executescript("""CREATE TABLE IF NOT EXISTS forward_economic_attempts (
                day TEXT PRIMARY KEY, advance_id TEXT UNIQUE NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS no_forward_economic_rewrite BEFORE UPDATE ON forward_economic_attempts
            BEGIN SELECT RAISE(ABORT, 'Immutable synthetic forward economic attempt'); END;
            CREATE TRIGGER IF NOT EXISTS no_forward_economic_erase BEFORE DELETE ON forward_economic_attempts
            BEGIN SELECT RAISE(ABORT, 'Immutable synthetic forward economic attempt'); END;
            """)

            db.executescript("""CREATE TABLE IF NOT EXISTS synthetic_phase_data_grants (
                purpose TEXT PRIMARY KEY NOT NULL CHECK (purpose IN
                    ('synthetic_forward_opening_only','synthetic_forward_historical_warmup_only','synthetic_forward_closing_only')),
                fingerprint TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS synthetic_phase_data_revocations (
                purpose TEXT PRIMARY KEY NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS synthetic_phase_activation (
                singleton INTEGER PRIMARY KEY CHECK (singleton=1), fingerprint TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS synthetic_phase_openings (
                day TEXT PRIMARY KEY NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS synthetic_phase_closings (
                day TEXT PRIMARY KEY NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                    CHECK (json_valid(payload) AND json_type(payload,'$.resume_state_digest') IS 'text')
            );
            """)
            for table in ("synthetic_phase_data_grants", "synthetic_phase_data_revocations",
                          "synthetic_phase_activation", "synthetic_phase_openings", "synthetic_phase_closings"):
                db.executescript(f"""CREATE TRIGGER IF NOT EXISTS no_{table}_rewrite BEFORE UPDATE ON {table}
                    BEGIN SELECT RAISE(ABORT, 'Immutable synthetic phase record'); END;
                    CREATE TRIGGER IF NOT EXISTS no_{table}_erase BEFORE DELETE ON {table}
                    BEGIN SELECT RAISE(ABORT, 'Immutable synthetic phase record'); END;
                    """)


def require_forward_drill_schema(db):
    """Require the exact current synthetic drill schema; never repair or migrate."""
    def schema(conn):
        return conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()
    with closing(sqlite3.connect(":memory:")) as expected:
        initialize_shadow_ledger_schema(expected, pending_real=False, rehearsal_controls=True, named_controls=True, forward_drill=True)
        if schema(db) != schema(expected):
            raise ValueError("Invalid current synthetic forward drill account schema; a new independent account is required, original unchanged")


def forward_drill_phase_activated(db):
    """Under the owner's current SQLite transaction only, never create a phase table."""
    require_forward_drill_schema(db)
    return db.execute("SELECT 1 FROM synthetic_phase_activation").fetchone() is not None
