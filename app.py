from __future__ import annotations

import json
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests
from flask import Flask, abort, jsonify, redirect, request, send_file, session, url_for


BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = Path(os.environ.get("DATABASE_PATH", BASE_DIR / "data" / "app.sqlite3"))
GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_API_URL = "https://api.github.com"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_connection() -> sqlite3.Connection:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db() -> None:
    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              github_id INTEGER NOT NULL UNIQUE,
              login TEXT NOT NULL,
              name TEXT,
              email TEXT,
              avatar_url TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_state (
              user_id INTEGER PRIMARY KEY,
              calculator_state TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            """
        )


def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        abort(500, description=f"Missing required environment variable: {name}")
    return value


def external_url(endpoint: str, **values: Any) -> str:
    base_url = os.environ.get("APP_BASE_URL")
    path = url_for(endpoint, **values)
    if base_url:
        return f"{base_url.rstrip('/')}{path}"
    return url_for(endpoint, _external=True, **values)


def fetch_github_user(access_token: str) -> dict[str, Any]:
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {access_token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    user_response = requests.get(f"{GITHUB_API_URL}/user", headers=headers, timeout=10)
    user_response.raise_for_status()
    user = user_response.json()

    email = user.get("email")
    if not email:
        emails_response = requests.get(f"{GITHUB_API_URL}/user/emails", headers=headers, timeout=10)
        emails_response.raise_for_status()
        emails = emails_response.json()
        primary = next((item for item in emails if item.get("primary") and item.get("verified")), None)
        verified = next((item for item in emails if item.get("verified")), None)
        email = (primary or verified or {}).get("email")

    return {
        "github_id": user["id"],
        "login": user["login"],
        "name": user.get("name"),
        "email": email,
        "avatar_url": user.get("avatar_url"),
    }


def upsert_user(profile: dict[str, Any]) -> int:
    now = utc_now()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO users (github_id, login, name, email, avatar_url, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(github_id) DO UPDATE SET
              login = excluded.login,
              name = excluded.name,
              email = excluded.email,
              avatar_url = excluded.avatar_url,
              updated_at = excluded.updated_at
            """,
            (
                profile["github_id"],
                profile["login"],
                profile.get("name"),
                profile.get("email"),
                profile.get("avatar_url"),
                now,
                now,
            ),
        )
        row = conn.execute("SELECT id FROM users WHERE github_id = ?", (profile["github_id"],)).fetchone()
        if row is None:
            raise RuntimeError("GitHub user upsert failed")
        return int(row["id"])


def current_user() -> dict[str, Any] | None:
    user_id = session.get("user_id")
    if not user_id:
        return None

    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT id, github_id, login, name, email, avatar_url
            FROM users
            WHERE id = ?
            """,
            (user_id,),
        ).fetchone()

    return dict(row) if row else None


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user is None:
            return jsonify({"error": "authentication_required"}), 401
        return view(user, *args, **kwargs)

    return wrapped


def create_app() -> Flask:
    app = Flask(__name__)
    app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-change-me")
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true",
    )
    init_db()

    @app.get("/")
    def index():
        return send_file(BASE_DIR / "index.html")

    @app.get("/healthz")
    def healthz():
        return jsonify({"ok": True})

    @app.get("/auth/github")
    def github_login():
        client_id = required_env("GITHUB_CLIENT_ID")
        state = secrets.token_urlsafe(32)
        session["oauth_state"] = state
        params = urlencode(
            {
                "client_id": client_id,
                "redirect_uri": external_url("github_callback"),
                "scope": "read:user user:email",
                "state": state,
            }
        )
        return redirect(f"{GITHUB_AUTHORIZE_URL}?{params}")

    @app.get("/auth/github/callback")
    def github_callback():
        expected_state = session.pop("oauth_state", None)
        returned_state = request.args.get("state")
        code = request.args.get("code")

        if not expected_state or returned_state != expected_state:
            abort(400, description="Invalid OAuth state")
        if not code:
            abort(400, description="Missing OAuth code")

        token_response = requests.post(
            GITHUB_TOKEN_URL,
            headers={"Accept": "application/json"},
            data={
                "client_id": required_env("GITHUB_CLIENT_ID"),
                "client_secret": required_env("GITHUB_CLIENT_SECRET"),
                "code": code,
                "redirect_uri": external_url("github_callback"),
            },
            timeout=10,
        )
        token_response.raise_for_status()
        token_payload = token_response.json()
        access_token = token_payload.get("access_token")
        if not access_token:
            abort(400, description="GitHub did not return an access token")

        profile = fetch_github_user(access_token)
        user_id = upsert_user(profile)
        session.clear()
        session["user_id"] = user_id
        return redirect(url_for("index"))

    @app.post("/logout")
    def logout():
        session.clear()
        return jsonify({"ok": True})

    @app.get("/api/me")
    def api_me():
        user = current_user()
        return jsonify({"authenticated": user is not None, "user": user})

    @app.get("/api/state")
    @login_required
    def api_get_state(user: dict[str, Any]):
        with get_connection() as conn:
            row = conn.execute(
                "SELECT calculator_state, updated_at FROM user_state WHERE user_id = ?",
                (user["id"],),
            ).fetchone()

        if row is None:
            return jsonify({"state": None, "updated_at": None})

        return jsonify(
            {
                "state": json.loads(row["calculator_state"]),
                "updated_at": row["updated_at"],
            }
        )

    @app.put("/api/state")
    @login_required
    def api_put_state(user: dict[str, Any]):
        payload = request.get_json(silent=True) or {}
        state = payload.get("state")
        if not isinstance(state, dict):
            return jsonify({"error": "state_must_be_object"}), 400

        serialized = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
        if len(serialized.encode("utf-8")) > 32768:
            return jsonify({"error": "state_too_large"}), 413

        now = utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO user_state (user_id, calculator_state, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                  calculator_state = excluded.calculator_state,
                  updated_at = excluded.updated_at
                """,
                (user["id"], serialized, now),
            )

        return jsonify({"ok": True, "updated_at": now})

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port)
