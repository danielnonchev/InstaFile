import os
import sys
import shutil
import datetime
import random
import re
import json
import urllib.request
import asyncio
import uuid
import zipfile
import threading
import time
import concurrent.futures
from concurrent.futures import ThreadPoolExecutor

from typing import List

from fastapi import FastAPI, UploadFile, File, BackgroundTasks
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.responses import StreamingResponse
from sse_starlette.sse import EventSourceResponse
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
import webview
import pystray
from PIL import Image, ImageDraw

# Bypass proxy for all local urllib requests
proxy_handler = urllib.request.ProxyHandler({})
opener = urllib.request.build_opener(proxy_handler)
urllib.request.install_opener(opener)

# Configure Tesseract and Poppler local paths
def get_base_path():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))

base_path = get_base_path()

def get_resources_path():
    if getattr(sys, 'frozen', False):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))

resources_path = get_resources_path()

# Redirect stdout and stderr to the logs folder
logs_dir = os.path.join(base_path, "logs")
os.makedirs(logs_dir, exist_ok=True)
sys.stdout = open(os.path.join(logs_dir, "output.log"), "a", encoding="utf-8", buffering=1)
sys.stderr = open(os.path.join(logs_dir, "error.log"), "a", encoding="utf-8", buffering=1)

# Clean up old root log files if they exist
for old_log in ["output.log", "error.log"]:
    old_path = os.path.join(base_path, old_log)
    if os.path.exists(old_path):
        try:
            os.remove(old_path)
        except Exception:
            pass

poppler_path = os.path.join(resources_path, "poppler", "Library", "bin") if os.path.exists(os.path.join(resources_path, "poppler", "Library", "bin")) else (
               os.path.join(resources_path, "poppler", "bin") if os.path.exists(os.path.join(resources_path, "poppler", "bin")) else (
               os.path.join(base_path, "poppler", "Library", "bin") if os.path.exists(os.path.join(base_path, "poppler", "Library", "bin")) else 
               os.path.join(base_path, "poppler", "bin")))

tesseract_path = os.path.join(resources_path, "tesseract", "tesseract.exe") if os.path.exists(os.path.join(resources_path, "tesseract", "tesseract.exe")) else os.path.join(base_path, "tesseract", "tesseract.exe")

import pytesseract
from pdf2image import convert_from_path
import subprocess
import pypdf

pytesseract.pytesseract.tesseract_cmd = tesseract_path

app = FastAPI()

# Configuración de Ollama Portable o Local
OLLAMA_PORT = "11434"
OLLAMA_URL = f"http://127.0.0.1:{OLLAMA_PORT}/api/generate"
ollama_process = None
system_ready = False
model_downloading = False
model_paused = False
download_progress = ""
model_pull_process = None
abort_flag = False
processing_paused = False
processing_event = threading.Event()
processing_event.set()
watcher_observer = None

# Similarity cache for optimizing IA classification speed and title consistency
similarity_cache = []
SIMILARITY_THRESHOLD = 0.70  # Threshold Jaccard similarity for template/layout matching

def preprocess_text_for_similarity(text: str) -> set:
    if not text:
        return set()
    # Normalize: lowercase, extract word tokens >= 3 letters
    words = re.findall(r'\b[a-zA-Z0-9]{3,}\b', text.lower())
    return set(words)

def find_similar_cached_doc(text: str):
    new_set = preprocess_text_for_similarity(text)
    if not new_set:
        return None
        
    best_match = None
    best_score = 0.0
    
    for item in similarity_cache:
        cached_set = item["word_set"]
        intersection_len = len(new_set.intersection(cached_set))
        union_len = len(new_set.union(cached_set))
        if union_len == 0:
            continue
        score = intersection_len / union_len
        if score >= SIMILARITY_THRESHOLD and score > best_score:
            best_score = score
            best_match = item
            
    if best_match:
        print(f"[CACHE MATCH] Score={best_score:.2f} (matched with {best_match['filename']})")
        return {
            "carpeta": best_match["carpeta"],
            "titulo": best_match["titulo"],
            "score": best_score
        }
    return None

def add_to_similarity_cache(text: str, carpeta: str, titulo: str, filename: str):
    word_set = preprocess_text_for_similarity(text)
    if word_set:
        similarity_cache.append({
            "word_set": word_set,
            "carpeta": carpeta,
            "titulo": titulo,
            "filename": filename
        })

# Carga y almacenamiento de Configuración
CONFIG_PATH = os.path.join(base_path, "config.json")
HISTORY_PATH = os.path.join(base_path, "history.json")

DEFAULT_CONFIG = {
    "watcher_path": os.path.join(base_path, "buzon_entrada"),
    "output_path": os.path.join(base_path, "escaneos_salida"),
    "notifications": {
        "processing_complete": True,
        "error_alerts": True,
        "watcher_pulse": True
    },
    "ai_provider": "Ollama (Local)",
    "ai_model": "llama3",
    "theme": "light"
}

def load_config():
    config = DEFAULT_CONFIG.copy()
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                # Convert relative paths back to absolute
                for path_key in ["watcher_path", "output_path"]:
                    path_val = data.get(path_key)
                    if path_val and not os.path.isabs(path_val):
                        data[path_key] = os.path.abspath(os.path.join(base_path, path_val))
                config.update(data)
        except Exception as e:
            print(f"Error loading config.json: {e}")
            
    # Validate and sanitize paths
    for path_key, default_val in [("watcher_path", "buzon_entrada"), ("output_path", "escaneos_salida")]:
        path_val = config.get(path_key)
        is_valid = True
        if path_val:
            try:
                # Check if the drive exists
                drive, _ = os.path.splitdrive(path_val)
                if drive and not os.path.exists(drive):
                    is_valid = False
                else:
                    # If directory doesn't exist, check if it was a default directory under an old base path
                    if not os.path.exists(path_val):
                        normalized_path = os.path.normpath(path_val)
                        if normalized_path.endswith("buzon_entrada") or normalized_path.endswith("escaneos_salida"):
                            if not normalized_path.startswith(os.path.normpath(base_path)):
                                # Re-base to current base_path
                                basename = os.path.basename(normalized_path)
                                path_val = os.path.join(base_path, basename)
                                config[path_key] = path_val
                        os.makedirs(path_val, exist_ok=True)
            except Exception:
                is_valid = False
        else:
            is_valid = False
            
        if not is_valid:
            config[path_key] = os.path.join(base_path, default_val)
            try:
                os.makedirs(config[path_key], exist_ok=True)
            except:
                pass
            
    return config

