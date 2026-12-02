"""
Edit Tab — visual PDF collage editor.

Layout:
  ┌────────────────────────────────────────────────────────────┐
  │  [Apri file] pag ◀ 1/5 ▶  Zoom [▾]  [✎][✥][↕]  [↩]       │ ← toolbar
  ├──────────────────────────────────────┬─────────────────────┤
  │                                      │  🗂 Cassetto        │
  │        EditorCanvas (scrollable)     │  ┌───────────────┐  │
  │                                      │  │  Ritaglio 1   │  │
  │                                      │  ├───────────────┤  │
  │                                      │  │  Ritaglio 2   │  │
  ├──────────────────────────────────────┴─────────────────────┤
  │  status bar                              [Salva]           │ ← bottom bar
  └────────────────────────────────────────────────────────────┘

Modes:
  ✎  Ritaglia — draw freehand around an area; it goes into the drawer
  ✥  Sposta   — drag clippings already placed on the page
  ↕  Spazio   — insert / remove horizontal white space

The drawer is the point of the whole screen: a clipping belongs to the
document, not to the page it came from, so you can cut on one page, turn to
another, and drop it there. Clicking a clipping arms "place" mode; the next
click on the page puts it down. Clippings stay in the drawer, so one piece
can be reused as often as wanted.

All heavy work (rendering, export) runs in background threads.
"""
from __future__ import annotations

import threading
from pathlib import Path

import tkinter as _tk

import customtkinter as ctk

from common.depmsg import pip_hint
from .editor_canvas import EditorCanvas
from .clip_drawer   import ClipDrawer
from .page_picker   import PagePicker
from .widgets       import StatusBar, adaptive_wraplength
from core.pdf_editor_engine import IMAGE_SUFFIXES, PdfEditorEngine, is_image


# ── Mode button colours ───────────────────────────────────────────────────────

_BTN_ACTIVE   = "#1f6aa5"
_BTN_INACTIVE = "#2a2a2a"
_BTN_HOVER    = "#1a5580"


