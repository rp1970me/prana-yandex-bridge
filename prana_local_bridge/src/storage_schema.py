# FILE_BUILD: bld-20270102T0656Z-7d3e1a5c | prana_local_bridge/src/storage_schema.py
import sqlite3
from pathlib import Path

from storage_helpers import _utc_now

SCHEMA_VERSION = 6
SCHEMA_BACKUP_KEEP = 5


class _SchemaMixin:
    def get_schema_version(self) -> int:
        with self._lock:
            conn = self._get_conn()
            row = conn.execute("PRAGMA user_version").fetchone()
            return int(row[0]) if row else 0

    def _create_base_tables_locked(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS local_settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS prana_device_states (
                device_id TEXT PRIMARY KEY,
                device_name TEXT,
                prana_ha_device_id TEXT,
                prana_ha_device_name TEXT,
                sensor_ha_device_id TEXT,
                sensor_ha_device_name TEXT,
                auto_co2 INTEGER,
                vacation_mode INTEGER,
                mini_heater INTEGER,
                is_on INTEGER,
                speed TEXT,
                co2_ppm REAL,
                co2_level TEXT,
                temperature REAL,
                humidity REAL,
                defrost INTEGER,
                entity_mapping_json TEXT,
                last_command_at TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS prana_telemetry_points (
                device_id TEXT NOT NULL,
                ts TEXT NOT NULL,
                device_name TEXT,
                co2_ppm REAL,
                temperature_c REAL,
                humidity_pct REAL,
                target_speed TEXT,
                applied_speed TEXT,
                is_on INTEGER,
                mini_heater INTEGER,
                defrost INTEGER,
                status TEXT,
                expires_at TEXT,
                PRIMARY KEY (device_id, ts)
            );

            CREATE INDEX IF NOT EXISTS idx_prana_telemetry_expires
                ON prana_telemetry_points (expires_at);

            CREATE TABLE IF NOT EXISTS prana_co2_regulation_rules (
                device_id TEXT PRIMARY KEY,
                device_name TEXT,
                profile_id TEXT,
                auto_co2 INTEGER,
                predictive_enabled INTEGER,
                yellow_ppm REAL,
                red_ppm REAL,
                black_ppm REAL,
                hysteresis_ppm REAL,
                window_minutes INTEGER,
                look_ahead_minutes INTEGER,
                min_r2 REAL,
                min_slope_ppm_h REAL,
                min_hold_minutes INTEGER,
                min_points INTEGER,
                ignore_negative_slope INTEGER,
                speed_green TEXT,
                speed_yellow TEXT,
                speed_red TEXT,
                speed_black TEXT,
                window_start TEXT,
                window_end TEXT,
                manual_run INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT,
                FOREIGN KEY(profile_id) REFERENCES prana_room_profiles(profile_id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS prana_co2_lookahead_state (
                device_id TEXT PRIMARY KEY,
                hold_until TEXT,
                window_reset_at TEXT,
                last_predictive_at TEXT,
                last_slope_ppm_h REAL,
                last_r2 REAL,
                last_predicted_co2 REAL,
                last_eff_co2 REAL,
                last_target_speed TEXT,
                window_override_mode TEXT,
                window_override_until TEXT,
                pending_window_off INTEGER NOT NULL DEFAULT 0,
                device_unavailable_since TEXT,
                window_end_reached_at TEXT,
                window_exit_handled_at TEXT,
                window_exit_status TEXT NOT NULL DEFAULT '',
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS prana_room_profiles (
                profile_id TEXT PRIMARY KEY,
                profile_name TEXT,
                description TEXT,
                auto_co2 INTEGER,
                predictive_enabled INTEGER,
                yellow_ppm REAL,
                red_ppm REAL,
                black_ppm REAL,
                hysteresis_ppm REAL,
                window_minutes INTEGER,
                look_ahead_minutes INTEGER,
                min_r2 REAL,
                min_slope_ppm_h REAL,
                min_hold_minutes INTEGER,
                min_points INTEGER,
                ignore_negative_slope INTEGER,
                speed_green TEXT,
                speed_yellow TEXT,
                speed_red TEXT,
                speed_black TEXT,
                window_start TEXT,
                window_end TEXT,
                manual_run INTEGER NOT NULL DEFAULT 0,
                created_at TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS trusted_controllers (
                kid TEXT PRIMARY KEY,
                pubkey_b64 TEXT NOT NULL,
                allowed_cidrs_json TEXT NOT NULL,
                label TEXT,
                controller_ip TEXT,
                expires_at TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auth_jti_replay (
                jti TEXT PRIMARY KEY,
                expires_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auth_handoff_tickets (
                ticket TEXT PRIMARY KEY,
                kid TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auth_pair_codes (
                code TEXT PRIMARY KEY,
                expires_at INTEGER NOT NULL,
                used INTEGER NOT NULL DEFAULT 0
            );
            """
        )

    def _backup_before_migration_locked(self, conn: sqlite3.Connection, from_version: int) -> Path | None:
        if str(self.db_path) == ":memory:":
            return None
        src_path = Path(self.db_path)
        if not src_path.exists():
            return None
        bak_dir = src_path.parent / "backups"
        bak_dir.mkdir(parents=True, exist_ok=True)
        ts_tag = _utc_now().strftime("%Y%m%dT%H%M%SZ")
        bak_path = bak_dir / f"{src_path.stem}_pre_v{SCHEMA_VERSION}_from_v{from_version}_{ts_tag}.db"
        bak_conn = sqlite3.connect(str(bak_path), timeout=15.0)
        try:
            conn.backup(bak_conn)
            bak_conn.commit()
        finally:
            bak_conn.close()
        existing_baks = sorted(
            bak_dir.glob(f"{src_path.stem}_pre_v*.db"),
            key=lambda p: (p.stat().st_mtime, p.name),
            reverse=True,
        )
        for old_bak in existing_baks[SCHEMA_BACKUP_KEEP:]:
            try:
                old_bak.unlink()
            except OSError:
                pass
        return bak_path

    def _migrate_v0_to_v1_locked(self, conn: sqlite3.Connection) -> None:
        self._create_base_tables_locked(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(prana_device_states)").fetchall()}
        if "defrost" not in cols:
            conn.execute("ALTER TABLE prana_device_states ADD COLUMN defrost INTEGER;")
        if "entity_mapping_json" not in cols:
            conn.execute("ALTER TABLE prana_device_states ADD COLUMN entity_mapping_json TEXT;")
        for tbl in ("prana_co2_regulation_rules", "prana_room_profiles"):
            t_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            if "auto_co2" not in t_cols:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN auto_co2 INTEGER;")
            if "black_ppm" not in t_cols:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN black_ppm REAL;")
            if "speed_black" not in t_cols:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN speed_black TEXT;")

    def _migrate_v1_to_v2_locked(self, conn: sqlite3.Connection) -> None:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(prana_co2_lookahead_state)").fetchall()}
        if "pending_window_off" not in cols:
            conn.execute("ALTER TABLE prana_co2_lookahead_state ADD COLUMN pending_window_off INTEGER NOT NULL DEFAULT 0;")
        if "device_unavailable_since" not in cols:
            conn.execute("ALTER TABLE prana_co2_lookahead_state ADD COLUMN device_unavailable_since TEXT;")

    def _migrate_v2_to_v3_locked(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS trusted_controllers (
                kid TEXT PRIMARY KEY,
                pubkey_b64 TEXT NOT NULL,
                allowed_cidrs_json TEXT NOT NULL,
                label TEXT,
                controller_ip TEXT,
                expires_at TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_jti_replay (
                jti TEXT PRIMARY KEY,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_handoff_tickets (
                ticket TEXT PRIMARY KEY,
                kid TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_pair_codes (
                code TEXT PRIMARY KEY,
                expires_at INTEGER NOT NULL,
                used INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        tc_cols = {r[1] for r in conn.execute("PRAGMA table_info(trusted_controllers)").fetchall()}
        if "controller_ip" not in tc_cols:
            conn.execute("ALTER TABLE trusted_controllers ADD COLUMN controller_ip TEXT;")

    def _migrate_v3_to_v4_locked(self, conn: sqlite3.Connection) -> None:
        ap_cols = {r[1] for r in conn.execute("PRAGMA table_info(auth_pair_codes)").fetchall()}
        if not ap_cols or "used" not in ap_cols or "code" not in ap_cols:
            conn.execute("DROP TABLE IF EXISTS auth_pair_codes;")
            conn.execute(
                """
                CREATE TABLE auth_pair_codes (
                    code TEXT PRIMARY KEY,
                    expires_at INTEGER NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0
                );
                """
            )

    def _migrate_v4_to_v5_locked(self, conn: sqlite3.Connection) -> None:
        ht_cols = {r[1] for r in conn.execute("PRAGMA table_info(auth_handoff_tickets)").fetchall()}
        if not ht_cols or "ticket" not in ht_cols:
            conn.execute("DROP TABLE IF EXISTS auth_handoff_tickets;")
            conn.execute(
                """
                CREATE TABLE auth_handoff_tickets (
                    ticket TEXT PRIMARY KEY,
                    kid TEXT NOT NULL,
                    expires_at INTEGER NOT NULL
                );
                """
            )

    def _ensure_post_migration_columns_locked(self, conn: sqlite3.Connection) -> None:
        tbls = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "prana_co2_regulation_rules" in tbls:
            r_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(prana_co2_regulation_rules)").fetchall()}
            if "manual_run" not in r_cols:
                conn.execute("ALTER TABLE prana_co2_regulation_rules ADD COLUMN manual_run INTEGER NOT NULL DEFAULT 0;")
        if "prana_room_profiles" in tbls:
            p_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(prana_room_profiles)").fetchall()}
            if "manual_run" not in p_cols:
                conn.execute("ALTER TABLE prana_room_profiles ADD COLUMN manual_run INTEGER NOT NULL DEFAULT 0;")
        if "prana_co2_lookahead_state" in tbls:
            lh_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(prana_co2_lookahead_state)").fetchall()}
            if "window_end_reached_at" not in lh_cols:
                conn.execute("ALTER TABLE prana_co2_lookahead_state ADD COLUMN window_end_reached_at TEXT;")
            if "window_exit_handled_at" not in lh_cols:
                conn.execute("ALTER TABLE prana_co2_lookahead_state ADD COLUMN window_exit_handled_at TEXT;")
            if "window_exit_status" not in lh_cols:
                conn.execute("ALTER TABLE prana_co2_lookahead_state ADD COLUMN window_exit_status TEXT NOT NULL DEFAULT '';")

    def _migrate_v5_to_v6_locked(self, conn: sqlite3.Connection) -> None:
        self._ensure_post_migration_columns_locked(conn)

    def init_schema(self) -> None:
        with self._lock:
            conn = self._get_conn()
            tbl_row = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchone()
            has_tables = bool(tbl_row and int(tbl_row[0]) > 0)
            current_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])

            if not has_tables and current_ver == 0:
                self._create_base_tables_locked(conn)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                conn.commit()
                return

            if current_ver > SCHEMA_VERSION:
                self._append_log(
                    "db_schema_version_ahead",
                    {"current_version": current_ver, "expected_version": SCHEMA_VERSION},
                    level="warn",
                )
                return

            if current_ver == SCHEMA_VERSION:
                tbls = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "prana_device_states" in tbls:
                    if "prana_co2_regulation_rules" in tbls:
                        conn.execute(
                            "DELETE FROM prana_co2_regulation_rules WHERE device_id NOT IN (SELECT device_id FROM prana_device_states)"
                        )
                        r_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(prana_co2_regulation_rules)").fetchall()}
                        if "profile_id" in r_cols and "prana_room_profiles" in tbls:
                            conn.execute(
                                "UPDATE prana_co2_regulation_rules SET profile_id = NULL WHERE profile_id IS NOT NULL AND profile_id != '' AND profile_id NOT IN (SELECT profile_id FROM prana_room_profiles)"
                            )
                    if "prana_co2_lookahead_state" in tbls:
                        conn.execute(
                            "DELETE FROM prana_co2_lookahead_state WHERE device_id NOT IN (SELECT device_id FROM prana_device_states)"
                        )
                    if "prana_telemetry_points" in tbls:
                        conn.execute(
                            "DELETE FROM prana_telemetry_points WHERE device_id NOT IN (SELECT device_id FROM prana_device_states)"
                        )
                    conn.commit()
                self._ensure_post_migration_columns_locked(conn)
                conn.commit()
                return

            bak_path = self._backup_before_migration_locked(conn, current_ver)
            if bak_path is not None:
                self._append_log(
                    "db_migration_backup_created",
                    {"from_version": current_ver, "to_version": SCHEMA_VERSION, "backup_file": str(bak_path.name)},
                )

            migrations = {
                1: self._migrate_v0_to_v1_locked,
                2: self._migrate_v1_to_v2_locked,
                3: self._migrate_v2_to_v3_locked,
                4: self._migrate_v3_to_v4_locked,
                5: self._migrate_v4_to_v5_locked,
                6: self._migrate_v5_to_v6_locked,
            }
            for target_ver in range(current_ver + 1, SCHEMA_VERSION + 1):
                fn = migrations.get(target_ver)
                if fn is None:
                    raise RuntimeError(f"Missing DB migration step for version {target_ver}")
                try:
                    if not conn.in_transaction:
                        conn.execute("BEGIN")
                    fn(conn)
                    conn.execute(f"PRAGMA user_version = {int(target_ver)}")
                    conn.commit()
                    self._append_log(
                        "db_migration_step_ok",
                        {"from_version": target_ver - 1, "to_version": target_ver},
                    )
                except Exception as exc:
                    if conn.in_transaction:
                        conn.rollback()
                    self._append_log(
                        "db_migration_failed",
                        {"target_version": target_ver, "error": str(exc)},
                        level="error",
                    )
                    raise
            self._ensure_post_migration_columns_locked(conn)
            conn.commit()

# BUILD_END: bld-20270102T0656Z-7d3e1a5c | prana_local_bridge/src/storage_schema.py | add window_end_reached_at, window_exit_handled_at, window_exit_status to prana_co2_lookahead_state
