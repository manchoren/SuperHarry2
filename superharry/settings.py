import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from .sandbox_limits import artifact_limit

BASE_DIR = Path(__file__).resolve().parent.parent
secret_file = os.environ.get("DJANGO_SECRET_KEY_FILE")
SECRET_KEY = (
    Path(secret_file).read_text(encoding="utf-8").strip()
    if secret_file
    else os.environ.get("DJANGO_SECRET_KEY", "")
)
UI_COMPONENT_CATALOG_ENABLED = os.environ.get("UI_COMPONENT_CATALOG_ENABLED", "0").lower() in {"1", "true", "yes"}
if not SECRET_KEY:
    raise ImproperlyConfigured("Set a nonempty Django signing key.")
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
ALLOWED_HOSTS.extend(
    host.strip()
    for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",")
    if host.strip()
)
ROOT_URLCONF = "superharry.urls"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "chat"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
TIME_ZONE = os.environ.get("DJANGO_TIME_ZONE", "America/Guayaquil")
USE_TZ = True
USE_I18N = True
LANGUAGE_CODE = "en"
LANGUAGES = [
    ("en", "English"),
    ("es-419", "Español (Latinoamérica)"),
]
LOCALE_PATHS = [BASE_DIR / "locale"]
AVATAR_MAX_BYTES = int(os.environ.get("DJANGO_AVATAR_MAX_BYTES", str(2 * 1024 * 1024)))
CHAT_ATTACHMENT_MAX_BYTES = int(os.environ.get("DJANGO_CHAT_ATTACHMENT_MAX_BYTES", str(10 * 1024 * 1024)))
CHAT_ATTACHMENT_MAX_COUNT = int(os.environ.get("DJANGO_CHAT_ATTACHMENT_MAX_COUNT", "5"))
SKILL_OUTPUT_MAX_COUNT = int(os.environ.get("DJANGO_SKILL_OUTPUT_MAX_COUNT", "5"))
SKILL_OUTPUT_MAX_BYTES = artifact_limit()
SKILL_LIVE_WAIT_SECONDS = int(os.environ.get("DJANGO_SKILL_LIVE_WAIT_SECONDS", "600"))
SKILL_INTERACTIVE_WAIT_SECONDS = int(os.environ.get("DJANGO_SKILL_INTERACTIVE_WAIT_SECONDS", "45"))
TELEGRAM_BOT_USERNAME = os.environ.get("TELEGRAM_BOT_USERNAME", "")
TELEGRAM_LINK_CHALLENGE_TTL_SECONDS = int(os.environ.get("TELEGRAM_LINK_CHALLENGE_TTL_SECONDS", "600"))
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
TELEGRAM_API_BASE = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")
telegram_webhook_secret_file = os.environ.get("TELEGRAM_WEBHOOK_SECRET_FILE")
if telegram_webhook_secret_file:
    try:
        TELEGRAM_WEBHOOK_SECRET = Path(telegram_webhook_secret_file).read_text(encoding="utf-8").strip()
    except (FileNotFoundError, IsADirectoryError):
        pass
TELEGRAM_RECEIVER_MODE = os.environ.get("TELEGRAM_RECEIVER_MODE", "polling")
TELEGRAM_WEBHOOK_URL = os.environ.get("TELEGRAM_WEBHOOK_URL", "")
telegram_bot_token_file = os.environ.get("TELEGRAM_BOT_TOKEN_FILE")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
if telegram_bot_token_file:
    try:
        TELEGRAM_BOT_TOKEN = Path(telegram_bot_token_file).read_text(encoding="utf-8").strip()
    except (FileNotFoundError, IsADirectoryError):
        # Compose can mount a directory when the optional host secret is absent.
        pass

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "superharry",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "superharry.middleware.InterfaceLanguageMiddleware",
    "superharry.middleware.RequiredPasswordChangeMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "superharry.context_processors.navigation",
                "superharry.context_processors.interface_language",
            ],
        },
    },
]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("DJANGO_DATABASE_PATH", "db.sqlite3"),
    },
}
STATIC_URL = "/static/"
STATIC_ROOT = Path(__file__).resolve().parent.parent / "staticfiles"

OMNIROUTE_URL = os.environ.get("OMNIROUTE_URL", "")
CHAT_MODEL = os.environ.get("CHAT_MODEL", "")
AUTO_CHAT_MODEL = os.environ.get("AUTO_CHAT_MODEL", CHAT_MODEL)
CSV_SPOOL = os.environ.get("CSV_SPOOL", "")
SKILL_SPOOL = os.environ.get("SKILL_SPOOL", "")
CONVERSATION_WORKSPACE_ROOT = os.environ.get("CONVERSATION_WORKSPACE_ROOT", "")
WORKSPACE_WORKER_URL = os.environ.get("WORKSPACE_WORKER_URL", "")
WORKSPACE_WORKER_TOKEN = os.environ.get("WORKSPACE_WORKER_TOKEN", "")
workspace_worker_token_file = os.environ.get("WORKSPACE_WORKER_TOKEN_FILE")
if workspace_worker_token_file:
    WORKSPACE_WORKER_TOKEN = Path(workspace_worker_token_file).read_text(encoding="utf-8").strip()
inference_key_file = os.environ.get("OMNIROUTE_API_KEY_FILE")
OMNIROUTE_API_KEY = (
    Path(inference_key_file).read_text(encoding="utf-8").strip()
    if inference_key_file
    else ""
)
management_token_file = os.environ.get("OMNIROUTE_MANAGEMENT_TOKEN_FILE")
OMNIROUTE_MANAGEMENT_TOKEN = (
    Path(management_token_file).read_text(encoding="utf-8").strip()
    if management_token_file
    else ""
)
