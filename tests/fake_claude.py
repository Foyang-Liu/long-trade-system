"""A pretend Claude that gives scripted answers, so tests cost nothing and need no internet. The real SDK runs in
between."""
import json

import httpx2
from anthropic import Anthropic, DefaultHttpxClient


def tool(name, **given):
    return {"type": "tool_use", "name": name, "input": given}


def fetch(url, number="srv_1"):
    return {"type": "server_tool_use", "id": number, "name": "web_fetch", "input": {"url": url}}


def page(url, number="srv_1", text="The page"):
    return {"type": "web_fetch_tool_result", "tool_use_id": number, "content": {
        "type": "web_fetch_result", "url": url, "retrieved_at": "2026-01-01T00:00:00Z",
        "content": {"type": "document", "title": "x", "source": {"type": "text", "media_type": "text/plain",
                                                                 "data": text}}}}


def no_page(number="srv_1"):
    return {"type": "web_fetch_tool_result", "tool_use_id": number,
            "content": {"type": "web_fetch_tool_result_error", "error_code": "url_not_accessible"}}


def says(*blocks, stop=None, read=1000, stored=0, again=0, written=100, searches=0):
    """One answer. It stops for a tool if it holds a call of one of our own tools."""
    has_tool = any(block["type"] == "tool_use" for block in blocks)
    return {"content": list(blocks), "stop_reason": stop or ("tool_use" if has_tool else "end_turn"), "usage": {
        "input_tokens": read, "cache_creation_input_tokens": stored, "cache_read_input_tokens": again,
        "output_tokens": written,
        "server_tool_use": {"web_search_requests": searches, "web_fetch_requests": 0}}}


def problem(status, kind="invalid_request_error", message="Test"):
    return httpx2.Response(status, json={"type": "error", "error": {"type": kind, "message": message}})


class FakeClaude:
    """`script` has one answer per request: from says(), from problem(), or an exception. The last one is repeated."""

    def __init__(self, *script):
        self.script, self.requests, self.keys = list(script), [], set()
        self.client = Anthropic(api_key="sk-ant-only-for-the-tests",
                                http_client=DefaultHttpxClient(transport=httpx2.MockTransport(self._answer)))

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        answer = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx2.Response):
            return httpx2.Response(answer.status_code, content=answer.content,
                                   headers={**answer.headers, "content-type": "application/json"})
        number = len(self.requests)
        content = [{"id": f"toolu_{number}_{n}", **block} if block["type"] == "tool_use" else block
                   for n, block in enumerate(answer["content"])]
        return httpx2.Response(200, json={"id": f"msg_{number}", "type": "message", "role": "assistant", "model": "x",
                                          "stop_sequence": None,
                                          **answer, "content": content})

    @property
    def results(self) -> list[dict]:
        """What our tools answered last."""
        return self.requests[-1]["messages"][-1]["content"]
