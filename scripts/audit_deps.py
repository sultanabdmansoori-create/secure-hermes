"""CVE scan of the pinned dependencies (architecture §J, gate G1: "no critical CVE").

pip-audit looks every version pinned in each lock file up in the OSV database; nothing is
installed. Each finding's severity is then read from OSV: the rating of its GitHub advisory
(LOW, MODERATE, HIGH or CRITICAL), or UNKNOWN when it has none. Every finding is printed and
written to --json. The exit status is 1 if any finding is CRITICAL or UNKNOWN (an unrated finding
counts as critical until someone reviews it), 2 if the scan itself failed, else 0.

    python scripts/audit_deps.py --json var/supply-chain/audit.json requirements-runtime.lock requirements.lock
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

import httpx

OSV_VULN = "https://api.osv.dev/v1/vulns/{}"
ORDER = ["CRITICAL", "UNKNOWN", "HIGH", "MODERATE", "LOW"]
FAILING = {"CRITICAL", "UNKNOWN"}


def pip_audit(lock: Path) -> list[dict]:
    """pip-audit's findings for one lock file: one dict per (package, vulnerability)."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "audit.json"
        cmd = [sys.executable, "-m", "pip_audit", "-r", str(lock), "--no-deps", "--disable-pip"]
        cmd += ["--vulnerability-service", "osv", "--format", "json", "--output", str(out)]
        cmd += ["--progress-spinner", "off"]
        done = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if done.returncode not in (0, 1) or not out.exists():  # 1 means "found something"
            raise RuntimeError(f"pip-audit failed on {lock}: {done.stderr.strip()[-2000:]}")
        report = json.loads(out.read_text())
    return [
        {
            "package": dep["name"],
            "version": dep["version"],
            "id": vuln["id"],
            "aliases": sorted(vuln.get("aliases") or []),
            "fix_versions": vuln.get("fix_versions") or [],
        }
        for dep in report["dependencies"]
        for vuln in dep.get("vulns") or []
    ]


def severity(finding: dict, client: httpx.Client) -> tuple[str, str]:
    """``(rating, advisory id)`` from the finding's GitHub advisory in OSV, or ("UNKNOWN", "")."""
    for vid in [finding["id"], *finding["aliases"]]:
        if not vid.startswith("GHSA-"):
            continue
        resp = client.get(OSV_VULN.format(vid))
        resp.raise_for_status()
        rating = (resp.json().get("database_specific") or {}).get("severity")
        if isinstance(rating, str) and rating.upper() in ORDER:
            return rating.upper(), vid
    return "UNKNOWN", ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("locks", nargs="+", type=Path, help="pinned requirements files")
    parser.add_argument("--json", type=Path, help="write every finding to this file")
    args = parser.parse_args()

    findings: dict[tuple[str, str, str], dict] = {}
    try:
        for lock in args.locks:
            for f in pip_audit(lock):
                entry = findings.setdefault((f["package"], f["version"], f["id"]), {**f, "lock_files": []})
                if str(lock) not in entry["lock_files"]:
                    entry["lock_files"].append(str(lock))
        with httpx.Client(timeout=30) as client:
            for f in findings.values():
                f["severity"], f["rated_by"] = severity(f, client)
    except (RuntimeError, httpx.HTTPError) as exc:
        print(f"audit failed: {exc}", file=sys.stderr)
        return 2

    rows = sorted(findings.values(), key=lambda f: (ORDER.index(f["severity"]), f["package"], f["id"]))
    counts = {s: sum(f["severity"] == s for f in rows) for s in ORDER}
    for f in rows:
        fix = ", ".join(f["fix_versions"]) or "no fix yet"
        print(
            f"{f['severity']:<9} {f['package']}=={f['version']}  {f['id']} ({f['rated_by'] or 'unrated'})  fix: {fix}"
        )
    failing = sum(counts[s] for s in FAILING)
    summary = ", ".join(f"{n} {s.lower()}" for s, n in counts.items() if n) or "no known vulnerabilities"
    print(f"{len(rows)} findings in {', '.join(map(str, args.locks))}: {summary}")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        report = {
            "scanned": datetime.now(UTC).isoformat(timespec="seconds"),
            "tool": f"pip-audit {version('pip-audit')}, OSV",
            "lock_files": [str(p) for p in args.locks],
            "counts": counts,
            "gate": "fail" if failing else "pass",
            "findings": rows,
        }
        args.json.write_text(json.dumps(report, indent=2) + "\n")
    if failing:
        print(f"FAIL: {failing} critical or unrated", file=sys.stderr)
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
