import csv
import io
import logging
from typing import Any, override

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.utils import get_deleted_objects, unquote
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from python_freeipa import ClientMeta, exceptions

from core.account_deletion import account_memberships, account_permission_grants, delete_account
from core.account_security import send_email_change_notice
from core.admin._base import FreeIPAModelAdmin
from core.admin._helpers import (
    FreeIPAFormMixin,
    RenderedSetField,
    _duallistbox_widget,
    _freeipa_group_names,
    _freeipa_user_attribute_rows,
    _freeipa_user_data,
    _merge_group_choices,
    _merge_user_choices,
)
from core.agreements import missing_required_agreements_for_user_in_group
from core.csv_import_utils import sanitize_csv_cell
from core.form_validators import (
    clean_fas_discussion_url_value,
    clean_fas_irc_channels_value,
    clean_fas_mailing_list_value,
    clean_fas_url_value,
)
from core.forms_base import StyledForm
from core.forms_selfservice import FasProfileCleanMixin
from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.circuit_breaker import is_freeipa_availability_error
from core.freeipa.client import with_freeipa_service_client_retry
from core.freeipa.exceptions import FreeIPAOperationFailed
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import (
    first_attr_ci,
    get_attr_ci,
    invalidate_agreement_cache,
    invalidate_agreements_list_cache,
    invalidate_group_cache,
    invalidate_user_cache,
)
from core.ipa_user_attrs import (
    _add_change,
    _add_change_list_setattr,
    _form_label_for_attr,
    _split_lines,
    _update_user_attrs,
    _value_to_csv,
    _value_to_text,
    split_list_field,
)
from core.ipa_utils import bool_to_ipa, sync_set_membership
from core.logging_extras import exception_log_fields
from core.protected_resources import (
    freeipa_group_references,
    protected_freeipa_group_cns,
    settings_freeipa_group_cns,
)
from core.text import normalize_str
from core.user_labels import user_choices_from_users
from core.views_utils import get_username

from ..models import IPAFASAgreement, IPAGroup, IPAUser

logger = logging.getLogger(__name__)


class IPAUserBaseForm(FreeIPAFormMixin, FasProfileCleanMixin, forms.ModelForm):
    groups = RenderedSetField(
        required=False,
        widget=_duallistbox_widget(),
        help_text="Select the FreeIPA groups this user should be a member of.",
    )

    # Fedora freeipa-fas schema (attribute names are case-insensitive in LDAP)
    fasPronoun = forms.CharField(
        label="Pronouns",
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "she / her / hers, they / them / theirs", "autocomplete": "off"}),
        help_text="Comma-separated.",
    )
    fasLocale = forms.CharField(
        label="Locale",
        required=False,
        help_text="Example: en-US",
        widget=forms.TextInput(attrs={"autocomplete": "off", "placeholder": "en-US"}),
    )
    fasTimezone = forms.CharField(
        label="Timezone",
        required=False,
        help_text="IANA timezone like Europe/Madrid",
        widget=forms.TextInput(attrs={"autocomplete": "off", "placeholder": "Europe/Zurich"}),
    )
    fasWebsiteUrl = forms.CharField(
        label="Website or Blog URL",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="One per line (or comma-separated).",
    )
    fasRssUrl = forms.CharField(
        label="RSS URL",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="One per line (or comma-separated).",
    )
    fasIRCNick = forms.CharField(
        label="Chat Nicknames",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="One per line (or comma-separated).",
    )
    fasGitHubUsername = forms.CharField(
        label="GitHub Username",
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"autocomplete": "username"}),
    )
    fasGitLabUsername = forms.CharField(
        label="GitLab Username",
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"autocomplete": "username"}),
    )
    fasRHBZEmail = forms.EmailField(
        label="Red Hat Bugzilla Email",
        required=False,
        max_length=255,
    )
    fasGPGKeyId = forms.CharField(
        label="GPG Key IDs",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="One per line (or comma-separated).",
    )
    fasIsPrivate = forms.BooleanField(
        label="Hide profile details",
        required=False,
        help_text="Hide personal details from other signed-in users.",
    )

    class Meta:
        model = IPAUser
        fields = ("username", "first_name", "last_name", "email", "is_active")

    @override
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        group_names = _freeipa_group_names()
        self.fields["groups"].choices = [(name, name) for name in group_names]

        # Username is immutable in FreeIPA.
        username = self.instance.username
        if username:
            self.fields["username"].disabled = True
            for name in ("first_name", "last_name", "email", "is_active"):
                self.fields[name].show_hidden_initial = True

            # Admins edit the real record; the redacted one would blank the form and overwrite it on save.
            freeipa = FreeIPAUser.get(username, respect_privacy=False)
            if freeipa:
                data = freeipa._user_data
                self.initial.setdefault("first_name", freeipa.first_name or "")
                self.initial.setdefault("last_name", freeipa.last_name or "")
                self.initial.setdefault("email", freeipa.email or "")
                self.initial.setdefault("is_active", freeipa.is_active)
                current = sorted(freeipa.direct_groups_list)
                # If the server returns groups outside our enumerated list,
                # keep them selectable so we don't drop memberships on save.
                _merge_group_choices(self.fields["groups"], current, group_names)
                self.initial.setdefault("groups", current)

                # FAS attributes (only when editing an existing FreeIPA user).
                self.initial.setdefault("fasPronoun", _value_to_csv(get_attr_ci(data, "fasPronoun", [])))
                self.initial.setdefault("fasLocale", normalize_str(first_attr_ci(data, "fasLocale", "")))
                self.initial.setdefault("fasTimezone", normalize_str(first_attr_ci(data, "fasTimezone", "")))
                self.initial.setdefault("fasWebsiteUrl", _value_to_text(get_attr_ci(data, "fasWebsiteUrl", [])))
                self.initial.setdefault("fasRssUrl", _value_to_text(get_attr_ci(data, "fasRssUrl", [])))
                self.initial.setdefault("fasIRCNick", _value_to_text(get_attr_ci(data, "fasIRCNick", [])))
                self.initial.setdefault("fasGitHubUsername", normalize_str(first_attr_ci(data, "fasGitHubUsername", "")))
                self.initial.setdefault("fasGitLabUsername", normalize_str(first_attr_ci(data, "fasGitLabUsername", "")))
                self.initial.setdefault("fasRHBZEmail", normalize_str(first_attr_ci(data, "fasRHBZEmail", "")))
                self.initial.setdefault("fasGPGKeyId", _value_to_text(get_attr_ci(data, "fasGPGKeyId", [])))
                self.initial.setdefault("fasIsPrivate", bool(freeipa.fas_is_private))


