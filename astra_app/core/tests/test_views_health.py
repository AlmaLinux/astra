
from unittest.mock import patch

from django.db import connections
from django.test import TestCase


class HealthViewsTests(TestCase):
    def test_healthz_returns_ok(self) -> None:
        resp = self.client.get("/healthz")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/json")
        self.assertEqual(resp.json(), {"status": "ok"})

    def test_readyz_returns_ok(self) -> None:
        resp = self.client.get("/readyz")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/json")
        self.assertEqual(resp.json(), {"status": "ready", "database": "ok"})

    def test_readyz_returns_503_when_db_unavailable(self) -> None:
        with patch("django.db.connection.ensure_connection", side_effect=RuntimeError("db down")):
            resp = self.client.get("/readyz")

        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp["Content-Type"], "application/json")
        # The exception text names the DB host and user, so it must stay out of the response.
        self.assertEqual(resp.json(), {"status": "not ready"})
        self.assertNotIn("db down", resp.content.decode())

    def test_readyz_returns_503_when_the_open_connection_is_dead(self) -> None:
        database = connections["default"]
        dead = database.get_new_connection(database.get_connection_params())
        dead.close()

        # Django still holds a connection, so only using it shows that it no longer works.
        with patch.object(database, "connection", dead):
            resp = self.client.get("/readyz")

        self.assertEqual(resp.status_code, 503)