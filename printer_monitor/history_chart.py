"""Graphique d'évolution des consommables (fenêtre « Historique »).

Un seul ``tk.Canvas`` dessine un graphique en lignes « niveau (%) en fonction
du temps » à partir des mesures persistées par :mod:`printer_monitor.history` :

* une ligne **pleine** par toner/cartouche, dans la couleur réelle du
  consommable (noir, cyan, magenta, jaune — ``TONER_COLORS``) ;
* une ligne **tirets** par tambour/photoconducteur, dans la même couleur ; un
  kit d'imagerie partagé (CMY, CMYK…) donne une seule ligne neutre dont la
  légende porte les pastilles des couleurs couvertes ;
* une ligne **pointillée** grise pour la bouteille de récupération ;
* un axe Y fixe 0–100 %, des zones d'alerte (seuils d'avertissement et de
  remplacement) et un axe X temporel à graduations « rondes » ;
* une légende cliquable (masquer/afficher une série) qui rappelle la dernière
  valeur connue de chaque consommable ;
* une infobulle au survol (toutes les valeurs de la mesure la plus proche), un
  clic sur un point pour sélectionner la mesure correspondante dans la liste,
  et la mise en évidence des mesures sélectionnées.

La préparation des données (:func:`build_series`, :func:`time_ticks`) est
indépendante de Tk afin d'être testable sans interface.
"""

from datetime import datetime, timedelta
import tkinter as tk

from .theme import BORDER, MUTED, PRIMARY, SURFACE, TEXT, FONT_FAMILY
from .utils import DRUM_COLOR_NAMES, DRUM_COLOR_ORDER, TONER_COLORS

# ── Apparence des séries ────────────────────────────────────────────────────
CATEGORY_LABELS = {
    "toner": "Toner",
    "drum": "Tambour",
    "bottle": "Bouteille de récupération",
}
_CATEGORY_ORDER = {"toner": 0, "drum": 1, "bottle": 2}
# Motif (longueur trait, longueur vide) en pixels par catégorie (None = ligne
# pleine). Les tirets sont tracés « à la main » segment par segment (voir
# ``_create_styled_line``) : l'option ``dash`` de Tk est approximée sous
# Windows par les motifs système, ce qui rend tirets et pointillés identiques.
CATEGORY_DASH = {"toner": None, "drum": (9, 6), "bottle": (2, 6)}
# Couleur neutre des séries sans couleur propre (bouteille) et des kits
# d'imagerie multi-couleurs (la légende porte alors les pastilles C/M/Y).
NEUTRAL_LINE = "#64748b"
MULTI_DRUM_LINE = "#334155"

# Zones d'alerte (lavis très légers, en retrait des données).
_ZONE_WARNING = "#fff4e5"
_ZONE_CRITICAL = "#fde8e8"
_ZONE_WARNING_EDGE = "#f59e0b"
_ZONE_CRITICAL_EDGE = "#dc2626"

_HIGHLIGHT_FILL = "#dbeafe"
_HOVER_LINE = "#94a3b8"
_TOOLTIP_BG = "#1e293b"
_TOOLTIP_FG = "#f8fafc"

LINE_WIDTH = 2
MARKER_RADIUS = 4
# En dessous de cet espacement moyen (px) entre deux mesures, seuls les points
# extrêmes portent un marqueur (sinon les disques se chevauchent en « boudin »).
_MARKER_MIN_SPACING = 30
# Rayon (px) de capture du survol / du clic autour d'une mesure.
_HIT_RADIUS = 28

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"


# ── Préparation des données (sans Tk) ───────────────────────────────────────

