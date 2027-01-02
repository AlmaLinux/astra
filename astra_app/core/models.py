import datetime
import hashlib
import hmac
import json
import logging
import secrets
import uuid
import warnings
from collections.abc import Iterable
from typing import TYPE_CHECKING, ClassVar, Literal, Self, override
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, validate_domain_name, validate_email
from django.db import IntegrityError, models, transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_delete
from django.dispatch import receiver
from django.utils import timezone
from post_office.models import Email as PostOfficeEmail

from core.fields import FreeIPANameField, name_is_lowercase
from core.freeipa.utils import normalize_freeipa_name
from core.membership_constants import MembershipCategoryCode
from core.membership_log_side_effects import apply_membership_log_side_effects
from core.membership_targets import MembershipTargetIdentity, MembershipTargetKind, MembershipTargetMixin
from core.public_address import PublicAddressError, resolve_public_ip_addresses
from core.signals import CANONICAL_SIGNALS
from core.storage import ELECTION_ARTIFACT_STORAGE_DIR
from core.text import normalize_email_domain
from core.tokens import make_account_invitation_token

if TYPE_CHECKING:
    from core.freeipa.agreement import FreeIPAFASAgreement
    from core.freeipa.group import FreeIPAGroup
    from core.freeipa.user import FreeIPAUser

logger = logging.getLogger(__name__)


# How long a member's free-text reason is kept; people are told this number.
PRIVACY_REASON_RETENTION_DAYS = 30


def privacy_reason_cleanup_due_at(*, reference_time: datetime.datetime | None = None) -> datetime.datetime:
    base_time = reference_time or timezone.now()
    return base_time + datetime.timedelta(days=PRIVACY_REASON_RETENTION_DAYS)


def generate_invoice_token() -> str:
    # Invoice links mailed before invoices were served through Astra point straight at the
    # (public) bucket, so this random path segment still keeps sponsors from each other's PDFs.
    return secrets.token_urlsafe(24)


def organization_logo_upload_to(instance: Organization, filename: str) -> str:
    # Logos sit in a public bucket, so the key is an HMAC of the pk (like avatars): stable, so a
    # replaced logo overwrites the old object, but not enumerable to find which organizations exist.
    digest = hmac.new(
        settings.SECRET_KEY.encode(), f"organization-logo:{instance.pk}".encode(), hashlib.sha256
    ).hexdigest()
    return f"organizations/logos/{digest}.png"


class IPAUser(models.Model):
    # NOTE: Keep this model unmanaged; it mirrors FreeIPA users.
    username = models.CharField(max_length=255, primary_key=True)
    first_name = models.CharField(max_length=255, blank=True, default="")
    last_name = models.CharField(max_length=255, blank=True, default="")
    displayname = models.CharField(max_length=255, blank=True, default="", verbose_name="Display name")
    email = models.EmailField(blank=True, default="")
    fasstatusnote = models.TextField(blank=True, default="", verbose_name="Note")
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)

    class Meta:
        managed = False
        verbose_name = "user"
        verbose_name_plural = "users"

    def __str__(self) -> str:
        return self.username

    @classmethod
    def from_freeipa(cls, user: FreeIPAUser) -> IPAUser:
        return cls(
            username=user.username,
            first_name=user.first_name or "",
            last_name=user.last_name or "",
            displayname=user.displayname or "",
            email=user.email or "",
            fasstatusnote=user.fasstatusnote or "",
            is_active=user.is_active,
            is_staff=user.is_staff,
        )


class IPAGroup(models.Model):
    # NOTE: Keep this model unmanaged; it mirrors FreeIPA groups.
    cn = models.CharField(max_length=255, primary_key=True)
    description = models.TextField(blank=True, default="")
    fas_url = models.URLField(blank=True, default="", verbose_name="FAS URL")
    fas_mailing_list = models.EmailField(blank=True, default="", verbose_name="FAS Mailing List")
    fas_discussion_url = models.URLField(blank=True, default="", verbose_name="FAS Discussion URL")
    fas_group = models.BooleanField(default=False, verbose_name="FAS Group")

    class Meta:
        managed = False
        verbose_name = "group"
        verbose_name_plural = "groups"

    def __str__(self) -> str:
        return self.cn

    @classmethod
    def from_freeipa(cls, group: FreeIPAGroup) -> IPAGroup:
        # The FAS URL/mailing list attributes are None when the group entry lacks them.
        return cls(
            cn=group.cn,
            description=group.description,
            fas_url=group.fas_url or "",
            fas_mailing_list=group.fas_mailing_list or "",
            fas_discussion_url=group.fas_discussion_url or "",
            fas_group=group.fas_group,
        )


class IPAFASAgreement(models.Model):
    # NOTE: Keep this model unmanaged; it mirrors FreeIPA fasagreement entries.
    cn = models.CharField(max_length=255, primary_key=True, verbose_name="Agreement name")
    description = models.TextField(blank=True, default="")
    enabled = models.BooleanField(default=True)

    class Meta:
        managed = False
        verbose_name = "Agreement"
        verbose_name_plural = "Agreements"

    def __str__(self) -> str:
        return self.cn

    @classmethod
    def from_freeipa(cls, agreement: FreeIPAFASAgreement) -> IPAFASAgreement:
        return cls(cn=agreement.cn, description=agreement.description, enabled=agreement.enabled)


class MembershipTypeCategory(models.Model):
    """Broad category of membership types (individual, mirror, sponsorship).

    Controls which target types (users and/or organizations) are valid for
    membership types in this category. A member holds at most one membership
    per category (see Membership.save).
    """

    name = models.CharField(max_length=64, primary_key=True)
    is_individual = models.BooleanField(
        default=False,
        help_text="Whether types in this category can be held by individual users.",
    )
    is_organization = models.BooleanField(
        default=False,
        help_text="Whether types in this category can be held by organizations.",
    )
    sort_order = models.IntegerField(
        default=0,
        help_text="Lower values appear first in membership type selections.",
    )

    class Meta:
        ordering = ("sort_order", "name")
        verbose_name = "Membership type category"
        verbose_name_plural = "Membership type categories"

    def __str__(self) -> str:
        return self.name

    @override
    def clean(self) -> None:
        super().clean()

        # The Django admin validates models via full_clean(), so this blocks
        # admin edits that would make existing Membership rows inconsistent.
        if self._state.adding:
            return

        if not self.is_organization and Membership.objects.filter(
            target_organization__isnull=False,
            membership_type__category=self,
        ).exists():
            raise ValidationError(
                {
                    "is_organization": (
                        "Cannot disable organization targeting while organization memberships exist in this category."
                    )
                }
            )

        if not self.is_individual and Membership.objects.exclude(target_username="").filter(
            membership_type__category=self,
        ).exists():
            raise ValidationError(
                {
                    "is_individual": (
                        "Cannot disable individual targeting while user memberships exist in this category."
                    )
                }
            )


class MembershipTypeQuerySet(models.QuerySet["MembershipType"]):
    def enabled(self) -> MembershipTypeQuerySet:
        return self.filter(enabled=True)

    def ordered_for_display(self) -> MembershipTypeQuerySet:
        return self.select_related("category").order_by(
            "category__sort_order",
            "category__name",
            "sort_order",
            "code",
            "pk",
        )


class MembershipType(models.Model):
    code = models.CharField(max_length=64, primary_key=True)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    votes = models.PositiveIntegerField(blank=True, default=0)
    annual_dues_usd = models.PositiveIntegerField(
        blank=True,
        default=0,
        verbose_name="Annual dues (USD)",
        help_text="Yearly dues in whole US dollars.",
    )
    group_cn = models.CharField(max_length=255, blank=True, default="", verbose_name="Group")
    acceptance_template = models.ForeignKey(
        "post_office.EmailTemplate",
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        related_name="+",
        help_text="Email template used when a membership request is approved.",
    )
    category = models.ForeignKey(
        MembershipTypeCategory,
        on_delete=models.PROTECT,
        related_name="membership_types",
        help_text="Broad category: individual, mirror, or sponsorship.",
    )
    sort_order = models.IntegerField(default=0)
    enabled = models.BooleanField(default=True)

    objects = MembershipTypeQuerySet.as_manager()

    class Meta:
        ordering = ("sort_order", "code")

    def __str__(self) -> str:
        return f"{self.name}"

    @override
    def clean(self) -> None:
        super().clean()

        # Deferred import: protected_resources imports this module.
        from core.protected_resources import membership_type_blocked_group_cns

        if self.group_cn.lower() in membership_type_blocked_group_cns():
            raise ValidationError(
                {"group_cn": "This group is used for access in settings or permission grants, so it cannot be a membership group."}
            )

        # Prevent admin edits that would reclassify a membership type into a
        # category that cannot represent the existing Membership targets.
        if self._state.adding:
            return

        if not self.category.is_organization and Membership.objects.filter(
            membership_type=self,
            target_organization__isnull=False,
        ).exists():
            raise ValidationError(
                {
                    "category": (
                        "This membership type has organization memberships, so it cannot be moved to a non-organization category."
                    )
                }
            )

        if not self.category.is_individual and Membership.objects.exclude(target_username="").filter(
            membership_type=self,
        ).exists():
            raise ValidationError(
                {
                    "category": (
                        "This membership type has user memberships, so it cannot be moved to a non-individual category."
                    )
                }
            )


def _exactly_one_q(*present: Q) -> Q:
    """Check-constraint condition: exactly one of the `present` conditions holds."""
    condition = Q()
    for index, chosen in enumerate(present):
        only_chosen = chosen
        for other in present[:index] + present[index + 1:]:
            only_chosen &= ~other
        condition |= only_chosen
    return condition


def _exactly_one_target_q(*, username_field: str, organization_field: str) -> Q:
    """A user, a live organization, or a deleted organization's snapshot."""
    return _exactly_one_q(
        ~Q(**{username_field: ""}),
        Q(**{f"{organization_field}__isnull": False}),
        Q(deleted_organization_id__isnull=False),
    )


