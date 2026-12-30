import datetime
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP

from core.country_codes import is_valid_country_alpha2
from core.freeipa.hosts import parse_freeipa_hosts

BASE_DIR = Path(__file__).resolve().parent.parent


def _raw_env(name: str) -> str | None:
    """Read an env var, refusing values wrapped in quotes.

    The env file is read by podman `--env-file`, which keeps quotes literally. A quoted
    list would silently lose its first and last entries (e.g. embargoed countries), so
    fail at startup instead of guessing what was meant.
    """
    value = os.environ.get(name)
    if value is not None and len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        raise ImproperlyConfigured(
            f"{name} is wrapped in quotes; remove them (podman --env-file keeps quotes literally)."
        )
    return value


def _env_str(name: str, *, default: str | None = None) -> str | None:
    raw = _raw_env(name)
    if raw is None:
        return default
    # Stripped, since a stray space or newline in an env file is never meant.
    value = raw.strip()
    # Treat empty env vars as unset when a non-empty default is available.
    if not value and default:
        return default
    return value


def _env_bool(name: str, *, default: bool = False) -> bool:
    raw = _raw_env(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "t", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "f", "no", "n", "off"}:
        return False
    raise ImproperlyConfigured(f"{name} must be a boolean env var, got {raw!r}.")


def _env_int(name: str, *, default: int) -> int:
    raw = _raw_env(name)
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except ValueError as e:
        raise ImproperlyConfigured(f"{name} must be an integer env var, got {raw!r}.") from e


def _env_float(name: str, *, default: float) -> float:
    raw = _raw_env(name)
    if raw is None:
        return default
    try:
        return float(raw.strip())
    except ValueError as e:
        raise ImproperlyConfigured(f"{name} must be a float env var, got {raw!r}.") from e


def _env_list(name: str, *, default: list[str]) -> list[str]:
    raw = _raw_env(name)
    if raw is None:
        return default
    value = raw.strip()
    if not value:
        return []
    # Match common 12-factor practice: comma-separated lists.
    return [part.strip() for part in value.split(",") if part.strip()]


def _parse_database_url(database_url: str) -> dict[str, Any]:
    parts = urlsplit(database_url)
    if parts.scheme not in {"postgres", "postgresql"}:
        raise ImproperlyConfigured(
            f"Unsupported DATABASE_URL scheme {parts.scheme!r}; expected postgres/postgresql."
        )
    if not parts.hostname:
        raise ImproperlyConfigured("DATABASE_URL must include a hostname.")

    name = (parts.path or "").lstrip("/")
    if not name:
        raise ImproperlyConfigured("DATABASE_URL must include a database name.")

    config: dict[str, Any] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(name),
        "USER": unquote(parts.username or ""),
        "PASSWORD": unquote(parts.password or ""),
        "HOST": parts.hostname,
        "PORT": str(parts.port) if parts.port is not None else "",
    }

    # Pass through simple query parameters (e.g. sslmode=require).
    query = parse_qs(parts.query or "", keep_blank_values=True)
    if query:
        config["OPTIONS"] = {key: values[-1] for key, values in query.items()}

    return config


def _parse_email_url(email_url: str) -> dict[str, Any]:
    parts = urlsplit(email_url)
    if parts.scheme not in {"smtp", "smtps"}:
        raise ImproperlyConfigured(
            f"Unsupported EMAIL_URL scheme {parts.scheme!r}; expected smtp/smtps."
        )
    if not parts.hostname:
        raise ImproperlyConfigured("EMAIL_URL must include a hostname.")

    use_ssl = parts.scheme == "smtps"
    port = parts.port
    if port is None:
        port = 465 if use_ssl else 25

    return {
        "EMAIL_HOST": parts.hostname,
        "EMAIL_PORT": port,
        "EMAIL_HOST_USER": unquote(parts.username or ""),
        "EMAIL_HOST_PASSWORD": unquote(parts.password or ""),
        "EMAIL_USE_SSL": use_ssl,
        "EMAIL_USE_TLS": False,
    }

DEBUG = _env_bool("DEBUG", default=False)