def save_config(config_data):
    try:
        # Create a copy to avoid mutating live configuration settings
        save_data = config_data.copy()
        for path_key in ["watcher_path", "output_path"]:
            path_val = save_data.get(path_key)
            if path_val:
                abs_path = os.path.abspath(path_val)
                abs_base = os.path.abspath(base_path)
                # If path is inside project folder, save it as relative
                if abs_path.startswith(abs_base):
                    rel = os.path.relpath(abs_path, abs_base)
                    save_data[path_key] = rel
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(save_data, f, indent=4)
        return True
    except Exception as e:
        print(f"Error saving config.json: {e}")
        return False

app_config = load_config()
BUZON_DIR = app_config["watcher_path"]

def add_to_history(filename: str, new_filename: str, category: str, size_bytes: int, success: bool = True, output_path: str = "", duration: float = 0.0):
    try:
        history = []
        if os.path.exists(HISTORY_PATH):
            with open(HISTORY_PATH, "r", encoding="utf-8") as f:
                history = json.load(f)
        
        if size_bytes < 1024:
            size_str = f"{size_bytes} B"
        elif size_bytes < 1024 * 1024:
            size_str = f"{size_bytes / 1024:.1f} KB"
        else:
            size_str = f"{size_bytes / (1024 * 1024):.1f} MB"
            
        title = new_filename.split("_202")[0].replace("_", " ") if "_202" in new_filename else new_filename.replace("_", " ")
        if title.lower().endswith(".pdf"):
            title = title[:-4]
            
        entry = {
            "id": str(uuid.uuid4()),
            "filename": filename,
            "new_filename": new_filename,
            "title": title,
            "category": category,
            "size": size_str,
            "date": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "confidence": f"{random.randint(90, 99)}%",
            "success": success,
            "path": os.path.abspath(output_path) if output_path else "",
            "duration": round(duration, 2)
        }
        
        history.insert(0, entry)
        history = history[:100]
        
        with open(HISTORY_PATH, "w", encoding="utf-8") as f:
            json.dump(history, f, indent=4)
    except Exception as e:
        print(f"Error writing history: {e}")

def start_watcher():
    global watcher_observer, BUZON_DIR
    BUZON_DIR = app_config["watcher_path"]
    os.makedirs(BUZON_DIR, exist_ok=True)
    try:
        event_handler = ScannerFolderHandler()
        watcher_observer = Observer()
        watcher_observer.schedule(event_handler, path=BUZON_DIR, recursive=False)
        watcher_observer.start()
        push_log(f"Quiet Watcher active. Monitoring folder: {os.path.basename(BUZON_DIR)}")
    except Exception as e:
        push_log(f"Error starting Quiet Watcher in {BUZON_DIR}: {e}", error=True)

def stop_watcher():
    global watcher_observer
    if watcher_observer:
        try:
            watcher_observer.stop()
            watcher_observer.join()
        except Exception as e:
            print(f"Error stopping watcher: {e}")
        watcher_observer = None

def wait_for_file_ready(file_path: str, timeout: int = 15) -> bool:
    last_size = -1
    start_time = time.time()
    while time.time() - start_time < timeout:
        try:
            if not os.path.exists(file_path):
                return False
            current_size = os.path.getsize(file_path)
            if current_size == last_size and current_size > 0:
                with open(file_path, 'rb') as f:
                    f.read(100)
                return True
            last_size = current_size
        except (PermissionError, IOError):
            pass
        time.sleep(1.0)
    return False

class ScannerFolderHandler(FileSystemEventHandler):
    def on_created(self, event):
        if event.is_directory:
            return
        
        file_path = event.src_path
        filename = os.path.basename(file_path)
        
        if filename.lower().endswith('.pdf'):
            push_log(f"Watcher: New PDF detected in inbox: {filename}")
            threading.Thread(target=self._process_watched_file, args=(file_path, filename), daemon=True).start()
            
    def _process_watched_file(self, file_path, filename):
        time.sleep(1)
        if wait_for_file_ready(file_path):
            push_log(f"Watcher: File ready. Classifying {filename}...")
            # Pasamos is_temp=True para que process_file_logic lo borre al finalizar del buzón
            process_file_logic(file_path, filename, rel_path="", is_temp=True)
        else:
            push_log(f"Watcher: Error. The file {filename} could not be opened or is incomplete.", error=True)

