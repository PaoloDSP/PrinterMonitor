"""Stock global de TOUS les sites (mode avancé, supervision consommables).

Source unique (LECTURE SEULE) : le classeur de supervision « SS2T_….xlsx »,
mis à jour chaque jour et construit comme un fichier journalier géant :

* feuille « Entrée » : réceptions de tous les sites (lieu de stockage) ;
* feuille « Sorties » : remplacements de tous les sites (secteur), avec la
  référence posée dans les colonnes de droite ;
* feuille « Dernier inventaire » : stock compté, une colonne par site,
  mise à jour en fin / début de mois (feuille « PMKIT » : kits, datée en B1) ;
* feuille « pointage inventaire » : mois des inventaires reçus par site ;
* feuille « DATA » : références unitaires, Lyreco, ComputaCenter.

La feuille d'inventaire ne porte pas de date : la date retenue pour chaque
site est la fin du dernier mois pointé dans « pointage inventaire » (la
consigne du classeur : « toujours la fin de mois »). Elle peut être forcée
dans les paramètres.

Le calcul est exactement celui du stock d'un site (printer_monitor/stock.py),
répété pour chaque site, puis consolidé : ruptures, urgences (stock épuisé
avant l'arrivée d'une commande), quantités à commander, vue par site et par
référence.
"""

from __future__ import annotations

import calendar
import datetime as _dt
import json
import logging
import os
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from . import stock as S

logger = logging.getLogger(__name__)

CACHE_FILE = "printer_monitor_ss2t_cache.json"
CACHE_VERSION = 1

DEFAULT_SETTINGS = {
    "ss2t_path": "",          # classeur de supervision (auto si vide)
    "inventory_date": "",     # jj/mm/aaaa pour forcer la date d'inventaire
    "lead_days": 15,
    "coverage_days": 30,
    "window_days": 90,
    "safety_units": 1,
}

# Au-delà de cet écart avec l'inventaire principal, l'inventaire des kits
# (feuille PMKIT) est jugé périmé.
PMKIT_MAX_AGE_DAYS = 92

# Pointage : marques qui ne correspondent PAS à un inventaire reçu.
_NOT_DONE = {"ABS", "ABSENT", "VACANCES", "PERSONNE", "FERIE", "NON", "KO", "-"}


# ── Recherche du classeur ──────────────────────────────────────────────────

def find_ss2t(roots=None) -> str:
    """Classeur « *SS2T*.xlsx » le plus récent à côté de l'application (ou un
    niveau de dossier en dessous)."""
    found = []
    for root in roots or [Path.cwd()]:
        root = Path(root)
        try:
            candidates = list(root.glob("*.xlsx")) + list(root.glob("*/*.xlsx"))
        except OSError:
            continue
        for p in candidates:
            if p.name.startswith("~$") or "SS2T" not in S.fold(p.name):
                continue
            try:
                found.append((p.stat().st_mtime, str(p)))
            except OSError:
                continue
    return max(found)[1] if found else ""


# ── Lecture brute (mise en cache) ──────────────────────────────────────────

def _sheet_like(wb, *words, exclude=()):
    for name in wb.sheetnames:
        f = S.fold(name)
        if all(w in f for w in words) and not any(x in f for x in exclude):
            return wb[name]
    return None


def _first_date(rows) -> Optional[str]:
    for r in rows:
        for v in r or ():
            if isinstance(v, (_dt.datetime, _dt.date)):
                d = v.date() if isinstance(v, _dt.datetime) else v
                return d.isoformat()
    return None


