"""The caption image keeps its text readable and its emojis inline.

A caption is a bitmap, so Discord's formatting never reaches the screen: the
asterisks would be drawn as glyphs, an emoji that downloads as a broken image
leaves a hole, and a file whose name says GIF but holds a PNG can show as a
download. These tests drive the real drawing code with a stub CDN.
"""

import io
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.image import pil_tools as pt  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_caches():
    pt._EMOJI_CACHE.clear()
    pt._EMOJI_FAILED.clear()
    pt._PLACEHOLDER_CACHE.clear()
    yield
    pt._EMOJI_CACHE.clear()
    pt._EMOJI_FAILED.clear()
    pt._PLACEHOLDER_CACHE.clear()


def _source(width: int = 600, height: int = 300) -> io.BytesIO:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (20, 40, 80)).save(buf, "PNG")
    buf.seek(0)
    return buf


def _stub_cdn(monkeypatch, colour=(255, 0, 255, 255)) -> list[str]:
    """Serve one square image per request and record every URL asked for."""
    calls: list[str] = []

    def load(url):
        calls.append(url)
        return Image.new("RGBA", (72, 72), colour)

    monkeypatch.setattr(pt, "_load_image_from_url", load)
    return calls


def _caption_band(data: bytes, height: int = 150) -> Image.Image:
    with Image.open(io.BytesIO(data)) as img:
        return img.crop((0, 0, img.width, min(height, img.height))).convert("RGB")


def _count_colour(band: Image.Image, test) -> int:
    return sum(count for count, colour in band.getcolors(band.width * band.height) if test(colour))


def test_caption_returns_a_png_of_the_original_width(monkeypatch):
    _stub_cdn(monkeypatch)

    out = pt.caption_top(_source(), "Hello <:wave:123456789012345678>")

    with Image.open(out) as img:
        assert img.format == "PNG"
        assert img.size[0] == 600
        assert img.size[1] > 300


def test_custom_emoji_is_drawn_inside_the_band(monkeypatch):
    _stub_cdn(monkeypatch)

    out = pt.caption_top(_source(), "a <:wave:123456789012345678> b")
    band = _caption_band(out.getvalue())

    magenta = _count_colour(
        band, lambda c: c[0] > 200 and c[1] < 80 and c[2] > 200
    )
    assert magenta > 100


def test_a_failed_emoji_leaves_a_placeholder_and_is_not_retried(monkeypatch):
    calls: list[str] = []

    def offline(url):
        calls.append(url)
        raise OSError("offline")

    monkeypatch.setattr(pt, "_load_image_from_url", offline)

    out = pt.caption_top(_source(), "<:gone:123456789012345678> hello")
    with Image.open(out) as img:
        assert img.format == "PNG"

    assert len(calls) == 2  # the PNG format, then the GIF

    # The second frame or card must not ask the CDN again for a dead emoji.
    pt.caption_bottom(_source(), "<:gone:123456789012345678> hello")
    assert len(calls) == 2


def test_markdown_markers_are_not_drawn(monkeypatch):
    _stub_cdn(monkeypatch)

    plain = pt.caption_top(_source(), "Bold words")
    marked = pt.caption_top(_source(), "**Bold** __words__")

    assert plain.getvalue() == marked.getvalue()


def test_blank_text_returns_the_untouched_image(monkeypatch):
    _stub_cdn(monkeypatch)

    out = pt.caption_top(_source(), "  \n\n  ")

    with Image.open(out) as img:
        assert img.size == (600, 300)


def test_cleanup_keeps_the_underscores_in_an_emoji_name():
    text = pt.format_caption_text("**hi** <:party_time:123456789012345678>")

    assert text == "hi <:party_time:123456789012345678>"


def test_emoji_clusters_are_one_square_each():
    """Adjacent emojis must not be joined into a single Twemoji asset name."""
    tokens = [
        token["text"]
        for token in pt._tokenize_inline_text("❤️ 👨‍👩‍👧‍👦 🇩🇪")
        if token["type"] == "unicode_emoji"
    ]

    assert tokens == ["❤️", "👨‍👩‍👧‍👦", "🇩🇪"]


def test_a_still_caption_is_named_after_its_real_format(monkeypatch):
    from cogs.utility.image_tools import card_filename

    _stub_cdn(monkeypatch)
    out = pt.caption_top(_source(), "still")

    assert card_filename(out, "caption") == "caption.png"


def test_probing_the_picture_does_not_cut_off_the_upload(monkeypatch):
    """Measuring the size and format must not leave the stream partway in."""
    import asyncio

    from cogs.utility.image_tools import card_filename, gif_size
    from utils.image import cards

    _stub_cdn(monkeypatch)
    out = pt.caption_top(_source(), "yummy")

    gif_size(out)
    card_filename(out, "caption_top")

    sent = {}

    async def send(card):
        sent["data"] = card.fp.read()

    asyncio.run(cards.send_card(send, buffer=out, filename="caption_top.png"))

    with Image.open(io.BytesIO(sent["data"])) as uploaded:
        assert uploaded.format == "PNG"
        uploaded.load()


def test_a_jpeg_source_still_uploads_a_complete_png(monkeypatch):
    import asyncio

    from cogs.utility.image_tools import card_filename, gif_size
    from utils.image import cards

    _stub_cdn(monkeypatch)
    jpeg = io.BytesIO()
    Image.new("RGB", (735, 589), (90, 160, 120)).save(jpeg, "JPEG", quality=90)
    jpeg.seek(0)

    out = pt.process_image_animated(jpeg, lambda raw: pt.caption_top(raw, "💩 yummy"))
    gif_size(out)
    filename = card_filename(out, "caption_top")

    sent = {}

    async def send(card):
        sent["data"] = card.fp.read()

    asyncio.run(cards.send_card(send, buffer=out, filename=filename))

    with Image.open(io.BytesIO(sent["data"])) as uploaded:
        assert uploaded.format == "PNG"
        uploaded.load()
