"""Alertes « bouteilles de récupération toner / agrafes » de tout le parc.

1. Analyse légère de TOUTES les imprimantes de la CMDB (tous les Grands
   sites, quel que soit le filtre affiché) : seuls les consommables sont lus
   (PrinterDevice.refresh_supplies_only), sur des copies des imprimantes —
   le tableau principal n'est pas modifié.
2. État de la bouteille et des agrafes avec les règles de l'application
   (get_bottle_status / get_staples_status et seuils des Paramètres).
3. Un e-mail par Grand site en alerte, adressé au technicien de ce site :
   via Outlook (brouillon à relire, ou envoi direct), SMTP, ou le client de
   messagerie par défaut (mailto) en dernier recours.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import re
import smtplib
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from email.message import EmailMessage
from urllib.parse import quote

logger = logging.getLogger(__name__)

DEFAULT_SETTINGS = {
    "recipients": {},            # {Grand site: "tech@domaine; autre@domaine"}
    "cc": "",
    "method": "outlook_draft",   # outlook_draft | outlook_send | smtp | mailto
    "smtp_host": "",
    "smtp_port": 25,
    "smtp_from": "",
    "smtp_starttls": False,
    "staples_threshold": 10,
    # Imprimantes interrogées en parallèle (attente réseau surtout : un
    # nombre élevé raccourcit fortement l'analyse d'un grand parc).
    "parallel_scans": 24,
    # N'analyser que les modèles équipés d'un bac toner ou d'agrafes.
    "only_equipped_models": True,
    "template": {},              # modèle personnalisé (vide = modèle par défaut)
}

METHOD_LABELS = {
    "outlook_draft": "Outlook : brouillons à relire",
    "outlook_send": "Outlook : envoi direct",
    "smtp": "Serveur SMTP",
    "mailto": "Messagerie par défaut (mailto)",
}

BOTTLE_ALERTS = ("Alerte", "Pleine")


@dataclass
class ScanResult:
    ip: str
    tag: str
    site: str
    location: str
    model: str
    bottle: str = "None"         # OK / Alerte / Pleine / Niveau inconnu / None
    bottle_pct: object = None
    staples: str = "None"        # OK / Alerte / Niveau inconnu / None
    staples_pct: object = None
    reachable: bool = True
    error: str = ""
    supplies_read: bool = False    # consommables effectivement lus

    @property
    def bottle_alert(self):
        return self.bottle in BOTTLE_ALERTS

    @property
    def staples_alert(self):
        return self.staples == "Alerte"

    @property
    def has_alert(self):
        return self.bottle_alert or self.staples_alert


def _pct_of(device, keywords, receptacle=False):
    for s in getattr(device, "supplies", []) or []:
        text = f"{s.description} {s.supply_type or ''}".lower()
        if (receptacle and s.is_receptacle()) or any(k in text for k in keywords):
            return s.percentage
    return None


def evaluate(device, bottle_threshold=5, staples_threshold=10) -> ScanResult:
    """État bouteille / agrafes d'une imprimante dont les consommables sont lus."""
    return ScanResult(
        ip=device.ip, tag=device.tag or "", site=device.site or "",
        location=device.location or "", model=device.csv_model or device.model or "",
        bottle=device.get_bottle_status(bottle_threshold),
        bottle_pct=_pct_of(device, (), receptacle=True),
        staples=device.get_staples_status(staples_threshold),
        staples_pct=_pct_of(device, ("agraf", "staple")),
        reachable=not getattr(device, "reachability", ""),
        error=getattr(device, "error", "") or "",
        supplies_read=bool(getattr(device, "supplies", None)))


# Mémoire SNMP d'une imprimante conservée d'une analyse à l'autre :
# GETBULK refusé (évite d'attendre à nouveau le délai), source Epson retenue.
_SNMP_MEMORY = ("_bulk_disabled_until", "_epson_plan")