def _read_count_sheet(ws):
    """Feuille d'inventaire « une colonne par site » -> (sites, lignes, date).

    Lignes : [réf, type, marque, modèle, {site: quantité}] ; les lignes de
    section (« - TONERS - ») et les cellules non numériques sont ignorées."""
    if ws is None:
        return [], [], None
    rows = list(ws.iter_rows(values_only=True, max_col=60))
    header_i = next((i for i, r in enumerate(rows[:10])
                     if r and S.fold(r[0]).replace(" ", "") == "REFCONSO"), None)
    if header_i is None:
        return [], [], None
    header = rows[header_i]
    sites = [(j, S.fold(h)) for j, h in enumerate(header) if j >= 4 and h and S.fold(h)]
    out = []
    for r in rows[header_i + 1:]:
        if not r or not r[0] or len(r) < 4 or not r[1]:
            continue
        qty = {}
        for j, site in sites:
            n = S._number(r[j]) if j < len(r) and r[j] is not None else None
            if n is not None:
                qty[site] = n
        out.append([str(r[0]), str(r[1]), str(r[2] or ""), str(r[3] or ""), qty])
    return [s for _j, s in sites], out, _first_date(rows[:header_i])


def _read_pointage(ws):
    if ws is None:
        return None
    rows = [list(r) for r in ws.iter_rows(values_only=True, max_col=20)]
    if not rows:
        return None
    months = [S.MONTHS.get(S.fold(h)) if h else None for h in rows[0]]
    marks = {}
    for r in rows[1:]:
        if not r or not r[0]:
            continue
        marks[S.fold(r[0])] = [S.fold(v) if v is not None else "" for v in r]
    return {"months": months, "marks": marks}


def read_raw(path, today=None) -> dict:
    """Toutes les données utiles du classeur (sérialisables en JSON)."""
    today = today or _dt.date.today()
    latest = today + _dt.timedelta(days=1)     # au-delà : date mal saisie
    wb = S._load_workbook(path)
    try:
        inv_ws = _sheet_like(wb, "DERNIER", "INVENTAIRE") or _sheet_like(
            wb, "INVENTAIRE", exclude=("POINTAGE", "PMKIT"))
        sites, inv_rows, inv_date = _read_count_sheet(inv_ws)
        _pm_sites, pm_rows, pm_date = _read_count_sheet(_sheet_like(wb, "PMKIT"))
        ws = S._sheet(wb, "DATA")
        data_rows = []
        if ws is not None:
            for r in ws.iter_rows(min_row=2, values_only=True, max_col=16):
                data_rows.append([None if v is None else str(v) for v in r])
        pointage = _read_pointage(_sheet_like(wb, "POINTAGE", "INVENTAIRE"))
        rejected = []
        movements = []
        ws = S._sheet(wb, "Entrée") or S._sheet(wb, "Entrées")
        if ws is not None:
            movements += S.read_entry_rows(ws.iter_rows(values_only=True, max_col=S.ENTRY_MAX_COL),
                                           latest=latest, rejected=rejected)
        ws = S._sheet(wb, "Sorties")
        if ws is not None:
            movements += S.read_exit_rows(ws.iter_rows(values_only=True, max_col=S.EXIT_MAX_COL),
                                          latest=latest, rejected=rejected)
    finally:
        wb.close()
    return {
        "sites": sites, "inventory": inv_rows, "inventory_date": inv_date,
        "pmkit": pm_rows, "pmkit_date": pm_date, "data": data_rows,
        "pointage": pointage, "movements": [asdict(m) for m in movements],
        "rejected": [[k, d.isoformat(), ref, site] for k, d, ref, site in rejected],
    }


def load_raw(path, cache_path=None, today=None) -> dict:
    """``read_raw`` avec cache disque (chemin + taille + date de modification) :
    le classeur n'est relu que s'il a changé."""
    st = os.stat(path)
    key = {"path": str(path), "size": st.st_size, "mtime": int(st.st_mtime),
           "version": CACHE_VERSION}
    if cache_path:
        try:
            cached = json.loads(Path(cache_path).read_text(encoding="utf-8"))
            if cached.get("key") == key:
                return cached["raw"]
        except Exception:
            pass
    raw = read_raw(path, today)
    if cache_path:
        try:
            Path(cache_path).write_text(json.dumps({"key": key, "raw": raw}, ensure_ascii=False),
                                        encoding="utf-8")
        except Exception:
            logger.warning("Cache SS2T non enregistré", exc_info=True)
    return raw


# ── Sites et dates d'inventaire ────────────────────────────────────────────

