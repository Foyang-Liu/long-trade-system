"""The parts that the tools of both agents are described with."""


def schema(**properties: dict) -> dict:
    """An object in which every property is needed."""
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def or_nothing(content: dict) -> dict:
    return {"anyOf": [content, {"type": "null"}]}


def web_tools(searches: int, pages: int, page_tokens: int) -> list[dict]:
    return [
        # "direct": the results come straight back, so that the program can see which pages were really opened.
        {"type": "web_search_20260318", "name": "web_search", "max_uses": searches, "allowed_callers": ["direct"]},
        # Only pages that a search or another page led to, never an address that one of our own tools gave.
        {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": pages, "allowed_callers": ["direct"],
         "max_content_tokens": page_tokens, "url_sources": {"client_tool_results": {"type": "none"}}},
    ]
