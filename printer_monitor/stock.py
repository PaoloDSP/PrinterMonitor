"""Gestion du stock de consommables (moteur de calcul, sans interface).

Sources (LECTURE SEULE, jamais modifiées) :

* **Inventaire mensuel** (« … Inventaire stock Vx.y.xlsx », feuilles
  INVENTAIRE et INVENTAIRE PMKIT) : stock compté par groupe de références à
  une date donnée, pour un site (TRICASTIN, CRUAS…). Le plus récent de chaque
  site sert de point de départ.
* **Fichiers journaliers** (« jj.mm.aa … Gestion_consommables … .xlsx »,
  un par jour, mouvements DU JOUR uniquement) :
    - feuille « Entrées » : une ligne par consommable reçu (lieu de stockage,
      date de réception, référence) -> +1 ;
    - feuille « Sorties » : une ligne par intervention sur une machine ;
      chaque colonne de type remplie (« Toner noir », « Bac Toner »…) = une
      unité de ce type retirée du stock pour le modèle de la ligne -> -1.
      La cellule contient le niveau restant de la pièce remplacée (0,05…)
      ou une croix : seule sa présence compte.
* **Printer Monitor** : consommables actuellement en alerte (seuils de
  remplacement / d'avertissement) -> besoins imminents.

Le rattachement « modèle + type » -> référence s'appuie sur le catalogue de
l'inventaire (colonnes Réf / Type / Modèle, modèles multiples séparés par
« & ») complété par la feuille DATA (références unitaires, Lyreco,
ComputaCenter). La colonne « Référence bis » de DATA n'est PAS utilisée pour
regrouper : elle contient des erreurs (ex. M680 magenta / jaune croisés).

Calcul, par groupe de références et par site :

    stock actuel   = max(0, inventaire + entrées - sorties) (mouvements
                     postérieurs à la date de l'inventaire ; un résultat
                     négatif est signalé comme écart de saisie)
    conso / jour   = sorties sur la fenêtre d'analyse / nombre de jours
    besoin délai   = max(conso/jour × délai de livraison, alertes en cours)
    marge          = marge de sécurité si la référence sort ≥ 1 fois / mois
    seuil          = arrondi sup.(besoin délai) + marge
    stock cible    = arrondi sup.(besoin délai + conso/jour × couverture) + marge
    à commander    = stock cible - stock actuel - en commande, SEULEMENT si
                     stock actuel + en commande ≤ seuil (sinon 0)
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import math
import os
import re
import unicodedata
import warnings
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# openpyxl signale à chaque lecture les extensions Excel qu'il ignore
# (listes déroulantes « Data Validation ») : sans effet sur les valeurs lues.
warnings.filterwarnings("ignore", message=".*extension is not supported.*")

MONTHS = {
    "JANVIER": 1, "FEVRIER": 2, "MARS": 3, "AVRIL": 4, "MAI": 5, "JUIN": 6,
    "JUILLET": 7, "AOUT": 8, "SEPTEMBRE": 9, "OCTOBRE": 10, "NOVEMBRE": 11,
    "DECEMBRE": 12,
}
_DAILY_NAME_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{2,4})")
_DATE_IN_TEXT_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{2,4})")
_REF_SPLIT_RE = re.compile(r"[/,;]| ET ", re.I)

# Colonnes de type de la feuille Sorties -> type du catalogue.
SORTIE_TYPE_COLUMNS = (
    "TONER NOIR", "TONER CYAN", "TONER JAUNE", "TONER MAGENTA",
    "TAMBOUR NOIR", "TAMBOUR CYAN", "TAMBOUR JAUNE", "TAMBOUR MAGENTA",
    "TAMBOUR NEUTRE", "BAC TONER", "AGRAFES", "KIT DE FUSION",
    "KIT DE TRANSFERT", "KIT ADF",
)

DEFAULT_SETTINGS = {
    "conso_dir": "",          # dossier des fichiers journaliers (auto si vide)
    "inventaire_dir": "",     # dossier des inventaires (auto si vide)
    "site": "",               # site affiché par défaut (le premier si vide)
    "lead_days": 15,          # délai de livraison (jours)
    "coverage_days": 30,      # couverture voulue après livraison (jours)
    "window_days": 90,        # fenêtre d'analyse de la consommation (jours)
    "safety_units": 1,        # marge de sécurité (unités)
}


# ── Normalisation ───────────────────────────────────────────────────────────

def fold(text) -> str:
    """MAJUSCULES sans accents ni espaces multiples."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(text.upper().split())


