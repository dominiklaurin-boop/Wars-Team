"""Personal account primitives. Not wired into production until access audit."""
import secrets
from werkzeug.security import generate_password_hash, check_password_hash

ADMIN_TAG = "#9GLRUP2PY"

def init_accounts(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS personal_accounts (
        tag text PRIMARY KEY,
        password_hash text NOT NULL,
        must_change boolean NOT NULL DEFAULT true,
        enabled boolean NOT NULL DEFAULT true,
        session_version bigint NOT NULL DEFAULT 1,
        updated_at timestamptz NOT NULL DEFAULT now()
    )""")

def temporary_password():
    return secrets.token_urlsafe(24)

def hash_password(password):
    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        raise ValueError("Le mot de passe doit contenir de 12 à 128 caractères.")
    return generate_password_hash(password, method="scrypt")

def verify_password(stored, password):
    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        return False
    try:
        return check_password_hash(stored, password)
    except (ValueError, TypeError):
        return False

def role_for(tag, clan_role):
    if tag == ADMIN_TAG:
        return "admin"
    return {"leader": "chef", "coLeader": "adjoint", "admin": "aine", "member": "membre"}.get(clan_role)
