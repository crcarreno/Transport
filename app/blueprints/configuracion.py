from datetime import datetime, timedelta

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import or_
from werkzeug.utils import secure_filename

from app.backup import (
    BackupError,
    bloqueo_restauracion,
    carpeta_respaldos,
    crear_respaldo,
    eliminar_respaldo as borrar_archivo_respaldo,
    listar_respaldos,
    restaurar_respaldo,
)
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


def _nombres_respaldos():
    return {item["name"] for item in listar_respaldos()}


def _error_respaldo(error):
    current_app.logger.exception("Error de respaldo/restauración")
    registrar_log("ERROR", f"Respaldo/restauración: {error}", logger="configuracion")
    flash(str(error), "danger")


@bp.route("/backups")
@login_required
@admin_required
def backups():
    return render_template(
        "configuracion/backups.html",
        respaldos=listar_respaldos(),
        max_upload_mb=max(
            1, int(current_app.config.get("MAX_CONTENT_LENGTH", 0)) // (1024 * 1024)
        ),
    )


@bp.route("/backups/crear", methods=["POST"])
@login_required
@admin_required
def backup_crear():
    try:
        path = crear_respaldo()
        registrar_log(
            "INFO",
            f"Respaldo de base de datos creado: {path.name}",
            logger="configuracion",
        )
        flash(
            f"Respaldo creado: {path.name}. Puede descargarlo desde la lista.",
            "success",
        )
    except BackupError as error:
        _error_respaldo(error)
    return redirect(url_for("configuracion.backups"))


@bp.route("/backups/<name>/descargar")
@login_required
@admin_required
def backup_descargar(name):
    if name not in _nombres_respaldos():
        abort(404)
    return send_from_directory(
        str(carpeta_respaldos()),
        name,
        as_attachment=True,
        download_name=name,
    )


@bp.route("/backups/<name>/restaurar", methods=["POST"])
@login_required
@admin_required
def backup_restaurar(name):
    if name not in _nombres_respaldos():
        abort(404)
    if (request.form.get("confirmacion") or "").strip().upper() != "RESTAURAR":
        flash("Escriba RESTAURAR para confirmar la restauración.", "danger")
        return redirect(url_for("configuracion.backups"))

    try:
        with bloqueo_restauracion():
            safety = restaurar_respaldo(carpeta_respaldos() / name)
        registrar_log(
            "WARNING",
            f"Base de datos restaurada desde {name}. Seguridad: {safety.name}",
            logger="configuracion",
        )
        flash(
            f"Restauración completada desde {name}. Se creó el respaldo de "
            f"seguridad {safety.name}. Reinicie el servicio para descartar "
            "conexiones antiguas.",
            "warning",
        )
    except BackupError as error:
        _error_respaldo(error)
    return redirect(url_for("configuracion.backups"))


@bp.route("/backups/restaurar-subir", methods=["POST"])
@login_required
@admin_required
def backup_restaurar_subir():
    if (request.form.get("confirmacion") or "").strip().upper() != "RESTAURAR":
        flash("Escriba RESTAURAR para confirmar la restauración.", "danger")
        return redirect(url_for("configuracion.backups"))

    archivo = request.files.get("archivo")
    if archivo is None or not archivo.filename:
        flash("Seleccione un archivo .sql o .sql.gz.", "danger")
        return redirect(url_for("configuracion.backups"))

    nombre = secure_filename(archivo.filename)
    if not (nombre.lower().endswith(".sql") or nombre.lower().endswith(".sql.gz")):
        flash("El archivo debe ser .sql o .sql.gz.", "danger")
        return redirect(url_for("configuracion.backups"))

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    destino = carpeta_respaldos() / f"subido_{stamp}_{nombre}"
    try:
        archivo.save(destino)
    except OSError as error:
        _error_respaldo(BackupError(f"No se pudo guardar el archivo: {error}"))
        return redirect(url_for("configuracion.backups"))

    try:
        with bloqueo_restauracion():
            safety = restaurar_respaldo(destino)
        registrar_log(
            "WARNING",
            f"Base de datos restaurada desde archivo subido {destino.name}. "
            f"Seguridad: {safety.name}",
            logger="configuracion",
        )
        flash(
            f"Restauración completada desde {destino.name}. Se creó el respaldo "
            f"de seguridad {safety.name}. Reinicie el servicio para descartar "
            "conexiones antiguas.",
            "warning",
        )
    except BackupError as error:
        _error_respaldo(error)
    return redirect(url_for("configuracion.backups"))


@bp.route("/backups/<name>/eliminar", methods=["POST"])
@login_required
@admin_required
def backup_eliminar(name):
    try:
        borrar_archivo_respaldo(name)
        registrar_log(
            "INFO", f"Respaldo eliminado: {name}", logger="configuracion"
        )
        flash("Respaldo eliminado.", "success")
    except BackupError as error:
        _error_respaldo(error)
    return redirect(url_for("configuracion.backups"))