def norm_type(text) -> str:
    return fold(text)


def norm_model(text) -> str:
    return fold(text).replace(" ", "")


def split_models(text) -> list:
    """« MX822 & MS725 & MS823 » -> ["MX822", "MS725", "MS823"]."""
    return [norm_model(m) for m in re.split(r"&|\+|,", str(text or "")) if norm_model(m)]


def ref_tokens(text) -> tuple:
    """« 58D2H00 / 58D2X00 » -> ("58D2H00", "58D2X00")."""
    out = []
    for part in _REF_SPLIT_RE.split(str(text or "")):
        tok = fold(part).replace(" ", "")
        if len(tok) >= 4 and re.search(r"\d", tok) and tok not in out:
            out.append(tok)
    return tuple(out)


def _to_date(value) -> Optional[_dt.date]:
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    m = _DATE_IN_TEXT_RE.search(str(value or ""))
    if m:
        d, mo, y = (int(x) for x in m.groups())
        y = y + 2000 if y < 100 else y
        try:
            return _dt.date(y, mo, d)
        except ValueError:
            return None
    return None


def _number(value) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        return None


def _load_workbook(path):
    import openpyxl
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return openpyxl.load_workbook(path, read_only=True, data_only=True)


def _sheet(wb, wanted):
    for name in wb.sheetnames:
        if fold(name) == fold(wanted):
            return wb[name]
    return None


# ── Catalogue des références ────────────────────────────────────────────────

@dataclass
class RefGroup:
    key: str                       # identifiant stable (jetons triés)
    label: str                     # libellé (tel qu'écrit dans l'inventaire)
    tokens: tuple
    types: set = field(default_factory=set)
    models: set = field(default_factory=set)
    brand: str = ""
    lyreco: str = ""
    computacenter: str = ""