def clone_device(device):
    """Copie « vierge » d'une imprimante de la CMDB (les données affichées
    dans le tableau principal ne sont pas touchées par l'analyse) ; la
    mémoire SNMP de l'imprimante est reprise."""
    from .snmp import PrinterDevice
    clone = PrinterDevice(device.ip, tag=device.tag, brand=getattr(device, "brand", ""),
                          csv_model=device.csv_model, site=device.site,
                          location=device.location)
    for attr in _SNMP_MEMORY:
        if hasattr(device, attr):
            setattr(clone, attr, getattr(device, attr))
    return clone


def keep_snmp_memory(clone, original):
    """Reporte sur l'imprimante d'origine ce que l'analyse a appris."""
    for attr in _SNMP_MEMORY:
        if hasattr(clone, attr):
            try:
                setattr(original, attr, getattr(clone, attr))
            except Exception:
                pass


# ── Filtre des modèles équipés (bac toner / agrafes) ─────────────────────

LEARNED_FILE = "printer_monitor_equipement_modeles.json"
# Un modèle n'est déclaré « sans bac ni agrafes » par l'observation qu'après
# ce nombre de machines lues sans en trouver (les agrafes dépendent du module
# de finition, présent sur certaines machines seulement).
LEARNED_MIN_READS = 3


def load_equipment_catalog(conso_dir):
    """(modèles équipés {clé: {"bouteille", "agrafes"}}, modèles connus)
    d'après la feuille DATA du fichier de gestion le plus récent."""
    from .device_kind import model_key
    from .stock import daily_file_date
    from pathlib import Path
    if not conso_dir or not Path(conso_dir).is_dir():
        return {}, set()
    files = sorted((d, p) for p in Path(conso_dir).rglob("*.xlsx")
                   if not p.name.startswith("~$") for d in [daily_file_date(p)] if d)
    if not files:
        return {}, set()
    import warnings
    import openpyxl
    equipped, known = {}, set()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = openpyxl.load_workbook(files[-1][1], read_only=True, data_only=True)
        try:
            sheet = next((wb[n] for n in wb.sheetnames if n.strip().upper() == "DATA"), None)
            for r in (sheet.iter_rows(min_row=2, values_only=True) if sheet is not None else ()):
                if not r or len(r) < 5 or not r[4]:
                    continue
                key = model_key(r[4])
                known.add(key)
                kind = str(r[3] or "").upper()
                if "BAC" in kind:
                    equipped.setdefault(key, set()).add("bouteille")
                if "AGRAF" in kind:
                    equipped.setdefault(key, set()).add("agrafes")
        finally:
            wb.close()
    return equipped, known


class LearnedEquipment:
    """Ce que les analyses ont observé par modèle (fichier JSON local)."""

    def __init__(self, path=None):
        self.path = path or LEARNED_FILE
        try:
            with open(self.path, encoding="utf-8") as f:
                self.data = json.load(f)
        except Exception:
            self.data = {}

    def update(self, results, devices_by_ip):
        from .device_kind import model_key
        for r in results:
            if not r.supplies_read:
                continue
            dev = devices_by_ip.get(r.ip)
            key = model_key(getattr(dev, "csv_model", "") or r.model)
            if not key:
                continue
            entry = self.data.setdefault(key, {"reads": 0, "bouteille": False, "agrafes": False})
            entry["reads"] += 1
            entry["bouteille"] = entry["bouteille"] or r.bottle != "None"
            entry["agrafes"] = entry["agrafes"] or r.staples != "None"

    def save(self):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
        except Exception:
            logger.exception("Mémoire des modèles non enregistrée")


