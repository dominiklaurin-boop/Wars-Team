"""Opt-in mobile reminders for ordinary clan wars."""
import base64
import hmac
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

import jwt
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from flask import abort, jsonify, request, session
from psycopg.types.json import Jsonb
from pywebpush import WebPushException, webpush

ISSUER = "https://token.actions.githubusercontent.com"
AUDIENCE = "https://wars-team.onrender.com/internal/war-push"
REPOSITORY_ID = "1488887982"
WORKFLOW = "dominiklaurin-boop/Wars-Team/.github/workflows/war-push.yml@refs/heads/main"
JWKS = jwt.PyJWKClient(ISSUER + "/.well-known/jwks", timeout=4)
HOSTS = {"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"}


def decode64(value, length):
    if not isinstance(value, str) or len(value) > 90 or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("encoding")
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if len(raw) != length:
        raise ValueError("length")
    return raw


def endpoint_ok(value):
    if not isinstance(value, str) or not 20 <= len(value) <= 2048 or not value.isascii():
        return False
    if any(ch.isspace() or ord(ch) < 32 for ch in value) or "\\" in value:
        return False
    try:
        url = urlsplit(value)
    except ValueError:
        return False
    host = url.hostname or ""
    if url.scheme != "https" or url.netloc != host or url.query or url.fragment or not url.path.strip("/"):
        return False
    return host in HOSTS or bool(re.fullmatch(r"[a-z0-9-]+\.push\.apple\.com", host))


def subscription(value):
    endpoint = value.get("endpoint")
    keys = value.get("keys")
    if not endpoint_ok(endpoint) or not isinstance(keys, dict):
        raise ValueError("subscription")
    public = decode64(keys.get("p256dh"), 65)
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public)
    decode64(keys.get("auth"), 16)
    return {"endpoint": endpoint, "keys": {k: keys[k] for k in ("p256dh", "auth")}}


def candidate(war, clan_tag, now):
    if war.get("state") != "inWar":
        return None
    end_raw = war.get("endTime")
    side = war.get("clan") or {}
    opponent = (war.get("opponent") or {}).get("tag")
    members, size, per = side.get("members"), war.get("teamSize"), war.get("attacksPerMember")
    if side.get("tag") != clan_tag or not isinstance(opponent, str) or not re.fullmatch(r"#[A-Z0-9]{2,20}", opponent):
        return None
    if type(size) is not int or not 1 <= size <= 50 or type(per) is not int or per != 2:
        return None
    if not isinstance(members, list) or len(members) != size:
        return None
    try:
        end = datetime.strptime(end_raw, "%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    seconds = int((end - now).total_seconds())
    if not 0 < seconds <= 7200:
        return None
    if any(not isinstance(m, dict) or not isinstance(m.get("tag"), str)
           or not isinstance(m.get("attacks", []), list) or len(m.get("attacks", [])) > per for m in members):
        return None
    if len({m["tag"] for m in members}) != size:
        return None
    left = sum(per - len(m.get("attacks", [])) for m in members)
    if not left:
        return None
    return end_raw + ":" + opponent, seconds


def clock_authorized(header):
    if not header.startswith("Bearer ") or len(header) > 12000:
        return False
    try:
        token = header[7:]
        expected = {"repository_id": REPOSITORY_ID, "workflow_ref": WORKFLOW,
                    "ref": "refs/heads/main", "event_name": "schedule"}
        claims = jwt.decode(token, options={"verify_signature": False})
        if any(claims.get(k) != v for k, v in expected.items()):
            return False
        key = JWKS.get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=AUDIENCE,
                            issuer=ISSUER, options={"require": ["exp", "iat", "nbf"]}, leeway=10)
        return all(claims.get(k) == v for k, v in expected.items())
    except (jwt.PyJWTError, ValueError, TypeError, OSError):
        return False


def init(conn):
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (511620391,))
    conn.execute("CREATE TABLE IF NOT EXISTS wt_war_push_key (id boolean PRIMARY KEY CHECK(id), pem text NOT NULL)")
    conn.execute("""CREATE TABLE IF NOT EXISTS wt_war_push_device (
        endpoint text PRIMARY KEY, chief text NOT NULL, info jsonb NOT NULL, last_war text,
        updated timestamptz)""")


def private_key(conn):
    row = conn.execute("SELECT pem FROM wt_war_push_key WHERE id").fetchone()
    if row:
        return row[0]
    pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode("ascii")
    conn.execute("INSERT INTO wt_war_push_key (id,pem) VALUES (true,%s)", (pem,))
    return pem


class PushSession(requests.Session):
    def post(self, url, *args, **kwargs):
        if not endpoint_ok(url):
            raise ValueError("push service")
        kwargs["allow_redirects"] = False
        return super().post(url, *args, **kwargs)


