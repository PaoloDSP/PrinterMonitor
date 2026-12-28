"""Relevé des versions de firmware de tout le parc (mode avancé).

Il n'existe PAS d'objet SNMP standard « version du firmware » (la
Printer-MIB n'en définit pas) : chaque constructeur expose l'information à
sa façon. Les sources sont essayées dans l'ordre ; la source retenue est
toujours affichée, pour que le technicien juge de sa fiabilité :

* Lexmark : version dans la description système (« … version CXTPC.081.234 ») ;
* Brother : firmware de la carte réseau (« Firmware Ver.1.23 ») ;
* HP : objets de la MIB HP LaserJet (version / date du firmware) ;
* Kyocera : objet système de la MIB Kyocera ;
* toutes marques : ENTITY-MIB (entPhysicalFirmwareRev / SoftwareRev),
  logiciels installés (hrSWInstalledName), puis motif « firmware / version »
  dans la description système.

Les copies des imprimantes sont interrogées : le tableau principal n'est pas
modifié. Lecture seule, quelques requêtes par imprimante.
"""

from __future__ import annotations

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from .device_kind import IMP, MFP, SOURCE_LABELS, guess_from_model

SYS_DESCR = "1.3.6.1.2.1.1.1.0"
SYS_OBJECT_ID = "1.3.6.1.2.1.1.2.0"
HR_DEVICE_DESCR_1 = "1.3.6.1.2.1.25.3.2.1.3.1"
ENT_FIRMWARE_REV = "1.3.6.1.2.1.47.1.1.1.1.9"
ENT_SOFTWARE_REV = "1.3.6.1.2.1.47.1.1.1.1.10"
HR_SW_INSTALLED_NAME = "1.3.6.1.2.1.25.6.3.1.2"

# Objets constructeur (GET), libellé de la source.
VENDOR_OIDS = {
    "hp": (("1.3.6.1.4.1.11.2.3.9.4.2.1.1.18.7.0", "MIB HP (version du firmware)"),
           ("1.3.6.1.4.1.11.2.3.9.4.2.1.1.3.5.0", "MIB HP (date du firmware)")),
    "kyocera": (("1.3.6.1.4.1.1347.43.5.4.1.5.1.1", "MIB Kyocera (système)"),),
    "brother": (("1.3.6.1.4.1.2435.2.4.3.1240.1.4.0", "MIB Brother (carte réseau)"),),
}

_LEXMARK_RE = re.compile(r"\bversion\s+([A-Z0-9]{2,}[.\-][A-Z0-9.\-_]+)", re.I)
_BROTHER_RE = re.compile(r"firmware\s*ver\.?\s*([\w.\-]+)", re.I)
_GENERIC_RE = re.compile(
    r"\b(?:firmware|f/w|fw|sys(?:tem)?\s*ver(?:sion)?|version|ver\.?)\s*[:=]?\s*v?"
    r"([0-9][\w.\-]{0,30}|[A-Z]{1,6}[0-9][\w.\-]{1,30})", re.I)


@dataclass
class FirmwareResult:
    ip: str
    tag: str
    site: str
    location: str
    model: str                 # modèle CMDB
    snmp_model: str = ""       # modèle renvoyé par la machine
    kind: str = ""             # IMP / MFP / ""
    kind_source: str = ""
    firmware: str = ""
    source: str = ""
    sys_descr: str = ""
    reachable: bool = True
    error: str = ""


def _valid(value) -> str:
    text = str(value or "").strip().strip("\x00").strip()
    low = text.lower()
    if not text or low.startswith("no such") or low.startswith("end of mib") \
            or len(text) > 80 or text in ("-", "0", "0.0"):
        return ""
    return text


def firmware_from_descr(sys_descr, vendor) -> tuple:
    """(version, source) déduits de la description système, sinon ("", "")."""
    text = str(sys_descr or "")
    if vendor == "lexmark":
        m = _LEXMARK_RE.search(text)
        if m:
            return m.group(1), "description SNMP (Lexmark)"
    if vendor == "brother" or "brother" in text.lower():
        m = _BROTHER_RE.search(text)
        if m:
            return m.group(1), "description SNMP (carte réseau Brother)"
    m = _GENERIC_RE.search(text)
    if m:
        return m.group(1).rstrip(".,;"), "description SNMP"
    return "", ""