def plan_scan(devices, equipped, known, learned=None):
    """(à analyser, exclues [(imprimante, raison)]).

    Analysée : modèle équipé d'après le catalogue, ou chez qui une analyse a
    déjà trouvé une bouteille / des agrafes, ou modèle inconnu (prudence).
    Exclue : modèle connu du catalogue sans bac ni agrafes, ou modèle lu sur
    au moins LEARNED_MIN_READS machines sans jamais en trouver."""
    from .device_kind import model_key
    learned = learned or {}
    to_scan, skipped = [], []
    for d in devices:
        key = model_key(getattr(d, "csv_model", ""))
        seen = learned.get(key) or {}
        if key in equipped or seen.get("bouteille") or seen.get("agrafes"):
            to_scan.append(d)
        elif key and key in known:
            skipped.append((d, "modèle sans bac toner ni agrafes (catalogue)"))
        elif key and seen.get("reads", 0) >= LEARNED_MIN_READS:
            skipped.append((d, "aucun bac ni agrafes trouvé sur %d machine(s) de ce modèle"
                            % seen["reads"]))
        else:
            to_scan.append(d)
    return to_scan, skipped


def scan_fleet(devices, community, port, bottle_threshold=5, staples_threshold=10,
               workers=24, stop_event=None, progress=None, reader=None):
    """Analyse toutes les imprimantes en parallèle -> liste de ScanResult.

    ``reader(device)`` (tests) remplace la lecture SNMP réelle."""
    stop_event = stop_event or threading.Event()
    devices = list(devices or [])
    results = [None] * len(devices)
    done = [0]
    lock = threading.Lock()

    def work(i, original):
        if stop_event.is_set():
            return
        dev = clone_device(original)
        try:
            if reader is not None:
                reader(dev)
            else:
                dev.refresh_supplies_only(community, port, stop_event)
        except Exception as exc:
            dev.error = str(exc)
        keep_snmp_memory(dev, original)
        results[i] = evaluate(dev, bottle_threshold, staples_threshold)
        with lock:
            done[0] += 1
            n = done[0]
        if progress:
            progress(n, len(devices))

    with ThreadPoolExecutor(max_workers=max(1, int(workers)), thread_name_prefix="conso-alerts") as ex:
        for i, d in enumerate(devices):
            ex.submit(work, i, d)
    return [r for r in results if r is not None]


def group_alerts(results) -> dict:
    """{Grand site: [ScanResult en alerte]} (sites triés, imprimantes par IP)."""
    out = {}
    for r in results:
        if r.has_alert:
            out.setdefault(r.site or "(sans Grand site)", []).append(r)
    for site in out:
        out[site].sort(key=lambda r: tuple(int(p) if p.isdigit() else 0 for p in r.ip.split(".")))
    return dict(sorted(out.items()))


def _fmt_pct(value):
    return "" if value is None else f" ({value} %)"


# ── Modèle de l'e-mail (modifiable depuis l'application) ──────────────────

DEFAULT_TEMPLATE = {
    "subject": "[Printer Monitor] {site} : alerte {resume}",
    "body": (
        "Bonjour,\n"
        "\n"
        "L'analyse du parc du {date} à {heure} signale les alertes suivantes "
        "sur le Grand site {site} :\n"
        "\n"
        "{liste}\n"
        "\n"
        "Merci d'intervenir.\n"
        "\n"
        "Message préparé par Printer Monitor."
    ),
    "line": "- {tatouage} | {ip} | {modele} | {emplacement}\n{alertes}",
    "bottle_almost": "    -> Bouteille de récupération presque pleine ({pct} %)",
    "bottle_full": "    -> Bouteille de récupération PLEINE ({pct} %)",
    "staples": "    -> Agrafes à remplacer ({pct} %)",
}

