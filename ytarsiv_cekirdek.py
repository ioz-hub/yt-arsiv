"""YT-Arsiv core: paylasilan veri katmani + sync mantigi.

CLI (yt-arsiv.py) ve GUI (YT-Arsiv-GUI.pyw) bu modulu kullanir.
"""

import json
import re
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path

NUMBER_PREFIX_RE = re.compile(r"^\d{3}\s*-\s*")
REMOVED_SUBDIR = "_silinenler"
INCELEME_SUBDIR = "_inceleme"
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mkv", ".m4a", ".mp3", ".opus", ".ogg",
                    ".flac", ".wav", ".aac", ".wma", ".avi"}
MANUAL_URL_PREFIX = "manual://"
# YouTube ID: tam 11 karakter, [A-Za-z0-9_-]
VIDEOID_PATTERNS = [
    re.compile(r"\[([A-Za-z0-9_-]{11})\]"),          # [ID]   bizim format
    re.compile(r"\(([A-Za-z0-9_-]{11})\)"),          # (ID)
    re.compile(r"-([A-Za-z0-9_-]{11})$"),            # -ID    yt-dlp default
    re.compile(r"[_\s\.]([A-Za-z0-9_-]{11})$"),      # _ID, .ID, ' ID' sonda
    re.compile(r"^([A-Za-z0-9_-]{11})$"),            # tum dosya adi sadece ID
]
# Geriye uyumluluk
VIDEOID_RE = VIDEOID_PATTERNS[0]


def extract_video_id(stem: str) -> str | None:
    """Bir dosya adi (uzantisiz) icinden 11-karakter YouTube video ID'sini cikar.
    Coklu formati destekler: [ID], (ID), -ID, _ID, vb."""
    for pat in VIDEOID_PATTERNS:
        m = pat.search(stem)
        if m:
            return m.group(1)
    return None

try:
    from yt_dlp import YoutubeDL
except ImportError:
    YoutubeDL = None

# ROOT = scriptin oldugu klasor. Boylece tum YT-Arsiv klasorunu kopyala-yapistir
# yapip baska bir diske/yere tasiyabilirsin; kod da DB de seninle gelir.
# config.json varsa root_path override edilebilir (kod bir yerde, veri baska yerde).
SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = SCRIPT_DIR / "config.json"


def _load_root() -> Path:
    if CONFIG_FILE.exists():
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            rp = cfg.get("root_path")
            if rp:
                return Path(rp)
        except Exception:
            pass
    return SCRIPT_DIR


ROOT = _load_root()
DB_PATH = ROOT / "videos.db"
DOWNLOADS = ROOT / "downloads"
LOGS = ROOT / "logs"


def resolve_video_path(file_path: str | None) -> Path | None:
    """DB'deki goreceli yolu mutlak Path'e cevirir."""
    if not file_path:
        return None
    p = Path(file_path)
    return p if p.is_absolute() else DOWNLOADS / p


def relativize(p: Path) -> str:
    """Mutlak yolu DOWNLOADS'a gore goreceli yap. Disinda kalirsa mutlak birak."""
    try:
        return str(p.relative_to(DOWNLOADS))
    except ValueError:
        return str(p)

UNAVAILABLE_MARKERS = (
    "[Deleted video]",
    "[Private video]",
    "[Unavailable video]",
    "[Video unavailable]",
)


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def sanitize(name: str) -> str:
    name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in (name or "")).strip()
    return name or "playlist"


def is_unavailable(title: str) -> bool:
    return any(m in (title or "") for m in UNAVAILABLE_MARKERS)


def is_deletion_marker_title(title: str) -> bool:
    """Baslik SADECE bir silme markerina esitse True. ('[Deleted video]' gibi)
    Bu 'is_unavailable'dan daha katidir; gercek sarkilarin yanlislikla
    yakalanmasini engeller."""
    if not title:
        return False
    return title.strip() in UNAVAILABLE_MARKERS


def clean_title(t: str) -> str:
    """YouTube basliklarinda gizli karakterleri (NBSP, ZWSP, BOM) normal bosluga
    cevir ve ardisik boyutlari birlestir. Kullanici kopyalayinca dogru eslessin."""
    if not t:
        return ""
    # Yaygin 'gorunmez' karakterler
    t = (t.replace(" ", " ")   # NBSP
          .replace(" ", " ")   # narrow NBSP
          .replace(" ", " ")   # figure space
          .replace("​", "")    # zero-width space
          .replace("‌", "")    # ZWNJ
          .replace("‍", "")    # ZWJ
          .replace("﻿", ""))   # BOM
    # Ardisik herhangi bir boyut -> tek bosluk
    t = re.sub(r"\s+", " ", t).strip()
    return t


