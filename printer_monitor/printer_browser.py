"""Navigateur dédié aux interfaces Web des imprimantes.

Objectif : ouvrir l'interface HTTPS d'une imprimante dans Chrome (ou Edge)
SANS avertissement de certificat, SANS droits administrateur et SANS aucune
confirmation Windows.

Principe : Chrome et Edge (Chromium) acceptent l'option
``--ignore-certificate-errors-spki-list`` : liste d'empreintes SHA-256
(base64) de clés publiques (SPKI) dont les certificats sont acceptés même
autosignés, expirés ou émis pour un autre nom que l'adresse ouverte. Chromium
n'honore cette option QUE si le navigateur est lancé avec son propre dossier
de profil (``--user-data-dir``) : le profil habituel de l'utilisateur n'est
donc jamais modifié. Les empreintes sont celles des certificats relevés sur
les imprimantes pendant les rafraîchissements (aucune approbation aveugle :
seules les clés effectivement présentées par les imprimantes sont acceptées).

Chrome affiche un bandeau « indicateur de ligne de commande non pris en
charge » à l'ouverture : informatif, il se ferme d'un clic.

Une instance déjà ouverte de ce profil ignore les options d'un nouveau
lancement (le lien s'ouvre simplement dans un nouvel onglet). Si la clé de
l'imprimante demandée n'était pas connue au lancement de cette instance, un
second profil (« emplacement ») est utilisé.
"""

import logging
import os
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

# Longueur maximale d'une ligne de commande Windows : 32 767 caractères. On
# garde une marge pour le chemin du navigateur, le profil et l'URL.
MAX_SPKI_ARG_CHARS = 30000
MAX_SLOTS = 4

_BROWSERS = (
    ("chrome", "chrome.exe", (r"Google\Chrome\Application\chrome.exe",)),
    ("edge", "msedge.exe", (r"Microsoft\Edge\Application\msedge.exe",)),
)


def _app_path_from_registry(exe_name):
    try:
        import winreg
    except ImportError:
        return None
    key_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\%s" % exe_name
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, key_path) as key:
                value, _type = winreg.QueryValueEx(key, "")
                if value and os.path.isfile(value):
                    return value
        except OSError:
            continue
    return None


def find_browser(preference=("chrome", "edge")):
    """Chemin de Chrome (prioritaire) ou d'Edge, sinon None -> (kind, path)."""
    if os.name != "nt":
        return None
    roots = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    by_kind = {kind: (exe, rels) for kind, exe, rels in _BROWSERS}
    for kind in preference:
        if kind not in by_kind:
            continue
        exe, rels = by_kind[kind]
        found = _app_path_from_registry(exe)
        if not found:
            for root in roots:
                if not root:
                    continue
                for rel in rels:
                    candidate = os.path.join(root, rel)
                    if os.path.isfile(candidate):
                        found = candidate
                        break
                if found:
                    break
        if found:
            return kind, found
    return None


def default_profile_base():
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "PrinterMonitor" / "NavigateurImprimantes"


def profile_in_use(profile_dir):
    """True si une instance du navigateur utilise ce profil (Chromium garde
    le fichier « lockfile » ouvert en exclusif tant qu'il tourne)."""
    lock = Path(profile_dir) / "lockfile"
    if not lock.exists():
        return False
    try:
        fd = os.open(str(lock), os.O_RDWR)
    except OSError:
        return True
    os.close(fd)
    return False


def build_spki_arg(spkis, max_chars=MAX_SPKI_ARG_CHARS):
    """Liste ordonnée d'empreintes (la plus importante d'abord), sans doublon,
    tronquée pour respecter la longueur maximale de la ligne de commande.
    Retourne (valeur de l'option, ensemble retenu)."""
    kept, total = [], 0
    for spki in spkis:
        spki = (spki or "").strip()
        if not spki or spki in kept:
            continue
        if total + len(spki) + 1 > max_chars:
            break
        kept.append(spki)
        total += len(spki) + 1
    return ",".join(kept), set(kept)