class Organization(models.Model):
    class Status(models.TextChoices):
        unclaimed = "unclaimed", "Unclaimed"
        active = "active", "Active"

    name = models.CharField(max_length=255)

    business_contact_name = models.CharField(max_length=255, blank=True, default="")
    business_contact_email = models.EmailField(blank=True, default="")
    business_contact_phone = models.CharField(max_length=64, blank=True, default="")

    pr_marketing_contact_name = models.CharField(max_length=255, blank=True, default="")
    pr_marketing_contact_email = models.EmailField(blank=True, default="")
    pr_marketing_contact_phone = models.CharField(max_length=64, blank=True, default="")

    technical_contact_name = models.CharField(max_length=255, blank=True, default="")
    technical_contact_email = models.EmailField(blank=True, default="")
    technical_contact_phone = models.CharField(max_length=64, blank=True, default="")

    website_logo = models.URLField(blank=True, default="", max_length=2048)

    website = models.URLField(blank=True, default="")
    street = models.CharField(max_length=255, blank=True, default="")
    city = models.CharField(max_length=255, blank=True, default="")
    state = models.CharField(max_length=255, blank=True, default="")
    postal_code = models.CharField(max_length=40, blank=True, default="")
    country_code = models.CharField(max_length=2, blank=True, default="")
    billing_notes = models.TextField(
        max_length=500,
        blank=True,
        default="",
        help_text="Printed on sponsorship invoices, e.g. a purchase order (PO) number.",
    )
    invoice_token = models.CharField(max_length=64, unique=True, default=generate_invoice_token, editable=False)
    logo = models.ImageField(
        upload_to=organization_logo_upload_to,
        blank=True,
        null=True,
    )

    representative = FreeIPANameField(max_length=255, blank=True, default="")
    claim_secret = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ("name", "id")
        constraints = [
            name_is_lowercase("organization", "representative"),
            models.UniqueConstraint(
                fields=["representative"],
                condition=~models.Q(representative=""),
                name="core_organization_unique_representative",
            ),
            models.CheckConstraint(
                condition=~(models.Q(representative="") & models.Q(claim_secret="")),
                name="core_organization_unclaimed_requires_claim_secret",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name}"

    @property
    def status(self) -> Status:
        return self.Status.active if self.representative else self.Status.unclaimed

    def primary_contact_email(self) -> str:
        return (
            self.business_contact_email
            or self.pr_marketing_contact_email
            or self.technical_contact_email
            or ""
        )

    @override
    def save(self, *args, **kwargs) -> None:
        # Normalised here too because the unclaimed check below needs the final value.
        self.representative = normalize_freeipa_name(self.representative)
        self.claim_secret = self.claim_secret.strip()

        if not self.representative and not self.claim_secret:
            # Unclaimed organizations need a stable server-side secret so
            # claim links can be invalidated by rotating this value.
            self.claim_secret = secrets.token_urlsafe(32)

        if self.pk is None and self.logo:
            # The storage path is based on the autoincrement PK; ensure we have
            # one before writing the file.
            pending_logo = self.logo
            self.logo = None
            super().save(*args, **kwargs)
            self.logo = pending_logo

        super().save(*args, **kwargs)


class MembershipRequestQuerySet(models.QuerySet["MembershipRequest"]):
    def open(self) -> MembershipRequestQuerySet:
        return self.filter(status__in=MembershipRequest.OPEN_STATUSES)

    @staticmethod
    def _logs(action: str) -> models.QuerySet[MembershipLog]:
        """A request's logs of *action*, for use in its subqueries."""
        return MembershipLog.objects.filter(membership_request=models.OuterRef("pk"), action=action)

    def imported(self) -> MembershipRequestQuerySet:
        """The requests a CSV import made: the importers tag their `requested` log."""
        requested = self._logs(MembershipLog.Action.requested)
        return self.filter(models.Exists(requested.filter(import_batch_id__isnull=False)))

    def made_by_applicants(self) -> MembershipRequestQuerySet:
        """The requests somebody sent; annotate ``received_at``, when each was sent.

        Sending one writes a `requested` log, which a grant by hand does not. An import can also
        approve somebody's own request: it then backdates ``requested_at`` to the start date in
        the file.
        """
        requested = self._logs(MembershipLog.Action.requested)
        imported_approval = self._logs(MembershipLog.Action.approved).filter(import_batch_id__isnull=False)
        sent = self.filter(models.Exists(requested.filter(import_batch_id__isnull=True)))
        return sent.exclude(pk__in=self.model.objects.imported()).annotate(
            received_at=models.Case(
                models.When(
                    models.Exists(imported_approval),
                    then=Coalesce(
                        models.Subquery(requested.order_by("created_at", "pk").values("created_at")[:1]),
                        "requested_at",
                    ),
                ),
                default=models.F("requested_at"),
            )
        )


class MembershipRequest(MembershipTargetMixin, models.Model):
    class Status(models.TextChoices):
        pending = "pending", "Pending"
        on_hold = "on_hold", "On Hold"
        approved = "approved", "Approved"
        rejected = "rejected", "Rejected"
        ignored = "ignored", "Ignored"
        rescinded = "rescinded", "Rescinded"

    # Undecided requests. The open-request constraints in Meta spell these out as
    # literals because Meta cannot see this class's namespace.
    OPEN_STATUSES: ClassVar[tuple[str, ...]] = (Status.pending, Status.on_hold)

    requested_username = FreeIPANameField(max_length=255, blank=True, default="")
    requested_organization = models.ForeignKey(
        Organization,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="membership_requests",
    )
    # Filled by snapshot_deleted_organization() as the FK is nulled; empty while the org exists.
    deleted_organization_id = models.PositiveBigIntegerField(blank=True, null=True)
    deleted_organization_name = models.CharField(max_length=255, blank=True, default="")
    membership_type = models.ForeignKey(MembershipType, on_delete=models.PROTECT)
    requested_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.pending, db_index=True)
    on_hold_at = models.DateTimeField(blank=True, null=True)
    decided_at = models.DateTimeField(blank=True, null=True)
    decided_by_username = FreeIPANameField(max_length=255, blank=True, default="")
    responses = models.JSONField(blank=True, default=list)

    objects = MembershipRequestQuerySet.as_manager()

    class Meta:
        constraints = [
            name_is_lowercase("membershiprequest", "requested_username"),
            name_is_lowercase("membershiprequest", "decided_by_username"),
            models.UniqueConstraint(
                fields=["requested_username", "membership_type"],
                condition=Q(status__in=["pending", "on_hold"], requested_organization__isnull=True)
                & ~Q(requested_username=""),
                name="uniq_membershiprequest_open_user_type",
            ),
            models.UniqueConstraint(
                fields=["requested_organization", "membership_type"],
                condition=Q(status__in=["pending", "on_hold"], requested_organization__isnull=False),
                name="uniq_membershiprequest_open_org_type",
            ),
            models.CheckConstraint(
                condition=_exactly_one_target_q(
                    username_field="requested_username",
                    organization_field="requested_organization",
                ),
                name="chk_membershiprequest_exactly_one_target",
            ),
        ]
        indexes = [
            models.Index(fields=["requested_at"], name="mr_req_at"),
            models.Index(fields=["status", "requested_at"], name="mr_status_at"),
            models.Index(fields=["requested_username", "status"], name="mr_user_status"),
            models.Index(fields=["requested_organization", "status"], name="mr_org_status"),
        ]
        ordering = ("-requested_at",)

    def __str__(self) -> str:
        if self.target_kind == MembershipTargetKind.user:
            return f"{self.requested_username} → {self.membership_type_id}"
        return f"org:{self.target_identifier} → {self.membership_type_id}"

    @property
    @override
    def target_identity(self) -> MembershipTargetIdentity:
        return MembershipTargetIdentity.from_target_fields(
            username=self.requested_username,
            organization=self.requested_organization,
            deleted_organization_id=self.deleted_organization_id,
            deleted_organization_name=self.deleted_organization_name,
        )

    @property
    @override
    def target_identifier(self) -> str:
        return self.target_identity.identifier or "?"


class MirrorMembershipValidation(models.Model):
    class Status(models.TextChoices):
        pending = "pending", "Pending"
        running = "running", "Running"
        completed = "completed", "Completed"
        failed_retryable = "failed_retryable", "Failed (retryable)"
        failed_terminal = "failed_terminal", "Failed (terminal)"
        skipped = "skipped", "Skipped"

    membership_request = models.OneToOneField(
        MembershipRequest,
        on_delete=models.CASCADE,
        related_name="mirror_validation",
    )
    status = models.CharField(max_length=32, choices=Status.choices, default=Status.pending, db_index=True)
    answer_fingerprint = models.CharField(max_length=64, blank=True, default="")
    result = models.JSONField(blank=True, default=dict)
    attempt_count = models.PositiveIntegerField(default=0)
    last_attempt_at = models.DateTimeField(blank=True, null=True)
    next_run_at = models.DateTimeField(default=timezone.now, db_index=True)
    claimed_at = models.DateTimeField(blank=True, null=True)
    claim_expires_at = models.DateTimeField(blank=True, null=True, db_index=True)
    noted_result_fingerprint = models.CharField(max_length=64, blank=True, default="")
    noted_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "next_run_at"], name="mirror_val_status_next"),
            models.Index(fields=["status", "claim_expires_at"], name="mirror_val_status_claim"),
        ]
        ordering = ("next_run_at", "pk")

    @override
    def save(self, *args, **kwargs) -> None:
        self.answer_fingerprint = self.answer_fingerprint.strip()
        self.noted_result_fingerprint = self.noted_result_fingerprint.strip()
        if not isinstance(self.result, dict):
            self.result = {}
        super().save(*args, **kwargs)



def _has_open_renewal_request() -> models.Exists:
    """Whether the membership's target has an undecided request (any state) in the membership's category.

    A member must never lose a membership while the committee has not decided their
    request, however long that takes, so such a membership stays in force past its
    real term end (``expires_at``, which is never moved for this).
    """
    return models.Exists(
        MembershipRequest.objects.open().filter(
            Q(requested_organization__isnull=True, requested_username=models.OuterRef("target_username"))
            | Q(requested_organization_id=models.OuterRef("target_organization_id")),
            membership_type__category_id=models.OuterRef("membership_type__category_id"),
        )
    )


