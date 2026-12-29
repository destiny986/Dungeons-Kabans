"""Environment-driven configuration; persistent SQLite storage."""
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from .local import DEFAULT_GAME_ADDRESS, local_secret_key

BASE_DIR = Path(__file__).resolve().parent.parent
DEBUG = os.environ.get("DJANGO_DEBUG", "false").lower() in {"1", "true", "yes"}
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
GAME_ADDRESS = os.environ.get("GAME_ADDRESS", DEFAULT_GAME_ADDRESS)

DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data")).resolve()
MEDIA_ROOT = Path(os.environ.get("MEDIA_ROOT", DATA_DIR / "media")).resolve()
IMPORT_ROOT = Path(os.environ.get("IMPORT_ROOT", DATA_DIR / "imports")).resolve()
STATIC_ROOT = Path(os.environ.get("STATIC_ROOT", BASE_DIR / "staticfiles")).resolve()
if DATA_DIR.is_relative_to(STATIC_ROOT) or any(
    directory.is_relative_to(STATIC_ROOT) or STATIC_ROOT.is_relative_to(directory)
    for directory in (MEDIA_ROOT, IMPORT_ROOT)
):
    raise ImproperlyConfigured("STATIC_ROOT должен быть отделён от каталогов с данными, изображениями и импортами.")
for directory in (DATA_DIR, MEDIA_ROOT, IMPORT_ROOT):
    directory.mkdir(parents=True, exist_ok=True)
SECRET_KEY = local_secret_key(DATA_DIR)

INSTALLED_APPS = ["django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles", "game.apps.GameConfig"]
MIDDLEWARE = ["django.middleware.security.SecurityMiddleware", "whitenoise.middleware.WhiteNoiseMiddleware", "django.contrib.sessions.middleware.SessionMiddleware", "django.middleware.common.CommonMiddleware", "django.middleware.csrf.CsrfViewMiddleware", "django.contrib.auth.middleware.AuthenticationMiddleware", "django.contrib.messages.middleware.MessageMiddleware", "django.middleware.clickjacking.XFrameOptionsMiddleware"]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [BASE_DIR / "templates"], "APP_DIRS": True, "OPTIONS": {"context_processors": ["django.template.context_processors.request", "django.contrib.auth.context_processors.auth", "django.contrib.messages.context_processors.messages"]}}]
WSGI_APPLICATION = "config.wsgi.application"
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": DATA_DIR / "db.sqlite3", "OPTIONS": {"timeout": 20, "transaction_mode": "IMMEDIATE"}, "ATOMIC_REQUESTS": False}}
AUTH_PASSWORD_VALIDATORS = [{"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"}, {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"}, {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"}, {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"}]
LANGUAGE_CODE = "ru"
TIME_ZONE = os.environ.get("TIME_ZONE", "Europe/Moscow")
USE_I18N = True
USE_TZ = True
STATIC_URL = "/static/"
STORAGES = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"}, "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"}}
MEDIA_URL = "/media/"
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_NAME = "dk_sessionid"
CSRF_COOKIE_NAME = "dk_csrftoken"
SESSION_COOKIE_AGE = 30 * 24 * 60 * 60
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

PUBLIC_BASE_URL = ""  # Configured by serve_game from its actual bind address.
MASTER_PASSWORD = os.environ.get("MASTER_PASSWORD", "")

# Invitation URLs are reusable credentials. Render args before redaction and also
# sanitize formatted tracebacks; the request itself must remain unchanged.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"invitation_privacy": {"()": "game.logging.InvitationPathFilter"}},
    "formatters": {"safe": {"()": "game.logging.InvitationPathFormatter",
                              "format": "{levelname} {name} {message}", "style": "{"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "safe",
                              "filters": ["invitation_privacy"]}},
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "django.server": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "waitress": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
