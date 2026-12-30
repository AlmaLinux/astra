from django.conf import settings
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView

from core.views_auth import FreeIPALoginView
from core.views_ses_webhook import AstraSESEventWebhookView
from core.views_utils import anonymous_shell_view

handler403 = "core.middleware.api_permission_denied"
handler404 = "core.middleware.api_page_not_found"
handler500 = "core.middleware.api_server_error"

urlpatterns = [
    path('ses/event-webhook/', AstraSESEventWebhookView.as_view(), name='event_webhook'),
    path('register/', include('core.urls_registration')),
    path('login/', FreeIPALoginView.as_view(), name='login'),
    path('otp/sync/', anonymous_shell_view('core/sync_token.html'), name='otp-sync'),
    path('browser-approval/', anonymous_shell_view('core/browser_approval_request.html'), name='browser-approval'),
    path(
        'browser-approval/confirm/',
        anonymous_shell_view('core/browser_approval_confirm.html'),
        name='browser-approval-confirm',
    ),
    path('password-reset/', anonymous_shell_view('core/password_reset_request.html'), name='password-reset'),
    path('password-reset/confirm/', anonymous_shell_view('core/password_reset_confirm.html'), name='password-reset-confirm'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('password-expired/', anonymous_shell_view('core/password_expired.html'), name='password-expired'),
    path('admin/django-ses/', include('django_ses.urls')),
    # The admin's own login form checks passwords outside the login throttle (and without the
    # OTP/expired-password handling), so the admin signs in through the normal login page.
    path('admin/login/', RedirectView.as_view(pattern_name='login', query_string=True)),
    path('admin/', admin.site.urls),
    path('', include('core.urls')),
]

if settings.DEBUG:
    from django.conf.urls.static import static

    from core.debug_views import (
        cache_debug_view,
        sankey_debug_view,
        signals_log_debug_view,
        signals_send_debug_view,
    )

    urlpatterns += [
        path('__debug__/cache/', cache_debug_view, name='cache-debug'),
        path('__debug__/sankey/', sankey_debug_view, name='sankey-debug'),
        path('__debug__/signals/log/', signals_log_debug_view, name='signals-log-debug'),
        path('__debug__/signals/send/', signals_send_debug_view, name='signals-send-debug'),
    ]

    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
