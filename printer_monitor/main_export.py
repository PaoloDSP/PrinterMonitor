"""Export du tableau principal : UNE colonne par consommable.

Colonnes fixes, dans le même ordre à chaque export :

    Grand site | Adresse IP | Tatouage | Localisation | Modèle | Type | Statut |
    ⬛ Toner noir | 🟦 Toner cyan | 🟥 Toner magenta | 🟨 Toner jaune |
    ⬛ Tambour noir | 🟦 Tambour cyan | 🟥 Tambour magenta | 🟨 Tambour jaune |
    Bouteille récup. (%) | Agrafes (%) | [autres consommables présents…] |
    Dernière maj | Messages

* valeur = pourcentage restant (nombre) ; « ? » = consommable présent mais
  niveau inconnu ; vide = consommable absent ;
* un kit d'imagerie commun à plusieurs couleurs (« Color Imaging Kit ») est
  reporté dans chaque colonne de couleur qu'il couvre ;
* deux consommables de même couleur : le plus bas (le plus critique) ;
* Excel (format proposé par défaut) : filtres actifs dès l'ouverture, en-tête
  figé, en-têtes ET cellules toner / tambour aux couleurs des consommables
  (comme les pastilles de l'application), pourcentages numériques ;
* CSV : texte seul (le format ne contient ni filtre ni couleur) ; repères
  ⬛🟦🟥🟨 dans l'en-tête.
"""

from __future__ import annotations

from .snmp import toner_color_key
from .utils import DRUM_COLOR_CHIPS, TONER_COLORS, text_color_for_bg

COLOR_ORDER = ("K", "C", "M", "Y")
COLOR_NAMES = {"K": "noir", "C": "cyan", "M": "magenta", "Y": "jaune"}

FIXED_START = ["Grand site", "Adresse IP", "Tatouage", "Localisation", "Modèle", "Type", "Statut"]
TONER_COLUMNS = [f"{DRUM_COLOR_CHIPS[c]} Toner {COLOR_NAMES[c]}" for c in COLOR_ORDER]
DRUM_COLUMNS = [f"{DRUM_COLOR_CHIPS[c]} Tambour {COLOR_NAMES[c]}" for c in COLOR_ORDER]
BOTTLE_COLUMN = "Bouteille récup. (%)"
STAPLES_COLUMN = "Agrafes (%)"
FIXED_END = ["Dernière maj", "Messages"]

# Autres consommables : libellé de colonne canonique par mot-clé.
_OTHER_LABELS = (
    (("fuser", "fusion", "fixing"), "Unité de fusion (%)"),
    (("transfer", "transfert", "belt", "courroie", "itb"), "Unité de transfert (%)"),
    (("developer", "développeur", "developpeur"), "Développeur (%)"),
    (("adf", "feed", "roller", "rouleau", "pickup"), "Rouleaux / ADF (%)"),
    (("maintenance", "kit"), "Kit de maintenance (%)"),
)


def _is_bottle(supply):
    try:
        return supply.is_receptacle()
    except Exception:
        return False


def _is_staples(supply):
    text = f"{supply.description} {supply.supply_type or ''}".lower()
    return "staple" in text or "agraf" in text


def other_label(supply) -> str:
    text = f"{supply.description} {supply.supply_type or ''}".lower()
    for keywords, label in _OTHER_LABELS:
        if any(k in text for k in keywords):
            return label
    desc = " ".join((supply.description or getattr(supply, "category", "") or "Autre").split())
    return f"{desc[:30]} (%)"


def _value(supply):
    pct = supply.percentage
    return pct if pct is not None else "?"


def _keep_lowest(values, key, value):
    """Plusieurs consommables pour la même colonne : le plus bas l'emporte ;
    une valeur connue l'emporte sur « ? »."""
    cur = values.get(key)
    if cur is None or cur == "?" or (value != "?" and value < cur):
        values[key] = value


def supply_values(device) -> dict:
    """{nom de colonne: valeur} des consommables d'une imprimante."""
    values = {}
    for s in getattr(device, "supplies", []) or []:
        category = getattr(s, "category", "")
        if _is_bottle(s):
            _keep_lowest(values, BOTTLE_COLUMN, _value(s))
        elif _is_staples(s):
            _keep_lowest(values, STAPLES_COLUMN, _value(s))
        elif category == "toner":
            color = toner_color_key(s.description) or "K"
            _keep_lowest(values, TONER_COLUMNS[COLOR_ORDER.index(color)], _value(s))
        elif category == "drum":
            for color in s.drum_colors():
                if color in COLOR_ORDER:
                    _keep_lowest(values, DRUM_COLUMNS[COLOR_ORDER.index(color)], _value(s))
        else:
            _keep_lowest(values, other_label(s), _value(s))
    return values


