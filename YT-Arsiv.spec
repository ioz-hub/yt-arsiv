# -*- mode: python ; coding: utf-8 -*-
# PyInstaller tanimi: YT-Arsiv.exe (arayuz).  Derlemek icin:  python derle.py
#   varsayilan : TEK DOSYA exe (her sey icine gomulu; acilista gecici klasore acilir)
#   --onedir   : klasor modu (YTARSIV_ONEDIR=1): daha hizli acilir ama yuzlerce dosya cikar
import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ONEDIR = os.environ.get("YTARSIV_ONEDIR") == "1"

# yt-dlp modulleri exe'nin icine (PYZ) gomulur; ayrica kaynak .py dosyalari DISARI cikarilmaz (eskiden ~1050 dosya).
yt_hidden = collect_submodules("yt_dlp") + collect_submodules("yt_dlp_ejs")
yt_datas = collect_data_files("yt_dlp", include_py_files=False) + collect_data_files("yt_dlp_ejs", include_py_files=False)
IKON = os.path.join("ikon", "yt-arsiv.ico")                       # exe simgesi (Gezgin / gorev cubugu) - ikon\ikon_uret.py uretir
gui_datas = yt_datas + [(IKON, "ikon")]                           # GUI penceresi simgesi: exe icine gomulur (sys._MEIPASS\ikon)

# Cekirdek (ytarsiv_cekirdek) adiyla yuklendigi icin PyInstaller onu kendisi bulamaz; ikisinin kullandigi moduller acikca belirtilir.
GIZLI = yt_hidden + [
    "ytarsiv_core", "ytarsiv_cekirdek", "sqlite3", "json", "shutil", "datetime", "time", "re", "pathlib", "difflib",
    "importlib.machinery", "tkinter", "tkinter.ttk", "tkinter.messagebox", "tkinter.simpledialog", "tkinter.filedialog",
]

gui = Analysis(["YT-Arsiv-GUI.pyw"], pathex=["."], binaries=[], datas=gui_datas,
               hiddenimports=GIZLI, noarchive=False)

if ONEDIR:
    gui_exe = EXE(PYZ(gui.pure), gui.scripts, [], exclude_binaries=True, name="YT-Arsiv", console=False, upx=False, icon=IKON)
    COLLECT(gui_exe, gui.binaries, gui.datas,
            name="YT-Arsiv", upx=False)
else:
    EXE(PYZ(gui.pure), gui.scripts, gui.binaries, gui.datas, [], name="YT-Arsiv", console=False, upx=False, icon=IKON)