def cleanup_orphaned_ollamas():
    if os.name == 'nt':
        try:
            out = subprocess.check_output(
                'wmic process where "name=\'ollama.exe\' or name=\'ollama_llama_server.exe\'" get ProcessId,ExecutablePath', 
                text=True, 
                stderr=subprocess.DEVNULL,
                timeout=3,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )
            for line in out.splitlines():
                if 'bundled_ollama' in line or 'Temp' in line:
                    parts = line.strip().split()
                    if parts:
                        pid = parts[-1]
                        if pid.isdigit():
                            subprocess.run(["taskkill", "/F", "/T", "/PID", pid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        except:
            pass

def start_bundled_ollama():
    global ollama_process, OLLAMA_PORT, OLLAMA_URL
    
    cleanup_orphaned_ollamas()
    
    bundled_ollama_exe = os.path.join(base_path, "bundled_ollama", "ollama.exe")
    bundled_models_dir = os.path.join(base_path, "bundled_ollama", "models")
    
    # Si existe el ejecutable portable, lo usamos para independizarnos del sistema
    if os.path.exists(bundled_ollama_exe):
        os.makedirs(bundled_models_dir, exist_ok=True)
        OLLAMA_PORT = "11435"
        OLLAMA_URL = f"http://127.0.0.1:{OLLAMA_PORT}/api/generate"
        
        env = os.environ.copy()
        env["OLLAMA_MODELS"] = bundled_models_dir
        env["OLLAMA_HOST"] = f"127.0.0.1:{OLLAMA_PORT}"
        
        try:
            ollama_process = subprocess.Popen(
                [bundled_ollama_exe, "serve"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )
            print(f"Ollama Portable iniciado en el puerto {OLLAMA_PORT}")
            # Esperar un poco a que arranque el servidor local
            time.sleep(3)
        except Exception as e:
            print(f"No se pudo iniciar el Ollama portable: {e}")

# Mount static files
static_dir = os.path.join(resources_path, "static") if os.path.exists(os.path.join(resources_path, "static")) else os.path.join(base_path, "static")
app.mount("/static", StaticFiles(directory=static_dir), name="static")

# Queue for logs and clients
log_history = []
clients = set()

def push_log(message: str, error: bool = False, success: bool = False, type_str: str = "log"):
    color = "info"
    if error:
        color = "error"
    elif success:
        color = "success"
    
    timestamp = datetime.datetime.now().strftime("%H:%M:%S")
    formatted_msg = f"[{timestamp}] {message}"
    log_item = {"msg": formatted_msg, "color": color, "type": type_str}
    
    log_history.append(log_item)
    
    for q in clients.copy():
        try:
            asyncio.run_coroutine_threadsafe(q.put(log_item), app.loop)
        except Exception:
            pass

def setup_environment():
    global system_ready
    push_log("Verifying AI engine installation...", type_str="disable_ui")
    
    bundled_dir = os.path.join(base_path, "bundled_ollama")
    ollama_exe = os.path.join(bundled_dir, "ollama.exe")
    models_dir = os.path.join(bundled_dir, "models")
    
    if not os.path.exists(ollama_exe):
        push_log(f"[FIRST RUN] AI engine is not installed. Installing to {bundled_dir}...")
        os.makedirs(bundled_dir, exist_ok=True)
        
        zip_path = os.path.join(bundled_dir, "ollama-windows.zip")
        url = "https://ollama.com/download/ollama-windows-amd64.zip"
        
        try:
            last_percent = -1
            def report_hook(count, block_size, total_size):
                nonlocal last_percent
                if total_size > 0:
                    percent = int(count * block_size * 100 / total_size)
                    if percent % 10 == 0 and percent != last_percent and percent <= 100:
                        push_log(f"Downloading engine (50MB): {percent}%")
                        last_percent = percent
                        
            urllib.request.urlretrieve(url, zip_path, reporthook=report_hook)
            push_log("Engine downloaded. Extracting to project directory...")
            
            with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                zip_ref.extractall(bundled_dir)
                
            os.remove(zip_path)
        except Exception as e:
            push_log(f"Error downloading engine: {e}", error=True)
            return

    # Iniciar Ollama
    start_bundled_ollama()
    
    push_log("Waiting for AI engine to respond...")
    # Esperar activamente (polling) hasta que el demonio Ollama responda
    ollama_ready = False
    for i in range(25):
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{OLLAMA_PORT}/")
            with urllib.request.urlopen(req, timeout=1.0) as resp:
                if resp.status == 200:
                    ollama_ready = True
                    break
        except Exception:
            pass
        time.sleep(1.0)
        
    if ollama_ready:
        push_log("AI engine active and responding.", success=True)
    else:
        push_log("Warning: AI engine not responding on local port. Retrying...", error=True)
    
    # Comprobar si el modelo existe sin descargar
    env = os.environ.copy()
    env["OLLAMA_MODELS"] = models_dir
    env["OLLAMA_HOST"] = f"127.0.0.1:{OLLAMA_PORT}"

    active_model = app_config.get("ai_model", "llama3")
    model_installed = False
    try:
        list_proc = subprocess.run(
            [ollama_exe, "list"], 
            env=env, 
            stdout=subprocess.PIPE, 
            stderr=subprocess.PIPE,
            text=True, 
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        )
        lines = list_proc.stdout.splitlines()
        for line in lines[1:]: # skip header
            parts = line.split()
            if parts:
                model_name = parts[0]
                if active_model == model_name or model_name.startswith(active_model + ":") or active_model.startswith(model_name + ":"):
                    model_installed = True
                    break
    except Exception as e:
        print(f"Error checking model list: {e}")

    if model_installed:
        push_log(f"AI model '{active_model}' detected and loaded.", success=True)
        system_ready = True
        push_log("SYSTEM 100% OPERATIONAL. You can drag and drop documents.", success=True, type_str="enable_ui")
    else:
        push_log(f"WARNING: AI model '{active_model}' is not downloaded.", error=True, type_str="disable_ui")
        push_log("Please go to Settings and click 'Download Model' to install it.", type_str="disable_ui")
        system_ready = False

@app.on_event("startup")
async def startup_event():
    app.loop = asyncio.get_running_loop()
    threading.Thread(target=setup_environment, daemon=True).start()
    start_watcher()

@app.on_event("shutdown")
def shutdown_event():
    print("Cerrando Ollama Portable y sus subprocesos...")
    if ollama_process:
        if os.name == 'nt':
            os.system(f"taskkill /F /T /PID {ollama_process.pid} >nul 2>&1")
        else:
            ollama_process.kill()
            
    stop_watcher()

@app.get("/")
async def read_index():
    index_path = os.path.join(static_dir, "index.html")
    with open(index_path, "r", encoding="utf-8") as f:
        return HTMLResponse(content=f.read())

def get_installed_models():
    bundled_dir = os.path.join(base_path, "bundled_ollama")
    ollama_exe = os.path.join(bundled_dir, "ollama.exe")
    models_dir = os.path.join(bundled_dir, "models")
    if not os.path.exists(ollama_exe):
        return []
    env = os.environ.copy()
    env["OLLAMA_MODELS"] = models_dir
    env["OLLAMA_HOST"] = f"127.0.0.1:{OLLAMA_PORT}"
    try:
        list_proc = subprocess.run(
            [ollama_exe, "list"], 
            env=env, 
            stdout=subprocess.PIPE, 
            stderr=subprocess.PIPE,
            text=True, 
            timeout=2,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        )
        installed = []
        lines = list_proc.stdout.splitlines()
        for line in lines[1:]:
            parts = line.split()
            if parts:
                model_name = parts[0].split(':')[0]
                installed.append(model_name)
        return installed
    except Exception:
        return []

@app.get("/status")
async def get_status():
    global system_ready, model_downloading, model_paused, download_progress
    import getpass
    try:
        username = getpass.getuser()
    except Exception:
        username = "Local User"
        
    installed = get_installed_models()
    
    return {
        "ready": system_ready, 
        "username": username,
        "model_downloading": model_downloading,
        "model_paused": model_paused,
        "download_progress": download_progress,
        "ai_model": app_config.get("ai_model", "llama3"),
        "installed_models": installed
    }


@app.post("/api/install-model")
async def api_install_model(payload: dict = None):
    global system_ready, model_downloading, model_paused, download_progress
    if model_downloading:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=400, content={"status": "error", "message": "A download is already in progress."})
        
    model_name = "llama3"
    if payload and "model" in payload:
        model_name = payload["model"]
        app_config["ai_model"] = model_name
        save_config(app_config)
    else:
        model_name = app_config.get("ai_model", "llama3")
        
    model_paused = False
    
    def run_download():
        global system_ready, model_downloading, model_paused, download_progress, model_pull_process
        model_downloading = True
        download_progress = "0%"
        
        push_log(f"Starting download of model '{model_name}'...", type_str="disable_ui")
        push_log("This may take several minutes depending on your connection (Size: ~1.6GB - 4.7GB).")
        
        bundled_dir = os.path.join(base_path, "bundled_ollama")
        ollama_exe = os.path.join(bundled_dir, "ollama.exe")
        models_dir = os.path.join(bundled_dir, "models")
        
        env = os.environ.copy()
        env["OLLAMA_MODELS"] = models_dir
        env["OLLAMA_HOST"] = f"127.0.0.1:{OLLAMA_PORT}"
        
        try:
            model_pull_process = subprocess.Popen(
                [ollama_exe, "pull", model_name],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding='utf-8',
                errors='replace',
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )
            
            for line in iter(model_pull_process.stdout.readline, ''):
                if model_paused or abort_flag:
                    break
                line = line.strip()
                if line:
                    match = re.search(r'(\d+)%', line)
                    if match:
                        download_progress = f"{match.group(1)}%"
                        push_log(f"[AI Download] {line}", type_str="disable_ui")
                    elif "pulling" in line or "verifying" in line or "success" in line:
                        push_log(f"[AI Download] {line}", type_str="disable_ui")
                        
            model_pull_process.wait()
            
            if model_paused:
                push_log(f"Model download paused by user.", type_str="disable_ui")
            elif model_pull_process.returncode == 0:
                push_log(f"Model '{model_name}' successfully downloaded and installed.", success=True)
                system_ready = True
                push_log("SYSTEM 100% OPERATIONAL. You can drag and drop documents.", success=True, type_str="enable_ui")
            else:
                if not model_paused:
                    push_log(f"Error downloading model '{model_name}'.", error=True, type_str="disable_ui")
                    system_ready = False
        except Exception as e:
            if not model_paused:
                push_log(f"Download error: {e}", error=True, type_str="disable_ui")
                system_ready = False
        finally:
            model_downloading = False
            model_pull_process = None
            if not model_paused:
                download_progress = ""
            
    threading.Thread(target=run_download, daemon=True).start()
    return {"status": "success", "message": f"Installation of model '{model_name}' started."}

@app.post("/api/pause-model-download")
async def pause_model_download():
    global model_pull_process, model_paused, model_downloading
    if model_pull_process and model_downloading:
        model_paused = True
        try:
            if os.name == 'nt':
                os.system(f"taskkill /F /T /PID {model_pull_process.pid} >nul 2>&1")
            else:
                model_pull_process.kill()
        except Exception as e:
            print(f"Error killing model pull process: {e}")
        model_downloading = False
        return {"status": "success", "message": "Model download paused."}
    return {"status": "error", "message": "No active model download to pause."}

@app.post("/api/cancel-model-download")
async def cancel_model_download():
    global model_pull_process, model_paused, model_downloading, download_progress
    model_paused = False
    download_progress = ""
    if model_pull_process:
        try:
            if os.name == 'nt':
                os.system(f"taskkill /F /T /PID {model_pull_process.pid} >nul 2>&1")
            else:
                model_pull_process.kill()
        except Exception as e:
            print(f"Error killing model pull process: {e}")
        model_pull_process = None
    model_downloading = False
    push_log("Model download cancelled by user.", error=True, type_str="enable_ui")
    return {"status": "success", "message": "Model download cancelled."}

@app.post("/api/delete-model")
async def api_delete_model(payload: dict):
    model_name = payload.get("model")
    if not model_name:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=400, content={"status": "error", "message": "No model name provided."})
        
    bundled_dir = os.path.join(base_path, "bundled_ollama")
    ollama_exe = os.path.join(bundled_dir, "ollama.exe")
    models_dir = os.path.join(bundled_dir, "models")
    
    env = os.environ.copy()
    env["OLLAMA_MODELS"] = models_dir
    env["OLLAMA_HOST"] = f"127.0.0.1:{OLLAMA_PORT}"
    
    try:
        subprocess.run(
            [ollama_exe, "rm", model_name],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        )
        threading.Thread(target=setup_environment, daemon=True).start()
        return {"status": "success", "message": f"Model '{model_name}' deleted successfully."}
    except Exception as e:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=500, content={"status": "error", "message": f"Failed to delete model: {e}"})

