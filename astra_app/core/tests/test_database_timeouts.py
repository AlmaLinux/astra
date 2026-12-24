"""A database that stops answering, or a runaway statement, must not hold app threads for minutes."""

import os
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from urllib.parse import quote

from django.db import OperationalError, connections
from django.test import SimpleTestCase

_APP_DIR = Path(__file__).resolve().parents[2]
_GUNICORN_CONF = _APP_DIR.parent / "gunicorn.conf.py"

# Prints the connection's statement limit and what became of a one-second statement. With "web" the process is
# configured as gunicorn configures its workers: by loading gunicorn.conf.py before the app.
_PROBE = textwrap.dedent(
    """
    import os, runpy, sys
    sys.path.insert(0, sys.argv[2])
    if sys.argv[1] == "web":
        runpy.run_path(sys.argv[3])
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    import django
    django.setup()
    from django.db import connection
    with connection.cursor() as cursor:
        cursor.execute("SHOW statement_timeout")
        print(cursor.fetchone()[0])
        try:
            cursor.execute("SELECT pg_sleep(1)")
        except django.db.OperationalError as exc:
            print(type(exc.__cause__).__name__)
        else:
            print("finished")
    """
)


class DatabaseTimeoutTests(SimpleTestCase):
    databases = {"default"}

    def _probe(self, process: str) -> list[str]:
        database = connections["default"].settings_dict
        env = os.environ.copy()
        env.pop("DATABASE_STATEMENT_TIMEOUT_MS", None)
        env["DATABASE_WEB_STATEMENT_TIMEOUT_MS"] = "100"
        env["DATABASE_URL"] = "postgres://{}:{}@{}:{}/{}".format(
            quote(database["USER"]),
            quote(database["PASSWORD"]),
            database["HOST"],
            database["PORT"] or 5432,
            database["NAME"],
        )
        result = subprocess.run(
            [sys.executable, "-c", _PROBE, process, str(_APP_DIR), str(_GUNICORN_CONF)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        return result.stdout.split()[-2:]

    def test_only_web_workers_cancel_long_statements(self) -> None:
        self.assertEqual(self._probe("web"), ["100ms", "QueryCanceled"])
        # Migrations, tallies and scheduled jobs may take as long as they need.
        self.assertEqual(self._probe("command"), ["0", "finished"])

    def test_connecting_to_a_server_that_never_answers_gives_up_quickly(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as silent_server:
            default = connections["default"]
            probe = type(default)(
                {**default.settings_dict, "HOST": "127.0.0.1", "PORT": silent_server.getsockname()[1]},
                "silent",
            )
            # Closing the listener resets the connection, so a client without a timeout fails the test
            # instead of hanging it.
            give_up = threading.Timer(20, silent_server.shutdown, [socket.SHUT_RDWR])
            give_up.start()
            started = time.monotonic()
            try:
                with self.assertRaises(OperationalError):
                    probe.ensure_connection()
            finally:
                give_up.cancel()

        self.assertLess(time.monotonic() - started, 10)