def init_db() -> sqlite3.Connection:
    ROOT.mkdir(parents=True, exist_ok=True)
    DOWNLOADS.mkdir(exist_ok=True)
    LOGS.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS playlists (
            id           INTEGER PRIMARY KEY,
            url          TEXT UNIQUE NOT NULL,
            alias        TEXT,
            title        TEXT,
            added_at     TEXT NOT NULL,
            last_checked TEXT
        );
        CREATE TABLE IF NOT EXISTS videos (
            video_id      TEXT NOT NULL,
            playlist_id   INTEGER NOT NULL,
            title         TEXT,
            uploader      TEXT,
            duration      INTEGER,
            url           TEXT,
            status        TEXT NOT NULL DEFAULT 'active',
            file_path     TEXT,
            first_seen    TEXT NOT NULL,
            last_seen     TEXT NOT NULL,
            downloaded_at TEXT,
            PRIMARY KEY (video_id, playlist_id)
        );
        CREATE TABLE IF NOT EXISTS events (
            id          INTEGER PRIMARY KEY,
            timestamp   TEXT NOT NULL,
            video_id    TEXT,
            playlist_id INTEGER,
            event_type  TEXT NOT NULL,
            details     TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status);
        CREATE INDEX IF NOT EXISTS idx_events_ts ON events(timestamp);
        """
    )
    # Migration: playlist_index sutunu (sonradan eklendi)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(videos)").fetchall()}
    if "playlist_index" not in cols:
        conn.execute("ALTER TABLE videos ADD COLUMN playlist_index INTEGER")
    if "size_approved" not in cols:
        conn.execute("ALTER TABLE videos ADD COLUMN size_approved INTEGER DEFAULT 0")

    # Migration: mevcut basliklari temizle (NBSP, fazla bosluk vb.)
    title_rows = conn.execute(
        "SELECT video_id, playlist_id, title FROM videos WHERE title IS NOT NULL AND title != ''"
    ).fetchall()
    n_cleaned = 0
    for tr in title_rows:
        cleaned = clean_title(tr["title"])
        if cleaned != tr["title"]:
            conn.execute(
                "UPDATE videos SET title=? WHERE video_id=? AND playlist_id=?",
                (cleaned, tr["video_id"], tr["playlist_id"]),
            )
            n_cleaned += 1
    if n_cleaned:
        conn.commit()
        # Tek-seferlik bilgilendirme; tekrar calistirsa zaten 0 olur.

    # Migration: mutlak file_path'leri goreceli (DOWNLOADS'a gore) hale getir.
    # Boylece klasor tasinsa bile yollar gecerli kalir.
    rows = conn.execute(
        "SELECT video_id, playlist_id, file_path FROM videos WHERE file_path IS NOT NULL"
    ).fetchall()
    for r in rows:
        old = r["file_path"]
        p = Path(old)
        if not p.is_absolute():
            continue  # zaten goreceli
        new_rel = None
        # Once mevcut DOWNLOADS altinda mi diye dene
        try:
            new_rel = str(p.relative_to(DOWNLOADS))
        except ValueError:
            # Disk degisikligi olabilir: yol icindeki 'downloads' parcasindan sonrasini al
            parts = p.parts
            for i, part in enumerate(parts):
                if part.lower() == "downloads":
                    if i + 1 < len(parts):
                        new_rel = str(Path(*parts[i + 1:]))
                    break
        if new_rel and new_rel != old:
            conn.execute(
                "UPDATE videos SET file_path=? WHERE video_id=? AND playlist_id=?",
                (new_rel, r["video_id"], r["playlist_id"]),
            )
    conn.commit()
    return conn


def _move_files_with_sidecars(src_video: Path, target_dir: Path) -> Path:
    """src_video ve tum yan dosyalarini (ayni stem) target_dir altina tasir.
    Yeni video dosyasi yolunu doner (basari yoksa eskisini)."""
    if not src_video.exists():
        return src_video
    target_dir.mkdir(parents=True, exist_ok=True)
    parent = src_video.parent
    stem = src_video.stem
    new_video_path = src_video
    for f in sorted(parent.iterdir()):
        if not f.is_file():
            continue
        if f.stem == stem:
            rest = f.suffix
        elif f.name.startswith(stem + "."):
            rest = f.name[len(stem):]
        else:
            continue
        target = target_dir / (stem + rest)
        if target.exists() and target.resolve() != f.resolve():
            continue  # cakisma -> dokunma
        try:
            f.rename(target)
            if f.resolve() == src_video.resolve() or f == src_video:
                new_video_path = target
        except OSError:
            pass
    return new_video_path


def move_to_removed(abs_video_path: Path) -> Path:
    """Videoyu playlist klasorunden _silinenler/ alt klasorune tasir."""
    if not abs_video_path.exists():
        return abs_video_path
    if abs_video_path.parent.name == REMOVED_SUBDIR:
        return abs_video_path
    return _move_files_with_sidecars(abs_video_path, abs_video_path.parent / REMOVED_SUBDIR)


def move_back_from_removed(abs_video_path: Path) -> Path:
    """_silinenler/ icindeki videoyu ana playlist klasorune geri tasir."""
    if not abs_video_path.exists():
        return abs_video_path
    if abs_video_path.parent.name != REMOVED_SUBDIR:
        return abs_video_path
    return _move_files_with_sidecars(abs_video_path, abs_video_path.parent.parent)


def renumber_video_files(old_video_path: Path, new_index: int) -> Path:
    """Bir videonun tum yan dosyalarini (.mp4/.info.json/.webp vb.) yeniden adlandirir.
    Mevcut '001 - ' prefiksini soker, yenisini ekler. Yeni video dosyasi yolunu doner."""
    if not old_video_path.exists():
        return old_video_path
    old_stem = old_video_path.stem
    parent = old_video_path.parent
    new_stem_base = NUMBER_PREFIX_RE.sub("", old_stem)
    new_stem = f"{new_index:03d} - {new_stem_base}"
    if new_stem == old_stem:
        return old_video_path

    new_video_path = old_video_path
    for f in sorted(parent.iterdir()):
        if not f.is_file():
            continue
        # Tum yan dosyalar ayni stem'le baslar (foo.mp4, foo.info.json, foo.webp)
        if f.stem == old_stem:
            rest = f.suffix
        elif f.name.startswith(old_stem + "."):
            rest = f.name[len(old_stem):]
        else:
            continue
        target = parent / (new_stem + rest)
        if target.exists() and target != f:
            continue  # uzerine yazma
        try:
            f.rename(target)
            if f == old_video_path:
                new_video_path = target
        except OSError:
            pass
    return new_video_path


def log_event(conn, event_type, video_id=None, playlist_id=None, details=None):
    conn.execute(
        "INSERT INTO events(timestamp, video_id, playlist_id, event_type, details) VALUES (?,?,?,?,?)",
        (now_iso(), video_id, playlist_id, event_type, details),
    )


# ---------------- Playlist yonetimi ----------------

def add_playlist(conn, url: str, alias: str = "") -> tuple[int | None, str | None]:
    url = url.strip()
    if not url:
        return None, "URL bos olamaz"
    try:
        cur = conn.execute(
            "INSERT INTO playlists(url, alias, added_at) VALUES (?,?,?)",
            (url, alias or "", now_iso()),
        )
        conn.commit()
        return cur.lastrowid, None
    except sqlite3.IntegrityError:
        return None, "Bu playlist zaten kayitli"


def delete_playlist(conn, playlist_id: int, delete_files: bool = False) -> None:
    if delete_files:
        rows = conn.execute(
            "SELECT file_path FROM videos WHERE playlist_id=? AND file_path IS NOT NULL",
            (playlist_id,),
        ).fetchall()
        for r in rows:
            try:
                p = resolve_video_path(r["file_path"])
                if p and p.exists():
                    p.unlink()
            except Exception:
                pass
    conn.execute("DELETE FROM videos WHERE playlist_id=?", (playlist_id,))
    conn.execute("DELETE FROM events WHERE playlist_id=?", (playlist_id,))
    conn.execute("DELETE FROM playlists WHERE id=?", (playlist_id,))
    conn.commit()


def list_playlists(conn, include_manual: bool = False) -> list[dict]:
    where = "" if include_manual else f"WHERE p.url NOT LIKE '{MANUAL_URL_PREFIX}%'"
    rows = conn.execute(
        f"""SELECT p.id, p.url, p.alias, p.title, p.last_checked,
                  (SELECT COUNT(*) FROM videos v WHERE v.playlist_id=p.id AND v.status='active') AS active,
                  (SELECT COUNT(*) FROM videos v WHERE v.playlist_id=p.id AND v.status='unavailable') AS unavailable,
                  (SELECT COUNT(*) FROM videos v WHERE v.playlist_id=p.id AND v.status='removed_from_playlist') AS removed,
                  (SELECT COUNT(*) FROM videos v WHERE v.playlist_id=p.id AND v.file_path IS NOT NULL) AS downloaded
           FROM playlists p {where} ORDER BY p.id"""
    ).fetchall()
    return [dict(r) for r in rows]


def get_lost_videos(conn, only_without_file: bool = False) -> list[dict]:
    """Kayip videolar: status != 'active' VE 'user_deleted' degil
    (kullanici elle sildigini yeniden gostermeyiz)."""
    rows = conn.execute(
        """SELECT v.video_id, v.title, v.status, v.uploader, v.file_path, v.last_seen,
                  v.url, p.id AS playlist_id, p.alias AS playlist_alias, p.title AS playlist_title
           FROM videos v JOIN playlists p ON p.id=v.playlist_id
           WHERE v.status NOT IN ('active', 'user_deleted')
           ORDER BY v.status, v.last_seen DESC"""
    ).fetchall()

    # Bu video_id'ler bir yerde 'active' ise gercek anlamda kayip degildir, hariç tut
    active_ids = {r["video_id"] for r in conn.execute(
        "SELECT DISTINCT video_id FROM videos WHERE status='active'"
    ).fetchall()}

    groups: dict[str, dict] = {}
    for r in rows:
        vid = r["video_id"]
        if vid in active_ids:
            continue
        if vid not in groups:
            groups[vid] = {
                "video_id": vid,
                "title": r["title"],
                "uploader": r["uploader"],
                "url": r["url"],
                "last_seen": r["last_seen"],
                "instances": [],
            }
        groups[vid]["instances"].append({
            "playlist_id": r["playlist_id"],
            "playlist_alias": r["playlist_alias"],
            "playlist_title": r["playlist_title"],
            "status": r["status"],
            "file_path": r["file_path"],
        })
        # En guncel last_seen
        if (r["last_seen"] or "") > (groups[vid]["last_seen"] or ""):
            groups[vid]["last_seen"] = r["last_seen"]
        # Title bir kayitta yoksa diger kayittan al
        if not groups[vid]["title"] and r["title"]:
            groups[vid]["title"] = r["title"]

    result = []
    for vid, g in groups.items():
        # En iyi file_path: once gercekten varolan, sonra DB'de yazili olan
        best_file = None
        for inst in g["instances"]:
            fp = inst["file_path"]
            if fp:
                abs_p = resolve_video_path(fp)
                if abs_p and abs_p.exists():
                    best_file = fp
                    break
        if not best_file:
            for inst in g["instances"]:
                if inst["file_path"]:
                    best_file = inst["file_path"]
                    break
        g["file_path"] = best_file
        # Hangi playlist'lerden silindi (gosterim icin birlestirilmis)
        names = [inst["playlist_alias"] or inst["playlist_title"] or f"#{inst['playlist_id']}"
                 for inst in g["instances"]]
        g["playlist_alias"] = ", ".join(names)
        g["playlist_title"] = None
        g["playlist_id"] = g["instances"][0]["playlist_id"]
        g["playlist_count"] = len(g["instances"])
        # Statu: hepsi unavailable mi yoksa removed mi karisik mi
        all_statuses = {inst["status"] for inst in g["instances"]}
        if len(all_statuses) == 1:
            g["status"] = next(iter(all_statuses))
        else:
            g["status"] = "removed_from_playlist"  # genel sayalim
        result.append(g)

    if only_without_file:
        result = [
            r for r in result
            if not (r["file_path"] and (resolve_video_path(r["file_path"]) or Path("/__nope__")).exists())
        ]
    return result


def search_videos(conn, query: str) -> list[dict]:
    """Tum alanlarda arama: title, video_id, url, uploader, file_path, playlist isimleri.
    YouTube link'i verilirse otomatik video_id cikarir."""
    query = (query or "").strip()
    if not query:
        return []

    # YouTube URL'sinden veya cikplak ID'den video_id cikar
    vid = None
    m = re.search(r"(?:v=|youtu\.be/|/embed/|/shorts/|/v/)([A-Za-z0-9_-]{11})", query)
    if m:
        vid = m.group(1)
    elif re.fullmatch(r"[A-Za-z0-9_-]{11}", query):
        vid = query

    if vid:
        rows = conn.execute(
            """SELECT v.*, p.alias AS playlist_alias, p.title AS playlist_title, p.url AS playlist_url
               FROM videos v JOIN playlists p ON p.id=v.playlist_id
               WHERE v.video_id=? ORDER BY p.id""",
            (vid,),
        ).fetchall()
        return [dict(r) for r in rows]

    like = f"%{query}%"
    rows = conn.execute(
        """SELECT v.*, p.alias AS playlist_alias, p.title AS playlist_title, p.url AS playlist_url
           FROM videos v JOIN playlists p ON p.id=v.playlist_id
           WHERE v.title    LIKE ?
              OR v.uploader LIKE ?
              OR v.url      LIKE ?
              OR v.video_id LIKE ?
              OR v.file_path LIKE ?
              OR p.alias    LIKE ?
              OR p.title    LIKE ?
           ORDER BY v.title""",
        (like,) * 7,
    ).fetchall()
    return [dict(r) for r in rows]


# ---------------- Ayni sarki tespit ----------------

