"""Fenêtre « Stock global (tous les sites) » — mode avancé.

Calcul : printer_monitor/stock_global.py (fichier de supervision SS2T)."""

import datetime as _dt
import logging
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import stock as S
from . import stock_global as G
from .stock_dialog import ROW_URGENT, SAFETY_LABEL, _fmt, reorder_help
from .theme import ROW_CRITICAL, ROW_LOW, ROW_OFFLINE, style_toplevel
from .window_state import setup_secondary_window

ALL_SITES = "Tous les sites"
FILTERS = (
    ("urgent", "Ruptures et urgences"),
    ("order", "Tout ce qui est à commander"),
    ("all", "Toutes les références"),
)

DETAIL_COLUMNS = (
    ("site", "Site", 120, "w"),
    ("label", "Référence", 190, "w"),
    ("types", "Type", 110, "w"),
    ("models", "Modèles", 120, "w"),
    ("stock", "Stock", 60, "center"),
    ("per_month", "Conso / mois", 85, "center"),
    ("days_left", "Jours de stock", 90, "center"),
    ("alerts", "En alerte", 65, "center"),
    ("reorder", "Seuil", 55, "center"),
    ("target", "Stock cible", 75, "center"),
    ("to_order", "À commander", 85, "center"),
    ("status", "Statut", 90, "center"),
    ("note", "Remarque", 200, "w"),
)
SITE_COLUMNS = (
    ("site", "Site", 180, "w"),
    ("date", "Inventaire du", 100, "center"),
    ("refs", "Références", 85, "center"),
    ("ruptures", "Ruptures", 80, "center"),
    ("urgents", "Urgentes", 80, "center"),
    ("order_refs", "Réf. à commander", 115, "center"),
    ("order_units", "Unités à commander", 125, "center"),
)
REF_COLUMNS = (
    ("label", "Référence", 210, "w"),
    ("types", "Type", 120, "w"),
    ("models", "Modèles", 150, "w"),
    ("stock", "Stock total", 80, "center"),
    ("per_month", "Conso / mois", 85, "center"),
    ("to_order", "À commander", 85, "center"),
    ("rupture_sites", "Sites en rupture", 200, "w"),
    ("urgent_sites", "Sites urgents", 160, "w"),
    ("status", "Statut", 90, "center"),
)


def _tree(parent, columns, stretch):
    frame = ttk.Frame(parent)
    tree = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings",
                        selectmode="extended")
    for key, title, width, anchor in columns:
        tree.heading(key, text=title, anchor=anchor)
        tree.column(key, width=width, anchor=anchor, stretch=key in stretch)
    vs = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=vs.set)
    vs.pack(side="right", fill="y")
    tree.pack(side="left", fill="both", expand=True)
    tree.tag_configure("Rupture", background=ROW_CRITICAL)
    tree.tag_configure("Urgent", background=ROW_URGENT)
    tree.tag_configure("À commander", background=ROW_LOW)
    tree.tag_configure("À vérifier", background=ROW_OFFLINE)
    return frame, tree