class IPAUserAddForm(IPAUserBaseForm):
    password = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False),
        strip=False,
        help_text="Set only when creating a user.",
    )


class IPAUserChangeForm(IPAUserBaseForm):
    @override
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # FreeIPA users need these, and FreeIPAUser.save() skips blank values, so an
        # emptied field would "save" successfully without changing anything.
        for name in ("first_name", "last_name", "email"):
            self.fields[name].required = True


class IPAGroupRenameForm(StyledForm):
    new_cn = forms.CharField(
        label="New group name",
        max_length=255,
        help_text="FreeIPA stores group names in lowercase.",
        widget=forms.TextInput(attrs={"autofocus": True, "autocomplete": "off"}),
    )

    @override
    def __init__(self, *args: Any, current_cn: str, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.current_cn = current_cn

    def clean_new_cn(self) -> str:
        # Normalize like FreeIPA does so local references match the stored name.
        new_cn = self.cleaned_data["new_cn"].lower()
        if new_cn == self.current_cn.lower():
            raise ValidationError("The new name must be different from the current name.")
        # FreeIPA rejects names of existing groups, but Astra may still refer to a
        # missing group by name; taking it over would hand this group that role.
        if new_cn in settings_freeipa_group_cns():
            raise ValidationError("This name is configured in settings for another group.")
        if any(queryset.exists() for queryset, _ in freeipa_group_references(new_cn).values()):
            raise ValidationError(
                "Astra already has membership types, elections or permission grants for this name. "
                "Remove them first."
            )
        return new_cn


class IPAGroupForm(FreeIPAFormMixin, forms.ModelForm):
    members = RenderedSetField(
        required=False,
        widget=_duallistbox_widget(),
        help_text="Select the users that should be members of this group.",
    )
    sponsors = RenderedSetField(
        required=False,
        widget=_duallistbox_widget(),
        label="Team leads",
        help_text="Select the users that should be team leads (memberManager) of this group.",
    )
    member_groups = RenderedSetField(
        required=False,
        widget=_duallistbox_widget(),
        help_text="Select the groups that should be nested members of this group.",
        label="Member groups",
    )
    sponsor_groups = RenderedSetField(
        required=False,
        widget=_duallistbox_widget(),
        help_text="Select the groups that should be team leads (memberManager) of this group.",
        label="Team lead groups",
    )
    fas_url = forms.CharField(
        required=False,
        label="FAS URL",
        help_text="Fedora Account System URL for this group",
        widget=forms.URLInput(attrs={"placeholder": "https://…"}),
    )
    fas_mailing_list = forms.CharField(
        required=False,
        label="FAS Mailing List",
        help_text="Fedora Account System mailing list for this group",
        widget=forms.EmailInput(attrs={"placeholder": "group@lists.example.org"}),
    )
    fas_irc_channels = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, "data-chat-channels-editor": "1"}),
        help_text="One per line (or comma-separated).",
        label="FAS IRC Channels",
    )
    fas_discussion_url = forms.CharField(
        required=False,
        label="FAS Discussion URL",
        help_text="Fedora Account System discussion URL for this group",
        widget=forms.URLInput(attrs={"placeholder": "https://…"}),
    )

    fas_group = forms.BooleanField(
        required=False,
        label="FAS Group",
        help_text="Enable or disable the fasGroup objectClass for this group (controls FAS attribute support)",
    )

    class Meta:
        model = IPAGroup
        fields = ("cn", "description", "fas_url", "fas_mailing_list", "fas_discussion_url", "fas_group")

    @override
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        usernames, users_by_username = _freeipa_user_data()
        self.fields["members"].choices = user_choices_from_users(usernames, users_by_username=users_by_username)
        self.fields["sponsors"].choices = user_choices_from_users(usernames, users_by_username=users_by_username)

        group_names = _freeipa_group_names()
        self.fields["member_groups"].choices = [(g, g) for g in group_names]
        self.fields["sponsor_groups"].choices = [(g, g) for g in group_names]

        # Renames rewrite local references too, so they go through the dedicated rename view.
        cn = self.instance.cn
        if cn:
            self.fields["cn"].disabled = True
            freeipa = FreeIPAGroup.get(cn)
            if freeipa:
                self.initial.setdefault("description", freeipa.description or "")
                current = sorted(freeipa.members)
                # Groups can contain entries that aren't part of the standard user listing.
                _merge_user_choices(self.fields["members"], current, usernames, users_by_username)
                self.initial.setdefault("members", current)

                current_sponsors = sorted(freeipa.sponsors)
                _merge_user_choices(self.fields["sponsors"], current_sponsors, usernames, users_by_username)
                self.initial.setdefault("sponsors", current_sponsors)

                current_member_groups = sorted(freeipa.member_groups)
                _merge_group_choices(self.fields["member_groups"], current_member_groups, group_names)
                self.initial.setdefault("member_groups", current_member_groups)

                current_sponsor_groups = sorted(freeipa.sponsor_groups)
                _merge_group_choices(self.fields["sponsor_groups"], current_sponsor_groups, group_names)
                self.initial.setdefault("sponsor_groups", current_sponsor_groups)
                self.initial.setdefault("fas_url", freeipa.fas_url or "")
                self.initial.setdefault("fas_mailing_list", freeipa.fas_mailing_list or "")
                self.initial.setdefault("fas_irc_channels", "\n".join(sorted(freeipa.fas_irc_channels)))
                self.initial.setdefault("fas_discussion_url", freeipa.fas_discussion_url or "")
                self.initial.setdefault("fas_group", freeipa.fas_group)
            # `fas_group` is a creation-time property; disallow toggling on edit.
            self.fields["fas_group"].disabled = True

    def clean_fas_url(self) -> str:
        return clean_fas_url_value(self.cleaned_data.get("fas_url", ""))

    def clean_fas_discussion_url(self) -> str:
        return clean_fas_discussion_url_value(self.cleaned_data.get("fas_discussion_url", ""))

    def clean_fas_mailing_list(self) -> str:
        return clean_fas_mailing_list_value(self.cleaned_data.get("fas_mailing_list"))

    def clean_fas_irc_channels(self) -> str:
        channels = clean_fas_irc_channels_value(self.cleaned_data.get("fas_irc_channels"))
        # Admin stores as newline-joined string; keep stable ordering for diffs.
        deduped = sorted(set(channels), key=str.lower)
        return "\n".join(deduped)


