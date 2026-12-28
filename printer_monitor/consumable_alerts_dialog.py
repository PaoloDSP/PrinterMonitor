"""Fenêtre « Alertes bouteilles / agrafes » (mode avancé)."""

import datetime as _dt
import logging
import queue
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from . import consumable_alerts as CA
from .theme import ROW_CRITICAL, ROW_LOW, style_toplevel
from .window_state import setup_secondary_window


class ConsumableAlertsWindow:
    def __init__(self, app):
        self.app = app
        self.settings = dict(CA.DEFAULT_SETTINGS)
        self.settings.update((app.config.get("consumable_alerts") or {}))
        self.settings["recipients"] = dict(self.settings.get("recipients") or {})
        self.results = []
        self.grouped = {}
        self.scan_time = None
        self._stop = threading.Event()
        self._queue = queue.Queue()
        self._busy = False

        self.win = win = tk.Toplevel(app.root)
        win.title("Alertes bouteilles de récupération / agrafes")
        style_toplevel(win)
        setup_secondary_window(win, "alertes_bouteilles", default_size=(1100, 700),
                               min_size=(820, 480))
        win.transient(app.root)

        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=8, pady=(8, 4))
        self.scan_btn = ttk.Button(bar, text="Analyser tout le parc", style="Accent.TButton",
                                   command=self.start_scan)
        self.scan_btn.pack(side="left")
        self.stop_btn = ttk.Button(bar, text="Arrêter", command=self._stop.set, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        self.only_equipped_var = tk.BooleanVar(value=bool(self.settings.get("only_equipped_models", True)))
        ttk.Checkbutton(bar, text="Seulement les modèles équipés (bac toner / agrafes)",
                        variable=self.only_equipped_var,
                        command=lambda: self._remember("only_equipped_models",
                                                       bool(self.only_equipped_var.get()))).pack(
            side="left", padx=6)
        self.export_btn = ttk.Button(bar, text="Exporter…", command=self.export, state="disabled")
        self.export_btn.pack(side="right")
        self.progress = ttk.Progressbar(bar, length=220, mode="determinate")
        self.progress.pack(side="left", padx=6)
        self.info_var = tk.StringVar(value=self._idle_text())
        ttk.Label(bar, textvariable=self.info_var, style="Muted.TLabel").pack(side="left", padx=6)

        panes = ttk.PanedWindow(win, orient="vertical")
        panes.pack(fill="both", expand=True, padx=8, pady=4)

        # Imprimantes en alerte
        top = ttk.Frame(panes)
        panes.add(top, weight=3)
        ttk.Label(top, text="Imprimantes en alerte (tous les Grands sites)").pack(anchor="w")
        cols = (("site", "Grand site", 150), ("ip", "Adresse IP", 110), ("tag", "Tatouage", 100),
                ("model", "Modèle", 110), ("location", "Localisation", 260),
                ("bottle", "Bouteille récup.", 130), ("staples", "Agrafes", 110))
        self.tree = ttk.Treeview(top, columns=[c[0] for c in cols], show="headings")
        for key, title, width in cols:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, stretch=key == "location")
        sb = ttk.Scrollbar(top, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.tag_configure("full", background=ROW_CRITICAL)
        self.tree.tag_configure("alert", background=ROW_LOW)

        # Destinataires par Grand site
        bottom = ttk.Frame(panes)
        panes.add(bottom, weight=2)
        head = ttk.Frame(bottom)
        head.pack(fill="x")
        ttk.Label(head, text="Technicien destinataire par Grand site "
                             "(double-clic pour saisir l'adresse ; plusieurs adresses : « ; »)").pack(
            side="left")
        self.sites = ttk.Treeview(bottom, columns=("site", "alerts", "email"), show="headings",
                                  height=6)
        for key, title, width in (("site", "Grand site", 200), ("alerts", "Alertes", 70),
                                  ("email", "Adresse e-mail du technicien", 420)):
            self.sites.heading(key, text=title)
            self.sites.column(key, width=width, stretch=key == "email",
                              anchor="center" if key == "alerts" else "w")
        sb2 = ttk.Scrollbar(bottom, orient="vertical", command=self.sites.yview)
        self.sites.configure(yscrollcommand=sb2.set)
        sb2.pack(side="right", fill="y")
        self.sites.pack(fill="both", expand=True)
        self.sites.bind("<Double-1>", self.edit_recipient)

        foot = ttk.Frame(win)
        foot.pack(fill="x", padx=8, pady=(4, 8))
        ttk.Label(foot, text="Copie (CC) :").pack(side="left")
        self.cc_var = tk.StringVar(value=self.settings.get("cc", ""))
        cc = ttk.Entry(foot, textvariable=self.cc_var, width=30)
        cc.pack(side="left", padx=(4, 12))
        cc.bind("<FocusOut>", lambda _e: self._remember("cc", self.cc_var.get().strip()))
        ttk.Label(foot, text="Envoi :").pack(side="left")
        self.method_var = tk.StringVar(value=CA.METHOD_LABELS.get(self.settings["method"],
                                                                  CA.METHOD_LABELS["outlook_draft"]))
        method = ttk.Combobox(foot, textvariable=self.method_var, state="readonly", width=30,
                              values=list(CA.METHOD_LABELS.values()))
        method.pack(side="left", padx=4)
        method.bind("<<ComboboxSelected>>", self._method_changed)
        ttk.Button(foot, text="Serveur SMTP…", command=self.edit_smtp).pack(side="left", padx=4)
        ttk.Button(foot, text="Modèle de l'e-mail…", command=self.edit_template).pack(
            side="left", padx=4)
        self.send_btn = ttk.Button(foot, text="Envoyer les e-mails", style="Accent.TButton",
                                   command=self.send, state="disabled")
        self.send_btn.pack(side="right")

        self._fill_sites()

    # ── Réglages ───────────────────────────────────────────────────────────

    def _idle_text(self):
        n = len(getattr(self.app, "devices", []) or [])
        return f"{n} imprimante(s) dans la CMDB. Seules les bouteilles et agrafes sont lues."

    def _remember(self, key, value):
        self.settings[key] = value
        try:
            from .config import save_json_config
            stored = dict(self.app.config.get("consumable_alerts") or {})
            stored[key] = value
            self.app.config["consumable_alerts"] = stored
            save_json_config(self.app.config)
        except Exception:
            logging.exception("Réglages des alertes non enregistrés")

    def _method_changed(self, _event=None):
        label = self.method_var.get()
        key = next((k for k, v in CA.METHOD_LABELS.items() if v == label), "outlook_draft")
        self._remember("method", key)

    def edit_smtp(self):
        host = simpledialog.askstring("Serveur SMTP", "Serveur SMTP (relais d'entreprise) :",
                                      initialvalue=self.settings.get("smtp_host", ""), parent=self.win)
        if host is None:
            return
        port = simpledialog.askinteger("Serveur SMTP", "Port :", parent=self.win,
                                       initialvalue=int(self.settings.get("smtp_port") or 25))
        if port is None:
            return
        sender = simpledialog.askstring("Serveur SMTP", "Adresse de l'expéditeur :", parent=self.win,
                                        initialvalue=self.settings.get("smtp_from", ""))
        if sender is None:
            return
        self._remember("smtp_host", host.strip())
        self._remember("smtp_port", port)
        self._remember("smtp_from", sender.strip())

    def edit_template(self):
        TemplateEditor(self)

    def _preview_data(self):
        """(site, alertes) pour l'aperçu : la dernière analyse si elle a
        trouvé des alertes, sinon un exemple."""
        if self.grouped:
            site = next(iter(self.grouped))
            return site, self.grouped[site], self.scan_time
        sample = [
            CA.ScanResult(ip="10.0.0.21", tag="DSP0000001", site="GRAND SITE",
                          location="BATIMENT A / 2 ETG / BUREAU 201", model="X921",
                          bottle="Alerte", bottle_pct=3),
            CA.ScanResult(ip="10.0.0.22", tag="DSP0000002", site="GRAND SITE",
                          location="BATIMENT B / RDC / ACCUEIL", model="CS943",
                          bottle="Pleine", bottle_pct=0, staples="Alerte", staples_pct=5),
        ]
        return "GRAND SITE", sample, _dt.datetime.now()

    def _site_names(self):
        sites = {d.site for d in (getattr(self.app, "devices", []) or []) if getattr(d, "site", "")}
        sites |= set(self.grouped)
        sites |= set(self.settings["recipients"])
        return sorted(sites)

    def _fill_sites(self):
        self.sites.delete(*self.sites.get_children())
        for site in self._site_names():
            n = len(self.grouped.get(site, []))
            self.sites.insert("", "end", iid=site, values=(
                site, n if self.scan_time else "", self.settings["recipients"].get(site, "")))

    def edit_recipient(self, event=None):
        item = self.sites.identify_row(event.y) if event is not None else None
        item = item or (self.sites.selection() or [None])[0]
        if not item:
            return
        current = self.settings["recipients"].get(item, "")
        value = simpledialog.askstring(
            "Destinataire", f"Adresse e-mail du technicien pour « {item} » :",
            initialvalue=current, parent=self.win)
        if value is None:
            return
        recipients = dict(self.settings["recipients"])
        if value.strip():
            recipients[item] = value.strip()
        else:
            recipients.pop(item, None)
        self._remember("recipients", recipients)
        self._fill_sites()

    # ── Analyse ────────────────────────────────────────────────────────────

    def start_scan(self):
        devices = list(getattr(self.app, "devices", []) or [])
        if not devices:
            messagebox.showwarning("Analyse", "Aucune imprimante : chargez d'abord la CMDB.",
                                   parent=self.win)
            return
        if self._busy:
            return
        self.skipped = []
        self.all_devices = devices
        if self.only_equipped_var.get():
            conso_dir = ((self.app.config.get("stock") or {}).get("conso_dir") or "")
            if not conso_dir:
                from pathlib import Path
                from .stock import detect_folder
                conso_dir = detect_folder("conso", [Path.cwd(), Path(__file__).resolve().parent.parent])
            try:
                equipped, known = CA.load_equipment_catalog(conso_dir)
            except Exception:
                logging.exception("Catalogue des modèles équipés illisible")
                equipped, known = {}, set()
            self.learned = CA.LearnedEquipment()
            devices, self.skipped = CA.plan_scan(devices, equipped, known, self.learned.data)
        else:
            self.learned = CA.LearnedEquipment()
        if not devices:
            self.info_var.set(f"Aucune machine à analyser : {len(self.skipped)} exclue(s) "
                              "(modèles sans bac toner ni agrafes).")
            return
        self._busy = True
        self._stop.clear()
        self._started = _dt.datetime.now()
        self.scan_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.send_btn.configure(state="disabled")
        self.progress.configure(maximum=len(devices), value=0)
        excluded = f" ({len(self.skipped)} exclue(s) : modèles sans bac ni agrafes)" if self.skipped else ""
        self.info_var.set(f"Analyse de {len(devices)} imprimante(s){excluded}…")
        community = self.app.snmp_community.get()
        port = self.app.snmp_port.get()
        bottle_threshold = self.app.waste_toner_threshold.get()
        staples_threshold = int(self.settings.get("staples_threshold", 10))
        workers = int(self.settings.get("parallel_scans", 24) or 24)

        def run():
            try:
                results = CA.scan_fleet(
                    devices, community, port, bottle_threshold, staples_threshold, workers,
                    self._stop, progress=lambda n, t: self._queue.put(("progress", (n, t))))
                self._queue.put(("done", results))
            except Exception as exc:
                logging.exception("Analyse bouteilles / agrafes")
                self._queue.put(("error", exc))

        threading.Thread(target=run, name="conso-alerts-scan", daemon=True).start()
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
                    n, total = payload
                    self.progress.configure(value=n)
                    self.info_var.set(f"Analyse : {n}/{total}…")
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
            self.info_var.set(f"Analyse impossible : {payload}")
            return
        self.results = payload
        self.scan_time = _dt.datetime.now()
        duration = (self.scan_time - getattr(self, "_started", self.scan_time)).total_seconds()
        try:
            self.learned.update(self.results, {d.ip: d for d in getattr(self, "all_devices", [])})
            self.learned.save()
        except Exception:
            logging.exception("Mémoire des modèles non mise à jour")
        self.grouped = CA.group_alerts(self.results)
        self.tree.delete(*self.tree.get_children())
        for site, alerts in self.grouped.items():
            for r in alerts:
                bottle = (r.bottle + CA._fmt_pct(r.bottle_pct)) if r.bottle_alert else ""
                staples = (r.staples + CA._fmt_pct(r.staples_pct)) if r.staples_alert else ""
                tag = "full" if r.bottle == "Pleine" else "alert"
                self.tree.insert("", "end", values=(site, r.ip, r.tag, r.model, r.location,
                                                    bottle, staples), tags=(tag,))
        n_alert = sum(len(v) for v in self.grouped.values())
        n_off = sum(1 for r in self.results if not r.reachable or r.error)
        stopped = " (arrêtée)" if self._stop.is_set() else ""
        skipped = getattr(self, "skipped", [])
        excluded = f", {len(skipped)} exclue(s) (modèles sans bac ni agrafes)" if skipped else ""
        minutes, seconds = divmod(int(duration), 60)
        took = f"{minutes} min {seconds:02d} s" if minutes else f"{seconds} s"
        self.info_var.set(
            f"Analyse{stopped} du {self.scan_time:%d/%m/%Y %H:%M} en {took} : "
            f"{len(self.results)} imprimante(s) analysée(s){excluded}, "
            f"{n_alert} en alerte sur {len(self.grouped)} Grand(s) site(s), "
            f"{n_off} injoignable(s).")
        self._fill_sites()
        self.send_btn.configure(state="normal" if self.grouped else "disabled")
        self.export_btn.configure(state="normal" if self.results else "disabled")

    def export(self):
        if not self.results:
            return
        from .table_export import ask_export_path
        path = ask_export_path(self.win, "Exporter l'analyse bouteilles / agrafes",
                               f"Alertes bouteilles agrafes {_dt.date.today():%Y-%m-%d}")
        if not path:
            return
        try:
            CA.export(path, self.results)
        except Exception as exc:
            messagebox.showerror("Export", f"Export impossible : {exc}", parent=self.win)
            return
        self.app.log_status(f"Analyse bouteilles / agrafes exportée : {path}")

    # ── Envoi ──────────────────────────────────────────────────────────────

    def send(self):
        if not self.grouped:
            return
        self._remember("cc", self.cc_var.get().strip())
        mails = CA.build_mails(self.grouped, self.settings["recipients"],
                               self.settings.get("cc", ""), self.scan_time,
                               self.settings.get("template") or None)
        ready = [m for m in mails if m["to"]]
        missing = [m["site"] for m in mails if not m["to"]]
        if not ready:
            messagebox.showwarning("Envoi", "Aucun Grand site en alerte n'a d'adresse e-mail : "
                                   "double-cliquez sur un site pour la saisir.", parent=self.win)
            return
        method = self.settings.get("method", "outlook_draft")
        summary = "\n".join(f"- {m['site']} : {m['count']} alerte(s) -> {m['to']}" for m in ready)
        if missing:
            summary += "\n\nSans adresse (non envoyés) : " + ", ".join(missing)
        verb = ("ouvrir en brouillon dans Outlook" if method == "outlook_draft"
                else "envoyer" if method in ("outlook_send", "smtp")
                else "ouvrir dans la messagerie par défaut")
        if not messagebox.askyesno("Envoyer les alertes",
                                   f"{CA.METHOD_LABELS[method]}\n\nE-mails à {verb} :\n\n{summary}",
                                   parent=self.win):
            return
        self.send_btn.configure(state="disabled")
        self.info_var.set("Envoi en cours…")

        def run():
            try:
                res = CA.send_mails(ready, self.settings)
            except Exception as exc:
                res = {m["site"]: (False, str(exc)) for m in ready}
            self._queue.put(("sent", res))

        threading.Thread(target=run, name="conso-alerts-send", daemon=True).start()
        self.win.after(150, self._poll_send)

    def _poll_send(self):
        try:
            kind, res = self._queue.get_nowait()
        except queue.Empty:
            self.win.after(150, self._poll_send)
            return
        self.send_btn.configure(state="normal")
        lines = [f"{'OK' if ok else 'ÉCHEC'} — {site} : {msg}" for site, (ok, msg) in res.items()]
        n_ok = sum(1 for ok, _m in res.values() if ok)
        self.info_var.set(f"E-mails : {n_ok} réussi(s), {len(res) - n_ok} échec(s).")
        self.app.log_status(f"Alertes bouteilles / agrafes : {n_ok} e-mail(s) traité(s).")
        messagebox.showinfo("Envoi des alertes", "\n".join(lines), parent=self.win)


class TemplateEditor:
    """Éditeur du modèle d'e-mail : champs, variables à insérer, aperçu."""

    FIELDS = (
        ("subject", "Objet", "entry", "mail"),
        ("body", "Corps de l'e-mail", "text", "mail"),
        ("line", "Ligne par imprimante (dans {liste})", "text", "line"),
        ("bottle_almost", "Texte « bouteille presque pleine » (dans {alertes})", "entry", "alert"),
        ("bottle_full", "Texte « bouteille pleine » (dans {alertes})", "entry", "alert"),
        ("staples", "Texte « agrafes à remplacer » (dans {alertes})", "entry", "alert"),
    )

    def __init__(self, owner):
        self.owner = owner
        self.win = win = tk.Toplevel(owner.win)
        win.title("Modèle de l'e-mail d'alerte")
        style_toplevel(win)
        win.transient(owner.win)
        setup_secondary_window(win, "modele_mail_alertes", default_size=(1100, 680),
                               min_size=(860, 520))
        self.widgets = {}
        self._focused = "body"
        self._preview_after = None

        panes = ttk.PanedWindow(win, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=8, pady=8)
        left = ttk.Frame(panes)
        panes.add(left, weight=3)
        right = ttk.Frame(panes)
        panes.add(right, weight=2)

        tpl = CA.merged_template(owner.settings.get("template"))
        for key, label, kind, _scope in self.FIELDS:
            ttk.Label(left, text=label).pack(anchor="w", pady=(6, 1))
            if kind == "entry":
                w = ttk.Entry(left)
                w.insert(0, tpl[key])
                w.pack(fill="x")
            else:
                w = tk.Text(left, height=11 if key == "body" else 3, wrap="word",
                            font=("Segoe UI", 9), undo=True)
                w.insert("1.0", tpl[key])
                w.pack(fill="both", expand=key == "body")
            w.bind("<FocusIn>", lambda _e, k=key: self._set_focus(k))
            w.bind("<KeyRelease>", lambda _e: self._schedule_preview())
            self.widgets[key] = w

        ttk.Label(right, text="Variables (double-clic pour insérer dans le champ actif)").pack(
            anchor="w")
        self.vars = ttk.Treeview(right, columns=("var", "desc"), show="headings", height=9)
        self.vars.heading("var", text="Variable")
        self.vars.heading("desc", text="Contenu")
        self.vars.column("var", width=130, stretch=False)
        self.vars.column("desc", width=280)
        self.vars.pack(fill="x")
        self.vars.bind("<Double-1>", self._insert_variable)
        ttk.Label(right, text="Aperçu").pack(anchor="w", pady=(8, 1))
        self.preview = tk.Text(right, wrap="word", font=("Segoe UI", 9), state="disabled",
                               background="#f8fafc")
        self.preview.pack(fill="both", expand=True)

        buttons = ttk.Frame(win)
        buttons.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(buttons, text="Rétablir le modèle par défaut",
                   command=self.reset).pack(side="left")
        ttk.Button(buttons, text="Enregistrer", style="Accent.TButton",
                   command=self.save).pack(side="right")
        ttk.Button(buttons, text="Annuler", command=win.destroy).pack(side="right", padx=6)

        self._set_focus("body")
        self._refresh_preview()

    # ── Champs ──

    def _value(self, key):
        w = self.widgets[key]
        if isinstance(w, tk.Text):
            return w.get("1.0", "end-1c")
        return w.get()

    def _set_value(self, key, text):
        w = self.widgets[key]
        if isinstance(w, tk.Text):
            w.delete("1.0", "end")
            w.insert("1.0", text)
        else:
            w.delete(0, "end")
            w.insert(0, text)

    def template(self):
        return {key: self._value(key) for key, *_rest in self.FIELDS}

    def _set_focus(self, key):
        self._focused = key
        scope = next(s for k, _l, _k, s in self.FIELDS if k == key)
        self.vars.delete(*self.vars.get_children())
        for name, desc in CA.TEMPLATE_VARIABLES[scope]:
            self.vars.insert("", "end", values=("{%s}" % name, desc))

    def _insert_variable(self, event):
        item = self.vars.identify_row(event.y)
        if not item:
            return
        var = self.vars.item(item, "values")[0]
        w = self.widgets[self._focused]
        w.insert("insert", var)
        w.focus_set()
        self._schedule_preview()

    # ── Aperçu ──

    def _schedule_preview(self):
        if self._preview_after is not None:
            self.win.after_cancel(self._preview_after)
        self._preview_after = self.win.after(250, self._refresh_preview)

    def _refresh_preview(self):
        self._preview_after = None
        site, alerts, when = self.owner._preview_data()
        subject, body = CA.build_message(site, alerts, when, self.template())
        bad = CA.unknown_variables(self.template())
        text = f"Objet : {subject}\n\n{body}"
        if bad:
            text += "\n\n⚠ Variables inconnues (laissées telles quelles) : " + ", ".join(
                "{%s}" % v for vs in bad.values() for v in vs)
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", text)
        self.preview.configure(state="disabled")

    # ── Actions ──

    def reset(self):
        if not messagebox.askyesno("Modèle de l'e-mail",
                                   "Rétablir le modèle par défaut ?", parent=self.win):
            return
        for key, *_rest in self.FIELDS:
            self._set_value(key, CA.DEFAULT_TEMPLATE[key])
        self._refresh_preview()

    def save(self):
        tpl = self.template()
        bad = CA.unknown_variables(tpl)
        if bad and not messagebox.askyesno(
                "Modèle de l'e-mail",
                "Variables inconnues : " + ", ".join("{%s}" % v for vs in bad.values() for v in vs)
                + "\nElles apparaîtront telles quelles dans l'e-mail. Enregistrer quand même ?",
                parent=self.win):
            return
        # Seules les différences avec le modèle par défaut sont mémorisées :
        # une amélioration future du modèle par défaut profite aux champs
        # non personnalisés.
        custom = {k: v for k, v in tpl.items() if v != CA.DEFAULT_TEMPLATE[k]}
        self.owner._remember("template", custom)
        self.win.destroy()


def open_consumable_alerts(app):
    existing = getattr(app, "_conso_alerts_window", None)
    try:
        if existing is not None and existing.win.winfo_exists():
            existing.win.deiconify()
            existing.win.lift()
            return existing
    except Exception:
        pass
    app._conso_alerts_window = ConsumableAlertsWindow(app)
    return app._conso_alerts_window