class PrinterBrowser:
    """Lance / réutilise le navigateur dédié aux imprimantes."""

    def __init__(self, profile_base=None, browser=None, popen=None, preference="auto"):
        self.profile_base = Path(profile_base) if profile_base else default_profile_base()
        pref = str(preference or "auto").lower()
        if pref in ("systeme", "système", "system", "aucun", "none"):
            browser = False          # navigateur par défaut du système
        self._preference = ("edge", "chrome") if pref == "edge" else ("chrome", "edge")
        if pref == "chrome":
            self._preference = ("chrome",)
        self._browser = browser          # (kind, path) ; None = recherche
        self._popen = popen or subprocess.Popen
        # emplacement -> ensemble des empreintes passées au lancement (pour les
        # instances lancées par CETTE session de Printer Monitor).
        self._launched = {}

    @property
    def browser(self):
        if self._browser is None:
            self._browser = find_browser(self._preference) or False
        return self._browser or None

    def available(self):
        return self.browser is not None

    def _slot_dir(self, slot):
        return self.profile_base if slot == 0 else self.profile_base.with_name(
            "%s-%d" % (self.profile_base.name, slot + 1))

    KEYS_FILE = "printer_monitor_cles.txt"

    def _known_keys(self, slot):
        """Clés passées au lancement de l'instance de cet emplacement : en
        mémoire, sinon relues dans le profil (Printer Monitor a pu être
        relancé alors que la fenêtre dédiée est restée ouverte)."""
        if slot in self._launched:
            return self._launched[slot]
        try:
            text = (self._slot_dir(slot) / self.KEYS_FILE).read_text(encoding="ascii")
            return {k for k in text.split() if k}
        except OSError:
            return set()

    def _choose_slot(self, needed):
        """Emplacement de profil à utiliser pour ouvrir une page dont la clé
        ``needed`` doit être acceptée. Retourne (slot, déjà_lancé).

        Priorité à une fenêtre dédiée DÉJÀ ouverte qui connaît la clé : la
        page s'y ouvre dans un nouvel onglet (une seule fenêtre)."""
        # 1. Une instance ouverte qui connaît la clé -> nouvel onglet.
        for slot in range(MAX_SLOTS):
            if profile_in_use(self._slot_dir(slot)) and needed in self._known_keys(slot):
                return slot, True
        # 2. Un emplacement libre (aucune instance ouverte) : nouveau lancement.
        for slot in range(MAX_SLOTS):
            if not profile_in_use(self._slot_dir(slot)):
                return slot, False
        # 3. Tous occupés : le premier (le lien s'ouvrira dans un onglet, la
        #    clé ne sera prise en compte qu'à la réouverture de ce navigateur).
        return 0, True

    def open(self, url, needed_spki, other_spkis=()):
        """Ouvre ``url`` en acceptant la clé ``needed_spki`` (et, au mieux,
        toutes les ``other_spkis`` du parc pour les pages suivantes).
        Retourne True si le navigateur dédié a été lancé."""
        browser = self.browser
        if browser is None:
            return False
        _kind, exe = browser
        slot, running = self._choose_slot(needed_spki)
        profile = self._slot_dir(slot)
        try:
            profile.mkdir(parents=True, exist_ok=True)
        except OSError:
            logger.exception("Profil du navigateur dédié impossible : %s", profile)
            return False
        arg, kept = build_spki_arg([needed_spki] + list(other_spkis))
        cmd = [exe, "--user-data-dir=%s" % profile,
               "--ignore-certificate-errors-spki-list=%s" % arg,
               "--no-first-run", "--no-default-browser-check", url]
        try:
            self._popen(cmd, close_fds=True)
        except Exception:
            logger.exception("Lancement du navigateur dédié impossible")
            return False
        if not running:
            self._launched[slot] = kept
            try:
                (profile / self.KEYS_FILE).write_text("\n".join(sorted(kept)), encoding="ascii")
            except OSError:
                logger.debug("Clés du profil dédié non mémorisées", exc_info=True)
        return True