class IPAFASAgreementForm(FreeIPAFormMixin, forms.ModelForm):
    groups = RenderedSetField(
        required=False,
        widget=_duallistbox_widget(),
        help_text="Select the FreeIPA groups this agreement applies to.",
    )
    users = RenderedSetField(
        required=False,
        widget=_duallistbox_widget(),
        help_text="Select the users who have consented to this agreement.",
    )
    enabled = forms.BooleanField(
        required=False,
        initial=True,
        help_text="Enable or disable this agreement.",
    )

    class Meta:
        model = IPAFASAgreement
        fields = ("cn", "description", "enabled")

    @override
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if "description" in self.fields:
            self.fields["description"].label = "Text"

        group_names = _freeipa_group_names(fas=True)
        self.fields["groups"].choices = [(name, name) for name in group_names]

        usernames, users_by_username = _freeipa_user_data()
        self.fields["users"].choices = user_choices_from_users(usernames, users_by_username=users_by_username)

        # Agreement name is immutable in FreeIPA.
        cn = self.instance.cn
        if cn:
            self.fields["cn"].disabled = True
            freeipa = FreeIPAFASAgreement.get(cn)
            if freeipa:
                self.initial.setdefault("description", freeipa.description)
                self.initial.setdefault("enabled", freeipa.enabled)

                current_groups = sorted(freeipa.groups)
                _merge_group_choices(self.fields["groups"], current_groups, group_names)
                self.initial.setdefault("groups", current_groups)

                current_users = sorted(freeipa.users)
                _merge_user_choices(self.fields["users"], current_users, usernames, users_by_username)
                self.initial.setdefault("users", current_users)


