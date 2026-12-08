"""Provision Open WebUI as the Secure Hermes front end (ADR-32). `scripts/up.sh` runs it after start.

    .venv/bin/python scripts/webui_setup.py [--url http://127.0.0.1:8090]

Idempotent. Signs in as the admin that Open WebUI created from WEBUI_ADMIN_EMAIL/PASSWORD (.env),
then:
  1. installs (or updates) the three functions from this repository, never from Open WebUI's editor:
     secure_hermes/webui/pipe_secure_hermes.py  -> models "Secure Hermes · Agent" and "· Chat"
     secure_hermes/webui/filter_sovereign.py    -> the Sovereign toggle in the message box
     secure_hermes/webui/action_review.py       -> the review buttons under each answer (approve,
                                                   ask for a local answer)
  2. points the pipe and the review action at the portal's service API (SH_PORTAL_SERVICE_KEY) on
     loopback;
  3. writes the two model entries: description, capabilities (no Open WebUI file injection, no
     web search, code interpreter, image generation or memory), the Sovereign toggle, the review
     buttons, starter prompts, and read access for every signed-in user.

It prints no secret. Exit status 0 when Open WebUI matches this repository.
"""

from __future__ import annotations

import argparse
import base64
import re
import sys
import time
from pathlib import Path

import httpx
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
WEBUI_DIR = ROOT / "secure_hermes" / "webui"
FUNCTIONS = ("pipe_secure_hermes.py", "filter_sovereign.py", "action_review.py")
PIPE_ID = "secure_hermes"
FILTER_ID = "secure_hermes_sovereign"
REVIEW_ID = "secure_hermes_review"
EVERYONE = [{"principal_type": "user", "principal_id": "*", "permission": "read"}]

# The models' picture. A PNG: Open WebUI serves only raster model images and replaces an SVG (which
# could run script on its origin) with its own logo.
AVATAR = "data:image/png;base64," + base64.b64encode((ROOT / "deploy" / "webui" / "avatar.png").read_bytes()).decode()

CAPABILITIES = {
    "vision": True,  # images go to the portal, which masks them locally (OCR + faces) first
    "file_upload": True,
    "file_context": False,  # Open WebUI must not paste file text into the prompt: the pipe sends files itself
    "citations": True,
    "status_updates": True,
    "web_search": False,
    "image_generation": False,
    "video_generation": False,
    "code_interpreter": False,
    "terminal": False,
    "usage": False,
    "memory": False,
    "builtin_tools": False,
}

MODELS = [
    {
        "id": f"{PIPE_ID}.agent",
        "name": "Secure Hermes · Agent",
        "description": (
            "Hermes Agent with its tools (your files, documents, calculations). Sensitive values are masked on "
            "this machine before the cloud model sees them and restored in the answer."
        ),
        "suggestions": [
            ("Summarise a document", "Attach a file, then ask for the key points and any deadlines."),
            ("Draft from my files", "List the files in my folder and draft a one-page brief from them."),
            ("لخّص المستند", "أرفق ملفاً واطلب ملخصاً بالنقاط الرئيسية."),
            ("Check what is sensitive", "Which parts of this message would be masked, and why?"),
        ],
    },
    {
        "id": f"{PIPE_ID}.chat",
        "name": "Secure Hermes · Chat",
        "description": (
            "A direct answer without agent tools: faster, for questions and rewriting. The same masking and "
            "privacy receipt apply."
        ),
        "suggestions": [
            ("Rewrite politely", "Rewrite this email so it is shorter and more polite: "),
            ("Explain simply", "Explain this paragraph in plain words: "),
            ("ترجم إلى الإنجليزية", "ترجم النص التالي إلى الإنجليزية: "),
        ],
    },
]


def header_field(source: str, name: str) -> str:
    """Read one field of an Open WebUI function's front-matter docstring."""
    m = re.search(rf"^{name}:\s*(.+)$", source, re.M)
    if not m:
        raise SystemExit(f"function source has no '{name}:' line")
    return m.group(1).strip()