_sentry_dsn = (_env_str("SENTRY_DSN", default=None) or "").strip()
SENTRY_DSN = _sentry_dsn
SENTRY_ENVIRONMENT = _env_str(
    "SENTRY_ENVIRONMENT",
    default="development" if DEBUG else "production",
)
SENTRY_RELEASE = _env_str("ASTRA_BUILD_SHA", default=None)
SENTRY_SEND_DEFAULT_PII = _env_bool("SENTRY_SEND_DEFAULT_PII", default=True)
SENTRY_TRACES_SAMPLE_RATE = _env_float("SENTRY_TRACES_SAMPLE_RATE", default=1.0)
SENTRY_PROFILES_SAMPLE_RATE = _env_float("SENTRY_PROFILES_SAMPLE_RATE", default=1.0)
SENTRY_REPLAY_SESSION_SAMPLE_RATE = _env_float("SENTRY_REPLAY_SESSION_SAMPLE_RATE", default=1.0)
SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE = _env_float("SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE", default=1.0)
if _sentry_dsn:
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration

    from core.logging_extras import redact_url_secrets

    # Entries with these names are never sent to Sentry, wherever they appear. Compared in lower
    # case, with `_` for `-` and without the `HTTP_` prefix of WSGI environ keys.
    _SENTRY_SECRET_NAMES = frozenset({
        # --- Authentication and sessions ---
        "password",
        "passwd",
        "secret",
        "api_key",
        "x_api_key",
        "private_key",
        "auth",
        "authorization",
        "proxy_authorization",
        "credentials",
        "token",
        "session",
        "sessionid",
        "cookie",
        "set_cookie",
        "csrf",
        "csrf_token",
        "csrftoken",
        "x_csrftoken",
        "code",
        "first_code",
        "second_code",
        "invite",
        # --- Why a member leaves or asks to be deleted: only Astra administrators may read it, and
        # it is wiped after a while, so no copy may outlive that here ---
        "reason_text",
        # --- Client-supplied addresses: core.middleware tags the trusted one as client_ip ---
        "x_forwarded_for",
        "x_real_ip",
        # --- HIGH-RISK: Voting credential & identity fields ---
        # Voter credential identifiers (can deanonymize votes)
        "credential_public_id",
        "public_id",  # synonym for credential_public_id
        "ranking",
        "ranking_usernames",
        # Whether and when the viewer voted
        "voted_at",
        "has_voted",
        "voted_at_by_election_id",
        # Ballot receipt data (can be correlated to deanonymize voters or forge receipts)
        "nonce",
        "ballot_hash",
        "receipt",
        # Vote metadata (reveals voter privilege level = PII in small elections)
        "weight",
        # --- MEDIUM-RISK: Ballot chaining & aggregate structures ---
        # Ballot chaining/blockchain-like commitments
        "chain_hash",
        "previous_chain_hash",
        # Nested ballot/tally objects in error contexts or audit logs
        "ballot",
        "ballots",
        "tally_result",
        "payload",  # AuditLogEntry payload may contain any of the above
        # --- OPTIONAL: Defense-in-depth ---
        "eligible_voters",
        "eligible",
        "superseded_by",
        "is_counted",
        "candidates",
    })

    # Keyword fragments that indicate election-sensitive data in breadcrumbs.
    _ELECTION_KEYWORDS = {"credential", "ballot", "vote", "nonce", "tally", "ranking"}

    # Request bodies and frame locals are sent in full, so there any name containing one of these is
    # filtered too (password_confirm, new_password, o_ipatokenotpkey, ...). Elsewhere that would drop
    # harmless fields such as event_key.
    _SENTRY_SECRET_NAME_FRAGMENTS = (
        "password", "passwd", "token", "secret", "otp", "key", "credential", "seed", "cookie", "authorization",
        # "attr=value" lists of a FreeIPA change, whose values can be SSH keys with their owners' comments.
        "addattr", "delattr",
    )
    # Their frames hold request bodies and credentials under names no rule can anticipate. The last
    # five build and check two-factor secrets: the setup link, its QR code and the image of it.
    _SENTRY_OPAQUE_FRAME_MODULES = (
        "core.freeipa.client", "python_freeipa", "requests", "urllib3", "http", "ssl", "json",
        "pyotp", "qrcode", "PIL", "base64", "urllib",
    )

    def _scrub_sentry_value(value: object, fragments: tuple[str, ...] = ()) -> object:
        """Return `value` with secret-named entries filtered and URL secrets redacted in its strings."""
        if isinstance(value, dict):
            return {
                key: "[Filtered]"
                if (name := str(key).lower().replace("-", "_").removeprefix("http_")) in _SENTRY_SECRET_NAMES
                or any(fragment in name for fragment in fragments)
                # Request bodies also name fields with their form's prefix, as in confirm-code.
                or (fragments and str(key).lower().rpartition("-")[2] in _SENTRY_SECRET_NAMES)
                else _scrub_sentry_value(item, fragments)
                for key, item in value.items()
            }
        if isinstance(value, list | tuple):
            return [_scrub_sentry_value(item, fragments) for item in value]
        if value is None or isinstance(value, bool | int | float):
            return value
        # Log attributes can still be objects here; the repr of a request holds its URL.
        return redact_url_secrets(value if isinstance(value, str) else repr(value))

    def _scrub_sentry_attributes(attributes: dict[str, Any]) -> dict[str, Any]:
        """Scrub the attributes of a span or log, without the address a client can make up."""
        return {
            name: value
            for name, value in _scrub_sentry_value(attributes).items()
            if name not in {"client.address", "user.ip_address"}
        }

    def _sentry_before_send(event: dict, hint: dict) -> dict | None:
        """Scrub secrets from the whole event, and election-sensitive breadcrumbs."""
        # The whole event, because links with secrets turn up in many places: the URL, the Referer
        # (token pages call their API from the address bar), log messages, the repr of the request.
        event = _scrub_sentry_value(event)

        # Client-supplied when it comes from a proxy header; the trusted address is the client_ip tag.
        event.get("user", {}).pop("ip_address", None)

        request = event.get("request", {})
        # The device cookie (core.auth_throttle) identifies a browser across logins.
        cookies = request.get("cookies", {})
        for name in [name for name in cookies if name.startswith("astra_device_")]:
            del cookies[name]
        if "data" in request:
            request["data"] = _scrub_sentry_value(request["data"], _SENTRY_SECRET_NAME_FRAGMENTS)

        # Scrub breadcrumbs whose message or category mentions election keywords.
        for crumb in event.get("breadcrumbs", {}).get("values", []):
            msg = (crumb.get("message") or "").lower()
            cat = (crumb.get("category") or "").lower()
            if any(kw in msg or kw in cat for kw in _ELECTION_KEYWORDS):
                crumb["message"] = "[scrubbed]"
                crumb["data"] = {}

        # "threads" holds the stack of a log message that has no exception.
        for section in ("exception", "threads"):
            for entry in event.get(section, {}).get("values", []):
                for frame in (entry.get("stacktrace") or {}).get("frames", []):
                    if "vars" not in frame:
                        continue
                    module = str(frame.get("module", ""))
                    if any(f"{module}.".startswith(f"{opaque}.") for opaque in _SENTRY_OPAQUE_FRAME_MODULES):
                        del frame["vars"]
                    else:
                        frame["vars"] = _scrub_sentry_value(frame["vars"], _SENTRY_SECRET_NAME_FRAGMENTS)

        return event

    def _sentry_before_send_span(span: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any]:
        """Scrub a traced operation; the span of a request carries its URL and headers."""
        try:
            return {
                **span,
                "name": redact_url_secrets(span["name"]),
                "attributes": _scrub_sentry_attributes(span.get("attributes") or {}),
            }
        except Exception:  # noqa: BLE001  the SDK sends the original span when this hook raises
            return {**span, "name": "[scrubbing failed]", "attributes": {}}

    def _sentry_before_send_log(log: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
        # Django logs every 404, 403 and 429 as a django.request warning; scanners and throttled clients
        # would bury real warnings in Sentry Logs. They stay in the journal; 5xx records still go.
        attributes = log["attributes"]
        if attributes.get("logger.name") == "django.request" and attributes.get("status_code", 500) < 500:
            return None
        log["attributes"] = _scrub_sentry_attributes(attributes)
        log["body"] = redact_url_secrets(log["body"])
        return log

    # What the SDK gathers by itself. Its defaults collect every category.
    _sentry_data_collection: dict[str, Any] = {
        # The parameters of SQL queries hold credentials, ballots and tokens.
        "database_query_data": False,
        # Not the outgoing ones: calls to FreeIPA carry passwords.
        "http_bodies": ["incoming_request"],
        "http_headers": {"request": {"mode": "denylist", "terms": ["x-forwarded-for", "x-real-ip"]}},
    }
    if not SENTRY_SEND_DEFAULT_PII:
        _sentry_data_collection |= {"user_info": False, "cookies": {"mode": "off"}}

    sentry_sdk.init(
        dsn=_sentry_dsn,
        integrations=[
            DjangoIntegration(
                middleware_spans=True,
                signals_spans=True,
                cache_spans=True,
            ),
            LoggingIntegration(
                # INFO ships the access lines (user, client IP, path, query, user agent), which
                # are needed to spot and trace attacks. URL secrets, ballot receipts included,
                # are redacted where the lines are built (core.middleware).
                level=logging.INFO,
                breadcrumb_level=logging.INFO,
                event_level=logging.ERROR,
            ),
        ],
        environment=SENTRY_ENVIRONMENT,
        release=SENTRY_RELEASE,
        data_collection=_sentry_data_collection,
        # Log messages without an exception don't need every frame's locals.
        attach_stacktrace=False,
        before_send=_sentry_before_send,
        before_send_span=_sentry_before_send_span,
        max_request_body_size="always",
        before_send_log=_sentry_before_send_log,
        traces_sample_rate=SENTRY_TRACES_SAMPLE_RATE,
        profile_session_sample_rate=SENTRY_PROFILES_SAMPLE_RATE,
        profile_lifecycle="trace",
    )

# Self-service country settings: where to store the ISO 3166-1 country code.
# Some FreeIPA dev schemas don't allow writing to the LDAP "c" attribute.
# Configure in devel via SELF_SERVICE_ADDRESS_COUNTRY_ATTR=fasstatusnote
SELF_SERVICE_ADDRESS_COUNTRY_ATTR = _env_str("SELF_SERVICE_ADDRESS_COUNTRY_ATTR", default="c")

# FreeIPA FAS agreement CN used for the Community Code of Conduct.
COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN = "AlmaLinux Community Code of Conduct"

# Django management commands (e.g. `migrate`) still import settings, but they don't
# need certain web-runtime-only secrets. This makes one-off tasks safer and easier
# to run without granting access to unrelated secrets.
_DJANGO_SUBCOMMAND = sys.argv[1] if len(sys.argv) > 1 else ""
_ALLOW_MISSING_RUNTIME_SECRETS = _DJANGO_SUBCOMMAND in {
    "migrate",
    "createcachetable",
    "makemigrations",
    "showmigrations",
    "sqlmigrate",
    "collectstatic",
}

_DEFAULT_SECRET_KEY_PLACEHOLDER = "django-insecure-dev-only-change-me"
SECRET_KEY = _env_str("SECRET_KEY", default=_DEFAULT_SECRET_KEY_PLACEHOLDER) or _DEFAULT_SECRET_KEY_PLACEHOLDER
if not DEBUG and not _ALLOW_MISSING_RUNTIME_SECRETS:
    if "SECRET_KEY" not in os.environ:
        raise ImproperlyConfigured(
            "SECRET_KEY must be set in production (SECRET_KEY env var is missing)."
        )
    # Avoid the default placeholder and overly-short values.
    if SECRET_KEY == _DEFAULT_SECRET_KEY_PLACEHOLDER:
        raise ImproperlyConfigured(
            "SECRET_KEY must be set in production (value is the insecure placeholder)."
        )
    if len(SECRET_KEY) <= 32:
        raise ImproperlyConfigured(
            "SECRET_KEY value is too weak."
        )

# Previous keys for rotation: django.core.signing links and session auth hashes accept them.
# Sessions still end on rotation (the FreeIPA session-user id HMAC uses SECRET_KEY directly).
SECRET_KEY_FALLBACKS = _env_list("SECRET_KEY_FALLBACKS", default=[])

_dev_allowed_hosts = ["localhost", "127.0.0.1", "[::1]"]
ALLOWED_HOSTS = _env_list("ALLOWED_HOSTS", default=_dev_allowed_hosts if DEBUG else [])
if not DEBUG and not _ALLOW_MISSING_RUNTIME_SECRETS and not ALLOWED_HOSTS:
    raise ImproperlyConfigured("ALLOWED_HOSTS must be set in production.")

INSTALLED_APPS = [
    'jazzmin',
    'django_vite',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'import_export',
    'storages',
    'logentry_admin',
    'core_commands',
    'post_office',
    'django_ses',
    'avatar',
    'markdownify.apps.MarkdownifyConfig',
    'core',
]

MIDDLEWARE = [
    # First: a request it drops must cost nothing.
    'core.middleware.StaleRequestMiddleware',
    'core.middleware.FreeIPAUnavailableMiddleware',
    'core.middleware.ApiJsonErrorMiddleware',
    'core.middleware.PasswordGuessReservationMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'core.middleware.ContentSecurityPolicyMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'core.middleware.FreeIPAServiceClientReuseMiddleware',
    'core.middleware.FreeIPAAuthenticationMiddleware',
    'core.middleware.SentryRequestContextMiddleware',
    'core.middleware.StructuredAccessLogMiddleware',
    'core.middleware.LoginRequiredMiddleware',
    'core.middleware_admin_log.AdminShadowUserLogEntryMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'
CSRF_FAILURE_VIEW = "core.middleware.api_csrf_failure"
# The app is served at the root. An empty string (not None) makes Django ignore any SCRIPT_NAME
# a client smuggles in through a proxy header, which would otherwise prefix request.path and
# every reverse()d or emailed URL.
FORCE_SCRIPT_NAME = ''

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.template.context_processors.csp',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.membership_review',
                'core.context_processors.build_info',
                'core.context_processors.sidebar_active_flags',
                'core.context_processors.site_url_templates',
            ],
        },
    },
    {
        # django-post-office inline images require the PostOfficeTemplates engine.
        # See: https://github.com/ui/django-post_office#inlined-images
        # Operators edit these templates, and they render login links and voting credentials,
        # so the backend strips tags and filters that read files, dump the context or allocate
        # unbounded output. Only the libraries listed here can be `{% load %}`ed.
        'NAME': 'post_office',
        'BACKEND': 'core.restricted_template_engine.RestrictedPostOfficeTemplates',
        'DIRS': [],
        'OPTIONS': {
            # EmailTemplateLoader lets templates `{% extends %}` other EmailTemplate
            # rows (the shared email layout), and is the only loader so `{% extends %}`
            # cannot reach the app's own page templates. It is uncached so layout edits
            # take effect immediately.
            'loaders': ['core.templated_email.EmailTemplateLoader'],
            # Our own `{% inline_image %}` stands in for post_office's `post_office` library
            # (existing `{% load post_office %}` keeps working) and is also always available.
            'libraries': {'post_office': 'core.templated_email'},
            'builtins': ['core.templated_email'],
            'context_processors': [
                'django.contrib.auth.context_processors.auth',
                'django.template.context_processors.debug',
                'django.template.context_processors.i18n',
                'django.template.context_processors.media',
                'django.template.context_processors.static',
                'django.template.context_processors.tz',
                'django.template.context_processors.request',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# Database
# https://docs.djangoproject.com/en/6.0/ref/settings/#databases

_database_url = _env_str("DATABASE_URL", default=None)
if not _database_url:
    # In containerized environments, it's common to inject the database password
    # as a dedicated secret env var rather than embedding it in DATABASE_URL.
    db_host = _env_str("DATABASE_HOST", default=None)
    if db_host:
        from urllib.parse import quote

        db_port = _env_str("DATABASE_PORT", default="5432")
        db_name = _env_str("DATABASE_NAME", default="")
        db_user = _env_str("DATABASE_USER", default="")
        db_password = _env_str("DATABASE_PASSWORD", default="")
        if not db_name or not db_user:
            raise ImproperlyConfigured(
                "DATABASE_NAME and DATABASE_USER must be set when using DATABASE_HOST/DATABASE_PASSWORD."
            )

        user_enc = quote(db_user, safe="")
        pass_enc = quote(db_password, safe="")
        name_enc = quote(db_name, safe="")
        _database_url = f"postgres://{user_enc}:{pass_enc}@{db_host}:{db_port}/{name_enc}"
    elif not DEBUG and not _ALLOW_MISSING_RUNTIME_SECRETS:
        # Like SECRET_KEY: never fall back to the dev database outside DEBUG.
        raise ImproperlyConfigured("DATABASE_URL or DATABASE_HOST must be set in production.")

DATABASES = {
    "default": _parse_database_url(
        (_database_url or "postgres://postgres:postgres@db:5432/almalinux_members").strip()
    )
}
# Reuse connections across requests instead of reconnecting (TCP, auth, TLS) on every one.
# gunicorn's gthread workers keep one per thread, so the total is bounded by
# containers x workers x threads (see gunicorn.conf.py). Threads we start ourselves close
# theirs explicitly. Off under DEBUG: runserver starts a thread per request and would leak them.
DATABASES["default"]["CONN_MAX_AGE"] = _env_int("DATABASE_CONN_MAX_AGE", default=0 if DEBUG else 60)
# Revalidate a reused connection (the server may have restarted or timed it out).
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
# libpq's own default (prefer) silently accepts an unencrypted connection. Outside DEBUG, verify the
# server certificate against the AWS RDS CA bundle that the Dockerfile's runtime stage installs. DEBUG
# (dev, E2E) talks to the compose Postgres, which has no TLS. Options in DATABASE_URL win.
_database_options = DATABASES["default"].setdefault("OPTIONS", {})
_database_options.setdefault("sslmode", _env_str("DATABASE_SSLMODE", default="prefer" if DEBUG else "verify-full"))
_database_sslrootcert = _env_str("DATABASE_SSLROOTCERT", default=None if DEBUG else "/etc/ssl/rds/global-bundle.pem")
if _database_sslrootcert:
    _database_options.setdefault("sslrootcert", _database_sslrootcert)
# A database host that vanishes must not hold threads for the minutes Linux waits by default: give up
# connecting after 5 s, and drop an open connection whose data goes unacknowledged for 10 s. A connection
# only waiting for a reply has nothing unacknowledged, so keepalive probes (after 5 idle seconds) find it.
_database_options.setdefault("connect_timeout", 5)
_database_options.setdefault("tcp_user_timeout", 10_000)
_database_options.setdefault("keepalives_idle", 5)
_database_options.setdefault("keepalives_interval", 5)
# Cancels a statement (waiting for a lock included) that runs longer, in ms; 0 is no limit. Only web
# workers get one, set by gunicorn.conf.py: migrations, tallies and scheduled jobs may run long.
_statement_timeout_ms = _env_int("DATABASE_STATEMENT_TIMEOUT_MS", default=0)
if _statement_timeout_ms:
    _database_options.setdefault("options", f"-c statement_timeout={_statement_timeout_ms}")

# Admin sidebar sections by task rather than by Django app, listed first; other models keep
# their app's section.
_ADMIN_MENU_GROUPS: dict[str, list[str]] = {
    "Users & Groups": [
        "core.ipauser",
        "core.ipagroup",
        "core.organization",
        "core.accountdeletionrequest",
        "core.membershipterminationfeedback",
    ],
    "Elections": [
        "core.election",
        "core.candidate",
        "core.exclusiongroup",
        "core.auditlogentry",
    ],
    "Importers": [
        "core.membershipcsvimportlink",
        "core.organizationcsvimportlink",
        "core.organizationmembershipcsvimportlink",
    ],
    "Membership Config": [
        "core.membership",
        "core.membershiptypecategory",
        "core.membershiptype",
    ],
    "Settings": [
        "core.ipafasagreement",
        "core.freeipapermissiongrant",
        "core.mattermostwebhookendpoint",
        "core.emailaddressrule",
        "core.disposableemaildomain",
    ],
}

# Light/Dark/Auto, shared with the public site through the `lte-theme` localStorage key.
JAZZMIN_UI_TWEAKS = {"default_theme_mode": "auto"}

JAZZMIN_SETTINGS = {
    "site_title": "AlmaLinux Astra",
    # Jazzmin reads this one from settings, not tweaks; it also shows its change-form layout picker.
    "show_theme_chooser": True,
    "custom_css": "core/css/admin.css",
    "custom_js": "core/js/admin_see_profile.js",
    "topmenu_links": [{"name": "Back to Astra", "url": "home"}],
    # Jazzmin gives a custom_links key that isn't an app label a section of its own, and
    # hide_models keeps the same models out of their app's section.
    "custom_links": {
        group: [{"model": model} for model in models] for group, models in _ADMIN_MENU_GROUPS.items()
    },
    "hide_models": [model for models in _ADMIN_MENU_GROUPS.values() for model in models],
    "order_with_respect_to": [group.lower() for group in _ADMIN_MENU_GROUPS],
}

# Email
# In DEBUG, docker-compose provides EMAIL_URL pointing to Mailpit.
_email_url_raw = _env_str("EMAIL_URL", default="")
EMAIL_CONFIG = _parse_email_url(_email_url_raw) if _email_url_raw else None
if EMAIL_CONFIG:
    globals().update(EMAIL_CONFIG)

DEFAULT_FROM_EMAIL = _env_str("DEFAULT_FROM_EMAIL", default="AlmaLinux Accounts <astra@almalinux.org>")

# Public base URL used for absolute links in email (cron jobs don't have a request
# context). Example: https://accounts.almalinux.org
PUBLIC_BASE_URL = _env_str("PUBLIC_BASE_URL", default="http://localhost:8000")
if not DEBUG and not _ALLOW_MISSING_RUNTIME_SECRETS:
    # Emails (password reset, activation, ballot verification) link to this origin, so a
    # forgotten value must stop the deploy instead of mailing localhost links.
    if "PUBLIC_BASE_URL" not in os.environ:
        raise ImproperlyConfigured("PUBLIC_BASE_URL must be set in production.")
    if not PUBLIC_BASE_URL.startswith("https://"):
        raise ImproperlyConfigured("PUBLIC_BASE_URL must use https:// in production.")

# Elections
ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS = _env_int(
    "ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS",
    default=0 if DEBUG else 60,
)

ELECTION_REKOR_ENDPOINT: str = _env_str("ELECTION_REKOR_ENDPOINT", default="")
ELECTION_LIFECYCLE_AUTOMATION_ENABLED = _env_bool("ELECTION_LIFECYCLE_AUTOMATION_ENABLED", default=True)
ELECTION_REKOR_SIGNING_KEY: str = _env_str("ELECTION_REKOR_SIGNING_KEY", default="")
ELECTION_REKOR_RETRY_COUNT = _env_int("ELECTION_REKOR_RETRY_COUNT", default=2)
ELECTION_REKOR_TIMEOUT_SECONDS = _env_int("ELECTION_REKOR_TIMEOUT_SECONDS", default=5)
# The hourly sweep retries an unattested audit entry this many times (hours) before giving up.
ELECTION_REKOR_SWEEP_MAX_FAILURES = _env_int("ELECTION_REKOR_SWEEP_MAX_FAILURES", default=72)
# The sweep refuses to sign a start, close or tally entry older than this (it alerts instead), so a row
# rewritten long after the event cannot get a signature. verify-audit-log.py accepts a signature up to
# 7 hours after the event: keep this below that, or honest late signatures verify as invalid.
ELECTION_REKOR_MAX_ENTRY_AGE_SECONDS = _env_int("ELECTION_REKOR_MAX_ENTRY_AGE_SECONDS", default=6 * 3600)

ELECTION_FREEIPA_CIRCUIT_BREAKER_SECONDS = _env_int(
    "ELECTION_FREEIPA_CIRCUIT_BREAKER_SECONDS",
    default=30,
)

FREEIPA_CIRCUIT_BREAKER_CONSECUTIVE_FAILURES = _env_int(
    "FREEIPA_CIRCUIT_BREAKER_CONSECUTIVE_FAILURES",
    default=3,
)

FREEIPA_CIRCUIT_BREAKER_COOLDOWN_SECONDS = _env_int(
    "FREEIPA_CIRCUIT_BREAKER_COOLDOWN_SECONDS",
    default=60,
)

# Connect and read timeouts are separate so a black-holed FreeIPA frees a worker after the short
# connect timeout instead of the full read timeout.
FREEIPA_CONNECT_TIMEOUT_SECONDS = _env_int("FREEIPA_CONNECT_TIMEOUT_SECONDS", default=3)
FREEIPA_REQUEST_TIMEOUT_SECONDS = _env_int("FREEIPA_REQUEST_TIMEOUT_SECONDS", default=10)

# Overload limits. All fit inside the 30 s the proxy gives a read or sign-in request once it has sent it
# to the app (response_header_timeout in Caddyfile.j2; Cloudflare's 100 s is longer): after that the client
# has an error while the thread works on. A FreeIPA call takes up to 13 s (the two timeouts above), so:
# - an anonymous request is dropped after queueing 5 s, which with the slot wait and one call is 19 s;
# - a signed-in one after 15 s, which with one call is 28 s.
# The slot wait is how long an anonymous request waits for the per-worker FreeIPA cap (core.freeipa.client)
# before it is refused. A waiting request holds a thread too, so it is only long enough to ride out a burst
# of logins while FreeIPA is healthy: longer waits take threads from signed-in users while it is slow.
FREEIPA_ANONYMOUS_WAIT_SECONDS = _env_float("FREEIPA_ANONYMOUS_WAIT_SECONDS", default=1.0)
REQUEST_QUEUE_MAX_SECONDS = _env_int("REQUEST_QUEUE_MAX_SECONDS", default=5)
REQUEST_QUEUE_MAX_SIGNED_IN_SECONDS = _env_int("REQUEST_QUEUE_MAX_SIGNED_IN_SECONDS", default=15)

# Geocoding configuration
GEOCODING_ENDPOINT = _env_str("GEOCODING_ENDPOINT", default="https://photon.komoot.io/api/")
GEOCODING_TIMEOUT = _env_int("GEOCODING_TIMEOUT", default=10)  # seconds

# Text file of domains refused for registrations and profile addresses, one per line; operations_daily
# downloads it. Exceptions and additions are EmailAddressRule rows in the admin.
DISPOSABLE_EMAIL_DOMAINS_URL = _env_str("DISPOSABLE_EMAIL_DOMAINS_URL", default="")
# Comma-separated major providers no disposable list has a reason to name: a download that does is broken
# or tampered with, and is refused.
DISPOSABLE_EMAIL_PROTECTED_DOMAINS = _env_list("DISPOSABLE_EMAIL_PROTECTED_DOMAINS", default=[])

# Number of our own reverse proxies that append to X-Forwarded-For. The client IP used for
# throttling and logs is taken that many entries from the right; entries further left are
# client-supplied. Production runs one Caddy in front of the app (infra/systemd/Caddyfile.j2),
# which overwrites X-Forwarded-For. Set to 0 when the app is reached without a proxy.
TRUSTED_PROXY_HOPS = _env_int("TRUSTED_PROXY_HOPS", default=1)

# A login, expired-password change or OTP sync naming no account never reaches FreeIPA, so it is held
# until this long after the identifier was looked up, to keep its speed from telling it apart from a
# real account's wrong password. Set it to the median of what a real wrong password costs in the same
# span: in Sentry, the time from the identifier lookup to the answer in a real account's wrong-password
# `POST /login/` transaction (the email lookup and the FreeIPA password check). Not above it: a padded
# unknown identifier slower than a real one is as telling as a fast one.
AUTH_UNKNOWN_LOGIN_MIN_SECONDS = _env_float("AUTH_UNKNOWN_LOGIN_MIN_SECONDS", default=0.2)

# Password checks (login, expired-password change, OTP sync) per client and username. Keep it below
# FreeIPA's lockout threshold (krbPwdMaxFailure, 6 by default) so one client can't lock an account.
AUTH_RATE_LIMIT_LOGIN_LIMIT = _env_int(
    "AUTH_RATE_LIMIT_LOGIN_LIMIT",
    default=5,
)
AUTH_RATE_LIMIT_LOGIN_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_LOGIN_WINDOW_SECONDS",
    default=5 * 60,
)

# FreeIPA round trips that a request can provoke at will. Login, password reset, OTP sync, expired
# password and registration (with resend and activation) share one budget per client; agreement
# pages have their own per client and group pages one per signed-in user, each this large, so that
# viewing pages never uses up what signing in needs. The routes' own throttles are keyed on values
# the client picks, so this is what bounds the cost. Generous because many people share an address.
AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT = _env_int("AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT", default=300)
AUTH_RATE_LIMIT_FREEIPA_CLIENT_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_FREEIPA_CLIENT_WINDOW_SECONDS",
    default=5 * 60,
)
# Site-wide ceiling on the same round trips for the routes that are cheap to deny (agreement pages,
# registration resend). Never applied to login: an attacker could spend it and lock everyone out.
AUTH_RATE_LIMIT_FREEIPA_GLOBAL_LIMIT = _env_int("AUTH_RATE_LIMIT_FREEIPA_GLOBAL_LIMIT", default=1000)
AUTH_RATE_LIMIT_FREEIPA_GLOBAL_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_FREEIPA_GLOBAL_WINDOW_SECONDS",
    default=5 * 60,
)

