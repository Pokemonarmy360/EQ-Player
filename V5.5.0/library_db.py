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
_DEEZER_UA = "EQPlayer/5.5.0 (https://github.com/Pokemonarmy360/EQ-Player)"
_MB_UA = "EQPlayer/5.5.0 (https://github.com/Pokemonarmy360/EQ-Player)"
_MB_MIN_INTERVAL = 1.15  # Strictly >= 1.1s per MusicBrainz policy


def _norm_name(s):
    return " ".join((s or "").strip().lower().split())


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


def _map_picture_role(pic_type):
    if pic_type == 3:
        return "song"
    if pic_type == 4:
        return "album"
    if pic_type in (7, 8):
        return "artist"
    if pic_type == 11:
        return "composer"
    return None


def extract_embedded_artworks(path):
    """Read embedded artwork roles ('song', 'album', 'artist', 'composer') across FLAC, ID3, OGG/Opus, and MP4."""
    out = {}
    first_any = None
    try:
        m = MutagenFile(path)
        if m is None:
            return out
        # 1. FLAC / native pictures list
        if hasattr(m, "pictures") and m.pictures:
            for p in m.pictures:
                data = getattr(p, "data", None)
                if not data:
                    continue
                b = bytes(data)
                if first_any is None:
                    first_any = b
                role = _map_picture_role(getattr(p, "type", None))
                if role and role not in out:
                    out[role] = b
        tags = m.tags or {}
        # 2. ID3v2 APIC frames (MP3 / WAV / AIFF) — do NOT break on first!
        if hasattr(tags, "getall"):
            apics = tags.getall("APIC") or []
            for apic in apics:
                data = getattr(apic, "data", None)
                if not data:
                    continue
                b = bytes(data)
                if first_any is None:
                    first_any = b
                role = _map_picture_role(getattr(apic, "type", None))
                if role and role not in out:
                    out[role] = b
        # 3. OGG Vorbis / Opus METADATA_BLOCK_PICTURE (base64-encoded FLAC Picture)
        mbp_vals = []
        if hasattr(tags, "keys"):
            for k in tags.keys():
                if str(k).lower() == "metadata_block_picture":
                    vals = tags.get(k) or []
                    if isinstance(vals, (list, tuple)):
                        mbp_vals.extend(vals)
                    else:
                        mbp_vals.append(vals)
        if mbp_vals:
            import base64
            from mutagen.flac import Picture
            for b64 in mbp_vals:
                try:
                    raw_b64 = b64.encode("ascii") if isinstance(b64, str) else bytes(b64)
                    pic = Picture(base64.b64decode(raw_b64))
                    if not pic.data:
                        continue
                    b = bytes(pic.data)
                    if first_any is None:
                        first_any = b
                    role = _map_picture_role(getattr(pic, "type", None))
                    if role and role not in out:
                        out[role] = b
                except Exception:
                    continue
        # 4. M4A / MP4 / ALAC covr atoms
        if "covr" in tags and tags["covr"]:
            covr = tags["covr"]
            if len(covr) >= 1 and "song" not in out:
                b0 = bytes(covr[0])
                out["song"] = b0
                if first_any is None:
                    first_any = b0
            if len(covr) >= 2 and "album" not in out:
                out["album"] = bytes(covr[1])
        # Fallback: if 'song' is missing, reuse the first embedded picture
        if "song" not in out and first_any is not None:
            out["song"] = first_any
    except Exception:
        pass
    return out


