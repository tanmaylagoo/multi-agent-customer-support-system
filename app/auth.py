"""Login, signup and sessions on the app's own PostgreSQL database.

Passwords are hashed with scrypt (Python standard library). A session is a random token kept
in an HttpOnly cookie; only its SHA-256 hash is stored, so a database leak exposes no sessions.
"""
import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request, Response

from app import db
from app.config import settings

COOKIE = 'session'
SESSION_DAYS = 7
EMAIL_RE = re.compile(r'^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$')
_N, _R, _P = 2 ** 14, 8, 1


def _b64(b):
    return base64.b64encode(b).decode()


def hash_password(password):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f'scrypt${_N}${_R}${_P}${_b64(salt)}${_b64(h)}'


def verify_password(password, stored):
    try:
        _, n, r, p, salt, h = stored.split('$')
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(base64.b64decode(h)))
        return hmac.compare_digest(got, base64.b64decode(h))
    except (ValueError, TypeError):
        return False


# Checked when the email is unknown, so a wrong email takes as long as a wrong password.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def normalize_email(email):
    return email.strip().lower()


def validate_signup(name, email, password):
    if not 1 <= len(name.strip()) <= 60:
        raise HTTPException(400, 'Name must be 1 to 60 characters.')
    if not EMAIL_RE.match(email):
        raise HTTPException(400, 'Enter a valid email address.')
    if not 8 <= len(password) <= 128:
        raise HTTPException(400, 'Password must be 8 to 128 characters.')


# ---------- brute-force protection (per IP and email, in memory) ----------

_failures: dict[tuple[str, str], list[float]] = {}
_flock = threading.Lock()
MAX_FAILURES, WINDOW = 5, 15 * 60


def check_rate(ip, email):
    with _flock:
        recent = [t for t in _failures.get((ip, email), []) if time.time() - t < WINDOW]
        _failures[(ip, email)] = recent
        if len(recent) >= MAX_FAILURES:
            raise HTTPException(429, 'Too many failed attempts. Try again in 15 minutes.')


def record_failure(ip, email):
    with _flock:
        _failures.setdefault((ip, email), []).append(time.time())


def clear_failures(ip, email):
    with _flock:
        _failures.pop((ip, email), None)


# ---------- sessions ----------

def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(response: Response, user_id):
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)
    db.create_session(_token_hash(token), user_id, expires)
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
                        samesite='lax', secure=settings.cookie_secure, path='/')


def end_session(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    if token:
        db.delete_session(_token_hash(token))
    response.delete_cookie(COOKIE, path='/')


def current_user(request: Request):
    token = request.cookies.get(COOKIE)
    user = db.session_user(_token_hash(token)) if token else None
    if not user:
        raise HTTPException(401, 'Please log in.')
    return user


def require_support(user=Depends(current_user)):
    if user['role'] != 'support':
        raise HTTPException(403, 'Support agents only.')
    return user


def public_user(user):
    return {'id': user['id'], 'name': user['name'], 'email': user['email'],
            'role': user['role'], 'customer': user['customer']}


def memory_key(user_id):
    """Facts and semantic memories are stored per user, shared by all their conversations."""
    return f'user:{user_id}'


def order_scope(user):
    """None lets support see every order; customers see only their own ('' = none)."""
    return None if user['role'] == 'support' else (user['customer'] or '')


def ensure_support_account():
    """Create the support login from SUPPORT_EMAIL / SUPPORT_PASSWORD in .env, if missing."""
    if not (settings.support_email and settings.support_password):
        return
    email = normalize_email(settings.support_email)
    if not db.get_user_by_email(email):
        db.create_user(email, settings.support_name, hash_password(settings.support_password),
                       role='support', link_demo_customer=False)