# Baslik temizleme - YouTube muzik videolari icin tipik suslemeleri at
_DECORATION_RE = re.compile(r"[\(\[\{][^)\]\}]*[\)\]\}]")  # (Official Video), [HD] gibi
_FEAT_RE = re.compile(r"\b(feat|ft|featuring|with)\.?\s+[^\-\|]+?(?=[\-\|]|$)", re.IGNORECASE)
_OFFICIAL_RE = re.compile(
    r"\b(official|lyric|lyrics|hd|hq|4k|audio|video|music|live|remix|cover|"
    r"version|extended|remastered|teaser|trailer|m\s*/?\s*v|mv)\b",
    re.IGNORECASE,
)
_PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_WS_RE = re.compile(r"\s+")


def normalize_title(t: str) -> str:
    """Iki baslik 'ayni sarki' mi diye karsilastirilabilsin diye agresif normalizasyon."""
    if not t:
        return ""
    s = t.lower()
    s = _DECORATION_RE.sub(" ", s)        # parantezli/koseli kismi at
    s = _FEAT_RE.sub(" ", s)              # feat./ft. kismi at
    s = _OFFICIAL_RE.sub(" ", s)          # cilavuz kelimeleri at
    s = _PUNCT_RE.sub(" ", s)             # noktalama -> bosluk
    s = _WS_RE.sub(" ", s).strip()
    return s


def find_duplicates(conn, include_inactive: bool = False) -> dict:
    """Iki kategori doner:
       'exact'  : ayni video_id'nin birden fazla playliste eklenmesi
       'fuzzy'  : normalize edilmis basliklar ayni olan farkli video_id'ler

    include_inactive=False (varsayilan): sadece 'active' kayitlar sayilir.
    ISTISNA: video bir manuel koleksiyonda mevcutsa, o videonun TUM kayitlari
    (silinmis YouTube kayitlari dahil) duplicate analizine alinir.
    """
    all_videos = conn.execute(
        """SELECT v.video_id, v.title, v.status, v.file_path, v.playlist_index, v.uploader,
                  v.duration,
                  p.id AS playlist_id, p.alias AS playlist_alias, p.title AS playlist_title,
                  p.url AS playlist_url
           FROM videos v JOIN playlists p ON p.id = v.playlist_id
           WHERE v.title IS NOT NULL AND v.title != ''"""
    ).fetchall()
    if not include_inactive:
        # Manuel koleksiyonda yer alan video_id'leri bul - bunlar her zaman tam dahil
        manual_vids = {
            r["video_id"] for r in conn.execute(
                f"""SELECT DISTINCT v.video_id FROM videos v
                    JOIN playlists p ON p.id=v.playlist_id
                    WHERE p.url LIKE '{MANUAL_URL_PREFIX}%'"""
            ).fetchall()
        }
        all_videos = [
            r for r in all_videos
            if r["status"] == "active" or r["video_id"] in manual_vids
        ]

    # Exact: ayni video_id birden cok kayitta
    by_vid = {}
    for r in all_videos:
        by_vid.setdefault(r["video_id"], []).append(dict(r))
    exact = {vid: items for vid, items in by_vid.items() if len(items) > 1}

    # Fuzzy: normalize edilmis baslik
    by_norm = {}
    for r in all_videos:
        norm = normalize_title(r["title"])
        if len(norm) < 4:
            continue
        by_norm.setdefault(norm, []).append(dict(r))

    fuzzy = {}
    for norm, items in by_norm.items():
        unique_vids = {it["video_id"] for it in items}
        if len(unique_vids) > 1:
            fuzzy[norm] = items

    # DISK-LEVEL: ayni video_id'nin downloads/ altinda birden fazla dosyasi olabilir
    # (orn. manuel koleksiyonda ayni sarki 2 kez konmus). DB'de tek kayit gorunse de
    # diskteki gercek tekrari yakalayalim.
    disk_groups: dict[str, list[Path]] = {}
    if DOWNLOADS.exists():
        for f in DOWNLOADS.rglob("*"):
            if not f.is_file() or f.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            vid = extract_video_id(f.stem)
            if not vid:
                continue
            disk_groups.setdefault(vid, []).append(f)
    disk_dupes = {}
    for vid, paths in disk_groups.items():
        if len(paths) < 2:
            continue
        # Bu vid icin DB metadata'sini bul
        meta_row = conn.execute(
            """SELECT v.title, v.uploader, p.alias AS playlist_alias, p.title AS playlist_title
               FROM videos v JOIN playlists p ON p.id=v.playlist_id
               WHERE v.video_id=? LIMIT 1""",
            (vid,),
        ).fetchone()
        title = (meta_row["title"] if meta_row else None) or "(baslik yok)"
        uploader = (meta_row["uploader"] if meta_row else None) or ""
        disk_dupes[vid] = {
            "title": title,
            "uploader": uploader,
            "paths": [str(p) for p in paths],
            "relative_paths": [relativize(p) for p in paths],
        }

    # DISK-ORPHANS: dosya playlist klasorunde duruyor ama DB'de o playlist icin kaydi yok
    folder_to_pids = {}
    for pr in conn.execute(
        "SELECT id, alias, title, url FROM playlists WHERE url NOT LIKE ?",
        (f"{MANUAL_URL_PREFIX}%",),
    ).fetchall():
        folder_name = sanitize(pr["alias"] or pr["title"] or f"playlist_{pr['id']}")
        folder_to_pids.setdefault(folder_name, []).append(pr["id"])
    known_pairs = {
        (r["playlist_id"], r["video_id"])
        for r in conn.execute("SELECT playlist_id, video_id FROM videos").fetchall()
    }
    disk_orphans = {}
    if DOWNLOADS.exists():
        for f in DOWNLOADS.rglob("*"):
            if not f.is_file() or f.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            if INCELEME_SUBDIR in f.parts:
                continue
            try:
                rel_parts = f.relative_to(DOWNLOADS).parts
            except ValueError:
                continue
            if len(rel_parts) < 2:
                continue
            pids = folder_to_pids.get(rel_parts[0], [])
            vid = extract_video_id(f.stem)
            if not vid or not pids:
                continue
            if any((pid, vid) in known_pairs for pid in pids):
                continue
            _, _, file_title = _extract_meta_from_filename(f.stem)
            item = disk_orphans.setdefault(vid, {
                "title": file_title or f.stem,
                "paths": [],
                "relative_paths": [],
            })
            item["paths"].append(str(f))
            item["relative_paths"].append(relativize(f))

    return {"exact": exact, "fuzzy": fuzzy, "disk_dupes": disk_dupes, "disk_orphans": disk_orphans}


def is_manual_collection(url: str | None) -> bool:
    return bool(url) and url.startswith(MANUAL_URL_PREFIX)


def _extract_meta_from_filename(filename_stem: str) -> tuple[str | None, int | None, str]:
    """'001 - Foo Bar [abc123XXXXX]' -> (video_id, playlist_index, clean_title)"""
    vid = extract_video_id(filename_stem)
    # Indeks
    idx = None
    if NUMBER_PREFIX_RE.match(filename_stem):
        try:
            idx = int(filename_stem[:3])
        except ValueError:
            idx = None
    # Baslik: prefix ve [ID] cikar
    title = NUMBER_PREFIX_RE.sub("", filename_stem)
    title = VIDEOID_RE.sub("", title).strip()
    title = re.sub(r"\s+", " ", title).strip(" -")
    return vid, idx, title


