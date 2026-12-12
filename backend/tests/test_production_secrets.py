from unittest.mock import Mock

import pytest

from app.production_secrets import hydrate_systemd_credentials, validate_production_secrets


@pytest.fixture(autouse=True)
def clean_settings(monkeypatch):
    for name in (
        "CREDENTIALS_DIRECTORY",
        "FACELESSFORGE_ENV", "JWT_SECRET", "MONGO_URL", "DB_NAME", "STORAGE_MODE",
        "STORAGE_ACCESS_KEY_ID", "STORAGE_ACCESS_KEY", "AWS_ACCESS_KEY_ID",
        "STORAGE_SECRET_ACCESS_KEY", "STORAGE_SECRET_KEY", "AWS_SECRET_ACCESS_KEY",
        "PAYMENT_PROVIDER", "DODO_PAYMENTS_API_KEY", "DODO_PAYMENTS_WEBHOOK_SECRET",
        "EXTERNAL_RENDER_ENABLED", "EXTERNAL_RENDER_API_KEY", "YOUTUBE_CLIENT_ID",
        "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)


def production(monkeypatch):
    monkeypatch.setenv("FACELESSFORGE_ENV", "production")
    monkeypatch.setenv("JWT_SECRET", "local-test-value-for-signed-sessions")
    monkeypatch.setenv("MONGO_URL", "mongodb://localhost/test")
    monkeypatch.setenv("DB_NAME", "facelessforge_tests")


def test_development_without_credentials_can_start():
    validate_production_secrets()


def test_systemd_credentials_directory_hydrates_missing_secrets(tmp_path, monkeypatch):
    (tmp_path / "JWT_SECRET").write_text("systemd-loaded-jwt-secret-value\n", encoding="utf-8")
    (tmp_path / "MONGO_URL").write_text("mongodb://localhost/prod_test\n", encoding="utf-8")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("FACELESSFORGE_ENV", "production")
    monkeypatch.setenv("DB_NAME", "facelessforge_tests")
    loaded = hydrate_systemd_credentials()
    assert set(loaded) >= {"JWT_SECRET", "MONGO_URL"}
    validate_production_secrets()


@pytest.mark.asyncio
async def test_production_lifespan_refuses_to_reach_db_without_secrets(monkeypatch):
    from backend.server import app
    from app import db

    monkeypatch.setenv("FACELESSFORGE_ENV", "production")
    init_db = Mock()
    monkeypatch.setattr(db, "init_db", init_db)
    with pytest.raises(RuntimeError, match="DB_NAME, JWT_SECRET, MONGO_URL"):
        async with app.router.lifespan_context(app):
            pytest.fail("App accepted startup with missing credentials")
    init_db.assert_not_called()


def test_enabled_providers_use_production_aliases(monkeypatch):
    production(monkeypatch)
    values = {
        "STORAGE_MODE": "object",
        "STORAGE_ACCESS_KEY": "storage-access-test-value",
        "STORAGE_SECRET_KEY": "storage-secret-test-value",
        "PAYMENT_PROVIDER": "dodo",
        "DODO_PAYMENTS_API_KEY": "dodo-token-test-value",
        "DODO_PAYMENTS_WEBHOOK_SECRET": "dodo-webhook-test-value",
        "EXTERNAL_RENDER_ENABLED": "true",
        "EXTERNAL_RENDER_API_KEY": "external-render-test-value",
        "YOUTUBE_CLIENT_ID": "youtube-client-test-value",
        "YOUTUBE_CLIENT_SECRET": "youtube-client-secret-test-value",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("STORAGE_ACCESS_KEY_ID", "")
    monkeypatch.setenv("STORAGE_SECRET_ACCESS_KEY", "")
    validate_production_secrets()
    monkeypatch.delenv("DODO_PAYMENTS_WEBHOOK_SECRET")
    monkeypatch.setenv("STORAGE_SECRET_KEY", "REPLACE_WITH_STORAGE_SECRET")
    with pytest.raises(RuntimeError) as error:
        validate_production_secrets()
    assert str(error.value).endswith("DODO_PAYMENTS_WEBHOOK_SECRET, STORAGE_SECRET_ACCESS_KEY")
    assert "REPLACE_WITH_STORAGE_SECRET" not in str(error.value)


@pytest.mark.parametrize("uri", [
    "mongodb://tester:change%6De@localhost/db", "not-a-mongo-url",
])
def test_mongo_uri_and_embedded_placeholder_errors_hide_values(monkeypatch, uri):
    production(monkeypatch)
    monkeypatch.setenv("MONGO_URL", uri)
    with pytest.raises(RuntimeError) as error:
        validate_production_secrets()
    assert str(error.value).endswith("MONGO_URL")
    assert uri not in str(error.value)