class Catalog:
    """Groupes de références interchangeables et rattachement modèle+type."""

    def __init__(self):
        self.groups: dict = {}          # key -> RefGroup
        self._by_token: dict = {}       # jeton -> key
        self._by_model_type: dict = {}  # (modèle, type) -> key

    # Groupe contenant AU MOINS un des jetons ; sinon création.
    def _group_for_tokens(self, tokens, label):
        keys = {self._by_token[t] for t in tokens if t in self._by_token}
        if keys:
            key = sorted(keys)[0]
            group = self.groups[key]
            for other in sorted(keys)[1:]:
                self._merge(group, self.groups.pop(other))
            for t in tokens:
                if t not in group.tokens:
                    group.tokens = group.tokens + (t,)
                self._by_token[t] = group.key
            return group
        key = "|".join(sorted(tokens))
        group = RefGroup(key=key, label=label.strip() or " / ".join(tokens), tokens=tuple(tokens))
        self.groups[key] = group
        for t in tokens:
            self._by_token[t] = key
        return group

    def _merge(self, into, other):
        into.tokens = tuple(dict.fromkeys(into.tokens + other.tokens))
        into.types |= other.types
        into.models |= other.models
        into.brand = into.brand or other.brand
        into.lyreco = into.lyreco or other.lyreco
        into.computacenter = into.computacenter or other.computacenter
        for t in other.tokens:
            self._by_token[t] = into.key
        for mt, k in list(self._by_model_type.items()):
            if k == other.key:
                self._by_model_type[mt] = into.key

    def add(self, ref_text, type_text, models, brand="", from_inventory=True):
        tokens = ref_tokens(ref_text)
        if not tokens:
            return None
        if from_inventory:
            group = self._group_for_tokens(tokens, str(ref_text))
        else:
            # DATA : une référence unitaire rejoint son groupe d'inventaire
            # (par la référence elle-même, sinon par modèle + type : ex.
            # 58D2U0E -> groupe « MS823 / TONER NOIR » de l'inventaire) ;
            # jamais de fusion via « Référence bis ».
            tok = tokens[0]
            group = self.groups.get(self._by_token.get(tok, ""))
            if group is None:
                t_data = norm_type(type_text)
                for m in models:
                    key = self._by_model_type.get((m, t_data))
                    if key in self.groups:
                        group = self.groups[key]
                        group.tokens = group.tokens + (tok,)
                        self._by_token[tok] = key
                        break
            if group is None:
                group = self._group_for_tokens((tok,), tok)
        t = norm_type(type_text)
        # Le PREMIER type rencontré pour une référence fait foi : une ligne
        # contradictoire plus loin (inventaire : CS963 jaune / magenta
        # inversés sur les lignes « REMPLIR DANS LA RUBRIQUE MFP » ; DATA :
        # M680) n'ajoute ni type ni rattachement modèle + type.
        if t and not group.types:
            group.types.add(t)
        for m in models:
            group.models.add(m)
            # Rattachement « modèle + type » seulement si le type est bien
            # celui de la référence : une erreur de DATA (toner cyan déclaré
            # « jaune ») ne doit pas faire décompter le mauvais stock.
            if t and t in group.types:
                self._by_model_type.setdefault((m, t), group.key)
        if brand and not group.brand:
            group.brand = fold(brand)
        return group

    def find_by_ref(self, ref_text) -> Optional[RefGroup]:
        for t in ref_tokens(ref_text):
            key = self._by_token.get(t)
            if key:
                return self.groups[key]
        return None

    def find_by_model_type(self, model, type_text) -> Optional[RefGroup]:
        m, t = norm_model(model), norm_type(type_text)
        key = self._by_model_type.get((m, t))
        if key is None and t == "TAMBOUR NEUTRE":
            key = self._by_model_type.get((m, "TAMBOUR NOIR"))
        return self.groups.get(key) if key else None

    def add_inventory_rows(self, rows):
        """Lignes d'inventaire (Réf, Type, Marque, Modèle(s), …)."""
        for r in rows:
            if not r or len(r) < 4 or not r[0] or not r[1]:
                continue
            self.add(r[0], r[1], split_models(r[3]), r[2] or "")

    def add_data_rows(self, rows):
        """Lignes de la feuille DATA (références unitaires, Lyreco…)."""
        for r in rows:
            if not r or len(r) < 5 or not r[1]:
                continue
            group = self.add(r[1], r[3], split_models(r[4]),
                             (r[11] if len(r) > 11 else "") or "", from_inventory=False)
            if group is not None and len(r) > 13:
                group.lyreco = group.lyreco or str(r[12] or "").strip()
                group.computacenter = group.computacenter or str(r[13] or "").strip()

    @classmethod
    def from_inventory_workbook(cls, path):
        """Catalogue = lignes des feuilles INVENTAIRE / PMKIT + feuille DATA."""
        cat = cls()
        wb = _load_workbook(path)
        try:
            for sheet_name in ("INVENTAIRE", "INVENTAIRE PMKIT"):
                ws = _sheet(wb, sheet_name)
                if ws is not None:
                    cat.add_inventory_rows(ws.iter_rows(min_row=3, values_only=True))
            ws = _sheet(wb, "DATA")
            if ws is not None:
                cat.add_data_rows(ws.iter_rows(min_row=2, values_only=True))
        finally:
            wb.close()
        return cat


# ── Inventaires ─────────────────────────────────────────────────────────────

@dataclass
class InventoryInfo:
    path: str
    site: str
    date: _dt.date


def _site_from_text(texts) -> str:
    for text in texts:
        t = fold(text)
        t = _DATE_IN_TEXT_RE.sub(" ", t)
        t = re.sub(r"DATE DE L'?INVENTAIRE|SITE|[:=0-9/]", " ", t)
        t = " ".join(w for w in t.split() if len(w) > 2 and not w.startswith("V"))
        if t:
            return t
    return ""


def read_inventory_header(path) -> Optional[InventoryInfo]:
    """Site et date d'un inventaire (None si ce n'est pas un inventaire)."""
    wb = _load_workbook(path)
    try:
        ws = _sheet(wb, "INVENTAIRE")
        if ws is None:
            return None
        row = next(ws.iter_rows(max_row=1, values_only=True), ())
    finally:
        wb.close()
    date = None
    for v in row:
        date = _to_date(v)
        if date:
            break
    name = fold(Path(path).stem)
    if date is None:
        # Saisie de date illisible (« 27/01=2/2026 ») : mois du nom de fichier.
        year = next((int(p) for p in reversed(Path(path).parts) if re.fullmatch(r"20\d\d", p)), None)
        month = next((n for word, n in MONTHS.items() if word in name), None)
        if year and month:
            nxt = _dt.date(year + (month == 12), month % 12 + 1, 1)
            date = nxt - _dt.timedelta(days=1)
    if date is None:
        return None
    texts = [v for v in row[1:] if isinstance(v, str)]
    site = _site_from_text(texts)
    if not site:
        site = next((s for s in ("TRICASTIN", "CRUAS") if s in name), "")
    return InventoryInfo(path=str(path), site=site, date=date)


