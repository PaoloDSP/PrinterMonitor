"""Fenêtre « Versions des firmwares » (mode avancé)."""

import datetime as _dt
import logging
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import firmware as FW
from .device_kind import load_models_catalog, resolve_kinds
from .theme import ROW_OFFLINE, style_toplevel
from .window_state import setup_secondary_window


class FirmwareWindow:
    def __init__(self, app):
        self.app = app
        self.results = []
        self._stop = threading.Event()
        self._queue = queue.Queue()
        self._busy = False

        self.win = win = tk.Toplevel(app.root)
        win.title("Versions des firmwares")
        style_toplevel(win)
        setup_secondary_window(win, "firmwares", default_size=(1250, 700), min_size=(900, 460))
        win.transient(app.root)

        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=8, pady=(8, 4))
        ttk.Label(bar, text="Machines :").pack(side="left")
        self.imp_var = tk.BooleanVar(value=True)
        self.mfp_var = tk.BooleanVar(value=True)
        self.unknown_var = tk.BooleanVar(value=True)
        for text, var in (("IMP (imprimantes)", self.imp_var), ("MFP (multifonctions)", self.mfp_var),
                          ("type inconnu", self.unknown_var)):
            ttk.Checkbutton(bar, text=text, variable=var, command=self._fill).pack(side="left", padx=4)
        self.scan_btn = ttk.Button(bar, text="Relever les firmwares", style="Accent.TButton",
                                   command=self.start_scan)
        self.scan_btn.pack(side="left", padx=(12, 4))
        self.stop_btn = ttk.Button(bar, text="Arrêter", command=self._stop.set, state="disabled")
        self.stop_btn.pack(side="left", padx=4)
        self.export_btn = ttk.Button(bar, text="Exporter…", command=self.export, state="disabled")
        self.export_btn.pack(side="right")
        self.progress = ttk.Progressbar(bar, length=180, mode="determinate")
        self.progress.pack(side="right", padx=8)

        self.info_var = tk.StringVar()
        ttk.Label(win, textvariable=self.info_var, style="Muted.TLabel").pack(fill="x", padx=10)

        nb = ttk.Notebook(win)
        nb.pack(fill="both", expand=True, padx=8, pady=(4, 8))
        detail = ttk.Frame(nb)
        nb.add(detail, text="Par machine")
        cols = (("site", "Grand site", 130), ("tag", "Tatouage", 100), ("ip", "Adresse IP", 105),
                ("location", "Localisation", 220), ("model", "Modèle", 90),
                ("snmp_model", "Modèle (SNMP)", 150), ("kind", "Type", 150),
                ("firmware", "Firmware", 130), ("source", "Source", 200))
        self.tree = self._make_tree(detail, cols, stretch=("location", "source"))
        self.tree.tag_configure("off", background=ROW_OFFLINE)
        self.tree.bind("<Double-1>", self._show_descr)

        synth = ttk.Frame(nb)
        nb.add(synth, text="Synthèse par modèle")
        self.synth = self._make_tree(synth, (("model", "Modèle", 160), ("kind", "Type", 70),
                                             ("firmware", "Version du firmware", 220),
                                             ("count", "Machines", 90)), stretch=("firmware",))

        self._prepare_kinds()

    def _make_tree(self, parent, cols, stretch=()):
        tree = ttk.Treeview(parent, columns=[c[0] for c in cols], show="headings")
        for key, title, width in cols:
            tree.heading(key, text=title)
            tree.column(key, width=width, stretch=key in stretch)
        sb = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        return tree

    # ── Types IMP / MFP ───────────────────────────────────────────────────

    def _prepare_kinds(self):
        devices = list(getattr(self.app, "devices", []) or [])
        conso_dir = ((self.app.config.get("stock") or {}).get("conso_dir") or "")
        if not conso_dir:
            from .stock import detect_folder
            conso_dir = detect_folder("conso", [Path.cwd(), Path(__file__).resolve().parent.parent])
        try:
            catalog = load_models_catalog(conso_dir)
        except Exception:
            logging.exception("Catalogue des modèles illisible")
            catalog = {}
        resolve_kinds(devices, catalog)
        n = {"IMP": 0, "MFP": 0, "": 0}
        for d in devices:
            n[getattr(d, "device_kind", "")] = n.get(getattr(d, "device_kind", ""), 0) + 1
        self.info_var.set(f"{len(devices)} machine(s) dans la CMDB : {n['IMP']} IMP, {n['MFP']} MFP, "
                          f"{n['']} de type inconnu. Tous les Grands sites sont interrogés.")

    def _kinds(self):
        kinds = []
        if self.imp_var.get():
            kinds.append("IMP")
        if self.mfp_var.get():
            kinds.append("MFP")
        return kinds

    # ── Relevé ────────────────────────────────────────────────────────────

    def start_scan(self):
        if self._busy:
            return
        devices = FW.select_devices(getattr(self.app, "devices", []) or [], self._kinds(),
                                    self.unknown_var.get())
        if not devices:
            messagebox.showwarning("Firmwares", "Aucune machine ne correspond à la sélection "
                                   "(CMDB chargée ? type IMP / MFP coché ?).", parent=self.win)
            return
        self._busy = True
        self._stop.clear()
        self.scan_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.progress.configure(maximum=len(devices), value=0)
        self.info_var.set(f"Relevé de {len(devices)} machine(s)…")
        community, port = self.app.snmp_community.get(), self.app.snmp_port.get()

        def run():
            try:
                res = FW.scan_firmware(devices, community, port, stop_event=self._stop,
                                       progress=lambda n, t: self._queue.put(("progress", (n, t))))
                self._queue.put(("done", res))
            except Exception as exc:
                logging.exception("Relevé des firmwares")
                self._queue.put(("error", exc))

        threading.Thread(target=run, name="firmware-scan", daemon=True).start()
        self.win.after(150, self._poll)

    def _poll(self):
        try:
            if not self.win.winfo_exists():
                return
        except tk.TclError:
            return
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "progress":
                    self.progress.configure(value=payload[0])
                    self.info_var.set(f"Relevé : {payload[0]}/{payload[1]}…")
                else:
                    self._finished(kind, payload)
                    return
        except queue.Empty:
            pass
        self.win.after(150, self._poll)

    def _finished(self, kind, payload):
        self._busy = False
        self.scan_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        if kind == "error":
            self.info_var.set(f"Relevé impossible : {payload}")
            return
        self.results = payload
        self.scan_time = _dt.datetime.now()
        self.export_btn.configure(state="normal" if self.results else "disabled")
        self._fill()

    def _visible(self):
        kinds = set(self._kinds())
        return [r for r in self.results
                if r.kind in kinds or (not r.kind and self.unknown_var.get())]

    def _fill(self):
        if not self.results:
            return
        shown = self._visible()
        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(shown):
            self.tree.insert("", "end", iid=str(i), values=(
                r.site, r.tag, r.ip, r.location, r.model, r.snmp_model, FW.kind_label(r),
                r.firmware or "—", r.source), tags=("off",) if not r.reachable else ())
        self._shown = shown
        self.synth.delete(*self.synth.get_children())
        for model, kind, version, count in FW.summary_by_model(shown):
            self.synth.insert("", "end", values=(model, kind, version, count))
        found = sum(1 for r in shown if r.firmware)
        off = sum(1 for r in shown if not r.reachable)
        stopped = " (arrêté)" if self._stop.is_set() else ""
        self.info_var.set(f"Relevé{stopped} du {self.scan_time:%d/%m/%Y %H:%M} : {len(shown)} machine(s) "
                          f"affichée(s), firmware trouvé pour {found}, {off} injoignable(s). "
                          "Double-clic sur une ligne : description SNMP complète.")

    def _show_descr(self, event):
        item = self.tree.identify_row(event.y)
        if not item:
            return
        r = self._shown[int(item)]
        messagebox.showinfo(f"{r.tag or r.ip}",
                            f"Description SNMP :\n{r.sys_descr or '—'}\n\nModèle (SNMP) : "
                            f"{r.snmp_model or '—'}\nFirmware : {r.firmware or '—'}\n"
                            f"Source : {r.source}\n{('Erreur : ' + r.error) if r.error else ''}",
                            parent=self.win)

    def export(self):
        if not self.results:
            return
        from .table_export import ask_export_path
        path = ask_export_path(self.win, "Exporter les versions des firmwares",
                               f"Firmwares {_dt.date.today():%Y-%m-%d}")
        if not path:
            return
        try:
            FW.export(path, self._visible())
        except Exception as exc:
            messagebox.showerror("Export", f"Export impossible : {exc}", parent=self.win)
            return
        self.app.log_status(f"Versions des firmwares exportées : {path}")


def open_firmware_window(app):
    existing = getattr(app, "_firmware_window", None)
    try:
        if existing is not None and existing.win.winfo_exists():
            existing.win.deiconify()
            existing.win.lift()
            return existing
    except Exception:
        pass
    app._firmware_window = FirmwareWindow(app)
    return app._firmware_window
