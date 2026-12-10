"""Configuración de la aplicación, leída de variables de entorno."""
import os


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "si", "sí", "on"}


def get_database_url() -> str:
    # La URL de la base de datos se configura SOLO con la variable DATABASE_URL
    # (en Coolify: Environment Variables de la aplicación). Nunca en el código.
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "Falta la variable de entorno DATABASE_URL. "
            "Configúrala en Coolify con la URL interna de la base de datos PostgreSQL."
        )
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    if not url.startswith("postgresql"):
        raise RuntimeError(
            "DATABASE_URL no parece una URL de PostgreSQL (debe empezar por postgres:// o postgresql://)."
        )
    return url


# Permitir que cualquiera se registre desde la web.
ALLOW_REGISTRATION = _bool("ALLOW_REGISTRATION", True)
# Marcar la cookie de sesión como Secure (actívalo cuando la web vaya por HTTPS).
COOKIE_SECURE = _bool("COOKIE_SECURE", False)
# Duración de la sesión web en días.
SESSION_DAYS = int(os.getenv("SESSION_DAYS", "30"))
# Desactivar las llamadas a Scryfall (útil en pruebas sin internet).
SCRYFALL_ENABLED = _bool("SCRYFALL_ENABLED", True)
# Ejecutar las migraciones de Alembic al arrancar.
RUN_MIGRATIONS = _bool("RUN_MIGRATIONS", True)
# Hora (UTC) de la actualización diaria de precios.
PRICE_UPDATE_HOUR = int(os.getenv("PRICE_UPDATE_HOUR", "4"))