@admin.register(IPAUser)
class IPAUserAdmin(FreeIPAModelAdmin):
    form = IPAUserChangeForm
    freeipa_backend = FreeIPAUser
    # Admins see private profiles unredacted: the redacted record would blank the form and overwrite the real data on save.
    freeipa_load_options = {"respect_privacy": False}
    list_display = ("username", "displayname", "email", "is_active", "is_staff")
    ordering = ("username",)
    search_fields = ("username", "displayname", "first_name", "last_name", "email")
    # `is_staff` is derived from FreeIPA state and should remain display-only in admin.
    readonly_fields = ("displayname", "fasstatusnote", "is_staff")
    change_form_template = "admin/core/ipauser/change_form.html"
    change_list_template = "admin/core/ipauser/change_list.html"

    @override
    def delete_model(self, request, obj) -> None:
        # Same path as self-service deletion so memberships and grants never outlive the account.
        delete_account(self._object_key(obj), actor_username=get_username(request))

    @override
    def get_deleted_objects(self, objs, request):
        deleted, model_count, perms_needed, protected = super().get_deleted_objects(objs, request)
        # Keyed by the username, so Django can't find them as related objects.
        usernames = [self._object_key(obj) for obj in objs]
        for queryset in (account_memberships(usernames), account_permission_grants(usernames)):
            related, related_count, related_perms, related_protected = get_deleted_objects(
                queryset, request, self.admin_site
            )
            deleted += related
            model_count.update(related_count)
            perms_needed |= related_perms
            protected += related_protected
        return deleted, model_count, perms_needed, protected

    @override
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None) -> Any:
        extra_context = dict(extra_context or {})

        has_otp_tokens = False
        has_email = False
        freeipa_attribute_rows: list[tuple[str, str]] = []
        if object_id is not None:
            obj = self.get_object(request, object_id)
            if obj is not None:
                username = normalize_str(obj.username)
                has_email = bool(normalize_str(obj.email))
                if username:
                    freeipa = obj
                    try:
                        fetched_user = FreeIPAUser.get(username, respect_privacy=False)
                    except exceptions.NotFound:
                        pass
                    except Exception:  # noqa: BLE001  the change page renders without the FreeIPA extras
                        logger.debug("Admin FreeIPA user lookup failed username=%s", username, exc_info=True)
                    else:
                        if fetched_user is not None:
                            freeipa = fetched_user
                    if freeipa is not None:
                        freeipa_attribute_rows = _freeipa_user_attribute_rows(freeipa)
                    try:
                        has_otp_tokens = bool(FreeIPAUser.otp_tokens(username))
                    except Exception:  # noqa: BLE001  the change page renders without the OTP flag
                        logger.debug("Admin OTP token lookup failed username=%s", username, exc_info=True)
                        has_otp_tokens = False

        extra_context["has_otp_tokens"] = has_otp_tokens
        extra_context["has_email"] = has_email
        extra_context["freeipa_attribute_rows"] = freeipa_attribute_rows
        return super().changeform_view(request, object_id, form_url, extra_context)

    @override
    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "<path:object_id>/send-password-reset/",
                self.admin_site.admin_view(self.send_password_reset_email_view),
                name=f"{self.opts.app_label}_{self.opts.model_name}_send_password_reset",
            ),
            path(
                "<path:object_id>/disable-otp-tokens/",
                self.admin_site.admin_view(self.disable_otp_tokens_view),
                name=f"{self.opts.app_label}_{self.opts.model_name}_disable_otp_tokens",
            ),
        ]
        return custom + urls

    def send_password_reset_email_view(self, request, object_id: str):
        obj = self.get_object(request, object_id)
        if obj is None:
            raise PermissionDenied
        if not self.has_change_permission(request, obj=obj):
            raise PermissionDenied

        email = normalize_str(obj.email)
        username = normalize_str(obj.username)

        if request.method != "POST" or not request.POST.get("post"):
            return HttpResponseRedirect(reverse("admin:core_ipauser_change", args=[object_id]))

        if not email:
            self.message_user(
                request,
                "User has no email address; cannot send password reset.",
                level=messages.ERROR,
            )
            return HttpResponseRedirect(reverse("admin:core_ipauser_change", args=[object_id]))

        from core.password_reset import send_password_reset_email

        try:
            freeipa = FreeIPAUser.get(username)
            last_password_change = normalize_str(freeipa.last_password_change) if freeipa else ""
            send_password_reset_email(
                username=username,
                email=email,
                last_password_change=last_password_change,
            )
        except Exception as e:
            logger.exception(
                "Admin password reset email send failed username=%s",
                username,
                extra=exception_log_fields(e),
            )
            self.message_user(request, f"Failed to send password reset email: {e}", level=messages.ERROR)
        else:
            self.message_user(request, "Password reset email queued.", level=messages.SUCCESS)

        return HttpResponseRedirect(reverse("admin:core_ipauser_change", args=[object_id]))

    def disable_otp_tokens_view(self, request, object_id: str):
        obj = self.get_object(request, object_id)
        if obj is None:
            raise PermissionDenied
        if not self.has_change_permission(request, obj=obj):
            raise PermissionDenied

        username = normalize_str(obj.username)
        if not username:
            raise PermissionDenied

        def _token_id(token: object) -> str:
            if not isinstance(token, dict):
                return ""
            token_id = token.get("ipatokenuniqueid")
            if isinstance(token_id, list):
                return normalize_str(token_id[0]) if token_id else ""
            return normalize_str(token_id)

        if request.method != "POST" or not request.POST.get("post"):
            return HttpResponseRedirect(reverse("admin:core_ipauser_change", args=[object_id]))

        # The retry wrapper logs FreeIPA failures; here they only become admin messages.
        try:
            tokens = [token_id for token in FreeIPAUser.otp_tokens(username) if (token_id := _token_id(token))]
        except Exception as e:  # noqa: BLE001  reported to the admin as a message
            self.message_user(request, f"Failed to look up OTP tokens: {e}", level=messages.ERROR)
            return HttpResponseRedirect(reverse("admin:core_ipauser_change", args=[object_id]))

        if not tokens:
            self.message_user(request, f"No OTP tokens found for {username}.", level=messages.INFO)
            return HttpResponseRedirect(reverse("admin:core_ipauser_change", args=[object_id]))

        def _disable_all(client: ClientMeta) -> None:
            for token_id in tokens:
                client.otptoken_mod(a_ipatokenuniqueid=token_id, o_ipatokendisabled=True)

        try:
            with_freeipa_service_client_retry(FreeIPAUser.get_client, _disable_all)
        except Exception as e:  # noqa: BLE001  reported to the admin as a message
            self.message_user(request, f"Failed to disable OTP tokens: {e}", level=messages.ERROR)
        else:
            self.message_user(
                request,
                f"Disabled {len(tokens)} OTP token(s) for {username}.",
                level=messages.SUCCESS,
            )

        return HttpResponseRedirect(reverse("admin:core_ipauser_change", args=[object_id]))

    @override
    def get_form(self, request, obj=None, change=False, **kwargs):
        defaults: dict[str, Any] = {"form": IPAUserChangeForm if obj else IPAUserAddForm}
        defaults.update(kwargs)
        return super().get_form(request, obj=obj, change=change, **defaults)

    @override
    def save_model(self, request, obj, form, change):
        username = form.cleaned_data.get("username") or obj.username
        if not username:
            return

        desired_groups = set(form.cleaned_data.get("groups") or [])
        password = form.cleaned_data.get("password")

        if not change:
            freeipa = FreeIPAUser.create(
                username,
                first_name=form.cleaned_data.get("first_name") or "",
                last_name=form.cleaned_data.get("last_name") or "",
                email=form.cleaned_data.get("email") or "",
                password=password or None,
            )
        else:
            # Cached data may predate changes made outside Astra.
            invalidate_user_cache(username)
            freeipa = FreeIPAUser.get(username, respect_privacy=False)
            if not freeipa:
                return
            old_email = freeipa.email
            # Only fields the admin edited: the rest keep their live values (an account
            # disabled meanwhile must not be re-enabled by a stale form).
            for attr in ("first_name", "last_name", "email", "is_active"):
                if form.changed_since_render(attr):
                    setattr(freeipa, attr, form.cleaned_data[attr])
            freeipa.save()
            # An admin can take over an account by swapping its address, so the owner must hear of it.
            if old_email and old_email.lower() != freeipa.email.lower():
                send_email_change_notice(username=username, attr="mail", old=old_email, new=freeipa.email)

        # Persist FAS attributes via user_mod setattr/addattr/delattr.
        try:
            current = FreeIPAUser.get(username, respect_privacy=False)
        except Exception:  # noqa: BLE001  FreeIPAUser.get logged it; fall back to the object being saved
            current = freeipa

        if current is not None:
            data = current._user_data
            addattrs: list[str] = []
            setattrs: list[str] = []
            delattrs: list[str] = []

            _add_change_list_setattr(
                addattrs=addattrs,
                setattrs=setattrs,
                delattrs=delattrs,
                attr="fasPronoun",
                current_values=get_attr_ci(data, "fasPronoun", []),
                new_values=split_list_field(form.cleaned_data.get("fasPronoun") or ""),
            )
            _add_change(
                setattrs=setattrs,
                delattrs=delattrs,
                attr="fasLocale",
                current_value=first_attr_ci(data, "fasLocale", ""),
                new_value=form.cleaned_data.get("fasLocale") or "",
            )
            _add_change(
                setattrs=setattrs,
                delattrs=delattrs,
                attr="fasTimezone",
                current_value=first_attr_ci(data, "fasTimezone", ""),
                new_value=form.cleaned_data.get("fasTimezone") or "",
            )
            _add_change_list_setattr(
                addattrs=addattrs,
                setattrs=setattrs,
                delattrs=delattrs,
                attr="fasWebsiteUrl",
                current_values=get_attr_ci(data, "fasWebsiteUrl", []),
                new_values=split_list_field(form.cleaned_data.get("fasWebsiteUrl") or ""),
            )
            _add_change_list_setattr(
                addattrs=addattrs,
                setattrs=setattrs,
                delattrs=delattrs,
                attr="fasRssUrl",
                current_values=get_attr_ci(data, "fasRssUrl", []),
                new_values=split_list_field(form.cleaned_data.get("fasRssUrl") or ""),
            )
            _add_change_list_setattr(
                addattrs=addattrs,
                setattrs=setattrs,
                delattrs=delattrs,
                attr="fasIRCNick",
                current_values=get_attr_ci(data, "fasIRCNick", []),
                new_values=split_list_field(form.cleaned_data.get("fasIRCNick") or ""),
            )
            _add_change(
                setattrs=setattrs,
                delattrs=delattrs,
                attr="fasGitHubUsername",
                current_value=first_attr_ci(data, "fasGitHubUsername", ""),
                new_value=form.cleaned_data.get("fasGitHubUsername") or "",
            )
            _add_change(
                setattrs=setattrs,
                delattrs=delattrs,
                attr="fasGitLabUsername",
                current_value=first_attr_ci(data, "fasGitLabUsername", ""),
                new_value=form.cleaned_data.get("fasGitLabUsername") or "",
            )
            _add_change(
                setattrs=setattrs,
                delattrs=delattrs,
                attr="fasRHBZEmail",
                current_value=first_attr_ci(data, "fasRHBZEmail", ""),
                new_value=form.cleaned_data.get("fasRHBZEmail") or "",
            )
            _add_change_list_setattr(
                addattrs=addattrs,
                setattrs=setattrs,
                delattrs=delattrs,
                attr="fasGPGKeyId",
                current_values=get_attr_ci(data, "fasGPGKeyId", []),
                new_values=split_list_field(form.cleaned_data.get("fasGPGKeyId") or ""),
            )

            new_private = bool(form.cleaned_data.get("fasIsPrivate"))
            if bool(current.fas_is_private) != new_private:
                setattrs.append(f"fasIsPrivate={bool_to_ipa(new_private)}")

            if addattrs or setattrs or delattrs:
                skipped, applied = _update_user_attrs(
                    username,
                    addattrs=addattrs,
                    setattrs=setattrs,
                    delattrs=delattrs,
                )
                if skipped:
                    for attr in skipped:
                        label = _form_label_for_attr(form, attr)
                        self.message_user(
                            request,
                            f"Saved, but '{label or attr}' is not editable on this FreeIPA server.",
                            level=messages.WARNING,
                        )
                if applied:
                    self.message_user(request, "FAS attributes updated in FreeIPA.", level=messages.SUCCESS)

        def _check_agreements(g: str) -> None:
            missing = missing_required_agreements_for_user_in_group(username, g)
            if missing:
                raise FreeIPAOperationFailed(
                    f"Cannot add user '{username}' to group '{g}' until they have signed: {', '.join(missing)}"
                )

        sync_set_membership(
            desired_groups,
            set(freeipa.direct_groups_list),
            freeipa.add_to_group,
            freeipa.remove_from_group,
            pre_add_check=_check_agreements,
            rendered=form.rendered_initial("groups"),
        )

