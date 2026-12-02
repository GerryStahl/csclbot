"""Keeping bots away from the hosted app, and counting what visitors cost.

Layers (each cheap, none needs an account):
  1. A visitor must press "I agree and continue" on the entry page (a human action) and, when
     Cloudflare Turnstile is configured, pass its challenge (usually invisible). The server then
     issues a signed session token that is valid for a few hours and tied to the visitor's address.
  2. Every question must carry that token, an empty honeypot field, and arrive at least
     MIN_SECONDS after the token was issued (scripts that fire at once fail).
  3. A global limit on questions per minute across all visitors, on top of the per-visitor
     limits in src/limits.py, so a swarm of addresses cannot drain the daily budget.

Turnstile is optional for local use: without CSCLBOT_TURNSTILE_SECRET the gate only checks the
agreement, and /api/state says so.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import deque

import httpx

from usage_log import _salt

TURNSTILE_SITE_KEY = os.environ.get("CSCLBOT_TURNSTILE_SITE_KEY", "")
TURNSTILE_SECRET = os.environ.get("CSCLBOT_TURNSTILE_SECRET", "")
TURNSTILE_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TOKEN_HOURS = float(os.environ.get("CSCLBOT_TOKEN_HOURS", "6"))
MIN_SECONDS = float(os.environ.get("CSCLBOT_MIN_SECONDS", "2"))
GLOBAL_PER_MINUTE = int(os.environ.get("CSCLBOT_GLOBAL_PER_MINUTE", "20"))


def _sign(payload: str) -> str:
    return hmac.new(_salt().encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]


def issue_token(visitor: str, now: float | None = None) -> str:
    issued = int(now if now is not None else time.time())
    payload = f"{issued}.{visitor}.{secrets.token_hex(4)}"  # the nonce makes every session's token (and its memory key) unique
    return f"{payload}.{_sign(payload)}"


def check_token(token: str, visitor: str, now: float | None = None) -> str | None:
    """None if the token is good, else the reason it is refused."""
    parts = (token or "").split(".")
    if len(parts) != 4 or not parts[0].isdigit():
        return "missing or malformed session token"
    issued, who, nonce, signature = int(parts[0]), parts[1], parts[2], parts[3]
    if not hmac.compare_digest(signature, _sign(f"{issued}.{who}.{nonce}")):
        return "bad signature"
    if who != visitor:
        return "token belongs to another address"
    age = (now if now is not None else time.time()) - issued
    if age > TOKEN_HOURS * 3600:
        return "session expired"
    if age < MIN_SECONDS:
        return "too fast"
    return None


def verify_turnstile(response: str, ip: str) -> bool:
    """True if Cloudflare confirms the challenge response (or Turnstile is not configured)."""
    if not TURNSTILE_SECRET:
        return True
    if not response:
        return False
    try:
        reply = httpx.post(TURNSTILE_URL, data={"secret": TURNSTILE_SECRET, "response": response, "remoteip": ip}, timeout=10)
        return bool(reply.json().get("success"))
    except (httpx.HTTPError, ValueError):
        return False


class GlobalLimit:
    """At most `per_minute` questions in any 60 seconds, from everybody."""

    def __init__(self, per_minute: int = GLOBAL_PER_MINUTE):
        self.per_minute, self.hits, self.lock = per_minute, deque(), threading.Lock()

    def allow(self, now: float | None = None) -> bool:
        now = now if now is not None else time.time()
        with self.lock:
            while self.hits and now - self.hits[0] > 60:
                self.hits.popleft()
            if len(self.hits) >= self.per_minute:
                return False
            self.hits.append(now)
            return True
