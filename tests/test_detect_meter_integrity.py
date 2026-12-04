"""Behavioural test for deterministic Metering Intelligence rules."""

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
SCRIPT = ROOT / "scripts" / "detect_meter_integrity.py"
sys.path.insert(0, str(ROOT / "scripts"))

import detect_meter_integrity  # noqa: E402
FIELDS = ["event_id", "device_id", "asset_id", "observed_at", "event_type", "quality_status"]


class MeterIntegrityTest(unittest.TestCase):
    def test_event_rules_create_investigation_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            events = directory / "events.csv"
            output = directory / "output"
            with events.open("w", newline="", encoding="utf-8") as destination:
                writer = csv.DictWriter(destination, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows([
                    {"event_id": "tamper-1", "device_id": "D-1", "asset_id": "M-1", "observed_at": "2026-01-01T00:00:00Z", "event_type": "meter_tamper", "quality_status": "valid"},
                    {"event_id": "reset-1", "device_id": "D-2", "asset_id": "M-2", "observed_at": "2026-01-01T00:00:00Z", "event_type": "device_reset", "quality_status": "valid"},
                    {"event_id": "reset-2", "device_id": "D-2", "asset_id": "M-2", "observed_at": "2026-01-01T01:00:00Z", "event_type": "device_reset", "quality_status": "valid"},
                    {"event_id": "reset-3", "device_id": "D-2", "asset_id": "M-2", "observed_at": "2026-01-01T02:00:00Z", "event_type": "device_reset", "quality_status": "valid"},
                    {"event_id": "read-1", "device_id": "D-3", "asset_id": "M-3", "observed_at": "2026-01-01T00:00:00Z", "event_type": "reading_received", "quality_status": "valid"},
                    {"event_id": "read-2", "device_id": "D-3", "asset_id": "M-3", "observed_at": "2026-01-01T01:15:00Z", "event_type": "reading_received", "quality_status": "valid"},
                    {"event_id": "bad-1", "device_id": "D-4", "asset_id": "M-4", "observed_at": "2026-01-01T00:00:00Z", "event_type": "meter_tamper", "quality_status": "invalid"},
                ])
            completed = subprocess.run([sys.executable, str(SCRIPT), "--events", str(events), "--output-dir", str(output)], check=True, capture_output=True, text=True)
            self.assertIn("Generated 3 investigation alerts", completed.stdout)
            with (output / "meter_integrity_alerts.csv").open(encoding="utf-8", newline="") as source:
                alerts = list(csv.DictReader(source))
            report = json.loads((output / "meter_integrity_run_report.json").read_text(encoding="utf-8"))
            self.assertEqual({alert["alert_type"] for alert in alerts}, {"meter_tamper_event", "repeated_device_reset", "meter_communication_gap"})
            self.assertTrue(all(alert["alert_state"] == "investigation_required" for alert in alerts))
            self.assertEqual(report["inputs"]["rejections"]["non_valid_quality_status"], 1)


T0 = datetime(2026, 1, 1, tzinfo=UTC)
RULES = json.loads((ROOT / "configs" / "meter_integrity_rules.json").read_text(encoding="utf-8"))


def auth_failure(index: int, minutes: float) -> detect_meter_integrity.MeterEvent:
    return detect_meter_integrity.MeterEvent(f"af-{index}", "D-1", "M-1", T0 + timedelta(minutes=minutes), "authentication_failure")


class RollingEpisodeTest(unittest.TestCase):
    """The rule is 3+ authentication failures within 30 minutes."""

    def test_sustained_burst_yields_one_alert_with_all_events(self) -> None:
        events = [auth_failure(index, 2 * index) for index in range(5)]
        alerts = detect_meter_integrity.detect_alerts(events, RULES)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(json.loads(alerts[0]["evidence_json"])["source_event_ids"], [f"af-{index}" for index in range(5)])
        self.assertEqual(alerts[0]["period_end_utc"], (T0 + timedelta(minutes=8)).isoformat())

    def test_separated_bursts_yield_separate_alerts_without_shared_events(self) -> None:
        events = [auth_failure(index, index) for index in range(3)] + [auth_failure(10 + index, 120 + index) for index in range(3)]
        alerts = detect_meter_integrity.detect_alerts(events, RULES)
        evidence = [json.loads(alert["evidence_json"])["source_event_ids"] for alert in alerts]
        self.assertEqual(evidence, [["af-0", "af-1", "af-2"], ["af-10", "af-11", "af-12"]])

    def test_event_from_a_closed_episode_is_not_reused(self) -> None:
        # Episode closes at t=50 (only t=25 and t=50 in window); t=52 must not reopen it by reusing t=25.
        events = [auth_failure(0, 0), auth_failure(1, 1), auth_failure(2, 2), auth_failure(3, 25), auth_failure(4, 50), auth_failure(5, 52)]
        alerts = detect_meter_integrity.detect_alerts(events, RULES)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(json.loads(alerts[0]["evidence_json"])["source_event_ids"], ["af-0", "af-1", "af-2", "af-3"])

    def test_methodology_comes_from_rules(self) -> None:
        alerts = detect_meter_integrity.detect_alerts([auth_failure(index, index) for index in range(3)], {**RULES, "methodology": "meter_integrity_rules_v2"})
        self.assertEqual(alerts[0]["methodology"], "meter_integrity_rules_v2")

    def test_invalid_severity_rule_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            detect_meter_integrity.validate_rules({**RULES, "direct_tamper_severity": "urgent"})


if __name__ == "__main__":
    unittest.main()
