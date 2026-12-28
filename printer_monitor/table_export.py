"""Exports tabulaires communs (Excel / CSV) : une information par colonne.

* Excel : en-tête en gras, figé, filtres automatiques, largeurs ajustées ;
  les nombres restent des nombres (tri / filtre / calculs possibles).
* CSV : séparateur « ; » et encodage UTF-8 avec BOM, comme l'export CSV du
  tableau principal : le fichier s'ouvre directement dans Excel (version
  française) avec une information par colonne et les accents corrects.
"""

import csv


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(header)
        for row in rows:
            writer.writerow(["" if v is None else v for v in row])


def write_xlsx(path, sheets):
    """``sheets`` : [(titre, en-tête, lignes)] ou [(titre, en-tête, lignes,
    {index de colonne: (couleur de fond, couleur du texte)})] pour colorer
    certaines cellules d'en-tête, ou encore [(…, fills, style)] où
    ``style(index de colonne, valeur)`` renvoie ``(fond, texte)`` pour colorer
    une cellule de données (ou None), éventuellement suivi d'un format de
    nombre : ``(fond, texte, format)``."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    fill_cache, font_cache = {}, {}
    center = Alignment(horizontal="center")
    for sheet in sheets:
        title, header, rows = sheet[:3]
        fills = sheet[3] if len(sheet) > 3 else {}
        style = sheet[4] if len(sheet) > 4 else None
        ws = wb.create_sheet(title[:31])
        ws.append(list(header))
        for r, row in enumerate(rows, start=2):
            ws.append(["" if v is None else v for v in row])
            if style is None:
                continue
            # Accès direct par numéro de ligne (ws[ws.max_row] recompte toute
            # la feuille à chaque ligne : export de 4 000 machines en 30 s).
            for i, value in enumerate(row):
                spec = style(i, value)
                if not spec:
                    continue
                cell = ws.cell(row=r, column=i + 1)
                bg, fg = (x.lstrip("#").upper() for x in spec[:2])
                if bg not in fill_cache:
                    fill_cache[bg] = PatternFill("solid", fgColor=bg)
                if fg not in font_cache:
                    font_cache[fg] = Font(bold=True, color=fg)
                cell.fill = fill_cache[bg]
                cell.font = font_cache[fg]
                cell.alignment = center
                if len(spec) > 2 and spec[2]:
                    cell.number_format = spec[2]
        for i, c in enumerate(ws[1]):
            bg_fg = (fills or {}).get(i)
            if bg_fg:
                bg, fg = (x.lstrip("#").upper() for x in bg_fg)
                c.fill = PatternFill("solid", fgColor=bg)
                c.font = Font(bold=True, color=fg)
            else:
                c.font = Font(bold=True)
        ws.freeze_panes = "A2"
        if ws.max_row > 1:
            ws.auto_filter.ref = ws.dimensions
        for col in ws.columns:
            width = max(len(str(c.value if c.value is not None else "")) for c in col)
            ws.column_dimensions[col[0].column_letter].width = min(60, max(10, width + 2))
    wb.save(path)


def ask_export_path(parent, title, base_name, prefer_csv=False):
    """Boîte « Enregistrer sous » proposant Excel ou CSV."""
    from tkinter import filedialog
    types = [("Classeur Excel", "*.xlsx"), ("CSV (séparateur point-virgule)", "*.csv")]
    if prefer_csv:
        types.reverse()
    ext = ".csv" if prefer_csv else ".xlsx"
    return filedialog.asksaveasfilename(
        parent=parent, title=title, defaultextension=ext, initialfile=base_name + ext,
        filetypes=types)
