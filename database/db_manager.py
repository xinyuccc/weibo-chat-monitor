"""SQLite persistence for chat messages, summaries, and consistent backups."""

import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from typing import Optional

from config import BACKUP_DIR, BACKUP_RETENTION_COUNT, DATABASE_PATH
from utils.helpers import ensure_dir
from utils.logger import setup_logger

logger = setup_logger()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    sender_id TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    content TEXT NOT NULL,
    send_time TEXT NOT NULL,
    source_msg_id TEXT,
    is_processed INTEGER NOT NULL DEFAULT 0,
    summary_processed INTEGER NOT NULL DEFAULT 0,
    reply_processed INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    summary_text TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_messages_group_time
    ON messages(group_id, send_time, id);

CREATE INDEX IF NOT EXISTS idx_messages_summary_processed
    ON messages(group_id, summary_processed, send_time, id);

CREATE INDEX IF NOT EXISTS idx_messages_reply_processed
    ON messages(group_id, reply_processed, send_time, id);

CREATE INDEX IF NOT EXISTS idx_messages_sender
    ON messages(sender_name, send_time, id);

CREATE UNIQUE INDEX IF NOT EXISTS uq_messages_group_source_msg_id
    ON messages(group_id, source_msg_id)
    WHERE source_msg_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_messages_fallback_identity
    ON messages(group_id, sender_id, content, send_time)
    WHERE source_msg_id IS NULL;
