"""Analytics Engine (Module G).

Compares editing variants A/B/C on our own published Reels using the latest
insight snapshot of each Reel. Only metrics the Graph API actually returned
are used; missing metrics are reported as unavailable. A variant is only
recommended once it has enough samples.
"""
from __future__ import annotations

from statistics import mean, median
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import AccountSnapshot, OwnMedia
from bots.profile_bot.monitor import latest_metrics

METRICS = ["views", "reach", "non_follower_reach", "ig_reels_avg_watch_time", "shares", "saved", "likes",
           "comments", "total_interactions"]
MIN_SAMPLES = 3


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def media_rows(session: Session) -> list[dict[str, Any]]:
    rows = []
    for m in session.scalars(select(OwnMedia).where(OwnMedia.media_product_type == "REELS")):
        met = latest_metrics(session, m)
        reach = _num(met.get("reach"))
        row = {"ig_media_id": m.ig_media_id, "permalink": m.permalink, "variant": m.variant,
               "posted_at": m.posted_at.isoformat() if m.posted_at else None}
        for k in METRICS:
            row[k] = _num(met.get(k))
        inter = sum(x for x in (row["likes"], row["comments"], row["shares"], row["saved"]) if x is not None)
        row["engagement_per_reach"] = round(inter / reach, 4) if reach else None
        row["shares_saves_per_reach"] = (round(((row["shares"] or 0) + (row["saved"] or 0)) / reach, 4)
                                         if reach and (row["shares"] is not None or row["saved"] is not None) else None)
        rows.append(row)
    return rows


def compare_variants(session: Session) -> dict[str, Any]:
    rows = media_rows(session)
    out: dict[str, Any] = {"variants": {}, "untagged_reels": sum(1 for r in rows if not r["variant"])}
    for v in "ABC":
        vr = [r for r in rows if r["variant"] == v]
        stats: dict[str, Any] = {"samples": len(vr)}
        for k in METRICS + ["engagement_per_reach", "shares_saves_per_reach"]:
            vals = [r[k] for r in vr if r[k] is not None]
            stats[k] = {"median": round(median(vals), 4) if vals else None, "mean": round(mean(vals), 4) if vals else None,
                        "n": len(vals)}
        out["variants"][v] = stats
    out["recommendation"] = recommend(out["variants"])
    return out


def recommend(variants: dict[str, Any]) -> dict[str, Any]:
    eligible = {v: s for v, s in variants.items() if s["samples"] >= MIN_SAMPLES}
    if len(eligible) < 2:
        return {"decision": "insufficient_data",
                "message": f"Need >= {MIN_SAMPLES} published Reels for at least two variants before comparing.",
                "samples": {v: s["samples"] for v, s in variants.items()}}

    def composite(s: dict[str, Any]) -> float | None:
        parts = []
        for key, w in (("shares_saves_per_reach", 0.4), ("engagement_per_reach", 0.3), ("ig_reels_avg_watch_time", 0.3)):
            vals = [x[key]["median"] for x in eligible.values() if x[key]["median"] is not None]
            if s[key]["median"] is not None and vals and max(vals) > 0:
                parts.append((w, s[key]["median"] / max(vals)))
        if not parts:
            return None
        return sum(w * x for w, x in parts) / sum(w for w, _ in parts)

    scores = {v: composite(s) for v, s in eligible.items()}
    scored = {v: sc for v, sc in scores.items() if sc is not None}
    if not scored:
        return {"decision": "insufficient_data", "message": "Insight metrics unavailable for comparison."}
    best = max(scored, key=scored.get)
    return {"decision": "produce_more", "variant": best, "scores": {v: round(s, 3) for v, s in scored.items()},
            "message": f"Variant {best} leads on saves/shares, engagement and watch time per reach. "
                       "Shift more production to it and keep ~20% on the others to keep testing."}


def account_summary(session: Session) -> dict[str, Any]:
    snaps = list(session.scalars(select(AccountSnapshot).order_by(AccountSnapshot.captured_at)))
    if not snaps:
        return {"followers": None, "follower_change": None, "profile_views": None, "reach": None,
                "follower_conversion": None, "snapshots": 0, "unavailable": []}
    first, last = snaps[0], snaps[-1]
    change = (last.followers_count - first.followers_count) if (first.followers_count is not None and last.followers_count is not None) else None
    ins = last.insights or {}
    reach = _num(ins.get("reach"))
    follows = ins.get("follows_and_unfollows")
    follows_n = _num(follows.get("follows") if isinstance(follows, dict) else follows)
    return {"followers": last.followers_count, "follower_change": change, "snapshots": len(snaps),
            "profile_views": ins.get("profile_views"), "reach": ins.get("reach"),
            "follower_conversion": round(follows_n / reach, 5) if (follows_n is not None and reach) else None,
            "unavailable": ins.get("_unavailable", [])}


def competitor_benchmark(session: Session) -> dict[str, Any]:
    """Our own Reels vs the reference/competitor accounts, using only
    comparable public-style metrics (engagement per view, views/followers)."""
    from bots.research_bot.competitors import comparison
    rows = media_rows(session)
    acct = account_summary(session)
    ours_ratio = [r["views"] / acct["followers"] for r in rows if r["views"] and acct.get("followers")]
    ours_eng = [((r["likes"] or 0) + (r["comments"] or 0)) / r["views"] for r in rows if r["views"]]
    comps = comparison(session)
    return {
        "ours": {"reels": len(rows), "median_views_to_followers": round(median(ours_ratio), 3) if ours_ratio else None,
                 "median_engagement_rate": round(median(ours_eng), 4) if ours_eng else None},
        "competitors": [{"username": c["username"], "reels_observed": c["reels_observed"],
                         "median_views_to_followers": c["median_views_to_followers"],
                         "median_engagement_rate": c["median_engagement_rate"],
                         "posts_per_week": c["posting"]["posts_per_week"]} for c in comps],
    }