class MembershipQuerySet(models.QuerySet["Membership"]):
    def active(
        self,
        *,
        at: datetime.datetime | None = None,
    ) -> MembershipQuerySet:
        """Memberships in force: unexpired at *at* (default now), or held by an open request."""
        reference = timezone.now() if at is None else at
        return self.filter(Q(expires_at__gt=reference) | _has_open_renewal_request())

    def with_renewal_pending(self) -> MembershipQuerySet:
        """Annotate ``renewal_pending``: the same open-request test that keeps a lapsed membership in :meth:`active`."""
        return self.annotate(renewal_pending=_has_open_renewal_request())

    def ordered_for_display(self) -> MembershipQuerySet:
        """Sponsorships first, then mirrors, then the rest in their category and tier order."""
        return self.select_related("membership_type", "membership_type__category").order_by(
            models.Case(
                models.When(membership_type__category_id=MembershipCategoryCode.sponsorship, then=models.Value(0)),
                models.When(membership_type__category_id=MembershipCategoryCode.mirror, then=models.Value(1)),
                default=models.Value(2),
                output_field=models.IntegerField(),
            ),
            "membership_type__category__sort_order",
            "membership_type__category__name",
            "membership_type__sort_order",
            "membership_type__code",
            "membership_type__pk",
        )

class AccountInvitation(models.Model):
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=255, blank=True, default="")
    note = models.TextField(blank=True, default="")
    organization = models.ForeignKey(
        Organization,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="account_invitations",
    )
    invitation_token = models.CharField(max_length=512, unique=True, editable=False)
    invited_by_username = FreeIPANameField(max_length=255)
    invited_at = models.DateTimeField(auto_now_add=True)
    email_template_name = models.CharField(max_length=255, blank=True, default="")
    dismissed_at = models.DateTimeField(blank=True, null=True)
    dismissed_by_username = FreeIPANameField(max_length=255, blank=True, default="")
    accepted_at = models.DateTimeField(blank=True, null=True)
    accepted_username = FreeIPANameField(max_length=255, blank=True, default="")
    freeipa_matched_usernames = models.JSONField(blank=True, default=list)
    freeipa_last_checked_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ("-invited_at", "email")
        constraints = [
            name_is_lowercase("accountinvitation", "invited_by_username"),
            name_is_lowercase("accountinvitation", "dismissed_by_username"),
            name_is_lowercase("accountinvitation", "accepted_username"),
        ]
        indexes = [
            models.Index(fields=["accepted_at"], name="acct_inv_accept_at"),
            models.Index(fields=["dismissed_at"], name="acct_inv_dismiss_at"),
        ]

    @override
    def save(self, *args, **kwargs) -> None:
        self.email = self.email.strip().lower()
        self.full_name = self.full_name.strip()
        self.note = self.note.strip()
        self.email_template_name = self.email_template_name.strip()
        if not isinstance(self.freeipa_matched_usernames, list):
            self.freeipa_matched_usernames = []
        else:
            self.freeipa_matched_usernames = [
                str(item or "").strip().lower()
                for item in self.freeipa_matched_usernames
                if str(item or "").strip()
            ]
        super().save(*args, **kwargs)

        if not self.invitation_token:
            token = make_account_invitation_token({"invitation_id": self.pk})
            type(self).objects.filter(pk=self.pk).update(invitation_token=token)
            self.invitation_token = token

    def __str__(self) -> str:
        return f"account-invite:{self.email}"


class AccountInvitationSend(models.Model):
    class Result(models.TextChoices):
        queued = "queued", "Queued"
        failed = "failed", "Failed"

    invitation = models.ForeignKey(
        AccountInvitation,
        on_delete=models.CASCADE,
        related_name="sends",
    )
    sent_by_username = FreeIPANameField(max_length=255)
    sent_at = models.DateTimeField(default=timezone.now)
    template_name = models.CharField(max_length=255)
    post_office_email_id = models.BigIntegerField(blank=True, null=True)
    result = models.CharField(max_length=16, choices=Result.choices)
    error_category = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        constraints = [name_is_lowercase("accountinvitationsend", "sent_by_username")]
        indexes = [
            models.Index(fields=["sent_at"], name="acct_inv_send_at"),
        ]

    @override
    def save(self, *args, **kwargs) -> None:
        self.template_name = self.template_name.strip()
        self.error_category = self.error_category.strip()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"account-invite-send:{self.invitation_id}:{self.sent_at.isoformat()}"


class Note(models.Model):
    """Membership committee notes and actions.

    Most notes are attached to a `MembershipRequest`, but operational notes
    created by admin CSV importers may be request-less.
    """

    membership_request = models.ForeignKey(
        MembershipRequest,
        on_delete=models.CASCADE,
        related_name="notes",
        blank=True,
        null=True,
    )
    username = FreeIPANameField(max_length=255)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    content = models.TextField(blank=True, null=True)
    action = models.JSONField(blank=True, null=True)

    class Meta:
        indexes = [
            models.Index(fields=["membership_request", "timestamp"], name="note_req_at"),
            models.Index(fields=["membership_request", "username", "timestamp"], name="note_req_user_at"),
        ]
        ordering = ("timestamp", "pk")

        constraints = [
            name_is_lowercase("note", "username"),
            models.CheckConstraint(
                condition=Q(content__isnull=False) | Q(action__isnull=False),
                name="chk_note_content_or_action",
            ),
        ]

    @override
    def save(self, *args, **kwargs) -> None:
        # Treat empty/whitespace-only content as absent.
        if self.content is not None and self.content.strip() == "":
            self.content = None
        # Treat an empty dict/list as absent action.
        if self.action in ({}, []):
            self.action = None

        super().save(*args, **kwargs)

    @override
    def clean(self) -> None:
        super().clean()

        content_present = self.content is not None and self.content.strip() != ""
        action_present = self.action is not None
        if not content_present and not action_present:
            raise ValidationError("A note must have content and/or an action.")


class Membership(MembershipTargetMixin, models.Model):
    """Active membership row for a user OR an organization.

    Exactly one of (target_username, target_organization) must be set.
    """

    target_username = FreeIPANameField(max_length=255, blank=True, default="")
    target_organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name="memberships",
    )
    membership_type = models.ForeignKey(MembershipType, on_delete=models.PROTECT)
    expires_at = models.DateTimeField()
    # Committee-set dues for an in-kind sponsor, below the tier default; None charges
    # the default. Only changed through MembershipLog (see core.membership_dues).
    dues_usd = models.PositiveIntegerField(blank=True, null=True)
    # Start of the uninterrupted membership in this category (election eligibility counts
    # from it), so it is set from the membership log rather than when the row is written.
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    objects = MembershipQuerySet.as_manager()

    class Meta:
        constraints = [
            name_is_lowercase("membership", "target_username"),
            models.UniqueConstraint(
                fields=["target_username", "membership_type"],
                condition=~models.Q(target_username=""),
                name="uniq_membership_target_username_type",
            ),
            models.UniqueConstraint(
                fields=["target_organization", "membership_type"],
                condition=models.Q(target_organization__isnull=False),
                name="uniq_membership_org_type",
            ),
            models.CheckConstraint(
                condition=_exactly_one_q(~Q(target_username=""), Q(target_organization__isnull=False)),
                name="chk_membership_exactly_one_target",
            ),
        ]
        indexes = [
            models.Index(fields=["target_username"], name="m_tgt"),
            models.Index(fields=["target_organization"], name="m_org_tgt"),
            models.Index(fields=["expires_at"], name="m_exp_at"),
        ]
        ordering = ("target_username", "membership_type_id")

    @override
    def save(self, *args, **kwargs) -> None:
        category_id = self.membership_type.category_id
        with transaction.atomic():
            # The category lives on the type, so no DB constraint can keep one membership per
            # category; the category lock serializes writers so this check can't race.
            MembershipTypeCategory.objects.select_for_update().only("pk").get(pk=category_id)
            if (
                Membership.objects.filter(
                    **self.target_identity.for_membership_filter(),
                    membership_type__category_id=category_id,
                )
                .exclude(pk=self.pk)
                .exists()
            ):
                raise IntegrityError("One membership per category is allowed for each member.")

            super().save(*args, **kwargs)

    @property
    @override
    def target_identity(self) -> MembershipTargetIdentity:
        # No deleted-organization snapshot: CASCADE means a membership never outlives its org.
        return MembershipTargetIdentity.from_target_fields(
            username=self.target_username,
            organization=self.target_organization,
        )

    @classmethod
    def for_target(
        cls,
        membership_type: MembershipType,
        *,
        target_username: str = "",
        target_organization: Organization | None = None,
    ) -> Membership | None:
        """The target's membership of *membership_type*, expired or not (cleanup deletes it later).

        None for a target without an identity (a blank username or a deleted organization).
        """
        target = MembershipTargetIdentity.from_target_fields(username=target_username, organization=target_organization)
        if not target.identifier:
            return None
        return (
            cls.objects.select_related("membership_type", "target_organization")
            .filter(**target.for_membership_filter(), membership_type=membership_type)
            .first()
        )

    @property
    def group_holder(self) -> str:
        """Who is in the tier's FreeIPA group for this membership: the member, or the
        organization's representative (empty for an unclaimed organization)."""
        if self.target_organization is not None:
            return self.target_organization.representative
        return self.target_username

    def __str__(self) -> str:
        if self.target_kind == MembershipTargetKind.user:
            return f"{self.target_identifier} ({self.membership_type_id})"
        return f"org:{self.target_identifier or '?'} ({self.membership_type_id})"


class MembershipLogQuerySet(models.QuerySet["MembershipLog"]):
    def for_organization(self, organization_id: int) -> MembershipLogQuerySet:
        return self.filter(Q(target_organization_id=organization_id) | Q(deleted_organization_id=organization_id))


