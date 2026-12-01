import csv
import json
import re
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import bolt
import report
from report import build_data, is_order, render
from traficar_collector import Detector, Registry, classify

WARSAW = ZoneInfo("Europe/Warsaw")
NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)

SHEET = (
    "Created Time,Registration Number,Order State\n"
    '11/22/2026 10:00:00,WE12345,finished\n'
    '11/22/2026 11:00:00,we99999,finished\n'
    '11/22/2026 11:30:00,WE33333,started\n'
    '11/22/2026 12:00:00,WE11111,booking_cancelled\n'
    '11/22/2026 13:00:00,WE22222,cancelled_commerce_fail\n'
    '11/22/2026 13:30:00,WE44444,cancelled_booking_fail\n'
    '11/22/2026 14:00:00,GA12345,finished\n'
    '11/22/2026 15:00:00,WG55555,paused\n'
    '11/22/2026 16:00:00,WG66666,\n'
    '11/23/2026 1:05:09,WA00001,finished\n'
    '11/23/2026 2:00:00,WA00002,booked\n'
)


def write_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def make_data(root: Path) -> None:
    for offset in range(1, 7):
        day = (NOW.astimezone(WARSAW).date() - timedelta(days=offset)).isoformat()
        start = datetime.fromisoformat(day).replace(tzinfo=WARSAW)
        reads = [
            {"taken_at": (start + timedelta(minutes=m)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
             "available": 100 + (m % 2) * 20, "ok": 1}
            for m in range(1440)
        ]
        write_csv(root / "reads" / f"{day}.csv", ["taken_at", "available", "ok"], reads)

        def trip(model, minutes, km, kind):
            return {"model": model, "start_at": reads[0]["taken_at"], "minutes": minutes, "distance_km": km, "kind": kind}

        trips = (
            [trip("RENAULT Clio V", 25, 3.2, "przejazd") for _ in range(30)]
            + [trip("DACIA Dokker", 5, 0.3, "przejazd") for _ in range(10)]
            # Not orders: back on the map within 5 minutes.
            + [trip("DACIA Dokker", 3, 0.0, "rezerwacja") for _ in range(7)]
            + [trip("RENAULT Clio V", 4.0, 0.1, "rezerwacja") for _ in range(3)]
            + [trip("RENAULT Clio V", 4.9, 2.0, "przejazd") for _ in range(2)]
        )
        write_csv(root / "trips" / f"{day}.csv", ["model", "start_at", "minutes", "distance_km", "kind"], trips)
    first = (NOW.astimezone(WARSAW).date() - timedelta(days=10)).isoformat()
    last = NOW.astimezone(WARSAW).date().isoformat()
    cars = {str(i): {"model": "RENAULT Clio V", "kind": "Osobowe", "electric": False, "first": first, "last": last} for i in range(8)}
    cars.update({str(100 + i): {"model": "DACIA Dokker", "kind": "Dostawcze", "electric": False, "first": first, "last": last} for i in range(2)})
    (root / "cars.json").write_text(json.dumps(cars), "utf-8")


def payload(html: str) -> dict:
    return json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S).group(1))


def calc_script(html: str) -> str:
    start = html.index('<script id="calc">') + len('<script id="calc">')
    return html[start : html.index("</script>", start)]


class BoltSheetTest(unittest.TestCase):
    def test_counts_every_order_except_cancelled_ones_by_creation_day(self):
        per_day, latest = bolt.aggregate_sheet(SHEET)
        self.assertEqual(per_day, {"2026-11-22": 5, "2026-11-23": 2})
        self.assertEqual(latest, "11/23/2026 2:00:00")

    def test_orders_before_the_common_start_are_skipped(self):
        per_day, latest = bolt.aggregate_sheet(SHEET, datetime(2026, 11, 22, 11, 0, tzinfo=WARSAW))
        self.assertEqual(per_day, {"2026-11-22": 4, "2026-11-23": 2})
        self.assertEqual(latest, "11/23/2026 2:00:00")

    def test_missing_columns_is_an_error(self):
        with self.assertRaises(ValueError):
            bolt.aggregate_sheet("a,b\n1,2\n")


class BoltFleetTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(bolt, "COMPARE_FROM", datetime(2000, 1, 1, tzinfo=WARSAW))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_fleet_is_the_fixed_number_for_each_day_with_orders(self):
        data = bolt.BoltData(self.tmp / "bolt.json")
        with mock.patch.object(bolt, "download_sheet", return_value=SHEET):
            data.refresh()
        snapshot = data.snapshot()
        self.assertEqual(snapshot["orders"], {"2026-11-22": 5, "2026-11-23": 2})
        self.assertEqual(snapshot["fleet"], {"2026-11-22": 490, "2026-11-23": 490})
        self.assertEqual(bolt.BOLT_FLEET, 490)

    def test_failed_download_is_recorded_and_retried_later(self):
        data = bolt.BoltData(self.tmp / "bolt.json")
        with mock.patch.object(bolt, "download_sheet", side_effect=urllib.error.URLError("offline")):
            data.refresh()
        snapshot = data.snapshot()
        self.assertEqual(snapshot["fleet"], {})
        self.assertIn("offline", snapshot["errors"]["orders"])
        self.assertFalse(data._due(NOW))


class RegistryTest(unittest.TestCase):
    def test_scooter_models_neve
