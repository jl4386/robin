"""Email notifications via SMTP.

Sends daily summaries, approval requests, retro reports, and halt alerts.
Supports bilingual (EN + ZH) combined emails.
"""

from __future__ import annotations

import email.mime.multipart as mp
import email.mime.text as mt
import smtplib
from datetime import datetime
from pathlib import Path
from typing import Literal

from robin.config import AppConfig, Secrets, get_config, get_secrets


TriggerType = Literal[
    "daily_summary", "retro_report", "approval_request",
    "agent_halted", "model_swap", "deep_review",
]


class EmailSender:
    def __init__(self, cfg: AppConfig | None = None, secrets: Secrets | None = None):
        self._cfg = cfg or get_config()
        self._secrets = secrets or get_secrets()
        self._email_cfg = self._cfg.notifications.channels.get("email")

    @property
    def enabled(self) -> bool:
        return (
            self._email_cfg is not None
            and self._email_cfg.enabled
            and bool(self._secrets.email_user)
        )

    def _should_send(self, trigger: TriggerType) -> bool:
        if not self.enabled:
            return False
        return trigger in (self._email_cfg.triggers if self._email_cfg else [])

    def _send(self, subject: str, body: str, html_body: str | None = None) -> bool:
        """Send an email via SMTP."""
        if not self.enabled or not self._email_cfg:
            return False

        msg = mp.MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = self._secrets.email_user
        msg["To"] = self._secrets.email_to or self._secrets.email_user

        msg.attach(mt.MIMEText(body, "plain", "utf-8"))
        if html_body:
            msg.attach(mt.MIMEText(html_body, "html", "utf-8"))

        try:
            with smtplib.SMTP(self._email_cfg.host, self._email_cfg.port) as server:
                server.starttls()
                server.login(self._secrets.email_user, self._secrets.email_app_password)
                server.send_message(msg)
            return True
        except Exception as e:
            print(f"[email] Failed to send: {e}")
            return False

    def _bilingual_body(self, en: str, zh: str) -> str:
        """Combine EN and ZH content based on config."""
        i18n = self._cfg.i18n
        if "zh" not in i18n.languages:
            return en
        if "en" not in i18n.languages:
            return zh
        if i18n.email_format == "combined":
            return f"{en}\n\n{'=' * 60}\n\n{zh}"
        return en  # separate format handled by calling code

    # -------------------------------------------------------------------
    # Trigger-specific senders
    # -------------------------------------------------------------------

    def send_daily_summary(self, summary_en: str, summary_zh: str = "") -> bool:
        if not self._should_send("daily_summary"):
            return False
        today = datetime.now().strftime("%Y-%m-%d")
        body = self._bilingual_body(summary_en, summary_zh)
        return self._send(f"[Robin] Daily Summary — {today}", body)

    def send_approval_request(
        self,
        ticker: str,
        side: str,
        quantity: float,
        reason: str,
        reasoning: str,
    ) -> bool:
        if not self._should_send("approval_request"):
            return False

        body = (
            f"Trade Approval Needed\n"
            f"{'=' * 40}\n\n"
            f"Action: {side.upper()} {quantity} {ticker}\n"
            f"Reason for approval: {reason}\n\n"
            f"Agent reasoning:\n{reasoning}\n\n"
            f"Reply YES to approve or NO to reject.\n"
            f"Agent will check on next poll cycle (within 15 min).\n"
        )
        return self._send(f"[Robin] Approval: {side.upper()} {quantity} {ticker}", body)

    def send_agent_halted(self, reason: str) -> bool:
        if not self._should_send("agent_halted"):
            return False

        body = (
            f"Agent Halted\n"
            f"{'=' * 40}\n\n"
            f"Reason: {reason}\n\n"
            f"The agent has switched to dry_run mode and will not "
            f"execute trades until the next trading day.\n"
        )
        return self._send("[Robin] AGENT HALTED", body)

    def send_retro_report(self, en_content: str, zh_content: str = "") -> bool:
        if not self._should_send("retro_report"):
            return False
        today = datetime.now().strftime("%Y-%m-%d")
        body = self._bilingual_body(en_content, zh_content)
        return self._send(f"[Robin] Retrospective — {today}", body)

    def send_model_swap(self, old_model: str, new_model: str) -> bool:
        if not self._should_send("model_swap"):
            return False

        body = (
            f"Model Swap Detected\n"
            f"{'=' * 40}\n\n"
            f"Previous: {old_model}\n"
            f"New: {new_model}\n\n"
            f"A deep review has been triggered to establish a baseline "
            f"for comparing model performance.\n"
        )
        return self._send(f"[Robin] Model Swap: {old_model} → {new_model}", body)

    def send_deep_review(self, en_content: str, zh_content: str = "") -> bool:
        if not self._should_send("deep_review"):
            return False
        today = datetime.now().strftime("%Y-%m-%d")
        body = self._bilingual_body(en_content, zh_content)
        return self._send(f"[Robin] Deep Review — {today}", body)


# Check for approval replies via IMAP (simplified)
def check_approval_replies(secrets: Secrets | None = None) -> list[dict]:
    """Check for YES/NO replies to approval emails.

    Returns list of {'ticker': str, 'approved': bool} dicts.
    Uses IMAP to scan recent replies to [Robin] Approval emails.
    """
    secrets = secrets or get_secrets()
    if not secrets.email_user or not secrets.email_app_password:
        return []

    import imaplib
    import email as email_lib

    # Derive IMAP host from SMTP host
    cfg = get_config()
    email_cfg = cfg.notifications.channels.get("email")
    if not email_cfg:
        return []

    smtp_host = email_cfg.host
    imap_host = smtp_host.replace("smtp.", "imap.")

    approvals: list[dict] = []
    try:
        with imaplib.IMAP4_SSL(imap_host) as imap:
            imap.login(secrets.email_user, secrets.email_app_password)
            imap.select("INBOX")

            # Search for recent replies to Robin approval emails
            _, msg_ids = imap.search(None, '(SUBJECT "[Robin] Approval" UNSEEN)')
            for msg_id in msg_ids[0].split():
                _, data = imap.fetch(msg_id, "(RFC822)")
                if not data or not data[0]:
                    continue
                raw = data[0]
                if isinstance(raw, tuple):
                    raw = raw[1]
                msg = email_lib.message_from_bytes(raw)

                body = ""
                if msg.is_multipart():
                    for part in msg.walk():
                        if part.get_content_type() == "text/plain":
                            body = part.get_payload(decode=True).decode("utf-8", errors="ignore")
                            break
                else:
                    body = msg.get_payload(decode=True).decode("utf-8", errors="ignore")

                # Parse subject for ticker
                subject = msg.get("Subject", "")
                # Subject format: "Re: [Robin] Approval: BUY 3 AAPL"
                ticker = ""
                if "Approval:" in subject:
                    parts = subject.split("Approval:")[-1].strip().split()
                    if len(parts) >= 3:
                        ticker = parts[2]

                # Check for YES/NO in body
                first_line = body.strip().split("\n")[0].strip().upper()
                if "YES" in first_line:
                    approvals.append({"ticker": ticker, "approved": True})
                elif "NO" in first_line:
                    approvals.append({"ticker": ticker, "approved": False})

                # Mark as read
                imap.store(msg_id, "+FLAGS", "\\Seen")

    except Exception as e:
        print(f"[email] Failed to check approval replies: {e}")

    return approvals
