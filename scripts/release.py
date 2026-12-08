#!/usr/bin/env python3
"""Signed release manifests, verification and rollback (architecture §J). See secure_hermes/release.py.

    python scripts/release.py key                 # make release-key: Ed25519 operator key in var/keys (0600)
    python scripts/release.py create              # make release: sign var/releases/<id>/manifest.json
    python scripts/release.py verify <id>         # make verify-release RELEASE=<id>
    python scripts/release.py deploy <id>         # make deploy RELEASE=<id>: verify, check out, check; dry run
    python scripts/release.py deploy <id> --apply # ... and restart the stack from the release's tree
    python scripts/release.py list                # the signed releases, the deployed one marked

A release is made only from a checkout without uncommitted changes. Model files are read from
models/ (SH_MODELS_DIR) and the Hugging Face cache (HF_HUB_CACHE / HF_HOME). Provider model ids
and deployment names come from the settings; keys and endpoints are never written.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from secure_hermes.release import (  # noqa: E402
    Layout,
    ReleaseError,
    create_release,
    deploy,
    list_releases,
    make_key,
    routes_from_config,
    routes_from_settings,
    verify_release,
)


def _rel(path: Path) -> Path:
    return path.relative_to(ROOT) if path.is_relative_to(ROOT) else path


def _routes() -> dict:
    """Model names from the gateway's settings; from config/models.json when they cannot load (no .env)."""
    from secure_hermes.config import ConfigError, load_settings

    try:
        return routes_from_settings(load_settings())
    except (ConfigError, ReleaseError):
        return routes_from_config(ROOT / "config")


def cmd_key(layout: Layout, args) -> int:
    existed = layout.key.exists()
    key = make_key(layout)
    print(f"{'kept the existing' if existed else 'made a new'} release key: {_rel(key)} (mode 0600)")
    print(f"allowed signers: {_rel(layout.signers)}; never commit var/keys")
    return 0


def cmd_create(layout: Layout, args) -> int:
    release_id = create_release(layout, _routes(), allow_missing=args.allow_missing)
    folder = layout.releases_dir / release_id
    print(f"release {release_id}: {_rel(folder)}/manifest.json, signed and verified")
    return 0


def cmd_verify(layout: Layout, args) -> int:
    doc = verify_release(args.release, layout, models=not args.no_models)
    models = "skipped" if args.no_models else f"{len(doc['models'])} model files and the snapshots match"
    print(f"release {args.release}: signature valid, id matches the manifest")
    print(f"  {len(doc['files'])} files match commit {doc['git']['commit'][:10]}; {models}")
    return 0


def cmd_deploy(layout: Layout, args) -> int:
    report = deploy(args.release, layout, apply=args.apply)
    print(f"release {report.release_id}: tree {_rel(report.tree)}")
    for name, n in report.checked.items():
        print(f"  checked {n} {name.replace('_', ' ')}")
    for name, ms in report.timings_ms.items():
        print(f"  {name:<17} {ms:>9.1f} ms")
    for warning in report.warnings:
        print(f"  warning: {warning}")
    print("restart:" if report.applied else "restart plan (dry run; --apply or APPLY=1 to run it):")
    for step in report.plan:
        command = " ".join(step.argv) if step.argv else "(in Python)"
        env = " ".join(f"{k}={v}" for k, v in step.env.items() if k != "VIRTUAL_ENV")
        print(f"  - {step.what}: {env + ' ' if env else ''}{command}")
    return 0


def cmd_list(layout: Layout, args) -> int:
    for r in list_releases(layout):
        mark = "*" if r["current"] else " "
        print(f"{mark} {r['release_id']}  {r['created_at']}  commit {r['commit']}  policy {r['policy_version']}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("key", help="make the Ed25519 operator key that signs releases")
    c = sub.add_parser("create", help="write and sign the manifest of this checkout")
    c.add_argument("--allow-missing", action="store_true", help="record absent model snapshots as null")
    v = sub.add_parser("verify", help="check a release's signature, id and every hash it pins")
    v.add_argument("release")
    v.add_argument("--no-models", action="store_true", help="skip hashing the model files")
    d = sub.add_parser("deploy", help="verify a release, check it out, check it, restart from it")
    d.add_argument("release")
    d.add_argument("--apply", action="store_true", help="restart the stack (default: a dry run)")
    sub.add_parser("list", help="list the signed releases")
    args = ap.parse_args()
    commands = {"key": cmd_key, "create": cmd_create, "verify": cmd_verify, "deploy": cmd_deploy, "list": cmd_list}
    try:
        return commands[args.cmd](Layout.from_env(ROOT), args)
    except ReleaseError as exc:
        print(f"release: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
