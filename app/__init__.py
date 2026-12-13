import os

from flask import Flask

from app.config import Config
from app.extensions import db, login_manager, migrate
from app.utils import format_date, format_date_input, format_money, parse_date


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
    from app.blueprints.cuentas import bp as cuentas_bp
    from app.blueprints.dashboard import bp as dashboard_bp
    from app.blueprints.gastos import bp as gastos_bp
    from app.blueprints.reportes import bp as reportes_bp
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
    app.register_blueprint(api_bp)

    from app.cli import register_cli

    register_cli(app)

    app.jinja_env.filters["money"] = format_money
    app.jinja_env.filters["fecha"] = format_date
    app.jinja_env.filters["fecha_input"] = format_date_input
    app.jinja_env.globals["parse_date"] = parse_date

    return app
