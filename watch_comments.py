import argparse
from contextlib import closing
from itertools import islice
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from threading import Event, Thread

from douyin_client import Douyin, DouyinError
from douyin_setup import find_or_install
from reply_plugins.codex import DEFAULT_MODEL, Plugin as CodexPlugin
from reply_plugins.openai_api import Plugin as APIPlugin
from reply_store import Store
from token_usage import TokenUsage, usage_summary


POLL_INTERVAL = 20
DEFAULT_DB = Path.home() / ".local/state/douyin-comment-watch/state.sqlite3"


def notice(message):
    safe = (char if char.isprintable() else ascii(char)[1:-1] for char in str(message))
    print("".join(safe), flush=True)


def parse_args():
    parser = argparse.ArgumentParser(description="选择一条或多条抖音作品并开启自动回复")
    parser.add_argument("command", nargs="?", choices=["usage"], help="usage 查询累计 Token 用量")
    parser.add_argument("--backend", choices=("codex", "api"),
                        help="回复后端（默认 codex）")
    parser.add_argument("--model", help=f"模型名称（Codex 默认 {DEFAULT_MODEL}，API 必填）")
    parser.add_argument("--api-protocol", choices=("chat", "responses"),
                        help="API 协议（默认 chat）")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite 状态文件")
    filters = parser.add_mutually_exclusive_group()
    filters.add_argument("--by-video", action="store_true", help="usage 按作品汇总")
    filters.add_argument("--video-id", metavar="ID", help="usage 查看指定作品的模型用量")
    args = parser.parse_args()
    if args.command != "usage" and (args.by_video or args.video_id is not None):
        parser.error("--by-video 和 --video-id 仅用于 usage 查询")
    if args.command == "usage" and any((args.backend, args.model is not None, args.api_protocol)):
        parser.error("生成选项仅用于自动回复")
    args.backend = args.backend or "codex"
    if args.model is not None:
        args.model = args.model.strip()
        if not args.model:
            parser.error("--model 必须是非空模型名称")
    if args.backend == "api" and not args.model:
        parser.error("--backend api 需要指定 --model")
    if args.backend == "codex" and args.api_protocol is not None:
        parser.error("--api-protocol 仅用于 --backend api")
    return args


def select_videos(videos):
    visible = {}
    page = list(islice(videos, 10))
    if not page:
        notice("当前账号没有可选择的作品")
        return []

    while True:
        for index, (video_id, title) in enumerate(page, len(visible) + 1):
            visible[str(index)] = (video_id, title)
            notice(f"{index:>2}. {title or '无标题'}  [{video_id}]")
        page = []
        choice = input("输入已显示的作品序号（多选用逗号或空格分隔），n 下一页，q 退出 > ").strip()
        if choice == "q":
            return []
        if choice == "n":
            page = list(islice(videos, 10))
            if not page:
                notice("已到最后一页")
            continue
        numbers = re.split(r"[,，\s]+", choice)
        if any(number not in visible for number in numbers):
            notice("请输入已显示的作品序号")
            continue
        selected = dict(visible[number] for number in numbers)
        notice(f"已选 {len(selected)} 条作品")
        for video_id, title in selected.items():
            notice(f"{title or '无标题'}  [{video_id}]")
        if input("为以上作品的新评论开启自动公开回复？输入 y 确认 > ").strip() == "y":
            return list(selected)


