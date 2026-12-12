from typing import override

from django.apps import AppConfig
from django.template import Context
from django.utils.html import format_html


def _patch_jazzmin_side_menu_badges() -> None:
    """Append a count badge to admin menu links whose ModelAdmin defines ``menu_badge_count()``.

    Jazzmin's menu settings are static, so per-request counts are added to its rendered menu.
    """
    from django.contrib import admin
    from django.urls import reverse
    from jazzmin.templatetags import jazzmin as jazzmin_tags
    from jazzmin.utils import MenuItem

    original_get_side_menu = jazzmin_tags.get_side_menu

    def apply_badges(items: list[MenuItem], badge_admins: dict[str, admin.ModelAdmin]) -> None:
        for item in items:
            apply_badges(item.get("children") or [], badge_admins)
            model_admin = badge_admins.get(item.get("url") or "")
            if model_admin is not None and (count := model_admin.menu_badge_count()):
                item["name"] = format_html(
                    '{} <span class="badge text-bg-danger nav-badge">{}</span>', item["name"], count
                )

    def get_side_menu(context: Context, using: str = "available_apps") -> list[MenuItem]:
        menu = original_get_side_menu(context, using=using)
        badge_admins = {
            reverse(f"admin:{model._meta.app_label}_{model._meta.model_name}_changelist"): model_admin
            for model, model_admin in admin.site._registry.items()
            # Optional interface: most admins don't count anything.
            if hasattr(model_admin, "menu_badge_count")
        }
        apply_badges(menu, badge_admins)
        return menu

    jazzmin_tags.register.simple_tag(takes_context=True, name="get_side_menu")(get_side_menu)


def _patch_django_avatar_get_user() -> None:
    """Make django-avatar template tags compatible with FreeIPA-backed users.

    django-avatar's template tags call `avatar.utils.get_user()` which expects
    either a real Django AUTH_USER_MODEL instance or a string/PK descriptor.

    This project uses non-persistent FreeIPA-backed user objects for
    `request.user`, so we treat any object that looks like an authenticated
    user (has `is_authenticated` + `get_username`) as already-resolved.

    This keeps `{% avatar request.user %}` and `{% avatar_url request.user %}`
    working without forcing DB-backed users.
    """

    try:
        import avatar.templatetags.avatar_tags as avatar_tags
        import avatar.utils as avatar_utils
    except ImportError:
        return

    # Idempotent.
    if getattr(avatar_utils, "_core_get_user_patched", False):
        return

    original_get_user = avatar_utils.get_user

    def compat_get_user(userdescriptor):
        # Unwrap SimpleLazyObject when it has already been evaluated.
        # If it is still the `empty` sentinel, leave it alone and let the
        # attribute checks below trigger evaluation safely.
        try:
            from django.utils.functional import empty

            wrapped = getattr(userdescriptor, "_wrapped", None)
            if wrapped is not None and wrapped is not empty and wrapped is not userdescriptor:
                userdescriptor = wrapped
        except Exception:
            pass

        # Our FreeIPA user objects are already resolved and behave like users.
        if getattr(userdescriptor, "is_authenticated", False) and hasattr(userdescriptor, "get_username"):
            return userdescriptor

        return original_get_user(userdescriptor)

    avatar_utils.get_user = compat_get_user
    # avatar_tags imports get_user into module scope; patch that reference too.
    avatar_tags.get_user = compat_get_user
    avatar_utils._core_get_user_patched = True


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core'

    @override
    def ready(self) -> None:
        _patch_jazzmin_side_menu_badges()
        _patch_django_avatar_get_user()
        __import__("core.checks_membership")
        __import__("core.post_office_alerts")
        __import__("core.ses_signals")
        __import__("core.signal_receivers")
