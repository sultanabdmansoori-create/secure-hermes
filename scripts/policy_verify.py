"""Report who signed ``config/policy.json`` under the two-person rule (ADR-37).

Exit status 0 when at least ``SH_POLICY_MIN_SIGNERS`` (default 2) data owners named in the
allowed-signers file ``SH_POLICY_SIGNERS`` have valid signatures in ``config/policy.sigs``; 1 when
not; 2 when the rule is not configured. Run as ``make policy-verify``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from secure_hermes.config import REPO_ROOT
from secure_hermes.policy import PolicySigners


def main() -> int:
    config_dir = Path(os.environ.get("SH_CONFIG_DIR") or REPO_ROOT / "config")
    raw = os.environ.get("SH_POLICY_SIGNERS", "").strip()
    if not raw:
        print("SH_POLICY_SIGNERS is not set: policy changes are not signature-checked")
        return 2
    allowed = Path(raw) if Path(raw).is_absolute() else config_dir / raw
    minimum = int(os.environ.get("SH_POLICY_MIN_SIGNERS", "2"))
    signers = PolicySigners(allowed, config_dir / "policy.sigs", minimum)
    signed = signers.verify((config_dir / "policy.json").read_bytes())
    print(f"valid signatures: {len(signed)} of {minimum} required ({', '.join(signed) or 'none'})")
    return 0 if len(signed) >= minimum else 1


if __name__ == "__main__":
    sys.exit(main())
