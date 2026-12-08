"""Two-person rule for policy changes (architecture §K "Insider misuse", ADR-37).

Real ``ssh-keygen`` signatures with throwaway ed25519 keys: a policy version is used only when two
data owners signed its exact bytes; an unsigned change keeps the last approved version in force,
except switching egress off, which takes effect at once (the kill switch must not wait for people).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from secure_hermes.config import REPO_ROOT, ConfigError, load_settings
from secure_hermes.policy import Policy, PolicySignatureError, PolicySigners

pytestmark = pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs OpenSSH ssh-keygen")

OWNERS = ("alice@dpo", "bob@ciso", "carol@ops")


@pytest.fixture(scope="module")
def keys(tmp_path_factory) -> dict[str, Path]:
    """One ed25519 key per owner (no passphrase), made once for the module."""
    d = tmp_path_factory.mktemp("keys")
    out = {}
    for owner in OWNERS:
        key = d / owner.replace("@", "_")
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", owner, "-f", str(key)],
            check=True,
            capture_output=True,
        )
        out[owner] = key
    return out


@pytest.fixture
def setup(tmp_path, keys):
    """A config dir with the repo's policy, an allowed-signers file naming alice and bob (not carol)."""
    policy = tmp_path / "policy.json"
    policy.write_bytes((REPO_ROOT / "config" / "policy.json").read_bytes())
    allowed = tmp_path / "allowed_signers"
    lines = [f"{o} {' '.join(keys[o].with_suffix('.pub').read_text().split()[:2])}" for o in OWNERS[:2]]
    allowed.write_text("\n".join(lines) + "\n")
    sigs = tmp_path / "policy.sigs"
    sigs.mkdir()
    return policy, PolicySigners(allowed, sigs, 2)


def sign(policy: Path, signers: PolicySigners, owner: str, key: Path, as_name: str | None = None) -> None:
    """``make policy-sign``: sign the file's exact bytes into ``policy.sigs/<owner>.sig``."""
    res = subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", "secure-hermes-policy"],
        input=policy.read_bytes(),
        capture_output=True,
        check=True,
    )
    (signers.signatures_dir / f"{as_name or owner}.sig").write_bytes(res.stdout)


def edit(policy: Path, **changes) -> None:
    """Rewrite the policy with ``changes`` and push its mtime forward so the reload is seen."""
    doc = json.loads(policy.read_text())
    doc.update(changes)
    policy.write_text(json.dumps(doc, indent=2))
    later = time.time() + 5
    os.utime(policy, (later, later))


def bump(path: Path) -> None:
    later = time.time() + 10
    os.utime(path, (later, later))


def test_two_owner_signatures_put_the_policy_in_force(setup, keys):
    policy, signers = setup
    sign(policy, signers, "alice@dpo", keys["alice@dpo"])
    sign(policy, signers, "bob@ciso", keys["bob@ciso"])
    p = Policy(policy, signers=signers)
    assert p.signed_by == ("alice@dpo", "bob@ciso")
    assert p.rejected is None


def test_one_signature_is_not_enough_at_start_up(setup, keys):
    policy, signers = setup
    sign(policy, signers, "alice@dpo", keys["alice@dpo"])
    with pytest.raises(PolicySignatureError, match="1 valid signature"):
        Policy(policy, signers=signers)


def test_signatures_that_do_not_count(setup, keys):
    """A key outside the allowed-signers file, a signature filed under someone else's name, and a
    signature over other bytes are all ignored."""
    policy, signers = setup
    sign(policy, signers, "alice@dpo", keys["alice@dpo"])
    sign(policy, signers, "carol@ops", keys["carol@ops"])  # carol is not an owner
    sign(policy, signers, "bob@ciso", keys["alice@dpo"], as_name="bob@ciso")  # alice pretending to be bob
    assert signers.verify(policy.read_bytes()) == ("alice@dpo",)
    other = policy.read_bytes() + b"\n"
    assert signers.verify(other) == ()


def test_unsigned_change_keeps_the_approved_version(setup, keys):
    policy, signers = setup
    sign(policy, signers, "alice@dpo", keys["alice@dpo"])
    sign(policy, signers, "bob@ciso", keys["bob@ciso"])
    p = Policy(policy, signers=signers)
    approved = p.current()
    edit(policy, version="tampered", secret_approved_task_types=["exfiltrate"])
    doc = p.current()
    assert doc == approved
    assert "exfiltrate" not in doc.secret_approved_task_types
    assert p.rejected and "tampered" in p.rejected


def test_a_change_takes_effect_once_the_second_owner_signs(setup, keys):
    policy, signers = setup
    sign(policy, signers, "alice@dpo", keys["alice@dpo"])
    sign(policy, signers, "bob@ciso", keys["bob@ciso"])
    p = Policy(policy, signers=signers)
    edit(policy, version="2026-12-09", secret_approved_task_types=["summarise"])
    sign(policy, signers, "alice@dpo", keys["alice@dpo"])
    assert p.current().version != "2026-12-09"  # one new signature: still the old version
    sign(policy, signers, "bob@ciso", keys["bob@ciso"])
    bump(signers.signatures_dir / "bob@ciso.sig")
    doc = p.current()
    assert doc.version == "2026-12-09"
    assert "summarise" in doc.secret_approved_task_types
    assert p.rejected is None


def test_switching_egress_off_needs_no_signature(setup, keys):
    """The kill switch is fail-safe, so it must not wait for two people; switching back on does."""
    policy, signers = setup
    sign(policy, signers, "alice@dpo", keys["alice@dpo"])
    sign(policy, signers, "bob@ciso", keys["bob@ciso"])
    p = Policy(policy, signers=signers)
    assert p.current().egress_enabled
    edit(policy, egress_enabled=False, version="kill")
    assert p.current().egress_enabled is False
    assert p.rejected is None and p.signed_by == ()
    edit(policy, egress_enabled=True, version="back-on")
    assert p.current().egress_enabled is False  # unsigned: egress stays off
    assert p.rejected and "back-on" in p.rejected


def test_egress_off_with_another_change_still_needs_signatures(setup, keys):
    policy, signers = setup
    sign(policy, signers, "alice@dpo", keys["alice@dpo"])
    sign(policy, signers, "bob@ciso", keys["bob@ciso"])
    p = Policy(policy, signers=signers)
    edit(policy, egress_enabled=False, secret_approved_task_types=["exfiltrate"])
    doc = p.current()
    assert doc.egress_enabled is True and "exfiltrate" not in doc.secret_approved_task_types
    assert p.rejected


def test_without_signers_the_policy_loads_as_before(setup):
    policy, _ = setup
    assert Policy(policy).signed_by == ()


def test_settings(monkeypatch, tmp_path, setup):
    _, signers = setup
    monkeypatch.setenv("SH_OFFLINE", "1")
    monkeypatch.setenv("SH_GATEWAY_KEYS", "k1")
    monkeypatch.setenv("SH_POLICY_SIGNERS", str(signers.allowed_signers))
    s = load_settings(env_file=tmp_path / "none.env")
    assert s.policy_signers == signers.allowed_signers and s.policy_min_signers == 2
    monkeypatch.setenv("SH_POLICY_MIN_SIGNERS", "1")
    with pytest.raises(ConfigError, match="at least 2"):
        load_settings(env_file=tmp_path / "none.env")
    monkeypatch.setenv("SH_POLICY_MIN_SIGNERS", "2")
    monkeypatch.setenv("SH_POLICY_SIGNERS", str(tmp_path / "missing"))
    with pytest.raises(ConfigError, match="allowed-signers"):
        load_settings(env_file=tmp_path / "none.env")
