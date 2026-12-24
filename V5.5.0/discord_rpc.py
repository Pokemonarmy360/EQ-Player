"""Zero-dependency Discord Rich Presence (Windows Named Pipe IPC) for EQ Player."""

import json
import os
import struct
import sys
import threading
import time
import uuid

# Replace with your Discord Application Client ID from https://discord.com/developers/applications
# Upload your logo under Rich Presence -> Art Assets with key name: app_icon
DEFAULT_DISCORD_CLIENT_ID = ""
DEFAULT_BUTTON_LABEL = "Get EQ Player"
DEFAULT_BUTTON_URL = "https://github.com/Pokemonarmy360/EQ-Player"

_OP_HANDSHAKE = 0
_OP_FRAME = 1
_OP_CLOSE = 2
_ACTIVITY_LISTENING = 2


class DiscordRPC:
    """Background Discord Rich Presence client using native Windows named pipes."""

    def __init__(self, client_id=None, button_label=DEFAULT_BUTTON_LABEL, button_url=DEFAULT_BUTTON_URL):
        self.client_id = str(client_id if client_id is not None else DEFAULT_DISCORD_CLIENT_ID).strip()
        self.button_label = button_label
        self.button_url = button_url
        self._pipe = None
        self._lock = threading.Lock()
        self._connected = False
        self._last_state = None
        self._last_start_ts = None
        self._last_connect_try = 0.0
        self._enabled = bool(self.client_id)
        self._stop = threading.Event()
        self._pending = None
        self._wake = threading.Event()
        self._thread = None
        if sys.platform == "win32" and self._enabled:
            self._thread = threading.Thread(target=self._run, name="DiscordRPC", daemon=True)
            self._thread.start()

    @property
    def status_text(self):
        if not self.client_id:
            return "No Client ID"
        if self._connected:
            return "Connected"
        return "Waiting for Discord"

    @property
    def connected(self):
        return bool(self._connected)

    def set_client_id(self, client_id):
        cid = str(client_id or "").strip()
        if cid == self.client_id:
            return
        self.client_id = cid
        self._enabled = bool(cid)
        self._close_pipe()
        if sys.platform == "win32" and self._enabled and (self._thread is None or not self._thread.is_alive()):
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="DiscordRPC", daemon=True)
            self._thread.start()
        self._wake.set()

    def _open_pipe(self):
        if sys.platform != "win32" or not self.client_id:
            return False
        for idx in range(10):
            path = rf"\\.\pipe\discord-ipc-{idx}"
            try:
                f = open(path, "r+b", buffering=0)
                self._pipe = f
                self._send(_OP_HANDSHAKE, {"v": 1, "client_id": self.client_id})
                # Read handshake reply frame
                hdr = self._pipe.read(8)
                if not hdr or len(hdr) < 8:
                    raise OSError("Incomplete Discord handshake header")
                _op, length = struct.unpack("<II", hdr)
                if length > 0:
                    self._pipe.read(length)
                self._connected = True
                return True
            except Exception:
                self._close_pipe()
        return False

    def _close_pipe(self):
        self._connected = False
        p = self._pipe
        self._pipe = None
        if p is not None:
            try:
                p.close()
            except Exception:
                pass

    def _send(self, opcode, payload):
        if self._pipe is None:
            raise OSError("Pipe closed")
        data = json.dumps(payload).encode("utf-8")
        frame = struct.pack("<II", opcode, len(data)) + data
        self._pipe.write(frame)

    def update_track(
        self,
        title,
        artist,
        album="",
        bit_depth="",
        sample_rate_khz="",
        codec="",
        duration_sec=0.0,
        position_sec=0.0,
        playing=True,
        cover_url="",
    ):
        """Queue a Rich Presence update using the narrow-DM-safe layout."""
        if not self._enabled or not title:
            return
        # Codec placed LAST so narrow DM sidebars cleanly show: Artist · 16-bit · 44.1 kHz
        state_parts = []
        if artist:
            state_parts.append(str(artist).strip())
        if bit_depth:
            state_parts.append(str(bit_depth).strip())
        if sample_rate_khz:
            state_parts.append(str(sample_rate_khz).strip())
        if codec:
            state_parts.append(str(codec).strip().upper())
        state_str = " \u00b7 ".join(p for p in state_parts if p)[:128] or "Local Audio"

        has_cover = bool(cover_url and cover_url.startswith("https://"))
        assets = {
            "large_image": cover_url if has_cover else "app_icon",
            "large_text": (str(album).strip()[:128] if album else "EQ Player"),
        }
        if has_cover:
            assets["small_image"] = "app_icon"
            assets["small_text"] = "EQ Player"
        title_clean = str(title).strip()[:128]
        header_name = f"{title_clean} on EQ Player"[:128]
        activity = {
            "type": _ACTIVITY_LISTENING,
            "name": header_name,
            "details": title_clean,
            "state": state_str,
            "assets": assets,
            "buttons": [{"label": self.button_label[:32], "url": self.button_url}],
        }
        start_ts = None
        dur_int = 0
        if playing and duration_sec and duration_sec > 0.5:
            now = time.time()
            pos_clamped = max(0.0, min(float(duration_sec), float(position_sec or 0.0)))
            start_ts = int(round(now - pos_clamped))
            dur_int = int(round(float(duration_sec)))
            end_ts = start_ts + dur_int
            activity["timestamps"] = {"start": start_ts, "end": end_ts}

        base_sig = (
            activity["name"],
            activity["details"],
            activity["state"],
            activity["assets"]["large_image"],
            bool(playing),
            dur_int,
        )
        with self._lock:
            if base_sig == self._last_state and (
                start_ts is None
                or (self._last_start_ts is not None and abs(start_ts - self._last_start_ts) < 2)
            ):
                return
            self._last_state = base_sig
            self._last_start_ts = start_ts
            self._pending = ("set", activity)
        self._wake.set()

    def clear(self):
        """Clear Listening presence (e.g. stopped, quit, or System-Wide EQ Mode)."""
        if not self._enabled:
            return
        with self._lock:
            if self._last_state == ("clear",):
                return
            self._last_state = ("clear",)
            self._last_start_ts = None
            self._pending = ("clear", None)
        self._wake.set()

    def _run(self):
        pid = os.getpid()
        while not self._stop.is_set():
            self._wake.wait(timeout=2.0)
            self._wake.clear()
            if self._stop.is_set():
                break
            if not self._enabled:
                self._close_pipe()
                continue
            with self._lock:
                task = self._pending
                self._pending = None
            if task is None:
                continue
            if not self._connected:
                now = time.monotonic()
                if (now - self._last_connect_try) < 8.0:
                    with self._lock:
                        if self._pending is None:
                            self._pending = task
                    continue
                self._last_connect_try = now
                if not self._open_pipe():
                    with self._lock:
                        if self._pending is None:
                            self._pending = task
                    continue
            kind, activity = task
            try:
                payload = {
                    "cmd": "SET_ACTIVITY",
                    "args": {"pid": pid, "activity": activity if kind == "set" else None},
                    "nonce": str(uuid.uuid4()),
                }
                self._send(_OP_FRAME, payload)
                hdr = self._pipe.read(8)
                if hdr and len(hdr) == 8:
                    _op, length = struct.unpack("<II", hdr)
                    reply_raw = self._pipe.read(length) if length > 0 else b""
                    if reply_raw and b'"ERROR"' in reply_raw:
                        try:
                            from diagnostics import get_logger
                            get_logger().warning("Discord RPC error reply: %s", reply_raw.decode("utf-8", errors="replace")[:300])
                        except Exception:
                            pass
            except Exception:
                self._close_pipe()
                with self._lock:
                    self._last_state = None
                    self._last_start_ts = None

    def stop(self):
        self._stop.set()
        if self._connected and self._pipe is not None:
            try:
                self._send(
                    _OP_FRAME,
                    {"cmd": "SET_ACTIVITY", "args": {"pid": os.getpid(), "activity": None}, "nonce": str(uuid.uuid4())},
                )
                self._send(_OP_CLOSE, {})
            except Exception:
                pass
        self._close_pipe()
        self._wake.set()