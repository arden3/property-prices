"""Smart multi-signal property clustering to collapse multi-broker duplicate ads."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from typing import Iterable

from rapidfuzz import fuzz

from ub_prices.models import ListingRecord


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


# Extract phase / block identifiers (e.g. "River Garden 1" vs "2", "Japan Town C1" vs "C3")
_PHASE_RE = re.compile(
    r"(?:river\s*garden|ривер\s*гарден|ривэр\s*гардэн|khan\s*hills|хан\s*хиллс|хан\s*хиллз|хан\s*хилс)"
    r"\s*[-–]?\s*([12])(?:\b|[-–]?р|-?[тд])",
    flags=re.IGNORECASE | re.UNICODE,
)
_BLOCK_RE = re.compile(
    r"\b([cс]\s*[-–]?\s*[1-6]|block\s*[a-z0-9]+|\d{3}\s*-?\s*р\s*байр)\b",
    flags=re.IGNORECASE | re.UNICODE,
)
_AREA_IN_TEXT_RE = re.compile(
    r"(\d{2,3}(?:[.,]\d{1,2})?)\s*(?:м2|м²|мкв|м\.кв|mkv|m2|sqm)",
    flags=re.IGNORECASE | re.UNICODE,
)


def _nfkc_clean(text: str) -> str:
    if not text:
        return ""
    return unicodedata.normalize("NFKC", text).lower()


def _extract_phase_tag(rec: ListingRecord) -> str | None:
    txt = _nfkc_clean(f"{rec.title} {rec.description[:220]}")
    m = _PHASE_RE.search(txt)
    if m:
        return f"phase:{m.group(1)}"
    if rec.complex_slug == "japan-town":
        mb = _BLOCK_RE.search(txt)
        if mb:
            tok = re.sub(r"[\s\-–]+", "", mb.group(1)).replace("с", "c")
            if tok.startswith("c") and len(tok) == 2:
                return f"block:{tok}"
    return None


def _phase_conflict(a: ListingRecord, b: ListingRecord) -> bool:
    pa, pb = _extract_phase_tag(a), _extract_phase_tag(b)
    return bool(pa and pb and pa != pb)


def _window_dirs(rec: ListingRecord) -> set[str]:
    dirs: set[str] = set()
    if rec.faces_south:
        dirs.add("S")
    if rec.faces_west:
        dirs.add("W")
    if rec.faces_east:
        dirs.add("E")
    if rec.faces_north:
        dirs.add("N")
    return dirs


def _windows_conflict(a: ListingRecord, b: ListingRecord) -> bool:
    """Return True only when BOTH ads specify windows AND share zero cardinal directions."""
    da, db = _window_dirs(a), _window_dirs(b)
    if not da or not db:
        return False
    return len(da & db) == 0


def _areas_for(rec: ListingRecord) -> list[float]:
    vals: list[float] = []
    if rec.area_sqm is not None:
        vals.append(rec.area_sqm)
    # Also check description for true area (e.g. feature says 120m2 but desc says 113.5m2)
    txt = _nfkc_clean(rec.description[:300])
    for m in _AREA_IN_TEXT_RE.finditer(txt):
        try:
            v = float(m.group(1).replace(",", "."))
            if 50.0 <= v <= 600.0 and v not in vals:
                vals.append(v)
        except ValueError:
            pass
    return vals


def _min_area_diff(a: ListingRecord, b: ListingRecord) -> float | None:
    aa, bb = _areas_for(a), _areas_for(b)
    if not aa or not bb:
        return None
    return min(abs(x - y) for x in aa for y in bb)


def _price_diff_ratio(a: ListingRecord, b: ListingRecord) -> float | None:
    pa, pb = a.total_price_mnt, b.total_price_mnt
    if not pa or not pb or pa <= 0 or pb <= 0:
        return None
    return abs(pa - pb) / max(pa, pb)


def _are_same_property(a: ListingRecord, b: ListingRecord) -> bool:
    """Decide whether two listings in the same (complex_slug, deal_type) are the same unit."""
    if a.complex_slug != b.complex_slug or a.deal_type != b.deal_type:
        return False

    ad = _min_area_diff(a, b)
    if ad is None:
        return False

    pr = _price_diff_ratio(a, b)
    room_diff = abs(a.rooms - b.rooms) if (a.rooms is not None and b.rooms is not None) else 0
    floor_diff = abs(a.floor - b.floor) if (a.floor is not None and b.floor is not None) else None
    win_conflict = _windows_conflict(a, b)
    phase_conflict = _phase_conflict(a, b)

    # Rule 1 (strongest): Shared photo URL or near-identical copied broker description
    if ad <= 10.0 and room_diff <= 1:
        if a.image_urls and b.image_urls and (set(a.image_urls) & set(b.image_urls)):
            return True
    if ad <= 8.0 and room_diff <= 1 and (pr is None or pr <= 0.15):
        da, db = _nfkc_clean(a.description).strip(), _nfkc_clean(b.description).strip()
        if len(da) >= 45 and len(db) >= 45:
            if fuzz.token_set_ratio(da, db) >= 82.0:
                return True

    # Guard against merging genuinely different blocks/phases or opposite-facing units
    if phase_conflict or win_conflict:
        return False

    # Rule 2: Exact same floor + close area
    # Handles broker price markups (cash vs barter, garage incl/excl, stale higher ad)
    # and 4r vs 5r room-count disagreement (e.g., Seoul Royal 231m² 3/6F, Time Square 11/16F 138/139m²)
    if floor_diff == 0 and ad <= 2.5:
        if room_diff == 0 and (pr is None or pr <= 0.25):
            return True
        if room_diff <= 1 and (pr is None or pr <= 0.22):
            return True

    # Rule 2b: Exact same floor + exact/near-identical price + wider area rounding (net vs gross, e.g. 113 vs 118m²)
    if floor_diff == 0 and ad <= 6.0 and room_diff == 0 and pr is not None and pr <= 0.05:
        return True

    # Rule 3: Broker floor-fudging (±1–2 floors or missing floor), close area, similar price
    # e.g., Marshall Town 5/6F vs 6/6F, Buddha Vista 3/19F vs 5/19F 122m²
    if ad <= 2.5 and room_diff <= 1 and (floor_diff is None or floor_diff <= 2):
        if pr is not None and pr <= 0.06:
            return True
        # Exact same area (<=1m²) & rooms & compatible year_built with moderate price gap (garage/terms diff)
        same_year = (not a.year_built or not b.year_built or abs(a.year_built - b.year_built) <= 1)
        if room_diff == 0 and ad <= 1.0 and same_year and pr is not None and pr <= 0.12:
            return True

    # Rule 4: Wide floor decoy (±3–4 floors) when area is virtually identical & price is virtually identical
    if (
        ad <= 0.6
        and room_diff == 0
        and (floor_diff is None or floor_diff <= 4)
        and pr is not None
        and pr <= 0.025
    ):
        return True

    # Rule 5: Rare large units / duplexes / penthouses (>= 180 m²) with close area & price
    # Duplexes span multiple floors so brokers disagree widely on floor (e.g. 16/18F vs 18/19F)
    max_area = max(a.area_sqm or 0.0, b.area_sqm or 0.0)
    if max_area >= 180.0 and ad <= 5.0 and room_diff <= 1 and pr is not None and pr <= 0.10:
        return True

    return False


def assign_property_clusters(records: Iterable[ListingRecord]) -> dict[tuple[str, str], str]:
    """Compute a deterministic cluster_id per listing key (source, external_id)."""
    by_bucket: dict[tuple[str, str], list[ListingRecord]] = defaultdict(list)
    for rec in records:
        by_bucket[(rec.complex_slug, rec.deal_type.value)].append(rec)

    result: dict[tuple[str, str], str] = {}

    for (slug, deal), group in by_bucket.items():
        # Deterministic order by external_id so cluster IDs are stable across rebuilds
        group.sort(key=lambda r: (r.source, int(r.external_id) if r.external_id.isdigit() else 0, r.external_id))
        n = len(group)
        uf = _UnionFind(n)

        for i in range(n):
            ri = group[i]
            if ri.price_anomaly:
                continue
            for j in range(i + 1, n):
                rj = group[j]
                if rj.price_anomaly:
                    continue
                if _are_same_property(ri, rj):
                    uf.union(i, j)

        # Group indices by root to assign clean readable cluster IDs
        components: dict[int, list[ListingRecord]] = defaultdict(list)
        for idx, rec in enumerate(group):
            components[uf.find(idx)].append(rec)

        for root, members in components.items():
            # Anchor cluster ID to the lowest external_id in the cluster for stability
            anchor = members[0]
            cid = f"{slug}|{deal}|{anchor.external_id}"
            for m in members:
                result[m.key] = cid

    return result
