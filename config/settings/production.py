"""
Sifo Drive — Production Settings
===================================
Extends base.py with hardened security, MinIO storage,
Sentry error tracking, and Gunicorn-ready configuration.
"""

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F401, F403
from .base import env

DEBUG = False

# --- Fail-Fast Production Safety Guards ---
if DATABASES["default"]["PASSWORD"] in ("", "sifo_password"):  # noqa: F405
    raise ImproperlyConfigured("DB_PASSWORD must be set to a strong non-default secret in production.")
if SMS_PROVIDER == "console":  # noqa: F405
    raise ImproperlyConfigured("SMS_PROVIDER cannot be 'console' in production.")
if not (MTN_MOMO.get("WEBHOOK_SECRET") or "").strip():  # noqa: F405
    import warnings
    warnings.warn("MTN_MOMO_WEBHOOK_SECRET is empty; incoming MoMo webhooks will return HTTP 503.", RuntimeWarning)

# --- Strict Security Headers & Reverse Proxy TLS ---
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
SECURE_HSTS_SECONDS = 31536000           # 1 year HSTS
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_SSL_REDIRECT = True               # Force HTTPS
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 60 * 60 * 12        # 12 hours
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])
X_FRAME_OPTIONS = "DENY"

# --- File Storage: MinIO / S3 (Django 5.1 STORAGES) ---
USE_MINIO = env.bool("USE_MINIO", default=True)
if USE_MINIO:
    STORAGES = {
        "default": {
            "BACKEND": "storages.backends.s3boto3.S3Boto3Storage",
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    }
    AWS_S3_ENDPOINT_URL = env("AWS_S3_ENDPOINT_URL")
    AWS_ACCESS_KEY_ID = env("AWS_ACCESS_KEY_ID")
    AWS_SECRET_ACCESS_KEY = env("AWS_SECRET_ACCESS_KEY")
    AWS_STORAGE_BUCKET_NAME = env("AWS_STORAGE_BUCKET_NAME")
    AWS_S3_FILE_OVERWRITE = False
    AWS_DEFAULT_ACL = None
    AWS_S3_SIGNATURE_VERSION = "s3v4"
    AWS_QUERYSTRING_AUTH = True
    AWS_QUERYSTRING_EXPIRE = 3600

# --- Email (SMTP for production) ---
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = env("EMAIL_HOST", default="smtp.gmail.com")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_USE_TLS = True
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="noreply@sifodrive.rw")

# --- Sentry Error Tracking ---
SENTRY_DSN = env("SENTRY_DSN", default="")
if SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.celery import CeleryIntegration
    from sentry_sdk.integrations.redis import RedisIntegration

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[
            DjangoIntegration(transaction_style="url"),
            CeleryIntegration(),
            RedisIntegration(),
        ],
        traces_sample_rate=0.1,       # 10% performance sampling
        send_default_pii=False,       # NEVER send PII to Sentry (NCSA compliance)
        environment="production",
    )

# --- Cache: Redis with connection pooling ---
CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": env("REDIS_URL"),
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "IGNORE_EXCEPTIONS": env.bool("REDIS_IGNORE_EXCEPTIONS", default=False),
            "CONNECTION_POOL_KWARGS": {"max_connections": 50},
        },
        "KEY_PREFIX": "sifo_prod",
        "TIMEOUT": 600,  # 10 minutes
    }
}

# --- Production Logging (avoid duplicate WARNING+ output with production_console) ---
LOGGING["handlers"]["production_console"]["level"] = "WARNING"  # noqa: F405