class GlobalStockWindow:
    """Supervision du stock de tous les sites à partir du fichier SS2T."""

    def __init__(self, app):
        self.app = app
        self.settings = self._settings()
        self.result = None
        self._loading = False

        self.win = win = tk.Toplevel(app.root)
        win.title("Stock global (tous les sites)")
        style_toplevel(win)
        setup_secondary_window(win, "stock_global", default_size=(1300, 720), min_size=(950, 480))
        win.transient(app.root)

        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=8, pady=(8, 4))
        ttk.Label(bar, text="Site :").pack(side="left")
        self.site_var = tk.StringVar(value=ALL_SITES)
        self.site_combo = ttk.Combobox(bar, textvariable=self.site_var, state="readonly",
                                       width=22, values=[ALL_SITES])
        self.site_combo.pack(side="left", padx=(4, 12))
        self.site_combo.bind("<<ComboboxSelected>>", lambda _e: self._fill())
        ttk.Label(bar, text="Afficher :").pack(side="left")
        self.filter_var = tk.StringVar(value=FILTERS[0][1])
        combo = ttk.Combobox(bar, textvariable=self.filter_var, state="readonly", width=26,
                             values=[label for _k, label in FILTERS])
        combo.pack(side="left", padx=(4, 12))
        combo.bind("<<ComboboxSelected>>", lambda _e: self._fill())
        ttk.Button(bar, text="Exporter…", style="Accent.TButton",
                   command=self.export).pack(side="right", padx=(4, 0))
        ttk.Button(bar, text="Copier le résumé", command=self.copy_summary).pack(side="right", padx=4)
        ttk.Button(bar, text="Paramètres…", command=self.edit_settings).pack(side="right", padx=4)
        ttk.Button(bar, text="Actualiser", command=self.reload).pack(side="right", padx=4)

        self.info_var = tk.StringVar(value="Chargement…")
        ttk.Label(win, textvariable=self.info_var, style="Muted.TLabel", justify="left",
                  wraplength=1200).pack(fill="x", padx=10, pady=(0, 4))

        self.notebook = nb = ttk.Notebook(win)
        nb.pack(fill="both", expand=True, padx=8, pady=4)
        frame, self.detail = _tree(nb, DETAIL_COLUMNS, ("label", "models", "note"))
        nb.add(frame, text="Détail par site")
        frame, self.by_site = _tree(nb, SITE_COLUMNS, ("site",))
        nb.add(frame, text="Synthèse par site")
        frame, self.by_ref = _tree(nb, REF_COLUMNS, ("label", "rupture_sites", "urgent_sites"))
        nb.add(frame, text="Par référence (tous sites)")
        # Double-clic sur un site de la synthèse : détail de ce site.
        self.by_site.bind("<Double-1>", self._open_site)

        bottom = ttk.Frame(win)
        bottom.pack(fill="x", padx=8, pady=(2, 8))
        self.status_var = tk.StringVar(value="")
        ttk.Label(bottom, textvariable=self.status_var, style="Muted.TLabel").pack(side="left")
        self.issues_btn = ttk.Button(bottom, text="", command=self.show_issues)

        self.reload()

    # ── Paramètres ─────────────────────────────────────────────────────────

    def _settings(self):
        config = getattr(self.app, "config", {}) or {}
        cfg = dict(G.DEFAULT_SETTINGS)
        # Mêmes délais que le stock d'un site tant qu'ils n'ont pas été réglés ici.
        for key in ("lead_days", "coverage_days", "window_days", "safety_units"):
            if key in (config.get("stock") or {}):
                cfg[key] = config["stock"][key]
        cfg.update(config.get("stock_global", {}) or {})
        return cfg

    def _ss2t_path(self):
        path = self.settings.get("ss2t_path") or ""
        if path and Path(path).is_file():
            return path
        return G.find_ss2t([Path.cwd(), Path(__file__).resolve().parent.parent])

    def _save_settings(self):
        try:
            from .config import save_json_config
            stored = dict(self.app.config.get("stock_global", {}) or {})
            stored.update(self.settings)
            self.app.config["stock_global"] = stored
            save_json_config(self.app.config)
        except Exception:
            logging.exception("Paramètres du stock global non enregistrés")

    def edit_settings(self):
        dlg = tk.Toplevel(self.win)
        dlg.title("Paramètres du stock global")
        style_toplevel(dlg)
        dlg.transient(self.win)
        dlg.grab_set()
        rows = (
            ("ss2t_path", "Fichier de supervision (SS2T)", "file"),
            ("inventory_date", "Date de l'inventaire (jj/mm/aaaa, vide = automatique)", "date"),
            ("lead_days", "Délai de livraison (jours)", "int"),
            ("coverage_days", "Couverture voulue après livraison (jours)", "int"),
            ("window_days", "Période d'analyse de la consommation (jours)", "int"),
            ("safety_units", SAFETY_LABEL, "int"),
        )
        vars_ = {}
        for i, (key, label, kind) in enumerate(rows):
            ttk.Label(dlg, text=label).grid(row=i, column=0, sticky="w", padx=8, pady=4)
            value = self.settings.get(key, "")
            if key == "ss2t_path" and not value:
                value = self._ss2t_path()
            var = tk.StringVar(value=str(value))
            vars_[key] = var
            ttk.Entry(dlg, textvariable=var, width=60 if kind == "file" else 12).grid(
                row=i, column=1, sticky="ew" if kind == "file" else "w", padx=8, pady=4)
            if kind == "file":
                ttk.Button(dlg, text="…", width=3, command=lambda v=var: v.set(
                    filedialog.askopenfilename(
                        parent=dlg, initialdir=str(Path(v.get()).parent) if v.get() else ".",
                        filetypes=[("Classeur Excel", "*.xlsx")]) or v.get())).grid(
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
                elif kind == "date" and value and S._to_date(value) is None:
                    messagebox.showerror("Paramètres", f"Date invalide : {value}", parent=dlg)
                    return
                new[key] = value
            self.settings = new
            self._save_settings()
            dlg.destroy()
            self.reload()

        ttk.Button(dlg, text="Enregistrer", style="Accent.TButton", command=ok).grid(
            row=len(rows), column=0, columnspan=3, pady=10)
        dlg.columnconfigure(1, weight=1)
        setup_secondary_window(dlg, "stock_global_parametres", min_size=(640, 260))

    # ── Chargement (arrière-plan) ──────────────────────────────────────────

    def reload(self):
        if self._loading:
            return
        path = self._ss2t_path()
        if not path:
            self.info_var.set("Fichier de supervision « SS2T….xlsx » introuvable à côté de "
                              "l'application : indiquez-le dans « Paramètres… ».")
            return
        self._loading = True
        self.info_var.set(f"Lecture de {Path(path).name}… (une dizaine de secondes à la "
                          "première ouverture, instantané ensuite tant que le fichier ne change pas)")
        devices = list(getattr(self.app, "devices", []) or [])
        # États d'alerte calculés ICI (fil principal : les seuils sont des
        # variables Tk), le fil de calcul ne reçoit que le résultat.
        states = self._alert_states(devices)
        self._queue = queue.Queue()
        threading.Thread(target=self._load, args=(path, devices, states, dict(self.settings)),
                         name="stock-global", daemon=True).start()
        self.win.after(150, self._poll)

    def _alert_states(self, devices):
        states = {}
        for device in devices:
            for supply in getattr(device, "supplies", []) or []:
                try:
                    if getattr(supply, "category", "") in ("toner", "drum"):
                        state = self.app._get_supply_state(supply, device)
                    else:
                        state = self.app._get_other_supply_state(device, supply)
                except Exception:
                    continue
                if state in ("critical", "low"):
                    states[id(supply)] = state
        return states

    def _load(self, path, devices, states, settings):
        # Fil séparé : ne touche JAMAIS à Tk (résultat déposé dans la file).
        try:
            raw = G.load_raw(path, Path.cwd() / G.CACHE_FILE)
            override = S._to_date(settings.get("inventory_date")) if settings.get("inventory_date") else None
            result = G.compute_global(raw, path, settings=settings, devices=devices,
                                      state_of=lambda s, _d: states.get(id(s), "normal"),
                                      override_date=override)
            self._queue.put(("done", (result, None)))
        except Exception as exc:
            logging.exception("Calcul du stock global impossible")
            self._queue.put(("done", (None, exc)))

    def _poll(self):
        try:
            if not self.win.winfo_exists():
                return
        except tk.TclError:
            return
        try:
            _kind, payload = self._queue.get_nowait()
        except queue.Empty:
            self.win.after(150, self._poll)
            return
        self._loaded(*payload)

    def _loaded(self, result, error):
        self._loading = False
        if error is not None:
            self.info_var.set(f"Calcul impossible : {error}")
            return
        self.result = result
        sites = [ALL_SITES] + list(result.sites)
        self.site_combo.configure(values=sites)
        if self.site_var.get() not in sites:
            self.site_var.set(ALL_SITES)
        dates = sorted(set(result.dates.values()))
        date_txt = (dates[0].strftime("%d/%m/%Y") if len(dates) == 1 else
                    f"du {dates[0]:%d/%m/%Y} au {dates[-1]:%d/%m/%Y} selon le site") if dates else "?"
        last = result.last_movement.strftime("%d/%m/%Y") if result.last_movement else "aucun"
        kits = (f" Kits (PMKIT) : inventaire du {result.pmkit_date:%d/%m/%Y}."
                if result.pmkit_date else "")
        self.info_var.set(
            f"{Path(result.path).name} — inventaire {date_txt} ({result.date_source}) "
            f"+ mouvements jusqu'au {last}.{kits} {reorder_help(self.settings)} "
            f"« Urgent » = stock épuisé avant l'arrivée d'une commande passée aujourd'hui.")
        self._fill()

    # ── Affichage ──────────────────────────────────────────────────────────

    def _filter_key(self):
        label = self.filter_var.get()
        return next((k for k, l in FILTERS if l == label), "urgent")

    def _fill(self):
        if self.result is None:
            return
        res = self.result
        site = self.site_var.get()
        key = self._filter_key()

        def keep(ln):
            if site != ALL_SITES and ln.site != site:
                return False
            if key == "urgent":
                return ln.status in ("Rupture", "Urgent")
            if key == "order":
                return ln.to_order > 0
            return True

        self.detail.delete(*self.detail.get_children())
        shown = [ln for ln in res.lines if keep(ln)]
        for ln in shown:
            self.detail.insert("", "end", values=(
                ln.site, ln.label, ln.types, ln.models, _fmt(G.stock_text(ln)),
                _fmt(ln.per_month),
                "" if ln.days_left is None or ln.status == "À vérifier" else _fmt(ln.days_left),
                ln.alerts or "", ln.reorder or "", ln.target or "", ln.to_order or "",
                ln.status, ln.note),
                tags=(ln.status,))

        self.by_site.delete(*self.by_site.get_children())
        for s in G.summary_by_site(res):
            tag = "Rupture" if s.ruptures else ("Urgent" if s.urgents else
                                                ("À commander" if s.to_order_units else ""))
            self.by_site.insert("", "end", iid=s.site, values=(
                s.site, s.inventory_date.strftime("%d/%m/%Y") if s.inventory_date else "",
                s.references, s.ruptures or "", s.urgents or "", s.to_order_refs or "",
                s.to_order_units or ""), tags=(tag,))

        self.by_ref.delete(*self.by_ref.get_children())
        for r in G.summary_by_reference(res):
            if key == "urgent" and r.status not in ("Rupture", "Urgent"):
                continue
            if key == "order" and r.to_order <= 0:
                continue
            self.by_ref.insert("", "end", values=(
                r.label, r.types, r.models, _fmt(r.stock), _fmt(r.per_month), r.to_order or "",
                ", ".join(r.rupture_sites), ", ".join(r.urgent_sites), r.status),
                tags=(r.status,))

        scope = [ln for ln in res.lines if site == ALL_SITES or ln.site == site]
        n_r = sum(1 for l in scope if l.status == "Rupture")
        n_u = sum(1 for l in scope if l.status == "Urgent")
        n_o = sum(1 for l in scope if l.to_order > 0)
        units = sum(l.to_order for l in scope)
        self.status_var.set(f"{len(shown)} ligne(s) affichée(s) — {n_r} rupture(s), "
                            f"{n_u} urgente(s), {n_o} référence(s) à commander "
                            f"({units} unité(s)).")
        n_issues = len(res.unmatched) + sum(res.unknown_sites.values()) + len(res.rejected)
        if n_issues:
            self.issues_btn.configure(text=f"{n_issues} ligne(s) non prise(s) en compte…")
            self.issues_btn.pack(side="right")
        else:
            self.issues_btn.pack_forget()

    def _open_site(self, _event=None):
        sel = self.by_site.selection()
        if sel:
            self.site_var.set(sel[0])
            self.notebook.select(0)
            self._fill()

    # ── Actions ────────────────────────────────────────────────────────────

    def show_issues(self):
        res = self.result
        if res is None:
            return
        lines = []
        if res.rejected:
            lines.append("Date invalide (dans le futur) — à corriger dans le fichier :")
            lines += [f"  {k} du {d:%d/%m/%Y}  {ref}  {site}" for k, d, ref, site in res.rejected[:50]]
            lines.append("")
        if res.unknown_sites:
            lines.append("Site inconnu (absent des colonnes de l'inventaire) :")
            lines += [f"  « {s} » : {n} mouvement(s)" for s, n in res.unknown_sites.most_common(30)]
            lines.append("")
        if res.unmatched:
            lines.append("Référence non rattachée (modèle ou type absent du catalogue) :")
            lines += [f"  {_dt.date.fromisoformat(m.date):%d/%m/%Y}  {m.site}  "
                      f"{'sortie' if m.kind == 'out' else 'entrée'}  {m.model or '?'}  "
                      f"{m.type or m.ref or '?'}  {m.dsp}" for m in res.unmatched[:150]]
        messagebox.showinfo("Lignes non prises en compte", "\n".join(lines), parent=self.win)

    def copy_summary(self):
        if self.result is None:
            return
        text = G.summary_text(self.result, self.settings)
        self.win.clipboard_clear()
        self.win.clipboard_append(text)
        self.status_var.set("Résumé copié : collez-le dans un e-mail à la supervision consommables.")

    def export(self):
        if self.result is None:
            return
        default = f"Stock global {_dt.date.today():%Y-%m-%d}.xlsx"
        path = filedialog.asksaveasfilename(
            parent=self.win, title="Exporter le stock global", defaultextension=".xlsx",
            initialfile=default, filetypes=[("Classeur Excel", "*.xlsx")])
        if not path:
            return
        try:
            G.export_xlsx(path, self.result, self.settings)
        except Exception as exc:
            messagebox.showerror("Export", f"Export impossible : {exc}", parent=self.win)
            return
        self.app.log_status(f"Stock global exporté : {path}")


def open_global_stock_window(app):
    existing = getattr(app, "_global_stock_window", None)
    try:
        if existing is not None and existing.win.winfo_exists():
            existing.win.deiconify()
            existing.win.lift()
            return existing
    except Exception:
        pass
    app._global_stock_window = GlobalStockWindow(app)
    return app._global_stock_window
