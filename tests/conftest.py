"""Shared fixtures: an in-process gateway with scripted fakes for the two external services.

The fakes stand in for Core42 (local lane) and Azure Foundry (cloud lane) so integration tests
are deterministic and can force every failure branch. Live tests (``-m live``) use the real ones.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from secure_hermes.app import create_app
from secure_hermes.audit import AuditStore
from secure_hermes.config import REPO_ROOT, AzureEndpoint, CloudModel, Settings
from secure_hermes.egress import Finished, ProviderError, RouteSelected, TextDelta, ToolCall
from secure_hermes.gateway import Gateway
from secure_hermes.guard import EgressGuard
from secure_hermes.levels import Level
from secure_hermes.local_model import Assessment, LocalModelInvalid, LocalModelUnavailable
from secure_hermes.policy import Policy
from secure_hermes.sanitizer.dictionary import Allowlist, Dictionary, find_terms
from secure_hermes.sanitizer.ner import DetectorUnavailable
from secure_hermes.sanitizer.pipeline import Sanitizer
from secure_hermes.vault import VaultStore

GATEWAY_KEY = "test-key-123"
OTHER_KEY = "test-key-456"  # a second Hermes runtime
ADMIN_KEY = "test-operator-789"
CLOUD_MODELS = (
    CloudModel("primary", "primary", "responses", "low", 2.0, 10.0, "detailed"),
    CloudModel("secondary", "secondary", "chat", None, 2.0, 10.0),
)


class FakeNer:
    """Deterministic NER: finds a fixed list of names. ``down=True`` simulates ner-svc outage."""

    NAMES = {
        "Aisha Al Suwaidi": "PERSON",
        "Khalid Al Shamsi": "PERSON",
        "Oryx Gate Facilities": "ORG",
        "Desert Pearl Systems": "ORG",
        "Coastal Development Authority": "ORG",
        "Ruwais": "LOC",
        "خالد الشامسي": "PERSON",
        "أنظمة لؤلؤة الصحراء": "ORG",
        "Hermes": "ORG",
    }

    def __init__(self):
        self.down = False
        self.ready = True

    def load(self):
        pass

    def __call__(self, text, threshold=None):
        if self.down:
            raise DetectorUnavailable("fake NER down")
        return [s.__class__(s.start, s.end, s.type, "ner", 0.9) for s in find_terms(text, self.NAMES, "ner")]


class FakeLocal:
    """Scripted local model. ``level``/``confidence`` drive classification; flags force failures."""

    @property
    def answers_at_cloud_provider(self) -> bool:
        """As LocalModel: whether local answers go to the provider that serves the cloud lane."""
        return self.answer_provider == "foundry"

    def __init__(self):
        self.level = Level.CONFIDENTIAL
        self.confidence = 0.99
        self.distribution = None  # per-level probabilities, as the real client derives them
        self.spans: list[tuple[str, str]] = []
        self.assess_error: Exception | None = None
        self.answer_error: Exception | None = None
        self.answer_text = "Local answer."
        self.answer_tool_calls = None
        self.answer_provider = "core42"  # "foundry": local answers at the cloud provider (ADR-40)
        self.assess_calls: list[str] = []
        self.answer_calls: list[list[dict]] = []

    async def assess(self, text, already):
        self.assess_calls.append(text)
        if self.assess_error:
            raise self.assess_error
        return Assessment(self.level, self.confidence, list(self.spans), 5.0, self.distribution)

    async def answer(self, messages, tools, max_tokens, timeout_s=45.0):
        self.answer_calls.append(messages)
        if self.answer_error:
            raise self.answer_error
        msg = {"role": "assistant", "content": self.answer_text}
        if self.answer_tool_calls:
            msg["tool_calls"] = self.answer_tool_calls
        return {
            "message": msg,
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            "model": "fake-local",
        }

    async def health(self):
        return self.assess_error is None

    async def aclose(self):
        pass


class FakeEgress:
    """Scripted cloud. ``script`` is a list of events or a callable(messages) -> events.

    ``fail_before_first`` raises EgressFailed-style behaviour by raising ProviderError from the
    stream before any event (the real CloudEgress converts that into EgressFailed).
    """

    def __init__(self):
        self.models = CLOUD_MODELS
        self.calls: list[dict] = []
        self.script = None
        self.error_before_first: Exception | None = None
        self.error_after_first: Exception | None = None

    async def stream(self, messages, tools, max_tokens, tool_choice=None):
        self.calls.append({"messages": messages, "tools": tools, "max_tokens": max_tokens, "tool_choice": tool_choice})
        if self.error_before_first:
            raise self.error_before_first
        events = self.script(messages) if callable(self.script) else (self.script or [TextDelta("ok")])
        yield RouteSelected(CLOUD_MODELS[0], 1)
        for i, ev in enumerate(events):
            if i == 1 and self.error_after_first:
                raise self.error_after_first
            yield ev
        if not any(isinstance(e, Finished) for e in events):
            yield Finished("stop", 100, 20)

    async def aclose(self):
        pass

    def payload_text(self) -> str:
        """Everything that would have left the network, as one string."""
        return json.dumps(self.calls, ensure_ascii=False)


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    d = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", d)
    return d


def set_policy(config_dir: Path, **changes) -> None:
    path = config_dir / "policy.json"
    doc = json.loads(path.read_text())
    doc.update(changes)
    path.write_text(json.dumps(doc))


@pytest.fixture
def settings(tmp_path: Path, config_dir: Path) -> Settings:
    ep = AzureEndpoint("https://example.invalid", "x", "2024-10-21")
    return Settings(
        local=ep,
        local_detect_deployment="d",
        local_answer_deployment="a",
        local_vision_deployment="v",
        transcription_model="small",
        cloud=ep,
        cloud_models=CLOUD_MODELS,
        gateway_keys=frozenset({GATEWAY_KEY, OTHER_KEY}),
        ner_enabled=False,
        ner_model="none",
        ner_threshold=0.4,
        guard_ner_threshold=0.5,
        policy_path=config_dir / "policy.json",
        dictionary_dir=config_dir / "dictionaries",
        allowlist_path=config_dir / "allowlist.json",
        db_path=tmp_path / "audit.db",
        release_id="test",
        admin_keys=frozenset({ADMIN_KEY}),
        uploads_dir=tmp_path / "uploads",
        workspace_dir=tmp_path / "workspace",
    )


@pytest.fixture
def fakes():
    return FakeNer(), FakeLocal(), FakeEgress()


@pytest.fixture
def gateway(settings, fakes) -> Gateway:
    ner, local, egress = fakes
    policy = Policy(settings.policy_path)
    dictionary = Dictionary(settings.dictionary_dir)
    allowlist = Allowlist(settings.allowlist_path)
    return Gateway(
        settings,
        policy,
        Sanitizer(policy, dictionary, allowlist, ner, local),
        EgressGuard(policy, dictionary, allowlist, ner),
        egress,
        local,
        VaultStore(),
        AuditStore(settings.db_path),
    )


@pytest.fixture
async def client(gateway):
    app = create_app(gateway)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gw") as c:
            yield c


def headers(session: str = "s1") -> dict:
    return {"Authorization": f"Bearer {GATEWAY_KEY}", "X-SH-Session": session}


def sid(session: str = "s1") -> str:
    """The gateway's internal id for ``session`` sent with the test key (ADR-26)."""
    from secure_hermes.sessions import owner_of, scoped

    return scoped(owner_of(GATEWAY_KEY), session)


def chat(content: str, **extra) -> dict:
    return {"model": "secure-hermes", "messages": [{"role": "user", "content": content}], **extra}


__all__ = [
    "ADMIN_KEY",
    "GATEWAY_KEY",
    "OTHER_KEY",
    "FakeEgress",
    "FakeLocal",
    "FakeNer",
    "Finished",
    "LocalModelInvalid",
    "LocalModelUnavailable",
    "ProviderError",
    "TextDelta",
    "ToolCall",
    "chat",
    "headers",
    "replace",
    "set_policy",
    "sid",
]
