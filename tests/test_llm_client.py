from __future__ import annotations

from types import SimpleNamespace

from okn_core.config import Settings
from okn_core.errors import LLMModelNotFound
from okn_core.llm import LLMClient, LLMResult
from okn_core.schemas import RAGAnswer


class FakeCompletions:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls = 0
        self.kwargs: list[dict] = []

    def create(self, **kwargs):
        self.calls += 1
        self.kwargs.append(kwargs)
        content = self.responses.pop(0)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=content),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            model=kwargs["model"],
        )


class FakeOpenAI:
    def __init__(self, responses: list[str]) -> None:
        self.chat = SimpleNamespace(completions=FakeCompletions(responses))


def make_settings(tmp_path, **overrides) -> Settings:
    values = dict(
        api_key="test-key",
        primary_model="primary",
        fallback_model=None,
        cache_enabled=True,
        cache_dir=tmp_path / "cache",
        max_retries=0,
    )
    values.update(overrides)
    return Settings(**values)


def test_chat_uses_cache(tmp_path) -> None:
    fake = FakeOpenAI(["ответ"])
    client = LLMClient(make_settings(tmp_path), client=fake)  # type: ignore[arg-type]

    first = client.chat([{"role": "user", "content": "привет"}], cache=True)
    second = client.chat([{"role": "user", "content": "привет"}], cache=True)

    assert first.text == "ответ"
    assert first.cached is False
    assert second.text == "ответ"
    assert second.cached is True
    assert fake.chat.completions.calls == 1


def test_chat_json_repairs_invalid_json(tmp_path) -> None:
    fake = FakeOpenAI(
        [
            "это не JSON",
            '{"found": true, "answer": "ok", "citations": []}',
        ]
    )
    client = LLMClient(make_settings(tmp_path), client=fake)  # type: ignore[arg-type]

    result = client.chat_json(
        [{"role": "user", "content": "вопрос"}],
        RAGAnswer,
        cache=False,
    )

    assert result.found is True
    assert result.answer == "ok"
    assert fake.chat.completions.calls == 2


def test_deepseek_disables_thinking(tmp_path) -> None:
    fake = FakeOpenAI(["ответ"])
    settings = make_settings(tmp_path, provider="deepseek", llm_thinking=False)
    client = LLMClient(settings, client=fake)  # type: ignore[arg-type]

    client.chat([{"role": "user", "content": "привет"}], cache=False)

    assert fake.chat.completions.kwargs[0]["extra_body"] == {
        "thinking": {"type": "disabled"}
    }


def test_deepseek_retries_blank_json(tmp_path) -> None:
    fake = FakeOpenAI(["   ", '{"found": true, "answer": "ok", "citations": []}'])
    settings = make_settings(tmp_path, provider="deepseek")
    client = LLMClient(settings, client=fake)  # type: ignore[arg-type]

    result = client.chat_json(
        [{"role": "user", "content": "верни json"}],
        RAGAnswer,
        cache=False,
    )

    assert result.found is True
    assert fake.chat.completions.calls == 2


def test_chat_falls_back_to_second_model(tmp_path, monkeypatch) -> None:
    fake = FakeOpenAI(["unused"])
    settings = make_settings(tmp_path, fallback_model="fallback", cache_enabled=False)
    client = LLMClient(settings, client=fake)  # type: ignore[arg-type]

    def fake_call(messages, *, model, **kwargs):
        if model == "primary":
            raise LLMModelNotFound("primary unavailable")
        return LLMResult(text="fallback answer", model=model)

    monkeypatch.setattr(client, "_call_with_retries", fake_call)

    result = client.chat([{"role": "user", "content": "привет"}], cache=False)

    assert result.model == "fallback"
    assert result.text == "fallback answer"