def read_inventory_quantities(path, catalog: Catalog) -> dict:
    """{clé de groupe: quantité comptée} (cellules non numériques ignorées)."""
    qty = {}
    wb = _load_workbook(path)
    try:
        for sheet_name in ("INVENTAIRE", "INVENTAIRE PMKIT"):
            ws = _sheet(wb, sheet_name)
            if ws is None:
                continue
            for r in ws.iter_rows(min_row=3, values_only=True):
                if not r or len(r) < 5 or not r[0] or not r[1]:
                    continue
                n = _number(r[4])
                if n is None:
                    continue
                group = catalog.find_by_ref(r[0])
                if group is not None:
                    qty[group.key] = qty.get(group.key, 0) + n
    finally:
        wb.close()
    return qty


def latest_inventories(folder) -> dict:
    """{site: InventoryInfo} : l'inventaire le plus récent de chaque site."""
    best = {}
    for path in sorted(Path(folder).rglob("*.xlsx")):
        if path.name.startswith("~$"):
            continue
        try:
            info = read_inventory_header(path)
        except Exception:
            logger.debug("Inventaire illisible : %s", path, exc_info=True)
            continue
        if info is None or not info.site:
            continue
        cur = best.get(info.site)
        # À date égale, le fichier rangé dans un dossier d'année est préféré
        # aux modèles posés à la racine.
        depth = len(path.parts)
        if cur is None or (info.date, depth) > (cur[0].date, cur[1]):
            best[info.site] = (info, depth)
    return {site: v[0] for site, v in best.items()}


# ── Mouvements journaliers ─────────────────────────────────────────────────

@dataclass
class Movement:
    date: str          # ISO
    kind: str          # "in" (entrée) / "out" (sortie) / "order" (commandé)
    site: str
    model: str
    type: str
    ref: str
    qty: float
    dsp: str = ""


def daily_file_date(path) -> Optional[_dt.date]:
    m = _DAILY_NAME_RE.match(Path(path).name)
    if not m:
        return None
    d, mo, y = (int(x) for x in m.groups())
    y = y + 2000 if y < 100 else y
    try:
        return _dt.date(y, mo, d)
    except ValueError:
        return None


def _hkey(text) -> str:
    """Clé d'en-tête : majuscules sans accents NI espaces (« Numérod'étiquette »
    du SS2T = « Numéro d'étiquette » des fichiers journaliers)."""
    return fold(text).replace(" ", "")


def _header_index(header):
    idx = {}
    for i, h in enumerate(header):
        key = _hkey(h)
        if key and key not in idx:
            idx[key] = i
    return idx


def _header_positions(header):
    """{clé: [toutes les positions]} : le SS2T répète les colonnes de type
    (niveau de la pièce retirée, puis plus loin la RÉFÉRENCE posée)."""
    pos = {}
    for i, h in enumerate(header):
        key = _hkey(h)
        if key:
            pos.setdefault(key, []).append(i)
    return pos


# Variantes d'en-têtes des colonnes de type (Sorties).
_TYPE_ALIASES = {"KIT ADF": ("KIT ADF", "ADF KIT")}

# Les feuilles du SS2T sont déclarées sur des milliers de colonnes vides :
# la lecture est bornée aux colonnes utiles.
ENTRY_MAX_COL = 20
EXIT_MAX_COL = 60


def _movement_date_ok(date, latest) -> bool:
    return date is not None and (latest is None or date <= latest)


