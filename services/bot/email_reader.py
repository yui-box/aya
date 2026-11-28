import html
import os
import re
from dataclasses import dataclass
from datetime import date, timedelta

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


@dataclass
class EmailMeta:
    sender: str
    subject: str
    snippet: str
    date: str
    thread_id: str
    message_id: str


def _get_credentials() -> Credentials:
    creds_path = os.environ["GOOGLE_CREDENTIALS_PATH"]
    token_path = os.path.join(os.path.dirname(creds_path), "token.json")

    creds = None
    if os.path.exists(token_path):
        creds = Credentials.from_authorized_user_file(token_path, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(creds_path, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(token_path, "w") as fh:
            fh.write(creds.to_json())

    return creds


def _is_blocked(from_header: str, block_patterns: list[str]) -> bool:
    if not block_patterns:
        return False
    match = re.search(r"<([^>]+)>", from_header)
    email_addr = match.group(1).lower() if match else from_header.lower()
    for pattern in block_patterns:
        p = pattern.lower().strip()
        if not p:
            continue
        if "@" in p:
            # Pattern like "notifications@" — substring match on full address
            if p in email_addr:
                return True
        else:
            # Domain pattern like "github.com" — match domain suffix
            domain_part = email_addr.split("@")[-1] if "@" in email_addr else email_addr
            if domain_part == p or domain_part.endswith("." + p):
                return True
    return False


def fetch_pending_yesterday() -> list[EmailMeta]:
    """Return emails received yesterday that are likely pending a reply.

    Excludes newsletters, automated senders, block-listed domains, and threads
    where the authenticated user sent the last message.
    """
    yesterday = date.today() - timedelta(days=1)
    after = yesterday.strftime("%Y/%m/%d")
    before = (yesterday + timedelta(days=1)).strftime("%Y/%m/%d")

    query = (
        f"after:{after} before:{before} "
        "-from:noreply -from:no-reply "
        "-label:promotions -label:updates -label:forums"
    )

    block_patterns = [
        p.strip()
        for p in os.environ.get("EMAIL_BLOCK_DOMAINS", "").split(",")
        if p.strip()
    ]

    service = build("gmail", "v1", credentials=_get_credentials())

    profile = service.users().getProfile(userId="me").execute()
    own_email = profile["emailAddress"].lower()

    result = service.users().messages().list(userId="me", q=query).execute()
    stubs = result.get("messages", [])

    emails: list[EmailMeta] = []
    thread_last_is_own: dict[str, bool] = {}

    for stub in stubs:
        msg = service.users().messages().get(
            userId="me",
            id=stub["id"],
            format="metadata",
            metadataHeaders=["From", "Subject", "Date"],
        ).execute()

        headers = {h["name"]: h["value"] for h in msg["payload"]["headers"]}
        from_header = headers.get("From", "")
        thread_id = msg["threadId"]

        if _is_blocked(from_header, block_patterns):
            continue

        if thread_id not in thread_last_is_own:
            thread = service.users().threads().get(
                userId="me",
                id=thread_id,
                format="metadata",
                metadataHeaders=["From"],
            ).execute()
            last_msg = thread["messages"][-1]
            last_headers = {h["name"]: h["value"] for h in last_msg["payload"]["headers"]}
            last_from = last_headers.get("From", "").lower()
            thread_last_is_own[thread_id] = own_email in last_from

        if thread_last_is_own[thread_id]:
            continue

        emails.append(EmailMeta(
            sender=from_header,
            subject=headers.get("Subject", "(no subject)"),
            snippet=html.unescape(msg.get("snippet", "")),
            date=headers.get("Date", ""),
            thread_id=thread_id,
            message_id=stub["id"],
        ))

    return emails