# Failed password checks (wrong password only) per client across all usernames: bounds password
# spraying and username enumeration. Once spent, the client is refused for the full window, except
# for signed-in users re-entering their password and browsers holding a current device cookie for
# the account, since many people can share one address.
AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT = _env_int("AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT", default=20)
AUTH_RATE_LIMIT_CLIENT_FAILURE_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_CLIENT_FAILURE_WINDOW_SECONDS",
    default=15 * 60,
)
# The same failures per IPv6 /48 (same window). One /48 holds 65,536 /64s, each with its own client
# budget above, so a single site could otherwise keep thousands of accounts blocked at once.
AUTH_RATE_LIMIT_CLIENT_NETWORK_FAILURE_LIMIT = _env_int("AUTH_RATE_LIMIT_CLIENT_NETWORK_FAILURE_LIMIT", default=100)
# Every other per-client limit (`allow_request`) also counts per IPv6 /48 in the same window, at
# this multiple of the per-/64 limit. IPv4 clients have no such second budget.
AUTH_RATE_LIMIT_NETWORK_MULTIPLIER = _env_int("AUTH_RATE_LIMIT_NETWORK_MULTIPLIER", default=5)
# Password checks per account from all clients together. Each is charged before it is sent to
# FreeIPA and refunded unless the password was wrong, so checks in flight together cannot overshoot.
# Once spent, the account is refused for one window, restarting at every further failure; only its
# trusted devices get through, and between them may fail once more per window.
# FreeIPA's own lockout (600 s, which no device gets past) must never be reached. Its global password
# policy locks at krbPwdMaxFailure=6 failures and forgets them only once more than
# krbPwdFailureCountInterval=60 s pass without one (in whole seconds). So keep
#   this limit + 1 trusted-device failure <= krbPwdMaxFailure - 1
#   this window > krbPwdFailureCountInterval, with room for a slow FreeIPA answer
# and check both against `ipa pwpolicy-show`.
AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT = _env_int("AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT", default=4)
AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS",
    default=75,
)
# Long-window cap on the same failures. The short budget alone admits ~4,600 guesses a day to
# someone pacing them; past this limit the account refuses password logins from browsers without
# its device cookie for one more window, counted from the failure that spent it.
AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT = _env_int("AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT", default=30)
AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_WINDOW_SECONDS",
    default=24 * 60 * 60,
)
# Device cookies let the real owner past a spent account budget. A password change revokes them.
AUTH_DEVICE_COOKIE_MAX_AGE_SECONDS = _env_int("AUTH_DEVICE_COOKIE_MAX_AGE_SECONDS", default=90 * 24 * 60 * 60)