def read_entry_rows(rows, file_date=None, latest=None, rejected=None) -> list:
    """Feuille Entrées / Entrée -> mouvements « in » (ou « order »)."""
    out = []
    rows = iter(rows)
    h = _header_index(next(rows, ()))
    i_ref = h.get(_hkey("REF CONSO"))
    if i_ref is None:
        return out
    for r in rows:
        if not r or i_ref >= len(r) or not r[i_ref]:
            continue

        def g(name):
            i = h.get(_hkey(name))
            return r[i] if i is not None and i < len(r) else None
        received = _to_date(g("DATE DE RECEPTION"))
        ordered = _to_date(g("DATE DE COMMANDE"))
        date = received or ordered or file_date
        if not _movement_date_ok(date, latest):
            if rejected is not None and date is not None:
                rejected.append(("Entrée", date, str(r[i_ref]).strip(), str(g("LIEU DE STOCKAGE") or "")))
            continue
        designation = str(g("DESIGNATION (NE PAS TOUCHER)") or g("DESIGNATION") or "")
        model, _, typ = designation.partition("/")
        out.append(Movement(
            date=date.isoformat(),
            kind="in" if (received or not ordered) else "order",
            site=fold(g("LIEU DE STOCKAGE")),
            model=norm_model(g("MODELE COURT") or model),
            type=norm_type(typ), ref=str(r[i_ref]).strip(), qty=1,
            dsp=str(g("DSP") or "").strip()))
    return out


def read_exit_rows(rows, file_date=None, latest=None, rejected=None) -> list:
    """Feuille Sorties -> mouvements « out » (une unité par colonne de type
    remplie). Si une 2ᵉ colonne du même type porte la référence posée (SS2T),
    elle sert au rattachement."""
    out = []
    rows = iter(rows)
    header = next(rows, ())
    h = _header_index(header)
    pos = _header_positions(header)
    i_tag = h.get(_hkey("NUMERO D'ETIQUETTE"))
    if i_tag is None:
        return out
    type_cols = []
    for t in SORTIE_TYPE_COLUMNS:
        for alias in _TYPE_ALIASES.get(t, (t,)):
            found = pos.get(_hkey(alias))
            if found:
                type_cols.append((found[0], found[1] if len(found) > 1 else None, t))
                break
    for r in rows:
        if not r or i_tag >= len(r) or not r[i_tag]:
            continue

        def g(name):
            i = h.get(_hkey(name))
            return r[i] if i is not None and i < len(r) else None
        date = _to_date(g("DATE")) or file_date
        if not _movement_date_ok(date, latest):
            if rejected is not None and date is not None:
                rejected.append(("Sortie", date, str(r[i_tag]).strip(), str(g("SECTEUR") or "")))
            continue
        for i, i_ref, typ in type_cols:
            value = r[i] if i < len(r) else None
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            ref = ""
            if i_ref is not None and i_ref < len(r) and isinstance(r[i_ref], str):
                ref = r[i_ref].strip()
            elif isinstance(value, str):
                ref = value.strip()
            out.append(Movement(
                date=date.isoformat(), kind="out", site=fold(g("SECTEUR")),
                model=norm_model(g("MODELE COURT")), type=typ, ref=ref,
                qty=1, dsp=str(r[i_tag]).strip()))
    return out


def read_daily_file(path) -> list:
    """Mouvements d'un fichier journalier (entrées, sorties, commandes)."""
    file_date = daily_file_date(path)
    out = []
    wb = _load_workbook(path)
    try:
        ws = _sheet(wb, "Entrées") or _sheet(wb, "Entrée")
        if ws is not None:
            out += read_entry_rows(ws.iter_rows(values_only=True, max_col=ENTRY_MAX_COL), file_date)
        ws = _sheet(wb, "Sorties")
        if ws is not None:
            out += read_exit_rows(ws.iter_rows(values_only=True, max_col=EXIT_MAX_COL), file_date)
    finally:
        wb.close()
    return out


class MovementCache:
    """Cache JSON des mouvements par fichier (chemin + taille + date de
    modification) : chaque fichier journalier n'est lu qu'une seule fois."""

    def __init__(self, path):
        self.path = Path(path)
        self._data = {}
        self._dirty = False
        try:
            self._data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            self._data = {}

    def get(self, file_path):
        try:
            st = os.stat(file_path)
        except OSError:
            return None
        entry = self._data.get(str(file_path))
        if entry and entry.get("size") == st.st_size and entry.get("mtime") == int(st.st_mtime):
            return [Movement(**m) for m in entry.get("movements", [])]
        return None

    def put(self, file_path, movements):
        st = os.stat(file_path)
        self._data[str(file_path)] = {"size": st.st_size, "mtime": int(st.st_mtime),
                                      "movements": [asdict(m) for m in movements]}
        self._dirty = True

    def save(self):
        if not self._dirty:
            return
        try:
            self.path.write_text(json.dumps(self._data, ensure_ascii=False), encoding="utf-8")
            self._dirty = False
        except Exception:
            logger.exception("Cache du stock non enregistré")