class MembershipLog(MembershipTargetMixin, models.Model):
    class Action(models.TextChoices):
        requested = "requested", "Requested"
        on_hold = "on_hold", "On Hold"
        resubmitted = "resubmitted", "Resubmitted"
        approved = "approved", "Approved"
        rejected = "rejected", "Rejected"
        ignored = "ignored", "Ignored"
        reopened = "reopened", "Reopened"
        rescinded = "rescinded", "Rescinded"
        representative_changed = "representative_changed", "Representative changed"
        expiry_changed = "expiry_changed", "Expiry changed"
        dues_changed = "dues_changed", "Dues changed"
        terminated = "terminated", "Terminated"
        expired = "expired", "Expired"
        invoice_generated = "invoice_generated", "Invoice generated"
        invoice_regenerated = "invoice_regenerated", "Invoice regenerated"

    actor_username = FreeIPANameField(max_length=255)
    target_username = FreeIPANameField(max_length=255, blank=True, default="")
    target_organization = models.ForeignKey(
        Organization,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="membership_logs",
    )
    # Filled by snapshot_deleted_organization() as the FK is nulled; empty while the org exists.
    deleted_organization_id = models.PositiveBigIntegerField(blank=True, null=True)
    deleted_organization_name = models.CharField(max_length=255, blank=True, default="")
    membership_type = models.ForeignKey(MembershipType, on_delete=models.PROTECT)
    membership_request = models.ForeignKey(
        MembershipRequest,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="logs",
    )
    action = models.CharField(max_length=32, choices=Action.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    rejection_reason = models.TextField(blank=True, default="")
    # Required on approved/expiry_changed, which set a Membership's term (see Meta constraints).
    expires_at = models.DateTimeField(blank=True, null=True)
    # The term's committee-set dues after this action (None: tier default). Kept on
    # every approval/expiry/dues log so replaying the log never loses a waiver.
    dues_usd = models.PositiveIntegerField(blank=True, null=True)
    # What expiry_changed/dues_changed changed from, so the log reads on its own.
    # previous_dues_usd follows dues_usd: None means the tier's standard price.
    previous_expires_at = models.DateTimeField(blank=True, null=True)
    previous_dues_usd = models.PositiveIntegerField(blank=True, null=True)
    # Set on invoice actions: the stored PDF is found by number, even after the sponsorship expires.
    invoice_number = models.CharField(max_length=32, blank=True, default="")
    # Set on representative_changed; empty old means the organization was just claimed.
    old_representative = FreeIPANameField(max_length=255, blank=True, default="")
    new_representative = FreeIPANameField(max_length=255, blank=True, default="")
    import_batch_id = models.UUIDField(blank=True, null=True, db_index=True)

    objects = MembershipLogQuerySet.as_manager()

    class Meta:
        constraints = [
            name_is_lowercase("membershiplog", "actor_username"),
            name_is_lowercase("membershiplog", "target_username"),
            name_is_lowercase("membershiplog", "old_representative"),
            name_is_lowercase("membershiplog", "new_representative"),
            models.CheckConstraint(
                condition=_exactly_one_target_q(
                    username_field="target_username",
                    organization_field="target_organization",
                ),
                name="chk_membershiplog_exactly_one_target",
            ),
            # Side effects copy these actions' expiry into Membership.expires_at, which is required.
            models.CheckConstraint(
                condition=~Q(action__in=["approved", "expiry_changed"]) | Q(expires_at__isnull=False),
                name="chk_membershiplog_term_action_has_expiry",
            ),
        ]
        indexes = [
            models.Index(fields=["target_username", "created_at"], name="ml_tgt_at"),
            models.Index(fields=["target_username", "action", "created_at"], name="ml_tgt_act_at"),
            models.Index(fields=["target_organization", "created_at"], name="ml_org_at"),
            models.Index(fields=["target_organization", "action", "created_at"], name="ml_org_act_at"),
            models.Index(fields=["deleted_organization_id", "created_at"], name="ml_deleted_org_at"),
            models.Index(fields=["expires_at"], name="ml_exp_at"),
        ]
        ordering = ("-created_at",)

    @property
    @override
    def target_identity(self) -> MembershipTargetIdentity:
        return MembershipTargetIdentity.from_target_fields(
            username=self.target_username,
            organization=self.target_organization,
            deleted_organization_id=self.deleted_organization_id,
            deleted_organization_name=self.deleted_organization_name,
        )

    def __str__(self) -> str:
        prefix = "org:" if self.target_kind == MembershipTargetKind.organization else ""
        return f"{self.action}: {prefix}{self.target_identifier} ({self.membership_type_id})"

    @classmethod
    def extended_expiry_at(
        cls,
        *,
        approved_at: datetime.datetime,
        previous_expires_at: datetime.datetime | None,
    ) -> datetime.datetime | None:
        """The expiry an approval gets by extending the previous term; None if it starts a new one."""
        if previous_expires_at is None:
            return None
        # Extending a membership starts the new term when the previous one ended, also when an open
        # request held it past that point (the member pays for the held period). A hold has no cap:
        # if that term would already be over, the approval starts a fresh one.
        extended = previous_expires_at + datetime.timedelta(days=settings.MEMBERSHIP_VALIDITY_DAYS)
        return extended if extended > approved_at else None

    @classmethod
    def expiry_for_approval_at(
        cls,
        *,
        approved_at: datetime.datetime,
        previous_expires_at: datetime.datetime | None = None,
    ) -> datetime.datetime:
        validity = datetime.timedelta(days=settings.MEMBERSHIP_VALIDITY_DAYS)
        extended = cls.extended_expiry_at(approved_at=approved_at, previous_expires_at=previous_expires_at)
        if extended is not None:
            return extended

        # For a new approval, treat the approval as granting the rest of the
        # day, so the initial expiration is end-of-day (UTC) on the
        # corresponding date.
        end_of_approval_day = datetime.datetime.combine(
            approved_at.astimezone(datetime.UTC).date(),
            datetime.time(23, 59, 59),
            tzinfo=datetime.UTC,
        )
        return end_of_approval_day + validity

    @classmethod
    def _create_log(
        cls,
        *,
        actor_username: str,
        action: str,
        membership_type: MembershipType,
        target_username: str = "",
        target_organization: Organization | None = None,
        deleted_organization_id: int | None = None,
        deleted_organization_name: str = "",
        membership_request: MembershipRequest | None = None,
        expires_at: datetime.datetime | None = None,
        rejection_reason: str = "",
        import_batch_id: uuid.UUID | None = None,
        dues_usd: int | None = None,
        previous_expires_at: datetime.datetime | None = None,
        previous_dues_usd: int | None = None,
    ) -> MembershipLog:
        """Internal factory: all public create_for_* methods delegate here."""
        return cls.objects.create(
            actor_username=actor_username,
            target_username=target_username,
            target_organization=target_organization,
            deleted_organization_id=deleted_organization_id,
            deleted_organization_name=deleted_organization_name,
            membership_type=membership_type,
            membership_request=membership_request,
            action=action,
            expires_at=expires_at,
            rejection_reason=rejection_reason,
            import_batch_id=import_batch_id,
            dues_usd=dues_usd,
            previous_expires_at=previous_expires_at,
            previous_dues_usd=previous_dues_usd,
        )

    # --- Factory methods (unified: pass target_username OR target_organization) ---

    @classmethod
    def create_for_request(
        cls,
        *,
        membership_request: MembershipRequest,
        actor_username: str,
        action: str = Action.requested,
        rejection_reason: str = "",
        import_batch_id: uuid.UUID | None = None,
    ) -> MembershipLog:
        """Record a status change of *membership_request* (none of these changes a membership)."""
        return cls._create_log(
            actor_username=actor_username,
            target_username=membership_request.requested_username,
            target_organization=membership_request.requested_organization,
            deleted_organization_id=membership_request.deleted_organization_id,
            deleted_organization_name=membership_request.deleted_organization_name,
            membership_type=membership_request.membership_type,
            membership_request=membership_request,
            action=action,
            rejection_reason=rejection_reason,
            import_batch_id=import_batch_id,
        )

    @classmethod
    def create_for_approval(
        cls,
        *,
        actor_username: str,
        membership_type: MembershipType,
        approved_at: datetime.datetime | None = None,
        target_username: str = "",
        target_organization: Organization | None = None,
        previous_expires_at: datetime.datetime | None = None,
        membership_request: MembershipRequest | None = None,
        import_batch_id: uuid.UUID | None = None,
        dues_usd: int | None | Literal["carry"] = "carry",
    ) -> MembershipLog:
        """Record an approval; *dues_usd* "carry" keeps a same-tier waiver (renewals, imports)."""
        if dues_usd == "carry":
            current = Membership.for_target(
                membership_type, target_username=target_username, target_organization=target_organization
            )
            dues_usd = None if current is None else current.dues_usd
        log = cls._create_log(
            actor_username=actor_username, target_username=target_username,
            target_organization=target_organization,
            membership_type=membership_type, membership_request=membership_request,
            action=cls.Action.approved,
            expires_at=cls.expiry_for_approval_at(
                approved_at=approved_at or timezone.now(), previous_expires_at=previous_expires_at,
            ),
            import_batch_id=import_batch_id,
            dues_usd=dues_usd,
        )
        apply_membership_log_side_effects(log=log)
        return log

    @classmethod
    def create_for_expiry_change(
        cls,
        *,
        actor_username: str,
        membership_type: MembershipType,
        expires_at: datetime.datetime,
        target_username: str = "",
        target_organization: Organization | None = None,
        membership_request: MembershipRequest | None = None,
        import_batch_id: uuid.UUID | None = None,
        reason: str = "",
    ) -> MembershipLog:
        """Record a new expiry and note it, with the optional *reason*, for the committee."""
        from core.membership import term_membership_request
        from core.membership_notes import add_note

        current = Membership.for_target(
            membership_type, target_username=target_username, target_organization=target_organization
        )
        old_expires_at = None if current is None else current.expires_at
        # A no-op would still log and note a "change", muddying the audit trail.
        if old_expires_at == expires_at:
            raise ValidationError(f"{membership_type.name} already expires on {expires_at:%Y-%m-%d}.")

        with transaction.atomic():
            log = cls._create_log(
                actor_username=actor_username, target_username=target_username,
                target_organization=target_organization,
                membership_type=membership_type,
                membership_request=membership_request or term_membership_request(
                    membership_type=membership_type,
                    target_username=target_username,
                    target_organization=target_organization,
                ),
                action=cls.Action.expiry_changed, expires_at=expires_at,
                import_batch_id=import_batch_id,
                dues_usd=None if current is None else current.dues_usd,
                previous_expires_at=old_expires_at,
            )
            apply_membership_log_side_effects(log=log)
            if log.membership_request is not None:
                add_note(
                    membership_request=log.membership_request,
                    username=actor_username,
                    content=reason,
                    action={
                        "type": "expiry_changed",
                        "membership_type": membership_type.code,
                        "old_expires_at": None if old_expires_at is None else old_expires_at.isoformat(),
                        "new_expires_at": expires_at.isoformat(),
                    },
                )
        return log

    @classmethod
    def create_for_dues_change(
        cls,
        *,
        actor_username: str,
        membership_type: MembershipType,
        target_organization: Organization,
        membership_request: MembershipRequest | None,
        expires_at: datetime.datetime,
        dues_usd: int | None,
    ) -> MembershipLog:
        current = Membership.for_target(membership_type, target_organization=target_organization)
        log = cls._create_log(
            actor_username=actor_username,
            target_organization=target_organization,
            membership_type=membership_type,
            membership_request=membership_request,
            action=cls.Action.dues_changed,
            expires_at=expires_at,
            dues_usd=dues_usd,
            previous_dues_usd=None if current is None else current.dues_usd,
        )
        apply_membership_log_side_effects(log=log)
        return log

    @classmethod
    def create_for_termination(
        cls,
        *,
        actor_username: str,
        membership_type: MembershipType,
        target_username: str = "",
        target_organization: Organization | None = None,
        membership_request: MembershipRequest | None = None,
        reason_category: str = "",
        reason: str = "",
    ) -> MembershipLog:
        """Record a termination and note it for the committee.

        *reason_category* is the member's own choice when they leave; their free-text
        reason stays out of the note because it must be wiped after the privacy window.
        *reason* is the committee's own, when it ends the membership.
        """
        from core.membership import term_membership_request
        from core.membership_notes import add_note

        current = Membership.for_target(
            membership_type, target_username=target_username, target_organization=target_organization
        )
        note_action: dict[str, object] = {
            "type": "terminated",
            "membership_type": membership_type.code,
            "expires_at": None if current is None else current.expires_at.isoformat(),
        }
        if reason_category:
            note_action["reason_category"] = reason_category

        with transaction.atomic():
            log = cls._create_log(
                actor_username=actor_username, target_username=target_username,
                target_organization=target_organization,
                membership_type=membership_type,
                membership_request=membership_request or term_membership_request(
                    membership_type=membership_type,
                    target_username=target_username,
                    target_organization=target_organization,
                ),
                action=cls.Action.terminated, expires_at=timezone.now(),
            )
            apply_membership_log_side_effects(log=log)
            if log.membership_request is not None:
                add_note(
                    membership_request=log.membership_request,
                    username=actor_username,
                    content=reason or None,
                    action=note_action,
                )
        return log

    @classmethod
    def create_for_expiry(cls, *, membership: Membership) -> MembershipLog | None:
        """Record that a lapsed membership ended, delete its row and note it for the committee.

        Returns None when the row has changed since the caller loaded it (renewed, or held by a
        new open request), so a renewal that lands mid-run is never logged as a lapse.
        """
        from core.membership import term_membership_request
        from core.membership_notes import CUSTOS, add_note

        target = {"target_username": membership.target_username, "target_organization": membership.target_organization}
        with transaction.atomic():
            # The lock apply_membership_log_side_effects takes, held before the re-check so no
            # approval can slip in between the check and the deletion.
            MembershipTypeCategory.objects.select_for_update().only("pk").get(pk=membership.membership_type.category_id)
            still_lapsed = (
                Membership.objects.with_renewal_pending()
                .filter(pk=membership.pk, expires_at=membership.expires_at, renewal_pending=False)
                .exists()
            )
            if not still_lapsed:
                return None
            log = cls._create_log(
                actor_username=CUSTOS, membership_type=membership.membership_type, action=cls.Action.expired,
                # The real end of the term, not the time of the cleanup run.
                expires_at=membership.expires_at,
                membership_request=term_membership_request(membership_type=membership.membership_type, **target),
                **target,
            )
            apply_membership_log_side_effects(log=log)
            if log.membership_request is not None:
                add_note(
                    membership_request=log.membership_request,
                    username=CUSTOS,
                    action={
                        "type": "expired",
                        "membership_type": membership.membership_type.code,
                        "expires_at": membership.expires_at.isoformat(),
                    },
                )
        return log


class PrivacyReasonTextQuerySet(models.QuerySet):
    def due_for_reason_cleanup(self, *, now: datetime.datetime) -> Self:
        return self.filter(~Q(reason_text=""), reason_cleanup_due_at__lte=now, reason_text_cleared_at__isnull=True)

    def clear_reason_text(self, *, now: datetime.datetime) -> int:
        return self.update(reason_text="", reason_text_cleared_at=now)


class PrivacyReasonText(models.Model):
    """A member's free-text reason, wiped by selfservice_lifecycle_cleanup once it is due."""

    reason_text = models.TextField(blank=True, default="")
    reason_cleanup_due_at = models.DateTimeField(blank=True, null=True, db_index=True)
    reason_text_cleared_at = models.DateTimeField(blank=True, null=True)

    objects = PrivacyReasonTextQuerySet.as_manager()

    class Meta:
        abstract = True

    def reason_retention_started(self) -> bool:
        """Whether the reason's privacy window has begun; it starts as soon as it is given."""
        return True

    @override
    def save(self, *args, **kwargs) -> None:
        if (
            self.reason_text
            and self.reason_cleanup_due_at is None
            and self.reason_text_cleared_at is None
            and self.reason_retention_started()
        ):
            self.reason_cleanup_due_at = privacy_reason_cleanup_due_at()
        super().save(*args, **kwargs)


class MembershipTerminationFeedback(PrivacyReasonText):
    class ReasonCategory(models.TextChoices):
        privacy = "privacy", "Privacy"
        no_longer_needed = "no_longer_needed", "No longer needed"
        duplicate = "duplicate", "Duplicate membership"
        other = "other", "Other"

    membership_log = models.OneToOneField(
        MembershipLog,
        on_delete=models.CASCADE,
        related_name="termination_feedback",
    )
    reason_category = models.CharField(max_length=64, choices=ReasonCategory.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")

    def __str__(self) -> str:
        return f"Termination feedback {self.membership_log.target_username} ({self.membership_log.membership_type_id})"


class AccountDeletionRequestQuerySet(PrivacyReasonTextQuerySet):
    def active(self) -> AccountDeletionRequestQuerySet:
        return self.filter(status__in=AccountDeletionRequest.ACTIVE_STATUSES)


class AccountDeletionRequest(PrivacyReasonText):
    class Status(models.TextChoices):
        pending_review = "pending_review", "Pending review"
        pending_privilege_check = "pending_privilege_check", "Pending privilege check"
        approved = "approved", "Approved"
        rejected = "rejected", "Rejected"
        cancelled = "cancelled", "Cancelled"
        completed = "completed", "Completed"

    class ReasonCategory(models.TextChoices):
        privacy = "privacy", "Privacy"
        security = "security", "Security"
        no_longer_needed = "no_longer_needed", "No longer needed"
        other = "other", "Other"

    ACTIVE_STATUSES: tuple[str, ...] = (
        Status.pending_review,
        Status.pending_privilege_check,
        Status.approved,
    )
    CLOSED_STATUSES: tuple[str, ...] = (
        Status.rejected,
        Status.cancelled,
        Status.completed,
    )

    username = FreeIPANameField(max_length=255, db_index=True)
    status = models.CharField(max_length=32, choices=Status.choices, default=Status.pending_review, db_index=True)
    reason_category = models.CharField(max_length=64, choices=ReasonCategory.choices)
    manual_review_required = models.BooleanField(default=False)
    blocker_codes = models.JSONField(default=list, blank=True)
    fresh_auth_at = models.DateTimeField(blank=True, null=True)
    admin_outcome_notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = AccountDeletionRequestQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at", "-pk")
        constraints = [
            name_is_lowercase("accountdeletionrequest", "username"),
            models.UniqueConstraint(
                fields=["username"],
                condition=Q(status__in=["pending_review", "pending_privilege_check", "approved"]),
                name="uniq_active_account_deletion_request_per_user",
            ),
        ]
        indexes = [
            models.Index(fields=["username", "created_at"], name="adr_user_created"),
            models.Index(fields=["status", "created_at"], name="adr_status_created"),
        ]

    def __str__(self) -> str:
        return f"Account deletion request {self.username} [{self.status}]"

    @override
    def reason_retention_started(self) -> bool:
        # The reason may matter for the review, so its window starts once the request closes.
        return self.status in self.CLOSED_STATUSES



def election_artifact_upload_to(election: Election, filename: str) -> str:
    if not election.pk:
        raise ValueError("Election must be saved before writing artifacts")
    return f"{ELECTION_ARTIFACT_STORAGE_DIR}/{election.pk}/{filename}"


class ElectionQuerySet(models.QuerySet):
    """Custom queryset for Election with soft-delete awareness."""

    def active(self) -> ElectionQuerySet:
        """Exclude soft-deleted elections.

        Uses the raw string "deleted" because ElectionQuerySet must be defined
        before Election (Django's as_manager() requires it), so we cannot
        reference Election.Status.deleted here. The value is guaranteed to
        match by the Election.Status enum definition below.
        """
        return self.exclude(status="deleted")


class Election(models.Model):
    class Status(models.TextChoices):
        draft = "draft", "Draft"
        open = "open", "Open"
        closed = "closed", "Closed"
        tallied = "tallied", "Tallied"
        deleted = "deleted", "Deleted"

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    url = models.URLField(blank=True, default="", max_length=2048)
    start_datetime = models.DateTimeField()
    end_datetime = models.DateTimeField()
    number_of_seats = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])
    quorum = models.PositiveSmallIntegerField(
        default=10,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text="Minimum turnout percentage required to conclude the election without extension.",
    )
    eligible_group_cn = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text=(
            "Optional FreeIPA group CN. When set, only members of this group will receive voting credentials."
        ),
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.draft)
    auto_start_enabled = models.BooleanField(default=False)
    auto_end_enabled = models.BooleanField(default=False)

    # Published machine-readable tally output.
    tally_result = models.JSONField(blank=True, default=dict)

    public_ballots_file = models.FileField(
        upload_to=election_artifact_upload_to,
        blank=True,
        default="",
    )

    # How the ballot chain starts (core.election_chain). Version 1, the default, is the pre-manifest
    # rule. The start sets version 2 together with the manifest the chain is anchored to.
    chain_version = models.PositiveSmallIntegerField(default=1)
    config_manifest = models.JSONField(blank=True, default=dict)

    artifacts_generated_at = models.DateTimeField(blank=True, null=True)

    # Per-election voting credential email configuration.
    # We snapshot the subject/body at election configuration time so the election can
    # send the exact content the admin reviewed, even if the underlying template changes.
    voting_email_template = models.ForeignKey(
        "post_office.EmailTemplate",
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        related_name="+",
    )
    voting_email_subject = models.TextField(blank=True, default="")
    voting_email_html = models.TextField(blank=True, default="")
    voting_email_text = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ElectionQuerySet.as_manager()

    # The lifecycle only moves forward; ``deleted`` (a soft delete) is outside it and terminal.
    STATUS_ORDER: ClassVar[dict[str, int]] = {
        Status.draft: 0,
        Status.open: 1,
        Status.closed: 2,
        Status.tallied: 3,
    }

    # Frozen once the election leaves draft: what decides the count and the electorate, plus
    # the email snapshot voters were sent. end_datetime, the auto flags, tally_result and the
    # public artefacts are written by the lifecycle code, so the admin guards them instead.
    STARTED_IMMUTABLE_FIELD_NAMES: ClassVar[tuple[str, ...]] = (
        "start_datetime",
        "number_of_seats",
        "quorum",
        "eligible_group_cn",
        "voting_email_template",
        "voting_email_subject",
        "voting_email_html",
        "voting_email_text",
        "chain_version",
        "config_manifest",
    )

    class Meta:
        ordering = ("-start_datetime", "id")

    def __str__(self) -> str:
        return self.name

    def _validate_started_immutability(self, *, update_fields: Iterable[str] | None = None, lock: bool = False) -> None:
        if self.pk is None:
            return
        persisted = (Election.objects.select_for_update() if lock else Election.objects).filter(pk=self.pk).first()
        if persisted is None or persisted.status == Election.Status.draft:
            return
        changed = _changed_fields(self, persisted, self.STARTED_IMMUTABLE_FIELD_NAMES, update_fields)
        # Reopening a closed election would let ballots in after the scrub and the attested close;
        # leaving ``deleted`` would be the same reopening by way of a detour.
        rank = self.STATUS_ORDER
        moves_back = self.status in rank and persisted.status in rank and rank[self.status] < rank[persisted.status]
        leaves_deleted = persisted.status == Election.Status.deleted and self.status != persisted.status
        if (update_fields is None or "status" in update_fields) and (moves_back or leaves_deleted):
            changed.append("status")
        if changed:
            raise ValidationError(f"Cannot change {', '.join(changed)} of an election that is {persisted.status}.")

    @override
    def clean(self) -> None:
        super().clean()
        self._validate_started_immutability()

    @override
    def save(self, *args, update_fields: Iterable[str] | None = None, **kwargs) -> None:
        with transaction.atomic():
            # The row lock serialises this write against a concurrent start.
            self._validate_started_immutability(update_fields=update_fields, lock=True)
            super().save(*args, update_fields=update_fields, **kwargs)

    @override
    def delete(self, *args, **kwargs) -> tuple[int, dict[str, int]]:
        # The admin soft-deletes (status=deleted); a started election's rows are the audit trail.
        with transaction.atomic():
            _require_draft_elections({self.pk}, action="delete", lock=True)
            return super().delete(*args, **kwargs)


