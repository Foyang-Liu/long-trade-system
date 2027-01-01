"""Keys and roles. Every address is for the owner only, unless it is listed here.

Programs send their key as `Authorization: Bearer KEY`. A browser logs in once and then sends a cookie. The cookie is
calculated from the owner's key, so a new key ends every login.
"""
import hashlib
import hmac
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from quant_service.config import Keys
from quant_service.roles import Role

COOKIE = "quant_login"
COOKIE_SECONDS = 365 * 24 * 3600
WITHOUT_KEY = {("GET", "/v1/health"), ("GET", "/login"), ("POST", "/login")}
TRADER_MAY = {("GET", "/v1/events"), ("POST", "/v1/events/{event_id}/confirm"), ("POST", "/v1/agent-runs"),
              ("POST", "/v1/agent-runs/{run_id}/finish"), ("GET", "/v1/signals/{signal_id}/briefing"),
              ("POST", "/v1/signals/{signal_id}/review"), ("POST", "/v1/agent-program"), ("POST", "/v1/practice/email"),
              ("GET", "/v1/instruments/{instrument_id}/summary")}
RESEARCHER_MAY = {("GET", "/v1/events"), ("POST", "/v1/events/{event_id}/confirm"), ("POST", "/v1/agent-runs"),
                  ("POST", "/v1/agent-runs/{run_id}/finish"), ("POST", "/v1/agent-program"),
                  ("GET", "/v1/research/briefing"), ("POST", "/v1/research/notes"),
                  ("POST", "/v1/research/rounds/{round_id}/finish"), ("POST", "/v1/strategies/validate"),
                  ("POST", "/v1/strategies"), ("POST", "/v1/versions/{version_id}/experiments"),
                  ("POST", "/v1/versions/{version_id}/submit"), ("GET", "/v1/experiments/{experiment_id}"),
                  ("POST", "/v1/practice/round")}
MAY = {Role.TRADER: TRADER_MAY, Role.RESEARCHER: RESEARCHER_MAY}
# These would be meaningless or misleading from you: they are the agents' own work.
NOT_FOR_OWNER = {("POST", "/v1/events/{event_id}/confirm"), ("POST", "/v1/agent-runs"),
                 ("POST", "/v1/agent-runs/{run_id}/finish"),
                 ("POST", "/v1/signals/{signal_id}/review"), ("POST", "/v1/agent-program"),
                 ("POST", "/v1/practice/email"), ("POST", "/v1/research/notes"),
                 ("POST", "/v1/research/rounds/{round_id}/finish"), ("POST", "/v1/practice/round")}


class LoginNeeded(Exception):
    """A web page was opened in a browser that has not logged in."""


def check_access(keys: Keys, request: Request) -> None:
    """Raises unless the caller may use this address. Saves the role in request.state."""
    endpoint = (request.method, request.scope["route"].path)
    if endpoint in WITHOUT_KEY:
        return
    role = _role(keys, request)
    if role is None:
        if not request.url.path.startswith("/v1"):
            raise LoginNeeded
        raise HTTPException(401, "Send your key as: Authorization: Bearer KEY" if keys.owner
                            else "No keys are set up yet. Run: quant keys")
    if endpoint in NOT_FOR_OWNER if role == Role.OWNER else endpoint not in MAY[role]:
        raise HTTPException(403, f"The {role} may not do this")
    request.state.role = role


def _role(keys: Keys, request: Request) -> Role | None:
    scheme, _, sent = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer":
        known = ((Role.OWNER, keys.owner), (Role.TRADER, keys.trader), (Role.RESEARCHER, keys.researcher))
        return next((role for role, key in known if key and same(sent, key)), None)
    cookie = request.cookies.get(COOKIE)
    if not (keys.owner and cookie and same(cookie, login_cookie(keys.owner))):
        return None
    if request.method != "GET" and urlsplit(request.headers.get("origin", "")).netloc != request.headers.get("host"):
        raise HTTPException(403, "This form was not sent from the service's own page")
    return Role.OWNER


def login_cookie(owner_key: str) -> str:
    return hmac.new(owner_key.encode(), b"browser login", hashlib.sha256).hexdigest()


def same(sent: str, expected: str) -> bool:
    """Takes equally long for every wrong key, so the time says nothing about the right one."""
    return hmac.compare_digest(sent.encode(), expected.encode())


def own_page(address: str) -> str:
    """Where to go after logging in. Never to another website."""
    parts = urlsplit(address)
    is_path = address.startswith("/") and not address.startswith("//") and "\\" not in address
    is_ours = is_path and not parts.netloc and address.isprintable()
    return address if is_ours else "/status"
