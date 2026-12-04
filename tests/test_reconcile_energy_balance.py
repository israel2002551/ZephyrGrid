"""Focused behavioural test for the field-pilot reconciliation workflow."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "reconcile_energy_balance.py"
sys.path.insert(0, str(ROOT / "scripts"))

import reconcile_energy_balance  # noqa: E402


class ReconciliationTest(unittest.TestCase):
    def test_valid_discrepancy_generates_evidence_backed_alert(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            measurements = directory / "measurements.csv"
            topology = directory / "topology.csv"
            output = directory / "output"
            with measurements.open("w", newline="", encoding="utf-8") as destination:
                writer = csv.DictWriter(destination, fieldnames=[
                    "measurement_id", "asset_id", "asset_type", "measurement_type", "measurement_value",
                    "measurement_unit", "observed_at", "quality_status", "interval_minutes",
                ])
                writer.writeheader()
                writer.writerows([
                    {"measurement_id": "tx-1", "asset_id": "T-1", "asset_type": "transformer", "measurement_type": "energy_import_kwh", "measurement_value": "100", "measurement_unit": "kwh", "observed_at": "2026-01-01T00:00:00Z", "quality_status": "valid", "interval_minutes": "15"},
                    {"measurement_id": "m-1", "asset_id": "M-1", "asset_type": "meter", "measurement_type": "energy_import_kwh", "measurement_value": "30", "measurement_unit": "kwh", "observed_at": "2026-01-01T00:00:00Z", "quality_status": "valid", "interval_minutes": "15"},
                    {"measurement_id": "m-2", "asset_id": "M-2", "asset_type": "meter", "measurement_type": "energy_import_kwh", "measurement_value": "40", "measurement_unit": "kwh", "observed_at": "2026-01-01T00:00:00Z", "quality_status": "valid", "interval_minutes": "15"},
                ])
            with topology.open("w", newline="", encoding="utf-8") as destination:
                writer = csv.DictWriter(destination, fieldnames=[
                    "parent_asset_id", "parent_asset_type", "child_asset_id", "child_asset_type",
                    "relationship_type", "valid_from", "valid_to", "source_reference",
                ])
                writer.writeheader()
                writer.writerows([
                    {"parent_asset_id": "F-1", "parent_asset_type": "feeder", "child_asset_id": "T-1", "child_asset_type": "transformer", "relationship_type": "feeds", "valid_from": "2025-01-01T00:00:00Z", "valid_to": "", "source_reference": "test"},
                    {"parent_asset_id": "T-1", "parent_asset_type": "transformer", "child_asset_id": "M-1", "child_asset_type": "meter", "relationship_type": "supplies", "valid_from": "2025-01-01T00:00:00Z", "valid_to": "", "source_reference": "test"},
                    {"parent_asset_id": "T-1", "parent_asset_type": "transformer", "child_asset_id": "M-2", "child_asset_type": "meter", "relationship_type": "supplies", "valid_from": "2025-01-01T00:00:00Z", "valid_to": "", "source_reference": "test"},
                ])
            completed = subprocess.run(
                [sys.executable, str(SCRIPT), "--measurements", str(measurements), "--topology", str(topology), "--output-dir", str(output)],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("Generated 1 investigation alerts", completed.stdout)
            with (output / "balance_intervals.csv").open(encoding="utf-8", newline="") as source:
                balances = list(csv.DictReader(source))
            with (output / "reconciliation_alerts.csv").open(encoding="utf-8", newline="") as source:
                alerts = list(csv.DictReader(source))
            report = json.loads((output / "reconciliation_run_report.json").read_text(encoding="utf-8"))
            self.assertEqual(len(balances), 1)
            self.assertEqual(balances[0]["unexplained_energy_kwh"], "20.0")
            self.assertEqual(balances[0]["quality_status"], "valid")
            self.assertEqual(len(alerts), 1)
            self.assertEqual(alerts[0]["alert_state"], "investigation_required")
            self.assertEqual(report["outputs"]["investigation_alerts"], 1)

    def test_inverted_topology_window_fails_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            measurements = directory / "measurements.csv"
            topology = directory / "topology.csv"
            measurements.write_text(
                "measurement_id,asset_id,asset_type,measurement_type,measurement_value,measurement_unit,observed_at,quality_status,interval_minutes\n",
                encoding="utf-8",
            )
            topology.write_text(
                "parent_asset_id,parent_asset_type,child_asset_id,child_asset_type,relationship_type,valid_from,valid_to,source_reference\n"
                "T-1,transformer,M-1,meter,supplies,2026-02-01T00:00:00Z,2026-01-01T00:00:00Z,test\n",
                encoding="utf-8",
            )
            completed = subprocess.run(
                [sys.executable, str(SCRIPT), "--measurements", str(measurements), "--topology", str(topology), "--output-dir", str(directory / "out")],
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 1)
            self.assertIn("topology row 2 has valid_to at or before valid_from", completed.stderr)


T0 = datetime(2026, 1, 1, tzinfo=UTC)
OPEN = T0 - timedelta(days=1)
RULES = json.loads((ROOT / "configs" / "energy_reconciliation_rules.json").read_text(encoding="utf-8"))


def reading(asset_id: str, asset_type: str, kwh: float, at: datetime = T0) -> reconcile_energy_balance.Measurement:
    return reconcile_energy_balance.Measurement(f"{asset_id}@{at.isoformat()}", asset_id, asset_type, kwh, at, 15)


def supplies(transformer_id: str, meter_id: str, valid_from: datetime = OPEN, valid_to: datetime | None = None) -> reconcile_energy_balance.Relationship:
    return reconcile_energy_balance.Relationship(transformer_id, "transformer", meter_id, "meter", valid_from, valid_to)


class ReconciliationQualityTest(unittest.TestCase):
    def test_meter_mapped_to_two_transformers_is_suspect_and_not_alerted(self) -> None:
        measurements = [reading("T-1", "transformer", 100), reading("T-2", "transformer", 100), reading("M-1", "meter", 10)]
        balances, alerts = reconcile_energy_balance.reconcile(measurements, [supplies("T-1", "M-1"), supplies("T-2", "M-1")], RULES)
        self.assertEqual(len(balances), 2)
        for balance in balances:
            self.assertEqual(balance["quality_status"], "suspect")
            self.assertIn("meter_mapped_to_multiple_transformers", balance["quality_reasons"])
        self.assertEqual(alerts, [])

    def test_downstream_exceeding_upstream_is_flagged(self) -> None:
        balances, _ = reconcile_energy_balance.reconcile(
            [reading("T-1", "transformer", 50), reading("M-1", "meter", 80)], [supplies("T-1", "M-1")], RULES
        )
        self.assertEqual(balances[0]["quality_status"], "suspect")
        self.assertEqual(balances[0]["quality_reasons"], "downstream_exceeds_upstream")

    def test_missing_upstream_measurement_is_reported(self) -> None:
        balances, alerts = reconcile_energy_balance.reconcile([reading("M-1", "meter", 30)], [supplies("T-1", "M-1")], RULES)
        self.assertEqual(len(balances), 1)
        self.assertEqual(balances[0]["transformer_id"], "T-1")
        self.assertEqual(balances[0]["quality_reasons"], "missing_upstream_measurement")
        self.assertEqual(alerts, [])

    def test_topology_change_applies_from_its_valid_from(self) -> None:
        later = T0 + timedelta(minutes=15)
        relationships = [
            supplies("T-1", "M-1"),
            supplies("T-1", "M-2", valid_to=later),
            supplies("T-2", "M-2", valid_from=later),
        ]
        measurements = [
            reading("T-1", "transformer", 100), reading("M-1", "meter", 40), reading("M-2", "meter", 40),
            reading("T-1", "transformer", 100, later), reading("T-2", "transformer", 50, later),
            reading("M-1", "meter", 40, later), reading("M-2", "meter", 40, later),
        ]
        balances, _ = reconcile_energy_balance.reconcile(measurements, relationships, RULES)
        downstream = {(row["period_start_utc"], row["transformer_id"]): row["downstream_energy_kwh"] for row in balances}
        self.assertEqual(downstream[(T0.isoformat(), "T-1")], 80)
        self.assertEqual(downstream[(later.isoformat(), "T-1")], 40)
        self.assertEqual(downstream[(later.isoformat(), "T-2")], 40)

    def test_inconsistent_rules_are_rejected(self) -> None:
        bad_rules = {**RULES, "severity_thresholds": {"medium": 0.5, "high": 0.25, "critical": 0.4}}
        with self.assertRaises(ValueError):
            reconcile_energy_balance.validate_rules(bad_rules)


if __name__ == "__main__":
    unittest.main()
