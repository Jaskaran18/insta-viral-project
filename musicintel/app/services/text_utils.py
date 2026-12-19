"""Caption / text analysis helpers. Pure functions, no I/O except config."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Iterable
from urllib.parse import urlparse

from app.core.config import load_json_config

HASHTAG_RE = re.compile(r"#([\w\u0900-\u0D7F]+)", re.UNICODE)
MENTION_RE = re.compile(r"@([A-Za-z0-9._]{1,30})")
SHORTCODE_RE = re.compile(r"instagram\.com/(?:[A-Za-z0-9._]+/)?(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)")

# Unicode blocks -> script hints (observable language signal in captions)
GURMUKHI = re.compile(r"[\u0A00-\u0A7F]")
DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def extract_hashtags(text: str | None) -> list[str]:
    if not text:
        return []
    seen: dict[str, None] = {}
    for tag in HASHTAG_RE.findall(text):
        seen.setdefault(tag.lower(), None)
    return list(seen)


def extract_mentions(text: str | None) -> list[str]:
    if not text:
        return []
    seen: dict[str, None] = {}
    for m in MENTION_RE.findall(text):
        m = m.rstrip(".").lower()
        if m:
            seen.setdefault(m, None)
    return list(seen)


def normalize_tag(tag: str) -> str:
    return tag.lstrip("#").strip().lower()


def shortcode_from_url(url: str) -> str | None:
    m = SHORTCODE_RE.search(url or "")
    return m.group(1) if m else None


def normalize_instagram_url(url: str) -> str:
    """Canonical form used for duplicate detection."""
    url = (url or "").strip()
    code = shortcode_from_url(url)
    if code:
        return f"https://www.instagram.com/reel/{code}/"
    parsed = urlparse(url)
    if not parsed.scheme:
        return url.lower()
    return f"{parsed.scheme}://{parsed.netloc.lower()}{parsed.path.rstrip('/')}"


def is_instagram_url(url: str) -> bool:
    host = urlparse(url.strip()).netloc.lower()
    return host.endswith("instagram.com") or host == "instagr.am"


def first_line(text: str | None, limit: int = 120) -> str | None:
    if not text:
        return None
    for line in text.splitlines():
        line = line.strip()
        stripped = HASHTAG_RE.sub("", line).strip()
        if stripped:
            return stripped[:limit]
    return None


def tokenize(text: str | None) -> list[str]:
    if not text:
        return []
    text = unicodedata.normalize("NFKC", text.lower())
    return re.findall(r"[a-z0-9\u0900-\u0D7F]+", text)


def script_hint(text: str | None) -> str | None:
    if not text:
        return None
    if GURMUKHI.search(text):
        return "punjabi"
    if DEVANAGARI.search(text):
        return "hindi"
    return None


def _segment_cfg() -> dict:
    return load_json_config("segments")["segments"]


def segment_scores(text: str | None, hashtags: Iterable[str] = (), audio: str | None = None) -> dict[str, float]:
    """Keyword-overlap relevance (0..1) of a piece of content to each segment."""
    blob = " ".join(filter(None, [text or "", " ".join(hashtags), audio or ""])).lower()
    tokens = set(tokenize(blob))
    tag_set = {normalize_tag(h) for h in hashtags}
    hint = script_hint(text)
    scores: dict[str, float] = {}
    for seg_id, seg in _segment_cfg().items():
        hits = 0
        for kw in seg["keywords"]:
            kw_l = kw.lower()
            if " " in kw_l:
                if kw_l in blob:
                    hits += 1
            elif kw_l in tokens or kw_l in tag_set:
                hits += 1
        score = min(1.0, hits / 3.0)
        if hint and hint == seg.get("region"):
            score = min(1.0, score + 0.34)
        scores[seg_id] = round(score, 3)
    return scores


def classify_segment(text: str | None, hashtags: Iterable[str] = (), audio: str | None = None,
                     default: str | None = None) -> tuple[str | None, float]:
    scores = segment_scores(text, hashtags, audio)
    best = max(scores.items(), key=lambda kv: kv[1]) if scores else (None, 0.0)
    if best[1] <= 0:
        return default, 0.0
    return best[0], best[1]


MOOD_WORDS = {
    "heartbreak": {"heartbreak", "sad", "broken", "bewafa", "dard", "tanha", "alone", "cry", "tears", "judai", "breakup"},
    "romantic": {"love", "romantic", "pyaar", "ishq", "mohabbat", "sohneya", "jaan", "dil", "couple", "valentine"},
    "nostalgic": {"90s", "retro", "nostalgia", "nostalgic", "old", "oldsongs", "childhood", "throwback"},
    "attitude": {"attitude", "swag", "jatt", "gangster", "boss", "power", "desi"},
    "devotional": {"waheguru", "gurbani", "sufi", "rabba", "allah", "maula", "bhakti"},
    "comedy": {"funny", "comedy", "meme", "lol", "masti", "prank"},
}


def detect_mood(text: str | None, hashtags: Iterable[str] = ()) -> str | None:
    tokens = set(tokenize(text)) | {normalize_tag(h) for h in hashtags}
    best, best_hits = None, 0
    for mood, words in MOOD_WORDS.items():
        hits = len(tokens & words)
        if hits > best_hits:
            best, best_hits = mood, hits
    return best


HOOK_PATTERNS = [
    ("question", re.compile(r"\?\s*$|^(who|what|why|how|kaun|kya|kyun|kis)\b", re.I)),
    ("pov", re.compile(r"^\s*pov\b", re.I)),
    ("challenge", re.compile(r"\b(try|challenge|wait for|wait till|watch till)\b", re.I)),
    ("underrated", re.compile(r"\b(underrated|nobody talks|hidden gem|you missed)\b", re.I)),
    ("nostalgia", re.compile(r"\b(90s|old is gold|childhood|remember)\b", re.I)),
    ("tag_someone", re.compile(r"\b(tag|send this to|share with)\b", re.I)),
    ("emotional_statement", re.compile(r"\b(dil|heart|love|ishq|yaad|miss)\b", re.I)),
]


def classify_hook(hook: str | None) -> str | None:
    if not hook:
        return None
    for name, rx in HOOK_PATTERNS:
        if rx.search(hook):
            return name
    return "plain statement"


FORMAT_HINTS = [
    ("cover", {"cover", "covers", "singingcover", "coversong", "unplugged", "acoustic"}),
    ("lyric_edit", {"lyrics", "lyricsvideo", "lyric", "lyricvideo", "edit", "edits", "aesthetic", "slowed", "reverb"}),
    ("beatbox", {"beatbox", "beatboxing", "beatboxer"}),
    ("collab", {"collab", "duet", "jugalbandi", "ft", "feat"}),
    ("comedy", {"comedy", "funny", "meme", "skit"}),
    ("live_performance", {"live", "stage", "concert", "jam", "riyaz"}),
    ("original_release", {"newsong", "outnow", "newrelease", "originalsong", "release"}),
]


def guess_format(caption: str | None, hashtags: Iterable[str] = ()) -> str | None:
    tokens = set(tokenize(caption)) | {normalize_tag(h) for h in hashtags}
    for fmt, words in FORMAT_HINTS:
        if tokens & words:
            return fmt
    return None


def top_counts(items: Iterable[str], n: int = 10) -> list[tuple[str, int]]:
    return Counter(i for i in items if i).most_common(n)


def jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)
