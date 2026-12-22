"""SQLite music library, incremental low-priority indexer, and Deezer artist portrait cache."""

import os
import json
import time
import queue
import ctypes
import ctypes.wintypes
import hashlib
import sqlite3
import threading
import urllib.request
import urllib.parse
import urllib.error
from mutagen import File as MutagenFile

AUDIO_EXTS = (".flac", ".mp3", ".wav", ".ogg", ".m4a", ".aac", ".mp4", ".opus")
ADDED_BUCKET = "__added__"
_MISS_TTL_SEC = 7 * 86400
_DEEZER_UA = "EQPlayer/5.0 (Windows)"


def split_multi_tag(val):
    """Split artist/album-artist/composer values ONLY on ';' and NUL bytes.

    Never splits on '&', commas, or slashes.
    """
    if val is None:
        return []
    if isinstance(val, (list, tuple)):
        items = list(val)
    elif hasattr(val, "text"):
        items = list(val.text) if val.text else []
    else:
        items = [val]

    out = []
    seen = set()
    for item in items:
        if isinstance(item, (bytes, bytearray)):
            item = item.decode("utf-8", errors="ignore")
        s = str(item)
        # Split strictly on ';' and '\x00'
        for part in s.replace("\x00", ";").split(";"):
            cleaned = part.strip()
            if cleaned:
                low = cleaned.lower()
                if low not in seen:
                    seen.add(low)
                    out.append(cleaned)
    return out


def read_library_tags(path):
    """Read metadata for library indexing (paths & tags only, never covers or audio)."""
    fname = os.path.basename(path)
    title = os.path.splitext(fname)[0]
    artists = []
    album = ""
    album_artists = []
    composers = []
    duration = 0.0

    try:
        m = MutagenFile(path)
        if m is not None:
            info = getattr(m, "info", None)
            if info is not None:
                duration = float(getattr(info, "length", 0.0) or 0.0)
            tags = m.tags or {}
            low_keys = {}
            for k in tags.keys():
                lk = str(k).lower()
                low_keys.setdefault(lk, []).append(k)
                if lk.startswith("txxx:"):
                    desc = str(getattr(tags[k], "desc", str(k)[5:])).strip().lower()
                    low_keys.setdefault(f"txxx:{desc}", []).append(k)

            def get_vals(*names):
                vals = []
                for n in names:
                    for orig_k in low_keys.get(n.lower(), ()):
                        vals.extend(split_multi_tag(tags[orig_k]))
                # Preserve order + dedup case-insensitively
                dedup = []
                seen = set()
                for v in vals:
                    lv = v.lower()
                    if lv not in seen:
                        seen.add(lv)
                        dedup.append(v)
                return dedup

            t_vals = get_vals("title", "TIT2", "\xa9nam")
            if t_vals:
                title = t_vals[0]
            artists = get_vals("artist", "TPE1", "\xa9ART")
            alb_vals = get_vals("album", "TALB", "\xa9alb")
            if alb_vals:
                album = alb_vals[0]
            album_artists = get_vals(
                "albumartist", "album artist", "TPE2", "aART",
                "txxx:albumartist", "txxx:album artist",
            )
            # Composer strictly from TCOM, COMPOSER, and MP4 composer atom (\xa9wrt)
            composers = get_vals("composer", "TCOM", "\xa9wrt")
    except Exception:
        pass

    artist_disp = "; ".join(artists)
    aa_disp = "; ".join(album_artists)
    comp_disp = "; ".join(composers)
    aa_group = aa_disp if aa_disp else (artists[0] if artists else "")
    return {
        "title": title,
        "artist": artist_disp,
        "artists": artists,
        "album": album,
        "album_artist": aa_disp,
        "album_artist_group": aa_group,
        "composer": comp_disp,
        "composers": composers,
        "duration": duration,
    }


def _extract_embedded_cover_bytes(path):
    """Lazily read embedded album art bytes (never stored in SQLite)."""
    try:
        m = MutagenFile(path)
        if m is None:
            return None
        if hasattr(m, "pictures") and m.pictures:
            return bytes(m.pictures[0].data)
        tags = m.tags or {}
        for k in tags.keys():
            if str(k).startswith("APIC"):
                return bytes(tags[k].data)
        if "covr" in tags and tags["covr"]:
            return bytes(tags["covr"][0])
    except Exception:
        pass
    return None


