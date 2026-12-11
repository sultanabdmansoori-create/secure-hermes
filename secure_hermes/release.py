"""Signed release manifests and rollback (architecture §J; the release entity of §H).

A release pins what changes behaviour: the git commit, the SHA-256 of pyproject and every lock file,
the policy, dictionaries, Hermes's config and skills, the gateway's code (the modules that carry
prompts are named), the model files under ``models/`` and the Hugging Face snapshots the gateway
loads (GLiNER, its tokenizer, Whisper), the pinned Hermes commit and Open WebUI version, the
provider model ids and deployment names (names only: never keys or endpoints) and a summary of the
latest gate results under ``results/``. The release id is the first 12 hex digits of the SHA-256 of
the canonical manifest, so the same inputs give the same id. The manifest is signed with an Ed25519
operator key through ``ssh-keygen -Y sign`` (namespace ``secure-hermes-release``) and verified with
``ssh-keygen -Y verify`` against an allowed-signers file.

``scripts/release.py`` is the command line (``make release-key``, ``release``, ``verify-release``,
``deploy``). :func:`deploy` is the rollback of §J: it verifies the signature, checks the manifest's
commit out into its own git worktree, checks every hashed file there, then restarts the stack from
that tree (a dry run unless asked). The gateway calls :func:`startup_release_id` when it loads its
settings, so the ``release_id`` it records on every request is one whose signature and files it
has verified; ``SH_RELEASE_ID`` unset (or ``dev``) keeps the development id.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
NAMESPACE = "secure-hermes-release"  # ssh-keygen -Y namespace, and the signer's principal
MANIFEST = "manifest.json"
SIGNATURE = "manifest.json.sig"
ID_LENGTH = 12
SCHEMA = 1
_UNHASHED = ("release_id", "created_at")  # outside the id: the id cannot hash itself

# Tracked files pinned by hash: everything under these folders, these files, and the *.lock files.
PINNED_DIRS = ("secure_hermes/", "config/", "deploy/")
PINNED_FILES = (
    "pyproject.toml",
    "Makefile",
    "Dockerfile",
    "docker-compose.yml",
    "scripts/install_hermes.sh",
    "scripts/install_skills.sh",
    "scripts/up.sh",
    "scripts/down.sh",
    "scripts/device_model.sh",
    "scripts/webui_setup.py",
)
# The files whose text reaches a model as instructions; named in the manifest for review.
PROMPT_FILES = (
    "secure_hermes/local_model.py",
    "secure_hermes/device_model.py",
    "secure_hermes/egress.py",
    "secure_hermes/gateway.py",
    "secure_hermes/attachments/vision.py",
    "secure_hermes/portal/app.py",
    "secure_hermes/webui/pipe_secure_hermes.py",
    "deploy/hermes/config.yaml",
)
# Result families under results/: dated folders with a summary.json, and folders of timestamped runs.
_DATED = re.compile(r"^(?P<family>[a-z]+(?:-[a-z]+)*?)-(?P<date>\d{4}-\d{2}-\d{2})(?:-[\w-]+)?(?:\.(?:log|txt))?$")
_RUN_FOLDERS = ("adversarial", "e2e-artifacts", "scenarios", "stress")
_QUANT = re.compile(r"[-_.](I?Q\d+(?:_[A-Z0-9]+)*|BF16|F16|F32)\.gguf$", re.I)
_COMMIT = re.compile(r"^COMMIT=([0-9a-f]{40})", re.M)
_WEBUI_PIN = re.compile(r"open-webui==([\w.]+)")
_BLOB = re.compile(rb"^[0-9a-f]{40,64} blob (\d+)$")


class ReleaseError(RuntimeError):
    """A release cannot be made, verified or deployed; the message names the check that failed."""


@dataclass(frozen=True)
class Layout:
    """Where a release's inputs and outputs live. :meth:`from_env` gives the defaults."""

    root: Path
    models_dir: Path
    hf_cache: Path
    keys_dir: Path
    releases_dir: Path
    signers: Path

    @classmethod
    def from_env(cls, root: Path = REPO_ROOT, env: Mapping[str, str] = os.environ) -> Layout:
        """The layout of the checkout at ``root``, with ``SH_MODELS_DIR``, ``SH_KEYS_DIR``,
        ``SH_RELEASES_DIR``, ``SH_RELEASE_SIGNERS`` and the Hugging Face cache variables applied."""
        keys = Path(env.get("SH_KEYS_DIR") or root / "var" / "keys")
        return cls(
            root=root,
            models_dir=Path(env.get("SH_MODELS_DIR") or root / "models"),
            hf_cache=hf_cache_dir(env),
            keys_dir=keys,
            releases_dir=Path(env.get("SH_RELEASES_DIR") or root / "var" / "releases"),
            signers=Path(env.get("SH_RELEASE_SIGNERS") or keys / "release_signers"),
        )

    @property
    def key(self) -> Path:
        """The operator's private signing key."""
        return self.keys_dir / "release_ed25519"


