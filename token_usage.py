from contextlib import closing
from dataclasses import dataclass
import sqlite3
from typing import Optional


@dataclass
class TokenUsage:
    input: Optional[int] = None
    output: Optional[int] = None
    total: Optional[int] = None

    def read(self, data, input_key, output_key):
        if not isinstance(data, dict):
            return

        def count(key):
            value = data.get(key)
            if type(value) is int and 0 <= value < 2**63:
                return value
            return None

        self.input = count(input_key)
        self.output = count(output_key)
        self.total = count("total_tokens")
        if self.total is None and self.input is not None and self.output is not None:
            self.total = self.input + self.output


def usage_summary(path, *, by_video=False, video_id=None):
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        columns = {column[1] for column in db.execute("PRAGMA table_info(token_usage)")}
        if not columns or (video_id is not None and "video_id" not in columns):
            return []
        group = "backend, model"
        if by_video:
            group = "video_id" if "video_id" in columns else "NULL"
        condition = "WHERE video_id = ?" if video_id is not None else ""
        return db.execute(f"""
            SELECT {group}, COUNT(*), COUNT(total_tokens), SUM(input_tokens),
                   SUM(output_tokens), SUM(total_tokens)
            FROM token_usage {condition} GROUP BY {group} ORDER BY {group}
        """, (video_id,) if video_id is not None else ()).fetchall()
