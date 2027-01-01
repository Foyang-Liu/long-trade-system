"""The mail server is replaced here. Nothing is sent."""
import smtplib
import ssl
from dataclasses import replace

import httpx
import pytest

from quant_service.config import EmailSettings
from quant_service.monitor.watcher import ping
from quant_service.notifier import mailer
from quant_service.notifier.mailer import EmailFailed, SmtpMailer
from quant_service.notifier.texts import fact, signals_email, status_email

SETTINGS = EmailSettings("smtp.example.com", 587, "me@example.com", "secret-word", "you@example.com", "me@example.com")


class PretendServer:
    steps = ()
    problem = None

    def __init__(self, host, port, timeout):
        type(self).steps = [f"connect {host}:{port}"]

    def starttls(self, context):
        assert context.check_hostname
        self.steps.append("encrypt")

    def login(self, user, password):
        self.steps.append("sign in")
        if self.problem:
            raise self.problem

    def send_message(self, message):
        self.steps.append(message)

    def close(self):
        self.steps.append("close")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(mailer.smtplib, "SMTP", PretendServer)
    monkeypatch.setattr(PretendServer, "problem", None)
    return PretendServer


def test_an_email_is_sent_over_an_encrypted_connection(server):
    SmtpMailer(SETTINGS).send("Hello", "Text")
    first, encrypt, sign_in, message, _ = server.steps
    assert (first, encrypt, sign_in) == ("connect smtp.example.com:587", "encrypt", "sign in")
    assert (message["To"], message["Subject"], message.get_content()) == ("you@example.com", "Hello", "Text\n")


@pytest.mark.parametrize("problem", [smtplib.SMTPAuthenticationError(535, b"secret-word me@example.com"),
                                     OSError("me@example.com")])
def test_errors_say_what_to_check_without_secrets(server, monkeypatch, problem):
    monkeypatch.setattr(PretendServer, "problem", problem)
    with pytest.raises(EmailFailed, match=r"Check SMTP_") as error:
        SmtpMailer(SETTINGS).send("Hello", "Text")
    assert "secret-word" not in str(error.value) and "example.com" not in str(error.value)
    assert error.value.__suppress_context__


def test_a_dropped_connection_points_to_the_app_password(server, monkeypatch):
    monkeypatch.setattr(PretendServer, "problem", smtplib.SMTPServerDisconnected("Connection unexpectedly closed"))
    with pytest.raises(EmailFailed, match=r"Check SMTP_USER and SMTP_PASSWORD .* app password"):
        SmtpMailer(SETTINGS).send("Hello", "Text")


def test_settings_do_not_show_secrets():
    assert "secret-word" not in repr(SETTINGS) and "you@example.com" not in repr(SETTINGS)


def signal(**changes):
    return {"id": 7, "action": "buy", "symbol": "ABC", "name": "Abc Inc", "date": "2024-06-14", "reason": "rule",
            "is_trial": False,
            "strategy_id": "test", "version": 1, "expires_on": "2024-06-28", "earliest_normal_sell": "2024-09-17",
            "facts": {"close": 12.5, "return_12m_rank": 0.93, "price_vs_avg_200d": 0.18, "earnings_yield": None},
            **changes}


def test_a_trial_is_marked_in_the_subject_and_the_text():
    subject, text = signals_email([signal(is_trial=True)])
    assert subject == "[Trial] Buy signal: ABC" and "TRIAL BUY ABC" in text and "not proven" in text
    subject, text = signals_email([signal(is_trial=True), signal(id=8, symbol="XYZ")])
    assert subject == "2 buy signals: XYZ, ABC" and "TRIAL BUY ABC" in text and "\nBUY XYZ" in text


def test_a_sell_email_explains_the_reason():
    facts = {"close": 40.0, "bought_on": "2024-01-02", "average_price": 100.0, "gain": -0.6}
    subject, text = signals_email([signal(), signal(id=8, action="sell", reason="loss_limit", strategy_id=None,
                                                    earliest_normal_sell=None, facts=facts)])
    assert subject == "1 sell and 1 buy signals: ABC"
    assert text.index("SELL ABC") < text.index("BUY ABC") and "EARLY WARNING" in text and "-60% for you" in text
    assert "Nothing was bought or sold for you" in text and "http://localhost:8321/signals" in text
    assert "until 2024-06-28" in text


def test_facts_in_words():
    assert fact("return_12m_rank", 0.93) == "Return over 12 months: higher than 93% of the allowed stocks"
    assert fact("return_12m_rank", 1.0).endswith("the highest of all allowed stocks")
    assert fact("debt_to_equity", 1.234) == "Debt compared with equity: 1.23" and fact("return_6m",
                                                                                       None).endswith("not known")


def test_every_factor_has_a_name():
    from quant_service.notifier.texts import FACTORS as NAMES
    from quant_service.rules.factors import FACTORS
    assert NAMES.keys() == FACTORS.keys()


def test_status_email():
    subject, text = status_email({"strategy": "test", "version": 2, "to": "retired", "reason": "Too weak"})
    assert subject == "Strategy test version 2 is retired" and "sell rules still cover" in text


@pytest.mark.parametrize("failed, path", [(False, "/abc"), (True, "/abc/fail")])
def test_a_sign_of_life_is_an_empty_request(failed, path):
    seen = []
    client = httpx.Client(transport=httpx.MockTransport(lambda request: seen.append(request) or httpx.Response(200)))
    assert ping("https://watcher.example/abc", failed, client)
    assert seen[0].url.path == path and seen[0].content == b"" and not seen[0].url.query


