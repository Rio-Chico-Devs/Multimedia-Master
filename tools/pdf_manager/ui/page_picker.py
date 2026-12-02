"""
PagePicker — asks which pages to open, for documents long enough that opening
all of them would be wasteful.

Shown only past a threshold (see edit_tab): on a short PDF the question is
noise, on a two-hundred-page scan it saves the user from scrolling through
pages they do not care about.

The dialog is deliberately a text field rather than a wall of thumbnails:
rendering previews of a long document is exactly the cost this screen exists
to avoid. It validates as you type and refuses to let you leave with a
selection that would open nothing.
"""
from __future__ import annotations

import customtkinter as ctk

from core.pdf_editor_engine import parse_page_ranges


class PagePicker(ctk.CTkToplevel):
    """Modal page chooser.

    Use the class method:
        pages = PagePicker.ask(parent, total)      # None if cancelled
    """

    @classmethod
    def ask(cls, parent, total: int) -> list[int] | None:
        dlg = cls(parent, total)
        parent.wait_window(dlg)
        return dlg.result

    def __init__(self, parent, total: int):
        super().__init__(parent)
        self.total  = total
        self.result: list[int] | None = None

        self.title("Quali pagine aprire?")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        ctk.CTkLabel(
            self, text=f"Questo file ha {total} pagine.",
            font=ctk.CTkFont(size=15, weight="bold"),
        ).pack(pady=(20, 2), padx=28)

        ctk.CTkLabel(
            self,
            text="Scegli quali aprire nell'editor. Aprirne poche rende tutto\n"
                 "più veloce — e il file che salverai conterrà solo queste.",
            text_color="#999", font=ctk.CTkFont(size=11), justify="center",
        ).pack(pady=(0, 14), padx=28)

        self._entry = ctk.CTkEntry(self, width=320, height=36,
                                   font=ctk.CTkFont(size=13),
                                   placeholder_text="es.  1-5, 8, 12-14")
        self._entry.pack(padx=28)
        self._entry.insert(0, f"1-{min(5, total)}")
        self._entry.bind("<KeyRelease>", lambda _e: self._validate())
        self._entry.bind("<Return>", lambda _e: self._confirm())

        self._feedback = ctk.CTkLabel(self, text="", font=ctk.CTkFont(size=11),
                                      justify="center", wraplength=330)
        self._feedback.pack(pady=(8, 4), padx=28)

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(pady=(6, 20), padx=28)

        ctk.CTkButton(row, text=f"Tutte ({total})", width=110, height=34,
                      fg_color="#2a2a2a", hover_color="#3a3a3a",
                      command=self._all).pack(side="left", padx=4)

        ctk.CTkButton(row, text="Annulla", width=90, height=34,
                      fg_color="#3a1f1f", hover_color="#512a2a",
                      command=self._cancel).pack(side="left", padx=4)

        self._btn_ok = ctk.CTkButton(row, text="Apri", width=110, height=34,
                                     font=ctk.CTkFont(size=13, weight="bold"),
                                     command=self._confirm)
        self._btn_ok.pack(side="left", padx=4)

        self._validate()
        self._entry.focus_set()
        self.after(10, self._centre_on, parent)

    # ── Internals ──────────────────────────────────────────────────────────

    def _centre_on(self, parent) -> None:
        try:
            self.update_idletasks()
            w, h = self.winfo_width(), self.winfo_height()
            x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - h) // 3
            self.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        except Exception:
            pass      # position is cosmetic; never let it break the dialog

    def _parse(self) -> tuple[list[int], list[str]]:
        return parse_page_ranges(self._entry.get(), self.total)

    def _validate(self) -> None:
        pages, errors = self._parse()
        if errors:
            self._feedback.configure(text="  ·  ".join(errors),
                                     text_color="#e57373")
        elif not pages:
            self._feedback.configure(text="Nessuna pagina selezionata.",
                                     text_color="#999")
        else:
            word = "pagina" if len(pages) == 1 else "pagine"
            self._feedback.configure(
                text=f"{len(pages)} {word} selezionate.", text_color="#81c784")
        # Errors are shown but do not block, as long as something valid
        # remains — "1-2, pippo" should still be able to open pages 1 and 2.
        self._btn_ok.configure(state="normal" if pages else "disabled")

    def _all(self) -> None:
        self.result = list(range(self.total))
        self.destroy()

    def _confirm(self) -> None:
        pages, _ = self._parse()
        if not pages:
            return
        self.result = pages
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()
