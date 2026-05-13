"""
SQLite 数据库管理模块，负责聊天消息和总结的存储、查询与备份。
"""
import os
import shutil
import sqlite3
from datetime import datetime, timedelta
from typing import Optional

from config import DATABASE_PATH, BACKUP_DIR
from utils.helpers import ensure_dir, timestamp_str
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
    is_processed INTEGER DEFAULT 0,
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

CREATE INDEX IF NOT EXISTS idx_messages_group_time
    ON messages(group_id, send_time);

CREATE INDEX IF NOT EXISTS idx_messages_processed
    ON messages(is_processed);

CREATE INDEX IF NOT EXISTS idx_messages_sender
    ON messages(sender_name, send_time);
"""


class DatabaseManager:
    """SQLite 数据库管理器。"""

    def __init__(self, db_path: str = DATABASE_PATH):
        ensure_dir(os.path.dirname(db_path))
        self.db_path = db_path
        self._init_db()

    # ------------------------------------------------------------------
    # 连接管理
    # ------------------------------------------------------------------

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self) -> None:
        with self._get_conn() as conn:
            conn.executescript(SCHEMA_SQL)
        logger.info("数据库初始化完成: %s", self.db_path)

    # ------------------------------------------------------------------
    # 消息操作
    # ------------------------------------------------------------------

    def message_exists(self, group_id: str, sender_id: str, content: str, send_time: str) -> bool:
        """检查消息是否已存在，用于去重。"""
        sql = """
            SELECT COUNT(*) FROM messages
            WHERE group_id=? AND sender_id=? AND content=? AND send_time=?
        """
        with self._get_conn() as conn:
            row = conn.execute(sql, (group_id, sender_id, content, send_time)).fetchone()
            return row[0] > 0

    def insert_message(self, group_id: str, sender_id: str, sender_name: str,
                       content: str, send_time: str) -> Optional[int]:
        """
        插入一条聊天消息，已存在则跳过。

        Returns:
            新消息的 id，如果已存在返回 None
        """
        if self.message_exists(group_id, sender_id, content, send_time):
            return None

        sql = """
            INSERT INTO messages (group_id, sender_id, sender_name, content, send_time)
            VALUES (?, ?, ?, ?, ?)
        """
        with self._get_conn() as conn:
            cursor = conn.execute(sql, (group_id, sender_id, sender_name, content, send_time))
            return cursor.lastrowid

    def get_unprocessed_messages(self, group_id: str,
                                 start_time: Optional[str] = None,
                                 end_time: Optional[str] = None) -> list[dict]:
        """获取指定时间范围内未处理的群聊消息。"""
        sql = "SELECT * FROM messages WHERE group_id=? AND is_processed=0"
        params = [group_id]

        if start_time:
            sql += " AND send_time >= ?"
            params.append(start_time)
        if end_time:
            sql += " AND send_time <= ?"
            params.append(end_time)

        sql += " ORDER BY send_time ASC"

        with self._get_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def mark_processed(self, message_ids: list[int]) -> None:
        """将指定消息标记为已处理。"""
        if not message_ids:
            return
        placeholders = ",".join("?" * len(message_ids))
        sql = f"UPDATE messages SET is_processed=1 WHERE id IN ({placeholders})"
        with self._get_conn() as conn:
            conn.execute(sql, message_ids)

    def query_messages(self, group_id: str,
                       start_time: Optional[str] = None,
                       end_time: Optional[str] = None,
                       sender_name: Optional[str] = None,
                       limit: int = 200) -> list[dict]:
        """按条件查询历史消息。"""
        sql = "SELECT * FROM messages WHERE group_id=?"
        params = [group_id]

        if start_time:
            sql += " AND send_time >= ?"
            params.append(start_time)
        if end_time:
            sql += " AND send_time <= ?"
            params.append(end_time)
        if sender_name:
            sql += " AND sender_name LIKE ?"
            params.append(f"%{sender_name}%")

        sql += " ORDER BY send_time DESC LIMIT ?"
        params.append(limit)

        with self._get_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # 总结操作
    # ------------------------------------------------------------------

    def save_summary(self, group_id: str, start_time: str, end_time: str,
                     summary_text: str) -> int:
        """保存一条总结记录。"""
        sql = """
            INSERT INTO summaries (group_id, start_time, end_time, summary_text)
            VALUES (?, ?, ?, ?)
        """
        with self._get_conn() as conn:
            cursor = conn.execute(sql, (group_id, start_time, end_time, summary_text))
            return cursor.lastrowid

    def get_summaries(self, group_id: str, limit: int = 20) -> list[dict]:
        """获取最近的总结列表。"""
        sql = """
            SELECT * FROM summaries WHERE group_id=?
            ORDER BY created_at DESC LIMIT ?
        """
        with self._get_conn() as conn:
            rows = conn.execute(sql, (group_id, limit)).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # 备份
    # ------------------------------------------------------------------

    def backup_database(self) -> str:
        """备份当前数据库到 backups 目录，返回备份文件路径。"""
        ensure_dir(BACKUP_DIR)
        backup_name = f"weibo_chat_backup_{timestamp_str()}.db"
        backup_path = os.path.join(BACKUP_DIR, backup_name)
        shutil.copy2(self.db_path, backup_path)
        logger.info("数据库已备份到: %s", backup_path)
        return backup_path