def _changed_fields(
    instance: models.Model,
    persisted: models.Model,
    field_names: Iterable[str],
    update_fields: Iterable[str] | None = None,
) -> list[str]:
    """Fields that save() would write with a value other than the persisted one."""
    written = None if update_fields is None else set(update_fields)
    changed: list[str] = []
    for name in field_names:
        attname = instance._meta.get_field(name).attname
        if written is not None and name not in written and attname not in written:
            continue
        # getattr: the field names are data, shared by the guards of several models.
        if getattr(instance, attname) != getattr(persisted, attname):
            changed.append(name)
    return changed


def _require_draft_elections(election_ids: Iterable[int | None], *, action: str, lock: bool = False) -> None:
    """Raise unless every election is a draft; once started, its rows are what the count and audit rest on.

    With lock=True (inside a transaction) the rows are locked, so a concurrent start cannot slip
    in between this check and the write that follows.
    """
    elections = Election.objects.select_for_update() if lock else Election.objects
    # order_by("pk"): a stable lock order avoids deadlocks between two writers.
    for status in elections.filter(pk__in=election_ids).order_by("pk").values_list("status", flat=True):
        if status != Election.Status.draft:
            raise ValidationError(f"Cannot {action} an election that is {status}.")


class ElectionAutoEndDeferral(models.Model):
    """One unmet-quorum automatic-end deferral per election deadline."""

    election = models.ForeignKey(Election, on_delete=models.CASCADE, related_name="auto_end_deferrals")
    scheduled_for = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["election", "scheduled_for"],
                name="uniq_election_auto_end_deferral_deadline",
            ),
        ]