"""


class DatabaseManager:
    """Manage a single SQLite database.

    ``is_processed`` is retained as a compatibility mirror of
    ``reply_processed``.  New summary code must use the summary-specific
    getter and marker so the two workflows cannot consume each other's work.
    """

    def __init__(self, db_path: str = DATABASE_PATH):
        ensure_dir(os.path.dirname(db_path))
        self.db_path = db_path
        self._init_db()

    # ------------------------------------------------------------------
    # Connection and schema management
    # ------------------------------------------------------------------

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @contextmanager
    def _connect(self):
        """Yield a transactional connection and always close its file handle."""
        conn = self._get_conn()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            self._migrate_messages_schema(conn)
            self._merge_duplicate_messages(conn)
            conn.executescript(INDEX_SQL)
        logger.info("Database initialized")

    @staticmethod
    def _migrate_messages_schema(conn: sqlite3.Connection) -> None:
        """Add v2 columns in place and migrate the legacy processed flag."""
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(messages)")
        }

        if "source_msg_id" not in columns:
            conn.execute("ALTER TABLE messages ADD COLUMN source_msg_id TEXT")

        # Some pre-release databases may already lack the legacy column.  Keep
        # it so callers written against v1 continue to work.
        if "is_processed" not in columns:
            conn.execute(
                "ALTER TABLE messages ADD COLUMN is_processed "
                "INTEGER NOT NULL DEFAULT 0"
            )
            columns.add("is_processed")

        if "summary_processed" not in columns:
            conn.execute(
                "ALTER TABLE messages ADD COLUMN summary_processed "
                "INTEGER NOT NULL DEFAULT 0"
            )
            conn.execute(
                "UPDATE messages SET summary_processed="
                "CASE WHEN COALESCE(is_processed, 0) <> 0 THEN 1 ELSE 0 END"
            )

        if "reply_processed" not in columns:
            conn.execute(
                "ALTER TABLE messages ADD COLUMN reply_processed "
                "INTEGER NOT NULL DEFAULT 0"
            )
            conn.execute(
                "UPDATE messages SET reply_processed="
                "CASE WHEN COALESCE(is_processed, 0) <> 0 THEN 1 ELSE 0 END"
            )

        # Empty IDs are not stable identifiers and must follow fallback
        # deduplication semantics instead.
        conn.execute(
            "UPDATE messages SET source_msg_id=NULL WHERE source_msg_id=''"
        )
        conn.execute(
            "UPDATE messages SET summary_processed="
            "CASE WHEN COALESCE(summary_processed, 0) <> 0 THEN 1 ELSE 0 END"
        )
        conn.execute(
            "UPDATE messages SET reply_processed="
            "CASE WHEN COALESCE(reply_processed, 0) <> 0 "
            "OR COALESCE(is_processed, 0) <> 0 THEN 1 ELSE 0 END"
        )
        conn.execute(
            "UPDATE messages SET is_processed=reply_processed"
        )

    @classmethod
    def _merge_duplicate_messages(cls, conn: sqlite3.Connection) -> None:
        """Repair duplicates from v1 before creating unique indexes.

        The oldest row is retained and receives the union of both processing
        flags.  This is safe because both identities below represent the exact
        deduplication rules used by inserts.
        """
        source_groups = conn.execute(
            """
            SELECT group_id, source_msg_id, MIN(id) AS keep_id,
                   MAX(summary_processed) AS summary_processed,
                   MAX(reply_processed) AS reply_processed
            FROM messages
            WHERE source_msg_id IS NOT NULL
            GROUP BY group_id, source_msg_id
            HAVING COUNT(*) > 1
            """
        ).fetchall()
        for group in source_groups:
            cls._merge_duplicate_group(
                conn,
                group,
                "group_id=? AND source_msg_id=?",
                (group["group_id"], group["source_msg_id"]),
            )

        fallback_groups = conn.execute(
            """
            SELECT group_id, sender_id, content, send_time, MIN(id) AS keep_id,
                   MAX(summary_processed) AS summary_processed,
                   MAX(reply_processed) AS reply_processed
            FROM messages
            WHERE source_msg_id IS NULL
            GROUP BY group_id, sender_id, content, send_time
            HAVING COUNT(*) > 1
            """
        ).fetchall()
        for group in fallback_groups:
            cls._merge_duplicate_group(
                conn,
                group,
                "group_id=? AND sender_id=? AND content=? AND send_time=? "
                "AND source_msg_id IS NULL",
                (
                    group["group_id"],
                    group["sender_id"],
                    group["content"],
                    group["send_time"],
                ),
            )

    @staticmethod
    def _merge_duplicate_group(
        conn: sqlite3.Connection,
        group: sqlite3.Row,
        predicate: str,
        params: tuple,
    ) -> None:
        keep_id = group["keep_id"]
        reply_processed = int(bool(group["reply_processed"]))
        conn.execute(
            "UPDATE messages SET summary_processed=?, reply_processed=?, "
            "is_processed=? WHERE id=?",
            (
                int(bool(group["summary_processed"])),
                reply_processed,
                reply_processed,
                keep_id,
            ),
        )
        conn.execute(
            f"DELETE FROM messages WHERE {predicate} AND id<>?",
            (*params, keep_id),
        )

    # ------------------------------------------------------------------
    # Message operations
    # ------------------------------------------------------------------

    def message_exists(
        self,
        group_id: str,
        sender_id: str,
        content: str,
        send_time: str,
        source_msg_id: Optional[str] = None,
    ) -> bool:
        """Return whether the source ID (preferred) or fallback identity exists."""
        source_msg_id = self._normalize_source_msg_id(source_msg_id)
        if source_msg_id is not None:
            sql = (
                "SELECT 1 FROM messages "
                "WHERE group_id=? AND source_msg_id=? LIMIT 1"
            )
            params = (group_id, source_msg_id)
        else:
            sql = """
                SELECT 1 FROM messages
                WHERE group_id=? AND sender_id=? AND content=? AND send_time=?
                LIMIT 1
            """
            params = (group_id, sender_id, content, send_time)

        with self._connect() as conn:
            return conn.execute(sql, params).fetchone() is not None

    def insert_message(
        self,
        group_id: str,
        sender_id: str,
        sender_name: str,
        content: str,
        send_time: str,
        source_msg_id: Optional[str] = None,
    ) -> Optional[int]:
        """Atomically insert a message, returning ``None`` for a duplicate.

        A non-empty ``source_msg_id`` is the authoritative identity.  When a
        matching v1 fallback row exists, it is upgraded with that source ID
        rather than duplicated.
        """
        source_msg_id = self._normalize_source_msg_id(source_msg_id)
        with self._connect() as conn:
            # The immediate transaction serializes the legacy-row upgrade with
            # the subsequent insert.  Unique indexes provide the final guard.
            conn.execute("BEGIN IMMEDIATE")

            if source_msg_id is not None:
                existing = conn.execute(
                    "SELECT id FROM messages "
                    "WHERE group_id=? AND source_msg_id=? LIMIT 1",
                    (group_id, source_msg_id),
                ).fetchone()
                if existing is not None:
                    return None

                legacy = conn.execute(
                    """
                    SELECT id FROM messages
                    WHERE group_id=? AND sender_id=? AND content=? AND send_time=?
                      AND source_msg_id IS NULL
                    ORDER BY id ASC LIMIT 1
                    """,
                    (group_id, sender_id, content, send_time),
                ).fetchone()
                if legacy is not None:
                    conn.execute(
                        "UPDATE messages SET source_msg_id=? WHERE id=?",
                        (source_msg_id, legacy["id"]),
                    )
                    return None

                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO messages
                        (group_id, sender_id, sender_name, content, send_time,
                         source_msg_id)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        group_id,
                        sender_id,
                        sender_name,
                        content,
                        send_time,
                        source_msg_id,
                    ),
                )
            else:
                # A single write statement plus the fallback unique index
                # avoids v1's racy check-then-insert sequence.
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO messages
                        (group_id, sender_id, sender_name, content, send_time,
                         source_msg_id)
                    VALUES (?, ?, ?, ?, ?, NULL)
                    """,
                    (group_id, sender_id, sender_name, content, send_time),
                )

            return cursor.lastrowid if cursor.rowcount == 1 else None

    @staticmethod
    def _normalize_source_msg_id(source_msg_id: Optional[str]) -> Optional[str]:
        if source_msg_id is None:
            return None
        normalized = str(source_msg_id).strip()
        return normalized or None

    def _get_messages_by_processing_state(
        self,
        group_id: str,
        processed_column: str,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
    ) -> list[dict]:
        if processed_column not in {"summary_processed", "reply_processed"}:
            raise ValueError("Unknown processing state")

        sql = f"SELECT * FROM messages WHERE group_id=? AND {processed_column}=0"
        params: list[object] = [group_id]
        if start_time:
            sql += " AND send_time >= ?"
            params.append(start_time)
        if end_time:
            sql += " AND send_time <= ?"
            params.append(end_time)
        sql += " ORDER BY send_time ASC, id ASC"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def get_unprocessed_summary_messages(
        self,
        group_id: str,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
    ) -> list[dict]:
        """Return summary-pending messages in chronological order."""
        return self._get_messages_by_processing_state(
            group_id, "summary_processed", start_time, end_time
        )

    def get_summary_unprocessed_messages(
        self,
        group_id: str,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
    ) -> list[dict]:
        """Alias with the alternate natural word order."""
        return self.get_unprocessed_summary_messages(group_id, start_time, end_time)

    def get_unprocessed_reply_messages(
        self,
        group_id: str,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
    ) -> list[dict]:
        """Return reply-pending messages in chronological order."""
        return self._get_messages_by_processing_state(
            group_id, "reply_processed", start_time, end_time
        )

    def get_reply_unprocessed_messages(
        self,
        group_id: str,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
    ) -> list[dict]:
        """Alias with the alternate natural word order."""
        return self.get_unprocessed_reply_messages(group_id, start_time, end_time)

    def get_unprocessed_messages(
        self,
        group_id: str,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        processing_type: str = "reply",
    ) -> list[dict]:
        """Compatibility API; defaults to the legacy reply workflow."""
        if processing_type == "summary":
            return self.get_unprocessed_summary_messages(
                group_id, start_time, end_time
            )
        if processing_type == "reply":
            return self.get_unprocessed_reply_messages(group_id, start_time, end_time)
        raise ValueError("processing_type must be 'summary' or 'reply'")

    def _mark_processed(self, message_ids: list[int], processing_type: str) -> None:
        if not message_ids:
            return
        ids = list(dict.fromkeys(message_ids))
        if processing_type == "summary":
            assignment = "summary_processed=1"
        elif processing_type == "reply":
            assignment = "reply_processed=1, is_processed=1"
        else:
            raise ValueError("processing_type must be 'summary' or 'reply'")

        # Stay below SQLite's common 999-variable limit.
        with self._connect() as conn:
            for offset in range(0, len(ids), 900):
                chunk = ids[offset:offset + 900]
                placeholders = ",".join("?" for _ in chunk)
                conn.execute(
                    f"UPDATE messages SET {assignment} "
                    f"WHERE id IN ({placeholders})",
                    chunk,
                )

    def mark_summary_processed(self, message_ids: list[int]) -> None:
        """Mark messages consumed by the summary workflow only."""
        self._mark_processed(message_ids, "summary")

    def mark_reply_processed(self, message_ids: list[int]) -> None:
        """Mark messages consumed by the reply workflow only."""
        self._mark_processed(message_ids, "reply")

    def mark_processed(
        self,
        message_ids: list[int],
        processing_type: str = "reply",
    ) -> None:
        """Compatibility API; defaults to marking reply processing."""
        self._mark_processed(message_ids, processing_type)

    def query_messages(
        self,
        group_id: str,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        sender_name: Optional[str] = None,
        limit: int = 200,
        order: str = "desc",
    ) -> list[dict]:
        """Query messages with deterministic ordering.

        ``order='desc'`` (the default) returns newest first.  ``order='asc'``
        returns chronological order.  ``id`` is the deterministic tie-breaker.
        """
        if limit < 0:
            raise ValueError("limit must be non-negative")
        normalized_order = order.lower()
        if normalized_order not in {"asc", "desc"}:
            raise ValueError("order must be 'asc' or 'desc'")
        sql_order = normalized_order.upper()

        sql = "SELECT * FROM messages WHERE group_id=?"
        params: list[object] = [group_id]
        if start_time:
            sql += " AND send_time >= ?"
            params.append(start_time)
        if end_time:
            sql += " AND send_time <= ?"
            params.append(end_time)
        if sender_name:
            sql += " AND sender_name LIKE ?"
            params.append(f"%{sender_name}%")
        sql += f" ORDER BY send_time {sql_order}, id {sql_order} LIMIT ?"
        params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def get_messages_by_ids(self, message_ids: list[int]) -> list[dict]:
        """Return the requested existing messages in chronological order."""
        if not message_ids:
            return []
        ids = list(dict.fromkeys(message_ids))
        messages: list[dict] = []
        with self._connect() as conn:
            for offset in range(0, len(ids), 900):
                chunk = ids[offset:offset + 900]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT * FROM messages WHERE id IN ({placeholders})",
                    chunk,
                ).fetchall()
                messages.extend(dict(row) for row in rows)
        messages.sort(key=lambda row: (row["send_time"], row["id"]))
        return messages

    # ------------------------------------------------------------------
    # Summary operations
    # ------------------------------------------------------------------

    def save_summary(
        self,
        group_id: str,
        start_time: str,
        end_time: str,
        summary_text: str,
    ) -> int:
        sql = """
            INSERT INTO summaries (group_id, start_time, end_time, summary_text)
            VALUES (?, ?, ?, ?)
        """
        with self._connect() as conn:
            cursor = conn.execute(
                sql, (group_id, start_time, end_time, summary_text)
            )
            return cursor.lastrowid

    def get_summaries(self, group_id: str, limit: int = 20) -> list[dict]:
        if limit < 0:
            raise ValueError("limit must be non-negative")
        sql = """
            SELECT * FROM summaries WHERE group_id=?
            ORDER BY created_at DESC, id DESC LIMIT ?
        """
        with self._connect() as conn:
            rows = conn.execute(sql, (group_id, limit)).fetchall()
            return [dict(row) for row in rows]

    def purge_older_than(self, days: int) -> dict[str, int]:
        """Delete records older than ``days`` and return deletion counts.

        This method is intentionally opt-in: database initialization and normal
        reads never invoke it.  Message retention is based on ``send_time``;
        summary retention is based on the summarized range's ``end_time``.
        """
        if isinstance(days, bool) or not isinstance(days, int) or days <= 0:
            raise ValueError("days must be a positive integer")

        cutoff = (datetime.now() - timedelta(days=days)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        with self._connect() as conn:
            message_cursor = conn.execute(
                "DELETE FROM messages WHERE send_time < ?",
                (cutoff,),
            )
            summary_cursor = conn.execute(
                "DELETE FROM summaries WHERE end_time < ?",
                (cutoff,),
            )
            return {
                "messages": message_cursor.rowcount,
                "summaries": summary_cursor.rowcount,
            }

    # ------------------------------------------------------------------
    # Backup
    # ------------------------------------------------------------------

    def backup_database(self, retention_count: Optional[int] = None) -> str:
        """Create a consistent SQLite snapshot, including committed WAL data.

        When ``retention_count`` is provided, only that many newest backups
        created by this application are retained.
        """
        if retention_count is None:
            retention_count = BACKUP_RETENTION_COUNT
        if retention_count < 1:
            raise ValueError("retention_count must be at least 1")

        ensure_dir(BACKUP_DIR)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        backup_name = f"weibo_chat_backup_{stamp}.db"
        backup_path = os.path.join(BACKUP_DIR, backup_name)
        temporary_path = backup_path + ".tmp"

        try:
            with self._connect() as source:
                with closing(sqlite3.connect(temporary_path)) as destination:
                    source.backup(destination)
                    destination.commit()
            os.replace(temporary_path, backup_path)
        except Exception:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)
            raise

        self._prune_backups(retention_count)

        logger.info("Database backup completed")
        return backup_path

    @staticmethod
    def _prune_backups(retention_count: int) -> None:
        prefix = "weibo_chat_backup_"
        backups = [
            os.path.join(BACKUP_DIR, name)
            for name in os.listdir(BACKUP_DIR)
            if name.startswith(prefix) and name.endswith(".db")
        ]
        backups.sort(
            key=lambda path: (os.path.getmtime(path), os.path.basename(path)),
            reverse=True,
        )
        for stale_path in backups[retention_count:]:
            try:
                os.remove(stale_path)
            except OSError as exc:
                logger.warning("Unable to prune an old backup (%s)", type(exc).__name__)
