"""Validate and hydrate the credentials enabled production services consume."""

import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from pydantic import SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict


_CREDENTIAL_ENV_NAMES = (
    "JWT_SECRET",
    "SECRET_KEY",
    "MONGO_URL",
    "REDIS_URL",
    "STORAGE_ACCESS_KEY_ID",
    "STORAGE_ACCESS_KEY",
    "STORAGE_SECRET_ACCESS_KEY",
    "STORAGE_SECRET_KEY",
    "DODO_PAYMENTS_API_KEY",
    "DODO_PAYMENTS_WEBHOOK_SECRET",
    "EXTERNAL_RENDER_API_KEY",
    "FORGE_INTERNAL_SECRET",
    "YOUTUBE_CLIENT_ID",
    "YOUTUBE_CLIENT_SECRET",
    "YOUTUBE_REFRESH_TOKEN",
    "OPENROUTER_API_KEY",
    "PEXELS_API_KEY",
    "PIXABAY_API_KEY",
    "ELEVENLABS_API_KEY",
)


def hydrate_systemd_credentials() -> list[str]:
    """Load systemd LoadCredentialEncrypted secrets into os.environ when unset.

    Never overwrites an explicit environment variable and never logs values.
    """
    cred_dir_raw = (os.environ.get("CREDENTIALS_DIRECTORY") or "").strip()
    if not cred_dir_raw:
        return []
    cred_dir = Path(cred_dir_raw).resolve()
    if not cred_dir.is_dir():
        return []
    loaded: list[str] = []
    for name in _CREDENTIAL_ENV_NAMES:
        if (os.environ.get(name) or "").strip():
            continue
        candidate = (cred_dir / name).resolve()
        if not candidate.is_relative_to(cred_dir) or not candidate.is_file():
            continue
        value = candidate.read_text(encoding="utf-8").strip()
        if value:
            os.environ[name] = value
            loaded.append(name)
    return loaded


class ProductionSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)

    facelessforge_env: str = "development"
    jwt_secret: SecretStr | None = None
    mongo_url: SecretStr | None = None
    db_name: str = ""
    storage_mode: str = "local"
    storage_access_key_id: SecretStr | None = None
    storage_access_key: SecretStr | None = None
    aws_access_key_id: SecretStr | None = None
    storage_secret_access_key: SecretStr | None = None
    storage_secret_key: SecretStr | None = None
    aws_secret_access_key: SecretStr | None = None
    payment_provider: str = ""
    dodo_payments_api_key: SecretStr | None = None
    dodo_payments_webhook_secret: SecretStr | None = None
    external_render_enabled: str = ""
    external_render_api_key: SecretStr | None = None
    youtube_client_id: SecretStr | None = None
    youtube_client_secret: SecretStr | None = None
    youtube_refresh_token: SecretStr | None = None


def _usable(value: SecretStr | str | None) -> bool:
    value = value.get_secret_value() if isinstance(value, SecretStr) else value
    normalized = (value or "").strip().casefold().strip("'\"")
    return bool(normalized) and not re.fullmatch(
        r"(?:<[^>]*>|\$\{[^}]*\}|(?:change[-_ ]?me|replace[-_ ]?(?:me|with)|your|example|placeholder|dummy|todo|insert)(?:[-_ ].*)?|secret|password|admin|development|none|null|undefined|dev-secret|[x0]{4,})",
        normalized,
    )


def _usable_mongo_url(value: SecretStr | None) -> bool:
    if not _usable(value):
        return False
    try:
        parsed = urlsplit(value.get_secret_value())
        if parsed.scheme not in {"mongodb", "mongodb+srv"} or not parsed.netloc:
            return False
        return parsed.password is None or _usable(unquote(parsed.password))
    except ValueError:
        return False


def validate_production_secrets() -> None:
    hydrate_systemd_credentials()
    try:
        settings = ProductionSettings()
    except ValidationError:
        raise RuntimeError("Invalid FacelessForge startup settings") from None
    if settings.facelessforge_env.strip().lower() not in {"production", "prod"}:
        return

    required = {"JWT_SECRET": settings.jwt_secret, "DB_NAME": settings.db_name}
    if settings.storage_mode.strip().lower() in {"object", "s3", "r2"}:
        required.update(
            STORAGE_ACCESS_KEY_ID=(
                settings.storage_access_key_id or settings.storage_access_key or settings.aws_access_key_id
            ),
            STORAGE_SECRET_ACCESS_KEY=(
                settings.storage_secret_access_key or settings.storage_secret_key or settings.aws_secret_access_key
            ),
        )
    if (
        settings.payment_provider.strip().lower() == "dodo"
        or settings.dodo_payments_api_key is not None
        or settings.dodo_payments_webhook_secret is not None
    ):
        required.update(
            DODO_PAYMENTS_API_KEY=settings.dodo_payments_api_key,
            DODO_PAYMENTS_WEBHOOK_SECRET=settings.dodo_payments_webhook_secret,
        )
    if settings.external_render_enabled.strip().lower() in {"1", "true", "yes", "on"}:
        required["EXTERNAL_RENDER_API_KEY"] = settings.external_render_api_key
    if any(
        value is not None
        for value in (
            settings.youtube_client_id,
            settings.youtube_client_secret,
            settings.youtube_refresh_token,
        )
    ):
        required.update(
            YOUTUBE_CLIENT_ID=settings.youtube_client_id,
            YOUTUBE_CLIENT_SECRET=settings.youtube_client_secret,
        )
        if settings.youtube_refresh_token is not None:
            required["YOUTUBE_REFRESH_TOKEN"] = settings.youtube_refresh_token

    invalid = [name for name, value in required.items() if not _usable(value)]
    if not _usable_mongo_url(settings.mongo_url):
        invalid.append("MONGO_URL")
    if invalid:
        raise RuntimeError("Missing or placeholder production settings: " + ", ".join(sorted(invalid)))