# Variables disponibles, par champ du modèle (nom, description).
TEMPLATE_VARIABLES = {
    "mail": (
        ("site", "Grand site"),
        ("date", "date de l'analyse (jj/mm/aaaa)"),
        ("heure", "heure de l'analyse (hh:mm)"),
        ("nb_imprimantes", "nombre d'imprimantes en alerte"),
        ("nb_bouteilles", "nombre de bouteilles en alerte"),
        ("nb_agrafes", "nombre de recharges d'agrafes en alerte"),
        ("resume", "ex. « 2 bouteilles de récupération toner et 1 recharge d'agrafes »"),
        ("liste", "liste des imprimantes (une « ligne par imprimante » chacune)"),
    ),
    "line": (
        ("tatouage", "tatouage (ou IP si absent)"),
        ("ip", "adresse IP"),
        ("modele", "modèle"),
        ("emplacement", "localisation de la CMDB"),
        ("alertes", "textes d'alerte de l'imprimante"),
    ),
    "alert": (
        ("pct", "niveau en % (« ? » si inconnu)"),
    ),
}
_FIELD_SCOPE = {"subject": "mail", "body": "mail", "line": "line",
                "bottle_almost": "alert", "bottle_full": "alert", "staples": "alert"}
_VAR_RE = re.compile(r"\{(\w+)\}")


def merged_template(custom=None) -> dict:
    """Modèle par défaut complété / remplacé par le modèle personnalisé."""
    tpl = dict(DEFAULT_TEMPLATE)
    for key, value in (custom or {}).items():
        if key in tpl and isinstance(value, str):
            tpl[key] = value
    return tpl


def render(text, values) -> str:
    """Remplace {variable} par sa valeur ; une variable inconnue reste telle
    quelle (jamais d'erreur, même avec des accolades isolées)."""
    return _VAR_RE.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values
                       else m.group(0), str(text or ""))


def unknown_variables(template) -> dict:
    """{champ: [variables inconnues]} pour avertir avant l'enregistrement."""
    out = {}
    for field_name, text in (template or {}).items():
        scope = _FIELD_SCOPE.get(field_name)
        if scope is None:
            continue
        allowed = {name for name, _d in TEMPLATE_VARIABLES[scope]}
        bad = sorted({v for v in _VAR_RE.findall(str(text or "")) if v not in allowed})
        if bad:
            out[field_name] = bad
    return out


def _plural(n, singular, plural):
    return f"{n} {singular if n == 1 else plural}"


def build_message(site, alerts, when=None, template=None):
    """(objet, corps texte) de l'e-mail d'un Grand site, selon le modèle."""
    when = when or _dt.datetime.now()
    tpl = merged_template(template)
    n_bottle = sum(1 for r in alerts if r.bottle_alert)
    n_staples = sum(1 for r in alerts if r.staples_alert)
    parts = []
    if n_bottle:
        parts.append(_plural(n_bottle, "bouteille de récupération toner",
                             "bouteilles de récupération toner"))
    if n_staples:
        parts.append(_plural(n_staples, "recharge d'agrafes", "recharges d'agrafes"))
    lines = []
    for r in alerts:
        what = []
        if r.bottle_alert:
            key = "bottle_full" if r.bottle == "Pleine" else "bottle_almost"
            what.append(render(tpl[key], {"pct": "?" if r.bottle_pct is None else r.bottle_pct}))
        if r.staples_alert:
            what.append(render(tpl["staples"], {"pct": "?" if r.staples_pct is None else r.staples_pct}))
        lines.append(render(tpl["line"], {
            "tatouage": r.tag or r.ip, "ip": r.ip, "modele": r.model,
            "emplacement": r.location, "alertes": "\n".join(what)}).rstrip("\n"))
    values = {
        "site": site, "date": f"{when:%d/%m/%Y}", "heure": f"{when:%H:%M}",
        "nb_imprimantes": len(alerts), "nb_bouteilles": n_bottle, "nb_agrafes": n_staples,
        "resume": " et ".join(parts), "liste": "\n".join(lines),
    }
    subject = " ".join(render(tpl["subject"], values).split())   # objet sur une ligne
    return subject, render(tpl["body"], values)


