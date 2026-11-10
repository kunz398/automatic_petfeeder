"""
Standalone email-sending function using the Resend HTTP API (via `requests`).

Same approach used in the main valuation_project app
(middleware/app/core/email.py), extracted here as a self-contained,
dependency-light module you can drop into any other project.

Setup:
    pip install -r requirements.txt
    cp .env.example .env   # if you started from the example, otherwise just edit .env
    # fill in RESEND_API_KEY / RESEND_FROM_EMAIL in .env

Usage:
    from send_email import send_email

    send_email(
        to="someone@example.com",                 # str or list[str]
        subject="Hello",
        body_html="<p>Hi there</p>",
        attachments=["/path/to/file.pdf"],         # optional, see below
    )

Attachments may be given as:
    - a file path (str / Path) — read from disk, filename taken from the path
    - a (filename, bytes) tuple — for in-memory content with no file on disk
"""

import base64
import os
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

import requests
from dotenv import load_dotenv

load_dotenv()

RESEND_API_URL = "https://api.resend.com/emails"
RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
RESEND_FROM_EMAIL = os.getenv("RESEND_FROM_EMAIL", "")

AttachmentInput = Union[str, Path, Tuple[str, bytes]]


def _encode_attachment(attachment: AttachmentInput) -> dict:
    if isinstance(attachment, tuple):
        filename, content = attachment
        return {
            "filename": filename,
            "content": base64.b64encode(content).decode("ascii"),
        }

    path = Path(attachment)
    with open(path, "rb") as f:
        content = f.read()
    return {
        "filename": path.name,
        "content": base64.b64encode(content).decode("ascii"),
    }


def send_email(
    to: Union[str, Sequence[str]],
    subject: str,
    body_html: str,
    attachments: Optional[Sequence[AttachmentInput]] = None,
    from_email: Optional[str] = None,
) -> bool:
    """
    Sends an HTML email via the Resend API.

    Args:
        to: recipient email address, or a list of recipient addresses.
        subject: email subject line.
        body_html: HTML body content.
        attachments: optional list of file paths and/or (filename, bytes) tuples.
        from_email: optional override for the sender address; defaults to
            RESEND_FROM_EMAIL from the environment/.env file.

    Returns:
        True if the API accepted the email, False otherwise.
    """
    api_key = RESEND_API_KEY
    sender = from_email or RESEND_FROM_EMAIL

    if not api_key:
        print("RESEND_API_KEY not configured. Email not sent.")
        return False
    if not sender:
        print("RESEND_FROM_EMAIL not configured (and no from_email override given). Email not sent.")
        return False

    recipients = [to] if isinstance(to, str) else list(to)

    payload = {
        "from": sender,
        "to": recipients,
        "subject": subject,
        "html": body_html,
    }

    if attachments:
        payload["attachments"] = [_encode_attachment(a) for a in attachments]

    try:
        response = requests.post(
            RESEND_API_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=30,
        )
        if response.status_code >= 400:
            print(f"Resend API error sending to {recipients}: {response.status_code} {response.text}")
            return False

        result = response.json()
        print(f"Email sent to {recipients}. Message ID: {result.get('id')}")
        return True

    except Exception as e:
        print(f"An error occurred while sending email: {e}")
        return False


if __name__ == "__main__":
    send_email(
        to="test@example.com",
        subject="Test email",
        body_html="<p>This is a test email.</p>",
    )
