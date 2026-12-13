from datetime import datetime, timedelta

from flask import (
    Blueprint,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import or_

from app.extensions import db
from app.logging_db import registrar_log
from app.models import LogSistema, Usuario
from app.security import admin_required
from app.utils import parse_date, parse_int, truthy

bp = Blueprint("configuracion", __name__, url_prefix="/configuracion")

ROLES = ("admin", "operador")
NIVELES = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
PER_PAGE_OPTIONS = (25, 50, 100, 200)


@bp.route("/")
@login_required
@admin_required
def index():
    return redirect(url_for("configuracion.logs"))


@bp.route("/logs")
@login_required
@admin_required
def logs():
    nivel = (request.args.get("nivel") or "").upper()
    if nivel not in NIVELES:
        nivel = ""
    q = (request.args.get("q") or "").strip()
    desde = parse_date(request.args.get("desde"))
    hasta = parse_date(request.args.get("hasta"))
    page = max(parse_int(request.args.get("page"), 1) or 1, 1)
    per_page = parse_int(request.args.get("per_page"), 50)
    if per_page not in PER_PAGE_OPTIONS:
        per_page = 50

    query = LogSistema.query
    if nivel:
        query = query.filter(LogSistema.nivel == nivel)
    if desde:
        query = query.filter(LogSistema.fecha >= datetime.combine(desde, datetime.min.time()))
    if hasta:
        query = query.filter(
            LogSistema.fecha
            <= datetime.combine(hasta, datetime.max.time())
        )
    if q:
        like = f"%{q}%"
        query = query.filter(
            or_(
                LogSistema.mensaje.ilike(like),
                LogSistema.logger.ilike(like),
                LogSistema.ruta.ilike(like),
                LogSistema.usuario.ilike(like),
            )
        )

    pagination = query.order_by(
        LogSistema.fecha.desc(), LogSistema.id.desc()
    ).paginate(page=page, per_page=per_page, error_out=False)

    return render_template(
        "configuracion/logs.html",
        pagination=pagination,
        items=pagination.items,
        niveles=NIVELES,
        nivel=nivel,
        q=q,
        desde=desde,
        hasta=hasta,
        per_page=per_page,
        per_page_options=PER_PAGE_OPTIONS,
    )


@bp.route("/logs/limpiar", methods=["POST"])
@login_required
@admin_required
def logs_limpiar():
    dias = parse_int(request.form.get("dias"), 30)
    if dias is None or dias < 0:
        dias = 30
    query = LogSistema.query
    if dias > 0:
        cutoff = datetime.utcnow() - timedelta(days=dias)
        query = query.filter(LogSistema.fecha < cutoff)
    eliminados = query.delete(synchronize_session=False)
    db.session.commit()
    registrar_log(
        "INFO",
        f"Logs eliminados: {eliminados} (días={dias})",
        logger="configuracion",
    )
    flash(f"Logs eliminados: {eliminados}.", "success")
    return redirect(url_for("configuracion.logs"))


@bp.route("/usuarios")
@login_required
@admin_required
def usuarios():
    items = Usuario.query.order_by(Usuario.username).all()
    return render_template(
        "configuracion/usuarios_index.html",
        usuarios=items,
    )


def _validar_admin_restante(usuario, nuevo_rol, nuevo_activo):
    if usuario.rol != "admin" or not usuario.activo:
        return True
    if nuevo_rol == "admin" and nuevo_activo:
        return True
    otros = Usuario.query.filter(
        Usuario.id != usuario.id,
        Usuario.rol == "admin",
        Usuario.activo.is_(True),
    ).count()
    if otros == 0:
        flash("No puedes dejar la aplicación sin un administrador activo.", "danger")
        return False
    return True


def _usuario_from_form(usuario, crear):
    username = (request.form.get("username") or "").strip()
    nombre = (request.form.get("nombre") or "").strip()
    rol = request.form.get("rol") or "operador"
    activo = truthy(request.form.get("activo"))
    password = request.form.get("password") or ""
    password_confirm = request.form.get("password_confirm") or ""

    if not username:
        flash("El usuario es obligatorio.", "danger")
        return False
    if not nombre:
        flash("El nombre es obligatorio.", "danger")
        return False
    if rol not in ROLES:
        flash("El rol seleccionado no es válido.", "danger")
        return False

    existente = Usuario.query.filter_by(username=username).first()
    if existente is not None and existente.id != usuario.id:
        flash("Ya existe un usuario con ese nombre.", "danger")
        return False

    if crear and not password:
        flash("La contraseña es obligatoria para un usuario nuevo.", "danger")
        return False
    if password:
        if len(password) < 6:
            flash("La contraseña debe tener al menos 6 caracteres.", "danger")
            return False
        if password != password_confirm:
            flash("Las contraseñas no coinciden.", "danger")
            return False

    if usuario.id is not None and usuario.id == current_user.id:
        if not activo:
            flash("No puedes desactivar tu propio usuario.", "danger")
            return False
        if not _validar_admin_restante(usuario, rol, activo):
            return False
    elif usuario.id is not None:
        if not _validar_admin_restante(usuario, rol, activo):
            return False

    usuario.username = username
    usuario.nombre = nombre
    usuario.rol = rol
    usuario.activo = activo
    if password:
        usuario.set_password(password)
    return True


@bp.route("/usuarios/nuevo", methods=["GET", "POST"])
@login_required
@admin_required
def usuario_nuevo():
    usuario = Usuario(rol="operador", activo=True)
    if request.method == "POST":
        if _usuario_from_form(usuario, crear=True):
            db.session.add(usuario)
            db.session.commit()
            registrar_log(
                "INFO",
                f"Usuario creado: {usuario.username} ({usuario.rol})",
                logger="configuracion",
            )
            flash("Usuario creado.", "success")
            return redirect(url_for("configuracion.usuarios"))
    return render_template(
        "configuracion/usuario_form.html",
        usuario=usuario,
        roles=ROLES,
        crear=True,
    )


@bp.route("/usuarios/<int:id>/editar", methods=["GET", "POST"])
@login_required
@admin_required
def usuario_editar(id):
    usuario = db.get_or_404(Usuario, id)
    if request.method == "POST":
        if _usuario_from_form(usuario, crear=False):
            db.session.commit()
            registrar_log(
                "INFO",
                f"Usuario actualizado: {usuario.username} ({usuario.rol}, activo={usuario.activo})",
                logger="configuracion",
            )
            flash("Usuario actualizado.", "success")
            return redirect(url_for("configuracion.usuarios"))
    return render_template(
        "configuracion/usuario_form.html",
        usuario=usuario,
        roles=ROLES,
        crear=False,
    )


@bp.route("/usuarios/<int:id>/eliminar", methods=["POST"])
@login_required
@admin_required
def usuario_eliminar(id):
    usuario = db.get_or_404(Usuario, id)
    if usuario.id == current_user.id:
        flash("No puedes eliminar tu propio usuario.", "danger")
        return redirect(url_for("configuracion.usuarios"))
    if usuario.rol == "admin" and usuario.activo:
        otros = Usuario.query.filter(
            Usuario.id != usuario.id,
            Usuario.rol == "admin",
            Usuario.activo.is_(True),
        ).count()
        if otros == 0:
            flash(
                "No puedes eliminar al último administrador activo.", "danger"
            )
            return redirect(url_for("configuracion.usuarios"))
    username = usuario.username
    db.session.delete(usuario)
    db.session.commit()
    registrar_log(
        "INFO", f"Usuario eliminado: {username}", logger="configuracion"
    )
    flash("Usuario eliminado.", "success")
    return redirect(url_for("configuracion.usuarios"))


@bp.route("/permisos")
@login_required
@admin_required
def permisos():
    return render_template("configuracion/permisos.html", roles=ROLES)
