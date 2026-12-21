"""
Premium PIL renderers for the Niko economy.

Styling follows the website theme (`web/src/styles.css`): a near-black
graphite canvas, neutral raised surfaces, a steel accent for numerals and
sage for money earned.  The palette constants below are the single source of
truth and are shared with `level_card.py`.

Every public coroutine returns a `BytesIO` containing a PNG that can be
sent as a `discord.File` and referenced from a `discord.ui.MediaGallery`
inside a Components-V2 LayoutView.

All CPU-bound work is offloaded to a thread executor via `asyncio.to_thread`,
so the bot's event loop stays fully responsive.

Avatar fetching: callers should pass raw avatar bytes (already downloaded
off-loop). A safe placeholder is used when avatar bytes are missing.
"""

from __future__ import annotations

import asyncio
import math
import os
import requests
import unicodedata
from io import BytesIO
from typing import Iterable

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps
from utils.image._font_resolver import (
    get_bold,
    get_reg,
    font_getlength,
    draw_textlength,
    draw_text_with_fallback,
)


# ── Palette ─────────────────────────────────────────────────────────────────
# Mirrors the website tokens in `web/src/styles.css` `:root`, so a card looks
# like a panel of the dashboard:
#   --surface / --canvas       → the card gradient
#   --surface-raised / --line  → panels and their borders
#   --ink / --muted / --dim    → text hierarchy
#   --accent / --accent-dark   → steel accent for numerals and chrome
#   --sage                     → money gained
CANVAS_TOP    = (17, 19, 22)       # --surface       #111316
CANVAS_BOT    = (5, 6, 7)           # --canvas        #050607
PANEL_BG      = (32, 34, 38, 235)   # --surface-raised #202226
PANEL_BORDER  = (45, 48, 53, 235)   # --line           #2d3035

INK           = (244, 245, 247)     # --ink           #f4f5f7
MUTED         = (180, 186, 195)     # --muted         #b4bac3
DIM           = (133, 140, 150)     # --dim           #858c96
ACCENT        = (170, 177, 186)     # --accent        #aab1ba
ACCENT_BRIGHT = (213, 217, 223)     # --accent-dark   #d5d9df
SAGE          = (139, 213, 177)     # --sage          #8bd5b1
DANGER        = (232, 162, 162)     # loss/negative amounts
SURFACE_MUTED = (25, 27, 31)        # --surface-muted #191b1f
LINE_SOFT     = (34, 37, 42)        # --line-soft     #22252a
SHADOW_RGBA   = (0, 0, 0, 130)

# Backwards-compatible aliases for the pre-theme café names.  Other renderers
# and the economy cogs import these, so they stay — pointing at theme colours.
BG_TOP        = CANVAS_TOP
BG_BOT        = CANVAS_BOT
CREAM         = INK
CREAM_DIM     = MUTED
GOLD          = ACCENT
GOLD_BRIGHT   = ACCENT_BRIGHT
COFFEE        = ACCENT
GREEN_OK      = SAGE
RED_BAD       = DANGER
PURPLE_RANK   = ACCENT


# ── Font helpers (Termux/Android-safe via shared resolver) ──────────────────
def _bold(size: int) -> ImageFont.ImageFont:
    return get_bold(size)


def _reg(size: int) -> ImageFont.ImageFont:
    return get_reg(size)


# ── Primitives ──────────────────────────────────────────────────────────────


def _rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    """Mask for rounded rectangle."""
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, size[0] - 1, size[1] - 1], radius=radius, fill=255
    )
    return mask


def _vertical_gradient(size: tuple[int, int], top: tuple[int, int, int], bot: tuple[int, int, int]) -> Image.Image:
    """Vertical gradient from top to bottom."""
    w, h = size
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(top[0] + (bot[0] - top[0]) * t)
        g = int(top[1] + (bot[1] - top[1]) * t)
        b = int(top[2] + (bot[2] - top[2]) * t)
        for x in range(w):
            px[x, y] = (r, g, b)
    return img


def _make_canvas(width: int, height: int, radius: int = 26) -> Image.Image:
    """Base canvas with gradient background, subtle vignette, and a hairline border."""
    # gradient background
    grad = _vertical_gradient((width, height), CANVAS_TOP, CANVAS_BOT).convert("RGBA")
    grad.putalpha(_rounded_mask((width, height), radius))

    # subtle vignette
    vignette = Image.new("L", (width, height), 0)
    vd = ImageDraw.Draw(vignette)
    vd.ellipse(
        [-width // 3, -height // 3, width + width // 3, height + height // 3],
        fill=255,
    )
    vignette = vignette.filter(ImageFilter.GaussianBlur(radius=80))
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 90))
    overlay.putalpha(ImageOps.invert(vignette))
    grad = Image.alpha_composite(grad, overlay)

    # The vignette overlay covers the whole rectangle, so compositing it fills
    # the space outside the rounded corners back in.  Clip the alpha to the
    # rounded shape again so the corner cutouts stay transparent in the saved
    # image instead of only being suggested by the border line.
    grad.putalpha(ImageChops.multiply(grad.getchannel("A"), _rounded_mask((width, height), radius)))

    # hairline border
    bd = ImageDraw.Draw(grad)
    bd.rounded_rectangle(
        [0, 0, width - 1, height - 1],
        radius=radius,
        outline=PANEL_BORDER,
        width=2,
    )
    return grad


