from avatar.models import Avatar
from django.contrib import admin
from django.contrib.auth.models import Group as DjangoGroup
from django.contrib.auth.models import User as DjangoUser
from django.http import HttpResponseRedirect
from django.urls import path, reverse

from core.views_utils import settings_url

# Importing a submodule registers its ModelAdmins. The order is the registration order, which fixes
# the order of the admin URL patterns, so isort must not sort it.
# isort: off
from core.admin import third_party  # noqa: F401
from core.admin import freeipa  # noqa: F401
from core.admin import memberships  # noqa: F401
from core.admin import elections  # noqa: F401
from core.admin import audit  # noqa: F401
from core.admin import account_deletion  # noqa: F401
from core.admin import mattermost  # noqa: F401
from core.admin import csv_import  # noqa: F401
from core.admin import organizations  # noqa: F401
from core.admin import permission_grants  # noqa: F401
from core.admin import email_rules  # noqa: F401
# isort: on

# Replace DB-backed auth models in admin with FreeIPA-backed listings. Their apps come before core
# in INSTALLED_APPS, so both are registered by now.
admin.site.unregister(DjangoUser)
admin.site.unregister(DjangoGroup)

# django-avatar registers an Avatar admin that depends on Django's User admin
# being registered (it uses autocomplete_fields=['user']). This project
# intentionally unregisters the DB-backed User/Group admin in favor of FreeIPA
# listings, so we also remove the django-avatar admin integration.
admin.site.unregister(Avatar)


# Keep the traditional admin URLs working.
if not getattr(admin.site, "_freeipa_aliases_patched", False):
    _orig_get_urls = admin.site.get_urls

    def _get_urls_with_freeipa_aliases():
        def redirect_to_ipa_users(request):
            return HttpResponseRedirect(reverse("admin:core_ipauser_changelist"))

        def redirect_to_ipa_groups(request):
            return HttpResponseRedirect(reverse("admin:core_ipagroup_changelist"))

        # Django's own form, which the account menu links to, can't change a FreeIPA password.
        def redirect_to_security_settings(request):
            return HttpResponseRedirect(settings_url(tab="security"))

        custom = [
            path("auth/user/", admin.site.admin_view(redirect_to_ipa_users)),
            path("auth/group/", admin.site.admin_view(redirect_to_ipa_groups)),
            path("password_change/", admin.site.admin_view(redirect_to_security_settings)),
        ]
        return custom + _orig_get_urls()

    admin.site.get_urls = _get_urls_with_freeipa_aliases
    admin.site._freeipa_aliases_patched = True
