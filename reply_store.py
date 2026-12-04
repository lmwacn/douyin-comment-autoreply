import sqlite3
from time import time


class Store:
    def __init__(self, path, account):
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.account = account

    def initialize(self):
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS auto_videos (
                account TEXT NOT NULL,
                video_id TEXT NOT NULL,
                PRIMARY KEY (account, video_id)
            );
            CREATE TABLE IF NOT EXISTS comments (
                account TEXT NOT NULL,
                video_id TEXT NOT NULL,
                comment_id TEXT NOT NULL,
                text TEXT NOT NULL,
                state TEXT NOT NULL CHECK (state IN
                    ('seen', 'new', 'draft', 'skipped', 'uncertain', 'sent')),
                draft TEXT,
                attempt_at INTEGER,
                PRIMARY KEY (account, video_id, comment_id)
            );
            CREATE TABLE IF NOT EXISTS token_usage (
                video_id TEXT, backend TEXT NOT NULL, model TEXT NOT NULL,
                input_tokens INTEGER, output_tokens INTEGER, total_tokens INTEGER
            );
            CREATE INDEX IF NOT EXISTS comments_video_queue ON comments (account, video_id, state);
        """)

        with self.db:
            # 串行检查并升级，避免两个监听进程同时添加同一列。
            self.db.execute("BEGIN IMMEDIATE")
            columns = self.db.execute("PRAGMA table_info(token_usage)")
            if not any(column["name"] == "video_id" for column in columns):
                self.db.execute("ALTER TABLE token_usage ADD COLUMN video_id TEXT")

    def record_usage(self, video_id, backend, model, usage):
        with self.db:
            self.db.execute(
                "INSERT INTO token_usage (video_id, backend, model, input_tokens, output_tokens, total_tokens) "
                "VALUES (?, ?, ?, ?, ?, ?)", (video_id, backend, model, usage.input, usage.output, usage.total),
            )

    def record_poll(self, video_id, comments):
        with self.db:
            baseline = self.db.execute(
                "INSERT OR IGNORE INTO auto_videos VALUES (?, ?)", (self.account, video_id),
            ).rowcount == 1
            if baseline:
                # 旧版等待人工确认的草稿不属于这次自动回复。
                self.db.execute(
                    """UPDATE comments SET state = 'seen', draft = NULL, text = ''
                       WHERE account = ? AND video_id = ? AND state IN ('new', 'draft')""",
                    (self.account, video_id),
                )
            count = 0
            for comment in comments:
                author = comment.get("user") or {}
                text = comment["text"]
                state = "new"
                if baseline or not text.strip() or author.get("sec_uid") == self.account:
                    state = "seen"
                    text = ""
                inserted = self.db.execute(
                    """INSERT OR IGNORE INTO comments (account, video_id, comment_id, text, state)
                       VALUES (?, ?, ?, ?, ?)""",
                    (self.account, video_id, str(comment["cid"]), text, state),
                ).rowcount
                if state == "new":
                    count += inserted
        return baseline, count

    def queue(self, video_id, state):
        return self.db.execute(
            """SELECT * FROM comments WHERE account = ? AND video_id = ? AND state = ?
               ORDER BY rowid""",
            (self.account, video_id, state),
        ).fetchall()

    def transition(self, row, state, draft=None):
        # 发送前先占用该条记录。即使在响应写入前退出，重启也不会重复发送。
        attempt_at = int(time()) if state == "uncertain" else row["attempt_at"]
        with self.db:
            return self.db.execute(
                """UPDATE comments SET state = ?, draft = ?, attempt_at = ?
                   WHERE account = ? AND video_id = ? AND comment_id = ? AND state = ?""",
                (state, draft, attempt_at, self.account, row["video_id"],
                 row["comment_id"], row["state"]),
            ).rowcount == 1

    def close(self):
        self.db.close()
