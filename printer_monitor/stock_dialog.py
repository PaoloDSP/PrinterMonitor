"""Fenêtre « Stock des consommables » (calcul : printer_monitor/stock.py)."""

import datetime as _dt
import logging
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import stock as S
from .theme import ROW_CRITICAL, ROW_LOW, style_toplevel
from .window_state import setup_secondary_window

CACHE_FILE = "printer_monitor_stock_cache.json"
ROW_URGENT = "#fed7aa"   # orange : épuisé avant l'arrivée d'une commande

COLUMNS = (
    ("label", "Référence", 230, "w"),
    ("types", "Type", 130, "w"),
    ("models", "Modèles", 150, "w"),
    ("inventory", "Inventaire", 70, "center"),
    ("entries", "+ Entrées", 70, "center"),
    ("exits", "− Sorties", 70, "center"),
    ("stock", "Stock actuel", 80, "center"),
    ("per_month", "Conso / mois", 85, "center"),
    ("alerts", "En alerte", 70, "center"),
    ("reorder", "Seuil", 55, "center"),
    ("target", "Stock cible", 75, "center"),
    ("to_order", "À commander", 85, "center"),
    ("status", "Statut", 95, "center"),
)


SAFETY_LABEL = "Marge de sécurité (unités, références sorties au moins 1 fois par mois)"


def reorder_help(settings):
    """Explication du calcul affichée dans les fenêtres de stock."""
    return (f"Seuil = besoin pendant le délai de livraison ({settings['lead_days']} j, au moins "
            f"les consommables en alerte dans Printer Monitor) + {settings['safety_units']} de "
            f"marge si la référence sort au moins 1 fois par mois. On ne commande que si "
            f"stock + en commande ≤ seuil, jusqu'au stock cible = seuil + "
            f"{settings['coverage_days']} j de consommation.")