def load_movements(folder, since: _dt.date, cache: Optional[MovementCache] = None,
                   progress=None) -> list:
    """Mouvements de tous les fichiers journaliers datés à partir de ``since``."""
    files = []
    for path in Path(folder).rglob("*.xlsx"):
        if path.name.startswith("~$"):
            continue
        d = daily_file_date(path)
        if d is not None and d >= since:
            files.append((d, path))
    files.sort()
    movements = []
    for n, (_d, path) in enumerate(files, 1):
        found = cache.get(path) if cache else None
        if found is None:
            try:
                found = read_daily_file(path)
            except Exception:
                logger.warning("Fichier journalier illisible : %s", path, exc_info=True)
                found = []
            if cache:
                cache.put(path, found)
        movements.extend(found)
        if progress:
            progress(n, len(files))
    if cache:
        cache.save()
    return movements


# ── Calcul ─────────────────────────────────────────────────────────────────

@dataclass
class StockLine:
    key: str
    label: str
    types: str
    models: str
    brand: str
    lyreco: str
    computacenter: str
    inventory: float = 0
    entries: float = 0
    exits: float = 0
    stock: float = 0
    on_order: float = 0
    per_month: float = 0
    alerts: int = 0
    target: int = 0
    to_order: int = 0
    status: str = "OK"
    days_left: Optional[float] = None   # jours de stock à la conso actuelle
    site: str = ""
    gap: float = 0                      # sorties non couvertes (inventaire + entrées)
    note: str = ""
    reorder: int = 0                    # seuil de commande


def site_matches(site_filter, value) -> bool:
    if not site_filter:
        return True
    return fold(site_filter) in fold(value)


def match_movement(catalog: Catalog, mv: Movement) -> Optional[RefGroup]:
    """Groupe de références d'un mouvement : par référence si elle est
    écrite, sinon par modèle + type."""
    group = catalog.find_by_ref(mv.ref) if mv.ref else None
    if group is None and mv.model and mv.type:
        group = catalog.find_by_model_type(mv.model, mv.type)
    return group


def _plain(value):
    return int(value) if isinstance(value, float) and value.is_integer() else value


STATUS_ORDER = {"Rupture": 0, "Urgent": 1, "À commander": 2, "À vérifier": 3, "OK": 4}


