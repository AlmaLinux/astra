from __future__ import annotations

accesslog = None
errorlog = "-"
# Threads, so requests blocked on FreeIPA or other outbound calls don't leave the container with no
# free worker (the sync worker handles one request at a time). Django opens one database connection
# per thread: 2 containers x 2 workers x 4 threads is at most 16, far below Aurora's max_connections.
worker_class = "gthread"
workers = 2
threads = 4
# Idle upstream connections must outlive the proxy's (Caddy's `keepalive`, 60 s in the Caddyfile
# template); gunicorn's default of 2 s closes them just as Caddy reuses one, failing the POST with a 502.
keepalive = 75
# For gthread, the timeout only watches the worker's own heartbeat, not individual requests, so a slow
# request is bounded by Caddy (response_header_timeout), not here. It must outlast worker boot, which
# can spend three FreeIPA attempts with backoff on the startup group sync.
timeout = 60
# Matches `podman stop -t 30` in astra-app@.service.
graceful_timeout = 30
# Recycle workers to bound memory growth; the jitter keeps the four workers from restarting together.
max_requests = 1000
max_requests_jitter = 100
capture_output = True
loglevel = "info"
forwarded_allow_ips = "*"
# No proxy of ours sets SCRIPT_NAME/PATH_INFO. Gunicorn's default would let any client set them
# through an underscore header, since every peer is trusted above.
forwarder_headers = ""

# Access lines come from StructuredAccessLogMiddleware (the `astra.access` logger), not from gunicorn.
logconfig_dict = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "error": {
            "format": "[{asctime}] {levelname} {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "stderr": {
            "class": "logging.StreamHandler",
            "formatter": "error",
        },
    },
    "loggers": {
        "gunicorn.error": {
            "handlers": ["stderr"],
            "level": "INFO",
            "propagate": False,
        },
    },
    "root": {
        "handlers": ["stderr"],
        "level": "INFO",
    },
}