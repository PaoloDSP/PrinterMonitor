"""Rendu Markdown dans un ``tk.Text`` (sans dépendance externe).

Couvre ce qu'utilisent les documents du projet (LICENSE, README) : titres
``#`` à ``####``, paragraphes, citations ``>``, listes à puces / numérotées
(imbriquées), blocs de code ```` ``` ````, séparateurs ``---``, **gras**,
*italique*, ``code``, liens ``[texte](url)``, ``<url>``, adresses web et
e-mails nus (cliquables). Les images ne sont pas affichées (texte alternatif
seulement) ; un lien relatif vers un fichier absent est rendu comme du texte.
"""

import os
import re
import webbrowser
from pathlib import Path

FONT = "Segoe UI"
MONO = "Consolas"

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_LIST_RE = re.compile(r"^(\s*)([*+-]|\d+[.)])\s+(.*)$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_HR_RE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")

_INLINE_RE = re.compile(
    r"(?P<code>`+)(?P<code_body>.+?)(?P=code)"
    r"|!\[(?P<img_alt>[^\]]*)\]\([^)]*\)"
    r"|\[(?P<link_text>[^\]]+)\]\((?P<link_url>[^)\s]+)(?:\s+\"[^\"]*\")?\)"
    r"|<(?P<auto>(?:https?://|mailto:)[^>\s]+)>"
    r"|(?P<bold>\*\*|__)(?P<bold_body>.+?)(?P=bold)"
    r"|(?<![\w*])\*(?P<it_star>[^*\s](?:[^*]*[^*\s])?)\*(?![\w*])"
    r"|(?<![\w_])_(?P<it_us>[^_\s](?:[^_]*[^_\s])?)_(?![\w_])"
    r"|(?P<url>https?://[^\s<>()]+[^\s<>().,;:!?'\"])"
    r"|(?P<email>[\w.+-]+@[\w-]+(?:\.[\w-]+)+)"
    r"|\\(?P<escaped>[\\`*_{}\[\]()#+\-.!>])"
)


