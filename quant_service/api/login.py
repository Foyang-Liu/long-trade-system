"""The page where you log in, once per browser."""
from html import escape

from quant_service.html import page


def login_page(target: str, has_keys: bool, wrong: bool = False) -> str:
    if not has_keys:
        return page("Log in", '<h1>Log in</h1><div class="card">There are no keys yet. Stop the service, run '
                              "<code>uv run quant keys</code> in the project folder, and start it again.</div>")
    return page("Log in", '<h1>Log in</h1><div class="card">'
                + ('<p><b class="problem">That is not the right key.</b></p>' if wrong else "")
                + "<p>Paste the value of <code>OWNER_KEY</code> from the file <code>.env</code> in the project folder. "
                  "You do this once in each browser.</p>"
                  f'<form method="post" action="/login"><input type="hidden" name="next" value="{escape(target)}">'
                  '<label for="key">Key<input id="key" name="key" type="password" required '
                  'autocomplete="current-password"></label>'
                  "<button>Log in</button></form></div>")
