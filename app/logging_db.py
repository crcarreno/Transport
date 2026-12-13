from flask import has_request_context, request
from flask_login import current_user

from app.extensions import db
from app.models import LogSistema


def registrar_log(
    nivel,
    mensaje,
    logger="app",
    ruta=None,
    metodo=None,
    usuario=None,
    ip=None,
    traceback=None,
):
    """Guarda un log en MySQL usando una conexión independiente.

    Nunca lanza excepciones: si la BD falla, el log se pierde silenciosamente
    para no romper la petición original.
    """
    try:
        if has_request_context():
            ruta = ruta or request.path
            metodo = metodo or request.method
            if ip is None:
                forwarded = request.headers.get("X-Forwarded-For", "")
                ip = (forwarded.split(",")[0].strip() if forwarded else None) or request.remote_addr
            if usuario is None:
                try:
                    if current_user.is_authenticated:
                        usuario = current_user.username
                except Exception:
                    usuario = None

        with db.engine.begin() as conn:
            conn.execute(
                LogSistema.__table__.insert().values(
                    nivel=str(nivel or "INFO").upper()[:20],
                    logger=(str(logger)[:100] if logger else None),
                    mensaje=str(mensaje),
                    ruta=(str(ruta)[:255] if ruta else None),
                    metodo=(str(metodo)[:10] if metodo else None),
                    usuario=(str(usuario)[:80] if usuario else None),
                    ip=(str(ip)[:45] if ip else None),
                    traceback=traceback,
                )
            )
    except Exception:
        pass
