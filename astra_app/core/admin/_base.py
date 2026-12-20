import logging
from collections.abc import Callable
from typing import Any, ClassVar, override

from django.contrib import admin, messages
from django.contrib.admin import helpers
from django.contrib.admin.utils import model_ngettext
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.exceptions import FreeIPAOperationFailed
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.logging_extras import exception_log_fields

from ..listbacked_queryset import _ListBackedQuerySet

logger = logging.getLogger(__name__)


class FreeIPAModelAdmin(admin.ModelAdmin):
    """Common admin UX for FreeIPA-backed (unmanaged) models.

    Django's default admin flows assume DB-backed objects and a bulk delete
    action that can reliably report success. FreeIPA operations can fail per
    object (permissions, server-side constraints), so we provide:

    - Consistent error surfacing for change forms and deletes.
    - A custom bulk delete action that reports per-object failures.
    """

    # Keep a dedicated name for our implementation, but we map it to the
    # standard 'delete_selected' action key in get_actions() so users get the
    # usual Django confirmation flow and wording.
    actions = ("delete_selected_freeipa_objects",)

    # The FreeIPA class backing `model` (whose `from_freeipa()` converts its objects).
    freeipa_backend: type[FreeIPAUser] | type[FreeIPAGroup] | type[FreeIPAFASAgreement]
    # Keyword options for every `freeipa_backend.all()` / `.get()` the admin makes.
    freeipa_load_options: ClassVar[dict[str, bool]] = {}

    class Media:
        js = (
            "core/js/admin_duallistbox_init.js",
        )

    @override
    def get_queryset(self, request) -> Any:
        return _ListBackedQuerySet(self.model, [self.model.from_freeipa(obj) for obj in self.freeipa_backend.all(**self.freeipa_load_options)])

    @override
    def get_object(self, request, object_id, from_field=None) -> Any:
        # Prefer the list-backed queryset (Django's normal admin semantics), but
        # fall back to a direct lookup for objects the listing does not include.
        obj = super().get_object(request, object_id, from_field=from_field)
        if obj is not None:
            return obj

        freeipa_obj = self.freeipa_backend.get(object_id, **self.freeipa_load_options)
        if not freeipa_obj:
            return None
        return self.model.from_freeipa(freeipa_obj)

    @override
    def get_search_results(self, request, queryset, search_term) -> tuple[Any, bool]:
        # Django's implementation builds ORM Q objects; filter the list in memory instead.
        if not search_term or not self.search_fields:
            return queryset, False

        term = search_term.lower()

        def matches(obj: Any) -> bool:
            for raw_field in self.search_fields:
                if not raw_field:
                    continue

                lookup = raw_field[0]
                if lookup in {"^", "=", "@"}:
                    field = raw_field[1:]
                else:
                    lookup = ""
                    field = raw_field

                try:
                    value = getattr(obj, field, "")
                except Exception:  # noqa: BLE001, S112  a computed field that raises just does not match
                    continue
                if value is None:
                    continue

                text = str(value).lower()
                if lookup == "=":
                    if text == term:
                        return True
                elif lookup == "^":
                    if text.startswith(term):
                        return True
                else:
                    # Default to case-insensitive substring match.
                    if term in text:
                        return True
            return False

        return _ListBackedQuerySet(self.model, [o for o in queryset if matches(o)]), False

    @override
    def delete_model(self, request, obj) -> None:
        freeipa_obj = self.freeipa_backend.get(self._object_key(obj), **self.freeipa_load_options)
        if freeipa_obj:
            freeipa_obj.delete()

    @override
    def delete_queryset(self, request, queryset) -> None:
        for obj in list(queryset):
            self.delete_model(request, obj)

    @property
    def _changelist_url(self) -> str:
        return reverse(f"admin:{self.opts.app_label}_{self.opts.model_name}_changelist")

    def _view_or_error_redirect(
        self,
        request: HttpRequest,
        view: Callable[[], HttpResponse],
        *,
        view_name: str,
        object_id: str | None,
        error_url: str,
    ) -> HttpResponse:
        """Run an admin view, turning FreeIPA failures into an error message + redirect."""
        try:
            return view()
        except FreeIPAOperationFailed as e:
            self.message_user(request, str(e), level=messages.ERROR)
        except Exception as e:
            logger.exception(
                "Unhandled exception in admin %s model=%s object_id=%s",
                view_name,
                self.model.__name__,
                object_id,
                extra=exception_log_fields(e),
            )
            self.message_user(request, str(e), level=messages.ERROR)
        return HttpResponseRedirect(error_url)

    @override
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None) -> Any:
        return self._view_or_error_redirect(
            request,
            lambda: super(FreeIPAModelAdmin, self).changeform_view(request, object_id, form_url, extra_context),
            view_name="changeform_view",
            object_id=object_id,
            # A failed GET sent back to itself would loop; only a failed save returns to the form.
            error_url=request.path if request.method == "POST" else self._changelist_url,
        )

    @override
    def delete_view(self, request, object_id, extra_context=None) -> Any:
        return self._view_or_error_redirect(
            request,
            lambda: super(FreeIPAModelAdmin, self).delete_view(request, object_id, extra_context),
            view_name="delete_view",
            object_id=object_id,
            error_url=self._changelist_url,
        )

    @override
    def get_actions(self, request):
        actions = super().get_actions(request)
        # Replace Django's built-in bulk delete action with our FreeIPA-aware
        # implementation, but keep the standard action key so Django renders the
        # usual confirmation page and UI label.
        actions.pop("delete_selected", None)

        # Move our action (generated by super().get_actions) to the standard
        # key. The action tuple contains the unbound method which Django can
        # call as func(modeladmin, request, queryset).
        freeipa_action = actions.pop("delete_selected_freeipa_objects", None)
        func = freeipa_action[0] if freeipa_action else type(self).delete_selected_freeipa_objects

        description = _("Delete selected %(verbose_name_plural)s") % {
            "verbose_name_plural": self.model._meta.verbose_name_plural,
        }
        actions["delete_selected"] = (func, "delete_selected", description)
        return actions

    def _object_key(self, obj) -> str:
        # The FreeIPA-backed models use the FreeIPA name (username/cn) as primary key.
        return str(obj.pk)

    def delete_selected_freeipa_objects(self, request, queryset):
        """Delete action with Django's confirmation flow + per-object failures.

        Mirrors Django's built-in delete action UX (confirmation page), but when
        confirmed it deletes objects one-by-one so we can surface partial failures
        instead of reporting a misleading blanket success.
        """

        opts = self.model._meta
        app_label = opts.app_label

        (
            deletable_objects,
            model_count,
            perms_needed,
            protected,
        ) = self.get_deleted_objects(queryset, request)

        if request.POST.get("post") and not protected:
            if perms_needed:
                raise PermissionDenied

            deleted_keys: list[str] = []
            deleted_objects: list[object] = []
            failed: dict[str, str] = {}

            for obj in list(queryset):
                key = self._object_key(obj)
                try:
                    self.delete_model(request, obj)
                    deleted_keys.append(key)
                    deleted_objects.append(obj)
                except Exception as e:
                    failed[key] = str(e)
                    logger.exception(
                        "Failed to delete FreeIPA-backed object model=%s key=%s",
                        self.model.__name__,
                        key,
                        extra=exception_log_fields(e),
                    )

            # Django's log_deletions() is batch-oriented and is the supported API
            # in this Django version (there is no per-object log_deletion).
            # This should not convert successful deletes into failures.
            if deleted_objects:
                try:
                    # ContentType caches can survive across test DB setup and
                    # unmanaged models (especially with custom app_label) may
                    # not have ContentType rows until first use.
                    ContentType.objects.clear_cache()
                    ContentType.objects.get_for_model(self.model, for_concrete_model=False)
                    self.log_deletions(request, _ListBackedQuerySet(self.model, deleted_objects))
                except Exception as e:
                    logger.exception(
                        "Failed to write admin deletion LogEntry rows model=%s count=%s",
                        self.model.__name__,
                        len(deleted_objects),
                        extra=exception_log_fields(e),
                    )

            if deleted_keys:
                n = len(deleted_keys)
                self.message_user(
                    request,
                    _("Successfully deleted %(count)d %(items)s.")
                    % {"count": n, "items": model_ngettext(self.opts, n)},
                    messages.SUCCESS,
                )

            if failed:
                details = "; ".join(f"{k}: {v}" for k, v in sorted(failed.items()))
                self.message_user(
                    request,
                    f"Failed to delete {len(failed)} object(s): {details}",
                    messages.ERROR,
                )

            # Return None to display the change list page again.
            return None

        objects_name = model_ngettext(queryset)
        if perms_needed or protected:
            title = _("Cannot delete %(name)s") % {"name": objects_name}
        else:
            title = _("Delete multiple objects")

        context = {
            **self.admin_site.each_context(request),
            "title": title,
            "subtitle": None,
            "objects_name": str(objects_name),
            "deletable_objects": [deletable_objects],
            "model_count": dict(model_count).items(),
            "queryset": queryset,
            "perms_lacking": perms_needed,
            "protected": protected,
            "opts": opts,
            "action_checkbox_name": helpers.ACTION_CHECKBOX_NAME,
            "media": self.media,
        }

        request.current_app = self.admin_site.name

        return TemplateResponse(
            request,
            self.delete_selected_confirmation_template
            or [
                f"admin/{app_label}/{opts.model_name}/delete_selected_confirmation.html",
                f"admin/{app_label}/delete_selected_confirmation.html",
                "admin/delete_selected_confirmation.html",
            ],
            context,
        )


def _safe_reregister(model: type, admin_cls: type[admin.ModelAdmin]) -> None:
    """Unregister a model from admin (if registered) and re-register with a new admin class."""
    from django.contrib.admin.sites import NotRegistered
    try:
        admin.site.unregister(model)
    except NotRegistered:
        pass
    admin.site.register(model, admin_cls)


class ReadOnlyModelAdmin(admin.ModelAdmin):
    """Mixin that disables add/change/delete permissions."""

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
