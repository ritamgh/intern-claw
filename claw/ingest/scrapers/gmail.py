"""
Gmail recruiter intake.

Setup (one-time):
  1. Create a Google Cloud project and enable the Gmail API.
  2. Download OAuth 2.0 credentials JSON → save as credentials.json.
  3. Run: python -m claw.ingest.gmail auth
     This opens a browser for consent and saves token.json.
  4. In .env set GMAIL_ENABLED=true.

After setup the scheduler runs automatically every 2 h.
"""

import base64
import logging
import re
import sys

from claw.config import resolve_app_path
from claw.tracing import traceable

logger = logging.getLogger(__name__)

# Regex patterns for common ATS job application URLs
_ATS_PATTERNS = [
    r"https?://[^\s\"'<>]+\.greenhouse\.io/jobs/[^\s\"'<>]+",
    r"https?://jobs\.lever\.co/[^\s\"'<>]+",
    r"https?://[^\s\"'<>]+\.ashbyhq\.com/[^\s\"'<>]+",
    r"https?://[^\s\"'<>]+\.workable\.com/[^\s\"'<>]+",
    r"https?://[^\s\"'<>]+\.smartrecruiters\.com/[^\s\"'<>]+",
    r"https?://[^\s\"'<>]+\.rippling\.com/jobs/[^\s\"'<>]+",
    r"https?://[^\s\"'<>]+\.breezy\.hr/[^\s\"'<>]+",
    r"https?://boards\.greenhouse\.io/[^\s\"'<>]+",
    r"https?://careers\.[^\s\"'<>]{3,}/[^\s\"'<>]{5,}",
    r"https?://jobs\.[^\s\"'<>]{3,}/[^\s\"'<>]{5,}",
]
_ATS_RE = re.compile("|".join(_ATS_PATTERNS), re.IGNORECASE)

_SENIOR_SIGNALS = {"senior", "staff", "principal", "lead", "director", "manager", "head of"}

_GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


def _extract_job_urls(text: str) -> list[str]:
    """Extract ATS job URLs from email text, deduped and stripped of trailing punctuation."""
    found = _ATS_RE.findall(text)
    return list(dict.fromkeys(u.rstrip(".,)>;") for u in found))


def _build_service(credentials_file: str, token_file: str):  # type: ignore[return]
    import os

    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise ImportError(
            "Gmail packages not installed. Run: pip install "
            "google-api-python-client google-auth-oauthlib"
        ) from exc

    credentials_path = resolve_app_path(credentials_file)
    token_path = resolve_app_path(token_file)

    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), _GMAIL_SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), _GMAIL_SCOPES)
            creds = flow.run_local_server(port=0)
        token_path.parent.mkdir(parents=True, exist_ok=True)
        with token_path.open("w") as f:
            f.write(creds.to_json())

    return build("gmail", "v1", credentials=creds)


def auth(
    credentials_file: str = "credentials.json",
    token_file: str = "token.json",
) -> None:
    """Run OAuth consent flow interactively. Call once before enabling Gmail scanning."""
    _build_service(credentials_file, token_file)
    print(f"✅ Gmail authorized. Token saved to {token_file}")


def _decode_body(payload: dict) -> str:
    """Recursively decode email payload parts to plain text."""
    data = payload.get("body", {}).get("data", "")
    if data:
        try:
            return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
        except Exception:
            return ""
    result: list[str] = []
    for part in payload.get("parts", []):
        if part.get("mimeType", "").startswith("text/"):
            result.append(_decode_body(part))
    return " ".join(result)


def _header(msg: dict, name: str) -> str:
    for h in msg.get("payload", {}).get("headers", []):
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def _mark_message_read(service, message_id: str) -> None:
    service.users().messages().modify(
        userId="me",
        id=message_id,
        body={"removeLabelIds": ["UNREAD"]},
    ).execute()


