"""bin/orient-make-statement-key — the one-time, by-a-person key generator for
the kb-document-api statement-signing key (CQ·195,
platform/contracts/library-protocol §2.2). No server code path generates this
key; this script is the only place that does, which is also why every case
here runs it as a real subprocess rather than importing it as a module."""
from __future__ import annotations

import base64
import os
import stat
import subprocess
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "orient-make-statement-key"


def _run(config_root: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["ORIENT_CONFIG_ROOT"] = str(config_root)
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        env=env, capture_output=True, text=True, timeout=30, check=False)


def test_generates_a_0600_key_and_prints_the_matching_public_key(tmp_path):
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr

    key_path = tmp_path / "kb-statement-key.pem"
    assert key_path.is_file()
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600

    private_key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)

    printed = result.stdout.strip()
    assert "\n" not in printed  # one line, nothing else on stdout
    public_der = base64.b64decode(printed)
    reloaded_public = serialization.load_der_public_key(public_der)

    expected_der = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo)
    assert public_der == expected_der
    assert isinstance(reloaded_public, ec.EllipticCurvePublicKey)
    assert reloaded_public.curve.name == "secp256r1"


def test_refuses_to_overwrite_an_existing_key(tmp_path):
    first = _run(tmp_path)
    assert first.returncode == 0, first.stderr
    key_path = tmp_path / "kb-statement-key.pem"
    original = key_path.read_bytes()

    second = _run(tmp_path)
    assert second.returncode != 0
    assert second.stdout == ""  # no public key printed on refusal
    assert "already exists" in second.stderr
    assert key_path.read_bytes() == original  # left exactly as it was
