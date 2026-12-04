from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import time
import unittest
from unittest.mock import patch

from douyin_client import DouyinError
from reply_store import Store
from token_usage import TokenUsage, usage_summary
from watch_comments import AutoReply, select_videos, watch


class FakeDouyin:
    def __init__(self):
        self.top_level = {"101": [{"cid": "201", "text": "已有评论"}], "102": []}
        self.replies = []
        self.fail_after_send = False
        self.user = "owner"
        self.queried_videos = []

    def comments(self, video_id, comment_id=None):
        if comment_id is None:
            self.queried_videos.append(video_id)
            return iter(self.top_level[video_id])
        if self.fail_after_send:
            raise DouyinError("回复列表暂不可读")
        return (reply for target, parent, reply in self.replies
                if (target, parent) == (video_id, comment_id))

    def account(self):
        return self.user, "测试账号"

    def reply(self, video_id, comment_id, text):
        self.replies.append((video_id, comment_id, {
            "user": {"sec_uid": self.user},
            "text": text,
            "create_time": int(time()),
        }))
        if self.fail_after_send:
            raise DouyinError("发送后响应超时")


class FakePlugin:
    backend = "api"
    model = "test"

    def suggest(self, comment, usage):
        if comment == "无需回复":
            return None
        return "自动回复：" + comment


