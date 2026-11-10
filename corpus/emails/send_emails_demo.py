#!/usr/bin/env python3
"""
send_emails_demo.py — Cashflow Copilot demo email injector
===========================================================
Reads emails.json from the same directory and sends each email to the demo
AR mailbox via the Gmail API, preserving original Date headers and spacing
sends 5-30 seconds apart to simulate natural inbox flow.

Configuration via environment variables:
  GMAIL_CREDENTIALS_JSON   Path to OAuth2 credentials JSON (from Google Cloud Console)
  GMAIL_TOKEN_JSON         Path to token JSON (auto-created on first run)
  DEMO_AR_MAILBOX          Target mailbox, e.g. ar@rimalcrest-distribution.example.com

Usage:
  pip install google-auth google-auth-oauthlib google-auth-httplib2 google-api-python-client
  GMAIL_CREDENTIALS_JSON=credentials.json GMAIL_TOKEN_JSON=token.json \
    DEMO_AR_MAILBOX=ar@rimalcrest-distribution.example.com \
    python send_emails_demo.py [--skip-already-sent]

Flags:
  --skip-already-sent    Skip emails already recorded in .sent_state.json
  --dry-run              Print what would be sent without actually sending
  --only-id <N>          Send only the email with id=N (useful for testing)
"""

import argparse
import base64
import json
import os
import random
import sys
import time
from datetime import datetime
from email.mime.text import MIMEText
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path

# ── Dependency check ──────────────────────────────────────────────────────────
try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
except ImportError:
    print("ERROR: Google API libraries not installed.")
    print("Run: pip install google-auth google-auth-oauthlib google-auth-httplib2 google-api-python-client")
    sys.exit(1)

# ── Config ────────────────────────────────────────────────────────────────────
SCOPES = ["https://www.googleapis.com/auth/gmail.send"]
SCRIPT_DIR = Path(__file__).parent
EMAILS_FILE = SCRIPT_DIR / "emails.json"
STATE_FILE  = SCRIPT_DIR / ".sent_state.json"

CREDENTIALS_PATH = os.environ.get("GMAIL_CREDENTIALS_JSON", "credentials.json")
TOKEN_PATH        = os.environ.get("GMAIL_TOKEN_JSON",       "token.json")
DEMO_AR_MAILBOX   = os.environ.get("DEMO_AR_MAILBOX",        "ar@rimalcrest-distribution.example.com")

MIN_DELAY_SECONDS = 5
MAX_DELAY_SECONDS = 30

# ── Auth ──────────────────────────────────────────────────────────────────────

def get_gmail_service():
    """Authenticate and return an authorised Gmail API service."""
    creds = None

    if Path(TOKEN_PATH).exists():
        creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not Path(CREDENTIALS_PATH).exists():
                print(f"ERROR: Credentials file not found at '{CREDENTIALS_PATH}'.")
                print("Download it from Google Cloud Console → APIs & Services → Credentials.")
                sys.exit(1)
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_PATH, SCOPES)
            creds = flow.run_local_server(port=0)

        with open(TOKEN_PATH, "w") as token_file:
            token_file.write(creds.to_json())
        print(f"Token saved to {TOKEN_PATH}")

    return build("gmail", "v1", credentials=creds)

# ── State management ──────────────────────────────────────────────────────────

def load_state() -> set:
    """Return set of already-sent email ids."""
    if STATE_FILE.exists():
        with open(STATE_FILE) as f:
            data = json.load(f)
        return set(data.get("sent_ids", []))
    return set()


def save_state(sent_ids: set):
    """Persist sent email ids to state file."""
    with open(STATE_FILE, "w") as f:
        json.dump({"sent_ids": sorted(sent_ids), "last_updated": datetime.utcnow().isoformat()}, f, indent=2)

# ── Email builder ─────────────────────────────────────────────────────────────

