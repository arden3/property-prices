"""Monthly archiving and 30-day staleness expiry for historical price reference."""

from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Optional

from ub_prices.dedupe import assign_property_clusters
from ub_prices.models import ListingRecord
from ub_prices.storage.store import CanonicalStore

# Mongolian published_label patterns indicating an ad is >= 1 month old
_MONTH_OR_YEAR_RE = re.compile(
    r"(?:сарын\s*өмнө|жилийн\s*өмнө)",
    flags=re.IGNORECASE | re.UNICODE,
)
_WEEKS_AGO_RE = re.compile(
    r"^\s*(\d+)\s*долоо\s*хоногийн\s*өмнө",
    flags=re.IGNORECASE | re.UNICODE,
)
_DAYS_AGO_RE = re.compile(
    r"^\s*(\d+)\s*өдрийн\s*өмнө",
    flags=re.IGNORECASE | re.UNICODE,
)

MONTHLY_SUMMARY_FIELDS = [
    "month",
    "complex_slug",
    "complex_name",
    "deal_type",
    "unique_units",
    "median_total_mnt",
    "median_sqm_mnt",
    "min_total_mnt",
    "max_total_mnt",
]


def is_older_than_days(
    published_label: str,
    first_seen_at: str,
    max_age_days: int = 30,
    now_utc: Optional[datetime] = None,
) -> bool:
    """Return True if a listing is older than `max_age_days` (default 30d / ~1 month)."""
    pub = (published_label or "").strip()
    if pub:
        if _MONTH_OR_YEAR_RE.search(pub):
            return True
        mw = _WEEKS_AGO_RE.search(pub)
        if mw and int(mw.group(1)) * 7 > max_age_days:
            return True
        md = _DAYS_AGO_RE.search(pub)
        if md and int(md.group(1)) > max_age_days:
            return True

    if first_seen_at:
        now = now_utc or datetime.now(timezone.utc)
        cutoff = (now - timedelta(days=max_age_days)).replace(microsecond=0).isoformat()
        if first_seen_at < cutoff:
            return True

    return False


def archive_monthly_listings(
    data_dir: Path,
    max_age_days: int = 30,
    now_utc: Optional[datetime] = None,
) -> dict[str, int]:
    """Archive ads older than `max_age_days` and export monthly JSONL + CSV price snapshots.

    All listings remain in canonical storage and under `data/archive/YYYY-MM.jsonl` for
    long-term historical price reference, while expired listings are deactivated so they
    no longer appear on the active dashboard feed.
    """
    store = CanonicalStore(data_dir)
    listings = store.load_listings()
    now = now_utc or datetime.now(timezone.utc)

    newly_archived = 0
    total_archived = 0
    for rec in listings.values():
        expired = is_older_than_days(
            rec.published_label,
            rec.first_seen_at,
            max_age_days=max_age_days,
            now_utc=now,
        )
        if expired and rec.is_active:
            rec.is_active = False
            newly_archived += 1
        if not rec.is_active:
            total_archived += 1

    if newly_archived > 0:
        store.save_listings(listings)

    # Export deterministic monthly snapshot files under data/archive/YYYY-MM.jsonl
    archive_dir = data_dir / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)

    by_month: dict[str, list[ListingRecord]] = defaultdict(list)
    for rec in listings.values():
        month = (rec.first_seen_at or now.strftime("%Y-%m"))[:7]
        if len(month) == 7 and month[4] == "-":
            by_month[month].append(rec)

    months_written = 0
    summary_rows: list[dict[str, object]] = []

    for month in sorted(by_month.keys()):
        month_records = sorted(
            by_month[month],
            key=lambda r: (
                r.source,
                int(r.external_id) if r.external_id.isdigit() else 0,
                r.external_id,
            ),
        )
        month_file = archive_dir / f"{month}.jsonl"
        tmp_file = month_file.with_suffix(".jsonl.tmp")
        with tmp_file.open("w", encoding="utf-8", newline="\n") as fh:
            for rec in month_records:
                fh.write(
                    json.dumps(
                        rec.model_dump(mode="json"),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                )
                fh.write("\n")
        tmp_file.replace(month_file)
        months_written += 1

        # Compute deduplicated monthly median prices per (complex_slug, deal_type)
        valid = [r for r in month_records if not r.price_anomaly and r.total_price_mnt is not None]
        clusters = assign_property_clusters(valid)
        best_per_cluster: dict[str, ListingRecord] = {}
        for r in valid:
            cid = clusters.get(r.key, r.unit_fingerprint)
            prev = best_per_cluster.get(cid)
            if prev is None or (r.total_price_mnt or 10**18) < (prev.total_price_mnt or 10**18):
                best_per_cluster[cid] = r

        grouped: dict[tuple[str, str], list[ListingRecord]] = defaultdict(list)
        for r in best_per_cluster.values():
            grouped[(r.complex_slug, r.deal_type.value)].append(r)

        for (slug, deal), items in sorted(grouped.items()):
            totals = [int(x.total_price_mnt) for x in items if x.total_price_mnt is not None]
            sqms = [int(x.price_per_sqm_mnt) for x in items if x.price_per_sqm_mnt is not None]
            summary_rows.append(
                {
                    "month": month,
                    "complex_slug": slug,
                    "complex_name": items[0].complex_name,
                    "deal_type": deal,
                    "unique_units": len(items),
                    "median_total_mnt": int(round(median(totals))) if totals else "",
                    "median_sqm_mnt": int(round(median(sqms))) if sqms else "",
                    "min_total_mnt": min(totals) if totals else "",
                    "max_total_mnt": max(totals) if totals else "",
                }
            )

    summary_path = archive_dir / "monthly_summary.csv"
    tmp_csv = summary_path.with_suffix(".csv.tmp")
    with tmp_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=MONTHLY_SUMMARY_FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in summary_rows:
            writer.writerow(row)
    tmp_csv.replace(summary_path)

    return {
        "newly_archived": newly_archived,
        "total_archived": total_archived,
        "months_written": months_written,
    }