class AutoReply:
    def __init__(self, client, account, video_id, plugin, stop):
        self.client = client
        self.account = account
        self.video_id = video_id
        self.plugin = plugin
        self.stop = stop
        self.updated = Event()
        self.reconciled = False

    def poll_once(self, store):
        try:
            comments = list(self.client.comments(self.video_id))
            baseline, count = store.record_poll(self.video_id, comments)
        except (DouyinError, KeyError, ValueError) as error:
            notice(f"作品 {self.video_id} 查询失败：{error}。20 秒后重试")
            return False
        if baseline:
            notice(f"作品 {self.video_id} 已记录 {len(comments)} 条已有评论，开始等待新评论")
        elif count:
            notice(f"作品 {self.video_id} 发现 {count} 条新评论")
        return True

    def generate(self, store):
        for row in store.queue(self.video_id, "new"):
            if self.stop.is_set():
                return
            usage = TokenUsage()
            try:
                draft = self.plugin.suggest(row["text"], usage)
                if draft is not None and (not isinstance(draft, str) or not draft.strip()):
                    raise ValueError("插件须返回非空回复或 None")
            except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                notice(f"评论 {row['comment_id']} 生成失败：{error}。下轮再试")
                continue
            finally:
                store.record_usage(self.video_id, self.plugin.backend, self.plugin.model, usage)
            if draft is None:
                if store.transition(row, "skipped"):
                    notice(f"评论 {row['comment_id']} 无合适回复，已跳过")
            else:
                store.transition(row, "draft", draft.strip())

    def send(self, store, row):
        try:
            account, _ = self.client.account()
        except DouyinError as error:
            notice(f"无法核对登录账号：{error}。下轮再试")
            return False
        if account != self.account:
            raise RuntimeError("登录账号已变更，自动回复已停止")
        if self.stop.is_set() or not store.transition(row, "uncertain", row["draft"]):
            return False
        try:
            self.client.reply(self.video_id, row["comment_id"], row["draft"])
        except DouyinError as error:
            notice(f"评论 {row['comment_id']} 的回复未确认：{error}")
            pending = next(
                (item for item in store.queue(self.video_id, "uncertain")
                 if item["comment_id"] == row["comment_id"]), None,
            )
            if pending is not None:
                self.check_reply(store, pending)
        else:
            store.transition(dict(row, state="uncertain"), "sent", row["draft"])
            notice(f"已自动提交评论 {row['comment_id']} 的回复：{row['draft']}")
        return True

    def check_reply(self, store, row):
        try:
            for reply in self.client.comments(self.video_id, row["comment_id"]):
                author = reply.get("user") or {}
                created = reply.get("create_time")
                if (author.get("sec_uid") == self.account and reply.get("text") == row["draft"]
                        and isinstance(created, int) and created >= row["attempt_at"]):
                    store.transition(row, "sent", row["draft"])
                    notice(f"已核对评论 {row['comment_id']} 的回复")
                    return
        except (DouyinError, ValueError, KeyError) as error:
            notice(f"查询回复失败：{error}")
        notice(f"评论 {row['comment_id']} 的发送结果待核对，工具不会重发")

    def process(self, store):
        if not self.reconciled:
            for row in store.queue(self.video_id, "uncertain"):
                self.check_reply(store, row)
            self.reconciled = True
        self.generate(store)
        for row in store.queue(self.video_id, "draft"):
            if self.stop.is_set() or not self.send(store, row):
                break


def watch(client, account, video_ids, db, plugin, store):
    stop = Event()
    updated = Event()
    jobs = [AutoReply(client, account, video_id, plugin, stop) for video_id in video_ids]
    errors = []

    def poll():
        try:
            with closing(Store(db, account)) as reader:
                while not stop.is_set():
                    for job in jobs:
                        if stop.is_set():
                            return
                        if job.poll_once(reader):
                            job.updated.set()
                            updated.set()
                    stop.wait(POLL_INTERVAL)
        except Exception as error:
            errors.append(error)
            stop.set()
            updated.set()

    Thread(target=poll, daemon=True).start()
    try:
        while not stop.is_set():
            updated.wait()
            updated.clear()
            for job in jobs:
                if job.updated.is_set() and not stop.is_set():
                    job.updated.clear()
                    job.process(store)
        if errors:
            raise errors[0]
    finally:
        stop.set()


def main():
    args = parse_args()
    os.umask(0o077)
    try:
        db = args.db.expanduser()
        if args.command == "usage":
            rows = usage_summary(db, by_video=args.by_video, video_id=args.video_id)
            if not rows:
                notice("该作品暂无可归属的 Token 用量记录" if args.video_id is not None else "暂无 Token 用量记录")
                return 0
            label = "作品 ID" if args.by_video else "后端 / 模型"
            notice(f"{label} | 调用次数 | 有总量的次数 | 已知输入 | 已知输出 | 已知总量")
            for *keys, calls, reported, inputs, outputs, total in rows:
                name = " / ".join(key if key is not None else "未归属作品（旧记录）" for key in keys)
                values = (calls, reported, inputs, outputs, total)
                counts = " | ".join("—" if v is None else f"{v:,}" for v in values)
                notice(f"{name} | {counts}")
            known = [row[-1] for row in rows if row[-1] is not None]
            notice(f"已知 Token 合计：{sum(known):,}" if known else "尚无已知 Token 总量")
            return 0
        executable = find_or_install()
        if executable is None:
            return 0
        if args.backend == "codex":
            plugin = CodexPlugin(args.model or DEFAULT_MODEL)
        else:
            plugin = APIPlugin(args.model, args.api_protocol or "chat")
        client = Douyin(executable)
        notice("正在读取当前账号的作品…")
        account, nickname = client.account()
        notice(f"当前账号：{nickname}")
        notice(f"回复后端：{args.backend} · 模型 {plugin.model}")
        video_ids = select_videos(client.videos())
        if not video_ids:
            return 0
        db.parent.mkdir(parents=True, exist_ok=True)
        with closing(Store(db, account)) as store:
            store.initialize()
            notice(f"已开启 {len(video_ids)} 条作品的自动回复，按 Ctrl+C 停止")
            watch(client, account, video_ids, db, plugin, store)
    except (KeyboardInterrupt, EOFError):
        notice("已停止")
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
        notice(f"工具退出：{error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