def parse_timestamp(value):
    """Convertit l'horodatage texte de la base en ``datetime`` (None si invalide)."""
    if isinstance(value, datetime):
        return value
    text = str(value or "").strip()
    for fmt in (TIMESTAMP_FORMAT, "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


class Series:
    """Une courbe du graphique : un consommable suivi dans le temps."""

    __slots__ = ("category", "colors", "points")

    def __init__(self, category, colors):
        self.category = category
        self.colors = list(colors)          # ex. ["K"], ["C", "M", "Y"], []
        self.points = []                    # [(datetime, pct, measurement_id)]

    @property
    def key(self):
        return (self.category, tuple(self.colors))

    @property
    def label(self):
        base = CATEGORY_LABELS.get(self.category, self.category.capitalize())
        if not self.colors:
            return base
        names = "/".join(DRUM_COLOR_NAMES.get(c, c) for c in self.colors)
        return f"{base} {names}"

    @property
    def line_color(self):
        if len(self.colors) == 1 and self.colors[0] in TONER_COLORS:
            return TONER_COLORS[self.colors[0]]
        if len(self.colors) > 1:
            return MULTI_DRUM_LINE
        return NEUTRAL_LINE

    @property
    def dash(self):
        return CATEGORY_DASH.get(self.category)

    @property
    def last_value(self):
        return self.points[-1][1] if self.points else None

    def sort_key(self):
        order = _CATEGORY_ORDER.get(self.category, 9)
        color_rank = [
            DRUM_COLOR_ORDER.index(c) if c in DRUM_COLOR_ORDER else 9
            for c in self.colors
        ] or [9]
        return (order, len(self.colors), min(color_rank), self.label)


def build_series(timeline):
    """Transforme les mesures de ``HistoryManager.get_timeline`` en séries.

    ``timeline`` : liste (dans n'importe quel ordre) de dicts
    ``{id, timestamp, status, consumables: [{category, color, percentage}]}``.

    Retourne ``(series, measurements)`` :

    * ``series`` — liste de :class:`Series` triées (toners K/C/M/Y, puis
      tambours, puis bouteille), points triés par date croissante. Les
      tambours dont l'historique est strictement identique pour plusieurs
      couleurs (kit d'imagerie partagé, enregistré une fois par couleur) sont
      fusionnés en une seule série multi-couleurs ;
    * ``measurements`` — liste ``[(datetime, measurement_id, status)]`` triée
      par date croissante (sert aux axes, au survol et à la sélection).
    """
    rows = []
    for meas in timeline or []:
        ts = parse_timestamp(meas.get("timestamp"))
        if ts is None:
            continue
        rows.append((ts, int(meas.get("id") or 0), meas))
    rows.sort(key=lambda r: (r[0], r[1]))

    measurements = [(ts, mid, meas.get("status")) for ts, mid, meas in rows]

    raw = {}
    for ts, mid, meas in rows:
        for cons in meas.get("consumables") or []:
            pct = cons.get("percentage")
            if pct is None:
                continue
            category = cons.get("category") or "other"
            if category not in CATEGORY_LABELS:
                continue
            color = cons.get("color") if category != "bottle" else None
            key = (category, color)
            series = raw.get(key)
            if series is None:
                series = raw[key] = Series(category, [color] if color else [])
            # Une seule valeur par mesure et par consommable (la base peut
            # contenir plusieurs lignes de même couleur : on garde la plus basse,
            # la plus critique).
            if series.points and series.points[-1][2] == mid:
                if pct < series.points[-1][1]:
                    series.points[-1] = (ts, int(pct), mid)
            else:
                series.points.append((ts, int(pct), mid))

    # Fusion des tambours strictement identiques (kit partagé CMY / CMYK).
    drums = [s for s in raw.values() if s.category == "drum"]
    others = [s for s in raw.values() if s.category != "drum"]
    merged = {}
    for s in drums:
        signature = tuple((mid, pct) for _ts, pct, mid in s.points)
        target = merged.get(signature)
        if target is None:
            merged[signature] = s
        else:
            target.colors.extend(c for c in s.colors if c not in target.colors)
    for s in merged.values():
        s.colors.sort(key=lambda c: DRUM_COLOR_ORDER.index(c) if c in DRUM_COLOR_ORDER else 9)

    series = [s for s in others + list(merged.values()) if s.points]
    series.sort(key=Series.sort_key)
    return series, measurements


# Pas de graduation candidats (minutes), du plus fin au plus grossier.
_TICK_STEPS_MINUTES = (
    1, 2, 5, 10, 15, 30, 60, 120, 180, 360, 720,
    1440, 2 * 1440, 3 * 1440, 7 * 1440, 14 * 1440, 30 * 1440,
)


def time_ticks(t_min, t_max, max_ticks=6):
    """Graduations temporelles « rondes » entre ``t_min`` et ``t_max``.

    Retourne ``(ticks, step_minutes)`` où ``ticks`` est une liste de
    ``datetime`` alignés sur un multiple du pas (heures pleines, minuit…).
    Jamais plus de ``max_ticks`` graduations.
    """
    max_ticks = max(2, int(max_ticks))
    span = (t_max - t_min).total_seconds() / 60.0
    if span <= 0:
        return [t_min], 0

    day_start = t_min.replace(hour=0, minute=0, second=0, microsecond=0)

    def _aligned_ticks(step):
        if step >= 1440:
            first = day_start
        else:
            offset_min = int((t_min - day_start).total_seconds() // 60)
            first = day_start + timedelta(minutes=(offset_min // step) * step)
        if first < t_min:
            first += timedelta(minutes=step)
        out = []
        t = first
        while t <= t_max and len(out) <= max_ticks:
            out.append(t)
            t += timedelta(minutes=step)
        return out

    # Pas le plus fin dont les graduations alignées tiennent dans max_ticks :
    # on obtient ainsi le maximum de repères lisibles (jamais un seul repère
    # parce que le pas suivant serait « presque » assez grand).
    candidates = list(_TICK_STEPS_MINUTES)
    step = candidates[-1]
    while span / step > max_ticks:
        step += 30 * 1440
        candidates.append(step)
    for candidate in candidates:
        ticks = _aligned_ticks(candidate)
        if len(ticks) <= max_ticks:
            return (ticks or [t_min]), candidate
    return [t_min], candidates[-1]


def dash_segments(coords, pattern):
    """Découpe une polyligne ``[x0, y0, x1, y1, …]`` en tronçons « encre »
    selon ``pattern = (trait, vide)`` en pixels.

    Retourne une liste de polylignes (chacune ``[x, y, x, y, …]``) à tracer
    en traits pleins. Le motif se poursuit d'un segment à l'autre sans
    redémarrer, pour un rendu continu aux sommets. ``pattern`` None ou
    invalide renvoie la polyligne d'origine telle quelle.
    """
    if not pattern or len(pattern) < 2 or pattern[0] <= 0 or pattern[1] <= 0:
        return [list(coords)]
    on, off = float(pattern[0]), float(pattern[1])
    pts = [(coords[i], coords[i + 1]) for i in range(0, len(coords) - 1, 2)]
    if len(pts) < 2:
        return [list(coords)]
    pieces = []
    current = []          # tronçon « encre » en cours
    inked = True
    remaining = on        # longueur restant à parcourir dans l'état courant
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        seg_len = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
        if seg_len == 0:
            continue
        pos = 0.0
        if inked and not current:
            current = [ax, ay]
        while seg_len - pos > remaining:
            pos += remaining
            t = pos / seg_len
            px, py = ax + (bx - ax) * t, ay + (by - ay) * t
            if inked:
                current.extend((px, py))
                pieces.append(current)
                current = []
            else:
                current = [px, py]
            inked = not inked
            remaining = on if inked else off
        remaining -= seg_len - pos
        if inked:
            current.extend((bx, by))
    if inked and len(current) >= 4:
        pieces.append(current)
    return pieces


def tick_label(t, step_minutes, previous=None):
    """Libellé d'une graduation : date, puis heure si le pas est intra-journalier."""
    if step_minutes >= 1440 or step_minutes == 0:
        return t.strftime("%d/%m")
    date_part = t.strftime("%d/%m")
    if previous is not None and previous.date() == t.date():
        date_part = ""
    time_part = t.strftime("%H:%M")
    return f"{time_part}\n{date_part}" if date_part else time_part


# ── Widget ──────────────────────────────────────────────────────────────────

class HistoryChart(tk.Canvas):
    """Graphique d'évolution des consommables d'une imprimante.

    ``thresholds`` : fonction sans argument renvoyant un dict
    ``{"warning": int, "critical": int}`` (pourcentages ; lus à chaque rendu
    pour suivre les Paramètres) — ou None pour ne tracer aucune zone.
    ``on_select`` : rappel ``on_select(measurement_id)`` déclenché par un clic
    sur une mesure du graphique.
    """

    PAD_LEFT = 48
    PAD_RIGHT = 16
    PAD_TOP = 8
    PAD_BOTTOM = 40
    LEGEND_ROW_H = 20

    def __init__(self, parent, thresholds=None, on_select=None, **kwargs):
        kwargs.setdefault("background", SURFACE)
        kwargs.setdefault("highlightthickness", 0)
        super().__init__(parent, **kwargs)
        self._thresholds = thresholds
        self._on_select = on_select
        self._series = []
        self._measurements = []
        self._hidden = set()          # clés de séries masquées via la légende
        self._highlight = set()       # ids de mesures sélectionnées
        self._message = "Sélectionnez une imprimante pour afficher l'évolution de ses consommables."
        self._x_of_meas = {}          # measurement_id -> x (px) au dernier rendu
        self._plot_box = None         # (x0, y0, x1, y1) de la zone tracée
        self._redraw_pending = None
        self._hover_mid = None

        self.bind("<Configure>", self._schedule_redraw)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", lambda _e: self._clear_hover())
        self.bind("<Button-1>", self._on_click)

    # ── API publique ────────────────────────────────────────────────────────

    def set_data(self, timeline):
        """Charge les mesures d'une imprimante (format ``get_timeline``)."""
        self._series, self._measurements = build_series(timeline)
        self._hidden = set()
        self._highlight = set()
        self._hover_mid = None
        if not self._measurements:
            self._message = "Aucune mesure enregistrée pour cette imprimante."
        elif not self._series:
            self._message = "Aucun consommable enregistré pour cette imprimante."
        else:
            self._message = None
        self.redraw()

    def clear(self, message=None):
        """Vide le graphique et affiche un message d'attente."""
        self._series, self._measurements = [], []
        self._hidden = set()
        self._highlight = set()
        self._hover_mid = None
        self._message = message or "Sélectionnez une imprimante pour afficher l'évolution de ses consommables."
        self.redraw()

    def set_highlight(self, measurement_ids):
        """Met en évidence les mesures dont l'id figure dans ``measurement_ids``."""
        new = set()
        for mid in measurement_ids or ():
            try:
                new.add(int(mid))
            except (TypeError, ValueError):
                continue
        if new != self._highlight:
            self._highlight = new
            self.redraw()

    @property
    def series(self):
        """Séries actuellement chargées (lecture seule, pour les tests)."""
        return list(self._series)

    @property
    def visible_series(self):
        return [s for s in self._series if s.key not in self._hidden]

    # ── Rendu ───────────────────────────────────────────────────────────────

    def _schedule_redraw(self, _event=None):
        if self._redraw_pending is None:
            self._redraw_pending = self.after_idle(self._redraw_now)

    def _redraw_now(self):
        self._redraw_pending = None
        self.redraw()

    def redraw(self):
        self.delete("all")
        self._x_of_meas = {}
        self._plot_box = None
        width = max(int(self.winfo_width()), 1)
        height = max(int(self.winfo_height()), 1)
        if width < 60 or height < 60:
            return

        if self._message or not self._series:
            self.create_text(
                width // 2, height // 2, text=self._message or "",
                fill=MUTED, font=(FONT_FAMILY, 9), width=max(80, width - 40),
                justify="center",
            )
            return

        legend_h = self._draw_legend(width)
        x0 = self.PAD_LEFT
        y0 = self.PAD_TOP + legend_h
        x1 = width - self.PAD_RIGHT
        y1 = height - self.PAD_BOTTOM
        if x1 - x0 < 40 or y1 - y0 < 40:
            return
        self._plot_box = (x0, y0, x1, y1)

        times = [ts for ts, _mid, _st in self._measurements]
        t_min, t_max = min(times), max(times)
        if t_max == t_min:
            t_min -= timedelta(hours=1)
            t_max += timedelta(hours=1)
        else:
            # Petite marge pour ne pas coller les points aux bords.
            margin = (t_max - t_min) * 0.03
            t_min -= margin
            t_max += margin
        span = (t_max - t_min).total_seconds()

        def x_of(ts):
            return x0 + (ts - t_min).total_seconds() / span * (x1 - x0)

        def y_of(pct):
            pct = min(100, max(0, pct))
            return y1 - pct / 100.0 * (y1 - y0)

        self._draw_threshold_zones(x0, x1, y_of)
        self._draw_grid(x0, y0, x1, y1, y_of)
        self._draw_time_axis(x0, x1, y1, t_min, t_max, x_of)

        for ts, mid, _status in self._measurements:
            self._x_of_meas[mid] = x_of(ts)

        self._draw_highlights(y0, y1)

        visible = self.visible_series
        n_meas = max(1, len(self._measurements))
        spacing = (x1 - x0) / n_meas
        draw_markers = spacing >= _MARKER_MIN_SPACING
        for s in visible:
            self._draw_series(s, x_of, y_of, draw_markers)

        if self._hover_mid is not None and self._hover_mid in self._x_of_meas:
            self._draw_hover(self._hover_mid)

    def _draw_legend(self, width):
        """Légende en haut : échantillon de ligne + libellé + dernière valeur.
        Retourne la hauteur occupée (px)."""
        font = (FONT_FAMILY, 9)
        x = self.PAD_LEFT
        y = self.PAD_TOP + self.LEGEND_ROW_H // 2
        rows = 1
        for s in self._series:
            hidden = s.key in self._hidden
            value = s.last_value
            text = s.label if value is None else f"{s.label} · {value} %"
            tag = f"legend::{s.category}::{','.join(s.colors)}"
            # Largeur de l'entrée : échantillon (26) + pastilles + texte.
            chips = len(s.colors) if len(s.colors) > 1 else 0
            text_w = self._text_width(text, font)
            entry_w = 26 + chips * 12 + 6 + text_w + 18
            if x + entry_w > width - self.PAD_RIGHT and x > self.PAD_LEFT:
                x = self.PAD_LEFT
                y += self.LEGEND_ROW_H
                rows += 1
            color = s.line_color if not hidden else BORDER
            fg = TEXT if not hidden else MUTED
            self._create_styled_line([x, y, x + 24, y], color, s.dash, (tag, "legend"))
            if len(s.colors) <= 1:
                r = 3
                self.create_oval(x + 12 - r, y - r, x + 12 + r, y + r,
                                 fill=color, outline=SURFACE, width=1, tags=(tag, "legend"))
            cx = x + 30
            if chips:
                for c in s.colors:
                    chip = TONER_COLORS.get(c, NEUTRAL_LINE) if not hidden else BORDER
                    self.create_rectangle(cx, y - 5, cx + 10, y + 5, fill=chip,
                                          outline=SURFACE, tags=(tag, "legend"))
                    cx += 12
                cx += 2
            self.create_text(cx, y, text=text, anchor="w", fill=fg, font=font,
                             tags=(tag, "legend"))
            x += entry_w
        return rows * self.LEGEND_ROW_H + 6

    def _draw_threshold_zones(self, x0, x1, y_of):
        thresholds = {}
        if callable(self._thresholds):
            try:
                thresholds = dict(self._thresholds() or {})
            except Exception:
                thresholds = {}
        elif isinstance(self._thresholds, dict):
            thresholds = dict(self._thresholds)
        warning = thresholds.get("warning")
        critical = thresholds.get("critical")
        font = (FONT_FAMILY, 7)
        y_base = y_of(0)
        if warning:
            yw = y_of(warning)
            self.create_rectangle(x0, yw, x1, y_base, fill=_ZONE_WARNING, outline="")
            self.create_line(x0, yw, x1, yw, fill=_ZONE_WARNING_EDGE, dash=(3, 3))
            self.create_text(x1 - 2, yw - 2, text=f"Alerte {warning} %", anchor="se",
                             fill=MUTED, font=font)
        if critical:
            yc = y_of(critical)
            self.create_rectangle(x0, yc, x1, y_base, fill=_ZONE_CRITICAL, outline="")
            self.create_line(x0, yc, x1, yc, fill=_ZONE_CRITICAL_EDGE, dash=(3, 3))
            if not warning or abs(y_of(warning) - yc) > 12:
                self.create_text(x1 - 2, yc - 2, text=f"Remplacement {critical} %",
                                 anchor="se", fill=MUTED, font=font)

    def _draw_grid(self, x0, y0, x1, y1, y_of):
        font = (FONT_FAMILY, 8)
        for pct in (0, 25, 50, 75, 100):
            y = y_of(pct)
            self.create_line(x0, y, x1, y, fill=BORDER, width=1)
            self.create_text(x0 - 6, y, text=f"{pct} %", anchor="e", fill=MUTED, font=font)
        # Axes (traits fins pleins).
        self.create_line(x0, y0, x0, y1, fill=BORDER, width=1)
        self.create_line(x0, y1, x1, y1, fill=BORDER, width=1)

    def _draw_time_axis(self, x0, x1, y1, t_min, t_max, x_of):
        font = (FONT_FAMILY, 8)
        max_ticks = max(2, int((x1 - x0) // 80))
        ticks, step = time_ticks(t_min, t_max, max_ticks=max_ticks)
        previous = None
        for t in ticks:
            x = x_of(t)
            if x < x0 - 1 or x > x1 + 1:
                continue
            self.create_line(x, y1, x, y1 + 4, fill=MUTED, width=1)
            self.create_text(x, y1 + 7, text=tick_label(t, step, previous), anchor="n",
                             fill=MUTED, font=font, justify="center")
            previous = t

    def _draw_highlights(self, y0, y1):
        for mid in self._highlight:
            x = self._x_of_meas.get(mid)
            if x is None:
                continue
            self.create_rectangle(x - 4, y0, x + 4, y1, fill=_HIGHLIGHT_FILL, outline="")
            self.create_line(x, y0, x, y1, fill=PRIMARY, width=1)
            self.create_polygon(x - 5, y1 + 1, x + 5, y1 + 1, x, y1 - 6, fill=PRIMARY, outline="")

    def _draw_series(self, s, x_of, y_of, draw_markers):
        coords = []
        for ts, pct, _mid in s.points:
            coords.extend((x_of(ts), y_of(pct)))
        color = s.line_color
        tag = ("series",)
        if len(coords) >= 4:
            self._create_styled_line(coords, color, s.dash, tag)
        n = len(s.points)
        for i in range(0, n, 1):
            if not (draw_markers or i == 0 or i == n - 1):
                continue
            x, y = coords[2 * i], coords[2 * i + 1]
            r = MARKER_RADIUS
            self.create_oval(x - r, y - r, x + r, y + r, fill=color,
                             outline=SURFACE, width=2, tags=tag)

    def _create_styled_line(self, coords, color, dash, tags):
        """Trace une polyligne pleine, en tirets ou pointillée (motif en px).

        Chaque tronçon « encre » est un item ``line`` distinct ; tous portent
        ``tags`` (plus ``dash`` pour les motifs non pleins, utile aux tests).
        """
        pieces = dash_segments(coords, dash)
        extra = () if not dash else ("dash",)
        for piece in pieces:
            if len(piece) < 4:
                continue
            self.create_line(
                *piece, width=LINE_WIDTH, fill=color, capstyle="round",
                joinstyle="round", tags=tuple(tags) + extra,
            )

    # ── Interactions ────────────────────────────────────────────────────────

    def _nearest_measurement(self, x, y):
        """Id de la mesure la plus proche de ``x`` dans la zone tracée, ou None."""
        if not self._plot_box or not self._x_of_meas:
            return None
        x0, y0, x1, y1 = self._plot_box
        if not (x0 - _HIT_RADIUS <= x <= x1 + _HIT_RADIUS and y0 - 4 <= y <= y1 + 12):
            return None
        best, best_dist = None, None
        for mid, mx in self._x_of_meas.items():
            d = abs(mx - x)
            if best_dist is None or d < best_dist:
                best, best_dist = mid, d
        if best_dist is not None and best_dist <= _HIT_RADIUS:
            return best
        return None

    def _on_motion(self, event):
        mid = self._nearest_measurement(event.x, event.y)
        if mid == self._hover_mid:
            return
        self._hover_mid = mid
        self.delete("hover")
        if mid is not None:
            self._draw_hover(mid)

    def _clear_hover(self):
        self._hover_mid = None
        self.delete("hover")

    def _measurement_values(self, mid):
        """Valeurs ``[(series, pct)]`` des séries visibles pour une mesure."""
        values = []
        for s in self.visible_series:
            for _ts, pct, pmid in s.points:
                if pmid == mid:
                    values.append((s, pct))
                    break
        return values

    def _draw_hover(self, mid):
        if not self._plot_box:
            return
        x0, y0, x1, y1 = self._plot_box
        x = self._x_of_meas.get(mid)
        if x is None:
            return
        tags = ("hover",)
        self.create_line(x, y0, x, y1, fill=_HOVER_LINE, width=1, tags=tags)

        ts = status = None
        for mts, mmid, mstatus in self._measurements:
            if mmid == mid:
                ts, status = mts, mstatus
                break
        values = self._measurement_values(mid)
        # Marqueurs accentués sur les points de la mesure survolée.
        for s, pct in values:
            y = y1 - min(100, max(0, pct)) / 100.0 * (y1 - y0)
            r = MARKER_RADIUS + 2
            self.create_oval(x - r, y - r, x + r, y + r, fill=s.line_color,
                             outline=SURFACE, width=2, tags=tags)

        font = (FONT_FAMILY, 8)
        font_b = (FONT_FAMILY, 8, "bold")
        lines = [(None, ts.strftime("%d/%m/%Y %H:%M:%S") if ts else "", font_b)]
        if status:
            lines.append((None, f"Statut : {status}", font))
        for s, pct in values:
            lines.append((s, f"{s.label} : {pct} %", font))
        if len(values) == 0:
            lines.append((None, "Aucun consommable", font))

        line_h = 15
        pad = 6
        text_w = max(self._text_width(t, f) for _s, t, f in lines)
        box_w = text_w + pad * 2 + 14
        box_h = len(lines) * line_h + pad * 2
        bx = x + 12
        if bx + box_w > self.winfo_width() - 4:
            bx = x - 12 - box_w
        by = y0 + 4
        if by + box_h > y1:
            by = max(2, y1 - box_h)
        self.create_rectangle(bx, by, bx + box_w, by + box_h, fill=_TOOLTIP_BG,
                              outline="", tags=tags)
        ty = by + pad + line_h // 2
        for s, text, f in lines:
            tx = bx + pad
            if s is not None:
                self.create_rectangle(tx, ty - 4, tx + 8, ty + 4, fill=s.line_color,
                                      outline="", tags=tags)
            self.create_text(tx + 14, ty, text=text, anchor="w", fill=_TOOLTIP_FG,
                             font=f, tags=tags)
            ty += line_h

    def _on_click(self, event):
        # 1. Clic sur une entrée de légende : masque/affiche la série.
        for item in self.find_overlapping(event.x - 2, event.y - 2, event.x + 2, event.y + 2):
            for tag in self.gettags(item):
                if tag.startswith("legend::"):
                    _prefix, category, colors = tag.split("::", 2)
                    key = (category, tuple(c for c in colors.split(",") if c))
                    if key in self._hidden:
                        self._hidden.discard(key)
                    else:
                        self._hidden.add(key)
                    self.redraw()
                    return
        # 2. Clic sur une mesure : sélection dans la liste.
        mid = self._nearest_measurement(event.x, event.y)
        if mid is not None and callable(self._on_select):
            try:
                self._on_select(mid)
            except Exception:
                pass

    # ── Utilitaires ─────────────────────────────────────────────────────────

    _font_cache = {}

    def _text_width(self, text, font):
        """Largeur (px) d'un texte pour une police Tk (mesure mise en cache)."""
        try:
            import tkinter.font as tkfont
            key = tuple(font)
            f = self._font_cache.get(key)
            if f is None:
                f = self._font_cache[key] = tkfont.Font(root=self, font=font)
            return max(f.measure(line) for line in str(text).split("\n")) or 0
        except Exception:
            return int(len(str(text)) * 6)
