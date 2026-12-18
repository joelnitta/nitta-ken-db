"""Django settings for nitta-ken-db.

Everything that differs between machines comes from environment variables
(see .env.example). The defaults are for local development only.
"""

import os
from pathlib import Path

import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name, default=False):
    return os.environ.get(name, str(default)).lower() in ("1", "true", "yes", "on")


DEBUG = env_bool("DJANGO_DEBUG", True)
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key")
if not DEBUG and SECRET_KEY == "dev-only-insecure-key":
    raise RuntimeError("Set DJANGO_SECRET_KEY when DJANGO_DEBUG is off")

ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
CSRF_TRUSTED_ORIGINS = [
    o for o in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "django.contrib.postgres",
    "simple_history",
    "django_filters",
    "django_tables2",
    "import_export",
    "easy_thumbnails",
    "collection",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "collection.middleware.UserLanguageMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "simple_history.middleware.HistoryRequestMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "collection.context_processors.navigation",
                "collection.context_processors.issues_link",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": dj_database_url.parse(
        os.environ.get("DATABASE_URL", "postgres://nkdb:nkdb@localhost:5432/nkdb"),
        conn_max_age=60,
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Interface languages. To add one: add it here, run
# `uv run python manage.py makemessages -l <code>`, translate locale/<code>/LC_MESSAGES/django.po,
# then `uv run python manage.py compilemessages` (see README, "Languages").
LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("ja", "日本語")]
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = "Asia/Tokyo"
USE_I18N = True
USE_TZ = True

# Send only our origin (no paths) to other sites. OpenStreetMap's tile servers refuse
# tile requests without a Referer, which Django's default ("same-origin") omits.
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

# On the server the site sits behind Caddy (deploy/Caddyfile). With HTTPS on, cookies are
# sent over HTTPS only and Django trusts Caddy's header saying the request was HTTPS.
if env_bool("DJANGO_HTTPS", False):
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Errors go to the console (docker compose logs web) also when DEBUG is off.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
}

STATIC_URL = "static/"
STATIC_ROOT = Path(os.environ.get("DJANGO_STATIC_ROOT", BASE_DIR / "staticfiles"))
MEDIA_URL = "media/"
MEDIA_ROOT = Path(os.environ.get("DJANGO_MEDIA_ROOT", BASE_DIR / "media"))

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "collection.storage.VersionedStaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        )
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "collection:specimen_list"
LOGOUT_REDIRECT_URL = "login"

# Uploaded photos can be large camera originals.
DATA_UPLOAD_MAX_MEMORY_SIZE = 50 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

THUMBNAIL_ALIASES = {
    "": {
        "thumb": {"size": (240, 240), "crop": False},
        "medium": {"size": (1024, 1024), "crop": False},
    }
}

DJANGO_TABLES2_TEMPLATE = "django_tables2/bootstrap5.html"

# iNaturalist: name of the observation field that holds the collector number,
# used to link observations to existing specimens automatically.
INAT_COLLECTOR_NUMBER_FIELDS = [
    f.strip()
    for f in os.environ.get(
        "INAT_COLLECTOR_NUMBER_FIELDS", "Collector's number,Collection number,Voucher Number"
    ).split(",")
    if f.strip()
]
INAT_USER_AGENT = "nitta-ken-db (specimen database)"

# Bulk data entry (django-import-export): CSV or Excel; importing needs the "add" permission.
from import_export.formats.base_formats import CSV, XLSX  # noqa: E402

IMPORT_EXPORT_FORMATS = [XLSX, CSV]
IMPORT_EXPORT_IMPORT_PERMISSION_CODE = "add"

# Herbarium labels: an optional line at the foot of every label, e.g. "Herbarium of the Nitta Lab".
LABEL_INSTITUTION = os.environ.get("LABEL_INSTITUTION", "")
# Footer link for reporting problems and suggesting changes; empty hides it.
ISSUES_URL = os.environ.get("ISSUES_URL", "https://github.com/joelnitta/nitta-ken-db/issues/new")
