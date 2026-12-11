"""The local-lane client over HTTP (Core42 here, vLLM in the architecture): the request it sends,
how it parses the schema answer and its log-probs, and every failure it must turn into an
exception the gateway fails closed on (FR1, FR4)."""

from __future__ import annotations

import json
import math

import httpx
import pytest

from secure_hermes.config import AzureEndpoint
from secure_hermes.levels import Level
from secure_hermes.local_model import LocalModel, LocalModelFiltered, LocalModelInvalid, LocalModelUnavailable

EP = AzureEndpoint("https://core42.invalid", "k-123", "2024-10-21")


def _tokens(content: str, cuts: list[str], alts: dict[int, list[tuple[str, float]]]) -> list[dict]:
    """Log-prob entries for ``content`` split into ``cuts``; ``alts[i]`` are token i's top alternatives."""
    assert "".join(cuts) == content
    return [
        {
            "token": c,
            "logprob": math.log(dict(alts.get(i, [(c, 1.0)])).get(c, 1.0)),
            "top_logprobs": [{"token": t, "logprob": math.log(p)} for t, p in alts.get(i, [(c, 1.0)])],
        }
        for i, c in enumerate(cuts)
    ]


def _completion(content: str, logprobs: list[dict] | None = None, finish: str = "stop") -> dict:
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish,
                "logprobs": {"content": logprobs or []},
            }
        ],
        "usage": {"prompt_tokens": 9},
    }


def _model(handler) -> tuple[LocalModel, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request, len(seen))

    client = httpx.AsyncClient(transport=httpx.MockTransport(record))
    return LocalModel(EP, "detect-dep", "answer-dep", client=client), seen


CONTENT = json.dumps(
    {
        "level": "CONFIDENTIAL",
        "spans": [
            {"text": "Oryx Gate Facilities", "type": "ORG"},
            {"text": "x", "type": "NOT_A_TYPE"},
            {"text": "  ", "type": "PERSON"},
        ],
    },
    separators=(",", ":"),
)
CUTS = ['{"level":"', "CONF", "IDENT", "IAL", CONTENT[len('{"level":"CONFIDENTIAL') :]]


async def test_assess_sends_one_schema_call_and_reads_the_level_distribution():
    lp = _tokens(CONTENT, CUTS, {1: [("CONF", 0.7), ("S", 0.2), ("OPEN", 0.1)]})
    model, seen = _model(lambda req, n: httpx.Response(200, json=_completion(CONTENT, lp)))
    got = await model.assess("Memo text", ["[ORG_1]"])
    req = seen[0]
    assert req.url.path == "/openai/deployments/detect-dep/chat/completions"
    assert req.url.params["api-version"] == "2024-10-21" and req.headers["api-key"] == "k-123"
    body = json.loads(req.content)
    assert body["temperature"] == 0 and body["logprobs"] and body["response_format"]["json_schema"]["strict"]
    assert got.level is Level.CONFIDENTIAL and got.spans == [("Oryx Gate Facilities", "ORG")]
    assert got.confidence == pytest.approx(0.7)
    # An unchosen "S" has no visible continuation: it counts one level up, as ADR-3 always did (ADR-25).
    assert got.distribution == pytest.approx({Level.CONFIDENTIAL: 0.7, Level.SENSITIVE: 0.2, Level.OPEN: 0.1})
    await model.aclose()


async def test_chosen_s_is_split_by_the_next_token():
    content = '{"level":"SECRET","spans":[]}'
    cuts = ['{"level":"', "S", "ECRET", '","spans":[]}']
    lp = _tokens(content, cuts, {1: [("S", 0.9), ("CONF", 0.1)], 2: [("ECRET", 0.6), ("ENSITIVE", 0.4)]})
    model, _ = _model(lambda req, n: httpx.Response(200, json=_completion(content, lp)))
    got = await model.assess("Drill plan", [])
    assert got.level is Level.SECRET
    assert got.distribution == pytest.approx({Level.SECRET: 0.54, Level.SENSITIVE: 0.36, Level.CONFIDENTIAL: 0.1})


async def test_missing_logprobs_mean_zero_confidence():
    model, _ = _model(lambda req, n: httpx.Response(200, json=_completion('{"level":"OPEN","spans":[]}')))
    got = await model.assess("What is the capital of France?", [])
    assert got.level is Level.OPEN and got.confidence == 0.0 and got.distribution is None


async def test_invalid_output_is_retried_once():
    good = _completion('{"level":"OPEN","spans":[]}')
    model, seen = _model(lambda req, n: httpx.Response(200, json=_completion("not json") if n == 1 else good))
    assert (await model.assess("hi", [])).level is Level.OPEN and len(seen) == 2


