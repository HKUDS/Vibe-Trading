"""Email channel implementation using IMAP polling + SMTP replies."""

import asyncio
import html
import imaplib
import logging
import mimetypes
import re
import shlex
import smtplib
from contextlib import suppress
from dataclasses import dataclass, replace
from email import policy
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parseaddr
from fnmatch import fnmatch
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from src.channels import email_probe
from src.channels.base import BaseChannel
from src.channels.bus.events import DeliveryReceipt, OutboundMessage
from src.channels.bus.queue import MessageBus
from src.channels.rich_text import render_email_html
from src.channels.utils import email_tls_context, get_media_dir, safe_filename, send_imap_id

logger = logging.getLogger(__name__)

# Maximum raw RFC822 message size fetched/parsed per inbound email. Checked
# against IMAP RFC822.SIZE before downloading BODY.PEEK[] (and re-verified on
# the fetched payload) so oversized messages cannot exhaust memory or bandwidth.
EMAIL_MAX_MESSAGE_BYTES = 15 * 1024 * 1024  # 15 MiB
# Hard cap on the preflight minimal header slice (From + Authentication-Results).
EMAIL_MAX_HEADER_BYTES = 256 * 1024  # 256 KiB
_IMAP_PREFLIGHT_QUERY = (
    "(UID RFC822.SIZE BODY.PEEK[HEADER.FIELDS (FROM AUTHENTICATION-RESULTS)])"
)


class EmailConfig(BaseModel):
    """Email channel configuration (IMAP inbound + SMTP outbound)."""

    enabled: bool = False
    consent_granted: bool = False

    imap_host: str = ""
    imap_port: int = 993
    imap_username: str = ""
    imap_password: str = ""
    imap_mailbox: str = "INBOX"
    imap_use_ssl: bool = True
    # With imap_use_ssl off, upgrade with STARTTLS before LOGIN, as
    # smtp_use_tls does for SMTP. Off sends the password in plain text.
    imap_use_tls: bool = True

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    # Operator-managed secret used only for explicitly protected PDF reports.
    pdf_password: str = Field(default="", repr=False)
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False
    # Certificate + hostname verification on every TLS path (implicit SSL and
    # STARTTLS, IMAP and SMTP); False only for self-signed / internal-CA servers.
    verify_tls: bool = True
    from_address: str = ""

    auto_reply_enabled: bool = True
    poll_interval_seconds: int = 30
    mark_seen: bool = True
    post_action: Literal["delete", "move"] | None = None
    post_action_move_mailbox: str | None = None
    post_action_expunge: bool = False
    post_action_ignore_skipped: bool = True
    max_body_chars: int = 12000
    subject_prefix: str = "Re: "
    allow_from: list[str] = Field(default_factory=list)

    # Email authentication verification (anti-spoofing)
    verify_dkim: bool = True   # Require Authentication-Results with dkim=pass
    verify_spf: bool = True    # Require Authentication-Results with spf=pass
    # authserv-id of the mail server this deployment's own inbox provider
    # stamps on delivery (the token right after "Authentication-Results:",
    # e.g. "mx.google.com") -- required to trust any spf=pass/dkim=pass
    # verdict at all. Without it there is no way to tell that header apart
    # from one an attacker forged in the message before it ever reached a
    # real authenticating server, so verification fails closed until it is
    # set. Find it by looking at the Authentication-Results header on any
    # genuine email already in the inbox. The receiver must strip untrusted
    # copies bearing this ID (RFC 8601 section 5); the string is not a signature.
    trusted_authserv_id: str = ""

    # Attachment handling — set allowed types to enable (e.g. ["application/pdf", "image/*"], or ["*"] for all)
    allowed_attachment_types: list[str] = Field(default_factory=list)
    max_attachment_size: int = 2_000_000  # 2MB per attachment
    max_attachments_per_email: int = 5


@dataclass
class _ServerFeatures:
    move: bool
    uidplus: bool
    uid_store: bool | None = None


