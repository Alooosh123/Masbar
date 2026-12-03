import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "import_oem_data.py"
DRAFT_EXPORT = ROOT / "docs" / "equipment" / "grundfos_cr5_model_a_draft_export.json"


def test_import_oem_data_refuses_unverified_grundfos_draft():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--input", str(DRAFT_EXPORT)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 2
    assert "verified_from_manual" in proc.stdout


def test_import_oem_data_validates_complete_reviewed_export_dry_run(tmp_path):
    payload = json.loads(DRAFT_EXPORT.read_text(encoding="utf-8"))
    payload["verified_from_manual"] = True
    payload["equipment_verification_evidence"]["nameplate_reference"] = "PLANT-PUMP-CR5-01"
    payload["equipment_verification_evidence"]["reviewed_by"] = "eng-reviewer-1"
    payload["equipment_verification_evidence"]["approved_by"] = "eng-approver-2"
    payload["equipment_verification_evidence"]["approval_reference"] = "CHG-2026-105"

    comp_ev = payload["components"][0]["verification_evidence"]
    comp_ev["nameplate_reference"] = "PLANT-PUMP-CR5-01"
    comp_ev["reviewed_by"] = "eng-reviewer-1"
    comp_ev["approved_by"] = "eng-approver-2"
    comp_ev["approval_reference"] = "CHG-2026-105"

    export_file = tmp_path / "grundfos_reviewed.json"
    export_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--input", str(export_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "[OK]" in proc.stdout
    assert "[DRY-RUN]" in proc.stdout