def _panel(canvas: Image.Image, x: int, y: int, w: int, h: int, radius: int = 16):
    """Translucent rounded panel with a thin theme border."""
    panel = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    pd = ImageDraw.Draw(panel)
    pd.rounded_rectangle(
        [0, 0, w - 1, h - 1],
        radius=radius,
        fill=PANEL_BG,
        outline=PANEL_BORDER,
        width=2,
    )
    canvas.alpha_composite(panel, (x, y))


def _circle_avatar(raw: bytes | None, size: int) -> Image.Image:
    """Crop avatar bytes to a perfect circle. Falls back to a generic profile mark."""
    av = None
    if raw:
        try:
            av = Image.open(BytesIO(raw)).convert("RGBA")
        except Exception:
            av = None

    if av is None:
        # Generic profile mark — a neutral silhouette rather than a themed
        # character, so it reads on any guild's card colours.
        av = Image.new("RGBA", (size, size), SURFACE_MUTED + (255,))
        d = ImageDraw.Draw(av)
        head_r = size * 0.155
        cx = size / 2
        d.ellipse(
            [cx - head_r, size * 0.29 - head_r, cx + head_r, size * 0.29 + head_r],
            fill=MUTED,
        )
        d.pieslice(
            [cx - size * 0.29, size * 0.55, cx + size * 0.29, size * 0.55 + size * 0.55],
            180, 360, fill=MUTED,
        )
    else:
        av = av.resize((size, size), Image.LANCZOS)

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size, size], fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(av, (0, 0), mask)
    return out


def _draw_circle_outline(canvas: Image.Image, cx: int, cy: int, r: int, color, width: int = 4):
    """Draw a circle outline on the canvas."""
    d = ImageDraw.Draw(canvas)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=color, width=width)


def _format_amount(n: int) -> str:
    """Compact human-friendly number. 12_345_678 → 12.35M"""
    n = int(n)
    if abs(n) >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if abs(n) >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if abs(n) >= 10_000:
        return f"{n / 1_000:.1f}K"
    return f"{n:,}"


def _truncate(text: str, font: ImageFont.ImageFont, max_w: int) -> str:
    """Truncate text to fit within max_w, adding an ellipsis if needed."""
    if font_getlength(font, text) <= max_w:
        return text
    while text and font_getlength(font, text + "…") > max_w:
        text = text[:-1]
    return text + "…"


def _emoji_to_codepoints(emoji: str) -> str:
    # Convert emoji into hyphen-separated lowercase hex codepoints
    return "-".join(f"{ord(c):x}" for c in emoji)


def _render_emoji(emoji: str, size: int) -> Image.Image:
    """Render an emoji using Twemoji PNG assets."""
    code = _emoji_to_codepoints(emoji)
    url = f"https://cdnjs.cloudflare.com/ajax/libs/twemoji/14.0.2/72x72/{code}.png"

    response = requests.get(url)
    if response.status_code != 200:
        raise ValueError(f"Twemoji asset not found for {emoji} ({code})")

    img = Image.open(BytesIO(response.content)).convert("RGBA")
    img = img.resize((size, size), Image.LANCZOS)
    return img


def _normalize_text(text: str) -> str:
    """Keep user text intact; glyph selection is handled by font fallback."""
    return text


import re as _re
_DISCORD_EMOJI_RE = _re.compile(r"<a?:[A-Za-z0-9_]{1,32}:\d{15,21}>")


def _strip_discord_emoji(text: str) -> str:
    """Remove Discord custom emoji tags (<:name:id> / <a:name:id>) from text.

    PIL cannot render these and they would show as garbled characters.
    """
    return _DISCORD_EMOJI_RE.sub("", text).strip()# ── Unicode emoji detection ─────────────────────────────────────────────
# Fast ord()-based checks: astral-plane codepoints (>= U+10000) that
# fall in known emoji blocks are treated as emoji.  BMP emoji symbols
# are checked against a compact sorted range table.