class Candidate(models.Model):
    election = models.ForeignKey(Election, on_delete=models.CASCADE, related_name="candidates")
    freeipa_username = FreeIPANameField(max_length=255)
    nominated_by = FreeIPANameField(
        max_length=255,
        help_text="FreeIPA username of the person who nominated this candidate.",
    )
    description = models.TextField(blank=True, default="")
    url = models.URLField(blank=True, default="", max_length=2048)
    tiebreak_uuid = models.UUIDField(default=uuid.uuid4, editable=False)

    class Meta:
        ordering = ("freeipa_username", "id")
        constraints = [
            name_is_lowercase("candidate", "freeipa_username"),
            name_is_lowercase("candidate", "nominated_by"),
            models.UniqueConstraint(
                fields=["election", "freeipa_username"],
                name="uniq_candidate_election_username",
            ),
            models.UniqueConstraint(
                fields=["election", "tiebreak_uuid"],
                name="uniq_candidate_election_tiebreak_uuid",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.freeipa_username} ({self.election_id})"

    # Frozen once the election leaves draft: who is on the ballot, who nominated them, and the
    # tie-break lot (drawn at start, see open_election_for_start). description and url do not affect the count, so they stay editable.
    STARTED_IMMUTABLE_FIELD_NAMES: ClassVar[tuple[str, ...]] = (
        "election",
        "freeipa_username",
        "nominated_by",
        "tiebreak_uuid",
    )

    def _validate_started_immutability(self, *, update_fields: Iterable[str] | None = None, lock: bool = False) -> None:
        persisted = Candidate.objects.filter(pk=self.pk).first() if self.pk is not None else None
        if persisted is None:
            _require_draft_elections({self.election_id}, action="add a candidate to", lock=lock)
            return
        changed = _changed_fields(self, persisted, self.STARTED_IMMUTABLE_FIELD_NAMES, update_fields)
        if changed:
            _require_draft_elections(
                {persisted.election_id, self.election_id},
                action=f"change {', '.join(changed)} of a candidate in",
                lock=lock,
            )

    @override
    def clean(self) -> None:
        super().clean()
        self._validate_started_immutability()

    @override
    def save(self, *args, update_fields: Iterable[str] | None = None, **kwargs) -> None:
        with transaction.atomic():
            self._validate_started_immutability(update_fields=update_fields, lock=True)
            super().save(*args, update_fields=update_fields, **kwargs)

    @override
    def delete(self, *args, **kwargs) -> tuple[int, dict[str, int]]:
        with transaction.atomic():
            _require_draft_elections({self.election_id}, action="delete a candidate from", lock=True)
            return super().delete(*args, **kwargs)


class ExclusionGroup(models.Model):
    """A constraint on how many candidates in a set may be elected."""

    election = models.ForeignKey(Election, on_delete=models.CASCADE, related_name="exclusion_groups")
    name = models.CharField(max_length=255)
    max_elected = models.PositiveIntegerField(
        default=1,
        validators=[MinValueValidator(1)],
        help_text="Maximum number of candidates from this group that may be elected.",
    )
    public_id = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)

    candidates = models.ManyToManyField(Candidate, through="ExclusionGroupCandidate", related_name="exclusion_groups")

    class Meta:
        ordering = ("election", "name", "id")
        constraints = [
            models.UniqueConstraint(
                fields=["election", "name"],
                name="uniq_exclusiongroup_election_name",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.election_id}:{self.name}"

    # Frozen once the election leaves draft: the groups cap how many of their members can win.
    STARTED_IMMUTABLE_FIELD_NAMES: ClassVar[tuple[str, ...]] = ("election", "name", "max_elected", "public_id")

    def _validate_started_immutability(self, *, update_fields: Iterable[str] | None = None, lock: bool = False) -> None:
        persisted = ExclusionGroup.objects.filter(pk=self.pk).first() if self.pk is not None else None
        if persisted is None:
            _require_draft_elections({self.election_id}, action="add an exclusion group to", lock=lock)
            return
        changed = _changed_fields(self, persisted, self.STARTED_IMMUTABLE_FIELD_NAMES, update_fields)
        if changed:
            _require_draft_elections(
                {persisted.election_id, self.election_id},
                action=f"change {', '.join(changed)} of an exclusion group in",
                lock=lock,
            )

    @override
    def clean(self) -> None:
        super().clean()
        self._validate_started_immutability()

    @override
    def save(self, *args, update_fields: Iterable[str] | None = None, **kwargs) -> None:
        with transaction.atomic():
            self._validate_started_immutability(update_fields=update_fields, lock=True)
            super().save(*args, update_fields=update_fields, **kwargs)

    @override
    def delete(self, *args, **kwargs) -> tuple[int, dict[str, int]]:
        with transaction.atomic():
            _require_draft_elections({self.election_id}, action="delete an exclusion group from", lock=True)
            return super().delete(*args, **kwargs)


class ExclusionGroupCandidate(models.Model):
    exclusion_group = models.ForeignKey(ExclusionGroup, on_delete=models.CASCADE, related_name="group_candidates")
    candidate = models.ForeignKey(Candidate, on_delete=models.CASCADE, related_name="candidate_groups")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["exclusion_group", "candidate"],
                name="uniq_exclusiongroupcandidate_group_candidate",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.exclusion_group_id}:{self.candidate_id}"

    def _require_draft(self, *, lock: bool = False) -> None:
        """Membership is part of the groups' definition, so it follows the election's draft status."""
        group_ids = {self.exclusion_group_id}
        persisted = ExclusionGroupCandidate.objects.filter(pk=self.pk).first() if self.pk is not None else None
        if persisted is not None:
            group_ids.add(persisted.exclusion_group_id)
        election_ids = ExclusionGroup.objects.filter(pk__in=group_ids).values_list("election_id", flat=True)
        _require_draft_elections(election_ids, action="change exclusion group membership in", lock=lock)

    @override
    def clean(self) -> None:
        super().clean()
        self._require_draft()

    @override
    def save(self, *args, **kwargs) -> None:
        with transaction.atomic():
            self._require_draft(lock=True)
            super().save(*args, **kwargs)

    @override
    def delete(self, *args, **kwargs) -> tuple[int, dict[str, int]]:
        with transaction.atomic():
            self._require_draft(lock=True)
            return super().delete(*args, **kwargs)


