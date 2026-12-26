#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Remote Radio Galvarino v2.0.0 — Estilo AnyDesk (Todo-en-Uno: Host + Cliente)
Acceso remoto LAN gratuito (Licencia MIT) con interfaz nativa de escritorio:
- Panel "Este puesto de trabajo" con IP interna y contraseña rotativa automática
- Conexión directa a otro equipo por IP interna + pestañas de sesión
- Imagen en tiempo real + control de ratón/teclado
- Audio del sistema en vivo (WASAPI Loopback en Windows / sounddevice)
- Gestor de transferencia de archivos de doble panel (Local <-> Remoto)
"""

import argparse
import asyncio
import datetime
import hmac
import io
import json
import os
import platform
import queue
import secrets
import socket
import string
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import aiohttp
from aiohttp import web

try:
    import mss
    from PIL import Image, ImageTk
except ImportError:
    mss = None
    Image = None
    ImageTk = None

try:
    from pynput.keyboard import Controller as KeyboardController, Key
    from pynput.mouse import Button, Controller as MouseController
except ImportError:
    KeyboardController = None
    MouseController = None
    Key = None
    Button = None

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    pyaudio = None

try:
    import sounddevice as sd
    import numpy as np
except ImportError:
    sd = None
    np = None

APP_NAME = "Remote Radio Galvarino"
APP_VERSION = "2.0.0"
DEFAULT_PORT = 8765
DEFAULT_ROTATION_SECONDS = 60
PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
RECENTS_FILE = Path(__file__).resolve().parent / "sesiones_recientes.json"

# Paleta estilo AnyDesk (limpia, profesional, acento rojo coral)
COLOR_RED = "#EF443B"
COLOR_RED_DARK = "#D1342C"
COLOR_BG = "#F4F6F9"
COLOR_CARD = "#FFFFFF"
COLOR_BORDER = "#DCE2EC"
COLOR_TEXT = "#1F2937"
COLOR_MUTED = "#64748B"
COLOR_DARK = "#181C24"
COLOR_GREEN = "#16A34A"


def get_internal_ip() -> str:
    """Detecta la dirección IP interna (LAN) activa del equipo."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip:
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def load_recent_sessions() -> List[dict]:
    try:
        if RECENTS_FILE.exists():
            data = json.loads(RECENTS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data[:12]
    except Exception:
        pass
    return []


def save_recent_session(address: str, hostname: str) -> None:
    recents = [r for r in load_recent_sessions() if r.get("address") != address]
    recents.insert(0, {
        "address": address,
        "hostname": hostname or address,
        "last_seen": datetime.datetime.now().strftime("%d/%m/%Y %H:%M"),
    })
    try:
        RECENTS_FILE.write_text(
            json.dumps(recents[:12], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


class RotatingAuthManager:
    """Gestiona la contraseña rotativa, sesiones activas y protección anti-fuerza bruta."""

    def __init__(self, rotation_seconds: int = DEFAULT_ROTATION_SECONDS):
        self._lock = threading.Lock()
        self.rotation_seconds = max(15, int(rotation_seconds))
        self.current_password: str = ""
        self.expires_at: float = 0.0
        self.sessions: Dict[str, dict] = {}
        self.failed_attempts: Dict[str, List[float]] = {}
        self.rotate_now()

    def _generate_code(self) -> str:
        raw = "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(8))
        return f"{raw[:4]}-{raw[4:]}"

    def rotate_now(self) -> str:
        with self._lock:
            self.current_password = self._generate_code()
            self.expires_at = time.time() + self.rotation_seconds
            return self.current_password

    def set_rotation_interval(self, seconds: int) -> None:
        with self._lock:
            self.rotation_seconds = max(15, int(seconds))
            self.expires_at = time.time() + self.rotation_seconds

    def get_status(self) -> Tuple[str, int, int]:
        with self._lock:
            now = time.time()
            if now >= self.expires_at:
                self.current_password = self._generate_code()
                self.expires_at = now + self.rotation_seconds
            remaining = max(0, int(self.expires_at - now))
            return self.current_password, remaining, self.rotation_seconds

    def verify_and_create_session(
        self, candidate: str, client_ip: str
    ) -> Tuple[Optional[str], Optional[str], int]:
        now = time.time()
        with self._lock:
            attempts = [t for t in self.failed_attempts.get(client_ip, []) if now - t < 60]
            self.failed_attempts[client_ip] = attempts
            if len(attempts) >= 5:
                return None, "Demasiados intentos fallidos. Espera 60 segundos.", 429

            if now >= self.expires_at:
                self.current_password = self._generate_code()
                self.expires_at = now + self.rotation_seconds

            norm_candidate = candidate.strip().upper().replace("-", "").replace(" ", "")
            norm_current = self.current_password.replace("-", "")

            if hmac.compare_digest(norm_candidate, norm_current):
                self.failed_attempts.pop(client_ip, None)
                token = secrets.token_urlsafe(32)
                self.sessions[token] = {"ip": client_ip, "created_at": now}
                return token, None, 200

            attempts.append(now)
            self.failed_attempts[client_ip] = attempts
            return None, "Contraseña incorrecta o expirada.", 401

    def is_valid_token(self, token: Optional[str]) -> bool:
        if not token:
            return False
        with self._lock:
            return token in self.sessions

    def revoke_token(self, token: Optional[str]) -> None:
        if not token:
            return
        with self._lock:
            self.sessions.pop(token, None)

    def revoke_all_sessions(self) -> int:
        with self._lock:
            count = len(self.sessions)
            self.sessions.clear()
            return count

    def active_session_count(self) -> int:
        with self._lock:
            return len(self.sessions)


class AudioCaptureManager:
    """Captura audio del sistema (WASAPI Loopback en Windows o sounddevice)."""

    def __init__(self):
        self.selected_device_id: Optional[str] = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._subscribers: Set[Tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
        self._sub_lock = threading.Lock()
        self.sample_rate = 44100
        self.channels = 2
        self.active_device_name = "Sin audio"
        self.last_error: Optional[str] = None

    def list_devices(self) -> List[Tuple[str, str]]:
        devices: List[Tuple[str, str]] = []
        if pyaudio is not None:
            try:
                p = pyaudio.PyAudio()
                try:
                    wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
                    default_out = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
                    for loop in p.get_loopback_device_info_generator():
                        tag = " [Loopback - Sistema]" if default_out["name"] in loop["name"] else " [Loopback]"
                        devices.append((f"wasapi:{loop['index']}", f"{loop['name']}{tag}"))
                except Exception:
                    pass
                for i in range(p.get_device_count()):
                    info = p.get_device_info_by_index(i)
                    if info.get("maxInputChannels", 0) > 0 and not info.get("isLoopbackDevice", False):
                        devices.append((f"pyaudio:{i}", f"{info['name']} [Entrada]"))
                p.terminate()
            except Exception:
                pass
        elif sd is not None:
            try:
                for i, info in enumerate(sd.query_devices()):
                    if info["max_input_channels"] > 0:
                        devices.append((f"sd:{i}", f"{info['name']} [Entrada]"))
            except Exception:
                pass

        if not devices:
            devices.append(("none", "Audio no disponible (instala pyaudiowpatch o sounddevice)"))
        return devices

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=12)
        with self._sub_lock:
            self._subscribers.add((loop, q))
            if self._thread is None or not self._thread.is_alive():
                self._start_capture_thread()
        return q

    def unsubscribe(self, loop: asyncio.AbstractEventLoop, q: asyncio.Queue) -> None:
        with self._sub_lock:
            self._subscribers.discard((loop, q))
            if not self._subscribers:
                self._stop_capture_thread()

    def _broadcast(self, pcm_bytes: bytes) -> None:
        with self._sub_lock:
            subs = list(self._subscribers)
        for loop, q in subs:
            if not loop.is_closed():
                def _put(target_q=q, data=pcm_bytes):
                    if target_q.full():
                        try:
                            target_q.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    try:
                        target_q.put_nowait(data)
                    except asyncio.QueueFull:
                        pass
                loop.call_soon_threadsafe(_put)

    def _start_capture_thread(self) -> None:
        self._stop_event.clear()
        self.last_error = None
        self._thread = threading.Thread(target=self._capture_worker, daemon=True)
        self._thread.start()

    def _stop_capture_thread(self) -> None:
        self._stop_event.set()

    def _capture_worker(self) -> None:
        dev_key = self.selected_device_id
        if not dev_key:
            devs = self.list_devices()
            dev_key = devs[0][0] if devs else "none"
        if dev_key == "none":
            self.last_error = "No hay dispositivos de audio disponibles."
            return

        if dev_key.startswith(("wasapi:", "pyaudio:")) and pyaudio is not None:
            idx = int(dev_key.split(":", 1)[1])
            p = pyaudio.PyAudio()
            stream = None
            try:
                info = p.get_device_info_by_index(idx)
                self.sample_rate = int(info.get("defaultSampleRate", 44100))
                self.channels = min(2, max(1, int(info.get("maxInputChannels", 2))))
                self.active_device_name = info.get("name", "Audio")
                chunk = max(512, int(self.sample_rate * 0.04))
                stream = p.open(
                    format=pyaudio.paInt16,
                    channels=self.channels,
                    rate=self.sample_rate,
                    input=True,
                    input_device_index=idx,
                    frames_per_buffer=chunk,
                )
                while not self._stop_event.is_set():
                    data = stream.read(chunk, exception_on_overflow=False)
                    self._broadcast(data)
            except Exception as exc:
                self.last_error = f"Error de audio: {exc}"
            finally:
                if stream is not None:
                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception:
                        pass
                p.terminate()
        elif dev_key.startswith("sd:") and sd is not None and np is not None:
            idx = int(dev_key.split(":", 1)[1])
            try:
                info = sd.query_devices(idx)
                self.sample_rate = int(info.get("default_samplerate", 44100))
                self.channels = min(2, max(1, int(info.get("max_input_channels", 1))))
                self.active_device_name = info.get("name", "Audio")
                blocksize = max(512, int(self.sample_rate * 0.04))

                def callback(indata, frames, time_info, status):
                    if not self._stop_event.is_set():
                        self._broadcast(indata.tobytes())

                with sd.InputStream(
                    device=idx,
                    samplerate=self.sample_rate,
                    channels=self.channels,
                    dtype="int16",
                    blocksize=blocksize,
                    callback=callback,
                ):
                    while not self._stop_event.is_set():
                        time.sleep(0.05)
            except Exception as exc:
                self.last_error = f"Error de audio: {exc}"
        else:
            self.last_error = "Backend de audio no disponible."


class AudioPlayer:
    """Reproduce en vivo el audio PCM 16-bit recibido desde el equipo remoto."""

    def __init__(self):
        self._p = None
        self._stream = None
        self._sd_stream = None

    def start(self, sample_rate: int, channels: int) -> None:
        self.stop()
        if pyaudio is not None:
            try:
                self._p = pyaudio.PyAudio()
                self._stream = self._p.open(
                    format=pyaudio.paInt16,
                    channels=channels,
                    rate=sample_rate,
                    output=True,
                )
                return
            except Exception:
                self.stop()
        if sd is not None:
            try:
                self._sd_stream = sd.RawOutputStream(
                    samplerate=sample_rate,
                    channels=channels,
                    dtype="int16",
                )
                self._sd_stream.start()
            except Exception:
                self.stop()

    def write(self, pcm_bytes: bytes) -> None:
        try:
            if self._stream is not None:
                self._stream.write(pcm_bytes)
            elif self._sd_stream is not None:
                self._sd_stream.write(pcm_bytes)
        except Exception:
            pass

    def stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._p is not None:
            try:
                self._p.terminate()
            except Exception:
                pass
            self._p = None
        if self._sd_stream is not None:
            try:
                self._sd_stream.stop()
                self._sd_stream.close()
            except Exception:
                pass
            self._sd_stream = None


class InputHandler:
    """Traduce eventos remotos de ratón y teclado en el equipo anfitrión."""

    KEY_MAP = {}

    def __init__(self):
        self.mouse = MouseController() if MouseController else None
        self.keyboard = KeyboardController() if KeyboardController else None
        if Key is not None and not InputHandler.KEY_MAP:
            InputHandler.KEY_MAP = {
                "Return": Key.enter, "Enter": Key.enter,
                "BackSpace": Key.backspace, "Backspace": Key.backspace,
                "Tab": Key.tab,
                "Escape": Key.esc,
                "space": Key.space, " ": Key.space,
                "Up": Key.up, "ArrowUp": Key.up,
                "Down": Key.down, "ArrowDown": Key.down,
                "Left": Key.left, "ArrowLeft": Key.left,
                "Right": Key.right, "ArrowRight": Key.right,
                "Shift_L": Key.shift, "Shift_R": Key.shift, "Shift": Key.shift,
                "Control_L": Key.ctrl, "Control_R": Key.ctrl, "Control": Key.ctrl,
                "Alt_L": Key.alt, "Alt_R": Key.alt, "Alt": Key.alt,
                "Delete": Key.delete, "Home": Key.home, "End": Key.end,
                "Prior": Key.page_up, "Next": Key.page_down,
                "F1": Key.f1, "F2": Key.f2, "F3": Key.f3, "F4": Key.f4,
                "F5": Key.f5, "F6": Key.f6, "F7": Key.f7, "F8": Key.f8,
                "F9": Key.f9, "F10": Key.f10, "F11": Key.f11, "F12": Key.f12,
            }

    def _btn(self, name: str):
        if Button is None:
            return None
        if name == "right":
            return Button.right
        if name == "middle":
            return Button.middle
        return Button.left

    def handle_event(self, data: dict, monitor_rect: dict) -> None:
        ev_type = data.get("type")
        if self.mouse and ev_type in ("mouse_move", "mouse_down", "mouse_up", "mouse_scroll"):
            nx = max(0.0, min(1.0, float(data.get("x", 0))))
            ny = max(0.0, min(1.0, float(data.get("y", 0))))
            tx = int(monitor_rect["left"] + nx * monitor_rect["width"])
            ty = int(monitor_rect["top"] + ny * monitor_rect["height"])
            self.mouse.position = (tx, ty)
            if ev_type == "mouse_down":
                self.mouse.press(self._btn(data.get("button", "left")))
            elif ev_type == "mouse_up":
                self.mouse.release(self._btn(data.get("button", "left")))
            elif ev_type == "mouse_scroll":
                self.mouse.scroll(int(data.get("dx", 0)), int(data.get("dy", 0)))
        elif self.keyboard and ev_type in ("key_down", "key_up"):
            raw_key = data.get("key", "")
            mapped = InputHandler.KEY_MAP.get(raw_key)
            if mapped is None and len(raw_key) == 1:
                mapped = raw_key
            if mapped is not None:
                if ev_type == "key_down":
                    self.keyboard.press(mapped)
                else:
                    self.keyboard.release(mapped)


class RemoteHostServer:
    """Servidor integrado que permite recibir conexiones entrantes en la LAN."""

    def __init__(
        self,
        auth: RotatingAuthManager,
        audio: AudioCaptureManager,
        port: int = DEFAULT_PORT,
        log_callback=None,
    ):
        self.auth = auth
        self.audio = audio
        self.port = port
        self.log_callback = log_callback
        self.input_handler = InputHandler()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._runner: Optional[web.AppRunner] = None
        self._active_ws: Set[web.WebSocketResponse] = set()
        self.running = False

    def log(self, message: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {message}"
        if self.log_callback:
            self.log_callback(line)
        else:
            print(line, flush=True)

    def _get_monitors(self) -> List[dict]:
        if mss is None:
            return [{"index": 1, "label": "Monitor 1"}]
        with mss.mss() as sct:
            return [
                {"index": i, "label": f"Monitor {i} ({m['width']}x{m['height']})"}
                for i, m in enumerate(sct.monitors[1:], start=1)
            ] or [{"index": 1, "label": "Monitor 1"}]

    def _require_auth(self, request: web.Request) -> bool:
        token = request.headers.get("X-Session-Token") or request.query.get("token")
        return self.auth.is_valid_token(token)

    def build_app(self) -> web.Application:
        app = web.Application(client_max_size=1024 * 1024 * 2048)
        app.router.add_post("/api/auth", self.handle_auth)
        app.router.add_post("/api/logout", self.handle_logout)
        app.router.add_get("/api/files/list", self.handle_files_list)
        app.router.add_get("/api/files/download", self.handle_files_download)
        app.router.add_post("/api/files/upload", self.handle_files_upload)
        app.router.add_post("/api/files/mkdir", self.handle_files_mkdir)
        app.router.add_get("/ws/control", self.handle_ws_control)
        app.router.add_get("/ws/audio", self.handle_ws_audio)
        return app

    async def handle_auth(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Solicitud inválida."}, status=400)
        password = str(body.get("password", ""))
        client_ip = request.remote or "desconocido"
        token, err, status = self.auth.verify_and_create_session(password, client_ip)
        if err:
            self.log(f"Acceso denegado ({client_ip}): {err}")
            return web.json_response({"error": err}, status=status)
        self.log(f"Conexión aceptada desde {client_ip}")
        return web.json_response({
            "token": token,
            "host": socket.gethostname(),
            "monitors": self._get_monitors(),
            "audio_available": (pyaudio is not None or sd is not None),
        })

    async def handle_logout(self, request: web.Request) -> web.Response:
        self.auth.revoke_token(request.headers.get("X-Session-Token"))
        self.log(f"Cliente desconectado ({request.remote})")
        return web.json_response({"ok": True})

    async def handle_files_list(self, request: web.Request) -> web.Response:
        if not self._require_auth(request):
            return web.json_response({"error": "No autorizado"}, status=401)
        req_path = request.query.get("path", "").strip()
        is_windows = platform.system() == "Windows"
        if req_path == "__ROOTS__":
            items = []
            if is_windows:
                for letter in string.ascii_uppercase:
                    drive = f"{letter}:\\"
                    if os.path.exists(drive):
                        items.append({"name": drive, "path": drive, "is_dir": True, "size": None})
            else:
                items.append({"name": "/", "path": "/", "is_dir": True, "size": None})
            return web.json_response({"path": "", "parent": "", "items": items})

        target = Path(req_path) if req_path else Path.home()
        try:
            target = target.resolve()
            if not target.exists() or not target.is_dir():
                target = Path.home()
            entries = []
            with os.scandir(target) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                        entries.append({
                            "name": entry.name,
                            "path": str(Path(entry.path)),
                            "is_dir": entry.is_dir(follow_symlinks=False),
                            "size": None if entry.is_dir(follow_symlinks=False) else st.st_size,
                        })
                    except OSError:
                        continue
            entries.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
            parent = str(target.parent) if target.parent != target else "__ROOTS__"
            return web.json_response({"path": str(target), "parent": parent, "items": entries})
        except PermissionError:
            return web.json_response({"error": "Sin permisos."}, status=403)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def handle_files_download(self, request: web.Request) -> web.StreamResponse:
        if not self._require_auth(request):
            return web.json_response({"error": "No autorizado"}, status=401)
        target = Path(request.query.get("path", ""))
        if not target.exists() or not target.is_file():
            return web.json_response({"error": "Archivo no encontrado"}, status=404)
        self.log(f"Enviando archivo: {target.name}")
        resp = web.FileResponse(target)
        resp.headers["Content-Disposition"] = f'attachment; filename="{target.name}"'
        return resp

    async def handle_files_upload(self, request: web.Request) -> web.Response:
        if not self._require_auth(request):
            return web.json_response({"error": "No autorizado"}, status=401)
        dest_dir = Path(request.query.get("path", "") or Path.home())
        if not dest_dir.exists() or not dest_dir.is_dir():
            return web.json_response({"error": "Carpeta destino inválida"}, status=400)
        reader = await request.multipart()
        uploaded = []
        while True:
            part = await reader.next()
            if part is None:
                break
            if not part.filename:
                continue
            safe_name = os.path.basename(part.filename)
            with open(dest_dir / safe_name, "wb") as f:
                while True:
                    chunk = await part.read_chunk(1024 * 256)
                    if not chunk:
                        break
                    f.write(chunk)
            uploaded.append(safe_name)
            self.log(f"Archivo recibido: {safe_name}")
        return web.json_response({"uploaded": uploaded})

    async def handle_files_mkdir(self, request: web.Request) -> web.Response:
        if not self._require_auth(request):
            return web.json_response({"error": "No autorizado"}, status=401)
        body = await request.json()
        base = Path(body.get("path") or Path.home())
        name = os.path.basename(str(body.get("name", "")).strip())
        if not name:
            return web.json_response({"error": "Nombre inválido"}, status=400)
        (base / name).mkdir(parents=False, exist_ok=True)
        return web.json_response({"ok": True})

    async def handle_ws_control(self, request: web.Request) -> web.WebSocketResponse:
        if not self._require_auth(request):
            return web.Response(status=401, text="No autorizado")
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        self._active_ws.add(ws)
        state = {
            "fps": max(2, min(30, int(request.query.get("fps", 14)))),
            "quality": max(25, min(95, int(request.query.get("quality", 65)))),
            "scale": max(30, min(100, int(request.query.get("scale", 80)))),
            "monitor": max(1, int(request.query.get("monitor", 1))),
            "rect": {"left": 0, "top": 0, "width": 1920, "height": 1080},
        }
        stop_stream = asyncio.Event()

        def capture_frame() -> Optional[bytes]:
            if mss is None or Image is None:
                return None
            with mss.mss() as sct:
                idx = state["monitor"]
                if idx >= len(sct.monitors):
                    idx = 1 if len(sct.monitors) > 1 else 0
                mon = sct.monitors[idx]
                state["rect"] = mon
                shot = sct.grab(mon)
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                if state["scale"] < 100:
                    nw = max(320, int(img.width * state["scale"] / 100))
                    nh = max(180, int(img.height * state["scale"] / 100))
                    img = img.resize((nw, nh), Image.Resampling.BILINEAR)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=state["quality"])
                return buf.getvalue()

        async def sender_loop():
            loop = asyncio.get_running_loop()
            while not stop_stream.is_set() and not ws.closed:
                t0 = time.monotonic()
                try:
                    frame = await loop.run_in_executor(None, capture_frame)
                    if frame and not ws.closed:
                        await ws.send_bytes(frame)
                except Exception:
                    break
                await asyncio.sleep(max(0.005, (1.0 / state["fps"]) - (time.monotonic() - t0)))

        sender_task = asyncio.create_task(sender_loop())
        try:
            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    try:
                        data = msg.json()
                        if data.get("type") == "config":
                            state["fps"] = max(2, min(30, int(data.get("fps", state["fps"]))))
                            state["quality"] = max(25, min(95, int(data.get("quality", state["quality"]))))
                            state["scale"] = max(30, min(100, int(data.get("scale", state["scale"]))))
                        else:
                            self.input_handler.handle_event(data, state["rect"])
                    except Exception:
                        pass
        finally:
            stop_stream.set()
            sender_task.cancel()
            self._active_ws.discard(ws)
        return ws

    async def handle_ws_audio(self, request: web.Request) -> web.WebSocketResponse:
        if not self._require_auth(request):
            return web.Response(status=401, text="No autorizado")
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        self._active_ws.add(ws)
        loop = asyncio.get_running_loop()
        q = self.audio.subscribe(loop)
        await asyncio.sleep(0.15)
        if self.audio.last_error:
            await ws.send_json({"type": "audio_error", "message": self.audio.last_error})
        else:
            await ws.send_json({
                "type": "audio_config",
                "sample_rate": self.audio.sample_rate,
                "channels": self.audio.channels,
            })
        try:
            while not ws.closed:
                try:
                    chunk = await asyncio.wait_for(q.get(), timeout=1.0)
                    await ws.send_bytes(chunk)
                except asyncio.TimeoutError:
                    if self.audio.last_error:
                        break
        except Exception:
            pass
        finally:
            self.audio.unsubscribe(loop, q)
            self._active_ws.discard(ws)
        return ws

    def disconnect_all_clients(self) -> None:
        self.auth.revoke_all_sessions()
        if self._loop and not self._loop.is_closed():
            async def _close():
                for ws in list(self._active_ws):
                    try:
                        await ws.close(code=4001)
                    except Exception:
                        pass
            asyncio.run_coroutine_threadsafe(_close(), self._loop)
        self.log("Sesiones entrantes cerradas.")

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def _run_loop(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._start_async())
            self._loop.run_forever()
        except Exception as exc:
            self.log(f"Error servidor: {exc}")
        finally:
            self.running = False
            try:
                self._loop.run_until_complete(self._stop_async())
            except Exception:
                pass
            self._loop.close()

    async def _start_async(self) -> None:
        self._runner = web.AppRunner(self.build_app())
        await self._runner.setup()
        await web.TCPSite(self._runner, "0.0.0.0", self.port).start()
        self.log(f"Listo para recibir conexiones en {get_internal_ip()}:{self.port}")

    async def _stop_async(self) -> None:
        for ws in list(self._active_ws):
            try:
                await ws.close()
            except Exception:
                pass
        if self._runner:
            await self._runner.cleanup()
            self._runner = None

    def stop(self) -> None:
        if not self.running:
            return
        self.running = False
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._loop.stop)


def format_size(num: Optional[int]) -> str:
    if num is None:
        return "Carpeta"
    val = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024.0
    return ""


def run_gui(port: int, rotation: int) -> None:
    import tkinter as tk
    from tkinter import ttk, messagebox, simpledialog

    auth = RotatingAuthManager(rotation_seconds=rotation)
    audio = AudioCaptureManager()
    log_queue: queue.Queue = queue.Queue()
    server = RemoteHostServer(auth=auth, audio=audio, port=port, log_callback=log_queue.put)

    root = tk.Tk()
    root.title(f"{APP_NAME} — Acceso Remoto LAN (MIT)")
    root.geometry("1080x700")
    root.minsize(920, 620)
    root.configure(bg=COLOR_BG)

    style = ttk.Style()
    try:
        style.theme_use("clam")
    except Exception:
        pass
    style.configure("TNotebook", background=COLOR_BG, borderwidth=0)
    style.configure("TNotebook.Tab", padding=[14, 7], font=("Segoe UI", 9, "bold"))
    style.configure("Red.Horizontal.TProgressbar", troughcolor="#E2E8F0", background=COLOR_RED, thickness=8)

    # --- BARRA SUPERIOR ESTILO ANYDESK ---
    topbar = tk.Frame(root, bg=COLOR_CARD, height=64, padx=16, pady=10, highlightthickness=1, highlightbackground=COLOR_BORDER)
    topbar.pack(fill="x")

    brand_wrap = tk.Frame(topbar, bg=COLOR_CARD)
    brand_wrap.pack(side="left", padx=(0, 18))
    tk.Label(
        brand_wrap, text="RG", bg=COLOR_RED, fg="#FFFFFF",
        font=("Segoe UI", 12, "bold"), width=3, pady=4
    ).pack(side="left")
    tk.Label(
        brand_wrap, text=f"  {APP_NAME}", bg=COLOR_CARD, fg=COLOR_TEXT,
        font=("Segoe UI", 12, "bold")
    ).pack(side="left")

    connect_bar = tk.Frame(topbar, bg=COLOR_CARD)
    connect_bar.pack(side="left", fill="x", expand=True)

    remote_addr_var = tk.StringVar()
    remote_pwd_var = tk.StringVar()

    tk.Label(connect_bar, text="Otro puesto (IP interna):", bg=COLOR_CARD, fg=COLOR_MUTED, font=("Segoe UI", 9)).pack(side="left")
    addr_entry = tk.Entry(
        connect_bar, textvariable=remote_addr_var, font=("Consolas", 11),
        bg="#F8FAFC", fg=COLOR_TEXT, relief="solid", bd=1, width=22
    )
    addr_entry.pack(side="left", padx=(6, 10), ipady=5)

    tk.Label(connect_bar, text="Clave rotativa:", bg=COLOR_CARD, fg=COLOR_MUTED, font=("Segoe UI", 9)).pack(side="left")
    pwd_entry = tk.Entry(
        connect_bar, textvariable=remote_pwd_var, font=("Consolas", 11, "bold"),
        bg="#F8FAFC", fg=COLOR_TEXT, relief="solid", bd=1, width=12
    )
    pwd_entry.pack(side="left", padx=(6, 10), ipady=5)

    # Notebook de pestañas (Inicio + sesiones activas estilo AnyDesk)
    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True, padx=12, pady=(8, 10))

    # --- PESTAÑA DE INICIO ---
    home_tab = tk.Frame(notebook, bg=COLOR_BG, padx=16, pady=16)
    notebook.add(home_tab, text="  Inicio  ")

    grid_frame = tk.Frame(home_tab, bg=COLOR_BG)
    grid_frame.pack(fill="both", expand=True)
    grid_frame.columnconfigure(0, weight=5)
    grid_frame.columnconfigure(1, weight=7)
    grid_frame.rowconfigure(0, weight=1)

    # COLUMNA IZQUIERDA: "Este puesto de trabajo" (estilo AnyDesk)
    left_card = tk.Frame(grid_frame, bg=COLOR_CARD, padx=22, pady=20, highlightthickness=1, highlightbackground=COLOR_BORDER)
    left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))

    tk.Label(left_card, text="Este puesto de trabajo", bg=COLOR_CARD, fg=COLOR_MUTED, font=("Segoe UI", 10, "bold")).pack(anchor="w")

    my_address = f"{get_internal_ip()}:{port}"
    ip_row = tk.Frame(left_card, bg=COLOR_CARD)
    ip_row.pack(fill="x", pady=(6, 14))
    tk.Label(ip_row, text=my_address, bg=COLOR_CARD, fg=COLOR_RED, font=("Consolas", 21, "bold")).pack(side="left")

    def copy_ip():
        root.clipboard_clear()
        root.clipboard_append(my_address)
        log_queue.put("Dirección IP interna copiada.")

    tk.Button(
        ip_row, text="Copiar", command=copy_ip,
        bg="#F1F5F9", fg=COLOR_TEXT, relief="flat", padx=10, pady=4, cursor="hand2"
    ).pack(side="right")

    tk.Frame(left_card, bg=COLOR_BORDER, height=1).pack(fill="x", pady=(0, 14))

    # Contraseña rotativa
    tk.Label(left_card, text="Contraseña rotativa de acceso", bg=COLOR_CARD, fg=COLOR_MUTED, font=("Segoe UI", 10, "bold")).pack(anchor="w")

    pwd_var = tk.StringVar(value="----")
    timer_var = tk.StringVar(value="")

    pwd_box = tk.Frame(left_card, bg="#FFF5F5", padx=12, pady=10, highlightthickness=1, highlightbackground="#FECACA")
    pwd_box.pack(fill="x", pady=(6, 8))
    tk.Label(pwd_box, textvariable=pwd_var, bg="#FFF5F5", fg=COLOR_RED_DARK, font=("Consolas", 24, "bold")).pack()

    progress = ttk.Progressbar(left_card, orient="horizontal", mode="determinate", maximum=100, style="Red.Horizontal.TProgressbar")
    progress.pack(fill="x", pady=(0, 6))

    rot_row = tk.Frame(left_card, bg=COLOR_CARD)
    rot_row.pack(fill="x", pady=(0, 14))
    tk.Label(rot_row, textvariable=timer_var, bg=COLOR_CARD, fg=COLOR_MUTED, font=("Segoe UI", 9)).pack(side="left")

    rot_var = tk.StringVar(value=str(rotation))
    rot_combo = ttk.Combobox(rot_row, textvariable=rot_var, values=["60", "120", "300"], width=5, state="readonly")
    rot_combo.pack(side="right", padx=(6, 0))
    rot_combo.bind("<<ComboboxSelected>>", lambda _e: auth.set_rotation_interval(int(rot_var.get())))
    tk.Button(
        rot_row, text="Rotar ahora", command=lambda: auth.rotate_now(),
        bg=COLOR_RED, fg="#FFFFFF", font=("Segoe UI", 8, "bold"),
        relief="flat", padx=10, pady=4, cursor="hand2"
    ).pack(side="right")

    tk.Frame(left_card, bg=COLOR_BORDER, height=1).pack(fill="x", pady=(0, 14))

    # Audio + Estado del servidor
    tk.Label(left_card, text="Audio a transmitir (Loopback / Entrada)", bg=COLOR_CARD, fg=COLOR_MUTED, font=("Segoe UI", 9, "bold")).pack(anchor="w")
    devices = audio.list_devices()
    dev_labels = [lbl for _, lbl in devices]
    dev_map = {lbl: key for key, lbl in devices}
    selected_audio_var = tk.StringVar(value=dev_labels[0] if dev_labels else "")
    if devices:
        audio.selected_device_id = devices[0][0]

    aud_combo = ttk.Combobox(left_card, textvariable=selected_audio_var, values=dev_labels, state="readonly")
    aud_combo.pack(fill="x", pady=(4, 12))
    aud_combo.bind("<<ComboboxSelected>>", lambda _e: setattr(audio, "selected_device_id", dev_map.get(selected_audio_var.get())))

    srv_row = tk.Frame(left_card, bg=COLOR_CARD)
    srv_row.pack(fill="x")
    status_var = tk.StringVar(value="Listo para recibir conexiones")
    tk.Label(srv_row, textvariable=status_var, bg=COLOR_CARD, fg=COLOR_GREEN, font=("Segoe UI", 9, "bold")).pack(side="left")

    tk.Button(
        srv_row, text="Cerrar sesiones", command=server.disconnect_all_clients,
        bg="#FEE2E2", fg="#991B1B", font=("Segoe UI", 8, "bold"),
        relief="flat", padx=10, pady=4, cursor="hand2"
    ).pack(side="right")

    tk.Label(
        left_card, text="Licencia gratuita MIT • Solo red interna (LAN)",
        bg=COLOR_CARD, fg=COLOR_MUTED, font=("Segoe UI", 8)
    ).pack(side="bottom", anchor="w", pady=(12, 0))

    # COLUMNA DERECHA: "Sesiones recientes" + Registro (estilo AnyDesk)
    right_col = tk.Frame(grid_frame, bg=COLOR_BG)
    right_col.grid(row=0, column=1, sticky="nsew")
    right_col.rowconfigure(0, weight=3)
    right_col.rowconfigure(1, weight=2)
    right_col.columnconfigure(0, weight=1)

    recents_card = tk.Frame(right_col, bg=COLOR_CARD, padx=18, pady=16, highlightthickness=1, highlightbackground=COLOR_BORDER)
    recents_card.grid(row=0, column=0, sticky="nsew", pady=(0, 12))

    tk.Label(recents_card, text="Sesiones recientes en tu red interna", bg=COLOR_CARD, fg=COLOR_TEXT, font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(0, 10))
    recents_container = tk.Frame(recents_card, bg=COLOR_CARD)
    recents_container.pack(fill="both", expand=True)

    def refresh_recents():
        for w in recents_container.winfo_children():
            w.destroy()
        items = load_recent_sessions()
        if not items:
            tk.Label(
                recents_container,
                text="Aún no hay equipos recientes.\nEscribe la IP interna y contraseña rotativa arriba para conectarte.",
                bg=COLOR_CARD, fg=COLOR_MUTED, font=("Segoe UI", 9), justify="left"
            ).pack(anchor="w", pady=12)
            return
        for idx, item in enumerate(items[:6]):
            card = tk.Frame(recents_container, bg="#F8FAFC", padx=12, pady=10, highlightthickness=1, highlightbackground=COLOR_BORDER)
            card.grid(row=idx // 2, column=idx % 2, sticky="nsew", padx=5, pady=5)
            recents_container.columnconfigure(idx % 2, weight=1)
            tk.Label(card, text=item.get("hostname", "Equipo"), bg="#F8FAFC", fg=COLOR_TEXT, font=("Segoe UI", 10, "bold")).pack(anchor="w")
            tk.Label(card, text=item.get("address", ""), bg="#F8FAFC", fg=COLOR_RED, font=("Consolas", 10, "bold")).pack(anchor="w")
            tk.Label(card, text=f"Última vez: {item.get('last_seen', '')}", bg="#F8FAFC", fg=COLOR_MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(2, 6))
            addr_val = item.get("address", "")
            tk.Button(
                card, text="Seleccionar", command=lambda a=addr_val: (remote_addr_var.set(a), pwd_entry.focus_set()),
                bg=COLOR_RED, fg="#FFFFFF", font=("Segoe UI", 8, "bold"),
                relief="flat", padx=10, pady=3, cursor="hand2"
            ).pack(anchor="e")

    refresh_recents()

    log_card = tk.Frame(right_col, bg=COLOR_CARD, padx=16, pady=12, highlightthickness=1, highlightbackground=COLOR_BORDER)
    log_card.grid(row=1, column=0, sticky="nsew")
    tk.Label(log_card, text="Actividad del puesto", bg=COLOR_CARD, fg=COLOR_TEXT, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(0, 6))
    log_text = tk.Text(log_card, height=6, bg="#F8FAFC", fg=COLOR_TEXT, font=("Consolas", 9), relief="flat", state="disabled")
    log_text.pack(fill="both", expand=True)

    # --- GESTOR DE ARCHIVOS DOBLE PANEL (ESTILO ANYDESK) ---
    def open_file_transfer_window(base_url: str, token: str, hostname: str):
        win = tk.Toplevel(root)
        win.title(f"Transferencia de Archivos — {hostname}")
        win.geometry("920x540")
        win.configure(bg=COLOR_BG)

        local_path = [str(Path.home())]
        remote_path = [""]
        remote_parent = [""]

        panes = tk.Frame(win, bg=COLOR_BG, padx=12, pady=12)
        panes.pack(fill="both", expand=True)
        panes.columnconfigure(0, weight=1)
        panes.columnconfigure(1, weight=0)
        panes.columnconfigure(2, weight=1)
        panes.rowconfigure(0, weight=1)

        # Panel Local
        left_p = tk.Frame(panes, bg=COLOR_CARD, padx=10, pady=10, highlightthickness=1, highlightbackground=COLOR_BORDER)
        left_p.grid(row=0, column=0, sticky="nsew")
        tk.Label(left_p, text="Este equipo (Local)", bg=COLOR_CARD, fg=COLOR_TEXT, font=("Segoe UI", 10, "bold")).pack(anchor="w")
        local_lbl = tk.Label(left_p, text=local_path[0], bg="#F8FAFC", fg=COLOR_MUTED, font=("Consolas", 8), anchor="w", padx=6, pady=4)
        local_lbl.pack(fill="x", pady=4)
        l_btn_bar = tk.Frame(left_p, bg=COLOR_CARD)
        l_btn_bar.pack(fill="x", pady=(0, 4))
        local_tree = ttk.Treeview(left_p, columns=("size",), show="tree headings")
        local_tree.heading("#0", text="Nombre")
        local_tree.heading("size", text="Tamaño")
        local_tree.column("size", width=85, anchor="e")
        local_tree.pack(fill="both", expand=True)

        # Botones centrales
        mid_p = tk.Frame(panes, bg=COLOR_BG, padx=10)
        mid_p.grid(row=0, column=1, sticky="ns")
        status_ft = tk.StringVar(value="")

        # Panel Remoto
        right_p = tk.Frame(panes, bg=COLOR_CARD, padx=10, pady=10, highlightthickness=1, highlightbackground=COLOR_BORDER)
        right_p.grid(row=0, column=2, sticky="nsew")
        tk.Label(right_p, text=f"Equipo remoto ({hostname})", bg=COLOR_CARD, fg=COLOR_RED, font=("Segoe UI", 10, "bold")).pack(anchor="w")
        remote_lbl = tk.Label(right_p, text="Cargando...", bg="#F8FAFC", fg=COLOR_MUTED, font=("Consolas", 8), anchor="w", padx=6, pady=4)
        remote_lbl.pack(fill="x", pady=4)
        r_btn_bar = tk.Frame(right_p, bg=COLOR_CARD)
        r_btn_bar.pack(fill="x", pady=(0, 4))
        remote_tree = ttk.Treeview(right_p, columns=("size",), show="tree headings")
        remote_tree.heading("#0", text="Nombre")
        remote_tree.heading("size", text="Tamaño")
        remote_tree.column("size", width=85, anchor="e")
        remote_tree.pack(fill="both", expand=True)

        local_items_map: Dict[str, dict] = {}
        remote_items_map: Dict[str, dict] = {}

        def load_local(path_str: str):
            local_tree.delete(*local_tree.get_children())
            local_items_map.clear()
            p = Path(path_str)
            local_path[0] = str(p)
            local_lbl.configure(text=str(p))
            try:
                entries = []
                with os.scandir(p) as it:
                    for e in it:
                        try:
                            st = e.stat(follow_symlinks=False)
                            entries.append((not e.is_dir(follow_symlinks=False), e.name, str(Path(e.path)), e.is_dir(follow_symlinks=False), None if e.is_dir(follow_symlinks=False) else st.st_size))
                        except OSError:
                            pass
                entries.sort(key=lambda x: (x[0], x[1].lower()))
                for _, name, full, is_dir, size in entries:
                    label = f"[DIR] {name}" if is_dir else name
                    iid = local_tree.insert("", "end", text=label, values=(format_size(size),))
                    local_items_map[iid] = {"path": full, "is_dir": is_dir, "name": name}
            except Exception as exc:
                status_ft.set(f"Error local: {exc}")

        def load_remote(path_str: str):
            def _worker():
                async def _fetch():
                    async with aiohttp.ClientSession() as sess:
                        async with sess.get(f"{base_url}/api/files/list", params={"path": path_str}, headers={"X-Session-Token": token}) as r:
                            return await r.json()
                try:
                    data = asyncio.run(_fetch())
                    def _apply():
                        remote_tree.delete(*remote_tree.get_children())
                        remote_items_map.clear()
                        remote_path[0] = data.get("path", "")
                        remote_parent[0] = data.get("parent", "")
                        remote_lbl.configure(text=remote_path[0] or "Unidades")
                        for it in data.get("items", []):
                            label = f"[DIR] {it['name']}" if it["is_dir"] else it["name"]
                            iid = remote_tree.insert("", "end", text=label, values=(format_size(it["size"]),))
                            remote_items_map[iid] = it
                    win.after(0, _apply)
                except Exception as exc:
                    win.after(0, lambda: status_ft.set(f"Error remoto: {exc}"))
            threading.Thread(target=_worker, daemon=True).start()

        def upload_selected():
            sel = local_tree.selection()
            if not sel:
                return
            item = local_items_map.get(sel[0])
            if not item or item["is_dir"]:
                messagebox.showinfo("Subir", "Selecciona un archivo local para enviar.")
                return
            status_ft.set(f"Subiendo {item['name']}...")
            def _worker():
                async def _send():
                    form = aiohttp.FormData()
                    form.add_field("file", open(item["path"], "rb"), filename=item["name"])
                    async with aiohttp.ClientSession() as sess:
                        async with sess.post(f"{base_url}/api/files/upload", params={"path": remote_path[0]}, headers={"X-Session-Token": token}, data=form) as r:
                            return r.status
                try:
                    st = asyncio.run(_send())
                    win.after(0, lambda: (status_ft.set("Archivo enviado correctamente." if st == 200 else f"Error {st}"), load_remote(remote_path[0])))
                except Exception as exc:
                    win.after(0, lambda: status_ft.set(f"Error al subir: {exc}"))
            threading.Thread(target=_worker, daemon=True).start()

        def download_selected():
            sel = remote_tree.selection()
            if not sel:
                return
            item = remote_items_map.get(sel[0])
            if not item or item["is_dir"]:
                messagebox.showinfo("Descargar", "Selecciona un archivo remoto para descargar.")
                return
            status_ft.set(f"Descargando {item['name']}...")
            def _worker():
                async def _dl():
                    async with aiohttp.ClientSession() as sess:
                        async with sess.get(f"{base_url}/api/files/download", params={"path": item["path"]}, headers={"X-Session-Token": token}) as r:
                            if r.status != 200:
                                return r.status
                            dest = Path(local_path[0]) / item["name"]
                            with open(dest, "wb") as f:
                                async for chunk in r.content.iter_chunked(1024 * 256):
                                    f.write(chunk)
                            return 200
                try:
                    st = asyncio.run(_dl())
                    win.after(0, lambda: (status_ft.set("Archivo descargado." if st == 200 else f"Error {st}"), load_local(local_path[0])))
                except Exception as exc:
                    win.after(0, lambda: status_ft.set(f"Error al descargar: {exc}"))
            threading.Thread(target=_worker, daemon=True).start()

        tk.Button(l_btn_bar, text="Subir nivel", command=lambda: load_local(str(Path(local_path[0]).parent)), bg="#F1F5F9", relief="flat", padx=8).pack(side="left")
        tk.Button(r_btn_bar, text="Subir nivel", command=lambda: load_remote(remote_parent[0]), bg="#F1F5F9", relief="flat", padx=8).pack(side="left")
        tk.Button(r_btn_bar, text="Discos", command=lambda: load_remote("__ROOTS__"), bg="#F1F5F9", relief="flat", padx=8).pack(side="left", padx=4)

        tk.Button(mid_p, text="Subir  ->", command=upload_selected, bg=COLOR_RED, fg="#FFFFFF", font=("Segoe UI", 9, "bold"), relief="flat", padx=12, pady=8, cursor="hand2").pack(pady=(140, 10))
        tk.Button(mid_p, text="<-  Descargar", command=download_selected, bg="#1E293B", fg="#FFFFFF", font=("Segoe UI", 9, "bold"), relief="flat", padx=12, pady=8, cursor="hand2").pack()

        local_tree.bind("<Double-1>", lambda _e: (
            load_local(local_items_map[local_tree.selection()[0]]["path"])
            if local_tree.selection() and local_items_map.get(local_tree.selection()[0], {}).get("is_dir") else None
        ))
        remote_tree.bind("<Double-1>", lambda _e: (
            load_remote(remote_items_map[remote_tree.selection()[0]]["path"])
            if remote_tree.selection() and remote_items_map.get(remote_tree.selection()[0], {}).get("is_dir") else None
        ))

        tk.Label(win, textvariable=status_ft, bg=COLOR_BG, fg=COLOR_GREEN, font=("Segoe UI", 9, "bold")).pack(anchor="w", padx=14, pady=(0, 8))
        load_local(local_path[0])
        load_remote("")

    # --- PESTAÑA DE SESIÓN REMOTA (CLIENTE NATIVO ESTILO ANYDESK) ---
    def open_remote_session_tab(address: str, base_url: str, token: str, hostname: str):
        tab = tk.Frame(notebook, bg=COLOR_DARK)
        notebook.add(tab, text=f"  {hostname} ({address})  ")
        notebook.select(tab)

        stop_evt = threading.Event()
        control_enabled = [True]
        audio_enabled = [True]
        send_queue: queue.Queue = queue.Queue()
        audio_player = AudioPlayer()
        photo_ref = [None]
        img_box = [0, 0, 1, 1]  # x0, y0, w, h en el canvas

        bar = tk.Frame(tab, bg="#1F2430", padx=10, pady=6)
        bar.pack(fill="x")
        tk.Label(bar, text=f"Conectado a {hostname}", bg="#1F2430", fg="#86EFAC", font=("Segoe UI", 9, "bold")).pack(side="left")

        btn_audio = tk.Button(bar, text="Audio: ON", bg=COLOR_GREEN, fg="#FFFFFF", font=("Segoe UI", 8, "bold"), relief="flat", padx=10, pady=3)
        btn_audio.pack(side="left", padx=(14, 6))

        btn_ctrl = tk.Button(bar, text="Control: ON", bg=COLOR_GREEN, fg="#FFFFFF", font=("Segoe UI", 8, "bold"), relief="flat", padx=10, pady=3)
        btn_ctrl.pack(side="left", padx=4)

        tk.Button(
            bar, text="Transferencia de archivos", command=lambda: open_file_transfer_window(base_url, token, hostname),
            bg="#0284C7", fg="#FFFFFF", font=("Segoe UI", 8, "bold"), relief="flat", padx=10, pady=3, cursor="hand2"
        ).pack(side="left", padx=6)

        def close_session():
            stop_evt.set()
            audio_player.stop()
            try:
                notebook.forget(tab)
            except Exception:
                pass

        tk.Button(bar, text="Desconectar", command=close_session, bg=COLOR_RED, fg="#FFFFFF", font=("Segoe UI", 8, "bold"), relief="flat", padx=12, pady=3, cursor="hand2").pack(side="right")

        def toggle_audio():
            audio_enabled[0] = not audio_enabled[0]
            btn_audio.configure(text="Audio: ON" if audio_enabled[0] else "Audio: OFF", bg=COLOR_GREEN if audio_enabled[0] else "#475569")
            if not audio_enabled[0]:
                audio_player.stop()

        def toggle_ctrl():
            control_enabled[0] = not control_enabled[0]
            btn_ctrl.configure(text="Control: ON" if control_enabled[0] else "Solo ver", bg=COLOR_GREEN if control_enabled[0] else "#475569")

        btn_audio.configure(command=toggle_audio)
        btn_ctrl.configure(command=toggle_ctrl)

        canvas = tk.Canvas(tab, bg="#0B0E14", highlightthickness=0, cursor="crosshair")
        canvas.pack(fill="both", expand=True)

        def norm_xy(ev):
            x0, y0, iw, ih = img_box
            if iw <= 1 or ih <= 1:
                return None
            nx = max(0.0, min(1.0, (ev.x - x0) / iw))
            ny = max(0.0, min(1.0, (ev.y - y0) / ih))
            return nx, ny

        last_move = [0.0]
        def on_move(ev):
            if not control_enabled[0]:
                return
            now = time.monotonic()
            if now - last_move[0] < 0.03:
                return
            last_move[0] = now
            pos = norm_xy(ev)
            if pos:
                send_queue.put({"type": "mouse_move", "x": pos[0], "y": pos[1]})

        def on_btn(ev, kind, btn_name):
            canvas.focus_set()
            if not control_enabled[0]:
                return
            pos = norm_xy(ev)
            if pos:
                send_queue.put({"type": kind, "x": pos[0], "y": pos[1], "button": btn_name})

        def on_wheel(ev):
            if not control_enabled[0]:
                return
            pos = norm_xy(ev)
            if pos:
                dy = 3 if getattr(ev, "delta", 0) > 0 else -3
                send_queue.put({"type": "mouse_scroll", "x": pos[0], "y": pos[1], "dx": 0, "dy": dy})

        def on_key(ev, kind):
            if not control_enabled[0]:
                return
            key_val = ev.keysym if ev.keysym in InputHandler.KEY_MAP else (ev.char or ev.keysym)
            if key_val:
                send_queue.put({"type": kind, "key": key_val})

        canvas.bind("<Motion>", on_move)
        canvas.bind("<ButtonPress-1>", lambda e: on_btn(e, "mouse_down", "left"))
        canvas.bind("<ButtonRelease-1>", lambda e: on_btn(e, "mouse_up", "left"))
        canvas.bind("<ButtonPress-3>", lambda e: on_btn(e, "mouse_down", "right"))
        canvas.bind("<ButtonRelease-3>", lambda e: on_btn(e, "mouse_up", "right"))
        canvas.bind("<MouseWheel>", on_wheel)
        canvas.bind("<KeyPress>", lambda e: on_key(e, "key_down"))
        canvas.bind("<KeyRelease>", lambda e: on_key(e, "key_up"))

        def render_frame_bytes(jpeg_bytes: bytes):
            if stop_evt.is_set() or Image is None or ImageTk is None:
                return
            try:
                cw = max(320, canvas.winfo_width())
                ch = max(200, canvas.winfo_height())
                img = Image.open(io.BytesIO(jpeg_bytes))
                img.thumbnail((cw, ch), Image.Resampling.BILINEAR)
                iw, ih = img.size
                x0 = (cw - iw) // 2
                y0 = (ch - ih) // 2
                img_box[:] = [x0, y0, iw, ih]
                tk_img = ImageTk.PhotoImage(img)
                photo_ref[0] = tk_img
                canvas.delete("all")
                canvas.create_image(x0, y0, anchor="nw", image=tk_img)
            except Exception:
                pass

        def ws_worker():
            ws_base = base_url.replace("http://", "ws://").replace("https://", "wss://")
            async def _run():
                async with aiohttp.ClientSession() as sess:
                    async def _video_task():
                        url = f"{ws_base}/ws/control?token={token}&fps=14&quality=65&scale=85"
                        async with sess.ws_connect(url, heartbeat=20) as ws:
                            async def _sender():
                                while not stop_evt.is_set() and not ws.closed:
                                    try:
                                        item = send_queue.get_nowait()
                                        await ws.send_json(item)
                                    except queue.Empty:
                                        await asyncio.sleep(0.01)
                            s_task = asyncio.create_task(_sender())
                            try:
                                async for msg in ws:
                                    if stop_evt.is_set():
                                        break
                                    if msg.type == aiohttp.WSMsgType.BINARY:
                                        root.after(0, render_frame_bytes, msg.data)
                            finally:
                                s_task.cancel()

                    async def _audio_task():
                        url = f"{ws_base}/ws/audio?token={token}"
                        try:
                            async with sess.ws_connect(url, heartbeat=20) as ws:
                                async for msg in ws:
                                    if stop_evt.is_set():
                                        break
                                    if msg.type == aiohttp.WSMsgType.TEXT:
                                        cfg = msg.json()
                                        if cfg.get("type") == "audio_config" and audio_enabled[0]:
                                            audio_player.start(cfg.get("sample_rate", 44100), cfg.get("channels", 2))
                                    elif msg.type == aiohttp.WSMsgType.BINARY and audio_enabled[0]:
                                        audio_player.write(msg.data)
                        except Exception:
                            pass

                    await asyncio.gather(_video_task(), _audio_task(), return_exceptions=True)

            try:
                asyncio.run(_run())
            finally:
                audio_player.stop()

        threading.Thread(target=ws_worker, daemon=True).start()

    # Acción del botón "Conectar"
    def do_connect():
        raw_addr = remote_addr_var.get().strip()
        pwd = remote_pwd_var.get().strip()
        if not raw_addr:
            messagebox.showwarning(APP_NAME, "Ingresa la IP interna del equipo remoto (ej. 192.168.1.50:8765).")
            return
        if ":" not in raw_addr:
            raw_addr = f"{raw_addr}:{DEFAULT_PORT}"
        if not pwd:
            pwd = simpledialog.askstring(APP_NAME, f"Contraseña rotativa de {raw_addr}:") or ""
            if not pwd:
                return
        base_url = f"http://{raw_addr}"

        def _auth_worker():
            async def _auth():
                async with aiohttp.ClientSession() as sess:
                    async with sess.post(f"{base_url}/api/auth", json={"password": pwd}, timeout=aiohttp.ClientTimeout(total=6)) as r:
                        return r.status, await r.json()
            try:
                status, data = asyncio.run(_auth())
                if status == 200 and data.get("token"):
                    host = data.get("host", raw_addr)
                    save_recent_session(raw_addr, host)
                    root.after(0, lambda: (
                        remote_pwd_var.set(""),
                        refresh_recents(),
                        open_remote_session_tab(raw_addr, base_url, data["token"], host),
                    ))
                else:
                    msg = data.get("error", "Contraseña incorrecta o expirada.")
                    root.after(0, lambda: messagebox.showerror(APP_NAME, msg))
            except Exception as exc:
                root.after(0, lambda: messagebox.showerror(APP_NAME, f"No se pudo conectar a {raw_addr}:\n{exc}"))

        threading.Thread(target=_auth_worker, daemon=True).start()

    tk.Button(
        connect_bar, text="Conectar", command=do_connect,
        bg=COLOR_RED, fg="#FFFFFF", font=("Segoe UI", 10, "bold"),
        relief="flat", padx=18, pady=6, cursor="hand2"
    ).pack(side="left")

    def tick():
        code, rem, total = auth.get_status()
        pwd_var.set(code)
        timer_var.set(f"Cambia en {rem} s")
        progress["value"] = (rem / max(1, total)) * 100
        active = auth.active_session_count()
        status_var.set(f"En línea • {active} sesión(es) entrante(s)" if server.running else "Servidor detenido")

        while not log_queue.empty():
            line = log_queue.get_nowait()
            log_text.configure(state="normal")
            log_text.insert("end", line + "\n")
            log_text.see("end")
            log_text.configure(state="disabled")

        root.after(250, tick)

    def on_close():
        server.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    server.start()
    tick()
    root.mainloop()


def run_headless(port: int, rotation: int) -> None:
    auth = RotatingAuthManager(rotation_seconds=rotation)
    audio = AudioCaptureManager()
    server = RemoteHostServer(auth=auth, audio=audio, port=port)
    print(f"=== {APP_NAME} v{APP_VERSION} (MIT) ===")
    print(f"Dirección interna: {get_internal_ip()}:{port}")
    server.start()
    last_pwd = ""
    try:
        while True:
            code, rem, _ = auth.get_status()
            if code != last_pwd:
                print(f"[CLAVE ROTATIVA] Nueva contraseña ({rem}s): {code}", flush=True)
                last_pwd = code
            time.sleep(1)
    except KeyboardInterrupt:
        server.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} - Acceso remoto LAN estilo AnyDesk (MIT)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--rotation", type=int, default=DEFAULT_ROTATION_SECONDS)
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()

    if args.headless:
        run_headless(args.port, args.rotation)
    else:
        run_gui(args.port, args.rotation)


if __name__ == "__main__":
    main()
