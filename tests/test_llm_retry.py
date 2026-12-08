"""Same-model retries on rate limits and dropped connections, before any fallback."""

from __future__ import annotations

import pytest

from godshot import llm


class Busy(Exception):
    code = 429


class ReadError(Exception):
    pass


def test_retries_same_model_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GODSHOT_RETRY_WAITS", "0,0")
    calls = []

    def call():
        calls.append(1)
        if len(calls) < 3:
            raise Busy("429 RESOURCE_EXHAUSTED")
        return "ok"

    assert llm.call_with_retry("argon", call) == "ok" and len(calls) == 3


def test_retries_a_broken_pipe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GODSHOT_RETRY_WAITS", "0")
    calls = []

    def call():
        calls.append(1)
        if len(calls) == 1:
            raise ReadError("[Errno 32] Broken pipe")
        return "ok"

    assert llm.call_with_retry("argon", call) == "ok" and len(calls) == 2


def test_other_errors_are_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GODSHOT_RETRY_WAITS", "0,0")
    calls = []

    def call():
        calls.append(1)
        raise ValueError("bad request")

    with pytest.raises(ValueError):
        llm.call_with_retry("argon", call)
    assert len(calls) == 1


def test_gives_up_after_the_last_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GODSHOT_RETRY_WAITS", "0")
    calls = []

    def call():
        calls.append(1)
        raise Busy("429")

    with pytest.raises(Busy):
        llm.call_with_retry("argon", call)
    assert len(calls) == 2


def test_timeouts_are_transient():
    import httpx

    assert llm.is_transient(httpx.ReadTimeout("slow"))
    assert llm.is_transient(httpx.ConnectTimeout("slow"))


def test_model_clients_have_a_timeout(monkeypatch):
    from godshot import config

    monkeypatch.setenv("GODSHOT_HTTP_TIMEOUT_S", "42")
    assert config.http_timeout_ms() == 42_000
    monkeypatch.setenv("GODSHOT_HTTP_TIMEOUT_S", "soon")
    assert config.http_timeout_ms() == 600_000


def test_omni_timeout_default_and_env(monkeypatch):
    from godshot import reshoot

    monkeypatch.delenv("GODSHOT_OMNI_TIMEOUT_S", raising=False)
    assert reshoot.omni_timeout_s() == 600.0
    monkeypatch.setenv("GODSHOT_OMNI_TIMEOUT_S", "900")
    assert reshoot.omni_timeout_s() == 900.0
