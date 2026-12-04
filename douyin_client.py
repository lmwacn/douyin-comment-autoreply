import json
import os
import subprocess


class DouyinError(RuntimeError):
    pass


class Douyin:
    def __init__(self, command):
        self.command = command
        self.env = dict(os.environ)
        self.env.pop("OPENAI_API_KEY", None)

    def request(self, *args, text=None):
        try:
            result = subprocess.run(
                [self.command, *args], input=text, text=True, capture_output=True,
                encoding="utf-8", timeout=90, env=self.env,
            )
            envelope = json.loads(result.stdout)
        except subprocess.TimeoutExpired as error:
            raise DouyinError("抖音 CLI 调用超时") from error
        except (OSError, ValueError) as error:
            raise DouyinError("无法读取抖音 CLI 响应") from error

        data = envelope.get("data") or {}
        body = data.get("result", data)
        error = envelope.get("error") or {}
        http_responses = data.get("http_responses") or []
        log_id = body.get("log_id") or error.get("log_id")
        if http_responses:
            response = http_responses[-1]
            log_id = log_id or response.get("log_id")
            if not response.get("complete") or response.get("http_status") != 200:
                raise DouyinError(f"抖音响应未成功读取（LogID {log_id or '未提供'}）")
        statuses = [part[key] for part in (body, body.get("data") or {})
                    if isinstance(part, dict)
                    for key in ("err_no", "status_code") if key in part]
        if result.returncode or not envelope.get("ok") or not statuses or any(code != 0 for code in statuses):
            message = error.get("message") or body.get("err_msg") or body.get("status_msg")
            if not message or message.lower() == "success":
                message = "抖音未确认请求成功"
            raise DouyinError(f"{message}（LogID {log_id or '未提供'}）")
        return body.get("data") or {}

    def account(self):
        user = self.request("user", "profile").get("UserInfo") or {}
        account_id = user.get("SecUid")
        if not account_id:
            raise DouyinError("用户资料缺少账号标识，无法关联本地回复记录")
        return account_id, user.get("Nickname") or user.get("UniqueId") or "当前账号"

    def videos(self):
        args = ("video", "list", "--count", "30")
        seen = set()
        while True:
            page = self.request(*args)
            if "HasMore" not in page:
                raise DouyinError("作品列表缺少分页状态")
            titles = {}
            for video in page.get("AwemeList") or []:
                base = video["ItemInfo"]["BaseInfo"]
                titles[str(base["Id"])] = (
                    base.get("ItemTitle") or base.get("Desc") or base.get("Caption") or ""
                )
            for value in page.get("ItemIds") or []:
                video_id = str(value)
                yield video_id, titles.get(video_id, "")
            if not page["HasMore"]:
                return
            cursor = str(page["Cursor"])
            if not cursor.isdecimal() or int(cursor) <= 0 or cursor in seen:
                raise DouyinError("作品列表分页游标无效")
            seen.add(cursor)
            args = ("video", "list", "--count", "30", "--max-time", cursor)

    def comments(self, video_id, comment_id=None):
        args = ["comment", "list", "--video-id", video_id, "--page-size", "50"]
        if comment_id is not None:
            args[1] = "reply-list"
            args.extend(["--comment-id", comment_id])
        cursor = "0"
        seen = {cursor}
        while True:
            page = self.request(*args, "--page-token", cursor)
            if "has_more" not in page:
                raise DouyinError("评论列表缺少分页状态")
            for comment in page.get("comments") or []:
                yield comment
            if not page["has_more"]:
                return
            cursor = str(page["cursor"])
            if not cursor.isdecimal() or cursor in seen:
                raise DouyinError("评论列表分页游标无效")
            seen.add(cursor)

    def reply(self, video_id, comment_id, text):
        self.request("comment", "reply", "--video-id", video_id, "--comment-id",
                     comment_id, "--text-file", "-", "--yes", text=text)
