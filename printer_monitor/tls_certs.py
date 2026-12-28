"""Gestion automatique des certificats HTTPS des imprimantes.

Cette fonctionnalite permet a Printer Monitor de recuperer, analyser et
installer automatiquement les certificats HTTPS presentes par les imprimantes
dans le magasin de confiance Windows (CurrentUser), afin que leurs interfaces
Web puissent etre ouvertes depuis les navigateurs (Chrome, Edge, Firefox avec
Certificates.ImportEnterpriseRoots, etc.) sans avertissement de securite.

Principes :
- Aucun contournement des validations TLS.
- Installation dans le magasin Windows (CurrentUser\ROOT ou CA), jamais dans
  une base de donnees specifique a un navigateur.
- Politique de confiance configurable : autorite reconnue / TOFU / manuel.
- Le certificat doit etre verifiable (empreinte, sujet, SAN, validite, chaine)
  avant toute installation.
- Les certificats installes par l'appli sont suivis ; les certificats tiers ne
  sont jamais touches.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import ssl
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

try:
    from cryptography import x509 as _x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa, ec, dsa
    from cryptography.hazmat.primitives.asymmetric import ed25519, ed448
    from cryptography.x509.oid import NameOID, ExtensionOID
    _CRYPTOGRAPHY_AVAILABLE = True
except Exception:
    _x509 = None
    _CRYPTOGRAPHY_AVAILABLE = False

logger = logging.getLogger(__name__)

STORE_FILE_NAME = "printer_monitor_certs.json"
DEFAULT_TLS_TIMEOUT = 3.0
DEFAULT_TLS_PORTS = (443, 8443)

WIN_STORE_ROOT = "ROOT"
WIN_STORE_CA = "CA"
WIN_STORE_MY = "MY"

WIN_LOCATION_CURRENT_USER = "CurrentUser"
WIN_LOCATION_LOCAL_MACHINE = "LocalMachine"

ORIGIN_APP = "printer-monitor"
ORIGIN_OBSERVED = "observed"

ACTION_INSTALL = "install"
ACTION_TRACK = "track"
ACTION_KEEP = "keep"
ACTION_NEEDS_APPROVAL = "needs_approval"
ACTION_REJECT = "reject"
ACTION_UPDATE = "update"
ACTION_OFFLINE = "offline"
ACTION_SKIP = "skip"
ACTION_ERROR = "error"


@dataclass
class CertInfo:
    fingerprint_sha256: str = ""
    subject_cn: str = ""
    subject: str = ""
    issuer_cn: str = ""
    issuer: str = ""
    san_dns: list = field(default_factory=list)
    san_ip: list = field(default_factory=list)
    not_before: str = ""
    not_after: str = ""
    is_expired: bool = False
    is_not_yet_valid: bool = False
    is_self_signed: bool = False
    identity_ok: bool = False
    serial: str = ""
    public_key_algorithm: str = ""
    key_size: int = 0
    signature_algorithm: str = ""
    extended_key_usage: list = field(default_factory=list)
    basic_constraints_ca: bool = False
    chain_verified: bool = False
    der_b64_len: int = 0
    pem_hash: str = ""
    # Empreinte SHA-256 (base64) de la clé publique : format attendu par
    # l'option Chromium --ignore-certificate-errors-spki-list.
    spki_sha256_b64: str = ""


@dataclass
class TrustDecision:
    action: str = ACTION_TRACK
    trusted: bool = False
    reason: str = ""
    detail: str = ""
    store: str = WIN_STORE_ROOT


@dataclass
class TrustPolicy:
    mode: str = "recognized_authority"
    tofu_enabled: bool = False
    auto_install_renewals: bool = False
    conserve_orphan_days: int = 30
    store_preference: str = WIN_STORE_ROOT
    require_ip_in_san: bool = True

# --- Helpers ---

def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime]) -> str:
    if dt is None:
        return ""
    return dt.astimezone(timezone.utc).isoformat()


def _parse_asn1_time(value) -> Optional[datetime]:
    """Convertit une heure ASN.1 (cryptography) en datetime UTC."""
    try:
        return value
    except Exception:
        return None


def _get_cn(name) -> str:
    """Extrait le CN d'un Name cryptography."""
    try:
        for attr in name.get_attributes_for_oid(NameOID.COMMON_NAME):
            return attr.value
    except Exception:
        pass
    return ""


def _get_subject_name(name) -> str:
    try:
        return name.rfc4514_string()
    except Exception:
        return str(name)


def _get_san(cert) -> tuple:
    """Retourne (liste DNS, liste IP) depuis l'extension SAN."""
    dns: list = []
    ips: list = []
    try:
        ext = cert.extensions.get_extension_for_class(_x509.SubjectAlternativeName)
        for name in ext.value:
            if isinstance(name, _x509.DNSName):
                dns.append(name.value)
            elif isinstance(name, _x509.IPAddress):
                ips.append(str(name.value))
    except Exception:
        pass
    return dns, ips


def _get_eku(cert) -> list:
    """Liste des noms d'OID d'usage etendu (Extended Key Usage)."""
    out: list = []
    try:
        ext = cert.extensions.get_extension_for_class(_x509.ExtendedKeyUsage)
        for eku in ext.value:
            try:
                out.append(str(eku._oid))
            except Exception:
                out.append(str(eku))
    except Exception:
        pass
    return out


def _get_basic_constraints_ca(cert) -> bool:
    try:
        ext = cert.extensions.get_extension_for_class(_x509.BasicConstraints)
        return bool(ext.value.ca)
    except Exception:
        return False


def _public_key_info(pubkey) -> tuple:
    """Retourne (algorithme, taille de cle) pour une cle publique."""
    algo = ""
    size = 0
    try:
        if isinstance(pubkey, rsa.RSAPublicKey):
            algo = "RSA"
            size = pubkey.key_size
        elif isinstance(pubkey, ec.EllipticCurvePublicKey):
            algo = "EC"
            size = pubkey.key_size
        elif isinstance(pubkey, dsa.DSAPublicKey):
            algo = "DSA"
            size = pubkey.key_size
        elif isinstance(pubkey, ed25519.Ed25519PublicKey):
            algo = "Ed25519"
            size = 256
        elif isinstance(pubkey, ed448.Ed448PublicKey):
            algo = "Ed448"
            size = 448
        else:
            algo = pubkey.__class__.__name__
    except Exception:
        pass
    return algo, size


def _signature_algo(cert) -> str:
    try:
        return cert.signature_hash_algorithm.name if cert.signature_hash_algorithm else ""
    except Exception:
        return ""