def site_resolver(sites):
    """Fonction « libellé de site d'un mouvement » -> site de l'inventaire
    (CREYS MEPIEU / CREYS MALVILLE -> CREYS, SAINT LAURENT NOUAN -> SAINT
    LAURENT…), ou "" si aucun ne correspond."""
    known = sorted(sites, key=len, reverse=True)
    memo = {}

    def resolve(value):
        v = S.fold(value)
        if v in memo:
            return memo[v]
        site = ""
        if v:
            site = next((s for s in known if s == v), "")
            if not site:
                # Le nom du site est contenu dans le libellé (le plus long d'abord).
                site = next((s for s in known if s in v), "")
            if not site:
                # Libellé abrégé, ou même premier mot : seulement sans ambiguïté.
                cands = [s for s in known if v in s] or [
                    s for s in known if s.split()[0] == v.split()[0]]
                site = cands[0] if len(cands) == 1 else ""
        memo[v] = site
        return site
    return resolve


def _end_of_month(year, month) -> _dt.date:
    return _dt.date(year, month, calendar.monthrange(year, month)[1])


def _month_to_date(month, ref: _dt.date) -> _dt.date:
    year = ref.year if month <= ref.month else ref.year - 1
    return _end_of_month(year, month)


def inventory_dates(raw, sites, ref: _dt.date, override: Optional[_dt.date] = None):
    """({site: date d'inventaire}, explication de l'origine de la date)."""
    if override:
        return {s: override for s in sites}, "date forcée dans les paramètres"
    if raw.get("inventory_date"):
        d = _dt.date.fromisoformat(raw["inventory_date"])
        return {s: d for s in sites}, "date indiquée dans la feuille d'inventaire"
    pointage = raw.get("pointage") or {}
    months = pointage.get("months") or []
    marks = pointage.get("marks") or {}
    resolve = site_resolver(sites)
    per_site = {}
    for name, row in marks.items():
        site = resolve(name)
        if not site:
            continue
        done = [months[i] for i, v in enumerate(row)
                if i < len(months) and months[i] and v and v not in _NOT_DONE]
        if done:
            per_site[site] = _month_to_date(done[-1], ref)
    if per_site:
        latest = max(per_site.values())
        dates = {s: per_site.get(s, latest) for s in sites}
        return dates, "fin du dernier mois pointé (feuille « pointage inventaire »)"
    prev = ref.replace(day=1) - _dt.timedelta(days=1)
    return {s: prev for s in sites}, "fin du mois précédent (aucun pointage trouvé)"


# ── Calcul ─────────────────────────────────────────────────────────────────

@dataclass
class GlobalResult:
    path: str
    lines: list                          # StockLine de tous les sites (.site)
    sites: list
    dates: dict                          # {site: date d'inventaire}
    date_source: str
    pmkit_date: Optional[_dt.date]
    last_movement: Optional[_dt.date]
    unmatched: list = field(default_factory=list)       # Movement (.site résolu)
    unknown_sites: Counter = field(default_factory=Counter)
    rejected: list = field(default_factory=list)        # (feuille, date, réf/DSP, site)


def build_catalog(raw) -> S.Catalog:
    cat = S.Catalog()
    cat.add_inventory_rows(r[:4] for r in raw.get("inventory", []))
    cat.add_inventory_rows(r[:4] for r in raw.get("pmkit", []))
    cat.add_data_rows(raw.get("data", []))
    return cat