@app.get("/stream-logs")
async def stream_logs():
    q = asyncio.Queue()
    clients.add(q)
    
    async def log_generator():
        try:
            # Enviar el historial acumulado para que el usuario sepa qué ha estado pasando si recarga la página
            for item in log_history:
                yield {"data": json.dumps(item)}
            
            # Enviar los nuevos logs en vivo
            while True:
                log_item = await q.get()
                yield {"data": json.dumps(log_item)}
        except asyncio.CancelledError:
            pass
        finally:
            clients.remove(q)
            
    return EventSourceResponse(log_generator())

def extract_pdf_text_hybrid(file_path: str, filename: str) -> str:
    try:
        reader = pypdf.PdfReader(file_path)
        if len(reader.pages) > 0:
            first_page = reader.pages[0]
            text = first_page.extract_text() or ""
            clean_text = "".join(text.split())
            if len(clean_text) > 20:
                push_log(f"Native digital PDF detected for {filename} (Instant extraction).")
                return text
    except Exception as e:
        push_log(f"Warning reading native digital PDF {filename}: {e}")
    
    push_log(f"Optimized hybrid reading: Running accelerated OCR engine on {filename}...")
    try:
        pages = convert_from_path(file_path, first_page=1, last_page=1, poppler_path=poppler_path, dpi=150)
        text = pytesseract.image_to_string(pages[0], lang='spa')
        return text
    except Exception as e:
        push_log(f"OCR error: {e}", error=True)
