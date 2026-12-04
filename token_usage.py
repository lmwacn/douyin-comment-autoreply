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


def usage_summary(path):
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='token_usage'").fetchone():
            return []
        return db.execute("""
            SELECT backend, model, COUNT(*), COUNT(total_tokens), SUM(input_tokens),
                   SUM(output_tokens), SUM(total_tokens)
            FROM token_usage GROUP BY backend, model ORDER BY backend, model
        """).fetchall()