def sync_manual_collections(conn, log=print) -> dict:
    """downloads/ altinda '_' ile baslayan top-level klasorleri tarayip
    her birini bir 'manuel koleksiyon' playlist'i olarak DB'ye yazar.
    Klasor: '_Favoriler' -> alias='Favoriler', url='manual://Favoriler'.
    Icindeki dosyalarin filename'inden video_id'yi cikartip metadata'yi
    diger playlistlerden kopyalar.

    Temizlik:
    - Klasor diskten silinmisse: koleksiyon ve tum videolari DB'den silinir.
    - Klasor duruyor ama icindeki dosyalar yoksa: o video kayitlari silinir."""
    summary = {
        "collections": 0, "new_files": 0, "matched_from_db": 0, "from_removed": 0,
        "deleted_collections": 0, "deleted_videos": 0,
    }
    if not DOWNLOADS.exists():
        return summary

    # 1) Diskten kaybolmus koleksiyonlari DB'den temizle
    existing_collections = conn.execute(
        f"SELECT id, alias, url FROM playlists WHERE url LIKE '{MANUAL_URL_PREFIX}%'"
    ).fetchall()
    for ec in existing_collections:
        folder_name = ec["url"][len(MANUAL_URL_PREFIX):]
        folder = DOWNLOADS / f"_{folder_name}"
        if folder.exists() and folder.is_dir():
            continue
        # Klasor yok -> DB'den temizle
        n_videos = conn.execute(
            "SELECT COUNT(*) FROM videos WHERE playlist_id=?", (ec["id"],)
        ).fetchone()[0]
        conn.execute("DELETE FROM videos    WHERE playlist_id=?", (ec["id"],))
        conn.execute("DELETE FROM events    WHERE playlist_id=?", (ec["id"],))
        conn.execute("DELETE FROM playlists WHERE id=?",          (ec["id"],))
        summary["deleted_collections"] += 1
        log(f"[X] Manuel koleksiyon DB'den silindi (klasor yok): {folder_name} ({n_videos} video)")
    conn.commit()

    for sub in sorted(DOWNLOADS.iterdir()):
        if not sub.is_dir() or not sub.name.startswith("_"):
            continue
        if sub.name in (REMOVED_SUBDIR,):  # guvenlik
            continue
        coll_name = sub.name[1:].strip()
        if not coll_name:
            continue

        url = f"{MANUAL_URL_PREFIX}{coll_name}"
        existing = conn.execute("SELECT id FROM playlists WHERE url=?", (url,)).fetchone()
        if existing:
            pid = existing["id"]
        else:
            cur = conn.execute(
                "INSERT INTO playlists(url, alias, title, added_at) VALUES (?,?,?,?)",
                (url, coll_name, coll_name, now_iso()),
            )
            pid = cur.lastrowid
            log(f"[+] Manuel koleksiyon olusturuldu: {coll_name} (id={pid})")
        summary["collections"] += 1
        conn.execute(
            "UPDATE playlists SET last_checked=? WHERE id=?", (now_iso(), pid)
        )

        seen_in_this = set()
        # Klasordeki video dosyalarini tara (alt klasorler dahil degil)
        for f in sorted(sub.iterdir()):
            if not f.is_file() or f.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            vid, idx, title_from_file = _extract_meta_from_filename(f.stem)
            if not vid:
                log(f"  [?] video_id cikarilamadi, atlandi: {f.name}")
                continue
            seen_in_this.add(vid)
            rel_path = relativize(f)

            existing_row = conn.execute(
                "SELECT video_id, file_path, title FROM videos WHERE video_id=? AND playlist_id=?",
                (vid, pid),
            ).fetchone()
            if existing_row:
                # file_path'i tazele (dosya tasinmis olabilir)
                if existing_row["file_path"] != rel_path:
                    conn.execute(
                        "UPDATE videos SET file_path=?, last_seen=? WHERE video_id=? AND playlist_id=?",
                        (rel_path, now_iso(), vid, pid),
                    )
                # Mevcut title bir silme markeri ise dosya adindan duzelt
                cur_title = existing_row["title"] if "title" in existing_row.keys() else None
                if cur_title is None:
                    cur_title = conn.execute(
                        "SELECT title FROM videos WHERE video_id=? AND playlist_id=?",
                        (vid, pid),
                    ).fetchone()["title"]
                if is_deletion_marker_title(cur_title or "") and title_from_file:
                    conn.execute(
                        "UPDATE videos SET title=? WHERE video_id=? AND playlist_id=?",
                        (title_from_file, vid, pid),
                    )
                    log(f"  [v] title duzeltildi (marker -> dosya adi): {title_from_file[:50]}")
                continue

            # Yeni kayit. Baska playlistlerden metadata kopyala (ama silme markerlarini reddet)
            meta_row = conn.execute(
                """SELECT title, uploader, duration, url
                   FROM videos
                   WHERE video_id=? AND title IS NOT NULL AND title != ''
                   ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'unavailable' THEN 1 ELSE 2 END,
                            last_seen DESC
                   LIMIT 1""",
                (vid,),
            ).fetchone()
            if meta_row:
                db_title = clean_title(meta_row["title"])
                # Silme markeri ise dosya adina dus
                if is_deletion_marker_title(db_title):
                    db_title = ""
                title = db_title or title_from_file or "(filename'den)"
                uploader = meta_row["uploader"]
                duration = meta_row["duration"]
                vurl = meta_row["url"] or f"https://www.youtube.com/watch?v={vid}"
                summary["matched_from_db"] += 1
            else:
                title = title_from_file or "(filename'den)"
                uploader = None
                duration = None
                vurl = f"https://www.youtube.com/watch?v={vid}"

            conn.execute(
                """INSERT INTO videos
                   (video_id, playlist_id, title, uploader, duration, url, status,
                    file_path, first_seen, last_seen, downloaded_at, playlist_index)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (vid, pid, title, uploader, duration, vurl, "active",
                 rel_path, now_iso(), now_iso(), now_iso(), idx),
            )

            # Daha onceden baska bir yerde silinmis olup olmadigini tespit et
            removed_elsewhere = conn.execute(
                """SELECT p.alias, p.title FROM videos v JOIN playlists p ON p.id=v.playlist_id
                   WHERE v.video_id=? AND v.playlist_id != ?
                   AND v.status='removed_from_playlist' LIMIT 1""",
                (vid, pid),
            ).fetchone()
            if removed_elsewhere:
                src = removed_elsewhere["alias"] or removed_elsewhere["title"] or "?"
                log_event(conn, "transferred_from_removed", vid, pid,
                          f"'{src}' playlist'inden manuel koleksiyon '{coll_name}'e tasindi: {f.name}")
                summary["from_removed"] += 1
                log(f"  [<] silinenden aktarildi ({src} -> {coll_name}): {title[:50]}")
            else:
                log_event(conn, "added_to_manual_collection", vid, pid, f"file={f.name}")

            summary["new_files"] += 1

        # Klasorde olmayan DB kayitlarini sil
        db_videos = conn.execute(
            "SELECT video_id, title FROM videos WHERE playlist_id=?", (pid,)
        ).fetchall()
        for dv in db_videos:
            if dv["video_id"] not in seen_in_this:
                conn.execute(
                    "DELETE FROM videos WHERE video_id=? AND playlist_id=?",
                    (dv["video_id"], pid),
                )
                summary["deleted_videos"] += 1
                log(f"  [x] kaldirildi (klasorde yok): {(dv['title'] or '')[:50]} ({dv['video_id']})")

        conn.commit()
    return summary


def scan_and_relink_files(conn, log=print) -> dict:
    """downloads/ altinda recursive tarama:
       1) Dosya yolu gecersiz olan DB kayitlarini diskteki dosyalarla otomatik eslestir.
       2) Statu duzeltme: 'removed_from_playlist'/'user_deleted'/'unavailable' bir kayit
          icin diskte DOSYA VARSA ve _silinenler/ icinde DEGILSE -> 'active'e cevir.
          Sebep: kullanici dosyayi tutuyor; 'silinmis' gibi gostermek yaniltici."""
    summary = {"scanned_files": 0, "relinked": 0, "no_match": 0,
               "status_reset": 0, "title_fixed": 0}
    if not DOWNLOADS.exists():
        return summary

    # 1) Disk'teki tum video dosyalarini topla (video_id -> Path)
    disk_index: dict[str, Path] = {}
    for f in DOWNLOADS.rglob("*"):
        if not f.is_file() or f.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        summary["scanned_files"] += 1
        vid = extract_video_id(f.stem)
        if not vid:
            continue
        if vid not in disk_index:
            disk_index[vid] = f
        else:
            cur = disk_index[vid]
            cur_is_removed = REMOVED_SUBDIR in cur.parts
            new_is_removed = REMOVED_SUBDIR in f.parts
            if cur_is_removed and not new_is_removed:
                disk_index[vid] = f

    # 2) DB taramasi: file_path duzelt + status duzelt
    rows = conn.execute(
        "SELECT video_id, playlist_id, file_path, title, status FROM videos"
    ).fetchall()
    for r in rows:
        vid = r["video_id"]
        pid = r["playlist_id"]
        fp = r["file_path"]
        status = r["status"]

        abs_p = resolve_video_path(fp) if fp else None
        file_ok = bool(abs_p) and abs_p.exists()

        # 2a) Dosya yok ama diskte bulunabiliyorsa relink
        if not file_ok:
            found = disk_index.get(vid)
            if not found:
                summary["no_match"] += 1
                continue
            rel = relativize(found)
            conn.execute(
                "UPDATE videos SET file_path=? WHERE video_id=? AND playlist_id=?",
                (rel, vid, pid),
            )
            log_event(conn, "file_relinked", vid, pid, rel)
            log(f"  [+] dosya bulundu: {(r['title'] or '')[:50]} -> {rel}")
            summary["relinked"] += 1
            abs_p = found
            file_ok = True

        # 2b) Statu duzeltme: silinmis isaretli ama dosya var ve _silinenler/ disindaysa -> active
        if file_ok and status in ("removed_from_playlist", "user_deleted", "unavailable"):
            in_silinenler = REMOVED_SUBDIR in abs_p.parts
            if not in_silinenler:
                conn.execute(
                    "UPDATE videos SET status='active' WHERE video_id=? AND playlist_id=?",
                    (vid, pid),
                )
                log_event(conn, "status_reset_file_present", vid, pid,
                          f"old_status={status}, file={relativize(abs_p)}")
                log(f"  [v] status duzeltildi ({status} -> active, dosya var): "
                    f"{(r['title'] or '')[:50]}")
                summary["status_reset"] += 1

        # 2c) Title duzeltme: title bir silme markeri ([Deleted video] vb.) ve dosya var
        # ise dosya adindan turetilen baslikla degistir.
        if file_ok and is_deletion_marker_title(r["title"] or ""):
            _, _, file_title = _extract_meta_from_filename(abs_p.stem)
            if file_title:
                conn.execute(
                    "UPDATE videos SET title=? WHERE video_id=? AND playlist_id=?",
                    (file_title, vid, pid),
                )
                log_event(conn, "title_corrected_from_filename", vid, pid,
                          f"old='{r['title']}', new='{file_title[:60]}'")
                log(f"  [v] title duzeltildi (marker -> dosya adi): {file_title[:50]}")
                summary["title_fixed"] += 1

    conn.commit()
    return summary


def reconcile_download_folders(conn, log=print) -> dict:
    """Playlist klasorlerini DB ile karsilastirir, orphan ve cift dosyalari ayiklar.

