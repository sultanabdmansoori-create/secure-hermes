"""Runtime configuration.

Secrets and endpoints come from environment variables (a local ``.env`` in development, never
committed). Behaviour that a reviewer should be able to read and diff (policy, model routes,
dictionaries) lives in versioned JSON files under ``config/``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from .release import startup_release_id

REPO_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(RuntimeError):
    """Raised at startup when required configuration is missing or invalid."""


@dataclass(frozen=True)
class CloudModel:
    """One cloud reasoning route (stand-in for the direct provider APIs, see ADR-7)."""

    name: str
    deployment: str
    transport: str  # "responses" or "chat"
    reasoning_effort: str | None
    price_in_per_m: float
    price_out_per_m: float
    # "auto"/"detailed" asks the model for a summary of its reasoning, shown to the user as its
    # thinking after local restoration (ADR-21). None: no summary.
    reasoning_summary: str | None = None

    def cost_usd(self, input_tokens: int, output_tokens: int) -> float:
        """Cost of one call in US dollars from the per-million-token prices."""
        return (input_tokens * self.price_in_per_m + output_tokens * self.price_out_per_m) / 1e6


@dataclass(frozen=True)
class AzureEndpoint:
    """An Azure-style endpoint: deployments path plus ``api-key`` header."""

    base_url: str
    api_key: str = field(repr=False)
    api_version: str


@dataclass(frozen=True)
class Settings:
    """Everything the gateway reads at startup: endpoints, model routes, keys, config file paths, timeouts, folders."""

    local: AzureEndpoint
    local_detect_deployment: str
    local_answer_deployment: str
    local_vision_deployment: str
    transcription_model: str
    cloud: AzureEndpoint
    cloud_models: tuple[CloudModel, ...]
    gateway_keys: frozenset[str] = field(repr=False)
    ner_enabled: bool
    ner_model: str
    ner_threshold: float
    guard_ner_threshold: float
    policy_path: Path
    dictionary_dir: Path
    allowlist_path: Path
    db_path: Path
    release_id: str
    # Timeouts in seconds (architecture §F "Execution control").
    local_timeout_s: float = 6.0
    sanitize_budget_s: float = 8.0
    egress_connect_s: float = 5.0
    egress_first_token_s: float = 20.0
    egress_total_s: float = 45.0
    vault_ttl_s: int = 86_400
    # Operator keys: only these may reset a tripped kill switch over HTTP (ADR-26). Never given to
    # a Hermes runtime, whose agent runs tools.
    admin_keys: frozenset[str] = field(default=frozenset(), repr=False)
    # Content copies on disk, purged by the retention job (NFR7, secure_hermes.retention).
    uploads_dir: Path = REPO_ROOT / "var" / "uploads"
    workspace_dir: Path = REPO_ROOT / "var" / "workspace"
    # SH_OFFLINE=1: simulated stand-ins for Core42 and Azure Foundry (secure_hermes.offline), so the
    # system runs without provider keys. Never used for an evaluation.
    offline: bool = False
    # SH_DEVICE_MODEL_URL: an OpenAI-compatible model on this machine (llama-server, ADR-33). When
    # set, it answers Sovereign turns (classified without Core42) and the turns that fail closed or
    # that the local-lane answer model does not answer (ADR-40). None: the local lane alone.
    device_model_url: str | None = None
    device_model_name: str = "qwen3.5-9b"
    device_timeout_s: float = 120.0
    # SH_LOCAL_LANE: the model that classifies, finds residual spans, reads images and answers
    # local-only turns. "core42" (the default, ADR-6, ADR-40): in-country, about 1 s a call; the
    # device model then answers Sovereign turns only. "device": the on-device model above (ADR-36),
    # 25-40 s an image on a laptop GPU. "auto": device when SH_DEVICE_MODEL_URL is set, else Core42.
    local_lane: str = "core42"
    # config/models.json local.answer_provider: where local-only answers go (ADR-40). "foundry": the
    # Azure Foundry endpoint (AZURE_FOUNDRY_*) with local.answer as its deployment; "core42": Core42.
    # With "foundry" the gateway sends that model only turns the policy routes local; a turn that
    # is local because a safeguard failed goes to the device model or is refused.
    local_answer_provider: str = "core42"
    device_assess_timeout_s: float = 20.0  # one classification call on the device
    device_parallel: int = 3  # SH_DEVICE_PARALLEL: requests llama-server serves at once (scripts/device_model.sh)
    device_vision: bool = False  # SH_DEVICE_VISION=1: the device model reads images (a vision projector is loaded)
    # Two-person rule for policy changes (ADR-37): SH_POLICY_SIGNERS names an OpenSSH allowed-signers
    # file; policy.json is then used only with SH_POLICY_MIN_SIGNERS valid signatures in
    # config/policy.sigs/<owner>.sig (make policy-sign). Unset: no signatures are checked.
    policy_signers: Path | None = None
    policy_min_signers: int = 2
    # SH_OTEL_ENDPOINT: an OpenTelemetry Collector's OTLP/HTTP base URL (http://host:4318); one
    # content-free trace per turn is exported there (ADR-38). Unset: tracing is off.
    otel_endpoint: str | None = None
    # Chat history kept by the front ends, purged after 30 days without activity (NFR7,
    # secure_hermes.retention): Hermes's session store and Open WebUI's chats. None: not purged.
    hermes_state_db: Path | None = None
    hermes_history_ttl_s: int = 30 * 86_400
    webui_db: Path | None = None
    webui_chat_ttl_s: int = 30 * 86_400
    # SH_BACKUP_EVERY_S: an encrypted backup of the audit database from the purge loop when the
    # newest is older than this (architecture §K: nightly; secure_hermes.backup). 0: off.
    backup_every_s: float = 0.0
    # sh-docs: SH_DOC_ISOLATION=off parses attachments in the gateway process instead of an isolated
    # worker (secure_hermes.attachments.isolation); SH_DOC_PARSE_TIMEOUT_S caps one document;
    # SH_CLAMD_URL (unix:///path or tcp://host:port) scans every upload with ClamAV first, failing
    # closed; SH_DOC_JOBS_DB is the asynchronous upload queue (default: next to the audit DB).
    doc_isolation: bool = True
    doc_parse_timeout_s: float = 120.0
    clamd_url: str | None = None
    doc_jobs_path: Path | None = None


def _offline() -> bool:
    return os.environ.get("SH_OFFLINE", "").strip().lower() in {"1", "true", "yes"}


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value and _offline():
        return "offline" if name.endswith("_KEY") else "http://offline.invalid"
    if not value:
        raise ConfigError(f"missing required environment variable {name} (or set SH_OFFLINE=1)")
    return value


def _device_model_url() -> str | None:
    """``SH_DEVICE_MODEL_URL`` (e.g. http://127.0.0.1:8089/v1), or None when unset."""
    url = os.environ.get("SH_DEVICE_MODEL_URL", "").strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        raise ConfigError("SH_DEVICE_MODEL_URL must be an http(s) base URL, e.g. http://127.0.0.1:8089/v1")
    return url or None


def _load_cloud_models(path: Path) -> tuple[CloudModel, ...]:
    data = json.loads(path.read_text(encoding="utf-8"))
    models = tuple(
        CloudModel(
            name=m["name"],
            deployment=m["deployment"],
            transport=m["transport"],
            reasoning_effort=m.get("reasoning_effort"),
            price_in_per_m=float(m["price_in_per_m"]),
            price_out_per_m=float(m["price_out_per_m"]),
            reasoning_summary=m.get("reasoning_summary"),
        )
        for m in data["cloud"]
    )
    for m in models:
        if m.transport not in {"responses", "chat"}:
            raise ConfigError(f"model {m.name}: transport must be 'responses' or 'chat'")
    if not models:
        raise ConfigError("config/models.json lists no cloud models")
    return models


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings from the environment (and ``.env`` if present). Fails fast on gaps."""
    load_dotenv(env_file or REPO_ROOT / ".env", override=False)
    # Source checkout: <repo>/config. Installed package (e.g. Docker): SH_CONFIG_DIR or ./config.
    default_dir = REPO_ROOT / "config" if (REPO_ROOT / "config").is_dir() else Path.cwd() / "config"
    config_dir = Path(os.environ.get("SH_CONFIG_DIR") or default_dir)
    models_file = config_dir / "models.json"
    models_doc = json.loads(models_file.read_text(encoding="utf-8"))

    keys = frozenset(k.strip() for k in os.environ.get("SH_GATEWAY_KEYS", "").split(",") if k.strip())
    if not keys:
        raise ConfigError("SH_GATEWAY_KEYS is empty: the gateway refuses to start without client keys")
    admin_keys = frozenset(k.strip() for k in os.environ.get("SH_ADMIN_KEYS", "").split(",") if k.strip())
    if admin_keys & keys:
        raise ConfigError("SH_ADMIN_KEYS must differ from SH_GATEWAY_KEYS: runtimes must not hold an operator key")
    device_url = _device_model_url()

    return Settings(
        local=AzureEndpoint(
            base_url=_require("CORE42_ENDPOINT").rstrip("/"),
            api_key=_require("CORE42_API_KEY"),
            api_version=os.environ.get("CORE42_API_VERSION", "2024-10-21"),
        ),
        local_detect_deployment=models_doc["local"]["detect"],
        local_answer_deployment=models_doc["local"]["answer"],
        local_answer_provider=_answer_provider(models_doc["local"]),
        local_vision_deployment=models_doc["local"].get("vision", models_doc["local"]["detect"]),
        transcription_model=models_doc["local"].get("transcription", "small"),
        cloud=AzureEndpoint(
            base_url=_require("AZURE_FOUNDRY_ENDPOINT").rstrip("/"),
            api_key=_require("AZURE_FOUNDRY_API_KEY"),
            api_version=os.environ.get("AZURE_FOUNDRY_API_VERSION", "2024-10-21"),
        ),
        cloud_models=_load_cloud_models(models_file),
        gateway_keys=keys,
        ner_enabled=os.environ.get("SH_NER", "gliner").lower() != "off",
        ner_model=os.environ.get("SH_NER_MODEL", "urchade/gliner_multi_pii-v1"),
        ner_threshold=float(os.environ.get("SH_NER_THRESHOLD", "0.4")),
        guard_ner_threshold=float(os.environ.get("SH_GUARD_NER_THRESHOLD", "0.5")),
        policy_path=config_dir / "policy.json",
        dictionary_dir=config_dir / "dictionaries",
        allowlist_path=config_dir / "allowlist.json",
        db_path=Path(os.environ.get("SH_DB_PATH", REPO_ROOT / "var" / "secure_hermes.db")),
        release_id=startup_release_id(),  # SH_RELEASE_ID, verified against its signed manifest
        egress_first_token_s=float(os.environ.get("SH_EGRESS_FIRST_TOKEN_S", "20")),
        admin_keys=admin_keys,
        uploads_dir=Path(os.environ.get("SH_UPLOADS_DIR", REPO_ROOT / "var" / "uploads")),
        workspace_dir=Path(os.environ.get("SH_WORKSPACE_DIR", REPO_ROOT / "var" / "workspace")),
        offline=_offline(),
        device_model_url=device_url,
        device_model_name=os.environ.get("SH_DEVICE_MODEL_NAME", "").strip() or "qwen3.5-9b",
        device_timeout_s=float(os.environ.get("SH_DEVICE_TIMEOUT_S", "120")),
        local_lane=_local_lane(device_url),
        device_assess_timeout_s=float(os.environ.get("SH_DEVICE_ASSESS_TIMEOUT_S", "20")),
        device_parallel=max(1, int(os.environ.get("SH_DEVICE_PARALLEL", "3"))),
        device_vision=os.environ.get("SH_DEVICE_VISION", "").strip().lower() in {"1", "true", "yes"},
        policy_signers=_policy_signers(config_dir),
        policy_min_signers=_min_signers(),
        otel_endpoint=_otel_endpoint(),
        hermes_state_db=_optional_path("SH_HERMES_STATE_DB", REPO_ROOT / "var" / "hermes-api-home" / "state.db"),
        hermes_history_ttl_s=int(os.environ.get("SH_HERMES_HISTORY_TTL_S", str(30 * 86_400))),
        webui_db=_optional_path("SH_WEBUI_DB", REPO_ROOT / "var" / "webui" / "webui.db"),
        webui_chat_ttl_s=int(os.environ.get("SH_WEBUI_CHAT_TTL_S", str(30 * 86_400))),
        backup_every_s=max(0.0, float(os.environ.get("SH_BACKUP_EVERY_S", "86400"))),
        doc_isolation=os.environ.get("SH_DOC_ISOLATION", "on").strip().lower() not in {"0", "off", "false", "no"},
        doc_parse_timeout_s=float(os.environ.get("SH_DOC_PARSE_TIMEOUT_S", "120")),
        clamd_url=os.environ.get("SH_CLAMD_URL", "").strip() or None,
        doc_jobs_path=Path(os.environ["SH_DOC_JOBS_DB"]) if os.environ.get("SH_DOC_JOBS_DB") else None,
    )


def _policy_signers(config_dir: Path) -> Path | None:
    """``SH_POLICY_SIGNERS`` as a path (relative paths are read from the config directory)."""
    raw = os.environ.get("SH_POLICY_SIGNERS", "").strip()
    if not raw:
        return None
    path = Path(raw) if Path(raw).is_absolute() else config_dir / raw
    if not path.is_file():
        raise ConfigError("SH_POLICY_SIGNERS must name an allowed-signers file that exists")
    return path


def _otel_endpoint() -> str | None:
    """``SH_OTEL_ENDPOINT`` (or the standard ``OTEL_EXPORTER_OTLP_ENDPOINT``), or None: tracing off."""
    raw = os.environ.get("SH_OTEL_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or ""
    return raw.strip() or None


def _min_signers() -> int:
    """``SH_POLICY_MIN_SIGNERS``: at least 2, so one person can never approve a change alone."""
    try:
        value = int(os.environ.get("SH_POLICY_MIN_SIGNERS", "2"))
    except ValueError as exc:
        raise ConfigError("SH_POLICY_MIN_SIGNERS must be a whole number") from exc
    if value < 2:
        raise ConfigError("SH_POLICY_MIN_SIGNERS must be at least 2 (the two-person rule)")
    return value


def _answer_provider(local: dict) -> str:
    """``local.answer_provider`` from config/models.json: "core42" (the default) or "foundry"."""
    provider = str(local.get("answer_provider", "core42")).strip().lower()
    if provider not in {"core42", "foundry"}:
        raise ConfigError("models.json local.answer_provider must be core42 or foundry")
    return provider


def _local_lane(device_url: str | None) -> str:
    """``SH_LOCAL_LANE`` resolved: "device" or "core42" (the default, ADR-40). "auto" picks the device
    model when one is configured; asking for "device" without ``SH_DEVICE_MODEL_URL`` is a start-up
    error."""
    lane = os.environ.get("SH_LOCAL_LANE", "core42").strip().lower() or "core42"
    if lane not in {"auto", "device", "core42"}:
        raise ConfigError("SH_LOCAL_LANE must be auto, device or core42")
    if lane == "device" and not device_url:
        raise ConfigError("SH_LOCAL_LANE=device needs SH_DEVICE_MODEL_URL (the on-device model)")
    if lane == "auto":
        return "device" if device_url else "core42"
    return lane


def _optional_path(name: str, default: Path) -> Path | None:
    """A file path from the environment, ``default`` when unset, None when set to ``off``."""
    value = os.environ.get(name, "").strip()
    if value.lower() == "off":
        return None
    return Path(value) if value else default