def test_an_unreachable_watcher_is_only_logged_without_its_address(caplog):
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(500)))
    assert not ping("https://watcher.example/private", client=client)
    assert "HTTPStatusError" in caplog.text and "private" not in caplog.text
    assert not ping(None)


@pytest.mark.parametrize("settings", [{"password": "abcd\u00a0efgh"}, {"to": "me@example.com\nBcc: other@example.com"}])
def test_strange_characters_are_explained_without_showing_them(monkeypatch, settings):
    class Strict(PretendServer):
        def login(self, user, password):
            password.encode("ascii")
    monkeypatch.setattr(mailer.smtplib, "SMTP", Strict)
    with pytest.raises(EmailFailed, match="character") as error:
        SmtpMailer(replace(SETTINGS, **settings)).send("Hello", "Text")
    assert "xa0" not in str(error.value) and "other@" not in str(error.value)
    assert error.value.__context__ is None or error.value.__suppress_context__


def test_a_certificate_error_is_not_blamed_on_the_password(server, monkeypatch):
    """Python's certificate error is also a ValueError, like the one for a special character."""
    monkeypatch.setattr(PretendServer, "starttls", lambda *_,
                        **__: (_ for _ in ()).throw(ssl.SSLCertVerificationError("mail.example.com")))
    with pytest.raises(EmailFailed, match="certificate") as error:
        SmtpMailer(SETTINGS).send("Hello", "Text")
    assert "password" not in str(error.value) and "SMTP_HOST" in str(error.value)
    assert "example.com" not in str(error.value)


@pytest.mark.parametrize("settings, named, not_named", [
    ({"to": "you\u00a0@example.com"}, "EMAIL_TO", "SMTP_PASSWORD"),
    ({"to": "you@example.com\nother@example.com"}, "EMAIL_TO", "SMTP_PASSWORD"),
    ({"password": "secret\u00a0word"}, "SMTP_PASSWORD", "EMAIL_TO"),
])
def test_a_special_character_names_the_right_setting(server, monkeypatch, settings, named, not_named):
    monkeypatch.setattr(PretendServer, "login", lambda _, user, password: password.encode("ascii"))
    with pytest.raises(EmailFailed) as error:
        SmtpMailer(replace(SETTINGS, **settings)).send("Hello", "Text")
    assert named in str(error.value) and not_named not in str(error.value)


# With the Trader

PAGE = "https://news.example/a"


def review(verdict="buy", skip_reason=None, source=PAGE):
    proof = {"text": "A takeover was signed.", "source": source, "quote": "Both boards signed the agreement."}
    return {"verdict": verdict, "skip_reason": skip_reason, "proof": proof if skip_reason and source else None,
            "summary": "Orders grow.", "would_prove_it_wrong": "Orders fall.",
            "reasons_for": [{"text": "It grew by 10%.", "source": None}],
            "reasons_against": [{"text": "A takeover was signed.", "source": source}]}


def test_the_advice_stands_under_the_figures_of_the_service():
    subject, text = signals_email([signal()], {7: review()})
    assert subject == "Buy signal: ABC"
    assert text.index("Closing price: 12.50") < text.index("The Trader's advice: BUY\n  Orders grow.") < text.index("Nothing was bought")
    assert "For:      It grew by 10%. [no link]" in text
    assert f"Against:  A takeover was signed. [1]\n  Wrong if: Orders fall.\n  [1] {PAGE}" in text


def test_a_skipped_buy_is_one_line_with_its_proof():
    signals = [signal(), signal(id=8, symbol="XYZ", name="Xyz Corp")]
    subject, text = signals_email(signals, {7: review(source="https://news.example/b"),
                                            8: review("skip", "being_acquired")})
    assert subject == "Buy signal: ABC. Skipped: XYZ" and "BUY XYZ" not in text
    line = "XYZ, Xyz Corp (signal 8, open until 2024-06-28): the company is being acquired. A takeover was signed. The page says: \"Both boards signed the agreement.\" [2]"
    assert text.index("SKIPPED BY THE TRADER") < text.index(line) < text.index(f"[2] {PAGE}") < text.index("You can still follow")


def test_a_sale_is_shown_in_full_even_if_the_trader_would_hold():
    facts = {"close": 40.0, "bought_on": "2024-01-02", "average_price": 100.0, "gain": -0.6}
    subject, text = signals_email([signal(action="sell", facts=facts, earliest_normal_sell=None)],
                                  {7: review("hold", "wrong_data")})
    assert subject == "Sell signal: ABC" and text.index("sell rule matches") < text.index("advice: HOLD, because the "
                                                                                          "service's figures")


def test_a_missing_review_is_said_only_if_the_trader_is_in_use():
    assert "Not reviewed by the Trader" in signals_email([signal()], {})[1]
    assert "Trader" not in signals_email([signal()])[1]


def test_a_hold_shows_its_proof():
    facts = {"close": 40.0, "bought_on": "2024-01-02", "average_price": 100.0, "gain": -0.6}
    text = signals_email([signal(action="sell", facts=facts, earliest_normal_sell=None)],
                         {7: review("hold", "being_acquired")})[1]
    assert 'Proof:    A takeover was signed. The page says: "Both boards signed the agreement." [1]' in text


def test_too_concentrated_needs_no_link():
    given = {**review("skip", "too_concentrated", None), "reasons_for": []}
    assert "): you would own too much of one sector.\n" in signals_email([signal(), signal(id=8, symbol="XYZ")],
                                                                         {8: given})[1]


def test_every_reason_to_skip_has_words():
    from quant_service.advice.reviews import SkipReason
    from quant_service.advice.texts import BECAUSE
    assert set(BECAUSE) == set(SkipReason)
