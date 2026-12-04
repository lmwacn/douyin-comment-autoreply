import http.client
import json
import os
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import REPLY_INSTRUCTIONS, parse_reply_text


ENDPOINTS = {"chat": "/chat/completions", "responses": "/responses"}
MAX_RESPONSE_BYTES = 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # API 密钥只发送到用户配置的地址。
        return None


class Plugin:
    backend = "api"

    def __init__(self, model: str, protocol: str):
        self.model = model
        self.protocol = protocol
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
        self.api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        url = urlsplit(base_url)
        if (not url.hostname or url.username is not None or url.password is not None
                or url.query or url.fragment or (url.scheme != "https"
                and not (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}))):
            raise ValueError("OPENAI_BASE_URL 须为 HTTPS 地址，本机回环地址可以使用 HTTP")
        if url.hostname == "api.openai.com" and not self.api_key:
            raise ValueError("连接 OpenAI 官方 API 需要设置 OPENAI_API_KEY")
        self.url = base_url + ENDPOINTS[protocol]
        self.opener = build_opener(NoRedirect())

    def suggest(self, comment: str, usage=None) -> Optional[str]:
        if self.protocol == "chat":
            payload = {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": REPLY_INSTRUCTIONS},
                    {"role": "user", "content": comment},
                ],
            }
        else:
            payload = {
                "model": self.model, "instructions": REPLY_INSTRUCTIONS,
                "input": [{"role": "user", "content": comment}], "store": False,
            }
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        request = Request(self.url, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                          headers=headers, method="POST")
        try:
            with self.opener.open(request, timeout=30) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as error:
            error.close()
            raise RuntimeError(f"模型 API 请求失败（HTTP {error.code}）") from None
        except (URLError, OSError, http.client.HTTPException, ValueError):
            raise RuntimeError("无法读取模型 API 响应") from None

        if len(body) > MAX_RESPONSE_BYTES:
            raise RuntimeError("模型 API 响应过大")
        try:
            data = json.loads(body)
            if usage is not None and isinstance(data, dict):
                keys = ("prompt_tokens", "completion_tokens") if self.protocol == "chat" else ("input_tokens", "output_tokens")
                usage.read(data.get("usage"), *keys)
            if not isinstance(data, dict) or data.get("error"):
                raise ValueError("错误响应")
            if self.protocol == "chat":
                return self.parse_chat(data)
            return self.parse_responses(data)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise RuntimeError("模型 API 返回了无效的回复格式") from None

    @staticmethod
    def parse_chat(data):
        choice, = data["choices"]
        message = choice["message"]
        if (message.get("tool_calls") or message.get("function_call")
                or choice["finish_reason"] in {"tool_calls", "function_call"}):
            raise RuntimeError("模型 API 返回了工具调用，本次回复已拦截")
        if choice["finish_reason"] == "content_filter" or message.get("refusal"):
            return None
        if choice["finish_reason"] != "stop" or message.get("role") != "assistant":
            raise ValueError("回复未正常完成")
        return parse_reply_text(message["content"])

    @staticmethod
    def parse_responses(data):
        if data["status"] != "completed":
            raise ValueError("回复未正常完成")
        items = [item for item in data["output"] if item["type"] != "reasoning"]
        if any(item["type"] != "message" for item in items):
            raise RuntimeError("模型 API 返回了非文本操作，本次回复已拦截")
        message, = items
        if message["role"] != "assistant":
            raise ValueError("回复角色错误")
        parts = message["content"]
        if any(part["type"] not in {"output_text", "refusal"} for part in parts):
            raise ValueError("回复包含非文本内容")
        if any(part["type"] == "refusal" for part in parts):
            return None
        return parse_reply_text("".join(part["text"] for part in parts))
