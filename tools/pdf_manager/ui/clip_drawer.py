"""
ClipDrawer — the right-hand panel that holds every clipping taken from the PDF.

This is the "drawer": a clipping cut out of page 3 lives here, not on page 3,
so it can be dropped onto page 17 later. Clippings stay in the drawer after
being placed, so the same piece can be reused as many times as wanted.

Each card shows the clipping over a checkerboard, because a free-form cut is
transparent outside the outline the user drew and a plain background would
make a white clipping indistinguishable from an empty one.

Selecting a card tells the editor to switch to "place" mode: the next click
on the page drops that clipping there.
"""
from __future__ import annotations

from typing import Callable

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from core.pdf_editor_engine import Clip


_THUMB_W = 158
_THUMB_H = 110

_CARD_IDLE = "#2a2a2a"
_CARD_SEL  = "#1f6aa5"
_CARD_HOV  = "#333333"


def _checkerboard(size: tuple[int, int],
                  light=(125, 125, 125), dark=(100, 100, 100),
                  cell: int = 8) -> Image.Image:
    """Classic transparency backdrop, so an empty area never reads as white."""
    img = Image.new("RGB", size, light)
    d   = ImageDraw.Draw(img)
    for y in range(0, size[1], cell):
        for x in range(0, size[0], cell):
            if (x // cell + y // cell) % 2:
                d.rectangle([x, y, x + cell - 1, y + cell - 1], fill=dark)
    return img


def _thumbnail(clip: Clip) -> Image.Image:
    im    = clip.image
    scale = min(_THUMB_W / im.width, _THUMB_H / im.height, 1.0)
    w     = max(1, int(im.width * scale))
    h     = max(1, int(im.height * scale))
    small = im.resize((w, h), Image.LANCZOS)
    back  = _checkerboard((w, h))
    back.paste(small, (0, 0), small)      # the clipping is its own mask
    return back


class ClipDrawer(ctk.CTkFrame):
    """Scrollable list of clippings.

    on_select(clip)  — a card was clicked; the editor should enter place mode
    on_delete(clip)  — the card's ✕ was clicked
    """

    def __init__(self, parent,
                 on_select: Callable[[Clip], None] | None = None,
                 on_delete: Callable[[Clip], None] | None = None,
                 **kw):
        kw.setdefault("corner_radius", 8)
        kw.setdefault("fg_color", ("#1a1a1a", "#1a1a1a"))
        super().__init__(parent, **kw)
        self._on_select = on_select or (lambda clip: None)
        self._on_delete = on_delete or (lambda clip: None)

        self._selected: Clip | None = None
        # Tk discards an image the moment nothing references it, so every
        # PhotoImage has to be held for as long as its card is on screen.
        self._cards: list[tuple[Clip, ctk.CTkFrame, ImageTk.PhotoImage]] = []

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 4))
        ctk.CTkLabel(header, text="🗂  Cassetto dei ritagli",
                     font=ctk.CTkFont(size=13, weight="bold"),
                     anchor="w").pack(side="left")
        self._count = ctk.CTkLabel(header, text="0", text_color="#777",
                                   font=ctk.CTkFont(size=11), anchor="e")
        self._count.pack(side="right")

        self._list = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self._list.grid(row=1, column=0, sticky="nsew", padx=6, pady=(0, 6))
        self._list.grid_columnconfigure(0, weight=1)

        self._empty = ctk.CTkLabel(
            self._list,
            text="Disegna un'area sulla pagina\ncon lo strumento ✎ Ritaglia.\n\n"
                 "I pezzi che tagli finiscono qui\ne puoi metterli su qualsiasi pagina.",
            text_color="#555", font=ctk.CTkFont(size=11),
            justify="center")
        self._empty.grid(row=0, column=0, pady=30, padx=8)

    # ── Public API ─────────────────────────────────────────────────────────

    @property
    def selected(self) -> Clip | None:
        return self._selected

    def refresh(self, clips: list[Clip]) -> None:
        """Rebuild the panel from the engine's drawer."""
        for _, card, _ in self._cards:
            card.destroy()
        self._cards.clear()

        # A clipping that was deleted must not stay selected, or the next
        # click on the page would try to place something that is gone.
        if self._selected is not None and self._selected not in clips:
            self._selected = None

        self._count.configure(text=str(len(clips)))
        if not clips:
            self._empty.grid()
            return
        self._empty.grid_remove()

        for row, clip in enumerate(clips):
            self._add_card(clip, row)

    def clear_selection(self) -> None:
        self._selected = None
        self._restyle()

    # ── Cards ──────────────────────────────────────────────────────────────

    def _add_card(self, clip: Clip, row: int) -> None:
        photo = ImageTk.PhotoImage(_thumbnail(clip))

        card = ctk.CTkFrame(self._list, corner_radius=6,
                            fg_color=_CARD_IDLE, cursor="hand2")
        card.grid(row=row, column=0, sticky="ew", pady=3, padx=2)
        card.grid_columnconfigure(0, weight=1)

        img_lbl = ctk.CTkLabel(card, text="", image=photo)
        img_lbl.grid(row=0, column=0, columnspan=2, pady=(6, 2), padx=6)

        ctk.CTkLabel(card, text=f"{clip.label}  ·  pag. {clip.page}",
                     font=ctk.CTkFont(size=10), text_color="#999",
                     anchor="w").grid(row=1, column=0, sticky="w",
                                      padx=(8, 2), pady=(0, 6))

        ctk.CTkButton(card, text="✕", width=24, height=22,
                      fg_color="transparent", hover_color="#7a1c1c",
                      font=ctk.CTkFont(size=11),
                      command=lambda c=clip: self._on_delete(c)
                      ).grid(row=1, column=1, sticky="e", padx=(2, 6), pady=(0, 6))

        # The card is a stack of widgets; a click must count wherever it lands,
        # so every child gets the same binding.
        for w in (card, img_lbl, *card.winfo_children()):
            if isinstance(w, ctk.CTkButton):
                continue
            try:
                w.bind("<Button-1>", lambda _e, c=clip: self._select(c))
            except Exception:
                pass

        self._cards.append((clip, card, photo))

    def _select(self, clip: Clip) -> None:
        self._selected = clip
        self._restyle()
        self._on_select(clip)

    def _restyle(self) -> None:
        for clip, card, _ in self._cards:
            card.configure(fg_color=_CARD_SEL if clip is self._selected
                           else _CARD_IDLE)
