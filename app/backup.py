"""Respaldos y restauración de la base de datos MySQL/MariaDB.

Los respaldos se generan con ``mysqldump`` y se guardan comprimidos en
``instance/backups``. La restauración usa ``mysql`` y crea un respaldo de
seguridad antes de tocar la base actual.
"""

from __future__ import annotations

import gzip
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

from flask import current_app
from sqlalchemy.engine import make_url

from app.extensions import db


class BackupError(RuntimeError):
    """Error controlado de respaldo/restauración."""


_BACKUP_NAME = re.compile(r"^[A-Za-z0-9_.-]+\.sql(?:\.gz)?$")
_HEADER_MARKERS = (
    b"CREATE TABLE",
    b"INSERT INTO",
    b"DROP TABLE",
    b"-- MySQL dump",
    b"-- MariaDB dump",
)
_DEFAULT_KEEP = 20


def _folder() -> Path:
    configured = current_app.config.get("BACKUP_FOLDER")
    folder = Path(configured) if configured else Path(current_app.instance_path) / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def carpeta_respaldos() -> Path:
    return _folder()


@contextmanager
def bloqueo_restauracion():
    lock = _folder() / ".restore.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as error:
        raise BackupError(
            "Ya hay una restauración en curso. Espere o elimine "
            "`instance/backups/.restore.lock` si quedó bloqueada."
        ) from error
    try:
        os.write(fd, str(os.getpid()).encode("ascii", errors="ignore"))
        os.close(fd)
        yield
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def _binary(name: str, config_key: str) -> str:
    configured = current_app.config.get(config_key)
    if configured:
        return str(configured)
    found = shutil.which(name)
    if not found:
        raise BackupError(
            f"No se encontró `{name}` en el servidor. Configure {config_key} "
            "con la ruta del ejecutable."
        )
    return found


def _database():
    uri = current_app.config.get("SQLALCHEMY_DATABASE_URI", "")
    try:
        url = make_url(uri)
    except Exception as error:
        raise BackupError("La URL de la base de datos no es válida.") from error
    if not url.drivername.startswith("mysql"):
        raise BackupError("El respaldo solo está disponible para MySQL/MariaDB.")
    if not url.database:
        raise BackupError("La URL de la base de datos no indica el nombre de la base.")
    return {
        "host": url.host or "127.0.0.1",
        "port": str(url.port or 3306),
        "user": unquote(url.username or ""),
        "password": unquote(url.password or ""),
        "database": unquote(url.database),
    }


