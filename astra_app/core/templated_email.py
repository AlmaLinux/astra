import contextlib
import datetime
import difflib
import hashlib
import html
import logging
import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from email.mime.image import MIMEImage
from html.parser import HTMLParser
from typing import Literal, TypedDict, override
from urllib.parse import unquote, urlsplit

import css_inline
import post_office.mail
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db.models import QuerySet
from django.http import HttpRequest, JsonResponse
from django.template import Context, Library, Node, Origin, Template, TemplateDoesNotExist, TemplateSyntaxError, engines
from django.template.base import FilterExpression, NodeList, Parser, Token, VariableNode
from django.template.defaultfilters import default, default_if_none, escape_filter, force_escape
from django.template.defaulttags import ForNode, IfNode, TemplateLiteral, WithNode
from django.template.loader_tags import ExtendsNode
from django.template.loaders.base import Loader
from django.template.smartif import TokenBase
from post_office.attachments import parse_mime_part
from post_office.models import Attachment, Email, EmailTemplate
from post_office.utils import create_attachments

from core.email_context import system_email_context
from core.logging_extras import current_exception_log_fields
from core.rate_limit import charge_counter
from core.restricted_template_engine import TemplatePlaceholder, loop_cost_error
from core.text import normalize_str
from core.views_utils import json_error

# Names post_office's `priority` accepts for queued mail; send_queued_mail sends higher first.
type MailPriority = Literal["low", "medium", "high"]

_VAR_PATTERN = re.compile(r"{{\s*([A-Za-z0-9_]+)")
_PLURALIZE_PATTERN = re.compile(
    r"{{\s*(?P<var>[A-Za-z0-9_]+)\s*\|\s*pluralize(?:\s*:\s*(?P<q>['\"])(?P<arg>.*?)(?P=q))?\s*}}"
)

_INLINE_IMAGE_TAG_PATTERN = re.compile(r"{%-?\s*inline_image\b")

# Mail images live under this bucket prefix (uploaded by views_mail_images); templates may not
# embed anything else from storage.
MAIL_IMAGES_DIR = "mail-images"
MAIL_IMAGES_PREFIX = f"{MAIL_IMAGES_DIR}/"


def normalize_relative_path(raw: str) -> str:
    path = normalize_str(raw).replace("\\", "/")
    path = path.strip("/")
    if not path:
        return ""

    normalized = posixpath.normpath(path)

    if normalized in {".", ".."}:
        return ""
    if normalized.startswith("../") or "/../" in normalized or normalized.endswith("/.."):
        raise ValueError("Invalid path")
    if normalized.startswith("/"):
        raise ValueError("Invalid path")

    return normalized


def join_under_mail_images(*parts: str) -> str:
    """Join *parts* into a storage key, refusing any that does not end up under the mail-images prefix.

    Storage normalises keys (`a/../b`), so the check has to run on the joined, normalised key.
    """
    joined = posixpath.normpath(posixpath.join(*[p for p in parts if p]))
    if not joined.startswith(MAIL_IMAGES_PREFIX):
        raise ValueError("Invalid key")
    return joined

# Our `{% inline_image %}` renders `cid:<md5 of the image bytes>`, like post_office's tag.
_INLINE_IMAGE_CID_PATTERN = re.compile(r"cid:([0-9a-f]{32})")

_MAX_INLINE_IMAGE_BYTES: int = 10 * 1024 * 1024

_MAX_TEMPLATE_SOURCE_CHARS: int = 100_000

logger = logging.getLogger(__name__)

# The only Email.context keys ever read back (de-duplication and election scrubs). Everything
# else in a render context (reset/activation links, invitation tokens, vote receipts) is
# secret-bearing and must not outlive the send. Migration 0135 holds a frozen copy of this set.
PERSISTED_CONTEXT_KEYS = frozenset(
    {"membership_type_code", "organization_id", "account_deletion_request_id", "election_id", "username"}
)

# Shared layout that other templates `{% extends %}`. Not configurable: existing
# templates reference this name literally.
EMAIL_LAYOUT_TEMPLATE_NAME = "email-layout"

# Starting HTML for new templates.
EMAIL_LAYOUT_CHILD_HTML = f'{{% extends "{EMAIL_LAYOUT_TEMPLATE_NAME}" %}}{{% block content %}}\n\n{{% endblock %}}'

_EXTENDS_TAG_PATTERN = re.compile(r"{%-?\s*extends\b")
_CONTENT_BLOCK_TAG_PATTERN = re.compile(r"{%-?\s*block\s+content\s*-?%}")

# Rules that cannot be inlined (@media, :hover) stay in <style> for the clients that support them.
# Remote stylesheets are never fetched.
_CSS_INLINER = css_inline.CSSInliner(style_tags="inline", link_tags="remove", keep_uninlined_css="all")


def validate_email_subject(subject: str) -> str:
    if "\r" in subject or "\n" in subject:
        raise ValueError("Email subjects cannot contain line breaks.")
    return subject


def configured_email_template_names() -> frozenset[str]:
    """Return template names referenced by Django settings.

    These templates are effectively part of the app's runtime configuration.
    Renaming/deleting them via the UI can break critical workflows.

    This is intentionally explicit (no reflection over settings) so the list is
    obvious and safe to audit.
    """

    return frozenset(
        {
            settings.MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
            settings.ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
            settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
            settings.ORGANIZATION_SPONSORSHIP_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME,
            settings.ORGANIZATION_REPRESENTATIVE_ADDED_EMAIL_TEMPLATE_NAME,
            settings.ORGANIZATION_REPRESENTATIVE_REMOVED_EMAIL_TEMPLATE_NAME,
            settings.MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
            settings.MEMBERSHIP_REQUEST_SUBMITTED_EMAIL_TEMPLATE_NAME,
            settings.MEMBERSHIP_REQUEST_APPROVED_EMAIL_TEMPLATE_NAME,
            settings.MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME,
            settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME,
            settings.ACCOUNT_DELETION_APPROVED_EMAIL_TEMPLATE_NAME,
            settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME,
            settings.MEMBERSHIP_COMMITTEE_PENDING_REQUESTS_EMAIL_TEMPLATE_NAME,
            settings.MEMBERSHIP_COMMITTEE_EMBARGOED_MEMBERS_EMAIL_TEMPLATE_NAME,
            settings.FREEIPA_MEMBERSHIP_RECONCILE_ALERT_EMAIL_TEMPLATE_NAME,
            settings.SPONSORSHIP_INVOICE_PAYMENT_DETAILS_ALERT_EMAIL_TEMPLATE_NAME,
            settings.PASSWORD_RESET_EMAIL_TEMPLATE_NAME,
            settings.PASSWORD_RESET_SUCCESS_EMAIL_TEMPLATE_NAME,
            settings.ACCOUNT_SECURITY_CHANGE_EMAIL_TEMPLATE_NAME,
            settings.BROWSER_APPROVAL_EMAIL_TEMPLATE_NAME,
            settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME,
            settings.ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME,
            settings.ELECTION_VOTING_REMINDER_EMAIL_TEMPLATE_NAME,
            settings.ELECTION_CONCLUDED_EMAIL_TEMPLATE_NAME,
            settings.REGISTRATION_EMAIL_TEMPLATE_NAME,
            settings.EMAIL_VALIDATION_EMAIL_TEMPLATE_NAME,
            settings.ACCOUNT_INVITE_EMAIL_TEMPLATE_NAME,
            settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
            *settings.ACCOUNT_INVITATION_EMAIL_TEMPLATE_NAMES,
            EMAIL_LAYOUT_TEMPLATE_NAME,
        }
    )


