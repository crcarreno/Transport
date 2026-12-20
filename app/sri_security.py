"""Cifrado de secretos del módulo SRI (independiente de SECRET_KEY)."""

from flask import current_app, has_app_context
from cryptography.fernet import Fernet, InvalidToken


class SriSecurityError(ValueError):
    """Error de configuración o descifrado del certificado SRI."""


def _cert_key():
    if not has_app_context():
        raise SriSecurityError(
            "SRI_CERT_KEY no está disponible fuera del contexto de la aplicación."
        )
    value = current_app.config.get("SRI_CERT_KEY") or ""
    if isinstance(value, bytes):
        key = value.strip()
    else:
        key = str(value).strip().encode()
    if not key:
        raise SriSecurityError(
            "SRI_CERT_KEY no está configurada. Defina una clave Fernet en el "
            "entorno para cifrar la contraseña del certificado SRI."
        )
    return key


def fernet():
    """Devuelve un objeto Fernet configurado con SRI_CERT_KEY."""
    try:
        return Fernet(_cert_key())
    except SriSecurityError:
        raise
    except (ValueError, TypeError) as error:
        raise SriSecurityError(
            "SRI_CERT_KEY no es una clave Fernet válida. Genere una con "
            "cryptography.fernet.Fernet.generate_key()."
        ) from error


def cifrar_password(password):
    """Cifra la contraseña del certificado y devuelve un token de texto."""
    if password is None:
        password = ""
    if not isinstance(password, (str, bytes)):
        raise SriSecurityError("La contraseña del certificado no es válida.")
    data = password.encode() if isinstance(password, str) else password
    return fernet().encrypt(data).decode()


def descifrar_password(token):
    """Descifra la contraseña del certificado; nunca expone el valor en errores."""
    if not token:
        raise SriSecurityError(
            "La contraseña del certificado no está configurada."
        )
    try:
        return fernet().decrypt(token.encode()).decode()
    except SriSecurityError:
        raise
    except (InvalidToken, ValueError, TypeError, AttributeError) as error:
        raise SriSecurityError(
            "No se pudo descifrar la contraseña del certificado. Verifique "
            "SRI_CERT_KEY y vuelva a cargar el certificado."
        ) from error