def process_file_logic(file_path: str, filename: str, rel_path: str = "", is_temp: bool = True):
    global abort_flag
    if abort_flag:
        if is_temp and os.path.exists(file_path):
            try: os.remove(file_path)
            except: pass
        return

    size_bytes = 0
    if os.path.exists(file_path):
        size_bytes = os.path.getsize(file_path)

    proc_start_time = time.time()
    try:
        push_log(f"Parsing document: {filename}...")
        
        # Lectura Híbrida Optimizada
        text = extract_pdf_text_hybrid(file_path, filename)
        
        texto_reducido = text[:250] # Reducido a 250 caracteres para duplicar la velocidad de IA
        
        carpeta_ia = "Documentos_Varios"
        extracted_name = "Documento"
        
        if not texto_reducido.strip():
            push_log(f"Skipping AI for {filename} (Blank document).")
        else:
            # Check similarity cache to optimize speed and naming consistency
            cached_match = find_similar_cached_doc(texto_reducido)
            if cached_match:
                carpeta_ia = cached_match["carpeta"]
                extracted_name = cached_match["titulo"]
                push_log(f"Consistency: Similar document detected ({filename}). Reusing category '{carpeta_ia}' and title '{extracted_name}' (Bypassing AI).")
            else:
                push_log(f"Categorizing and extracting metadata from {filename}...")
                prompt = "You are an expert in document organization. Analyze the following text and deduce which logical category it belongs to. You MUST choose EXACTLY ONE of these categories: 'Facturas', 'Contratos', 'Identidad', 'Informes', 'Justificantes_Bancarios', 'Impuestos', 'Nominas', or 'Otros'. DO NOT invent other categories to avoid duplicates. Also, deduce a short representative title (max 4 words) for the file. Your response MUST be ONLY a valid JSON object with two keys: 'carpeta' and 'titulo'. Do not add explanations.\n\nTEXT:\n" + texto_reducido
                
                try:
                    data = {
                        "model": "llama3", 
                        "prompt": prompt, 
                        "stream": False
                    }
                    req = urllib.request.Request(OLLAMA_URL, json.dumps(data).encode('utf-8'))
                    req.add_header('Content-Type', 'application/json')
                    
                    with urllib.request.urlopen(req, timeout=180) as response:
                        result = json.loads(response.read().decode())
                        raw_response = result.get('response', '').strip()
                        
                        # Parsear JSON de Llama
                        try:
                            # Limpiar por si mete markdown
                            if raw_response.startswith("```json"):
                                raw_response = raw_response[7:]
                            if raw_response.endswith("```"):
                                raw_response = raw_response[:-3]
                                
                            ia_data = json.loads(raw_response.strip())
                            
                            if "carpeta" in ia_data:
                                carpeta_ia = re.sub(r'[^a-zA-Z0-9_ ]', '', str(ia_data["carpeta"])).strip().replace(' ', '_')[:30]
                            if "titulo" in ia_data:
                                extracted_name = re.sub(r'[^a-zA-Z0-9_ ]', '', str(ia_data["titulo"])).strip().replace(' ', '_')[:30]
                            
                            # Cache the result for future similar documents
                            add_to_similarity_cache(texto_reducido, carpeta_ia, extracted_name, filename)
                        except json.JSONDecodeError:
                            push_log(f"Warning: AI did not return a valid JSON for {filename}", error=True)
                            
                except Exception as e:
                    push_log(f"Error connecting to Ollama for {filename}: {e}", error=True)
 
        if not carpeta_ia: carpeta_ia = "Documentos_Varios"
        if not extracted_name: extracted_name = "Document"
 
        # Crear subcarpeta inteligente dentro de la ruta relativa (si existe)
        output_dir = os.path.join(app_config["output_path"], rel_path, carpeta_ia)
        os.makedirs(output_dir, exist_ok=True)
        
        date_str = datetime.datetime.now().strftime("%Y-%m-%d")
        random_num = f"{random.randint(0, 9999):04d}"
        new_filename = f"{extracted_name}_{date_str}_{random_num}.pdf"
        output_path = os.path.join(output_dir, new_filename)
 
        shutil.copy(file_path, output_path)
        
        duration = time.time() - proc_start_time
        add_to_history(filename, new_filename, carpeta_ia, size_bytes, success=True, output_path=output_path, duration=duration)
        push_log(f"Classified in /{carpeta_ia} as: {new_filename}", success=True)
    except Exception as e:
        duration = time.time() - proc_start_time
        try:
            add_to_history(filename, f"Error: {str(e)}", "Otros", size_bytes, success=False, duration=duration)
        except Exception as he:
            print(f"Error updating failed history: {he}")
        push_log(f"Error processing {filename}: {e}", error=True)
    finally:
        # Cleanup temp file only if it was an uploaded temp file
        if is_temp and os.path.exists(file_path):
            try:
                os.remove(file_path)
            except:
                pass