@admin.register(IPAGroup)
class IPAGroupAdmin(FreeIPAModelAdmin):
    form = IPAGroupForm
    freeipa_backend = FreeIPAGroup
    list_display = ("cn", "description", "fas_group", "fas_url", "fas_mailing_list")
    ordering = ("cn",)
    search_fields = ("cn", "description")
    change_form_template = "admin/core/ipagroup/change_form.html"

    @override
    def changeform_view(self, request: HttpRequest, object_id: str | None = None, form_url: str = "", extra_context: dict[str, object] | None = None):
        extra = extra_context or {}
        extra["chat_networks"] = settings.CHAT_NETWORKS
        if object_id:
            extra["rename_blocked_reason"] = self._rename_blocked_reason(unquote(object_id))
        return super().changeform_view(request, object_id=object_id, form_url=form_url, extra_context=extra)

    @staticmethod
    def _rename_blocked_reason(cn: str) -> str:
        if cn.lower() not in settings_freeipa_group_cns():
            return ""
        return (
            f"Group {cn!r} is configured in settings and cannot be renamed here. "
            "Rename it in FreeIPA and update the setting at the same time."
        )

    @override
    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "<path:object_id>/download-emails/",
                self.admin_site.admin_view(self.download_emails_view),
                name=f"{self.opts.app_label}_{self.opts.model_name}_download_emails",
            ),
            path(
                "<path:object_id>/rename/",
                self.admin_site.admin_view(self.rename_view),
                name=f"{self.opts.app_label}_{self.opts.model_name}_rename",
            ),
        ]
        return custom + urls

    def rename_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        obj = self.get_object(request, object_id)
        if obj is None:
            raise Http404
        if not self.has_change_permission(request, obj=obj):
            raise PermissionDenied

        group = FreeIPAGroup.get(obj.cn)
        if group is None:
            raise Http404

        old_cn = group.cn
        references = freeipa_group_references(old_cn)
        form = IPAGroupRenameForm(request.POST or None, current_cn=old_cn)
        # The change form disables the rename button for these; this guards direct requests.
        blocked_reason = self._rename_blocked_reason(old_cn)
        if not blocked_reason and request.method == "POST" and form.is_valid():
            new_cn = form.cleaned_data["new_cn"]
            try:
                # Rewrite local references before calling FreeIPA so a rejected
                # rename rolls them back.
                with transaction.atomic():
                    for queryset, field in references.values():
                        queryset.update(**{field: new_cn})
                    group.rename(new_cn)
            except Exception as e:
                logger.exception(
                    "Group rename failed old_cn=%s new_cn=%s",
                    old_cn,
                    new_cn,
                    extra=exception_log_fields(e),
                )
                form.add_error(None, self._revert_failed_rename(group, old_cn=old_cn, new_cn=new_cn, error=e))
            else:
                obj.cn = new_cn
                self.log_change(request, obj, f"Renamed group from {old_cn!r} to {new_cn!r}.")
                self.message_user(request, f"Group {old_cn!r} renamed to {new_cn!r}.", level=messages.SUCCESS)
                return HttpResponseRedirect(reverse("admin:core_ipagroup_change", args=[new_cn]))

        request.current_app = self.admin_site.name
        return TemplateResponse(
            request,
            "admin/core/ipagroup/rename.html",
            {
                **self.admin_site.each_context(request),
                "title": f"Rename group {old_cn}",
                "opts": self.opts,
                "original": obj,
                "form": form,
                "blocked_reason": blocked_reason,
                "reference_counts": {kind: queryset.count() for kind, (queryset, _) in references.items()},
            },
        )

    @staticmethod
    def _revert_failed_rename(group: FreeIPAGroup, *, old_cn: str, new_cn: str, error: Exception) -> str:
        """Undo the FreeIPA side of a failed rename and return the message to show.

        Local references always roll back with the transaction. If the failure
        came after FreeIPA accepted the rename (cache writes, the commit), FreeIPA
        has to be renamed back to match them.
        """
        if group.cn != new_cn:
            if is_freeipa_availability_error(error):
                # The request may have reached FreeIPA before the connection failed.
                return (
                    f"FreeIPA did not respond, so the group may or may not have been renamed. "
                    f"Astra still refers to {old_cn!r}. Check FreeIPA for {new_cn!r}; if it exists, "
                    f"rename it back there before retrying. Error: {error}"
                )
            return str(error)
        try:
            group.rename(old_cn)
        except Exception as revert_error:
            logger.exception(
                "Reverting group rename failed old_cn=%s new_cn=%s",
                old_cn,
                new_cn,
                extra=exception_log_fields(revert_error),
            )
        # rename() switches cn as soon as FreeIPA accepts it, even if cache cleanup fails.
        if group.cn == old_cn:
            return f"Rename failed and was reverted in FreeIPA: {error}"
        logger.critical(
            "Group rename left FreeIPA and Astra out of sync: FreeIPA has %r, Astra references %r",
            new_cn,
            old_cn,
        )
        return (
            f"Rename failed and could not be reverted. FreeIPA now calls the group {new_cn!r} "
            f"but Astra still refers to {old_cn!r}. Rename it back in FreeIPA manually. Error: {error}"
        )

    def download_emails_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        obj = self.get_object(request, object_id)
        if obj is None:
            raise Http404
        if not self.has_change_permission(request, obj=obj):
            raise PermissionDenied

        group_cn = normalize_str(obj.pk)
        if not group_cn:
            raise Http404

        group = FreeIPAGroup.get(group_cn)
        if group is None:
            raise Http404

        usernames: set[str] = set()
        try:
            usernames |= set(group.member_usernames_recursive())
        except Exception as e:
            logger.exception(
                "Failed to expand member usernames group=%s",
                group_cn,
                extra=exception_log_fields(e),
            )
            usernames |= set(group.members)

        usernames |= set(group.sponsors)

        for sponsor_group_cn in group.sponsor_groups:
            sponsor_group = FreeIPAGroup.get(sponsor_group_cn)
            if sponsor_group is None:
                continue
            try:
                usernames |= set(sponsor_group.member_usernames_recursive())
            except Exception as e:
                logger.exception(
                    "Failed to expand sponsor group member usernames group=%s sponsor_group=%s",
                    group_cn,
                    sponsor_group_cn,
                    extra=exception_log_fields(e),
                )
                usernames |= set(sponsor_group.members)

        # This export is an admin-only operation. Admins must be able to export
        # contact data for operational reasons, even when a user opted into a
        # private profile.
        emails: set[str] = set()
        for username in sorted(usernames, key=str.lower):
            user = FreeIPAUser.get(username, respect_privacy=False)
            if user is None:
                continue
            email = normalize_str(user.email).lower()
            if email:
                emails.add(email)

        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(["email"])
        for email in sorted(emails):
            # Addresses may legally start with a character spreadsheets read as a formula.
            writer.writerow([sanitize_csv_cell(email)])

        resp = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{group_cn}_emails.csv"'
        return resp

    @staticmethod
    def _sync_fas_group_attributes(
        freeipa: FreeIPAGroup,
        *,
        description: str = "",
        fas_url: str = "",
        fas_mailing_list: str = "",
        fas_irc_channels: set[str] | None = None,
        fas_discussion_url: str = "",
        sync_description: bool = False,
    ) -> None:
        """Dirty-check and persist FAS attributes (+ optionally description) on a FreeIPA group."""
        changed = False
        if sync_description and freeipa.description != description:
            freeipa.description = description
            changed = True
        if freeipa.fas_group:
            irc_list = sorted(fas_irc_channels) if fas_irc_channels else []
            if (freeipa.fas_url or "") != (fas_url or ""):
                freeipa.fas_url = fas_url or None
                changed = True
            if (freeipa.fas_mailing_list or "") != (fas_mailing_list or ""):
                freeipa.fas_mailing_list = fas_mailing_list or None
                changed = True
            if sorted(freeipa.fas_irc_channels or []) != irc_list:
                freeipa.fas_irc_channels = irc_list
                changed = True
            if (freeipa.fas_discussion_url or "") != (fas_discussion_url or ""):
                freeipa.fas_discussion_url = fas_discussion_url or None
                changed = True
        if changed:
            freeipa.save()

    @override
    def save_model(self, request, obj, form, change):
        cn = form.cleaned_data.get("cn") or obj.cn
        if not cn:
            return

        desired_members = set(form.cleaned_data.get("members") or [])
        desired_sponsors = set(form.cleaned_data.get("sponsors") or [])
        desired_member_groups = set(form.cleaned_data.get("member_groups") or [])
        desired_sponsor_groups = set(form.cleaned_data.get("sponsor_groups") or [])
        description = form.cleaned_data.get("description") or ""
        fas_url = form.cleaned_data.get("fas_url") or ""
        fas_mailing_list = form.cleaned_data.get("fas_mailing_list") or ""
        fas_irc_channels = set(_split_lines(form.cleaned_data.get("fas_irc_channels", "")))
        fas_discussion_url = form.cleaned_data.get("fas_discussion_url") or ""
        fas_group = form.cleaned_data.get("fas_group", False)

        if not change:
            freeipa = FreeIPAGroup.create(cn, description=description or None, fas_group=fas_group)
            # Enforce creation-time setting: if caller asked for a FAS-enabled
            # group but the FreeIPA server did not expose it immediately, fail
            # because toggling via group_mod is unsupported on some deployments.
            if fas_group:
                # Re-fetch authoritative state and verify.
                freeipa = FreeIPAGroup.get(cn)
                current_fas = bool(freeipa.fas_group)
                if not current_fas:
                    raise RuntimeError(
                        "FreeIPA server did not create a fasGroup at creation time; toggling is not supported"
                    )
            if freeipa is not None:
                self._sync_fas_group_attributes(
                    freeipa,
                    fas_url=fas_url,
                    fas_mailing_list=fas_mailing_list,
                    fas_irc_channels=fas_irc_channels,
                    fas_discussion_url=fas_discussion_url,
                )
        else:
            # Cached data may predate changes made outside Astra.
            invalidate_group_cache(cn)
            freeipa = FreeIPAGroup.get(cn)
            if not freeipa:
                return
            self._sync_fas_group_attributes(
                freeipa,
                description=description,
                fas_url=fas_url,
                fas_mailing_list=fas_mailing_list,
                fas_irc_channels=fas_irc_channels,
                fas_discussion_url=fas_discussion_url,
                sync_description=True,
            )

        # `fas_group` is a creation-time-only property. Do not attempt to
        # toggle it for existing groups via `group_mod` as many FreeIPA
        # deployments do not support that reliably. If an edit attempted to
        # change this value, ignore it and log at INFO level for visibility.
        if change and fas_group != freeipa.fas_group:
            logger.info(
                "Ignoring fas_group toggle for existing group %s: current=%s requested=%s",
                cn,
                freeipa.fas_group,
                fas_group,
            )

        def _check_group_agreements(u: str) -> None:
            missing = missing_required_agreements_for_user_in_group(u, cn)
            if missing:
                raise FreeIPAOperationFailed(
                    f"Cannot add user '{u}' to group '{cn}' until they have signed: {', '.join(missing)}"
                )

        sync_set_membership(
            desired_members, set(freeipa.members),
            freeipa.add_member, freeipa.remove_member,
            pre_add_check=_check_group_agreements,
            rendered=form.rendered_initial("members"),
        )
        sync_set_membership(
            desired_sponsors, set(freeipa.sponsors),
            freeipa.add_sponsor, freeipa.remove_sponsor,
            rendered=form.rendered_initial("sponsors"),
        )
        sync_set_membership(
            desired_sponsor_groups, set(freeipa.sponsor_groups),
            freeipa.add_sponsor_group, freeipa.remove_sponsor_group,
            rendered=form.rendered_initial("sponsor_groups"),
        )
        sync_set_membership(
            desired_member_groups, set(freeipa.member_groups),
            freeipa.add_member_group, freeipa.remove_member_group,
            rendered=form.rendered_initial("member_groups"),
        )

    @override
    def delete_model(self, request, obj) -> None:
        if obj.cn in protected_freeipa_group_cns():
            raise FreeIPAOperationFailed(f"Group {obj.cn!r} is protected and cannot be deleted")
        return super().delete_model(request, obj)

