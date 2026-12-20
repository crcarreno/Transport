import os
from datetime import timedelta

from dotenv import load_dotenv

load_dotenv()


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "si", "sí", "on", "yes"}


def _database_uri() -> str:
    host = os.getenv("MYSQL_HOST", "127.0.0.1")
    port = os.getenv("MYSQL_PORT", "3306")
    database = os.getenv("MYSQL_DATABASE", "transporte")
    user = os.getenv("MYSQL_USER", "appuser")
    password = os.getenv("MYSQL_PASSWORD", "")
    return (
        f"mysql+pymysql://{user}:{password}@{host}:{port}/{database}?charset=utf8mb4"
    )


_DEFAULT_UPLOAD_FOLDER = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "instance",
    "uploads",
    "viajes",
)

_DEFAULT_BACKUP_FOLDER = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "instance",
    "backups",
)

_DEFAULT_SRI_FOLDER = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "instance",
    "sri",
)

# Códigos de IVA soportados por sri-einvoice (Tabla 17 del SRI).
SRI_IVA_OPCIONES = (
    ("0", "IVA 0%"),
    ("4", "IVA 15%"),
    ("5", "IVA 5%"),
    ("2", "IVA 12%"),
    ("10", "IVA 13%"),
    ("8", "IVA diferenciado 8%"),
    ("7", "Exento de IVA"),
    ("6", "No objeto de IVA"),
)


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "change-me")
    SQLALCHEMY_DATABASE_URI = os.getenv("DATABASE_URL") or _database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True, "pool_recycle": 280}
    REMEMBER_COOKIE_DURATION = timedelta(days=7)
    ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
    ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")

    # Imágenes de guía por viaje. El límite total del request permite subir
    # varias imágenes; el límite duro por archivo se valida en el blueprint.
    # También permite subir respaldos SQL desde Configuración.
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_CONTENT_LENGTH", 512 * 1024 * 1024))
    UPLOAD_FOLDER = os.getenv("UPLOAD_FOLDER", _DEFAULT_UPLOAD_FOLDER)

    # Respaldos de base de datos.
    BACKUP_FOLDER = os.getenv("BACKUP_FOLDER", _DEFAULT_BACKUP_FOLDER)
    BACKUP_KEEP = int(os.getenv("BACKUP_KEEP", "20"))
    BACKUP_TIMEOUT = int(os.getenv("BACKUP_TIMEOUT", "3600"))
    RESTORE_TIMEOUT = int(os.getenv("RESTORE_TIMEOUT", "7200"))
    MYSQLDUMP_BIN = os.getenv("MYSQLDUMP_BIN", "")
    MYSQL_BIN = os.getenv("MYSQL_BIN", "")

    # Facturación electrónica SRI.
    SRI_FOLDER = os.getenv("SRI_FOLDER", _DEFAULT_SRI_FOLDER)
    SRI_CERT_FOLDER = os.getenv(
        "SRI_CERT_FOLDER", os.path.join(SRI_FOLDER, "certs")
    )
    SRI_CERT_KEY = os.getenv("SRI_CERT_KEY", "")
    SRI_PERMITIR_PRODUCCION = _env_bool("SRI_PERMITIR_PRODUCCION", False)
    SRI_IVA_OPCIONES = list(SRI_IVA_OPCIONES)
    MAX_SRI_CERT_BYTES = int(
        os.getenv("MAX_SRI_CERT_BYTES", str(10 * 1024 * 1024))
    )