def sendable_email_templates() -> QuerySet[EmailTemplate]:
    """Templates offered for sending; the layout only exists to be extended."""

    return EmailTemplate.objects.exclude(name=EMAIL_LAYOUT_TEMPLATE_NAME).order_by("name")


def locked_email_template_names() -> frozenset[str]:
    """Return the protected templates: those Astra sends by itself.

    They are the templates referenced by settings and the approval mails of the membership
    types. Changing one needs the system email template permission, and nobody may delete or
    rename it.
    """

    locked = set(configured_email_template_names())

    # Import lazily to avoid import cycles during Django startup.
    from core.models import MembershipType

    for membership_type in (
        MembershipType.objects.select_related("acceptance_template")
        .exclude(acceptance_template__isnull=True)
        .only("acceptance_template__name")
    ):
        if membership_type.acceptance_template.name:
            locked.add(membership_type.acceptance_template.name)

    return frozenset(locked)


_EXTENDS_PARENT_PATTERN = re.compile(r"{%\s*extends\s+(['\"])(.+?)\1")
_INLINE_IMAGE_ARG_PATTERN = re.compile(r"""{%\s*inline_image\s+('[^']*'|"[^"]*"|[^\s%]+)""")


def system_email_image_test() -> Callable[[str], bool]:
    """A test for whether a mail-images key is shown by a protected template or a layout of one.

    It reads the stored sources, not parsed templates, so that a broken one still counts. An
    image whose name a template builds from a variable is not recognised.
    """
    pending = set(locked_email_template_names())
    seen: set[str] = set()
    sources: list[str] = []
    while pending:
        seen |= pending
        rows = EmailTemplate.objects.filter(name__in=pending).values_list("subject", "html_content", "content")
        found = [source for row in rows for source in row]
        sources += found
        pending = {match[2] for source in found for match in _EXTENDS_PARENT_PATTERN.finditer(source)} - seen

    # Keys as `{% inline_image %}` reads them, which may spell them differently from storage.
    embedded: set[str] = set()
    for source in sources:
        for arg in _INLINE_IMAGE_ARG_PATTERN.findall(source):
            with contextlib.suppress(ValueError):
                embedded.add(join_under_mail_images(_storage_key_from_inline_image_arg(arg.strip("'\""))))

    # Plain URLs, which may be escaped.
    text = "\n".join(sources)
    text = f"{text}\n{unquote(html.unescape(text))}"

    def is_used(key: str) -> bool:
        # "logo.png" is not used by a mention of "logo.png.bak" or "logo.png-old".
        return key in embedded or re.search(rf"{re.escape(key)}(?![\w/-]|\.\w)", text) is not None

    return is_used


def _storage_key_from_inline_image_arg(raw: str) -> str:
    """Infer a storage key from an inline_image argument.

    Uploaded images live in default_storage (S3/MinIO). Users paste either a
    storage URL or a bucket-prefixed path.
    """

    value = str(raw or "").strip()
    if not value:
        raise ValueError("inline_image requires a non-empty path or URL")

    bucket = settings.AWS_STORAGE_BUCKET_NAME

    if "://" in value:
        parts = urlsplit(value)
        path = parts.path.lstrip("/")

        # Path-style URL: /<bucket>/<key>
        if bucket and path.startswith(f"{bucket}/"):
            return path[len(bucket) + 1 :]

        # Virtual-host style: <bucket>.<domain>/<key>
        if bucket and parts.netloc.startswith(f"{bucket}."):
            return path

        custom_domain = settings.AWS_S3_CUSTOM_DOMAIN
        if custom_domain:
            custom_parts = urlsplit(custom_domain) if "://" in custom_domain else urlsplit(f"https://{custom_domain}")
            if parts.netloc == custom_parts.netloc:
                custom_path = custom_parts.path.strip("/")
                if custom_path:
                    if path.startswith(f"{custom_path}/"):
                        return path[len(custom_path) + 1 :]
                else:
                    return path

        raise ValueError(
            "inline_image URLs must point to the configured storage bucket; "
            f"could not infer storage key from: {value}"
        )

    # Common: user pastes a bucket-prefixed key like "astra-media/mail-images/logo.png".
    if bucket:
        normalized = value.lstrip("/")
        if normalized.startswith(f"{bucket}/"):
            return normalized[len(bucket) + 1 :]

    return value.lstrip("/")


class _UnusableInlineImage(ValueError):
    """The tag's argument is not a mail image; sending may drop the tag, previews refuse it."""


class _MissingInlineImage(_UnusableInlineImage):
    """The mail image is not in storage."""


@dataclass(frozen=True)
class _InlineImageSend:
    strict: bool
    template_name: str
    # Render `cid:` without attaching anything, for checking what an email would fetch.
    validate_only: bool = False


# Set by queue_composed_email while it renders; None (previews, save validation) means the tag
# renders the image's URL and any unusable image is an error.
_inline_image_send: ContextVar[_InlineImageSend | None] = ContextVar("inline_image_send", default=None)

# The one `{% inline_image %}` for the post_office engine (its `post_office` library and a
# builtin, see settings.TEMPLATES). It replaces post_office's tag, which opens any local file.
register = Library()