def build_raw_message(email: dict, override_to: str) -> str:
    """
    Build a base64url-encoded RFC 2822 message from an email record.
    Preserves the original Date header from the email record.
    """
    msg = MIMEText(email["body"], "plain", "utf-8")
    msg["From"]    = email["from"]
    msg["To"]      = override_to
    msg["Subject"] = email["subject"]

    # Preserve original date if parseable, else use now
    try:
        orig_dt = parsedate_to_datetime(
            email["date"].replace("+04:00", " +0400")
        )
        msg["Date"] = format_datetime(orig_dt)
    except Exception:
        msg["Date"] = format_datetime(datetime.utcnow())

    if email.get("thread_id"):
        msg["X-Demo-Thread-Id"] = email["thread_id"]

    if email.get("customer_code"):
        msg["X-Demo-Customer-Code"] = email["customer_code"]

    if email.get("category"):
        msg["X-Demo-Category"] = email["category"]

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
    return raw

# ── Sender ────────────────────────────────────────────────────────────────────

def send_email(service, email: dict, override_to: str, dry_run: bool = False) -> bool:
    """Send a single email via Gmail API. Returns True on success."""
    raw = build_raw_message(email, override_to)

    if dry_run:
        print(f"  [DRY RUN] Would send id={email['id']} | {email['subject'][:60]}")
        return True

    try:
        service.users().messages().send(
            userId="me",
            body={"raw": raw}
        ).execute()
        return True
    except HttpError as e:
        print(f"  ERROR sending id={email['id']}: {e}")
        return False

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Send Cashflow Copilot demo emails via Gmail API.")
    parser.add_argument("--skip-already-sent", action="store_true",
                        help="Skip emails already recorded in .sent_state.json")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print what would be sent without actually sending")
    parser.add_argument("--only-id", type=int, default=None,
                        help="Send only the email with this id (for testing)")
    args = parser.parse_args()

    # Load emails
    if not EMAILS_FILE.exists():
        print(f"ERROR: {EMAILS_FILE} not found.")
        sys.exit(1)

    with open(EMAILS_FILE, encoding="utf-8") as f:
        all_emails = json.load(f)

    print(f"Loaded {len(all_emails)} emails from {EMAILS_FILE}")
    print(f"Target mailbox: {DEMO_AR_MAILBOX}\n")

    # Filter
    if args.only_id is not None:
        emails_to_send = [e for e in all_emails if e["id"] == args.only_id]
        if not emails_to_send:
            print(f"ERROR: No email found with id={args.only_id}")
            sys.exit(1)
    else:
        emails_to_send = all_emails

    sent_ids = load_state()

    if args.skip_already_sent:
        before = len(emails_to_send)
        emails_to_send = [e for e in emails_to_send if e["id"] not in sent_ids]
        print(f"Skipping {before - len(emails_to_send)} already-sent emails.")

    if not emails_to_send:
        print("Nothing to send.")
        return

    print(f"Will send {len(emails_to_send)} email(s).\n")

    # Connect (skip for dry run)
    service = None
    if not args.dry_run:
        service = get_gmail_service()
        print("Gmail API authenticated.\n")

    # Send loop
    sent_count  = 0
    error_count = 0

    for i, email in enumerate(emails_to_send):
        print(f"[{i+1}/{len(emails_to_send)}] id={email['id']} | {email['category']:<30} | {email['subject'][:55]}")

        success = send_email(service, email, DEMO_AR_MAILBOX, dry_run=args.dry_run)

        if success:
            sent_count += 1
            sent_ids.add(email["id"])
            if not args.dry_run:
                save_state(sent_ids)
            print(f"         ✓ Sent")
        else:
            error_count += 1

        # Throttle between sends (skip for last item and dry run)
        if not args.dry_run and i < len(emails_to_send) - 1:
            delay = random.randint(MIN_DELAY_SECONDS, MAX_DELAY_SECONDS)
            print(f"         Waiting {delay}s before next send...")
            time.sleep(delay)

    print()
    print("── Summary ──────────────────────────────────────────────────────────")
    print(f"  Sent    : {sent_count}")
    print(f"  Errors  : {error_count}")
    if not args.dry_run:
        print(f"  State   : {STATE_FILE}")
    print("Done.")


if __name__ == "__main__":
    main()