# Reset confirm attempts per client and per account, in the window below.
AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT = _env_int(
    "AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT",
    default=5,
)
AUTH_RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS",
    default=5 * 60,
)
# Reset mail requests per client in the same window. Higher than the confirm limit because many
# people can share one address, and the per-account cooldown below is what protects inboxes.
AUTH_RATE_LIMIT_PASSWORD_RESET_REQUEST_LIMIT = _env_int("AUTH_RATE_LIMIT_PASSWORD_RESET_REQUEST_LIMIT", default=30)
# Window of the per-account reset-mail cooldown. It must stay well below
# PASSWORD_RESET_TOKEN_TTL_SECONDS: a request answered without mail relies on the newest link
# (at most one window old) still being valid.
AUTH_RATE_LIMIT_PASSWORD_RESET_TARGET_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_PASSWORD_RESET_TARGET_WINDOW_SECONDS",
    default=20 * 60,
)

AUTH_RATE_LIMIT_REGISTRATION_LIMIT = _env_int(
    "AUTH_RATE_LIMIT_REGISTRATION_LIMIT",
    default=5,
)
AUTH_RATE_LIMIT_REGISTRATION_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_REGISTRATION_WINDOW_SECONDS",
    default=15 * 60,
)
# Site-wide cap on registrations that create a stage user and send mail. Per-client limits do not
# stop a pool of addresses; this bounds the bounce rate and FreeIPA writes they could cause, at the
# price that an attacker can close registration for the window. Invitees signing up with the
# invited address are exempt.
AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT = _env_int(
    "AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT",
    default=100,
)
AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_WINDOW_SECONDS",
    default=60 * 60,
)
# A pending registration's resend page is open to anyone and the short window above renews all
# day, so this long cap is what bounds the mail one stage user can generate. It multiplies the
# site-wide cap: at most (1 + this) x 100, about 400 signup mails an hour. Kept above zero so a
# lost mail can be replaced; a stranger who spends the resends leaves the first link working.
AUTH_RATE_LIMIT_REGISTRATION_RESEND_LIMIT = _env_int(
    "AUTH_RATE_LIMIT_REGISTRATION_RESEND_LIMIT",
    default=3,
)
AUTH_RATE_LIMIT_REGISTRATION_RESEND_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_REGISTRATION_RESEND_WINDOW_SECONDS",
    default=7 * 24 * 60 * 60,
)
# Corrections of a mistyped address by the browser that registered, per registration. Apart from the
# resends, which any stranger can use up, so that the person who mistyped can still correct it.
AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_LIMIT = _env_int("AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_LIMIT", default=3)
AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_WINDOW_SECONDS",
    default=7 * 24 * 60 * 60,
)

# Settings writes per user that change FreeIPA (profile, keys, privacy, emails, OTP tokens). Each is
# replicated to every server and most send a security notice.
AUTH_RATE_LIMIT_SETTINGS_FREEIPA_WRITE_LIMIT = _env_int("AUTH_RATE_LIMIT_SETTINGS_FREEIPA_WRITE_LIMIT", default=30)
AUTH_RATE_LIMIT_SETTINGS_FREEIPA_WRITE_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_SETTINGS_FREEIPA_WRITE_WINDOW_SECONDS",
    default=60 * 60,
)
# An identical security notice to one user is sent at most once per this many seconds, so a burst of
# the same change produces one email instead of filling the mail quota.
ACCOUNT_SECURITY_NOTICE_COALESCE_SECONDS = _env_int("ACCOUNT_SECURITY_NOTICE_COALESCE_SECONDS", default=5 * 60)

# Address-validation mails (registration, resend, profile email change) per target address, and
# per user for email changes. The target is the sender's choice, so without this the site mails
# arbitrary inboxes in bulk.
AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT = _env_int(
    "AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT",
    default=5,
)
AUTH_RATE_LIMIT_VALIDATION_MAIL_WINDOW_SECONDS = _env_int(
    "AUTH_RATE_LIMIT_VALIDATION_MAIL_WINDOW_SECONDS",
    default=60 * 60,
)

# Mails per hour, site-wide, that anonymous visitors and self-registered accounts can cause (signup,
# resend, password reset, email change) before the log raises an alert. Nothing is ever refused.
# The default is what resends alone can queue under the signup cap (100 x 3), so it fires before
# such an attack reaches its ceiling of 400. 0 disables the alert.
MAIL_UNTRUSTED_VOLUME_ALERT_THRESHOLD = _env_int("MAIL_UNTRUSTED_VOLUME_ALERT_THRESHOLD", default=300)

# Bounds for user-uploaded images (avatars, organization logos), checked before Pillow decodes any
# pixels. The pixel budget is width * height, so a small file can't declare a huge canvas.
IMAGE_UPLOAD_MAX_BYTES = _env_int("IMAGE_UPLOAD_MAX_BYTES", default=5 * 1024 * 1024)
IMAGE_UPLOAD_MAX_PIXELS = _env_int("IMAGE_UPLOAD_MAX_PIXELS", default=1024 * 1024)

# Email template previews per user and window. The editors refresh the preview as the operator
# types (a request every few hundred milliseconds at most), and each one renders arbitrary
# operator-written template source.
EMAIL_PREVIEW_RATE_LIMIT_LIMIT = _env_int("EMAIL_PREVIEW_RATE_LIMIT_LIMIT", default=300)
EMAIL_PREVIEW_RATE_LIMIT_WINDOW_SECONDS = _env_int("EMAIL_PREVIEW_RATE_LIMIT_WINDOW_SECONDS", default=60)

AVATAR_UPLOAD_RATE_LIMIT_LIMIT =_env_int("AVATAR_UPLOAD_RATE_LIMIT_LIMIT", default=10)
AVATAR_UPLOAD_RATE_LIMIT_WINDOW_SECONDS = _env_int("AVATAR_UPLOAD_RATE_LIMIT_WINDOW_SECONDS", default=60 * 60)

