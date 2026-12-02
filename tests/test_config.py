from pathlib import Path

import pytest

from disaster_tracker.config import DEFAULT_MODEL, ConfigError, check_model_is_pinned, load_settings


def test_defaults_need_nothing_but_the_key():
    """S001-2.1: every setting except the API key has a default."""
    s = load_settings(env={})
    assert s.google_api_key is None
    assert s.llm_model == DEFAULT_MODEL == "gemini-3.1-flash-lite"
    assert s.database_url == f"sqlite:///{Path('data') / 'disaster_tracker.db'}"
    assert s.geojson_path == Path("data") / "disaster_events.geojson"
    assert s.nominatim_url == "https://nominatim.openstreetmap.org/search"
    assert "disaster-tracker" in s.nominatim_user_agent


def test_settings_come_from_environment_variables():
    """S001-2.1: each setting can be set through its environment variable."""
    s = load_settings(env={
        "GOOGLE_API_KEY": "k-123",
        "DT_LLM_MODEL": "gemini-2.5-pro",
        "DT_DATA_DIR": "elsewhere",
        "DT_NOMINATIM_USER_AGENT": "my-app (me@example.org)",
        "DT_NOMINATIM_URL": "http://localhost:8080/search",
    })
    assert s.google_api_key == "k-123"
    assert s.llm_model == "gemini-2.5-pro"
    assert s.database_url == f"sqlite:///{Path('elsewhere') / 'disaster_tracker.db'}"
    assert s.geojson_path == Path("elsewhere") / "disaster_events.geojson"
    assert s.nominatim_user_agent == "my-app (me@example.org)"
    assert s.nominatim_url == "http://localhost:8080/search"

    explicit = load_settings(env={"DT_DATABASE_URL": "postgresql://db/dt", "DT_GEOJSON_PATH": "map.geojson"})
    assert explicit.database_url == "postgresql://db/dt"
    assert explicit.geojson_path == Path("map.geojson")


def test_dotenv_in_project_folder_is_read_and_real_env_wins(tmp_path, monkeypatch):
    """S001-2.1: a .env in the current folder is read, and real environment variables override it."""
    (tmp_path / ".env").write_text("GOOGLE_API_KEY=from-file\nDT_LLM_MODEL=gemini-2.5-pro\n")
    s = load_settings()                      # cwd is tmp_path (see conftest)
    assert s.google_api_key == "from-file"
    assert s.llm_model == "gemini-2.5-pro"

    monkeypatch.setenv("DT_LLM_MODEL", "gemini-2.0-flash")
    assert load_settings().llm_model == "gemini-2.0-flash"


@pytest.mark.parametrize("alias", ["gemini-flash-latest", "gemini-2.5-flash-latest", "Gemini-Pro-LATEST"])
def test_moving_model_aliases_are_refused(alias):
    """S001-2.2: a model name containing 'latest' is refused, with the reason."""
    with pytest.raises(ConfigError, match="moving alias") as err:
        load_settings(env={"DT_LLM_MODEL": alias})
    assert "pin" in str(err.value).lower()


def test_pinned_model_names_are_accepted():
    """S001-2.2: stable model codes pass the pinning check."""
    for model in ["gemini-2.5-flash", "gemini-2.5-flash-preview-09-2025", "gemini-2.0-flash-001"]:
        check_model_is_pinned(model)


def test_missing_key_error_names_the_variable_and_the_file():
    """S001-2.4: the missing-key message names GOOGLE_API_KEY and .env."""
    with pytest.raises(ConfigError) as err:
        load_settings(env={}).require_api_key()
    assert "GOOGLE_API_KEY" in str(err.value)
    assert ".env" in str(err.value)
