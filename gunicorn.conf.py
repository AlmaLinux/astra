from __future__ import annotations

accesslog = None
errorlog = "-"
# Threads, so requests blocked on FreeIPA or other outbound calls don't leave the container with no
# free worker (the sync worker handles one request at a time). Django opens one database connection
# per thread: 2 containers x 2 workers x 4 threads is at most 16, far below Aurora's max_connections.
worker_class = "gthread"
workers = 2
threads = 4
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
access_log_format = '%({x-forwarded-for}i)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s"'

logconfig_dict = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "health_endpoint": {
            "()": "config.logging_filters.HealthEndpointFilter",
        },
        "hetrix_access": {
            "()": "config.logging_filters.HetrixAccessFilter",
        },
    },
    "formatters": {
        "access": {
            "format": "%(message)s",
        },
        "error": {
            "format": "[{asctime}] {levelname} {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "stdout": {
            "class": "logging.StreamHandler",
            "formatter": "access",
        },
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
        "gunicorn.access": {
            "handlers": ["stdout"],
            "level": "WARNING",
            "filters": ["health_endpoint", "hetrix_access"],
            "propagate": False,
        },
    },
    "root": {
        "handlers": ["stderr"],
        "level": "INFO",
    },
}