def _quote_option(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


@contextmanager
def _defaults_file(config):
    fd, path = tempfile.mkstemp(prefix="transporte_mysql_", suffix=".cnf")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("[client]\n")
            handle.write(f"host={config['host']}\n")
            handle.write(f"port={config['port']}\n")
            handle.write(f"user={config['user']}\n")
            if config["password"]:
                handle.write(f"password={_quote_option(config['password'])}\n")
            handle.write("default-character-set=utf8mb4\n")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        yield path
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _safe_name(name: str) -> str:
    name = os.path.basename((name or "").strip())
    if not _BACKUP_NAME.match(name):
        raise BackupError("Nombre de respaldo no válido.")
    return name


def _path_for(name: str) -> Path:
    return _folder() / _safe_name(name)


def _is_safety(name: str) -> bool:
    return name.startswith("pre_restore_")


def listar_respaldos():
    items = []
    for path in _folder().glob("*.sql*"):
        if not path.is_file() or not _BACKUP_NAME.match(path.name):
            continue
        stat = path.stat()
        items.append(
            {
                "name": path.name,
                "size": stat.st_size,
                "modified": datetime.fromtimestamp(stat.st_mtime),
                "safety": _is_safety(path.name),
            }
        )
    items.sort(key=lambda item: item["modified"], reverse=True)
    return items


def _podar_respaldos():
    try:
        keep = int(current_app.config.get("BACKUP_KEEP", _DEFAULT_KEEP))
    except (TypeError, ValueError):
        keep = _DEFAULT_KEEP
    if keep <= 0:
        return
    items = listar_respaldos()
    for item in items[keep:]:
        try:
            (_folder() / item["name"]).unlink()
        except OSError:
            current_app.logger.warning("No se pudo eliminar respaldo %s", item["name"])


def _validar_dump(path: Path):
    if not path.is_file():
        raise BackupError("El respaldo no existe.")
    if path.stat().st_size < 100:
        raise BackupError("El respaldo está vacío o incompleto.")
    try:
        if path.suffix == ".gz":
            with gzip.open(path, "rb") as handle:
                header = handle.read(65536)
        else:
            with open(path, "rb") as handle:
                header = handle.read(65536)
    except OSError as error:
        raise BackupError("No se pudo leer el respaldo.") from error
    if not any(marker in header for marker in _HEADER_MARKERS):
        raise BackupError(
            "El archivo no parece un respaldo SQL de MySQL/MariaDB."
        )


def crear_respaldo(prefijo: str = "transporte") -> Path:
    config = _database()
    dump = _binary("mysqldump", "MYSQLDUMP_BIN")
    folder = _folder()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    prefijo = re.sub(r"[^A-Za-z0-9_.-]+", "_", prefijo or "transporte")[:40]
    path = folder / f"{prefijo}_{stamp}.sql.gz"

    with _defaults_file(config) as defaults:
        args = [
            dump,
            f"--defaults-extra-file={defaults}",
            "--single-transaction",
            "--quick",
            "--add-drop-table",
            "--default-character-set=utf8mb4",
            config["database"],
        ]
        process = None
        try:
            process = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            with gzip.open(path, "wb", compresslevel=6) as output:
                while True:
                    chunk = process.stdout.read(1024 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
            stderr = process.stderr.read()
            returncode = process.wait(
                timeout=int(current_app.config.get("BACKUP_TIMEOUT", 3600))
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            if process is not None and process.poll() is None:
                process.kill()
            path.unlink(missing_ok=True)
            raise BackupError(f"No se pudo ejecutar mysqldump: {error}") from error

    if returncode != 0:
        detail = (stderr or b"").decode("utf-8", errors="replace").strip()
        path.unlink(missing_ok=True)
        raise BackupError(f"mysqldump falló: {detail[-700:]}")

    if path.stat().st_size < 100:
        path.unlink(missing_ok=True)
        raise BackupError("El respaldo generado está vacío.")

    _podar_respaldos()
    return path


def _restaurar_archivo(path: Path):
    config = _database()
    mysql = _binary("mysql", "MYSQL_BIN")
    _validar_dump(path)

    with _defaults_file(config) as defaults:
        args = [
            mysql,
            f"--defaults-extra-file={defaults}",
            "--default-character-set=utf8mb4",
            config["database"],
        ]
        opener = gzip.open if path.suffix == ".gz" else open
        process = None
        try:
            process = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            with opener(path, "rb") as source:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    try:
                        process.stdin.write(chunk)
                    except BrokenPipeError:
                        break
            try:
                process.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            stderr = process.stderr.read()
            returncode = process.wait(
                timeout=int(current_app.config.get("RESTORE_TIMEOUT", 7200))
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            if process is not None and process.poll() is None:
                process.kill()
            raise BackupError(f"No se pudo ejecutar mysql: {error}") from error

    if returncode != 0:
        detail = (stderr or b"").decode("utf-8", errors="replace").strip()
        raise BackupError(f"mysql falló al restaurar: {detail[-900:]}")


def restaurar_respaldo(path: Path):
    """Restaura un dump y devuelve el respaldo de seguridad creado.

    Si la restauración falla, intenta volver al respaldo de seguridad. Es una
    operación destructiva: el llamador debe exigir confirmación explícita.
    """
    _validar_dump(path)
    safety = crear_respaldo(prefijo="pre_restore")
    try:
        _restaurar_archivo(path)
    except Exception as error:
        try:
            _restaurar_archivo(safety)
        except Exception as recovery_error:
            raise BackupError(
                "La restauración falló y tampoco se pudo recuperar el respaldo "
                f"de seguridad. Respaldos: {safety.name}. Detalle: {error}. "
                f"Error de recuperación: {recovery_error}"
            ) from error
        raise BackupError(
            f"La restauración falló; se recuperó el respaldo de seguridad "
            f"{safety.name}. Detalle: {error}"
        ) from error
    finally:
        try:
            db.session.remove()
            db.engine.dispose()
        except Exception:
            pass
    return safety


def eliminar_respaldo(name: str) -> Path:
    path = _path_for(name)
    if not path.is_file():
        raise BackupError("El respaldo no existe.")
    try:
        path.unlink()
    except OSError as error:
        raise BackupError("No se pudo eliminar el respaldo.") from error
    return path
