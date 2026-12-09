#!/usr/bin/env python3
"""Check what the gateway image downloaded at build time: model files and packages.

Models. The Dockerfile downloads GLiNER (and its tokenizer's base model) and faster-whisper ``small`` into the
image's Hugging Face cache. For every file in each cached snapshot this hashes the content inside
the image (with no network) and compares it with the hash Hugging Face publishes for that file at
that exact revision (``/api/models/<repo>/tree/<revision>``): the SHA-256 for LFS files, the git
blob SHA-1 for small files. The cache's blob names are not used: Xet-stored files are named by
their Xet hash, not their SHA-256.

Packages. Inside the image: every installed Python distribution's version against
requirements-runtime.lock, every installed file against the hash in the distribution's own RECORD,
``pip check``, and ``dpkg --verify`` for the Debian packages (apt itself checked each .deb against
the signed archive index when it installed them). The lock pins versions, not hashes, so this shows
the image holds what the lock names, intact, not that each wheel is the one PyPI served to others.

Writes public metadata only (repositories, revisions, names, versions, sizes, hashes) to
``--out``/models.json and packages.json.

    python scripts/verify_gateway_image.py [--image secure-hermes/gateway:1.0.0] [--out results/gateway-image-<date>]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Runs inside the image (python -I -c): each snapshot file's size, SHA-256 and git blob SHA-1, streamed.
IN_IMAGE = r"""
import hashlib, json, os, sys
hub = os.path.join(os.environ.get("HF_HOME", "/opt/hf"), "hub")
out = []
for repo_dir in sorted(os.listdir(hub)):
    if not repo_dir.startswith("models--"):
        continue
    repo = repo_dir[len("models--"):].replace("--", "/")
    snaps = os.path.join(hub, repo_dir, "snapshots")
    for rev in sorted(os.listdir(snaps)):
        for base, _, files in os.walk(os.path.join(snaps, rev)):
            for name in files:
                path = os.path.join(base, name)
                size = os.path.getsize(path)
                sha256, sha1 = hashlib.sha256(), hashlib.sha1(b"blob %d\0" % size)
                with open(path, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        sha256.update(chunk)
                        sha1.update(chunk)
                out.append({"repo": repo, "revision": rev, "path": os.path.relpath(path, os.path.join(snaps, rev)),
                            "size": size, "sha256": sha256.hexdigest(), "git_sha1": sha1.hexdigest()})
json.dump(out, sys.stdout)
"""


# Runs inside the image: each installed distribution's version and its files checked against RECORD.
PACKAGES_IN_IMAGE = r"""
import base64, hashlib, importlib.metadata as md, json, sys
out = []
for d in md.distributions():
    checked = bad = missing = 0
    for f in d.files or []:
        if not f.hash:
            continue
        try:
            with open(f.locate(), "rb") as fh:
                h = hashlib.new(f.hash.mode)
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
        except FileNotFoundError:
            missing += 1
            continue
        checked += 1
        bad += base64.urlsafe_b64encode(h.digest()).rstrip(b"=").decode() != f.hash.value
    out.append({"name": d.metadata["Name"], "version": d.version, "files_checked": checked,
                "files_changed": bad, "files_missing": missing})
json.dump(out, sys.stdout)
"""


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def check_packages(image: str) -> dict:
    """Installed distributions against the runtime lock and their own RECORD hashes; pip check; dpkg --verify."""
    lock = {}
    for line in (ROOT / "requirements-runtime.lock").read_text().splitlines():
        m = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s;]+)", line)
        if m:
            lock[_norm(m.group(1))] = m.group(2)

    def run(*cmd: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["docker", "run", "--rm", "--network", "none", "--entrypoint", cmd[0], image, *cmd[1:]],
            capture_output=True,
            text=True,
        )

    dists = json.loads(run("python", "-I", "-c", PACKAGES_IN_IMAGE).stdout)
    installed = {_norm(d["name"]): d for d in dists}
    pinned = []
    for name, version in sorted(lock.items()):
        d = installed.get(name)
        got = d["version"] if d else None
        # A local label from the PyTorch index (2.x+cpu) is the same release as the pin.
        pinned.append(
            {
                "name": name,
                "locked": version,
                "installed": got,
                "matches_lock": got is not None and got.split("+")[0] == version,
            }
        )
    pip_check = run("python", "-m", "pip", "check")
    dpkg = run("dpkg", "--verify")
    lines = [line for line in dpkg.stdout.splitlines() if line.strip()]
    # "missing": files the slim base excludes on purpose (docs, man pages, locales; /etc/dpkg/dpkg.cfg.d/docker)
    # and the apt lists the Dockerfile deletes. A "5" in the third column is a file whose content changed.
    missing = [line for line in lines if line.startswith("missing")]
    changed = [line for line in lines if not line.startswith("missing") and line[2:3] == "5"]
    return {
        "kind": "packages in the gateway image: versions vs requirements-runtime.lock, files vs RECORD, pip check, dpkg --verify",
        "image": image,
        "locked": len(lock),
        "locked_installed_at_that_version": sum(p["matches_lock"] for p in pinned),
        "distributions": len(dists),
        "files_checked": sum(d["files_checked"] for d in dists),
        "files_changed": sum(d["files_changed"] for d in dists),
        "files_missing": sum(d["files_missing"] for d in dists),
        "pip_check": {"ok": pip_check.returncode == 0, "output": pip_check.stdout.strip()},
        "dpkg_verify": {
            "ok": not changed,
            "content_changed": changed,
            "missing": len(missing),
            "missing_under": sorted({"/".join(line.split()[-1].split("/")[:4]) for line in missing}),
        },
        "not_in_lock": sorted(n for n in installed if n not in lock),
        "mismatches": [p for p in pinned if not p["matches_lock"]],
    }


def published(repo: str, revision: str) -> dict[str, str]:
    """Hugging Face's hash for each file of ``repo`` at ``revision``: the LFS SHA-256, else the git SHA-1."""
    url = f"https://huggingface.co/api/models/{repo}/tree/{revision}?recursive=true"
    with urllib.request.urlopen(url, timeout=60) as r:  # fixed public API URL
        tree = json.load(r)
    return {e["path"]: (e.get("lfs") or {}).get("oid") or e["oid"] for e in tree if e.get("type") == "file"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--image", default="secure-hermes/gateway:1.0.0")
    ap.add_argument("--out", type=Path, default=Path("results") / f"gateway-image-{date.today():%Y%m%d}")
    args = ap.parse_args()
    raw = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "python", args.image, "-I", "-c", IN_IMAGE],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    files = json.loads(raw)
    cache: dict[tuple[str, str], dict[str, str]] = {}
    for f in files:
        key = (f["repo"], f["revision"])
        if key not in cache:
            cache[key] = published(urllib.parse.quote(f["repo"], safe="/"), f["revision"])
        f["published_hash"] = cache[key].get(f["path"])
        f["matches_hugging_face"] = f["published_hash"] in (f["sha256"], f["git_sha1"])
    verified = sum(f["matches_hugging_face"] for f in files)
    summary = {
        "kind": "model files in the gateway image vs Hugging Face (SHA-256 for LFS files, git SHA-1 otherwise)",
        "image": args.image,
        "files": len(files),
        "verified": verified,
        "bytes": sum(f["size"] for f in files),
        "repos": sorted({f"{f['repo']}@{f['revision']}" for f in files}),
        "results": files,
    }
    out = args.out if args.out.is_absolute() else ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    (out / "models.json").write_text(json.dumps(summary, indent=2) + "\n")
    packages = check_packages(args.image)
    (out / "packages.json").write_text(json.dumps(packages, indent=2) + "\n")
    for f in files:
        print(f"{'OK  ' if f['matches_hugging_face'] else 'FAIL'} {f['repo']} {f['path']} ({f['size']:,} bytes)")
    print(f"models: {verified}/{len(files)} verified; {summary['bytes']:,} bytes")
    pk = packages
    print(
        f"packages: {pk['locked_installed_at_that_version']}/{pk['locked']} locked versions installed; "
        f"{pk['files_checked']:,} files vs RECORD, {pk['files_changed']} changed, {pk['files_missing']} missing; "
        f"pip check {'ok' if pk['pip_check']['ok'] else 'FAILED'}; dpkg --verify "
        f"{len(pk['dpkg_verify']['content_changed'])} changed, {pk['dpkg_verify']['missing']} left out by the slim base"
    )
    print(f"written to {args.out}/models.json and packages.json")
    packages_ok = (
        pk["locked_installed_at_that_version"] == pk["locked"]
        and pk["files_changed"] == 0
        and pk["pip_check"]["ok"]
        and pk["dpkg_verify"]["ok"]
    )
    return 0 if files and verified == len(files) and packages_ok else 1


if __name__ == "__main__":
    sys.exit(main())
