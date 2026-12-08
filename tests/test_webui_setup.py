"""scripts/webui_setup.py against a fake Open WebUI: what it installs, and that it is idempotent."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import webui_setup as W

ENV = {
    "SH_WEBUI_ADMIN_EMAIL": "admin@secure-hermes.local",
    "SH_WEBUI_ADMIN_PASSWORD": "pw",
    "SH_PORTAL_SERVICE_KEY": "svc-secret",
}


class FakeOpenWebUI:
    """Just enough of Open WebUI 0.13.5's REST API, with its state, to check the script."""

    def __init__(self) -> None:
        self.functions: dict[str, dict] = {}
        self.valves: dict[str, dict] = {}
        self.models: dict[str, dict] = {}
        self.grants: dict[str, list] = {}
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.calls.append(f"{method} {path}")
        body = json.loads(request.content) if request.content else {}
        if path == "/health":
            return httpx.Response(200, json={"status": True})
        if path == "/api/v1/auths/signin":
            ok = body == {"email": ENV["SH_WEBUI_ADMIN_EMAIL"], "password": ENV["SH_WEBUI_ADMIN_PASSWORD"]}
            return httpx.Response(200, json={"token": "tok"}) if ok else httpx.Response(400, json={})
        if request.headers.get("authorization") != "Bearer tok":
            return httpx.Response(401, json={"detail": "unauthorised"})
        if path.startswith("/api/v1/functions/"):
            return self._functions(path, body)
        return self._models(request, path, method, body)

    def _functions(self, path: str, body: dict) -> httpx.Response:
        if path == "/api/v1/functions/create":
            self.functions[body["id"]] = {**body, "is_active": False}
            return httpx.Response(200, json=self.functions[body["id"]])
        if path.startswith("/api/v1/functions/id/"):
            fid, _, rest = path.removeprefix("/api/v1/functions/id/").partition("/")
            if fid not in self.functions:
                return httpx.Response(404, json={})
            if rest == "":
                return httpx.Response(200, json=self.functions[fid])
            if rest == "update":
                self.functions[fid].update(body)
                return httpx.Response(200, json=self.functions[fid])
            if rest == "toggle":
                self.functions[fid]["is_active"] = not self.functions[fid]["is_active"]
                return httpx.Response(200, json=self.functions[fid])
            if rest == "valves/update":
                self.valves[fid] = body
                return httpx.Response(200, json=body)
        return httpx.Response(404, json={"detail": path})

    def _models(self, request: httpx.Request, path: str, method: str, body: dict) -> httpx.Response:
        if path == "/api/v1/models/model" and method == "GET":
            mid = request.url.params["id"]
            return httpx.Response(200, json=self.models[mid]) if mid in self.models else httpx.Response(401, json={})
        if path in ("/api/v1/models/create", "/api/v1/models/model/update"):
            if path.endswith("create") and body["id"] in self.models:
                return httpx.Response(401, json={"detail": "taken"})
            self.models[body["id"]] = body
            return httpx.Response(200, json=body)
        if path == "/api/v1/models/model/access/update":
            self.grants[body["id"]] = body["access_grants"]
            return httpx.Response(200, json={})
        if path == "/api/models":
            active = "secure_hermes" in self.functions and self.functions["secure_hermes"]["is_active"]
            ids = [m["id"] for m in W.MODELS] if active else []
            return httpx.Response(200, json={"data": [{"id": i} for i in ids]})
        return httpx.Response(404, json={"detail": path})


def provision(fake: FakeOpenWebUI) -> None:
    with httpx.Client(base_url="http://owui", transport=httpx.MockTransport(fake)) as http:
        W.wait_ready(http, 5)
        W.sign_in(http, ENV)
        for name in W.FUNCTIONS:
            W.install_function(http, W.WEBUI_DIR / name)
        W.set_pipe_valves(http, ENV, "http://127.0.0.1:8080")
        for spec in W.MODELS:
            W.write_model(http, spec)
        W.check(http)


def test_setup_installs_the_three_functions_active_from_the_repository_files():
    fake = FakeOpenWebUI()
    provision(fake)
    assert set(fake.functions) == {"secure_hermes", "secure_hermes_sovereign", "secure_hermes_review"}
    assert all(f["is_active"] for f in fake.functions.values())
    pipe_src = (W.WEBUI_DIR / "pipe_secure_hermes.py").read_text(encoding="utf-8")
    assert fake.functions["secure_hermes"]["content"] == pipe_src  # installed from the file, unedited
    assert fake.functions["secure_hermes"]["name"] == "Secure Hermes"