def hf_cache_dir(env: Mapping[str, str] = os.environ) -> Path:
    """The Hugging Face hub cache, resolved as ``huggingface_hub`` does."""
    if env.get("HF_HUB_CACHE"):
        return Path(env["HF_HUB_CACHE"])
    if env.get("HF_HOME"):
        return Path(env["HF_HOME"]) / "hub"
    return Path(env.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "huggingface" / "hub"


def sha256_file(path: Path) -> str:
    """SHA-256 of a file's bytes, read in chunks (model files are several GB)."""
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def canonical(doc: Mapping) -> bytes:
    """The bytes the release id hashes: the manifest without its id and creation time, keys sorted."""
    body = {k: v for k, v in doc.items() if k not in _UNHASHED}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def release_id_of(doc: Mapping) -> str:
    """The release id: the first 12 hex digits of the SHA-256 of the canonical manifest."""
    return hashlib.sha256(canonical(doc)).hexdigest()[:ID_LENGTH]


def _run(args: list[str], *, cwd: Path | None = None, data: bytes | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(args, cwd=cwd, input=data, capture_output=True, check=False)
    except FileNotFoundError as exc:
        raise ReleaseError(f"{args[0]} is required (not found on PATH)") from exc


def _git(root: Path, *args: str) -> str:
    r = _run(["git", "-C", str(root), *args])
    if r.returncode != 0:
        raise ReleaseError(f"git {' '.join(args)} failed: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout.decode()


# ------------------------------------------------------------------------------------------- key


def make_key(layout: Layout) -> Path:
    """Create the operator's Ed25519 signing key (mode 0600) and its allowed-signers line; an
    existing key is kept. Returns the private key's path."""
    if layout.key.exists():
        return layout.key
    layout.keys_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    r = _run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", NAMESPACE, "-f", str(layout.key)])
    if r.returncode != 0:
        raise ReleaseError(f"ssh-keygen could not make the key: {r.stderr.decode(errors='replace').strip()}")
    os.chmod(layout.key, 0o600)
    kind, blob = layout.key.with_suffix(".pub").read_text().split()[:2]
    layout.signers.parent.mkdir(parents=True, exist_ok=True)
    layout.signers.write_text(f'{NAMESPACE} namespaces="{NAMESPACE}" {kind} {blob}\n')
    return layout.key


def sign(layout: Layout, path: Path) -> Path:
    """Sign ``path`` with the operator key (``ssh-keygen -Y sign``); returns the ``.sig`` file."""
    if not layout.key.is_file():
        raise ReleaseError("no release key: run `make release-key` first")
    sig = path.with_name(path.name + ".sig")
    sig.unlink(missing_ok=True)
    r = _run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(layout.key), "-n", NAMESPACE, str(path)])
    if r.returncode != 0:
        raise ReleaseError(f"signing failed: {r.stderr.decode(errors='replace').strip()}")
    return sig


def verify_signature(layout: Layout, data: bytes, sig: Path) -> None:
    """Check ``data`` against ``sig`` with the allowed signers (``ssh-keygen -Y verify``)."""
    if not sig.is_file():
        raise ReleaseError(f"no signature {sig.name}")
    if not layout.signers.is_file():
        raise ReleaseError("no allowed-signers file: run `make release-key` or set SH_RELEASE_SIGNERS")
    args = ["ssh-keygen", "-Y", "verify", "-f", str(layout.signers), "-I", NAMESPACE, "-n", NAMESPACE]
    r = _run([*args, "-s", str(sig)], data=data)
    if r.returncode != 0:
        raise ReleaseError("the manifest's signature does not verify")


# -------------------------------------------------------------------------------------- manifest


def pinned_paths(tracked: list[str]) -> list[str]:
    """The tracked files a release hashes: code, config, deploy files, pinned scripts, lock files."""
    keep = set(PINNED_FILES)
    return sorted(
        p for p in tracked if p in keep or p.startswith(PINNED_DIRS) or ("/" not in p and p.endswith(".lock"))
    )


def _pin(root: Path, rel: str, pattern: re.Pattern, what: str) -> str:
    match = pattern.search((root / rel).read_text(encoding="utf-8"))
    if not match:
        raise ReleaseError(f"could not find {what} in {rel}")
    return match.group(1)


def routes_from_config(config_dir: Path, env: Mapping[str, str] = os.environ) -> dict:
    """Model ids and deployment names from ``config/models.json`` and the environment, as
    ``config.load_settings`` reads them; names only, never keys or endpoints."""
    doc = json.loads((config_dir / "models.json").read_text(encoding="utf-8"))
    return {
        "local": dict(sorted(doc["local"].items())),
        "cloud": [{k: m.get(k) for k in ("name", "deployment", "transport", "reasoning_effort")} for m in doc["cloud"]],
        "device_model": env.get("SH_DEVICE_MODEL_NAME", "").strip() or "qwen3.5-9b",
        "ner_model": env.get("SH_NER_MODEL", "urchade/gliner_multi_pii-v1"),
        "ner_enabled": env.get("SH_NER", "gliner").lower() != "off",
    }


def routes_from_settings(settings) -> dict:
    """The same names as :func:`routes_from_config`, from a loaded ``config.Settings``."""
    return {
        "local": {
            "answer": settings.local_answer_deployment,
            "detect": settings.local_detect_deployment,
            "transcription": settings.transcription_model,
            "vision": settings.local_vision_deployment,
        },
        "cloud": [
            {
                "name": m.name,
                "deployment": m.deployment,
                "transport": m.transport,
                "reasoning_effort": m.reasoning_effort,
            }
            for m in settings.cloud_models
        ],
        "device_model": settings.device_model_name,
        "ner_model": settings.ner_model,
        "ner_enabled": settings.ner_enabled,
    }


def model_files(models_dir: Path) -> dict[str, dict]:
    """SHA-256, size and (for GGUF) quantization of every file under ``models/``."""
    out: dict[str, dict] = {}
    if not models_dir.is_dir():
        return out
    for p in sorted(models_dir.rglob("*")):
        if p.is_file() and not p.name.startswith("."):
            entry: dict = {"sha256": sha256_file(p), "bytes": p.stat().st_size}
            if quant := _QUANT.search(p.name):
                entry["quantization"] = quant.group(1).upper()
            out["models/" + p.relative_to(models_dir).as_posix()] = entry
    return out


def snapshot(cache: Path, repo: str) -> tuple[str, Path] | None:
    """The cached snapshot that loading ``repo`` offline resolves to: (revision, folder), or None."""
    repo_dir = cache / ("models--" + repo.replace("/", "--"))
    ref = repo_dir / "refs" / "main"
    if not ref.is_file():
        return None
    revision = ref.read_text().strip()
    folder = repo_dir / "snapshots" / revision
    return (revision, folder) if folder.is_dir() else None


def snapshot_repos(routes: Mapping, cache: Path) -> list[str]:
    """The Hugging Face repos the gateway loads: GLiNER, the encoder whose tokenizer it uses, Whisper."""
    repos = []
    if routes.get("ner_enabled") and routes.get("ner_model"):
        repos.append(routes["ner_model"])
        found = snapshot(cache, routes["ner_model"])
        config = found[1] / "gliner_config.json" if found else None
        if config and config.is_file():
            backbone = json.loads(config.read_text(encoding="utf-8")).get("model_name")
            if backbone:
                repos.append(backbone)
    whisper = routes.get("local", {}).get("transcription")
    if whisper:
        repos.append(whisper if "/" in whisper else f"Systran/faster-whisper-{whisper}")
    return repos


def snapshots(routes: Mapping, cache: Path, allow_missing: bool = False) -> dict[str, dict | None]:
    """Revision and per-file SHA-256 of each snapshot in :func:`snapshot_repos`."""
    out: dict[str, dict | None] = {}
    for repo in snapshot_repos(routes, cache):
        found = snapshot(cache, repo)
        if found is None:
            if not allow_missing:
                raise ReleaseError(f"{repo} is not in the Hugging Face cache (make models), or pass --allow-missing")
            out[repo] = None
            continue
        revision, folder = found
        files = {p.relative_to(folder).as_posix(): sha256_file(p) for p in sorted(folder.rglob("*")) if p.is_file()}
        out[repo] = {"revision": revision, "files": files}
    return out


def _headline(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict):
        return {}
    return {k: v for k, v in doc.items() if isinstance(v, bool | int | float)}


def _gate_entry(root: Path, path: Path) -> dict:
    entry: dict[str, object] = {"path": path.relative_to(root).as_posix(), "sha256": sha256_file(path)}
    if path.suffix == ".json":
        entry["headline"] = _headline(path)
    return entry


def gate_summary(root: Path) -> dict[str, list[dict]]:
    """The latest gate results under ``results/``: for each family, the newest dated run(s) or the
    newest timestamped run, each with its SHA-256 and the top-level numbers of its summary."""
    results = root / "results"
    if not results.is_dir():
        return {}
    newest: dict[str, tuple[str, list[Path]]] = {}
    for p in sorted(results.iterdir()):
        m = _DATED.match(p.name)
        target = p / "summary.json" if p.is_dir() else p
        if not m or not target.is_file():
            continue
        date, runs = newest.get(m["family"], ("", []))
        if m["date"] > date:
            newest[m["family"]] = (m["date"], [target])
        elif m["date"] == date:
            runs.append(target)
    out = {family: [_gate_entry(root, t) for t in runs] for family, (_, runs) in sorted(newest.items())}
    for folder in _RUN_FOLDERS:
        runs = sorted((results / folder).glob("*.json")) if (results / folder).is_dir() else []
        if runs:
            out[folder] = [_gate_entry(root, runs[-1])]
    return out


def build_manifest(layout: Layout, routes: Mapping, *, allow_missing: bool = False) -> dict:
    """Everything a release pins, read from a clean checkout at ``layout.root`` (no id, no signature)."""
    root = layout.root
    dirty = _git(root, "status", "--porcelain", "--untracked-files=no").strip()
    if dirty:
        raise ReleaseError("the working tree has uncommitted changes; commit or stash them first")
    files = {p: sha256_file(root / p) for p in pinned_paths(_git(root, "ls-files", "-z").split("\0")) if p}
    policy = json.loads((root / "config" / "policy.json").read_text(encoding="utf-8"))
    return {
        "schema": SCHEMA,
        "git": {
            "commit": _git(root, "rev-parse", "HEAD").strip(),
            "tree": _git(root, "rev-parse", "HEAD^{tree}").strip(),
        },
        "files": files,
        "prompts": sorted(p for p in PROMPT_FILES if p in files),
        "policy_version": policy.get("version"),
        "hermes": {"commit": _pin(root, "scripts/install_hermes.sh", _COMMIT, "the pinned Hermes commit")},
        "skills": {"anthropic_skills_commit": _pin(root, "scripts/install_skills.sh", _COMMIT, "the skills pin")},
        "open_webui": {"version": _pin(root, "Makefile", _WEBUI_PIN, "the Open WebUI version")},
        "routes": dict(routes),
        "models": model_files(layout.models_dir),
        "hf_snapshots": snapshots(routes, layout.hf_cache, allow_missing),
        "images": "none: the stack runs from the checkout; Dockerfile and docker-compose.yml are pinned in files",
        "gates": gate_summary(root),
    }


def create_release(layout: Layout, routes: Mapping, *, allow_missing: bool = False) -> str:
    """Build, write and sign ``var/releases/<id>/manifest.json``; returns the release id. A release
    with the same content already signed is kept as it is."""
    doc = build_manifest(layout, routes, allow_missing=allow_missing)
    release_id = release_id_of(doc)
    folder = layout.releases_dir / release_id
    if (folder / SIGNATURE).is_file():
        verify_manifest(layout, release_id)
        return release_id
    folder.mkdir(parents=True, exist_ok=True)
    full = {"release_id": release_id, "created_at": datetime.now(UTC).isoformat(timespec="seconds"), **doc}
    (folder / MANIFEST).write_text(json.dumps(full, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    sign(layout, folder / MANIFEST)
    verify_manifest(layout, release_id)
    return release_id


# ---------------------------------------------------------------------------------- verification


def verify_manifest(layout: Layout, release_id: str) -> dict:
    """Check a release's signature and that its id is the hash of its manifest; returns the manifest."""
    if not re.fullmatch(rf"[0-9a-f]{{{ID_LENGTH}}}", release_id):
        raise ReleaseError(f"not a release id: {release_id!r}")
    folder = layout.releases_dir / release_id
    if not (folder / MANIFEST).is_file():
        raise ReleaseError(f"release {release_id} not found under {layout.releases_dir.name}/")
    data = (folder / MANIFEST).read_bytes()
    verify_signature(layout, data, folder / SIGNATURE)
    doc = json.loads(data)
    if doc.get("release_id") != release_id or release_id_of(doc) != release_id:
        raise ReleaseError(f"release {release_id}: the id does not match the manifest's hash")
    return doc


def _report(kind: str, bad: list[str]) -> None:
    if bad:
        more = f" and {len(bad) - 5} more" if len(bad) > 5 else ""
        raise ReleaseError(f"{kind} differ from the release: {', '.join(bad[:5])}{more}")


def check_files(doc: Mapping, tree: Path) -> int:
    """Every hashed file of the release, at ``tree``, has the recorded SHA-256; returns the count."""
    bad = [p for p, digest in doc["files"].items() if not (tree / p).is_file() or sha256_file(tree / p) != digest]
    _report("files", bad)
    return len(doc["files"])


def hashes_at_commit(root: Path, commit: str, paths: list[str]) -> dict[str, str | None]:
    """SHA-256 of each path as committed in ``commit`` (None when absent), read from git's objects."""
    data = "".join(f"{commit}:{p}\n" for p in paths).encode()
    r = _run(["git", "-C", str(root), "cat-file", "--batch"], data=data)
    if r.returncode != 0:
        raise ReleaseError(f"git cat-file failed: {r.stderr.decode(errors='replace').strip()}")
    out, pos = r.stdout, 0
    result: dict[str, str | None] = {}
    for p in paths:
        nl = out.index(b"\n", pos)
        m = _BLOB.match(out[pos:nl])
        pos = nl + 1
        if not m:
            result[p] = None
            continue
        size = int(m.group(1))
        result[p] = hashlib.sha256(out[pos : pos + size]).hexdigest()
        pos += size + 1
    return result


def check_files_at_commit(doc: Mapping, root: Path) -> int:
    """Like :func:`check_files`, against the release's commit in git rather than a checkout."""
    found = hashes_at_commit(root, doc["git"]["commit"], list(doc["files"]))
    _report("files", [p for p, digest in doc["files"].items() if found.get(p) != digest])
    return len(doc["files"])


def check_models(doc: Mapping, models_dir: Path) -> int:
    """The model files under ``models/`` have the recorded SHA-256 and size; returns the count."""
    bad = []
    for rel, entry in doc["models"].items():
        p = models_dir / rel.removeprefix("models/")
        if not p.is_file() or p.stat().st_size != entry["bytes"] or sha256_file(p) != entry["sha256"]:
            bad.append(rel)
    _report("model files", bad)
    return len(doc["models"])


def check_snapshots(doc: Mapping, cache: Path) -> int:
    """The cached Hugging Face snapshots are at the recorded revision with the recorded files."""
    bad = []
    for repo, pinned in doc["hf_snapshots"].items():
        if pinned is None:
            continue
        found = snapshot(cache, repo)
        if found is None or found[0] != pinned["revision"]:
            bad.append(repo)
            continue
        for name, digest in pinned["files"].items():
            p = found[1] / name
            if not p.is_file() or sha256_file(p) != digest:
                bad.append(f"{repo}/{name}")
    _report("model snapshots", bad)
    return sum(len(p["files"]) for p in doc["hf_snapshots"].values() if p)


def verify_release(
    release_id: str, layout: Layout | None = None, *, root: Path | None = None, models: bool = False
) -> dict:
    """Verify a release and return its manifest: the signature, the id, every hashed file (under
    ``root`` when given, else in git at the release's commit) and, with ``models``, the model files
    and snapshots. Raises ReleaseError naming the first check that fails."""
    layout = layout or Layout.from_env()
    doc = verify_manifest(layout, release_id)
    if root is not None:
        check_files(doc, root)
    else:
        check_files_at_commit(doc, layout.root)
    if models:
        check_models(doc, layout.models_dir)
        check_snapshots(doc, layout.hf_cache)
    return doc


def startup_release_id(env: Mapping[str, str] = os.environ, layout: Layout | None = None) -> str:
    """The release id the gateway records on each request. ``SH_RELEASE_ID`` unset or ``dev``: "dev".
    Otherwise the release must verify (signature, id, and the files this process runs from), or the
    gateway does not start."""
    release_id = env.get("SH_RELEASE_ID", "").strip() or "dev"
    if release_id == "dev":
        return release_id
    layout = layout or Layout.from_env(env=env)
    verify_release(release_id, layout, root=layout.root)
    return release_id


# ---------------------------------------------------------------------------------------- deploy


@dataclass
class Step:
    """One restart step: a description and the command it runs (None: done in Python)."""

    what: str
    argv: list[str] | None = None
    cwd: Path | None = None
    env: dict[str, str] = field(default_factory=dict)
    action: Callable[[], None] | None = None


@dataclass
class DeployReport:
    """What :func:`deploy` checked, how long each step took and the restart it ran or would run."""

    release_id: str
    tree: Path
    applied: bool
    timings_ms: dict[str, float] = field(default_factory=dict)
    checked: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    plan: list[Step] = field(default_factory=list)


def checkout(root: Path, tree: Path, commit: str) -> bool:
    """A git worktree of ``commit`` at ``tree`` (detached). Reuses one already there at that commit
    with no changes; returns True if it was created."""
    if tree.exists():
        if _git(tree, "rev-parse", "HEAD").strip() != commit:
            raise ReleaseError(f"{tree.name}: an existing worktree is not at the release's commit")
        if _git(tree, "status", "--porcelain", "--untracked-files=no").strip():
            raise ReleaseError(f"{tree.name}: the release's worktree has local changes")
        return False
    tree.parent.mkdir(parents=True, exist_ok=True)
    _git(root, "worktree", "add", "--detach", str(tree), commit)
    return True


def installed_versions(doc: Mapping, layout: Layout, env: Mapping[str, str] = os.environ) -> list[str]:
    """Warnings when the installed Hermes or Open WebUI differ from the release's pins."""
    warnings = []
    hermes = Path(env.get("HERMES_SRC") or Path.home() / ".hermes" / "hermes-agent")
    if (hermes / ".git").exists():
        head = _run(["git", "-C", str(hermes), "rev-parse", "HEAD"]).stdout.decode().strip()
        if head != doc["hermes"]["commit"]:
            warnings.append(f"installed Hermes is at {head[:10]}, the release pins {doc['hermes']['commit'][:10]}")
    pinned = doc["open_webui"]["version"]
    dists = list((layout.root / ".venv-webui").glob("lib/python*/site-packages/open_webui-*.dist-info"))
    if dists and not any(d.name == f"open_webui-{pinned}.dist-info" for d in dists):
        warnings.append(f"installed Open WebUI is {dists[0].name}, the release pins {pinned}")
    return warnings


def _link(target: Path, link: Path) -> Callable[[], None]:
    def make() -> None:
        if link.is_symlink() or not link.exists():
            link.unlink(missing_ok=True)
            link.symlink_to(target)

    return make


# Written into the release's environment when its installation has finished.
ENV_READY = ".sh-release-ready"


def _unlink(links: list[Path]) -> Callable[[], None]:
    def remove() -> None:
        for link in links:
            if link.is_symlink():
                link.unlink()

    return remove


def _mark_ready(venv: Path) -> Callable[[], None]:
    def mark() -> None:
        (venv / ENV_READY).write_text("the release's locked dependencies and code are installed\n")

    return mark


def restart_plan(layout: Layout, tree: Path, release_id: str) -> list[Step]:
    """How the stack moves to the release's tree: the release's own environment from its lock
    file, shared state linked in, the running stack stopped, the stack started from the tree with
    ``SH_RELEASE_ID``, and the gateway's build info checked.

    The environment is built **before** ``var`` and ``models`` are linked in. The editable install
    looks for packages by walking the tree and follows links; ``var`` holds every release's tree,
    and each deployed tree links back to ``var``, so with a second release on the host that walk
    never ended and the deploy hung (found by the rollback drill of 11 December 2026). A marker
    file says the environment is complete; one that a failed deploy left half-made is finished."""
    venv = tree / ".venv"
    uv_env = {"VIRTUAL_ENV": str(venv)}
    shared = [
        (".env", layout.root / ".env"),
        ("var", layout.root / "var"),
        ("models", layout.models_dir),
    ]
    if (layout.root / ".venv-webui").exists():
        shared.append((".venv-webui", layout.root / ".venv-webui"))
    steps: list[Step] = []
    if not (venv / ENV_READY).is_file():
        index = ["--extra-index-url", "https://download.pytorch.org/whl/cpu", "--index-strategy", "unsafe-best-match"]
        steps += [
            Step(
                "take shared folders out of the release tree while it is installed",
                action=_unlink([tree / name for name, _ in shared]),
            ),
            Step(
                "create the release's environment",
                ["uv", "venv", "--allow-existing", "--python", "3.12", str(venv)],
                tree,
            ),
            Step(
                "install the release's locked dependencies",
                ["uv", "pip", "install", "-r", "requirements.lock", *index],
                tree,
                uv_env,
            ),
            Step("install the release's code", ["uv", "pip", "install", "-e", ".", "--no-deps"], tree, uv_env),
            Step("mark the release's environment complete", action=_mark_ready(venv)),
        ]
    steps += [Step(f"link {name} into the release tree", action=_link(target, tree / name)) for name, target in shared]
    steps += [
        Step("stop the running stack", ["scripts/down.sh"], layout.root),
        Step("start the stack from the release tree", ["scripts/up.sh"], tree, {"SH_RELEASE_ID": release_id}),
        Step("check the gateway reports the release", action=lambda: _check_running(release_id)),
        Step("record the deployed release", action=lambda: _record_current(layout, release_id)),
    ]
    return steps


def _check_running(release_id: str, url: str = "http://127.0.0.1:8787/metrics") -> None:
    with urllib.request.urlopen(url, timeout=10) as r:  # the loopback gateway's content-free metrics
        text = r.read().decode()
    if f'release="{release_id}"' not in text:
        raise ReleaseError(f"the gateway does not report release {release_id} (a gateway down.sh left running?)")


def _record_current(layout: Layout, release_id: str) -> None:
    current = layout.releases_dir / "CURRENT"
    if current.is_file() and current.read_text().strip() != release_id:
        (layout.releases_dir / "PREVIOUS").write_text(current.read_text())
    current.write_text(release_id + "\n")


def run_step(step: Step) -> None:
    """Run one restart step; a failing command raises ReleaseError."""
    if step.action is not None:
        step.action()
        return
    assert step.argv is not None  # a step has an action or a command
    r = subprocess.run(step.argv, cwd=step.cwd, env={**os.environ, **step.env}, check=False)
    if r.returncode != 0:
        raise ReleaseError(f"{step.what} failed (exit {r.returncode})")


def deploy(release_id: str, layout: Layout | None = None, *, apply: bool = False) -> DeployReport:
    """Roll back (or forward) to a signed release (§J). Verifies the signature and id, checks the
    release's commit out into ``var/releases/<id>/tree``, verifies every hashed file there, the
    model files and the snapshots, then restarts the stack from that tree, or with ``apply=False``
    (the default) only returns the restart plan. Each step is timed."""
    layout = layout or Layout.from_env()
    tree = layout.releases_dir / release_id / "tree"
    report = DeployReport(release_id, tree, apply)
    t, start = time.perf_counter(), time.perf_counter()

    def lap(name: str) -> None:
        nonlocal t
        now = time.perf_counter()
        report.timings_ms[name] = round((now - t) * 1000, 1)
        t = now

    doc = verify_manifest(layout, release_id)
    lap("verify_signature")
    checkout(layout.root, tree, doc["git"]["commit"])
    lap("checkout")
    report.checked["files"] = check_files(doc, tree)
    lap("verify_files")
    report.checked["model_files"] = check_models(doc, layout.models_dir)
    lap("verify_models")
    report.checked["snapshot_files"] = check_snapshots(doc, layout.hf_cache)
    lap("verify_snapshots")
    report.warnings = installed_versions(doc, layout)
    report.plan = restart_plan(layout, tree, release_id)
    if apply:
        if shutil.which("uv") is None and any(s.argv and s.argv[0] == "uv" for s in report.plan):
            raise ReleaseError("uv is required to build the release's environment")
        for step in report.plan:
            run_step(step)
        lap("restart")
    report.timings_ms["total"] = round((time.perf_counter() - start) * 1000, 1)
    return report


def list_releases(layout: Layout) -> list[dict]:
    """The signed releases under ``var/releases``, newest first, with the current one marked."""
    current_file = layout.releases_dir / "CURRENT"
    current = current_file.read_text().strip() if current_file.is_file() else None
    out = []
    for manifest in layout.releases_dir.glob(f"*/{MANIFEST}"):
        doc = json.loads(manifest.read_text(encoding="utf-8"))
        out.append(
            {
                "release_id": doc.get("release_id"),
                "created_at": doc.get("created_at"),
                "commit": doc.get("git", {}).get("commit", "")[:10],
                "policy_version": doc.get("policy_version"),
                "current": doc.get("release_id") == current,
            }
        )
    return sorted(out, key=lambda r: r["created_at"] or "", reverse=True)
