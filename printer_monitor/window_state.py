"""Gestion de la géométrie des fenêtres secondaires de Printer Monitor.

Fournit :

* ``enumerate_monitors``      : liste des écrans actuellement disponibles
                                (multi-écrans via l'API Windows, avec repli
                                sur l'écran unique rapporté par Tk) ;
* ``apply_saved_geometry``    : restaure la position/taille mémorisée d'une
                                fenêtre après vérification qu'elle reste bien
                                visible sur un écran encore connecté ;
* ``remember_window``         : mémorise automatiquement position et taille
                                à chaque déplacement/redimensionnement
                                (sauvegarde différée, état maximisé inclus) ;
* ``setup_secondary_window``  : combinaison des trois, à appeler juste après
                                la création d'une fenêtre secondaire.

Chaque fenêtre est identifiée par une clé arbitraire (« parametres »,
« historique », « rapprochement »…) ; les états sont stockés de façon
indépendante dans ``printer_monitor_windows.json``, à côté du fichier de
configuration principale.
"""

import json
import logging
import tkinter as tk
from pathlib import Path

# Fichier de mémorisation (même répertoire de travail que la configuration
# principale, cf. printer_monitor/config.py).
STATE_FILE = Path("printer_monitor_windows.json")

# Visibilité minimale exigée pour considérer qu'une fenêtre est utilisable :
# au moins ces pixels (horizontalement / verticalement) doivent rester sur un
# écran disponible, sinon la position mémorisée est jugée invalide et la
# fenêtre est recentrée.
_MIN_VISIBLE_X = 140
_MIN_VISIBLE_Y = 70

_states_cache = None