_BMP_EMOJI_RANGES: list[tuple[int, int]] = [
    (0x231A, 0x231B),  # watch, hourglass
    (0x23E9, 0x23F3),  # fast-forward etc.
    (0x23F8, 0x23FA),  # pause, record, eject
    (0x25AA, 0x25AB),  # small squares
    (0x25B6, 0x25C0),  # play buttons
    (0x25FB, 0x25FE),  # medium squares
    (0x2602, 0x2605),  # umbrella, snowman, star
    (0x2614, 0x2615),  # umbrella + coffee
    (0x2648, 0x2653),  # zodiac
    (0x267F, 0x267F),  # wheelchair
    (0x2692, 0x2697),  # hammer-and-pick etc.
    (0x2699, 0x269C),  # gear, fleur
    (0x26A0, 0x26A1),  # warning, high voltage
    (0x26AA, 0x26AB),  # circles
    (0x26BD, 0x26BE),  # soccer, baseball
    (0x26C4, 0x26C5),  # snowman, sun behind cloud
    (0x26CE, 0x26CE),  # ophiuchus
    (0x26D4, 0x26D4),  # no entry
    (0x26EA, 0x26EA),  # church
    (0x26F2, 0x26F3),  # fountain, golf
    (0x26F5, 0x26F5),  # sailboat
    (0x26FA, 0x26FA),  # tent
    (0x26FD, 0x26FD),  # fuel pump
    (0x2702, 0x2705),  # scissors through check
    (0x2708, 0x270D),  # airplane through pencil
    (0x270F, 0x270F),  # pencil tip
    (0x2712, 0x2714),  # nib, check
    (0x2716, 0x2716),  # multiplication
    (0x271D, 0x271D),  # latin cross
    (0x2721, 0x2721),  # star of david
    (0x2728, 0x2728),  # sparkles
    (0x2733, 0x2734),  # asterisk
    (0x2744, 0x2744),  # snowflake
    (0x2747, 0x2747),  # sparkle
    (0x274C, 0x274E),  # cross marks
    (0x2753, 0x2755),  # question marks
    (0x2757, 0x2757),  # exclamation
    (0x2763, 0x2764),  # heart
    (0x2795, 0x2797),  # plus/minus/divide
    (0x27A1, 0x27A1),  # right arrow
    (0x27B0, 0x27BF),  # curly loops
    (0x2934, 0x2935),  # curving arrows
    (0x2B05, 0x2B07),  # arrows
    (0x2B1B, 0x2B1C),  # squares
    (0x2B50, 0x2B55),  # star, circle
    (0x3030, 0x3030),  # wavy dash
    (0x303D, 0x303D),  # part alternation mark
    (0x3297, 0x3299),  # circled ideographs
]

# Astral plane ranges (>= U+10000) that contain emoji.
_ASTRAL_EMOJI_RANGES: list[tuple[int, int]] = [
    (0x1F000, 0x1F02F),  # Mahjong tiles
    (0x1F0A0, 0x1F0FF),  # Playing cards
    (0x1F10D, 0x1F10F),  # circled letters
    (0x1F12F, 0x1F169),  # circled letters / CJK compat
    (0x1F170, 0x1F189),  # negative circled letters
    (0x1F1E6, 0x1F1FF),  # regional indicators (flags)
    (0x1F200, 0x1F251),  # enclosed ideographs
    (0x1F300, 0x1F3FF),  # miscellaneous symbols & pictographs
    (0x1F400, 0x1F4FF),  # emoticons → transport
    (0x1F500, 0x1F5FF),  # symbols & arrows → misc
    (0x1F600, 0x1F64F),  # emoticons → gestures
    (0x1F680, 0x1F6FF),  # transport → mechanical
    (0x1F900, 0x1F9FF),  # supplemental symbols
    (0x1FA00, 0x1FA6F),  # chess symbols
    (0x1FA70, 0x1FAFF),  # symbols extended-A
]


def _is_emoji_char(ch: str) -> bool:
    """Return True if *ch* is a Unicode emoji character (BMP or astral)."""
    cp = ord(ch)
    # Fast path: astral plane — most emoji live here.
    for lo, hi in _ASTRAL_EMOJI_RANGES:
        if lo <= cp <= hi:
            return True
    # BMP check via sorted range table.
    for lo, hi in _BMP_EMOJI_RANGES:
        if lo <= cp <= hi:
            return True
    return False


def _extract_emoji_seq(text: str, pos: int) -> str | None:
    """Try to extract a full emoji sequence starting at *pos*.

    Returns the emoji string (may be multi-codepoint: ZWJ sequences,
    tag sequences, flag pairs, etc.) or ``None``.
    """
    ch = text[pos]
    if not _is_emoji_char(ch):
        return None

    seq = ch
    j = pos + 1
    while j < len(text):
        nxt = text[j]
        # Variation selectors, ZWJ, tag characters, and skin-tone modifiers
        # extend the current emoji sequence.
        nxt_cp = ord(nxt)
        if (
            nxt_cp in (0xFE0E, 0xFE0F, 0x200D)           # VS15/VS16, ZWJ
            or 0xE0020 <= nxt_cp <= 0xE007F               # tag characters
            or 0x1F3FB <= nxt_cp <= 0x1F3FF               # Fitzpatrick modifiers
            or _is_emoji_char(nxt)
        ):
            seq += nxt
            j += 1
        else:
            break
    return seq


