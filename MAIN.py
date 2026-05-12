import os
import sys

# ============================================================================
# [0. PYINSTALLER NOCONSOLE FIX]
# ============================================================================
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

import time
import json
import socket
import logging
import asyncio
import psutil
import subprocess
import multiprocessing
import urllib.parse
import urllib.request
import math
import hashlib
import uuid
import re
import gc 
from typing import Optional, Dict, Any
from datetime import datetime
from contextlib import asynccontextmanager

# 🛡️ إجبار PyInstaller على دمج مكتبات Uvicorn الداخلية لضمان عمل السيرفر في الـ EXE
import uvicorn.loops.auto
import uvicorn.protocols.http.auto
import uvicorn.protocols.websockets.auto
import uvicorn.lifespan.on

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, BackgroundTasks, Request, Form, HTTPException, Response
from fastapi.responses import JSONResponse, HTMLResponse, FileResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import uvicorn

import threading
import webbrowser
import tkinter as tk
from tkinter import messagebox, filedialog

# ============================================================================
# [1. CONFIGURATION & STATE CORE]
# ============================================================================
if getattr(sys, 'frozen', False):
    APPLICATION_PATH = os.path.dirname(sys.executable)
else:
    APPLICATION_PATH = os.path.dirname(os.path.abspath(__file__))

CREATE_NO_WINDOW = 0x08000000 if os.name == 'nt' else 0

class Config:
    SERVER_PORT = 8080
    UDP_DISCOVERY_PORT = 8081
    
    HLS_OUTPUT_DIR = os.path.join(APPLICATION_PATH, "hls_output")
    HLS_FILE_NAME = "stream.m3u8"
    
    MEDIA_DIR = os.path.join(APPLICATION_PATH, "media")
    MOVIES_DIR = os.path.join(MEDIA_DIR, "movies")
    SERIES_DIR = os.path.join(MEDIA_DIR, "series")
    CHANNELS_CONFIG_FILE = os.path.join(APPLICATION_PATH, "channels_config.json")
    
    CHANNELS = {
        "sports": "الرياضة لايف",
        "islamic": "إسلاميات",
        "movies": "سينما PRO",
        "series": "دراما PRO"
    }

    FFMPEG_BASE_ARGS = [
        "-nostats",
        "-loglevel", "warning", 
        "-pix_fmt", "yuv420p",
        "-profile:v", "main", 
        "-level", "4.0",
        "-r", "30",
        "-g", "60",
        "-keyint_min", "60",
        "-sc_threshold", "0",
        "-c:a", "aac",
        "-b:a", "128k",
        "-ar", "44100",
        "-f", "hls",
        "-hls_time", "4", 
        "-hls_list_size", "15", 
        "-hls_flags", "delete_segments+omit_endlist+independent_segments",
        "-hls_segment_type", "mpegts",
    ]

class AppState:
    allow_downloads = True
    enable_live = True
    enable_vod = True

class AppCache:
    stats_data = {}
    vod_data = {"movies": [], "series": []}
    lock = asyncio.Lock()
    last_movies_mtime = 0.0
    last_series_mtime = 0.0

os.makedirs(Config.HLS_OUTPUT_DIR, exist_ok=True)
for ch in Config.CHANNELS.keys():
    os.makedirs(os.path.join(Config.HLS_OUTPUT_DIR, ch), exist_ok=True)
os.makedirs(Config.MEDIA_DIR, exist_ok=True)
os.makedirs(Config.MOVIES_DIR, exist_ok=True)
os.makedirs(Config.SERIES_DIR, exist_ok=True)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("BthLiveUltimate")

def format_size(size_bytes):
    if size_bytes == 0: return "0B"
    size_name = ("B", "KB", "MB", "GB", "TB")
    i = int(math.floor(math.log(size_bytes, 1024)))
    p = math.pow(1024, i)
    s = round(size_bytes / p, 2)
    return f"{s} {size_name[i]}"

def count_media_files(path):
    if not os.path.exists(path): return 0
    return len([f for f in os.listdir(path) if f.lower().endswith(('.mp4', '.mkv', '.avi', '.webm', '.m4v'))])

def secure_path_join(base_dir: str, filename: str) -> str:
    target_path = os.path.abspath(os.path.join(base_dir, filename))
    if not target_path.startswith(os.path.abspath(base_dir)):
        raise ValueError("محاولة اختراق أمني للمسارات!")
    return target_path