def build_columns(devices) -> list:
    """Colonnes de l'export : fixes + autres consommables présents."""
    others = []
    for d in devices:
        for col in supply_values(d):
            if col not in TONER_COLUMNS and col not in DRUM_COLUMNS \
                    and col not in (BOTTLE_COLUMN, STAPLES_COLUMN) and col not in others:
                others.append(col)
    return (FIXED_START + TONER_COLUMNS + DRUM_COLUMNS + [BOTTLE_COLUMN, STAPLES_COLUMN]
            + sorted(others) + FIXED_END)


def build_rows(devices, messages_of=None):
    """(colonnes, lignes) — une ligne par imprimante, dans l'ordre donné."""
    devices = list(devices)
    columns = build_columns(devices)
    rows = []
    for d in devices:
        values = supply_values(d)
        values.update({
            "Grand site": d.site or "", "Adresse IP": d.ip, "Tatouage": d.tag or "",
            "Localisation": d.location or "", "Modèle": d.csv_model or "",
            "Type": getattr(d, "device_kind", "") or "", "Statut": d.status or "",
            "Dernière maj": d.last_update or "",
            "Messages": (messages_of(d) if messages_of else "") or "",
        })
        rows.append([values.get(c, "") for c in columns])
    return columns, rows


def header_fills(columns) -> dict:
    """{index de colonne: (fond, texte)} pour colorer l'en-tête Excel."""
    fills = {}
    for i, col in enumerate(columns):
        for c in COLOR_ORDER:
            if col in (TONER_COLUMNS[COLOR_ORDER.index(c)], DRUM_COLUMNS[COLOR_ORDER.index(c)]):
                bg = TONER_COLORS[c]
                fills[i] = (bg, text_color_for_bg(bg))
    return fills


UNKNOWN_CHIP = ("#e2e8f0", "#334155")      # gris : niveau inconnu (comme l'appli)
PERCENT_FORMAT = '0" %"'


def column_colors(columns) -> dict:
    """{index de colonne: couleur du consommable} (toners et tambours)."""
    out = {}
    for i, col in enumerate(columns):
        for c in COLOR_ORDER:
            if col in (TONER_COLUMNS[COLOR_ORDER.index(c)], DRUM_COLUMNS[COLOR_ORDER.index(c)]):
                out[i] = TONER_COLORS[c]
    return out


def cell_style(columns):
    """Style des cellules Excel, comme les pastilles de l'application :
    toner / tambour sur fond de LEUR couleur (texte contrasté), gris si le
    niveau est inconnu ; les pourcentages restent des nombres (filtres, tris)
    affichés « 45 % »."""
    colors = column_colors(columns)
    pct_cols = {i for i, col in enumerate(columns) if i in colors or col.endswith("(%)")}

    def style(i, value):
        if i not in pct_cols or value in ("", None):
            return None
        if value == "?":
            return UNKNOWN_CHIP
        if i in colors:
            bg = colors[i]
            return (bg, text_color_for_bg(bg), PERCENT_FORMAT)
        return ("#f8fafc", "#0f172a", PERCENT_FORMAT)
    return style


def plain_header(column) -> str:
    """En-tête Excel sans pastille emoji (Excel les affiche en noir et blanc ;
    la couleur est portée par la cellule d'en-tête elle-même)."""
    for chip in DRUM_COLOR_CHIPS.values():
        if column.startswith(chip + " "):
            return column[len(chip) + 1:]
    return column


def export(path, devices, messages_of=None):
    """.xlsx (filtres actifs, en-têtes et cellules aux couleurs des
    consommables) ou .csv (séparateur « ; », UTF-8 avec BOM : texte seul, ni
    filtre ni couleur — le format ne le permet pas)."""
    from .table_export import write_csv, write_xlsx
    columns, rows = build_rows(devices, messages_of)
    if str(path).lower().endswith(".xlsx"):
        write_xlsx(path, [("Imprimantes", [plain_header(c) for c in columns], rows,
                           header_fills(columns), cell_style(columns))])
    else:
        write_csv(path, columns, rows)
    return columns, rows
