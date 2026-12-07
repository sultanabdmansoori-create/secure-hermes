#!/usr/bin/env python3
"""Create .env from .env.example if it is missing, and fill the local keys with random values.

The runtime key (SH_GATEWAY_KEYS), the portal's key for Hermes (SH_HERMES_API_KEY), the operator
key (SH_ADMIN_KEYS), the key Open WebUI uses for the portal's service API (SH_PORTAL_SERVICE_KEY),
Open WebUI's session-signing secret (WEBUI_SECRET_KEY) and the first Open WebUI administrator's
password (SH_WEBUI_ADMIN_PASSWORD) are random strings this machine generates; a value already set
is never changed. A line missing from an older .env is added. The provider keys (Core42, Azure
Foundry) are left for you to fill in, or run without them in offline mode (SH_OFFLINE=1, simulated
models: `make up-offline`).

    python scripts/init_env.py        (run by `make setup`)
"""

from __future__ import annotations

import re
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GENERATED = {
    "SH_GATEWAY_KEYS": "sh-",
    "SH_HERMES_API_KEY": "sh-",
    "SH_ADMIN_KEYS": "sh-",
    "SH_PORTAL_SERVICE_KEY": "svc-",
    "WEBUI_SECRET_KEY": "",
    "SH_WEBUI_ADMIN_PASSWORD": "",
}
DEFAULTS = {"SH_WEBUI_ADMIN_EMAIL": "admin@secure-hermes.local"}


def main() -> None:
    env = ROOT / ".env"
    if not env.exists():
        env.write_text((ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
        env.chmod(0o600)
        print("created .env from .env.example")
    text = env.read_text(encoding="utf-8")
    for name, value in DEFAULTS.items():
        if not re.search(rf"^{name}=", text, re.M):
            text = text.rstrip("\n") + f"\n{name}={value}\n"
    filled = []
    for name, prefix in GENERATED.items():
        if not re.search(rf"^{name}=", text, re.M):
            text = text.rstrip("\n") + f"\n{name}=\n"
        pattern = re.compile(rf"^{name}=[ \t]*$", re.M)
        if pattern.search(text):
            text = pattern.sub(f"{name}={prefix}{secrets.token_urlsafe(24)}", text, count=1)
            filled.append(name)
    env.write_text(text, encoding="utf-8")
    if filled:
        print(f"generated random {', '.join(filled)} in .env")
    if re.search(r"^(CORE42_API_KEY|AZURE_FOUNDRY_API_KEY)=[ \t]*$", text, re.M):
        print("provider keys are empty: fill them in .env, or run with simulated models: make up-offline")


if __name__ == "__main__":
    main()