class EmailChannel(BaseChannel):
    """
    Email channel.

    Inbound:
    - Poll IMAP mailbox for unread messages.
    - Convert each message into an inbound event.

    Outbound:
    - Send responses via SMTP back to the sender address.
    """

    name = "email"
    display_name = "Email"
    delivery_target_label = "Recipient email address"
    delivery_target_kind = "email_address"
    delivery_target_placeholder = "name@example.com"
    delivery_target_input_type = "email"
    supports_connection_test = True
    hot_reload_noop_keys = frozenset({"allow_from"})
    _IMAP_RECONNECT_MARKERS = (
        "disconnected for inactivity",
        "eof occurred in violation of protocol",
        "socket error",
        "connection reset",
        "broken pipe",
        "bye",
    )
    _IMAP_MISSING_MAILBOX_MARKERS = (
        "mailbox doesn't exist",
        "select failed",
        "no such mailbox",
        "can't open mailbox",
        "does not exist",
    )

    @classmethod
    def default_config(cls) -> dict[str, Any]:
        return EmailConfig().model_dump(by_alias=True)

    def __init__(self, config: Any, bus: MessageBus):
        if isinstance(config, dict):
            config = EmailConfig.model_validate(config)
        super().__init__(config, bus)
        self.config: EmailConfig = config
        self._self_addresses = self._collect_self_addresses()
        self._last_subject_by_chat: dict[str, str] = {}
        self._last_message_id_by_chat: dict[str, str] = {}
        self._processed_uids: set[str] = set()  # Capped to prevent unbounded growth
        self._MAX_PROCESSED_UIDS = 100000
        self._stop_polling = asyncio.Event()
        self._poll_finished: asyncio.Event | None = None

    async def start(self) -> None:
        """Start polling IMAP for inbound emails."""
        if not self.config.consent_granted:
            self.logger.warning(
                "Email channel disabled: consent_granted is false. "
                "Set channels.email.consentGranted=true after explicit user permission."
            )
            return

        if not self._validate_config():
            return

        if self._poll_finished is not None:
            return
        self._poll_finished = asyncio.Event()
        self._stop_polling.clear()
        self._running = True
        try:
            await self._poll()
        finally:
            self._running = False
            self._poll_finished.set()
            self._poll_finished = None

    async def _poll(self) -> None:
        if not self.config.verify_dkim and not self.config.verify_spf:
            self.logger.warning(
                "DKIM and SPF verification are both DISABLED. "
                "Emails with spoofed From headers will be accepted. "
                "Set verify_dkim=true and verify_spf=true for anti-spoofing protection."
            )
        elif not self.config.trusted_authserv_id:
            self.logger.warning(
                "verify_spf/verify_dkim are on but trusted_authserv_id is not "
                "set, so no Authentication-Results header can be trusted "
                "(there is no way to tell your provider's real header apart "
                "from one an attacker forged before the message ever reached "
                "an authenticating server). Every inbound email will be "
                "rejected until you set trusted_authserv_id to the "
                "authserv-id your provider stamps -- copy it from the "
                "Authentication-Results header on any genuine email already "
                "in this inbox."
            )
        self.logger.info("Starting Email channel (IMAP polling mode)...")

        poll_seconds = max(5, int(self.config.poll_interval_seconds))
        while self._running:
            try:
                inbound_items, skipped_uids = await asyncio.to_thread(self._fetch_new_messages)
                should_apply_post_action = self._should_apply_post_action()
                post_actions_uids: set[str] = set()
                for item in inbound_items:
                    sender = item["sender"]
                    subject = item.get("subject", "")
                    message_id = item.get("message_id", "")

                    if subject:
                        self._last_subject_by_chat[sender] = subject
                    if message_id:
                        self._last_message_id_by_chat[sender] = message_id

                    try:
                        await self._handle_message(
                            sender_id=sender,
                            chat_id=sender,
                            content=item["content"],
                            media=item.get("media") or None,
                            metadata=item.get("metadata", {}),
                        )
                    except Exception:
                        self.logger.exception("Error delivering email from %s", sender)
                        continue

                    uid = str((item.get("metadata") or {}).get("uid") or "")
                    if uid and should_apply_post_action:
                        post_actions_uids.add(uid)

                if should_apply_post_action and not self.config.post_action_ignore_skipped:
                    post_actions_uids.update(skipped_uids)

                # An in-flight to_thread fetch completes and
                # its already-fetched batch is still delivered above (dropping it
                # would LOSE messages already marked seen during fetch), but the
                # destructive delete/move post-actions of a stale config are
                # skipped once stopped — non-destructive wins.
                if post_actions_uids and self._running:
                    await asyncio.to_thread(self._apply_post_actions_batch, sorted(post_actions_uids))
            except Exception:
                self.logger.exception("Polling error")

            if not self._running:
                break
            with suppress(TimeoutError):
                await asyncio.wait_for(self._stop_polling.wait(), timeout=poll_seconds)

    async def stop(self) -> None:
        """Wake an idle poller and let any already-fetched batch finish."""
        self._running = False
        self._stop_polling.set()
        # A hot-reloaded adapter runs outside the manager's initial gather.
        if self._poll_finished is not None:
            await self._poll_finished.wait()

    async def test_connection(self) -> dict[str, Any]:
        """Validate the email credentials with a standalone IMAP + SMTP probe.

        Delegates to :func:`src.channels.email_probe.test_connection`; see
        that function for the full contract (codes, scrubbing, no sending).
        """
        return await email_probe.test_connection(self.config)

    async def send_with_receipt(self, msg: OutboundMessage) -> DeliveryReceipt:
        """Require an explicit single recipient and a completed SMTP call.

        Args:
            msg: Proactive message, including optional protected PDF settings.

        Returns:
            SMTP acceptance, never a claim that a person has read the mail.
        """
        from src.channels.delivery import DeliveryFailure, valid_address

        if not valid_address("email", msg.chat_id) or msg.metadata.get("_progress"):
            raise DeliveryFailure("invalid_target")
        try:
            return await super().send_with_receipt(replace(msg, metadata={**msg.metadata, "force_send": True}))
        except smtplib.SMTPRecipientsRefused as exc:
            # A notification has exactly one envelope recipient.
            code = next(iter(exc.recipients.values()), (0, b""))[0]
        except smtplib.SMTPResponseException as exc:
            code = exc.smtp_code
        if 400 <= code < 500:
            raise DeliveryFailure("temporary")
        if 500 <= code < 600:
            raise DeliveryFailure("rejected")
        raise DeliveryFailure("unknown")

    async def send(self, msg: OutboundMessage) -> None:
        """Send email via SMTP; explicit scheduled sends fail visibly if disabled."""
        force_send = bool((msg.metadata or {}).get("force_send"))
        if not self.config.consent_granted:
            if force_send:
                raise RuntimeError("Email delivery requires consent_granted")
            self.logger.warning("Skip email send: consent_granted is false")
            return

        if not self.config.smtp_host:
            if force_send:
                raise RuntimeError("Email delivery requires smtp_host")
            self.logger.warning("SMTP host not configured")
            return

        # Skip progress messages to prevent sending an empty email after each tool call
        if (msg.metadata or {}).get("_progress"):
            self.logger.debug("Skip progress message to %s", msg.chat_id)
            return

        to_addr = msg.chat_id.strip()
        if not to_addr:
            self.logger.warning("Missing recipient address")
            return

        # Determine if this is a reply (recipient has sent us an email before)
        is_reply = to_addr in self._last_subject_by_chat

        # autoReplyEnabled only controls automatic replies, not proactive sends
        if is_reply and not self.config.auto_reply_enabled and not force_send:
            self.logger.info("Skip automatic reply to %s: auto_reply_enabled is false", to_addr)
            return

        base_subject = self._last_subject_by_chat.get(to_addr, "vibe-trading reply")
        subject = self._reply_subject(base_subject)
        if msg.metadata and isinstance(msg.metadata.get("subject"), str):
            override = msg.metadata["subject"].strip()
            if override:
                subject = override

        attachments: list[tuple[bytes, str, str, str]] = []
        failed_attachments: list[str] = []
        max_attachment_size = max(0, int(self.config.max_attachment_size))
        max_attachment_count = max(0, int(self.config.max_attachments_per_email))
        for media_path in msg.media or []:
            path = Path(media_path)
            filename = path.name or "attachment"
            if len(attachments) >= max_attachment_count:
                failed_attachments.append(f"[attachment: {filename} - too many attachments]")
                self.logger.warning("Attachment count limit reached, skipping: %s", media_path)
                continue
            if not path.is_file():
                failed_attachments.append(f"[attachment: {filename} - send failed]")
                self.logger.warning("Attachment not found, skipping: %s", media_path)
                continue
            try:
                size = path.stat().st_size
                if max_attachment_size <= 0 or size > max_attachment_size:
                    failed_attachments.append(f"[attachment: {filename} - too large]")
                    self.logger.warning(
                        "Attachment too large, skipping: %s (%s > %s bytes)",
                        media_path,
                        size,
                        max_attachment_size,
                    )
                    continue
                data = path.read_bytes()
                ctype, _ = mimetypes.guess_type(str(path))
                if ctype is None:
                    ctype = "application/octet-stream"
                maintype, subtype = ctype.split("/", 1)
                attachments.append((data, maintype, subtype, filename))
                self.logger.info("Attached file: %s", filename)
            except Exception:
                failed_attachments.append(f"[attachment: {filename} - send failed]")
                self.logger.exception("Failed to attach file %s", media_path)

        content = msg.content or ""
        if failed_attachments:
            fallback = "\n".join(failed_attachments)
            content = f"{content.rstrip()}\n\n{fallback}" if content.strip() else fallback

        delivery_format = (msg.metadata or {}).get("delivery_format")
        if delivery_format not in {"html", "pdf"}:
            delivery_format = None
        metadata = msg.metadata or {}
        protect_pdf = metadata.get("protect_pdf") is True
        if protect_pdf and delivery_format != "pdf":
            raise ValueError("PDF protection requires PDF delivery")
        if protect_pdf and not self.config.pdf_password:
            raise RuntimeError("PDF protection requested but no PDF password is configured")

        email_msg = EmailMessage()
        email_msg["From"] = self.config.from_address or self.config.smtp_username or self.config.imap_username
        email_msg["To"] = to_addr
        email_msg["Subject"] = subject

        generated_pdf: bytes | None = None
        if delivery_format == "pdf":
            # Keep the report out of the message body when PDF delivery is
            # requested; a render failure must not silently send it as plain text.
            notice = "Report attached as PDF."
            email_msg.set_content(notice)
            email_msg.add_alternative(render_email_html(notice), subtype="html")
            try:
                from src.channels.rich_text import render_email_pdf

                generated_pdf = await asyncio.to_thread(render_email_pdf, content)
                if protect_pdf:
                    generated_pdf = await asyncio.to_thread(self._encrypt_pdf, generated_pdf)
            except Exception:
                self.logger.exception("Failed to render required PDF attachment")
                raise
        else:
            email_msg.set_content(content)
            if delivery_format == "html":
                email_msg.add_alternative(render_email_html(content), subtype="html")

        for data, maintype, subtype, filename in attachments:
            email_msg.add_attachment(
                data,
                maintype=maintype,
                subtype=subtype,
                filename=filename,
            )
        if generated_pdf is not None:
            email_msg.add_attachment(
                generated_pdf,
                maintype="application",
                subtype="pdf",
                filename="vibe-trading-report.pdf",
            )

        in_reply_to = self._last_message_id_by_chat.get(to_addr)
        if in_reply_to:
            email_msg["In-Reply-To"] = in_reply_to
            email_msg["References"] = in_reply_to

        try:
            await asyncio.to_thread(self._smtp_send, email_msg)
        except Exception:
            self.logger.error("SMTP delivery failed")
            raise

    def _encrypt_pdf(self, pdf_data: bytes) -> bytes:
        """Encrypt a generated PDF with the private channel password."""
        password = self.config.pdf_password
        if not password:
            raise RuntimeError("PDF protection requested but no PDF password is configured")

        try:
            from pypdf import PdfReader, PdfWriter

            reader = PdfReader(BytesIO(pdf_data))
            writer = PdfWriter()
            writer.append_pages_from_reader(reader)
            writer.encrypt(user_password=password, algorithm="AES-256")
            output = BytesIO()
            writer.write(output)
            return output.getvalue()
        except Exception:
            # Keep dependency/parser errors from reflecting secret input.
            raise RuntimeError("PDF protection failed") from None

    def _validate_config(self) -> bool:
        missing = []
        if not self.config.imap_host:
            missing.append("imap_host")
        if not self.config.imap_username:
            missing.append("imap_username")
        if not self.config.imap_password:
            missing.append("imap_password")
        if not self.config.smtp_host:
            missing.append("smtp_host")
        if not self.config.smtp_username:
            missing.append("smtp_username")
        if not self.config.smtp_password:
            missing.append("smtp_password")

        if self.config.post_action == "move" and not (self.config.post_action_move_mailbox or "").strip():
            missing.append("post_action_move_mailbox")

        if missing:
            self.logger.error("Channel not configured, missing: %s", ', '.join(missing))
            return False
        return True

    def _smtp_send(self, msg: EmailMessage) -> None:
        from src.channels.delivery import DeliveryFailure

        config = self.config
        smtp = None
        submitting = False
        try:
            if config.smtp_use_ssl:
                smtp = smtplib.SMTP_SSL(
                    config.smtp_host, config.smtp_port, timeout=30,
                    context=email_tls_context(config.verify_tls),
                )
            else:
                smtp = smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=30)
                if config.smtp_use_tls:
                    smtp.starttls(context=email_tls_context(config.verify_tls))
            smtp.login(config.smtp_username, config.smtp_password)
            submitting = True
            refused = smtp.send_message(msg)
            if refused:
                raise smtplib.SMTPRecipientsRefused(refused)
        except OSError as exc:
            # SMTP exceptions are OSErrors too. Preserve explicit server
            # replies for the 4xx/5xx classifier in send_with_receipt.
            if isinstance(exc, smtplib.SMTPException) and not isinstance(exc, smtplib.SMTPServerDisconnected):
                raise
            # Once send_message starts, a disconnect may hide acceptance.
            raise DeliveryFailure("unknown" if submitting else "unreachable") from None
        finally:
            # SMTP.__exit__ can replace a definitive DATA reply with a QUIT
            # error. Closing the session must not change the delivery receipt.
            if smtp is not None:
                with suppress(OSError):
                    smtp.quit()
                with suppress(OSError):
                    smtp.close()

    def _fetch_new_messages(self) -> tuple[list[dict[str, Any]], set[str]]:
        """Poll IMAP and return parsed unread messages plus skipped message UIDs."""
        return self._fetch_messages(
            search_criteria=("UNSEEN",),
            mark_seen=self.config.mark_seen,
            dedupe=True,
            limit=0,
        )

    def _fetch_messages(
        self,
        search_criteria: tuple[str, ...],
        mark_seen: bool,
        dedupe: bool,
        limit: int,
    ) -> tuple[list[dict[str, Any]], set[str]]:
        messages: list[dict[str, Any]] = []
        skipped_uids: set[str] = set()
        cycle_uids: set[str] = set()

        for attempt in range(2):
            try:
                self._fetch_messages_once(
                    search_criteria,
                    mark_seen,
                    dedupe,
                    limit,
                    messages,
                    skipped_uids,
                    cycle_uids,
                )
                return messages, skipped_uids
            except Exception as exc:
                if attempt == 1 or not self._is_stale_imap_error(exc):
                    raise
                self.logger.warning("IMAP connection went stale, retrying once: %s", exc)

        return messages, skipped_uids

    def _record_skipped_email(
        self,
        uid: str,
        *,
        dedupe: bool,
        cycle_uids: set[str],
        skipped_uids: set[str],
        client: Any = None,
        imap_id: bytes | None = None,
        mark_seen: bool = False,
    ) -> None:
        self._remember_processed_uid(uid, dedupe, cycle_uids)
        if mark_seen and client is not None and imap_id is not None:
            client.store(imap_id, "+FLAGS", "\\Seen")
        if uid:
            skipped_uids.add(uid)

    def _verify_auth_headers(self, parsed_msg: Any, sender: str) -> bool:
        """Verify SPF/DKIM against Authentication-Results using original failure semantics."""
        spf_pass, dkim_pass = self._check_authentication_results(
            parsed_msg, self.config.trusted_authserv_id
        )
        if self.config.verify_spf and not spf_pass:
            self.logger.warning(
                "From %s rejected: SPF verification failed (no aligned "
                "'spf=pass' in a trusted Authentication-Results header)",
                sender,
            )
            return False
        if self.config.verify_dkim and not dkim_pass:
            self.logger.warning(
                "From %s rejected: DKIM verification failed (no aligned "
                "'dkim=pass' in a trusted Authentication-Results header)",
                sender,
            )
            return False
        return True

    def _is_uid_seen_in_cycle(self, uid: str, *, dedupe: bool, cycle_uids: set[str]) -> bool:
        if not uid:
            return False
        return uid in cycle_uids or (dedupe and uid in self._processed_uids)

    def _auth_requirements_pass(self, parsed_msg: Any) -> bool:
        spf_pass, dkim_pass = self._check_authentication_results(
            parsed_msg, self.config.trusted_authserv_id
        )
        if self.config.verify_spf and not spf_pass:
            return False
        if self.config.verify_dkim and not dkim_pass:
            return False
        return True

    def _reject_oversized_preflight(
        self,
        uid: str,
        imap_id: bytes,
        actual_bytes: int,
        limit_bytes: int,
        label: str,
        *,
        dedupe: bool,
        cycle_uids: set[str],
        skipped_uids: set[str],
    ) -> bool:
        if actual_bytes <= limit_bytes:
            return False
        self.logger.warning(
            "Email UID %s rejected before body fetch: %s %s exceeds limit %s bytes",
            uid or imap_id,
            label,
            actual_bytes,
            limit_bytes,
        )
        self._record_skipped_email(
            uid, dedupe=dedupe, cycle_uids=cycle_uids, skipped_uids=skipped_uids
        )
        return True

    def _fetch_preflight_headers(
        self,
        client: Any,
        imap_id: bytes,
        *,
        max_message_bytes: int,
        max_header_bytes: int,
        dedupe: bool,
        cycle_uids: set[str],
        skipped_uids: set[str],
    ) -> tuple[str, Any] | None:
        """Phase 1a: Fetch UID, RFC822.SIZE, and bounded minimal headers before BODY.PEEK[]."""
        status, preflight = client.fetch(imap_id, _IMAP_PREFLIGHT_QUERY)
        if status != "OK" or not preflight:
            return None

        uid = self._extract_uid(preflight)
        if self._is_uid_seen_in_cycle(uid, dedupe=dedupe, cycle_uids=cycle_uids):
            return None

        rfc822_size = self._extract_rfc822_size(preflight)
        if rfc822_size is not None and self._reject_oversized_preflight(
            uid,
            imap_id,
            rfc822_size,
            max_message_bytes,
            "size",
            dedupe=dedupe,
            cycle_uids=cycle_uids,
            skipped_uids=skipped_uids,
        ):
            return None

        header_bytes = self._extract_message_bytes(preflight)
        if header_bytes is None or self._reject_oversized_preflight(
            uid,
            imap_id,
            len(header_bytes),
            max_header_bytes,
            "preflight headers",
            dedupe=dedupe,
            cycle_uids=cycle_uids,
            skipped_uids=skipped_uids,
        ):
            return None

        return uid, BytesParser(policy=policy.default).parsebytes(header_bytes)

    def _authorize_preflight_sender(
        self,
        client: Any,
        imap_id: bytes,
        uid: str,
        header_msg: Any,
        *,
        mark_seen: bool,
        dedupe: bool,
        cycle_uids: set[str],
        skipped_uids: set[str],
    ) -> str | None:
        """Phase 1b: Run pre-auth sender/SPF/DKIM/allowlist checks in original order."""
        sender = parseaddr(header_msg.get("From", ""))[1].strip().lower()
        if not sender:
            return None
        if self._is_self_address(sender):
            self.logger.info("From %s ignored: matches bot-owned address", sender)
            self._record_skipped_email(
                uid,
                dedupe=dedupe,
                cycle_uids=cycle_uids,
                skipped_uids=skipped_uids,
                client=client,
                imap_id=imap_id,
                mark_seen=mark_seen,
            )
            return None

        # --- Anti-spoofing: verify Authentication-Results before body fetch ---
        if not self._verify_auth_headers(header_msg, sender):
            self._record_skipped_email(
                uid, dedupe=dedupe, cycle_uids=cycle_uids, skipped_uids=skipped_uids
            )
            return None

        if not self.is_allowed(sender):
            self._record_skipped_email(
                uid,
                dedupe=dedupe,
                cycle_uids=cycle_uids,
                skipped_uids=skipped_uids,
                client=client,
                imap_id=imap_id,
                mark_seen=mark_seen,
            )
            return None

        return sender

    def _verify_full_message_headers(
        self,
        parsed: Any,
        uid: str,
        imap_id: bytes,
        sender: str,
        *,
        dedupe: bool,
        cycle_uids: set[str],
        skipped_uids: set[str],
    ) -> bool:
        """Defense in depth: ensure full BODY.PEEK[] headers match preflight verdicts."""
        full_sender = parseaddr(parsed.get("From", ""))[1].strip().lower()
        if full_sender != sender:
            self.logger.warning(
                "Email UID %s From header changed between preflight and body fetch; skipping",
                uid or imap_id,
            )
            return False
        if (self.config.verify_spf or self.config.verify_dkim) and not self._auth_requirements_pass(parsed):
            self.logger.warning(
                "Email UID %s Authentication-Results mismatch on full message; skipping",
                uid or imap_id,
            )
            self._record_skipped_email(
                uid, dedupe=dedupe, cycle_uids=cycle_uids, skipped_uids=skipped_uids
            )
            return False
        return True

    def _reconcile_body_uid(
        self,
        preflight_uid: str,
        fetched: list[Any],
        *,
        dedupe: bool,
        cycle_uids: set[str],
    ) -> str | None:
        """Confirm body UID matches preflight UID and has not already been processed."""
        body_uid = self._extract_uid(fetched)
        if preflight_uid and body_uid and body_uid != preflight_uid:
            self.logger.warning(
                "Email UID changed between preflight (%s) and body fetch (%s); skipping",
                preflight_uid,
                body_uid,
            )
            return None
        if not preflight_uid and body_uid:
            if self._is_uid_seen_in_cycle(body_uid, dedupe=dedupe, cycle_uids=cycle_uids):
                return None
            return body_uid
        return preflight_uid

    def _fetch_verified_body(
        self,
        client: Any,
        imap_id: bytes,
        *,
        uid: str,
        sender: str,
        max_message_bytes: int,
        dedupe: bool,
        cycle_uids: set[str],
        skipped_uids: set[str],
    ) -> tuple[str, Any] | None:
        """Phase 2: Fetch full BODY.PEEK[] and re-verify UID, size, From, and auth headers."""
        status, fetched = client.fetch(imap_id, "(BODY.PEEK[] UID)")
        if status != "OK" or not fetched:
            return None

        resolved_uid = self._reconcile_body_uid(
            uid, fetched, dedupe=dedupe, cycle_uids=cycle_uids
        )
        if resolved_uid is None:
            return None

        raw_bytes = self._extract_message_bytes(fetched)
        if raw_bytes is None:
            return None
        if len(raw_bytes) > max_message_bytes:
            self.logger.warning(
                "Email UID %s rejected after body fetch: actual size %s exceeds limit %s bytes",
                resolved_uid or imap_id,
                len(raw_bytes),
                max_message_bytes,
            )
            self._record_skipped_email(
                resolved_uid, dedupe=dedupe, cycle_uids=cycle_uids, skipped_uids=skipped_uids
            )
            return None

        parsed = BytesParser(policy=policy.default).parsebytes(raw_bytes)
        if not self._verify_full_message_headers(
            parsed,
            resolved_uid,
            imap_id,
            sender,
            dedupe=dedupe,
            cycle_uids=cycle_uids,
            skipped_uids=skipped_uids,
        ):
            return None
        return resolved_uid, parsed

    def _build_inbound_email_record(self, parsed: Any, sender: str, uid: str) -> dict[str, Any]:
        subject = self._decode_header_value(parsed.get("Subject", ""))
        date_value = parsed.get("Date", "")
        message_id = parsed.get("Message-ID", "").strip()
        body = self._extract_text_body(parsed) or "(empty email body)"
        body = body[: self.config.max_body_chars]
        content = (
            f"[EMAIL-CONTEXT] Email received.\n"
            f"From: {sender}\n"
            f"Subject: {subject}\n"
            f"Date: {date_value}\n\n"
            f"{body}"
        )

        # --- Attachment extraction ---
        attachment_paths: list[str] = []
        if self.config.allowed_attachment_types:
            saved = self._extract_attachments(
                parsed,
                uid or "noid",
                allowed_types=self.config.allowed_attachment_types,
                max_size=self.config.max_attachment_size,
                max_count=self.config.max_attachments_per_email,
            )
            for p in saved:
                attachment_paths.append(str(p))
                content += f"\n[attachment: {p.name} — saved to {p}]"

        metadata = {
            "message_id": message_id,
            "subject": subject,
            "date": date_value,
            "sender_email": sender,
            "uid": uid,
        }
        return {
            "sender": sender,
            "subject": subject,
            "message_id": message_id,
            "content": content,
            "metadata": metadata,
            "media": attachment_paths,
        }

    def _process_imap_message(
        self,
        client: Any,
        imap_id: bytes,
        *,
        max_message_bytes: int,
        max_header_bytes: int,
        mark_seen: bool,
        dedupe: bool,
        messages: list[dict[str, Any]],
        skipped_uids: set[str],
        cycle_uids: set[str],
    ) -> None:
        preflight = self._fetch_preflight_headers(
            client,
            imap_id,
            max_message_bytes=max_message_bytes,
            max_header_bytes=max_header_bytes,
            dedupe=dedupe,
            cycle_uids=cycle_uids,
            skipped_uids=skipped_uids,
        )
        if preflight is None:
            return
        uid, header_msg = preflight

        sender = self._authorize_preflight_sender(
            client,
            imap_id,
            uid,
            header_msg,
            mark_seen=mark_seen,
            dedupe=dedupe,
            cycle_uids=cycle_uids,
            skipped_uids=skipped_uids,
        )
        if sender is None:
            return

        verified = self._fetch_verified_body(
            client,
            imap_id,
            uid=uid,
            sender=sender,
            max_message_bytes=max_message_bytes,
            dedupe=dedupe,
            cycle_uids=cycle_uids,
            skipped_uids=skipped_uids,
        )
        if verified is None:
            return
        uid, parsed = verified

        messages.append(self._build_inbound_email_record(parsed, sender, uid))
        self._remember_processed_uid(uid, dedupe, cycle_uids)
        if mark_seen:
            client.store(imap_id, "+FLAGS", "\\Seen")

    def _fetch_messages_once(
        self,
        search_criteria: tuple[str, ...],
        mark_seen: bool,
        dedupe: bool,
        limit: int,
        messages: list[dict[str, Any]],
        skipped_uids: set[str],
        cycle_uids: set[str],
    ) -> None:
        """Fetch messages by arbitrary IMAP search criteria."""
        mailbox = self.config.imap_mailbox or "INBOX"

        client = self._open_imap_client(mailbox=mailbox, missing_mailbox_ok=True)
        if client is None:
            return messages

        try:
            status, data = client.search(None, *search_criteria)
            if status != "OK" or not data:
                return messages

            ids = data[0].split()
            if limit > 0 and len(ids) > limit:
                ids = ids[-limit:]
            max_message_bytes = max(1, int(EMAIL_MAX_MESSAGE_BYTES))
            max_header_bytes = min(max_message_bytes, max(1, int(EMAIL_MAX_HEADER_BYTES)))
            for imap_id in ids:
                self._process_imap_message(
                    client,
                    imap_id,
                    max_message_bytes=max_message_bytes,
                    max_header_bytes=max_header_bytes,
                    mark_seen=mark_seen,
                    dedupe=dedupe,
                    messages=messages,
                    skipped_uids=skipped_uids,
                    cycle_uids=cycle_uids,
                )
        finally:
            self._close_imap_client(client)

    def _open_imap_client(self, mailbox: str, *, missing_mailbox_ok: bool = False) -> Any | None:
        if self.config.imap_use_ssl:
            client: Any = imaplib.IMAP4_SSL(
                self.config.imap_host,
                self.config.imap_port,
                ssl_context=email_tls_context(self.config.verify_tls),
            )
        else:
            client = imaplib.IMAP4(self.config.imap_host, self.config.imap_port)

        try:
            if not self.config.imap_use_ssl and self.config.imap_use_tls:
                client.starttls(ssl_context=email_tls_context(self.config.verify_tls))
            client.login(self.config.imap_username, self.config.imap_password)
            # NetEase (163/126/yeah.net) rejects SELECT with "Unsafe Login"
            # unless the client sent an IMAP ID first; harmless elsewhere.
            send_imap_id(client)
            try:
                status, _ = client.select(mailbox)
            except Exception as exc:
                if missing_mailbox_ok and self._is_missing_mailbox_error(exc):
                    self.logger.warning("Mailbox unavailable, skipping poll for %s: %s", mailbox, exc)
                    self._close_imap_client(client)
                    return None
                raise

            if status != "OK":
                self.logger.warning("Mailbox select returned %s, skipping poll for %s", status, mailbox)
                self._close_imap_client(client)
                return None
        except Exception:
            self._close_imap_client(client)
            raise

        return client

    @staticmethod
    def _close_imap_client(client: Any) -> None:
        with suppress(Exception):
            client.logout()

    def _collect_self_addresses(self) -> set[str]:
        """Return normalized email addresses owned by this channel instance."""
        candidates = (
            self.config.from_address,
            self.config.smtp_username,
            self.config.imap_username,
        )
        normalized = {
            addr
            for candidate in candidates
            if (addr := self._normalize_address(candidate))
        }
        return normalized

    @staticmethod
    def _normalize_address(value: str) -> str:
        """Normalize an address or mailbox-like identifier for comparisons."""
        raw = (value or "").strip()
        if not raw:
            return ""
        parsed = parseaddr(raw)[1].strip().lower()
        if parsed:
            return parsed
        if "@" in raw:
            return raw.lower()
        return ""

    def _is_self_address(self, sender: str) -> bool:
        """Return True when an inbound sender belongs to the bot itself."""
        normalized_sender = self._normalize_address(sender)
        return bool(normalized_sender) and normalized_sender in self._self_addresses

    def _remember_processed_uid(self, uid: str, dedupe: bool, cycle_uids: set[str]) -> None:
        """Track a fetched UID so skipped messages are not reprocessed forever."""
        if not uid:
            return
        cycle_uids.add(uid)
        if dedupe:
            self._processed_uids.add(uid)
            # mark_seen is the primary dedup; this set is a safety net
            if len(self._processed_uids) > self._MAX_PROCESSED_UIDS:
                # Evict a random half to cap memory; mark_seen is the primary dedup
                self._processed_uids = set(list(self._processed_uids)[len(self._processed_uids) // 2:])

    def _should_apply_post_action(self) -> bool:
        return self.config.post_action in {"delete", "move"}

    def _apply_post_actions_batch(self, post_actions_uids: list[str]) -> None:
        if not self._should_apply_post_action() or not post_actions_uids:
            return

        mailbox = self.config.imap_mailbox or "INBOX"
        client = self._open_imap_client(mailbox=mailbox)
        if client is None:
            return

        try:
            features = self._server_features(client)
            # Apply all post-actions in one IMAP session. `features` also carries
            # session-learned behavior (e.g. UID STORE support) so later UIDs can
            # skip known-broken paths.
            for uid in post_actions_uids:
                if uid:
                    self._apply_post_action(client, uid, features)
        finally:
            self._close_imap_client(client)

    def _apply_post_action(
        self,
        client: Any,
        uid: str,
        features: _ServerFeatures,
    ) -> None:
        action = self.config.post_action

        if action == "delete":
            if not self._uid_store_deleted(client, uid, features):
                return
            self._uid_expunge_or_fallback(client, uid, features)
            return

        if action == "move":
            target = (self.config.post_action_move_mailbox or "").strip()
            if features.move:
                status, _ = client.uid("MOVE", uid, target)
                if status != "OK":
                    self.logger.warning("Post-action move failed (UID MOVE) for UID %s to mailbox %s", uid, target)
                return

            status, _ = client.uid("COPY", uid, target)
            if status != "OK":
                self.logger.warning("Post-action move failed (UID COPY) for UID %s to mailbox %s", uid, target)
                return
            if not self._uid_store_deleted(client, uid, features):
                return
            self._uid_expunge_or_fallback(client, uid, features)

    @staticmethod
    def _server_features(client: Any) -> _ServerFeatures:
        caps: set[str] = set()
        with suppress(Exception):
            status, data = client.capability()
            if status == "OK" and data:
                for raw in data:
                    if isinstance(raw, (bytes, bytearray)):
                        caps.update(token.upper() for token in raw.decode("utf-8", errors="ignore").split())
                    elif isinstance(raw, str):
                        caps.update(token.upper() for token in raw.split())
        return _ServerFeatures(move="MOVE" in caps, uidplus="UIDPLUS" in caps)

    @staticmethod
    def _lookup_imap_id_by_uid(client: Any, uid: str) -> bytes | None:
        # IMAP exposes two message identifiers: UID (stable) and sequence number
        # (session-local). We target by UID first, but some servers may reject
        # UID STORE. In that case we resolve the current sequence number for the
        # UID and retry with STORE using that sequence id.
        status, data = client.search(None, "UID", uid)
        if status != "OK" or not data or not data[0]:
            return None
        return data[0].split()[0]

    def _uid_store_deleted(self, client: Any, uid: str, features: _ServerFeatures) -> bool:
        # Optimistic path: try UID STORE first because UID is stable and avoids
        # sequence-number lookup. If this fails once for the session, remember it
        # and use the sequence STORE fallback directly for remaining UIDs.
        if features.uid_store is not False:
            status, _ = client.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
            if status == "OK":
                features.uid_store = True
                return True
            features.uid_store = False

        # Compatibility fallback for servers where UID STORE is unavailable or
        # unreliable: resolve the current sequence number from UID and use STORE.
        imap_id = self._lookup_imap_id_by_uid(client, uid)
        if not imap_id:
            self.logger.warning("Post-action skipped: UID %s not found", uid)
            return False

        status, _ = client.store(imap_id, "+FLAGS", "\\Deleted")
        if status != "OK":
            self.logger.warning("Post-action failed: could not mark UID %s as deleted", uid)
            return False
        return True

    def _uid_expunge_or_fallback(self, client: Any, uid: str, features: _ServerFeatures) -> None:
        # Prefer UID-scoped expunge when supported to avoid expunging unrelated
        # messages already marked \Deleted in the selected mailbox.
        if features.uidplus:
            status, _ = client.uid("EXPUNGE", uid)
            if status == "OK":
                return
            self.logger.warning("UID EXPUNGE failed for UID %s, falling back to EXPUNGE", uid)
        if self.config.post_action_expunge:
            client.expunge()

    @classmethod
    def _is_stale_imap_error(cls, exc: Exception) -> bool:
        message = str(exc).lower()
        return any(marker in message for marker in cls._IMAP_RECONNECT_MARKERS)

    @classmethod
    def _is_missing_mailbox_error(cls, exc: Exception) -> bool:
        message = str(exc).lower()
        return any(marker in message for marker in cls._IMAP_MISSING_MAILBOX_MARKERS)

    @staticmethod
    def _extract_message_bytes(fetched: list[Any]) -> bytes | None:
        for item in fetched:
            if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
                return bytes(item[1])
        return None

    @staticmethod
    def _iter_fetch_metadata(fetched: list[Any]):
        for item in fetched:
            if isinstance(item, tuple) and item and isinstance(item[0], (bytes, bytearray)):
                yield bytes(item[0]).decode("utf-8", errors="ignore")
            elif isinstance(item, (bytes, bytearray)):
                yield bytes(item).decode("utf-8", errors="ignore")

    @classmethod
    def _extract_uid(cls, fetched: list[Any]) -> str:
        for head in cls._iter_fetch_metadata(fetched):
            m = re.search(r"\bUID\s+(\d+)", head, flags=re.IGNORECASE)
            if m:
                return m.group(1)
        return ""

    @classmethod
    def _extract_rfc822_size(cls, fetched: list[Any]) -> int | None:
        for head in cls._iter_fetch_metadata(fetched):
            m = re.search(r"\bRFC822\.SIZE\s+(\d+)", head, flags=re.IGNORECASE)
            if m:
                return int(m.group(1))
        return None

    @staticmethod
    def _decode_header_value(value: str) -> str:
        if not value:
            return ""
        try:
            return str(make_header(decode_header(value)))
        except Exception:
            return value

    @classmethod
    def _extract_text_body(cls, msg: Any) -> str:
        """Best-effort extraction of readable body text."""
        if msg.is_multipart():
            plain_parts: list[str] = []
            html_parts: list[str] = []
            for part in msg.walk():
                if part.get_content_disposition() == "attachment":
                    continue
                content_type = part.get_content_type()
                try:
                    payload = part.get_content()
                except Exception:
                    payload_bytes = part.get_payload(decode=True) or b""
                    charset = part.get_content_charset() or "utf-8"
                    payload = payload_bytes.decode(charset, errors="replace")
                if not isinstance(payload, str):
                    continue
                if content_type == "text/plain":
                    plain_parts.append(payload)
                elif content_type == "text/html":
                    html_parts.append(payload)
            if plain_parts:
                return "\n\n".join(plain_parts).strip()
            if html_parts:
                return cls._html_to_text("\n\n".join(html_parts)).strip()
            return ""

        try:
            payload = msg.get_content()
        except Exception:
            payload_bytes = msg.get_payload(decode=True) or b""
            charset = msg.get_content_charset() or "utf-8"
            payload = payload_bytes.decode(charset, errors="replace")
        if not isinstance(payload, str):
            return ""
        if msg.get_content_type() == "text/html":
            return cls._html_to_text(payload).strip()
        return payload.strip()

    @staticmethod
    def _authentication_results_segments(value: str) -> list[str]:
        """Split clauses outside quoted strings and discard nested RFC comments.

        Malformed quoted strings or comments refuse the whole header.
        """
        segments: list[str] = []
        current: list[str] = []
        depth = 0
        quoted = False
        escaped = False
        for char in value:
            if escaped:
                if not depth:
                    current.append(char)
                escaped = False
            elif char == "\\" and (depth or quoted):
                if not depth:
                    current.append(char)
                escaped = True
            elif depth:
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
            elif char == '"':
                quoted = not quoted
                current.append(char)
            elif not quoted and char == "(":
                depth = 1
                current.append(" ")
            elif not quoted and char == ")":
                return []
            elif not quoted and char == ";":
                segments.append("".join(current).strip())
                current = []
            else:
                current.append(char)
        if depth or quoted or escaped:
            return []
        segments.append("".join(current).strip())
        return segments

    @classmethod
    def _select_trusted_authentication_results(
        cls, parsed_msg: Any, trusted_authserv_id: str
    ) -> str | None:
        """Select one unambiguous receiver header by configured authserv-id.

        The receiving provider MUST remove forged copies bearing its own ID
        (RFC 8601 section 5). The ID alone is not cryptographic provenance.
        Unknown, malformed or duplicate matching headers fail closed.

        Args:
            parsed_msg: Parsed email message.
            trusted_authserv_id: ID of the configured stripping receiver.

        Returns:
            The sole matching header, or None.
        """
        wanted = trusted_authserv_id.strip().lower()
        if not wanted:
            return None
        matches: list[str] = []
        for header in parsed_msg.get_all("Authentication-Results") or []:
            segments = cls._authentication_results_segments(str(header))
            if not segments:
                continue
            try:
                identity = shlex.split(segments[0])
            except ValueError:
                continue
            if identity and identity[0].lower() == wanted:
                if len(identity) > 2 or (len(identity) == 2 and identity[1] != "1"):
                    return None
                matches.append(str(header))
        return matches[0] if len(matches) == 1 else None

    @classmethod
    def _parse_authentication_results_clauses(
        cls, header_value: str,
    ) -> list[dict[str, Any]]:
        """Read method/result and properties without interpreting quoted prose.

        Comments have already been removed; quoted property values are decoded
        by the lexer. A malformed clause is never used for authentication.
        """
        clauses: list[dict[str, Any]] = []
        for segment in cls._authentication_results_segments(header_value)[1:]:
            lexer = shlex.shlex(segment, posix=True, punctuation_chars="=")
            lexer.whitespace_split = True
            lexer.commenters = ""
            try:
                tokens = list(lexer)
            except ValueError:
                continue
            if len(tokens) < 3 or tokens[1] != "=":
                continue
            if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*(?:/[0-9.]+)?", tokens[0]):
                continue
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", tokens[2]):
                continue
            properties: dict[tuple[str, str], str] = {}
            valid = (len(tokens) - 3) % 3 == 0
            for index in range(3, len(tokens) - 2, 3):
                key, equals, value = tokens[index:index + 3]
                if equals != "=":
                    valid = False
                    break
                if key.lower() == "reason":
                    continue
                if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*\.[a-zA-Z][a-zA-Z0-9_-]*", key):
                    valid = False
                    break
                pair = tuple(key.lower().split(".", 1))
                if pair in properties:
                    valid = False
                    break
                properties[pair] = value
            if valid:
                clauses.append({"method": tokens[0].lower().split("/", 1)[0],
                                "result": tokens[2].lower(), "properties": properties})
        return clauses

    @staticmethod
    def _domains_align(candidate: str, from_domain: str) -> bool:
        """Use strict domain alignment; relaxed alignment belongs to the receiver.

        A suffix alone cannot establish organizational ownership (public
        suffixes and delegated subdomains exist). A trusted DMARC verdict can
        supply relaxed alignment without a local public-suffix database.
        """
        candidate = candidate.strip().lower().rstrip(".")
        from_domain = from_domain.strip().lower().rstrip(".")
        return bool(candidate and from_domain and candidate == from_domain)

    @classmethod
    def _check_authentication_results(
        cls, parsed_msg: Any, trusted_authserv_id: str = ""
    ) -> tuple[bool, bool]:
        """Parse the trusted Authentication-Results header for SPF/DKIM verdicts.

        A ``pass`` result alone is not enough: it only says the named
        SPF/DKIM domain is legitimate, not that it is the domain the message
        claims to be from. An attacker can pass SPF/DKIM for their own
        domain while spoofing the visible From: header to look like someone
        else's. Each mechanism therefore also requires either an explicit
        ``dmarc=pass`` in the same trusted header (DMARC evaluation already
        performs this alignment check) or the mechanism's own authenticated
        domain to align with the message's From: domain.

        Args:
            parsed_msg: Parsed email message.
            trusted_authserv_id: This deployment's own mail server's
                authserv-id. Verification fails closed (returns
                ``(False, False)``) without it -- see
                :meth:`_select_trusted_authentication_results`.

        Returns:
            A tuple of (spf_pass, dkim_pass) booleans.
        """
        header = cls._select_trusted_authentication_results(
            parsed_msg, trusted_authserv_id
        )
        if header is None:
            return False, False

        from_headers = parsed_msg.get_all("From") or []
        if len(from_headers) != 1:
            return False, False
        from_address = parseaddr(from_headers[0])[1]
        if "@" not in from_address:
            return False, False
        from_domain = from_address.rsplit("@", 1)[-1]
        clauses = cls._parse_authentication_results_clauses(header)
        dmarc_pass = any(
            c["method"] == "dmarc" and c["result"] == "pass"
            and cls._domains_align(c["properties"].get(("header", "from"), ""), from_domain)
            for c in clauses
        )

        spf_pass = False
        dkim_pass = False
        for clause in clauses:
            if clause["method"] == "spf" and clause["result"] == "pass":
                candidate = clause["properties"].get(("smtp", "mailfrom")) or clause[
                    "properties"
                ].get(("smtp", "helo"), "")
                candidate_domain = candidate.rsplit("@", 1)[-1] if candidate else ""
                if dmarc_pass or cls._domains_align(candidate_domain, from_domain):
                    spf_pass = True
            elif clause["method"] == "dkim" and clause["result"] == "pass":
                candidate_domain = clause["properties"].get(("header", "d"), "")
                if dmarc_pass or cls._domains_align(candidate_domain, from_domain):
                    dkim_pass = True
        return spf_pass, dkim_pass

    @classmethod
    def _extract_attachments(
        cls,
        msg: Any,
        uid: str,
        *,
        allowed_types: list[str],
        max_size: int,
        max_count: int,
    ) -> list[Path]:
        """Extract and save email attachments to the media directory.

        Returns list of saved file paths.
        """
        if not msg.is_multipart():
            return []

        saved: list[Path] = []
        media_dir = get_media_dir("email")

        for part in msg.walk():
            if len(saved) >= max_count:
                break
            if part.get_content_disposition() != "attachment":
                continue

            content_type = part.get_content_type()
            if not any(fnmatch(content_type, pat) for pat in allowed_types):
                logger.debug("Attachment skipped (type %s): not in allowed list", content_type)
                continue

            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            if len(payload) > max_size:
                logger.warning(
                    "Attachment skipped: size %s exceeds limit %s",
                    len(payload),
                    max_size,
                )
                continue

            raw_name = part.get_filename() or "attachment"
            sanitized = safe_filename(raw_name) or "attachment"
            dest = media_dir / f"{uid}_{sanitized}"

            try:
                dest.write_bytes(payload)
                saved.append(dest)
                logger.info("Attachment saved: %s", dest)
            except Exception as exc:
                logger.warning("Failed to save attachment %s: %s", dest, exc)

        return saved

    @staticmethod
    def _html_to_text(raw_html: str) -> str:
        text = re.sub(r"<\s*br\s*/?>", "\n", raw_html, flags=re.IGNORECASE)
        text = re.sub(r"<\s*/\s*p\s*>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", "", text)
        return html.unescape(text)

    def _reply_subject(self, base_subject: str) -> str:
        subject = (base_subject or "").strip() or "vibe-trading reply"
        prefix = self.config.subject_prefix or "Re: "
        if subject.lower().startswith("re:"):
            return subject
        return f"{prefix}{subject}"
