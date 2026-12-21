from app.services import text_utils as tu
from bots.trend_bot import scoring


def test_ratios_handle_missing_data():
    assert scoring.views_to_followers(1000, 100) == 10.0
    assert scoring.views_to_followers(1000, None) is None
    assert scoring.views_to_followers(1000, 0) is None
    assert scoring.engagement_rate(50, 10, 1000) == 0.06
    assert scoring.engagement_rate(None, None, 1000) is None
    assert scoring.engagement_rate(5, 1, None) is None


def test_raw_views_alone_are_not_virality():
    # huge views but no followers / likes / comments -> no score
    r = scoring.viral_potential(views=50_000_000, followers=None, likes=None, comments=None, relevance=1.0)
    assert r.score is None


def test_ratio_beats_raw_views():
    big_account = scoring.viral_potential(views=2_000_000, followers=5_000_000, likes=20_000, comments=500)
    small_account = scoring.viral_potential(views=200_000, followers=10_000, likes=20_000, comments=500)
    assert small_account.score > big_account.score


def test_missing_components_renormalise_and_lower_confidence():
    full = scoring.viral_potential(views=10_000, followers=1_000, likes=800, comments=50, growth=0.5,
                                   relevance=0.8, reference_similarity=0.5)
    partial = scoring.viral_potential(views=10_000, followers=1_000, likes=None, comments=None)
    assert full.confidence == 1.0
    assert 0 < partial.confidence < 0.5
    assert partial.score is not None


def test_growth_and_outperformance():
    day = 86400
    assert scoring.growth_rate([(0, 1000), (day, 2000)]) == 1.0
    assert scoring.growth_rate([(0, 1000)]) is None
    assert scoring.outperformance(30_000, [10_000, 8_000, 12_000]) == 3.0
    assert scoring.outperformance(30_000, [10_000]) is None  # not enough history


def test_text_extraction_and_urls():
    cap = "Tere bina 💔 #PunjabiSongs #sad @Harman.Preet_K #punjabisongs"
    assert tu.extract_hashtags(cap) == ["punjabisongs", "sad"]
    assert tu.extract_mentions(cap) == ["harman.preet_k"]
    assert tu.shortcode_from_url("https://www.instagram.com/reel/AbC_12-x/?igsh=1") == "AbC_12-x"
    assert tu.normalize_instagram_url("https://instagram.com/p/AbC/") == "https://www.instagram.com/reel/AbC/"


def test_segment_classification():
    assert tu.classify_segment("Sufi qawwali cover, waheguru mehar", ["punjabicover"])[0] == "A"
    assert tu.classify_segment("90s bollywood heartbreak song", ["hindisongs"])[0] == "B"
    assert tu.classify_segment("desi beatbox haryanvi", ["haryanvisong"])[0] == "C"
    assert tu.classify_segment("ਮੇਰਾ ਦਿਲ")[0] == "A"  # Gurmukhi script hint
    assert tu.classify_segment("", [])[0] is None


def test_hook_and_format_detection():
    assert tu.classify_hook("Kaun yaad aaya?") == "question"
    assert tu.classify_hook("POV: you hear this song") == "pov"
    assert tu.guess_format("live acoustic cover", ["singingcover"]) == "cover"
    assert tu.guess_format("", ["beatbox"]) == "beatbox"


def test_tiny_accounts_do_not_dominate():
    # live example: 9 followers, 9,197 views (1021x) vs 204,753 followers, 1.93M views (9.4x)
    tiny = scoring.viral_potential(views=9197, followers=9, likes=160, comments=22)
    real = scoring.viral_potential(views=1_934_599, followers=204_753, likes=155_730, comments=229)
    assert tiny.inputs["views_to_followers"] > 1000  # true ratio is still reported
    assert real.score > tiny.score


def test_actor_no_hook_label_is_not_a_hook():
    from app.services.apify_client import normalize_reel
    n = normalize_reel({"type": "reel", "url": "https://www.instagram.com/reel/X1/", "hookPattern": "no caption hook",
                        "caption": ""})
    assert n.hook_pattern is None
