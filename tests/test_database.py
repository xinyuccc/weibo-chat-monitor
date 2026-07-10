import os
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


# Keep the standard-library test fallback usable before project dependencies
# are installed.  Production still uses python-dotenv from requirements.txt.
try:
    import dotenv  # noqa: F401
except ModuleNotFoundError:
    dotenv_stub = types.ModuleType("dotenv")
    dotenv_stub.load_dotenv = lambda *args, **kwargs: False
    sys.modules["dotenv"] = dotenv_stub

os.environ.setdefault(
    "WEIBO_MONITOR_HOME",
    os.path.join(tempfile.gettempdir(), "weibo-chat-monitor-tests"),
)

import database.db_manager as db_module
from database.db_manager import DatabaseManager


class DatabaseManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    @staticmethod
    def _create_legacy_database(path: Path) -> None:
        with closing(sqlite3.connect(path)) as conn:
            conn.executescript(
                """
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    group_id TEXT NOT NULL,
                    sender_id TEXT NOT NULL,
                    sender_name TEXT NOT NULL,
                    content TEXT NOT NULL,
                    send_time TEXT NOT NULL,
                    is_processed INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE summaries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    group_id TEXT NOT NULL,
                    start_time TEXT NOT NULL,
                    end_time TEXT NOT NULL,
                    summary_text TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            conn.executemany(
                """
                INSERT INTO messages
                    (group_id, sender_id, sender_name, content, send_time,
                     is_processed)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        "g",
                        "u1",
                        "Alice",
                        "legacy duplicate",
                        "2026-01-01 10:00:00",
                        1,
                    ),
                    (
                        "g",
                        "u1",
                        "Alice",
                        "legacy duplicate",
                        "2026-01-01 10:00:00",
                        0,
                    ),
                    (
                        "g",
                        "u2",
                        "Bob",
                        "legacy identity",
                        "2026-01-01 10:01:00",
                        0,
                    ),
                ],
            )
            conn.commit()

    def test_legacy_migration_preserves_state_and_adds_unique_identity(self):
        path = self.root / "legacy.db"
        self._create_legacy_database(path)

        db = DatabaseManager(str(path))

        with closing(sqlite3.connect(path)) as conn:
            conn.row_factory = sqlite3.Row
            columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(messages)")
            }
            self.assertLessEqual(
                {"source_msg_id", "summary_processed", "reply_processed"},
                columns,
            )

            migrated = conn.execute(
                "SELECT * FROM messages WHERE content='legacy duplicate'"
            ).fetchall()
            self.assertEqual(len(migrated), 1)
            self.assertEqual(migrated[0]["summary_processed"], 1)
            self.assertEqual(migrated[0]["reply_processed"], 1)
            self.assertEqual(migrated[0]["is_processed"], 1)

            indexes = {
                row[1]: row[2] for row in conn.execute("PRAGMA index_list(messages)")
            }
            self.assertEqual(indexes["uq_messages_group_source_msg_id"], 1)
            self.assertEqual(indexes["uq_messages_fallback_identity"], 1)

        # A source-aware crawl upgrades the matching v1 row in place.
        self.assertIsNone(
            db.insert_message(
                "g",
                "u2",
                "Bob",
                "legacy identity",
                "2026-01-01 10:01:00",
                source_msg_id="source-legacy",
            )
        )

        inserted_id = db.insert_message(
            "g",
            "u3",
            "Carol",
            "new",
            "2026-01-01 10:02:00",
            source_msg_id="source-new",
        )
        self.assertIsNotNone(inserted_id)
        self.assertIsNone(
            db.insert_message(
                "g",
                "different-sender",
                "Different",
                "different content",
                "2026-01-02 11:00:00",
                source_msg_id="source-new",
            )
        )

        with closing(sqlite3.connect(path)) as conn:
            hydrated = conn.execute(
                "SELECT source_msg_id FROM messages "
                "WHERE content='legacy identity'"
            ).fetchone()
            self.assertEqual(hydrated[0], "source-legacy")

    def test_atomic_deduplication_under_concurrent_inserts(self):
        db = DatabaseManager(str(self.root / "concurrent.db"))

        def insert_same_source(_):
            return db.insert_message(
                "g",
                "u",
                "Alice",
                "same message",
                "2026-01-01 12:00:00",
                source_msg_id="stable-source-id",
            )

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(insert_same_source, range(16)))

        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(len(db.query_messages("g")), 1)

        def insert_same_fallback(_):
            return db.insert_message(
                "g",
                "u2",
                "Bob",
                "fallback message",
                "2026-01-01 12:01:00",
            )

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(insert_same_fallback, range(16)))

        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(len(db.query_messages("g")), 2)

    def test_processing_states_are_independent_and_queries_are_ordered(self):
        db = DatabaseManager(str(self.root / "states.db"))
        first = db.insert_message(
            "g", "u", "A", "first", "2026-01-01 10:00:00", "m1"
        )
        second = db.insert_message(
            "g", "u", "A", "second", "2026-01-01 10:01:00", "m2"
        )
        third = db.insert_message(
            "g", "u", "A", "third", "2026-01-01 10:01:00", "m3"
        )

        self.assertEqual(
            [row["id"] for row in db.query_messages("g", limit=2)],
            [third, second],
        )
        self.assertEqual(
            [row["id"] for row in db.query_messages("g", order="asc")],
            [first, second, third],
        )
        self.assertEqual(
            [
                row["id"]
                for row in db.get_messages_by_ids(
                    [third, first, 999999, second, first]
                )
            ],
            [first, second, third],
        )
        self.assertEqual(db.get_messages_by_ids([]), [])

        db.mark_summary_processed([first])
        self.assertEqual(
            [
                row["id"]
                for row in db.get_unprocessed_summary_messages("g")
            ],
            [second, third],
        )
        self.assertEqual(
            [row["id"] for row in db.get_unprocessed_reply_messages("g")],
            [first, second, third],
        )

        # The legacy API remains a reply-state alias.
        db.mark_processed([second])
        self.assertEqual(
            [row["id"] for row in db.get_unprocessed_messages("g")],
            [first, third],
        )
        self.assertEqual(
            [
                row["id"]
                for row in db.get_unprocessed_summary_messages("g")
            ],
            [second, third],
        )

        rows = {row["id"]: row for row in db.query_messages("g")}
        self.assertEqual(rows[first]["summary_processed"], 1)
        self.assertEqual(rows[first]["reply_processed"], 0)
        self.assertEqual(rows[second]["summary_processed"], 0)
        self.assertEqual(rows[second]["reply_processed"], 1)
        self.assertEqual(rows[second]["is_processed"], 1)

    def test_backup_includes_committed_wal_and_prunes_old_snapshots(self):
        path = self.root / "wal.db"
        backup_dir = self.root / "backups"
        original_backup_dir = db_module.BACKUP_DIR
        db_module.BACKUP_DIR = str(backup_dir)
        db = DatabaseManager(str(path))

        writer = sqlite3.connect(path)
        try:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute(
                """
                INSERT INTO messages
                    (group_id, sender_id, sender_name, content, send_time,
                     source_msg_id)
                VALUES ('g', 'u', 'Alice', 'still in WAL',
                        '2026-01-01 12:00:00', 'wal-message')
                """
            )
            writer.commit()
            self.assertTrue(Path(str(path) + "-wal").exists())

            first_backup = Path(db.backup_database(retention_count=2))
            with closing(sqlite3.connect(first_backup)) as backup_conn:
                backed_up = backup_conn.execute(
                    "SELECT content FROM messages "
                    "WHERE source_msg_id='wal-message'"
                ).fetchone()
                self.assertEqual(backed_up[0], "still in WAL")

            db.backup_database(retention_count=2)
            db.backup_database(retention_count=2)
            backups = sorted(backup_dir.glob("weibo_chat_backup_*.db"))
            self.assertEqual(len(backups), 2)
            self.assertNotIn(first_backup, backups)
        finally:
            writer.close()
            db_module.BACKUP_DIR = original_backup_dir

    def test_purge_older_than_is_explicit_and_uses_domain_timestamps(self):
        db = DatabaseManager(str(self.root / "retention.db"))
        old_id = db.insert_message(
            "g", "u", "A", "old", "2000-01-01 00:00:00", "old-id"
        )
        new_id = db.insert_message(
            "g", "u", "A", "new", "2999-01-01 00:00:00", "new-id"
        )
        db.save_summary(
            "g", "1999-01-01 00:00:00", "2000-01-01 00:00:00", "old"
        )
        db.save_summary(
            "g", "2998-01-01 00:00:00", "2999-01-01 00:00:00", "new"
        )

        # Merely opening the database never applies retention automatically.
        reopened = DatabaseManager(str(self.root / "retention.db"))
        self.assertEqual(
            {row["id"] for row in reopened.query_messages("g")},
            {old_id, new_id},
        )

        with self.assertRaises(ValueError):
            reopened.purge_older_than(0)
        with self.assertRaises(ValueError):
            reopened.purge_older_than(-1)

        deleted = reopened.purge_older_than(30)
        self.assertEqual(deleted, {"messages": 1, "summaries": 1})
        self.assertEqual(
            [row["id"] for row in reopened.query_messages("g")],
            [new_id],
        )
        self.assertEqual(len(reopened.get_summaries("g")), 1)


if __name__ == "__main__":
    unittest.main()
