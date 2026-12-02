"""
PDF Editor Engine — raster-based visual collage editing, zero UI dependencies.

Workflow:
  1. PdfEditorEngine.open(path)   → renders each page via pymupdf at 150 DPI
  2. engine.get_state(page_num)   → returns a PageState (lazy, on first access)
  3. engine.take_clip(page, pts)  → lifts a free-form region into the drawer
  4. engine.place_clip(clip, …)   → drops a drawer clipping on ANY page
  5. Snippet.x / Snippet.y        → move freely (editor canvas updates these)
  6. PageState.insert_space(y, n) → pushes content above/below
  7. engine.export(output)        → composites all edits → new PDF

The drawer (engine.clips) is the reason clippings do not belong to a page:
cut something out of page 3, turn to page 17, drop it there. A clipping stays
in the drawer after being placed, so it can be reused as often as wanted.

Clippings are RGBA and transparent outside the outline the user drew, so a
free-form shape does not paint the white corners of its bounding box over
whatever sits underneath.

All coordinates are in page-pixel space (at DPI=150).
The canvas layer is responsible for zoom conversion.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw


#: Files the editor opens as pictures rather than as documents. The editor
#: works on pixels either way — a PDF page is turned into one the moment it is
#: opened — so a photograph or a scan is the same job as a page, and refusing
#: it would be an arbitrary limit. Multi-frame files (TIFF, GIF) open as
#: several pages.
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".jpe", ".bmp", ".gif",
                  ".tif", ".tiff", ".webp", ".ppm", ".pgm"}


def is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_SUFFIXES


# ── Primitives ─────────────────────────────────────────────────────────────────

@dataclass
class Clip:
    """A free-form cutting held in the drawer, reusable on any page.

    The image is RGBA and transparent everywhere outside the outline the user
    drew: a lasso is not a rectangle, so without an alpha channel a clipping
    would carry the white corners of its bounding box and paint over whatever
    it is dropped onto.
    """
    image: Image.Image
    label: str
    page:  int            # page it was taken from, 1-based, shown in the drawer

    @property
    def w(self) -> int: return self.image.width
    @property
    def h(self) -> int: return self.image.height

    def clone(self) -> "Clip":
        return Clip(image=self.image.copy(), label=self.label, page=self.page)


@dataclass
class Snippet:
    """A Clip placed on a page at a position, free to be dragged around."""
    image: Image.Image   # RGBA, like the Clip it came from
    x:     int           # current position in page pixels
    y:     int

    @property
    def w(self) -> int: return self.image.width
    @property
    def h(self) -> int: return self.image.height

    def hit(self, px: int, py: int) -> bool:
        if not (self.x <= px < self.x + self.w
                and self.y <= py < self.y + self.h):
            return False
        # A free-form clipping is a rectangular image with transparent corners.
        # Testing the rectangle alone would let a click on empty space grab it,
        # which feels broken as soon as two clippings overlap.
        pixel = self.image.getpixel((px - self.x, py - self.y))
        if isinstance(pixel, tuple) and len(pixel) >= 4:
            return pixel[3] > 8
        # Not RGBA (shouldn't happen, but a clipping without an alpha channel
        # is simply opaque everywhere): fall back to the bounding box.
        return True

    def clone(self) -> "Snippet":
        return Snippet(image=self.image.copy(), x=self.x, y=self.y)


def _polygon_mask(size: tuple[int, int],
                  points: list[tuple[int, int]],
                  origin: tuple[int, int]) -> Image.Image:
    """White (255) inside the outline, black outside, in the clipping's own
    coordinates."""
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).polygon(
        [(x - origin[0], y - origin[1]) for x, y in points], fill=255)
    return mask


# ── Page state ─────────────────────────────────────────────────────────────────

class PageState:
    """
    Editing state for one PDF page.

    Internal representation:
      _bg       — the "background" PIL image that accumulates all erases and
                  space insertions.  Snippets are NOT baked into _bg; they
                  are overlaid at render time so they remain freely movable.
      snippets  — list of Snippet objects (drawn on top of _bg at compose time)
      _undo     — stack of (bg_copy, snippets_copy) for up to MAX_UNDO steps
    """

    MAX_UNDO = 30

    def __init__(self, base: Image.Image):
        self._bg      = base.convert("RGB")
        self.snippets: list[Snippet] = []
        self._undo:    list[tuple[bytes, list[Snippet]]] = []

    # ── Compose ───────────────────────────────────────────────────────────

    def compose(self) -> Image.Image:
        """Return the flattened page image (background + all snippets)."""
        result = self._bg.copy()
        for snip in self.snippets:
            # Clip to page bounds
            px, py = max(0, snip.x), max(0, snip.y)
            crop   = snip.image
            if px != snip.x or py != snip.y:
                dx = px - snip.x
                dy = py - snip.y
                crop = crop.crop((dx, dy, crop.width, crop.height))
            # The clipping is its own mask: only the pixels inside the outline
            # the user drew are painted, so the transparent bounding-box
            # corners leave whatever is underneath untouched.
            result.paste(crop, (px, py), crop)
        return result

    def background(self) -> Image.Image:
        """Background without snippets (used for canvas base layer)."""
        return self._bg.copy()

    # ── Edit operations ───────────────────────────────────────────────────

    #: Smallest outline worth cutting, in page pixels (either dimension).
    MIN_CLIP_SIZE = 4

    def lasso(self, points: list[tuple[int, int]], *,
              cut: bool, label: str, page: int) -> Clip | None:
        """Lift the free-form region enclosed by `points` off the page.

        `points` are page coordinates, in the order the user drew them; the
        outline is closed automatically. With `cut` the area is whitened on
        the page (and on any clipping already lying under it); without it the
        page is left untouched and the region is merely duplicated.

        Returns the Clip, which the caller stores in the drawer. Returns None
        when the outline is too small or degenerate to be worth anything.
        """
        if len(points) < 3:
            return None

        pw, ph = self.size
        pts = [(max(0, min(int(x), pw - 1)), max(0, min(int(y), ph - 1)))
               for x, y in points]

        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        x0, x1 = min(xs), max(xs) + 1
        y0, y1 = min(ys), max(ys) + 1
        if (x1 - x0) < self.MIN_CLIP_SIZE or (y1 - y0) < self.MIN_CLIP_SIZE:
            return None

        mask   = _polygon_mask((x1 - x0, y1 - y0), pts, (x0, y0))
        region = self.compose().crop((x0, y0, x1, y1)).convert("RGBA")
        region.putalpha(mask)
        clip = Clip(image=region, label=label, page=page)

        if cut:
            self._push_undo()
            self._erase(pts)
        return clip

    def place(self, clip: Clip, x: int, y: int) -> Snippet:
        """Drop a clipping from the drawer onto this page at (x, y).

        The page gets its own copy, so moving or cutting into it later never
        changes what is still sitting in the drawer.
        """
        self._push_undo()
        snip = Snippet(image=clip.image.copy(), x=int(x), y=int(y))
        self.snippets.append(snip)
        return snip

    def remove_snippet(self, snip: Snippet) -> bool:
        """Take a placed clipping back off the page."""
        if snip in self.snippets:
            self._push_undo()
            self.snippets.remove(snip)
            return True
        return False

    def _erase(self, pts: list[tuple[int, int]]) -> None:
        """White out the outline on the background, and clear it from every
        clipping already placed on the page.

        Both are needed: the region was cropped from the COMPOSED page, so
        whatever a placed clipping contributed there now lives in the new
        Clip as well. Erasing only the background would leave those pixels in
        two places at once, and dragging the new clipping away would reveal
        the copy left behind.
        """
        ImageDraw.Draw(self._bg).polygon(pts, fill=(255, 255, 255))
        for snip in self.snippets:
            local = [(x - snip.x, y - snip.y) for x, y in pts]
            hole  = Image.new("L", snip.image.size, 0)
            ImageDraw.Draw(hole).polygon(local, fill=255)
            alpha = snip.image.getchannel("A")
            alpha.paste(0, mask=hole)     # transparent wherever the lasso cut
            snip.image.putalpha(alpha)

    def insert_space(self, y: int, amount: int) -> None:
        """
        Insert (amount > 0) or remove (amount < 0) horizontal whitespace
        at page-pixel row y.  Adjusts snippet positions accordingly.
        """
        if amount == 0:
            return
        self._push_undo()
        self._bg = _shift_image(self._bg, y, amount)
        # Shift snippets that are entirely below the insertion point
        for snip in self.snippets:
            if snip.y >= y:
                snip.y = max(0, snip.y + amount)

    def undo(self) -> bool:
        if not self._undo:
            return False
        bg_bytes, snips = self._undo.pop()
        self._bg        = Image.open(io.BytesIO(bg_bytes)).convert("RGB")
        self.snippets   = snips
        return True

    # ── Internal ──────────────────────────────────────────────────────────

    def _push_undo(self):
        if len(self._undo) >= self.MAX_UNDO:
            self._undo.pop(0)
        snips_copy = [s.clone() for s in self.snippets]
        # Compress to PNG bytes: ~5–15× smaller than raw pixels in RAM
        # (a 150 DPI A4 page: ~5.6 MB raw → ~300–600 KB compressed)
        buf = io.BytesIO()
        self._bg.save(buf, format="PNG", optimize=True, compress_level=6)
        self._undo.append((buf.getvalue(), snips_copy))

    @property
    def size(self) -> tuple[int, int]:
        return self._bg.size   # (width, height) in page pixels


# ── Space helper ───────────────────────────────────────────────────────────────

def _shift_image(img: Image.Image, y: int, amount: int) -> Image.Image:
    """Insert or remove `amount` pixels of white space at row y."""
    w, h = img.size
    y     = max(0, min(y, h))

    if amount >= 0:
        new_h = h + amount
        out   = Image.new("RGB", (w, new_h), (255, 255, 255))
        out.paste(img.crop((0,  0, w,  y)), (0, 0))
        out.paste(img.crop((0,  y, w,  h)), (0, y + amount))
    else:
        remove = min(-amount, h - y)
        new_h  = max(h - remove, 1)
        out    = Image.new("RGB", (w, new_h), (255, 255, 255))
        out.paste(img.crop((0, 0, w, y)), (0, 0))
        if y + remove < h:
            out.paste(img.crop((0, y + remove, w, h)), (0, y))
    return out


# ── Page selection ─────────────────────────────────────────────────────────────

def parse_page_ranges(spec: str, total: int) -> tuple[list[int], list[str]]:
    """Turn "1-3, 7, 10-12" into 0-based page indices.

    Returns (pages, errors). Pages are sorted and de-duplicated: a selection
    is about WHICH pages to work on, not about reordering them, and "5,1"
    silently producing a reordered document would be a surprise.

    Entries are validated rather than clamped into nothing — "9-3", "0" and
    "80-90" on a 10-page file are reported, not quietly turned into an empty
    selection. An end past the last page is still clamped, so "1-999" keeps
    meaning "to the end".
    """
    pages: set[int] = set()
    errors: list[str] = []

    for raw in spec.split(","):
        part = raw.strip()
        if not part:
            continue
        try:
            if "-" in part:
                a, b = part.split("-", 1)
                first, last = int(a), int(b)
            else:
                first = last = int(part)
        except ValueError:
            errors.append(f"«{part}» non è un numero o un intervallo")
            continue

        if first < 1 or last < first or first > total:
            errors.append(f"«{part}» non è valido per un file di {total} pagine")
            continue

        pages.update(range(first - 1, min(last, total)))

    return sorted(pages), errors


# ── Engine ─────────────────────────────────────────────────────────────────────

class PdfEditorEngine:
    """
    Opens a PDF, manages per-page editing states, and exports the result.

    Required dependency: pymupdf  (pip install pymupdf)
    """

    DPI = 150   # render resolution — good quality/speed balance

    def __init__(self):
        self._doc    = None
        #: Set instead of _doc when the source is a picture. Kept open and
        #: seeked rather than decoded up front, so a 200-frame TIFF costs no
        #: more to open than a one-page PNG.
        self._img:    Image.Image | None = None
        self._frames  = 0
        self._states: list[PageState | None] = []
        self._path:   Path | None = None
        #: Source page index for each editor page. The editor can be pointed
        #: at a subset of a long document (see select_pages), so "page 2 of
        #: the editor" and "page 2 of the file" are not the same thing, and
        #: everything the user sees must quote the original number.
        self._pages:  list[int] = []
        #: The drawer. Clippings live on the document, not on the page they
        #: were cut from — that is the whole point: take from page 3, drop on
        #: page 17. They stay here after being placed, so one clipping can be
        #: reused as many times as wanted until it is deleted.
        self.clips:   list[Clip] = []
        self._seq     = 0

    # ── Open / close ──────────────────────────────────────────────────────

    def open(self, path: Path) -> int:
        """Open a PDF or an image file. Returns the page count (all pages)."""
        self.close()
        self._path = path

        if is_image(path):
            # Deliberately NOT through pymupdf, which can open images but
            # treats their pixels as points and hands back a copy resampled
            # to 150 DPI — a picture blown up by half and blurred for no
            # reason. Its own pixels are the best version of it there is.
            self._img    = Image.open(path)
            self._frames = getattr(self._img, "n_frames", 1)
        else:
            import fitz  # pymupdf
            self._doc = fitz.open(str(path))

        self._pages  = list(range(self._source_count))
        self._states = [None] * len(self._pages)
        # A drawer full of pieces of the previous document would be confusing
        # and would silently keep its pages in memory.
        self.clips.clear()
        self._seq = 0
        return len(self._pages)

    def select_pages(self, pages: list[int]) -> int:
        """Restrict the editor to `pages` (0-based indices into the file).

        Everything already done is discarded, so this is only meant to be
        called right after open(), before the user has edited anything.
        Returns how many pages the editor now holds.
        """
        total  = self._source_count
        if not total:
            return 0
        chosen = sorted({p for p in pages if 0 <= p < total})
        if not chosen:
            return len(self._pages)        # refuse to end up with nothing
        self._pages  = chosen
        self._states = [None] * len(chosen)
        self.clips.clear()
        self._seq = 0
        return len(self._pages)

    def source_page(self, page_num: int) -> int:
        """The 1-based page number in the ORIGINAL file, for display."""
        if 0 <= page_num < len(self._pages):
            return self._pages[page_num] + 1
        return page_num + 1

    @property
    def _source_count(self) -> int:
        """Pages (or frames) the opened file holds."""
        if self._img is not None:
            return self._frames
        return len(self._doc) if self._doc else 0

    @property
    def total_pages(self) -> int:
        """Pages in the file, regardless of how many are open."""
        return self._source_count

    # ── Drawer ────────────────────────────────────────────────────────────

    def take_clip(self, page_num: int, points: list[tuple[int, int]], *,
                  cut: bool = True) -> Clip | None:
        """Lasso a region on `page_num` and file it in the drawer."""
        self._seq += 1
        # Quote the page number from the FILE, not the editor's own index:
        # with a subset open, "pag. 2" would otherwise point at the wrong one.
        clip = self.get_state(page_num).lasso(
            points, cut=cut, label=f"Ritaglio {self._seq}",
            page=self.source_page(page_num))
        if clip is None:
            self._seq -= 1
            return None
        self.clips.append(clip)
        return clip

    def place_clip(self, clip: Clip, page_num: int, x: int, y: int) -> Snippet:
        """Drop a drawer clipping onto any page. It stays in the drawer."""
        return self.get_state(page_num).place(clip, x, y)

    def discard_clip(self, clip: Clip) -> bool:
        """Throw a clipping away. Copies already placed on pages are kept."""
        if clip in self.clips:
            self.clips.remove(clip)
            return True
        return False

    def close(self):
        if self._doc:
            self._doc.close()
            self._doc = None
        if self._img is not None:
            self._img.close()
            self._img = None
        self._frames = 0

    # ── Page access ───────────────────────────────────────────────────────

    def get_state(self, page_num: int) -> PageState:
        """Return (lazy-created) editing state for a page."""
        if self._states[page_num] is None:
            self._states[page_num] = PageState(self._render_page(page_num))
        return self._states[page_num]

    def _render_page(self, page_num: int) -> Image.Image:
        """Render editor page `page_num` — which may be any page of the file,
        since the editor can be pointed at a subset (see select_pages)."""
        if self._img is not None:
            self._img.seek(self._pages[page_num])
            # convert() copies, which matters: everything downstream draws on
            # the page it is handed, and that must not be the decoder's own
            # frame buffer, which the next seek() overwrites.
            return self._img.convert("RGB")

        import fitz
        mat = fitz.Matrix(self.DPI / 72, self.DPI / 72)
        pix = self._doc[self._pages[page_num]].get_pixmap(matrix=mat, alpha=False)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

    # ── Export ────────────────────────────────────────────────────────────

    def _page_dpi(self, page_num: int) -> float:
        """Pixels per inch of the composed page — what turns pixels back into
        a physical size when writing a PDF."""
        if self._img is None:
            return float(self.DPI)              # our own render resolution
        dpi = (self._img.info or {}).get("dpi")
        if isinstance(dpi, (tuple, list)) and dpi:
            try:
                value = float(dpi[0])
            except (TypeError, ValueError):
                value = 0.0
            if 20.0 <= value <= 2400.0:
                return value
        return 96.0            # what a picture with no opinion is shown at

    def export(self, output: Path,
               progress_cb: Callable[[float], None] | None = None) -> None:
        """
        Compose all edits and write the result — a PDF, or pictures if the
        chosen file name is one.
        """
        if is_image(output):
            self._export_images(output, progress_cb)
            return

        from reportlab.pdfgen import canvas as rl_canvas
        from reportlab.lib.utils import ImageReader

        # Only the pages the editor actually holds: opening a subset and
        # then saving the whole document back would not be what anyone who
        # picked three pages out of two hundred is asking for.
        n = self.page_count
        c = rl_canvas.Canvas(str(output))

        for i in range(n):
            state = self._states[i]
            img   = state.compose() if state else self._render_page(i)
            w, h  = img.size

            # A PDF is measured in points, not pixels. Writing the pixel count
            # as the page size made every exported page come out 150/72 times
            # too large — an A4 score printing at A2 — so convert through the
            # resolution the page was rendered at.
            dpi    = self._page_dpi(i)
            pw, ph = w * 72.0 / dpi, h * 72.0 / dpi

            c.setPageSize((pw, ph))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=92)
            buf.seek(0)
            c.drawImage(ImageReader(buf), 0, 0, pw, ph)
            c.showPage()

            if progress_cb:
                progress_cb((i + 1) / n)

        c.save()

    def _export_images(self, output: Path,
                       progress_cb: Callable[[float], None] | None = None
                       ) -> list[Path]:
        """Write each open page as its own picture, numbered if there is more
        than one. Returns the files written."""
        n     = self.page_count
        wrote = []

        for i in range(n):
            state = self._states[i]
            img   = state.compose() if state else self._render_page(i)

            dest = (output if n == 1 else
                    output.with_name(f"{output.stem}_{i + 1}{output.suffix}"))
            if dest.suffix.lower() in (".jpg", ".jpeg", ".jpe"):
                img.save(dest, quality=95)      # JPEG default (75) is visibly soft
            else:
                img.save(dest)
            wrote.append(dest)

            if progress_cb:
                progress_cb((i + 1) / n)

        return wrote

    # ── Properties ────────────────────────────────────────────────────────

    @property
    def page_count(self) -> int:
        """Pages currently open in the editor (not necessarily the whole file)."""
        return len(self._pages)