@admin.register(IPAFASAgreement)
class IPAFASAgreementAdmin(FreeIPAModelAdmin):
    form = IPAFASAgreementForm
    freeipa_backend = FreeIPAFASAgreement
    list_display = ("cn", "enabled")
    ordering = ("cn",)
    search_fields = ("cn", "description")

    @override
    def save_model(self, request, obj, form, change):
        try:
            cn: str = form.cleaned_data.get("cn") or obj.cn
            description: str = normalize_str(form.cleaned_data.get("description"))
            enabled: bool = form.cleaned_data.get("enabled", False)
            selected_groups = set(form.cleaned_data.get("groups") or [])
            selected_users = set(form.cleaned_data.get("users") or [])

            # Treat disabled agreements as non-applicable for group membership.
            # The FreeIPA plugin may still enforce agreements linked to groups,
            # so we remove group links when the agreement is disabled.
            if not enabled:
                selected_groups = set()

            if not change:
                freeipa = FreeIPAFASAgreement.create(cn, description=description or None)
            else:
                # Cached data may predate changes made outside Astra.
                invalidate_agreement_cache(cn)
                freeipa = FreeIPAFASAgreement.get(cn)
                if freeipa is None:
                    raise FreeIPAOperationFailed(f"Agreement not found after edit: {cn}")
                if freeipa.description != description:
                    freeipa.set_description(description or None)

            # A disabled agreement unlinks every group, so its stale baseline must not shield any.
            sync_set_membership(
                selected_groups, set(freeipa.groups),
                freeipa.add_group, freeipa.remove_group,
                rendered=form.rendered_initial("groups") if enabled else None,
            )
            sync_set_membership(
                selected_users, set(freeipa.users),
                freeipa.add_user, freeipa.remove_user,
                rendered=form.rendered_initial("users"),
            )

            if freeipa.enabled != enabled:
                freeipa.set_enabled(enabled)

            invalidate_agreement_cache(cn)
            invalidate_agreements_list_cache()
        except FreeIPAOperationFailed:
            raise
        except Exception as e:
            logger.exception(
                "Failed to save FAS agreement cn=%s",
                obj.cn or form.cleaned_data.get("cn"),
                extra=exception_log_fields(e),
            )
            raise FreeIPAOperationFailed(str(e)) from e