def test_setup_points_the_pipe_at_the_portal_with_the_service_key():
    fake = FakeOpenWebUI()
    provision(fake)
    assert fake.valves["secure_hermes"]["SERVICE_URL"] == "http://127.0.0.1:8080"
    assert fake.valves["secure_hermes"]["SERVICE_KEY"] == "svc-secret"
    assert fake.valves["secure_hermes"]["REQUIRE_REVIEW"] is True  # answers stay drafts until approved
    assert fake.valves["secure_hermes_review"]["SERVICE_URL"] == "http://127.0.0.1:8080"
    assert fake.valves["secure_hermes_review"]["SERVICE_KEY"] == "svc-secret"


def test_models_carry_the_toggle_no_file_injection_and_read_access_for_everyone():
    fake = FakeOpenWebUI()
    provision(fake)
    assert set(fake.models) == {"secure_hermes.agent", "secure_hermes.chat"}
    for mid, m in fake.models.items():
        assert m["base_model_id"] is None  # overrides the pipe model of the same id
        caps = m["meta"]["capabilities"]
        assert caps["file_context"] is False  # Open WebUI must not paste file text past the pipe
        assert not any(caps[k] for k in ("web_search", "image_generation", "code_interpreter", "memory"))
        assert m["meta"]["filterIds"] == ["secure_hermes_sovereign"]
        assert m["meta"]["actionIds"] == ["secure_hermes_review"]  # the review buttons under each answer
        assert fake.grants[mid] == [{"principal_type": "user", "principal_id": "*", "permission": "read"}]
        # Open WebUI shows only raster model pictures; an SVG is replaced by its own logo
        image = m["meta"]["profile_image_url"]
        assert image.startswith("data:image/png;base64,") and base64.b64decode(image.split(",", 1)[1])[:4] == b"\x89PNG"


def test_setup_is_idempotent_and_never_toggles_an_active_function_off():
    fake = FakeOpenWebUI()
    provision(fake)
    provision(fake)
    assert all(f["is_active"] for f in fake.functions.values())
    assert sum(c.endswith("/toggle") for c in fake.calls) == 3  # once per function, on the first run only
    assert any(c == "POST /api/v1/models/model/update" for c in fake.calls)


def test_wrong_admin_password_stops_with_a_hint_and_no_secret():
    fake = FakeOpenWebUI()
    with (
        httpx.Client(base_url="http://owui", transport=httpx.MockTransport(fake)) as http,
        pytest.raises(SystemExit) as exc,
    ):
        W.sign_in(http, {**ENV, "SH_WEBUI_ADMIN_PASSWORD": "nope"})
    assert "sign-in failed" in str(exc.value)
    assert "nope" not in str(exc.value)


def test_open_webui_settings_switch_off_every_route_around_the_gateway():
    env = (Path(W.ROOT) / "deploy" / "webui" / "open-webui.env").read_text(encoding="utf-8")
    settings = dict(
        line.split("=", 1) for line in env.splitlines() if line and not line.startswith("#") and "=" in line
    )
    for name in (
        "ENABLE_OLLAMA_API",
        "ENABLE_OPENAI_API",
        "ENABLE_TOOL_SERVERS",
        "ENABLE_WEB_SEARCH",
        "ENABLE_CODE_INTERPRETER",
        "ENABLE_CODE_EXECUTION",
        "ENABLE_IMAGE_GENERATION",
        "ENABLE_TITLE_GENERATION",
        "ENABLE_FOLLOW_UP_GENERATION",
        "ENABLE_TAGS_GENERATION",
        "ENABLE_MEMORIES",
        "ENABLE_SIGNUP",
        "ENABLE_ADMIN_CHAT_ACCESS",
        "ENABLE_PERSISTENT_CONFIG",
        "USER_PERMISSIONS_CHAT_WEB_UPLOAD",
        "USER_PERMISSIONS_CHAT_SYSTEM_PROMPT",
    ):
        assert settings.get(name) == "false", name
    assert settings["OFFLINE_MODE"] == "true"
    assert settings["BYPASS_EMBEDDING_AND_RETRIEVAL"] == "true"
    for secret in ("WEBUI_SECRET_KEY", "WEBUI_ADMIN_PASSWORD", "SH_PORTAL_SERVICE_KEY"):
        assert secret not in settings  # secrets come from .env at start, never from this file