@pytest.mark.parametrize(
    "bad",
    [
        _completion("not json"),
        _completion('{"level":"TOP SECRET","spans":[]}'),
        _completion('{"level":"OPEN","spans":[]}', finish="length"),  # truncated: never trusted
        {"choices": []},
    ],
)
async def test_invalid_output_twice_fails_closed(bad):
    model, seen = _model(lambda req, n: httpx.Response(200, json=bad))
    with pytest.raises(LocalModelInvalid):
        await model.assess("hi", [])
    assert len(seen) == 2


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(500, text="upstream"), LocalModelUnavailable),
        (httpx.Response(429, text="slow down"), LocalModelUnavailable),
        (httpx.Response(400, text='{"error":{"code":"content_filter"}}'), LocalModelFiltered),
    ],
)
async def test_http_errors_become_typed_failures(response, error):
    model, _ = _model(lambda req, n: response)
    with pytest.raises(error):
        await model.assess("hi", [])


async def test_network_error_is_unavailable():
    def boom(req, n):
        raise httpx.ConnectError("refused")

    model, _ = _model(boom)
    with pytest.raises(LocalModelUnavailable):
        await model.assess("hi", [])


async def test_answer_sends_only_known_message_fields():
    reply = {
        "choices": [{"message": {"role": "assistant", "content": "Local answer."}, "finish_reason": "stop"}],
        "usage": {"completion_tokens": 3},
        "model": "gpt-5.1",
    }
    model, seen = _model(lambda req, n: httpx.Response(200, json=reply))
    messages = [
        {"role": "developer", "content": "Be brief.", "reasoning_content": "x", "name": None},
        {"role": "user", "content": "SECRET\nDrill plan."},
    ]
    tools = [{"type": "function", "function": {"name": "read_file"}}]
    got = await model.answer(messages, tools, max_tokens=100)
    body = json.loads(seen[0].content)
    assert seen[0].url.path == "/openai/deployments/answer-dep/chat/completions"
    assert body["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "SECRET\nDrill plan."},
    ]
    assert body["tools"] == tools and body["max_completion_tokens"] == 256  # never below 256
    assert got["message"]["content"] == "Local answer." and got["model"] == "core42:gpt-5.1"


async def test_answer_without_choices_is_invalid():
    model, _ = _model(lambda req, n: httpx.Response(200, json={"choices": []}))
    with pytest.raises(LocalModelInvalid):
        await model.answer([{"role": "user", "content": "hi"}], None, 50)


async def test_health_probe_is_cached_both_ways():
    state = {"up": True}
    model, seen = _model(lambda req, n: httpx.Response(200 if state["up"] else 503, json=_completion("ok")))
    assert await model.health() and await model.health()
    assert len(seen) == 1  # the portal polls /readyz; each probe is a paid call
    model._health = None
    state["up"] = False
    assert not await model.health() and not await model.health()
    assert len(seen) == 2


@pytest.mark.parametrize("content", ['["OPEN"]', '{"level": 3}', '{"spans": []}'])
async def test_wrong_shapes_fail_closed_too(content):
    """Regression (coverage pass, 2026-11-10): an empty ``choices`` list or a JSON value of the
    wrong shape raised IndexError/TypeError past the retry, instead of LocalModelInvalid."""
    model, _ = _model(lambda req, n: httpx.Response(200, json=_completion(content)))
    with pytest.raises(LocalModelInvalid):
        await model.assess("hi", [])


async def test_answers_go_to_the_answer_endpoint_and_classification_stays_on_core42():
    """ADR-40: local answers on Azure Foundry (its URL and key), classification on Core42."""
    foundry = AzureEndpoint("https://foundry.invalid", "f-456", "2025-04-01-preview")
    seen: list[httpx.Request] = []
    reply = {"choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}], "model": "m"}

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "answer-dep" in request.url.path:
            return httpx.Response(200, json=reply)
        return httpx.Response(200, json=_completion(CONTENT))

    client = httpx.AsyncClient(transport=httpx.MockTransport(record))
    model = LocalModel(
        EP, "detect-dep", "answer-dep", client=client, answer_endpoint=foundry, answer_provider="foundry"
    )
    await model.answer([{"role": "user", "content": "hi"}], None, 50)
    await model.assess("hi", [])
    assert seen[0].url.host == "foundry.invalid" and seen[0].headers["api-key"] == "f-456"
    assert seen[0].url.params["api-version"] == "2025-04-01-preview"
    assert seen[1].url.host == "core42.invalid" and seen[1].headers["api-key"] == "k-123"
    assert model.answer_provider == "foundry"
    assert LocalModel(EP, "d", "a").answer_provider == "core42"  # no answer endpoint: Core42 answers
