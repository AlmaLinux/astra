from django.urls import path

from core.views_utils import anonymous_shell_view

urlpatterns = [
    path("", anonymous_shell_view("core/register.html"), name="register"),
    path("confirm/", anonymous_shell_view("core/register_confirm.html"), name="register-confirm"),
    path("activate/", anonymous_shell_view("core/register_activate.html"), name="register-activate"),
]
