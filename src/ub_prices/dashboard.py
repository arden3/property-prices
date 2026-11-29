"""Generate a mobile-first, Rent/Buy split HTML dashboard for GitHub Pages."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ub_prices.config import AppConfig
from ub_prices.storage.sqlite_builder import build_sqlite_db


def _load_dashboard_payload(
    config: AppConfig, data_dir: Path, db_path: Path
) -> dict[str, Any]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        latest_run = conn.execute(
            "SELECT * FROM scrape_runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()

        # Collect all active, non-archived broker ads per cluster so cards can show alternate links
        cluster_ads_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ar in conn.execute(
            """
            SELECT cluster_id, external_id, url, total_price_mnt, published_label
            FROM listings
            WHERE is_active = 1 AND is_archived = 0 AND price_anomaly = 0 AND total_price_mnt IS NOT NULL
            ORDER BY total_price_mnt ASC, last_seen_at DESC
            """
        ).fetchall():
            cluster_ads_map[ar["cluster_id"]].append(
                {
                    "id": ar["external_id"],
                    "url": ar["url"],
                    "price": ar["total_price_mnt"],
                    "pub": ar["published_label"] or "",
                }
            )

        dedup_rows: list[dict[str, Any]] = []
        for r in conn.execute(
            """
            SELECT
                source, external_id, url, deal_type, complex_slug, complex_name, zone,
                title, rooms, area_sqm, floor, total_floors, floor_tier,
                year_built, window_facing, faces_south, faces_west,
                parking_status, payment_terms, furnished,
                raw_price_text, start_price_text, start_price_mnt,
                total_price_mnt, price_per_sqm_mnt, price_basis,
                seller_cut_pct, tracked_drop_pct, effective_drop_pct,
                family_score, duplicate_listing_count, member_ids, duplicate_urls,
                cluster_id, unit_fingerprint, first_seen_at, last_seen_at, published_label
            FROM v_family_shortlist
            ORDER BY family_score DESC, total_price_mnt ASC
            """
        ).fetchall():
            item = dict(r)
            raw_mids = item.get("member_ids") or item["external_id"]
            item["member_ids"] = [m for m in str(raw_mids).split(",") if m]
            item["cluster_ads"] = cluster_ads_map.get(item["cluster_id"], [])[:8]
            dedup_rows.append(item)

        raw_active_count = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE is_active = 1 AND is_archived = 0 AND price_anomaly = 0"
        ).fetchone()[0]

        archived_count = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE is_archived = 1 AND price_anomaly = 0"
        ).fetchone()[0]

        rvb_map = {
            r["complex_slug"]: dict(r)
            for r in conn.execute("SELECT * FROM v_rent_vs_buy").fetchall()
        }
        complexes_summary: list[dict[str, Any]] = []
        for c in config.complexes:
            row = rvb_map.get(c.slug, {})
            complexes_summary.append(
                {
                    "slug": c.slug,
                    "name": c.name,
                    "zone": c.zone,
                    "banner_image": c.banner_image,
                    "accent_color": c.accent_color,
                    "sale_units": row.get("sale_units", 0),
                    "sale_median_sqm_mnt": row.get("sale_median_sqm_mnt"),
                    "sale_median_total_mnt": row.get("sale_median_total_mnt"),
                    "rent_units": row.get("rent_units", 0),
                    "median_monthly_rent_mnt": row.get("median_monthly_rent_mnt"),
                    "median_rent_per_sqm_mnt": row.get("median_rent_per_sqm_mnt"),
                    "gross_yield_pct_sqm": row.get("gross_yield_pct_sqm"),
                    "price_to_rent_years": row.get("price_to_rent_years"),
                }
            )

        trend_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    substr(observed_at, 1, 10) AS day,
                    deal_type,
                    COUNT(DISTINCT external_id) AS obs_count,
                    CAST(ROUND(AVG(price_per_sqm_mnt)) AS INTEGER) AS avg_sqm_mnt,
                    CAST(ROUND(AVG(total_price_mnt)) AS INTEGER) AS avg_total_mnt
                FROM price_history
                WHERE price_anomaly = 0 AND total_price_mnt IS NOT NULL
                GROUP BY substr(observed_at, 1, 10), deal_type
                ORDER BY day ASC
                """
            ).fetchall()
        ]

        monthly_history = [
            dict(r)
            for r in conn.execute(
                """
                SELECT month, complex_slug, complex_name, deal_type,
                       unique_units, median_total_mnt, median_sqm_mnt
                FROM v_monthly_price_history
                ORDER BY month DESC, complex_slug ASC, deal_type ASC
                """
            ).fetchall()
        ]
    finally:
        conn.close()

    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "latest_run": dict(latest_run) if latest_run else None,
        "raw_active_count": raw_active_count,
        "dedup_active_count": len(dedup_rows),
        "archived_count": archived_count,
        "complexes": complexes_summary,
        "listings": dedup_rows,
        "trends": trend_rows,
        "monthly_history": monthly_history,
    }


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <title>Ulaanbaatar Family Apartment Finder — Rent &amp; Buy</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Noto+Sans:wght@400..900&display=swap" rel="stylesheet" />
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
  <style>
    :root {
      --bg: #f3f4f8;
      --surface: #ffffff;
      --surface-soft: #f8fafc;
      --border: #e2e8f0;
      --text: #1e293b;
      --muted: #64748b;
      --rent: #4f46e5;
      --rent-dark: #3730a3;
      --rent-soft: #e0e7ff;
      --buy: #d97706;
      --buy-dark: #b45309;
      --buy-soft: #fef3c7;
      --indigo: #4f46e5;
      --indigo-soft: #e0e7ff;
      --green: #15803d;
      --green-soft: #dcfce7;
      --rose: #be123c;
      --rose-soft: #ffe4e6;
      --radius: 15px;
      --shadow: 0 2px 10px rgba(15, 23, 42, 0.06);
      --shadow-hover: 0 8px 22px rgba(15, 23, 42, 0.12);
    }
    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    body, button, input, select, textarea {
      font-family: "Noto Sans", "Segoe UI", system-ui, -apple-system, sans-serif;
    }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      line-height: 1.42;
      min-height: 100vh;
      -webkit-font-smoothing: antialiased;
      padding-bottom: 84px;
    }

    /* COMPACT STICKY TOP BAR (2 slim rows max so listings appear immediately on phones!) */
    .topbar {
      position: sticky;
      top: 0;
      z-index: 40;
      background: rgba(255, 255, 255, 0.96);
      backdrop-filter: blur(12px);
      border-bottom: 1px solid var(--border);
      box-shadow: 0 2px 12px rgba(15, 23, 42, 0.06);
    }
    .topbar-inner {
      max-width: 1280px;
      margin: 0 auto;
      padding: 8px 12px;
      display: flex;
      flex-direction: column;
      gap: 7px;
    }
    .top-row-1 {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }
    .brand-mini {
      display: none;
      align-items: center;
      gap: 8px;
      font-weight: 800;
      font-size: 0.98rem;
      color: #312e81;
      letter-spacing: -0.02em;
      white-space: nowrap;
    }
    .brand-dot {
      width: 10px;
      height: 10px;
      border-radius: 999px;
      background: linear-gradient(135deg, #4f46e5, #7c3aed);
      flex-shrink: 0;
    }
    .seg-switch {
      display: flex;
      background: #eef2ff;
      padding: 3px;
      border-radius: 12px;
      gap: 3px;
      flex: 1;
      max-width: 390px;
    }
    .seg-btn {
      flex: 1;
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      padding: 7px 10px;
      border: none;
      border-radius: 9px;
      background: transparent;
      color: #475569;
      font-size: 0.88rem;
      font-weight: 800;
      cursor: pointer;
      transition: all 0.15s ease;
      white-space: nowrap;
    }
    .seg-btn .cnt {
      font-size: 0.72rem;
      font-weight: 750;
      padding: 1px 6px;
      border-radius: 999px;
      background: rgba(15, 23, 42, 0.08);
      color: #475569;
    }
    .seg-btn.active-rent {
      background: linear-gradient(135deg, #4338ca, #6366f1);
      color: #fff;
      box-shadow: 0 2px 6px rgba(67, 56, 202, 0.28);
    }
    .seg-btn.active-rent .cnt { background: rgba(255,255,255,0.22); color: #fff; }
    .seg-btn.active-buy {
      background: linear-gradient(135deg, #d97706, #f59e0b);
      color: #fff;
      box-shadow: 0 2px 6px rgba(217, 119, 6, 0.28);
    }
    .seg-btn.active-buy .cnt { background: rgba(255,255,255,0.22); color: #fff; }

    .top-actions {
      display: flex;
      align-items: center;
      gap: 6px;
      flex-shrink: 0;
    }
    .icon-btn {
      position: relative;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 5px;
      height: 36px;
      padding: 0 10px;
      border-radius: 10px;
      border: 1.5px solid var(--border);
      background: var(--surface);
      color: var(--text);
      font-size: 0.82rem;
      font-weight: 700;
      cursor: pointer;
      transition: all 0.14s ease;
      white-space: nowrap;
    }
    .icon-btn:hover { border-color: #cbd5e1; background: #f8fafc; }
    .icon-btn.active-compare {
      background: linear-gradient(135deg, #5b21b6, #7c3aed);
      border-color: #5b21b6;
      color: #fff;
    }
    .icon-btn .lbl { display: none; }
    .badge-dot {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-width: 18px;
      height: 18px;
      padding: 0 5px;
      border-radius: 999px;
      background: #4f46e5;
      color: #fff;
      font-size: 0.7rem;
      font-weight: 800;
    }

    /* Row 2: Single horizontally-scrollable quick-pill bar */
    .quick-row {
      display: flex;
      align-items: center;
      gap: 6px;
      overflow-x: auto;
      scrollbar-width: none;
      -ms-overflow-style: none;
      padding-bottom: 1px;
    }
    .quick-row::-webkit-scrollbar { display: none; }
    .q-pill {
      flex-shrink: 0;
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 6px 11px;
      border-radius: 999px;
      border: 1.5px solid var(--border);
      background: var(--surface-soft);
      color: var(--text);
      font-size: 0.8rem;
      font-weight: 700;
      cursor: pointer;
      user-select: none;
      transition: all 0.14s ease;
    }
    .q-pill .q-cnt {
      font-size: 0.72rem;
      font-weight: 800;
      padding: 0 6px;
      border-radius: 999px;
      background: #e2e8f0;
      color: #334155;
    }
    .q-pill.on {
      background: var(--indigo-soft);
      border-color: var(--indigo);
      color: #312e81;
    }
    .q-pill.on .q-cnt { background: #4f46e5; color: #fff; }
    .q-pill.q-new.on {
      background: linear-gradient(135deg, #4f46e5, #7c3aed);
      border-color: #4f46e5;
      color: #fff;
    }
    .q-pill.q-new.on .q-cnt { background: rgba(255,255,255,0.25); color: #fff; }
    .q-pill.q-fav.on {
      background: #ffe4e6;
      border-color: #e11d48;
      color: #9f1239;
    }
    .q-pill.q-fav.on .q-cnt { background: #e11d48; color: #fff; }

    /* Main Container */
    .container {
      max-width: 1280px;
      margin: 0 auto;
      padding: 10px 12px 32px;
    }

    /* Slim Status Strip right above first listing card */
    .status-strip {
      display: flex;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 10px;
      font-size: 0.8rem;
      color: var(--muted);
    }
    .status-left {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 6px;
    }
    .active-tag {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      background: #eef2ff;
      color: #3730a3;
      padding: 2px 8px;
      border-radius: 999px;
      font-weight: 700;
      font-size: 0.74rem;
      cursor: pointer;
    }
    .mark-seen-btn {
      border: 1px solid #c7d2fe;
      background: #eef2ff;
      color: #3730a3;
      border-radius: 999px;
      padding: 4px 10px;
      font-size: 0.75rem;
      font-weight: 700;
      cursor: pointer;
      white-space: nowrap;
    }
    .mark-seen-btn:hover { background: #e0e7ff; }

    /* Apartment Cards Grid */
    .listing-cards {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(310px, 1fr));
      gap: 12px;
      margin-bottom: 18px;
    }
    .l-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      overflow: hidden;
      box-shadow: var(--shadow);
      display: flex;
      flex-direction: column;
      transition: transform 0.16s ease, box-shadow 0.16s ease;
    }
    .l-card:hover { transform: translateY(-2px); box-shadow: var(--shadow-hover); }
    .l-card.was-opened { border-color: #cbd5e1; }

    /* Clickable Photo Banner + Floating Heart Button */
    .c-banner-wrap {
      position: relative;
      height: 92px;
      width: 100%;
      overflow: hidden;
    }
    .c-banner-link {
      position: relative;
      display: flex;
      align-items: flex-end;
      justify-content: space-between;
      height: 100%;
      width: 100%;
      padding: 10px 12px;
      color: #fff;
      text-decoration: none;
      background-size: cover;
      background-position: center;
      cursor: pointer;
      transition: transform 0.25s ease;
    }
    .c-banner-wrap:hover .c-banner-link { transform: scale(1.025); }
    .c-banner-link::before {
      content: "";
      position: absolute;
      inset: 0;
      background: linear-gradient(180deg, rgba(15,23,42,0.16) 0%, rgba(15,23,42,0.78) 100%);
    }
    .c-banner-link > * { position: relative; z-index: 1; }
    .c-banner-name {
      font-weight: 800;
      font-size: 1.02rem;
      line-height: 1.15;
      text-shadow: 0 1px 4px rgba(0,0,0,0.6);
    }
    .c-banner-zone {
      font-size: 0.72rem;
      color: rgba(255,255,255,0.9);
      text-shadow: 0 1px 3px rgba(0,0,0,0.5);
    }
    .score-pill {
      font-weight: 750;
      font-size: 0.73rem;
      color: #fff;
      background: rgba(67, 56, 202, 0.92);
      border: 1px solid rgba(255,255,255,0.35);
      padding: 3px 8px;
      border-radius: 999px;
      backdrop-filter: blur(4px);
      white-space: nowrap;
    }
    .fav-btn {
      position: absolute;
      top: 8px;
      right: 8px;
      z-index: 3;
      width: 32px;
      height: 32px;
      border-radius: 999px;
      border: 1px solid rgba(255,255,255,0.45);
      background: rgba(15, 23, 42, 0.42);
      backdrop-filter: blur(6px);
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.95rem;
      cursor: pointer;
      transition: transform 0.14s ease, background 0.14s ease;
    }
    .fav-btn:hover { transform: scale(1.08); background: rgba(15, 23, 42, 0.62); }
    .fav-btn.on { background: rgba(255, 255, 255, 0.94); border-color: #fda4af; }
    .photo-tap-hint {
      position: absolute;
      top: 9px;
      left: 10px;
      z-index: 2;
      font-size: 0.68rem;
      font-weight: 700;
      color: rgba(255,255,255,0.92);
      background: rgba(15, 23, 42, 0.45);
      backdrop-filter: blur(4px);
      padding: 2px 7px;
      border-radius: 999px;
      pointer-events: none;
    }

    .l-body {
      padding: 11px 13px 13px;
      display: flex;
      flex-direction: column;
      gap: 8px;
      flex: 1;
    }
    .l-price-row {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 8px;
    }
    .l-price {
      font-weight: 850;
      font-size: 1.28rem;
      letter-spacing: -0.02em;
    }
    .l-price.rent-col { color: var(--rent-dark); }
    .l-price.buy-col { color: var(--buy-dark); }
    .l-sqm { font-size: 0.8rem; font-weight: 650; color: var(--muted); }
    .l-specs {
      display: flex;
      flex-wrap: wrap;
      gap: 5px;
      font-size: 0.84rem;
      color: #334155;
      background: #f8fafc;
      border-radius: 9px;
      padding: 6px 9px;
      border: 1px solid #f1f5f9;
    }
    .badges-wrap { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; }
    .badge {
      display: inline-flex;
      align-items: center;
      gap: 3px;
      padding: 2.5px 8px;
      border-radius: 999px;
      font-size: 0.72rem;
      font-weight: 700;
    }
    .b-good { background: var(--green-soft); color: var(--green); }
    .b-new { background: linear-gradient(135deg, #4f46e5, #7c3aed); color: #ffffff; }
    .b-seen { background: #e2e8f0; color: #475569; }
    .b-sun { background: #fef9c3; color: #854d0e; }
    .b-cut { background: var(--rose-soft); color: var(--rose); }
    .b-neutral { background: #f1f5f9; color: #475569; }
    .b-dups-btn {
      border: 1px solid #cbd5e1;
      background: #f8fafc;
      color: #334155;
      cursor: pointer;
    }
    .b-dups-btn:hover { background: #e2e8f0; }

    /* Collapsible alternate broker links inside clustered card */
    .dups-drawer {
      background: #f8fafc;
      border: 1px solid var(--border);
      border-radius: 9px;
      padding: 7px 9px;
      font-size: 0.76rem;
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .dups-drawer a {
      display: flex;
      justify-content: space-between;
      text-decoration: none;
      color: #3730a3;
      padding: 3px 4px;
      border-radius: 6px;
      font-weight: 600;
    }
    .dups-drawer a:hover { background: #eef2ff; }

    .l-title {
      font-size: 0.82rem;
      color: var(--muted);
      display: -webkit-box;
      -webkit-line-clamp: 2;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }
    .l-footer {
      margin-top: auto;
      padding-top: 6px;
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .l-meta-row {
      display: flex;
      justify-content: space-between;
      font-size: 0.74rem;
      color: var(--muted);
    }
    .btn-cta {
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 7px;
      width: 100%;
      text-decoration: none;
      padding: 9px 12px;
      border-radius: 10px;
      font-weight: 750;
      font-size: 0.86rem;
      color: #fff;
      transition: transform 0.12s ease, filter 0.12s ease;
      box-shadow: 0 2px 6px rgba(15, 23, 42, 0.14);
    }
    .btn-cta:hover { filter: brightness(1.06); transform: translateY(-1px); }
    .btn-cta.rent-btn { background: linear-gradient(135deg, #4338ca, #6366f1); }
    .btn-cta.buy-btn { background: linear-gradient(135deg, #d97706, #f59e0b); }

    /* Overpriced Hidden Drawer */
    .overpriced-bar {
      margin: 6px 0 18px;
      padding: 11px 14px;
      background: var(--surface);
      border: 1px dashed #cbd5e1;
      border-radius: 12px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
    }
    .overpriced-link {
      background: none;
      border: none;
      padding: 0;
      font-size: 0.86rem;
      font-weight: 750;
      color: var(--indigo);
      cursor: pointer;
      text-decoration: underline;
      text-underline-offset: 3px;
    }
    .overpriced-section {
      margin-bottom: 20px;
      padding: 14px;
      background: #f8fafc;
      border: 1px solid var(--border);
      border-radius: var(--radius);
    }
    .overpriced-section h3 { margin: 0 0 10px; font-size: 0.92rem; color: var(--muted); }

    /* UNOBTRUSIVE FLOATING FILTER PILL & BACK-TO-TOP */
    .fab-stack {
      position: fixed;
      right: 14px;
      bottom: max(16px, env(safe-area-inset-bottom));
      z-index: 45;
      display: flex;
      align-items: center;
      gap: 8px;
    }
    .fab-top {
      width: 42px;
      height: 42px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: rgba(255, 255, 255, 0.94);
      color: var(--text);
      font-size: 1.05rem;
      font-weight: 800;
      box-shadow: 0 4px 16px rgba(15, 23, 42, 0.14);
      cursor: pointer;
      display: none;
      align-items: center;
      justify-content: center;
    }
    .fab-top.visible { display: flex; }
    .fab-filter {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      height: 44px;
      padding: 0 16px;
      border-radius: 999px;
      border: none;
      background: linear-gradient(135deg, #312e81, #4f46e5);
      color: #fff;
      font-size: 0.86rem;
      font-weight: 750;
      box-shadow: 0 6px 20px rgba(49, 46, 129, 0.34);
      cursor: pointer;
      transition: transform 0.14s ease;
    }
    .fab-filter:active { transform: scale(0.96); }
    .fab-badge {
      background: #f59e0b;
      color: #fff;
      border-radius: 999px;
      min-width: 19px;
      height: 19px;
      padding: 0 5px;
      font-size: 0.72rem;
      font-weight: 800;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }

    /* SLIDE-UP FILTER & COMPLEX SHEET (Bottom sheet on phones, clean side drawer on desktop) */
    .sheet-backdrop {
      position: fixed;
      inset: 0;
      z-index: 60;
      background: rgba(15, 23, 42, 0.45);
      backdrop-filter: blur(3px);
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.2s ease;
    }
    .sheet-backdrop.open { opacity: 1; pointer-events: auto; }
    .filter-sheet {
      position: fixed;
      left: 0;
      right: 0;
      bottom: 0;
      z-index: 65;
      max-height: 86vh;
      background: var(--surface);
      border-radius: 20px 20px 0 0;
      box-shadow: 0 -8px 34px rgba(15, 23, 42, 0.2);
      display: flex;
      flex-direction: column;
      transform: translateY(105%);
      transition: transform 0.24s cubic-bezier(0.22, 1, 0.36, 1);
    }
    .filter-sheet.open { transform: translateY(0); }
    .sheet-handle {
      width: 38px;
      height: 4px;
      border-radius: 999px;
      background: #cbd5e1;
      margin: 9px auto 2px;
      flex-shrink: 0;
    }
    .sheet-header {
      padding: 8px 16px 10px;
      border-bottom: 1px solid var(--border);
      display: flex;
      align-items: center;
      justify-content: space-between;
    }
    .sheet-header h2 { margin: 0; font-size: 1rem; font-weight: 800; }
    .sheet-close {
      width: 32px;
      height: 32px;
      border-radius: 999px;
      border: none;
      background: #f1f5f9;
      color: var(--text);
      font-size: 1.05rem;
      font-weight: 700;
      cursor: pointer;
    }
    .sheet-body {
      padding: 14px 16px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 15px;
    }
    .sheet-footer {
      padding: 11px 16px max(12px, env(safe-area-inset-bottom));
      border-top: 1px solid var(--border);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      background: var(--surface);
    }
    .sheet-lbl {
      font-size: 0.74rem;
      font-weight: 800;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--muted);
      margin-bottom: 7px;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }

    /* Compact 8-Complex Photo Picker inside Filter Sheet */
    .complex-grid {
      display: grid;
      grid-template-columns: repeat(2, 1fr);
      gap: 8px;
    }
    .c-tile {
      position: relative;
      height: 64px;
      border-radius: 11px;
      overflow: hidden;
      cursor: pointer;
      border: 2.5px solid transparent;
      background-size: cover;
      background-position: center;
      transition: transform 0.14s ease, border-color 0.14s ease;
    }
    .c-tile.selected { border-color: #4f46e5; box-shadow: 0 0 0 2px rgba(79, 70, 229, 0.35); }
    .c-tile.dimmed { opacity: 0.48; }
    .c-tile-scrim {
      position: absolute;
      inset: 0;
      background: linear-gradient(180deg, rgba(15, 23, 42, 0.18) 0%, rgba(15, 23, 42, 0.82) 100%);
      padding: 6px 8px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      color: #fff;
    }
    .c-tile-name { font-weight: 800; font-size: 0.82rem; line-height: 1.1; }
    .c-tile-stat { font-size: 0.7rem; color: rgba(255,255,255,0.9); font-weight: 600; }

    .room-pills { display: flex; gap: 6px; flex-wrap: wrap; }
    .room-pill {
      flex: 1;
      min-width: 68px;
      padding: 8px 8px;
      border-radius: 10px;
      border: 1.5px solid var(--border);
      background: var(--surface-soft);
      font-size: 0.82rem;
      font-weight: 700;
      cursor: pointer;
      text-align: center;
    }
    .room-pill.on { background: var(--indigo-soft); border-color: var(--indigo); color: #312e81; }

    .two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .field label {
      display: block;
      font-size: 0.72rem;
      font-weight: 750;
      color: var(--muted);
      margin-bottom: 4px;
      text-transform: uppercase;
    }
    .field select, .field input {
      width: 100%;
      padding: 9px 10px;
      border: 1.5px solid var(--border);
      border-radius: 10px;
      background: var(--surface-soft);
      font-size: 0.88rem;
      color: var(--text);
    }
    .btn-primary {
      flex: 1;
      padding: 11px 16px;
      border: none;
      border-radius: 11px;
      background: linear-gradient(135deg, #4338ca, #6366f1);
      color: #fff;
      font-size: 0.9rem;
      font-weight: 800;
      cursor: pointer;
    }
    .btn-ghost {
      padding: 10px 12px;
      border: 1.5px solid var(--border);
      border-radius: 11px;
      background: var(--surface);
      color: var(--muted);
      font-size: 0.82rem;
      font-weight: 700;
      cursor: pointer;
    }
    .sheet-meta {
      font-size: 0.75rem;
      color: var(--muted);
      background: #f8fafc;
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 9px 11px;
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .link-subtle {
      background: none;
      border: none;
      padding: 0;
      color: #4f46e5;
      font-size: 0.76rem;
      font-weight: 700;
      text-decoration: underline;
      cursor: pointer;
      text-align: left;
    }

    /* Market & History View (Charts & Tables) */
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 14px;
      box-shadow: var(--shadow);
      margin-bottom: 14px;
    }
    .card h2 { margin: 0 0 10px; font-size: 0.98rem; font-weight: 800; }
    .charts-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
      gap: 14px;
      margin-bottom: 14px;
    }
    .chart-wrap { position: relative; height: 280px; }
    .table-scroll { overflow-x: auto; -webkit-overflow-scrolling: touch; }
    table { width: 100%; border-collapse: collapse; font-size: 0.84rem; }
    th, td { text-align: left; padding: 8px 8px; border-bottom: 1px solid var(--border); white-space: nowrap; }
    th {
      font-size: 0.7rem;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--muted);
      background: var(--surface-soft);
    }
    th.num, td.num { text-align: right; font-variant-numeric: tabular-nums; }
    tr:hover td { background: #f8fafc; }
    .tbl-btn {
      display: inline-block;
      background: #4f46e5;
      color: #fff;
      text-decoration: none;
      padding: 4px 9px;
      border-radius: 7px;
      font-weight: 700;
      font-size: 0.75rem;
    }
    .empty { text-align: center; color: var(--muted); padding: 34px 16px; font-size: 0.92rem; }
    .hidden { display: none !important; }

    /* Desktop enhancements */
    @media (min-width: 820px) {
      .brand-mini { display: flex; }
      .icon-btn .lbl { display: inline; }
      .topbar-inner { padding: 10px 20px; }
      .container { padding: 14px 20px 44px; }
      .filter-sheet {
        left: auto;
        top: 0;
        bottom: 0;
        width: 410px;
        max-height: 100vh;
        border-radius: 18px 0 0 18px;
        transform: translateX(105%);
      }
      .filter-sheet.open { transform: translateX(0); }
      .sheet-handle { display: none; }
    }
  </style>
</head>
<body>
  <!-- COMPACT 2-ROW STICKY HEADER: Listings appear immediately below! -->
  <header class="topbar">
    <div class="topbar-inner">
      <div class="top-row-1">
        <div class="brand-mini">
          <span class="brand-dot"></span>
          <span>Ulaanbaatar Family Apartment Finder</span>
        </div>

        <div class="seg-switch" role="tablist">
          <button class="seg-btn active-rent" id="btnModeRent" onclick="switchMode('rent')">
            <span>🏠 Rent (Түрээс)</span>
            <span class="cnt" id="cntRent">0</span>
          </button>
          <button class="seg-btn" id="btnModeBuy" onclick="switchMode('sale')">
            <span>🔑 Buy (Зарна)</span>
            <span class="cnt" id="cntBuy">0</span>
          </button>
        </div>

        <div class="top-actions">
          <button class="icon-btn" id="btnModeCompare" onclick="switchMode(state.mode === 'compare' ? state.lastDeal : 'compare')" title="Market Comparison &amp; Monthly History">
            <span>📊</span><span class="lbl">Market</span>
          </button>
          <button class="icon-btn" id="btnTopFilters" onclick="openFilterSheet()" title="Filters &amp; Complexes">
            <span>⚙️</span><span class="lbl">Filters</span>
            <span class="badge-dot hidden" id="topFilterCount">0</span>
          </button>
        </div>
      </div>

      <div class="quick-row" id="quickRow">
        <button class="q-pill q-new" id="pillNew" onclick="toggleQuick('onlyNew')">
          <span>✨ New Only</span>
          <span class="q-cnt" id="cntNew">0</span>
        </button>
        <button class="q-pill q-fav" id="pillFav" onclick="toggleQuick('onlyFav')">
          <span>❤️ Saved</span>
          <span class="q-cnt" id="cntFav">0</span>
        </button>
        <button class="q-pill" id="pillSW" onclick="toggleQuick('southWest')">☀️ S/W Sun</button>
        <button class="q-pill" id="pillPark" onclick="toggleQuick('parking')">🚗 Parking</button>
        <button class="q-pill" id="pillCut" onclick="toggleQuick('priceCut')">📉 Cuts</button>
        <button class="q-pill" id="pillHigh" onclick="toggleQuick('highFloor')">🏢 High</button>
      </div>
    </div>
  </header>

  <main class="container">
    <!-- RENT / BUY FEED VIEW -->
    <section id="viewDeal">
      <div class="status-strip">
        <div class="status-left">
          <span id="resultCount">Loading apartments...</span>
          <span id="activeTags"></span>
        </div>
        <button class="mark-seen-btn hidden" id="btnMarkAllSeen" onclick="markAllSeen()">✓ Mark all seen</button>
      </div>

      <div class="listing-cards" id="listingCards"></div>

      <div id="overpricedBar" class="overpriced-bar hidden">
        <span id="overpricedSummary" style="font-size:0.83rem;color:var(--muted);"></span>
        <button id="btnToggleOverpriced" class="overpriced-link" onclick="toggleOverpriced()">Overpriced units</button>
      </div>
      <div id="overpricedSection" class="overpriced-section hidden">
        <h3 id="overpricedTitle">Overpriced Units</h3>
        <div class="listing-cards" id="overpricedCards" style="margin-bottom:0;"></div>
      </div>
    </section>

    <!-- MARKET COMPARISON & MONTHLY HISTORY VIEW -->
    <section id="viewCompare" class="hidden">
      <div class="card">
        <h2>__COMPLEX_COUNT__-Complex Rent vs. Buy Yield Snapshot (Active ≤ 30 Days)</h2>
        <div class="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Complex</th>
                <th class="num">Rent</th>
                <th class="num">Median Rent/mo</th>
                <th class="num">Sale</th>
                <th class="num">Median Sale ₮/m²</th>
                <th class="num">Gross Yield</th>
                <th class="num">Price / Rent</th>
              </tr>
            </thead>
            <tbody id="rvbBody"></tbody>
          </table>
        </div>
      </div>

      <div class="charts-grid">
        <div class="card">
          <h2>Median Monthly Rent (M ₮) by Complex</h2>
          <div class="chart-wrap"><canvas id="chartRentBar"></canvas></div>
        </div>
        <div class="card">
          <h2>Median Sale (M ₮ / m²) by Complex</h2>
          <div class="chart-wrap"><canvas id="chartSaleBar"></canvas></div>
        </div>
      </div>

      <div class="charts-grid">
        <div class="card">
          <h2>📉 Rent Price Cuts</h2>
          <div class="table-scroll">
            <table>
              <thead><tr><th>Complex</th><th>Unit</th><th class="num">Was</th><th class="num">Now</th><th class="num">Cut</th><th>Ad</th></tr></thead>
              <tbody id="rentCutsBody"></tbody>
            </table>
          </div>
        </div>
        <div class="card">
          <h2>📉 Buy Price Cuts</h2>
          <div class="table-scroll">
            <table>
              <thead><tr><th>Complex</th><th>Unit</th><th class="num">Was</th><th class="num">Now</th><th class="num">Cut</th><th>Ad</th></tr></thead>
              <tbody id="saleCutsBody"></tbody>
            </table>
          </div>
        </div>
      </div>

      <div class="card">
        <h2>🗓️ Monthly Historical Price Reference (Includes Archived &gt;30d Ads)</h2>
        <div class="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Month</th>
                <th>Complex</th>
                <th>Deal</th>
                <th class="num">Units</th>
                <th class="num">Median Price</th>
                <th class="num">Median ₮/m²</th>
              </tr>
            </thead>
            <tbody id="monthlyHistoryBody"></tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <h2>Daily Asking Trend Over Time</h2>
        <div class="chart-wrap"><canvas id="chartTrends"></canvas></div>
      </div>
    </section>
  </main>

  <!-- UNOBTRUSIVE FLOATING MENU CONTROLS -->
  <div class="fab-stack" id="fabStack">
    <button class="fab-top" id="btnScrollTop" onclick="window.scrollTo({top:0,behavior:'smooth'})" aria-label="Scroll to top">↑</button>
    <button class="fab-filter" onclick="openFilterSheet()">
      <span>⚙️ Filters</span>
      <span class="fab-badge hidden" id="fabFilterCount">0</span>
    </button>
  </div>

  <!-- SLIDE-UP / SLIDE-OVER FILTER & COMPLEX DRAWER -->
  <div class="sheet-backdrop" id="sheetBackdrop" onclick="closeFilterSheet()"></div>
  <aside class="filter-sheet" id="filterSheet" aria-label="Filters">
    <div class="sheet-handle"></div>
    <div class="sheet-header">
      <h2>Filters &amp; Complexes</h2>
      <button class="sheet-close" onclick="closeFilterSheet()" aria-label="Close">✕</button>
    </div>

    <div class="sheet-body">
      <div>
        <div class="sheet-lbl">
          <span>Complex (tap photo to filter)</span>
          <button class="link-subtle hidden" id="btnClearComplex" onclick="selectComplex('all')">Show all __COMPLEX_COUNT__</button>
        </div>
        <div class="complex-grid" id="complexGrid"></div>
      </div>

      <div>
        <div class="sheet-lbl"><span>Rooms (өрөө)</span></div>
        <div class="room-pills" id="roomPills">
          <button class="room-pill on" data-rooms="all" onclick="setRooms('all')">All (3–5)</button>
          <button class="room-pill" data-rooms="3" onclick="setRooms('3')">3 өрөө</button>
          <button class="room-pill" data-rooms="4" onclick="setRooms('4')">4 өрөө</button>
          <button class="room-pill" data-rooms="5" onclick="setRooms('5')">5 өрөө</button>
        </div>
      </div>

      <div class="field">
        <label for="fSort">Sort Apartments By</label>
        <select id="fSort">
          <option value="family">Best Family Match (Score)</option>
          <option value="unseen">Unseen / Newest First</option>
          <option value="price_asc">Lowest Price</option>
          <option value="sqm_asc">Lowest ₮/m²</option>
          <option value="cut_desc">Biggest Price Cut %</option>
          <option value="area_desc">Largest Area (m²)</option>
        </select>
      </div>

      <div class="two-col">
        <div class="field">
          <label for="fMinArea">Min Area (m²)</label>
          <input id="fMinArea" type="number" min="60" step="10" placeholder="60" />
        </div>
        <div class="field">
          <label for="fMaxPrice" id="lblMaxPrice">Max Rent (M ₮)</label>
          <input id="fMaxPrice" type="number" min="0" step="1" placeholder="Any" />
        </div>
      </div>

      <div class="field">
        <label for="fSearch">Search Title / Keyword</label>
        <input id="fSearch" type="search" placeholder="e.g. дуплекс, тавилгатай, 2 гараж..." />
      </div>

      <div class="sheet-meta">
        <div id="metaSummary">Loading database info...</div>
        <div style="display:flex;gap:14px;flex-wrap:wrap;">
          <button class="link-subtle" onclick="markAllSeen()">✓ Mark all current ads as seen</button>
          <button class="link-subtle" style="color:#64748b;" onclick="resetSeenHistory()">Reset seen history</button>
        </div>
      </div>
    </div>

    <div class="sheet-footer">
      <button class="btn-ghost" onclick="resetFilters()">Reset</button>
      <button class="btn-primary" id="btnApplySheet" onclick="closeFilterSheet()">Show Apartments</button>
    </div>
  </aside>

  <script>
    const DATA = __DASHBOARD_JSON__;
    const COMPLEX_BY_SLUG = Object.fromEntries(DATA.complexes.map((c) => [c.slug, c]));

    const RENT_OVERPRICED_GT = 6100000;       // > 6.1M ₮/mo
    const SALE_OVERPRICED_GTE = 1200000000;   // >= 1.2B ₮

    const STORAGE_KEY = "ub_family_tracker_v2";
    const SESSION_PROMOTE_MS = 30 * 60 * 1000; // Promote previous visit's ads to "seen" after 30 min gap

    const RECENT_POST_RE = /(өнөөдөр|өчигдөр|цагийн\s*өмнө|минутын\s*өмнө|саяхан|^[1-3]\s*өдрийн\s*өмнө)/i;
    const OLD_POST_RE = /(долоо\s*хоногийн|сарын|жилийн|^[4-9]\s*өдрийн|^\d{2,}\s*өдрийн)/i;

    function isPostedRecently(l) {
      const pub = (l.published_label || "").trim();
      if (pub && RECENT_POST_RE.test(pub)) return true;
      if (pub && OLD_POST_RE.test(pub)) return false;
      if (!l.first_seen_at) return false;
      const ms = Date.parse(l.first_seen_at);
      return !Number.isNaN(ms) && (Date.now() - ms) <= 3 * 24 * 3600 * 1000;
    }

    // --- PER-DEVICE UNSEEN & FAVORITES STATE (localStorage) ---
    function loadUserStore() {
      try {
        const raw = localStorage.getItem(STORAGE_KEY);
        if (raw) {
          const parsed = JSON.parse(raw);
          return {
            seenIds: parsed.seenIds || {},
            seenFps: parsed.seenFps || {},
            sessionIds: parsed.sessionIds || [],
            sessionFps: parsed.sessionFps || [],
            sessionAt: parsed.sessionAt || 0,
            favorites: parsed.favorites || {},
          };
        }
      } catch (_) {}
      return { seenIds: {}, seenFps: {}, sessionIds: [], sessionFps: [], sessionAt: 0, favorites: {} };
    }

    function saveUserStore() {
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(userStore));
      } catch (_) {}
    }

    const userStore = loadUserStore();
    const openedThisVisit = new Set();

    // Initialize unseen tracking cleanly across visits:
    // - Returning visit (>30m since last visit): everything shown on the previous visit becomes "seen",
    //   so ONLY genuinely new listings since last visit are flagged as New!
    // - First-ever visit on this device: baseline-mark ads older than 3 days as seen so New Only
    //   immediately highlights the fresh listings from the last 3 days.
    (function initUnseenSession() {
      const now = Date.now();
      if (!userStore.sessionAt) {
        DATA.listings.forEach((l) => {
          if (!isPostedRecently(l)) {
            (l.member_ids || [l.external_id]).forEach((id) => { userStore.seenIds[id] = now; });
            if (l.cluster_id) userStore.seenIds[l.cluster_id] = now;
            if (l.unit_fingerprint) userStore.seenFps[l.unit_fingerprint] = now;
          }
        });
      } else if (now - userStore.sessionAt >= SESSION_PROMOTE_MS) {
        (userStore.sessionIds || []).forEach((id) => { userStore.seenIds[id] = userStore.sessionAt; });
        (userStore.sessionFps || []).forEach((fp) => { userStore.seenFps[fp] = userStore.sessionAt; });
      }

      // Snapshot current active catalog for the NEXT visit
      const curIds = new Set();
      const curFps = new Set();
      DATA.listings.forEach((l) => {
        (l.member_ids || [l.external_id]).forEach((id) => curIds.add(id));
        if (l.cluster_id) curIds.add(l.cluster_id);
        if (l.unit_fingerprint) curFps.add(l.unit_fingerprint);
      });
      userStore.sessionIds = [...curIds];
      userStore.sessionFps = [...curFps];
      userStore.sessionAt = now;
      saveUserStore();
    })();

    function isUnseen(l) {
      if (l.cluster_id && userStore.seenIds[l.cluster_id]) return false;
      const mids = l.member_ids || [l.external_id];
      for (const id of mids) {
        if (userStore.seenIds[id]) return false;
      }
      if (l.unit_fingerprint && userStore.seenFps[l.unit_fingerprint]) return false;
      return true;
    }

    function markUnitSeen(clusterId) {
      const l = DATA.listings.find((x) => x.cluster_id === clusterId || x.external_id === clusterId);
      if (!l) return;
      const now = Date.now();
      (l.member_ids || [l.external_id]).forEach((id) => { userStore.seenIds[id] = now; });
      if (l.cluster_id) userStore.seenIds[l.cluster_id] = now;
      if (l.unit_fingerprint) userStore.seenFps[l.unit_fingerprint] = now;
      openedThisVisit.add(l.cluster_id);
      saveUserStore();

      // Update card visual subtly without jumping scroll position
      const cardEl = document.querySelector(`[data-cid="${CSS.escape(l.cluster_id)}"]`);
      if (cardEl) {
        cardEl.classList.add("was-opened");
        const nb = cardEl.querySelector(".b-new");
        if (nb) {
          nb.className = "badge b-seen";
          nb.textContent = "✓ Seen";
        }
      }
      updateTopCounts();
    }

    function markAllSeen() {
      const deal = state.mode === "sale" ? "sale" : "rent";
      const now = Date.now();
      DATA.listings.filter((l) => l.deal_type === deal).forEach((l) => {
        (l.member_ids || [l.external_id]).forEach((id) => { userStore.seenIds[id] = now; });
        if (l.cluster_id) userStore.seenIds[l.cluster_id] = now;
        if (l.unit_fingerprint) userStore.seenFps[l.unit_fingerprint] = now;
      });
      saveUserStore();
      renderDealSection();
    }

    function resetSeenHistory() {
      userStore.seenIds = {};
      userStore.seenFps = {};
      openedThisVisit.clear();
      saveUserStore();
      renderDealSection();
    }

    function toggleFav(ev, clusterId) {
      ev.preventDefault();
      ev.stopPropagation();
      if (userStore.favorites[clusterId]) {
        delete userStore.favorites[clusterId];
      } else {
        userStore.favorites[clusterId] = true;
      }
      saveUserStore();
      renderDealSection();
    }

    const state = {
      mode: "rent",      // "rent" | "sale" | "compare"
      lastDeal: "rent",
      complex: "all",
      rooms: "all",
      minArea: "",
      maxPrice: "",
      search: "",
      sort: "family",
      onlyNew: false,
      onlyFav: false,
      southWest: false,
      parking: false,
      highFloor: false,
      priceCut: false,
      showOverpriced: false,
    };

    function isOverpriced(l) {
      if (l.total_price_mnt == null) return false;
      if (l.deal_type === "rent") return l.total_price_mnt > RENT_OVERPRICED_GT;
      return l.total_price_mnt >= SALE_OVERPRICED_GTE;
    }

    const fmtM = (v) => {
      if (v == null) return "—";
      if (v >= 1e9) return (v / 1e9).toFixed(2) + "B ₮";
      if (v >= 1e6) return (v / 1e6).toFixed(1) + "M ₮";
      return v.toLocaleString() + " ₮";
    };
    const fmtSqm = (v) => (v == null ? "—" : (v / 1e6).toFixed(2) + "M ₮/m²");

    function bgStyle(c) {
      const accent = (c && c.accent_color) || "#4f46e5";
      if (c && c.banner_image) {
        return `background-image: url('${c.banner_image}'); background-color: ${accent};`;
      }
      return `background: linear-gradient(135deg, ${accent}, #1e293b);`;
    }

    function updateTopCounts() {
      const rentIn = DATA.listings.filter((l) => l.deal_type === "rent" && !isOverpriced(l));
      const saleIn = DATA.listings.filter((l) => l.deal_type === "sale" && !isOverpriced(l));
      document.getElementById("cntRent").textContent = rentIn.length;
      document.getElementById("cntBuy").textContent = saleIn.length;

      const curDeal = state.mode === "sale" ? "sale" : "rent";
      const pool = DATA.listings.filter((l) => l.deal_type === curDeal && !isOverpriced(l));
      const unseenCnt = pool.filter((l) => isUnseen(l)).length;
      const favCnt = DATA.listings.filter((l) => l.deal_type === curDeal && userStore.favorites[l.cluster_id]).length;

      document.getElementById("cntNew").textContent = unseenCnt;
      document.getElementById("cntFav").textContent = favCnt;
      document.getElementById("btnMarkAllSeen").classList.toggle("hidden", unseenCnt === 0);

      // Count non-default drawer filters for the badge on ⚙️ Filters
      let extraCnt = 0;
      if (state.complex !== "all") extraCnt++;
      if (state.rooms !== "all") extraCnt++;
      if (state.minArea) extraCnt++;
      if (state.maxPrice) extraCnt++;
      if (state.search.trim()) extraCnt++;
      if (state.sort !== "family") extraCnt++;

      ["topFilterCount", "fabFilterCount"].forEach((id) => {
        const el = document.getElementById(id);
        el.textContent = extraCnt;
        el.classList.toggle("hidden", extraCnt === 0);
      });
    }

    function renderComplexPicker() {
      const isRent = state.mode !== "sale";
      document.getElementById("btnClearComplex").classList.toggle("hidden", state.complex === "all");
      document.getElementById("complexGrid").innerHTML = DATA.complexes.map((c) => {
        const cnt = isRent ? c.rent_units : c.sale_units;
        const stat = isRent
          ? (c.median_monthly_rent_mnt ? `${fmtM(c.median_monthly_rent_mnt)}/mo` : "No ads")
          : (c.sale_median_sqm_mnt ? fmtSqm(c.sale_median_sqm_mnt) : "No ads");
        const sel = state.complex === c.slug ? "selected" : (state.complex !== "all" ? "dimmed" : "");
        return `
          <div class="c-tile ${sel}" style="${bgStyle(c)}" onclick="selectComplex('${c.slug}')">
            <div class="c-tile-scrim">
              <div class="c-tile-name">${c.name}</div>
              <div class="c-tile-stat">${cnt} ${cnt === 1 ? "unit" : "units"} · ${stat}</div>
            </div>
          </div>
        `;
      }).join("");
    }

    function getFiltered() {
      const deal = state.mode === "sale" ? "sale" : "rent";
      const q = state.search.trim().toLowerCase();
      return DATA.listings.filter((l) => {
        if (l.deal_type !== deal) return false;
        if (state.complex !== "all" && l.complex_slug !== state.complex) return false;
        if (state.rooms !== "all" && String(l.rooms) !== state.rooms) return false;
        if (state.minArea && (l.area_sqm || 0) < Number(state.minArea)) return false;
        if (state.maxPrice && (l.total_price_mnt || 0) > Number(state.maxPrice) * 1e6) return false;
        if (q && !(l.title.toLowerCase().includes(q) || l.complex_name.toLowerCase().includes(q))) return false;
        if (state.onlyNew && !(isUnseen(l) || openedThisVisit.has(l.cluster_id))) return false;
        if (state.onlyFav && !userStore.favorites[l.cluster_id]) return false;
        if (state.southWest && !(l.faces_south || l.faces_west)) return false;
        if (state.parking && !(l.parking_status === "included" || l.parking_status === "available")) return false;
        if (state.highFloor && l.floor_tier !== "high") return false;
        if (state.priceCut && !(l.effective_drop_pct && l.effective_drop_pct > 0)) return false;
        return true;
      }).sort((a, b) => {
        switch (state.sort) {
          case "unseen":
            return (isUnseen(b) ? 1 : 0) - (isUnseen(a) ? 1 : 0)
              || (b.first_seen_at || "").localeCompare(a.first_seen_at || "");
          case "sqm_asc": return (a.price_per_sqm_mnt || 1e18) - (b.price_per_sqm_mnt || 1e18);
          case "price_asc": return (a.total_price_mnt || 1e18) - (b.total_price_mnt || 1e18);
          case "cut_desc": return (b.effective_drop_pct || 0) - (a.effective_drop_pct || 0);
          case "area_desc": return (b.area_sqm || 0) - (a.area_sqm || 0);
          default:
            return (b.family_score - a.family_score)
              || ((a.price_per_sqm_mnt || 1e18) - (b.price_per_sqm_mnt || 1e18));
        }
      });
    }

    function toggleDups(ev, cid) {
      ev.preventDefault();
      ev.stopPropagation();
      const el = document.getElementById("dups-" + cid.replace(/[^a-zA-Z0-9_-]/g, "_"));
      if (el) el.classList.toggle("hidden");
    }

    function renderCardHtml(l, isRent) {
      const comp = COMPLEX_BY_SLUG[l.complex_slug] || {};
      const floorTxt = l.floor != null
        ? (l.total_floors ? `${l.floor}/${l.total_floors}F` : `${l.floor}F`)
        : "Floor —";
      const unseen = isUnseen(l);
      const isFav = !!userStore.favorites[l.cluster_id];
      const safeCid = l.cluster_id.replace(/'/g, "\\'");
      const domId = "dups-" + l.cluster_id.replace(/[^a-zA-Z0-9_-]/g, "_");

      const newBadge = unseen
        ? `<span class="badge b-new">✨ New</span>`
        : (openedThisVisit.has(l.cluster_id) ? `<span class="badge b-seen">✓ Seen</span>` : "");
      const winBadge = l.window_facing
        ? `<span class="badge ${(l.faces_south || l.faces_west) ? "b-sun" : "b-neutral"}">☀️ ${l.window_facing}</span>`
        : "";
      const parkBadge = l.parking_status === "included"
        ? `<span class="badge b-good">🚗 Parking incl.</span>`
        : (l.parking_status === "available" ? `<span class="badge b-good">🚗 Parking avail.</span>` : "");
      const floorBadge = l.floor_tier === "high" ? `<span class="badge b-good">🏢 High</span>` : "";
      const cutBadge = l.effective_drop_pct > 0
        ? `<span class="badge b-cut">📉 -${l.effective_drop_pct.toFixed(1)}%</span>`
        : "";
      const dupBadge = l.duplicate_listing_count > 1
        ? `<button type="button" class="badge b-dups-btn" onclick="toggleDups(event, '${safeCid}')">👥 ${l.duplicate_listing_count} ads ▾</button>`
        : "";

      const dupsListHtml = (l.duplicate_listing_count > 1 && l.cluster_ads && l.cluster_ads.length > 1)
        ? `<div class="dups-drawer hidden" id="${domId}">
            ${l.cluster_ads.map((ad, idx) => `
              <a href="${ad.url}" target="_blank" rel="noopener" onclick="markUnitSeen('${safeCid}')">
                <span>Ad #${idx + 1} · #${ad.id}${ad.pub ? ` (${ad.pub})` : ""}</span>
                <span>${fmtM(ad.price)}${isRent ? "/mo" : ""} ↗</span>
              </a>
            `).join("")}
          </div>`
        : "";

      const extraSpec = isRent
        ? [l.payment_terms, l.furnished ? l.furnished.replace("_", " ") : ""].filter(Boolean).join(" · ")
        : (l.year_built ? `Built ${l.year_built}` : "");

      return `
        <article class="l-card ${openedThisVisit.has(l.cluster_id) ? "was-opened" : ""}" data-cid="${l.cluster_id}">
          <div class="c-banner-wrap">
            <a class="c-banner-link" href="${l.url}" target="_blank" rel="noopener" onclick="markUnitSeen('${safeCid}')" style="${bgStyle(comp)}">
              <div>
                <div class="c-banner-name">${l.complex_name}</div>
                <div class="c-banner-zone">${l.zone || ""}</div>
              </div>
              <span class="score-pill">Match ${l.family_score}/6</span>
            </a>
            <span class="photo-tap-hint">Open on Unegui ↗</span>
            <button type="button" class="fav-btn ${isFav ? "on" : ""}" onclick="toggleFav(event, '${safeCid}')" aria-label="Save favorite">${isFav ? "❤️" : "🤍"}</button>
          </div>
          <div class="l-body">
            <div class="l-price-row">
              <div class="l-price ${isRent ? "rent-col" : "buy-col"}">${fmtM(l.total_price_mnt)}${isRent ? "/mo" : ""}</div>
              <div class="l-sqm">${isRent ? (l.price_per_sqm_mnt ? Math.round(l.price_per_sqm_mnt / 1000) + "k ₮/m²" : "") : fmtSqm(l.price_per_sqm_mnt)}</div>
            </div>
            <div class="l-specs">
              <strong>${l.rooms} өрөө</strong> · <strong>${l.area_sqm} m²</strong> · <span>${floorTxt}</span>${extraSpec ? ` · <span>${extraSpec}</span>` : ""}
            </div>
            <div class="badges-wrap">${newBadge}${winBadge}${parkBadge}${floorBadge}${cutBadge}${dupBadge}</div>
            ${dupsListHtml}
            <div class="l-title">${l.title}</div>
            <div class="l-footer">
              <div class="l-meta-row">
                <span>${l.published_label || l.first_seen_at.slice(0, 10)}</span>
                <span>ID #${l.external_id}</span>
              </div>
              <a class="btn-cta ${isRent ? "rent-btn" : "buy-btn"}" href="${l.url}" target="_blank" rel="noopener" onclick="markUnitSeen('${safeCid}')">
                <span>📷 View Photos &amp; Listing on Unegui ↗</span>
              </a>
            </div>
          </div>
        </article>
      `;
    }

    function renderActiveTags() {
      const tags = [];
      if (state.complex !== "all") {
        const c = COMPLEX_BY_SLUG[state.complex];
        tags.push(`<span class="active-tag" onclick="selectComplex('all')">${c ? c.name : state.complex} ✕</span>`);
      }
      if (state.rooms !== "all") {
        tags.push(`<span class="active-tag" onclick="setRooms('all')">${state.rooms} өрөө ✕</span>`);
      }
      if (state.minArea) {
        tags.push(`<span class="active-tag" onclick="clearField('minArea','fMinArea')">≥ ${state.minArea}m² ✕</span>`);
      }
      if (state.maxPrice) {
        tags.push(`<span class="active-tag" onclick="clearField('maxPrice','fMaxPrice')">≤ ${state.maxPrice}M ✕</span>`);
      }
      if (state.search.trim()) {
        tags.push(`<span class="active-tag" onclick="clearField('search','fSearch')">"${state.search.trim()}" ✕</span>`);
      }
      document.getElementById("activeTags").innerHTML = tags.join(" ");
    }

    function clearField(key, inputId) {
      state[key] = "";
      document.getElementById(inputId).value = "";
      renderDealSection();
    }

    function renderDealSection() {
      const isRent = state.mode !== "sale";
      document.getElementById("lblMaxPrice").textContent = isRent ? "Max Rent (M ₮/mo)" : "Max Total Price (M ₮)";
      document.getElementById("metaSummary").textContent =
        `Updated ${DATA.generated_at} · ${DATA.dedup_active_count} unique active units (from ${DATA.raw_active_count} ads ≤30d) · ${DATA.archived_count} archived for price history.`;

      updateTopCounts();
      renderComplexPicker();
      renderActiveTags();

      const allMatched = getFiltered();
      const inBudget = allMatched.filter((l) => !isOverpriced(l));
      const overpriced = allMatched.filter((l) => isOverpriced(l));
      const capText = isRent ? "≤ 6.1M ₮/mo" : "< 1.2B ₮";
      const overText = isRent ? "> 6.1M ₮/mo" : "≥ 1.2B ₮";

      document.getElementById("resultCount").textContent =
        `${inBudget.length} ${state.onlyNew ? "unseen " : ""}${isRent ? "rentals" : "sales"} (${capText})`;
      document.getElementById("btnApplySheet").textContent = `Show ${inBudget.length} Apartments`;

      const wrap = document.getElementById("listingCards");
      if (!inBudget.length) {
        const msg = state.onlyNew
          ? "You're all caught up! No unseen apartments match your current filters right now."
          : (state.onlyFav
            ? "No saved favorites yet — tap 🤍 on any apartment photo to save it here."
            : `No ${isRent ? "rental" : "sale"} apartments within ${capText} match your filters.`);
        wrap.innerHTML = `<div class="empty" style="grid-column:1/-1;">${msg}</div>`;
      } else {
        wrap.innerHTML = inBudget.map((l) => renderCardHtml(l, isRent)).join("");
      }

      const bar = document.getElementById("overpricedBar");
      const sec = document.getElementById("overpricedSection");
      if (!overpriced.length) {
        bar.classList.add("hidden");
        sec.classList.add("hidden");
        return;
      }
      bar.classList.remove("hidden");
      document.getElementById("overpricedSummary").textContent =
        `${overpriced.length} overpriced ${overpriced.length === 1 ? "unit" : "units"} (${overText}) hidden.`;
      document.getElementById("btnToggleOverpriced").textContent =
        state.showOverpriced ? `Hide overpriced units (${overpriced.length}) ▴` : `Overpriced units (${overpriced.length}) ▾`;
      document.getElementById("overpricedTitle").textContent =
        `Overpriced ${isRent ? "Rentals (> 6.1M ₮/mo)" : "Apartments for Sale (≥ 1.2B ₮)"} — ${overpriced.length}`;
      sec.classList.toggle("hidden", !state.showOverpriced);
      if (state.showOverpriced) {
        document.getElementById("overpricedCards").innerHTML = overpriced.map((l) => renderCardHtml(l, isRent)).join("");
      }
    }

    function toggleOverpriced() {
      state.showOverpriced = !state.showOverpriced;
      renderDealSection();
    }

    let compareChartsRendered = false;
    function renderCompareSection() {
      document.getElementById("rvbBody").innerHTML = DATA.complexes.map((c) => `
        <tr>
          <td><span style="display:inline-block;width:9px;height:9px;border-radius:99px;background:${c.accent_color};margin-right:6px;"></span><strong>${c.name}</strong></td>
          <td class="num">${c.rent_units}</td>
          <td class="num">${fmtM(c.median_monthly_rent_mnt)}</td>
          <td class="num">${c.sale_units}</td>
          <td class="num">${fmtSqm(c.sale_median_sqm_mnt)}</td>
          <td class="num"><strong>${c.gross_yield_pct_sqm != null ? c.gross_yield_pct_sqm.toFixed(1) + "%" : "—"}</strong></td>
          <td class="num">${c.price_to_rent_years != null ? c.price_to_rent_years.toFixed(1) + " yrs" : "—"}</td>
        </tr>
      `).join("");

      const renderCuts = (deal, tbodyId) => {
        const cuts = DATA.listings
          .filter((l) => l.deal_type === deal && l.effective_drop_pct > 0)
          .sort((a, b) => b.effective_drop_pct - a.effective_drop_pct);
        const body = document.getElementById(tbodyId);
        if (!cuts.length) {
          body.innerHTML = `<tr><td colspan="6" class="empty">No active price cuts yet.</td></tr>`;
          return;
        }
        body.innerHTML = cuts.map((l) => {
          const orig = l.start_price_mnt || Math.round(l.total_price_mnt / (1 - l.effective_drop_pct / 100));
          return `
            <tr>
              <td><strong>${l.complex_name}</strong></td>
              <td>${l.rooms} өрөө · ${l.area_sqm}m²</td>
              <td class="num">${fmtM(orig)}</td>
              <td class="num"><strong>${fmtM(l.total_price_mnt)}</strong></td>
              <td class="num"><span class="badge b-cut">-${l.effective_drop_pct.toFixed(1)}%</span></td>
              <td><a class="tbl-btn" href="${l.url}" target="_blank" rel="noopener">Open ↗</a></td>
            </tr>
          `;
        }).join("");
      };
      renderCuts("rent", "rentCutsBody");
      renderCuts("sale", "saleCutsBody");

      const mhBody = document.getElementById("monthlyHistoryBody");
      if (!DATA.monthly_history || !DATA.monthly_history.length) {
        mhBody.innerHTML = `<tr><td colspan="6" class="empty">Monthly archives build automatically as scans run.</td></tr>`;
      } else {
        mhBody.innerHTML = DATA.monthly_history.map((m) => `
          <tr>
            <td><strong>${m.month}</strong></td>
            <td>${m.complex_name}</td>
            <td><span class="badge ${m.deal_type === "rent" ? "b-new" : "b-sun"}">${m.deal_type === "rent" ? "Rent" : "Buy"}</span></td>
            <td class="num">${m.unique_units}</td>
            <td class="num"><strong>${fmtM(m.median_total_mnt)}${m.deal_type === "rent" ? "/mo" : ""}</strong></td>
            <td class="num">${m.deal_type === "rent" ? (m.median_sqm_mnt ? Math.round(m.median_sqm_mnt / 1000) + "k ₮/m²" : "—") : fmtSqm(m.median_sqm_mnt)}</td>
          </tr>
        `).join("");
      }

      if (!compareChartsRendered && typeof Chart !== "undefined") {
        compareChartsRendered = true;
        const rentC = DATA.complexes.filter((c) => c.median_monthly_rent_mnt);
        new Chart(document.getElementById("chartRentBar"), {
          type: "bar",
          data: {
            labels: rentC.map((c) => c.name),
            datasets: [{
              data: rentC.map((c) => +(c.median_monthly_rent_mnt / 1e6).toFixed(2)),
              backgroundColor: rentC.map((c) => c.accent_color || "#4f46e5"),
              borderRadius: 6,
            }],
          },
          options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { y: { beginAtZero: true } } },
        });

        const saleC = DATA.complexes.filter((c) => c.sale_median_sqm_mnt);
        new Chart(document.getElementById("chartSaleBar"), {
          type: "bar",
          data: {
            labels: saleC.map((c) => c.name),
            datasets: [{
              data: saleC.map((c) => +(c.sale_median_sqm_mnt / 1e6).toFixed(2)),
              backgroundColor: saleC.map((c) => c.accent_color || "#d97706"),
              borderRadius: 6,
            }],
          },
          options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { y: { beginAtZero: true } } },
        });

        const days = [...new Set(DATA.trends.map((t) => t.day))].sort();
        const saleByDay = Object.fromEntries(DATA.trends.filter((t) => t.deal_type === "sale").map((t) => [t.day, +(t.avg_sqm_mnt / 1e6).toFixed(2)]));
        const rentByDay = Object.fromEntries(DATA.trends.filter((t) => t.deal_type === "rent").map((t) => [t.day, +(t.avg_total_mnt / 1e6).toFixed(2)]));
        new Chart(document.getElementById("chartTrends"), {
          type: "line",
          data: {
            labels: days,
            datasets: [
              { label: "Avg Sale (M ₮/m²)", data: days.map((d) => saleByDay[d] ?? null), borderColor: "#d97706", backgroundColor: "#d97706", tension: 0.25 },
              { label: "Avg Rent (M ₮/mo)", data: days.map((d) => rentByDay[d] ?? null), borderColor: "#4f46e5", backgroundColor: "#4f46e5", tension: 0.25 },
            ],
          },
          options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: false } } },
        });
      }
    }

    function switchMode(mode) {
      state.mode = mode;
      if (mode === "rent" || mode === "sale") state.lastDeal = mode;
      state.maxPrice = "";
      state.showOverpriced = false;
      document.getElementById("fMaxPrice").value = "";

      document.getElementById("btnModeRent").className = "seg-btn" + (mode === "rent" ? " active-rent" : "");
      document.getElementById("btnModeBuy").className = "seg-btn" + (mode === "sale" ? " active-buy" : "");
      document.getElementById("btnModeCompare").className = "icon-btn" + (mode === "compare" ? " active-compare" : "");

      const isCompare = mode === "compare";
      document.getElementById("quickRow").classList.toggle("hidden", isCompare);
      document.getElementById("fabStack").classList.toggle("hidden", isCompare);
      document.getElementById("viewDeal").classList.toggle("hidden", isCompare);
      document.getElementById("viewCompare").classList.toggle("hidden", !isCompare);

      if (isCompare) {
        renderCompareSection();
      } else {
        renderDealSection();
      }
      window.scrollTo({ top: 0, behavior: "instant" });
    }

    function toggleQuick(key) {
      state[key] = !state[key];
      const map = { onlyNew: "pillNew", onlyFav: "pillFav", southWest: "pillSW", parking: "pillPark", priceCut: "pillCut", highFloor: "pillHigh" };
      const el = document.getElementById(map[key]);
      if (el) el.classList.toggle("on", state[key]);
      renderDealSection();
    }

    function selectComplex(slug) {
      state.complex = state.complex === slug ? "all" : slug;
      renderDealSection();
    }

    function setRooms(val) {
      state.rooms = val;
      document.querySelectorAll(".room-pill").forEach((b) => b.classList.toggle("on", b.dataset.rooms === val));
      renderDealSection();
    }

    function openFilterSheet() {
      document.getElementById("sheetBackdrop").classList.add("open");
      document.getElementById("filterSheet").classList.add("open");
      document.body.style.overflow = "hidden";
    }

    function closeFilterSheet() {
      document.getElementById("sheetBackdrop").classList.remove("open");
      document.getElementById("filterSheet").classList.remove("open");
      document.body.style.overflow = "";
    }

    function resetFilters() {
      Object.assign(state, {
        complex: "all", rooms: "all", minArea: "", maxPrice: "", search: "", sort: "family",
        onlyNew: false, onlyFav: false, southWest: false, parking: false, highFloor: false, priceCut: false,
      });
      document.getElementById("fMinArea").value = "";
      document.getElementById("fMaxPrice").value = "";
      document.getElementById("fSearch").value = "";
      document.getElementById("fSort").value = "family";
      document.querySelectorAll(".q-pill").forEach((p) => p.classList.remove("on"));
      document.querySelectorAll(".room-pill").forEach((b) => b.classList.toggle("on", b.dataset.rooms === "all"));
      renderDealSection();
    }

    // Bind drawer controls
    document.getElementById("fSort").addEventListener("change", (e) => { state.sort = e.target.value; renderDealSection(); });
    document.getElementById("fMinArea").addEventListener("input", (e) => { state.minArea = e.target.value; renderDealSection(); });
    document.getElementById("fMaxPrice").addEventListener("input", (e) => { state.maxPrice = e.target.value; renderDealSection(); });
    document.getElementById("fSearch").addEventListener("input", (e) => { state.search = e.target.value; renderDealSection(); });

    // Show floating back-to-top button once user scrolls down
    window.addEventListener("scroll", () => {
      document.getElementById("btnScrollTop").classList.toggle("visible", window.scrollY > 360);
    }, { passive: true });

    // Default to Rent section immediately
    switchMode("rent");
  </script>
</body>
</html>
"""


def generate_dashboard(
    config: AppConfig,
    data_dir: Path,
    output_path: Path,
    db_path: Optional[Path] = None,
) -> Path:
    """Compile interactive self-contained HTML dashboard at docs/index.html."""
    target_db = db_path or (data_dir / "ub_prices.db")
    if not target_db.exists():
        build_sqlite_db(data_dir, target_db)

    payload = _load_dashboard_payload(config, data_dir, target_db)
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = HTML_TEMPLATE.replace("__DASHBOARD_JSON__", safe_json).replace(
        "__COMPLEX_COUNT__", str(len(config.complexes))
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html, encoding="utf-8")
    return output_path