DB'de karsiligi olmayan medya dosyalari silinmez; playlist klasorundeki
_silinenler/ altina tasinir. Ayni playlist klasorunde ayni video ID'sinin
birden fazla kopyasi varsa DB'nin gosterdigi dosya korunur, digerleri tasinir.
"""
    summary = {"scanned": 0, "orphans": 0, "duplicates": 0, "relocated": 0, "errors": 0}
    if not DOWNLOADS.exists():
        return summary

    playlist_rows = conn.execute(
        "SELECT id, alias, title, url FROM playlists WHERE url NOT LIKE ?",
        (f"{MANUAL_URL_PREFIX}%",),
    ).fetchall()
    folders = {}
    for row in playlist_rows:
        folder_name = sanitize(row["alias"] or row["title"] or f"playlist_{row['id']}")
        folders.setdefault(folder_name, []).append(row)

    active_rows = conn.execute(
        """SELECT v.video_id, v.playlist_id, v.file_path, v.playlist_index,
                  p.alias, p.title, p.url
           FROM videos v JOIN playlists p ON p.id=v.playlist_id
           WHERE v.status='active' AND v.file_path IS NOT NULL
             AND p.url NOT LIKE ?""",
        (f"{MANUAL_URL_PREFIX}%",),
    ).fetchall()
    for row in active_rows:
        source = resolve_video_path(row["file_path"])
        folder_name = sanitize(row["alias"] or row["title"] or f"playlist_{row['playlist_id']}")
        dest = DOWNLOADS / folder_name
        if not source or not source.exists() or not source.is_file() or not dest.exists():
            continue
        try:
            if source.relative_to(DOWNLOADS).parts[0] == dest.name:
                continue
        except (ValueError, OSError):
            continue
        try:
            refs = conn.execute(
                """SELECT COUNT(*) AS n FROM videos
                   WHERE video_id=? AND status='active'
                     AND NOT (playlist_id=? AND file_path=?)""",
                (row["video_id"], row["playlist_id"], row["file_path"]),
            ).fetchone()["n"]
            target = next((f for f in dest.iterdir()
                           if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS
                           and extract_video_id(f.stem) == row["video_id"]), None)
            if target is None and source.parent.name == REMOVED_SUBDIR and refs == 0:
                target = _move_files_with_sidecars(source, dest)
                if row["playlist_index"]:
                    target = renumber_video_files(target, row["playlist_index"])
            elif target is None:
                target = materialize_existing_video(source, dest, row["playlist_index"])
            if target.exists() and target != source:
                new_rel = relativize(target)
                conn.execute(
                    "UPDATE videos SET file_path=? WHERE video_id=? AND playlist_id=?",
                    (new_rel, row["video_id"], row["playlist_id"]),
                )
                summary["relocated"] += 1
                log(f"  [>] aktif dosya kendi playlist klasorune alindi: {target.name}")
        except Exception as e:
            summary["errors"] += 1
            log(f"  [!] aktif dosya klasor duzeltilemedi ({row['video_id']}): {e}")
    for folder in sorted(DOWNLOADS.iterdir()):
        if not folder.is_dir() or folder.name.startswith("_"):
            continue
        playlist_matches = folders.get(folder.name, [])
        if not playlist_matches:
            continue
        # Ayni adda birden fazla playlist varsa ilk kayit esas alinir
        playlist = playlist_matches[0]
        pid = playlist["id"]
        db_rows = conn.execute(
            "SELECT video_id, file_path FROM videos WHERE playlist_id=?", (pid,)
        ).fetchall()
        by_id = {}
        for row in db_rows:
            by_id.setdefault(row["video_id"], []).append(row)

        files_by_id = {}
        for f in folder.iterdir():
            if not f.is_file() or f.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            summary["scanned"] += 1
            vid = extract_video_id(f.stem)
            if vid:
                files_by_id.setdefault(vid, []).append(f)

        for vid, files in files_by_id.items():
            rows = by_id.get(vid, [])
            if not rows:
                for f in files:
                    try:
                        moved = move_to_removed(f)
                        if moved != f:
                            summary["orphans"] += 1
                            log(f"  [x] DB disi dosya _silinenler/'e tasindi: {f.name}")
                    except OSError as e:
                        summary["errors"] += 1
                        log(f"  [!] orphan tasinamadi ({f.name}): {e}")
                continue

            referenced = {
                str(Path(row["file_path"])).replace("/", "\\")
                for row in rows if row["file_path"]
            }
            keep = next((f for f in files if relativize(f) in referenced), None)
            keep = keep or sorted(files, key=lambda p: p.name)[0]
            for f in files:
                if f == keep:
                    continue
                try:
                    moved = move_to_removed(f)
                    if moved != f:
                        summary["duplicates"] += 1
                        log(f"  [=] cift dosya _silinenler/'e tasindi: {f.name}")
                except OSError as e:
                    summary["errors"] += 1
                    log(f"  [!] cift dosya tasinamadi ({f.name}): {e}")

    conn.commit()
    return summary


def list_inceleme(conn) -> list[dict]:
    """_inceleme/ klasorlerinde bulunan tum dosyalari, baglandiklari DB kayitlariyla
    beraber doner. Her dict: video_id, title, playlist_alias, abs_path, size,
    playlist_median, ratio, playlist_id."""
    result = []
    if not DOWNLOADS.exists():
        return result
    # Once playlist medyanlarini hesapla (eslesik aktif dosyalardan, _inceleme dahil DEGIL)
    pls = conn.execute("SELECT id, alias, title, url FROM playlists").fetchall()
    medians = {}
    for p in pls:
        pid = p["id"]
        sizes = []
        for r in conn.execute(
            "SELECT file_path, size_approved FROM videos "
            "WHERE playlist_id=? AND status='active' AND file_path IS NOT NULL",
            (pid,),
        ).fetchall():
            ap = resolve_video_path(r["file_path"])
            if not (ap and ap.exists()):
                continue
            if INCELEME_SUBDIR in ap.parts or REMOVED_SUBDIR in ap.parts:
                continue
            try:
                sizes.append(ap.stat().st_size)
            except OSError:
                continue
        if sizes:
            sizes.sort()
            medians[pid] = sizes[len(sizes) // 2]

    # Simdi tum kayitlarda file_path _inceleme/ icinde olanlari topla
    for r in conn.execute(
        """SELECT v.video_id, v.title, v.file_path, v.playlist_id, v.playlist_index,
                  p.alias AS playlist_alias, p.title AS playlist_title
           FROM videos v JOIN playlists p ON p.id=v.playlist_id
           WHERE v.file_path IS NOT NULL"""
    ).fetchall():
        ap = resolve_video_path(r["file_path"])
        if not (ap and ap.exists()):
            continue
        if INCELEME_SUBDIR not in ap.parts:
            continue
        try:
            sz = ap.stat().st_size
        except OSError:
            sz = 0
        med = medians.get(r["playlist_id"], 0)
        result.append({
            "video_id": r["video_id"],
            "title": r["title"],
            "abs_path": str(ap),
            "rel_path": r["file_path"],
            "size": sz,
            "playlist_id": r["playlist_id"],
            "playlist_alias": r["playlist_alias"] or r["playlist_title"] or f"#{r['playlist_id']}",
            "playlist_index": r["playlist_index"],
            "playlist_median": med,
            "ratio": (sz / med) if med else 0,
        })
    result.sort(key=lambda x: (x["playlist_alias"], x["ratio"]))
    return result


def inceleme_restore(conn, video_id: str, playlist_id: int, approve: bool = True) -> bool:
    """Dosyayi _inceleme/'den ana klasore geri tasi. approve=True ise tekrar
    flag'lenmesin diye size_approved=1 yap."""
    row = conn.execute(
        "SELECT file_path FROM videos WHERE video_id=? AND playlist_id=?",
        (video_id, playlist_id),
    ).fetchone()
    if not row or not row["file_path"]:
        return False
    abs_p = resolve_video_path(row["file_path"])
    if not (abs_p and abs_p.exists()) or INCELEME_SUBDIR not in abs_p.parts:
        return False
    target_dir = abs_p.parent.parent  # _inceleme'nin parent'i = playlist klasoru
    try:
        new_p = _move_files_with_sidecars(abs_p, target_dir)
    except Exception:
        return False
    new_rel = relativize(new_p)
    update_sql = "UPDATE videos SET file_path=?"
    params = [new_rel]
    if approve:
        update_sql += ", size_approved=1"
    update_sql += " WHERE video_id=? AND playlist_id=?"
    params.extend([video_id, playlist_id])
    conn.execute(update_sql, params)
    log_event(conn, "inceleme_restored", video_id, playlist_id,
              f"approve={approve}, new_path={new_rel}")
    conn.commit()
    return True


def inceleme_redownload(conn, video_id: str, playlist_id: int) -> bool:
    """_inceleme/'deki dosyayi sil ve yeniden indirme icin file_path=NULL yap.
    Bir sonraki sync'te yeniden indirilir."""
    row = conn.execute(
        "SELECT file_path FROM videos WHERE video_id=? AND playlist_id=?",
        (video_id, playlist_id),
    ).fetchone()
    if not row or not row["file_path"]:
        return False
    abs_p = resolve_video_path(row["file_path"])
    if abs_p and abs_p.exists() and INCELEME_SUBDIR in abs_p.parts:
        # Yan dosyalarla beraber sil
        stem = abs_p.stem
        parent = abs_p.parent
        for sf in list(parent.iterdir()):
            if sf.is_file() and (sf.stem == stem or sf.name.startswith(stem + ".")):
                try:
                    sf.unlink()
                except OSError:
                    pass
    conn.execute(
        "UPDATE videos SET file_path=NULL, downloaded_at=NULL "
        "WHERE video_id=? AND playlist_id=?",
        (video_id, playlist_id),
    )
    log_event(conn, "inceleme_marked_for_redownload", video_id, playlist_id, "")
    conn.commit()
    return True


