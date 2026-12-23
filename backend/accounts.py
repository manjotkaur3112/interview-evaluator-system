"""Accounts and roles: student / proctor. Signed-cookie sessions, hashed passwords.

Proctor sign-up needs the PROCTOR_CODE (env var) so students cannot promote themselves.
"""
from __future__ import annotations

import os
import re
import sqlite3
from functools import wraps

from flask import g, jsonify, redirect, render_template, request, session

USERNAME = re.compile(r"^[a-z0-9._-]{3,32}$")
REG_NO = re.compile(r"^[A-Za-z0-9/_-]{3,20}$")
DEFAULT_PROCTOR_CODE = "proctor123"


def public_user(u: dict | None) -> dict | None:
    if not u:
        return None
    return {k: u[k] for k in ("id", "username", "name", "role", "reg_no", "section", "program")}


def init_auth(app, db, error, limited):
    """Register auth routes. Returns (current_user, login_required)."""
    from werkzeug.security import check_password_hash, generate_password_hash

    proctor_code = os.getenv("PROCTOR_CODE", DEFAULT_PROCTOR_CODE)

    def current_user() -> dict | None:
        if "user" not in g:
            uid = session.get("uid")
            g.user = db.get_user(uid) if uid else None
        return g.user

    def login_required(role: str | None = None, page: bool = False):
        def deco(fn):
            @wraps(fn)
            def wrapper(*a, **kw):
                u = current_user()
                if u is None:
                    return redirect("/login?next=" + request.path) if page else error("Please sign in.", 401)
                if role and u["role"] != role:
                    return redirect("/") if page else error(f"This needs a {role} account.", 403)
                return fn(*a, **kw)
            return wrapper
        return deco

    def clean(v, n=80) -> str:
        return re.sub(r"\s+", " ", str(v or "")).strip()[:n]

    @app.post("/api/auth/register")
    def register():
        ip = request.remote_addr or "?"
        if limited("register:" + ip, 10, 3600):
            return error("Too many sign-ups from this network. Try again later.", 429)
        d = request.get_json(silent=True) or {}
        username, name, role = clean(d.get("username"), 32).lower(), clean(d.get("name")), d.get("role")
        password = str(d.get("password") or "")
        if role not in ("student", "proctor"):
            return error("Choose a role: student or proctor.")
        if not USERNAME.match(username):
            return error("Username: 3-32 characters, lowercase letters, digits, dot, dash or underscore.")
        if len(name) < 2:
            return error("Enter your full name.")
        if not 8 <= len(password) <= 128:
            return error("Password must be 8 to 128 characters.")
        reg_no = section = program = None
        if role == "student":
            reg_no, section, program = clean(d.get("reg_no"), 20), clean(d.get("section"), 20), clean(d.get("program"), 40)
            if not REG_NO.match(reg_no):
                return error("Enter your registration number (3-20 letters, digits, / or -).")
            if not section:
                return error("Enter your section.")
        elif str(d.get("proctor_code") or "") != proctor_code:
            return error("That proctor access code is not correct.", 403)
        try:
            uid = db.create_user(username, name, role, generate_password_hash(password), reg_no, section, program)
        except sqlite3.IntegrityError:
            return error("That username is already taken.", 409)
        session.clear(); session["uid"] = uid; session.permanent = True
        g.pop("user", None)
        return jsonify({"user": public_user(db.get_user(uid))}), 201

    @app.post("/api/auth/login")
    def login():
        ip = request.remote_addr or "?"
        if limited("login:" + ip, 10, 300):
            return error("Too many sign-in attempts. Wait a few minutes.", 429)
        d = request.get_json(silent=True) or {}
        u = db.get_user_by_username(clean(d.get("username"), 32).lower())
        if not u or not check_password_hash(u["password_hash"], str(d.get("password") or "")):
            return error("Wrong username or password.", 401)
        session.clear(); session["uid"] = u["id"]; session.permanent = True
        return jsonify({"user": public_user(u)})

    @app.post("/api/auth/logout")
    def logout():
        session.clear()
        return jsonify({"ok": True})

    @app.get("/api/auth/me")
    def me():
        return jsonify({"user": public_user(current_user())})

    @app.get("/login")
    def login_page():
        u = current_user()
        if u:
            return redirect("/proctor" if u["role"] == "proctor" else "/")
        return render_template("auth.html")

    return current_user, login_required