# Other users' profiles a logged-in account may open per window; slows bulk harvesting of
# emails and keys. A person browsing profiles stays far below it.
# Settings page data, per user: each load asks FreeIPA for the OTP tokens, which are never cached.
SETTINGS_VIEW_RATE_LIMIT_LIMIT = _env_int("SETTINGS_VIEW_RATE_LIMIT_LIMIT", default=120)
SETTINGS_VIEW_RATE_LIMIT_WINDOW_SECONDS = _env_int("SETTINGS_VIEW_RATE_LIMIT_WINDOW_SECONDS", default=10 * 60)

USER_PROFILE_RATE_LIMIT_LIMIT = _env_int(
    "USER_PROFILE_RATE_LIMIT_LIMIT",
    default=120,
)
USER_PROFILE_RATE_LIMIT_WINDOW_SECONDS = _env_int(
    "USER_PROFILE_RATE_LIMIT_WINDOW_SECONDS",
    default=10 * 60,
)

ELECTION_RATE_LIMIT_BALLOT_VERIFY_LIMIT = _env_int(
    "ELECTION_RATE_LIMIT_BALLOT_VERIFY_LIMIT",
    default=30,
)
ELECTION_RATE_LIMIT_BALLOT_VERIFY_WINDOW_SECONDS = _env_int(
    "ELECTION_RATE_LIMIT_BALLOT_VERIFY_WINDOW_SECONDS",
    default=60,
)

ELECTION_RATE_LIMIT_VOTE_SUBMIT_LIMIT = _env_int(
    "ELECTION_RATE_LIMIT_VOTE_SUBMIT_LIMIT",
    default=20,
)
ELECTION_RATE_LIMIT_VOTE_SUBMIT_WINDOW_SECONDS = _env_int(
    "ELECTION_RATE_LIMIT_VOTE_SUBMIT_WINDOW_SECONDS",
    default=60 * 60,
)

ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_LIMIT = _env_int(
    "ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_LIMIT",
    default=10,
)
ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_WINDOW_SECONDS = _env_int(
    "ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_WINDOW_SECONDS",
    default=10 * 60,
)

# Membership workflow
MEMBERSHIP_EXPIRING_SOON_DAYS = _env_int("MEMBERSHIP_EXPIRING_SOON_DAYS", default=90)
MEMBERSHIP_VALIDITY_DAYS = _env_int("MEMBERSHIP_VALIDITY_DAYS", default=365)
# Submitting and rescinding membership requests per user per window. Each submit emails the
# requester and queues a request for the committee, so submit/rescind loops are throttled.
MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_LIMIT = _env_int("MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_LIMIT", default=5)
MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_WINDOW_SECONDS = _env_int(
    "MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_WINDOW_SECONDS",
    default=60 * 60,
)
MEMBERSHIP_STATS_APPROVAL_OUTLIER_DAYS = _env_int("MEMBERSHIP_STATS_APPROVAL_OUTLIER_DAYS", default=180)
MEMBERSHIP_STATS_RETENTION_COHORTS_LIMIT = _env_int("MEMBERSHIP_STATS_RETENTION_COHORTS_LIMIT", default=24)
MEMBERSHIP_EMBARGOED_COUNTRY_CODES = _env_list(
    "MEMBERSHIP_EMBARGOED_COUNTRY_CODES",
    default=["CU", "IR", "KP", "MM", "RU", "SY", "VE"],
)
# Fail closed: an entry that isn't an alpha-2 code would otherwise be skipped silently,
# leaving that country unembargoed.
if _invalid_embargo_codes := [
    code for code in MEMBERSHIP_EMBARGOED_COUNTRY_CODES if not is_valid_country_alpha2(code)
]:
    raise ImproperlyConfigured(
        f"MEMBERSHIP_EMBARGOED_COUNTRY_CODES has invalid country codes: {', '.join(_invalid_embargo_codes)}."
    )
MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME = _env_str(
    "MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME",
    default="membership-expiring-soon",
)
ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME = _env_str(
    "ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME",
    default="organization-sponsorship-expiring-soon",
)
ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME = _env_str(
    "ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME",
    default="organization-sponsorship-expired",
)
ORGANIZATION_SPONSORSHIP_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME = _env_str(
    "ORGANIZATION_SPONSORSHIP_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME",
    default="organization-sponsorship-renewal-approved",
)
# Sent to the person who starts, or stops, representing an organization.
ORGANIZATION_REPRESENTATIVE_ADDED_EMAIL_TEMPLATE_NAME = _env_str(
    "ORGANIZATION_REPRESENTATIVE_ADDED_EMAIL_TEMPLATE_NAME",
    default="organization-representative-added",
)
ORGANIZATION_REPRESENTATIVE_REMOVED_EMAIL_TEMPLATE_NAME = _env_str(
    "ORGANIZATION_REPRESENTATIVE_REMOVED_EMAIL_TEMPLATE_NAME",
    default="organization-representative-removed",
)
# Bank/payment instructions printed on sponsorship invoices. Read from a file on the
# server (not the repo or the database) so payment details can only be changed by
# someone with root access to the host.
SPONSORSHIP_INVOICE_PAYMENT_DETAILS_FILE = _env_str("SPONSORSHIP_INVOICE_PAYMENT_DETAILS_FILE", default="")
SPONSORSHIP_INVOICE_REGENERATE_LIMIT = _env_int("SPONSORSHIP_INVOICE_REGENERATE_LIMIT", default=5)
SPONSORSHIP_INVOICE_REGENERATE_WINDOW_SECONDS = _env_int(
    "SPONSORSHIP_INVOICE_REGENERATE_WINDOW_SECONDS",
    default=60 * 60,
)
MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME = _env_str(
    "MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME",
    default="membership-expired",
)
MEMBERSHIP_REQUEST_SUBMITTED_EMAIL_TEMPLATE_NAME = _env_str(
    "MEMBERSHIP_REQUEST_SUBMITTED_EMAIL_TEMPLATE_NAME",
    default="membership-request-submitted",
)
MEMBERSHIP_REQUEST_APPROVED_EMAIL_TEMPLATE_NAME = _env_str(
    "MEMBERSHIP_REQUEST_APPROVED_EMAIL_TEMPLATE_NAME",
    default="membership-request-approved-individual",
)
MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME = _env_str(
    "MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME",
    default="membership-renewal-approved",
)
MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME = _env_str(
    "MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME",
    default="membership-request-rejected",
)
ACCOUNT_DELETION_APPROVED_EMAIL_TEMPLATE_NAME = _env_str(
    "ACCOUNT_DELETION_APPROVED_EMAIL_TEMPLATE_NAME",
    default="account-deletion-approved",
)

MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME = _env_str(
    "MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME",
    default="membership-request-rfi",
)
MEMBERSHIP_NOTES_RESUBMITTED_DIFFS_ENABLED = _env_bool(
    "MEMBERSHIP_NOTES_RESUBMITTED_DIFFS_ENABLED",
    default=True,
)


ACCOUNT_INVITATION_MAX_CSV_ROWS = _env_int("ACCOUNT_INVITATION_MAX_CSV_ROWS", default=500)
ACCOUNT_INVITATION_MAX_UPLOAD_BYTES = _env_int(
    "ACCOUNT_INVITATION_MAX_UPLOAD_BYTES",
    default=2 * 1024 * 1024,
)
ACCOUNT_INVITATION_BULK_SEND_LIMIT = _env_int("ACCOUNT_INVITATION_BULK_SEND_LIMIT", default=10)
ACCOUNT_INVITATION_BULK_SEND_WINDOW_SECONDS = _env_int(
    "ACCOUNT_INVITATION_BULK_SEND_WINDOW_SECONDS",
    default=60 * 10,
)
ACCOUNT_INVITATION_RESEND_LIMIT = _env_int("ACCOUNT_INVITATION_RESEND_LIMIT", default=10)
ACCOUNT_INVITATION_RESEND_WINDOW_SECONDS = _env_int(
    "ACCOUNT_INVITATION_RESEND_WINDOW_SECONDS",
    default=60 * 10,
)

MEMBERSHIP_COMMITTEE_EMAIL = _env_str("MEMBERSHIP_COMMITTEE_EMAIL",
    default="membership@almalinux.org")

MEMBERSHIP_COMMITTEE_PENDING_REQUESTS_EMAIL_TEMPLATE_NAME = _env_str(
    "MEMBERSHIP_COMMITTEE_PENDING_REQUESTS_EMAIL_TEMPLATE_NAME",
    default="membership-committee-pending-requests",
)

MEMBERSHIP_COMMITTEE_EMBARGOED_MEMBERS_EMAIL_TEMPLATE_NAME = _env_str(
    "MEMBERSHIP_COMMITTEE_EMBARGOED_MEMBERS_EMAIL_TEMPLATE_NAME",
    default="membership-committee-embargoed-members",
)

FREEIPA_MEMBERSHIP_RECONCILE_ALERT_EMAIL_TEMPLATE_NAME = _env_str(
    "FREEIPA_MEMBERSHIP_RECONCILE_ALERT_EMAIL_TEMPLATE_NAME",
    default="freeipa-membership-reconcile-alert",
)
SPONSORSHIP_INVOICE_PAYMENT_DETAILS_ALERT_EMAIL_TEMPLATE_NAME = _env_str(
    "SPONSORSHIP_INVOICE_PAYMENT_DETAILS_ALERT_EMAIL_TEMPLATE_NAME",
    default="sponsorship-invoice-payment-details-alert",
)

