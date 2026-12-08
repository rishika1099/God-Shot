"""JSON model calls with a fallback when a model is rate limited.

Vertex quotas are per model, and the video calls (beats, continuity sheet, take checks) hit HTTP 429
RESOURCE_EXHAUSTED on busy days. `generate_json` tries the requested model, then each model in
`GODSHOT_MODEL_FALLBACKS`, and logs which one answered so a quota increase can be requested.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Sequence
from typing import Any

from godshot.config import get_model_client, load_config

log = logging.getLogger(__name__)


class AllModelsBusy(RuntimeError):
    """No model in the chain gave a usable answer (rate limited or unreadable)."""


def is_rate_limited(e: Exception) -> bool:
    """True for HTTP 429 / RESOURCE_EXHAUSTED from the genai SDK (or anything that says so)."""
    code = getattr(e, "code", None) or getattr(e, "status_code", None)
    if code == 429:
        return True
    text = f"{getattr(e, 'status', '')} {e}"
    return "RESOURCE_EXHAUSTED" in text or "429" in text.split(" ", 1)[0]


def is_transient(e: Exception) -> bool:
    """True for a dropped connection or a server-side hiccup (5xx), worth retrying the same call."""
    code = getattr(e, "code", None) or getattr(e, "status_code", None)
    if code in (500, 502, 503, 504):
        return True
    name = type(e).__name__
    text = str(e).lower()
    return name in {
        "ReadError",
        "WriteError",
        "ConnectError",
        "RemoteProtocolError",
        "ReadTimeout",
        "WriteTimeout",
        "ConnectTimeout",
        "PoolTimeout",
    } or any(s in text for s in ("broken pipe", "connection reset", "server disconnected", "unavailable"))


def retry_waits() -> list[float]:
    """Seconds to wait before each retry of the SAME model (GODSHOT_RETRY_WAITS, default "10,30")."""
    raw = os.environ.get("GODSHOT_RETRY_WAITS", "10,30")
    return [float(x) for x in raw.split(",") if x.strip()]


def call_with_retry(model: str, call: Any) -> Any:
    """`call()` with retries of the same model on a rate limit or a transient network error, so a short
    burst of 429s or one dropped connection does not hand the job to a weaker fallback model."""
    waits = retry_waits()
    for attempt in range(len(waits) + 1):
        try:
            return call()
        except Exception as e:
            if attempt == len(waits) or not (is_rate_limited(e) or is_transient(e)):
                raise
            why = "rate limited (429)" if is_rate_limited(e) else f"network error ({type(e).__name__})"
            log.warning("%s %s; retrying in %.0f s", model, why, waits[attempt])
            time.sleep(waits[attempt])
    raise AssertionError("unreachable")


def model_chain(model: str) -> list[str]:
    """The requested model, then the configured fallbacks (no duplicates, order kept)."""
    out: list[str] = []
    for m in (model, *load_config().MODEL_FALLBACKS):
        if m and m not in out:
            out.append(m)
    return out


def with_fallback(model: str, call: Any) -> tuple[Any, str]:
    """Run `call(model_id)`; on a rate limit (429) run it again with the next model in the chain.
    Returns (result, model that answered). For call sites that need the raw response."""
    chain = model_chain(model)
    for i, m in enumerate(chain):
        try:
            out = call_with_retry(m, lambda m=m: call(m))
        except Exception as e:
            if not is_rate_limited(e) or i == len(chain) - 1:
                raise
            log.warning("%s is rate limited (429); trying %s", m, chain[i + 1])
            continue
        if i:
            log.info("answered by fallback model %s", m)
        return out, m
    raise AssertionError("unreachable")


def _first_answer(
    model: str,
    contents: str | Sequence[Any],
    config: Any,
    parse: Any,
    client: Any | None,
) -> tuple[Any, str]:
    """Walk the model chain. Rate limits and unreadable replies move on to the next model; any other error
    is raised at once."""
    client = client or get_model_client()
    chain = model_chain(model)
    last: Exception | None = None
    for i, m in enumerate(chain):
        nxt = f"; trying {chain[i + 1]}" if i + 1 < len(chain) else ""
        try:
            parts = contents if isinstance(contents, str) else list(contents)
            resp = call_with_retry(
                m,
                lambda m=m, parts=parts: client.models.generate_content(
                    model=m, contents=parts, config=config
                ),
            )
        except Exception as e:
            if not is_rate_limited(e):
                raise
            last = e
            log.warning(
                "%s is rate limited (429)%s. If this keeps happening, ask for a higher quota for it in the "
                "Google Cloud console (IAM & Admin > Quotas).",
                m,
                nxt,
            )
            continue
        try:
            out = parse(resp.text or "")
        except ValueError as e:  # e.g. JSON cut off mid-string
            last = e
            log.warning("%s returned an unreadable reply (%s)%s", m, e, nxt)
            continue
        if i:
            log.info("answered by fallback model %s", m)
        return out, m
    raise AllModelsBusy(f"no usable answer from: {', '.join(chain)}") from last


def generate_json(
    model: str,
    contents: str | Sequence[Any],
    schema: dict[str, Any],
    thinking_level: str = "LOW",
    client: Any | None = None,
    check: Any = None,
) -> tuple[dict[str, Any], str]:
    """`generate_content` with a JSON schema. Returns (parsed JSON, model that answered).

    `check(data)` may raise ValueError to reject an incomplete reply; the next model is then tried."""
    from google.genai import types

    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_json_schema=schema,
        thinking_config=types.ThinkingConfig(thinking_level=thinking_level),
    )

    def parse(t: str) -> dict[str, Any]:
        data = json.loads(t or "{}")
        if check is not None:
            check(data)
        return data

    return _first_answer(model, contents, config, parse, client)


def _text(t: str) -> str:
    if not t.strip():
        raise ValueError("empty reply")
    return t.strip()


def generate_text(
    model: str,
    contents: str | Sequence[Any],
    thinking_level: str = "LOW",
    client: Any | None = None,
) -> tuple[str, str]:
    """Plain-text `generate_content` with the same fallback. Returns (text, model that answered)."""
    from google.genai import types

    config = types.GenerateContentConfig(thinking_config=types.ThinkingConfig(thinking_level=thinking_level))
    return _first_answer(model, contents, config, _text, client)