def _fmt(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


class StockWindow:
    """Fenêtre de suivi du stock et de proposition de commande."""

    def __init__(self, app):
        self.app = app
        self.settings = self._settings()
        self.inventories = {}
        self.lines = []
        self.unmatched = []
        self._loading = False

        self.win = win = tk.Toplevel(app.root)
        win.title("Stock des consommables")
        style_toplevel(win)
        setup_secondary_window(win, "stock", default_size=(1250, 680), min_size=(900, 460))
        win.transient(app.root)

        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=8, pady=(8, 4))
        ttk.Label(bar, text="Site :").pack(side="left")
        self.site_var = tk.StringVar(value=self.settings.get("site", ""))
        self.site_combo = ttk.Combobox(bar, textvariable=self.site_var, state="readonly", width=18)
        self.site_combo.pack(side="left", padx=(4, 12))
        self.site_combo.bind("<<ComboboxSelected>>", lambda _e: self.reload())
        self.only_order_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="Seulement les références à commander",
                        variable=self.only_order_var, command=self._fill).pack(side="left")
        ttk.Button(bar, text="Exporter la proposition…", style="Accent.TButton",
                   command=self.export).pack(side="right", padx=(4, 0))
        ttk.Button(bar, text="Paramètres…", command=self.edit_settings).pack(side="right", padx=4)
        ttk.Button(bar, text="Actualiser", command=self.reload).pack(side="right", padx=4)

        self.info_var = tk.StringVar(value="Chargement…")
        ttk.Label(win, textvariable=self.info_var, style="Muted.TLabel",
                  justify="left").pack(fill="x", padx=10, pady=(0, 4))

        frame = ttk.Frame(win)
        frame.pack(fill="both", expand=True, padx=8, pady=4)
        self.tree = ttk.Treeview(frame, columns=[c[0] for c in COLUMNS], show="headings",
                                 selectmode="extended")
        for key, title, width, anchor in COLUMNS:
            self.tree.heading(key, text=title, anchor=anchor)
            self.tree.column(key, width=width, anchor=anchor,
                             stretch=key in ("label", "models"))
        vs = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        vs.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.tag_configure("Rupture", background=ROW_CRITICAL)
        self.tree.tag_configure("Urgent", background=ROW_URGENT)
        self.tree.tag_configure("À commander", background=ROW_LOW)

        bottom = ttk.Frame(win)
        bottom.pack(fill="x", padx=8, pady=(2, 8))
        self.unmatched_btn = ttk.Button(bottom, text="", command=self.show_unmatched)
        self.status_var = tk.StringVar(value="")
        ttk.Label(bottom, textvariable=self.status_var, style="Muted.TLabel").pack(side="left")

        self.reload(first=True)

    # ── Paramètres ─────────────────────────────────────────────────────────

    def _settings(self):
        cfg = dict(S.DEFAULT_SETTINGS)
        cfg.update((getattr(self.app, "config", {}) or {}).get("stock", {}) or {})
        roots = [Path.cwd(), Path(__file__).resolve().parent.parent]
        if not cfg.get("conso_dir"):
            cfg["conso_dir"] = S.detect_folder("conso", roots)
        if not cfg.get("inventaire_dir"):
            cfg["inventaire_dir"] = S.detect_folder("inventaire", roots)
        return cfg

    def _save_settings(self):
        try:
            from .config import save_json_config
            stored = dict(self.app.config.get("stock", {}) or {})
            stored.update(self.settings)
            self.app.config["stock"] = stored
            save_json_config(self.app.config)
        except Exception:
            logging.exception("Paramètres du stock non enregistrés")

    def edit_settings(self):
        dlg = tk.Toplevel(self.win)
        dlg.title("Paramètres du stock")
        style_toplevel(dlg)
        dlg.transient(self.win)
        dlg.grab_set()
        vars_ = {}
        rows = (
            ("conso_dir", "Dossier des fichiers journaliers", "dir"),
            ("inventaire_dir", "Dossier des inventaires", "dir"),
            ("lead_days", "Délai de livraison (jours)", "int"),
            ("coverage_days", "Couverture voulue après livraison (jours)", "int"),
            ("window_days", "Période d'analyse de la consommation (jours)", "int"),
            ("safety_units", SAFETY_LABEL, "int"),
        )
        for i, (key, label, kind) in enumerate(rows):
            ttk.Label(dlg, text=label).grid(row=i, column=0, sticky="w", padx=8, pady=4)
            var = tk.StringVar(value=str(self.settings.get(key, "")))
            vars_[key] = var
            ttk.Entry(dlg, textvariable=var, width=60 if kind == "dir" else 10).grid(
                row=i, column=1, sticky="ew" if kind == "dir" else "w", padx=8, pady=4)
            if kind == "dir":
                ttk.Button(dlg, text="…", width=3,
                           command=lambda v=var: v.set(filedialog.askdirectory(
                               parent=dlg, initialdir=v.get() or ".") or v.get())).grid(
                    row=i, column=2, padx=(0, 8))

        def ok():
            new = dict(self.settings)
            for key, _label, kind in rows:
                value = vars_[key].get().strip()
                if kind == "int":
                    try:
                        value = max(0, int(value))
                    except ValueError:
                        messagebox.showerror("Paramètres", f"Valeur invalide : {value}", parent=dlg)
                        return
                new[key] = value
            self.settings = new
            self._save_settings()
            dlg.destroy()
            self.reload(first=True)

        ttk.Button(dlg, text="Enregistrer", style="Accent.TButton", command=ok).grid(
            row=len(rows), column=0, columnspan=3, pady=10)
        dlg.columnconfigure(1, weight=1)
        setup_secondary_window(dlg, "stock_parametres", min_size=(560, 260))

    # ── Chargement (arrière-plan) ──────────────────────────────────────────

    def reload(self, first=False):
        if self._loading:
            return
        conso, inv_dir = self.settings.get("conso_dir"), self.settings.get("inventaire_dir")
        if not conso or not Path(conso).is_dir() or not inv_dir or not Path(inv_dir).is_dir():
            self.info_var.set("Dossiers des fichiers journaliers et des inventaires introuvables : "
                              "indiquez-les dans « Paramètres… ».")
            return
        self._loading = True
        site = self.site_var.get()
        self.info_var.set("Lecture des inventaires et des fichiers journaliers…")
        devices = list(getattr(self.app, "devices", []) or [])
        # Le calcul tourne dans un fil séparé ; il ne touche JAMAIS à Tk : il
        # dépose sa progression et son résultat dans une file que la fenêtre
        # consulte elle-même (Tk n'est pas sûr entre fils).
        self._queue = queue.Queue()
        threading.Thread(target=self._load, args=(site, first, devices),
                         name="stock-load", daemon=True).start()
        self.win.after(100, self._poll)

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
                    n, total = payload
                    self.info_var.set(f"Lecture des fichiers journaliers : {n}/{total}…")
                else:
                    self._loaded(*payload)
                    return
        except queue.Empty:
            pass
        self.win.after(100, self._poll)

    def _state_of(self, supply, device):
        if getattr(supply, "category", "") in ("toner", "drum"):
            return self.app._get_supply_state(supply, device)
        return self.app._get_other_supply_state(device, supply)

    def _load(self, site, first, devices):
        try:
            if first or not self.inventories:
                self.inventories = S.latest_inventories(self.settings["inventaire_dir"])
            sites = sorted(self.inventories)
            if not sites:
                raise RuntimeError("aucun inventaire exploitable dans le dossier des inventaires")
            if site not in self.inventories:
                site = self.settings.get("site") if self.settings.get("site") in sites else sites[0]
            inv = self.inventories[site]
            catalog = S.Catalog.from_inventory_workbook(inv.path)
            qty = S.read_inventory_quantities(inv.path, catalog)
            today = _dt.date.today()
            window = int(self.settings.get("window_days", 90))
            since = min(inv.date, today - _dt.timedelta(days=window))
            cache = S.MovementCache(Path.cwd() / CACHE_FILE)

            def progress(n, total):
                self._queue.put(("progress", (n, total)))
            movements = S.load_movements(self.settings["conso_dir"], since, cache, progress)
            alerts = S.alerts_by_group(catalog, devices, self._state_of, site)
            lines, unmatched = S.compute_stock(
                catalog, qty, inv.date, movements, site, today, alerts,
                lead_days=int(self.settings.get("lead_days", 15)),
                coverage_days=int(self.settings.get("coverage_days", 30)),
                window_days=window, safety_units=int(self.settings.get("safety_units", 1)))
            last = max((m.date for m in movements if S.site_matches(site, m.site)), default=None)
            result = (site, sites, inv, lines, unmatched, last, None)
        except Exception as exc:
            logging.exception("Calcul du stock impossible")
            result = (site, [], None, [], [], None, exc)
        self._queue.put(("done", result))

    def _loaded(self, site, sites, inv, lines, unmatched, last, error):
        self._loading = False
        if not self.win.winfo_exists():
            return
        if error is not None:
            self.info_var.set(f"Calcul impossible : {error}")
            return
        self.site_combo.configure(values=sites)
        self.site_var.set(site)
        if self.settings.get("site") != site:
            self.settings["site"] = site
            self._save_settings()
        self.inventory = inv
        self.lines, self.unmatched = lines, unmatched
        last_txt = _dt.date.fromisoformat(last).strftime("%d/%m/%Y") if last else "aucun"
        self.info_var.set(
            f"Inventaire du {inv.date.strftime('%d/%m/%Y')} ({Path(inv.path).name}) "
            f"+ mouvements journaliers jusqu'au {last_txt}. "
            f"{reorder_help(self.settings)}")
        self._fill()

    def _fill(self):
        self.tree.delete(*self.tree.get_children())
        shown = [l for l in self.lines if l.to_order > 0 or not self.only_order_var.get()]
        for ln in shown:
            self.tree.insert("", "end", values=(
                ln.label, ln.types, ln.models, _fmt(ln.inventory), _fmt(ln.entries),
                _fmt(ln.exits), _fmt(ln.stock), _fmt(ln.per_month), ln.alerts,
                ln.reorder or "", ln.target or "", ln.to_order or "", ln.status),
                tags=(ln.status,))
        n_rupture = sum(1 for l in self.lines if l.status == "Rupture")
        n_urgent = sum(1 for l in self.lines if l.status == "Urgent")
        n_order = sum(1 for l in self.lines if l.to_order > 0)
        units = sum(l.to_order for l in self.lines)
        self.status_var.set(f"{len(self.lines)} référence(s) — {n_rupture} en rupture — "
                            f"{n_urgent} urgente(s) — "
                            f"{n_order} à commander ({units} unité(s)).")
        if self.unmatched:
            self.unmatched_btn.configure(
                text=f"{len(self.unmatched)} mouvement(s) non rattaché(s)…")
            self.unmatched_btn.pack(side="right")
        else:
            self.unmatched_btn.pack_forget()

    # ── Actions ────────────────────────────────────────────────────────────

    def show_unmatched(self):
        lines = [f"{_dt.date.fromisoformat(m.date).strftime('%d/%m/%Y')}  "
                 f"{'sortie' if m.kind == 'out' else 'entrée'}  {m.model or '?'}  "
                 f"{m.type or m.ref or '?'}  {m.dsp}" for m in self.unmatched[:200]]
        messagebox.showinfo(
            "Mouvements non rattachés",
            "Ces mouvements ne correspondent à aucune référence de l'inventaire "
            "(modèle ou type absent du catalogue) :\n\n" + "\n".join(lines),
            parent=self.win)

    def export(self):
        if not self.lines:
            return
        site = self.site_var.get()
        default = f"Proposition commande {site} {_dt.date.today():%Y-%m-%d}.xlsx"
        path = filedialog.asksaveasfilename(
            parent=self.win, title="Exporter la proposition de commande",
            defaultextension=".xlsx", initialfile=default,
            filetypes=[("Classeur Excel", "*.xlsx")])
        if not path:
            return
        try:
            S.export_order_xlsx(path, self.lines, site, getattr(self, "inventory", None),
                                self.settings)
        except Exception as exc:
            messagebox.showerror("Export", f"Export impossible : {exc}", parent=self.win)
            return
        self.app.log_status(f"Proposition de commande exportée : {path}")


def open_stock_window(app):
    existing = getattr(app, "_stock_window", None)
    try:
        if existing is not None and existing.win.winfo_exists():
            existing.win.deiconify()
            existing.win.lift()
            return existing
    except Exception:
        pass
    app._stock_window = StockWindow(app)
    return app._stock_window