def send(info, pem, *, ttl, test=False):
    from py_vapid import Vapid
    body = ("Cette notification confirme que les alertes fonctionnent."
            if test else "Il reste des attaques à faire avant la fin de la guerre.")
    with PushSession() as transport:
        try:
            result = webpush(
                info, data=json.dumps({"body": body, "test": test}),
                vapid_private_key=Vapid.from_pem(pem.encode("ascii")),
                vapid_claims={"sub": "https://wars-team.onrender.com/"},
                timeout=(3, 4), ttl=ttl, requests_session=transport)
            return result.status_code if result is not None else 502
        except WebPushException as error:
            return error.response.status_code if error.response is not None else 502
        except (requests.RequestException, ValueError):
            return 502


def register(app, auth, db, api, clanpath, tag):
    @app.get("/war-push/key")
    @auth
    def war_push_key():
        with db() as conn:
            init(conn)
            pem = private_key(conn)
        key = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
        point = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        return jsonify(publicKey=base64.urlsafe_b64encode(point).decode("ascii").rstrip("="))

    @app.post("/war-push/device")
    @auth
    def war_push_device():
        csrf = session.get("csrf")
        if (not csrf or request.headers.get("Sec-Fetch-Site") == "cross-site"
                or not hmac.compare_digest(csrf.encode(), request.headers.get("X-CSRF-Token", "").encode())):
            abort(403)
        if request.content_length is None or not 0 < request.content_length <= 4096:
            abort(400)
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not endpoint_ok(data.get("endpoint")):
            abort(400)
        action, endpoint, chief = data.get("action"), data["endpoint"], session["username"]
        if action not in ("subscribe", "stop", "test", "status"):
            abort(400)
        with db() as conn:
            init(conn)
            row = conn.execute("SELECT chief,info,updated FROM wt_war_push_device WHERE endpoint=%s", (endpoint,)).fetchone()
            if action == "status":
                return jsonify(active=bool(row and row[0] == chief))
            if action == "subscribe":
                try:
                    info = subscription(data)
                except (TypeError, ValueError):
                    abort(400)
                if row and row[0] != chief:
                    abort(409)
                if not row and (conn.execute("SELECT count(*) FROM wt_war_push_device WHERE chief=%s", (chief,)).fetchone()[0] >= 4
                                or conn.execute("SELECT count(*) FROM wt_war_push_device").fetchone()[0] >= 16):
                    abort(429)
                conn.execute("""INSERT INTO wt_war_push_device(endpoint,chief,info)
                    VALUES(%s,%s,%s) ON CONFLICT(endpoint) DO UPDATE SET info=EXCLUDED.info""",
                             (endpoint, chief, Jsonb(info)))
                return jsonify(active=True)
            if not row or row[0] != chief:
                return jsonify(active=False), 404
            if action == "stop":
                conn.execute("DELETE FROM wt_war_push_device WHERE endpoint=%s", (endpoint,))
                return jsonify(active=False)
            if row[2] and (datetime.now(timezone.utc) - row[2]).total_seconds() < 15:
                return jsonify(retry=True), 429
            conn.execute("UPDATE wt_war_push_device SET updated=now() WHERE endpoint=%s", (endpoint,))
            pem = private_key(conn)
        result = send(row[1], pem, ttl=90, test=True)
        if result in (404, 410):
            with db() as conn:
                conn.execute("DELETE FROM wt_war_push_device WHERE endpoint=%s AND chief=%s", (endpoint, chief))
        return jsonify(sent=200 <= result < 300), (200 if 200 <= result < 300 else 502)

    @app.post("/internal/war-push")
    def war_push_tick():
        if not clock_authorized(request.headers.get("Authorization", "")):
            abort(403)
        with db() as conn:
            init(conn)
            if not conn.execute("SELECT 1 FROM wt_war_push_device LIMIT 1").fetchone():
                return "", 204
        war, error = api(clanpath("/currentwar"), force=True)
        if error:
            return "", 503
        reminder = candidate(war, tag, datetime.now(timezone.utc))
        if reminder is None:
            return "", 204
        event, ttl = reminder
        with db() as conn:
            init(conn)
            pem = private_key(conn)
            # A committed claim before network IO avoids issuing duplicate alerts.
            pending = conn.execute("""UPDATE wt_war_push_device SET last_war=%s
                WHERE last_war IS DISTINCT FROM %s RETURNING endpoint,info""", (event, event)).fetchall()
        # Bounded concurrent delivery keeps this within the web worker timeout.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as pool:
            codes = list(pool.map(lambda row: send(row[1], pem, ttl=ttl), pending))
        expired = [(row[0],) for row, code in zip(pending, codes) if code in (404, 410)]
        if expired:
            with db() as conn:
                conn.cursor().executemany("DELETE FROM wt_war_push_device WHERE endpoint=%s", expired)
        return jsonify(selected=len(pending), accepted=sum(200 <= c < 300 for c in codes))
