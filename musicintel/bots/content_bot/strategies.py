"""Language/audience content strategies shared by the Caption Generation Bot
and the Recommendation Engine. Deterministic templates — used directly when
Claude is not configured, and as style guidance in Claude prompts."""
from __future__ import annotations

from dataclasses import dataclass

from app.core.config import get_settings, load_json_config


@dataclass(frozen=True)
class Strategy:
    language: str
    tone: str
    caption_style: str
    hooks: dict[str, str]
    captions: dict[str, str]
    ctas: list[str]
    base_hashtags: list[str]


STRATEGIES: dict[str, Strategy] = {
    "punjabi": Strategy(
        language="punjabi",
        tone="warm, proud, soulful; Punjabi (Gurmukhi or romanised) mixed with simple English",
        caption_style="Short lyric-like line, one emoji, credit the song, invite to follow the artist",
        hooks={
            "romantic": "Eh gaana sun ke kisi khaas di yaad aayi? 💛",
            "heartbreak": "Jo dil ton gaya, oh gaane ch reh gaya…",
            "devotional": "Sufi rang — sirf 15 second, rooh tak",
            "attitude": "Desi swag, live vocals — no autotune 🔥",
            "nostalgic": "Purane Punjabi gaane di gal hi vakhri aa",
            "default": "Is Punjabi gaane nu skip nahi kar sakoge 🎶",
        },
        captions={
            "romantic": "Kuch gaane dil ch ghar kar lainde ne 💛 {song_credit}\nFull vocals by @{artist}",
            "heartbreak": "Dard vi sohna lagda jad sur sacche hon 🥀 {song_credit}\nSinging: @{artist}",
            "default": "Punjabi rooh, sacchi awaaz 🎶 {song_credit}\nFollow @{artist} for more",
        },
        ctas=["Save karo te apne yaar nu bhejo", "Comment ch dasso next kehda gaana", "Follow @{artist} for full covers"],
        base_hashtags=["#punjabisongs", "#punjabimusic", "#punjabicover", "#singingcover", "#livevocals"],
    ),
    "hindi": Strategy(
        language="hindi",
        tone="emotional, cinematic, nostalgic; Hinglish (romanised Hindi + English)",
        caption_style="One emotional line, mention the mood, credit the song, soft CTA",
        hooks={
            "romantic": "Ye gaana sunke kiski yaad aayi? 💭",
            "heartbreak": "Jo keh nahi paaye, wo is gaane ne keh diya…",
            "nostalgic": "90s waala pyaar, aaj ki awaaz mein 📼",
            "default": "Headphones lagao — ye wala dil tak jayega 🎧",
        },
        captions={
            "romantic": "Kuch gaane sirf sune nahi, mehsoos kiye jaate hain ✨ {song_credit}\nVocals: @{artist}",
            "heartbreak": "Adhoori kahaaniyon ka gaana 🥀 {song_credit}\nSung by @{artist}",
            "nostalgic": "Purani yaadein, nayi awaaz 📼 {song_credit}\nVocals: @{artist}",
            "default": "Dil se gaaya, dil tak 🎶 {song_credit}\nFollow @{artist}",
        },
        ctas=["Us insaan ko bhejo jo ye gaana deserve karta hai", "Save for your late-night playlist", "Follow @{artist} for more covers"],
        base_hashtags=["#hindisongs", "#bollywoodsongs", "#hindicover", "#lyricsvideo", "#singingcover"],
    ),
    "haryanvi": Strategy(
        language="haryanvi",
        tone="playful, high-energy, desi humour; Haryanvi/Hindi romanised",
        caption_style="Energetic one-liner, collab/duet invite",
        hooks={"default": "Haryanvi beat pe ye try kiya? 😎", "comedy": "Ending dekh ke hasi nahi rukegi 😂"},
        captions={"default": "Desi beat, desi vibe 🔥 {song_credit}\nCollab? DM @{artist}"},
        ctas=["Duet karo is pe", "Tag your desi gang", "Follow @{artist}"],
        base_hashtags=["#haryanvisong", "#haryanvi", "#desivibes", "#singingcollab"],
    ),
}

SEGMENT_LANGUAGE = {"A": "punjabi", "B": "hindi", "C": "haryanvi", "D": "punjabi"}
VARIANT_FOR_MOOD = {"romantic": "A", "heartbreak": "A", "nostalgic": "A", "devotional": "A",
                    "attitude": "B", "comedy": "C"}
FORMAT_VARIANT = {"lyric_edit": "A", "cover": "A", "beatbox": "B", "collab": "C", "comedy": "C",
                  "live_performance": "B", "original_release": "C"}


def strategy_for(language: str | None = None, segment: str | None = None) -> Strategy:
    lang = (language or SEGMENT_LANGUAGE.get(segment or "", "punjabi")).lower()
    return STRATEGIES.get(lang, STRATEGIES["punjabi"])


def song_credit(song: str | None, artist: str | None) -> str:
    if song and artist:
        return f"🎵 {song} — {artist} (cover)"
    if song:
        return f"🎵 {song} (cover)"
    return ""


def render(template: str, *, song: str | None = None, song_artist: str | None = None) -> str:
    artist = get_settings().artist_username
    return template.format(artist=artist, song_credit=song_credit(song, song_artist)).replace("  ", " ").strip()


def hashtags_for(segment: str | None, extra: list[str] | None = None, limit: int = 12) -> list[str]:
    strat = strategy_for(segment=segment)
    seg_tags = load_json_config("segments")["segments"].get(segment or "", {}).get("hashtags", [])
    out: list[str] = []
    for t in [*(extra or []), *seg_tags, *strat.base_hashtags, "#" + get_settings().artist_username.replace(".", "").replace("_", "")]:
        t = "#" + t.lstrip("#").lower()
        if t not in out and len(t) > 2:
            out.append(t)
    return out[:limit]