class LibraryDB:
    """Thread-safe SQLite store (WAL mode, one connection per calling thread)."""

    def __init__(self, db_path):
        self.db_path = os.path.abspath(db_path)
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._local = threading.local()
        self._conns_lock = threading.Lock()
        self._conns = []
        self._write_lock = threading.Lock()
        self._init_schema(self._conn())

    def _conn(self):
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.db_path, timeout=20.0, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL;")
            c.execute("PRAGMA synchronous=NORMAL;")
            c.execute("PRAGMA temp_store=MEMORY;")
            self._local.conn = c
            with self._conns_lock:
                self._conns.append(c)
        return c

    def _init_schema(self, conn):
        with self._write_lock:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS tracks (
                    path TEXT PRIMARY KEY,
                    root_folder TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    title TEXT NOT NULL,
                    artist TEXT NOT NULL,
                    album TEXT NOT NULL,
                    album_artist TEXT NOT NULL,
                    album_artist_group TEXT NOT NULL,
                    composer TEXT NOT NULL,
                    duration REAL NOT NULL DEFAULT 0.0,
                    size INTEGER NOT NULL DEFAULT 0,
                    mtime REAL NOT NULL DEFAULT 0.0
                );
                CREATE TABLE IF NOT EXISTS track_entities (
                    path TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    name TEXT NOT NULL,
                    PRIMARY KEY (path, kind, name)
                );
                CREATE INDEX IF NOT EXISTS idx_tracks_root
                    ON tracks(root_folder, filename);
                CREATE INDEX IF NOT EXISTS idx_tracks_album
                    ON tracks(album, album_artist_group);
                CREATE INDEX IF NOT EXISTS idx_entities_kind_name
                    ON track_entities(kind, name);
            """)
            conn.commit()

    def close(self):
        with self._conns_lock:
            for c in self._conns:
                try:
                    c.close()
                except Exception:
                    pass
            self._conns.clear()
        if hasattr(self._local, "conn"):
            self._local.conn = None

    def get_existing_meta(self, root_folder):
        """Return {path: (size, mtime)} for rows currently stored under root_folder."""
        cur = self._conn().execute(
            "SELECT path, size, mtime FROM tracks WHERE root_folder = ?",
            (root_folder,),
        )
        return {r["path"]: (int(r["size"]), float(r["mtime"])) for r in cur.fetchall()}

    def upsert_chunk(self, rows):
        """Insert or update a batch of scanned track dicts."""
        if not rows:
            return
        with self._write_lock:
            c = self._conn()
            track_params = [
                (
                    r["path"], r["root_folder"], r["filename"], r["title"],
                    r["artist"], r["album"], r["album_artist"], r["album_artist_group"],
                    r["composer"], float(r["duration"]), int(r["size"]), float(r["mtime"]),
                )
                for r in rows
            ]
            c.executemany(
                """
                INSERT INTO tracks (
                    path, root_folder, filename, title, artist, album,
                    album_artist, album_artist_group, composer, duration, size, mtime
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    root_folder=excluded.root_folder,
                    filename=excluded.filename,
                    title=excluded.title,
                    artist=excluded.artist,
                    album=excluded.album,
                    album_artist=excluded.album_artist,
                    album_artist_group=excluded.album_artist_group,
                    composer=excluded.composer,
                    duration=excluded.duration,
                    size=excluded.size,
                    mtime=excluded.mtime
                """,
                track_params,
            )
            c.executemany(
                "DELETE FROM track_entities WHERE path = ?",
                [(r["path"],) for r in rows],
            )
            ent_params = []
            for r in rows:
                for a in r["artists"]:
                    ent_params.append((r["path"], "artist", a))
                for comp in r["composers"]:
                    ent_params.append((r["path"], "composer", comp))
            if ent_params:
                c.executemany(
                    "INSERT OR IGNORE INTO track_entities (path, kind, name) VALUES (?, ?, ?)",
                    ent_params,
                )
            c.commit()

    def prune_missing_in_root(self, root_folder, valid_paths):
        """Delete rows belonging to root_folder whose files were removed from disk."""
        existing = set(self.get_existing_meta(root_folder).keys())
        gone = list(existing - set(valid_paths))
        if not gone:
            return 0
        with self._write_lock:
            c = self._conn()
            for i in range(0, len(gone), 200):
                batch = [(p,) for p in gone[i:i + 200]]
                c.executemany("DELETE FROM track_entities WHERE path = ?", batch)
                c.executemany("DELETE FROM tracks WHERE path = ?", batch)
            c.commit()
        return len(gone)

    def remove_root(self, root_folder):
        """Remove a root folder (or ADDED_BUCKET) cleanly from SQLite."""
        with self._write_lock:
            c = self._conn()
            c.execute(
                "DELETE FROM track_entities WHERE path IN (SELECT path FROM tracks WHERE root_folder = ?)",
                (root_folder,),
            )
            c.execute("DELETE FROM tracks WHERE root_folder = ?", (root_folder,))
            c.commit()

    def get_root_counts(self, root_folders):
        if not root_folders:
            return {}
        ph = ",".join("?" for _ in root_folders)
        cur = self._conn().execute(
            f"SELECT root_folder, COUNT(*) AS cnt FROM tracks WHERE root_folder IN ({ph}) GROUP BY root_folder",
            tuple(root_folders),
        )
        return {r["root_folder"]: int(r["cnt"]) for r in cur.fetchall()}

    def _scope_clause(self, active_roots, include_added=True):
        roots = list(active_roots or [])
        if include_added and ADDED_BUCKET not in roots:
            roots.append(ADDED_BUCKET)
        if not roots:
            return "1=0", ()
        ph = ",".join("?" for _ in roots)
        return f"t.root_folder IN ({ph})", tuple(roots)

    def get_ordered_queue(self, active_roots, include_added=True):
        """Return playback paths ordered by folder order, then alphabetical filename."""
        roots = list(active_roots or [])
        if include_added and ADDED_BUCKET not in roots:
            roots.append(ADDED_BUCKET)
        c = self._conn()
        out = []
        seen = set()
        for rf in roots:
            cur = c.execute(
                "SELECT path FROM tracks WHERE root_folder = ? ORDER BY LOWER(filename), LOWER(path)",
                (rf,),
            )
            for r in cur.fetchall():
                p = r["path"]
                if p not in seen:
                    seen.add(p)
                    out.append(p)
        return out

    def query_folder_tracks(self, folder_path, query=""):
        q = (query or "").strip().lower()
        params = [folder_path]
        where = "root_folder = ?"
        if q:
            like = f"%{q}%"
            where += " AND (LOWER(title) LIKE ? OR LOWER(artist) LIKE ? OR LOWER(album) LIKE ? OR LOWER(composer) LIKE ? OR LOWER(filename) LIKE ?)"
            params.extend([like] * 5)
        cur = self._conn().execute(
            f"""
            SELECT path, root_folder, filename, title, artist, album, album_artist,
                   album_artist_group, composer, duration
            FROM tracks
            WHERE {where}
            ORDER BY LOWER(filename), LOWER(path)
            """,
            tuple(params),
        )
        return [dict(r) for r in cur.fetchall()]

    def query_all_songs(self, active_roots, query="", include_added=True):
        roots = list(active_roots or [])
        if include_added and ADDED_BUCKET not in roots:
            roots.append(ADDED_BUCKET)
        if not roots:
            return []
        rank_map = {rf: i for i, rf in enumerate(roots)}
        scope_sql, scope_params = self._scope_clause(active_roots, include_added=include_added)
        q = (query or "").strip().lower()
        params = list(scope_params)
        if q:
            like = f"%{q}%"
            scope_sql += " AND (LOWER(t.title) LIKE ? OR LOWER(t.artist) LIKE ? OR LOWER(t.album) LIKE ? OR LOWER(t.composer) LIKE ? OR LOWER(t.filename) LIKE ?)"
            params.extend([like] * 5)
        cur = self._conn().execute(
            f"""
            SELECT t.path, t.root_folder, t.filename, t.title, t.artist, t.album,
                   t.album_artist, t.album_artist_group, t.composer, t.duration
            FROM tracks t
            WHERE {scope_sql}
            """,
            tuple(params),
        )
        rows = [dict(r) for r in cur.fetchall()]
        rows.sort(key=lambda r: (rank_map.get(r["root_folder"], 999999), r["filename"].lower(), r["path"].lower()))
        return rows

    def query_entities(self, kind, active_roots, query="", include_added=True):
        """Return Artists or Composers rows: [{name, track_count, sample_path}]."""
        scope_sql, scope_params = self._scope_clause(active_roots, include_added=include_added)
        q = (query or "").strip().lower()
        params = [kind] + list(scope_params)
        extra = ""
        if q:
            extra = " AND LOWER(te.name) LIKE ?"
            params.append(f"%{q}%")
        cur = self._conn().execute(
            f"""
            SELECT te.name AS name,
                   COUNT(DISTINCT te.path) AS track_count,
                   MIN(t.path) AS sample_path
            FROM track_entities te
            JOIN tracks t ON t.path = te.path
            WHERE te.kind = ? AND {scope_sql} {extra}
            GROUP BY te.name
            ORDER BY LOWER(te.name)
            """,
            tuple(params),
        )
        return [dict(r) for r in cur.fetchall()]

    def query_albums(self, active_roots, query="", include_added=True):
        """Return Albums grouped strictly by (album, album_artist_group)."""
        scope_sql, scope_params = self._scope_clause(active_roots, include_added=include_added)
        q = (query or "").strip().lower()
        params = list(scope_params)
        extra = ""
        if q:
            like = f"%{q}%"
            extra = " AND (LOWER(t.album) LIKE ? OR LOWER(t.album_artist_group) LIKE ? OR LOWER(t.artist) LIKE ?)"
            params.extend([like, like, like])
        cur = self._conn().execute(
            f"""
            SELECT COALESCE(NULLIF(t.album, ''), 'Unknown Album') AS album_name,
                   t.album AS raw_album,
                   t.album_artist_group AS album_artist,
                   COUNT(*) AS track_count,
                   MIN(t.path) AS sample_path
            FROM tracks t
            WHERE {scope_sql} {extra}
            GROUP BY t.album, t.album_artist_group
            ORDER BY LOWER(album_name), LOWER(t.album_artist_group)
            """,
            tuple(params),
        )
        return [dict(r) for r in cur.fetchall()]

    def query_entity_tracks(self, kind, key, active_roots, query="", include_added=True):
        """Return tracks belonging to a clicked Artist, Album, or Composer."""
        scope_sql, scope_params = self._scope_clause(active_roots, include_added=include_added)
        q = (query or "").strip().lower()
        q_sql = ""
        q_params = []
        if q:
            like = f"%{q}%"
            q_sql = " AND (LOWER(t.title) LIKE ? OR LOWER(t.artist) LIKE ? OR LOWER(t.album) LIKE ? OR LOWER(t.filename) LIKE ?)"
            q_params = [like] * 4

        if kind in ("artist", "composer"):
            params = [kind, key] + list(scope_params) + q_params
            cur = self._conn().execute(
                f"""
                SELECT t.path, t.root_folder, t.filename, t.title, t.artist, t.album,
                       t.album_artist, t.album_artist_group, t.composer, t.duration
                FROM tracks t
                JOIN track_entities te ON te.path = t.path
                WHERE te.kind = ? AND te.name = ? AND {scope_sql} {q_sql}
                ORDER BY LOWER(t.album), LOWER(t.filename), LOWER(t.path)
                """,
                tuple(params),
            )
            return [dict(r) for r in cur.fetchall()]

        if kind == "album":
            raw_album, alb_artist = key
            params = [raw_album, alb_artist] + list(scope_params) + q_params
            cur = self._conn().execute(
                f"""
                SELECT t.path, t.root_folder, t.filename, t.title, t.artist, t.album,
                       t.album_artist, t.album_artist_group, t.composer, t.duration
                FROM tracks t
                WHERE t.album = ? AND t.album_artist_group = ? AND {scope_sql} {q_sql}
                ORDER BY LOWER(t.filename), LOWER(t.path)
                """,
                tuple(params),
            )
            return [dict(r) for r in cur.fetchall()]
        return []


class LibraryIndexer:
    """Low-priority background indexer that yields whenever audio underruns rise."""

    CHUNK_SIZE = 12

    def __init__(self, db, underrun_fn, on_update=None):
        self._db = db
        self._underrun_fn = underrun_fn
        self._on_update = on_update
        self._q = queue.Queue()
        self._stop = threading.Event()
        self._last_und = 0
        self._thread = threading.Thread(target=self._run, name="LibraryIndexer", daemon=True)
        self._thread.start()

    def scan_folder(self, folder_path, force=False):
        if folder_path:
            self._q.put(("folder", folder_path, bool(force)))

    def sync_added_songs(self, paths):
        self._q.put(("added", list(paths or []), False))

    def stop(self):
        self._stop.set()
        self._q.put(("stop", None, False))
        try:
            self._thread.join(timeout=1.5)
        except Exception:
            pass

    def _lower_thread_priority(self):
        try:
            k32 = ctypes.windll.kernel32
            k32.GetCurrentThread.restype = ctypes.wintypes.HANDLE
            k32.SetThreadPriority.argtypes = [ctypes.wintypes.HANDLE, ctypes.c_int]
            k32.SetThreadPriority.restype = ctypes.wintypes.BOOL
            # THREAD_PRIORITY_BELOW_NORMAL (-1) -> keeps UI and audio responsive
            k32.SetThreadPriority(k32.GetCurrentThread(), -1)
        except Exception:
            pass

    def _wait_if_audio_busy(self):
        while not self._stop.is_set():
            try:
                cur_u = int(self._underrun_fn())
            except Exception:
                cur_u = self._last_und
            if cur_u > self._last_und:
                self._last_und = cur_u
                # Underrun counter rose -> yield immediately to audio producer
                self._stop.wait(0.65)
                continue
            break

    def _index_entries(self, root_folder, file_paths, force=False):
        existing = self._db.get_existing_meta(root_folder)
        valid_paths = []
        dirty = []

        for idx, p in enumerate(file_paths):
            if self._stop.is_set():
                return
            try:
                st = os.stat(p)
            except OSError:
                continue
            valid_paths.append(p)
            size = int(st.st_size)
            mtime = round(float(st.st_mtime), 3)
            prev = existing.get(p)
            if (not force) and prev == (size, mtime):
                continue
            tags = read_library_tags(p)
            dirty.append({
                "path": p,
                "root_folder": root_folder,
                "filename": os.path.basename(p),
                "size": size,
                "mtime": mtime,
                **tags,
            })
            if len(dirty) >= self.CHUNK_SIZE:
                self._wait_if_audio_busy()
                if self._stop.is_set():
                    return
                self._db.upsert_chunk(dirty)
                dirty.clear()
                if self._on_update is not None:
                    self._on_update(root_folder, False)
                self._stop.wait(0.015)

        if dirty and not self._stop.is_set():
            self._wait_if_audio_busy()
            self._db.upsert_chunk(dirty)
            dirty.clear()

        if not self._stop.is_set():
            self._db.prune_missing_in_root(root_folder, valid_paths)
            if self._on_update is not None:
                self._on_update(root_folder, True)

    def _scan_folder_task(self, folder_path, force=False):
        if not os.path.isdir(folder_path):
            if self._on_update is not None:
                self._on_update(folder_path, True)
            return
        files = []
        for root, dirs, fns in os.walk(folder_path):
            if self._stop.is_set():
                return
            dirs.sort(key=str.lower)
            for fn in sorted(fns, key=str.lower):
                if fn.lower().endswith(AUDIO_EXTS):
                    files.append(os.path.join(root, fn))
        self._index_entries(folder_path, files, force=force)

    def _scan_added_task(self, paths):
        files = [p for p in paths if isinstance(p, str) and p.lower().endswith(AUDIO_EXTS) and os.path.isfile(p)]
        self._index_entries(ADDED_BUCKET, files, force=False)

    def _run(self):
        self._lower_thread_priority()
        while not self._stop.is_set():
            try:
                kind, payload, force = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if kind == "stop":
                break
            try:
                if kind == "folder":
                    self._scan_folder_task(payload, force=force)
                elif kind == "added":
                    self._scan_added_task(payload)
            except Exception:
                pass


class ArtistPhotoFetcher:
    """Rate-limited stdlib urllib Deezer portrait fetcher with on-disk positive & negative cache."""

    def __init__(self, cache_dir, on_ready=None):
        self.cache_dir = os.path.abspath(cache_dir)
        os.makedirs(self.cache_dir, exist_ok=True)
        self._on_ready = on_ready
        self._q = queue.Queue()
        self._pending = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._enabled = False
        self._last_req_ts = 0.0
        self._min_interval = 0.35
        self._thread = threading.Thread(target=self._run, name="ArtistPhotoFetcher", daemon=True)
        self._thread.start()

    def set_enabled(self, enabled):
        self._enabled = bool(enabled)

    def stop(self):
        self._stop.set()
        self._q.put(None)
        try:
            self._thread.join(timeout=1.5)
        except Exception:
            pass

    @staticmethod
    def _key(name):
        norm = " ".join((name or "").strip().lower().split())
        return hashlib.sha1(norm.encode("utf-8", errors="ignore")).hexdigest()

    def _paths(self, name):
        k = self._key(name)
        return os.path.join(self.cache_dir, f"{k}.img"), os.path.join(self.cache_dir, f"{k}.miss")

    def get_cached(self, name):
        """Return cached image path if present, '' if negatively cached miss, or None if unqueried."""
        if not name:
            return ""
        img_p, miss_p = self._paths(name)
        if os.path.isfile(img_p) and os.path.getsize(img_p) > 0:
            return img_p
        if os.path.isfile(miss_p):
            try:
                if (time.time() - os.path.getmtime(miss_p)) < _MISS_TTL_SEC:
                    return ""
            except OSError:
                pass
        return None

    def request_fetch(self, name):
        """Queue a Deezer lookup if enabled and not yet cached or pending."""
        if not self._enabled or not name or self._stop.is_set():
            return
        if self.get_cached(name) is not None:
            return
        norm = " ".join(name.strip().lower().split())
        if not norm:
            return
        with self._lock:
            if norm in self._pending:
                return
            self._pending.add(norm)
        self._q.put(name.strip())

    def _write_miss(self, miss_p, reason):
        try:
            with open(miss_p, "w", encoding="utf-8") as f:
                f.write(json.dumps({"ts": time.time(), "reason": str(reason)[:80]}))
        except OSError:
            pass

    def _fetch_one(self, name):
        img_p, miss_p = self._paths(name)
        if os.path.isfile(img_p) and os.path.getsize(img_p) > 0:
            return
        wait = self._min_interval - (time.monotonic() - self._last_req_ts)
        if wait > 0:
            self._stop.wait(wait)
        if self._stop.is_set() or not self._enabled:
            return
        self._last_req_ts = time.monotonic()

        url = f"https://api.deezer.com/search/artist?q={urllib.parse.quote(name)}&limit=1"
        req = urllib.request.Request(url, headers={"User-Agent": _DEEZER_UA})
        pic_url = ""
        last_err = "no_result"
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                raw = resp.read()
            data = json.loads(raw.decode("utf-8", errors="ignore"))
            items = data.get("data") or []
            if items and isinstance(items[0], dict):
                pic_url = items[0].get("picture_medium") or items[0].get("picture_big") or items[0].get("picture") or ""
        except Exception as exc:
            last_err = type(exc).__name__

        # Free public Wikimedia / Wikipedia REST fallback when Deezer has no image
        if not pic_url and not self._stop.is_set() and self._enabled:
            self._stop.wait(0.15)
            if self._stop.is_set() or not self._enabled:
                return
            wiki_title = "_".join(name.strip().split())
            wiki_url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(wiki_title)}"
            wiki_req = urllib.request.Request(wiki_url, headers={"User-Agent": _DEEZER_UA})
            try:
                with urllib.request.urlopen(wiki_req, timeout=5.0) as wresp:
                    wraw = wresp.read()
                wdata = json.loads(wraw.decode("utf-8", errors="ignore"))
                thumb = wdata.get("thumbnail") or {}
                if isinstance(thumb, dict):
                    pic_url = thumb.get("source") or ""
            except Exception as exc:
                if last_err == "no_result":
                    last_err = type(exc).__name__

        if not pic_url:
            self._write_miss(miss_p, last_err)
            return

        try:
            # Respect rate limit slightly between API search and image download
            self._stop.wait(0.12)
            if self._stop.is_set() or not self._enabled:
                return
            img_req = urllib.request.Request(pic_url, headers={"User-Agent": _DEEZER_UA})
            with urllib.request.urlopen(img_req, timeout=5.0) as iresp:
                img_bytes = iresp.read()
            if img_bytes and len(img_bytes) > 64:
                tmp_p = img_p + ".tmp"
                with open(tmp_p, "wb") as f:
                    f.write(img_bytes)
                os.replace(tmp_p, img_p)
                if os.path.isfile(miss_p):
                    try:
                        os.remove(miss_p)
                    except OSError:
                        pass
                if self._on_ready is not None:
                    self._on_ready(name)
            else:
                self._write_miss(miss_p, "empty_image")
        except Exception as exc:
            self._write_miss(miss_p, type(exc).__name__)

    def _run(self):
        try:
            k32 = ctypes.windll.kernel32
            k32.GetCurrentThread.restype = ctypes.wintypes.HANDLE
            k32.SetThreadPriority.argtypes = [ctypes.wintypes.HANDLE, ctypes.c_int]
            k32.SetThreadPriority.restype = ctypes.wintypes.BOOL
            k32.SetThreadPriority(k32.GetCurrentThread(), -2)  # THREAD_PRIORITY_LOWEST
        except Exception:
            pass
        while not self._stop.is_set():
            try:
                name = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if name is None:
                break
            try:
                if self._enabled:
                    self._fetch_one(name)
            finally:
                norm = " ".join(name.strip().lower().split())
                with self._lock:
                    self._pending.discard(norm)