@traceable(
    run_type="tool",
    name="scrapers.gmail",
    process_inputs=lambda inputs: {
        "label": inputs.get("label"),
        "max_messages": inputs.get("max_messages"),
    },
    process_outputs=lambda output: {
        "ingested": len(output),
        "new": sum(1 for _job, is_new in output if is_new),
    },
)
async def scrape_gmail_jobs(
    *,
    credentials_file: str = "credentials.json",
    token_file: str = "token.json",
    label: str = "Recruiters",
    max_messages: int = 20,
) -> list[tuple[object, bool]]:
    """
    Fetch unread recruiter emails from Gmail, extract ATS URLs, and ingest them.
    Returns list of (job, is_new) tuples.
    """
    import asyncio

    from claw.ingest.url import ingest_url

    try:
        # Look up _build_service via the public module so unittest.mock.patch
        # targeting 'claw.ingest.gmail._build_service' is honoured at call time.
        import sys

        _gmail_mod = sys.modules.get("claw.ingest.gmail")
        _bs = (
            _gmail_mod._build_service  # type: ignore[union-attr]
            if _gmail_mod is not None and hasattr(_gmail_mod, "_build_service")
            else _build_service
        )
        service = await asyncio.get_event_loop().run_in_executor(
            None, lambda: _bs(credentials_file, token_file)
        )
    except Exception as exc:
        logger.error("Gmail auth failed (run 'python -m claw.ingest.gmail auth'): %s", exc)
        return []

    # Resolve label name → label ID
    try:
        labels_resp = service.users().labels().list(userId="me").execute()
        label_ids = [lbl["id"] for lbl in labels_resp.get("labels", []) if lbl.get("name") == label]
        if not label_ids:
            logger.warning(
                "Gmail label %r not found. Create it in Gmail and assign to recruiter emails.",
                label,
            )
            return []
        label_id = label_ids[0]
    except Exception as exc:
        logger.error("Failed to list Gmail labels: %s", exc)
        return []

    # Fetch unread messages with the recruiter label
    try:
        msgs_resp = (
            service.users()
            .messages()
            .list(userId="me", labelIds=[label_id, "UNREAD"], maxResults=max_messages)
            .execute()
        )
    except Exception as exc:
        logger.error("Failed to list Gmail messages: %s", exc)
        return []

    messages = msgs_resp.get("messages", [])
    if not messages:
        logger.info("Gmail scan: no unread recruiter emails")
        return []

    results: list[tuple[object, bool]] = []
    for meta in messages:
        keep_unread_for_retry = False
        try:
            msg = (
                service.users().messages().get(userId="me", id=meta["id"], format="full").execute()
            )
            subject = _header(msg, "Subject")

            # Skip obvious senior-role emails early
            if any(s in subject.lower() for s in _SENIOR_SIGNALS):
                logger.debug("Gmail: skipping senior email: %s", subject[:60])
            else:
                body = _decode_body(msg.get("payload", {}))
                urls = _extract_job_urls(body)

                if not urls:
                    logger.debug("Gmail: no ATS URLs found in message %s", meta["id"])

                for url in urls[:3]:  # max 3 ATS URLs per email
                    try:
                        job, is_new = await ingest_url(url, source="gmail")
                        if is_new:
                            logger.info(
                                "Gmail new job from %r: %s — %s",
                                subject[:40],
                                job.company,
                                job.title,
                            )
                        results.append((job, is_new))
                    except Exception as exc:
                        keep_unread_for_retry = True
                        logger.warning("Failed to ingest Gmail URL %s: %s", url[:80], exc)

        except Exception as exc:
            keep_unread_for_retry = True
            logger.warning("Failed to process Gmail message %s: %s", meta["id"], exc)
        finally:
            if keep_unread_for_retry:
                logger.info("Keeping Gmail message %s unread for retry", meta["id"])
                continue

            try:
                _mark_message_read(service, meta["id"])
            except Exception as exc:
                logger.warning("Failed to mark Gmail message %s as read: %s", meta["id"], exc)

    return results


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "auth":
        auth()
    else:
        print("Usage: python -m claw.ingest.gmail auth")