@receiver(m2m_changed, sender=ExclusionGroup.candidates.through)
def _refuse_started_membership_change(
    sender: type[ExclusionGroupCandidate],
    instance: ExclusionGroup | Candidate,
    action: str,
    pk_set: set[int] | None,
    **kwargs: object,
) -> None:
    """The M2M manager's add/remove/clear/set write the through table in bulk, skipping its save()/delete()."""
    if action not in {"pre_add", "pre_remove", "pre_clear"}:
        return
    other_model = Candidate if isinstance(instance, ExclusionGroup) else ExclusionGroup
    election_ids = {instance.election_id}
    if pk_set:
        election_ids.update(other_model.objects.filter(pk__in=pk_set).values_list("election_id", flat=True))
    _require_draft_elections(election_ids, action="change exclusion group membership in", lock=True)


class VotingCredential(models.Model):
    election = models.ForeignKey(Election, on_delete=models.CASCADE, related_name="credentials")
    public_id = models.CharField(max_length=128, unique=True, db_index=True)

    # Nullable so we can remove the link post-close to improve privacy.
    freeipa_username = FreeIPANameField(max_length=255, blank=True, null=True, db_index=True)
    weight = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            name_is_lowercase("votingcredential", "freeipa_username"),
            models.UniqueConstraint(
                fields=["election", "freeipa_username"],
                name="uniq_credential_election_username",
                condition=Q(freeipa_username__isnull=False),
            ),
        ]

    def __str__(self) -> str:
        return f"VotingCredential(election_id={self.election_id}, pk={self.pk})"

    def _has_username_binding(self) -> bool:
        return bool(self.freeipa_username)

    def _was_anonymized_before_save(self) -> bool:
        if self.pk is None:
            return False
        previous_freeipa_username = (
            VotingCredential.objects.filter(pk=self.pk)
            .values_list("freeipa_username", flat=True)
            .first()
        )
        return previous_freeipa_username is None

    def _election_has_anonymized_credentials(self) -> bool:
        if self.election_id is None:
            return False
        anonymized_credentials = VotingCredential.objects.filter(
            election_id=self.election_id,
            freeipa_username__isnull=True,
        )
        if self.pk is not None:
            anonymized_credentials = anonymized_credentials.exclude(pk=self.pk)
        return anonymized_credentials.exists()

    def _election_was_anonymized(self) -> bool:
        if self.election_id is None:
            return False

        cached_election = dict(self._state.fields_cache).get("election")
        if cached_election is not None and cached_election.status in {
            Election.Status.draft,
            Election.Status.open,
        }:
            # Anonymization is only allowed after close/tally. During the common
            # open-election issuance path, skip the audit lookup entirely.
            return False

        return AuditLogEntry.objects.filter(
            election_id=self.election_id,
            event_type="election_anonymized",
        ).exists()

    def _validate_not_issued_after_anonymization(self) -> None:
        if not self._has_username_binding():
            return
        if (
            self._was_anonymized_before_save()
            or self._election_has_anonymized_credentials()
            or self._election_was_anonymized()
        ):
            raise ValidationError("cannot issue voting credentials after election anonymization")

    @override
    def save(self, *args, **kwargs) -> None:
        self._validate_not_issued_after_anonymization()
        super().save(*args, **kwargs)

    @classmethod
    def generate_public_id(cls) -> str:
        return secrets.token_urlsafe(32)


class ElectionRoll(models.Model):
    """Permanent record of which FreeIPA users were eligible when an election started.

    Populated from VotingCredential at credential-issuance time via a single
    INSERT ... SELECT, so it is guaranteed to match the credential set exactly.
    Unlike VotingCredential.freeipa_username (which is nulled by
    anonymize_election), ElectionRoll rows are never scrubbed — there is no
    privacy concern because the roll cannot be linked back to individual
    credentials or ballots.

    Rows are inserted in randomized order to prevent positional correlation
    with the credential table.
    """

    election = models.ForeignKey(Election, on_delete=models.CASCADE, related_name="roll")
    freeipa_username = FreeIPANameField(max_length=255, db_index=True)

    class Meta:
        constraints = [
            name_is_lowercase("electionroll", "freeipa_username"),
            models.UniqueConstraint(
                fields=["election", "freeipa_username"],
                name="uniq_roll_election_username",
            ),
        ]

    def __str__(self) -> str:
        return f"ElectionRoll(election_id={self.election_id}, username={self.freeipa_username})"


class BallotQuerySet(models.QuerySet["Ballot"]):
    def for_election(self, *, election: Election) -> BallotQuerySet:
        return self.filter(election=election)

    def final(self) -> BallotQuerySet:
        return self.filter(superseded_by__isnull=True)

    def latest_chain_head_hash_for_election(self, *, election: Election) -> str | None:
        return (
            self.for_election(election=election)
            .order_by("-id")
            .values_list("chain_hash", flat=True)
            .first()
        )


class Ballot(models.Model):
    election = models.ForeignKey(Election, on_delete=models.CASCADE, related_name="ballots")

    # Intentionally not a FK to avoid coupling ballots to any user-identifying row.
    credential_public_id = models.CharField(max_length=128, db_index=True)

    # Ordered list of Candidate PKs.
    ranking = models.JSONField(blank=True, default=list)
    weight = models.PositiveIntegerField(default=0)

    superseded_by = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="supersedes",
    )

    ballot_hash = models.CharField(max_length=64, db_index=True)

    previous_chain_hash = models.CharField(max_length=64)
    chain_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = BallotQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["election", "credential_public_id"],
                name="uniq_ballot_final_election_credential",
                condition=Q(superseded_by__isnull=True),
            ),
            # Rejects a forked chain at insert time instead of storing it silently.
            models.UniqueConstraint(
                fields=["election", "previous_chain_hash"],
                name="uniq_ballot_election_previous_chain_hash",
            ),
            # A receipt hash names exactly one ballot, so a verifier can count rows by it.
            models.UniqueConstraint(fields=["election", "ballot_hash"], name="uniq_ballot_election_ballot_hash"),
        ]
        indexes = [
            models.Index(fields=["election", "created_at"], name="ballot_el_at"),
        ]

    @property
    def is_counted(self) -> bool:
        """Only a credential's latest ballot counts."""
        return self.superseded_by_id is None

    def __str__(self) -> str:
        return f"ballot:{self.election_id}:{self.ballot_hash[:12]}"

    @classmethod
    def compute_hash(
        cls,
        *,
        election_id: int,
        credential_public_id: str,
        ranking: list[int],
        weight: int,
        nonce: str,
    ) -> str:
        payload: dict[str, object] = {
            "election_id": election_id,
            "credential_public_id": credential_public_id,
            "ranking": ranking,
            "weight": weight,
            "nonce": nonce,
        }

        data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(data).hexdigest()


