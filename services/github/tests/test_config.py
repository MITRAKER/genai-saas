import pytest

from app.config import Settings


@pytest.mark.parametrize("scheme", ["postgres", "postgresql"])
def test_hosted_database_url_gets_the_psycopg_driver(scheme: str) -> None:
    settings = Settings(database_url=f"{scheme}://u:p@db.internal:5432/app")
    assert settings.database_url == "postgresql+psycopg://u:p@db.internal:5432/app"


def test_database_url_with_a_driver_is_kept() -> None:
    url = "postgresql+psycopg://app:app@postgres:5432/app"
    assert Settings(database_url=url).database_url == url


def test_bare_agent_host_and_port_means_http() -> None:
    assert Settings(agent_url="genai-agent-abc:8002").agent_url == "http://genai-agent-abc:8002"
    assert Settings(agent_url="https://agent.example").agent_url == "https://agent.example"