class EditTab(ctk.CTkFrame):
    def __init__(self, parent, **kw):
        kw.setdefault("fg_color", "transparent")
        super().__init__(parent, **kw)

        self._engine    = PdfEditorEngine()
        self._page_num  = 0
        self._pdf_path: Path | None = None
        self._editor_mode = "lasso"

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._build_toolbar()
        self._build_canvas()
        self._build_bottom()

        self._set_mode("lasso")         # default mode
        self._set_controls_state(False) # disabled until PDF opened

        # Keyboard shortcuts — bind_all is blocked by CTk, so call the
        # underlying tkinter implementation directly to register on "all" tag.
        _tk.Misc.bind_all(self, "<Control-z>", lambda _: self._undo(), add="+")
        _tk.Misc.bind_all(self, "<Control-Z>", lambda _: self._undo(), add="+")
        _tk.Misc.bind_all(self, "<Control-s>", lambda _: self._save_pdf(), add="+")
        _tk.Misc.bind_all(self, "<Control-S>", lambda _: self._save_pdf(), add="+")
        _tk.Misc.bind_all(self, "<Prior>",     lambda _: self._prev_page(), add="+")
        _tk.Misc.bind_all(self, "<Next>",      lambda _: self._next_page(), add="+")  # PgDn

    # ── Toolbar ────────────────────────────────────────────────────────────

    def _build_toolbar(self):
        bar = ctk.CTkFrame(self, fg_color=("#1a1a1a", "#1a1a1a"),
                           corner_radius=8)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))

        # Legend on its own bottom strip: packed side="right" beside the
        # controls it used to overflow and get clipped on narrow windows.
        legend = (
            "✎ Disegna a mano libera intorno a ciò che vuoi ritagliare  ·  "
            "il pezzo finisce nel cassetto a destra  ·  "
            "cliccalo e poi clicca sulla pagina per incollarlo"
        )
        legend_lbl = ctk.CTkLabel(bar, text=legend, text_color="#555",
                                  font=ctk.CTkFont(size=10),
                                  anchor="w", justify="left",
                                  wraplength=700)
        legend_lbl.pack(side="bottom", fill="x", padx=12, pady=(0, 6))
        adaptive_wraplength(legend_lbl, margin=24)

        # Open button
        ctk.CTkButton(bar, text="📂  Apri file", width=110, height=30,
                      command=self._open_pdf).pack(side="left", padx=(8, 12))

        # Separator
        ctk.CTkFrame(bar, width=1, height=24, fg_color="#333").pack(
            side="left", padx=4)

        # Page navigation
        self._btn_prev = ctk.CTkButton(bar, text="◀", width=30, height=30,
                                        command=self._prev_page)
        self._btn_prev.pack(side="left", padx=(8, 2))

        self._page_lbl = ctk.CTkLabel(bar, text="—", width=130,
                                       font=ctk.CTkFont(size=12))
        self._page_lbl.pack(side="left", padx=2)

        self._btn_next = ctk.CTkButton(bar, text="▶", width=30, height=30,
                                        command=self._next_page)
        self._btn_next.pack(side="left", padx=(2, 8))

        # Separator
        ctk.CTkFrame(bar, width=1, height=24, fg_color="#333").pack(
            side="left", padx=4)

        # Zoom
        ctk.CTkLabel(bar, text="Zoom:", font=ctk.CTkFont(size=11)).pack(
            side="left", padx=(8, 2))
        self._zoom_var = ctk.StringVar(value="100%")
        self._zoom_menu = ctk.CTkOptionMenu(
            bar, variable=self._zoom_var, width=80, height=28,
            values=["50%", "75%", "100%", "125%", "150%", "200%"],
            command=self._on_zoom_change)
        self._zoom_menu.pack(side="left", padx=(0, 8))

        # Separator
        ctk.CTkFrame(bar, width=1, height=24, fg_color="#333").pack(
            side="left", padx=4)

        # Mode buttons
        ctk.CTkLabel(bar, text="Strumento:",
                     font=ctk.CTkFont(size=11)).pack(side="left", padx=(8, 4))

        self._btn_snip  = self._mode_btn(bar, "✎  Ritaglia",  "lasso")
        self._btn_drag  = self._mode_btn(bar, "✥  Sposta",    "drag")
        self._btn_space = self._mode_btn(bar, "↕  Spazio",    "space")

        self._btn_snip.pack(side="left", padx=2)
        self._btn_drag.pack(side="left", padx=2)
        self._btn_space.pack(side="left", padx=2)

        # Separator
        ctk.CTkFrame(bar, width=1, height=24, fg_color="#333").pack(
            side="left", padx=8)

        # Undo
        self._btn_undo = ctk.CTkButton(bar, text="↩  Annulla", width=90,
                                        height=30, fg_color="#2a2a2a",
                                        hover_color="#3a3a3a",
                                        command=self._undo)
        self._btn_undo.pack(side="left", padx=2)

    def _mode_btn(self, parent, label: str, mode: str) -> ctk.CTkButton:
        return ctk.CTkButton(
            parent, text=label, width=90, height=30,
            fg_color=_BTN_INACTIVE, hover_color=_BTN_HOVER,
            command=lambda m=mode: self._set_mode(m))

    # ── Canvas area ────────────────────────────────────────────────────────

    def _build_canvas(self):
        """Page on the left, drawer on the right.

        The split is a PanedWindow rather than a fixed grid so the user can
        decide how much room the drawer gets: a page of dense scans wants a
        wide canvas, a collage of many pieces wants a wide drawer.
        """
        split = _tk.PanedWindow(self, orient="horizontal",
                                sashwidth=6, bd=0,
                                bg="#111", sashrelief="flat")
        split.grid(row=1, column=0, sticky="nsew", pady=(0, 6))

        wrapper = ctk.CTkFrame(split, corner_radius=8,
                               fg_color=("#111", "#111"))
        wrapper.grid_rowconfigure(0, weight=1)
        wrapper.grid_columnconfigure(0, weight=1)

        self._editor = EditorCanvas(wrapper,
                                    on_change=self._on_canvas_change,
                                    on_lasso=self._on_lasso,
                                    on_place=self._on_place)
        self._editor.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)

        self._drawer = ClipDrawer(split,
                                  on_select=self._on_clip_selected,
                                  on_delete=self._on_clip_deleted)

        split.add(wrapper, stretch="always", minsize=320)
        split.add(self._drawer, stretch="never", minsize=180, width=260)
        self._split = split

    # ── Drawer wiring ──────────────────────────────────────────────────────

    def _on_lasso(self, points, cut: bool) -> None:
        """The user closed an outline and chose Taglia or Copia."""
        clip = self._engine.take_clip(self._page_num, points, cut=cut)
        if clip is None:
            self._status.err("Area troppo piccola — riprova disegnando più largo.")
            return
        if cut:
            # Only a cut changes the page underneath.
            self._editor.refresh()
        self._drawer.refresh(self._engine.clips)
        verb = "ritagliato" if cut else "copiato"
        self._status.ok(f"{clip.label} {verb} — ora è nel cassetto a destra.")

    def _on_clip_selected(self, clip) -> None:
        self._set_mode("place")
        self._status.info(
            f"{clip.label} pronto — clicca sulla pagina dove vuoi metterlo.")

    def _on_clip_deleted(self, clip) -> None:
        self._engine.discard_clip(clip)
        self._drawer.refresh(self._engine.clips)
        # Copies already placed on pages are deliberately left alone: the
        # drawer is a source of pieces, not a link to them.
        if self._editor_mode == "place" and self._drawer.selected is None:
            self._set_mode("lasso")
        self._status.info(f"{clip.label} eliminato dal cassetto.")

    def _on_place(self, x: int, y: int) -> None:
        clip = self._drawer.selected
        if clip is None:
            self._status.err("Scegli prima un ritaglio dal cassetto.")
            return
        # Drop it centred on the click: aiming with the top-left corner of an
        # irregular shape is guesswork.
        self._engine.place_clip(clip, self._page_num,
                                x - clip.w // 2, y - clip.h // 2)
        self._editor.refresh()
        self._on_canvas_change()
        self._status.ok(
            f"{clip.label} messo a pagina {self._page_num + 1}. "
            "Usa ✥ Sposta per spostarlo, o clicca ancora per un'altra copia.")

    # ── Bottom bar ─────────────────────────────────────────────────────────

    def _build_bottom(self):
        bot = ctk.CTkFrame(self, fg_color="transparent")
        bot.grid(row=2, column=0, sticky="ew")
        bot.grid_columnconfigure(0, weight=1)

        self._status = StatusBar(bot)
        self._status.grid(row=0, column=0, sticky="ew")

        self._btn_save = ctk.CTkButton(
            bot, text="💾  Salva il risultato",
            width=180, height=36,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._save_pdf)
        self._btn_save.grid(row=0, column=1, padx=(8, 0))

    # ── Open PDF ───────────────────────────────────────────────────────────

    def _open_pdf(self):
        from tkinter import filedialog
        images = " ".join(f"*{s}" for s in sorted(IMAGE_SUFFIXES))
        path = filedialog.askopenfilename(
            title="Apri PDF o immagine da modificare",
            filetypes=[("PDF e immagini", f"*.pdf {images}"),
                       ("PDF", "*.pdf"),
                       ("Immagini", images),
                       ("Tutti i file", "*.*")],
        )
        if not path:
            return
        self._pdf_path = Path(path)
        self._status.busy("Apertura e rendering in corso…")
        self.update_idletasks()

        threading.Thread(target=self._worker_open, daemon=True).start()

    #: Past this many pages, ask which ones to open instead of loading the
    #: lot. Below it the question would be pure friction.
    ASK_PAGES_OVER = 5

    def _worker_open(self):
        try:
            n = self._engine.open(self._pdf_path)
            # open() only parses the file — pages are rendered lazily — so it
            # is cheap to open everything first and narrow down afterwards.
            self.after(0, self._after_open, n)
        except ImportError:
            self.after(0, self._status.err,
                       f"pymupdf non disponibile — {pip_hint('pymupdf')}")
        except Exception as exc:
            self.after(0, self._status.err, str(exc))

    def _after_open(self, n: int) -> None:
        """Runs on the main thread: a modal dialog cannot be opened anywhere else."""
        if n > self.ASK_PAGES_OVER:
            chosen = PagePicker.ask(self, n)
            if chosen is None:
                # Cancelled — leave the editor exactly as it was rather than
                # half-loading a document the user decided against.
                self._status.info("Apertura annullata.")
                return
            n = self._engine.select_pages(chosen)

        self._page_num = 0
        self._load_current_page()
        # open()/select_pages() empty the drawer — the panel has to follow, or
        # it would still offer pieces of the previous document.
        self._drawer.refresh(self._engine.clips)
        self._set_mode("lasso")
        self._set_controls_state(True)

        total = self._engine.total_pages
        extra = f" di {total}" if n != total else ""
        unit  = "pagina" if n == 1 else "pagine"
        self._status.ok(
            f"Aperto: {self._pdf_path.name}  ({n} {unit}{extra})")

    # ── Page navigation ────────────────────────────────────────────────────

    def _load_current_page(self):
        state = self._engine.get_state(self._page_num)
        zoom  = self._parse_zoom()
        self._editor.load_state(state, zoom=zoom)
        total = self._engine.page_count
        src   = self._engine.source_page(self._page_num)
        # With a subset open, "2 / 3" alone hides WHICH page of the file this
        # is; the original number is what the user recognises.
        label = f"{self._page_num + 1} / {total}"
        if total != self._engine.total_pages:
            label += f"  (pag. {src})"
        self._page_lbl.configure(text=label)

    def _prev_page(self):
        if self._page_num > 0:
            self._page_num -= 1
            self._load_current_page()

    def _next_page(self):
        if self._page_num < self._engine.page_count - 1:
            self._page_num += 1
            self._load_current_page()

    # ── Zoom ───────────────────────────────────────────────────────────────

    def _parse_zoom(self) -> float:
        try:
            return int(self._zoom_var.get().rstrip("%")) / 100
        except ValueError:
            return 1.0

    def _on_zoom_change(self, _=None):
        self._editor.set_zoom(self._parse_zoom())

    # ── Mode ───────────────────────────────────────────────────────────────

    def _set_mode(self, mode: str):
        self._editor_mode = mode
        self._editor.set_mode(mode)
        for btn, m in [(self._btn_snip,  "lasso"),
                       (self._btn_drag,  "drag"),
                       (self._btn_space, "space")]:
            btn.configure(
                fg_color=_BTN_ACTIVE if m == mode else _BTN_INACTIVE)
        # Leaving place mode means the armed clipping is no longer armed; the
        # drawer must stop showing it as selected or the two disagree.
        if mode != "place":
            self._drawer.clear_selection()
        hints = {
            "lasso": "✎  Tieni premuto e disegna intorno all'area da ritagliare",
            "place": "📌  Clicca sulla pagina dove vuoi mettere il ritaglio",
            "drag":  "✥  Clicca e trascina un ritaglio già messo per spostarlo",
            "space": "↕  Clicca e trascina verso il basso per aggiungere spazio, verso l'alto per rimuoverlo",
        }
        self._status.info(hints.get(mode, ""))

    # ── Undo ───────────────────────────────────────────────────────────────

    def _undo(self):
        self._editor.undo()
        self._status.info("Operazione annullata.")

    # ── Save ───────────────────────────────────────────────────────────────

    def _save_pdf(self):
        if not self._pdf_path:
            return
        from tkinter import filedialog
        # Hand back what was handed in: a picture comes out a picture unless
        # the user asks for a PDF, which the format list still allows.
        src_ext = (self._pdf_path.suffix.lower()
                   if is_image(self._pdf_path) else ".pdf")
        kinds   = [("PDF", "*.pdf"), ("PNG", "*.png"),
                   ("JPEG", "*.jpg"), ("TIFF", "*.tif")]
        if src_ext != ".pdf":
            kinds.sort(key=lambda k: k[1] != f"*{src_ext}")

        out_path = filedialog.asksaveasfilename(
            title="Salva il risultato",
            defaultextension=src_ext,
            initialfile=self._pdf_path.stem + "_modificato" + src_ext,
            filetypes=kinds,
        )
        if not out_path:
            return
        output = Path(out_path)
        self._status.busy("Salvataggio in corso…")
        self._btn_save.configure(state="disabled")
        self.update_idletasks()

        threading.Thread(
            target=self._worker_save, args=(output,), daemon=True).start()

    def _worker_save(self, output: Path):
        try:
            def progress(p):
                self.after(0, self._status.busy,
                           f"Salvataggio… {int(p*100)}%")
            self._engine.export(output, progress_cb=progress)
            self.after(0, self._status.ok,
                       f"Salvato: {output.name}")
        except Exception as exc:
            self.after(0, self._status.err, str(exc))
        finally:
            self.after(0, lambda: self._btn_save.configure(state="normal"))

    # ── Helpers ────────────────────────────────────────────────────────────

    def _set_controls_state(self, enabled: bool):
        state = "normal" if enabled else "disabled"
        for w in (self._btn_prev, self._btn_next, self._btn_snip,
                  self._btn_drag, self._btn_space, self._btn_undo,
                  self._btn_save, self._zoom_menu):
            w.configure(state=state)

    def _on_canvas_change(self):
        """Called by EditorCanvas after any edit."""
        pass   # could update a dirty-flag indicator here