def compute_stock(catalog: Catalog, inventory_qty: dict, inventory_date: _dt.date,
                  movements: list, site: str, today: _dt.date, alerts: Optional[dict] = None,
                  lead_days=15, coverage_days=30, window_days=90, safety_units=1,
                  group_dates: Optional[dict] = None):
    """Retourne (lignes de stock, mouvements non rattachés).

    ``group_dates`` : {clé de groupe: date d'inventaire} pour les références
    comptées à une autre date (ex. inventaire des PMKIT).

    Statuts : « Rupture » (stock nul ou négatif alors que la référence est
    consommée), « Urgent » (le stock sera épuisé avant l'arrivée d'une
    commande passée aujourd'hui : moins de ``lead_days`` jours de stock),
    « À commander », « OK ».
    """
    alerts = alerts or {}
    group_dates = group_dates or {}
    lines = {}

    def line(group):
        ln = lines.get(group.key)
        if ln is None:
            ln = lines[group.key] = StockLine(
                key=group.key, label=group.label,
                types=", ".join(sorted(group.types)), models=", ".join(sorted(group.models)),
                brand=group.brand, lyreco=group.lyreco, computacenter=group.computacenter)
        return ln

    for key, q in inventory_qty.items():
        if key in catalog.groups:
            line(catalog.groups[key]).inventory += q
    window_start = today - _dt.timedelta(days=max(1, window_days))
    window_exits = {}
    unmatched = []
    for mv in movements:
        if not site_matches(site, mv.site):
            continue
        group = match_movement(catalog, mv)
        if group is None:
            unmatched.append(mv)
            continue
        d = _dt.date.fromisoformat(mv.date)
        ln = line(group)
        if mv.kind == "order":
            ln.on_order += mv.qty
            continue
        # L'inventaire est compté en FIN de journée, après les réceptions et
        # les sorties du jour : seuls les mouvements des jours SUIVANTS
        # modifient le stock (pratique confirmée par l'équipe).
        if d > group_dates.get(group.key, inventory_date):
            if mv.kind == "in":
                ln.entries += mv.qty
            else:
                ln.exits += mv.qty
        if mv.kind == "out" and window_start < d <= today:
            window_exits[group.key] = window_exits.get(group.key, 0) + mv.qty
    for key, n in alerts.items():
        if key in catalog.groups:
            line(catalog.groups[key]).alerts += int(n)

    days = max(1, window_days)
    for ln in lines.values():
        # Un stock ne peut pas être négatif : plus de sorties que l'inventaire
        # et les entrées signifie une entrée non saisie ou un inventaire
        # incomplet. Stock ramené à 0, écart signalé.
        raw_stock = ln.inventory + ln.entries - ln.exits
        ln.stock = max(0, raw_stock)
        ln.gap = max(0, -raw_stock)
        if ln.gap:
            ln.note = (f"{_plain(ln.gap)} sortie(s) non couverte(s) par l'inventaire "
                       f"et les entrées : entrée ou inventaire à vérifier")
        per_day = window_exits.get(ln.key, 0) / days
        ln.per_month = round(per_day * 30, 1)
        # Politique « seuil de commande » :
        #   seuil = besoin pendant le délai de livraison (au moins les
        #           consommables en alerte) + marge ;
        #   cible = seuil + consommation pendant la couverture voulue ;
        #   on ne commande QUE si stock + en commande <= seuil, et l'on
        #   recomplète alors jusqu'à la cible.
        # La marge ne s'applique qu'aux références sorties au moins une fois
        # par mois : pour une référence posée une fois par trimestre, garder
        # 2 unités en permanence surévaluait les besoins.
        consumed = per_day > 0 or ln.alerts > 0
        need_lead = max(per_day * lead_days, ln.alerts)
        safety = int(safety_units) if per_day * 30 >= 1 else 0
        if consumed:
            ln.reorder = int(math.ceil(need_lead - 1e-9)) + safety
            ln.target = max(ln.reorder,
                            int(math.ceil(need_lead + per_day * coverage_days - 1e-9)) + safety)
        else:
            ln.reorder = ln.target = 0
        if consumed and ln.stock + ln.on_order <= ln.reorder:
            ln.to_order = max(0, int(math.ceil(ln.target - ln.stock - ln.on_order - 1e-9)))
        else:
            ln.to_order = 0
        ln.days_left = round(max(0.0, ln.stock) / per_day, 1) if per_day > 0 else None
        # Les consommables en alerte vont être posés sous peu : ils comptent
        # comme déjà sortis pour juger de l'urgence.
        covered = ln.stock + ln.on_order - ln.alerts
        if ln.stock <= 0 and (per_day > 0 or ln.alerts > 0):
            ln.status = "Rupture"
        elif ln.to_order > 0 and (covered <= 0 or (per_day > 0 and covered / per_day < lead_days)):
            ln.status = "Urgent"
        elif ln.to_order > 0:
            ln.status = "À commander"
        else:
            ln.status = "OK"
        ln.site = site
    result = sorted(lines.values(),
                    key=lambda l: (STATUS_ORDER[l.status], -l.to_order, l.label))
    return result, unmatched


# ── Alertes Printer Monitor -> groupes ─────────────────────────────────────

_TONER_TYPES = {"K": "TONER NOIR", "C": "TONER CYAN", "M": "TONER MAGENTA", "Y": "TONER JAUNE"}
_DRUM_TYPES = {"K": "TAMBOUR NOIR", "C": "TAMBOUR CYAN", "M": "TAMBOUR MAGENTA", "Y": "TAMBOUR JAUNE"}


