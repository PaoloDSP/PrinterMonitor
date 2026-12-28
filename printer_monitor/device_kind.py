"""Type de machine : IMP (imprimante) ou MFP (multifonction).

Ordre de détection (la première source qui répond l'emporte) :

1. colonne « Type » de la CMDB (colonne T du format CMDB, ou en-tête
   « Type » / « IMP/MFP » d'un autre fichier) ;
2. catalogue des modèles du fichier de gestion des consommables (feuille
   « Modèles » : Marque / Modèles / Type, et colonne Type de la feuille DATA) ;
3. autres machines de la CMDB du même modèle dont le type est connu ;
4. nom du modèle (codes de gamme : Lexmark MX/CX/X… = MFP, MS/CS/C… = IMP,
   Brother MFC/DCP = MFP, HL = IMP, mention « MFP », Kyocera ECOSYS M / P…) ;
5. après interrogation SNMP : modèle réel renvoyé par la machine (même règles).
"""

from __future__ import annotations

import re
import unicodedata
import warnings
from collections import Counter
from pathlib import Path

IMP, MFP = "IMP", "MFP"

SOURCE_LABELS = {
    "cmdb": "colonne Type de la CMDB",
    "catalogue": "catalogue des modèles",
    "parc": "autres machines du même modèle",
    "modele": "nom du modèle",
    "snmp": "modèle renvoyé en SNMP",
}


def _fold(text) -> str:
    text = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in text if not unicodedata.combining(c)).upper().strip()


def normalize_kind(value) -> str:
    """« MFP », « Multifonction », « Copieur » -> MFP ; « IMP »,
    « Imprimante », « Printer » -> IMP ; sinon ""."""
    t = _fold(value)
    if not t:
        return ""
    if "MFP" in t or "MULTIF" in t or "COPIEUR" in t or "MFC" in t:
        return MFP
    if t in ("IMP", "IMPRIMANTE", "PRINTER") or t.startswith("IMP"):
        return IMP
    return ""


def model_key(model) -> str:
    """Clé de modèle sans marque ni espaces : « Lexmark CX 920de » -> « CX920DE »."""
    t = _fold(model)
    for brand in ("LEXMARK", "BROTHER", "KYOCERA", "EPSON", "HEWLETT-PACKARD", "HP",
                  "RICOH", "CANON", "XEROX", "SAMSUNG", "KONICA MINOLTA", "SHARP"):
        if t.startswith(brand + " "):
            t = t[len(brand) + 1:]
    return re.sub(r"[^A-Z0-9]", "", t)


_MFP_WORDS = re.compile(
    r"\b(MFP|MFC|DCP|MULTIFUNCTION|MULTIFONCTION|ALL-IN-ONE|AIO|TASKALFA|WORKCENTRE|"
    r"WORKCENTER|ALTALINK|IMAGERUNNER|IR-ADV|BIZHUB|COPIER|COPIEUR)\b")
_IMP_WORDS = re.compile(r"\b(PHASER|HL|PRINTER ONLY|IMPRIMANTE)\b")


_OTHER_BRANDS = ("HP", "HEWLETT", "BROTHER", "KYOCERA", "EPSON", "RICOH", "CANON",
                 "XEROX", "SAMSUNG", "KONICA", "SHARP", "TOSHIBA", "OKI")


def guess_from_model(model, brand="") -> str:
    """Type d'après un nom / code de modèle (CMDB ou SNMP), sinon ""."""
    text = _fold(model)
    if not text:
        return ""
    brand_text = _fold(brand) + " " + text
    if _MFP_WORDS.search(text):
        return MFP
    if _IMP_WORDS.search(text) or re.search(r"\bHL-?\d", text):
        return IMP
    if re.search(r"\bECOSYS\s*M\d|\bM\d{4}\s*(?:C?I?DN|IDN|DN)\b", text):
        return MFP                       # Kyocera ECOSYS M…
    if re.search(r"\bECOSYS\s*P\d|\bFS-\d", text):
        return IMP                       # Kyocera ECOSYS P…, FS-…
    if re.search(r"\bRICOH\b.*\b(IM|MP)\s?C?\d", text):
        return MFP
    if re.search(r"\bRICOH\b.*\bSP\s?C?\d", text):
        return IMP
    key = model_key(model)
    # Codes de gamme Lexmark (X921, CX920, MX822, XC2235, MB2236…) : jamais
    # pour une autre marque (HP M630 = multifonction, alors que « M » = IMP
    # chez Lexmark).
    if any(re.search(r"\b%s\b" % b, brand_text) for b in _OTHER_BRANDS):
        return ""
    if re.match(r"^(XC|XM|MX|CX|MB|MC|X)\d", key):
        return MFP
    if re.match(r"^(CS|MS|C|M|E|T|W|B)\d", key):
        return IMP
    return ""


def load_models_catalog(conso_dir) -> dict:
    """{clé de modèle: IMP/MFP} lu dans le fichier journalier le plus récent
    du dossier de gestion des consommables (feuilles « Modèles » et DATA)."""
    if not conso_dir or not Path(conso_dir).is_dir():
        return {}
    from .stock import daily_file_date
    files = [(daily_file_date(p), p) for p in Path(conso_dir).rglob("*.xlsx")
             if not p.name.startswith("~$")]
    files = sorted((d, p) for d, p in files if d is not None)
    if not files:
        return {}
    import openpyxl
    catalog = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = openpyxl.load_workbook(files[-1][1], read_only=True, data_only=True)
        try:
            for name in wb.sheetnames:
                folded = _fold(name)
                if folded == "MODELES":
                    for r in wb[name].iter_rows(min_row=2, values_only=True):
                        if r and len(r) > 2 and r[1]:
                            kind = normalize_kind(r[2])
                            if kind:
                                catalog.setdefault(model_key(r[1]), kind)
                elif folded == "DATA":
                    for r in wb[name].iter_rows(min_row=2, values_only=True):
                        if r and len(r) > 5 and r[4]:
                            kind = normalize_kind(r[5])
                            if kind:
                                catalog.setdefault(model_key(r[4]), kind)
        finally:
            wb.close()
    return catalog


def resolve_kinds(devices, catalog=None):
    """Complète device_kind / device_kind_source des imprimantes dont le
    type n'est pas donné par la CMDB (sources 2 à 4)."""
    catalog = catalog or {}
    votes = {}
    for d in devices:
        if getattr(d, "device_kind", "") and getattr(d, "device_kind_source", "") == "cmdb":
            votes.setdefault(model_key(d.csv_model), Counter())[d.device_kind] += 1
    for d in devices:
        if getattr(d, "device_kind", ""):
            continue
        key = model_key(getattr(d, "csv_model", ""))
        kind, source = "", ""
        if key and key in catalog:
            kind, source = catalog[key], "catalogue"
        elif key and votes.get(key):
            kind, source = votes[key].most_common(1)[0][0], "parc"
        else:
            kind = guess_from_model(getattr(d, "csv_model", ""),
                                    getattr(d, "brand", "") or getattr(d, "cmdb_brand", ""))
            source = "modele" if kind else ""
        d.device_kind, d.device_kind_source = kind, source
    return devices