class _InlineImageNode(Node):
    def __init__(self, arg: str) -> None:
        self.arg = arg

    @override
    def render(self, context: Context) -> str:
        send = _inline_image_send.get()
        try:
            storage_key = _storage_key_from_inline_image_arg(self.arg)
            try:
                key = join_under_mail_images(storage_key)
            except ValueError as exc:
                raise _UnusableInlineImage(f"inline_image only embeds images under {MAIL_IMAGES_DIR}/: {self.arg}") from exc
            if send is None:
                return self.arg if "://" in self.arg else default_storage.url(key)
            if send.validate_only:
                return "cid:validation"
            return _attach_inline_image(context, key)
        except _MissingInlineImage:
            if send is None or send.strict:
                raise
            # Best-effort sending: a missing image must not block the email; clients just won't show it.
            logger.warning(
                "Inline image missing in storage; sending without image",
                extra={
                    "event": "astra.email.inline_image.missing",
                    "component": "email",
                    "outcome": "warning",
                    "template_name": send.template_name or "unknown",
                    "image_ref": self.arg,
                    "correlation_id": "email.templated.queue",
                },
            )
            return ""
        except _UnusableInlineImage:
            if send is None or send.strict:
                raise
            logger.warning("Inline image arg is not a mail image: %s", self.arg, exc_info=True)
            # A check of what the email would fetch sees what the send makes of it: nothing.
            return "cid:validation" if send.validate_only else ""


@dataclass
class _BulkRun:
    """What one bulk send reads or checks again for every recipient, kept for the whole run."""

    images: dict[str, bytes] = field(default_factory=dict)
    layouts: dict[str, str] = field(default_factory=dict)
    stored_cids: set[str] = field(default_factory=set)


_bulk_run: ContextVar[_BulkRun | None] = ContextVar("bulk_run", default=None)


@contextmanager
def bulk_run() -> Iterator[None]:
    """Render a run of emails reading each image and layout from storage once, not once per recipient.

    Nothing outlives the block, so edits made after a run starts apply to the next run.
    """
    token = _bulk_run.set(_BulkRun())
    try:
        yield
    finally:
        _bulk_run.reset(token)


@contextmanager
def candidate_template(name: str, html_content: str) -> Iterator[None]:
    """Render emails that extend the template `name` with `html_content` as that template, before it is saved."""
    token = _bulk_run.set(_BulkRun(layouts={name: html_content}))
    try:
        yield
    finally:
        _bulk_run.reset(token)


def _read_inline_image(key: str) -> bytes:
    run = _bulk_run.get()
    if run is not None and key in run.images:
        return run.images[key]
    try:
        file_obj = default_storage.open(key, "rb")
    except Exception as exc:
        raise _MissingInlineImage(f"No such file in storage: {key}") from exc
    with file_obj:
        data = file_obj.read(_MAX_INLINE_IMAGE_BYTES + 1)
    if len(data) > _MAX_INLINE_IMAGE_BYTES:
        raise ValueError(f"Inline image is too large (> {_MAX_INLINE_IMAGE_BYTES} bytes): {key}")
    if run is not None:
        run.images[key] = data
    return data


def _attach_inline_image(context: Context, key: str) -> str:
    """Attach the stored image to the message being rendered and return its `cid:` reference."""
    # post_office's Template.render sets this list on the context; a plain Context (the subject
    # render) has none, and there is nothing to attach to.
    if not hasattr(context, "_post_office_attached_images"):
        raise ValueError("inline_image can only be used in the HTML body.")
    data = _read_inline_image(key)

    image = MIMEImage(data)
    md5sum = hashlib.md5(data, usedforsecurity=False).hexdigest()
    image.add_header("Content-Disposition", "inline", filename=md5sum)
    image.add_header("Content-ID", f"<{md5sum}>")
    context._post_office_attached_images.append(parse_mime_part(image.as_bytes()))
    return f"cid:{md5sum}"


@register.tag
def inline_image(parser: Parser, token: Token) -> _InlineImageNode:
    """`{% inline_image 'mail-images/logo.png' %}`: one literal image, quoted or not.

    No variables, filters or `as`: what the tag may read is decided by this one parser, the same
    at save, preview and send.
    """
    _tag, *args = token.split_contents()
    if len(args) != 1:
        raise TemplateSyntaxError("inline_image takes exactly one image path or URL.")
    arg = args[0]
    if len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in "'\"":
        arg = arg[1:-1]
    return _InlineImageNode(arg)


def queue_templated_email(
    *,
    recipients: list[str],
    sender: str,
    template_name: str,
    context: Mapping[str, object],
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    reply_to: list[str] | None = None,
    attachments: Mapping[str, object] | None = None,
    strict_inline_images: bool = False,
    priority: MailPriority | None = None,
    expires_at: datetime.datetime | None = None,
    commit: bool = True,
    headers: Mapping[str, str] | None = None,
) -> Email:
    """Queue an EmailTemplate with inline_image support and storage-backed images.

    We render subject/text/html immediately (using the `post_office` template
    engine so `{% inline_image %}` works), stage any storage-backed images into
    local temp files, and convert attached inline images into post_office
    Attachments with the correct Content-ID headers.

    This avoids delivery-time template rendering failures (e.g. FileNotFoundError
    for inline image URLs) from blocking the email from being queued/sent.
    """

    template = EmailTemplate.objects.get(name=template_name)

    # Templates are editable via the django-post-office UI. For critical workflows,
    # warn operators if the effective template stops rendering required variables.
    if template_name == settings.ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME:
        rendered_vars = placeholder_context_from_sources(
            template.subject or "", template.content or "", template.html_content or ""
        )
        for var in ["ballot_hash", "nonce", "weight", "chain_hash", "previous_chain_hash"]:
            if var not in rendered_vars:
                logger.warning(
                    f"Vote receipt EmailTemplate is missing required variable: {var} (template={template_name})",
                )

    email = queue_composed_email(
        recipients=recipients,
        sender=sender,
        subject_source=template.subject or "",
        text_source=template.content or "",
        html_source=template.html_content or "",
        context=context,
        cc=cc,
        bcc=bcc,
        reply_to=reply_to,
        attachments=attachments,
        strict_inline_images=strict_inline_images,
        template_name=template_name,
        priority=priority,
        expires_at=expires_at,
        commit=commit,
        headers=headers,
    )

    # Record the template name and context for de-duplication lookups. Not via
    # Email.template: post_office re-renders template+context at delivery, which
    # would discard this rendering (staged inline images, inlined CSS, system context).
    try:
        email.context = {k: v for k, v in context.items() if k in PERSISTED_CONTEXT_KEYS} | {
            "template_name": template_name
        }
        if commit:
            email.save(update_fields=["context"])
    except Exception:
        logger.exception(
            "Failed to persist post_office template/context metadata template=%s",
            template_name,
            extra=current_exception_log_fields(),
        )

    return email


