from app.config import Settings

SECRET = "test-only-" + "x" * 32


def test_bare_host_and_port_means_http() -> None:
    settings = Settings(
        jwt_secret=SECRET,
        core_url="genai-core-abc:8001",
        agent_url="agent:8002",
        github_url="gh:8003",
    )
    assert settings.core_url == "http://genai-core-abc:8001"
    assert settings.agent_url == "http://agent:8002"
    assert settings.github_url == "http://gh:8003"


def test_url_with_a_scheme_is_kept() -> None:
    assert (
        Settings(jwt_secret=SECRET, core_url="https://core.example:8001").core_url
        == "https://core.example:8001"
    )
