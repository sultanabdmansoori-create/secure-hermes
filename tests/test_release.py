"""Signed release manifests, tamper detection and the rollback dry run (secure_hermes.release, §J).

Each test builds a small git repository with the files a release pins, a models/ folder and a
Hugging Face cache, signs with a fresh Ed25519 key through ssh-keygen, and never restarts anything.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from secure_hermes.release import (
    ENV_READY,
    Layout,
    ReleaseError,
    check_files,
    check_models,
    create_release,
    deploy,
    hashes_at_commit,
    make_key,
    release_id_of,
    restart_plan,
    routes_from_config,
    sign,
    startup_release_id,
    verify_manifest,
    verify_release,
)

pytestmark = pytest.mark.skipif(
    shutil.which("ssh-keygen") is None or shutil.which("git") is None, reason="needs OpenSSH's ssh-keygen and git"
)

HERMES = "52a368fa722f91337786739181eb653f779d4b86"
SKILLS = "c82f95bc9d46711013adb11f692bcd915f559ce0"
REV = "1fcf13e85f4eef5394e1fcd406cf2ca9ea82351d"
MODELS = {
    "local": {"detect": "gpt-4o", "answer": "gpt-5.1", "transcription": "small"},
    "cloud": [{"name": "m1", "deployment": "dep-m1", "transport": "chat"}],
}
FILES = {
    "pyproject.toml": "[project]\nname = 'x'\n",
    "requirements.lock": "fastapi==1.0\n",
    "requirements-runtime.lock": "fastapi==1.0\n",
    "Makefile": 'webui-install:\n\tuv pip install "open-webui==0.13.5"\n',
    "scripts/install_hermes.sh": f"COMMIT={HERMES}  # pinned\n",
    "scripts/install_skills.sh": f"COMMIT={SKILLS}\n",
    "config/policy.json": json.dumps({"version": "2026.12.07", "kill_switch": False}),
    "config/models.json": json.dumps(MODELS),
    "deploy/hermes/config.yaml": "model:\n  default: secure-hermes\n",
    "secure_hermes/local_model.py": "_SYSTEM = 'classify the memo'\n",
    "results/eval-2026-11-10-final/summary.json": json.dumps({"items": 90}),
    "results/eval-2026-11-12-final/summary.json": json.dumps(
        {"items": 96, "audit_chain_valid": True, "by_language": {}}
    ),
    "results/eval-2026-11-12-heldout/summary.json": json.dumps({"items": 48}),
    "results/adversarial/20261112-195637.json": json.dumps({"passed": 30}),
    "results/adversarial/20261207-234402.json": json.dumps({"passed": 41, "failed": 0}),
    "README.md": "not pinned\n",
    ".gitignore": "var/\nmodels/\n",
}
SNAPSHOTS = {
    "urchade/gliner_multi_pii-v1": {
        "gliner_config.json": json.dumps({"model_name": "microsoft/mdeberta-v3-base"}),
        "pytorch_model.bin": "weights",
    },
    "microsoft/mdeberta-v3-base": {"spm.model": "tokenizer", "tokenizer_config.json": "{}"},
    "Systran/faster-whisper-small": {"model.bin": "whisper"},
}


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
    )


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture(scope="module")
def template(tmp_path_factory) -> Path:
    """The repository, models folder and cache, built once (git is slow to start on a busy machine)."""
    base = tmp_path_factory.mktemp("release")
    root = base / "repo"
    for rel, text in FILES.items():
        _write(root / rel, text)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "release candidate")
    _write(root / "models" / "Tiny-9B-Q4_K_M.gguf", "gguf weights")  # ignored by git, as in the repo
    for repo, files in SNAPSHOTS.items():
        folder = base / "hf" / f"models--{repo.replace('/', '--')}"
        _write(folder / "refs" / "main", REV)
        for name, text in files.items():
            _write(folder / "snapshots" / REV / name, text)
    return base


@pytest.fixture
def layout(template: Path, tmp_path: Path) -> Layout:
    shutil.copytree(template, tmp_path, dirs_exist_ok=True, symlinks=True)
    layout = Layout.from_env(tmp_path / "repo", {"HF_HUB_CACHE": str(tmp_path / "hf")})
    make_key(layout)
    return layout


def _release(layout: Layout) -> tuple[str, dict]:
    release_id = create_release(layout, routes_from_config(layout.root / "config", {}))
    doc = json.loads((layout.releases_dir / release_id / "manifest.json").read_text())
    return release_id, doc


def test_the_key_is_private_and_the_manifest_pins_what_changes_behaviour(layout):
    assert layout.key.stat().st_mode & 0o777 == 0o600
    release_id, doc = _release(layout)
    assert release_id == doc["release_id"] == release_id_of(doc) and len(release_id) == 12
    assert {"pyproject.toml", "requirements.lock", "requirements-runtime.lock", "config/policy.json"} <= set(
        doc["files"]
    )
    assert {"deploy/hermes/config.yaml", "scripts/install_skills.sh", "secure_hermes/local_model.py"} <= set(
        doc["files"]
    )
    assert "README.md" not in doc["files"] and doc["prompts"] == [
        "deploy/hermes/config.yaml",
        "secure_hermes/local_model.py",
    ]
    assert doc["hermes"]["commit"] == HERMES and doc["skills"]["anthropic_skills_commit"] == SKILLS
    assert doc["open_webui"]["version"] == "0.13.5" and doc["policy_version"] == "2026.12.07"
    assert doc["routes"]["cloud"][0]["deployment"] == "dep-m1" and doc["routes"]["local"]["detect"] == "gpt-4o"
    assert doc["models"]["models/Tiny-9B-Q4_K_M.gguf"]["quantization"] == "Q4_K_M"
    assert set(doc["hf_snapshots"]) == set(SNAPSHOTS)  # GLiNER, its tokenizer's encoder, Whisper
    assert doc["hf_snapshots"]["microsoft/mdeberta-v3-base"]["revision"] == REV
    assert [g["path"] for g in doc["gates"]["eval"]] == [
        "results/eval-2026-11-12-final/summary.json",
        "results/eval-2026-11-12-heldout/summary.json",
    ]
    assert doc["gates"]["eval"][0]["headline"] == {"items": 96, "audit_chain_valid": True}
    assert doc["gates"]["adversarial"][0]["headline"] == {"passed": 41, "failed": 0}
    assert verify_release(release_id, layout, models=True)["git"]["commit"] == doc["git"]["commit"]
    assert create_release(layout, routes_from_config(layout.root / "config", {})) == release_id  # content-addressed


def test_a_checkout_with_uncommitted_changes_is_refused(layout):
    _write(layout.root / "config" / "policy.json", json.dumps({"version": "local edit"}))
    with pytest.raises(ReleaseError, match="uncommitted"):
        _release(layout)


def test_an_edited_manifest_fails_its_signature_and_a_resigned_one_its_id(layout):
    release_id, doc = _release(layout)
    manifest = layout.releases_dir / release_id / "manifest.json"
    doc["policy_version"] = "2099.01.01"
    manifest.write_text(json.dumps(doc))
    with pytest.raises(ReleaseError, match="signature"):
        verify_manifest(layout, release_id)
    sign(layout, manifest)  # even signed by the operator, the content no longer hashes to the id
    with pytest.raises(ReleaseError, match="id does not match"):
        verify_manifest(layout, release_id)


def test_a_manifest_signed_by_another_key_fails(layout, tmp_path):
    release_id, _ = _release(layout)
    other = Layout.from_env(
        layout.root, {"SH_KEYS_DIR": str(tmp_path / "other-keys"), "HF_HUB_CACHE": str(layout.hf_cache)}
    )
    make_key(other)
    sign(other, layout.releases_dir / release_id / "manifest.json")
    with pytest.raises(ReleaseError, match="signature"):
        verify_manifest(layout, release_id)


def test_deploy_dry_run_checks_out_verifies_and_restarts_nothing(layout):
    release_id, doc = _release(layout)
    report = deploy(release_id, layout)
    tree = layout.releases_dir / release_id / "tree"
    assert report.tree == tree and (tree / "config" / "policy.json").is_file() and not report.applied
    assert report.checked == {"files": len(doc["files"]), "model_files": 1, "snapshot_files": 5}
    assert set(report.timings_ms) == {
        "verify_signature",
        "checkout",
        "verify_files",
        "verify_models",
        "verify_snapshots",
        "total",
    }
    commands = {s.what: s for s in report.plan}
    assert commands["start the stack from the release tree"].argv == ["scripts/up.sh"]
    assert commands["start the stack from the release tree"].env == {"SH_RELEASE_ID": release_id}
    assert commands["stop the running stack"].cwd == layout.root
    assert not (tree / ".env").is_symlink() and not (layout.releases_dir / "CURRENT").exists()  # nothing ran
    assert deploy(release_id, layout).checked["files"] == len(doc["files"])  # the tree is reused


def test_the_release_environment_is_installed_before_shared_folders_are_linked_in(layout):
    """With `var` linked in, the editable install walked every other release's tree through it and
    a second release never finished deploying (rollback drill, 11 December 2026)."""
    release_id, _ = _release(layout)
    tree = layout.releases_dir / release_id / "tree"
    what = [s.what for s in deploy(release_id, layout).plan]
    install, link_var = what.index("install the release's code"), what.index("link var into the release tree")
    assert what[0].startswith("take shared folders out") and install < link_var < what.index("stop the running stack")
    assert what[install + 1] == "mark the release's environment complete"
    # A deploy that failed half-way left the links and an unfinished environment: the links go
    # before the install and the environment is made again.
    (tree / ".venv").mkdir()
    (tree / "var").symlink_to(layout.root / "var")
    plan = restart_plan(layout, tree, release_id)
    assert plan[0].action is not None and "install the release's code" in [s.what for s in plan]
    plan[0].action()
    assert not (tree / "var").exists()
    # A finished environment is not installed again, and nothing is unlinked on the way.
    (tree / ".venv" / ENV_READY).write_text("ok")
    what = [s.what for s in restart_plan(layout, tree, release_id)]
    assert what[0] == "link .env into the release tree" and "install the release's code" not in what


def test_the_package_search_does_not_walk_folders_that_are_not_packages():
    """`pip install -e .` must not descend into var/ (deployed release trees link back to it)."""
    import tomllib

    root = Path(__file__).resolve().parent.parent
    find = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["setuptools"]["packages"]["find"]
    assert find == {"include": ["secure_hermes*"], "namespaces": False}
    for folder in (root / "secure_hermes").rglob("*.py"):
        assert (folder.parent / "__init__.py").is_file(), f"{folder.parent} would no longer be packaged"


def test_a_changed_policy_file_fails_verification(layout):
    release_id, doc = _release(layout)
    tree = deploy(release_id, layout).tree
    _write(tree / "config" / "policy.json", json.dumps({"version": "2026.12.07", "kill_switch": True}))
    with pytest.raises(ReleaseError, match=r"files differ from the release: config/policy\.json"):
        check_files(doc, tree)
    with pytest.raises(ReleaseError, match="local changes"):
        deploy(release_id, layout)
    with pytest.raises(ReleaseError, match=r"config/policy\.json"):
        startup_release_id(
            {"SH_RELEASE_ID": release_id},
            Layout.from_env(tree, {"SH_RELEASES_DIR": str(layout.releases_dir), "SH_KEYS_DIR": str(layout.keys_dir)}),
        )


def test_a_changed_model_file_fails_verification(layout):
    release_id, doc = _release(layout)
    _write(layout.models_dir / "Tiny-9B-Q4_K_M.gguf", "other weights")
    with pytest.raises(ReleaseError, match="model files differ"):
        check_models(doc, layout.models_dir)
    with pytest.raises(ReleaseError, match="model files differ"):
        verify_release(release_id, layout, models=True)


def test_the_gateway_records_only_a_verified_release_id(layout):
    assert startup_release_id({}) == "dev" and startup_release_id({"SH_RELEASE_ID": "dev"}) == "dev"
    release_id, _ = _release(layout)
    tree = deploy(release_id, layout).tree
    env = {
        "SH_RELEASE_ID": release_id,
        "SH_RELEASES_DIR": str(layout.releases_dir),
        "SH_KEYS_DIR": str(layout.keys_dir),
    }
    assert startup_release_id(env, Layout.from_env(tree, env)) == release_id
    with pytest.raises(ReleaseError, match="not found"):
        startup_release_id({**env, "SH_RELEASE_ID": "0123456789ab"}, Layout.from_env(tree, env))
    with pytest.raises(ReleaseError, match="not a release id"):
        startup_release_id({**env, "SH_RELEASE_ID": "../../etc"}, Layout.from_env(tree, env))


def test_hashes_at_commit_reads_git_objects(layout):
    commit = subprocess.run(
        ["git", "-C", str(layout.root), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    found = hashes_at_commit(layout.root, commit, ["no/such/file", "pyproject.toml", "config/models.json"])
    assert found["no/such/file"] is None
    assert found["pyproject.toml"] == hashlib.sha256(FILES["pyproject.toml"].encode()).hexdigest()


def test_the_runtime_lock_hashes_every_file_the_image_may_install():
    """The gateway image installs requirements-runtime.lock with --require-hashes: every pin carries
    the SHA-256 of its files, PyTorch is its CPU build, and the PyTorch index is named in the lock."""
    import re

    from secure_hermes.config import REPO_ROOT

    lock = (REPO_ROOT / "requirements-runtime.lock").read_text(encoding="utf-8")
    entries = re.split(r"\n(?=[A-Za-z0-9])", lock)
    pins = [e for e in entries if re.match(r"[A-Za-z0-9_.\-]+==", e)]
    assert len(pins) > 50
    unhashed = [e.split()[0] for e in pins if "--hash=sha256:" not in e]
    assert not unhashed, f"pins without a hash: {unhashed}"
    assert re.search(r"^torch==[0-9.]+\+cpu \\$", lock, re.M), "the image installs PyTorch's CPU build"
    assert "\n--extra-index-url https://download.pytorch.org/whl/cpu\n" in lock
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"pip install [^\n]*--require-hashes -r requirements-runtime\.lock", dockerfile)