def _fingerprint_sha256(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest().upper()


def _fingerprint_pretty(fp: str) -> str:
    return ":".join(fp[i:i + 2] for i in range(0, len(fp), 2))


def _match_host_identity(host: str, info: CertInfo) -> bool:
    """Verifie si l'hote (IP ou nom) correspond a l'identite du certificat."""
    if not host:
        return False
    h = host.strip().lower()
    # IP exacte dans SAN IP
    if h in [ip.lower() for ip in info.san_ip]:
        return True
    # DNS exact dans CN ou SAN DNS
    if h == (info.subject_cn or "").strip().lower():
        return True
    if h in [d.lower() for d in info.san_dns]:
        return True
    return False


# --- Recuperation reseau (TLS, sans validation) ---

def fetch_server_certificate_der(host, port=443, timeout=DEFAULT_TLS_TIMEOUT,
                                 sni_name=None) -> Optional[bytes]:
    """Recupere le DER du certificat feuille presente par host:port.

    Handshake TLS SANS validation (contexte jetable local) : on OBSERVE le
    certificat, on ne l'approuve pas. Retourne None si injoignable.
    """
    host = (host or "").strip()
    if not host:
        return None
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            with ctx.wrap_socket(sock, server_hostname=sni_name or host) as tls:
                der = tls.getpeercert(binary_form=True)
                return bytes(der) if der else None
    except Exception as exc:
        logger.debug("TLS fetch %s:%s impossible : %s", host, port, exc)
        return None


def probe_https(host, ports=DEFAULT_TLS_PORTS, timeout=DEFAULT_TLS_TIMEOUT):
    for port in ports or (443,):
        if fetch_server_certificate_der(host, port, timeout) is not None:
            return port
    return None


# --- Analyse X.509 avec cryptography ---

def build_cert_info(host: str, der: bytes) -> CertInfo:
    """Analyse un certificat DER et retourne un CertInfo riche."""
    fp = _fingerprint_sha256(der)
    pretty = _fingerprint_pretty(fp)
    pem_hash = fp

    cert = _x509.load_der_x509_certificate(der)

    subject = cert.subject
    issuer = cert.issuer
    subject_cn = _get_cn(subject)
    issuer_cn = _get_cn(issuer)
    subject_name = _get_subject_name(subject)
    issuer_name = _get_subject_name(issuer)

    san_dns, san_ip = _get_san(cert)
    eku = _get_eku(cert)
    basic_ca = _get_basic_constraints_ca(cert)
    pub_algo, key_size = _public_key_info(cert.public_key())
    sig_algo = _signature_algo(cert)
    serial = format(cert.serial_number, "X")

    not_before = cert.not_valid_before_utc
    not_after = cert.not_valid_after_utc
    now = _now_utc()
    is_expired = not_after is not None and now > not_after
    is_not_yet_valid = not_before is not None and now < not_before

    # Auto-signe : sujet == émetteur
    is_self_signed = bool(subject_cn and subject_cn == issuer_cn and
                          subject_name == issuer_name)

    # Correspondance hote / identite
    identity_ok = _match_host_identity(host, CertInfo(
        subject_cn=subject_cn, san_dns=san_dns, san_ip=san_ip))

    return CertInfo(
        fingerprint_sha256=pretty,
        subject_cn=subject_cn,
        subject=subject_name,
        issuer_cn=issuer_cn,
        issuer=issuer_name,
        san_dns=san_dns,
        san_ip=san_ip,
        not_before=_iso(not_before),
        not_after=_iso(not_after),
        is_expired=is_expired,
        is_not_yet_valid=is_not_yet_valid,
        is_self_signed=is_self_signed,
        identity_ok=identity_ok,
        serial=serial,
        public_key_algorithm=pub_algo,
        key_size=key_size,
        signature_algorithm=sig_algo,
        extended_key_usage=eku,
        basic_constraints_ca=basic_ca,
        chain_verified=False,
        der_b64_len=len(der),
        pem_hash=pem_hash,
        spki_sha256_b64=_spki_sha256_b64(cert),
    )


def _spki_sha256_b64(cert) -> str:
    """Empreinte SHA-256 base64 de la SubjectPublicKeyInfo (RFC 7469)."""
    try:
        import base64 as _b64
        spki = cert.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        return _b64.b64encode(hashlib.sha256(spki).digest()).decode("ascii")
    except Exception:
        return ""


def der_to_pem(der: bytes) -> str:
    import base64 as _b64
    b64 = _b64.b64encode(bytes(der)).decode("ascii")
    lines = "\n".join(b64[i:i + 64] for i in range(0, len(b64), 64))
    return "-----BEGIN CERTIFICATE-----\n" + lines + "\n-----END CERTIFICATE-----\n"


def pem_to_der(pem_text: str) -> bytes:
    import base64 as _b64
    body = pem_text.split("-----BEGIN CERTIFICATE-----")[1].split("-----END CERTIFICATE-----")[0]
    return _b64.b64decode("".join(body.split()))

# --- Magasin de certificats Windows ---

def _silent_subprocess_kwargs():
    """Kwargs pour un subprocess totalement invisible sous Windows."""
    if os.name == "nt":
        try:
            return {"creationflags": subprocess.CREATE_NO_WINDOW}
        except Exception:
            pass
    return {}


def windows_trust_probe(fingerprint_sha256: str, timeout: int = 15) -> dict:
    """Verifie (lecture seule) si l'empreinte est dans ROOT/CA/MY.

    Lecture directe des magasins Windows via ``ssl.enum_certificates``
    (en mémoire, quelques millisecondes) ; ``certutil`` (trois processus par
    imprimante, plusieurs secondes) ne sert plus que de repli.
    """
    found = {"ROOT": False, "CA": False, "MY": False}
    if os.name != "nt":
        return found
    fp = (fingerprint_sha256 or "").replace(":", "").replace(" ", "").upper()
    if not fp:
        return found
    enum = getattr(ssl, "enum_certificates", None)
    if enum is not None:
        try:
            for store in ("ROOT", "CA", "MY"):
                for der, encoding, _trust in enum(store):
                    if encoding == "x509_asn" and hashlib.sha256(der).hexdigest().upper() == fp:
                        found[store] = True
                        break
            return found
        except Exception as exc:
            logger.debug("enum_certificates : %s", exc)
    for store in ("ROOT", "CA", "MY"):
        try:
            proc = subprocess.run(["certutil", "-store", store],
                                  capture_output=True, text=True, timeout=timeout,
                                  **_silent_subprocess_kwargs())
            out = ((proc.stdout or "") + (proc.stderr or "")).upper()
            if fp in out.replace(" ", "").replace(":", ""):
                found[store] = True
        except Exception as exc:
            logger.debug("certutil -store %s : %s", store, exc)
    return found


def is_chain_trusted_by_windows(host, port=443, timeout=DEFAULT_TLS_TIMEOUT):
    """Handshake avec verification activee contre les CA Windows (lecture seule).

    Pour les IP, check_hostname est desactive (EWS adressees par IP) mais la
    chaine reste verifiee contre les CA du magasin Windows.
    """
    import ipaddress as _ip
    try:
        _ip.ip_address((host or "").strip())
        is_ip = True
    except Exception:
        is_ip = False
    try:
        ctx = ssl.create_default_context()
        if is_ip:
            ctx.check_hostname = False
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            with ctx.wrap_socket(sock, server_hostname=host):
                return True, "chaine approuvee par le magasin Windows"
    except ssl.SSLCertVerificationError as exc:
        return False, "chaine non approuvee : %s" % (getattr(exc, "verify_message", None) or exc)
    except Exception as exc:
        return False, "verification impossible : %s" % exc


def _ps_add_cert(pem_path: str, store: str, location: str, timeout: int = 30):
    """Ajoute un certificat PEM dans le magasin Windows via PowerShell/.NET.

    Retourne (ok, message).
    """
    ps_script = (
        '$storeName = "%s"; $location = "%s"; $pemPath = "%s"; '
        '$store = New-Object System.Security.Cryptography.X509Certificates.X509Store('
        '$storeName, [System.Security.Cryptography.X509Certificates.StoreLocation]::$location); '
        '$store.Open([System.Security.Cryptography.X509Certificates.OpenFlags]::ReadWrite); '
        '$cert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($pemPath); '
        '$store.Add($cert); $store.Close(); '
        'Write-Output "ADDED"' % (store, location, pem_path.replace("'", "''"))
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
             "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True, text=True, timeout=timeout,
            **_silent_subprocess_kwargs())
        ok = proc.returncode == 0 and "ADDED" in (proc.stdout or "")
        msg = ((proc.stdout or proc.stderr or "").strip()[:500])
        return ok, msg or ("installe dans %s\\%s" % (location, store))
    except Exception as exc:
        return False, str(exc)[:300]


def _ps_remove_cert(fingerprint_sha256: str, store: str, location: str,
                    timeout: int = 30):
    """Retire un certificat par empreinte depuis le magasin Windows via PowerShell."""
    fp = fingerprint_sha256.replace(":", "").replace(" ", "").upper()
    ps_script = (
        '$storeName = "%s"; $location = "%s"; $thumbprint = "%s"; '
        '$store = New-Object System.Security.Cryptography.X509Certificates.X509Store('
        '$storeName, [System.Security.Cryptography.X509Certificates.StoreLocation]::$location); '
        '$store.Open([System.Security.Cryptography.X509Certificates.OpenFlags]::ReadWrite); '
        '$certs = $store.Certificates | Where-Object { $_.Thumbprint -eq $thumbprint }; '
        'foreach ($c in $certs) { $store.Remove($c) }; '
        '$store.Close(); Write-Output "REMOVED"' % (store, location, fp)
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
             "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True, text=True, timeout=timeout,
            **_silent_subprocess_kwargs())
        ok = proc.returncode == 0 and "REMOVED" in (proc.stdout or "")
        msg = ((proc.stdout or proc.stderr or "").strip()[:500])
        return ok, msg or ("retire de %s\\%s" % (location, store))
    except Exception as exc:
        return False, str(exc)[:300]


# Une seule installation à la fois : l'ajout dans CurrentUser\ROOT affiche une
# confirmation de sécurité Windows ; deux sondes parallèles ouvriraient deux
# fenêtres de confirmation simultanées.
_INSTALL_LOCK = threading.Lock()
# Temps laissé à l'utilisateur pour répondre à la confirmation Windows.
INSTALL_TIMEOUT_SECONDS = 180


def install_cert_to_windows_store(pem_text: str, store: str = WIN_STORE_ROOT,
                                  location: str = WIN_LOCATION_CURRENT_USER,
                                  timeout: int = INSTALL_TIMEOUT_SECONDS):
    """Installe un PEM dans le magasin de confiance Windows.

    Utilise PowerShell/.NET X509Store (CurrentUser par defaut, sans droits
    admin necessaires pour CurrentUser). Ecrit le PEM dans un fichier temporaire.

    NB : pour CurrentUser\\ROOT, Windows demande TOUJOURS une confirmation
    (« Avertissement de sécurité : vous êtes sur le point d'installer un
    certificat… ») — mesure de sécurité du système, impossible à contourner
    sans droits administrateur. Les installations sont donc sérialisées et le
    délai d'attente laisse le temps de répondre.
    """
    if os.name != "nt":
        return False, "installation reservee a Windows"
    if "-----BEGIN CERTIFICATE-----" not in (pem_text or ""):
        return False, "PEM invalide"
    tmp = None
    try:
        import tempfile as _tf
        fd, tmp = _tf.mkstemp(suffix=".pem")
        with os.fdopen(fd, "w") as f:
            f.write(pem_text)
        with _INSTALL_LOCK:
            ok, msg = _ps_add_cert(tmp, store, location, timeout)
        return ok, msg
    except Exception as exc:
        return False, str(exc)[:300]
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass


def remove_cert_from_windows_store(fingerprint_sha256: str, store: str = WIN_STORE_ROOT,
                                   location: str = WIN_LOCATION_CURRENT_USER,
                                   timeout: int = 30):
    """Retire un certificat par empreinte. Reserve au nettoyage des GERES."""
    if os.name != "nt":
        return False, "retrait reserve a Windows"
    fp = (fingerprint_sha256 or "").replace(":", "").strip()
    if not fp:
        return False, "empreinte vide"
    return _ps_remove_cert(fp, store, location, timeout)

# --- Opérations groupées sur le magasin Windows de l'utilisateur ---

def _ps_quote(text: str) -> str:
    """Chaîne PowerShell entre apostrophes (apostrophes doublées)."""
    return "'" + str(text).replace("'", "''") + "'"


def _sha1_of_pem(pem_text: str) -> str:
    return hashlib.sha1(pem_to_der(pem_text)).hexdigest().upper()


def _sha256_pretty_of_pem(pem_text: str) -> str:
    return _fingerprint_pretty(_fingerprint_sha256(pem_to_der(pem_text)))


def run_cert_store_batch(add_pems, remove_pems, store: str = WIN_STORE_ROOT,
                         location: str = WIN_LOCATION_CURRENT_USER,
                         timeout: Optional[int] = None) -> dict:
    """Ajoute / retire PLUSIEURS certificats en un seul passage PowerShell,
    dans le magasin de l'utilisateur (aucun droit administrateur). Windows
    affiche sa confirmation de sécurité pour chaque certificat ajouté dans
    ROOT : réservé à l'approbation MANUELLE (bouton de la fenêtre
    Certificats) ; l'ouverture des interfaces passe par le navigateur dédié
    (printer_browser.py), sans aucune confirmation.

    Retourne ``{"ok", "added", "removed", "errors", "cancelled", "message"}``
    où ``added`` / ``removed`` sont des ensembles d'empreintes SHA-256
    (format « AA:BB:… »).
    """
    result = {"ok": False, "added": set(), "removed": set(), "errors": [],
              "cancelled": False, "message": ""}
    add_pems = [p for p in (add_pems or []) if "-----BEGIN CERTIFICATE-----" in (p or "")]
    remove_pems = [p for p in (remove_pems or []) if "-----BEGIN CERTIFICATE-----" in (p or "")]
    if not add_pems and not remove_pems:
        result["ok"] = True
        return result
    if os.name != "nt":
        result["message"] = "magasin Windows indisponible"
        return result
    if timeout is None:
        # Le temps de répondre aux confirmations Windows (une par certificat).
        timeout = 120 + 60 * (len(add_pems) + len(remove_pems))
    import shutil as _shutil
    import tempfile as _tf
    work = _tf.mkdtemp(prefix="pm_certs_")
    try:
        sha1_to_sha256 = {}
        for i, pem in enumerate(add_pems):
            Path(work, "add_%03d.pem" % i).write_text(pem, encoding="ascii")
            sha1_to_sha256[_sha1_of_pem(pem)] = _sha256_pretty_of_pem(pem)
        for i, pem in enumerate(remove_pems):
            Path(work, "del_%03d.pem" % i).write_text(pem, encoding="ascii")
            sha1_to_sha256[_sha1_of_pem(pem)] = _sha256_pretty_of_pem(pem)
        res_path = Path(work, "result.txt")
        x509ns = "System.Security.Cryptography.X509Certificates"
        script = "\r\n".join([
            "$ErrorActionPreference = 'Continue'",
            "$dir = %s" % _ps_quote(work),
            "$res = %s" % _ps_quote(str(res_path)),
            "try {",
            "  $store = New-Object %s.X509Store(%s, [%s.StoreLocation]::%s)"
            % (x509ns, _ps_quote(store), x509ns, location),
            "  $store.Open([%s.OpenFlags]::ReadWrite)" % x509ns,
            "} catch { ('OPENFAIL ' + $_.Exception.Message) | Set-Content -LiteralPath $res -Encoding UTF8; exit 2 }",
            "$out = New-Object System.Collections.Generic.List[string]",
            "foreach ($f in Get-ChildItem -LiteralPath $dir -Filter 'add_*.pem') {",
            "  try { $c = New-Object %s.X509Certificate2($f.FullName); $store.Add($c);"
            " $out.Add('ADDED ' + $c.Thumbprint) }" % x509ns,
            "  catch { $out.Add('ERROR ' + $f.Name + ' ' + $_.Exception.Message) } }",
            "foreach ($f in Get-ChildItem -LiteralPath $dir -Filter 'del_*.pem') {",
            "  try { $c = New-Object %s.X509Certificate2($f.FullName);" % x509ns,
            "    $found = $store.Certificates.Find([%s.X509FindType]::FindByThumbprint, $c.Thumbprint, $false);" % x509ns,
            "    foreach ($x in $found) { $store.Remove($x) }; $out.Add('REMOVED ' + $c.Thumbprint) }",
            "  catch { $out.Add('ERROR ' + $f.Name + ' ' + $_.Exception.Message) } }",
            "$store.Close()",
            "$out | Set-Content -LiteralPath $res -Encoding UTF8",
        ])
        script_path = Path(work, "certs.ps1")
        script_path.write_text(script, encoding="utf-8-sig")
        run_path = script_path
        try:
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                 "-ExecutionPolicy", "Bypass", "-File", str(run_path)],
                capture_output=True, text=True, timeout=timeout,
                **_silent_subprocess_kwargs())
        except Exception as exc:
            result["message"] = str(exc)[:300]
            return result
        try:
            lines = res_path.read_text(encoding="utf-8-sig").splitlines()
        except Exception:
            lines = []
        for line in lines:
            line = line.strip()
            if line.startswith("ADDED "):
                fp = sha1_to_sha256.get(line[6:].strip().upper())
                if fp:
                    result["added"].add(fp)
            elif line.startswith("REMOVED "):
                fp = sha1_to_sha256.get(line[8:].strip().upper())
                if fp:
                    result["removed"].add(fp)
            elif line:
                result["errors"].append(line[:300])
        result["ok"] = (len(result["added"]) == len(add_pems)
                        and len(result["removed"]) == len(remove_pems))
        if not result["message"]:
            result["message"] = "; ".join(result["errors"])[:300] or (
                "ok" if result["ok"] else "aucune réponse du magasin Windows")
        return result
    finally:
        _shutil.rmtree(work, ignore_errors=True)