def list_manual_collections(conn) -> list[dict]:
    """Sadece manuel koleksiyon olan playlist'leri doner."""
    rows = conn.execute(
        f"""SELECT id, alias, title, url, last_checked,
                  (SELECT COUNT(*) FROM videos v WHERE v.playlist_id=p.id) AS total
           FROM playlists p
           WHERE p.url LIKE '{MANUAL_URL_PREFIX}%'
           ORDER BY p.alias""",
    ).fetchall()
    return [dict(r) for r in rows]


def get_collection_videos(conn, playlist_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT v.video_id, v.title, v.uploader, v.duration, v.url,
                  v.status, v.file_path, v.playlist_index, v.last_seen
           FROM videos v WHERE v.playlist_id=?
           ORDER BY v.playlist_index NULLS LAST, v.title""",
        (playlist_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def permanently_delete_video(conn, video_id: str, playlist_id: int,
                              delete_file: bool = True) -> tuple[bool, str]:
    """Bir videoyu DB'den (ve istenirse diskten yan dosyalariyla) tamamen siler.
    Doner: (basari, mesaj)."""
    row = conn.execute(
        "SELECT file_path, title FROM videos WHERE video_id=? AND playlist_id=?",
        (video_id, playlist_id),
    ).fetchone()
    if not row:
        return False, "Kayit bulunamadi"

    deleted_files = 0
    if delete_file and row["file_path"]:
        abs_p = resolve_video_path(row["file_path"])
        if abs_p and abs_p.exists():
            stem = abs_p.stem
            parent = abs_p.parent
            for f in list(parent.iterdir()):
                if not f.is_file():
                    continue
                if f.stem == stem or f.name.startswith(stem + "."):
                    try:
                        f.unlink()
                        deleted_files += 1
                    except OSError:
                        pass

    conn.execute(
        "DELETE FROM videos WHERE video_id=? AND playlist_id=?",
        (video_id, playlist_id),
    )
    log_event(conn, "permanently_deleted", video_id, playlist_id,
              f"title={row['title']!r}, file_silindi={deleted_files}")
    conn.commit()
    return True, f"Silindi (DB + {deleted_files} dosya)"


def get_events(conn, limit: int = 200) -> list[dict]:
    rows = conn.execute(
        """SELECT e.timestamp, e.event_type, e.video_id, e.details,
                  p.alias AS playlist_alias, p.title AS playlist_title
           FROM events e LEFT JOIN playlists p ON p.id=e.playlist_id
           ORDER BY e.id DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


# ---------------- yt-dlp islemleri ----------------

def fetch_playlist_meta(url: str, max_attempts: int = 3, retry_delay: float = 3.0,
                         log=None) -> dict:
    """Playlist metadata cek. Eksik fetch tespit edersek tekrar dene.
    Donen dict'e '_fetch_attempts' ve '_is_partial' alanlari eklenir."""
    if YoutubeDL is None:
        raise RuntimeError("yt-dlp kurulu degil. Kur:  pip install yt-dlp")
    opts = {
        "extract_flat": True,
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "ignoreerrors": True,  # tek videoda hata olursa tum playlisti dusurmesin
    }
    best_info: dict | None = None
    best_count = -1
    for attempt in range(1, max_attempts + 1):
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False) or {}
        entries = [e for e in (info.get("entries") or []) if e and e.get("id")]
        n_got = len(entries)
        declared = info.get("playlist_count") or info.get("n_entries")
        # En cok video getiren denemeyi tut
        if n_got > best_count:
            best_count = n_got
            best_info = info
        # Tam mi? declared yoksa veya >= %90 ise tamam say
        if not declared or n_got >= int(declared * 0.9):
            if log and attempt > 1:
                log(f"  [i] {attempt}. denemede tam fetch ({n_got}/{declared})")
            best_info["_fetch_attempts"] = attempt
            best_info["_is_partial"] = False
            return best_info
        # Eksik - tekrar dene
        if log:
            log(f"  [!] eksik fetch (deneme {attempt}/{max_attempts}): "
                f"{n_got} cekildi, beklenen ~{declared}. {retry_delay}s bekleniyor...")
        if attempt < max_attempts:
            time.sleep(retry_delay)

    # Tum denemeler eksik kaldi; en iyi sonucu doner ama partial isaretle
    best_info = best_info or {}
    best_info["_fetch_attempts"] = max_attempts
    best_info["_is_partial"] = True
    if log:
        declared = best_info.get("playlist_count") or best_info.get("n_entries") or "?"
        log(f"  [!!] {max_attempts} denemede de tam cekilemedi: en iyi {best_count}/{declared}. "
            f"Silinme tespiti BU SYNC icin atlanacak.")
    return best_info


def download_video(video_url: str, dest_dir: Path, playlist_index: int | None = None) -> str | None:
    if YoutubeDL is None:
        raise RuntimeError("yt-dlp kurulu degil")
    dest_dir.mkdir(parents=True, exist_ok=True)
    if playlist_index:
        outtmpl = str(dest_dir / f"{playlist_index:03d} - %(title).140B [%(id)s].%(ext)s")
    else:
        outtmpl = str(dest_dir / "%(title).180B [%(id)s].%(ext)s")
    opts = {
        "format": "bv*+ba/b",
        "merge_output_format": "mp4",
        "outtmpl": outtmpl,
        "writeinfojson": True,
        "writethumbnail": True,
        "ignoreerrors": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "retries": 3,
    }
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(video_url, download=True)
        if info is None:
            return None
        prepared = Path(ydl.prepare_filename(info))
        candidates = [prepared]
        if prepared.suffix.lower() != ".mp4":
            candidates.append(prepared.with_suffix(".mp4"))
        for candidate in candidates:
            if candidate.exists() and candidate.is_file():
                return str(candidate)
        return None


def materialize_existing_video(src: Path, dest_dir: Path, playlist_index: int | None = None) -> Path:
    """Mevcut yerel kopyayi yeni playlist klasorune indirmeden aktarir."""
    if not src.exists() or not src.is_file():
        return src
    if src.parent.resolve() == dest_dir.resolve() and not playlist_index:
        return src
    dest_dir.mkdir(parents=True, exist_ok=True)
    old_stem = src.stem
    title_stem = NUMBER_PREFIX_RE.sub("", old_stem)
    new_stem = f"{playlist_index:03d} - {title_stem}" if playlist_index else title_stem
    new_video = dest_dir / f"{new_stem}{src.suffix}"
    for f in src.parent.iterdir():
        if not f.is_file():
            continue
        if f.stem == old_stem:
            rest = f.suffix
        elif f.name.startswith(old_stem + "."):
            rest = f.name[len(old_stem):]
        else:
            continue
        target = dest_dir / (new_stem + rest)
        if target.exists():
            continue
        shutil.copy2(f, target)
    return new_video if new_video.exists() else src


def _find_existing_db_file(conn, video_id: str) -> Path | None:
    """Ayni video baska bir playlistte varsa mevcut yerel kopyayi bulur."""
    rows = conn.execute(
        "SELECT file_path FROM videos WHERE video_id=? AND file_path IS NOT NULL",
        (video_id,),
    ).fetchall()
    for row in rows:
        path = resolve_video_path(row["file_path"])
        if path and path.exists() and path.is_file():
            return path
    return None


# ---------------- Sync ----------------

def _build_disk_index() -> dict[str, Path]:
    """downloads/ altinda video_id -> Path indeksi.
    Ayni vid icin _silinenler/ disindakini tercih eder."""
    idx: dict[str, Path] = {}
    if not DOWNLOADS.exists():
        return idx
    for f in DOWNLOADS.rglob("*"):
        if not f.is_file() or f.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        vid = extract_video_id(f.stem)
        if not vid:
            continue
        if vid not in idx:
            idx[vid] = f
        else:
            cur = idx[vid]
            cur_removed = REMOVED_SUBDIR in cur.parts
            new_removed = REMOVED_SUBDIR in f.parts
            if cur_removed and not new_removed:
                idx[vid] = f
    return idx


def cleanup_incomplete_downloads(root_dir: Path, log=print) -> int:
    """Yarim kalan yt-dlp indirmelerinin gecici dosyalarini temizler."""
    if not root_dir.exists() or not root_dir.is_dir():
        return 0
    temp_suffixes = {".part", ".tmp", ".ytdl", ".temp", ".download"}
    media_stems = {p.stem for p in root_dir.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS}
    removed = 0
    for p in root_dir.rglob("*"):
        if not p.is_file():
            continue
        suffix = p.suffix.lower()
        is_temp = suffix in temp_suffixes
        is_sidecar = (suffix == ".json" and p.name.endswith(".info.json")) or suffix in {".webp", ".jpg", ".jpeg", ".png"}
        if not is_temp and not is_sidecar:
            continue
        stems = {p.stem}
        if suffix == ".json" and p.name.endswith(".info.json"):
            stems.add(p.name[:-len(".info.json")])
        if is_sidecar and any(stem in media_stems for stem in stems):
            continue
        try:
            p.unlink()
            removed += 1
        except OSError as e:
            log(f"  [!] gecici dosya silinemedi: {p.name} ({e})")
    if removed:
        log(f"  [i] {removed} yarim/gecici dosya temizlendi: {root_dir}")
    return removed


