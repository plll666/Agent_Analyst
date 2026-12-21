import pytest

from app.config import Settings


@pytest.mark.parametrize("key", ["", "short", "dev-secret-key-change-me-32-bytes"])
def test_service_refuses_missing_or_shared_signing_key(key):
    settings = Settings(secret_key=key, _env_file=None)
    with pytest.raises(ValueError, match="SECRET_KEY"):
        settings.verify_deployment()


def test_production_requires_secure_cookies():
    settings = Settings(
        secret_key="unique-test-key-with-at-least-32-characters",
        deployment_env="production",
        cookie_secure=False,
        _env_file=None,
    )
    with pytest.raises(ValueError, match="COOKIE_SECURE"):
        settings.verify_deployment()
    settings.cookie_secure = True
    settings.verify_deployment()
