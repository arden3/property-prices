"""Tests for monthly archiving and 30-day staleness expiry."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from ub_prices.archive import archive_monthly_listings, is_older_than_days
from ub_prices.models import DealType, ListingRecord
from ub_prices.storage.sqlite_builder import build_sqlite_db
from ub_prices.storage.store import CanonicalStore


def test_is_older_than_days_mongolian_labels_and_timestamps():
    now = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)

    # Older than 30 days by Mongolian label
    assert is_older_than_days("1 сарын өмнө", "2026-11-28T00:00:00+00:00", 30, now) is True
    assert is_older_than_days("2 сарын өмнө", "2026-11-28T00:00:00+00:00", 30, now) is True
    assert is_older_than_days("1 жилийн өмнө", "2026-11-28T00:00:00+00:00", 30, now) is True
    assert is_older_than_days("5 долоо хоногийн өмнө", "2026-11-28T00:00:00+00:00", 30, now) is True
    assert is_older_than_days("35 өдрийн өмнө", "2026-11-28T00:00:00+00:00", 30, now) is True

    # Older than 30 days by first_seen_at
    assert is_older_than_days("Өчигдөр", "2026-10-15T00:00:00+00:00", 30, now) is True

    # Still within 30 days
    assert is_older_than_days("Өчигдөр", "2026-11-25T00:00:00+00:00", 30, now) is False
    assert is_older_than_days("3 долоо хоногийн өмнө", "2026-11-10T00:00:00+00:00", 30, now) is False
    assert is_older_than_days("4 долоо хоногийн өмнө", "2026-11-05T00:00:00+00:00", 30, now) is False


def test_archive_monthly_exports_snapshots_and_hides_old_from_active(tmp_path: Path):
    data_dir = tmp_path / "data"
    store = CanonicalStore(data_dir)
    now = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)

    fresh = ListingRecord(
        source="unegui",
        external_id="5001",
        url="https://www.unegui.mn/adv/5001/",
        complex_slug="river-garden",
        complex_name="River Garden",
        deal_type=DealType.RENT,
        title="River Garden 4 өрөө 120м2",
        rooms=4,
        area_sqm=120.0,
        floor=7,
        total_floors=9,
        total_price_mnt=5_500_000,
        price_per_sqm_mnt=45_833,
        published_label="2 өдрийн өмнө",
        first_seen_at="2026-11-27T08:00:00+00:00",
        last_seen_at="2026-11-29T08:00:00+00:00",
        is_active=True,
        unit_fingerprint="river-garden|rent|4r|120sqm|f7",
    )
    stale = ListingRecord(
        source="unegui",
        external_id="4001",
        url="https://www.unegui.mn/adv/4001/",
        complex_slug="river-garden",
        complex_name="River Garden",
        deal_type=DealType.RENT,
        title="River Garden 4 өрөө 125м2 old ad",
        rooms=4,
        area_sqm=125.0,
        floor=4,
        total_floors=9,
        total_price_mnt=6_000_000,
        price_per_sqm_mnt=48_000,
        published_label="1 сарын өмнө",
        first_seen_at="2026-10-15T08:00:00+00:00",
        last_seen_at="2026-10-20T08:00:00+00:00",
        is_active=True,
        unit_fingerprint="river-garden|rent|4r|126sqm|f4",
    )
    store.save_listings({fresh.key: fresh, stale.key: stale})

    stats = archive_monthly_listings(data_dir, max_age_days=30, now_utc=now)
    assert stats["newly_archived"] == 1
    assert stats["total_archived"] == 1
    assert stats["months_written"] == 2
    assert (data_dir / "archive" / "2026-10.jsonl").exists()
    assert (data_dir / "archive" / "2026-11.jsonl").exists()
    assert (data_dir / "archive" / "monthly_summary.csv").exists()

    # Verify SQLite hides stale ad from active shortlist but preserves it in monthly history
    db_path = build_sqlite_db(data_dir, max_age_days=30, now_utc=now)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        active = conn.execute("SELECT external_id FROM v_family_shortlist").fetchall()
        assert [r["external_id"] for r in active] == ["5001"]

        hist = conn.execute("SELECT month, median_total_mnt FROM v_monthly_price_history ORDER BY month").fetchall()
        assert [(r["month"], r["median_total_mnt"]) for r in hist] == [
            ("2026-10", 6_000_000),
            ("2026-11", 5_500_000),
        ]
    finally:
        conn.close()