PASSWORD_RESET_TOKEN_TTL_SECONDS = _env_int("PASSWORD_RESET_TOKEN_TTL_SECONDS", default=60 * 60)
# Failed confirms one reset link survives (each reissues it); then a new link must be requested.
PASSWORD_RESET_MAX_ATTEMPTS = _env_int("PASSWORD_RESET_MAX_ATTEMPTS", default=3)
# How long a Send Mail attachment reference stays usable; unsent uploads older than
# this are deleted by the daily cleanup.
MAIL_ATTACHMENT_TOKEN_TTL_SECONDS = _env_int(
    "MAIL_ATTACHMENT_TOKEN_TTL_SECONDS",
    default=int(datetime.timedelta(days=2).total_seconds()),
)
# Send Mail runs above this many recipients need the operator's explicit confirmation.
SEND_MAIL_CONFIRM_RECIPIENT_THRESHOLD = _env_int("SEND_MAIL_CONFIRM_RECIPIENT_THRESHOLD", default=100)
# Send runs allowed per operator per window; each run can already mail a whole group.
SEND_MAIL_RUN_LIMIT = _env_int("SEND_MAIL_RUN_LIMIT", default=20)
SEND_MAIL_RUN_WINDOW_SECONDS = _env_int("SEND_MAIL_RUN_WINDOW_SECONDS", default=60 * 60)
# Uploaded recipient CSVs are parsed in memory and kept in the session, so bound them.
SEND_MAIL_CSV_MAX_BYTES = _env_int("SEND_MAIL_CSV_MAX_BYTES", default=2 * 1024 * 1024)
SEND_MAIL_CSV_MAX_ROWS = _env_int("SEND_MAIL_CSV_MAX_ROWS", default=5000)
# Data rows an admin CSV importer (memberships, organizations) accepts in one upload.
CSV_IMPORT_MAX_ROWS = _env_int("CSV_IMPORT_MAX_ROWS", default=100_000)
ORGANIZATION_CLAIM_TOKEN_TTL_SECONDS = _env_int(
    "ORGANIZATION_CLAIM_TOKEN_TTL_SECONDS",
    default=int(datetime.timedelta(days=7).total_seconds()),
)
# How long a generated OTP secret waits for its first verification code before enrolment must restart.
OTP_ENROLMENT_MAX_AGE_SECONDS = _env_int(
    "OTP_ENROLMENT_MAX_AGE_SECONDS",
    default=int(datetime.timedelta(minutes=10).total_seconds()),
)
# An invitation link stops working this long after the invitation's last queued send
# (resending extends it).
ACCOUNT_INVITATION_TOKEN_TTL_SECONDS = _env_int(
    "ACCOUNT_INVITATION_TOKEN_TTL_SECONDS",
    default=int(datetime.timedelta(days=90).total_seconds()),
)
PASSWORD_RESET_EMAIL_TEMPLATE_NAME = _env_str(
    "PASSWORD_RESET_EMAIL_TEMPLATE_NAME",
    default="password-reset",
)
PASSWORD_RESET_SUCCESS_EMAIL_TEMPLATE_NAME = _env_str(
    "PASSWORD_RESET_SUCCESS_EMAIL_TEMPLATE_NAME",
    default="password-reset-success",
)
BROWSER_APPROVAL_EMAIL_TEMPLATE_NAME = _env_str(
    "BROWSER_APPROVAL_EMAIL_TEMPLATE_NAME",
    default="browser-approval",
)
ACCOUNT_SECURITY_CHANGE_EMAIL_TEMPLATE_NAME = _env_str(
    "ACCOUNT_SECURITY_CHANGE_EMAIL_TEMPLATE_NAME",
    default="account-security-change",
)

ELECTION_COMMITTEE_EMAIL = _env_str("ELECTION_COMMITTEE_EMAIL",
    default="elections@almalinux.org")

ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME = _env_str(
    "ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME",
    default="election-voting-credential",
)

ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME = _env_str(
    "ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME",
    default="election-vote-receipt",
)

ELECTION_VOTING_REMINDER_EMAIL_TEMPLATE_NAME = _env_str(
    "ELECTION_VOTING_REMINDER_EMAIL_TEMPLATE_NAME",
    default="election-voting-reminder",
)

ELECTION_CONCLUDED_EMAIL_TEMPLATE_NAME = _env_str(
    "ELECTION_CONCLUDED_EMAIL_TEMPLATE_NAME",
    default="election-concluded",
)

# Queue all Django mail through django-post_office.
EMAIL_BACKEND = 'post_office.EmailBackend'

# operations_daily deletes sent mail (with its logs and attachments), and the bulk mail runs
# that queued it, older than this.
MAIL_RETENTION_DAYS = _env_int("MAIL_RETENTION_DAYS", default=500)

# A bulk mail run whose passes raise this many times in a row (one pass every few seconds) is
# marked failed, which alerts and frees its kind and scope for a new run.
MAIL_RUN_MAX_FAILED_PASSES = _env_int("MAIL_RUN_MAX_FAILED_PASSES", default=20)

# Configure post_office delivery backends.
# - DEBUG: deliver immediately via SMTP to Mailpit.
# - non-DEBUG: default delivery backend is AWS SES (django-ses); delivery still
#   requires running `python manage.py send_queued_mail` (or enabling Celery).
POST_OFFICE = {
    'DEFAULT_PRIORITY': 'now' if DEBUG else 'medium',
    'MESSAGE_ID_ENABLED': True,
    # Otherwise post_office puts the container's hostname in every Message-ID.
    'MESSAGE_ID_FQDN': urlsplit(PUBLIC_BASE_URL).hostname,
    'LOG_LEVEL': 2,
    # Ties go to the oldest mail, so a long run drains in the order it was queued.
    'SENDING_ORDER': ['-priority', 'created'],
    # 12 x 15 min = 3 h: long enough to ride out an SES outage or quota exhaustion
    # instead of permanently failing election credentials.
    'MAX_RETRIES': 12,
    'RETRY_INTERVAL': datetime.timedelta(minutes=15),
    'TEMPLATE_ENGINE': 'post_office',
    'BACKENDS': {
        # These wrap Django's SMTP and django-ses backends to nest inline images
        # correctly; see core.mail_backends.
        'default': 'core.mail_backends.SMTPEmailBackend' if DEBUG else 'core.mail_backends.SESEmailBackend',
        'smtp': 'core.mail_backends.SMTPEmailBackend',
        'ses': 'core.mail_backends.SESEmailBackend',
    },
}

# django-ses (AWS SES)
# Used as the production delivery backend (see POST_OFFICE['BACKENDS']).
# Also provides a stats dashboard and an SNS event webhook (bounces, complaints,
# deliveries, opens, clicks).
AWS_SES_ACCESS_KEY_ID=_env_str("AWS_SES_ACCESS_KEY_ID", default="")
AWS_SES_SECRET_ACCESS_KEY=_env_str("AWS_SES_SECRET_ACCESS_KEY", default="")
AWS_SES_REGION_NAME = _env_str("AWS_SES_REGION_NAME", default="us-east-1")
AWS_SES_REGION_ENDPOINT = _env_str("AWS_SES_REGION_ENDPOINT", default=f"email.{AWS_SES_REGION_NAME}.amazonaws.com")

# Signature verification is recommended for production SNS webhooks. For local
# dev, allowing unsigned test payloads is convenient.
AWS_SES_VERIFY_EVENT_SIGNATURES = _env_bool("AWS_SES_VERIFY_EVENT_SIGNATURES", default=not DEBUG)
USE_SES_V2 = True

# Restrict certificate download domains for SNS signature verification.
# Prefer the full SNS domain for your region.
AWS_SNS_EVENT_CERT_TRUSTED_DOMAINS = _env_list(
    "AWS_SNS_EVENT_CERT_TRUSTED_DOMAINS",
    default=[f"sns.{AWS_SES_REGION_NAME}.amazonaws.com"],
)

# A valid SNS signature only proves a message came from *some* AWS topic, and anyone can create
# one and subscribe our public webhook to it. Only these topics are confirmed and processed.
AWS_SNS_EVENT_TRUSTED_TOPIC_ARNS = _env_list("AWS_SNS_EVENT_TRUSTED_TOPIC_ARNS", default=[])
if not AWS_SNS_EVENT_TRUSTED_TOPIC_ARNS and not DEBUG and not _ALLOW_MISSING_RUNTIME_SECRETS:
    raise ImproperlyConfigured("AWS_SNS_EVENT_TRUSTED_TOPIC_ARNS must be set in production.")

# Per-IP throttle for the unauthenticated SNS webhook, generous enough for real SNS bursts.
SES_EVENT_WEBHOOK_RATE_LIMIT = _env_int("SES_EVENT_WEBHOOK_RATE_LIMIT", default=300)
SES_EVENT_WEBHOOK_RATE_LIMIT_WINDOW_SECONDS = _env_int("SES_EVENT_WEBHOOK_RATE_LIMIT_WINDOW_SECONDS", default=60)

# Optional blacklisting behavior: when enabled, bounce/complaint signals will
# add recipients to django_ses.BlacklistedEmail and the SES backend will avoid
# sending to them. Astra's backend applies the list itself, since it lets password resets
# through after a complaint; django-ses's own filter would drop those too.
SES_BLACKLIST_ENABLED = _env_bool("AWS_SES_USE_BLACKLIST", default=not DEBUG)
AWS_SES_USE_BLACKLIST = False
AWS_SES_ADD_BOUNCE_TO_BLACKLIST = _env_bool("AWS_SES_ADD_BOUNCE_TO_BLACKLIST", default=not DEBUG)
AWS_SES_ADD_COMPLAINT_TO_BLACKLIST = _env_bool("AWS_SES_ADD_COMPLAINT_TO_BLACKLIST", default=not DEBUG)

# Optional: tag outgoing mail with a configuration set for event publishing.
AWS_SES_CONFIGURATION_SET = (_env_str("AWS_SES_CONFIGURATION_SET", default="")).strip() or None