def compute_global(raw, path="", today=None, settings=None, devices=None, state_of=None,
                   override_date: Optional[_dt.date] = None) -> GlobalResult:
    settings = {**DEFAULT_SETTINGS, **(settings or {})}
    today = today or _dt.date.today()
    sites = list(raw.get("sites") or [])
    catalog = build_catalog(raw)
    resolve = site_resolver(sites)

    qty = {s: {} for s in sites}
    pmkit_keys = set()
    for rows, is_kit in ((raw.get("inventory", []), False), (raw.get("pmkit", []), True)):
        for ref, _typ, _brand, _model, counts in rows:
            group = catalog.find_by_ref(ref)
            if group is None:
                continue
            if is_kit:
                pmkit_keys.add(group.key)
            for site_name, n in counts.items():
                site = resolve(site_name)
                if site:
                    qty[site][group.key] = qty[site].get(group.key, 0) + n

    movements = [S.Movement(**m) for m in raw.get("movements", [])]
    last = max((m.date for m in movements), default=None)
    ref_date = _dt.date.fromisoformat(last) if last else today
    dates, source = inventory_dates(raw, sites, min(ref_date, today), override_date)
    pmkit_date = _dt.date.fromisoformat(raw["pmkit_date"]) if raw.get("pmkit_date") else None

    by_site = {s: [] for s in sites}
    unknown = Counter()
    for mv in movements:
        site = resolve(mv.site)
        if site:
            by_site[site].append(mv)
        else:
            unknown[mv.site or "(vide)"] += 1

    # Inventaire des kits (PMKIT) beaucoup plus ancien que l'inventaire
    # principal : des années de mouvements appliqués à un comptage périmé
    # donnent un stock fantaisiste (ex. -4). Ces kits sont « À vérifier ».
    pmkit_stale = bool(pmkit_date and dates and
                       (min(dates.values()) - pmkit_date).days > PMKIT_MAX_AGE_DAYS)

    lines, unmatched = [], []
    for site in sites:
        alerts = {}
        if devices and state_of:
            alerts = S.alerts_by_group(catalog, devices, state_of, site)
        group_dates = {k: pmkit_date for k in pmkit_keys} if pmkit_date else None
        site_lines, site_unmatched = S.compute_stock(
            catalog, qty[site], dates[site], by_site[site], "", today, alerts,
            lead_days=int(settings["lead_days"]), coverage_days=int(settings["coverage_days"]),
            window_days=int(settings["window_days"]), safety_units=int(settings["safety_units"]),
            group_dates=group_dates)
        for ln in site_lines:
            ln.site = site
            if pmkit_stale and ln.key in pmkit_keys:
                ln.status = "À vérifier"
                ln.to_order = 0
                ln.note = (f"Inventaire des kits (feuille PMKIT) du {pmkit_date:%d/%m/%Y} : "
                           f"stock non calculable, à recompter")
        for mv in site_unmatched:
            mv.site = site
        lines += site_lines
        unmatched += site_unmatched
    lines.sort(key=lambda l: (S.STATUS_ORDER[l.status], l.site, -l.to_order, l.label))
    rejected = [(k, _dt.date.fromisoformat(d), ref, site) for k, d, ref, site in raw.get("rejected", [])]
    return GlobalResult(path=str(path), lines=lines, sites=sites, dates=dates, date_source=source,
                        pmkit_date=pmkit_date,
                        last_movement=_dt.date.fromisoformat(last) if last else None,
                        unmatched=unmatched, unknown_sites=unknown, rejected=rejected)


# ── Synthèses ──────────────────────────────────────────────────────────────

@dataclass
class SiteSummary:
    site: str
    inventory_date: _dt.date
    references: int = 0
    ruptures: int = 0
    urgents: int = 0
    to_order_refs: int = 0
    to_order_units: int = 0


def summary_by_site(result: GlobalResult) -> list:
    out = {s: SiteSummary(site=s, inventory_date=result.dates.get(s)) for s in result.sites}
    for ln in result.lines:
        s = out[ln.site]
        s.references += 1
        s.ruptures += ln.status == "Rupture"
        s.urgents += ln.status == "Urgent"
        if ln.to_order > 0:
            s.to_order_refs += 1
            s.to_order_units += ln.to_order
    return sorted(out.values(), key=lambda s: (-s.ruptures, -s.urgents, -s.to_order_units, s.site))


@dataclass
class RefSummary:
    key: str
    label: str
    types: str
    models: str
    brand: str
    lyreco: str
    computacenter: str
    stock: float = 0
    per_month: float = 0
    to_order: int = 0
    rupture_sites: list = field(default_factory=list)
    urgent_sites: list = field(default_factory=list)
    to_check: bool = False

    @property
    def status(self):
        if self.rupture_sites:
            return "Rupture"
        if self.urgent_sites:
            return "Urgent"
        if self.to_order > 0:
            return "À commander"
        return "À vérifier" if self.to_check else "OK"