# --- Registre centralise persistant (observes / geres) ---

def default_store_path() -> Path:
    return Path.cwd() / STORE_FILE_NAME


class CertStore:
    """Registre JSON thread-safe : observes par imprimante, geres par l'appli.

    Structure :
      {
        "printers": { ip: {"fingerprint": ..., "first_seen": ..., "last_seen": ...} },
        "managed":  { fp: {"origin": "printer-monitor", "reason": ..., "pem": ...,
                           "store": ..., "installed_at": ..., "printers": [...],
                           "identity": {"serial": ..., "mac": ..., "name": ...}} },
        "observations": { fp: {...infos CertInfo..., "seen_count": ..., ...} }
      }
    """

    def __init__(self, path=None):
        self.path = Path(path) if path else default_store_path()
        self._lock = threading.Lock()
        self._data = {"printers": {}, "managed": {}, "observations": {}}
        self._load()

    def _load(self):
        try:
            if self.path.exists():
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
                for k in ("printers", "managed", "observations"):
                    self._data.setdefault(k, {})
        except Exception as exc:
            logger.debug("lecture registre certs impossible : %s", exc)

    def _save(self):
        try:
            self.path.write_text(json.dumps(self._data, indent=2,
                                            ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            logger.debug("sauvegarde registre certs impossible : %s", exc)

    def record_observation(self, ip: str, info: CertInfo):
        now = _iso(_now_utc())
        with self._lock:
            obs = self._data["observations"].setdefault(
                info.fingerprint_sha256,
                {**asdict(info), "seen_count": 0, "first_seen": now, "last_seen": now})
            obs["seen_count"] = int(obs.get("seen_count", 0)) + 1
            obs["last_seen"] = now
            for k, v in asdict(info).items():
                obs[k] = v
            prev = self._data["printers"].get(ip, {})
            entry = {"fingerprint": info.fingerprint_sha256, "last_seen": now,
                     "first_seen": prev.get("first_seen", now),
                     "history": prev.get("history", [])}
            # Le nom préféré et l'état « approuvé par Windows » ne valent que
            # pour le MÊME certificat.
            if prev.get("fingerprint") == info.fingerprint_sha256:
                for _k in ("preferred_host", "windows_trusted"):
                    if _k in prev:
                        entry[_k] = prev[_k]
            if prev.get("fingerprint") and prev["fingerprint"] != info.fingerprint_sha256:
                entry["history"].append({"fingerprint": prev["fingerprint"], "until": now})
                entry["history"] = entry["history"][-10:]
            self._data["printers"][ip] = entry
            self._save()

    def previous_fingerprint(self, ip: str):
        return (self._data.get("printers", {}).get(ip, {}) or {}).get("fingerprint")

    def managed_info(self, fingerprint: str):
        return (self._data.get("managed", {}).get(fingerprint) or {})

    def is_managed(self, fingerprint: str) -> bool:
        m = self.managed_info(fingerprint)
        return bool(m and m.get("origin") == ORIGIN_APP)

    def mark_managed(self, info, pem_text, reason, printer_ip,
                     store=WIN_STORE_ROOT, location=WIN_LOCATION_CURRENT_USER,
                     identity=None):
        now = _iso(_now_utc())
        with self._lock:
            m = self._data["managed"].setdefault(info.fingerprint_sha256, {
                "origin": ORIGIN_APP, "reason": reason, "pem": pem_text,
                "store": store, "location": location,
                "installed_at": now, "printers": [], "identity": identity or {}})
            m["reason"] = reason
            if pem_text and "-----BEGIN CERTIFICATE-----" in pem_text:
                m["pem"] = pem_text
            m["store"] = store
            m["location"] = location
            if printer_ip not in m.get("printers", []):
                m.setdefault("printers", []).append(printer_ip)
            m["last_confirmed"] = now
            if identity:
                m["identity"] = identity
            self._save()

    def unmark_managed_printer(self, fingerprint: str, ip: str):
        with self._lock:
            m = self._data["managed"].get(fingerprint)
            if not m:
                return None
            m["printers"] = [p for p in m.get("printers", []) if p != ip]
            self._save()
            return m

    def drop_managed(self, fingerprint: str):
        with self._lock:
            self._data["managed"].pop(fingerprint, None)
            self._save()

    def printers_using(self, fingerprint: str) -> list:
        out = []
        for ip, entry in (self._data.get("printers", {}) or {}).items():
            if (entry or {}).get("fingerprint") == fingerprint:
                out.append(ip)
        return out

    def forget_printer(self, ip: str):
        with self._lock:
            self._data["printers"].pop(ip, None)
            self._save()

    def set_preferred_host(self, ip: str, host: Optional[str]):
        """Nom d'hôte à utiliser dans le navigateur pour cette imprimante
        (certificat émis pour un nom, pas pour l'IP). None = l'IP."""
        with self._lock:
            entry = self._data["printers"].get(ip)
            if entry is None:
                return
            if host:
                entry["preferred_host"] = host
            else:
                entry.pop("preferred_host", None)
            self._save()

    def preferred_host(self, ip: str) -> Optional[str]:
        """Nom à ouvrir dans le navigateur, si le certificat (approuvé) de
        l'imprimante est émis pour ce nom ; sinon None."""
        entry = (self._data.get("printers", {}) or {}).get(ip) or {}
        host = entry.get("preferred_host")
        if not host:
            return None
        fp = entry.get("fingerprint")
        if fp and (self.is_managed(fp) or entry.get("windows_trusted")):
            return host
        return None

    def set_port(self, ip: str, port):
        """Port HTTPS sur lequel le certificat a été relevé (443, 8443…)."""
        with self._lock:
            entry = self._data["printers"].get(ip)
            if entry is None or not port:
                return
            entry["port"] = int(port)
            self._save()

    def spki_for(self, ip: str) -> Optional[str]:
        """Empreinte de clé du certificat ACTUEL de l'imprimante (ou None)."""
        entry = (self._data.get("printers", {}) or {}).get(ip) or {}
        obs = (self._data.get("observations", {}) or {}).get(entry.get("fingerprint", "")) or {}
        return obs.get("spki_sha256_b64") or None

    def all_spkis(self) -> list:
        """Empreintes de clé des certificats actuels de toutes les imprimantes
        (les plus récemment vues d'abord)."""
        printers = (self._data.get("printers", {}) or {})
        ordered = sorted(printers.items(), key=lambda kv: (kv[1] or {}).get("last_seen", ""),
                         reverse=True)
        out = []
        for ip, _entry in ordered:
            spki = self.spki_for(ip)
            if spki and spki not in out:
                out.append(spki)
        return out

    def set_windows_trusted(self, ip: str, trusted: bool):
        with self._lock:
            entry = self._data["printers"].get(ip)
            if entry is None:
                return
            entry["windows_trusted"] = bool(trusted)
            self._save()

    def managed_fingerprints(self) -> set:
        return set(fp for fp, m in (self._data.get("managed", {}) or {}).items()
                   if m.get("origin") == ORIGIN_APP)

# --- Politique de confiance ---

def decide_for_certificate(ip, info: CertInfo, store: CertStore,
                           windows_trusted: bool, previous_fp: Optional[str],
                           policy: TrustPolicy) -> TrustDecision:
    """Decide de l'action a mener pour un certificat observe.

    Aucune approbation aveugle : tout certificat non connu, expire ou dont
    l'identite ne correspond pas est rejete ou marque needs_approval.
    """
    fp = info.fingerprint_sha256

    # 1. Certificat expire ou pas encore valide -> jamais installe
    if info.is_expired or info.is_not_yet_valid:
        return TrustDecision(ACTION_KEEP, False,
            "certificat expire ou hors periode de validite",
            "sujet=%r fin=%r" % (info.subject_cn, info.not_after),
            store=policy.store_preference)

    # 2. Identite incompatible (IP/nom non dans CN ou SAN) -> jamais installe
    if not info.identity_ok:
        return TrustDecision(ACTION_KEEP, False,
            "identite incompatible avec l'adresse utilisee",
            "CN=%r SAN_DNS=%s SAN_IP=%s ip=%s"
            % (info.subject_cn, info.san_dns, info.san_ip, ip),
            store=policy.store_preference)

    # 3. Chaine deja approuvee par Windows (autorite reconnue)
    if windows_trusted:
        if previous_fp and previous_fp != fp:
            return TrustDecision(ACTION_TRACK, True,
                "renouvellement par autorite approuvee",
                "%s... -> %s... (issuer=%r)"
                % (previous_fp[:19], fp[:19], info.issuer_cn),
                store=policy.store_preference)
        return TrustDecision(ACTION_TRACK, True,
            "certificat deja fiable et valide (autorite approuvee)",
            "issuer=%r" % info.issuer_cn,
            store=policy.store_preference)

    # 4. Deja geré par l'application -> suivi uniquement (pas de reinstal)
    if store and store.is_managed(fp):
        return TrustDecision(ACTION_TRACK, True,
            "certificat gere par l'application",
            str((store.managed_info(fp) or {}).get("reason", ""))[:200],
            store=policy.store_preference)

    tofu = (policy.tofu_enabled and policy.mode != "manual" and store is not None)

    # 5. Renouvellement : l'imprimante présentait un certificat installé par
    #    l'application et en présente un nouveau, valide et à la bonne
    #    identité -> mise à jour (installée si les renouvellements
    #    automatiques sont autorisés, sinon signalée).
    if previous_fp and previous_fp != fp and store is not None and store.is_managed(previous_fp):
        return TrustDecision(ACTION_UPDATE, False,
            "renouvellement d'un certificat gere par l'application",
            "%s... -> %s..." % (previous_fp[:19], fp[:19]),
            store=policy.store_preference)

    # 6. Mode TOFU (Trust On First Use) : premier certificat valide pour
    #    une imprimante, si l'option est activee. « Premier » = aucune
    #    empreinte connue, OU la même empreinte déjà observée mais jamais
    #    installée (installation précédente refusée/échouée, ou observée par
    #    une version antérieure qui n'installait pas). Une empreinte
    #    DIFFÉRENTE d'un certificat non géré reste un changement inattendu :
    #    approbation requise.
    if tofu and (previous_fp is None or previous_fp == fp):
        return TrustDecision(ACTION_INSTALL, True,
            "premier certificat valide (TOFU) - approbation automatique premiere connexion",
            "sujet=%r sha256=%s..." % (info.subject_cn, fp[:27]),
            store=policy.store_preference)

    # 7. Certificat autosigne inconnu (sans TOFU) -> approbation requise
    if info.is_self_signed:
        return TrustDecision(ACTION_NEEDS_APPROVAL, False,
            "autosigne inconnu : approbation requise",
            "sujet=%r sha256=%s..." % (info.subject_cn, fp[:27]),
            store=policy.store_preference)

    # 8. Autorite inconnue (non autosigne, pas approuvee par Windows) -> approbation requise
    return TrustDecision(ACTION_NEEDS_APPROVAL, False,
        "autorite inconnue : approbation requise",
        "issuer=%r sha256=%s..." % (info.issuer_cn, fp[:27]),
        store=policy.store_preference)


# --- Gestionnaire d'arriere-plan ---

class CertificateManager:
    """Orchestre TLS en arriere-plan : dedie, cache, jamais bloquant SNMP.

    Gere le cycle complet : recuperation, analyse, decision de confiance,
    installation Windows, suivi du registre, renouvellement.
    """

    def __init__(self, store=None, policy=None, config=None, on_event=None):
        self.store = store or CertStore()
        self.policy = policy or TrustPolicy()
        cfg = dict(config or {})
        tls_cfg = cfg.get("tls", {}) or {}
        self.enabled = bool(tls_cfg.get("enabled", True))
        self.timeout = float(tls_cfg.get("timeout", DEFAULT_TLS_TIMEOUT))
        self.ports = tuple(tls_cfg.get("ports", list(DEFAULT_TLS_PORTS)))
        self.cache_ttl = int(tls_cfg.get("cache_ttl_hours", 24)) * 3600
        # Renouvellements automatiques : autorisés par l'une OU l'autre des
        # deux clés de configuration (« tls » et « trust_policy », la seconde
        # étant celle exposée par la politique de confiance).
        self.auto_install = bool(tls_cfg.get("auto_install_renewals", False))
        # Fusionner la policy depuis la config si presente
        pol_cfg = cfg.get("trust_policy", {}) or {}
        if pol_cfg:
            self.policy = TrustPolicy(
                mode=pol_cfg.get("mode", self.policy.mode),
                tofu_enabled=bool(pol_cfg.get("tofu_enabled", self.policy.tofu_enabled)),
                auto_install_renewals=bool(pol_cfg.get("auto_install_renewals",
                                                       self.policy.auto_install_renewals)),
                conserve_orphan_days=int(pol_cfg.get("conserve_orphan_days",
                                                     self.policy.conserve_orphan_days)),
                store_preference=pol_cfg.get("store_preference",
                                             self.policy.store_preference),
                require_ip_in_san=bool(pol_cfg.get("require_ip_in_san",
                                                   self.policy.require_ip_in_san)),
            )
        self.auto_install = self.auto_install or bool(self.policy.auto_install_renewals)
        # Installation AUTOMATIQUE dans le magasin Windows : désactivée par
        # défaut (« aucun »). L'ajout dans le magasin de confiance de
        # l'utilisateur déclenche une confirmation Windows par certificat, et
        # celui de l'ordinateur exige les droits administrateur : ni l'un ni
        # l'autre n'est transparent. Les interfaces sont ouvertes par le
        # navigateur dédié (printer_browser.py), qui accepte les clés relevées
        # ici. « utilisateur » réactive l'installation automatique (avec les
        # confirmations Windows).
        self.install_location = str(pol_cfg.get("install_location", "aucun") or "aucun").lower()
        # Installations en attente (regroupées en fin de rafraîchissement) :
        # ip -> {"pem", "fp", "info", "result", "previous_fp"}.
        self._pending: dict = {}
        self._last_flush_thread = None
        self._cache: dict = {}
        self._lock = threading.Lock()
        self._on_event = on_event
        # Instrumentation des temps
        self.stats = {
            # Temps global de gestion TLS (récupération + analyse + installation)
            "tls_seconds": 0.0,
            # Temps consacré aux requêtes SNMP (issu des record_snmp_time calls)
            "snmp_seconds": 0.0,
            # Compteurs de certificats
            "cert_count": 0,
            "install_count": 0,
            "skip_count": 0,
            "error_count": 0,
            # Nouveaux compteurs de timing détaillés
            # Temps d'attente des tâches de certificats dans le queue
            "cert_wait_seconds": 0.0,
            # Temps effectif de récupération des certificats (par requête HTTPS)
            "cert_retrieval_seconds": 0.0,
            # Temps d'analyse avec cryptography (par certificat)
            "cert_analysis_seconds": 0.0,
            # Temps d'installation dans Windows (par certificat)
            "cert_install_seconds": 0.0,
            # Nombre d'opérations asynchrones (futures) lancées
            "cert_async_tasks": 0,
            # Temps passé dans les synchronisations thread (lock wait, etc.)
            "cert_thread_sync_seconds": 0.0,
            # Durée totale du rafraîchissement incluant tout
            "refresh_total_seconds": 0.0,
            # Temps d'attente des tâches en file d'attente
            "queue_wait_seconds": 0.0,
            # Temps de traitement effectif (SNMP + autres)
            "effective_processing_seconds": 0.0,
            # Détail par constructeur
            "vendor_times": {
                "epson": 0.0,
                "kyocera": 0.0,
                "hp": 0.0,
                "brother": 0.0,
                "canon": 0.0,
                "ricoh": 0.0,
                "other": 0.0,
            },
            # Requêtes et timeouts par imprimante
            "query_counts": {},
            "timeout_counts": {},
            "retry_counts": {},
            # Erreurs réseau
            "network_errors": 0,
        }

    # ------------------------------------------------------------------
    # Point d'entree pour une imprimante (appele depuis app.py)
    # ------------------------------------------------------------------

    def handle_printer(self, ip: str, hostname: str = "", defer: bool = False) -> dict:
        """Traite une imprimante. ``defer=True`` (rafraîchissement complet) :
        l'installation éventuelle est mise en attente puis faite EN LOT par
        :meth:`flush_pending_installs` ; sinon elle est faite immédiatement."""
        from .utils import normalize_ip, IP_RE
        ip = normalize_ip(ip) if ip else ""
        if not ip or not IP_RE.match(ip):
            return {"ip": ip, "action": ACTION_SKIP, "reason": "adresse non IP"}
        if not self.enabled:
            return {"ip": ip, "action": ACTION_SKIP, "reason": "TLS desactive"}

        now = time.time()
        with self._lock:
            cached = self._cache.get(ip)
            if cached and now - cached[0] < self.cache_ttl:
                return {**cached[1], "cached": True}

        t0 = time.time()
        try:
            result = self._process(ip, hostname or "")
        except Exception as exc:
            result = {"ip": ip, "action": ACTION_ERROR,
                      "reason": "exception contenue : %r" % (exc,)[:200]}
        t1 = time.time()
        self.stats["tls_seconds"] += (t1 - t0)
        self.stats["cert_count"] += 1

        if result.get("pending_install") and not defer:
            result = self.flush_pending_installs(emit=False).get(ip, result)

        with self._lock:
            self._cache[ip] = (now, result)

        if self._on_event:
            try:
                self._on_event(result)
            except Exception:
                pass
        return result

    # ------------------------------------------------------------------
    # Installation groupée
    # ------------------------------------------------------------------

    def auto_install_enabled(self) -> bool:
        """Installation automatique dans le magasin Windows de l'utilisateur
        pendant les rafraîchissements (désactivée par défaut : elle déclenche
        une confirmation Windows par certificat)."""
        return self.install_location in ("currentuser", "user", "utilisateur")

    def _emit(self, event):
        if self._on_event:
            try:
                self._on_event(event)
            except Exception:
                pass

    def flush_pending_installs(self, emit: bool = True) -> dict:
        """Installe EN UNE FOIS, dans le magasin de l'utilisateur (sans droits
        administrateur), tous les certificats en attente. Windows confirme
        chaque ajout dans ROOT. Retourne {ip: résultat final}.
        """
        with self._lock:
            pending, self._pending = self._pending, {}
        if not pending:
            return {}
        store_name = self.policy.store_preference or WIN_STORE_ROOT
        location = WIN_LOCATION_CURRENT_USER
        pems, seen = [], set()
        for p in pending.values():
            if p["fp"] not in seen:
                seen.add(p["fp"])
                pems.append(p["pem"])
        self._emit({"action": "batch_start", "count": len(pems), "location": location})
        t0 = time.time()
        res = run_cert_store_batch(pems, [], store_name, location)
        self.record_cert_install_time(time.time() - t0)

        finals = {}
        now = time.time()
        for ip, p in pending.items():
            result = dict(p["result"])
            result.pop("pending_install", None)
            if p["fp"] in res["added"]:
                identity = {"ip": ip, "serial": p["info"].serial,
                            "subject_cn": p["info"].subject_cn,
                            "issuer_cn": p["info"].issuer_cn,
                            "discovered_at": _iso(_now_utc())}
                try:
                    self.store.mark_managed(p["info"], p["pem"], p["reason"], ip,
                                            store_name, location, identity)
                except Exception as exc:
                    logger.debug("suivi certs %s : %s", ip, exc)
                note = "installe dans %s\\%s" % (location, store_name)
                prev = p.get("previous_fp")
                if prev:
                    try:
                        self.store.unmark_managed_printer(prev, ip)
                        clean = self.cleanup_managed_if_orphan(prev)
                        note = "renouvellement installe ; %s" % (
                            "ancienne nettoyee" if clean.get("removed") else "ancienne conservee")
                    except Exception:
                        pass
                result["auto"] = note
                result["action"] = ACTION_INSTALL
                result["trusted"] = True
                result["location"] = location
            else:
                result["auto"] = "installation impossible : %s" % (res.get("message") or "refusée")
                result["install_failed"] = True
            finals[ip] = result
            with self._lock:
                self._cache[ip] = (now, result)
            if emit:
                self._emit(result)
        return finals

    def _queue_install(self, ip, info, der, reason, result, previous_fp=None):
        with self._lock:
            self._pending[ip] = {"pem": der_to_pem(der), "fp": info.fingerprint_sha256,
                                 "info": info, "reason": reason, "result": result,
                                 "previous_fp": previous_fp}

    def record_snmp_time(self, seconds: float):
        self.stats["snmp_seconds"] += seconds

    def record_cert_retrieval_time(self, seconds: float):
        """Enregistrer le temps de récupération d'un certificat (requête HTTPS)."""
        with self._lock:
            self.stats["cert_retrieval_seconds"] += seconds

    def record_cert_analysis_time(self, seconds: float):
        """Enregistrer le temps d'analyse avec cryptography."""
        with self._lock:
            self.stats["cert_analysis_seconds"] += seconds

    def record_cert_install_time(self, seconds: float):
        """Enregistrer le temps d'installation dans Windows."""
        with self._lock:
            self.stats["cert_install_seconds"] += seconds

    def record_cert_wait_time(self, seconds: float):
        """Enregistrer le temps d'attente des tâches de certificats."""
        with self._lock:
            self.stats["cert_wait_seconds"] += seconds

    def record_queue_wait_time(self, seconds: float):
        """Enregistrer le temps d'attente en file d'attente."""
        with self._lock:
            self.stats["queue_wait_seconds"] += seconds

    def record_effective_processing_time(self, seconds: float):
        """Enregistrer le temps de traitement effectif (SNMP + autres)."""
        with self._lock:
            self.stats["effective_processing_seconds"] += seconds

    def record_vendor_time(self, vendor: str, seconds: float):
        """Enregistrer le temps de traitement par constructeur."""
        with self._lock:
            if vendor in self.stats["vendor_times"]:
                self.stats["vendor_times"][vendor] += seconds
            else:
                self.stats["vendor_times"]["other"] += seconds

    def record_cert_async_task(self, count: int = 1):
        """Enregistrer le nombre d'opérations asynchrones lancées."""
        with self._lock:
            self.stats["cert_async_tasks"] += count

    def record_cert_thread_sync_time(self, seconds: float):
        """Enregistrer le temps de synchronisation thread."""
        with self._lock:
            self.stats["cert_thread_sync_seconds"] += seconds

    def record_network_error(self):
        """Enregistrer une erreur réseau."""
        with self._lock:
            self.stats["network_errors"] += 1

    def record_query_count(self, ip: str):
        """Enregistrer une requête SNMP pour une imprimante."""
        with self._lock:
            if ip not in self.stats["query_counts"]:
                self.stats["query_counts"][ip] = 0
            self.stats["query_counts"][ip] += 1

    def record_timeout_count(self, ip: str):
        """Enregistrer un timeout pour une imprimante."""
        with self._lock:
            if ip not in self.stats["timeout_counts"]:
                self.stats["timeout_counts"][ip] = 0
            self.stats["timeout_counts"][ip] += 1

    def record_retry_count(self, ip: str):
        """Enregistrer une nouvelle tentative pour une imprimante."""
        with self._lock:
            if ip not in self.stats["retry_counts"]:
                self.stats["retry_counts"][ip] = 0
            self.stats["retry_counts"][ip] += 1

    def forget_printer(self, ip: str):
        """Oublie une imprimante (registre + cache). Ce code se trouvait par
        erreur dans record_retry_count : compter une nouvelle tentative
        effaçait la mémoire de l'imprimante."""
        try:
            self.store.forget_printer(ip)
        except Exception:
            pass
        with self._lock:
            self._cache.pop(ip, None)

    def handle_printers_async(self, items, executor=None):
        """Traite en arrière-plan une liste ``[(ip, nom), …]`` (appelé à
        chaque rafraîchissement par l'application). Ne bloque jamais :
        retourne la liste des ``Future``. Les imprimantes déjà traitées
        depuis moins de ``cache_ttl`` sont servies par le cache (aucun accès
        réseau)."""
        if not self.enabled:
            return []
        if executor is None:
            executor = getattr(self, "_executor", None)
            if executor is None:
                from concurrent.futures import ThreadPoolExecutor
                executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tls-certs")
                self._executor = executor
        futures = []
        seen = set()
        for item in items or []:
            try:
                ip, host = (item[0], item[1] if len(item) > 1 else "")
            except Exception:
                ip, host = item, ""
            if not ip or ip in seen:
                continue
            seen.add(ip)
            futures.append(executor.submit(self.handle_printer, ip, host or "", True))
        self.record_cert_async_task(len(futures))

        # Une fois TOUTES les imprimantes sondées : installation groupée (une
        # seule validation Windows pour l'ensemble des nouveaux certificats).
        def _flush_when_done():
            from concurrent.futures import wait as _wait
            try:
                _wait(futures)
            except Exception:
                pass
            try:
                self.flush_pending_installs()
            except Exception:
                logger.exception("installation groupée des certificats")

        flusher = threading.Thread(target=_flush_when_done, name="tls-certs-install", daemon=True)
        self._last_flush_thread = flusher
        flusher.start()
        return futures

    @staticmethod
    def _names_resolving_to(ip: str, info: CertInfo) -> list:
        """Noms du certificat (SAN DNS puis CN) qui désignent bien ``ip``.

        Un certificat d'imprimante est souvent émis pour son nom réseau
        (« BRN94DDF8053985.local », « NPI1A2B3C ») et non pour son IP : ouvert
        par IP, le navigateur affiche une erreur de nom même si le certificat
        est approuvé. Si ce nom se résout vers la MÊME IP, il identifie bien
        l'imprimante : on peut approuver le certificat et ouvrir l'interface
        par ce nom. Les noms génériques (joker, « localhost ») sont ignorés.
        """
        names = []
        for name in list(info.san_dns or []) + [info.subject_cn or ""]:
            name = (name or "").strip().rstrip(".")
            low = name.lower()
            if not name or "*" in name or low in ("localhost", "localhost.localdomain"):
                continue
            if name in names:
                continue
            try:
                import ipaddress as _ipa
                _ipa.ip_address(name)
                continue  # une IP différente n'est pas un nom
            except ValueError:
                pass
            names.append(name)
        matched = []
        for name in names:
            if ip in CertificateManager._resolve_quietly(name):
                matched.append(name)
        return matched

    def cleanup_managed_if_orphan(self, fingerprint: str) -> dict:
        m = self.store.managed_info(fingerprint)
        if not m or m.get("origin") != ORIGIN_APP:
            return {"removed": False, "reason": "non gere : conserve"}
        users = self.store.printers_using(fingerprint)
        if users:
            return {"removed": False, "reason": "encore sur %s : conserve" % users}
        location = m.get("location", WIN_LOCATION_CURRENT_USER)
        store_name = m.get("store", WIN_STORE_ROOT)
        present = windows_trust_probe(fingerprint)
        if present.get(store_name):
            ok, msg = remove_cert_from_windows_store(fingerprint, store_name, location)
            if not ok:
                return {"removed": False, "reason": "retrait impossible : %s" % msg}
        self.store.drop_managed(fingerprint)
        return {"removed": True, "reason": "gere orphelin retire"}

    # ------------------------------------------------------------------
    # Traitement complet d'une imprimante
    # ------------------------------------------------------------------

    def _process(self, ip: str, hostname: str = "") -> dict:
        der = None
        used_port = None
        t0 = time.time()
        for port in self.ports:
            der = fetch_server_certificate_der(ip, port, self.timeout,
                                               sni_name=hostname or None)
            if der:
                used_port = port
                break
        t1 = time.time()
        self.stats["tls_seconds"] += (t1 - t0)

        if not der:
            return {"ip": ip, "action": ACTION_OFFLINE,
                    "reason": "pas de HTTPS joignable"}

        # L'interface est ouverte par IP : c'est l'identité à vérifier en
        # premier (le nom SNMP « sysName » n'est pas un nom DNS fiable).
        info = build_cert_info(ip, der)
        preferred_host = None
        if not info.identity_ok and hostname:
            alt = build_cert_info(hostname, der)
            if alt.identity_ok and ip in self._resolve_quietly(hostname):
                info, preferred_host = alt, hostname
        if not info.identity_ok:
            # Certificat émis pour un nom : approuvable seulement si ce nom
            # désigne bien cette imprimante (résolution vers la même IP).
            for name in self._names_resolving_to(ip, info):
                alt = build_cert_info(name, der)
                if alt.identity_ok:
                    info, preferred_host = alt, name
                    break

        previous_fp = self.store.previous_fingerprint(ip)

        # Verification de la chaine Windows (lecture seule)
        trusted, trust_msg = is_chain_trusted_by_windows(ip, used_port or 443,
                                                         self.timeout)
        if not trusted:
            probe = windows_trust_probe(info.fingerprint_sha256)
            if probe.get(WIN_STORE_ROOT) or probe.get(WIN_STORE_CA):
                trusted = True
                trust_msg = "empreinte presente dans le magasin Windows"

        decision = decide_for_certificate(ip, info, self.store, trusted,
                                          previous_fp, self.policy)

        # Enregistrement de l'observation
        try:
            self.store.record_observation(ip, info)
            self.store.set_preferred_host(ip, preferred_host)
            self.store.set_windows_trusted(ip, trusted)
            self.store.set_port(ip, used_port)
        except Exception as exc:
            logger.debug("suivi certs %s : %s", ip, exc)

        # Traitement selon la decision : les installations sont mises en
        # attente puis faites EN LOT (une seule validation Windows).
        auto_note = ""
        queue = None  # (raison, empreinte précédente)
        if not self.auto_install_enabled():
            # Mode par défaut : rien n'est écrit dans le magasin Windows. La
            # clé relevée est acceptée par le navigateur dédié des imprimantes.
            if info.spki_sha256_b64:
                auto_note = "accepté par le navigateur Printer Monitor"
        elif decision.action == ACTION_INSTALL:
            queue = ("installation auto TOFU / politique", None)
        elif decision.action == ACTION_UPDATE and previous_fp:
            prev = self.store.managed_info(previous_fp)
            if not prev or prev.get("origin") != ORIGIN_APP:
                auto_note = "rotation refusee : origine non verifiable"
            elif not self.auto_install:
                try:
                    self.store.unmark_managed_printer(previous_fp, ip)
                except Exception:
                    pass
                auto_note = "renouvellement suivi ; install desactivee"
            else:
                queue = ("renouvellement auto verifie", previous_fp)

        self.stats["install_count"] += 1 if decision.action == ACTION_INSTALL else 0
        self.stats["skip_count"] += 1 if decision.action in (ACTION_KEEP, ACTION_NEEDS_APPROVAL) else 0
        self.stats["error_count"] += 1 if decision.action == ACTION_ERROR else 0

        result = {
            "ip": ip, "port": used_port, "action": decision.action,
            "trusted": decision.trusted or trusted,
            "reason": decision.reason, "detail": decision.detail,
            "fingerprint": info.fingerprint_sha256,
            "subject": info.subject_cn, "issuer": info.issuer_cn,
            "not_after": info.not_after,
            "expired": info.is_expired,
            "self_signed": info.is_self_signed,
            "trust_msg": trust_msg,
            "san_dns": info.san_dns,
            "san_ip": info.san_ip,
            "identity_ok": info.identity_ok,
            "preferred_host": preferred_host,
        }
        if auto_note:
            result["auto"] = auto_note
        if queue is not None:
            result["pending_install"] = True
            result["auto"] = "installation groupée en attente"
            self._queue_install(ip, info, der, queue[0], dict(result), previous_fp=queue[1])
        logger.info("TLS %s : %s - %s", ip, decision.action, decision.reason)
        return result

    @staticmethod
    def _resolve_quietly(name: str) -> set:
        """Adresses de ``name`` (ensemble vide si introuvable). Deux essais :
        la résolution mDNS des noms « .local » échoue souvent au premier
        appel, le temps que Windows interroge le réseau."""
        for _attempt in range(2):
            try:
                return {a[4][0] for a in socket.getaddrinfo(name, 443, proto=socket.IPPROTO_TCP)}
            except Exception:
                continue
        return set()

    # ------------------------------------------------------------------
    # Approbation explicite (geste utilisateur uniquement)
    # ------------------------------------------------------------------

    def approve_many(self, items, reason: str) -> dict:
        """Approbation explicite d'un lot ``[(ip, der), …]`` par l'utilisateur.

        Même circuit que l'installation automatique : une seule validation
        Windows pour tout le lot. Retourne {ip: résultat}."""
        reason = (reason or "").strip()
        if not reason:
            return {ip: {"ip": ip, "install_failed": True,
                         "auto": "raison d'approbation requise"} for ip, _der in items}
        for ip, der in items:
            info = build_cert_info(ip, bytes(der))
            preferred = self.store.preferred_host(ip) or (self.store._data.get("printers", {})
                                                         .get(ip, {}) or {}).get("preferred_host")
            if preferred:
                alt = build_cert_info(preferred, bytes(der))
                if alt.identity_ok:
                    info = alt
            result = {"ip": ip, "action": ACTION_INSTALL, "fingerprint": info.fingerprint_sha256,
                      "subject": info.subject_cn, "reason": "approbation explicite"}
            self._queue_install(ip, info, bytes(der),
                                "approbation explicite : %s" % reason[:300], result)
        finals = self.flush_pending_installs(emit=True)
        for ip in finals:
            with self._lock:
                self._cache.pop(ip, None)
        return finals

    def approve_certificate(self, ip: str, fingerprint: str, pem_text: str,
                            reason: str, store_name=WIN_STORE_ROOT, location=None):
        """Approbation explicite d'UN certificat (vérifie l'empreinte)."""
        fp = (fingerprint or "").replace(" ", "").upper()
        if not fp or "-----BEGIN CERTIFICATE-----" not in (pem_text or ""):
            return False, "empreinte ou PEM manquant"
        if not (reason or "").strip():
            return False, "raison d'approbation requise"
        try:
            der = pem_to_der(pem_text)
        except Exception:
            return False, "PEM illisible"
        actual = ":".join("%02X" % b for b in hashlib.sha256(der).digest())
        if actual.replace(":", "") != fp.replace(":", ""):
            return False, "empreinte / PEM incoherents (refuse)"
        res = self.approve_many([(ip, der)], reason).get(ip, {})
        if res.get("install_failed"):
            return False, res.get("auto", "installation impossible")
        return True, "approuve et %s" % res.get("auto", "installe")



# --- Intégration Firefox : Certificates.ImportEnterpriseRoots ---

def get_firefox_install_dir() -> Optional[str]:
    """Retourne le répertoire d'installation de Firefox sous Windows, si présent."""
    if os.name != "nt":
        return None
    candidates = [
        r"C:\Program Files\Mozilla Firefox",
        r"C:\Program Files (x86)\Mozilla Firefox",
    ]
    for c in candidates:
        if os.path.isdir(c):
            return c
    return None


def get_firefox_policies_dir() -> Optional[str]:
    """Retourne le répertoire des politiques Firefox (distribution/policies.json)."""
    install_dir = get_firefox_install_dir()
    if not install_dir:
        return None
    policies_dir = os.path.join(install_dir, "distribution")
    return policies_dir


def ensure_firefox_enterprise_roots() -> dict:
    """Active l'utilisation des certificats système Windows par Firefox.

    Écrit un fichier policies.json dans le répertoire d'installation de Firefox
    (distribution/policies.json) afin d'activer security.enterprise_roots.enabled
    sans modifier de manière destructive les profils utilisateurs existants.

    Retourne un dict {"ok": bool, "message": str, "path": str|None}.
    """
    if os.name != "nt":
        return {"ok": False, "message": "Firefox integration reservee a Windows", "path": None}

    policies_dir = get_firefox_policies_dir()
    if not policies_dir:
        return {"ok": False, "message": "Firefox non trouve sur ce systeme", "path": None}

    policies_path = os.path.join(policies_dir, "policies.json")
    policies = {
        "policies": {
            "Certificates": {
                "ImportEnterpriseRoots": True
            }
        }
    }

    try:
        import json as _json
        # Ne pas écraser un policies.json existant contenant d'autres politiques
        existing = None
        if os.path.exists(policies_path):
            try:
                existing = _json.loads(open(policies_path, encoding="utf-8").read())
            except Exception:
                existing = None

        if existing is not None and "policies" in existing:
            # Fusion : activer ImportEnterpriseRoots sans toucher le reste
            existing["policies"].setdefault("Certificates", {})["ImportEnterpriseRoots"] = True
            to_write = existing
        else:
            to_write = policies

        os.makedirs(policies_dir, exist_ok=True)
        with open(policies_path, "w", encoding="utf-8") as f:
            _json.dump(to_write, f, indent=2, ensure_ascii=False)

        return {"ok": True, "message": "Firefox enterprise roots active",
                "path": policies_path}
    except PermissionError:
        return {"ok": False, "message": "Droits insuffisants pour ecrire policies.json",
                "path": policies_path}
    except Exception as exc:
        return {"ok": False, "message": str(exc)[:300], "path": policies_path}


def check_firefox_enterprise_roots() -> dict:
    """Verifie si Firefox est configure pour utiliser les certificats système Windows.

    Verifie la présence de policies.json avec Certificates.ImportEnterpriseRoots = true.
    """
    if os.name != "nt":
        return {"enabled": False, "message": "Firefox integration reservee a Windows"}

    policies_dir = get_firefox_policies_dir()
    if not policies_dir:
        return {"enabled": False, "message": "Firefox non trouve"}

    policies_path = os.path.join(policies_dir, "policies.json")
    if not os.path.exists(policies_path):
        return {"enabled": False, "message": "Aucun policies.json Firefox"}

    try:
        import json as _json
        data = _json.loads(open(policies_path, encoding="utf-8").read())
        cert_pol = (data.get("policies", {}) or {}).get("Certificates", {})
        enabled = bool(cert_pol.get("ImportEnterpriseRoots", False))
        return {"enabled": enabled, "message": "Firefox enterprise roots " + ("active" if enabled else "inactive"),
                "path": policies_path}
    except Exception as exc:
        return {"enabled": False, "message": str(exc)[:300], "path": policies_path}


# --- Approbation explicite (fonction autonome, geste utilisateur uniquement) ---

def approve_certificate(store, ip: str, fingerprint: str, pem_text: str,
                        reason: str, store_name=WIN_STORE_ROOT,
                        location=WIN_LOCATION_CURRENT_USER):
    """Approbation explicite d'un certificat par l'utilisateur.

    Verifie l'empreinte, installe dans Windows, marque comme gere.
    Fonction autonome (compatible avec l'ancien code).
    """
    fp = (fingerprint or "").replace(" ", "").upper()
    if not fp or "-----BEGIN CERTIFICATE-----" not in (pem_text or ""):
        return False, "empreinte ou PEM manquant"
    if not (reason or "").strip():
        return False, "raison d'approbation requise"
    try:
        der = pem_to_der(pem_text)
    except Exception:
        return False, "PEM illisible"
    actual = ":".join("%02X" % b for b in hashlib.sha256(der).digest())
    if actual.replace(":", "") != fp.replace(":", ""):
        return False, "empreinte / PEM incoherents (refuse)"
    ok, msg = install_cert_to_windows_store(pem_text, store_name, location)
    if not ok:
        return False, msg
    try:
        info = build_cert_info(ip, bytes(der))
        identity = {"ip": ip, "serial": info.serial,
                    "subject_cn": info.subject_cn,
                    "issuer_cn": info.issuer_cn,
                    "approved_at": _iso(_now_utc())}
        store.mark_managed(info, pem_text,
                           "approbation explicite : %s" % reason.strip()[:300],
                           ip, store_name, location, identity)
    except Exception as exc:
        return True, "installe mais suivi partiel : %s" % exc
    return True, "approuve et installe dans %s\\%s" % (location, store_name)