# Password validation
# https://docs.djangoproject.com/en/6.0/ref/settings/#auth-password-validators
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    # No MinimumLengthValidator: the forms enforce FreeIPA's own minimum length
    # (core.forms_security.apply_freeipa_min_length), so there is one source for it.
    {
        'NAME': 'core.forms_security.ProductionCommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
# https://docs.djangoproject.com/en/6.0/topics/i18n/
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

# Security
# Keep these production-oriented but configurable; many deployments sit behind
# a TLS-terminating proxy/load balancer.
def _cookie_name(name: str, *, secure: bool) -> str:
    """Prefix a Secure cookie with `__Host-`, so a sibling `*.almalinux.org` host can't set it for this site.

    Browsers drop a `__Host-` cookie that is not Secure, so plain-http stacks keep the plain name.
    The prefix also requires Path=/ and no Domain, which these cookies already have.
    """
    return f"__Host-{name}" if secure else name


if not DEBUG:
    # If you're behind a reverse proxy that sets X-Forwarded-Proto.
    if _env_bool("SECURE_PROXY_SSL", default=True):
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

    SECURE_SSL_REDIRECT = _env_bool("SECURE_SSL_REDIRECT", default=False)
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", default=True)
    CSRF_COOKIE_SECURE = _env_bool("CSRF_COOKIE_SECURE", default=True)
    # shared/csrf.ts reads the CSRF cookie under either name.
    SESSION_COOKIE_NAME = _cookie_name("sessionid", secure=SESSION_COOKIE_SECURE)
    CSRF_COOKIE_NAME = _cookie_name("csrftoken", secure=CSRF_COOKIE_SECURE)
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = _env_str("SECURE_REFERRER_POLICY", default="same-origin")

    SECURE_HSTS_SECONDS = _env_int("SECURE_HSTS_SECONDS", default=31536000)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = _env_bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", default=False)
    SECURE_HSTS_PRELOAD = _env_bool("SECURE_HSTS_PRELOAD", default=False)

    CSRF_TRUSTED_ORIGINS = _env_list("CSRF_TRUSTED_ORIGINS", default=[])

# Static files (CSS, JavaScript, Images)
STATIC_URL = '/static/'

# Production collectstatic target.
STATIC_ROOT = BASE_DIR / "staticfiles"
_bundler_static_dir = BASE_DIR.parent / "frontend" / "dist"
STATICFILES_DIRS = [("bundler", _bundler_static_dir)] if _bundler_static_dir.exists() else []

_django_vite_dev_mode = _env_bool("DJANGO_VITE_DEV_MODE", default=DEBUG)

DJANGO_VITE = {
    "default": {
        "dev_mode": _django_vite_dev_mode,
        "dev_server_protocol": _env_str("DJANGO_VITE_DEV_SERVER_PROTOCOL", default="http"),
        "dev_server_host": _env_str("DJANGO_VITE_DEV_SERVER_HOST", default="localhost"),
        "dev_server_port": _env_int("DJANGO_VITE_DEV_SERVER_PORT", default=5173),
        # django-vite joins STATIC_URL even in dev mode; use '/' to keep dev URLs rooted at /@vite/client and /src/*.
        "static_url_prefix": "/" if _django_vite_dev_mode else "bundler",
        "manifest_path": _bundler_static_dir / "manifest.json",
    }
}


def _vite_immutable_file_test(_path: str, url: str) -> bool:
    return re.match(r"^.+[.-][0-9a-zA-Z_-]{8,12}\..+$", url) is not None


WHITENOISE_IMMUTABLE_FILE_TEST = _vite_immutable_file_test

# Uploaded media (e.g. Organization.logo)
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# S3-backed storage for uploaded media.
STORAGES = {
    "default": {"BACKEND": "core.storage.AstraS3Storage"},
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        )
    },
}

AWS_STORAGE_BUCKET_NAME = _env_str("AWS_STORAGE_BUCKET_NAME", default="")
AWS_S3_REGION_NAME = _env_str("AWS_S3_REGION_NAME", default="us-east-1")
AWS_S3_ENDPOINT_URL = (_env_str("AWS_S3_ENDPOINT_URL", default="") or "").strip() or None

_aws_s3_domain_raw = _env_str("AWS_S3_DOMAIN", default="")
if not _ALLOW_MISSING_RUNTIME_SECRETS:
    if not AWS_STORAGE_BUCKET_NAME:
        raise ImproperlyConfigured("AWS_STORAGE_BUCKET_NAME must be set.")
    if not _aws_s3_domain_raw:
        raise ImproperlyConfigured("AWS_S3_DOMAIN must be set.")
else:
    if not AWS_STORAGE_BUCKET_NAME:
        AWS_STORAGE_BUCKET_NAME = "migrations-placeholder"
    if not _aws_s3_domain_raw:
        _aws_s3_domain_raw = "http://localhost"

_aws_s3_domain = urlsplit(_aws_s3_domain_raw)
AWS_S3_URL_PROTOCOL = f"{_aws_s3_domain.scheme}:"
_aws_s3_base_domain = (_aws_s3_domain.netloc + _aws_s3_domain.path.rstrip("/")).strip("/")
# MinIO compatibility and predictable URLs.
AWS_S3_ADDRESSING_STYLE = _env_str("AWS_S3_ADDRESSING_STYLE", default="path")
if AWS_S3_ADDRESSING_STYLE == "virtual":
    AWS_S3_CUSTOM_DOMAIN = _aws_s3_base_domain
else:
    AWS_S3_CUSTOM_DOMAIN = f"{_aws_s3_base_domain}/{AWS_STORAGE_BUCKET_NAME}"
AWS_QUERYSTRING_AUTH = _env_bool("AWS_QUERYSTRING_AUTH", default=False)
AWS_DEFAULT_ACL = None

# Content-Security-Policy, report-only unless CSP_ENFORCE is set. Browsers send violation reports to
# Sentry's security endpoint, derived from SENTRY_DSN; CSP_REPORT_URI overrides it. /admin/ is
# exempt (core.middleware.ContentSecurityPolicyMiddleware).
# Styles stay 'unsafe-inline' (server-rendered and Vue style attributes); tightening them is a
# separate job. Vue is the runtime-only build, so scripts need no 'unsafe-eval'.
if _sentry_dsn:
    _dsn_parts = urlsplit(_sentry_dsn)
    _csp_sentry_report_uri = (
        f"{_dsn_parts.scheme}://{_dsn_parts.netloc.rpartition('@')[2]}"
        f"/api/{_dsn_parts.path.strip('/')}/security/?sentry_key={_dsn_parts.username}"
    )
else:
    _csp_sentry_report_uri = None
_csp_report_uri = _env_str("CSP_REPORT_URI", default=None) or _csp_sentry_report_uri
_csp_asset_origins = [f"{_aws_s3_domain.scheme}://{_aws_s3_domain.netloc}"]
if _django_vite_dev_mode:
    _csp_vite_origin = (
        f"{DJANGO_VITE['default']['dev_server_protocol']}://"
        f"{DJANGO_VITE['default']['dev_server_host']}:{DJANGO_VITE['default']['dev_server_port']}"
    )
    _csp_vite_origins = [_csp_vite_origin, _csp_vite_origin.replace("http", "ws", 1)]
else:
    _csp_vite_origins = []
_csp_policy = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF, CSP.NONCE, *_csp_vite_origins],
    "style-src": [CSP.SELF, CSP.UNSAFE_INLINE, *_csp_vite_origins],
    # Media/avatars on the S3 domain, plus the public avatar providers.
    "img-src": [
        CSP.SELF,
        "data:",
        *_csp_asset_origins,
        "https://www.gravatar.com",
        "https://secure.gravatar.com",
        "https://seccdn.libravatar.org",
        # Chrome's built-in page translation injects its logo into the page, so the page's policy applies.
        "https://www.gstatic.com/images/branding/productlogos/",
    ],
    "font-src": [CSP.SELF, "data:", *_csp_vite_origins],
    # Sentry events go through the same-origin tunnel.
    "connect-src": [CSP.SELF, *_csp_vite_origins],
    # Sentry Session Replay compresses in a blob: worker.
    "worker-src": [CSP.SELF, "blob:"],
    "object-src": [CSP.NONE],
    "base-uri": [CSP.SELF],
    "form-action": [CSP.SELF],
    "report-uri": _csp_report_uri,
}
# Setting CSP_ENFORCE=1 (and restarting) is the only change needed to start enforcing.
if _env_bool("CSP_ENFORCE", default=False):
    SECURE_CSP = _csp_policy
else:
    SECURE_CSP_REPORT_ONLY = _csp_policy

# Profile chat link formatting (Noggin-style).
CHAT_NETWORKS = {
    "mattermost": {
        "default_server": _env_str("CHAT_MATTERMOST_DEFAULT_SERVER", default="chat.almalinux.org"),
        "default_team": _env_str("CHAT_MATTERMOST_DEFAULT_TEAM", default="almalinux"),
    },
    "irc": {"default_server": _env_str("CHAT_IRC_DEFAULT_SERVER", default="irc.libera.chat")},
    "matrix": {"default_server": _env_str("CHAT_MATRIX_DEFAULT_SERVER", default="matrix.org")},
}

# Optional query string appended to matrix.to links (Element web instance).
CHAT_MATRIX_TO_ARGS = _env_str(
    "CHAT_MATRIX_TO_ARGS",
    default="web-instance[element.io]=app.element.io",
)

LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/'
LOGOUT_REDIRECT_URL = '/login/'
SESSION_COOKIE_AGE = _env_int("SESSION_COOKIE_AGE", default=24 * 60 * 60)
# How stale the cached FreeIPA user may be when a session is restored. A lock or password change made
# directly in FreeIPA ends sessions within this window; the user cache itself lives much longer.
SESSION_FRESHNESS_SECONDS = _env_int("SESSION_FRESHNESS_SECONDS", default=5 * 60)

# django-avatar configuration
# Prefer a local, non-DB-backed provider. If no local avatar exists, fall back
# to the existing external providers.
AVATAR_STORAGE_DIR = "avatars"
AVATAR_PROVIDERS = (
    "core.avatar_providers.LocalS3AvatarProvider",
    "core.avatar_providers.PublicUsersGravatarAvatarProvider",
    "core.avatar_providers.PublicUsersLibRAvatarProvider",
    "avatar.providers.DefaultAvatarProvider",
)
AVATAR_GRAVATAR_DEFAULT = _env_str("AVATAR_GRAVATAR_DEFAULT", default="identicon")
# Last-resort avatar; django-avatar's own default file doesn't exist in its wheel.
AVATAR_DEFAULT_URL = "core/images/default-avatar.svg"

# django-markdownify: render agreement descriptions with safe Markdown.
# Allows basic text formatting while stripping unsafe HTML via bleach.
MARKDOWNIFY = {
    "default": {
        "WHITELIST_TAGS": [
            "a", "abbr", "acronym", "b", "blockquote", "code", "em", "i",
            "li", "ol", "p", "pre", "strong", "ul",
            "h1", "h2", "h3", "h4", "h5", "h6",
            "hr",
        ],
        "WHITELIST_ATTRS": ["href", "src", "alt", "title"],
        "WHITELIST_PROTOCOLS": ["http", "https"],
        "MARKDOWN_EXTENSIONS": ["markdown.extensions.extra", "markdown.extensions.sane_lists"],
        "STRIP": False,
        "BLEACH": True,
    },
    "membership_note": {
        # Links let system notes point at stored files, e.g. sponsorship invoices.
        "WHITELIST_TAGS": ["a", "b", "em", "i", "li", "ol", "p", "strong", "ul"],
        "WHITELIST_ATTRS": ["href"],
        "WHITELIST_PROTOCOLS": ["http", "https"],
        "STRIP": False,
        "BLEACH": True,
    }
}

# Mattermost webhook configuration
MATTERMOST_WEBHOOK_TIMEOUT_SECONDS = _env_int("MATTERMOST_WEBHOOK_TIMEOUT_SECONDS", default=5)
MATTERMOST_WEBHOOK_DEFAULT_USERNAME = _env_str("MATTERMOST_WEBHOOK_DEFAULT_USERNAME", default="AlmaLinux Astra")
MATTERMOST_WEBHOOK_DEFAULT_ICON_URL = _env_str(
    "MATTERMOST_WEBHOOK_DEFAULT_ICON_URL",
    default="/static/core/images/almalinux_astra_small.png",
)