def wait_ready(http: httpx.Client, seconds: int) -> None:
    """Wait until Open WebUI answers /health (first start runs migrations)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if http.get("/health").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(2)
    raise SystemExit(f"Open WebUI did not answer /health within {seconds} s; see var/webui.log")


def sign_in(http: httpx.Client, env: dict) -> None:
    """Sign in as the admin from .env and keep the bearer on the client."""
    email, password = env.get("SH_WEBUI_ADMIN_EMAIL"), env.get("SH_WEBUI_ADMIN_PASSWORD")
    if not email or not password:
        raise SystemExit("set SH_WEBUI_ADMIN_EMAIL and SH_WEBUI_ADMIN_PASSWORD in .env (scripts/init_env.py)")
    r = http.post("/api/v1/auths/signin", json={"email": email, "password": password})
    if r.status_code != 200:
        raise SystemExit(
            f"admin sign-in failed ({r.status_code}). The admin is created on first start only; if var/webui "
            "was created with another password, reset it in Open WebUI or remove var/webui"
        )
    http.headers["Authorization"] = f"Bearer {r.json()['token']}"


def install_function(http: httpx.Client, path: Path) -> str:
    """Create or update one function from its source file, and make sure it is active."""
    source = path.read_text(encoding="utf-8")
    fid = header_field(source, "id")
    form = {
        "id": fid,
        "name": header_field(source, "title"),
        "content": source,
        "meta": {"description": header_field(source, "description")},
    }
    current = http.get(f"/api/v1/functions/id/{fid}")
    if current.status_code == 200:
        r = http.post(f"/api/v1/functions/id/{fid}/update", json=form)
        action = "updated"
    else:
        r = http.post("/api/v1/functions/create", json=form)
        action = "installed"
    if r.status_code != 200:
        raise SystemExit(f"function {fid}: {action} failed ({r.status_code}): {r.text[:300]}")
    state = http.get(f"/api/v1/functions/id/{fid}").json()
    if not state.get("is_active"):
        http.post(f"/api/v1/functions/id/{fid}/toggle").raise_for_status()
    print(f"  function {fid}: {action}, active")
    return fid


def set_pipe_valves(http: httpx.Client, env: dict, portal_url: str) -> None:
    """Point the pipe at the portal's service API with the service key (never printed)."""
    key = env.get("SH_PORTAL_SERVICE_KEY")
    if not key:
        raise SystemExit("set SH_PORTAL_SERVICE_KEY in .env (scripts/init_env.py)")
    valves = {
        "SERVICE_URL": portal_url,
        "SERVICE_KEY": key,
        "SHOW_RECEIPT": True,
        "TIMEOUT_S": 600,
        "REQUIRE_REVIEW": True,
    }
    r = http.post(f"/api/v1/functions/id/{PIPE_ID}/valves/update", json=valves)
    if r.status_code != 200:
        raise SystemExit(f"pipe valves: update failed ({r.status_code}): {r.text[:300]}")
    review = {"SERVICE_URL": portal_url, "SERVICE_KEY": key, "TIMEOUT_S": 600}
    r = http.post(f"/api/v1/functions/id/{REVIEW_ID}/valves/update", json=review)
    if r.status_code != 200:
        raise SystemExit(f"review valves: update failed ({r.status_code}): {r.text[:300]}")
    print(f"  pipe and review valves: service {portal_url}, service key set")


def write_model(http: httpx.Client, spec: dict) -> None:
    """Create or update the model entry that dresses one pipe model."""
    form = {
        "id": spec["id"],
        "base_model_id": None,  # same id as the pipe model: this entry overrides its info
        "name": spec["name"],
        "meta": {
            "profile_image_url": AVATAR,
            "description": spec["description"],
            "capabilities": CAPABILITIES,
            "filterIds": [FILTER_ID],
            "actionIds": [REVIEW_ID],
            "suggestion_prompts": [{"title": [t, ""], "content": c} for t, c in spec["suggestions"]],
            "tags": [{"name": "secure"}],
        },
        "params": {},
        "access_grants": EVERYONE,
        "is_active": True,
    }
    exists = http.get("/api/v1/models/model", params={"id": spec["id"]}).status_code == 200
    r = http.post("/api/v1/models/model/update" if exists else "/api/v1/models/create", json=form)
    if r.status_code != 200:
        raise SystemExit(f"model {spec['id']}: write failed ({r.status_code}): {r.text[:300]}")
    r = http.post("/api/v1/models/model/access/update", json={"id": spec["id"], "access_grants": EVERYONE})
    if r.status_code != 200:
        raise SystemExit(f"model {spec['id']}: access update failed ({r.status_code}): {r.text[:300]}")
    print(f"  model {spec['id']}: {'updated' if exists else 'created'}, visible to every signed-in user")


def check(http: httpx.Client) -> None:
    """Confirm the admin's model list now holds exactly the Secure Hermes models."""
    models = http.get("/api/models").json().get("data", [])
    ids = sorted(m["id"] for m in models)
    want = sorted(spec["id"] for spec in MODELS)
    missing = [i for i in want if i not in ids]
    others = [i for i in ids if i not in want]
    if missing:
        raise SystemExit(f"models missing from Open WebUI: {missing} (is the pipe active? see var/webui.log)")
    if others:
        print(f"  note: other models are visible too: {others}")
    print(f"  models: {', '.join(ids)}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="http://127.0.0.1:8090", help="Open WebUI")
    ap.add_argument("--portal", default="http://127.0.0.1:8080", help="the portal's service API, as Open WebUI sees it")
    ap.add_argument("--wait", type=int, default=180, help="seconds to wait for Open WebUI")
    args = ap.parse_args()
    env = {k: v for k, v in dotenv_values(ROOT / ".env").items() if v is not None}
    with httpx.Client(base_url=args.url, timeout=60) as http:
        wait_ready(http, args.wait)
        sign_in(http, env)
        for name in FUNCTIONS:
            install_function(http, WEBUI_DIR / name)
        set_pipe_valves(http, env, args.portal)
        for spec in MODELS:
            write_model(http, spec)
        check(http)
    return 0


if __name__ == "__main__":
    sys.exit(main())