def summary_by_reference(result: GlobalResult) -> list:
    out = {}
    for ln in result.lines:
        r = out.get(ln.key)
        if r is None:
            r = out[ln.key] = RefSummary(key=ln.key, label=ln.label, types=ln.types,
                                         models=ln.models, brand=ln.brand, lyreco=ln.lyreco,
                                         computacenter=ln.computacenter)
        if ln.status != "À vérifier":
            r.stock += ln.stock
        r.per_month = round(r.per_month + ln.per_month, 1)
        r.to_order += ln.to_order
        if ln.status == "Rupture":
            r.rupture_sites.append(ln.site)
        elif ln.status == "Urgent":
            r.urgent_sites.append(ln.site)
        elif ln.status == "À vérifier":
            r.to_check = True
    return sorted(out.values(), key=lambda r: (S.STATUS_ORDER[r.status], -r.to_order, r.label))


def _num(v):
    return int(v) if isinstance(v, float) and v.is_integer() else v


def summary_text(result: GlobalResult, settings=None) -> str:
    """Résumé à coller dans un e-mail à la supervision consommables."""
    settings = {**DEFAULT_SETTINGS, **(settings or {})}
    today = _dt.date.today().strftime("%d/%m/%Y")
    urgent = [l for l in result.lines if l.status in ("Rupture", "Urgent")]
    order = [l for l in result.lines if l.status == "À commander"]
    lines = [f"Stock consommables — tous les sites — {today}", ""]
    if result.last_movement:
        lines.append(f"Mouvements pris en compte jusqu'au {result.last_movement:%d/%m/%Y} ; "
                     f"délai de livraison retenu : {settings['lead_days']} jours.")
        lines.append("")
    if not urgent:
        lines.append("Aucune rupture ni commande urgente.")
    else:
        lines.append(f"COMMANDES URGENTES ({len(urgent)}) :")
        current = None
        for ln in sorted(urgent, key=lambda l: (l.site, S.STATUS_ORDER[l.status], l.label)):
            if ln.site != current:
                current = ln.site
                lines.append(f"  {ln.site}")
            days = "" if ln.days_left is None else f", ~{_num(ln.days_left)} j de stock"
            lines.append(f"    - [{ln.status.upper()}] {ln.label} ({ln.types} — {ln.models}) : "
                         f"stock {_num(ln.stock)}{days}, à commander {ln.to_order}")
    if order:
        lines += ["", f"À commander (non urgent) : {len(order)} référence(s), "
                      f"{sum(l.to_order for l in order)} unité(s) — détail dans l'export Excel."]
    check = [l for l in result.lines if l.status == "À vérifier"]
    if check:
        lines += ["", f"À vérifier : {len(check)} ligne(s) de kits dont l'inventaire "
                      f"(feuille PMKIT) date du {result.pmkit_date:%d/%m/%Y} — à recompter."]
    gaps = [l for l in result.lines if l.gap and l.status != "À vérifier"]
    if gaps:
        lines += [f"Écarts de saisie : {len(gaps)} référence(s) avec plus de sorties que "
                  f"l'inventaire et les entrées (entrée non saisie ?) — voir l'export."]
    return "\n".join(lines)


# ── Export ─────────────────────────────────────────────────────────────────

DETAIL_HEADER = ["Site", "Référence", "Type", "Modèles", "Marque", "Réf. Lyreco",
                 "Réf. ComputaCenter", "Inventaire", "Entrées", "Sorties", "Stock actuel",
                 "En commande", "Conso / mois", "Jours de stock", "En alerte",
                 "Seuil de commande", "Stock cible", "À commander", "Statut", "Remarque"]


def stock_text(ln):
    """Stock affiché : « ? » quand il n'est pas calculable."""
    return "?" if ln.status == "À vérifier" else _num(ln.stock)