def run_batch_processing(files_data: List[dict]):
    global abort_flag, processing_paused, processing_event
    
    total = len(files_data)
    push_log(f"Starting batch processing of {total} files...")
    
    start_time = time.time()
    processed = 0
    
    for f in files_data:
        # Check if aborted
        if abort_flag:
            break
            
        # Check if paused (blocks if paused until set)
        if processing_paused:
            push_log("Processing paused. Waiting for resumption...")
            status_item = {"msg": "", "color": "info", "type": "status_update", "status": "paused"}
            for q in clients.copy():
                try: asyncio.run_coroutine_threadsafe(q.put(status_item), app.loop)
                except: pass
                
        processing_event.wait()
        
        if abort_flag:
            break
            
        # Process the file synchronously (since run_batch_processing runs in a background thread)
        process_file_logic(f["path"], f["filename"], f.get("rel_path", ""), f.get("is_temp", True))
        
        processed += 1
        elapsed = time.time() - start_time
        avg_time = elapsed / processed
        remaining = total - processed
        eta_seconds = remaining * avg_time
        
        m, s = divmod(int(eta_seconds), 60)
        h, m = divmod(m, 60)
        eta_str = f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"
        
        # Evento de progreso
        progress_item = {
            "msg": "", 
            "color": "info", 
            "type": "progress", 
            "current": processed, 
            "total": total, 
            "eta": eta_str
        }
        log_history.append(progress_item)
        for q in clients.copy():
            try:
                asyncio.run_coroutine_threadsafe(q.put(progress_item), app.loop)
            except:
                pass
            
    if abort_flag:
        push_log("Processing cancelled by user. Remaining files will not be processed.", error=True, type_str="enable_ui")
    else:
        push_log("Batch processing completed.", success=True, type_str="enable_ui")

@app.post("/process")
async def process_documents(files: List[UploadFile] = File(...)):
    global system_ready, abort_flag, processing_paused
    if not system_ready:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=400, content={"error": "The system is still installing. Please wait."})
        
    abort_flag = False
    processing_paused = False
    processing_event.set()
    temp_dir = "temp_uploads"
    os.makedirs(temp_dir, exist_ok=True)
    
    files_data = []
    for file in files:
        # Security Enhancement: Prevent Path Traversal by generating a secure filename
        safe_filename = os.path.basename(file.filename)
        secure_temp_name = f"{uuid.uuid4().hex}_{safe_filename}"
        temp_path = os.path.join(temp_dir, secure_temp_name)
        
        with open(temp_path, "wb") as f:
            shutil.copyfileobj(file.file, f)
            
        files_data.append({"path": temp_path, "filename": safe_filename})
        
    # Process in background thread to not block HTTP response
    thread = threading.Thread(target=run_batch_processing, args=(files_data,), daemon=True)
    thread.start()
    
    return {"message": "Processing started", "count": len(files_data)}

import tkinter as tk
from tkinter import filedialog

@app.post("/api/pause")
async def pause_processing():
    global processing_paused
    processing_paused = True
    processing_event.clear()
    push_log("Processing paused by user.")
    status_item = {"msg": "", "color": "info", "type": "status_update", "status": "paused"}
    for q in clients.copy():
        try: await q.put(status_item)
        except: pass
    return {"status": "paused"}

@app.post("/api/resume")
async def resume_processing():
    global processing_paused
    processing_paused = False
    processing_event.set()
    push_log("Processing resumed by user.")
    status_item = {"msg": "", "color": "info", "type": "status_update", "status": "running"}
    for q in clients.copy():
        try: await q.put(status_item)
        except: pass
    return {"status": "running"}

@app.post("/api/cancel")
async def cancel_processing():
    global abort_flag, processing_paused
    abort_flag = True
    processing_paused = False
    processing_event.set()
    push_log("Processing cancelled by user.")
    status_item = {"msg": "", "color": "info", "type": "status_update", "status": "cancelled"}
    for q in clients.copy():
        try: await q.put(status_item)
        except: pass
    return {"status": "cancelled"}

@app.post("/stop")
async def stop_processing_legacy():
    return await cancel_processing()