def _extract_embedded_cover_bytes(path, role="song"):
    """Lazily read embedded artwork bytes for a role (never stored in SQLite)."""
    arts = extract_embedded_artworks(path)
    return arts.get(role) or (arts.get("song") if role == "album" else None)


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
                CREATE TABLE IF NOT EXISTS track_overrides (
                    path TEXT PRIMARY KEY,
                    title TEXT,
                    artist TEXT,
                    album_artist TEXT,
                    album TEXT,
                    composer TEXT,
                    song_art_path TEXT,
                    lyrics_override TEXT,
                    updated_ts REAL NOT NULL DEFAULT 0.0
                );
                CREATE TABLE IF NOT EXISTS entity_art_overrides (
                    kind TEXT NOT NULL,
                    key_norm TEXT NOT NULL,
                    art_path TEXT NOT NULL,
                    updated_ts REAL NOT NULL DEFAULT 0.0,
                    PRIMARY KEY (kind, key_norm)
                );
                CREATE TABLE IF NOT EXISTS cover_url_cache (
                    cache_key TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    updated_ts REAL NOT NULL DEFAULT 0.0
                );
                CREATE INDEX IF NOT EXISTS idx_tracks_root
                    ON tracks(root_folder, filename);
                CREATE INDEX IF NOT EXISTS idx_tracks_album
                    ON tracks(album, album_artist_group);
                CREATE INDEX IF NOT EXISTS idx_entities_kind_name
                    ON track_entities(kind, name);
            """)
            # Seamless migration for existing DBs created before lyrics_override existed
            cols = {r[1] for r in conn.execute("PRAGMA table_info(track_overrides)").fetchall()}
            if "lyrics_override" not in cols:
                conn.execute("ALTER TABLE track_overrides ADD COLUMN lyrics_override TEXT")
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
            # Load any manual non-destructive overrides so Rescan NEVER clobbers edited artist/composer groups
            ov_map = {}
            for i in range(0, len(rows), 200):
                bpaths = [r["path"] for r in rows[i:i + 200]]
                ph = ",".join("?" for _ in bpaths)
                for ovr in c.execute(f"SELECT * FROM track_overrides WHERE path IN ({ph})", tuple(bpaths)).fetchall():
                    ov_map[ovr["path"]] = dict(ovr)
            ent_params = []
            for r in rows:
                ov = ov_map.get(r["path"])
                eff_artists = split_multi_tag(ov["artist"]) if (ov and ov.get("artist")) else r["artists"]
                eff_composers = split_multi_tag(ov["composer"]) if (ov and ov.get("composer")) else r["composers"]
                for a in eff_artists:
                    ent_params.append((r["path"], "artist", a))
                for comp in eff_composers:
                    ent_params.append((r["path"], "composer", comp))
            if ent_params:
                c.executemany(
                    "INSERT OR IGNORE INTO track_entities (path, kind, name) VALUES (?, ?, ?)",
                    ent_params,
                )
            c.commit()

    # ----------------------------------------------------------- Non-Destructive Tag & Artwork Overrides
    def get_track_override(self, path):
        if not path:
            return None
        cur = self._conn().execute("SELECT * FROM track_overrides WHERE path = ?", (path,))
        row = cur.fetchone()
        return dict(row) if row else None

    def get_effective_track(self, path):
        """Return base track dict merged with any non-destructive track_overrides row."""
        cur = self._conn().execute("SELECT * FROM tracks WHERE path = ?", (path,))
        row = cur.fetchone()
        d = dict(row) if row else {
            "path": path, "filename": os.path.basename(path or ""),
            "title": os.path.splitext(os.path.basename(path or ""))[0],
            "artist": "", "album": "", "album_artist": "", "album_artist_group": "",
            "composer": "", "duration": 0.0,
        }
        ov = self.get_track_override(path)
        if ov:
            for k in ("title", "artist", "album_artist", "album", "composer"):
                val = ov.get(k)
                if val is not None and str(val).strip() != "":
                    d[k] = str(val).strip()
            if ov.get("album_artist") or ov.get("artist"):
                d["album_artist_group"] = (d.get("album_artist") or d.get("artist") or "").strip()
            if ov.get("song_art_path"):
                d["song_art_path"] = ov["song_art_path"]
            lrc_ov = ov.get("lyrics_override")
            if lrc_ov is not None and str(lrc_ov).strip() != "":
                d["lyrics_override"] = str(lrc_ov)
        return d

    def set_track_override(
        self, path, title=None, artist=None, album_artist=None, album=None,
        composer=None, song_art_path=None, lyrics_override=None,
    ):
        """Save non-destructive manual edits for a track and re-index its entity links."""
        if not path:
            return
        with self._write_lock:
            c = self._conn()
            cur = c.execute("SELECT * FROM track_overrides WHERE path = ?", (path,))
            ov_row = cur.fetchone()
            existing = dict(ov_row) if ov_row else {}
            def _pick(new_v, old_k):
                return existing.get(old_k) if new_v is None else (str(new_v).strip() if new_v != "" else "")
            nt = _pick(title, "title")
            na = _pick(artist, "artist")
            naa = _pick(album_artist, "album_artist")
            nalb = _pick(album, "album")
            nc = _pick(composer, "composer")
            nsap = _pick(song_art_path, "song_art_path")
            if lyrics_override is None:
                nlrc = existing.get("lyrics_override")
            else:
                norm_lrc = str(lyrics_override).replace("\r\n", "\n").strip()
                nlrc = norm_lrc if norm_lrc != "" else ""
            c.execute(
                """
                INSERT INTO track_overrides (
                    path, title, artist, album_artist, album, composer,
                    song_art_path, lyrics_override, updated_ts
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    title=excluded.title, artist=excluded.artist,
                    album_artist=excluded.album_artist, album=excluded.album,
                    composer=excluded.composer, song_art_path=excluded.song_art_path,
                    lyrics_override=excluded.lyrics_override,
                    updated_ts=excluded.updated_ts
                """,
                (path, nt, na, naa, nalb, nc, nsap, nlrc, time.time()),
            )
            base_row = c.execute("SELECT artist, composer FROM tracks WHERE path = ?", (path,)).fetchone()
            base_a = base_row["artist"] if base_row else ""
            base_c = base_row["composer"] if base_row else ""
            eff_a = split_multi_tag(na if (na is not None and na != "") else base_a)
            eff_c = split_multi_tag(nc if (nc is not None and nc != "") else base_c)
            c.execute("DELETE FROM track_entities WHERE path = ?", (path,))
            ent_params = [(path, "artist", a) for a in eff_a] + [(path, "composer", x) for x in eff_c]
            if ent_params:
                c.executemany(
                    "INSERT OR IGNORE INTO track_entities (path, kind, name) VALUES (?, ?, ?)",
                    ent_params,
                )
            c.commit()

    def clear_track_song_art(self, path):
        with self._write_lock:
            c = self._conn()
            c.execute("UPDATE track_overrides SET song_art_path = '', updated_ts = ? WHERE path = ?", (time.time(), path))
            c.commit()

    def set_entity_art_override(self, kind, key, art_path):
        kn = _norm_name(key)
        if not kn:
            return
        with self._write_lock:
            c = self._conn()
            if art_path:
                c.execute(
                    """
                    INSERT INTO entity_art_overrides (kind, key_norm, art_path, updated_ts)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(kind, key_norm) DO UPDATE SET art_path=excluded.art_path, updated_ts=excluded.updated_ts
                    """,
                    (str(kind), kn, str(art_path), time.time()),
                )
            else:
                c.execute("DELETE FROM entity_art_overrides WHERE kind = ? AND key_norm = ?", (str(kind), kn))
            c.commit()

    def get_entity_art_override(self, kind, key):
        kn = _norm_name(key)
        if not kn:
            return ""
        row = self._conn().execute(
            "SELECT art_path FROM entity_art_overrides WHERE kind = ? AND key_norm = ?",
            (str(kind), kn),
        ).fetchone()
        p = str(row["art_path"]) if row else ""
        return p if (p and os.path.isfile(p)) else ""

    def get_cached_cover_url(self, cache_key):
        if not cache_key:
            return ""
        row = self._conn().execute("SELECT url FROM cover_url_cache WHERE cache_key = ?", (cache_key,)).fetchone()
        return str(row["url"]) if row else ""

    def set_cached_cover_url(self, cache_key, url):
        if not cache_key or not url:
            return
        with self._write_lock:
            self._conn().execute(
                """
                INSERT INTO cover_url_cache (cache_key, url, updated_ts)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET url=excluded.url, updated_ts=excluded.updated_ts
                """,
                (cache_key, str(url), time.time()),
            )
            self._conn().commit()

    def library_stats(self):
        c = self._conn()
        t_cnt = c.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
        a_cnt = c.execute("SELECT COUNT(DISTINCT name) FROM track_entities WHERE kind='artist'").fetchone()[0]
        al_cnt = c.execute("SELECT COUNT(DISTINCT album) FROM tracks WHERE album != ''").fetchone()[0]
        ov_cnt = c.execute("SELECT COUNT(*) FROM track_overrides").fetchone()[0]
        return {"tracks": int(t_cnt), "artists": int(a_cnt), "albums": int(al_cnt), "overrides": int(ov_cnt)}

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

        norm_q = _norm_name(name)
        pic_url = ""
        last_err = "no_result"

        # 1) iTunes Search first (locked v5.5 priority — vast & reliable CDN)
        if not self._stop.is_set() and self._enabled:
            try:
                it_url = f"https://itunes.apple.com/search?term={urllib.parse.quote(name)}&entity=musicArtist&limit=3"
                it_req = urllib.request.Request(it_url, headers={"User-Agent": _MB_UA})
                with urllib.request.urlopen(it_req, timeout=5.0) as ir:
                    it_data = json.loads(ir.read().decode("utf-8", errors="ignore"))
                for it in it_data.get("results") or []:
                    if _norm_name(it.get("artistName", "")) == norm_q:
                        aid = it.get("artistId")
                        if aid:
                            alb_u = f"https://itunes.apple.com/lookup?id={aid}&entity=album&limit=1"
                            with urllib.request.urlopen(urllib.request.Request(alb_u, headers={"User-Agent": _MB_UA}), timeout=5.0) as ar:
                                adata = json.loads(ar.read().decode("utf-8", errors="ignore"))
                            for arow in adata.get("results") or []:
                                art = arow.get("artworkUrl100") or ""
                                if art:
                                    pic_url = art.replace("100x100bb", "400x400bb")
                                    break
                        break
            except Exception as exc:
                last_err = type(exc).__name__

        # 2) Deezer limit=5 with STRICT exact normalized name match + highest fan count (fixes Michael Jackson mixups!)
        if not pic_url and not self._stop.is_set() and self._enabled:
            url = f"https://api.deezer.com/search/artist?q={urllib.parse.quote(name)}&limit=5"
            req = urllib.request.Request(url, headers={"User-Agent": _DEEZER_UA})
            try:
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    raw = resp.read()
                data = json.loads(raw.decode("utf-8", errors="ignore"))
                items = [it for it in (data.get("data") or []) if isinstance(it, dict)]
                exact = [it for it in items if _norm_name(it.get("name", "")) == norm_q]
                candidates = exact if exact else items[:1]
                if exact:
                    candidates.sort(key=lambda it: int(it.get("nb_fan") or 0), reverse=True)
                best = candidates[0] if candidates else None
                if best:
                    pic_url = best.get("picture_big") or best.get("picture_medium") or best.get("picture") or ""
            except Exception as exc:
                if last_err == "no_result":
                    last_err = type(exc).__name__

        # 3) MusicBrainz (strict >= 1.15s rate limit) -> Wikidata / Wikimedia Commons verified artist portrait
        if not pic_url and not self._stop.is_set() and self._enabled:
            self._stop.wait(_MB_MIN_INTERVAL)
            if self._stop.is_set() or not self._enabled:
                return
            try:
                mb_url = f"https://musicbrainz.org/ws/2/artist/?query=artist:{urllib.parse.quote(name)}&fmt=json&limit=3"
                mb_req = urllib.request.Request(mb_url, headers={"User-Agent": _MB_UA})
                with urllib.request.urlopen(mb_req, timeout=6.0) as mb_resp:
                    mb_data = json.loads(mb_resp.read().decode("utf-8", errors="ignore"))
                artists = mb_data.get("artists") or []
                match_id = ""
                for a in artists:
                    if isinstance(a, dict) and _norm_name(a.get("name", "")) == norm_q:
                        match_id = a.get("id") or ""
                        break
                if match_id:
                    self._stop.wait(_MB_MIN_INTERVAL)
                    if not self._stop.is_set() and self._enabled:
                        rel_url = f"https://musicbrainz.org/ws/2/artist/{match_id}?inc=url-rels&fmt=json"
                        rel_req = urllib.request.Request(rel_url, headers={"User-Agent": _MB_UA})
                        with urllib.request.urlopen(rel_req, timeout=6.0) as rr:
                            rel_data = json.loads(rr.read().decode("utf-8", errors="ignore"))
                        wiki_id = ""
                        for rel in rel_data.get("relations") or []:
                            res_u = (rel.get("url") or {}).get("resource", "")
                            if "wikidata.org/wiki/" in res_u:
                                wiki_id = res_u.rsplit("/", 1)[-1]
                                break
                        if wiki_id:
                            wd_url = f"https://www.wikidata.org/wiki/Special:EntityData/{wiki_id}.json"
                            wd_req = urllib.request.Request(wd_url, headers={"User-Agent": _MB_UA})
                            with urllib.request.urlopen(wd_req, timeout=6.0) as wr:
                                wd = json.loads(wr.read().decode("utf-8", errors="ignore"))
                            ent = (wd.get("entities") or {}).get(wiki_id) or {}
                            p18 = ((ent.get("claims") or {}).get("P18") or [{}])[0]
                            fname = (((p18.get("mainsnak") or {}).get("datavalue") or {}).get("value") or "")
                            if fname:
                                commons = fname.replace(" ", "_")
                                pic_url = f"https://commons.wikimedia.org/wiki/Special:FilePath/{urllib.parse.quote(commons)}?width=400"
            except Exception as exc:
                if last_err == "no_result":
                    last_err = type(exc).__name__

        # 4) Wikipedia REST summary fallback
        if not pic_url and not self._stop.is_set() and self._enabled:
            self._stop.wait(0.15)
            if self._stop.is_set() or not self._enabled:
                return
            wiki_title = "_".join(name.strip().split())
            wiki_url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(wiki_title)}"
            wiki_req = urllib.request.Request(wiki_url, headers={"User-Agent": _MB_UA})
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


class LyricsFetcher:
    """Fetches synced/plain lyrics from LRCLIB ONLY when embedded/local lyrics are absent."""

    def __init__(self, cache_dir, on_ready=None):
        self.cache_dir = os.path.abspath(cache_dir)
        os.makedirs(self.cache_dir, exist_ok=True)
        self._on_ready = on_ready
        self._q = queue.Queue()
        self._pending = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="LyricsFetcher", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._q.put(None)

    @staticmethod
    def _key(title, artist, album=""):
        raw = f"{_norm_name(title)}|{_norm_name(artist)}|{_norm_name(album)}"
        return hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()

    def get_cached_lrc(self, title, artist, album=""):
        if not title:
            return ""
        k = self._key(title, artist, album)
        p = os.path.join(self.cache_dir, f"{k}.lrc")
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            try:
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    return f.read()
            except OSError:
                return ""
        return ""

    def request_fetch(self, track_path, title, artist, album="", duration_sec=0.0):
        if not title or self._stop.is_set():
            return
        k = self._key(title, artist, album)
        p = os.path.join(self.cache_dir, f"{k}.lrc")
        miss_p = os.path.join(self.cache_dir, f"{k}.miss")
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            return
        if os.path.isfile(miss_p):
            try:
                if (time.time() - os.path.getmtime(miss_p)) < _MISS_TTL_SEC:
                    return
            except OSError:
                pass
        with self._lock:
            if k in self._pending:
                return
            self._pending.add(k)
        self._q.put((k, track_path, title, artist, album, float(duration_sec or 0.0)))

    def _run(self):
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            k, track_path, title, artist, album, dur = item
            lrc_p = os.path.join(self.cache_dir, f"{k}.lrc")
            miss_p = os.path.join(self.cache_dir, f"{k}.miss")
            try:
                params = {"track_name": title.strip()}
                if artist:
                    params["artist_name"] = artist.strip()
                if album:
                    params["album_name"] = album.strip()
                if dur and dur > 1.0:
                    params["duration"] = str(int(round(dur)))
                url = f"https://lrclib.net/api/get?{urllib.parse.urlencode(params)}"
                req = urllib.request.Request(url, headers={"User-Agent": _MB_UA})
                with urllib.request.urlopen(req, timeout=6.0) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                txt = data.get("syncedLyrics") or data.get("plainLyrics") or ""
                if txt.strip():
                    tmp = lrc_p + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        f.write(txt)
                    os.replace(tmp, lrc_p)
                    if os.path.isfile(miss_p):
                        try:
                            os.remove(miss_p)
                        except OSError:
                            pass
                    if self._on_ready is not None:
                        self._on_ready(track_path, txt)
                else:
                    with open(miss_p, "w", encoding="utf-8") as f:
                        f.write("empty")
            except Exception:
                try:
                    with open(miss_p, "w", encoding="utf-8") as f:
                        f.write("miss")
                except OSError:
                    pass
            finally:
                with self._lock:
                    self._pending.discard(k)


def lookup_public_cover_url(artist, album, title=""):
    """Resolve a public HTTPS album art URL (iTunes / Cover Art Archive) for Discord Rich Presence."""
    q_parts = [p.strip() for p in (artist, album or title) if p and p.strip()]
    if not q_parts:
        return ""
    term = " ".join(q_parts)
    try:
        u = f"https://itunes.apple.com/search?term={urllib.parse.quote(term)}&entity=album&limit=3"
        req = urllib.request.Request(u, headers={"User-Agent": _MB_UA})
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        for r in data.get("results") or []:
            art = r.get("artworkUrl100") or ""
            if art.startswith("https://"):
                return art.replace("100x100bb", "512x512bb")
    except Exception:
        pass
    try:
        q = f'release:"{album or title}"' + (f' AND artist:"{artist}"' if artist else "")
        mb_u = f"https://musicbrainz.org/ws/2/release/?query={urllib.parse.quote(q)}&fmt=json&limit=1"
        req = urllib.request.Request(mb_u, headers={"User-Agent": _MB_UA})
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            mb = json.loads(resp.read().decode("utf-8", errors="ignore"))
        rels = mb.get("releases") or []
        if rels and rels[0].get("id"):
            return f"https://coverartarchive.org/release/{rels[0]['id']}/front-500"
    except Exception:
        pass
    return ""


ART_SOURCES_PERSON = (
    ("auto", "Auto (All Sources)"),
    ("itunes", "iTunes"),
    ("deezer", "Deezer"),
    ("musicbrainz", "MusicBrainz / Wikimedia"),
    ("wikipedia", "Wikipedia"),
)

ART_SOURCES_RELEASE = (
    ("auto", "Auto (All Sources)"),
    ("itunes", "iTunes"),
    ("coverart", "Cover Art Archive"),
    ("deezer", "Deezer"),
)


def _fetch_person_art_url(name, source):
    norm_q = _norm_name(name)
    if not norm_q:
        return ""
    if source == "deezer":
        u = f"https://api.deezer.com/search/artist?q={urllib.parse.quote(name)}&limit=5"
        req = urllib.request.Request(u, headers={"User-Agent": _DEEZER_UA})
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        items = [it for it in (data.get("data") or []) if isinstance(it, dict)]
        exact = [it for it in items if _norm_name(it.get("name", "")) == norm_q]
        cands = exact if exact else items[:1]
        if exact:
            cands.sort(key=lambda it: int(it.get("nb_fan") or 0), reverse=True)
        if cands:
            b = cands[0]
            return b.get("picture_xl") or b.get("picture_big") or b.get("picture_medium") or b.get("picture") or ""
        return ""

    if source == "musicbrainz":
        mb_u = f"https://musicbrainz.org/ws/2/artist/?query=artist:{urllib.parse.quote(name)}&fmt=json&limit=3"
        with urllib.request.urlopen(urllib.request.Request(mb_u, headers={"User-Agent": _MB_UA}), timeout=6.0) as resp:
            mb = json.loads(resp.read().decode("utf-8", errors="ignore"))
        match_id = ""
        for a in mb.get("artists") or []:
            if isinstance(a, dict) and _norm_name(a.get("name", "")) == norm_q:
                match_id = a.get("id") or ""
                break
        if not match_id:
            return ""
        time.sleep(_MB_MIN_INTERVAL)
        rel_u = f"https://musicbrainz.org/ws/2/artist/{match_id}?inc=url-rels&fmt=json"
        with urllib.request.urlopen(urllib.request.Request(rel_u, headers={"User-Agent": _MB_UA}), timeout=6.0) as resp:
            rel_data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        wiki_id = ""
        for rel in rel_data.get("relations") or []:
            res_u = (rel.get("url") or {}).get("resource", "")
            if "wikidata.org/wiki/" in res_u:
                wiki_id = res_u.rsplit("/", 1)[-1]
                break
        if not wiki_id:
            return ""
        wd_u = f"https://www.wikidata.org/wiki/Special:EntityData/{wiki_id}.json"
        with urllib.request.urlopen(urllib.request.Request(wd_u, headers={"User-Agent": _MB_UA}), timeout=6.0) as resp:
            wd = json.loads(resp.read().decode("utf-8", errors="ignore"))
        ent = (wd.get("entities") or {}).get(wiki_id) or {}
        p18 = ((ent.get("claims") or {}).get("P18") or [{}])[0]
        fname = (((p18.get("mainsnak") or {}).get("datavalue") or {}).get("value") or "")
        if fname:
            return f"https://commons.wikimedia.org/wiki/Special:FilePath/{urllib.parse.quote(fname.replace(' ', '_'))}?width=800"
        return ""

    if source == "wikipedia":
        wiki_title = "_".join(name.strip().split())
        w_u = f"https://en.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(wiki_title)}"
        with urllib.request.urlopen(urllib.request.Request(w_u, headers={"User-Agent": _MB_UA}), timeout=6.0) as resp:
            wdata = json.loads(resp.read().decode("utf-8", errors="ignore"))
        orig = (wdata.get("originalimage") or {}).get("source") or ""
        thumb = (wdata.get("thumbnail") or {}).get("source") or ""
        return orig or thumb

    if source == "itunes":
        it_u = f"https://itunes.apple.com/search?term={urllib.parse.quote(name)}&entity=musicArtist&limit=3"
        with urllib.request.urlopen(urllib.request.Request(it_u, headers={"User-Agent": _MB_UA}), timeout=6.0) as resp:
            it_data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        for it in it_data.get("results") or []:
            if _norm_name(it.get("artistName", "")) == norm_q and it.get("artistId"):
                alb_u = f"https://itunes.apple.com/lookup?id={it['artistId']}&entity=album&limit=1"
                with urllib.request.urlopen(urllib.request.Request(alb_u, headers={"User-Agent": _MB_UA}), timeout=6.0) as resp:
                    adata = json.loads(resp.read().decode("utf-8", errors="ignore"))
                for arow in adata.get("results") or []:
                    art = arow.get("artworkUrl100") or ""
                    if art:
                        return art.replace("100x100bb", "800x800bb")
        return ""
    return ""


def _fetch_release_art_url(artist, album, title, source):
    q_parts = [p.strip() for p in (artist, album or title) if p and p.strip()]
    if not q_parts:
        return ""
    term = " ".join(q_parts)

    if source == "itunes":
        entity = "album" if album else "song"
        u = f"https://itunes.apple.com/search?term={urllib.parse.quote(term)}&entity={entity}&limit=5"
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": _MB_UA}), timeout=6.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        results = data.get("results") or []
        norm_a = _norm_name(artist)
        if norm_a:
            exact = [r for r in results if _norm_name(r.get("artistName", "")) == norm_a]
            if exact:
                results = exact
        for r in results:
            art = r.get("artworkUrl100") or ""
            if art.startswith("https://"):
                return art.replace("100x100bb", "1000x1000bb")
        return ""

    if source == "coverart":
        rel_name = album or title
        q = f'release:"{rel_name}"' + (f' AND artist:"{artist}"' if artist else "")
        mb_u = f"https://musicbrainz.org/ws/2/release/?query={urllib.parse.quote(q)}&fmt=json&limit=5"
        with urllib.request.urlopen(urllib.request.Request(mb_u, headers={"User-Agent": _MB_UA}), timeout=5.0) as resp:
            mb = json.loads(resp.read().decode("utf-8", errors="ignore"))
        urls = [f"https://coverartarchive.org/release/{rel['id']}/front-500" for rel in (mb.get("releases") or []) if rel.get("id")]
        return urls[:4]

    if source == "deezer":
        kind_ep = "album" if album else "track"
        # Deezer strict field query finds albums reliably (plain concatenation often returns [])
        if album and artist:
            q_expr = f'artist:"{artist}" album:"{album}"'
        elif title and artist:
            q_expr = f'artist:"{artist}" track:"{title}"'
        else:
            q_expr = term
        u = f"https://api.deezer.com/search/{kind_ep}?q={urllib.parse.quote(q_expr)}&limit=5"
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": _DEEZER_UA}), timeout=5.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        items = [it for it in (data.get("data") or []) if isinstance(it, dict)]
        # Fallback to plain query if strict field query returned empty
        if not items:
            u2 = f"https://api.deezer.com/search/{kind_ep}?q={urllib.parse.quote(album or title or term)}&limit=5"
            with urllib.request.urlopen(urllib.request.Request(u2, headers={"User-Agent": _DEEZER_UA}), timeout=5.0) as resp:
                data2 = json.loads(resp.read().decode("utf-8", errors="ignore"))
            items = [it for it in (data2.get("data") or []) if isinstance(it, dict)]
        norm_a = _norm_name(artist)
        if norm_a:
            exact = [
                it for it in items
                if _norm_name(((it.get("artist") or {}).get("name") or "")) == norm_a
            ]
            if exact:
                items = exact
        for it in items:
            src_obj = it if kind_ep == "album" else (it.get("album") or {})
            art = src_obj.get("cover_xl") or src_obj.get("cover_big") or src_obj.get("cover_medium") or ""
            if art:
                return art
        # Final fallback: try track search for singles/EPs
        if kind_ep == "album" and title:
            return _fetch_release_art_url(artist, "", title, "deezer")
        return ""
    return ""


def fetch_online_artwork(kind, name="", artist="", album="", title="", source="auto", dest_dir="", max_dim=1000):
    """Fetch artwork from selected online source (or auto fallback chain) and cache locally as PNG.

    Returns (saved_path, source_label, error_msg). Never modifies source audio files.
    """
    is_person = kind in ("artist", "composer")
    src_defs = ART_SOURCES_PERSON if is_person else ART_SOURCES_RELEASE
    label_map = dict(src_defs)
    if source == "auto":
        order = [k for k, _ in src_defs if k != "auto"]
    else:
        order = [source] if source in label_map else []
    if not order:
        return "", "", "Unknown source"

    last_err = ""
    for sid in order:
        try:
            if is_person:
                url_res = _fetch_person_art_url(name, sid)
            else:
                url_res = _fetch_release_art_url(artist, album, title, sid)
            cand_urls = url_res if isinstance(url_res, list) else ([url_res] if url_res else [])
            if not cand_urls:
                last_err = f"Not found on {label_map[sid]}"
                continue
            img_bytes = b""
            for url in cand_urls:
                try:
                    # Use _MB_UA for Wikimedia / MusicBrainz / Cover Art Archive to avoid 403/429 rejections
                    ua = _MB_UA if sid in ("musicbrainz", "wikipedia", "coverart") else _DEEZER_UA
                    img_req = urllib.request.Request(url, headers={"User-Agent": ua})
                    with urllib.request.urlopen(img_req, timeout=5.0) as iresp:
                        raw_b = iresp.read()
                    if raw_b and len(raw_b) >= 256:
                        img_bytes = raw_b
                        break
                except Exception as dl_exc:
                    last_err = f"{label_map[sid]}: {type(dl_exc).__name__}"
                    continue
            if not img_bytes:
                if not last_err:
                    last_err = f"Empty image from {label_map[sid]}"
                continue
            os.makedirs(dest_dir, exist_ok=True)
            digest = hashlib.sha1(img_bytes).hexdigest()[:16]
            dst = os.path.join(dest_dir, f"{digest}.png")
            import io as _io
            from PIL import Image as _PILImage
            im = _PILImage.open(_io.BytesIO(img_bytes)).convert("RGBA")
            if im.width > max_dim or im.height > max_dim:
                im.thumbnail((max_dim, max_dim), _PILImage.Resampling.LANCZOS)
            im.save(dst, "PNG")
            return dst, label_map[sid], ""
        except Exception as exc:
            last_err = f"{label_map[sid]}: {type(exc).__name__}"
            continue
    return "", "", last_err or "No artwork found online"


LYRICS_SOURCES = (
    ("auto", "Auto (All Sources)"),
    ("lrclib_exact", "LRCLIB (Exact Synced)"),
    ("lrclib_search", "LRCLIB (Search Synced)"),
    ("lyrics_ovh", "lyrics.ovh (Plain)"),
    ("lrclib_plain", "LRCLIB (Plain Only)"),
)


def _fetch_lrclib_get(artist, title, album="", duration=0.0, plain_only=False):
    attempts = []
    if artist and (album or (duration and duration > 1.0)):
        p = {"track_name": title, "artist_name": artist}
        if album:
            p["album_name"] = album
        if duration and duration > 1.0:
            p["duration"] = str(int(round(duration)))
        attempts.append(p)
    p2 = {"track_name": title}
    if artist:
        p2["artist_name"] = artist
    attempts.append(p2)

    for params in attempts:
        url = f"https://lrclib.net/api/get?{urllib.parse.urlencode(params)}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": _MB_UA}), timeout=6.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            raise
        if not isinstance(data, dict):
            continue
        synced = (data.get("syncedLyrics") or "").strip()
        plain = (data.get("plainLyrics") or "").strip()
        if plain_only:
            if plain:
                return plain, False
        else:
            if synced:
                return synced, True
            if plain:
                return plain, False
    return "", False


def _fetch_lrclib_search(artist, title, duration=0.0, plain_only=False):
    q = f"{artist} {title}".strip() if artist else title.strip()
    if not q:
        return "", False
    url = f"https://lrclib.net/api/search?{urllib.parse.urlencode({'q': q})}"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": _MB_UA}), timeout=6.0) as resp:
        items = json.loads(resp.read().decode("utf-8", errors="ignore"))
    if not isinstance(items, list) or not items:
        return "", False
    norm_a = _norm_name(artist)

    def _score(it):
        s_txt = (it.get("syncedLyrics") or "").strip()
        p_txt = (it.get("plainLyrics") or "").strip()
        if plain_only and not p_txt:
            return None
        if not plain_only and not s_txt and not p_txt:
            return None
        has_sync = 0 if (not plain_only and s_txt) else 1
        a_match = 0 if (norm_a and norm_a in _norm_name(it.get("artistName", ""))) else 1
        it_dur = float(it.get("duration") or 0.0)
        d_diff = abs(it_dur - float(duration)) if (duration and duration > 1.0 and it_dur > 0) else 999.0
        return (has_sync, a_match, d_diff)

    scored = []
    for it in items:
        if isinstance(it, dict):
            sc = _score(it)
            if sc is not None:
                scored.append((sc, it))
    if not scored:
        return "", False
    scored.sort(key=lambda x: x[0])
    best = scored[0][1]
    if plain_only:
        return (best.get("plainLyrics") or "").strip(), False
    s_txt = (best.get("syncedLyrics") or "").strip()
    if s_txt:
        return s_txt, True
    return (best.get("plainLyrics") or "").strip(), False


def _fetch_lyrics_ovh(artist, title):
    if not artist or not title:
        return "", False
    url = f"https://api.lyrics.ovh/v1/{urllib.parse.quote(artist)}/{urllib.parse.quote(title)}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": _MB_UA}), timeout=6.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return "", False
        raise
    txt = (data.get("lyrics") or "").replace("\r\n", "\n").strip()
    return (txt, False) if txt else ("", False)


def fetch_online_lyrics(artist="", title="", album="", duration=0.0, source="auto"):
    """Fetch synced or plain lyrics from the selected public repository (or auto chain).

    Returns (lyrics_text, is_synced, source_label, error_msg). Never modifies audio files.
    """
    title_c = (title or "").strip()
    artist_raw = (artist or "").strip()
    album_c = (album or "").strip()
    if not title_c:
        return "", False, "", "Enter a song title first"

    artist_cands = []
    if artist_raw:
        parts = split_multi_tag(artist_raw)
        if parts and parts[0].strip():
            artist_cands.append(parts[0].strip())
        if artist_raw not in artist_cands:
            artist_cands.append(artist_raw)
    else:
        artist_cands.append("")

    label_map = dict(LYRICS_SOURCES)
    if source == "auto":
        order = ["lrclib_exact", "lrclib_search", "lyrics_ovh"]
    elif source in label_map:
        order = [source]
    else:
        return "", False, "", "Unknown lyrics source"

    fallback_plain = None  # (txt, label) when auto gets plain first but checks search for synced
    last_err = ""
    for sid in order:
        short_lbl = {
            "lrclib_exact": "LRCLIB Exact",
            "lrclib_search": "LRCLIB Search",
            "lyrics_ovh": "lyrics.ovh",
            "lrclib_plain": "LRCLIB Plain",
        }.get(sid, label_map[sid])
        try:
            for a_cand in artist_cands:
                if sid == "lrclib_exact":
                    txt, is_syn = _fetch_lrclib_get(a_cand, title_c, album_c, duration, plain_only=False)
                elif sid == "lrclib_search":
                    txt, is_syn = _fetch_lrclib_search(a_cand, title_c, duration, plain_only=False)
                elif sid == "lyrics_ovh":
                    txt, is_syn = _fetch_lyrics_ovh(a_cand, title_c)
                elif sid == "lrclib_plain":
                    txt, is_syn = _fetch_lrclib_get(a_cand, title_c, album_c, duration, plain_only=True)
                    if not txt:
                        txt, is_syn = _fetch_lrclib_search(a_cand, title_c, duration, plain_only=True)
                else:
                    txt, is_syn = "", False
                if txt:
                    if source == "auto" and not is_syn and sid == "lrclib_exact":
                        if fallback_plain is None:
                            fallback_plain = (txt, short_lbl)
                        break  # Still check lrclib_search for a synced copy
                    return txt, bool(is_syn), short_lbl, ""
            if sid == "lrclib_exact" and fallback_plain is not None:
                continue
            last_err = f"Not found on {short_lbl}"
        except Exception as exc:
            last_err = f"{short_lbl}: {type(exc).__name__}"
            continue

    if fallback_plain is not None:
        return fallback_plain[0], False, fallback_plain[1], ""
    return "", False, "", last_err or "No lyrics found online"
