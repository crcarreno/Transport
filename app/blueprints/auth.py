from urllib.parse import urlparse

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_user, logout_user

from app.models import Usuario

bp = Blueprint("auth", __name__)


def _safe_next(target):
    if not target:
        return None
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc:
        return None
    if not target.startswith("/"):
        return None
    return target


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        usuario = Usuario.query.filter_by(username=username).first()

        if usuario is None or not usuario.activo or not usuario.check_password(password):
            flash("Usuario o contraseña incorrectos.", "danger")
        else:
            login_user(usuario, remember=bool(request.form.get("remember")))
            target = _safe_next(request.args.get("next") or request.form.get("next"))
            return redirect(target or url_for("dashboard.index"))

    return render_template("auth/login.html")


@bp.route("/logout", methods=["GET", "POST"])
def logout():
    if current_user.is_authenticated:
        logout_user()
    flash("Sesión finalizada.", "info")
    return redirect(url_for("auth.login"))