def detail_row(ln):
    return [ln.site, ln.label, ln.types, ln.models, ln.brand, ln.lyreco, ln.computacenter,
            _num(ln.inventory), _num(ln.entries), _num(ln.exits), stock_text(ln),
            _num(ln.on_order), ln.per_month, "" if ln.days_left is None else ln.days_left,
            ln.alerts, ln.reorder, ln.target, ln.to_order, ln.status, ln.note]


def export_xlsx(path, result: GlobalResult, settings=None):
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    settings = {**DEFAULT_SETTINGS, **(settings or {})}
    fills = {"Rupture": PatternFill("solid", fgColor="FDE2E2"),
             "Urgent": PatternFill("solid", fgColor="FED7AA"),
             "À commander": PatternFill("solid", fgColor="FFEDD5"),
             "À vérifier": PatternFill("solid", fgColor="E2E8F0")}
    bold = Font(bold=True)
    wb = openpyxl.Workbook()

    def sheet(title, header, rows, status_col=None, first=False):
        ws = wb.active if first else wb.create_sheet()
        ws.title = title
        ws.append(header)
        for c in ws[1]:
            c.font = bold
        for row in rows:
            ws.append(row)
            if status_col is not None:
                fill = fills.get(row[status_col])
                if fill:
                    for c in ws[ws.max_row]:
                        c.fill = fill
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for col in ws.columns:
            width = max(len(str(c.value or "")) for c in col)
            ws.column_dimensions[col[0].column_letter].width = min(60, max(9, width + 2))
        return ws

    status_i = DETAIL_HEADER.index("Statut")
    sheet("Urgences", DETAIL_HEADER,
          [detail_row(l) for l in result.lines if l.status in ("Rupture", "Urgent")],
          status_i, first=True)
    sheet("À commander", DETAIL_HEADER,
          [detail_row(l) for l in sorted((l for l in result.lines if l.to_order > 0),
                                         key=lambda l: (l.site, S.STATUS_ORDER[l.status], l.label))],
          status_i)
    sheet("Par site", ["Site", "Date d'inventaire", "Références", "Ruptures", "Urgentes",
                       "Références à commander", "Unités à commander"],
          [[s.site, s.inventory_date.strftime("%d/%m/%Y") if s.inventory_date else "",
            s.references, s.ruptures, s.urgents, s.to_order_refs, s.to_order_units]
           for s in summary_by_site(result)])
    sheet("Par référence", ["Référence", "Type", "Modèles", "Marque", "Réf. Lyreco",
                            "Réf. ComputaCenter", "Stock total", "Conso / mois (total)",
                            "À commander (total)", "Sites en rupture", "Sites urgents", "Statut"],
          [[r.label, r.types, r.models, r.brand, r.lyreco, r.computacenter, _num(r.stock),
            r.per_month, r.to_order, ", ".join(r.rupture_sites), ", ".join(r.urgent_sites),
            r.status] for r in summary_by_reference(result)], 11)
    sheet("Stock complet", DETAIL_HEADER,
          [detail_row(l) for l in sorted(result.lines, key=lambda l: (l.site, l.label))], status_i)
    info = wb.create_sheet("Paramètres")
    for row in (
            ["Fichier source", Path(result.path).name],
            ["Établi le", _dt.date.today().strftime("%d/%m/%Y")],
            ["Mouvements jusqu'au", result.last_movement.strftime("%d/%m/%Y") if result.last_movement else ""],
            ["Date d'inventaire", result.date_source],
            ["Délai de livraison (j)", settings["lead_days"]],
            ["Couverture après livraison (j)", settings["coverage_days"]],
            ["Période d'analyse de la conso (j)", settings["window_days"]],
            ["Marge de sécurité (unités, réf. sorties ≥ 1/mois)", settings["safety_units"]],
            ["Règle", "on ne commande que si stock + en commande ≤ seuil de commande "
                      "(besoin pendant le délai + marge), jusqu'au stock cible "
                      "(seuil + consommation pendant la couverture)"]):
        info.append(row)
    info.column_dimensions["A"].width = 34
    info.column_dimensions["B"].width = 60
    wb.save(path)