def _resolve_placement(width, height, x, y, monitors):
    """Valide une position mémorisée vis-à-vis des écrans disponibles.

    Si la fenêtre reste suffisamment visible sur un écran, la position est
    simplement contrainte pour rester utilisable ; sinon (écran déconnecté,
    résolution réduite…) la fenêtre est recentrée sur l'écran le plus proche
    de sa position d'origine.
    """
    best = None  # (intersection valide ?, aire, moniteur)
    for mon in monitors:
        mx, my, mw, mh = mon
        iw = min(x + width, mx + mw) - max(x, mx)
        ih = min(y + height, my + mh) - max(y, my)
        usable = iw >= _MIN_VISIBLE_X and ih >= _MIN_VISIBLE_Y
        area = max(0, iw) * max(0, ih)
        if best is None or (usable, area) > best[:2]:
            best = (usable, area, mon)

    usable, _area, mon = best
    width, height = _fit_size(width, height, mon)
    if usable:
        nx, ny = _place_on_monitor(width, height, x, y, mon)
        return nx, ny, width, height
    # Position invalide : recentrage sur l'écran retenu.
    mx, my, mw, mh = mon
    return (
        mx + max(0, (mw - width) // 2),
        my + max(0, (mh - height) // 2),
        width,
        height,
    )


def _default_size(window, default_size):
    """Taille par défaut : fournie, ou mesurée depuis le contenu demandé."""
    if default_size:
        return int(default_size[0]), int(default_size[1])
    try:
        window.update_idletasks()
        return int(window.winfo_reqwidth()), int(window.winfo_reqheight())
    except Exception:
        return 800, 600


def _int(value, fallback):
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def monitor_for_rect(x, y, width, height, monitors):
    """Écran qui contient la plus grande partie du rectangle (sinon le plus
    proche de son centre)."""
    best, best_area = None, -1
    for mon in monitors:
        mx, my, mw, mh = mon
        iw = min(x + width, mx + mw) - max(x, mx)
        ih = min(y + height, my + mh) - max(y, my)
        area = max(0, iw) * max(0, ih)
        if area > best_area:
            best, best_area = mon, area
    if best_area > 0:
        return best
    cx, cy = x + width / 2.0, y + height / 2.0

    def _dist(mon):
        mx, my, mw, mh = mon
        dx = max(mx - cx, 0, cx - (mx + mw))
        dy = max(my - cy, 0, cy - (my + mh))
        return dx * dx + dy * dy

    return min(monitors, key=_dist)


def primary_monitor(monitors):
    """Écran principal : celui qui contient l'origine (0, 0) du bureau."""
    for mon in monitors:
        mx, my, mw, mh = mon
        if mx <= 0 < mx + mw and my <= 0 < my + mh:
            return mon
    return monitors[0]


def _parent_rect(window):
    """Rectangle écran (x, y, w, h) de la fenêtre propriétaire de ``window``
    si elle est affichée, sinon None."""
    parent = _parent_widget(window)
    if parent is None:
        return None
    try:
        top = parent.winfo_toplevel()
        if top is window:
            return None
        if not top.winfo_ismapped() or top.state() in ("iconic", "withdrawn"):
            return None
        return (int(top.winfo_rootx()), int(top.winfo_rooty()),
                int(top.winfo_width()), int(top.winfo_height()))
    except Exception:
        return None


def compute_placement(entry, default_size, monitors, parent_rect=None):
    """Position/taille d'une fenêtre (logique pure, testable sans Tk).

    * ``entry`` : état mémorisé ({width, height, x, y, maximized,
      parent_monitor}) ou {} ;
    * ``parent_rect`` : rectangle de la fenêtre propriétaire (None pour la
      fenêtre principale).

    Règles :
    1. position mémorisée : restaurée telle quelle si la fenêtre propriétaire
       est sur le même écran qu'au moment de la mémorisation. Si la fenêtre
       principale a changé d'écran depuis, la fenêtre la suit (même position
       relative sur le nouvel écran) — un dialogue ne s'ouvre plus sur un
       autre écran que l'application ;
    2. aucune position mémorisée : centrée sur la fenêtre propriétaire (donc
       sur son écran), sinon sur l'écran principal ;
    3. dans tous les cas, la fenêtre reste visible sur un écran connecté.

    Retourne ``(x, y, width, height)``.
    """
    dw, dh = default_size
    width = _int(entry.get("width"), dw)
    height = _int(entry.get("height"), dh)
    parent_mon = (monitor_for_rect(*parent_rect, monitors)
                  if parent_rect else None)

    if "x" in entry and "y" in entry:
        x = _int(entry.get("x"), 0)
        y = _int(entry.get("y"), 0)
        saved_pm = entry.get("parent_monitor")
        if parent_mon and isinstance(saved_pm, (list, tuple)) and len(saved_pm) == 4:
            saved_pm = tuple(int(v) for v in saved_pm)
            if saved_pm != tuple(parent_mon):
                # L'application a changé d'écran : on décale d'autant.
                x += parent_mon[0] - saved_pm[0]
                y += parent_mon[1] - saved_pm[1]
        return _resolve_placement(width, height, x, y, monitors)

    if parent_rect and parent_mon:
        px, py, pw, ph = parent_rect
        width, height = _fit_size(width, height, parent_mon)
        x = px + (pw - width) // 2
        y = py + (ph - height) // 2
        x, y = _clamp_inside(width, height, x, y, parent_mon)
        return x, y, width, height

    mon = primary_monitor(monitors)
    mx, my, mw, mh = mon
    width, height = _fit_size(width, height, mon)
    return (mx + max(0, (mw - width) // 2), my + max(0, (mh - height) // 2),
            width, height)


def _clamp_inside(width, height, x, y, monitor):
    """Contraint (x, y) pour que la fenêtre soit entièrement dans l'écran
    (si elle y tient)."""
    mx, my, mw, mh = monitor
    x = min(max(int(x), mx), mx + max(0, mw - width))
    y = min(max(int(y), my), my + max(0, mh - height))
    return x, y


def apply_saved_geometry(window, key, default_size=None):
    """Restaure (ou initialise) la position/taille de ``window`` (clé ``key``).

    Voir :func:`compute_placement` pour les règles (écran de la fenêtre
    principale, position mémorisée validée sur les écrans connectés).
    """
    parent = _parent_widget(window)
    monitors = enumerate_monitors(parent or window)
    entry = _states().get(key) or {}
    x, y, width, height = compute_placement(
        entry, _default_size(window, default_size), monitors,
        parent_rect=_parent_rect(window))

    try:
        window.geometry(f"{width}x{height}+{int(x)}+{int(y)}")
    except Exception:
        logging.exception("Application de la géométrie impossible (%s)", key)

    # État maximisé (Windows uniquement) : appliqué une fois la fenêtre
    # affichable, silencieusement ignoré ailleurs.
    if entry.get("maximized"):
        def _zoom():
            try:
                if window.state() != "zoomed":
                    window.state("zoomed")
            except Exception:
                pass
        window.after_idle(_zoom)


def remember_window(window, key):
    """Mémorise automatiquement la géométrie de ``window`` (clé ``key``).

    La sauvegarde est différée (~500 ms) pour éviter d'écrire le fichier JSON
    en continu pendant un déplacement/redimensionnement ; elle est finalisée
    à la destruction de la fenêtre. Les états iconifié (position fantôme
    -32000) et maximisé ne corrompent jamais les coordonnées normales.
    L'écran de la fenêtre propriétaire est mémorisé avec la position, afin
    que la fenêtre suive l'application si celle-ci change d'écran.
    """
    states = _states()
    timer = {"id": None}

    def _capture():
        try:
            state = window.state()
        except Exception:
            return
        if state in ("iconic", "withdrawn"):
            return
        entry = dict(states.get(key) or {})
        if state == "zoomed":
            entry["maximized"] = True
        else:
            try:
                wh, _sep, pos = window.geometry().partition("+")
                w, _sep, h = wh.partition("x")
                coords = pos.split("+")
                entry.update({
                    "width": int(w),
                    "height": int(h),
                    "x": int(coords[0]),
                    "y": int(coords[1]),
                    "maximized": False,
                })
            except Exception:
                return
        parent_rect = _parent_rect(window)
        if parent_rect:
            try:
                mon = monitor_for_rect(*parent_rect, enumerate_monitors(window))
                entry["parent_monitor"] = list(mon)
            except Exception:
                pass
        states[key] = entry
        _save_states()

    def _flush(_event=None):
        if timer["id"] is not None:
            try:
                window.after_cancel(timer["id"])
            except Exception:
                pass
            timer["id"] = None
        _capture()

    def _schedule(event):
        if event.widget is not window:
            return
        if timer["id"] is not None:
            try:
                window.after_cancel(timer["id"])
            except Exception:
                pass
        timer["id"] = window.after(500, _flush)

    def _on_destroy(event):
        if event.widget is window:
            _flush()

    window.bind("<Configure>", _schedule, add="+")
    window.bind("<Destroy>", _on_destroy, add="+")


def _expands(info) -> bool:
    return str(info.get("expand", "0")).lower() in ("1", "true", "yes")


def keep_bottom_bars_visible(container):
    """Ancre en bas les éléments empilés SOUS la zone extensible.

    Avec ``pack``, quand la fenêtre manque de hauteur, Tk rogne en premier
    les derniers éléments placés : une barre de boutons placée après un
    tableau extensible disparaissait (il fallait étirer la fenêtre à la
    main). Ré-empilées côté « bottom » juste avant la zone extensible, ces
    barres gardent leur place et c'est le tableau qui rétrécit. L'aspect est
    identique quand la place suffit. Appliqué récursivement aux cadres.
    """
    try:
        slaves = container.pack_slaves()
        infos = [(w, w.pack_info()) for w in slaves]
    except Exception:
        infos = []
    expand_i = None
    for i, (_w, info) in enumerate(infos):
        if _expands(info) and info.get("side", "top") in ("top", "bottom"):
            expand_i = i
    if expand_i is not None:
        anchor = infos[expand_i][0]
        trailing = [w for w, info in infos[expand_i + 1:] if info.get("side", "top") == "top"]
        for w in reversed(trailing):
            try:
                w.pack_configure(side="bottom", before=anchor)
            except Exception:
                pass
    try:
        children = container.winfo_children()
    except Exception:
        return
    for child in children:
        try:
            if child.winfo_class() in ("TFrame", "Frame", "TLabelframe", "Labelframe"):
                keep_bottom_bars_visible(child)
        except Exception:
            continue


def fit_to_content(window):
    """Agrandit la fenêtre si son contenu ne tient pas (sans dépasser
    l'écran) et interdit de la réduire en dessous de ce qui est nécessaire.

    Corrige aussi les tailles mémorisées devenues trop petites (contenu
    enrichi depuis, autre résolution…)."""
    try:
        if not window.winfo_exists() or window.state() in ("zoomed", "iconic", "withdrawn"):
            return
        keep_bottom_bars_visible(window)
        window.update_idletasks()
        req_w, req_h = int(window.winfo_reqwidth()), int(window.winfo_reqheight())
        width, height = int(window.winfo_width()), int(window.winfo_height())
        x, y = int(window.winfo_x()), int(window.winfo_y())
        mon = monitor_for_rect(x, y, max(width, 1), max(height, 1), enumerate_monitors(window))
        mx, my, mw, mh = mon
        need_w, need_h = min(req_w, mw - 20), min(req_h, mh - 60)
        cur_min_w, cur_min_h = window.minsize()
        window.minsize(max(int(cur_min_w), need_w), max(int(cur_min_h), need_h))
        if width >= need_w and height >= need_h:
            return
        width, height = max(width, need_w), max(height, need_h)
        x, y = _clamp_inside(width, height, x, y, (mx, my, mw, mh - 40))
        window.geometry(f"{width}x{height}+{x}+{y}")
    except Exception:
        logging.debug("Ajustement de la fenêtre au contenu impossible", exc_info=True)


def setup_secondary_window(window, key, default_size=None, min_size=None):
    """À appeler après création d'une fenêtre secondaire.

    Applique une taille minimale raisonnable, restaure la géométrie mémorisée
    (avec validation multi-écrans) puis active la mémorisation automatique.
    Une fois le contenu construit (l'appel a souvent lieu AVANT la création
    des widgets), la fenêtre est ajustée à ce contenu : voir
    :func:`fit_to_content`.
    """
    if min_size:
        try:
            window.minsize(int(min_size[0]), int(min_size[1]))
        except Exception:
            pass
    apply_saved_geometry(window, key, default_size=default_size)
    remember_window(window, key)
    # Minuteries (et non after_idle) : update_idletasks() appelé pendant la
    # construction exécuterait l'ajustement avant que le contenu existe. Un
    # 2ᵉ passage rattrape le contenu rempli juste après l'ouverture.
    for delay in (10, 400):
        try:
            window.after(delay, lambda: fit_to_content(window))
        except Exception:
            pass


MAIN_WINDOW_KEY = "principale"


def setup_main_window(root, key=MAIN_WINDOW_KEY, default_size=None,
                      min_size=None, maximize_by_default=True):
    """Prépare la géométrie de la fenêtre principale AVANT son affichage.

    * Premier lancement (aucun état mémorisé) : taille confortable centrée
      sur l'écran principal, puis fenêtre agrandie (``maximize_by_default``)
      — la taille « normale » sert quand l'utilisateur la restaure.
    * Lancements suivants : écran, position, taille et état agrandi du
      dernier usage, validés contre les écrans actuellement connectés.

    La mémorisation automatique est activée. Retourne True si la fenêtre doit
    être agrandie ; l'appelant applique ``root.state("zoomed")`` juste après
    ``deiconify()`` (voir :func:`show_main_window`).
    """
    if min_size:
        try:
            root.minsize(int(min_size[0]), int(min_size[1]))
        except Exception:
            pass
    monitors = enumerate_monitors(root)
    entry = _states().get(key) or {}
    if default_size is None:
        _mx, _my, mw, mh = primary_monitor(monitors)
        default_size = (min(max(1024, int(mw * 0.8)), 1400),
                        min(max(640, int(mh * 0.75)), 900))
    x, y, width, height = compute_placement(entry, default_size, monitors)
    try:
        root.geometry(f"{width}x{height}+{int(x)}+{int(y)}")
    except Exception:
        logging.exception("Géométrie de la fenêtre principale impossible")
    remember_window(root, key)
    if "maximized" in entry:
        return bool(entry.get("maximized"))
    return bool(maximize_by_default)


def show_main_window(root, maximize):
    """Affiche la fenêtre principale (agrandie si demandé)."""
    root.deiconify()
    if maximize:
        try:
            root.state("zoomed")
        except Exception:
            # Plateformes sans état « zoomed » (Linux) : attribut -zoomed.
            try:
                root.attributes("-zoomed", True)
            except Exception:
                pass


def _states():
    """Charge (une seule fois) le dictionnaire des états mémorisés."""
    global _states_cache
    if _states_cache is None:
        try:
            raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            _states_cache = raw if isinstance(raw, dict) else {}
        except FileNotFoundError:
            _states_cache = {}
        except Exception:
            logging.exception("Lecture de %s impossible", STATE_FILE.name)
            _states_cache = {}
    return _states_cache


def _save_states():
    try:
        STATE_FILE.write_text(
            json.dumps(_states(), indent=2), encoding="utf-8"
        )
    except Exception:
        logging.exception("Écriture de %s impossible", STATE_FILE.name)


def enumerate_monitors(fallback_widget=None):
    """Retourne la liste des écrans actifs sous forme [(x, y, w, h), …].

    Utilise EnumDisplayMonitors (API Windows) pour couvrir les configurations
    multi-écrans ; en cas d'échec, se rabat sur les dimensions de l'écran
    virtuel rapportées par Tk (``fallback_widget``).
    """
    monitors = []
    try:
        import ctypes
        from ctypes import wintypes

        MonitorEnumProc = ctypes.WINFUNCTYPE(
            ctypes.c_int,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(wintypes.RECT),
            wintypes.LPARAM,
        )

        def _callback(_hmonitor, _hdc, rect, _data):
            r = rect.contents
            monitors.append(
                (r.left, r.top, r.right - r.left, r.bottom - r.top)
            )
            return 1

        if ctypes.windll.user32.EnumDisplayMonitors(
            0, None, MonitorEnumProc(_callback), 0
        ) and monitors:
            return monitors
    except Exception:
        pass

    # Repli : écran unique via Tk.
    if fallback_widget is not None:
        try:
            return [(
                0, 0,
                int(fallback_widget.winfo_screenwidth()),
                int(fallback_widget.winfo_screenheight()),
            )]
        except Exception:
            pass
    return [(0, 0, 1280, 1024)]


def _parent_widget(window):
    """Retourne le widget propriétaire de ``window`` (None pour la racine)."""
    if isinstance(window, tk.Tk):
        return None
    master = getattr(window, "master", None)
    if master is not None:
        return master
    try:
        parent_name = window.winfo_parent()
        if not parent_name:
            return None
        return window.nametowidget(parent_name)
    except Exception:
        return None


def _fit_size(width, height, monitor):
    """Borne une taille pour qu'elle tienne dans l'écran donné."""
    _mx, _my, mw, mh = monitor
    return max(200, min(width, mw - 20)), max(160, min(height, mh - 60))


def _place_on_monitor(width, height, x, y, monitor):
    """Contraint (x, y) pour garder la fenêtre visible sur cet écran.

    Garantit qu'au moins ``_MIN_VISIBLE_X``/``_MIN_VISIBLE_Y`` pixels de la
    fenêtre restent dans les limites horizontales/verticales de l'écran.
    """
    mx, my, mw, mh = monitor
    lo_x = mx + min(_MIN_VISIBLE_X, mw) - width
    hi_x = mx + mw - min(_MIN_VISIBLE_X, mw)
    lo_y = my + min(_MIN_VISIBLE_Y, mh) - height
    hi_y = my + mh - min(_MIN_VISIBLE_Y, mh)
    return (
        int(min(max(int(x), lo_x), hi_x)),
        int(min(max(int(y), lo_y), hi_y)),
    )

