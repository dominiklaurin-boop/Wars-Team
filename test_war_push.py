import base64
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import war_push


def encoded(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def sample(now=None, seconds=6000):
    now = now or datetime.now(timezone.utc)
    return {"state": "inWar", "attacksPerMember": 2, "teamSize": 1,
            "endTime": (now + timedelta(seconds=seconds)).strftime("%Y%m%dT%H%M%S.%fZ"),
            "clan": {"tag": "#CLAN", "members": [{"tag": "#ONE", "attacks": [{}]}]},
            "opponent": {"tag": "#OPP"}}


def device():
    point = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"endpoint": "https://fcm.googleapis.com/fcm/send/test",
            "keys": {"p256dh": encoded(point), "auth": encoded(b"1"*16)}}


class WarReminder(unittest.TestCase):
    def test_time_and_state(self):
        now = datetime.now(timezone.utc)
        for seconds, expected in ((7201, False), (7200, True), (1, True), (0, False), (-1, False)):
            self.assertEqual(bool(war_push.candidate(sample(now, seconds), "#CLAN", now)), expected)
        self.assertIsNone(war_push.candidate(sample(now), "#OTHER", now))
        war = sample(now)
        war["state"] = "preparation"
        self.assertIsNone(war_push.candidate(war, "#CLAN", now))
        war["state"] = "warEnded"
        self.assertIsNone(war_push.candidate(war, "#CLAN", now))

    def test_remaining_and_partial_data(self):
        now = datetime.now(timezone.utc)
        war = sample(now)
        self.assertTrue(war_push.candidate(war, "#CLAN", now))
        war["clan"]["members"][0]["attacks"].append({})
        self.assertIsNone(war_push.candidate(war, "#CLAN", now))
        war["teamSize"] = 2
        self.assertIsNone(war_push.candidate(war, "#CLAN", now))

    def test_endpoints(self):
        data = device()
        self.assertEqual(war_push.subscription(data), data)
        for url in ("http://fcm.googleapis.com/fcm/x", "https://localhost/x",
                    "https://fcm.googleapis.com@localhost/x", "https://example.com/x"):
            self.assertFalse(war_push.endpoint_ok(url))

    def test_unverified_scheduler_credentials(self):
        self.assertFalse(war_push.clock_authorized(""))
        self.assertFalse(war_push.clock_authorized("Bearer invalid"))

    @unittest.skipUnless(os.environ.get("TEST_WAR_PUSH_DATABASE") == "yes", "requires isolated Postgres")
    def test_opt_in_only_dedup_disable(self):
        # This environment switch is set only in the disposable CI database.
        import app
        war = sample()
        war["clan"]["tag"] = app.TAG
        with app.db() as db:
            war_push.init(db)
            db.execute("DELETE FROM wt_war_push_device")
        c = app.app.test_client()
        with c.session_transaction() as s:
            s.update(ok=True, username="Dominik test", csrf="abc")
        headers = {"X-CSRF-Token": "abc"}
        with patch.object(war_push, "clock_authorized", return_value=True), \
             patch.object(war_push, "send", return_value=201) as delivered, \
             patch.object(app, "api", return_value=(war, None)):
            self.assertEqual(c.post("/internal/war-push").status_code, 204)
            self.assertEqual(delivered.call_count, 0)
            self.assertEqual(c.get("/war-push/key").status_code, 200)
            sub = dict(device(), action="subscribe")
            self.assertEqual(c.post("/war-push/device", json=sub).status_code, 403)
            self.assertEqual(c.post("/war-push/device", headers=headers, json=sub).status_code, 200)
            self.assertEqual(c.post("/internal/war-push").json["accepted"], 1)
            self.assertEqual(c.post("/internal/war-push").json["accepted"], 0)
            self.assertEqual(delivered.call_count, 1)
            sub["action"] = "stop"
            self.assertEqual(c.post("/war-push/device", headers=headers, json=sub).status_code, 200)
            self.assertEqual(c.post("/internal/war-push").status_code, 204)
            self.assertEqual(delivered.call_count, 1)


if __name__ == "__main__":
    unittest.main()