def _store_inline_images(*, html_template: Template) -> None:
    """Store each `{% inline_image %}` once as a post_office Attachment.

    Content-IDs are hashes of the image bytes, so a stored row can be shared by
    every email that references it; bulk_save_emails links them by `cid:`.
    """

    # headers is an unindexed JSON column, so a run checks each image once, not once per recipient.
    run = _bulk_run.get()
    known_cids = run.stored_cids if run is not None else set()
    for image in html_template._attached_images:
        cid = str(image.get("Content-ID") or "").strip().strip("<>")
        if not cid or cid in known_cids:
            continue
        if Attachment.objects.filter(headers__contains={"Content-ID": f"<{cid}>"}).exists():
            known_cids.add(cid)
            continue
        content_type = str(image.get_content_type() or "application/octet-stream")

        filename = cid
        subtype = content_type.split("/", 1)[-1]
        if subtype and subtype.isalnum():
            filename = f"{cid}.{subtype}"

        create_attachments(
            {
                filename: {
                    # Keep the payload in its transfer encoding: post_office sends
                    # attachment bytes as-is under these headers, which include
                    # `Content-Transfer-Encoding: base64`.
                    "file": ContentFile(image.get_payload().encode("ascii")),
                    "mimetype": content_type,
                    "headers": {str(k): str(v) for k, v in image.items()},
                }
            }
        )
        known_cids.add(cid)


def queue_composed_email(
    *,
    recipients: list[str],
    sender: str,
    subject_source: str,
    text_source: str,
    html_source: str,
    context: Mapping[str, object],
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    reply_to: list[str] | None = None,
    attachments: Mapping[str, object] | None = None,
    strict_inline_images: bool = False,
    template_name: str = "unknown",
    priority: MailPriority | None = None,
    expires_at: datetime.datetime | None = None,
    commit: bool = True,
    headers: Mapping[str, str] | None = None,
) -> Email:
    """Queue operator/template-composed email through the SSOT pipeline.

    *priority* defaults to POST_OFFICE['DEFAULT_PRIORITY']; it is ignored in DEBUG so
    the dev default of 'now' keeps delivering immediately. Mail still queued after
    *expires_at* is never sent (use it for mail that is useless once its link expires).

    This helper is intentionally metadata-agnostic: callers that need
    `Email.context` persistence (e.g. for de-duplication) should set it after
    calling this helper. Never set `Email.template` as well: post_office would
    re-render the raw template at delivery instead of sending this rendering.

    Every email is saved and dispatched by bulk_save_emails, which also links
    its inline images. When *commit=False*, the Email is rendered but not
    saved, so callers can pass a batch to bulk_save_emails themselves; caller
    *attachments* are not supported then (pass shared Attachment rows to
    bulk_save_emails instead).

    *attachments* uses post_office's format ({filename: file or
    {"file": ..., "mimetype": ...}}).
    """

    send_token = _inline_image_send.set(_InlineImageSend(strict=strict_inline_images, template_name=template_name))
    try:
        template_engine = engines["post_office"]
        html_template = template_engine.from_string(html_source)

        rendered_context = {
            **system_email_context(),
            **dict(context),
        }
        rendered_subject = validate_email_subject(
            render_template_string(subject_source, rendered_context, autoescape=False)
        )
        rendered_text = render_template_string(text_source, rendered_context, autoescape=False)
        rendered_html = _inline_css(html_template.render(rendered_context))

        message_headers = dict(headers or {})
        if reply_to:
            message_headers["Reply-To"] = ", ".join(reply_to)

        # create() rather than send(): send() rejects commit=False with
        # priority='now' and would dispatch before inline images are linked.
        email = post_office.mail.create(
            sender=sender,
            recipients=recipients,
            cc=cc,
            bcc=bcc,
            subject=rendered_subject,
            message=rendered_text,
            html_message=rendered_html,
            headers=message_headers or None,
            priority=None if settings.DEBUG else priority,
            expires_at=expires_at,
            render_on_delivery=False,
            commit=False,
        )
        # Email.save() would validate (e.g. recipient addresses); bulk_create does not.
        email.full_clean()
        _store_inline_images(html_template=html_template)

        if commit:
            bulk_save_emails([email], attachments=create_attachments(attachments) if attachments else ())
        return email
    finally:
        _inline_image_send.reset(send_token)


def bulk_save_emails(
    emails: list[Email],
    batch_size: int = 500,
    attachments: Sequence[Attachment] = (),
) -> None:
    """Bulk-insert deferred Email objects and dispatch any with priority='now'.

    In dev (default priority='now'), emails are dispatched immediately after
    the bulk insert.  In production (priority='medium' / 'low'), emails remain
    queued for the ``send_queued_mail`` management command.

    *attachments* are shared post_office Attachment rows linked to every email.
    Each email is also linked to the inline images its HTML references (stored
    by queue_composed_email). Both happen before dispatch, so immediate sends
    include them.
    """
    if not emails:
        return
    Email.objects.bulk_create(emails, batch_size=batch_size)
    for attachment in attachments:
        attachment.emails.add(*emails)

    emails_by_cid: dict[str, list[Email]] = {}
    for email in emails:
        for cid in set(_INLINE_IMAGE_CID_PATTERN.findall(email.html_message or "")):
            emails_by_cid.setdefault(cid, []).append(email)
    for cid, cid_emails in emails_by_cid.items():
        inline_image = Attachment.objects.filter(headers__contains={"Content-ID": f"<{cid}>"}).first()
        if inline_image is not None:
            inline_image.emails.add(*cid_emails)

    for email in emails:
        # create() sets status=None for priority='now'; dispatch sends
        # the email immediately through the configured backend.
        if email.status is None:
            email.dispatch()


def _iter_pluralize_vars(*sources: str) -> Iterable[str]:
    for s in sources:
        for m in _PLURALIZE_PATTERN.finditer(s):
            yield m.group("var")