class MarkdownRenderer:
    """Insère du Markdown mis en forme dans ``text`` (état restauré)."""

    def __init__(self, text, colors=None, base_size=9, base_dir=None, open_url=None):
        self.text = text
        self.colors = {"text": "#0f172a", "muted": "#64748b", "link": "#2563eb",
                       "code_bg": "#f1f5f9", "quote_bg": "#f8fafc", "rule": "#cbd5e1",
                       "heading": "#1d4ed8"}
        self.colors.update(colors or {})
        self.base_size = base_size
        self.base_dir = Path(base_dir) if base_dir else None
        self.open_url = open_url or webbrowser.open
        self._fonts = set()
        self._links = 0
        self._setup_tags()

    # ── Styles ─────────────────────────────────────────────────────────────

    def _setup_tags(self):
        t, c, s = self.text, self.colors, self.base_size
        t.tag_configure("md_p", spacing1=2, spacing3=6, lmargin1=0, lmargin2=0)
        for level, (size, before) in enumerate(((s + 6, 14), (s + 4, 14), (s + 2, 10),
                                                (s + 1, 8), (s, 6), (s, 6)), 1):
            t.tag_configure(f"md_h{level}", spacing1=before, spacing3=4,
                            foreground=c["heading"] if level <= 2 else c["text"])
        t.tag_configure("md_quote", background=c["quote_bg"], lmargin1=14, lmargin2=14,
                        rmargin=10, spacing1=2, spacing3=2, foreground=c["muted"])
        t.tag_configure("md_codeblock", background=c["code_bg"], lmargin1=12, lmargin2=12,
                        spacing1=0, spacing3=0)
        t.tag_configure("md_code", background=c["code_bg"])
        t.tag_configure("md_rule", foreground=c["rule"], justify="center", spacing1=6,
                        spacing3=6)
        t.tag_configure("md_link", foreground=c["link"], underline=True)
        t.tag_bind("md_link", "<Enter>", lambda _e: t.configure(cursor="hand2"))
        t.tag_bind("md_link", "<Leave>", lambda _e: t.configure(cursor="arrow"))

    def _font_tag(self, size, bold=False, italic=False, mono=False):
        name = f"md_f{size}{'b' if bold else ''}{'i' if italic else ''}{'m' if mono else ''}"
        if name not in self._fonts:
            style = " ".join(x for x in ("bold" if bold else "", "italic" if italic else "") if x)
            font = (MONO if mono else FONT, size - (1 if mono else 0)) + ((style,) if style else ())
            self.text.tag_configure(name, font=font)
            self._fonts.add(name)
        return name

    def _list_tag(self, depth):
        name = f"md_li{depth}"
        indent = 18 + depth * 18
        self.text.tag_configure(name, lmargin1=indent - 12, lmargin2=indent, spacing1=1,
                                spacing3=2)
        return name

    # ── Liens ──────────────────────────────────────────────────────────────

    def _resolve(self, url):
        """URL ouvrable, ou None (lien relatif vers un fichier absent)."""
        if re.match(r"^(https?|mailto):", url, re.I):
            return url
        if "@" in url and "/" not in url:
            return "mailto:" + url
        if self.base_dir is not None:
            path = (self.base_dir / url).resolve()
            if path.is_file():
                return str(path)
        return None

    def _open(self, target):
        try:
            if re.match(r"^(https?|mailto):", target, re.I):
                self.open_url(target)
            else:
                os.startfile(target)  # fichier local (Windows)
        except Exception:
            pass

    def _link_tags(self, url):
        target = self._resolve(url)
        if target is None:
            return ()
        self._links += 1
        name = f"md_link{self._links}"
        self.text.tag_bind(name, "<Button-1>", lambda _e, u=target: self._open(u))
        return ("md_link", name)

    # ── Insertion ──────────────────────────────────────────────────────────

    def _insert_inline(self, text, block_tags, size, bold=False, italic=False, extra=()):
        pos = 0
        for m in _INLINE_RE.finditer(text):
            if m.start() > pos:
                self._put(text[pos:m.start()], block_tags, size, bold, italic, extra=extra)
            g = m.groupdict()
            if g["code"]:
                self._put(g["code_body"].strip(), block_tags, size, bold, italic, mono=True,
                          extra=extra + ("md_code",))
            elif g["img_alt"] is not None and m.group(0).startswith("!"):
                if g["img_alt"]:
                    self._put(g["img_alt"], block_tags, size, bold, True, extra=extra)
            elif g["link_text"]:
                url = g["link_url"]
                body = g["link_text"]
                code = re.fullmatch(r"`([^`]+)`", body)
                self._insert_inline(code.group(1) if code else body, block_tags, size, bold,
                                    italic, extra=extra + self._link_tags(url))
            elif g["auto"]:
                self._put(g["auto"].replace("mailto:", ""), block_tags, size, bold, italic,
                          extra=extra + self._link_tags(g["auto"]))
            elif g["bold"]:
                self._insert_inline(g["bold_body"], block_tags, size, True, italic, extra)
            elif g["it_star"] or g["it_us"]:
                self._insert_inline(g["it_star"] or g["it_us"], block_tags, size, bold, True, extra)
            elif g["url"]:
                self._put(g["url"], block_tags, size, bold, italic,
                          extra=extra + self._link_tags(g["url"]))
            elif g["email"]:
                self._put(g["email"], block_tags, size, bold, italic,
                          extra=extra + self._link_tags("mailto:" + g["email"]))
            elif g["escaped"]:
                self._put(g["escaped"], block_tags, size, bold, italic, extra=extra)
            pos = m.end()
        if pos < len(text):
            self._put(text[pos:], block_tags, size, bold, italic, extra=extra)

    def _put(self, chunk, block_tags, size, bold=False, italic=False, mono=False, extra=()):
        if chunk:
            tags = tuple(block_tags) + (self._font_tag(size, bold, italic, mono),) + tuple(extra)
            self.text.insert("end", chunk, tags)

    def render(self, markdown):
        state = str(self.text.cget("state"))
        self.text.configure(state="normal")
        try:
            self._render(markdown)
        finally:
            self.text.configure(state=state)

    def _render(self, markdown):
        lines = (markdown or "").replace("\r\n", "\n").split("\n")
        para = []          # lignes du paragraphe courant
        quote = []
        s = self.base_size

        def flush_para():
            if para:
                # Retour à la ligne forcé : ligne terminée par 2 espaces.
                body = ""
                for i, ln in enumerate(para):
                    hard = ln.endswith("  ")
                    body += ln.strip() + ("\n" if hard and i < len(para) - 1 else " ")
                self._insert_inline(body.strip(), ("md_p",), s)
                self.text.insert("end", "\n", ("md_p",))
                para.clear()

        def flush_quote():
            if quote:
                parts = [" ".join(p) for p in _split_blank(quote)]
                for i, part in enumerate(parts):
                    self._insert_inline(part, ("md_quote",), s, italic=False)
                    self.text.insert("end", "\n" if i == len(parts) - 1 else "\n\n",
                                     ("md_quote",))
                self.text.insert("end", "\n", ("md_p",))
                quote.clear()

        i = 0
        while i < len(lines):
            line = lines[i]
            if _FENCE_RE.match(line):
                flush_para(); flush_quote()
                fence = _FENCE_RE.match(line).group(1)
                i += 1
                code = []
                while i < len(lines) and not lines[i].strip().startswith(fence):
                    code.append(lines[i])
                    i += 1
                self.text.insert("end", "\n".join(code) + "\n",
                                 ("md_codeblock", self._font_tag(s, mono=True)))
                self.text.insert("end", "\n", ("md_p",))
                i += 1
                continue
            q = _QUOTE_RE.match(line)
            if q:
                flush_para()
                quote.append(q.group(1))
                i += 1
                continue
            flush_quote()
            if not line.strip():
                flush_para()
                i += 1
                continue
            h = _HEADING_RE.match(line)
            if h:
                flush_para()
                level = len(h.group(1))
                size = {1: s + 6, 2: s + 4, 3: s + 2, 4: s + 1}.get(level, s)
                self._insert_inline(h.group(2), (f"md_h{level}",), size, bold=True)
                self.text.insert("end", "\n", (f"md_h{level}",))
                i += 1
                continue
            if _HR_RE.match(line):
                flush_para()
                self.text.insert("end", "─" * 60 + "\n", ("md_rule",))
                i += 1
                continue
            li = _LIST_RE.match(line)
            if li:
                flush_para()
                depth = len(li.group(1).replace("\t", "    ")) // 2
                marker = li.group(2)
                bullet = marker if marker[0].isdigit() else ("•", "◦", "▪")[min(depth, 2)]
                tag = self._list_tag(depth)
                body = li.group(3)
                # Lignes de continuation (indentées, non vides, pas un nouvel item).
                while (i + 1 < len(lines) and lines[i + 1].startswith((" ", "\t"))
                       and lines[i + 1].strip() and not _LIST_RE.match(lines[i + 1])):
                    i += 1
                    body += " " + lines[i].strip()
                self._put(bullet + "  ", (tag,), s, bold=marker[0].isdigit())
                self._insert_inline(body, (tag,), s)
                self.text.insert("end", "\n", (tag,))
                # Espace après la liste.
                nxt = lines[i + 1] if i + 1 < len(lines) else ""
                if not _LIST_RE.match(nxt):
                    self.text.insert("end", "\n", ("md_p",))
                i += 1
                continue
            para.append(line)
            i += 1
        flush_para()
        flush_quote()


def _split_blank(lines):
    out, cur = [], []
    for ln in lines:
        if ln.strip():
            cur.append(ln.strip())
        elif cur:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def render_markdown(text_widget, markdown, **kwargs):
    renderer = MarkdownRenderer(text_widget, **kwargs)
    renderer.render(markdown)
    return renderer
