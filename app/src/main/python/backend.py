# VibeMusic Android Python backend (runs via Chaquopy inside APK)
import json
import os
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import re

try:
    import yt_dlp
except Exception:
    yt_dlp = None

_storage = None
_resolver = None
_state = {
    "db_path": "",
}


class Storage:
    def __init__(self, db_path):
        self.db_path = db_path
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._init_db()

    def _conn(self):
        return sqlite3.connect(self.db_path, timeout=15)

    def _init_db(self):
        with self._conn() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tracks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT,
                    artist TEXT,
                    service TEXT,
                    url TEXT,
                    cover_url TEXT DEFAULT '',
                    liked INTEGER DEFAULT 0,
                    position INTEGER DEFAULT 0
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS stream_cache (
                    cache_key TEXT PRIMARY KEY,
                    stream_url TEXT,
                    duration REAL DEFAULT 0.0,
                    expires_at REAL DEFAULT 0.0
                )
            """)

    def get_setting(self, key, default=""):
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row[0] if row else default

    def set_setting(self, key, value):
        with self._lock:
            with self._conn() as conn:
                conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(value)))

    def get_cached_stream(self, cache_key):
        try:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT stream_url, duration, expires_at FROM stream_cache WHERE cache_key = ?",
                    (cache_key,),
                ).fetchone()
                if row and row[2] and float(row[2]) > time.time():
                    return row[0], float(row[1] or 0.0)
        except Exception:
            pass
        return None, 0.0

    def set_cached_stream(self, cache_key, stream_url, duration=0.0, ttl=10800):
        if not stream_url:
            return
        try:
            with self._lock:
                with self._conn() as conn:
                    conn.execute(
                        "INSERT OR REPLACE INTO stream_cache (cache_key, stream_url, duration, expires_at) VALUES (?, ?, ?, ?)",
                        (cache_key, stream_url, float(duration or 0.0), time.time() + float(ttl)),
                    )
        except Exception:
            pass

    def get_tracks(self):
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, title, artist, service, url, cover_url, liked FROM tracks ORDER BY position ASC, id ASC"
            ).fetchall()
        return [
            {
                "id": r[0],
                "title": r[1] or "Без названия",
                "artist": r[2] or "",
                "service": r[3] or "soundcloud",
                "url": r[4] or "",
                "cover_url": r[5] or "",
                "liked": bool(r[6]),
            }
            for r in rows
        ]

    def add_track(self, title, artist, service, url, cover_url=""):
        with self._lock:
            with self._conn() as conn:
                max_pos = conn.execute("SELECT COALESCE(MAX(position), 0) FROM tracks").fetchone()[0]
                cur = conn.execute(
                    "INSERT INTO tracks (title, artist, service, url, cover_url, liked, position) VALUES (?, ?, ?, ?, ?, 0, ?)",
                    (title, artist, service, url, cover_url or "", int(max_pos) + 1),
                )
                return cur.lastrowid

    def delete_track(self, idx):
        tracks = self.get_tracks()
        if 0 <= idx < len(tracks):
            tid = tracks[idx]["id"]
            with self._lock:
                with self._conn() as conn:
                    conn.execute("DELETE FROM tracks WHERE id = ?", (tid,))
            return True
        return False

    def toggle_like(self, idx):
        tracks = self.get_tracks()
        if 0 <= idx < len(tracks):
            t = tracks[idx]
            new_val = 0 if t["liked"] else 1
            with self._lock:
                with self._conn() as conn:
                    conn.execute("UPDATE tracks SET liked = ? WHERE id = ?", (new_val, t["id"]))
            return bool(new_val)
        return False


class Resolver:
    def __init__(self, storage):
        self.storage = storage
        self._mem = {}
        self._ttl = 10800
        self._lock = threading.Lock()

    def _key(self, track):
        return f"{track.get('service')}|{track.get('artist','')}|{track.get('title','')}|{track.get('url','')}"

    def _ydl_extract(self, target):
        if yt_dlp is None:
            return None, 0.0
        opts = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "format": "bestaudio[ext=m4a]/bestaudio[ext=mp3]/bestaudio/best",
            "socket_timeout": 10,
            "extract_flat": False,
        }
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target, download=False)
                if "entries" in info and info["entries"]:
                    info = info["entries"][0]
                return info.get("url"), float(info.get("duration") or 0.0)
        except Exception:
            return None, 0.0

    def resolve_stream(self, track):
        key = self._key(track)
        with self._lock:
            c = self._mem.get(key)
            if c and (time.time() - c[2]) < self._ttl:
                return c[0], c[1]
        s_url, s_dur = self.storage.get_cached_stream(key)
        if s_url:
            with self._lock:
                self._mem[key] = (s_url, s_dur, time.time())
            return s_url, s_dur

        url = track.get("url", "")
        title = track.get("title", "")
        artist = track.get("artist", "")
        stream, dur = None, 0.0
        if url.startswith("http") and ("soundcloud.com" in url or "youtube.com" in url or "youtu.be" in url):
            stream, dur = self._ydl_extract(url)
        if not stream:
            q = f"{artist} {title}".strip() or title
            stream, dur = self._ydl_extract(f"scsearch1:{q}")
            if not stream:
                stream, dur = self._ydl_extract(f"ytsearch1:{q}")
        if stream:
            with self._lock:
                self._mem[key] = (stream, dur, time.time())
            self.storage.set_cached_stream(key, stream, dur, ttl=self._ttl)
        return stream, dur

    def search(self, query, limit=8):
        if yt_dlp is None:
            return []
        opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "skip_download": True,
        }
        results = []
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"scsearch{limit}:{query}", download=False)
                for e in (info.get("entries") or []):
                    results.append({
                        "title": e.get("title") or query,
                        "artist": e.get("uploader") or "",
                        "service": "soundcloud",
                        "url": e.get("url") or e.get("webpage_url") or "",
                        "cover_url": e.get("thumbnail") or "",
                    })
        except Exception:
            pass
        return results


def init(db_path):
    global _storage, _resolver
    _state["db_path"] = db_path
    _storage = Storage(db_path)
    _resolver = Resolver(_storage)
    return "OK"


def get_tracks_json():
    return json.dumps(_storage.get_tracks(), ensure_ascii=False)


def get_settings_json():
    keys = ["volume", "speed", "shuffle", "repeat", "accent", "winter"]
    data = {k: _storage.get_setting(k, "") for k in keys}
    return json.dumps(data, ensure_ascii=False)


def set_setting(key, value):
    _storage.set_setting(key, value)
    return "OK"


def resolve_track_json(idx):
    tracks = _storage.get_tracks()
    idx = int(idx)
    if idx < 0 or idx >= len(tracks):
        return json.dumps({"ok": False, "error": "Invalid index"})
    t = tracks[idx]
    stream, dur = _resolver.resolve_stream(t)
    if not stream:
        return json.dumps({"ok": False, "error": "Stream not found"})
    return json.dumps({
        "ok": True,
        "stream_url": stream,
        "duration": dur,
        "title": t["title"],
        "artist": t["artist"],
        "cover_url": t["cover_url"],
    }, ensure_ascii=False)


def search_and_add_json(query):
    items = _resolver.search(query, limit=1)
    if not items:
        return json.dumps({"ok": False, "error": "Не найдено"})
    it = items[0]
    _storage.add_track(it["title"], it["artist"], it["service"], it["url"], it["cover_url"])
    return json.dumps({"ok": True, "tracks": _storage.get_tracks()}, ensure_ascii=False)


def add_url_json(url):
    if not url or not url.startswith("http"):
        return json.dumps({"ok": False, "error": "Неверная ссылка"})
    service = "soundcloud" if "soundcloud" in url else ("youtube" if "youtu" in url else "url")
    title = url
    artist = ""
    cover = ""
    if yt_dlp is not None:
        try:
            with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True}) as ydl:
                info = ydl.extract_info(url, download=False)
                title = info.get("title") or url
                artist = info.get("uploader") or ""
                cover = info.get("thumbnail") or ""
        except Exception:
            pass
    _storage.add_track(title, artist, service, url, cover)
    return json.dumps({"ok": True, "tracks": _storage.get_tracks()}, ensure_ascii=False)


def delete_track_json(idx):
    _storage.delete_track(int(idx))
    return json.dumps({"ok": True, "tracks": _storage.get_tracks()}, ensure_ascii=False)


def toggle_like_json(idx):
    liked = _storage.toggle_like(int(idx))
    return json.dumps({"ok": True, "liked": liked, "tracks": _storage.get_tracks()}, ensure_ascii=False)
