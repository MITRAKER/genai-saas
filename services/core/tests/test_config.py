import pytest

from app.config import Settings

SECRET = "test-only-" + "x" * 32


@pytest.mark.parametrize("scheme", ["postgres", "postgresql"])
def test_hosted_database_url_gets_the_psycopg2_driver(scheme: str) -> None:
    settings = Settings(jwt_secret=SECRET, database_url=f"{scheme}://u:p@db.internal:5432/app")
    assert settings.database_url == "postgresql+psycopg2://u:p@db.internal:5432/app"


def test_database_url_with_a_driver_is_kept() -> None:
    url = "postgresql+psycopg2://app:app@postgres:5432/app"
    assert Settings(jwt_secret=SECRET, database_url=url).database_url == url
