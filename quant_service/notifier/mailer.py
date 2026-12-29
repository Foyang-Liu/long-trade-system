"""Sends emails to you, and remembers for each one whether it worked."""
import re
import smtplib
import sqlite3
import ssl
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol

from quant_service.config import EmailSettings

TIMEOUT_SECONDS = 30
IMPLICIT_TLS_PORT = 465


class EmailFailed(Exception):
    """The mail server could not be reached or refused the email. The message holds no address or password."""


class Mailer(Protocol):
    def send(self, subject: str, text: str) -> object: ...


class SmtpMailer:
    """Uses your own mail account. The connection is always encrypted."""

    def __init__(self, settings: EmailSettings):
        self._settings = settings

    def send(self, subject: str, text: str) -> None:
        settings, message = self._settings, EmailMessage()
        if not (settings.sender + settings.to).isascii() or not (settings.sender + settings.to).isprintable():
            raise EmailFailed("An email address contains a special character. Check EMAIL_TO and EMAIL_FROM in .env, "
                              "or SMTP_USER if EMAIL_FROM is empty")
        message["Subject"], message["From"], message["To"] = subject, settings.sender, settings.to
        message.set_content(text)
        try:
            with self._connect() as server:
                server.login(settings.user, settings.password)
                server.send_message(message)
        except UnicodeError:  # Its message shows a character of the password.
            raise EmailFailed("SMTP_HOST, SMTP_USER or SMTP_PASSWORD in .env contains a special character. A copied "
                              "password often has special spaces: type the spaces again, or leave them out") from None
        except ssl.SSLCertVerificationError:  # Also a ValueError in Python, so never catch that here.
            raise EmailFailed("The mail server's security certificate could not be verified, so nothing was sent. "
                              "Check SMTP_HOST in .env, and the date and time of this computer") from None
        except smtplib.SMTPAuthenticationError:
            raise EmailFailed("The mail server refused the user name or password. Check SMTP_USER and SMTP_PASSWORD "
                              "in .env") from None
        except smtplib.SMTPServerDisconnected:  # Gmail does this when the password is not an app password.
            raise EmailFailed("The mail server ended the connection. Check SMTP_USER and SMTP_PASSWORD in .env first: "
                              "Gmail needs an app password, not your normal one. If they are right, check SMTP_HOST "
                              "and SMTP_PORT") from None
        except smtplib.SMTPNotSupportedError:
            raise EmailFailed("The mail server offers no encrypted sign-in. "
                              "Check SMTP_HOST and SMTP_PORT in .env") from None
        except (smtplib.SMTPException, OSError) as error:  # The full message could contain addresses.
            raise EmailFailed(f"The email could not be sent ({type(error).__name__}). Check SMTP_HOST, SMTP_PORT and "
                              "the internet connection") from None

    def _connect(self) -> smtplib.SMTP:
        host, port = self._settings.host, self._settings.port
        trusted = ssl.create_default_context()  # Checks that this really is the mail server.
        if port == IMPLICIT_TLS_PORT:
            return smtplib.SMTP_SSL(host, port, timeout=TIMEOUT_SECONDS, context=trusted)
        server = smtplib.SMTP(host, port, timeout=TIMEOUT_SECONDS)
        try:
            server.starttls(context=trusted)
        except BaseException:
            server.close()
            raise
        return server


class FolderMailer:
    """Writes each email to a text file instead of sending it. Used for practice."""

    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def send(self, subject: str, text: str) -> Path:
        number = len(list(self.folder.glob("*.txt"))) + 1
        name = re.sub(r"[^a-z0-9]+", "-", subject.lower()).strip("-")[:60]
        path = self.folder / f"{number:03}-{name}.txt"
        path.write_text(f"Subject: {subject}\n\n{text}")
        return path


def send_email(conn: sqlite3.Connection, mailer: Mailer, subject: str, text: str, now: datetime) -> bool:
    """Send and remember the result. Returns whether it was sent."""
    problem = None
    try:
        mailer.send(subject, text)
    except EmailFailed as error:
        problem = str(error)
    with conn:
        conn.execute("INSERT INTO emails (subject, tried_at, error) VALUES (?, ?, ?)",
                     (subject, now.isoformat(), problem))
    return problem is None


def failing_since(conn: sqlite3.Connection) -> tuple[str, str] | None:
    """When sending started to fail, and the newest error. None if the last email was sent."""
    last = conn.execute("SELECT error FROM emails ORDER BY id DESC LIMIT 1").fetchone()
    if last is None or last["error"] is None:
        return None
    first = conn.execute("SELECT MIN(tried_at) FROM emails WHERE id > "
                         "COALESCE((SELECT MAX(id) FROM emails WHERE error IS NULL), 0)").fetchone()[0]
    return first, last["error"]