class TestWorkflow(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name, "state.sqlite3")
        self.client = FakeDouyin()
        with closing(self.store()) as store:
            store.initialize()

    def store(self):
        return Store(self.db, "owner")

    def auto(self):
        return AutoReply(self.client, "owner", "101", FakePlugin(), Event())

    def add_comment(self, cid, text, video_id="101"):
        self.client.top_level[video_id].append({"cid": cid, "text": text})

    def test_selection_requires_confirmation_and_supports_next_page(self):
        videos = [(str(i), f"作品{i}") for i in range(1, 13)]
        with redirect_stdout(StringIO()), patch("builtins.input", side_effect=["n", "13", "2", "", "1，11 1", "y"]):
            self.assertEqual(select_videos(iter(videos)), ["1", "11"])

    def test_watch_multiple_videos_after_restart(self):
        with closing(self.store()) as store, redirect_stdout(StringIO()):
            for video_id in ("101", "102"):
                store.record_poll(video_id, self.client.comments(video_id))
                self.add_comment("shared", video_id, video_id)
            self.client.queried_videos.clear()
            def reply_and_stop(video_id, comment_id, text):
                FakeDouyin.reply(self.client, video_id, comment_id, text)
                if len(self.client.replies) == 2:
                    raise KeyboardInterrupt

            with patch.object(self.client, "reply", side_effect=reply_and_stop):
                with self.assertRaises(KeyboardInterrupt):
                    watch(self.client, "owner", ["101", "102"], self.db, FakePlugin(), store)
            self.assertEqual(self.client.queried_videos, ["101", "102"])
            self.assertEqual([(v, c, r["text"]) for v, c, r in self.client.replies],
                             [(v, "shared", "自动回复：" + v) for v in ("101", "102")])

    def test_selected_video_only_and_automatic_reply_once_after_restart(self):
        auto = self.auto()
        with closing(self.store()) as store, redirect_stdout(StringIO()):
            self.assertTrue(auto.poll_once(store))
            self.assertFalse(store.queue("101", "new"))
            self.add_comment("202", "一条新评论")
            self.add_comment("203", "无需回复")
            self.add_comment("204", "其他作品", "102")
            auto.poll_once(store)
            auto.generate(store)
            drafts = store.queue("101", "draft")
            self.assertEqual([row["comment_id"] for row in drafts], ["202"])
            auto.send(store, drafts[0])
            self.assertEqual(len(store.queue("101", "skipped")), 1)

        restarted = self.auto()
        with closing(self.store()) as store, redirect_stdout(StringIO()):
            restarted.poll_once(store)
            restarted.generate(store)
            self.assertFalse(store.queue("101", "draft"))
        self.assertEqual(set(self.client.queried_videos), {"101"})
        self.assertEqual([(video, parent, reply["text"]) for video, parent, reply in self.client.replies],
                         [("101", "202", "自动回复：一条新评论")])

    def test_usage_counts_attempts_and_queries_existing_database(self):
        auto = self.auto()
        with closing(self.store()) as store, redirect_stdout(StringIO()):
            auto.poll_once(store)
            self.add_comment("202", "新评论")
            auto.poll_once(store)
            with patch.object(auto.plugin, "suggest", side_effect=RuntimeError("请求失败")):
                auto.generate(store)
            def skip(comment, usage):
                usage.read({"prompt_tokens": 3, "completion_tokens": 1}, "prompt_tokens", "completion_tokens")
                return None
            with patch.object(auto.plugin, "suggest", side_effect=skip):
                auto.generate(store)
            auto.generate(store)
        self.assertEqual(usage_summary(self.db), [("api", "test", 2, 1, 3, 1, 4)])
        self.assertEqual(usage_summary(self.db, by_video=True), [("101", 2, 1, 3, 1, 4)])
        missing = self.db.with_name("missing.sqlite")
        self.assertEqual(usage_summary(missing), [])
        self.assertFalse(missing.exists())

    def test_per_video_usage_across_schema_upgrade(self):
        legacy = self.db.with_name("legacy.sqlite")
        with closing(Store(legacy, "owner")) as store:
            store.db.executescript("""
                CREATE TABLE token_usage (backend TEXT, model TEXT, input_tokens INTEGER,
                                          output_tokens INTEGER, total_tokens INTEGER);
                INSERT INTO token_usage VALUES ('api', 'model', 8, 2, 10);
            """)
            old = (None, 1, 1, 8, 2, 10)
            self.assertEqual(usage_summary(legacy, by_video=True), [old])
            self.assertEqual(usage_summary(legacy, video_id="101"), [])
            store.initialize()
            store.record_usage("101", "api", "model", TokenUsage(2, 1, 3))
            store.record_usage("101", "codex", "other", TokenUsage(5, 2, 7))
            store.record_usage("102", "api", "model", TokenUsage())
        self.assertEqual(usage_summary(legacy, by_video=True),
                         [old, ("101", 2, 2, 7, 3, 10), ("102", 1, 0, None, None, None)])
        self.assertEqual(usage_summary(legacy, video_id="101"),
                         [("api", "model", 1, 1, 2, 1, 3), ("codex", "other", 1, 1, 5, 2, 7)])

    def test_first_enable_leaves_legacy_manual_draft_unpublished(self):
        with closing(self.store()) as store, redirect_stdout(StringIO()):
            with store.db:
                store.db.execute(
                    """INSERT INTO comments (account, video_id, comment_id, text, state, draft)
                       VALUES ('owner', '101', '201', '旧评论', 'draft', '旧版待确认文案')"""
                )
            self.auto().poll_once(store)
            self.assertFalse(store.queue("101", "draft"))
            self.assertFalse(self.client.replies)

    def test_lost_response_remains_unconfirmed_after_restart_and_is_reconciled(self):
        auto = self.auto()
        with closing(self.store()) as store, redirect_stdout(StringIO()):
            auto.poll_once(store)
            self.add_comment("202", "新评论")
            auto.poll_once(store)
            auto.generate(store)
            draft = store.queue("101", "draft")[0]
            self.client.fail_after_send = True
            auto.send(store, draft)

        restarted = self.auto()
        with closing(self.store()) as store, redirect_stdout(StringIO()):
            restarted.poll_once(store)
            self.assertFalse(store.queue("101", "draft"))
            pending = store.queue("101", "uncertain")
            self.assertEqual(len(pending), 1)
            self.assertFalse(restarted.send(store, draft))
            self.assertEqual(len(self.client.replies), 1)
            self.client.fail_after_send = False
            restarted.check_reply(store, pending[0])
            self.assertFalse(store.queue("101", "uncertain"))
            self.assertEqual(len(store.queue("101", "sent")), 1)

    def test_account_change_stops_auto_send(self):
        auto = self.auto()
        with closing(self.store()) as store, redirect_stdout(StringIO()):
            auto.poll_once(store)
            self.add_comment("202", "新评论")
            auto.poll_once(store)
            auto.generate(store)
            self.client.user = "different-account"
            with self.assertRaisesRegex(RuntimeError, "登录账号已变更"):
                auto.send(store, store.queue("101", "draft")[0])
            self.assertFalse(self.client.replies)


if __name__ == "__main__":
    unittest.main()