def read_firmware(device, community, port) -> FirmwareResult:
    """Interroge UNE imprimante (copie) et retourne son relevé."""
    res = FirmwareResult(ip=device.ip, tag=device.tag or "", site=device.site or "",
                         location=device.location or "", model=device.csv_model or "",
                         kind=getattr(device, "device_kind", "") or "",
                         kind_source=getattr(device, "device_kind_source", "") or "")
    device._begin_snmp_session()
    try:
        reachable, detail = device._quick_probe(community, port)
        if not reachable:
            res.reachable, res.error, res.source = False, str(detail or "injoignable"), "injoignable"
            return res
        try:
            ident = device.snmp_get_batch(community, port, [SYS_DESCR, SYS_OBJECT_ID, HR_DEVICE_DESCR_1])
        except Exception:
            ident = {}
            for oid in (SYS_DESCR, SYS_OBJECT_ID, HR_DEVICE_DESCR_1):
                try:
                    ident[oid] = device.snmp_get(community, port, oid)
                except Exception:
                    ident[oid] = None
        res.sys_descr = _valid(ident.get(SYS_DESCR)) or str(ident.get(SYS_DESCR) or "")[:200]
        res.snmp_model = _valid(ident.get(HR_DEVICE_DESCR_1))
        device.model = res.sys_descr
        vendor = device._detect_vendor(_valid(ident.get(SYS_OBJECT_ID)), res.snmp_model)

        version, source = "", ""
        if vendor == "lexmark":
            version, source = firmware_from_descr(res.sys_descr, vendor)
        for oid, label in VENDOR_OIDS.get(vendor, ()):
            if version:
                break
            try:
                value = _valid(device.snmp_get(community, port, oid))
            except Exception:
                value = ""
            if value:
                version, source = value, label
        if not version:
            for base, label in ((ENT_FIRMWARE_REV, "ENTITY-MIB (firmware)"),
                                (ENT_SOFTWARE_REV, "ENTITY-MIB (logiciel)"),
                                (HR_SW_INSTALLED_NAME, "logiciels installés (HOST-RESOURCES)")):
                try:
                    rows = device.snmp_walk_raw(community, port, base)
                except Exception:
                    rows = []
                value = next((_valid(r[-1]) for r in rows or [] if _valid(r[-1])), "")
                if value:
                    version, source = value, label
                    break
        if not version:
            version, source = firmware_from_descr(res.sys_descr, vendor)
        res.firmware, res.source = version, (source or "non trouvée")
        # Type encore inconnu : modèle réel renvoyé par la machine.
        if not res.kind:
            kind = guess_from_model(res.snmp_model) or guess_from_model(res.sys_descr)
            if kind:
                res.kind, res.kind_source = kind, "snmp"
        return res
    except Exception as exc:
        res.error, res.source = str(exc)[:200], "erreur"
        return res
    finally:
        device._end_snmp_session()


def select_devices(devices, kinds, include_unknown=True):
    """Imprimantes à interroger selon le type demandé (IMP, MFP ou les deux).
    Les types inconnus sont inclus si demandé : la machine peut révéler son
    type pendant l'interrogation."""
    kinds = set(kinds)
    return [d for d in devices
            if (getattr(d, "device_kind", "") in kinds)
            or (include_unknown and not getattr(d, "device_kind", ""))]


def scan_firmware(devices, community, port, workers=8, stop_event=None, progress=None,
                  reader=None):
    """Relevé en parallèle -> liste de FirmwareResult (ordre de la CMDB)."""
    from .consumable_alerts import clone_device, keep_snmp_memory
    stop_event = stop_event or threading.Event()
    devices = list(devices or [])
    out = [None] * len(devices)
    done = [0]
    lock = threading.Lock()

    def work(i, original):
        if stop_event.is_set():
            return
        dev = clone_device(original)
        dev.device_kind = getattr(original, "device_kind", "")
        dev.device_kind_source = getattr(original, "device_kind_source", "")
        try:
            out[i] = (reader or read_firmware)(dev, community, port)
        except Exception as exc:
            out[i] = FirmwareResult(ip=dev.ip, tag=dev.tag, site=dev.site, location=dev.location,
                                    model=dev.csv_model, error=str(exc)[:200], source="erreur")
        keep_snmp_memory(dev, original)
        with lock:
            done[0] += 1
            n = done[0]
        if progress:
            progress(n, len(devices))

    with ThreadPoolExecutor(max_workers=max(1, int(workers)), thread_name_prefix="firmware") as ex:
        for i, d in enumerate(devices):
            ex.submit(work, i, d)
    return [r for r in out if r is not None]


def summary_by_model(results) -> list:
    """[(modèle, type, version, nombre)] : versions présentes par modèle,
    pour repérer les machines qui ne sont pas à jour."""
    counts = {}
    for r in results:
        if not r.reachable:
            continue
        model = r.model or r.snmp_model or "?"
        key = (model, r.kind or "?", r.firmware or "(non trouvée)")
        counts[key] = counts.get(key, 0) + 1
    return sorted(((m, k, v, n) for (m, k, v), n in counts.items()),
                  key=lambda t: (t[0], -t[3], t[2]))


def kind_label(result) -> str:
    if not result.kind:
        return "?"
    src = SOURCE_LABELS.get(result.kind_source, "")
    return f"{result.kind}" + (f" ({src})" if src else "")


DETAIL_HEADER = ["Grand site", "Tatouage", "Adresse IP", "Localisation", "Modèle (CMDB)",
                 "Modèle (SNMP)", "Type", "Origine du type", "Firmware", "Source du firmware",
                 "Joignable", "Erreur", "Description SNMP"]
SUMMARY_HEADER = ["Modèle", "Type", "Version du firmware", "Nombre de machines"]


def detail_rows(results):
    for r in results:
        yield [r.site, r.tag, r.ip, r.location, r.model, r.snmp_model, r.kind or "?",
               SOURCE_LABELS.get(r.kind_source, ""), r.firmware, r.source,
               "oui" if r.reachable else "non", r.error, r.sys_descr]


def export_xlsx(path, results):
    """Classeur Excel : feuille « Firmwares » (une information par colonne,
    filtres automatiques, en-tête figé) + feuille « Synthèse par modèle »."""
    from .table_export import write_xlsx
    write_xlsx(path, [("Firmwares", DETAIL_HEADER, list(detail_rows(results))),
                      ("Synthèse par modèle", SUMMARY_HEADER,
                       [list(r) for r in summary_by_model(results)])])


def export(path, results):
    """Export selon l'extension : .csv (une ligne par machine, séparateur
    « ; » pour Excel en français) ou .xlsx (avec la synthèse par modèle)."""
    from .table_export import write_csv
    if str(path).lower().endswith(".csv"):
        write_csv(path, DETAIL_HEADER, detail_rows(results))
    else:
        export_xlsx(path, results)


__all__ = ["IMP", "MFP", "FirmwareResult", "read_firmware", "scan_firmware",
           "select_devices", "summary_by_model", "export_xlsx", "firmware_from_descr"]