class AuditLogEntry(models.Model):
    """Election audit trail. Organization and membership events go to MembershipLog."""

    election = models.ForeignKey(Election, on_delete=models.CASCADE, related_name="audit_log")
    timestamp = models.DateTimeField(auto_now_add=True)
    event_type = models.CharField(max_length=64)
    payload = models.JSONField(blank=True, default=dict)
    is_public = models.BooleanField(default=False)
    rekor_log_id = models.CharField(max_length=200, null=True, blank=True, default=None)
    rekor_endpoint = models.TextField(null=True, blank=True, default=None)
    rekor_log_index = models.BigIntegerField(null=True, blank=True, default=None)
    rekor_integrated_time = models.DateTimeField(null=True, blank=True, default=None)
    rekor_message_digest_hex = models.CharField(max_length=64, null=True, blank=True, default=None)
    rekor_canonical_message_version = models.IntegerField(null=True, blank=True, default=1)
    # Failed attestation attempts; the hourly sweep stops retrying after ELECTION_REKOR_SWEEP_MAX_FAILURES.
    rekor_failure_count = models.PositiveSmallIntegerField(default=0)

    class Meta:
        verbose_name_plural = "Audit log entries"
        ordering = ("timestamp", "id")
        indexes = [
            models.Index(fields=["election", "timestamp"], name="audit_el_ts"),
            models.Index(fields=["election", "is_public"], name="audit_el_pub"),
        ]
        constraints = [
            # Two concurrent ballots must not both record quorum (two notifications, ambiguous get_or_create).
            models.UniqueConstraint(
                fields=["election"],
                condition=models.Q(event_type="quorum_reached"),
                name="audit_one_quorum_reached_per_election",
            ),
            # The start entry is attested and announced once; a second one would fork the chain origin.
            models.UniqueConstraint(
                fields=["election"],
                condition=models.Q(event_type="election_started"),
                name="audit_one_election_started_per_election",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.election_id}:{self.event_type}"


class DisposableEmailDomain(models.Model):
    """A domain on the public disposable-email list; written only by disposable_email_domains_refresh."""

    domain = models.CharField(max_length=255, primary_key=True)

    class Meta:
        ordering = ("domain",)

    def __str__(self) -> str:
        return self.domain


class EmailAddressRule(models.Model):
    """An admin's decision on an address or domain, overriding the downloaded list."""

    class Action(models.TextChoices):
        allow = "allow", "Allow"
        block = "block", "Block"

    value = models.CharField(
        "Email address or domain",
        max_length=320,
        unique=True,
        help_text=(
            "A full address (jo@example.com) or a domain (example.com), which includes its subdomains. "
            "The most specific rule wins, and rules win over the downloaded list."
        ),
    )
    action = models.CharField(max_length=5, choices=Action.choices, default=Action.allow)
    note = models.CharField(max_length=255, blank=True, default="", help_text="Why this rule exists.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("value",)
        constraints = [name_is_lowercase("emailaddressrule", "value")]

    def __str__(self) -> str:
        return f"{self.action} {self.value}"

    @override
    def clean(self) -> None:
        super().clean()
        # "@example.com" is a common way to write a domain.
        local_part, at_sign, domain = self.value.strip().lower().removeprefix("@").rpartition("@")
        try:
            self.value = f"{local_part}{at_sign}{normalize_email_domain(domain)}"
            (validate_email if at_sign else validate_domain_name)(self.value)
        except (UnicodeError, ValidationError):
            raise ValidationError({"value": "Enter a valid email address or domain."}) from None


class MattermostWebhookEndpoint(models.Model):
    label = models.CharField(max_length=200, blank=True)
    url = models.URLField(max_length=500)
    channel = models.CharField(max_length=200, blank=True)
    username = models.CharField(max_length=200, blank=True)
    icon_url = models.URLField(max_length=500, blank=True)
    enabled = models.BooleanField(default=True)
    events = models.JSONField(default=list)
    condition = models.TextField(blank=True)
    text = models.TextField(blank=True)
    attachments = models.JSONField(null=True, blank=True)
    props = models.JSONField(null=True, blank=True)
    priority = models.JSONField(null=True, blank=True)

    class Meta:
        verbose_name = "Mattermost Webhook"
        verbose_name_plural = "Mattermost Webhooks"

    @property
    def masked_url(self) -> str:
        """The URL without its path: the path holds the token that is the whole credential."""
        parsed = urlparse(self.url)
        return f"{parsed.scheme}://{parsed.netloc}/..."

    def __str__(self) -> str:
        return f"{self.label or 'endpoint'} ({self.masked_url})"

    @override
    def clean(self) -> None:
        super().clean()

        if self.url and not self.url.startswith("https://"):
            raise ValidationError({"url": "Webhook URL must use HTTPS."})

        if self.url:
            try:
                resolve_public_ip_addresses(self.url)
            except PublicAddressError as exc:
                raise ValidationError({"url": f"Webhook host must resolve to a public address ({exc.category})."}) from exc

        if not isinstance(self.events, list):
            raise ValidationError({"events": "Events must be a list of event key strings."})

        non_string_events = [item for item in self.events if not isinstance(item, str)]
        if non_string_events:
            raise ValidationError({"events": "Events must be a list of event key strings."})

        unknown_events = [key for key in self.events if key not in CANONICAL_SIGNALS]
        if unknown_events:
            warnings.warn(
                f"Unknown event keys in MattermostWebhookEndpoint: {sorted(set(unknown_events))}",
                stacklevel=2,
            )


class FreeIPAPermissionGrant(models.Model):
    """Grant an arbitrary Django permission string to a FreeIPA user or group.

    This intentionally does not use Django's auth.Permission model because:
    - Our users and groups are backed by FreeIPA, not Django DB rows.
    - We want grants like "astra.add_membership" without needing a model.
    """

    class PrincipalType(models.TextChoices):
        user = "user", "User"
        group = "group", "Group"

    permission = models.CharField(max_length=150, db_index=True)
    principal_type = models.CharField(max_length=10, choices=PrincipalType.choices, db_index=True)
    principal_name = FreeIPANameField(max_length=255, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Permission Grant"
        verbose_name_plural = "Permission Grants"
        constraints = [
            name_is_lowercase("freeipapermissiongrant", "principal_name"),
            models.UniqueConstraint(
                fields=["permission", "principal_type", "principal_name"],
                name="uniq_freeipa_permission_grant",
            )
        ]
        indexes = [
            models.Index(fields=["principal_type", "principal_name"], name="idx_perm_grant_principal"),
        ]

    def __str__(self) -> str:
        return f"{self.permission} -> {self.principal_type}:{self.principal_name}"

    @override
    def clean(self) -> None:
        # Imported here: core.permissions imports the views' helpers, which import the models.
        from core.permissions import PERMISSION_DESCRIPTIONS

        super().clean()
        # Checked on validation only, so grants made before stay readable and deletable.
        if self.permission.strip().lower() not in PERMISSION_DESCRIPTIONS:
            raise ValidationError({"permission": "Astra doesn't know this permission."})

    @override
    def save(self, *args, **kwargs) -> None:
        # Normalize for stable matching (FreeIPA names are case-insensitive in practice).
        self.permission = self.permission.strip().lower()
        super().save(*args, **kwargs)


class SESEmailCorrelationAttempt(models.Model):
    """Durable SES correlation metadata for one successful provider acceptance."""

    post_office_email = models.ForeignKey(
        PostOfficeEmail,
        on_delete=models.CASCADE,
        related_name="ses_correlation_attempts",
    )
    ses_provider_message_id = models.CharField(max_length=255, unique=True, db_index=True)
    ses_request_id = models.CharField(max_length=255, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at", "pk")
        indexes = [
            models.Index(fields=["post_office_email", "created_at"], name="ses_corr_email_created"),
        ]

    def __str__(self) -> str:
        return f"SES attempt {self.ses_provider_message_id} -> email {self.post_office_email_id}"


class RateLimitCounter(models.Model):
    """Fixed-window counter behind core.rate_limit; also holds single-use markers.

    Written only through the single-statement upserts in core.rate_limit, never the ORM,
    so concurrent requests cannot read the same count.
    """

    key = models.CharField(max_length=255, primary_key=True)
    count = models.PositiveBigIntegerField()
    window_ends = models.DateTimeField(db_index=True)


class ThrottleBlock(models.Model):
    """A block that has started and whose end is still to be logged.

    Only for the log: RateLimitCounter alone decides who is refused, but its keys are hashes and its
    rows are reused, so it can't say who was blocked or that a block is over. The texts are kept as
    the log writes them.
    """

    group = models.TextField()
    block = models.TextField()
    # Who is refused; the rest is about the attempt that caused the block.
    blocked = models.TextField()
    client_ip = models.TextField(blank=True)
    username = models.TextField(blank=True)
    # False if `username` is what was typed and names no account.
    username_resolved = models.BooleanField(default=True)
    endpoint = models.TextField(blank=True)
    started_at = models.DateTimeField()
    ends_at = models.DateTimeField(db_index=True)

    class Meta:
        constraints = [
            # A charge that was taken back can bring a counter to its limit twice in one window.
            models.UniqueConstraint(fields=["block", "blocked", "ends_at"], name="uniq_throttle_block_window"),
        ]


class PaymentDetailsBaseline(models.Model):
    """The one row remembering which sponsorship invoice payment details were last accepted.

    A database row rather than a cache entry: culling or clearing the cache would silently
    re-baseline the file and swallow the alert about a changed bank account.
    """

    # sha256 of the approved file; empty until the first check.
    sha256 = models.CharField(max_length=64, blank=True, default="")
    # Digest of a changed file the admins were already told about, so the daily check and
    # every invoice render don't repeat the same alert.
    alerted_sha256 = models.CharField(max_length=64, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)


class MailRunKind(models.TextChoices):
    """Which bulk email run a MailRun is.

    Election runs are scoped by election id; the others by operator username.
    """

    election_start = "start"
    election_reminder = "reminder"
    send_mail = "send_mail"
    invitation_resend = "invitation_resend"


class MailRun(models.Model):
    """One operator-triggered bulk email run, persisted so it survives restarts.

    The request only inserts the run and its recipient rows; ``process_mail_runs``
    renders the mail in committed batches and resumes whatever a restart cut
    short. The row doubles as the audit record of who sent what to whom.
    """

    kind = models.CharField(max_length=32, choices=MailRunKind.choices)
    scope = models.CharField(max_length=150)
    actor = models.CharField(max_length=150, blank=True)
    # Everything the runner needs besides the recipient: templates, priority, attachments...
    spec = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    # Set when the run is over, whether it completed or was given up on (see ``failure``).
    finished_at = models.DateTimeField(null=True, blank=True)
    # Passes in a row that raised; reset by any batch that succeeds.
    failed_passes = models.PositiveSmallIntegerField(default=0)
    # Why the runner gave up; empty for a run that completed.
    failure = models.CharField(max_length=255, blank=True)
    # Set once the operator has seen the outcome, so the UI stops offering it.
    acknowledged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            # Two live runs of one kind and scope would share a progress bar and double-send.
            models.UniqueConstraint(
                fields=["kind", "scope"],
                condition=Q(finished_at__isnull=True),
                name="mail_run_one_active_per_scope",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} run {self.pk} ({self.scope})"


class MailRunRecipient(models.Model):
    class State(models.TextChoices):
        pending = "pending"
        queued = "queued"
        skipped = "skipped"
        failed = "failed"

    run = models.ForeignKey(MailRun, on_delete=models.CASCADE, related_name="recipients")
    # Per-kind payload: the template context, a username, an invitation id.
    recipient = models.JSONField(default=dict)
    state = models.CharField(max_length=8, choices=State.choices, default=State.pending)
    # Emails of election runs are deleted when the election closes.
    email = models.ForeignKey(PostOfficeEmail, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        indexes = [models.Index(fields=["run", "state"], name="mail_run_recipient_state")]


class MembershipCSVImportLink(MembershipType):
    """Admin sidebar link for the one-time membership CSV importer.

    Implemented as a proxy model so it shows up under the `core` app in the
    Django admin sidebar without creating any new DB tables.
    """

    class Meta:
        proxy = True
        verbose_name = "User membership import (CSV)"
        verbose_name_plural = "User membership import (CSV)"


class OrganizationCSVImportLink(Organization):
    """Admin sidebar link for the organization CSV importer."""

    class Meta:
        proxy = True
        verbose_name = "Organization import (CSV)"
        verbose_name_plural = "Organization import (CSV)"


class OrganizationMembershipCSVImportLink(Organization):
    """Admin sidebar link for organization membership CSV import."""

    class Meta:
        proxy = True
        verbose_name = "Organization membership import (CSV)"
        verbose_name_plural = "Organization membership import (CSV)"


@receiver(post_save, sender=MembershipRequest)
def _invalidate_badge_cache_on_membership_request_change(
    sender: type[MembershipRequest],
    instance: MembershipRequest,
    **kwargs: object,
) -> None:
    """Invalidate badge count cache when membership requests change."""
    from core.membership import invalidate_membership_review_badge_cache
    
    invalidate_membership_review_badge_cache()


@receiver(post_delete, sender=MembershipRequest)
def _invalidate_badge_cache_on_membership_request_delete(
    sender: type[MembershipRequest],
    instance: MembershipRequest,
    **kwargs: object,
) -> None:
    """Invalidate badge count cache when membership requests are deleted."""
    from core.membership import invalidate_membership_review_badge_cache

    invalidate_membership_review_badge_cache()


@receiver(pre_delete, sender=Organization)
def snapshot_deleted_organization(
    sender: type[Organization],
    instance: Organization,
    **kwargs: object,
) -> None:
    """Record which org requests and logs belonged to before SET_NULL drops the FK.

    The FK is nulled in the same UPDATE because the target check constraints reject
    rows carrying both the FK and the snapshot. Collector applies SET_NULL after
    pre_delete, so it then finds nothing left to update.
    """
    for model, fk_name in (
        (MembershipRequest, "requested_organization"),
        (MembershipLog, "target_organization"),
    ):
        model.objects.filter(**{fk_name: instance}).update(
            **{fk_name: None},
            deleted_organization_id=instance.pk,
            deleted_organization_name=instance.name,
        )
