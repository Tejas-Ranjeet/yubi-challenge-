"""Live defense demonstration: CLI cap overrides, rule disable -> invariant fail -> restore."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.report.cli import main as cli_main  # noqa: E402


def main() -> int:
    """Execute live parameter adaptation and rule-mutation failure/restore demo."""
    print("=== Yubi PS5 Live Defense Demo ===")
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        print("\n[Step 1] Relaxing max-issuer-bps to 2500 on 8 clients x 16 bonds (30 days):")
        rc1 = cli_main(
            [
                "run",
                "--seed",
                "42",
                "--num-clients",
                "8",
                "--num-bonds",
                "16",
                "--horizon-days",
                "30",
                "--max-issuer-bps",
                "2500",
                "--attacks",
                "2",
                "--audit-out",
                str(tmp / "step1_audit.json"),
                "--html-out",
                str(tmp / "step1.html"),
            ]
        )
        assert rc1 == 0

        print("\n[Step 2] Tightening max-sector-bps to 1500 (zero breaches preserved):")
        rc2 = cli_main(
            [
                "run",
                "--seed",
                "42",
                "--num-clients",
                "8",
                "--num-bonds",
                "16",
                "--horizon-days",
                "30",
                "--max-sector-bps",
                "1500",
                "--attacks",
                "2",
                "--audit-out",
                str(tmp / "step2_audit.json"),
                "--html-out",
                str(tmp / "step2.html"),
            ]
        )
        assert rc2 == 0

    print("\n[Step 3] Temporarily disabling R5 in config -> watching test_I1 fail -> restoring:")
    rules_path = _ROOT / "src" / "compliance" / "rules.py"
    orig_bytes = rules_path.read_bytes()
    orig_sha = hashlib.sha256(orig_bytes).hexdigest()
    target_line = "    enable_r5_concentration: bool = True"
    disabled_line = "    enable_r5_concentration: bool = False"
    orig_text = orig_bytes.decode("utf-8")
    assert orig_text.count(target_line) == 1

    try:
        rules_path.write_bytes(orig_text.replace(target_line, disabled_line, 1).encode("utf-8"))
        fail_proc = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/invariants/test_I1_issuer_cap.py", "-q"],
            cwd=_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        print(f"  With enable_r5_concentration=False -> pytest exit={fail_proc.returncode}")
        for line in (fail_proc.stdout + fail_proc.stderr).splitlines():
            if "FAILED" in line or "AssertionError" in line or "failed" in line:
                print(f"  {line}")
        assert fail_proc.returncode != 0, "Expected test_I1 to fail when R5 is disabled!"
    finally:
        rules_path.write_bytes(orig_bytes)

    restored_sha = hashlib.sha256(rules_path.read_bytes()).hexdigest()
    assert restored_sha == orig_sha
    pass_proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/invariants/test_I1_issuer_cap.py", "-q"],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    print(f"  Restored rules.py (sha256 match) -> pytest exit={pass_proc.returncode}")
    assert pass_proc.returncode == 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