# Default primary key field type
# https://docs.djangoproject.com/en/6.0/ref/settings/#default-auto-field
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Authentication Backends
AUTHENTICATION_BACKENDS = [
    'core.freeipa.auth_backend.FreeIPAAuthBackend',
]
ASTRA_E2E_MODE = _env_bool("ASTRA_E2E_MODE", default=False)
ASTRA_E2E_FAKE_FREEIPA_ENABLED = _env_bool("ASTRA_E2E_FAKE_FREEIPA_ENABLED", default=False)
# The fake FreeIPA registry accepts published passwords (including an admin), and the E2E reset
# commands rewrite database state, so neither may ever be switched on in production.
if ASTRA_E2E_MODE and not DEBUG:
    raise ImproperlyConfigured("ASTRA_E2E_MODE requires DEBUG=True.")
if ASTRA_E2E_FAKE_FREEIPA_ENABLED and not ASTRA_E2E_MODE:
    raise ImproperlyConfigured("ASTRA_E2E_FAKE_FREEIPA_ENABLED requires ASTRA_E2E_MODE=True.")

# Backend tests may never reach a real FreeIPA server; this runner enforces it.
TEST_RUNNER = "core.tests.runner.FreeIPAGuardRunner"

# FreeIPA Configuration
# Outside DEBUG there are no defaults for the host and the service account: a missing host would send the
# service password to a public demo server, and "admin" would give a compromised Astra the whole domain.
# A comma-separated, ordered failover list (first = preferred); a single host is a list of one.
FREEIPA_HOST = _env_str("FREEIPA_HOST", default="ipa.demo1.freeipa.org" if DEBUG else "")
if FREEIPA_HOST:
    try:
        parse_freeipa_hosts(FREEIPA_HOST)
    except ValueError as exc:
        raise ImproperlyConfigured(f"FREEIPA_HOST is invalid: {exc}") from exc
FREEIPA_SERVICE_USER = _env_str("FREEIPA_SERVICE_USER", default="admin" if DEBUG else "")
FREEIPA_SERVICE_PASSWORD = _env_str("FREEIPA_SERVICE_PASSWORD", default="")
# Both call sites hand this straight to `requests`, which takes a bool or a CA bundle path, so a CA
# bundle (FreeIPA runs its own CA) replaces the bool and keeps verification on.
FREEIPA_CA_BUNDLE = _env_str("FREEIPA_CA_BUNDLE", default="")
FREEIPA_VERIFY_SSL: bool | str = FREEIPA_CA_BUNDLE or _env_bool("FREEIPA_VERIFY_SSL", default=True)
if not _ALLOW_MISSING_RUNTIME_SECRETS:
    if not FREEIPA_SERVICE_PASSWORD:
        raise ImproperlyConfigured("FREEIPA_SERVICE_PASSWORD must be set.")
    if FREEIPA_CA_BUNDLE and not os.path.isfile(FREEIPA_CA_BUNDLE):
        raise ImproperlyConfigured(f"FREEIPA_CA_BUNDLE is not a file: {FREEIPA_CA_BUNDLE}.")
    if not DEBUG:
        if not FREEIPA_HOST:
            raise ImproperlyConfigured("FREEIPA_HOST must be set in production.")
        if not FREEIPA_SERVICE_USER or FREEIPA_SERVICE_USER == "admin":
            raise ImproperlyConfigured(
                "FREEIPA_SERVICE_USER must be set to a dedicated least-privilege account in production, not admin."
            )
# Every self-registered account gets this shell; HBAC rules, not the shell, gate host access.
FREEIPA_DEFAULT_LOGIN_SHELL = _env_str("FREEIPA_DEFAULT_LOGIN_SHELL", default="/bin/bash")
FREEIPA_ADMIN_GROUP = _env_str("FREEIPA_ADMIN_GROUP", default="admins")
FREEIPA_MEMBERSHIP_COMMITTEE_GROUP = _env_str("FREEIPA_MEMBERSHIP_COMMITTEE_GROUP", default="membership-committee")
FREEIPA_ELECTION_COMMITTEE_GROUP = _env_str("FREEIPA_ELECTION_COMMITTEE_GROUP", default="election-committee")
MATERIALIZED_TEAM_LEADS_SOURCE_GROUP_CN = _env_str(
    "MATERIALIZED_TEAM_LEADS_SOURCE_GROUP_CN",
    default="almalinux_sigs",
)
MATERIALIZED_TEAM_LEADS_DESTINATION_GROUP_CN = _env_str(
    "MATERIALIZED_TEAM_LEADS_DESTINATION_GROUP_CN",
    default="team_leads",
)

# Users to exclude from directory listings/searches (these accounts can still log in).
# This prevents service/admin accounts from appearing in user pickers, search results, etc.
FREEIPA_FILTERED_USERNAMES = frozenset(
    {
        "admin",
        str(FREEIPA_SERVICE_USER or "").strip().lower(),
        *(username.lower() for username in _env_list("FREEIPA_FILTERED_USERNAMES", default=[])),
    }
)

# Reuse the FreeIPA service-account client across requests (per worker thread).
# This avoids repeated logins for admin/selfservice pages that trigger multiple
# FreeIPA reads, and retries automatically if the session expires.
FREEIPA_SERVICE_CLIENT_REUSE_ACROSS_REQUESTS = _env_bool(
    "FREEIPA_SERVICE_CLIENT_REUSE_ACROSS_REQUESTS",
    default=True,
)

# Development convenience: silence urllib3's InsecureRequestWarning spam when
# intentionally running with verify_ssl disabled (e.g. local FreeIPA with self-signed cert).
if FREEIPA_VERIFY_SSL is False:
    import urllib3
    from urllib3.exceptions import InsecureRequestWarning

    urllib3.disable_warnings(InsecureRequestWarning)

# Registration
# Inspired by Noggin's stage-user registration flow.
REGISTRATION_OPEN = _env_bool("REGISTRATION_OPEN", default=True)
# Email validation token TTL.
EMAIL_VALIDATION_TOKEN_TTL_SECONDS = _env_int(
    "EMAIL_VALIDATION_TOKEN_TTL_SECONDS",
    default=60 * 60 * 24,
)
# A stage user holds its username and email, so the hourly cleanup deletes it soon after its
# activation link expires. The extra hour covers someone who clicked just before the deadline.
REGISTRATION_STAGE_USER_MAX_AGE_SECONDS = EMAIL_VALIDATION_TOKEN_TTL_SECONDS + 60 * 60
REGISTRATION_EMAIL_TEMPLATE_NAME = "registration-email-validation"
EMAIL_VALIDATION_EMAIL_TEMPLATE_NAME = "settings-email-validation"
ACCOUNT_INVITE_EMAIL_TEMPLATE_NAME = _env_str(
    "ACCOUNT_INVITE_EMAIL_TEMPLATE_NAME",
    default="account-invite",
)
ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME = _env_str(
    "ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME",
    default="account-invite-org-claim",
)
ACCOUNT_INVITATION_EMAIL_TEMPLATE_NAMES = _env_list(
    "ACCOUNT_INVITATION_EMAIL_TEMPLATE_NAMES",
    default=[ACCOUNT_INVITE_EMAIL_TEMPLATE_NAME, ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME],
)

# Caching
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
        'LOCATION': 'astra_cache',
        'TIMEOUT': 300 if DEBUG else 3600,
        # Once the table exceeds the cap, a cull deletes expired rows and then the
        # alphabetically first third of the keys. The cap is sized to the working set
        # (per-user FreeIPA and avatar rows for a few thousand users) so culls stay rare.
        'OPTIONS': {'MAX_ENTRIES': _env_int('CACHE_MAX_ENTRIES', default=50_000)},
    },
    # State that must not be lost (circuit breaker, bulk mail progress, import downloads, the
    # last known agreement list). It holds a handful of rows, so the cap is only a safety net;
    # keeping it out of `default` means a cull there can never evict it. Needs its own
    # `createcachetable` (docker/migrate.sh runs it for every configured table).
    'state': {
        'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
        'LOCATION': 'astra_state_cache',
        'TIMEOUT': 300 if DEBUG else 3600,
        'OPTIONS': {'MAX_ENTRIES': 100_000},
    },
    # Rate-limit counters and single-use token markers live in core.RateLimitCounter, not here:
    # anyone can fill this cache up, and culling it would reset limits and revive used links.
}

# Logging
# Ensure app logs (including FreeIPA integration) are visible in container stdout.
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'filters': {
        'health_endpoint': {
            '()': 'config.logging_filters.HealthEndpointFilter',
        },
        'hetrix_access': {
            '()': 'config.logging_filters.HetrixAccessFilter',
        },
        'request_context': {
            '()': 'config.logging_filters.RequestContextFilter',
        },
    },
    'formatters': {
        'console': {
            'format': '[{asctime}] {levelname} {name}: {message}',
            'style': '{',
        },
        'access': {
            'format': '{message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'console',
        },
        'access_console': {
            'class': 'logging.StreamHandler',
            'formatter': 'access',
        },
    },
    'loggers': {
        # Our app
        'core': {
            'handlers': ['console'],
            'level': 'DEBUG' if DEBUG else 'INFO',
            'filters': ['request_context'],
            'propagate': False,
        },
        # Structured app-level access logs enriched with request/user context.
        'astra.access': {
            'handlers': ['access_console'],
            'level': 'INFO',
            'filters': ['health_endpoint', 'hetrix_access', 'request_context'],
            'propagate': False,
        },
        # WeasyPrint logs every rendering step at INFO; only keep problems (e.g. missing assets).
        'weasyprint': {
            'handlers': ['console'],
            'level': 'WARNING',
            'propagate': False,
        },
        # FreeIPA client libs can be noisy; keep them at INFO by default.
        'python_freeipa': {
            'handlers': ['console'],
            'level': 'INFO',
            'filters': ['request_context'],
            'propagate': False,
        },
        # Django request errors - log everything including 4xx errors
        'django.request': {
            'handlers': ['console'],
            'level': 'DEBUG',
            'filters': ['request_context'],
            'propagate': False,
        },
        # Access logs from `runserver`, which `astra.access` already covers; only problems come through.
        'django.server': {
            'handlers': ['console'],
            'level': 'WARNING',
            'filters': ['request_context'],
            'propagate': False,
        },
        # Django security events
        'django.security': {
            'handlers': ['console'],
            'level': 'INFO',
            'filters': ['request_context'],
            'propagate': False,
        },
    },
    # Root logger catches everything else
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
        'filters': ['request_context'],
    },
}
