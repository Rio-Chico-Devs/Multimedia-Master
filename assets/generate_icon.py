"""
Generates assets/icon.ico — the application icon.

The drawing says what the program does: a document page with a piece cut out
of it, the piece lifted away and tilted, casting a shadow over the page. That
is the collage editor in one glance. The previous icon was a "play" triangle
inherited from the multimedia suite, which told the user nothing about a PDF
cutting tool.

Built with Pillow, which the app already requires (see requirements.txt), so
anyone able to run the program can regenerate the icon. Everything is drawn
on a 1024px master and downsampled with LANCZOS to each icon size, which is
what keeps the small sizes from turning into mush.

Run:  python3 assets/generate_icon.py
      python3 assets/generate_icon.py --preview   (also writes icon_preview.png)
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

OUT     = Path(__file__).parent / "icon.ico"
PREVIEW = Path(__file__).parent / "icon_preview.png"
SIZES   = (16, 24, 32, 48, 64, 128, 256)

MASTER = 1024          # everything is drawn here, then downsampled

# App palette — the same navy/blue the launcher and CTk theme use.
_TOP    = (0x14, 0x28, 0x3c)
_BOTTOM = (0x1f, 0x6a, 0xa5)
_PAGE   = (0xFA, 0xFC, 0xFF)
_LINES  = (0xC2, 0xD2, 0xE4)
_ACCENT = (0x4F, 0xC3, 0xF7)


def _gradient(size: int) -> Image.Image:
    """Vertical navy → blue ramp."""
    strip = Image.new("RGB", (1, size))
    for y in range(size):
        t = y / max(size - 1, 1)
        strip.putpixel((0, y), tuple(
            int(_TOP[i] + (_BOTTOM[i] - _TOP[i]) * t) for i in range(3)))
    return strip.resize((size, size), Image.BICUBIC)


def _shadow(alpha: Image.Image, blur: int, offset: tuple[int, int],
            opacity: int) -> Image.Image:
    """A soft dark copy of a shape, for separating it from what is behind."""
    layer = Image.new("RGBA", alpha.size, (0, 0, 0, 0))
    layer.putalpha(alpha.point(lambda a: int(a * opacity / 255)))
    layer = layer.filter(ImageFilter.GaussianBlur(blur))
    moved = Image.new("RGBA", alpha.size, (0, 0, 0, 0))
    moved.paste(layer, offset)
    return moved


def _render_master(detail: bool = True) -> Image.Image:
    """Draw the icon at MASTER size.

    `detail=False` is the version used for 16 and 24 px: the text lines turn
    into a grey smudge at that scale and the lifted piece shrinks to nothing,
    so they go away and the cut piece is drawn larger and further out. Those
    are the sizes the taskbar and the title bar use, so they are worth their
    own drawing rather than a blind downsample.
    """
    S = MASTER
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # ── Badge: rounded square with the app gradient ───────────────────────
    badge_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(badge_mask).rounded_rectangle(
        [0, 0, S - 1, S - 1], radius=int(S * 0.225), fill=255)
    badge = _gradient(S).convert("RGBA")
    badge.putalpha(badge_mask)
    img.alpha_composite(badge)

    # ── The page, with a wedge missing from its top-right ─────────────────
    px0, py0, px1, py1 = int(S * .235), int(S * .215), int(S * .700), int(S * .820)
    # The cut runs right across the corner, so the hole reads as a hole even
    # at 16 px, where anything subtler disappears entirely.
    cut = [(int(S * .455), py0),
           (px1,           py0),
           (px1,           int(S * .510)),
           (int(S * .470), int(S * .340))]

    page = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    pd   = ImageDraw.Draw(page)
    pd.rounded_rectangle([px0, py0, px1, py1], radius=int(S * .035),
                         fill=_PAGE + (255,))
    # A few text lines: at medium sizes they say "document"; at 16 px they
    # blend into a neutral tint, which is the right behaviour.
    lh, gap = int(S * .026), int(S * .060)
    for i in range(5 if detail else 0):
        ly = int(S * .560) + i * gap
        if ly + lh > py1 - int(S * .045):
            break
        pd.rounded_rectangle(
            [px0 + int(S * .055), ly,
             px1 - int(S * .055) - (int(S * .110) if i == 4 else 0), ly + lh],
            radius=lh // 2, fill=_LINES + (255,))
    # Punch the wedge out. Drawing RGBA zero on an RGBA layer REPLACES the
    # pixels rather than blending, so this really removes them.
    pd.polygon(cut, fill=(0, 0, 0, 0))

    img.alpha_composite(_shadow(page.getchannel("A"),
                                blur=int(S * .018),
                                offset=(int(S * .010), int(S * .016)),
                                opacity=130))
    img.alpha_composite(page)

    # ── The cut piece, lifted and tilted ──────────────────────────────────
    frag = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    fd   = ImageDraw.Draw(frag)
    fd.polygon(cut, fill=_PAGE + (255,))
    fd.line(cut + [cut[0]], fill=_ACCENT + (255,), width=int(S * .013),
            joint="curve")
    frag = frag.rotate(-13, resample=Image.BICUBIC, center=(S // 2, S // 2))
    if not detail:
        # Bigger and pushed further clear of the page, so the silhouette still
        # says "a piece taken out" when it is only a handful of pixels wide.
        fw = int(S * 1.22)
        frag = frag.resize((fw, fw), Image.LANCZOS)
        frag = frag.crop(((fw - S) // 2, (fw - S) // 2,
                          (fw - S) // 2 + S, (fw - S) // 2 + S))

    lifted = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    lifted.paste(frag, (int(S * .055), int(S * -.070)) if detail
                 else (int(S * .085), int(S * -.105)))

    img.alpha_composite(_shadow(lifted.getchannel("A"),
                                blur=int(S * .024),
                                offset=(int(S * .014), int(S * .022)),
                                opacity=150))
    img.alpha_composite(lifted)

    # Keep everything inside the rounded badge — the lifted piece overhangs.
    out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    out.paste(img, (0, 0), badge_mask)
    return out


def _preview(master: Image.Image, small: Image.Image) -> None:
    """Strip of every shipped size, each drawn the way it really ships."""
    shown = [16, 24, 32, 48, 64, 128, 256]
    pad, w = 18, sum(s for s in shown) + 18 * (len(shown) + 1)
    strip = Image.new("RGB", (w, 256 + 2 * pad), (56, 56, 60))
    x = pad
    for s in shown:
        src   = (small if s <= SMALL_AT_OR_UNDER else master)
        frame = src.resize((s, s), Image.LANCZOS)
        strip.paste(frame, (x, pad + (256 - s) // 2), frame)
        x += s + pad
    strip.save(PREVIEW)
    print(f"Wrote {PREVIEW} (sizes shown: {shown})")


#: At or below this, use the simplified drawing.
SMALL_AT_OR_UNDER = 24


def main() -> None:
    master = _render_master(detail=True)
    small  = _render_master(detail=False)
    # Resize here rather than letting the ICO writer do it: LANCZOS on the
    # 1024px master is what keeps 16x16 readable.
    frames = [(small if s <= SMALL_AT_OR_UNDER else master)
              .resize((s, s), Image.LANCZOS) for s in SIZES]
    frames[-1].save(OUT, format="ICO",
                    sizes=[(s, s) for s in SIZES],
                    append_images=frames[:-1])
    print(f"Wrote {OUT} ({OUT.stat().st_size} bytes, sizes={SIZES})")
    if "--preview" in sys.argv:
        _preview(master, small)


if __name__ == "__main__":
    main()