def sync_playlists(
    conn,
    playlist_id: int | None = None,
    log=print,
    should_cancel=None,
) -> dict:
    """Tum (veya bir) playlisti tara. log: callable(str). should_cancel: callable() -> bool

    Akilli indirme:
    - Once disk taranir; video_id eslesirse mevcut dosya kullanilir, indirme yapilmaz.
    - Eslesen dosyalarin boyutlarinin medyani hesaplanir; %40'tan kucuk olanlar (en az
      500KB esiginin altinda) muhtemelen bozuk/dusuk kalite kabul edilip silinip
      yeniden indirilir."""

    if playlist_id is not None:
        rows = conn.execute(
            "SELECT id, url, alias, title FROM playlists WHERE id=?", (playlist_id,)
        ).fetchall()
    else:
        # Manuel koleksiyonlari YT sync'inden hariç tut
        rows = conn.execute(
            f"SELECT id, url, alias, title FROM playlists "
            f"WHERE url NOT LIKE '{MANUAL_URL_PREFIX}%' ORDER BY id"
        ).fetchall()
    # Tek tek secilse bile manuel ise atla (yt-dlp 'manual://' URL'ini cozemez)
    rows = [r for r in rows if not is_manual_collection(r["url"])]

    summary = {"new": 0, "removed": 0, "unavailable": 0, "errors": 0, "playlists": 0,
               "linked_existing": 0, "redownload_small": 0}

    if not rows:
        log("Kayitli playlist yok.")
        return summary

    if playlist_id is None:
        cleanup_incomplete_downloads(DOWNLOADS, log=log)

    # Disk indeksi: video_id -> Path (downloads/ altinda mevcut tum dosyalar)
    log("Disk taraniyor (mevcut dosyalar tespit ediliyor)...")
    disk_index = _build_disk_index()
    log(f"Disk'te {len(disk_index)} video_id'li dosya bulundu.\n")

    for r in rows:
        if should_cancel and should_cancel():
            log("[iptal edildi]")
            break

        pid = r["id"]
        url = r["url"]
        alias = r["alias"]
        old_title = r["title"]
        label = alias or old_title or url
        log(f"\n=== Playlist [{pid}] {label} ===")
        summary["playlists"] += 1

        try:
            info = fetch_playlist_meta(url, log=log)
        except Exception as e:
            log(f"  HATA: metadata cekilemedi: {e}")
            log_event(conn, "meta_fetch_failed", None, pid, str(e))
            conn.commit()
            summary["errors"] += 1
            continue

        playlist_title = info.get("title") or old_title or ""
        entries = [e for e in (info.get("entries") or []) if e and e.get("id")]
        folder = sanitize(alias or playlist_title or f"playlist_{pid}")
        dest = DOWNLOADS / folder
        if playlist_id is not None:
            cleanup_incomplete_downloads(dest, log=log)

        conn.execute(
            "UPDATE playlists SET title=?, last_checked=? WHERE id=?",
            (playlist_title, now_iso(), pid),
        )

        # Retroaktif: daha onceden silinmis isaretli ama hala ana klasorde olan
        # videolari _silinenler/ alt klasorune tasi (eski sync'lerden kalma).
        # DIKKAT: sadece bu playlist'in KENDI klasoru icindeyse tasi.
        # Kullanici dosyayi baska bir yere (orn. manuel koleksiyon) tasidiysa dokunma.
        retro_rows = conn.execute(
            """SELECT video_id, file_path FROM videos
               WHERE playlist_id=? AND status='removed_from_playlist'
               AND file_path IS NOT NULL""",
            (pid,),
        ).fetchall()
        for rr in retro_rows:
            abs_p = resolve_video_path(rr["file_path"])
            if not (abs_p and abs_p.exists()):
                continue
            if abs_p.parent.name == REMOVED_SUBDIR:
                continue  # zaten _silinenler/'de
            # Sadece bu playlist'in ana klasorunde olanlari tasi
            try:
                if abs_p.parent.resolve() != dest.resolve():
                    continue
            except OSError:
                continue
            try:
                new_p = move_to_removed(abs_p)
                if new_p != abs_p:
                    conn.execute(
                        "UPDATE videos SET file_path=? WHERE video_id=? AND playlist_id=?",
                        (relativize(new_p), rr["video_id"], pid),
                    )
                    log(f"  [_] retroaktif: _silinenler/'e tasindi: {abs_p.name}")
            except Exception as e:
                log(f"  [!] retro tasima hatasi ({rr['video_id']}): {e}")
        conn.commit()

        current_ids = set()
        to_download = []

        for pos, entry in enumerate(entries, start=1):
            vid = entry["id"]
            current_ids.add(vid)
            title = clean_title(entry.get("title") or "")
            uploader = entry.get("uploader") or entry.get("channel") or ""
            duration = entry.get("duration")
            vurl = entry.get("url") or f"https://www.youtube.com/watch?v={vid}"
            unavail = is_unavailable(title)
            # Playlist sirasi: yt-dlp playlist_index doner; yoksa pozisyon
            playlist_index = entry.get("playlist_index") or pos

            existing = conn.execute(
                "SELECT status, file_path, title, playlist_index FROM videos WHERE video_id=? AND playlist_id=?",
                (vid, pid),
            ).fetchone()

            if existing is None:
                # Once disk'e bak - bu video_id'li dosya zaten var mi?
                disk_file = None if unavail else (_find_existing_db_file(conn, vid) or disk_index.get(vid))
                if disk_file and disk_file.exists():
                    # Mevcut dosyayi bagla, indirme yapma
                    local_file = materialize_existing_video(disk_file, dest, playlist_index)
                    rel = relativize(local_file)
                    conn.execute(
                        """INSERT INTO videos
                           (video_id, playlist_id, title, uploader, duration, url, status,
                            file_path, first_seen, last_seen, downloaded_at, playlist_index)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (vid, pid, title, uploader, duration, vurl, "active",
                         rel, now_iso(), now_iso(), now_iso(), playlist_index),
                    )
                    log_event(conn, "linked_existing_disk", vid, pid, rel)
                    short = (title[:55] + "...") if len(title) > 55 else title
                    log(f"  [v] mevcut dosya kullanildi: {short}")
                    summary["linked_existing"] += 1
                else:
                    conn.execute(
                        """INSERT INTO videos
                           (video_id, playlist_id, title, uploader, duration, url, status, first_seen, last_seen, playlist_index)
                           VALUES (?,?,?,?,?,?,?,?,?,?)""",
                        (vid, pid, title, uploader, duration, vurl,
                         "unavailable" if unavail else "active",
                         now_iso(), now_iso(), playlist_index),
                    )
                    log_event(conn, "added", vid, pid, title)
                    if unavail:
                        summary["unavailable"] += 1
                        log(f"  [!] Eklenirken zaten kaldirilmis: {vid}")
                    else:
                        to_download.append((vid, vurl, title, playlist_index))
            else:
                old_status = existing["status"]
                file_path = existing["file_path"]
                old_t = existing["title"]
                old_pi = existing["playlist_index"]

                # 1) Metadata update (last_seen, title, playlist_index)
                # Title onceligi: yeni title bos VEYA silme markeri ([Deleted video] vb.)
                # ise mevcut gercek title'i koru. Yoksa yeniyi yaz.
                title_for_update = (
                    old_t if (not title or is_deletion_marker_title(title)) else title
                )
                conn.execute(
                    """UPDATE videos
                       SET last_seen=?,
                           title=?,
                           uploader=COALESCE(NULLIF(?, ''), uploader),
                           duration=COALESCE(?, duration),
                           playlist_index=?
                       WHERE video_id=? AND playlist_id=?""",
                    (now_iso(), title_for_update, uploader, duration, playlist_index, vid, pid),
                )

                # 2) Status degisikligi (geri eklenmis durumunda dosyayi _silinenler'den
                #    geri tasimak gerekir; rename'den ONCE yapilmali)
                if unavail and old_status != "unavailable":
                    conn.execute(
                        "UPDATE videos SET status='unavailable' WHERE video_id=? AND playlist_id=?",
                        (vid, pid),
                    )
                    log_event(conn, "became_unavailable", vid, pid, old_t)
                    summary["unavailable"] += 1
                    has_file = "yerel kopya VAR" if file_path else "yerel kopya YOK"
                    log(f"  [!] YAYINDAN KALKMIS: {old_t!r} ({vid}) - {has_file}")
                elif not unavail and old_status not in ("active", "user_deleted"):
                    # user_deleted'i otomatik active'e cevirme - kullanici bilerek silmis
                    conn.execute(
                        "UPDATE videos SET status='active' WHERE video_id=? AND playlist_id=?",
                        (vid, pid),
                    )
                    log_event(conn, "rejoined_playlist", vid, pid, old_t)
                    log(f"  [+] tekrar aktif: {old_t!r} ({vid})")
                    # Dosya _silinenler/'de ise geri tasi
                    abs_p = resolve_video_path(file_path)
                    if abs_p and abs_p.exists() and abs_p.parent.name == REMOVED_SUBDIR:
                        try:
                            new_p = move_back_from_removed(abs_p)
                            if new_p != abs_p:
                                file_path = relativize(new_p)
                                conn.execute(
                                    "UPDATE videos SET file_path=? WHERE video_id=? AND playlist_id=?",
                                    (file_path, vid, pid),
                                )
                                log(f"  [<] _silinenler/'den geri tasindi: {new_p.name}")
                        except Exception as e:
                            log(f"  [!] geri tasima hatasi ({vid}): {e}")

                # 3) Rename (indeks degistiyse veya hic numarali degilse)
                abs_p = resolve_video_path(file_path)
                # Dosya baska bir playlistin klasorundeyse bu playlistin klasorune kopyala
                if (not unavail and old_status != "user_deleted" and abs_p and abs_p.exists()
                        and abs_p.relative_to(DOWNLOADS).parts[0] != dest.name):
                    try:
                        local_file = materialize_existing_video(abs_p, dest, playlist_index)
                        if local_file.exists():
                            file_path = relativize(local_file)
                            conn.execute(
                                "UPDATE videos SET file_path=? WHERE video_id=? AND playlist_id=?",
                                (file_path, vid, pid),
                            )
                            log(f"  [>] mevcut dosya kendi playlist klasorune aktarildi: {local_file.name}")
                    except Exception as e:
                        log(f"  [!] playlist klasoru aktarim hatasi ({vid}): {e}")
                abs_p = resolve_video_path(file_path)
                if abs_p and abs_p.exists():
                    needs_rename = (old_pi != playlist_index) or not NUMBER_PREFIX_RE.match(abs_p.stem)
                    if needs_rename:
                        try:
                            new_path = renumber_video_files(abs_p, playlist_index)
                            new_rel = relativize(new_path)
                            if new_rel != file_path:
                                conn.execute(
                                    "UPDATE videos SET file_path=? WHERE video_id=? AND playlist_id=?",
                                    (new_rel, vid, pid),
                                )
                                log(f"  [#] yeniden adlandirildi -> {new_path.name}")
                                file_path = new_rel
                        except Exception as e:
                            log(f"  [!] yeniden adlandirma basarisiz ({vid}): {e}")

                # 4) Eksik dosya kontrolu: DB'de var ama dosya yok -> kuyruga al
                # user_deleted: kullanici bilerek silmis - tekrar indirme
                if not unavail and old_status != "user_deleted":
                    abs_check = resolve_video_path(file_path)
                    file_ok = bool(abs_check) and abs_check.exists()
                    if not file_ok:
                        shared_file = _find_existing_db_file(conn, vid)
                        if shared_file:
                            local_file = materialize_existing_video(shared_file, dest, playlist_index)
                            shared_rel = relativize(local_file)
                            conn.execute(
                                "UPDATE videos SET file_path=?, downloaded_at=? WHERE video_id=? AND playlist_id=?",
                                (shared_rel, now_iso(), vid, pid),
                            )
                            log(f"  [v] diger playlistteki mevcut dosya kullanildi: {shared_rel}")
                            file_ok = True
                    if not file_ok:
                        if file_path:
                            conn.execute(
                                "UPDATE videos SET file_path=NULL, downloaded_at=NULL WHERE video_id=? AND playlist_id=?",
                                (vid, pid),
                            )
                            short = (title[:60] + "...") if len(title) > 60 else title
                            log(f"  [?] dosya kayip, yeniden indirilecek: {short}")
                        to_download.append((vid, vurl, title, playlist_index))

        # Playlist'ten silinmis olanlar
        db_known = conn.execute(
            "SELECT video_id, title, file_path FROM videos WHERE playlist_id=? AND status IN ('active','unavailable')",
            (pid,),
        ).fetchall()

        # Kismi fetch guvenligi: bu sync'te eksik veri gelmis olabilir.
        # 1) fetch_playlist_meta partial isaretlediyse
        # 2) Bu sync 'present' sayisi onceki kayitli sayidan %30+ dustuyse
        is_partial = bool(info.get("_is_partial"))
        prev_present = len(db_known)
        current_present = len(current_ids)
        suspicious_drop = (
            prev_present >= 10
            and current_present < prev_present * 0.7
        )
        if is_partial or suspicious_drop:
            why = "yt-dlp partial fetch" if is_partial else \
                  f"sayim dustu ({prev_present} -> {current_present})"
            log(f"  [!] SILINME TESPITI ATLANDI ({why}). "
                f"Bu sync'te yanlis pozitif olusmasin diye {prev_present-current_present} "
                f"video silinmis sayilmadi.")
            log_event(conn, "removal_detection_skipped", None, pid,
                      f"reason={why}, prev={prev_present}, current={current_present}")
            # Removal bloğunu tamamen atla
            db_known = []

        for row in db_known:
            vid = row["video_id"]
            if vid not in current_ids:
                t = row["title"]
                fpath = row["file_path"]
                conn.execute(
                    "UPDATE videos SET status='removed_from_playlist' WHERE video_id=? AND playlist_id=?",
                    (vid, pid),
                )
                log_event(conn, "removed_from_playlist", vid, pid, t)
                summary["removed"] += 1
                # Dosyayi _silinenler/ alt klasorune tasi.
                # Sadece bu playlist'in ana klasorundeyse - manuel koleksiyondaysa dokunma.
                abs_p = resolve_video_path(fpath)
                moved_note = ""
                in_own_folder = False
                if abs_p and abs_p.exists():
                    try:
                        in_own_folder = abs_p.parent.resolve() == dest.resolve()
                    except OSError:
                        in_own_folder = False
                if abs_p and abs_p.exists() and abs_p.parent.name != REMOVED_SUBDIR and in_own_folder:
                    try:
                        new_p = move_to_removed(abs_p)
                        if new_p != abs_p:
                            conn.execute(
                                "UPDATE videos SET file_path=? WHERE video_id=? AND playlist_id=?",
                                (relativize(new_p), vid, pid),
                            )
                            moved_note = " -> _silinenler/"
                    except Exception as e:
                        moved_note = f" (tasima hata: {e})"
                elif abs_p and abs_p.exists() and not in_own_folder:
                    moved_note = f" (dosya zaten baska bir yerde: {abs_p.parent.name}/)"
                has_file = "yerel kopya VAR" if fpath else "yerel kopya YOK"
                log(f"  [-] PLAYLISTTEN SILINMIS: {t!r} ({vid}) - {has_file}{moved_note}")

        # Boyut kontrolu: medyana gore kucuk olanlari _inceleme/ alt klasorune tasi
        # (silinmez, indirilmez - kullanici tab'dan karar verir).
        # _inceleme/'deki ve size_approved=1 olan dosyalar medyana KATILMAZ.
        matched_paths = []
        for mr in conn.execute(
            "SELECT video_id, file_path, playlist_index, url, title, size_approved "
            "FROM videos WHERE playlist_id=? AND status='active' AND file_path IS NOT NULL",
            (pid,),
        ).fetchall():
            ap = resolve_video_path(mr["file_path"])
            if not (ap and ap.exists()):
                continue
            # _inceleme veya _silinenler icinde olanlari medyana sokma
            if INCELEME_SUBDIR in ap.parts or REMOVED_SUBDIR in ap.parts:
                continue
            matched_paths.append({
                "vid": mr["video_id"], "path": ap, "idx": mr["playlist_index"],
                "url": mr["url"], "title": mr["title"],
                "approved": bool(mr["size_approved"]),
            })
        if len(matched_paths) >= 5:
            sizes = sorted(item["path"].stat().st_size for item in matched_paths)
            median = sizes[len(sizes) // 2]
            threshold = max(int(median * 0.40), 500 * 1024)
            for item in matched_paths:
                if item["approved"]:
                    continue  # kullanici "iyi" dedi, dokunma
                try:
                    sz = item["path"].stat().st_size
                except OSError:
                    continue
                if sz < threshold:
                    inceleme_dir = item["path"].parent / INCELEME_SUBDIR
                    try:
                        new_p = _move_files_with_sidecars(item["path"], inceleme_dir)
                        if new_p != item["path"]:
                            new_rel = relativize(new_p)
                            conn.execute(
                                "UPDATE videos SET file_path=? "
                                "WHERE video_id=? AND playlist_id=?",
                                (new_rel, item["vid"], pid),
                            )
                            log_event(conn, "moved_to_inceleme", item["vid"], pid,
                                      f"size={sz}, median={median}, threshold={threshold}")
                            summary["flagged_small"] = summary.get("flagged_small", 0) + 1
                            log(f"  [?] Boyut kucuk ({sz/1024:.0f}KB / medyan "
                                f"{median/1024:.0f}KB): {(item['title'] or '')[:45]} "
                                f"-> _inceleme/")
                    except Exception as e:
                        log(f"  [!] inceleme tasima hatasi: {e}")
            conn.commit()
            if summary.get("flagged_small", 0) > 0:
                log(f"  [i] {summary['flagged_small']} dosya '_inceleme/' klasorune tasindi. "
                    f"'Inceleme' sekmesinden karar ver.")

        # Yenileri indir
        for vid, vurl, title, playlist_index in to_download:
            if should_cancel and should_cancel():
                log("  [iptal edildi - indirme durduruldu]")
                break
            short = (title[:60] + "...") if len(title) > 60 else title
            log(f"  [+] {playlist_index:03d} indiriliyor: {short}")
            try:
                path = download_video(vurl, dest, playlist_index=playlist_index)
                if path:
                    rel = relativize(Path(path))
                    conn.execute(
                        "UPDATE videos SET file_path=?, downloaded_at=? WHERE video_id=? AND playlist_id=?",
                        (rel, now_iso(), vid, pid),
                    )
                    log_event(conn, "downloaded", vid, pid, rel)
                    summary["new"] += 1
                else:
                    log(f"      HATA: indirilemedi")
                    log_event(conn, "download_failed", vid, pid, "info=None")
                    summary["errors"] += 1
            except Exception as e:
                log(f"      HATA: {e}")
                log_event(conn, "download_failed", vid, pid, str(e))
                summary["errors"] += 1
            conn.commit()

        conn.commit()

    return summary