def build_mails(grouped, recipients, cc="", when=None, template=None):
    """Liste de dict {site, to, cc, subject, body, count} ; sites sans
    destinataire : to = ""."""
    mails = []
    for site, alerts in grouped.items():
        subject, body = build_message(site, alerts, when, template)
        mails.append({"site": site, "to": (recipients or {}).get(site, "").strip(),
                      "cc": cc.strip(), "subject": subject, "body": body,
                      "count": len(alerts)})
    return mails


def _split_addresses(text):
    return [a.strip() for a in str(text or "").replace(",", ";").split(";") if a.strip()]


# ── Export ─────────────────────────────────────────────────────────────────

EXPORT_HEADER = ["Grand site", "Tatouage", "Adresse IP", "Localisation", "Modèle",
                 "En alerte", "Bouteille récup. (état)", "Bouteille récup. (%)",
                 "Agrafes (état)", "Agrafes (%)", "Joignable", "Erreur"]
_STATE_LABELS = {"None": "absente", "OK": "OK", "Alerte": "Alerte", "Pleine": "Pleine",
                 "Niveau inconnu": "niveau inconnu"}


def export_rows(results):
    """Une ligne par machine analysée (les alertes en premier), une
    information par colonne ; les pourcentages restent numériques."""
    ordered = sorted(results, key=lambda r: (not r.has_alert, r.site or "", r.ip))
    for r in ordered:
        yield [r.site, r.tag, r.ip, r.location, r.model, "oui" if r.has_alert else "non",
               _STATE_LABELS.get(r.bottle, r.bottle), r.bottle_pct,
               _STATE_LABELS.get(r.staples, r.staples), r.staples_pct,
               "oui" if r.reachable else "non", r.error]


def export(path, results):
    """.csv (séparateur « ; ») ou .xlsx (feuille « Analyse » + « Alertes »)."""
    from .table_export import write_csv, write_xlsx
    rows = list(export_rows(results))
    if str(path).lower().endswith(".csv"):
        write_csv(path, EXPORT_HEADER, rows)
    else:
        write_xlsx(path, [("Alertes", EXPORT_HEADER, [r for r in rows if r[5] == "oui"]),
                          ("Analyse complète", EXPORT_HEADER, rows)])


# ── Envoi ──────────────────────────────────────────────────────────────────

def send_outlook(mails, send_now=False, timeout=180):
    """Crée les e-mails dans Outlook (bureau) : brouillons affichés pour
    relecture, ou envoi direct. Retourne {site: (ok, message)}."""
    if os.name != "nt":
        return {m["site"]: (False, "Outlook indisponible") for m in mails}
    work = tempfile.mkdtemp(prefix="pm_mails_")
    data_path = os.path.join(work, "mails.json")
    res_path = os.path.join(work, "result.txt")
    script_path = os.path.join(work, "send.ps1")
    with open(data_path, "w", encoding="utf-8") as f:
        json.dump(mails, f, ensure_ascii=False)
    q = lambda s: "'" + str(s).replace("'", "''") + "'"  # noqa: E731
    script = "\r\n".join([
        "$ErrorActionPreference = 'Stop'",
        "$out = New-Object System.Collections.Generic.List[string]",
        "try { $ol = New-Object -ComObject Outlook.Application }",
        "catch { ('ERROR * Outlook indisponible : ' + $_.Exception.Message) | "
        "Set-Content -LiteralPath %s -Encoding UTF8; exit 2 }" % q(res_path),
        "$mails = Get-Content -LiteralPath %s -Raw -Encoding UTF8 | ConvertFrom-Json" % q(data_path),
        "foreach ($m in $mails) {",
        "  try {",
        "    $item = $ol.CreateItem(0)",
        "    $item.To = $m.to; if ($m.cc) { $item.CC = $m.cc }",
        "    $item.Subject = $m.subject; $item.Body = $m.body",
        "    %s" % ("$item.Send()" if send_now else "$item.Display($false)"),
        "    $out.Add('OK ' + $m.site)",
        "  } catch { $out.Add('ERROR ' + $m.site + ' : ' + $_.Exception.Message) }",
        "}",
        "$out | Set-Content -LiteralPath %s -Encoding UTF8" % q(res_path),
    ])
    with open(script_path, "w", encoding="utf-8-sig") as f:
        f.write(script)
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                        "Bypass", "-File", script_path],
                       capture_output=True, text=True, timeout=timeout, **kwargs)
        with open(res_path, encoding="utf-8-sig") as f:
            lines = [l.strip() for l in f if l.strip()]
    except Exception as exc:
        return {m["site"]: (False, str(exc)[:200]) for m in mails}
    finally:
        for p in (data_path, res_path, script_path):
            try:
                os.remove(p)
            except OSError:
                pass
        try:
            os.rmdir(work)
        except OSError:
            pass
    results = {}
    for line in lines:
        if line.startswith("ERROR * "):
            return {m["site"]: (False, line[8:]) for m in mails}
        if line.startswith("OK "):
            results[line[3:]] = (True, "envoyé" if send_now else "brouillon ouvert dans Outlook")
        elif line.startswith("ERROR "):
            site, _, msg = line[6:].partition(" : ")
            results[site] = (False, msg)
    for m in mails:
        results.setdefault(m["site"], (False, "aucune réponse d'Outlook"))
    return results