def render_text_with_emojis(
    canvas: Image.Image,
    text: str,
    font: ImageFont.FreeTypeFont,
    start_x: int,
    start_y: int,
    emoji_size: int = 28,
    fill="white",
    bold: bool | None = None,
):
    """
    Render text with inline emojis onto a Pillow canvas.
    Emojis are detected automatically and rendered as Twemoji images.
    """
    draw = ImageDraw.Draw(canvas)
    if bold is None:
        bold = "bold" in str(getattr(font, "path", "")).lower()
    x = start_x

    i = 0
    while i < len(text):
        # Try to extract an emoji sequence at the current position.
        emoji_seq = _extract_emoji_seq(text, i)
        if emoji_seq is not None:
            try:
                # Use the codepoint-based Twemoji URL for the first character;
                # for ZWJ sequences use the full sequence joined by hyphens.
                code = "-".join(f"{ord(c):x}" for c in emoji_seq)
                url = f"https://cdnjs.cloudflare.com/ajax/libs/twemoji/14.0.2/72x72/{code}.png"
                resp = requests.get(url, timeout=5)
                if resp.status_code == 200:
                    emoji_img = Image.open(BytesIO(resp.content)).convert("RGBA")
                    emoji_img = emoji_img.resize((emoji_size, emoji_size), Image.LANCZOS)
                    canvas.alpha_composite(emoji_img, (int(x), int(start_y)))
                    x += emoji_img.width + 2
                    i += len(emoji_seq)
                    continue
            except Exception:
                pass
            # Fallback: render emoji sequence as text (best-effort)
            font_size = getattr(font, "size", emoji_size)
            for ch in emoji_seq:
                x += draw_text_with_fallback(
                    draw, (int(x), int(start_y)), ch,
                    size=font_size, bold=bold, fill=fill,
                )
            i += len(emoji_seq)
            continue

        # Regular text character — use font fallback.
        x += draw_text_with_fallback(
            draw, (int(x), int(start_y)), text[i],
            size=getattr(font, "size", emoji_size), bold=bold, fill=fill,
        )
        i += 1


# ── Stat chip ──────────────────────────────────────────────────────────────
# (label + value panel used by the balance, shop and inventory cards)


def _stat_chip(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    label: str,
    value: str,
    accent: tuple[int, int, int] = ACCENT_BRIGHT,
):
    _panel(canvas, x, y, w, h, radius=14)
    d = ImageDraw.Draw(canvas)

    label_font = _reg(13)
    d.text((x + 16, y + 11), label.upper(), fill=DIM, font=label_font)

    # Auto-shrink value font so it always fits inside the chip
    inner = w - 32
    chosen = None
    for candidate in (28, 24, 20, 17):
        f = _bold(candidate)
        if f.getlength(value) <= inner:
            chosen = f
            break
    if chosen is None:
        chosen = _bold(17)
        value = _truncate(value, chosen, inner)
    d.text((x + 16, y + 32), value, fill=accent, font=chosen)