def _parse_pluralize_arg(raw_arg: str | None) -> tuple[str, str]:
    """Return (singular, plural) for the pluralize filter argument.

    - No arg: equivalent to pluralize:,s
    - One part: pluralize:'es' => ('', 'es')
    - Two parts: pluralize:'y,ies' => ('y', 'ies')
    """

    if raw_arg is None:
        return "", "s"

    arg = str(raw_arg)
    if "," not in arg:
        return "", arg

    singular, plural = arg.split(",", 1)
    return singular, plural


def _render_pluralize_placeholder(*, singular: str, plural: str) -> str:
    if singular:
        return f"-{singular}/{plural}-"
    return f"-/{plural}-"


def _try_get_count(value: object) -> int | None:
    if isinstance(value, int):
        return value

    # Digit strings were already made numbers by _coerce_pluralize_inputs.
    if isinstance(value, str):
        return None

    # Best-effort: if it's a container (list/queryset/etc), use its length.
    try:
        return len(value)  # type: ignore[arg-type]
    except TypeError:
        return None


def _coerce_pluralize_inputs(*, render_context: dict[str, object], sources: tuple[str, ...]) -> None:
    """Normalize values used with `pluralize` so Django picks correctly.

    Django's `pluralize` compares against integer 1; if a template provides
    count values as strings (e.g. "1"), the default behavior can select the
    wrong branch. For preview, we try to coerce integer-like strings.
    """

    for var in set(_iter_pluralize_vars(*sources)):
        if var not in render_context:
            continue

        value = render_context[var]
        if isinstance(value, str):
            raw = value.strip()
            if raw.isdigit():
                render_context[var] = int(raw)


def _apply_pluralize_placeholders(*, template: str, render_context: Mapping[str, object]) -> str:
    """Render `pluralize` to a deterministic preview string.

    For unknown values (missing or not count-like), render a placeholder
    `-singular/plural-` (or `-/plural-` for empty singular).
    """

    def repl(match: re.Match[str]) -> str:
        var = match.group("var")
        singular, plural = _parse_pluralize_arg(match.group("arg"))

        if var not in render_context:
            return _render_pluralize_placeholder(singular=singular, plural=plural)

        count = _try_get_count(render_context[var])
        if count is None:
            return _render_pluralize_placeholder(singular=singular, plural=plural)

        return singular if count == 1 else plural

    return _PLURALIZE_PATTERN.sub(repl, template or "")


def placeholder_context_from_sources(*sources: str) -> dict[str, str]:
    names: set[str] = set()
    for s in sources:
        for m in _VAR_PATTERN.finditer(s):
            names.add(m.group(1))
    return {name: TemplatePlaceholder(f"-{name}-") for name in sorted(names - _BUILTIN_NAMES)}


class EmailTemplateLoader(Loader):
    """Load EmailTemplate HTML by name so templates can `{% extends %}` each other."""

    @override
    def get_template_sources(self, template_name: str) -> Iterator[Origin]:
        yield Origin(name=template_name, template_name=template_name, loader=self)

    @override
    def get_contents(self, origin: Origin) -> str:
        run = _bulk_run.get()
        if run is not None and origin.name in run.layouts:
            return run.layouts[origin.name]
        template = EmailTemplate.objects.filter(name=origin.name, default_template__isnull=True).first()
        if template is None:
            raise TemplateDoesNotExist(origin)
        if run is not None:
            run.layouts[origin.name] = template.html_content
        return template.html_content


def _inline_css(html: str) -> str:
    # Only layouts carry stylesheets; inlining a fragment would wrap it in <html><body>.
    if "<style" not in html:
        return html
    return _CSS_INLINER.inline(html)


class DeliveredEmpty(str):
    """An empty value the delivered email has none of either, so a preview shows nothing."""


def placeholderize_empty_values(context: Mapping[str, object]) -> dict[str, object]:
    """Return a copy of context with empty values replaced by `-var-` placeholders.

    This is intended for email preview/UX: if a variable is present but empty
    (e.g. blank election name during create), show a deterministic placeholder
    so templates remain readable.
    """

    out: dict[str, object] = dict(context)
    for key, value in list(out.items()):
        if isinstance(value, DeliveredEmpty):
            continue
        if value is None:
            out[key] = TemplatePlaceholder(f"-{key}-")
            continue
        if isinstance(value, str) and not value.strip():
            out[key] = TemplatePlaceholder(f"-{key}-")
    return out


def render_template_string(value: str, context: Mapping[str, object], *, autoescape: bool = True) -> str:
    """Render a Django template string with a plain context.

    Raise ValueError for template syntax errors so callers can consistently
    surface user-facing messages.
    """

    try:
        template = engines["post_office"].engine.from_string(value or "")
        # The one place every operator template is compiled before it is rendered, whether for a
        # preview, a save check or a recipient of a bulk run.
        if (cost_error := loop_cost_error(template)) is not None:
            raise ValueError(cost_error)
        return template.render(Context(dict(context), autoescape=autoescape))
    except Exception as exc:
        raise ValueError(str(exc)) from exc


def validate_email_template_sources(*, name: str, subject: str, html_content: str, text_content: str) -> None:
    """Reject template sources that would fail or mis-render when sent.

    Rendering (not just compiling) is needed: Django only resolves an
    `{% extends %}` parent at render time.
    """

    validate_email_subject(subject)
    if _INLINE_IMAGE_TAG_PATTERN.search(subject):
        raise ValueError("The subject cannot use {% inline_image %}; images are HTML only.")
    if _EXTENDS_TAG_PATTERN.search(text_content):
        raise ValueError("The plain-text version cannot use {% extends %}; the email layout is HTML only.")
    if _INLINE_IMAGE_TAG_PATTERN.search(text_content):
        raise ValueError("The plain-text version cannot use {% inline_image %}; images are HTML only.")
    if name == EMAIL_LAYOUT_TEMPLATE_NAME and not _CONTENT_BLOCK_TAG_PATTERN.search(html_content):
        raise ValueError(
            "The email layout must contain {% block content %}{% endblock %} where each email's content goes."
        )
    try:
        render_templated_email_preview(
            subject=subject,
            html_content=html_content,
            text_content=text_content,
            context={},
        )
    except ValueError as exc:
        raise ValueError(f"Template error: {exc}") from exc