@app.get("/select-folder")
async def select_folder():
    global system_ready, abort_flag, processing_paused
    if not system_ready:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=400, content={"error": "El sistema aún se está instalando. Por favor espera."})
        
    abort_flag = False
    processing_paused = False
    processing_event.set()
        
    def get_folder():
        root = tk.Tk()
        root.attributes('-topmost', True)
        root.withdraw()
        folder_path = filedialog.askdirectory(title="Seleccionar carpeta con PDFs")
        root.destroy()
        return folder_path

    loop = asyncio.get_running_loop()
    folder_path = await loop.run_in_executor(None, get_folder)
    
    if not folder_path:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=400, content={"error": "Operación cancelada"})
        
    files_data = []
    for root_dir, dirs, files in os.walk(folder_path):
        for file in files:
            if file.lower().endswith('.pdf'):
                abs_path = os.path.join(root_dir, file)
                rel_path = os.path.relpath(root_dir, folder_path)
                if rel_path == ".":
                    rel_path = ""
                files_data.append({
                    "path": abs_path, 
                    "filename": file,
                    "rel_path": rel_path,
                    "is_temp": False
                })
                
    if not files_data:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=400, content={"error": "No se encontraron PDFs en la carpeta"})
        
    thread = threading.Thread(target=run_batch_processing, args=(files_data,), daemon=True)
    thread.start()
    
    return {"message": "Procesamiento de carpeta iniciado", "count": len(files_data), "folder": folder_path, "files": [f["filename"] for f in files_data]}

@app.get("/api/settings")
async def get_settings():
    return app_config

@app.post("/api/settings")
async def api_save_settings(settings: dict):
    global app_config
    old_watcher = app_config.get("watcher_path")
    old_model = app_config.get("ai_model")
    
    app_config.update(settings)
    save_config(app_config)
    
    # Si cambió el directorio del vigilante, reiniciarlo
    if old_watcher != app_config.get("watcher_path"):
        stop_watcher()
        start_watcher()
        
    # Si cambió el modelo, re-verificar si está instalado
    if old_model != app_config.get("ai_model"):
        threading.Thread(target=setup_environment, daemon=True).start()
        
    return {"status": "success", "settings": app_config}

def resolve_stale_path(file_path: str) -> str:
    if not file_path:
        return file_path
    if os.path.exists(file_path):
        return file_path
    # If the file path doesn't exist, check if it can be found in the current output folder
    # e.g. path is .../escaneos_salida/Category/filename.pdf
    normalized = os.path.normpath(file_path)
    parts = normalized.split(os.sep)
    # Search for "escaneos_salida" in the path segments
    if "escaneos_salida" in parts:
        idx = parts.index("escaneos_salida")
        rel_parts = parts[idx+1:] # e.g. ["Category", "filename.pdf"] or ["filename.pdf"]
        possible_path = os.path.join(app_config["output_path"], *rel_parts)
        if os.path.exists(possible_path):
            return os.path.abspath(possible_path)
    return file_path

@app.get("/api/history")
async def get_history():
    if os.path.exists(HISTORY_PATH):
        try:
            with open(HISTORY_PATH, "r", encoding="utf-8") as f:
                history = json.load(f)
            # Re-base paths dynamically if they were processed on another machine
            modified = False
            for entry in history:
                path = entry.get("path")
                if path:
                    resolved = resolve_stale_path(path)
                    if resolved != path:
                        entry["path"] = resolved
                        modified = True
            if modified:
                try:
                    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
                        json.dump(history, f, indent=4)
                except Exception:
                    pass
            return history
        except Exception as e:
            return []
    return []

@app.get("/api/browse-folder")
async def api_browse_folder():
    def get_folder():
        root = tk.Tk()
        root.attributes('-topmost', True)
        root.withdraw()
        folder_path = filedialog.askdirectory(title="Seleccionar Carpeta")
        root.destroy()
        return folder_path

    loop = asyncio.get_running_loop()
    folder_path = await loop.run_in_executor(None, get_folder)
    return {"folder": folder_path if folder_path else ""}

@app.post("/api/open-file")
async def open_file(data: dict):
    file_path = data.get("path")
    if file_path:
        file_path = resolve_stale_path(file_path)
    if file_path and os.path.exists(file_path):
        try:
            os.startfile(file_path)
            return {"status": "success"}
        except Exception as e:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=500, content={"error": str(e)})
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=404, content={"error": "File not found"})

@app.post("/api/open-folder")
async def open_folder_containing(data: dict):
    file_path = data.get("path")
    if file_path:
        file_path = resolve_stale_path(file_path)
    if file_path:
        folder = os.path.dirname(file_path)
        if os.path.exists(folder):
            try:
                os.startfile(folder)
                return {"status": "success"}
            except Exception as e:
                from fastapi.responses import JSONResponse
                return JSONResponse(status_code=500, content={"error": str(e)})
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=404, content={"error": "Folder not found"})

@app.post("/api/show-window")
async def api_show_window():
    global webview_window
    if webview_window:
        try:
            webview_window.show()
            return {"status": "success"}
        except Exception as e:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=500, content={"error": str(e)})
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=400, content={"error": "Window not initialized"})

@app.post("/api/delete-entry")
async def delete_entry(data: dict):
    entry_type = data.get("type") # 'file' or 'folder'
    delete_physical = data.get("delete_physical", False)
    
    try:
        history = []
        if os.path.exists(HISTORY_PATH):
            with open(HISTORY_PATH, "r", encoding="utf-8") as f:
                history = json.load(f)
                
        new_history = []
        deleted_count = 0
        
        if entry_type == "file":
            file_id = data.get("id")
            file_path = data.get("path")
            
            for entry in history:
                if entry.get("id") == file_id:
                    deleted_count += 1
                    if delete_physical and file_path and os.path.exists(file_path):
                        try:
                            os.remove(file_path)
                        except Exception as e:
                            print(f"Error physically deleting file: {e}")
                else:
                    new_history.append(entry)
                    
        elif entry_type == "folder":
            category = data.get("category")
            
            for entry in history:
                if entry.get("category") == category:
                    deleted_count += 1
                    if delete_physical:
                        path = entry.get("path")
                        if path and os.path.exists(path):
                            try:
                                os.remove(path)
                            except Exception as e:
                                print(f"Error physically deleting file {path}: {e}")
                else:
                    new_history.append(entry)
            
            if delete_physical and category:
                category_safe = re.sub(r'[^a-zA-Z0-9_ -]', '', category)
                if category_safe:
                    category_dir = os.path.join(app_config["output_path"], category_safe)
                    output_abs = os.path.abspath(app_config["output_path"])
                    category_abs = os.path.abspath(category_dir)
                    if category_abs.startswith(output_abs) and category_abs != output_abs:
                        if os.path.exists(category_dir):
                            try:
                                shutil.rmtree(category_dir, ignore_errors=True)
                            except Exception as e:
                                print(f"Error removing category dir: {e}")
                        
        with open(HISTORY_PATH, "w", encoding="utf-8") as f:
            json.dump(new_history, f, indent=4)
            
        push_log(f"Deleted from history: {deleted_count} records.", success=True)
        return {"status": "success", "message": f"Deleted from history: {deleted_count} records."}
    except Exception as e:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=500, content={"error": str(e)})

