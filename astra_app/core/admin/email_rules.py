from django.contrib import admin

from core.admin._base import ReadOnlyModelAdmin

from ..models import DisposableEmailDomain, EmailAddressRule


@admin.register(EmailAddressRule)
class EmailAddressRuleAdmin(admin.ModelAdmin):
    list_display = ("value", "action", "note", "created_at")
    list_filter = ("action",)
    search_fields = ("value", "note")
    fields = ("value", "action", "note", "created_at")
    readonly_fields = ("created_at",)


@admin.register(DisposableEmailDomain)
class DisposableEmailDomainAdmin(ReadOnlyModelAdmin):
    """Lets admins check whether a domain is on the downloaded list; exceptions go in EmailAddressRule."""

    list_display = ("domain",)
    search_fields = ("domain",)