def supply_type_candidates(supply) -> list:
    """Types de catalogue possibles pour un consommable SNMP."""
    try:
        if supply.is_receptacle():
            return ["BAC TONER"]
    except Exception:
        pass
    category = getattr(supply, "category", "")
    if category == "toner":
        from .snmp import toner_color_key
        key = toner_color_key(supply.description) or "K"
        return [_TONER_TYPES.get(key, "TONER NOIR")]
    if category == "drum":
        colors = supply.drum_colors()
        if len(colors) == 1:
            return [_DRUM_TYPES[colors[0]], "TAMBOUR NEUTRE"]
        return ["TAMBOURS (3 COULEURS)", "TAMBOUR 4 COULEURS", "TAMBOUR NEUTRE"]
    if category == "fuser":
        return ["KIT DE FUSION"]
    text = fold(getattr(supply, "description", ""))
    if "STAPLE" in text or "AGRAF" in text:
        return ["AGRAFES"]
    return []


def alerts_by_group(catalog: Catalog, devices, state_of, site="") -> dict:
    """{clé de groupe: nombre de consommables en alerte} pour le site."""
    counts = {}
    for device in devices or []:
        if site and not (site_matches(site, getattr(device, "site", ""))
                         or site_matches(site, getattr(device, "location", ""))):
            continue
        model = getattr(device, "csv_model", "") or ""
        for supply in getattr(device, "supplies", []) or []:
            try:
                if state_of(supply, device) not in ("critical", "low"):
                    continue
            except Exception:
                continue
            for typ in supply_type_candidates(supply):
                group = catalog.find_by_model_type(model, typ)
                if group is not None:
                    counts[group.key] = counts.get(group.key, 0) + 1
                    break
    return counts


# ── Dossiers par défaut ────────────────────────────────────────────────────

def detect_folder(kind, roots=None) -> str:
    """Dossier « Gestions des consommables » / « Inventaires stock » à côté
    de l'application (recherche souple sur le nom)."""
    patterns = {"conso": ("GESTION", "CONSO"), "inventaire": ("INVENTAIRE",)}[kind]
    for root in roots or [Path.cwd()]:
        try:
            for child in sorted(Path(root).iterdir()):
                if child.is_dir() and all(p in fold(child.name) for p in patterns):
                    return str(child)
        except OSError:
            continue
    return ""


def export_order_xlsx(path, lines, site, inventory: Optional[InventoryInfo], settings):
    """Proposition de commande + stock complet (fichier Excel)."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Proposition de commande"
    ws.append(["Site", site or "Tous", "Établie le", _dt.date.today().strftime("%d/%m/%Y")])
    if inventory is not None:
        ws.append(["Inventaire de référence", inventory.date.strftime("%d/%m/%Y"),
                   "Délai (j)", settings.get("lead_days"), "Couverture (j)",
                   settings.get("coverage_days")])
    ws.append([])
    header = ["Référence", "Type", "Modèles", "Marque", "Réf. Lyreco", "Réf. ComputaCenter",
              "Stock actuel", "Conso / mois", "Alertes en cours", "Seuil de commande",
              "Stock cible", "Quantité à commander", "Statut"]
    ws.append(header)
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    fills = {"Rupture": PatternFill("solid", fgColor="FDE2E2"),
             "Urgent": PatternFill("solid", fgColor="FED7AA"),
             "À commander": PatternFill("solid", fgColor="FFEDD5")}
    for ln in lines:
        if ln.to_order <= 0:
            continue
        ws.append([ln.label, ln.types, ln.models, ln.brand, ln.lyreco, ln.computacenter,
                   ln.stock, ln.per_month, ln.alerts, ln.reorder, ln.target, ln.to_order,
                   ln.status])
        for c in ws[ws.max_row]:
            c.fill = fills.get(ln.status, PatternFill())
    full = wb.create_sheet("Stock complet")
    full.append(["Référence", "Type", "Modèles", "Inventaire", "Entrées", "Sorties",
                 "Stock actuel", "En commande", "Conso / mois", "Alertes", "Seuil de commande",
                 "Stock cible", "À commander", "Statut", "Remarque"])
    for c in full[1]:
        c.font = Font(bold=True)
    for ln in lines:
        full.append([ln.label, ln.types, ln.models, ln.inventory, ln.entries, ln.exits,
                     ln.stock, ln.on_order, ln.per_month, ln.alerts, ln.reorder, ln.target,
                     ln.to_order, ln.status, ln.note])
    for sheet in (ws, full):
        for col in sheet.columns:
            width = max(len(str(c.value or "")) for c in col)
            sheet.column_dimensions[col[0].column_letter].width = min(60, max(10, width + 2))
    wb.save(path)
