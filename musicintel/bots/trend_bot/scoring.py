"""Viral Potential Score.

Design rules:
* Raw views are NEVER a component. Views only enter through ratios
  (views/followers, engagement/views, growth between snapshots,
  outperformance vs the creator's own baseline).
* A component with no data is dropped and the remaining weights are
  re-normalised; ``confidence`` reports how much of the total weight had
  data. Missing data is never treated as zero or as good.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from statistics import median
from typing import Iterable

from app.core.config import load_json_config


def _cfg() -> dict:
    return load_json_config("scoring")


def safe_ratio(num: float | None, den: float | None) -> float | None:
    if num is None or den is None or den <= 0:
        return None
    return num / den


def views_to_followers(views: int | None, followers: int | None) -> float | None:
    r = safe_ratio(views, followers)
    return round(r, 4) if r is not None else None


def engagement_rate(likes: int | None, comments: int | None, views: int | None) -> float | None:
    if views is None or views <= 0 or (likes is None and comments is None):
        return None
    return round(((likes or 0) + (comments or 0)) / views, 5)


def log_saturate(x: float | None, saturation: float) -> float | None:
    """Map [0, inf) -> [0, 1] on a log scale; ``saturation`` maps to 1."""
    if x is None:
        return None
    if x <= 0:
        return 0.0
    return min(1.0, math.log1p(x) / math.log1p(saturation))


def linear_saturate(x: float | None, saturation: float) -> float | None:
    if x is None:
        return None
    return max(0.0, min(1.0, x / saturation))


def growth_rate(snapshots: Iterable[tuple[float, int | None]]) -> float | None:
    """Relative view growth per day between first and last snapshot.
    ``snapshots`` = [(timestamp_seconds, views), ...]."""
    pts = sorted((t, v) for t, v in snapshots if v is not None)
    if len(pts) < 2:
        return None
    (t0, v0), (t1, v1) = pts[0], pts[-1]
    days = (t1 - t0) / 86400
    if days < 0.04 or v0 <= 0:  # < ~1 hour apart or no base
        return None
    return round(((v1 - v0) / v0) / days, 4)


def outperformance(views: int | None, creator_history_views: Iterable[int | None], min_history: int = 3) -> float | None:
    """How many times above the creator's own median this Reel performs."""
    hist = [v for v in creator_history_views if v is not None and v > 0]
    if views is None or len(hist) < min_history:
        return None
    base = median(hist)
    return round(views / base, 3) if base > 0 else None


@dataclass
class ScoreResult:
    score: float | None
    confidence: float
    components: dict[str, float | None] = field(default_factory=dict)
    inputs: dict[str, float | None] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"score": self.score, "confidence": self.confidence,
                "components": self.components, "inputs": self.inputs}


def weighted(components: dict[str, float | None], weights: dict[str, float]) -> tuple[float | None, float]:
    total_w = sum(weights.values())
    avail = {k: v for k, v in components.items() if v is not None and k in weights}
    w_avail = sum(weights[k] for k in avail)
    if w_avail <= 0:
        return None, 0.0
    score = sum(weights[k] * v for k, v in avail.items()) / w_avail
    return round(100 * score, 1), round(w_avail / total_w, 3)


def viral_potential(*, views: int | None, followers: int | None, likes: int | None, comments: int | None,
                    growth: float | None = None, relevance: float | None = None,
                    reference_similarity: float | None = None, outperf: float | None = None) -> ScoreResult:
    cfg = _cfg()
    ratio = views_to_followers(views, followers)
    eng = engagement_rate(likes, comments, views)
    floor = cfg.get("min_followers_for_ratio", 0)
    scoring_ratio = views_to_followers(views, max(followers, floor)) if followers is not None else None
    ratio_c = log_saturate(scoring_ratio, cfg["ratio_saturation"])
    if outperf is not None:
        # creator-relative outperformance refines the follower ratio
        o = log_saturate(outperf, cfg["ratio_saturation"])
        ratio_c = o if ratio_c is None else (ratio_c + o) / 2
    comps = {
        "views_to_followers": ratio_c,
        "growth": linear_saturate(growth, cfg["growth_saturation"]) if growth is not None else None,
        "engagement": linear_saturate(eng, cfg["engagement_saturation"]),
        "relevance": relevance,
        "reference_similarity": reference_similarity,
    }
    performance_known = comps["views_to_followers"] is not None or comps["engagement"] is not None or comps["growth"] is not None
    score, conf = weighted(comps, cfg["viral_potential"])
    if not performance_known:
        # Relevance alone says nothing about virality.
        score = None
    return ScoreResult(score=score, confidence=conf,
                       components={k: (round(v, 3) if v is not None else None) for k, v in comps.items()},
                       inputs={"views_to_followers": ratio, "scoring_ratio": scoring_ratio, "engagement_rate": eng, "growth_per_day": growth,
                               "outperformance": outperf})


def opportunity_score(components: dict[str, float | None]) -> tuple[float | None, float]:
    return weighted(components, _cfg()["audience_opportunity"])