def send_smtp(mails, host, port=25, sender="", starttls=False, timeout=30):
    """Envoi par un serveur SMTP (relais d'entreprise, sans authentification)."""
    results = {}
    if not host or not sender:
        return {m["site"]: (False, "serveur SMTP ou expéditeur non renseigné") for m in mails}
    try:
        with smtplib.SMTP(host, int(port or 25), timeout=timeout) as smtp:
            if starttls:
                smtp.starttls()
            for m in mails:
                msg = EmailMessage()
                msg["From"] = sender
                msg["To"] = ", ".join(_split_addresses(m["to"]))
                if m.get("cc"):
                    msg["Cc"] = ", ".join(_split_addresses(m["cc"]))
                msg["Subject"] = m["subject"]
                msg.set_content(m["body"])
                try:
                    smtp.send_message(msg)
                    results[m["site"]] = (True, "envoyé")
                except Exception as exc:
                    results[m["site"]] = (False, str(exc)[:200])
    except Exception as exc:
        return {m["site"]: (False, "connexion SMTP impossible : %s" % str(exc)[:150]) for m in mails}
    return results


def mailto_url(mail):
    params = [f"subject={quote(mail['subject'])}", f"body={quote(mail['body'])}"]
    if mail.get("cc"):
        params.append(f"cc={quote(mail['cc'])}")
    return "mailto:%s?%s" % (quote(mail["to"], safe="@;,."), "&".join(params))


def send_mailto(mails, opener=None):
    import webbrowser
    opener = opener or webbrowser.open
    results = {}
    for m in mails:
        try:
            opener(mailto_url(m))
            results[m["site"]] = (True, "ouvert dans la messagerie par défaut")
        except Exception as exc:
            results[m["site"]] = (False, str(exc)[:200])
    return results


def send_mails(mails, settings):
    method = settings.get("method", "outlook_draft")
    if method == "smtp":
        return send_smtp(mails, settings.get("smtp_host"), settings.get("smtp_port", 25),
                         settings.get("smtp_from", ""), bool(settings.get("smtp_starttls")))
    if method == "mailto":
        return send_mailto(mails)
    results = send_outlook(mails, send_now=(method == "outlook_send"))
    # Outlook « classique » absent (ou nouvel Outlook de Windows 11, qui ne se
    # pilote pas) : repli sur la messagerie par défaut, pour que l'alerte
    # parte quand même (l'utilisateur clique sur « Envoyer »).
    if results and all(not ok and "Outlook indisponible" in msg for ok, msg in results.values()):
        fallback = send_mailto(mails)
        return {site: (ok, msg + " (Outlook indisponible : repli)")
                for site, (ok, msg) in fallback.items()}
    return results