class TemplateMistake(TypedDict):
    """Why a message cannot be sent. `tag` and `end_tag` only for a tag that is never closed."""

    part: Literal["subject", "html", "text"] | None
    line: int | None
    message: str
    tag: str | None
    end_tag: str | None


class UnknownVariable(TypedDict):
    name: str
    suggestion: str | None


class EmptyVariable(TypedDict):
    name: str
    count: int


class EmailCheck(TypedDict):
    errors: list[TemplateMistake]
    unknown_variables: list[UnknownVariable]
    empty_variables: list[EmptyVariable]


# Names the template language itself provides.
_BUILTIN_NAMES = frozenset({"True", "False", "None", "block", "forloop"})


@dataclass
class _VariableUse:
    """The names the templates read, and set themselves."""

    known: Mapping[str, object]
    read: set[str] = field(default_factory=set)
    # Read where an empty value would show: not behind an `{% if %}` that tests it or that
    # tests something the recipients don't have, and without a `default`.
    required: set[str] = field(default_factory=set)
    bound: set[str] = field(default_factory=set)

    def walk(self, nodes: Iterable[Node], tested: frozenset[str] = frozenset(), optional: bool = False) -> None:
        for node in nodes:
            if isinstance(node, IfNode):
                seen, maybe = tested, optional
                for condition, branch in node.conditions_nodelists:
                    names = {name for expression in _expressions_in(condition) for name in _expression_names(expression)}
                    self.read |= names
                    seen |= names
                    # E.g. a sentence only organizations get, in a mail that individuals get too.
                    maybe = maybe or not names <= self.known.keys() | self.bound | _BUILTIN_NAMES
                    self.walk(branch, seen, maybe)
                continue
            if isinstance(node, ForNode):
                self.bound.update(node.loopvars)
            elif isinstance(node, WithNode):
                self.bound.update(node.extra_context)
            for expression in _expressions_in(list(vars(node).values())):
                names = _expression_names(expression)
                self.read |= names
                if not optional and not any(func in (default, default_if_none) for func, _args in expression.filters):
                    self.required |= names - tested
            # Node.child_nodelists is Django's own list of a tag's nested node lists.
            for attribute in node.child_nodelists:
                # getattr: a custom tag may name a list it does not set.
                self.walk(getattr(node, attribute, None) or [], tested, optional)


def check_email_template(
    *, subject: str, html_content: str, text_content: str, empty_counts: Mapping[str, int]
) -> EmailCheck:
    """What is wrong with a message for recipients who have the variables of `empty_counts`.

    `empty_counts` says for each variable how many recipients have nothing for it.
    """
    errors: list[TemplateMistake] = []
    use = _VariableUse(known=empty_counts)
    sources = (("subject", subject), ("html", html_content), ("text", text_content))
    # The preview refuses longer sources, which it says itself; they are not compiled here either.
    if max(len(source) for _part, source in sources) <= _MAX_TEMPLATE_SOURCE_CHARS:
        for part, source in sources:
            try:
                template = engines["post_office"].engine.from_string(source)
            except TemplateSyntaxError as exc:
                # Django's parser notes the tag it stopped at; errors raised elsewhere have none.
                token = exc.token if hasattr(exc, "token") else None
                unclosed = token is not None and str(exc).startswith("Unclosed tag")
                errors.append(
                    {
                        "part": part,
                        "line": None if token is None else token.lineno,
                        "message": str(exc),
                        "tag": token.contents if unclosed else None,
                        "end_tag": f"end{token.contents.split()[0]}" if unclosed else None,
                    }
                )
            except Exception:  # noqa: BLE001, S112  whatever else a tag raises, the validation below reports
                continue
            else:
                use.walk(template.nodelist)
    if not errors:
        try:
            # What only rendering finds, e.g. a missing `{% extends %}` parent.
            validate_email_template_sources(
                name="", subject=subject, html_content=html_content, text_content=text_content
            )
        except ValueError as exc:
            message = str(exc).removeprefix("Template error: ")
            errors.append({"part": None, "line": None, "message": message, "tag": None, "end_tag": None})

    unknown: list[UnknownVariable] = []
    for name in sorted(use.read - use.bound - _BUILTIN_NAMES - empty_counts.keys()):
        close = difflib.get_close_matches(name, empty_counts, n=1, cutoff=0.8)
        # A name only ever allowed to be empty is an optional value, unless it looks mistyped.
        if close or name in use.required:
            unknown.append({"name": name, "suggestion": close[0] if close else None})
    return {
        "errors": errors,
        "unknown_variables": unknown,
        "empty_variables": [
            {"name": name, "count": empty_counts[name]}
            for name in sorted(use.required - use.bound)
            if empty_counts.get(name)
        ],
    }


# Tags and attributes a mail client fetches on its own; only an attached image (`cid:`) is safe.
_AUTO_FETCHED_TAGS = frozenset({"link", "iframe", "script", "object", "embed", "video", "audio", "source", "base"})
# `<meta>` is standard email boilerplate (charset, viewport); only a refresh or a URL in it navigates or fetches.
_META_URL_PATTERN = re.compile(r"\burl\s*=|https?:", re.I)
_AUTO_FETCHED_ATTRIBUTES = frozenset(
    {"src", "srcset", "background", "poster", "data", "action", "formaction", "ping", "xlink:href", "longdesc"}
)
_CSS_FETCH_PATTERN = re.compile(r"url\(|@import\b", re.I)

# What differs per recipient. Rendered with two sets of values, so a template that transforms or
# reassembles one of them (filters, `{% with %}`, comments splitting a name) still shows up as a
# difference. Each value is one character repeated, and the sets share no character, so no
# filter output (upper, slice, cut...) can come out equal for both.
_VOTER_SPECIFIC_VARIABLES = (
    "username",
    "first_name",
    "last_name",
    "full_name",
    "email",
    "credential_public_id",
    "vote_url_with_credential_fragment",
    "ballot_hash",
    "nonce",
    "weight",
    "chain_hash",
    "previous_chain_hash",
)
_VOTE_LINK_VARIABLE = "vote_url_with_credential_fragment"
# Non-empty for every real voter (the others can be blank: failed lookup, names, withheld credentials),
# so testing one for truthiness cannot tell voters apart.
_ALWAYS_SET_VOTER_VARIABLES = frozenset({"username"})


def _voter_values(first_character: str) -> dict[str, str]:
    return {
        name: chr(ord(first_character) + index) * 24 for index, name in enumerate(_VOTER_SPECIFIC_VARIABLES)
    }