def _progress_bar(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    pct: float,
    fill_top: tuple[int, int, int] = ACCENT_BRIGHT,
    fill_bot: tuple[int, int, int] = ACCENT,
):
    pct = max(0.0, min(1.0, pct))
    # track
    track = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    td = ImageDraw.Draw(track)
    td.rounded_rectangle([0, 0, w - 1, h - 1], radius=h // 2, fill=(0, 0, 0, 110), outline=PANEL_BORDER, width=1)
    canvas.alpha_composite(track, (x, y))

    if pct <= 0.001:
        return
    fill_w = max(h, int(w * pct))
    fill_img = _vertical_gradient((fill_w, h), fill_top, fill_bot).convert("RGBA")
    fill_img.putalpha(_rounded_mask((fill_w, h), h // 2))
    canvas.alpha_composite(fill_img, (x, y))


# ──────────────────────────────────────────────────────────────────────────
# BALANCE / PROFILE CARD
# ──────────────────────────────────────────────────────────────────────────

CARD_W = 820
BALANCE_H = 380


def _render_balance_sync(
    avatar_bytes: bytes | None,
    name: str,
    cash: int,
    bank: int,
    bank_cap_v: int,
    bank_tier_name: str,
    net_worth: int,
    level: int,
    xp_in_level: int,
    xp_for_next: int,
    job_name: str,
    job_emoji: str,
    daily_streak: int,
    rank: int | None,
    title: str = "Wallet",
    accent: tuple[int, int, int] | None = None,
    currency: str = "Cash",
) -> BytesIO:
    accent = accent or ACCENT
    currency = (currency or "Cash").strip()[:16] or "Cash"
    canvas = _make_canvas(CARD_W, BALANCE_H, radius=28)
    d = ImageDraw.Draw(canvas)

    # ── Header bar ──
    d.text((36, 28), "NIKO ECONOMY", fill=accent, font=_bold(18))
    d.text((36, 54), title, fill=INK, font=_bold(34))

    # rank pill (top-right)
    if rank is not None:
        pill_text = f"#{rank} on the leaderboard"
        pf = _reg(14)
        pw = int(pf.getlength(pill_text)) + 28
        ph = 28
        px = CARD_W - pw - 36
        py = 36
        pill = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        pd = ImageDraw.Draw(pill)
        pd.rounded_rectangle([0, 0, pw - 1, ph - 1], radius=ph // 2, fill=(0, 0, 0, 130), outline=accent, width=1)
        pd.text((14, 5), pill_text, fill=ACCENT_BRIGHT, font=pf)
        canvas.alpha_composite(pill, (px, py))

    # ── Avatar + name (left side) ──
    avatar_size = 116
    avatar_x = 40
    avatar_y = 110
    avatar = _circle_avatar(avatar_bytes, avatar_size)
    canvas.alpha_composite(avatar, (avatar_x, avatar_y))
    _draw_circle_outline(
        canvas,
        avatar_x + avatar_size // 2,
        avatar_y + avatar_size // 2,
        avatar_size // 2 + 3,
        accent,
        width=3,
    )

    name_x = avatar_x + avatar_size + 22
    name_font = _bold(28)
    sub_font = _reg(15)
    draw_text_with_fallback(
        d, (name_x, avatar_y + 6),
        _strip_discord_emoji(name), size=28, bold=True, fill=INK,
    )
    job_line = f"{job_name}   •   Streak {daily_streak}"
    if job_emoji:
        job_line = f"{job_emoji}  " + job_line
    draw_text_with_fallback(
        d, (name_x, avatar_y + 44), _strip_discord_emoji(job_line),
        size=15, fill=MUTED,
    )

    # Big net worth (right side)
    nw_label = "NET WORTH"
    nw_value = f"{int(net_worth):,}"
    nw_font  = _bold(28)
    lf       = _reg(13)
    nw_w     = int(nw_font.getlength(nw_value))
    lab_w    = int(lf.getlength(nw_label))
    right    = CARD_W - 40
    d.text((right - lab_w, avatar_y + 12), nw_label, fill=DIM, font=lf)
    d.text((right - nw_w,  avatar_y + 32), nw_value, fill=INK, font=nw_font)

    # ── Three stat chips: Cash / Bank / Bank Tier ──
    chips_y = avatar_y + avatar_size + 28
    chip_h  = 78
    gap     = 14
    chip_w  = (CARD_W - 80 - gap * 2) // 3

    bank_pct  = 0.0 if bank_cap_v <= 0 else min(1.0, bank / bank_cap_v)
    bank_text = f"{_format_amount(bank)} / {_format_amount(bank_cap_v)}"

    _stat_chip(canvas, 40,                           chips_y, chip_w, chip_h, currency,     _format_amount(cash),  accent)
    _stat_chip(canvas, 40 + chip_w + gap,            chips_y, chip_w, chip_h, "Bank",       bank_text,             SAGE)
    _stat_chip(canvas, 40 + (chip_w + gap) * 2,      chips_y, chip_w, chip_h, "Vault Tier", bank_tier_name,        accent)

    # ── XP bar ──
    bar_y = chips_y + chip_h + 22
    pct = 0.0 if xp_for_next <= 0 else xp_in_level / xp_for_next
    d.text((40, bar_y - 22), f"LEVEL {level}", fill=INK, font=_bold(15))
    xp_text = f"{xp_in_level}/{xp_for_next} XP"
    xp_w = int(_reg(13).getlength(xp_text))
    d.text((CARD_W - 40 - xp_w, bar_y - 20), xp_text, fill=DIM, font=_reg(13))
    _progress_bar(canvas, 40, bar_y, CARD_W - 80, 16, pct, fill_top=ACCENT_BRIGHT, fill_bot=accent)

    out = BytesIO()
    canvas.save(out, format="PNG", optimize=True)
    out.seek(0)
    return out


async def render_balance_card(
    *,
    avatar_bytes: bytes | None,
    name: str,
    cash: int,
    bank: int,
    bank_cap_v: int,
    bank_tier_name: str,
    net_worth: int,
    level: int,
    xp_in_level: int,
    xp_for_next: int,
    job_name: str,
    job_emoji: str,
    daily_streak: int,
    rank: int | None = None,
    title: str = "Wallet",
    accent: tuple[int, int, int] | None = None,
    currency: str = "Cash",
) -> BytesIO:
    return await asyncio.to_thread(
        _render_balance_sync,
        avatar_bytes,
        name,
        cash,
        bank,
        bank_cap_v,
        bank_tier_name,
        net_worth,
        level,
        xp_in_level,
        xp_for_next,
        job_name,
        job_emoji,
        daily_streak,
        rank,
        title,
        accent,
        currency,
    )


# ──────────────────────────────────────────────────────────────────────────
# REWARD CARD (daily / work / crime success)
# ──────────────────────────────────────────────────────────────────────────

REWARD_W = 820
REWARD_H = 280


def _render_reward_sync(
    avatar_bytes: bytes | None,
    name: str,
    title: str,
    subtitle: str,
    amount: int,
    new_balance: int,
    accent: tuple[int, int, int],
    footer: str,
    currency: str = "",
) -> BytesIO:
    canvas = _make_canvas(REWARD_W, REWARD_H, radius=28)
    d = ImageDraw.Draw(canvas)

    # Avatar
    av_size = 110
    av_x, av_y = 36, 60
    avatar = _circle_avatar(avatar_bytes, av_size)
    canvas.alpha_composite(avatar, (av_x, av_y))
    _draw_circle_outline(canvas, av_x + av_size // 2, av_y + av_size // 2, av_size // 2 + 3, accent, width=3)

    # Header
    d.text((36, 22), "NIKO ECONOMY", fill=ACCENT, font=_bold(16))

    # Title + subtitle
    text_x = av_x + av_size + 24
    title_font = _bold(28)
    sub_font   = _reg(16)
    name       = _normalize_text(name)
    title      = f"{title} — {name}"
    render_text_with_emojis(canvas, title, title_font, text_x, av_y + 4, 28, INK, bold=True)

    subtitle = _normalize_text(subtitle)
    render_text_with_emojis(canvas, subtitle, sub_font, text_x, av_y + 42, 16, MUTED, bold=False)
    # d.text((text_x, av_y + 42), _truncate(subtitle, sub_font, REWARD_W - text_x - 36), fill=MUTED, font=sub_font)

    # Big amount block (right side panel)
    panel_w = 280
    panel_h = 90
    panel_x = REWARD_W - panel_w - 36
    panel_y = av_y + 72
    _panel(canvas, panel_x, panel_y, panel_w, panel_h, radius=18)

    sign = "+" if amount >= 0 else "−"
    amt_value = f"{sign}{abs(int(amount)):,}"
    amt_font  = _bold(40)
    label_font = _reg(13)

    aw = int(amt_font.getlength(amt_value))
    d.text((panel_x + (panel_w - aw) // 2, panel_y + 18),
           amt_value, fill=accent, font=amt_font)

    nb_text = f"new balance: {int(new_balance):,}" + (f" {currency}" if currency else "")
    nbw = int(label_font.getlength(nb_text))
    d.text((panel_x + (panel_w - nbw) // 2, panel_y + 60),
           nb_text, fill=MUTED, font=label_font)

    # Footer
    if footer:
        render_text_with_emojis(canvas, footer, _reg(14), 36, REWARD_H - 38, 14, DIM, bold=False)
        # d.text((36, REWARD_H - 38), footer, fill=DIM, font=_reg(14))

    out = BytesIO()
    canvas.save(out, format="PNG", optimize=True)
    out.seek(0)
    return out


async def render_reward_card(
    *,
    avatar_bytes: bytes | None,
    name: str,
    title: str,
    subtitle: str,
    amount: int,
    new_balance: int,
    accent: tuple[int, int, int] = SAGE,
    footer: str = "",
    currency: str = "",
) -> BytesIO:
    return await asyncio.to_thread(
        _render_reward_sync,
        avatar_bytes,
        name,
        title,
        subtitle,
        amount,
        new_balance,
        accent,
        footer,
        currency,
    )


# Amount accents for cogs that don't want to import the palette whole.  On the
# website money gained is sage and losses are a muted red, so reward cards
# follow the same pairing.
ACCENT_GOLD  = SAGE
ACCENT_GREEN = SAGE
ACCENT_RED   = DANGER


# ──────────────────────────────────────────────────────────────────────────
# LEADERBOARD CARD
# ──────────────────────────────────────────────────────────────────────────

LB_W = 820
LB_ROW_H = 56


def _render_leaderboard_sync(
    title: str,
    entries: list[dict],
    page: int,
    pages: int,
) -> BytesIO:
    """
    entries: list of {"rank": int, "name": str, "total": int, "avatar": bytes|None}
    """
    n = len(entries)
    height = 110 + n * (LB_ROW_H + 10) + 60
    canvas = _make_canvas(LB_W, height, radius=28)
    d = ImageDraw.Draw(canvas)

    # Header
    d.text((36, 28), "NIKO ECONOMY", fill=ACCENT, font=_bold(16))
    render_text_with_emojis(canvas, title, _bold(28), 36, 54, 28, INK)
    # d.text((36, 54), title, fill=INK, font=_bold(28))
    page_text = f"Page {page}/{pages}"
    pf = _reg(14)
    pw = int(pf.getlength(page_text))
    render_text_with_emojis(canvas, page_text, pf, LB_W - 36 - pw, 60, 14, DIM)
    # d.text((LB_W - 36 - pw, 60), page_text, fill=DIM, font=pf)

    y = 110
    medals = {1: "1st", 2: "2nd", 3: "3rd"}
    for entry in entries:
        rank   = entry["rank"]
        name   = entry["name"]
        total  = entry["total"]
        avatar = entry.get("avatar")

        is_top3 = rank <= 3
        accent = ACCENT_BRIGHT if rank == 1 else (INK if rank == 2 else (ACCENT if rank == 3 else DIM))
        _panel(canvas, 28, y, LB_W - 56, LB_ROW_H, radius=14)

        # rank
        rank_text = medals.get(rank, f"#{rank}")
        rf = _bold(22 if is_top3 else 18)
        rw = int(rf.getlength(rank_text))
        render_text_with_emojis(canvas, rank_text, rf, 28 + (60 - rw) // 2, y + (LB_ROW_H - 28) // 2, 28, accent)
        # d.text((28 + (60 - rw) // 2, y + (LB_ROW_H - 28) // 2), rank_text, fill=accent, font=rf)

        # avatar
        av = _circle_avatar(avatar, LB_ROW_H - 16)
        canvas.alpha_composite(av, (28 + 64, y + 8))

        # name
        nf = _bold(20)
        nx = 28 + 64 + (LB_ROW_H - 16) + 14
        max_name_w = LB_W - 56 - 220 - (nx - 28)
        render_text_with_emojis(canvas, name, nf, nx, y + 14, 20, INK)
        # d.text((nx, y + 14), _truncate(_strip_discord_emoji(name), nf, max_name_w), fill=INK, font=nf)

        # total
        amt = f"{int(total):,}"
        af = _bold(22)
        aw = int(af.getlength(amt))
        draw_text_with_fallback(d, (LB_W - 28 - 24 - aw, y + 14), amt, size=22, bold=True, fill=accent)

        y += LB_ROW_H + 10

    # Footer
    draw_text_with_fallback(d, (36, height - 36), "use ‹ › below to navigate", size=13, fill=DIM)

    out = BytesIO()
    canvas.save(out, format="PNG", optimize=True)
    out.seek(0)
    return out


async def render_leaderboard_card(
    *,
    title: str,
    entries: list[dict],
    page: int = 1,
    pages: int = 1,
) -> BytesIO:
    return await asyncio.to_thread(
        _render_leaderboard_sync, title, entries, page, pages
    )


# ──────────────────────────────────────────────────────────────────────────
# SHOP CARD
# ──────────────────────────────────────────────────────────────────────────

SHOP_W = 900
SHOP_HEADER_H = 126
SHOP_ROW_H = 78


def shop_card_height(rows: int) -> int:
    """Height of a shop card showing *rows* item rows.

    Shared with ``scripts/prebuild/generate_economy_loading_cards.py`` so the shop
    loading placeholder is exactly as tall as the finished card.
    """
    return SHOP_HEADER_H + max(1, int(rows)) * SHOP_ROW_H + 42


def _render_shop_sync(items: list[dict], balance: int, category: str | None = None) -> BytesIO:
    """Render the catalog shown by the interactive shop command."""
    row_h = SHOP_ROW_H
    header_h = SHOP_HEADER_H
    height = shop_card_height(len(items))
    canvas = _make_canvas(SHOP_W, height, radius=28)
    d = ImageDraw.Draw(canvas)
    d.text((38, 28), "NIKO ECONOMY", fill=ACCENT, font=_bold(17))
    d.text((38, 54), "Niko's Shop", fill=INK, font=_bold(34))
    balance_text = f"Balance  {int(balance):,} \U0001FA99"
    balance_font = _bold(17)
    balance_w = int(font_getlength(balance_font, balance_text))
    render_text_with_emojis(canvas, balance_text, balance_font, SHOP_W - 38 - balance_w, 41, emoji_size=17, fill=ACCENT_BRIGHT, bold=True)
    subtitle = f"{category.title()} collection" if category else "Consumables, upgrades, and collectibles"
    draw_text_with_fallback(d, (38, 94), subtitle, size=14, fill=MUTED)

    y = header_h
    for item in items:
        _panel(canvas, 28, y, SHOP_W - 56, row_h - 8, radius=14)
        emoji = str(item.get("emoji", "\u2022"))
        name = str(item.get("name", "Item"))
        description = str(item.get("description", ""))
        price = int(item.get("price", 0))
        sell = int(item.get("sell", price // 3))
        # Render item name with emoji via Twemoji
        item_name_font = _bold(20)
        render_text_with_emojis(canvas, f"{emoji}  {name}", item_name_font, 48, y + 15, emoji_size=20, fill=INK, bold=True)
        draw_text_with_fallback(d, (48, y + 43), description[:72], size=12, fill=MUTED)
        # Price line with emoji
        price_text = f"{price:,} \U0001FA99"
        sell_text = f"sell {sell:,}"
        pf = _bold(18)
        render_text_with_emojis(canvas, price_text, pf, SHOP_W - 190, y + 16, emoji_size=18, fill=ACCENT_BRIGHT, bold=True)
        draw_text_with_fallback(d, (SHOP_W - 190, y + 43), sell_text, size=12, fill=SAGE)
        y += row_h

    out = BytesIO()
    canvas.save(out, format="PNG", optimize=True)
    out.seek(0)
    return out


async def render_shop_card(*, items: list[dict], balance: int, category: str | None = None) -> BytesIO:
    return await asyncio.to_thread(_render_shop_sync, items, balance, category)


# ──────────────────────────────────────────────────────────────────────────
# INVENTORY CARD
# ──────────────────────────────────────────────────────────────────────────

INV_W = 900


def _render_inventory_sync(
    avatar_bytes: bytes | None,
    name: str,
    balance: int,
    sections: list[dict],
) -> BytesIO:
    """Render an inventory card grouped by category.

    ``sections`` is a list of dicts:
        {"label": str, "items": [{"emoji": str, "name": str, "count": int, "desc": str}]}
    """
    row_h = 56
    section_header_h = 40
    # Compute total rows
    total_rows = sum(len(s["items"]) for s in sections)
    total_section_headers = len(sections)
    height = 130 + total_section_headers * section_header_h + max(1, total_rows) * row_h + 42
    canvas = _make_canvas(INV_W, height, radius=28)
    d = ImageDraw.Draw(canvas)

    # ── Header ──
    d.text((38, 28), "NIKO ECONOMY", fill=ACCENT, font=_bold(17))
    d.text((38, 54), f"{name}'s Inventory", fill=INK, font=_bold(34))
    balance_text = f"Balance  {int(balance):,} \U0001FA99"
    balance_font = _bold(17)
    balance_w = int(font_getlength(balance_font, balance_text))
    render_text_with_emojis(
        canvas, balance_text, balance_font,
        INV_W - 38 - balance_w, 41,
        emoji_size=17, fill=ACCENT_BRIGHT, bold=True,
    )

    # ── Sections ──
    y = 130
    for section in sections:
        items = section["items"]
        if not items:
            continue
        # Section header
        render_text_with_emojis(
            canvas, section["label"], _bold(20),
            48, y, emoji_size=20, fill=INK, bold=True,
        )
        y += section_header_h
        for item in items:
            _panel(canvas, 28, y, INV_W - 56, row_h - 8, radius=14)
            emoji = item.get("emoji", "\u2022")
            item_name = item.get("name", "Unknown")
            count = item.get("count", 0)
            desc = item.get("desc", "")
            # Item name with emoji
            render_text_with_emojis(
                canvas, f"{emoji}  {item_name}", _bold(18),
                48, y + 10, emoji_size=18, fill=INK, bold=True,
            )
            # Count badge (right side)
            count_text = f"\u00d7 {count}" if count != 1 else "\u00d7 1"
            cf = _bold(20)
            cw = int(cf.getlength(count_text))
            draw_text_with_fallback(
                d, (INV_W - 28 - 24 - cw, y + 10), count_text,
                size=20, bold=True, fill=ACCENT_BRIGHT,
            )
            # Description
            if desc:
                draw_text_with_fallback(
                    d, (48, y + 34), desc[:80],
                    size=12, fill=MUTED,
                )
            y += row_h

    # Footer
    total_items = sum(item["count"] for s in sections for item in s["items"])
    footer = f"{total_items} item{'s' if total_items != 1 else ''} total"
    draw_text_with_fallback(d, (38, height - 36), footer, size=13, fill=DIM)

    out = BytesIO()
    canvas.save(out, format="PNG", optimize=True)
    out.seek(0)
    return out


async def render_inventory_card(
    *,
    avatar_bytes: bytes | None,
    name: str,
    balance: int,
    sections: list[dict],
) -> BytesIO:
    return await asyncio.to_thread(
        _render_inventory_sync, avatar_bytes, name, balance, sections
    )


# ──────────────────────────────────────────────────────────────────────────
# Avatar fetch helper
# ──────────────────────────────────────────────────────────────────────────


async def fetch_avatar_bytes(url: str | None, *, size: int = 256) -> bytes | None:
    """
    Pull avatar bytes off-loop. Returns None on any failure so renderers
    can fall back to the placeholder glyph.
    """
    if not url:
        return None
    try:
        import requests  # local import keeps this module light to import
        # discord.Asset URLs already accept ?size=, but appending again is harmless
        sep = "&" if "?" in url else "?"
        full = f"{url}{sep}size={size}"
        r = await asyncio.to_thread(requests.get, full, timeout=5)
        if r.status_code == 200 and r.content:
            return r.content
    except Exception:
        return None
    return None
