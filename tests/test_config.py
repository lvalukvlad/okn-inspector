from __future__ import annotations

from okn_core.config import Settings


def test_settings_defaults() -> None:
    settings = Settings()
    assert settings.provider == "openrouter"
    assert settings.provider_label == "OpenRouter"
    assert settings.api_key_env == "OPENROUTER_API_KEY"


def test_settings_deepseek_from_env(monkeypatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-flash")
    monkeypatch.setenv("DEEPSEEK_FALLBACK_MODEL", "")
    monkeypatch.setenv("DEEPSEEK_THINKING", "false")

    settings = Settings.from_env()

    assert settings.provider == "deepseek"
    assert settings.base_url == "https://api.deepseek.com"
    assert settings.api_key == "test-key"
    assert settings.primary_model == "deepseek-flash"
    assert settings.fallback_model is None
    assert settings.llm_thinking is False
    assert settings.provider_label == "DeepSeek"
    assert settings.api_key_env == "DEEPSEEK_API_KEY"


def test_settings_auto_selects_deepseek(monkeypatch) -> None:
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "other-key")

    settings = Settings.from_env()

    assert settings.provider == "deepseek"
    assert settings.api_key == "test-key"


def test_settings_rejects_unknown_provider() -> None:
    try:
        Settings(provider="unknown")
    except ValueError as exc:
        assert "LLM_PROVIDER" in str(exc)
    else:
        raise AssertionError("Ожидался ValueError")