# ============================================================================
# [1.2 LICENSE & CLOUD ACTIVATION MANAGER]
# ============================================================================
class LicenseManager:
    LICENSE_FILE = os.path.join(APPLICATION_PATH, "license.key")
    LICENSE_URL = "https://tjihad.blogspot.com/p/active.html"

    @staticmethod
    def get_hwid() -> str:
        mac = str(uuid.getnode())
        return hashlib.sha256(mac.encode('utf-8')).hexdigest()

    @staticmethod
    def fetch_cloud_license() -> Optional[str]:
        try:
            req = urllib.request.Request(LicenseManager.LICENSE_URL, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
            with urllib.request.urlopen(req, timeout=10) as response:
                html = response.read().decode('utf-8')
                
                start_idx = html.find("START ")
                end_idx = html.find(" END")
                
                if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
                    extracted = html[start_idx:end_idx+4]
                    extracted = extracted.replace('&nbsp;', ' ')
                    clean_text = re.sub(r'<[^>]+>', '', extracted)
                    clean_text = re.sub(r'\s+', ' ', clean_text).strip()
                    return clean_text
        except Exception as e:
            logger.error(f"Cloud fetch failed: {e}")
        return None

    @staticmethod
    def parse_key(key: str):
        key = key.strip()
        if not (key.startswith("START ") and key.endswith(" END")):
            return False, None
        
        core_data = key[6:-4].strip()
        blocks = core_data.split(" ")
        
        my_hwid = LicenseManager.get_hwid()
        valid_license = None
        
        for block in blocks:
            parts = block.split("|")
            if len(parts) >= 4:
                h_id = parts[0]
                name = parts[1]
                expiry = parts[2]
                status = parts[3]
                
                if h_id == my_hwid or h_id == "ALL" or h_id == "abc123":
                    try:
                        exp_date = datetime.strptime(expiry, "%Y-%m-%d")
                        if datetime.now() <= exp_date:
                            valid_license = {
                                "hwid": h_id,
                                "name": name.replace('_', ' '),
                                "expiry": expiry,
                                "status": status.replace('_', ' ')
                            }
                            if h_id == my_hwid:
                                break
                    except Exception:
                        pass
        
        if valid_license:
            return True, valid_license
        return False, None

    @staticmethod
    def is_activated() -> bool:
        if not os.path.exists(LicenseManager.LICENSE_FILE): return False
        try:
            with open(LicenseManager.LICENSE_FILE, 'r', encoding='utf-8') as f:
                key = f.read().strip()
            is_valid, _ = LicenseManager.parse_key(key)
            return is_valid
        except: return False

    @staticmethod
    def get_license_info():
        if not os.path.exists(LicenseManager.LICENSE_FILE): return None
        try:
            with open(LicenseManager.LICENSE_FILE, 'r', encoding='utf-8') as f:
                key = f.read().strip()
            is_valid, info = LicenseManager.parse_key(key)
            return info if is_valid else None
        except: return None

    @staticmethod
    def save_key(key: str):
        with open(LicenseManager.LICENSE_FILE, 'w', encoding='utf-8') as f:
            f.write(key.strip())

# ============================================================================
# [1.5 SETTINGS MANAGER]
# ============================================================================
def load_channels_config():
    if os.path.exists(Config.CHANNELS_CONFIG_FILE):
        try:
            with open(Config.CHANNELS_CONFIG_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception: pass
    default_config = {}
    for ch in Config.CHANNELS.keys():
        default_config[ch] = {
            "input_type": "playlist" if ch in ["movies", "series", "islamic"] else "screen",
            "device": "", "audio": "CABLE Output (VB-Audio Virtual Cable)",
            "encoder": "libx264", "quality": "720p", "auto_start": False
        }
    return default_config

def save_channels_config(config_data):
    try:
        with open(Config.CHANNELS_CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(config_data, f, ensure_ascii=False, indent=4)
    except Exception as e: logger.error(f"Error saving config: {e}")

channels_config = load_channels_config()

async def generate_vod_cache(force=False):
    try:
        current_movies_mtime = os.path.getmtime(Config.MOVIES_DIR)
        current_series_mtime = os.path.getmtime(Config.SERIES_DIR)
    except Exception:
        current_movies_mtime, current_series_mtime = 0.0, 0.0

    if not force and current_movies_mtime == AppCache.last_movies_mtime and current_series_mtime == AppCache.last_series_mtime:
        return 
        
    AppCache.last_movies_mtime = current_movies_mtime
    AppCache.last_series_mtime = current_series_mtime

    def get_files(path_dir, type_name):
        files = []
        if os.path.exists(path_dir):
            for f in os.listdir(path_dir):
                if f.lower().endswith(('.mp4', '.mkv', '.avi', '.webm', '.m4v')):
                    file_path = os.path.join(path_dir, f)
                    try: size = os.path.getsize(file_path)
                    except: size = 0
                    base_name = os.path.splitext(f)[0]
                    name = base_name.replace('.', ' ')

                    thumbnail_url = ""
                    for ext in ['.jpg', '.jpeg', '.png']:
                        thumb_path = os.path.join(path_dir, base_name + ext)
                        if os.path.exists(thumb_path):
                            thumbnail_url = f"/media/{type_name}/{urllib.parse.quote(base_name + ext)}"
                            break
                    if not thumbnail_url:
                        for ext in ['.jpg', '.jpeg', '.png']:
                            default_thumb_path = os.path.join(path_dir, 'default' + ext)
                            if os.path.exists(default_thumb_path):
                                thumbnail_url = f"/media/{type_name}/default{ext}"
                                break

                    files.append({
                        "filename": f, "name": name, 
                        "size_fmt": format_size(size), "thumbnail": thumbnail_url
                    })
        return files
    
    async with AppCache.lock:
        AppCache.vod_data = {
            "movies": get_files(Config.MOVIES_DIR, "movies"),
            "series": get_files(Config.SERIES_DIR, "series")
        }

# ============================================================================
# [2. NETWORK & STREAM PROCESS MANAGER]
# ============================================================================
class NetworkCore:
    @staticmethod
    def get_local_ip() -> str:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception: return "127.0.0.1"

    @staticmethod
    def get_free_port(starting_port=8080, max_attempts=10) -> int:
        for port in range(starting_port, starting_port + max_attempts):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                try:
                    s.bind(("", port))
                    return port
                except OSError:
                    continue
        return starting_port 

    @staticmethod
    async def udp_discovery_server():
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(("", 0))
        local_ip = NetworkCore.get_local_ip()
        message = json.dumps({"name": "Estiraha_Mega_Share_ULTIMATE", "ip": local_ip, "port": Config.SERVER_PORT, "type": "media_server"}).encode('utf-8')
        while True:
            try: sock.sendto(message, ('<broadcast>', Config.UDP_DISCOVERY_PORT))
            except: pass
            await asyncio.sleep(3)

class StreamEngine:
    def __init__(self, channel_id: str):
        self.channel_id = channel_id
        self.channel_dir = os.path.join(Config.HLS_OUTPUT_DIR, channel_id)
        self.process: Optional[asyncio.subprocess.Process] = None
        self.is_running = False
        self.should_run = False
        self.start_time: Optional[datetime] = None
        self.restarts = 0
        
        cfg = channels_config.get(channel_id, {})
        self.current_input_type = cfg.get("input_type", "screen")
        self.current_input_device = cfg.get("device", "")
        self.current_audio_device = cfg.get("audio", "")
        self.current_encoder = cfg.get("encoder", "libx264")
        self.current_quality = cfg.get("quality", "720p")
        self.last_error = "" 
        self._monitor_task: Optional[asyncio.Task] = None

    def _cleanup_old_hls(self):
        for f in os.listdir(self.channel_dir):
            if f.endswith(".m3u8") or f.endswith(".ts") or f.endswith(".txt"):
                try: os.remove(os.path.join(self.channel_dir, f))
                except: pass

    def _build_ffmpeg_cmd(self) -> list:
        ffmpeg_executable = "ffmpeg"
        local_ffmpeg_path = os.path.join(APPLICATION_PATH, "ffmpeg.exe")
        if os.path.exists(local_ffmpeg_path):
            ffmpeg_executable = local_ffmpeg_path
            
        cmd = [ffmpeg_executable, "-y"]
        
        if self.current_input_type == "screen_ddagrab":
            cmd.extend(["-f", "ddagrab", "-framerate", "30", "-i", "desktop"])
        elif self.current_input_type == "screen":
            cmd.extend(["-f", "gdigrab", "-framerate", "30", "-rtbufsize", "100M", "-draw_mouse", "0", "-i", "desktop"])
        elif self.current_input_type == "capture_card":
            cmd.extend(["-f", "dshow", "-vcodec", "mjpeg", "-framerate", "30", "-rtbufsize", "256M", "-i", f"video={self.current_input_device}"])
        elif self.current_input_type == "file":
            if not os.path.exists(self.current_input_device): raise FileNotFoundError(f"ملف الفيديو غير موجود: {self.current_input_device}")
            cmd.extend(["-re", "-stream_loop", "-1", "-i", self.current_input_device])
        elif self.current_input_type == "folder":
            folder_path = self.current_input_device
            if not os.path.exists(folder_path) or not os.path.isdir(folder_path): raise FileNotFoundError(f"المجلد غير موجود: {folder_path}")
            files = [os.path.join(folder_path, f) for f in os.listdir(folder_path) if f.lower().endswith(('.mp4', '.mkv', '.avi', '.ts', '.mov'))]
            if not files: raise FileNotFoundError(f"لا يوجد ملفات فيديو في المجلد: {folder_path}")
            playlist_path = os.path.join(self.channel_dir, "playlist.txt")
            with open(playlist_path, 'w', encoding='utf-8') as f:
                for file_path in files:
                    safe_path = file_path.replace("'", "'\\''")
                    f.write(f"file '{safe_path}'\n")
            cmd.extend(["-re", "-stream_loop", "-1", "-safe", "0", "-f", "concat", "-i", playlist_path])
        elif self.current_input_type == "playlist":
            playlist_path = os.path.join(self.channel_dir, "playlist.txt")
            with open(playlist_path, 'w', encoding='utf-8') as f:
                files = self.current_input_device.split('|')
                for file_path in files:
                    if file_path.strip():
                        safe_path = file_path.strip().replace("'", "'\\''")
                        f.write(f"file '{safe_path}'\n")
            cmd.extend(["-re", "-stream_loop", "-1", "-safe", "0", "-f", "concat", "-i", playlist_path])
        else:
            raise ValueError("Unsupported input type")

        if self.current_input_type not in ["file", "playlist", "folder"] and self.current_audio_device and self.current_audio_device.lower() != "none":
            cmd.extend(["-f", "dshow", "-i", f"audio={self.current_audio_device}"])

        if self.current_encoder == "h264_nvenc": cmd.extend(["-c:v", "h264_nvenc", "-preset", "p4", "-zerolatency", "1"])
        elif self.current_encoder == "h264_qsv": cmd.extend(["-c:v", "h264_qsv", "-preset", "veryfast"])
        elif self.current_encoder == "h264_amf": cmd.extend(["-c:v", "h264_amf", "-usage", "lowlatency"])
        else: cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-threads", "2"])

        cmd.extend(Config.FFMPEG_BASE_ARGS)

        if self.current_quality == "1080p": cmd.extend(["-vf", "scale=1920:1080", "-b:v", "4000k", "-maxrate", "4000k", "-bufsize", "8000k"])
        elif self.current_quality == "720p": cmd.extend(["-vf", "scale=1280:720", "-b:v", "2000k", "-maxrate", "2000k", "-bufsize", "4000k"])
        elif self.current_quality == "480p": cmd.extend(["-vf", "scale=854:480", "-b:v", "1000k", "-maxrate", "1000k", "-bufsize", "2000k"])
        
        cmd.append(os.path.join(self.channel_dir, Config.HLS_FILE_NAME))
        return cmd

    async def start(self, input_type: str, device_name: str, audio_device: str, encoder: str, quality: str):
        if self.is_running: return {"status": "error", "message": "القناة تعمل بالفعل"}
        self.should_run = True
        self.last_error = "" 
        self.current_input_type = input_type
        self.current_input_device = device_name
        self.current_audio_device = audio_device
        self.current_encoder = encoder
        self.current_quality = quality
        
        channels_config[self.channel_id].update({
            "input_type": input_type, "device": device_name, "audio": audio_device,
            "encoder": encoder, "quality": quality
        })
        save_channels_config(channels_config)

        self.restarts = 0
        self._cleanup_old_hls()
        if self._monitor_task is None or self._monitor_task.done():
            self._monitor_task = asyncio.create_task(self._health_check_loop())
        return {"status": "success", "message": "تم إطلاق البث بنجاح"}

    async def stop(self):
        self.should_run = False
        if self.process:
            try:
                try: self.process.terminate()
                except ProcessLookupError: pass
                await asyncio.wait_for(self.process.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                try: self.process.kill()
                except ProcessLookupError: pass
        self.is_running = False
        self.start_time = None
        self._cleanup_old_hls()
        return {"status": "success", "message": "تم إيقاف البث"}

    async def _consume_stderr(self):
        try:
            while self.process and self.is_running:
                line = await self.process.stderr.readline()
                if not line: break
                msg = line.decode('utf-8', errors='ignore').strip()
                if "error" in msg.lower():
                    self.last_error = msg
        except Exception:
            pass

    async def _health_check_loop(self):
        while self.should_run:
            if not self.is_running:
                try:
                    cmd = self._build_ffmpeg_cmd()
                    self.process = await asyncio.create_subprocess_exec(
                        *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                        creationflags=CREATE_NO_WINDOW
                    )
                    self.is_running = True
                    self.start_time = datetime.now()
                    self.last_error = "" 
                    asyncio.create_task(self._consume_stderr())
                except FileNotFoundError as e:
                    self.last_error = f"⚠️ خطأ: {str(e)}"
                    self.should_run = False
                    break
                except Exception as e:
                    self.last_error = f"⚠️ فشل بدء البث: {str(e)}"
                    await asyncio.sleep(5)
                    continue

            if self.process and self.process.returncode is not None:
                self.is_running = False
                try:
                    err_data = await self.process.stderr.read()
                    err_msg = err_data.decode('utf-8', errors='ignore').strip()
                    if err_msg:
                        self.last_error = "انقطاع مفاجئ:\n" + "\n".join(err_msg.split("\n")[-4:])
                except: pass
                if self.should_run:
                    self.restarts += 1
                    await asyncio.sleep(2) 
            await asyncio.sleep(1)

    def get_status(self) -> Dict[str, Any]:
        uptime = 0
        if self.start_time and self.is_running:
            uptime = (datetime.now() - self.start_time).total_seconds()
        return {
            "channel_id": self.channel_id, "is_running": self.is_running,
            "uptime_seconds": int(uptime), "restarts": self.restarts,
            "input_type": self.current_input_type, "encoder": self.current_encoder,
            "quality": self.current_quality, "last_error": self.last_error 
        }

stream_engines = {ch_id: StreamEngine(ch_id) for ch_id in Config.CHANNELS.keys()}

class SystemMonitor:
    @staticmethod
    def get_stats() -> Dict[str, Any]:
        try:
            cpu = psutil.cpu_percent(interval=0.1)
            ram = psutil.virtual_memory().percent
        except:
            cpu = 0; ram = 0
        return {
            "cpu_percent": cpu, "ram_percent": ram,
            "movies_count": count_media_files(Config.MOVIES_DIR),
            "series_count": count_media_files(Config.SERIES_DIR),
        }

    @staticmethod
    def kill_zombie_ffmpeg():
        try:
            for proc in psutil.process_iter(['pid', 'name']):
                if proc.info['name'] == 'ffmpeg.exe':
                    proc.kill()
            logger.info("تم تنظيف عمليات FFmpeg العالقة من الخلفية.")
        except Exception:
            pass

# ============================================================================
# [4. FASTAPI & BACKGROUND WORKERS]
# ============================================================================
async def cache_worker():
    counter = 0
    await generate_vod_cache(force=True) 
    while True:
        try:
            stats = SystemMonitor.get_stats()
            streams = [engine.get_status() for engine in stream_engines.values()]
            async with AppCache.lock:
                AppCache.stats_data = {"server": stats, "streams": streams}
            
            counter += 2
            if counter >= 10: 
                await generate_vod_cache()
                counter = 0
                gc.collect() 
        except Exception as e: logger.error(f"Cache Worker Error: {e}")
        await asyncio.sleep(2)

async def garbage_collector_worker():
    while True:
        try:
            now = time.time()
            for ch_id in Config.CHANNELS.keys():
                ch_dir = os.path.join(Config.HLS_OUTPUT_DIR, ch_id)
                if not os.path.exists(ch_dir): continue
                for f in os.listdir(ch_dir):
                    if f.endswith('.ts'):
                        filepath = os.path.join(ch_dir, f)
                        if os.path.isfile(filepath) and os.stat(filepath).st_mtime < now - 300:
                            try: os.remove(filepath)
                            except: pass
        except Exception: pass
        await asyncio.sleep(300)

@asynccontextmanager
async def lifespan(app: FastAPI):
    SystemMonitor.kill_zombie_ffmpeg()
    
    asyncio.create_task(NetworkCore.udp_discovery_server())
    asyncio.create_task(cache_worker()) 
    asyncio.create_task(garbage_collector_worker()) 
    
    for ch_id, engine in stream_engines.items():
        cfg = channels_config.get(ch_id, {})
        if cfg.get("auto_start") and cfg.get("device"):
            try:
                if AppState.enable_live:
                    await engine.start(
                        input_type=cfg["input_type"], device_name=cfg["device"],
                        audio_device=cfg["audio"], encoder=cfg["encoder"], quality=cfg["quality"]
                    )
            except Exception as e: logger.error(f"فشل التشغيل التلقائي لـ {ch_id}: {e}")
    yield
    for engine in stream_engines.values(): await engine.stop()
    SystemMonitor.kill_zombie_ffmpeg()

app = FastAPI(title="BthLive Ultimate System", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"Unhandled Server Error on {request.url}: {exc}")
    return JSONResponse(status_code=500, content={"status": "error", "message": "حدث خطأ داخلي. النظام مستمر."})

app.mount("/stream", StaticFiles(directory=Config.HLS_OUTPUT_DIR), name="stream")
app.mount("/media", StaticFiles(directory=Config.MEDIA_DIR), name="media")

# ============================================================================
# [5. UI TEMPLATES - ALIVE & DYNAMIC DESIGN]
# ============================================================================
DEVELOPER_CREDIT = """
<div class="text-center py-5 mt-8 w-full z-50 relative">
    <p class="text-gray-500 font-black text-sm tracking-wider opacity-60 hover:opacity-100 transition-opacity">تطوير المهندس جهاد أحمد 🚀</p>
</div>
"""

OFFLINE_HTML = """
<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>الخدمة متوقفة</title>
    <link href="https://fonts.googleapis.com/css2?family=Cairo:wght@700;900&display=swap" rel="stylesheet">
    <style>
        body { background: #050505; color: white; font-family: 'Cairo', sans-serif; display: flex; flex-direction: column; justify-content: center; align-items: center; height: 100vh; margin: 0; }
        .msg-box { text-align: center; background: rgba(255,255,255,0.03); padding: 50px; border-radius: 20px; border: 1px solid rgba(255,255,255,0.05); box-shadow: 0 10px 30px rgba(0,0,0,0.8); }
        h1 { color: #ef4444; font-size: 2.5rem; margin-bottom: 10px; }
        p { color: #a1a1aa; font-size: 1.2rem;}
        .icon { font-size: 5rem; margin-bottom: 20px; filter: grayscale(100%) opacity(0.5); }
    </style>
</head>
<body>
    <div class="msg-box">
        <div class="icon">🔌</div>
        <h1>الخدمة متوقفة حالياً</h1>
        <p>عذراً، تم إيقاف هذه الخدمة مؤقتاً من قبل إدارة النظام.<br>يرجى المحاولة لاحقاً.</p>
    </div>
</body>
</html>
"""

LOGIN_HTML = """
<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>تسجيل الدخول | إدارة النظام</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;700;900&display=swap" rel="stylesheet">
    <style>
        @keyframes gradientMove { 0% { background-position: 0% 50%; } 50% { background-position: 100% 50%; } 100% { background-position: 0% 50%; } }
        @keyframes float { 0% { transform: translateY(0px); } 50% { transform: translateY(-10px); } 100% { transform: translateY(0px); } }
        body { background: linear-gradient(-45deg, #0f172a, #020617, #4c1d95, #1e1b4b); background-size: 400% 400%; animation: gradientMove 15s ease infinite; color: white; font-family: 'Cairo', sans-serif; overflow: hidden; }
        .login-card { background: rgba(10, 10, 10, 0.6); backdrop-filter: blur(20px); border-radius: 20px; border: 1px solid rgba(255, 255, 255, 0.1); box-shadow: 0 25px 50px -12px rgba(0, 0, 0, 1), 0 0 30px rgba(16, 185, 129, 0.1); }
        .floating-icon { animation: float 4s ease-in-out infinite; }
        .btn-brand { background: linear-gradient(135deg, #10b981, #059669); color: white; transition: all 0.3s; }
        .btn-brand:hover { transform: translateY(-3px); box-shadow: 0 10px 25px rgba(16, 185, 129, 0.4); }
    </style>
</head>
<body class="min-h-screen flex flex-col items-center justify-center p-4 relative">
    <div class="flex-grow flex items-center justify-center w-full">
        <div class="login-card p-10 max-w-sm w-full">
            <div class="text-center mb-8 flex flex-col items-center">
                <div class="floating-icon inline-flex items-center justify-center w-20 h-20 rounded-full bg-emerald-500/20 text-emerald-400 mb-4 border border-emerald-500/30 shadow-[0_0_30px_rgba(16,185,129,0.3)]">
                    <svg class="w-10 h-10" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z"></path></svg>
                </div>
                <h1 class="text-3xl font-black mb-1 text-transparent bg-clip-text bg-gradient-to-r from-emerald-400 to-cyan-400">إدارة النظام</h1>
                <p class="text-gray-400 text-sm tracking-wide">النظام المركزي المشفر</p>
            </div>
            <form action="/login" method="POST" class="flex flex-col gap-6">
                <input type="password" name="password" placeholder="رمز المرور (0000)" class="w-full bg-black/50 border border-white/10 rounded-xl px-4 py-4 text-white text-lg focus:outline-none focus:border-emerald-500 focus:ring-1 focus:ring-emerald-500 transition-all text-center tracking-widest" required>
                <button type="submit" class="w-full btn-brand font-black py-4 rounded-xl text-lg tracking-wider">دخول النظام</button>
            </form>
        </div>
    </div>
""" + DEVELOPER_CREDIT + """
</body>
</html>
"""

LIVE_PLAYER_HTML = """
<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
    <title>البث المباشر</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <script src="https://cdn.jsdelivr.net/npm/hls.js@latest"></script>
    <link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;700;900&display=swap" rel="stylesheet">
    <style>
        @keyframes slowZoom { 0% { transform: scale(1); } 100% { transform: scale(1.1); } }
        @keyframes float { 0% { transform: translateY(0px); } 50% { transform: translateY(-8px); } 100% { transform: translateY(0px); } }
        @keyframes pulseGlow { 0%, 100% { box-shadow: 0 0 15px rgba(229, 9, 20, 0.4); } 50% { box-shadow: 0 0 30px rgba(229, 9, 20, 0.8); } }
        
        body { background-color: #050505; color: white; margin: 0; padding: 0; font-family: 'Cairo', sans-serif; overflow-x: hidden; touch-action: manipulation; }
        .hide-scrollbar::-webkit-scrollbar { display: none; }
        .hide-scrollbar { -ms-overflow-style: none; scrollbar-width: none; }

        .navbar { position: fixed; top: 0; left: 0; width: 100%; padding: 15px 4%; display: flex; justify-content: space-between; align-items: center; z-index: 40; background: linear-gradient(to bottom, rgba(0,0,0,0.8), transparent); backdrop-filter: blur(5px);}
        .logo { font-weight: 900; font-size: 1.5rem; color: #e50914; letter-spacing: 1px; text-transform: uppercase; text-decoration: none; text-shadow: 0 2px 10px rgba(229, 9, 20, 0.3);}
        .nav-links { display: flex; gap: 15px; }
        .nav-link { color: #a1a1aa; text-decoration: none; font-weight: 700; font-size: 1rem; transition: color 0.3s; }
        .nav-link:hover, .nav-link.active { color: white; }

        .hero { position: relative; height: 50vh; overflow: hidden; }
        @media (min-width: 768px) { .hero { height: 60vh; } }
        
        .hero-bg { position: absolute; inset: 0; background-image: url('https://images.unsplash.com/photo-1540747913346-19e32dc3e97e?auto=format&fit=crop&q=80'); background-size: cover; background-position: center; animation: slowZoom 20s ease-in-out infinite alternate; z-index: 0;}
        .hero::after { content: ''; position: absolute; inset: 0; background: linear-gradient(to top, #050505 0%, transparent 80%), linear-gradient(to right, rgba(5,5,5,0.8) 0%, transparent 100%); z-index: 1;}
        
        .hero-content { position: absolute; bottom: 0; left: 0; right: 0; z-index: 10; padding: 40px 5%; }
        .hero-title { font-size: 2.5rem; font-weight: 900; margin-bottom: 10px; line-height: 1.2; text-shadow: 0 4px 20px rgba(0,0,0,0.8); }
        @media (min-width: 768px) { .hero-title { font-size: 4rem; } }

        .section-title { font-size: 1.2rem; font-weight: 900; margin: 0 4% 15px 4%; color: #f8fafc; display: flex; align-items: center; gap: 10px;}
        .section-title::before { content: ''; display: inline-block; width: 4px; height: 20px; background: #e50914; border-radius: 4px; }
        
        .channels-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); gap: 20px; padding: 0 4% 30px 4%; width: 100%; max-width: 1400px; margin: 0 auto;}
        
        .media-card { aspect-ratio: 16/9; background: #111; border-radius: 16px; cursor: pointer; transition: all 0.4s cubic-bezier(0.2, 0.8, 0.2, 1); position: relative; overflow: hidden; box-shadow: 0 6px 15px rgba(0,0,0,0.5);}
        .media-card:hover { transform: translateY(-8px) scale(1.02); z-index: 10; box-shadow: 0 20px 40px rgba(0,0,0,0.8), 0 0 25px rgba(229, 9, 20, 0.3);}
        
        .bg-sports { background: linear-gradient(135deg, #020617, #1d4ed8); }
        .bg-islamic { background: linear-gradient(135deg, #022c22, #059669); }
        .bg-movies { background: linear-gradient(135deg, #2e1065, #7e22ce); }
        .bg-series { background: linear-gradient(135deg, #450a0a, #dc2626); }

        .card-content { position: absolute; inset: 0; display: flex; flex-direction: column; justify-content: center; align-items: center; padding: 15px; background: linear-gradient(to top, rgba(0,0,0,0.95) 0%, rgba(0,0,0,0.1) 60%, transparent 100%); }
        .card-icon { font-size: 3rem; margin-bottom: 5px; text-shadow: 0 5px 15px rgba(0,0,0,0.9); transition: transform 0.4s ease; animation: float 4s ease-in-out infinite; }
        .media-card:hover .card-icon { transform: scale(1.2); animation-play-state: paused;}
        .card-title { font-weight: 900; font-size: 1.1rem; text-shadow: 0 2px 5px rgba(0,0,0,0.9); text-align: center; }
        
        .live-badge { position: absolute; top: 10px; right: 10px; background: #e50914; color: white; font-size: 0.7rem; font-weight: 900; padding: 4px 10px; border-radius: 6px; animation: pulseGlow 2s infinite; letter-spacing: 0.5px;}

        #player-view { position: fixed; inset: 0; background: #000; z-index: 9999; display: none; }
        video { width: 100%; height: 100%; object-fit: contain; outline: none; }
        
        .player-ui { position: absolute; inset: 0; display: flex; flex-direction: column; justify-content: space-between; transition: opacity 0.4s; pointer-events: none;}
        .player-ui.idle { opacity: 0; }
        
        .player-top { padding: 20px; display: flex; justify-content: space-between; align-items: center; background: linear-gradient(to bottom, rgba(0,0,0,0.8), transparent); pointer-events: auto;}
        
        .btn-icon { background: rgba(255,255,255,0.1); backdrop-filter: blur(10px); border: 1px solid rgba(255,255,255,0.1); color: white; width: 45px; height: 45px; border-radius: 50%; display: flex; justify-content: center; align-items: center; cursor: pointer; transition: all 0.3s cubic-bezier(0.175, 0.885, 0.32, 1.275); outline: none; padding:0;}
        .btn-icon:hover { background: rgba(229,9,20,0.8); border-color: #e50914; transform: scale(1.1); }
        
        .player-title { font-weight: 900; font-size: 1.2rem; text-shadow: 0 2px 5px rgba(0,0,0,0.8); }

        .player-bottom { padding: 20px; background: linear-gradient(to top, rgba(0,0,0,0.8), transparent); display: flex; justify-content: flex-end; pointer-events: auto;}

        .loading-overlay { position: absolute; inset: 0; background: #000; z-index: 40; display: flex; flex-direction: column; justify-content: center; align-items: center; transition: opacity 0.4s; }
        .spinner { border: 4px solid rgba(229,9,20,0.1); border-top: 4px solid #e50914; border-radius: 50%; width: 50px; height: 50px; animation: spin 1s linear infinite; margin-bottom: 15px;}
        @keyframes spin { 0% { transform: rotate(0deg); } 100% { transform: rotate(360deg); } }
    </style>
</head>
<body>
    <div id="portal-view">
        <nav class="navbar">
            <a href="/" class="logo">LIVE TV</a>
            <div class="nav-links">
                <a href="/" id="nav-live" class="nav-link active">مباشر</a>
                <a href="/library" id="nav-vod" class="nav-link">المكتبة</a>
            </div>
        </nav>
        
        <div class="hero">
            <div class="hero-bg"></div>
            <div class="hero-content">
                <h1 class="hero-title">البث <span class="text-red-500">المباشر</span></h1>
                <p class="text-lg md:text-xl text-gray-300 font-bold max-w-2xl drop-shadow-md">القنوات الحية والفعاليات الرياضية على مدار الساعة.</p>
            </div>
        </div>

        <div class="mt-8 relative z-10 flex flex-col min-h-[40vh]">
            <h2 class="section-title">القنوات المباشرة</h2>
            <div class="channels-grid">
                <div onclick="playLive('sports', 'الرياضة لايف')" class="media-card bg-sports">
                    <div class="live-badge">مباشر الآن</div>
                    <div class="card-content"><div class="card-icon">⚽</div><h3 class="card-title">الرياضة</h3></div>
                </div>
                <div onclick="playLive('islamic', 'إسلاميات')" class="media-card bg-islamic">
                    <div class="live-badge" style="background:#10b981; box-shadow: 0 0 15px rgba(16,185,129,0.5);">بث متواصل</div>
                    <div class="card-content"><div class="card-icon">🕋</div><h3 class="card-title">إسلاميات</h3></div>
                </div>
                <div onclick="playLive('movies', 'سينما PRO')" class="media-card bg-movies">
                    <div class="live-badge">مباشر الآن</div>
                    <div class="card-content"><div class="card-icon">🎬</div><h3 class="card-title">أفلام</h3></div>
                </div>
                <div onclick="playLive('series', 'دراما PRO')" class="media-card bg-series">
                    <div class="live-badge">مباشر الآن</div>
                    <div class="card-content"><div class="card-icon">📺</div><h3 class="card-title">مسلسلات</h3></div>
                </div>
            </div>
            
            <div class="mt-auto pb-4">
""" + DEVELOPER_CREDIT + """
            </div>
        </div>
    </div>

    <div id="player-view">
        <video id="video-element" playsinline></video>
        
        <div id="loading-overlay" class="loading-overlay">
            <div class="spinner"></div>
            <p class="text-gray-300 font-bold tracking-widest text-sm uppercase">جاري تأمين الاتصال...</p>
        </div>

        <div id="player-ui" class="player-ui">
            <div class="player-top">
                <button onclick="closePlayer()" class="btn-icon" title="عودة">
                    <svg fill="none" stroke="currentColor" viewBox="0 0 24 24" width="24" height="24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.5" d="M10 19l-7-7m0 0l7-7m-7 7h18"></path></svg>
                </button>
                <h2 id="player-title" class="player-title" dir="auto"></h2>
                <div style="width:45px;"></div>
            </div>

            <div class="player-bottom">
                <button id="fullscreen-btn" class="btn-icon" style="background:none; border:none; border-radius:0; width:auto; height:auto;" title="شاشة كاملة">
                    <svg viewBox="0 0 24 24" fill="currentColor" width="28" height="28"><path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z"/></svg>
                </button>
            </div>
        </div>
    </div>

    <script>
        const portalView = document.getElementById('portal-view');
        const playerView = document.getElementById('player-view');
        const video = document.getElementById('video-element');
        const playerUI = document.getElementById('player-ui');
        const loadingOverlay = document.getElementById('loading-overlay');
        const playerTitle = document.getElementById('player-title');
        const fullscreenBtn = document.getElementById('fullscreen-btn');
        
        let hls = null;
        let idleTimeout;

        fetch('/api/settings').then(r=>r.json()).then(d => {
            if(!d.enable_live) document.getElementById('nav-live').style.display = 'none';
            if(!d.enable_vod) document.getElementById('nav-vod').style.display = 'none';
        });

        function playLive(sourceId, title) {
            playerTitle.innerText = "🔴 " + title;
            portalView.style.display = 'none';
            playerView.style.display = 'block';
            loadingOverlay.style.opacity = '1';
            
            const url = `/stream/${sourceId}/stream.m3u8?t=` + new Date().getTime();
            if (Hls.isSupported()) {
                hls = new Hls({ maxMaxBufferLength: 30, maxBufferSize: 60 * 1000 * 1000, liveSyncDurationCount: 3, enableWorker: true });
                hls.loadSource(url);
                hls.attachMedia(video);
                hls.on(Hls.Events.MANIFEST_PARSED, () => video.play().catch(e=>console.log(e)));
                hls.on(Hls.Events.ERROR, function(event, data) {
                    if (data.fatal) {
                        loadingOverlay.style.opacity = '1';
                        loadingOverlay.innerHTML = '<p class="text-red-500 font-bold text-xl">البث متوقف من المصدر</p>';
                    }
                });
            } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
                video.src = url;
                video.play();
            }
            setupPlayerIdle();
        }

        function closePlayer() {
            playerView.style.display = 'none';
            portalView.style.display = 'block';
            video.pause();
            video.src = '';
            if(hls) { hls.destroy(); hls = null; }
            if (document.fullscreenElement) document.exitFullscreen();
            clearTimeout(idleTimeout);
        }

        video.addEventListener('playing', () => {
            loadingOverlay.style.opacity = '0';
        });

        fullscreenBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            if (!document.fullscreenElement) playerView.requestFullscreen();
            else document.exitFullscreen();
        });

        function setupPlayerIdle() {
            const resetIdle = () => {
                playerUI.classList.remove('idle');
                clearTimeout(idleTimeout);
                idleTimeout = setTimeout(() => { playerUI.classList.add('idle'); }, 2500);
            };
            playerView.addEventListener('mousemove', resetIdle);
            playerView.addEventListener('touchstart', resetIdle);
            resetIdle();
        }
    </script>
</body>
</html>
"""

LIBRARY_PLAYER_HTML = """
<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
    <title>السينما المحلية | الأفلام والمسلسلات</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;700;900&display=swap" rel="stylesheet">
    <style>
        body { background-color: #050505; color: white; margin: 0; padding: 0; font-family: 'Cairo', sans-serif; overflow-x: hidden; touch-action: manipulation; }
        
        .hide-scrollbar::-webkit-scrollbar { display: none; }
        .hide-scrollbar { -ms-overflow-style: none; scrollbar-width: none; }
        .truncate-2-lines { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; text-overflow: ellipsis;}

        /* خلفية ديناميكية سينمائية */
        #dynamic-bg-container { position: fixed; inset: 0; z-index: -2; background: #050505; }
        .dynamic-bg { position: absolute; inset: -10%; background-size: cover; background-position: center; filter: blur(30px) brightness(0.35); transition: opacity 1s ease-in-out; opacity: 0; }
        .dynamic-bg.active { opacity: 1; }

        /* شريط التنقل الزجاجي */
        .navbar { position: fixed; top: 0; left: 0; width: 100%; padding: 15px 4%; display: flex; justify-content: space-between; align-items: center; z-index: 40; background: linear-gradient(to bottom, rgba(0,0,0,0.8), transparent); }
        .logo { font-weight: 900; font-size: 1.5rem; color: #f59e0b; letter-spacing: 1px; text-transform: uppercase; text-decoration: none; text-shadow: 0 2px 10px rgba(245, 158, 11, 0.3);}
        .nav-links { display: flex; gap: 15px; }
        .nav-link { color: #a1a1aa; text-decoration: none; font-weight: 700; font-size: 1rem; transition: color 0.3s; }
        .nav-link:hover, .nav-link.active { color: white; }

        /* شريط البحث الذكي */
        .search-container { position: absolute; top: 80px; right: 4%; max-width: 400px; width: 92%; z-index: 30;}
        .search-input { width: 100%; background: rgba(255,255,255,0.05); backdrop-filter: blur(10px); border: 1px solid rgba(255,255,255,0.1); color: white; padding: 12px 20px 12px 45px; border-radius: 30px; font-size: 1rem; font-family: 'Cairo'; outline: none; transition: all 0.3s; box-shadow: 0 4px 15px rgba(0,0,0,0.3);}
        .search-input:focus { border-color: #f59e0b; background: rgba(0,0,0,0.6); box-shadow: 0 0 20px rgba(245, 158, 11, 0.2);}
        .search-icon { position: absolute; left: 15px; top: 50%; transform: translateY(-50%); color: #a1a1aa; font-size: 1.2rem;}

        .section-title { font-size: 1.5rem; font-weight: 900; margin: 40px 4% 0px 4%; color: #f8fafc; display: flex; justify-content: space-between; align-items: center;}
        .title-text { display: flex; align-items: center; gap: 10px; }
        .title-text::before { content: ''; display: inline-block; width: 5px; height: 22px; background: #f59e0b; border-radius: 4px; }
        .items-count { font-size: 0.85rem; color: #a1a1aa; font-weight: bold; background: rgba(255,255,255,0.05); padding: 4px 12px; border-radius: 20px; border: 1px solid rgba(255,255,255,0.05);}

        .carousel-wrapper { position: relative; margin: 20px 0 60px 0; overflow: hidden;}
        
        .carousel-track { 
            display: flex; 
            overflow-x: auto; 
            scroll-snap-type: x mandatory; 
            scroll-behavior: smooth; 
            align-items: center;
            padding: 40px calc(50vw - 120px); 
            gap: 20px;
        }
        @media (max-width: 768px) {
            .carousel-track { padding: 30px calc(50vw - 90px); gap: 15px;}
        }
        .carousel-track::-webkit-scrollbar { display: none; }

        .cinematic-card { 
            scroll-snap-align: center; 
            flex-shrink: 0; 
            width: 240px; 
            aspect-ratio: 2/3; 
            border-radius: 16px; 
            background-size: cover; 
            background-position: center; 
            position: relative; 
            transition: all 0.5s cubic-bezier(0.25, 0.46, 0.45, 0.94); 
            transform: scale(0.85); 
            opacity: 0.4; 
            filter: blur(3px) brightness(0.5); 
            cursor: pointer; 
            box-shadow: 0 10px 20px rgba(0,0,0,0.5); 
        }
        @media (max-width: 768px) { .cinematic-card { width: 180px; } }

        .cinematic-card.focused { 
            transform: scale(1.15) translateY(-10px); 
            opacity: 1; 
            filter: blur(0) brightness(1); 
            box-shadow: 0 30px 60px rgba(0,0,0,0.9), 0 0 30px rgba(245, 158, 11, 0.15); 
            z-index: 20; 
            border: 1px solid rgba(255,255,255,0.1); 
        }

        .card-details { 
            position: absolute; 
            inset: 0; 
            background: linear-gradient(to top, rgba(0,0,0,0.95) 0%, rgba(0,0,0,0.4) 50%, transparent 100%); 
            display: flex; 
            flex-direction: column; 
            justify-content: flex-end; 
            padding: 20px; 
            opacity: 0; 
            transition: all 0.4s ease; 
            transform: translateY(20px); 
            border-radius: 16px;
        }
        
        .cinematic-card.focused .card-details { opacity: 1; transform: translateY(0); }
        
        .play-btn-circle { 
            width: 60px; height: 60px; 
            background: #f59e0b; 
            border-radius: 50%; 
            display: flex; justify-content: center; align-items: center; 
            margin: 0 auto auto auto; 
            transform: scale(0); 
            transition: transform 0.5s cubic-bezier(0.175, 0.885, 0.32, 1.275); 
            box-shadow: 0 10px 20px rgba(245, 158, 11, 0.5); 
        }
        .cinematic-card.focused .play-btn-circle { transform: scale(1); }
        .play-btn-circle:hover { background: #d97706; transform: scale(1.1) !important;}

        .load-more-container { text-align: center; padding: 10px 0 20px 0; }
        .btn-load-more { background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1); color: white; padding: 10px 30px; border-radius: 30px; font-weight: bold; font-family: 'Cairo'; cursor: pointer; transition: all 0.3s; }
        .btn-load-more:hover { background: rgba(245, 158, 11, 0.2); border-color: #f59e0b; color: #f59e0b; }
        .btn-load-more.hidden { display: none; }

        #player-view { position: fixed; inset: 0; background: #000; z-index: 9999; display: none; }
        video { width: 100%; height: 100%; object-fit: contain; outline: none; }
        
        .player-ui { position: absolute; inset: 0; display: flex; flex-direction: column; justify-content: space-between; transition: opacity 0.4s ease; opacity: 1; z-index: 50; pointer-events: none;}
        .player-ui.idle { opacity: 0; }
        
        .player-top { padding: 20px; display: flex; justify-content: space-between; align-items: center; background: linear-gradient(to bottom, rgba(0,0,0,0.8), transparent); pointer-events: auto;}
        .btn-icon { background: rgba(255,255,255,0.1); backdrop-filter: blur(10px); border: 1px solid rgba(255,255,255,0.1); color: white; width: 45px; height: 45px; border-radius: 50%; display: flex; justify-content: center; align-items: center; cursor: pointer; transition: all 0.3s cubic-bezier(0.175, 0.885, 0.32, 1.275); outline: none; padding:0;}
        .btn-icon:hover { background: rgba(245,158,11,0.8); border-color: #f59e0b; transform: scale(1.1); }
        .player-title { font-weight: 900; font-size: 1.2rem; text-shadow: 0 2px 5px rgba(0,0,0,0.8); flex-grow: 1; text-align: center; padding: 0 15px;}
        
        .btn-download { background: #10b981; color: white; padding: 8px 16px; border-radius: 8px; font-weight: 900; font-size: 0.9rem; text-decoration: none; transition: all 0.3s; box-shadow: 0 4px 15px rgba(16,185,129,0.3);}
        .btn-download:hover { background: #059669; transform: translateY(-2px); box-shadow: 0 6px 20px rgba(16,185,129,0.5);}
        .btn-download.hidden { display: none !important; }

        .player-bottom { padding: 20px; background: linear-gradient(to top, rgba(0,0,0,0.9) 0%, rgba(0,0,0,0.5) 50%, transparent 100%); display: flex; flex-direction: column; gap: 12px; pointer-events: auto;}
        .progress-wrapper { width: 100%; height: 24px; display: flex; align-items: center; cursor: pointer; touch-action: none;}
        .progress-bar { width: 100%; height: 5px; background: rgba(255,255,255,0.2); border-radius: 3px; position: relative; transition: height 0.2s; box-shadow: inset 0 1px 3px rgba(0,0,0,0.5);}
        .progress-wrapper:hover .progress-bar { height: 7px; background: rgba(255,255,255,0.3);}
        .progress-filled { height: 100%; background: #f59e0b; border-radius: 3px; width: 0%; position: relative; pointer-events: none; box-shadow: 0 0 10px rgba(245,158,11,0.5);}
        .progress-filled::after { content: ''; position: absolute; right: -7px; top: 50%; transform: translateY(-50%); width: 14px; height: 14px; background: #fff; border-radius: 50%; box-shadow: 0 2px 8px rgba(0,0,0,0.8); opacity: 0; transition: opacity 0.2s, transform 0.1s;}
        .progress-wrapper:hover .progress-filled::after { opacity: 1; transform: translateY(-50%) scale(1.2);}

        .controls-row { display: flex; justify-content: space-between; align-items: center; }
        .controls-left { display: flex; align-items: center; gap: 20px; }
        .time-display { font-size: 0.9rem; font-weight: 700; color: #e4e4e7; font-family: monospace; letter-spacing: 0.5px;}

        .center-play { position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%); width: 80px; height: 80px; background: rgba(0,0,0,0.5); backdrop-filter: blur(8px); border: 2px solid rgba(255,255,255,0.3); border-radius: 50%; display: flex; justify-content: center; align-items: center; color: white; font-size: 2.5rem; cursor: pointer; opacity: 0; pointer-events: none; transition: all 0.3s cubic-bezier(0.175, 0.885, 0.32, 1.275);}
        .center-play.show { opacity: 1; pointer-events: auto; transform: translate(-50%, -50%) scale(1);}
        .center-play:hover { background: rgba(245,158,11,0.8); border-color: #f59e0b; transform: translate(-50%, -50%) scale(1.1); box-shadow: 0 0 30px rgba(245,158,11,0.4);}

        .loading-overlay { position: absolute; inset: 0; background: #000; z-index: 40; display: flex; flex-direction: column; justify-content: center; align-items: center; transition: opacity 0.4s; pointer-events: none;}
        .spinner { border: 4px solid rgba(245,158,11,0.1); border-top: 4px solid #f59e0b; border-radius: 50%; width: 50px; height: 50px; animation: spin 1s linear infinite; }
        @keyframes spin { 0% { transform: rotate(0deg); } 100% { transform: rotate(360deg); } }
    </style>
</head>
<body class="flex flex-col min-h-screen relative">
    <div id="dynamic-bg-container">
        <div id="bg-1" class="dynamic-bg active"></div>
        <div id="bg-2" class="dynamic-bg"></div>
    </div>

    <div id="portal-view" class="flex-grow flex flex-col relative z-10">
        <nav class="navbar">
            <a href="/library" class="logo">CINEMA</a>
            <div class="nav-links">
                <a href="/" id="nav-live" class="nav-link">مباشر</a>
                <a href="/library" id="nav-vod" class="nav-link active">المكتبة</a>
            </div>
        </nav>
        
        <div class="search-container">
            <span class="search-icon">🔍</span>
            <input type="text" id="search-input" class="search-input" placeholder="ابحث عن فيلم أو مسلسل..." onkeyup="handleSearch()">
        </div>

        <div style="margin-top: 140px;">
            <div class="section-title">
                <div class="title-text">الأفلام السينمائية</div>
                <span class="items-count" id="movies-count">0</span>
            </div>
            <div class="carousel-wrapper">
                <div id="movies-track" class="carousel-track">
                    <div class="w-full text-center py-10 text-gray-400 font-bold">جاري تحميل المكتبة...</div>
                </div>
            </div>
            <div class="load-more-container"><button id="btn-more-movies" class="btn-load-more hidden" onclick="loadMore('movies')">تحميل المزيد ◂</button></div>
        </div>

        <div class="pb-6 border-t border-white/5 pt-6">
            <div class="section-title">
                <div class="title-text">المسلسلات والبرامج</div>
                <span class="items-count" id="series-count">0</span>
            </div>
            <div class="carousel-wrapper">
                <div id="series-track" class="carousel-track">
                    <div class="w-full text-center py-10 text-gray-400 font-bold">جاري تحميل المكتبة...</div>
                </div>
            </div>
            <div class="load-more-container"><button id="btn-more-series" class="btn-load-more hidden" onclick="loadMore('series')">تحميل المزيد ◂</button></div>
        </div>
        
        <div class="mt-auto">
""" + DEVELOPER_CREDIT + """
        </div>
    </div>

    <div id="player-view">
        <video id="video-element" playsinline></video>
        <div id="loading-overlay" class="loading-overlay">
            <div class="spinner"></div>
        </div>
        <div id="player-ui" class="player-ui">
            <div class="player-top">
                <button onclick="closePlayer()" class="btn-icon" title="عودة">
                    <svg fill="none" stroke="currentColor" viewBox="0 0 24 24" width="24" height="24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.5" d="M10 19l-7-7m0 0l7-7m-7 7h18"></path></svg>
                </button>
                <h2 id="player-title" class="player-title truncate-2-lines" dir="auto"></h2>
                <a id="btn-download" href="#" download class="btn-download hidden" title="تحميل مباشر">📥 <span class="hidden md:inline">تحميل</span></a>
            </div>
            <button id="center-play" class="center-play">
                <svg viewBox="0 0 24 24" fill="currentColor" width="40" height="40" style="margin-left: 6px;"><path d="M8 5v14l11-7z"/></svg>
            </button>
            <div class="player-bottom">
                <div id="progress-wrapper" class="progress-wrapper">
                    <div class="progress-bar">
                        <div id="progress-filled" class="progress-filled"></div>
                    </div>
                </div>
                <div class="controls-row">
                    <div class="controls-left">
                        <button id="play-pause-btn" class="btn-icon" style="background:none; border:none; border-radius:0; padding:0;">
                            <svg viewBox="0 0 24 24" fill="currentColor" width="28" height="28"><path d="M6 19h4V5H6v14zm8-14v14h4V5h-4z"/></svg>
                        </button>
                        <span id="time-display" class="time-display">00:00 / 00:00</span>
                    </div>
                    <button id="fullscreen-btn" class="btn-icon" style="background:none; border:none; border-radius:0; padding:0;">
                        <svg viewBox="0 0 24 24" fill="currentColor" width="28" height="28"><path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z"/></svg>
                    </button>
                </div>
            </div>
        </div>
    </div>

    <script>
        let appSettings = { allow_downloads: true };
        let allMovies = [], allSeries = [];
        let filteredMovies = [], filteredSeries = [];
        let moviesRendered = 0, seriesRendered = 0;
        const RENDER_LIMIT = 24;
        
        let activeBgIndex = 0;
        const bgElements = [document.getElementById('bg-1'), document.getElementById('bg-2')];

        function setDynamicBackground(url) {
            const currentBg = bgElements[activeBgIndex];
            const nextBgIndex = (activeBgIndex + 1) % 2;
            const nextBg = bgElements[nextBgIndex];
            if (currentBg.style.backgroundImage.includes(url)) return;
            nextBg.style.backgroundImage = `url('${url}')`;
            nextBg.classList.add('active');
            currentBg.classList.remove('active');
            activeBgIndex = nextBgIndex;
        }
        
        const portalView = document.getElementById('portal-view');
        const playerView = document.getElementById('player-view');
        const video = document.getElementById('video-element');
        const playerUI = document.getElementById('player-ui');
        const loadingOverlay = document.getElementById('loading-overlay');
        const playerTitle = document.getElementById('player-title');
        
        const playPauseBtn = document.getElementById('play-pause-btn');
        const centerPlayBtn = document.getElementById('center-play');
        const progressWrapper = document.getElementById('progress-wrapper');
        const progressFilled = document.getElementById('progress-filled');
        const timeDisplay = document.getElementById('time-display');
        const fullscreenBtn = document.getElementById('fullscreen-btn');
        const downloadBtn = document.getElementById('btn-download');
        
        let idleTimeout;
        let isScrubbing = false;

        function initApp() {
            setTimeout(() => {
                fetch('/api/settings').then(r=>r.json()).then(d => { 
                    appSettings.allow_downloads = d.allow_downloads; 
                    if(!d.enable_live) document.getElementById('nav-live').style.display = 'none';
                    if(!d.enable_vod) document.getElementById('nav-vod').style.display = 'none';
                });
                fetch('/api/vod_list').then(r=>r.json()).then(data => {
                    allMovies = data.movies;
                    allSeries = data.series;
                    filteredMovies = [...allMovies];
                    filteredSeries = [...allSeries];
                    document.getElementById('movies-count').innerText = allMovies.length + ' ملف';
                    document.getElementById('series-count').innerText = allSeries.length + ' ملف';
                    resetAndRender('movies');
                    resetAndRender('series');
                    setupCinematicScroll('movies');
                    setupCinematicScroll('series');
                });
            }, Math.random() * 1000); 
        }

        function handleSearch() {
            const query = document.getElementById('search-input').value.toLowerCase();
            filteredMovies = allMovies.filter(item => item.name.toLowerCase().includes(query));
            filteredSeries = allSeries.filter(item => item.name.toLowerCase().includes(query));
            document.getElementById('movies-count').innerText = filteredMovies.length + ' نتيجة';
            document.getElementById('series-count').innerText = filteredSeries.length + ' نتيجة';
            resetAndRender('movies');
            resetAndRender('series');
        }

        function resetAndRender(type) {
            const container = document.getElementById(type + '-track');
            container.innerHTML = '';
            if (type === 'movies') moviesRendered = 0; else seriesRendered = 0;
            loadMore(type);
            container.scrollLeft = 0;
        }

        function loadMore(type) {
            const container = document.getElementById(type + '-track');
            const itemsList = type === 'movies' ? filteredMovies : filteredSeries;
            let currentRendered = type === 'movies' ? moviesRendered : seriesRendered;
            const btnMore = document.getElementById('btn-more-' + type);

            if(itemsList.length === 0) {
                container.innerHTML = `<div class="w-full text-center py-10 text-gray-500 font-bold">لا يوجد نتائج.</div>`;
                btnMore.classList.add('hidden');
                return;
            }

            const nextBatch = itemsList.slice(currentRendered, currentRendered + RENDER_LIMIT);
            
            nextBatch.forEach((item, index) => {
                const safeName = item.name.replace(/'/g, "\\'");
                const safeFile = encodeURIComponent(item.filename);
                const defaultOnlinePoster = 'https://images.unsplash.com/photo-1489599849927-2ee91cede3ba?auto=format&fit=crop&w=300&q=80';
                const bgUrl = item.thumbnail ? item.thumbnail : defaultOnlinePoster;
                
                const card = document.createElement('div');
                card.className = 'cinematic-card group';
                card.dataset.bg = bgUrl;
                card.style.backgroundImage = `url('${bgUrl}')`;
                
                if (currentRendered === 0 && index === 0) setDynamicBackground(bgUrl);
                
                card.innerHTML = `
                    <div class="card-details">
                        <div class="play-btn-circle"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg></div>
                        <div class="mt-4 w-full">
                            <h3 class="vod-title" title="${item.name}">${item.name}</h3>
                            <div class="flex justify-between items-center"><span class="vod-tag">VOD</span><span class="vod-size">${item.size_fmt}</span></div>
                        </div>
                    </div>
                `;
                
                card.addEventListener('click', () => {
                    if (!card.classList.contains('focused')) {
                        card.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' });
                    } else {
                        playVod(type, safeName, safeFile);
                    }
                });
                container.appendChild(card);
            });
            
            if (type === 'movies') moviesRendered += nextBatch.length; else seriesRendered += nextBatch.length;
            if ((type === 'movies' ? moviesRendered : seriesRendered) < itemsList.length) btnMore.classList.remove('hidden'); else btnMore.classList.add('hidden');
            setTimeout(() => triggerFocusUpdate(container), 100);
        }

        function setupCinematicScroll(type) {
            const container = document.getElementById(type + '-track');
            let isScrolling;
            container.addEventListener('scroll', () => {
                window.cancelAnimationFrame(isScrolling);
                isScrolling = window.requestAnimationFrame(() => triggerFocusUpdate(container));
            });
        }
        
        function triggerFocusUpdate(container) {
            const viewportCenter = window.innerWidth / 2;
            let closestCard = null;
            let minDistance = Infinity;

            Array.from(container.children).forEach(card => {
                if (!card.classList.contains('cinematic-card')) return;
                const rect = card.getBoundingClientRect();
                const cardCenter = rect.left + rect.width / 2;
                const distance = Math.abs(viewportCenter - cardCenter);
                if (distance < minDistance) { minDistance = distance; closestCard = card; }
            });

            if (closestCard) {
                const currentFocused = container.querySelector('.focused');
                if (currentFocused !== closestCard) {
                    if (currentFocused) currentFocused.classList.remove('focused');
                    closestCard.classList.add('focused');
                    setDynamicBackground(closestCard.dataset.bg);
                }
            }
        }

        function playVod(sourceId, title, filename) {
            playerTitle.innerText = title;
            portalView.style.display = 'none';
            playerView.style.display = 'block';
            loadingOverlay.style.opacity = '1';
            
            if(appSettings.allow_downloads) {
                downloadBtn.href = `/api/download/${sourceId}/${filename}`;
                downloadBtn.classList.remove('hidden');
            } else {
                downloadBtn.classList.add('hidden');
            }
            video.src = `/media/${sourceId}/${filename}`;
            video.play();
            setupPlayerIdle();
        }

        function closePlayer() {
            playerView.style.display = 'none';
            portalView.style.display = 'block';
            video.pause();
            video.src = '';
            if (document.fullscreenElement) document.exitFullscreen();
            clearTimeout(idleTimeout);
        }

        video.addEventListener('playing', () => { loadingOverlay.style.opacity = '0'; playPauseBtn.innerHTML = '<svg viewBox="0 0 24 24" fill="currentColor" width="28" height="28"><path d="M6 19h4V5H6v14zm8-14v14h4V5h-4z"/></svg>'; centerPlayBtn.classList.remove('show'); });
        video.addEventListener('pause', () => { playPauseBtn.innerHTML = '<svg viewBox="0 0 24 24" fill="currentColor" width="28" height="28"><path d="M8 5v14l11-7z"/></svg>'; centerPlayBtn.classList.add('show'); playerUI.classList.remove('idle'); });

        function togglePlay() { video.paused ? video.play() : video.pause(); }
        playPauseBtn.addEventListener('click', (e) => { e.stopPropagation(); togglePlay(); });
        centerPlayBtn.addEventListener('click', (e) => { e.stopPropagation(); togglePlay(); });
        video.addEventListener('click', togglePlay);

        video.addEventListener('timeupdate', () => {
            if (video.duration && !isScrubbing) {
                const percent = (video.currentTime / video.duration) * 100;
                progressFilled.style.width = `${percent}%`;
                timeDisplay.innerText = `${formatTime(video.currentTime)} / ${formatTime(video.duration)}`;
            }
        });

        function handleScrub(e) {
            if (!video.duration) return;
            const rect = progressWrapper.getBoundingClientRect();
            const clientX = e.type.includes('touch') ? e.touches[0].clientX : e.clientX;
            let pos = (clientX - rect.left) / rect.width;
            pos = Math.max(0, Math.min(1, pos));
            progressFilled.style.width = `${pos * 100}%`;
            timeDisplay.innerText = `${formatTime(pos * video.duration)} / ${formatTime(video.duration)}`;
            return pos;
        }

        progressWrapper.addEventListener('mousedown', (e) => { e.stopPropagation(); isScrubbing = true; handleScrub(e); });
        progressWrapper.addEventListener('touchstart', (e) => { e.stopPropagation(); isScrubbing = true; handleScrub(e); }, {passive: false});
        document.addEventListener('mousemove', (e) => { if (isScrubbing) handleScrub(e); });
        document.addEventListener('touchmove', (e) => { if (isScrubbing) handleScrub(e); }, {passive: false});
        document.addEventListener('mouseup', (e) => { if (isScrubbing) { isScrubbing = false; const pos = handleScrub(e); if(pos !== undefined) video.currentTime = pos * video.duration; } });
        document.addEventListener('touchend', (e) => { if (isScrubbing) { isScrubbing = false; const percent = parseFloat(progressFilled.style.width) / 100; if(!isNaN(percent)) video.currentTime = percent * video.duration; } });

        function formatTime(seconds) {
            let m = Math.floor(seconds / 60); let s = Math.floor(seconds % 60); let h = Math.floor(m / 60); m = m % 60;
            if (h > 0) return `${h}:${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`;
            return `${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`;
        }

        fullscreenBtn.addEventListener('click', (e) => { e.stopPropagation(); if (!document.fullscreenElement) playerView.requestFullscreen(); else document.exitFullscreen(); });

        function setupPlayerIdle() {
            const resetIdle = () => {
                playerUI.classList.remove('idle');
                if (video.paused || isScrubbing) return;
                clearTimeout(idleTimeout);
                idleTimeout = setTimeout(() => { if(!video.paused && !isScrubbing) playerUI.classList.add('idle'); }, 2500);
            };
            playerView.addEventListener('mousemove', resetIdle);
            playerView.addEventListener('touchstart', resetIdle);
            resetIdle();
        }

        initApp();
    </script>
</body>
</html>
"""

DASHBOARD_HTML = """
<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>إدارة النظام | Dashboard</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;700;900&display=swap" rel="stylesheet">
    <style>
        @keyframes gradientMove { 0% { background-position: 0% 50%; } 50% { background-position: 100% 50%; } 100% { background-position: 0% 50%; } }
        body { background-color: #0f1014; color: #e5e5e5; font-family: 'Cairo', sans-serif; min-height: 100vh; display: flex; flex-direction: column;}
        
        #toast-container { position: fixed; bottom: 30px; left: 30px; z-index: 9999; display: flex; flex-direction: column; gap: 10px; }
        .toast { background: rgba(15,16,20,0.95); backdrop-filter: blur(10px); border: 1px solid rgba(16,185,129,0.3); border-right: 4px solid #10b981; padding: 15px 25px; border-radius: 8px; box-shadow: 0 10px 30px rgba(0,0,0,0.8); display: flex; align-items: center; gap: 15px; font-weight: bold; transform: translateX(-120%); transition: transform 0.4s cubic-bezier(0.68, -0.55, 0.265, 1.55); color: white;}
        .toast.show { transform: translateX(0); }
        .toast.error { border-color: rgba(229,9,20,0.3); border-right-color: #e50914; }

        .header-bg { background: linear-gradient(-45deg, #111827, #020617, #1e1b4b, #0f1014); background-size: 400% 400%; animation: gradientMove 15s ease infinite;}

        .pro-card { background: #1a1b21; border-radius: 12px; display: flex; flex-direction: column; overflow: hidden; box-shadow: 0 4px 15px rgba(0,0,0,0.3); border: 1px solid rgba(255,255,255,0.05); transition: transform 0.3s; }
        .pro-card:hover { transform: translateY(-5px); box-shadow: 0 10px 30px rgba(0,0,0,0.6), 0 0 15px rgba(245, 158, 11, 0.1); border-color: rgba(245, 158, 11, 0.3);}
        .pro-card-header { background: rgba(0,0,0,0.3); padding: 15px 20px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid rgba(255,255,255,0.05); }
        .pro-input { background: rgba(0,0,0,0.5); border: 1px solid rgba(255,255,255,0.1); border-radius: 8px; padding: 10px 15px; color: white; outline: none; transition: all 0.3s; font-size: 0.9rem; width: 100%;}
        .pro-input:focus { border-color: #f59e0b; box-shadow: 0 0 0 2px rgba(245, 158, 11, 0.2); background: rgba(0,0,0,0.8);}
        
        .live-dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; transition: all 0.3s;}
        .live-dot.active { background: #10b981; box-shadow: 0 0 12px #10b981; animation: pulse 1.5s infinite; }
        .live-dot.offline { background: #52525b; }
        
        .btn-start { background: linear-gradient(135deg, #10b981, #059669); color: white; padding: 12px; border-radius: 8px; font-weight: 900; transition: all 0.2s; box-shadow: 0 4px 15px rgba(16,185,129,0.3); border: 1px solid transparent;}
        .btn-start:hover:not(:disabled) { transform: translateY(-2px); filter: brightness(1.1); box-shadow: 0 6px 20px rgba(16,185,129,0.5);}
        .btn-stop { background: linear-gradient(135deg, #ef4444, #dc2626); color: white; padding: 12px; border-radius: 8px; font-weight: 900; transition: all 0.2s; box-shadow: 0 4px 15px rgba(239,68,68,0.3); border: 1px solid transparent;}
        .btn-stop:hover:not(:disabled) { transform: translateY(-2px); filter: brightness(1.1); box-shadow: 0 6px 20px rgba(239,68,68,0.5);}
        
        .btn-start:disabled, .btn-stop:disabled { 
            background: #1f2937; color: #6b7280; cursor: not-allowed; pointer-events: none; 
            box-shadow: inset 0 3px 6px rgba(0,0,0,0.8); border: 1px solid #374151; transform: none; filter: none;
        }

        .stat-badge { background: rgba(0,0,0,0.5); border: 1px solid rgba(255,255,255,0.1); padding: 6px 12px; border-radius: 6px; font-family: monospace; font-size: 0.85rem; color: #f59e0b;}

        .tab-btn { padding: 15px 20px; font-weight: 900; font-size: 1.1rem; border-bottom: 3px solid transparent; transition: all 0.3s; color: #71717a; cursor: pointer; display: flex; align-items: center; gap: 8px;}
        .tab-btn.active { border-bottom-color: #f59e0b; color: white; background: linear-gradient(to top, rgba(245, 158, 11, 0.1), transparent); }
        .tab-btn:hover:not(.active) { color: white; background: rgba(255,255,255,0.02); }
        .tab-content { display: none; }
        .tab-content.active { display: block; animation: fadeUp 0.4s cubic-bezier(0.165, 0.84, 0.44, 1); }
        @keyframes fadeUp { from { opacity: 0; transform: translateY(20px); } to { opacity: 1; transform: translateY(0); } }

        .switch { position: relative; display: inline-block; width: 50px; height: 28px; }
        .switch input { opacity: 0; width: 0; height: 0; }
        .slider { position: absolute; cursor: pointer; top: 0; left: 0; right: 0; bottom: 0; background-color: #3f3f46; transition: .4s; border-radius: 34px; border: 2px solid #27272a; box-shadow: inset 0 2px 4px rgba(0,0,0,0.5);}
        .slider:before { position: absolute; content: ""; height: 20px; width: 20px; left: 2px; bottom: 2px; background-color: white; transition: .4s cubic-bezier(0.68, -0.55, 0.265, 1.55); border-radius: 50%; box-shadow: 0 2px 5px rgba(0,0,0,0.5);}
        input:checked + .slider { background-color: #10b981; border-color: #047857;}
        input:checked + .slider:before { transform: translateX(22px); }

        ::-webkit-scrollbar { width: 8px; height: 8px;}
        ::-webkit-scrollbar-track { background: #0f1014; }
        ::-webkit-scrollbar-thumb { background: #3f3f46; border-radius: 4px; }
        ::-webkit-scrollbar-thumb:hover { background: #f59e0b; }
    </style>
</head>
<body class="flex flex-col">
    <div id="toast-container"></div>

    <header class="header-bg border-b border-[#1f2937] px-6 py-4 flex flex-wrap justify-between items-center sticky top-0 z-50 shadow-2xl">
        <div class="flex items-center gap-3">
            <div class="bg-gradient-to-br from-amber-400 to-amber-600 text-black p-2 rounded-xl shadow-[0_0_20px_rgba(245,158,11,0.5)]">
                <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.5" d="M13 10V3L4 14h7v7l9-11h-7z"></path></svg>
            </div>
            <div>
                <h1 class="text-2xl font-black tracking-wide text-transparent bg-clip-text bg-gradient-to-r from-yellow-400 to-amber-600">إدارة النظام</h1>
                <p class="text-[10px] text-amber-500 font-bold tracking-widest uppercase">Live TV & VOD System</p>
            </div>
        </div>
        <div class="flex items-center gap-4 mt-3 md:mt-0">
            <div class="flex gap-4 items-center bg-black/50 backdrop-blur-md px-4 py-2 rounded-xl border border-white/10 shadow-inner">
                <div class="flex flex-col text-right">
                    <span class="text-[10px] text-gray-400 font-bold uppercase">المعالج</span>
                    <span id="sys_cpu" class="text-amber-400 font-mono font-black text-sm">0.0%</span>
                </div>
                <div class="w-px h-6 bg-white/20"></div>
                <div class="flex flex-col text-right">
                    <span class="text-[10px] text-gray-400 font-bold uppercase">الذاكرة</span>
                    <span id="sys_ram" class="text-emerald-400 font-mono font-black text-sm">0.0%</span>
                </div>
                <div class="w-px h-6 bg-white/20"></div>
                <div class="flex flex-col text-right">
                    <span class="text-[10px] text-gray-400 font-bold uppercase">إجمالي المكتبة</span>
                    <span class="text-blue-400 font-mono font-black text-sm"><span id="vod_count">0</span> ملف</span>
                </div>
            </div>
            <a href="/logout" class="bg-red-500/10 hover:bg-red-500/30 text-red-400 hover:text-red-300 font-black px-4 py-2 rounded-xl transition-colors text-sm border border-red-500/20">خروج</a>
        </div>
    </header>

    <main class="w-full flex-grow p-4 md:p-8 max-w-[1600px] mx-auto flex flex-col">
        
        <div class="flex border-b border-gray-800 mb-8 overflow-x-auto hide-scrollbar bg-[#1a1b21] rounded-xl px-2 shadow-lg">
            <button onclick="switchTab('live')" class="tab-btn active flex-1 flex items-center justify-center gap-3" id="tab-live"><span class="text-xl">🔴</span> البث المباشر (إدارة الخوادم)</button>
            <button onclick="switchTab('vod')" class="tab-btn flex-1 flex items-center justify-center gap-3" id="tab-vod"><span class="text-xl">🎬</span> مكتبة الأفلام والمسلسلات</button>
        </div>

        <div id="content-live" class="tab-content active">
            <!-- 🛡️ زر التفعيل/الإيقاف العام للبث -->
            <div class="bg-black/40 backdrop-blur-md rounded-2xl p-6 mb-8 flex flex-col md:flex-row justify-between items-center gap-4 border border-white/5 shadow-xl relative z-10">
                <div class="text-right">
                    <h3 class="text-xl md:text-2xl font-black text-white flex items-center gap-3"><span class="text-3xl bg-red-500/20 p-2 rounded-lg text-red-500">📡</span> حالة البث المباشر للضيوف</h3>
                    <p class="text-gray-400 text-sm md:text-base mt-2">عند تعطيل هذا الخيار، سيتم إخفاء قسم البث وإيقاف جميع القنوات فوراً.</p>
                </div>
                <div class="flex items-center gap-4 bg-[#0f1014] p-4 rounded-xl border border-gray-800 shadow-inner w-full md:w-auto justify-center">
                    <span id="live-status-text" class="font-black text-sm text-gray-400">جاري التحقق</span>
                    <label class="switch">
                      <input type="checkbox" id="live-toggle" onchange="toggleLive()">
                      <span class="slider"></span>
                    </label>
                </div>
            </div>
            <div id="grid-container" class="grid grid-cols-1 xl:grid-cols-2 gap-8"></div>
        </div>

        <div id="content-vod" class="tab-content">
            <!-- 🛡️ أزرار التفعيل/الإيقاف العامة للمكتبة والتحميل -->
            <div class="grid grid-cols-1 md:grid-cols-2 gap-6 mb-10 relative z-10">
                <div class="bg-black/40 backdrop-blur-md rounded-2xl p-6 flex flex-col justify-between items-center gap-4 border border-white/5 shadow-xl">
                    <div class="text-center">
                        <h3 class="text-xl md:text-2xl font-black text-white flex items-center justify-center gap-2"><span class="text-3xl bg-amber-500/20 p-2 rounded-lg text-amber-500">🎬</span> عرض المكتبة للضيوف</h3>
                        <p class="text-gray-400 text-sm mt-2">إظهار أو إخفاء المكتبة بالكامل من قائمة الضيوف.</p>
                    </div>
                    <label class="switch mt-2">
                        <input type="checkbox" id="vod-toggle" onchange="toggleVod()">
                        <span class="slider"></span>
                    </label>
                </div>
                <div class="bg-black/40 backdrop-blur-md rounded-2xl p-6 flex flex-col justify-between items-center gap-4 border border-white/5 shadow-xl">
                    <div class="text-center">
                        <h3 class="text-xl md:text-2xl font-black text-white flex items-center justify-center gap-2"><span class="text-3xl bg-emerald-500/20 p-2 rounded-lg text-emerald-500">📥</span> تصريح التحميل</h3>
                        <p class="text-gray-400 text-sm mt-2">السماح بتحميل الفيديوهات بشكل مباشر.</p>
                    </div>
                    <label class="switch mt-2">
                        <input type="checkbox" id="dl-toggle" onchange="toggleDownloads()">
                        <span class="slider"></span>
                    </label>
                </div>
            </div>

            <div class="pro-card p-6 md:p-12 text-center relative overflow-hidden">
                <div class="absolute top-[-50%] left-[-10%] w-[120%] h-[200%] bg-gradient-to-br from-amber-900/10 to-transparent pointer-events-none transform -rotate-12"></div>
                
                <div class="mb-10 relative z-10">
                    <h2 class="text-3xl md:text-4xl font-black mb-4 text-transparent bg-clip-text bg-gradient-to-r from-white to-gray-400">إدارة المجلدات المحلية (VOD)</h2>
                    <p class="text-gray-400 text-base md:text-lg max-w-2xl mx-auto leading-relaxed">
                        افتح المجلدات أدناه وانسخ آلاف الملفات (MP4, MKV) داخلها، النظام يقرؤها فوراً.
                    </p>
                </div>
                
                <div class="grid grid-cols-1 md:grid-cols-2 gap-8 max-w-4xl mx-auto relative z-10">
                    <div class="bg-[#0f1014] border border-gray-800 rounded-3xl p-8 hover:border-amber-500 transition-all duration-300 group shadow-2xl hover:shadow-[0_15px_40px_rgba(245,158,11,0.2)] text-center cursor-pointer transform hover:-translate-y-2" onclick="openMediaFolder('movies')">
                        <div class="text-6xl md:text-7xl mb-6 group-hover:scale-110 transition-transform duration-500 drop-shadow-[0_0_15px_rgba(245,158,11,0.4)]">🎬</div>
                        <h3 class="text-2xl md:text-3xl font-black text-white mb-2">الأفلام</h3>
                        <button class="w-full bg-gradient-to-r from-amber-600 to-amber-500 text-black font-black py-4 rounded-xl shadow-[0_5px_20px_rgba(245,158,11,0.3)] transition-all mt-4">📂 فتح المجلد</button>
                    </div>

                    <div class="bg-[#0f1014] border border-gray-800 rounded-3xl p-8 hover:border-emerald-500 transition-all duration-300 group shadow-2xl hover:shadow-[0_15px_40px_rgba(16,185,129,0.2)] text-center cursor-pointer transform hover:-translate-y-2" onclick="openMediaFolder('series')">
                        <div class="text-6xl md:text-7xl mb-6 group-hover:scale-110 transition-transform duration-500 drop-shadow-[0_0_15px_rgba(16,185,129,0.4)]">📺</div>
                        <h3 class="text-2xl md:text-3xl font-black text-white mb-2">المسلسلات</h3>
                        <button class="w-full bg-gradient-to-r from-emerald-600 to-emerald-500 text-white font-black py-4 rounded-xl shadow-[0_5px_20px_rgba(16,185,129,0.3)] transition-all mt-4">📂 فتح المجلد</button>
                    </div>
                </div>
            </div>
        </div>
        
        <div class="mt-auto">
""" + DEVELOPER_CREDIT + """
        </div>
    </main>

    <script>
        const channels = [
            {id: 'sports', name: 'قناة الرياضة', defaultInput: 'screen', icon: '⚽'},
            {id: 'islamic', name: 'القناة الإسلامية', defaultInput: 'playlist', icon: '🕋'},
            {id: 'movies', name: 'قناة الأفلام (بث)', defaultInput: 'folder', icon: '🎬'},
            {id: 'series', name: 'قناة المسلسلات (بث)', defaultInput: 'folder', icon: '📺'}
        ];
        
        let savedConfig = {};

        fetch('/api/channels_config').then(r => r.json()).then(config => {
            savedConfig = config;
            document.getElementById('grid-container').innerHTML = channels.map(createGridCard).join('');
            
            fetch('/api/settings').then(r=>r.json()).then(data => {
                document.getElementById('dl-toggle').checked = data.allow_downloads;
                
                const liveToggle = document.getElementById('live-toggle');
                const liveText = document.getElementById('live-status-text');
                liveToggle.checked = data.enable_live;
                liveText.innerText = data.enable_live ? 'مفعل للضيوف' : 'معطل عن الضيوف';
                liveText.style.color = data.enable_live ? '#ef4444' : '#a1a1aa';
                
                document.getElementById('vod-toggle').checked = data.enable_vod;
            });
            
            setInterval(fetchStats, 2000);
            fetchStats();
        });

        function toggleDownloads() {
            fetch('/api/settings/toggle_download', { method: 'POST' }).then(r => r.json()).then(data => {
                showToast(data.allow_downloads ? 'تم تفعيل التحميل للضيوف' : 'تم تعطيل التحميل', 'success');
            });
        }
        
        function toggleLive() {
            fetch('/api/settings/toggle_live', { method: 'POST' }).then(r => r.json()).then(data => {
                const text = document.getElementById('live-status-text');
                text.innerText = data.enable_live ? 'مفعل للضيوف' : 'معطل عن الضيوف';
                text.style.color = data.enable_live ? '#ef4444' : '#a1a1aa';
                showToast(data.enable_live ? 'تم إظهار البث المباشر' : 'تم إخفاء وإيقاف البث', 'success');
                if(!data.enable_live) fetchStats(); 
            });
        }
        
        function toggleVod() {
            fetch('/api/settings/toggle_vod', { method: 'POST' }).then(r => r.json()).then(data => {
                showToast(data.enable_vod ? 'تم تفعيل وإظهار المكتبة' : 'تم إخفاء المكتبة عن الضيوف', 'success');
            });
        }

        function switchTab(tabId) {
            document.querySelectorAll('.tab-btn').forEach(btn => btn.classList.remove('active'));
            document.querySelectorAll('.tab-content').forEach(content => content.classList.remove('active'));
            document.getElementById('tab-' + tabId).classList.add('active');
            document.getElementById('content-' + tabId).classList.add('active');
        }

        function showToast(message, type = 'success') {
            const container = document.getElementById('toast-container');
            const toast = document.createElement('div');
            toast.className = 'toast ' + type;
            toast.innerHTML = '<span>' + message + '</span>';
            container.appendChild(toast);
            setTimeout(() => toast.classList.add('show'), 10);
            setTimeout(() => { toast.classList.remove('show'); setTimeout(() => toast.remove(), 400); }, 4000);
        }

        function openMediaFolder(type) {
            fetch('/api/open_media_folder?type=' + type, { method: 'POST' })
            .then(r => r.json())
            .then(data => {
                if(data.status === 'success') showToast('تم فتح المجلد في الويندوز.', 'success');
                else showToast('خطأ: ' + data.message, 'error');
            });
        }

        function createGridCard(ch) {
            const cfg = savedConfig[ch.id] || {};
            const curType = cfg.input_type || ch.defaultInput;
            const curDevice = cfg.device || '';
            const curAudio = cfg.audio || 'CABLE Output (VB-Audio Virtual Cable)';
            const curEnc = cfg.encoder || 'libx264';
            const curQual = cfg.quality || '720p';
            const autoStart = cfg.auto_start || false;
            const isNoAudio = curType === 'playlist' || curType === 'folder';

            return `
            <div class="pro-card">
                <div class="pro-card-header">
                    <div class="flex items-center gap-3">
                        <span class="text-3xl filter drop-shadow-[0_0_8px_rgba(255,255,255,0.3)]">${ch.icon}</span>
                        <h2 class="text-xl font-black text-white">${ch.name}</h2>
                    </div>
                    <div class="flex items-center gap-3">
                        <span class="bg-black/50 border border-white/10 px-3 py-1.5 rounded-lg text-sm text-amber-500 font-mono shadow-inner" id="uptime-${ch.id}">00:00:00</span>
                        <div id="badge-${ch.id}" class="bg-black/50 border border-white/10 px-3 py-1.5 rounded-lg flex items-center gap-2 text-sm font-bold text-gray-400 shadow-inner">
                            <div class="live-dot offline"></div> متوقف
                        </div>
                    </div>
                </div>

                <div class="p-6 flex-grow grid grid-cols-1 md:grid-cols-2 gap-5">
                    <div class="flex flex-col gap-2">
                        <label class="text-xs text-gray-400 font-bold uppercase tracking-wider">مصدر البث</label>
                        <select id="type-${ch.id}" onchange="handleTypeChange('${ch.id}')" class="pro-input focus:ring-2 focus:ring-amber-500/50">
                            <option value="folder" ${curType==='folder'?'selected':''}>مجلد كامل (بث جميع الفيديوهات)</option>
                            <option value="playlist" ${curType==='playlist'?'selected':''}>عدة ملفات (سلسلة)</option>
                            <option value="file" ${curType==='file'?'selected':''}>ملف واحد (مكرر)</option>
                            <option value="screen" ${curType==='screen'?'selected':''}>تصوير الشاشة</option>
                            <option value="capture_card" ${curType==='capture_card'?'selected':''}>كارت التقاط</option>
                        </select>
                    </div>

                    <div class="flex flex-col gap-2">
                        <label class="text-xs text-gray-400 font-bold uppercase tracking-wider" id="lbl-device-${ch.id}">الجهاز / المسار</label>
                        <div class="flex gap-2">
                            <input type="text" id="device-${ch.id}" class="pro-input text-left font-mono text-[11px] focus:ring-2 focus:ring-amber-500/50" value="${curDevice}" dir="ltr">
                            <button id="btn-browse-${ch.id}" onclick="browseFile('${ch.id}', false)" class="bg-gray-800 hover:bg-gray-700 text-amber-500 px-4 rounded-lg border border-gray-700 transition-colors font-bold shadow-md" style="display:${curType==='screen'?'none':'block'}" title="تحديد جديد">📁</button>
                            <button id="btn-append-${ch.id}" onclick="browseFile('${ch.id}', true)" class="bg-gray-800 hover:bg-gray-700 text-emerald-500 px-4 rounded-lg border border-gray-700 transition-colors font-bold shadow-md" style="display:${curType==='playlist'?'block':'none'}" title="إضافة ملف للقائمة">➕</button>
                        </div>
                    </div>

                    <div class="flex flex-col gap-2">
                        <label class="text-xs text-gray-400 font-bold uppercase tracking-wider">المعالج</label>
                        <select id="enc-${ch.id}" class="pro-input focus:ring-2 focus:ring-amber-500/50">
                            <option value="libx264" ${curEnc==='libx264'?'selected':''}>المعالج الأساسي CPU</option>
                            <option value="h264_nvenc" ${curEnc==='h264_nvenc'?'selected':''}>NVIDIA NVENC</option>
                            <option value="h264_qsv" ${curEnc==='h264_qsv'?'selected':''}>Intel QSV</option>
                        </select>
                    </div>

                    <div class="flex flex-col gap-2">
                        <label class="text-xs text-gray-400 font-bold uppercase tracking-wider">الدقة</label>
                        <select id="qual-${ch.id}" class="pro-input focus:ring-2 focus:ring-amber-500/50 text-amber-400 font-bold">
                            <option value="1080p" ${curQual==='1080p'?'selected':''}>1080p Full HD</option>
                            <option value="720p" ${curQual==='720p'?'selected':''}>720p HD</option>
                            <option value="480p" ${curQual==='480p'?'selected':''}>480p SD</option>
                        </select>
                    </div>

                    <div id="audio-div-${ch.id}" class="flex flex-col gap-2 md:col-span-2" style="display:${isNoAudio?'none':'block'}">
                        <label class="text-xs text-gray-400 font-bold uppercase tracking-wider">الصوت</label>
                        <input type="text" id="audio-${ch.id}" value="${curAudio}" class="pro-input text-left font-mono text-[11px] focus:ring-2 focus:ring-amber-500/50" dir="ltr">
                    </div>
                </div>

                <div class="bg-black/30 p-5 border-t border-white/5 flex flex-col gap-4">
                    <label class="flex items-center gap-3 cursor-pointer">
                        <input type="checkbox" id="auto-${ch.id}" ${autoStart ? 'checked' : ''} onchange="updateAutoStart('${ch.id}')" class="w-4 h-4 accent-amber-500">
                        <span class="text-xs text-gray-400 font-bold">تشغيل تلقائي مع السيرفر</span>
                    </label>
                    <div class="flex gap-4 w-full">
                        <button onclick="startChannel('${ch.id}')" id="btn-start-${ch.id}" class="w-full btn-start text-lg">حفظ وبدء البث 🚀</button>
                        <button onclick="stopChannel('${ch.id}')" id="btn-stop-${ch.id}" class="w-full btn-stop text-lg" disabled>متوقف ⏹</button>
                    </div>
                </div>
            </div>`;
        }

        function updateAutoStart(chId) {
            const isChecked = document.getElementById(`auto-${chId}`).checked;
            fetch(`/api/config/autostart/${chId}`, {
                method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: `auto_start=${isChecked}`
            }).then(() => showToast('تم الحفظ', 'success'));
        }

        function formatTime(seconds) {
            const h = Math.floor(seconds / 3600).toString().padStart(2, '0');
            const m = Math.floor((seconds % 3600) / 60).toString().padStart(2, '0');
            const s = (seconds % 60).toString().padStart(2, '0');
            return h + ':' + m + ':' + s;
        }

        function handleTypeChange(chId) {
            const type = document.getElementById('type-' + chId).value;
            const btn = document.getElementById('btn-browse-' + chId);
            const btnAppend = document.getElementById('btn-append-' + chId);
            const input = document.getElementById('device-' + chId);
            const audioDiv = document.getElementById('audio-div-' + chId);
            
            if (type === 'playlist' || type === 'file' || type === 'folder') {
                btn.style.display = 'block';
                input.value = '';
                audioDiv.style.display = 'none';
            } else {
                btn.style.display = 'none';
                input.value = type.includes('screen') ? 'desktop' : 'USB Video';
                audioDiv.style.display = 'block';
            }
            if (type === 'playlist') btnAppend.style.display = 'block'; else btnAppend.style.display = 'none';
        }

        function browseFile(chId, append = false) {
            const type = document.getElementById('type-' + chId).value;
            let mode = 'file';
            if (type === 'playlist') mode = 'files';
            else if (type === 'folder') mode = 'folder';
            
            const btn = append ? document.getElementById('btn-append-' + chId) : document.getElementById('btn-browse-' + chId);
            const originalText = btn.innerText;
            btn.innerText = '⏳';
            btn.disabled = true;
            
            fetch(`/api/browse_file?mode=${mode}`)
                .then(r => r.json())
                .then(data => {
                    btn.innerText = originalText;
                    btn.disabled = false;
                    if(data.status === 'success' && data.file_path) {
                        const input = document.getElementById('device-' + chId);
                        if (append && input.value) { input.value = input.value + '|' + data.file_path; } 
                        else { input.value = data.file_path; }
                    }
                }).catch(() => { btn.innerText = originalText; btn.disabled = false; });
        }

        function startChannel(chId) {
            const type = document.getElementById('type-' + chId).value;
            const device = encodeURIComponent(document.getElementById('device-' + chId).value);
            const audio = encodeURIComponent(document.getElementById('audio-' + chId).value);
            const enc = document.getElementById('enc-' + chId).value;
            const qual = document.getElementById('qual-' + chId).value;
            
            if(!document.getElementById('device-' + chId).value) { showToast('الرجاء تحديد المصدر', 'error'); return; }

            const btnStart = document.getElementById('btn-start-' + chId);
            const btnStop = document.getElementById('btn-stop-' + chId);
            btnStart.disabled = true; btnStop.disabled = true; btnStart.innerText = 'جاري...';
            
            fetch(`/api/stream/${chId}/start?input_type=${type}&device=${device}&audio=${audio}&encoder=${enc}&quality=${qual}`, { method: 'POST' })
            .then(r => r.json())
            .then(data => {
                if(data.status === 'success') showToast('تم الحفظ وبدء البث', 'success');
                else showToast(data.message, 'error');
                setTimeout(fetchStats, 1000);
            });
        }

        function stopChannel(chId) {
            const btnStart = document.getElementById('btn-start-' + chId);
            const btnStop = document.getElementById('btn-stop-' + chId);
            btnStart.disabled = true; btnStop.disabled = true; btnStop.innerText = 'جاري...';
            
            fetch('/api/stream/' + chId + '/stop', { method: 'POST' })
            .then(r => r.json())
            .then(data => { setTimeout(fetchStats, 1000); });
        }

        function fetchStats() {
            setTimeout(() => {
                fetch('/api/stats')
                    .then(r => r.json())
                    .then(data => {
                        document.getElementById('sys_cpu').innerText = data.server.cpu_percent + '%';
                        document.getElementById('sys_ram').innerText = data.server.ram_percent + '%';
                        document.getElementById('vod_count').innerText = data.server.movies_count + data.server.series_count;
                        
                        data.streams.forEach(st => {
                            const chId = st.channel_id;
                            const elUptime = document.getElementById('uptime-' + chId);
                            if(elUptime) {
                                elUptime.innerText = formatTime(st.uptime_seconds);
                                const badge = document.getElementById('badge-' + chId);
                                const btnStart = document.getElementById('btn-start-' + chId);
                                const btnStop = document.getElementById('btn-stop-' + chId);

                                if (st.is_running) {
                                    badge.innerHTML = '<div class="live-dot active"></div> <span class="text-white">يعمل الآن</span>';
                                    btnStart.disabled = true; btnStart.innerText = 'يعمل حالياً ✅';
                                    btnStop.disabled = false; btnStop.innerText = 'إيقاف البث ⏹';
                                } else {
                                    badge.innerHTML = '<div class="live-dot offline"></div> <span>متوقف</span>';
                                    btnStart.disabled = false; btnStart.innerText = 'حفظ وبدء 🚀';
                                    btnStop.disabled = true; btnStop.innerText = 'متوقف حالياً ❌';
                                }
                                if(st.last_error) {
                                    if(!badge.dataset.errorShown || badge.dataset.errorShown !== st.last_error) {
                                        showToast('خطأ: ' + st.last_error, 'error');
                                        badge.dataset.errorShown = st.last_error;
                                    }
                                } else { badge.dataset.errorShown = ''; }
                            }
                        });
                    }).catch(() => {});
            }, Math.random() * 500);
        }
    </script>
</body>
</html>
"""

# ============================================================================
# [6. API ROUTES]
# ============================================================================
def check_admin_auth(request: Request):
    if request.cookies.get("admin_auth") != "0000":
        raise HTTPException(status_code=401, detail="Unauthorized")

@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)

@app.get("/")
async def viewer_player_live():
    if not AppState.enable_live:
        if AppState.enable_vod:
            return RedirectResponse(url="/library")
        return HTMLResponse(content=OFFLINE_HTML)
    return HTMLResponse(content=LIVE_PLAYER_HTML)

@app.get("/library")
async def viewer_player_library():
    if not AppState.enable_vod:
        if AppState.enable_live:
            return RedirectResponse(url="/")
        return HTMLResponse(content=OFFLINE_HTML)
    return HTMLResponse(content=LIBRARY_PLAYER_HTML)

@app.get("/login")
async def login_page():
    return HTMLResponse(content=LOGIN_HTML)

@app.post("/login")
async def process_login(password: str = Form(...)):
    if password == "0000":
        response = RedirectResponse(url="/admin", status_code=302)
        response.set_cookie(key="admin_auth", value="0000", max_age=86400, httponly=True, samesite="lax")
        return response
    return HTMLResponse(content="<script>alert('مفتاح التشفير خاطئ!'); window.location.href='/login';</script>")

@app.get("/logout")
async def logout():
    response = RedirectResponse(url="/", status_code=302)
    response.delete_cookie("admin_auth")
    return response

@app.get("/admin")
async def admin_dashboard(request: Request):
    if request.cookies.get("admin_auth") != "0000":
        return RedirectResponse(url="/login")
    return HTMLResponse(content=DASHBOARD_HTML)

@app.get("/api/channels_config")
async def get_channels_config(request: Request):
    check_admin_auth(request)
    return channels_config

@app.post("/api/config/autostart/{channel_id}")
async def update_autostart(channel_id: str, request: Request, auto_start: str = Form(...)):
    check_admin_auth(request)
    if channel_id in channels_config:
        channels_config[channel_id]["auto_start"] = (auto_start.lower() == "true")
        save_channels_config(channels_config)
    return {"status": "success"}

@app.get("/api/settings")
async def get_settings():
    return {
        "allow_downloads": AppState.allow_downloads,
        "enable_live": AppState.enable_live,
        "enable_vod": AppState.enable_vod
    }

@app.post("/api/settings/toggle_download")
async def toggle_download(request: Request):
    check_admin_auth(request)
    AppState.allow_downloads = not AppState.allow_downloads
    return {"allow_downloads": AppState.allow_downloads}

@app.post("/api/settings/toggle_live")
async def toggle_live_api(request: Request):
    check_admin_auth(request)
    AppState.enable_live = not AppState.enable_live
    if not AppState.enable_live:
        for engine in stream_engines.values():
            await engine.stop()
    return {"enable_live": AppState.enable_live}

@app.post("/api/settings/toggle_vod")
async def toggle_vod_api(request: Request):
    check_admin_auth(request)
    AppState.enable_vod = not AppState.enable_vod
    return {"enable_vod": AppState.enable_vod}

@app.get("/api/stats")
async def get_stats():
    if not AppCache.stats_data:
        return {
            "server": {"cpu_percent": 0, "ram_percent": 0, "movies_count": 0, "series_count": 0},
            "streams": []
        }
    return AppCache.stats_data

@app.post("/api/stream/{channel_id}/start")
async def start_stream(channel_id: str, request: Request, input_type: str, device: str, audio: str = "none", encoder: str = "libx264", quality: str = "720p"):
    check_admin_auth(request)
    if channel_id not in stream_engines:
        return {"status": "error", "message": "القناة غير موجودة"}
    return await stream_engines[channel_id].start(input_type, device, audio, encoder, quality)

@app.post("/api/stream/{channel_id}/stop")
async def stop_stream(channel_id: str, request: Request):
    check_admin_auth(request)
    if channel_id not in stream_engines:
        return {"status": "error", "message": "القناة غير موجودة"}
    return await stream_engines[channel_id].stop()

@app.get("/api/browse_file")
async def browse_file_api(mode: str = "file"):
    try:
        if mode == "folder":
            ps_script = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
                "$f.Description = 'تحديد مجلد الفيديو المباشر'; "
                "$form = New-Object System.Windows.Forms.Form; "
                "$form.TopMost = $true; "
                "$form.WindowState = 'Minimized'; "
                "$form.ShowInTaskbar = $false; "
                "if ($f.ShowDialog($form) -eq 'OK') { Write-Output $f.SelectedPath }"
            )
        else:
            multi_flag = "$true" if mode == "files" else "$false"
            ps_script = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$f = New-Object System.Windows.Forms.OpenFileDialog; "
                "$f.Filter = 'Video Files (*.mp4;*.mkv;*.avi;*.mov;*.ts)|*.mp4;*.mkv;*.avi;*.mov;*.ts|All Files (*.*)|*.*'; "
                "$f.Title = 'تحديد مسارات الفيديو'; "
                "$f.Multiselect = " + multi_flag + "; "
                "$form = New-Object System.Windows.Forms.Form; "
                "$form.TopMost = $true; "
                "$form.WindowState = 'Minimized'; "
                "$form.ShowInTaskbar = $false; "
                "if ($f.ShowDialog($form) -eq 'OK') { Write-Output ($f.FileNames -join '|') }"
            )

        process = await asyncio.create_subprocess_exec(
            "powershell", "-sta", "-NoProfile", "-Command", ps_script,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW
        )
        stdout, _ = await process.communicate()
        file_path = stdout.decode('utf-8').strip()
        if file_path:
            return {"status": "success", "file_path": file_path.replace("/", "\\")}
    except Exception as e:
        logger.error("File dialog error: " + str(e))
    return {"status": "cancelled"}

@app.get("/api/vod_list")
async def get_vod_list():
    return AppCache.vod_data

@app.post("/api/open_media_folder")
async def open_media_folder(type: str, request: Request):
    check_admin_auth(request)
    target = Config.MOVIES_DIR if type == "movies" else Config.SERIES_DIR
    try:
        target = os.path.normpath(target)
        if os.name == 'nt':
            subprocess.Popen(['explorer', target]) 
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', target])
        else:
            subprocess.Popen(['xdg-open', target])
        return {"status": "success"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.get("/api/download/{media_type}/{filename}")
async def download_media(media_type: str, filename: str):
    if not AppState.allow_downloads:
        raise HTTPException(status_code=403, detail="ميزة التحميل معطلة حالياً.")
    
    safe_filename = os.path.basename(filename)
    if media_type == "movies":
        base_dir = Config.MOVIES_DIR
    elif media_type == "series":
        base_dir = Config.SERIES_DIR
    else:
        raise HTTPException(status_code=404, detail="نوع الميديا غير صالح")

    try:
        file_path = secure_path_join(base_dir, safe_filename)
    except ValueError:
        raise HTTPException(status_code=403, detail="وصول غير مصرح به")

    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="الملف غير موجود")

    return FileResponse(path=file_path, filename=safe_filename, media_type='application/octet-stream')

# ============================================================================
# [7. ACTIVATION UI (نوافذ التفعيل السحابية الآمنة)]
# ============================================================================
class ActivationUI:
    def __init__(self, parent):
        self.top = parent
        self.top.title("تفعيل النظام - نسخة PRO MAX")
        self.top.geometry("600x480")
        self.top.configure(bg="#0f172a")
        self.top.resizable(False, False)
        
        self.top.update_idletasks()
        width = self.top.winfo_width()
        height = self.top.winfo_height()
        x = (self.top.winfo_screenwidth() // 2) - (width // 2)
        y = (self.top.winfo_screenheight() // 2) - (height // 2)
        self.top.geometry('{}x{}+{}+{}'.format(width, height, x, y))

        tk.Label(self.top, text="🔒 تفعيل النظام (السحابي)", font=("Cairo", 18, "bold"), bg="#0f172a", fg="#f59e0b").pack(pady=(15, 5))
        
        self.status_lbl = tk.Label(self.top, text="جاري التحقق عبر الإنترنت...", font=("Cairo", 12), bg="#0f172a", fg="#3b82f6")
        self.status_lbl.pack(pady=5)
        
        tk.Label(self.top, text="رقم جهازك (أرسله للمهندس جهاد للحصول على الترخيص):", font=("Cairo", 10), bg="#0f172a", fg="#94a3b8").pack()
        
        hwid_frame = tk.Frame(self.top, bg="#0f172a")
        hwid_frame.pack(fill="x", padx=40, pady=5)
        
        hwid_entry = tk.Entry(hwid_frame, font=("Consolas", 10, "bold"), bg="#1e293b", fg="white", justify="center", relief="flat")
        hwid_entry.insert(0, LicenseManager.get_hwid())
        hwid_entry.config(state="readonly")
        hwid_entry.pack(side="right", fill="x", expand=True, ipady=5)
        
        def copy_hwid():
            self.top.clipboard_clear()
            self.top.clipboard_append(LicenseManager.get_hwid())
            messagebox.showinfo("نجاح", "تم نسخ رقم الجهاز! 📋")
        
        tk.Button(hwid_frame, text="📋 نسخ", font=("Cairo", 10, "bold"), bg="#3b82f6", fg="white", relief="flat", command=copy_hwid, cursor="hand2").pack(side="left", padx=(10, 0), ipadx=10, ipady=2)

        tk.Label(self.top, text="في حال فشل التحقق التلقائي، ألصق الكود هنا:", font=("Cairo", 10), bg="#0f172a", fg="#94a3b8").pack(pady=(15,0))
        
        key_frame = tk.Frame(self.top, bg="#0f172a")
        key_frame.pack(fill="x", padx=40, pady=5)
        
        self.key_text = tk.Text(key_frame, height=4, font=("Consolas", 9), bg="#1e293b", fg="#10b981", relief="flat", wrap="word")
        self.key_text.pack(side="right", fill="x", expand=True)
        self.key_text.config(state=tk.DISABLED) 
        
        def paste_key():
            try:
                clip_text = self.top.clipboard_get()
                self.key_text.config(state=tk.NORMAL)
                self.key_text.delete("1.0", tk.END)
                self.key_text.insert("1.0", clip_text)
            except Exception:
                messagebox.showwarning("تنبيه", "الحافظة فارغة أو لا تحتوي على نص.")

        self.btn_paste = tk.Button(key_frame, text="📋 لصق", font=("Cairo", 10, "bold"), bg="#8b5cf6", fg="white", relief="flat", command=paste_key, cursor="hand2", state=tk.DISABLED)
        self.btn_paste.pack(side="left", padx=(10, 0), ipadx=10, ipady=15)
        
        self.btn_act = tk.Button(self.top, text="تحقق وتفعيل النظام ✔", font=("Cairo", 12, "bold"), bg="#10b981", fg="white", relief="flat", command=self.activate_manual, cursor="hand2", state=tk.DISABLED)
        self.btn_act.pack(fill="x", padx=40, pady=25, ipady=5)

        self.top.protocol("WM_DELETE_WINDOW", self.on_close)
        
        self.fetch_done = False
        self.fetch_result = None
        threading.Thread(target=self.auto_fetch_license_thread, daemon=True).start()
        self.top.after(100, self.check_fetch_result)

    def auto_fetch_license_thread(self):
        cloud_key = LicenseManager.fetch_cloud_license()
        if cloud_key:
            is_valid, info = LicenseManager.parse_key(cloud_key)
            if is_valid:
                LicenseManager.save_key(cloud_key)
                self.fetch_result = ("success", info)
                self.fetch_done = True
                return
                
        self.fetch_result = ("fail", None)
        self.fetch_done = True

    def check_fetch_result(self):
        if self.fetch_done:
            if self.fetch_result and self.fetch_result[0] == "success":
                self.show_success_and_close(self.fetch_result[1])
            else:
                self.enable_manual_input()
        else:
            self.top.after(100, self.check_fetch_result)

    def enable_manual_input(self):
        self.status_lbl.config(text="فشل التحقق التلقائي، يرجى إدخال الكود يدوياً ⚠️", fg="#ef4444")
        self.key_text.config(state=tk.NORMAL)
        self.btn_paste.config(state=tk.NORMAL)
        self.btn_act.config(state=tk.NORMAL)

    def activate_manual(self):
        key = self.key_text.get("1.0", tk.END).strip()
        is_valid, info = LicenseManager.parse_key(key)
        if is_valid:
            LicenseManager.save_key(key)
            self.show_success_and_close(info)
        else:
            messagebox.showerror("مرفوض", "الكود غير صالح لجهازك، أو أنه منتهي الصلاحية!")

    def show_success_and_close(self, info):
        msg = f"تم تفعيل النظام بنجاح! 🎉\n\nباسم: {info['name']}\nنوع الباقة: {info['status']}\nتاريخ الانتهاء: {info['expiry']}"
        messagebox.showinfo("تفعيل ناجح", msg)
        self.top.destroy()

    def on_close(self):
        sys.exit(0)

# ============================================================================
# [8. DESKTOP GUI MAIN APP]
# ============================================================================
class UvicornServerThread(threading.Thread):
    def __init__(self, fastapi_app, host, port):
        super().__init__(daemon=True)
        self.config = uvicorn.Config(
            app=fastapi_app, host=host, port=port, log_level="error", loop="asyncio",
            limit_concurrency=4000, backlog=8192, timeout_keep_alive=60
        )
        self.server = uvicorn.Server(self.config)
        self.error = None
        
    def run(self):
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self.server.run()
        except Exception as e:
            self.error = str(e)
        
    def stop(self):
        self.server.should_exit = True

if __name__ == "__main__":
    multiprocessing.freeze_support()
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception: pass

    root = tk.Tk()
    root.withdraw() 
    
    if not LicenseManager.is_activated():
        act_win = tk.Toplevel(root)
        ActivationUI(act_win)
        root.wait_window(act_win) 
    
    if not LicenseManager.is_activated():
        sys.exit(0)
        
    root.deiconify() 

    class MajlisCastApp:
        def __init__(self, root):
            self.root = root
            self.root.title("نظام البث السينمائي المتقدم")
            self.root.minsize(500, 650)
            self.root.configure(bg="#0f172a") 
            self.server_thread = None
            self.ip_address = NetworkCore.get_local_ip()
            self.port = Config.SERVER_PORT
            self._build_ui()
            self.root.protocol("WM_DELETE_WINDOW", self.on_closing)
            
        def _create_launcher_btn(self, parent, text, default_bg, hover_bg, command, fg_color="white"):
            btn = tk.Button(parent, text=text, font=("Segoe UI", 11, "bold"), bg=default_bg, fg=fg_color, 
                            relief="flat", bd=0, cursor="hand2", command=command, activebackground=hover_bg, activeforeground=fg_color)
            btn.bind("<Enter>", lambda e: btn.config(bg=hover_bg))
            btn.bind("<Leave>", lambda e: btn.config(bg=default_bg))
            btn.pack(fill="x", pady=5, ipady=10)
            return btn

        def _build_ui(self):
            main_container = tk.Frame(self.root, bg="#0f172a")
            main_container.pack(fill="both", expand=True, padx=20, pady=20)

            tk.Label(main_container, text="إدارة السيرفر", font=("Segoe UI", 24, "bold"), bg="#0f172a", fg="white").pack()
            
            lic_info = LicenseManager.get_license_info()
            if lic_info:
                lic_text = f"الترخيص: {lic_info['name']} | الباقة: {lic_info['status']} | ينتهي في: {lic_info['expiry']}"
                tk.Label(main_container, text=lic_text, font=("Cairo", 9, "bold"), bg="#0f172a", fg="#10b981").pack(pady=(0, 10))

            status_frame = tk.Frame(main_container, bg="#1e293b", pady=15, padx=15, bd=0)
            status_frame.pack(fill="x", pady=10)
            
            self.lbl_status = tk.Label(status_frame, text="النظام متوقف", font=("Segoe UI", 14, "bold"), bg="#1e293b", fg="#ef4444")
            self.lbl_status.pack(pady=5)
            tk.Label(status_frame, text="الرابط الداخلي للمشاهدين:", font=("Segoe UI", 9), bg="#1e293b", fg="#94a3b8").pack()
            self.lbl_url = tk.Label(status_frame, text="http://" + self.ip_address + ":" + str(self.port) + "/", font=("Consolas", 12, "bold"), bg="#1e293b", fg="#3b82f6")
            self.lbl_url.pack()
            
            btn_frame = tk.Frame(main_container, bg="#0f172a")
            btn_frame.pack(fill="both", expand=True, pady=10)

            self.btn_start = self._create_launcher_btn(btn_frame, "▶ تشغيل النظام", "#10b981", "#059669", self.start_server)
            self.btn_stop = self._create_launcher_btn(btn_frame, "■ إيقاف", "#e50914", "#b91c1c", self.stop_server)
            
            tk.Frame(btn_frame, bg="#334155", height=1).pack(fill="x", pady=15)
            
            self.btn_admin = self._create_launcher_btn(btn_frame, "⚙ لوحة التحكم", "#1e293b", "#334155", lambda: webbrowser.open("http://" + self.ip_address + ":" + str(self.port) + "/admin"))
            self.btn_viewer_live = self._create_launcher_btn(btn_frame, "📺 عرض البث", "#1e293b", "#334155", lambda: webbrowser.open("http://" + self.ip_address + ":" + str(self.port) + "/"))
            self.btn_viewer_lib = self._create_launcher_btn(btn_frame, "🎬 عرض المكتبة", "#1e293b", "#334155", lambda: webbrowser.open("http://" + self.ip_address + ":" + str(self.port) + "/library"))
            
            tk.Label(main_container, text="تطوير المهندس جهاد أحمد 🚀", font=("Segoe UI", 9, "bold"), bg="#0f172a", fg="#64748b").pack(side="bottom", pady=(20,0))
            
            self._update_ui_state(False)
            self._check_status_loop()

        def _update_ui_state(self, is_running):
            if is_running:
                self.btn_start.config(state="disabled", bg="#1e293b", fg="#64748b")
                self.btn_stop.config(state="normal", bg="#e50914", fg="white")
                self.btn_viewer_live.config(state="normal", bg="#1e293b", fg="white")
                self.btn_viewer_lib.config(state="normal", bg="#1e293b", fg="white")
                self.btn_admin.config(state="normal", bg="#1e293b", fg="white")
            else:
                self.btn_start.config(state="normal", bg="#10b981", fg="white")
                self.btn_stop.config(state="disabled", bg="#1e293b", fg="#64748b")
                self.btn_viewer_live.config(state="disabled", bg="#1e293b", fg="#64748b")
                self.btn_viewer_lib.config(state="disabled", bg="#1e293b", fg="#64748b")
                self.btn_admin.config(state="disabled", bg="#1e293b", fg="#64748b")

        def _check_status_loop(self):
            if self.server_thread and self.server_thread.is_alive():
                any_error = any(e.last_error for e in stream_engines.values())
                if any_error:
                    self.lbl_status.config(text="يعمل (يوجد أخطاء في البث)", fg="#f59e0b")
                else:
                    self.lbl_status.config(text="النظام متصل وجاهز", fg="#10b981")
                self._update_ui_state(True)
            else:
                if self.server_thread and self.server_thread.error:
                    err = self.server_thread.error
                    self.server_thread.error = None
                    if "10048" in err or "in use" in err.lower():
                        pass
                self.lbl_status.config(text="النظام متوقف", fg="#e50914")
                self._update_ui_state(False)
            self.root.after(2000, self._check_status_loop)

        def start_server(self):
            if not self.server_thread or not self.server_thread.is_alive():
                self.port = NetworkCore.get_free_port(Config.SERVER_PORT)
                Config.SERVER_PORT = self.port 
                self.lbl_url.config(text=f"http://{self.ip_address}:{self.port}/")
                
                self.server_thread = UvicornServerThread(app, "0.0.0.0", self.port)
                self.server_thread.start()
                self._update_ui_state(True)
                
        def stop_server(self):
            if self.server_thread and self.server_thread.is_alive():
                self.server_thread.stop()
            self._update_ui_state(False)
                
        def on_closing(self):
            if self.server_thread and self.server_thread.is_alive():
                if messagebox.askokcancel("تأكيد", "هل تريد إغلاق النظام؟"):
                    self.stop_server()
                    self.root.destroy()
            else:
                self.root.destroy()

    app_gui = MajlisCastApp(root)
    root.mainloop()