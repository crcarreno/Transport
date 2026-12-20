import os
import traceback

from flask import Flask, g, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from app.config import Config
from app.extensions import db, login_manager, migrate
from app.logging_db import registrar_log
from app.utils import (
    format_date,
    format_date_input,
    format_file_size,
    format_money,
    parse_date,
)
from app.version import get_version_info


def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)

    os.makedirs(app.instance_path, exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)
    migrate.init_app(app, db)

    login_manager.login_view = "auth.login"
    login_manager.login_message = "Debes iniciar sesión para continuar."
    login_manager.login_message_category = "warning"

    from app import models  # noqa: F401  (registra los modelos en el metadata)

    @login_manager.user_loader
    def load_user(user_id):
        try:
            return db.session.get(models.Usuario, int(user_id))
        except (TypeError, ValueError):
            return None

    from app.blueprints.api import bp as api_bp
    from app.blueprints.auth import bp as auth_bp
    from app.blueprints.balances import bp as balances_bp
    from app.blueprints.catalogos import bp as catalogos_bp
    from app.blueprints.configuracion import bp as configuracion_bp
    from app.blueprints.cuentas import bp as cuentas_bp
    from app.blueprints.dashboard import bp as dashboard_bp
    from app.blueprints.gastos import bp as gastos_bp
    from app.blueprints.reportes import bp as reportes_bp
    from app.blueprints.sri import bp as sri_bp
    from app.blueprints.sueldos import bp as sueldos_bp
    from app.blueprints.viajes import bp as viajes_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(catalogos_bp)
    app.register_blueprint(viajes_bp)
    app.register_blueprint(gastos_bp)
    app.register_blueprint(cuentas_bp)
    app.register_blueprint(balances_bp)
    app.register_blueprint(reportes_bp)
    app.register_blueprint(sueldos_bp)
    app.register_blueprint(configuracion_bp)
    app.register_blueprint(sri_bp)
    app.register_blueprint(api_bp)

    from app.cli import register_cli

    register_cli(app)

    app.jinja_env.filters["money"] = format_money
    app.jinja_env.filters["fecha"] = format_date
    app.jinja_env.filters["fecha_input"] = format_date_input
    app.jinja_env.globals["parse_date"] = parse_date
    app.jinja_env.globals["tamano_archivo"] = format_file_size

    @app.get("/version")
    def app_version():
        return jsonify(get_version_info())

    @app.errorhandler(403)
    def forbidden(error):
        return render_template("errors/403.html"), 403

    @app.errorhandler(404)
    def not_found(error):
        return render_template("errors/404.html"), 404

    @app.errorhandler(413)
    def request_entity_too_large(error):
        return render_template("errors/413.html"), 413

    def _registrar_error(error):
        if getattr(g, "_error_logged", False):
            return
        g._error_logged = True
        registrar_log(
            "ERROR",
            f"{type(error).__name__}: {error}",
            logger="app",
            ruta=request.path,
            metodo=request.method,
            traceback=traceback.format_exc(),
        )

    @app.errorhandler(500)
    def internal_error(error):
        _registrar_error(error)
        return render_template("errors/500.html"), 500

    @app.errorhandler(Exception)
    def unhandled_exception(error):
        if isinstance(error, HTTPException):
            return error
        _registrar_error(error)
        return render_template("errors/500.html"), 500

    return app