class _ElementCollector(HTMLParser):
    """The tags (with attributes), `<style>` text and comments of rendered HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[tuple[str, tuple[tuple[str, str], ...]]] = []
        self.style_text = ""
        self.comments: list[str] = []
        self._in_style = False

    @override
    def handle_comment(self, data: str) -> None:
        self.comments.append(data)

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append((tag, tuple((name, value or "") for name, value in attrs)))
        self._in_style = tag == "style"

    @override
    def handle_endtag(self, tag: str) -> None:
        self._in_style = False

    @override
    def handle_data(self, data: str) -> None:
        if self._in_style:
            self.style_text += data


def _expression_names(expression: FilterExpression) -> set[str]:
    """The context names an expression reads, in its value or an argument of its filters."""
    variables = [expression.var] if expression.is_var else []
    variables += [arg for _, args in expression.filters for is_var, arg in args if is_var]
    return {variable.var.split(".")[0] for variable in variables}


def _reads_voter_variable(expression: FilterExpression) -> bool:
    return not _expression_names(expression).isdisjoint(_VOTER_SPECIFIC_VARIABLES)


def _expressions_in(value: object) -> Iterator[FilterExpression]:
    """The expressions held in a tag's attribute: directly, in lists, tuples, dicts and `{% if %}` condition trees.

    Child node lists are skipped; the caller recurses into them.
    """
    match value:
        case FilterExpression():
            yield value
        case NodeList():
            pass
        case list() | tuple():
            for item in value:
                yield from _expressions_in(item)
        case dict():
            yield from _expressions_in(list(value.values()))
        case TokenBase():
            yield from _condition_expressions(value)


def _condition_expressions(condition: TokenBase | None) -> Iterator[FilterExpression]:
    """The expressions of an `{% if %}` condition tree that tell voters apart.

    A bare test of an always-set variable (`{% if username %}`, `not`, `and`, `or`) is left out:
    every voter takes the same branch. Comparisons and filters on any voter variable stay in.
    """
    if condition is None:
        return
    if isinstance(condition, TemplateLiteral):
        expression = condition.value
        if not (expression.is_var and not expression.filters and expression.var.var in _ALWAYS_SET_VOTER_VARIABLES):
            yield expression
        return
    if condition.id in ("and", "or", "not"):
        yield from _condition_expressions(condition.first)
        yield from _condition_expressions(condition.second)
        return
    # A comparison: even an always-set operand now decides what is shown.
    for operand in (condition.first, condition.second):
        yield from _all_leaf_expressions(operand)


def _all_leaf_expressions(condition: TokenBase | None) -> Iterator[FilterExpression]:
    if isinstance(condition, TemplateLiteral):
        yield condition.value
    elif condition is not None:
        yield from _all_leaf_expressions(condition.first)
        yield from _all_leaf_expressions(condition.second)


def _uses_voter_variable_beyond_output(nodes: Iterable[Node]) -> bool:
    """Whether a voter-specific variable is anything but plain (escaped) output in `nodes`.

    Output may differ between voters, but nothing may depend on it: a branch, loop, alias or
    filter (length, slice, first...) on the value can emit markup for real voters that the
    sample renders never produce. Every tag other than plain output is refused when it takes
    a voter variable as an argument, so tags added later are covered too.
    """
    for node in nodes:
        if isinstance(node, VariableNode):
            expression = node.filter_expression
            plain = expression.is_var and "." not in expression.var.var and all(
                func in (escape_filter, force_escape) and not args for func, args in expression.filters
            )
            if _reads_voter_variable(expression) and not plain:
                return True
        elif any(_reads_voter_variable(expression) for expression in _expressions_in(list(vars(node).values()))):
            return True
        # Node.child_nodelists is Django's own list of a tag's nested node lists; a custom tag may not set them.
        if any(
            _uses_voter_variable_beyond_output(getattr(node, attribute, None) or [])
            for attribute in node.child_nodelists
        ):
            return True
    return False


def _template_with_parents(template: Template) -> Iterator[tuple[Template, str | None]]:
    """The template, then each template it extends in turn, as (template, name of its parent)."""
    extends = next((node for node in template.nodelist if isinstance(node, ExtendsNode)), None)
    # A parent named by a variable is a voter-variable argument (caught by the caller) or unresolvable at render.
    parent_name = None if extends is None or extends.parent_name.is_var else extends.parent_name.var
    yield template, parent_name
    if parent_name is not None:
        yield from _template_with_parents(template.engine.get_template(parent_name))


def _template_uses_voter_variable_beyond_output(template: Template) -> bool:
    """`_uses_voter_variable_beyond_output` for a template and the layouts it extends."""
    return any(_uses_voter_variable_beyond_output(layer.nodelist) for layer, _ in _template_with_parents(template))


def extends_template(html_content: str, name: str) -> bool:
    """Whether `html_content`, directly or through the templates it extends, extends the template `name`."""
    try:
        template = engines["post_office"].engine.from_string(html_content)
        return any(parent_name == name for _, parent_name in _template_with_parents(template))
    except (TemplateSyntaxError, TemplateDoesNotExist):
        # Such a template cannot render, so it cannot reach a voter through `name`.
        return False


def editable_parent(source: str) -> str | None:
    """The first `{% extends %}` argument in `source`'s chain that a voter email may not rely on.

    Only the templates Astra's settings name will do. Membership types' approval mails are
    protected too, but which ones those are changes with the types, and their words may be older
    than the protection. A parent named by a variable or through a filter may be any template.
    """
    allowed = configured_email_template_names()
    try:
        template = engines["post_office"].engine.from_string(source)
        # The walk loads a parent only after its child was checked, so none of the editable ones.
        for layer, parent_name in _template_with_parents(template):
            extends = next((node for node in layer.nodelist if isinstance(node, ExtendsNode)), None)
            if extends is not None and (extends.parent_name.filters or parent_name not in allowed):
                return extends.parent_name.token
    except (TemplateSyntaxError, TemplateDoesNotExist):
        # Such a template cannot render, so it reaches no voter.
        return None
    return None


def _render_election_email_html(
    html_content: str, voter_values: Mapping[str, str], *, strict_images: bool
) -> _ElementCollector:
    """Render `html_content` as the voter with `voter_values` would receive it, and parse the result."""

    # `{% inline_image %}` renders `cid:` here, as in a send, not the image's storage URL as in a preview.
    token = _inline_image_send.set(_InlineImageSend(strict=strict_images, template_name="", validate_only=True))
    try:
        rendered = render_templated_email_preview(
            subject="", html_content=html_content, text_content="", context=voter_values
        )["html"]
    finally:
        _inline_image_send.reset(token)
    collector = _ElementCollector()
    collector.feed(rendered)
    collector.close()
    return collector


def validate_election_email_html(html_content: str, *, strict_images: bool = True) -> None:
    """Reject election email HTML that could tell the sender which voters opened the email.

    A remote image, stylesheet or link carrying the voter's username or credential reports who has
    not voted yet (and, with the credential, which ballot is theirs once the election is closed).
    The body may still show those values as text, and may link to the voter's own vote page.

    This checks what is sent, not the source: the template is rendered for two different voters
    and the resulting HTML must fetch nothing remote and hold the same attributes for both, except
    the vote link as the whole `href` of an `<a>`. The layout the email extends is part of the render.

    Two renders cannot see a branch that is false for both sample voters, so the source is checked
    too: a voter-specific variable may only be printed, never tested, looped over, aliased or filtered.

    `strict_images=False` is for a stored text nobody is editing: an image the sender would leave
    out does not reject it.
    """

    first_values, second_values = _voter_values("a"), _voter_values("0")
    first = _render_election_email_html(html_content, first_values, strict_images=strict_images)
    second = _render_election_email_html(html_content, second_values, strict_images=strict_images)
    vote_links = (first_values[_VOTE_LINK_VARIABLE], second_values[_VOTE_LINK_VARIABLE])

    if _template_uses_voter_variable_beyond_output(
        engines["post_office"].engine.from_string(html_content)
    ) or not _same_and_fetches_nothing(first, second, vote_links):
        raise ValueError(
            "Election emails cannot load remote resources or put the voter's username, email or credential "
            "in a tag attribute: that could report who has opened the email. Use {% inline_image %} for images."
        )


def _same_and_fetches_nothing(
    first: _ElementCollector, second: _ElementCollector, vote_links: tuple[str, str]
) -> bool:
    """Whether two renderings hold the same tags and attributes and fetch nothing but attached images."""
    # Outlook reads the markup inside a conditional comment (`<!--[if mso]>...`), so a comment is a
    # place a voter-specific value can load a resource even though the parser sees no tag there.
    if (
        first.style_text != second.style_text
        or first.comments != second.comments
        or _CSS_FETCH_PATTERN.search(first.style_text)
        or [(tag, [name for name, _ in attrs]) for tag, attrs in first.elements]
        != [(tag, [name for name, _ in attrs]) for tag, attrs in second.elements]
    ):
        return False

    for (tag, attrs), (_, second_attrs) in zip(first.elements, second.elements, strict=True):
        if tag in _AUTO_FETCHED_TAGS:
            return False
        if tag == "meta" and any(
            (name == "http-equiv" and value.strip().lower() == "refresh")
            or (name == "content" and _META_URL_PATTERN.search(value))
            for name, value in attrs
        ):
            return False
        for (name, value), (_, second_value) in zip(attrs, second_attrs, strict=True):
            if name in _AUTO_FETCHED_ATTRIBUTES or (name == "href" and tag != "a"):
                allowed = value.startswith("cid:") and value == second_value
            elif name == "style" and _CSS_FETCH_PATTERN.search(value):
                allowed = False
            else:
                allowed = value == second_value or (tag == "a" and name == "href" and (value, second_value) == vote_links)
            if not allowed:
                return False
    return True


def render_templated_email_preview(*, subject: str, html_content: str, text_content: str, context: Mapping[str, object]) -> dict[str, str]:
    subject = validate_email_subject(subject)
    # Compiling and rendering cost time and memory in proportion to the source. Loop nesting is
    # bounded separately (loop_cost_error): its cost is exponential in depth, not in size.
    if max(len(subject), len(html_content), len(text_content)) > _MAX_TEMPLATE_SOURCE_CHARS:
        raise ValueError(f"Template sources are limited to {_MAX_TEMPLATE_SOURCE_CHARS:,} characters each.")
    sources = (subject, html_content, text_content)

    # Always start with placeholders inferred from the template sources, then
    # overlay caller-provided values. This ensures:
    # - missing keys render as `-var-` placeholders (even when context provided)
    # - present-but-empty values render as `-var-` placeholders
    placeholders: dict[str, str] = placeholder_context_from_sources(*sources)
    render_context: dict[str, object] = dict(placeholders)
    if context:
        render_context.update(dict(context))

    render_context = placeholderize_empty_values(render_context)

    _coerce_pluralize_inputs(render_context=render_context, sources=sources)

    subject = _apply_pluralize_placeholders(template=subject, render_context=render_context)
    html_content = _apply_pluralize_placeholders(template=html_content, render_context=render_context)
    text_content = _apply_pluralize_placeholders(template=text_content, render_context=render_context)

    return {
        "subject": render_template_string(subject, render_context, autoescape=False),
        "html": _inline_css(render_template_string(html_content, render_context)),
        "text": render_template_string(text_content, render_context, autoescape=False),
    }


def render_templated_email_preview_response(
    *, request: HttpRequest, context: Mapping[str, object], check: Callable[..., EmailCheck] | None = None
) -> JsonResponse:
    """Render preview from request.POST and return a JSON response.

    This keeps view code focused on gathering context. Rendering and template
    error handling (syntax errors surfaced as 400s) is centralized here. Every email
    preview endpoint goes through it, so the per-user throttle lives here too.
    What `check` finds in the posted sources goes out with the preview or the refusal.
    """

    username = request.user.get_username()
    if not charge_counter(
        group="rate_limit",
        scope="email.preview",
        key_parts=[username],
        limit=settings.EMAIL_PREVIEW_RATE_LIMIT_LIMIT,
        window_seconds=settings.EMAIL_PREVIEW_RATE_LIMIT_WINDOW_SECONDS,
        username=username,
    ):
        return json_error("Too many previews. Please wait a moment and try again.", status=429)

    sources = {name: str(request.POST.get(name) or "") for name in ("subject", "html_content", "text_content")}
    extra = {} if check is None else {"check": check(**sources)}
    try:
        return JsonResponse(render_templated_email_preview(**sources, context=context) | extra)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": f"Template error: {exc}", **extra}, status=400)