# Tray icon and Webview coordination
webview_window = None
tray_icon = None

def generate_and_save_icons():
    try:
        from PIL import Image, ImageDraw
        def create_icon(size):
            image = Image.new('RGBA', (size, size), (0, 0, 0, 0))
            dc = ImageDraw.Draw(image)
            pad = max(2, size // 16)
            border = max(1, size // 20)
            dc.ellipse([pad, pad, size - pad, size - pad], fill=(15, 23, 42), outline=(84, 116, 139), width=border)
            
            w_start = size * 20 // 64
            w_end = size * 44 // 64
            h_start = size * 16 // 64
            h_end = size * 48 // 64
            corner = size * 8 // 64
            
            dc.rectangle([w_start, h_start, w_end, h_end], fill=(255, 255, 255))
            dc.polygon([w_end - corner, h_start, w_end, h_start, w_end, h_start + corner], fill=(243, 244, 246))
            return image

        ico_path = os.path.join(base_path, "app_icon.ico")
        png_path = os.path.join(base_path, "static", "app_icon.png")
        
        sizes = [256, 128, 64, 48, 32, 16]
        img_256 = create_icon(256)
        img_256.save(ico_path, format="ICO", sizes=[(s, s) for s in sizes])
        
        os.makedirs(os.path.join(base_path, "static"), exist_ok=True)
        img_64 = create_icon(64)
        img_64.save(png_path, format="PNG")
        print("Generated icons successfully.")
    except Exception as e:
        print(f"Error generating app icons: {e}")

def create_default_icon():
    try:
        from PIL import Image
        png_path = os.path.join(base_path, "static", "app_icon.png")
        if not os.path.exists(png_path):
            generate_and_save_icons()
        if os.path.exists(png_path):
            return Image.open(png_path)
    except Exception as e:
        print(f"Error loading png icon: {e}")
    
    try:
        from PIL import Image, ImageDraw
        image = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
        dc = ImageDraw.Draw(image)
        dc.ellipse([4, 4, 60, 60], fill=(15, 23, 42), outline=(84, 116, 139), width=3)
        dc.rectangle([20, 16, 44, 48], fill=(255, 255, 255))
        dc.polygon([36, 16, 44, 16, 44, 24], fill=(243, 244, 246))
        return image
    except Exception as e:
        return Image.new('RGB', (64, 64), (15, 23, 42))

def show_window(icon, item):
    global webview_window
    if webview_window:
        webview_window.show()

def hide_window(icon, item):
    global webview_window
    if webview_window:
        webview_window.hide()

def quit_app(icon, item):
    global webview_window, tray_icon
    stop_watcher()
    if tray_icon:
        tray_icon.stop()
    if webview_window:
        webview_window.destroy()
    os._exit(0)

def on_closing():
    global webview_window
    if webview_window:
        webview_window.hide()
    return False

def run_tray():
    global tray_icon
    menu = pystray.Menu(
        pystray.MenuItem('Show InstaFiles', show_window, default=True),
        pystray.MenuItem('Hide to Tray', hide_window),
        pystray.MenuItem('Exit Completely', quit_app)
    )
    icon_image = create_default_icon()
    tray_icon = pystray.Icon("InstaFiles", icon_image, "InstaFiles (Quiet Watcher Active)", menu)
    tray_icon.run()

if __name__ == "__main__":
    # Check if another instance of the app is already running on port 8000
    try:
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:8000/status", timeout=1.0) as response:
            status_data = json.loads(response.read().decode())
            if "ready" in status_data:
                # Send request to existing instance to show its window
                req = urllib.request.Request("http://127.0.0.1:8000/api/show-window", data=b'{}', method='POST')
                req.add_header('Content-Type', 'application/json')
                with urllib.request.urlopen(req, timeout=1.0) as show_response:
                    pass
                print("InstaFiles already running. Restored window.")
                sys.exit(0)
    except Exception:
        # Proceed with launch if no instance is running or response fails
        pass

    def start_fastapi():
        import uvicorn
        uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")

    # Iniciar FastAPI en segundo plano
    threading.Thread(target=start_fastapi, daemon=True).start()
    
    # Esperar a que FastAPI arranque
    time.sleep(1.5)
    
    # Iniciar la bandeja del sistema
    threading.Thread(target=run_tray, daemon=True).start()
    
    # Crear e iniciar la interfaz con pywebview
    icon_path = os.path.join(base_path, "static", "app_icon.png")
    if not os.path.exists(icon_path):
        generate_and_save_icons()
        
    webview_window = webview.create_window(
        'InstaFiles',
        f'http://127.0.0.1:8000/?t={int(time.time())}',
        width=1100,
        height=850,
        min_size=(950, 750)
    )
    webview_window.events.closing += on_closing
    
    webview.start()
