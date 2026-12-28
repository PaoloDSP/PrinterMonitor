"""Point d'entrée du logiciel Printer Monitor."""

import sys
import tkinter as tk
from pathlib import Path

from .app import PrinterMonitorApp
from .window_state import setup_main_window, show_main_window

# Fichier d'icône Windows embarqué par le .spec (section ``datas``) et utilisé
# pour la fenêtre principale / la barre des tâches (sinon icône Tk générique).
APP_ICON = "PrinterMonitor.ico"


def _icon_candidates():
    """Retourne les emplacements possibles de l'icône de fenêtre.

    Même mécanisme que les autres ressources embarquées (splash.py, help.py) :
    - racine des ressources extraites par PyInstaller (``sys._MEIPASS``),
      où le .spec place l'icône déclarée dans ``datas`` ;
    - répertoire de l'exécutable (mode portable : icône éventuellement posée
      à côté du .exe, sinon sans effet) ;
    - racine du projet relativement à ce module (mode développement).
    """
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / APP_ICON)
    try:
        candidates.append(Path(sys.executable).resolve().parent / APP_ICON)
    except Exception:
        pass
    candidates.append(Path(__file__).resolve().parent.parent / APP_ICON)
    return candidates


def _apply_window_icon(root):
    """Applique l'icône Windows de l'application à la fenêtre principale.

    L'échec est silencieux : l'icône de l'exécutable (ressource Windows
    définie dans le .spec) reste alors utilisée par l'Explorateur.
    """
    for candidate in _icon_candidates():
        try:
            if candidate.is_file():
                root.iconbitmap(str(candidate))
                return True
        except Exception:
            continue
    return False


def main():
    root = tk.Tk()
    # Icône de fenêtre / barre des tâches : PrinterMonitor.ico (et non
    # l'icône générique Tk). Doit être fait avant de construire l'interface.
    _apply_window_icon(root)
    # Fenêtre masquée le temps de construire l'interface, pour éviter tout
    # flash de disposition au démarrage. Aucun écran de chargement séparé :
    # l'application démarre directement sur sa fenêtre principale, dont
    # l'identité (logo + nom + version) est intégrée au header.
    root.withdraw()
    app = PrinterMonitorApp(root)  # noqa: F841 (référence conservée)
    # Géométrie de démarrage : agrandie (adaptée à l'écran) au premier
    # lancement, puis écran / position / taille / état agrandi du dernier
    # usage — mémorisés dans printer_monitor_windows.json et validés contre
    # les écrans connectés. Taille minimale : tous les éléments restent
    # visibles et utilisables même sur un petit écran.
    maximize = setup_main_window(root, min_size=(760, 480))
    # On autorise le redimensionnement naturel de la fenêtre : le layout
    # (tableau, panneau Détails, barre d'outils) s'adapte grâce aux
    # gestionnaires de placement et à l'ajustement des colonnes.
    root.pack_propagate(True)

    show_main_window(root, maximize)
    root.mainloop()


if __name__ == "__main__":
    main()