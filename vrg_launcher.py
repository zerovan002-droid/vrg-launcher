"""
VRG Launcher — лаунчер мода для Mount & Blade II: Bannerlord.

Мод качается с GitHub (запасной источник — Google Диск), распаковывается лаунчером и ставится в Modules.
Одна кнопка по центру меняется по статусу мода:
  красная «Скачать»  — мода нет в папке игры;
  жёлтая «Обновить»  — в релизе GitHub лежит другая версия;
  серебряная «Играть» — всё актуально, запуск игры через Steam.

Собранный exe при первом запуске открывает окно установки (выбор папки).
"""
import hashlib
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from tkinter import filedialog, messagebox
from tkinter import font as tkfont

try:
    from PIL import Image, ImageTk
    HAVE_PIL = True
except Exception:          # без Pillow кольцо рун будет неподвижным
    HAVE_PIL = False

# ============================ НАСТРОЙКИ ============================
MODS = [          # вкладки лаунчера (первая — основная). tab_w — ширина кнопки-вкладки: 92, 132, 176 или 220
    {"id": "vrg", "tab": "VRG", "tab_w": 92, "title": "VRG MOD", "folder": "VRG_Modpack",
     "sources": [                                        # (ключ, название, ссылка) — по порядку; в режиме «Авто» при сбое берётся следующий
         ("github", "GitHub", "https://github.com/zerovan002-droid/vrg-launcher/releases/download/mod/VRG_Modpack.zip"),
         ("drive", "Google Диск", "https://drive.google.com/file/d/1WV-ua8_z1eDAGIncBkaFU9Nq2bSnsAUx/view?usp=sharing"),
     ]},
    {"id": "ranked", "tab": "Ranked Bannerlord", "tab_w": 176, "title": "RANKED BANNERLORD", "folder": "RankedBannerlord",
     "sources": [
         ("drive", "Google Диск", "https://drive.google.com/file/d/18vnPCHLYZPUMqE0PFvpl4YLZenKp85bO/view?usp=sharing"),
     ]},
]
# folder — имя папки мода в Modules (как в архиве; нужно, только если файлы лежат в ZIP без общей папки)
MOD_NAME, MOD_SOURCES, MOD_FOLDER_NAME = MODS[0]["title"], MODS[0]["sources"], MODS[0]["folder"]   # для совместимости
STEAM_APP_ID = "261550"                                # Bannerlord
GAME_DIR_NAME = "Mount & Blade II Bannerlord"
# ===================================================================

APP_TITLE = "VRG Launcher"
WIN_W, WIN_H = 900, 560
RING_C, RING_DPS = (450, 280), 2.4                     # центр кольца рун; скорость, градусов в секунду

APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CONFIG_PATH = os.path.join(APP_DIR, "launcher_config.json")

INSTALL_EXE_NAME = "VRG_Launcher.exe"
FLAG_NAME = "vrg_installed.flag"
DEFAULT_INSTALL_DIR = os.path.join(os.environ.get("LOCALAPPDATA", APP_DIR), "Programs", APP_TITLE)


def res(name):
    base = getattr(sys, "_MEIPASS", APP_DIR)
    return os.path.join(base, "assets", name)


# ------------------------------------------------------------------ конфиг
def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ------------------------------------------------------------------ поиск игры
def steam_roots():
    roots = []
    try:
        import winreg
        for hive, key, val in [
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
        ]:
            try:
                with winreg.OpenKey(hive, key) as k:
                    roots.append(winreg.QueryValueEx(k, val)[0])
            except OSError:
                pass
    except ImportError:
        pass
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        for sub in (r"Program Files (x86)\Steam", r"Program Files\Steam", "Steam", "SteamLibrary",
                    r"Games\Steam", r"Games\SteamLibrary"):
            path = f"{letter}:\\{sub}"
            if os.path.isdir(path):
                roots.append(path)
    return roots


def find_game_dir():
    """Ищет Bannerlord в реестре, во всех библиотеках Steam и на типичных путях всех дисков."""
    libraries = []
    for root in steam_roots():
        root = os.path.normpath(root)
        libraries.append(root)
        try:
            with open(os.path.join(root, "steamapps", "libraryfolders.vdf"), encoding="utf-8") as f:
                libraries += [p.replace("\\\\", "\\") for p in re.findall(r'"path"\s+"([^"]+)"', f.read())]
        except Exception:
            pass
    seen = set()
    for lib in libraries:
        lib = os.path.normpath(lib)
        if lib.lower() in seen:
            continue
        seen.add(lib.lower())
        game = os.path.join(lib, "steamapps", "common", GAME_DIR_NAME)
        if os.path.isdir(os.path.join(game, "Modules")):
            return game
    return None


# ------------------------------------------------------------------ загрузка мода
def remote_signature(url):
    """Отпечаток файла на сервере без скачивания. Меняется — значит, мод обновили."""
    m = re.match(r"https?://github\.com/([^/]+)/([^/]+)/releases/download/([^/]+)/([^/?#]+)", url)
    if m:
        owner, repo, tag, asset = m.groups()
        asset = urllib.parse.unquote(asset)
        req = urllib.request.Request(f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{tag}",
                                     headers={"User-Agent": "VRG-Launcher", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        for a in data.get("assets", []):
            if a.get("name") == asset:
                return f"{a['id']}:{a['size']}:{a['updated_at']}"
        raise RuntimeError("Файл мода не найден в релизе.")
    req = urllib.request.Request(url, headers={"User-Agent": "VRG-Launcher", "Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        cr = resp.headers.get("Content-Range")
        total = cr.rsplit("/", 1)[1].strip() if cr and "/" in cr else resp.headers.get("Content-Length")
        if not total or total == "*":
            raise RuntimeError("Не удалось узнать размер файла.")
        return f"size:{total}"


class NoSpace(RuntimeError):
    """Не хватает места на диске — другой источник не поможет."""


def valid_sources(mod=None):
    return [(k, n, u) for k, n, u in (mod or MODS[0])["sources"] if u and "ВСТАВЬ" not in u]


def sources(choice="auto", mod=None):
    """Список (название, ссылка). choice: 'auto' — все по порядку, иначе только выбранный источник."""
    allsrc = valid_sources(mod)
    if choice != "auto":
        allsrc = [x for x in allsrc if x[0] == choice]
    return [(n, u) for _, n, u in allsrc]


def normalize_url(url):
    """Ссылку Google Диска вида .../file/d/ID/view превращает в прямую ссылку на скачивание."""
    if "drive.google.com" in url or "drive.usercontent.google.com" in url:
        m = re.search(r"/file/d/([\w-]+)", url) or re.search(r"[?&]id=([\w-]+)", url)
        if m:
            return f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t"
    return url


DOWNLOAD_CONNECTIONS = 6          # сколько параллельных соединений использовать при скачивании
UA = {"User-Agent": "VRG-Launcher"}


def _probe(url):
    """Узнаёт размер файла и умеет ли сервер отдавать части (Range). Возвращает (размер, умеет_ли_части)."""
    req = urllib.request.Request(url, headers={**UA, "Range": "bytes=0-0"})
    try:
        resp = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Не удалось скачать файл (ошибка {e.code}).\nПроверь, что файл есть в релизе и репозиторий публичный.")
    except urllib.error.URLError:
        raise RuntimeError("Нет связи с сервером. Проверь интернет.")
    with resp:
        if "text/html" in resp.headers.get("Content-Type", ""):
            raise RuntimeError("Сервер вернул страницу вместо файла.")
        cr = resp.headers.get("Content-Range")
        if resp.status == 206 and cr and "/" in cr and cr.rsplit("/", 1)[1].strip().isdigit():
            return int(cr.rsplit("/", 1)[1]), True
        return int(resp.headers.get("Content-Length") or 0), False


def _download_single(url, dest, progress):
    req = urllib.request.Request(url, headers=UA)
    try:
        resp = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Не удалось скачать файл (ошибка {e.code}).")
    except urllib.error.URLError:
        raise RuntimeError("Нет связи с сервером. Проверь интернет.")
    with resp:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with open(dest, "wb") as out:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                progress(done, total)
        if total and done != total:
            raise RuntimeError("Скачивание оборвалось, файл получен не полностью.")


def _download_parallel(url, dest, total, progress, n):
    """Качает файл n кусками одновременно; оборвавшийся кусок докачивается с того же места."""
    with open(dest, "wb") as f:
        f.truncate(total)
    seg = -(-total // n)
    ranges = [(i * seg, min(total - 1, (i + 1) * seg - 1)) for i in range(n) if i * seg < total]
    lock = threading.Lock()
    stop = threading.Event()
    state = {"done": 0, "err": None}

    def worker(start, end):
        pos, tries = start, 0
        try:
            with open(dest, "r+b") as f:
                while pos <= end and not stop.is_set():
                    try:
                        req = urllib.request.Request(url, headers={**UA, "Range": f"bytes={pos}-{end}"})
                        with urllib.request.urlopen(req, timeout=30) as r:
                            if r.status != 206:
                                raise RuntimeError("Сервер не поддержал загрузку по частям")
                            f.seek(pos)
                            while pos <= end and not stop.is_set():
                                chunk = r.read(min(512 * 1024, end - pos + 1))
                                if not chunk:
                                    raise OSError("соединение закрыто раньше времени")
                                f.write(chunk)
                                pos += len(chunk)
                                tries = 0
                                with lock:
                                    state["done"] += len(chunk)
                                    d = state["done"]
                                progress(d, total)
                    except Exception as e:
                        if stop.is_set():
                            return
                        tries += 1
                        if tries > 5:
                            raise e
                        time.sleep(min(2 * tries, 8))
        except Exception as e:
            with lock:
                state["err"] = state["err"] or e
            stop.set()

    threads = [threading.Thread(target=worker, args=r, daemon=True) for r in ranges]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if state["err"] is not None:
        raise RuntimeError(f"Скачивание оборвалось: {state['err']}")
    if state["done"] != total:
        raise RuntimeError("Скачивание оборвалось, файл получен не полностью.")


def download_file(url, dest, progress):
    total, ranged = _probe(url)
    if total:
        free = shutil.disk_usage(os.path.dirname(dest)).free
        need = int(total * 2.3)             # архив + распакованное
        if free < need:
            raise NoSpace(f"Недостаточно места на диске: нужно около {need / 2**30:.1f} ГБ, "
                          f"свободно {free / 2**30:.1f} ГБ.")
    if ranged and total > 8 * 1024 * 1024 and DOWNLOAD_CONNECTIONS > 1:
        _download_parallel(url, dest, total, progress, DOWNLOAD_CONNECTIONS)
    else:
        _download_single(url, dest, progress)


def download_with_fallback(srcs, dest, progress, status):
    """Пробует источники по очереди. Возвращает номер сработавшего источника."""
    errors = []
    for idx, (name, url) in enumerate(srcs):
        try:
            status(f"Подключение: {name}…", name)
            download_file(normalize_url(url), dest, progress)
            if not zipfile.is_zipfile(dest):
                raise RuntimeError("Скачанный файл не является ZIP-архивом.")
            return idx
        except NoSpace:
            raise
        except Exception as e:
            errors.append(f"{name}: {str(e).splitlines()[0]}")
            try:
                os.remove(dest)
            except OSError:
                pass
            if idx + 1 < len(srcs):
                status(f"{name} недоступен — пробую {srcs[idx + 1][0]}…", srcs[idx + 1][0])
    raise RuntimeError("Не удалось скачать мод ни из одного источника:\n" + "\n".join(errors))


# ------------------------------------------------------------------ обновление только изменённых файлов
class NoDelta(RuntimeError):
    """Обновление по частям невозможно — нужна полная загрузка."""


CONFIG_DIR_MANIFEST = os.path.join(APP_DIR, "installed_files.json")


def load_manifest(game_dir):
    try:
        with open(CONFIG_DIR_MANIFEST, encoding="utf-8") as f:
            return json.load(f).get(game_dir, {})
    except Exception:
        return {}


def save_manifest(game_dir, manifest):
    try:
        try:
            with open(CONFIG_DIR_MANIFEST, encoding="utf-8") as f:
                allm = json.load(f)
        except Exception:
            allm = {}
        allm[game_dir] = manifest
        with open(CONFIG_DIR_MANIFEST, "w", encoding="utf-8") as f:
            json.dump(allm, f)
    except Exception:
        pass


def map_name(name, flat, folder=None):
    """Имя файла в архиве -> путь относительно Modules (с прямыми слэшами)."""
    return f"{folder or MOD_FOLDER_NAME}/{name}" if flat else name


def crc_of_file(path):
    crc = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            crc = zlib.crc32(b, crc)
    return crc & 0xFFFFFFFF


def _fetch(url, start, end, tries=5):
    """Байты [start, end] включительно, с повторами."""
    last = None
    for t in range(tries):
        try:
            req = urllib.request.Request(url, headers={**UA, "Range": f"bytes={start}-{end}"})
            with urllib.request.urlopen(req, timeout=30) as r:
                if r.status != 206:
                    raise NoDelta("Сервер не поддерживает загрузку по частям")
                data = r.read()
            if len(data) != end - start + 1:
                raise OSError("получено меньше, чем запрошено")
            return data
        except NoDelta:
            raise
        except Exception as e:
            last = e
            time.sleep(min(2 * (t + 1), 8))
    raise RuntimeError(f"Не удалось получить данные с сервера: {last}")


class RemoteFile:
    """Файл на сервере как объект для zipfile: читает только нужные куски (оглавление архива)."""

    def __init__(self, url, size):
        self.url, self.size, self.pos = url, size, 0
        n = min(size, 256 * 1024)
        self.tail_start = size - n
        self.tail = _fetch(url, self.tail_start, size - 1)

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        n = min(n, self.size - self.pos)
        if n <= 0:
            return b""
        s = self.pos
        if s >= self.tail_start:
            data = self.tail[s - self.tail_start:s - self.tail_start + n]
        else:
            data = _fetch(self.url, s, s + n - 1)
        self.pos += len(data)
        return data

    def close(self):
        pass


class _Reader:
    def __init__(self, r):
        self.r = r

    def read(self, n):
        buf = bytearray()
        while len(buf) < n:
            c = self.r.read(n - len(buf))
            if not c:
                raise OSError("соединение закрыто раньше времени")
            buf += c
        return bytes(buf)

    def skip(self, n):
        while n > 0:
            c = self.r.read(min(n, 262144))
            if not c:
                raise OSError("соединение закрыто раньше времени")
            n -= len(c)


def _extract_entry(rd, info, out_path):
    """Читает одну запись zip из потока, распаковывает в out_path, проверяет CRC. Возвращает число прочитанных байт."""
    hdr = rd.read(30)
    if hdr[:4] != b"PK\x03\x04":
        raise RuntimeError("Повреждённая запись в архиве")
    nlen, elen = struct.unpack("<HH", hdr[26:30])
    rd.skip(nlen + elen)
    consumed = 30 + nlen + elen
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    crc = size = 0
    remaining = info.compress_size
    dec = zlib.decompressobj(-15) if info.compress_type == 8 else None
    with open(out_path, "wb") as out:
        while remaining > 0:
            chunk = rd.read(min(256 * 1024, remaining))
            remaining -= len(chunk)
            consumed += len(chunk)
            data = dec.decompress(chunk) if dec else chunk
            if data:
                out.write(data)
                crc = zlib.crc32(data, crc)
                size += len(data)
        if dec:
            data = dec.flush()
            if data:
                out.write(data)
                crc = zlib.crc32(data, crc)
                size += len(data)
    if (crc & 0xFFFFFFFF) != info.CRC or size != info.file_size:
        raise RuntimeError(f"Файл повреждён при загрузке: {info.filename}")
    return consumed


def _run_blocks(url, blocks, ends, stage_dir, flat, progress, n_conn, folder=None):
    total = sum(ends[b[-1].filename] - b[0].header_offset for b in blocks)
    lock, stop = threading.Lock(), threading.Event()
    state = {"done": 0, "err": None}
    todo = list(blocks)

    def add(n):
        with lock:
            state["done"] += n
            d = min(state["done"], total)
        progress(d, total)

    def process(block):
        idx, tries = 0, 0
        while idx < len(block) and not stop.is_set():
            first = block[idx]
            try:
                req = urllib.request.Request(url, headers={**UA, "Range": f"bytes={first.header_offset}-{ends[block[-1].filename] - 1}"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    if r.status != 206:
                        raise NoDelta("Сервер не поддерживает загрузку по частям")
                    rd = _Reader(r)
                    pos = first.header_offset
                    while idx < len(block) and not stop.is_set():
                        info = block[idx]
                        if info.header_offset > pos:
                            rd.skip(info.header_offset - pos)
                            add(info.header_offset - pos)
                        rel = map_name(info.filename, flat, folder)
                        used = _extract_entry(rd, info, os.path.join(stage_dir, *rel.split("/")))
                        add(used)
                        pos = info.header_offset + used
                        idx += 1
                        tries = 0
            except NoDelta:
                raise
            except Exception:
                if stop.is_set():
                    return
                tries += 1
                if tries > 5:
                    raise
                time.sleep(min(2 * tries, 8))

    def worker():
        try:
            while not stop.is_set():
                with lock:
                    if not todo:
                        return
                    block = todo.pop(0)
                process(block)
        except Exception as e:
            with lock:
                state["err"] = state["err"] or e
            stop.set()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, min(n_conn, len(blocks))))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if state["err"] is not None:
        if isinstance(state["err"], (NoDelta, NoSpace)):
            raise state["err"]
        raise RuntimeError(f"Скачивание оборвалось: {state['err']}")


def _delta_from_source(url, modules_dir, stage_dir, manifest_old, progress, status, name, folder=None):
    total, ranged = _probe(url)
    if not ranged or not total:
        raise NoDelta("Сервер не поддерживает загрузку по частям")
    rf = RemoteFile(url, total)
    try:
        zf = zipfile.ZipFile(rf)
    except Exception as e:
        raise NoDelta(f"Не удалось прочитать оглавление архива: {e}")
    infos = [i for i in zf.infolist() if not i.filename.endswith("/") and not i.filename.startswith(("__MACOSX", "."))]
    if not infos:
        raise NoDelta("Пустой архив")
    flat = any(i.filename == "SubModule.xml" for i in infos)
    ordered = sorted(zf.infolist(), key=lambda i: i.header_offset)
    ends = {}
    for k, i in enumerate(ordered):
        ends[i.filename] = ordered[k + 1].header_offset if k + 1 < len(ordered) else zf.start_dir
    root = os.path.abspath(modules_dir)

    status(f"Сравнение файлов ({name})…", name)
    need, new_manifest = [], {}
    for i in infos:
        if (i.flag_bits & 1) or i.compress_type not in (0, 8):
            raise NoDelta("В архиве есть зашифрованные или нестандартно сжатые файлы")
        rel = map_name(i.filename, flat, folder)
        local = os.path.abspath(os.path.join(modules_dir, *rel.split("/")))
        if not local.startswith(root + os.sep):
            raise RuntimeError("Небезопасный путь в архиве: " + i.filename)
        ok = False
        try:
            st = os.stat(local)
            if st.st_size == i.file_size:
                rec = manifest_old.get(rel)
                lcrc = rec[0] if rec and rec[1] == st.st_size and rec[2] == st.st_mtime_ns else crc_of_file(local)
                ok = lcrc == i.CRC
        except OSError:
            ok = False
        if not ok:
            need.append(i)
        new_manifest[rel] = None            # заполним после установки
    need_bytes = sum(ends[i.filename] - i.header_offset for i in need)
    if need_bytes > 0.7 * total:
        raise NoDelta("Изменилось слишком много — быстрее скачать архив целиком")
    free = shutil.disk_usage(modules_dir).free
    if free < sum(i.file_size for i in need) * 1.1 + 50 * 1024 * 1024:
        raise NoSpace("Недостаточно места на диске для обновления.")

    if need:
        need.sort(key=lambda i: i.header_offset)
        blocks, cur = [], []
        for i in need:
            if cur and i.header_offset - ends[cur[-1].filename] <= 512 * 1024 and ends[i.filename] - cur[0].header_offset <= 64 * 1024 * 1024:
                cur.append(i)
            else:
                if cur:
                    blocks.append(cur)
                cur = [i]
        blocks.append(cur)
        status(f"Обновление: {len(need)} файл(ов), {need_bytes / 1048576:.1f} МБ ({name})…", name)
        _run_blocks(url, blocks, ends, stage_dir, flat, progress, DOWNLOAD_CONNECTIONS, folder)

    # применяем: переносим готовые файлы на место
    for i in need:
        rel = map_name(i.filename, flat, folder)
        dst = os.path.join(modules_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            os.replace(os.path.join(stage_dir, *rel.split("/")), dst)
        except PermissionError:
            raise RuntimeError(f"Не удалось заменить файл {rel}.\nЗакрой игру и её лаунчер и повтори.")
    # удаляем то, что лаунчер ставил раньше, а в новой версии убрали
    removed = 0
    for rel in manifest_old:
        if rel not in new_manifest:
            try:
                os.remove(os.path.join(modules_dir, *rel.split("/")))
                removed += 1
                d = os.path.dirname(os.path.join(modules_dir, *rel.split("/")))
                while os.path.abspath(d) != root:
                    os.rmdir(d)
                    d = os.path.dirname(d)
            except OSError:
                pass
    for i in infos:
        rel = map_name(i.filename, flat, folder)
        try:
            st = os.stat(os.path.join(modules_dir, *rel.split("/")))
            new_manifest[rel] = [i.CRC, st.st_size, st.st_mtime_ns]
        except OSError:
            new_manifest.pop(rel, None)
    names = sorted({rel.split("/")[0] for rel in new_manifest})
    return {"changed": len(need), "bytes": need_bytes, "removed": removed, "names": names, "manifest": new_manifest}


def delta_update(srcs, modules_dir, stage_dir, manifest_old, progress, status, folder=None):
    """Пробует обновить мод по частям с каждого источника по очереди. Возвращает (результат, номер источника)."""
    last = None
    for idx, (name, url) in enumerate(srcs):
        try:
            shutil.rmtree(stage_dir, ignore_errors=True)
            os.makedirs(stage_dir)
            return _delta_from_source(normalize_url(url), modules_dir, stage_dir, manifest_old, progress, status, name, folder), idx
        except NoSpace:
            raise
        except Exception as e:
            last = e
    raise NoDelta(str(last) if last else "нет источников")


def record_manifest_from_zip(zip_path, modules_dir, folder=None):
    """После полной установки запоминает контрольные суммы файлов — для быстрого сравнения при обновлениях."""
    manifest = {}
    with zipfile.ZipFile(zip_path) as z:
        infos = [i for i in z.infolist() if not i.filename.endswith("/") and not i.filename.startswith(("__MACOSX", "."))]
        flat = any(i.filename == "SubModule.xml" for i in infos)
        for i in infos:
            rel = map_name(i.filename, flat, folder)
            try:
                st = os.stat(os.path.join(modules_dir, *rel.split("/")))
                manifest[rel] = [i.CRC, st.st_size, st.st_mtime_ns]
            except OSError:
                pass
    return manifest


def safe_extract(zip_path, target, progress=None):
    if not zipfile.is_zipfile(zip_path):
        raise RuntimeError("Скачанный файл не является ZIP-архивом (похоже на RAR или 7z).\n"
                           "Перепакуй мод в формат .zip и загрузи в релиз заново.")
    target = os.path.abspath(target)
    with zipfile.ZipFile(zip_path) as z:
        infos = z.infolist()
        for i in infos:
            dest = os.path.abspath(os.path.join(target, i.filename))
            if not dest.startswith(target + os.sep) and dest != target:
                raise RuntimeError("Небезопасный путь в архиве: " + i.filename)
        total = sum(i.file_size for i in infos) or 1
        done, last = 0, -1
        for i in infos:
            z.extract(i, target)
            done += i.file_size
            step = int(done * 200 / total)
            if progress and step != last:
                last = step
                progress(done / total)


def install_mod(extracted, modules_dir, folder=None):
    """Переносит папки модулей из распакованного архива в Modules. Возвращает их имена."""
    os.makedirs(modules_dir, exist_ok=True)
    if os.path.isfile(os.path.join(extracted, "SubModule.xml")):
        items = [(extracted, folder or MOD_FOLDER_NAME)]
    else:
        items = [(os.path.join(extracted, d), d) for d in sorted(os.listdir(extracted))
                 if os.path.isdir(os.path.join(extracted, d)) and not d.startswith(("__MACOSX", "."))]
    if not items:
        raise RuntimeError("В архиве не найдено папок с модом.")
    names = []
    for src, name in items:
        dst = os.path.join(modules_dir, name)
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        shutil.move(src, dst)
        names.append(name)
    return names


def decide_state(has_game, installed, saved_sig, remote_sig, checking):
    """missing — Скачать, update — Обновить, ready — Играть, checking — проверка."""
    if not has_game or not installed:
        return "missing"
    if checking:
        return "checking"
    if remote_sig is None:              # нет связи — не мешаем играть
        return "ready"
    return "ready" if saved_sig == remote_sig else "update"


# ------------------------------------------------------------------ установка самого лаунчера
def saved_install_dir():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\VRG Launcher") as k:
            return winreg.QueryValueEx(k, "InstallDir")[0]
    except Exception:
        return None


def save_install_dir(path):
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\VRG Launcher") as k:
            winreg.SetValueEx(k, "InstallDir", 0, winreg.REG_SZ, path)
    except Exception:
        pass


def make_shortcuts(target, workdir, desktop=True, startmenu=True):
    dirs = []
    if desktop:
        dirs.append("[Environment]::GetFolderPath('Desktop')")
    if startmenu:
        dirs.append("(Join-Path $env:APPDATA 'Microsoft\\Windows\\Start Menu\\Programs')")
    if not dirs:
        return

    def q(s):
        return s.replace("'", "''")

    ps = ("$w=New-Object -ComObject WScript.Shell;$dirs=@(" + ",".join(dirs) + ");"
          "foreach($p in $dirs){$s=$w.CreateShortcut((Join-Path $p '" + APP_TITLE + ".lnk'));"
          f"$s.TargetPath='{q(target)}';$s.WorkingDirectory='{q(workdir)}';"
          f"$s.IconLocation='{q(target)},0';$s.Save()}}")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], creationflags=0x08000000, check=False)


# ------------------------------------------------------------------ самообновление лаунчера
UPDATE_REPO = "zerovan002-droid/vrg-launcher"       # репозиторий, где лежат релизы лаунчера
UPDATE_ASSET = "VRG_Launcher.exe"
# Запасной источник для обновлений лаунчера (для тех, у кого не открывается GitHub): два файла на Google Диске.
UPDATE_DRIVE_EXE = "ВСТАВЬ_ССЫЛКУ_НА_VRG_Launcher.exe_НА_ДИСКЕ"      # сам exe
UPDATE_DRIVE_INFO = "ВСТАВЬ_ССЫЛКУ_НА_launcher.json_НА_ДИСКЕ"        # маленький файл {"version": "v1.9", "sha256": "..."}


def read_app_version():
    """Версия вшивается в exe при сборке из тега релиза (v1.8). В разработке — 'dev'."""
    try:
        with open(res("version.txt"), encoding="utf-8") as f:
            return f.read().strip() or "dev"
    except Exception:
        return "dev"


APP_VERSION = read_app_version()


def is_release_version(tag):
    return bool(re.match(r"^v?\d+(\.\d+)*$", (tag or "").strip()))


def version_tuple(tag):
    return tuple(int(n) for n in re.findall(r"\d+", tag or ""))


def _github_offer():
    req = urllib.request.Request(f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest",
                                 headers={"User-Agent": "VRG-Launcher", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.loads(r.read().decode("utf-8"))
    for a in data.get("assets", []):
        if a.get("name") == UPDATE_ASSET:
            dg = a.get("digest") or ""
            return {"tag": data.get("tag_name", ""), "name": "GitHub", "url": a["browser_download_url"],
                    "sha": dg.split(":", 1)[1] if dg.startswith("sha256:") else None}
    return None


def _drive_offer():
    if "ВСТАВЬ" in UPDATE_DRIVE_EXE or "ВСТАВЬ" in UPDATE_DRIVE_INFO:
        return None
    req = urllib.request.Request(normalize_url(UPDATE_DRIVE_INFO), headers={"User-Agent": "VRG-Launcher"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.loads(r.read(1_000_000).decode("utf-8-sig"))
    return {"tag": data.get("version", ""), "name": "Google Диск", "url": normalize_url(UPDATE_DRIVE_EXE),
            "sha": data.get("sha256")}


def check_launcher_update(current=None, force=False, choice="auto"):
    """Ищет новую версию лаунчера на GitHub и/или на Google Диске.
    Возвращает {'tag': ..., 'candidates': [(источник, ссылка, sha256 или None), ...]} или None."""
    current = current or APP_VERSION
    if not force and (not getattr(sys, "frozen", False) or not is_release_version(current)):
        return None
    order = {"github": ["github"], "drive": ["drive"]}.get(choice, ["github", "drive"])
    offers = []
    for key in order:
        try:
            o = _github_offer() if key == "github" else _drive_offer()
        except Exception:
            o = None
        if o and is_release_version(o["tag"]):
            offers.append(o)
    if not offers:
        return None
    best = max(version_tuple(o["tag"]) for o in offers)
    if best <= version_tuple(current):
        return None
    cands = [o for o in offers if version_tuple(o["tag"]) == best]
    return {"tag": cands[0]["tag"], "candidates": [(o["name"], o["url"], o["sha"]) for o in cands]}


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def apply_launcher_update(exe_path, new_path):
    """Работающий exe нельзя перезаписать, но можно переименовать: старый уходит в .old, новый встаёт на его место."""
    old = exe_path + ".old"
    try:
        os.remove(old)
    except OSError:
        pass
    os.replace(exe_path, old)
    try:
        os.replace(new_path, exe_path)
    except Exception:
        os.replace(old, exe_path)
        raise


def spawn_self(path):
    """Запускает exe как новый независимый процесс (для PyInstaller нужно сбросить переменные окружения родителя)."""
    env = dict(os.environ)
    for k in ("_MEIPASS2", "_PYI_APPLICATION_HOME_DIR", "_PYI_ARCHIVE_FILE", "_PYI_PARENT_PROCESS_LEVEL"):
        env.pop(k, None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    flags = 0x00000008 | 0x00000200            # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([path], cwd=os.path.dirname(path), env=env, creationflags=flags)


def pick_font(root):
    fams = set(tkfont.families(root))
    for f in ("Bahnschrift SemiCondensed", "Bahnschrift", "Segoe UI Semibold", "Georgia"):
        if f in fams:
            return f
    return "Arial"


# ------------------------------------------------------------------ кнопки
TXT_NORMAL, TXT_HOVER, TXT_OFF = "#e9eff6", "#ffffff", "#6d7a80"


class RectButton:
    """Прямоугольная кнопка из картинок. sets[ключ][состояние] -> PhotoImage."""

    def __init__(self, cv, x, y, sets, key, text, font, command, text_dx=0):
        self.cv, self.cmd, self.sets, self.key = cv, command, sets, key
        first = sets[key]["normal"]
        self.w, self.h = first.width(), first.height()
        self.box = (x - self.w // 2, y - self.h // 2, x + self.w // 2, y + self.h // 2)
        self.hover = self.pressed = False
        self.enabled = True
        self.img_id = cv.create_image(x, y, image=first)
        b = self.box
        self.fx0, self.fx1 = b[0] + 9, b[2] - 9
        self.fill_id = cv.create_rectangle(self.fx0, b[1] + 9, self.fx0, b[3] - 9, fill="#b3322e",
                                           outline="", state="hidden")
        self.sh_id = cv.create_text(x + text_dx + 1, y + 2, text=text, fill="#020a0c", font=font)
        self.tx_id = cv.create_text(x + text_dx, y, text=text, fill=TXT_NORMAL, font=font)

    def contains(self, px, py):
        b = self.box
        return b[0] <= px <= b[2] and b[1] <= py <= b[3]

    def set_text(self, text):
        self.cv.itemconfig(self.sh_id, text=text)
        self.cv.itemconfig(self.tx_id, text=text)

    def set_key(self, key, text=None):
        self.key = key
        if text is not None:
            self.set_text(text)
        self.refresh()

    def set_progress(self, frac, color=None):
        if frac is None:
            self.cv.itemconfig(self.fill_id, state="hidden")
            return
        x1 = self.fx0 + (self.fx1 - self.fx0) * max(0.0, min(1.0, frac))
        self.cv.coords(self.fill_id, self.fx0, self.box[1] + 9, x1, self.box[3] - 9)
        self.cv.itemconfig(self.fill_id, state="normal", **({"fill": color} if color else {}))

    def set_enabled(self, value):
        self.enabled = value
        self.refresh()

    def refresh(self):
        if not self.enabled:
            st = "disabled"
        elif self.pressed:
            st = "pressed"
        elif self.hover:
            st = "hover"
        else:
            st = "normal"
        self.cv.itemconfig(self.img_id, image=self.sets[self.key][st])
        normal = "#8fa3b4" if self.key == "off" else TXT_NORMAL          # неактивные вкладки — приглушённый текст
        self.cv.itemconfig(self.tx_id, fill={"disabled": TXT_OFF, "hover": TXT_HOVER}.get(st, normal))


def wire_buttons(cv, buttons):
    def motion(e):
        any_hover = False
        for b in buttons:
            h = b.contains(e.x, e.y)
            if h != b.hover:
                b.hover = h
                b.refresh()
            any_hover = any_hover or (h and b.enabled)
        cv.config(cursor="hand2" if any_hover else "")

    def leave(_):
        for b in buttons:
            b.hover = b.pressed = False
            b.refresh()

    def press(e):
        for b in buttons:
            if b.enabled and b.contains(e.x, e.y):
                b.pressed = True
                b.refresh()

    def release(e):
        for b in buttons:
            was = b.pressed
            b.pressed = False
            b.refresh()
            if was and b.enabled and b.contains(e.x, e.y):
                b.cmd()

    cv.bind("<Motion>", motion)
    cv.bind("<Leave>", leave)
    cv.bind("<ButtonPress-1>", press)
    cv.bind("<ButtonRelease-1>", release)


def load_sets(prefix, keys, states=("normal", "hover", "pressed", "disabled")):
    return {k: {st: tk.PhotoImage(file=res(f"{prefix.format(k=k)}_{st}.png")) for st in states} for k in keys}


# ------------------------------------------------------------------ окно установки
class InstallerWindow(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE + " — установка")
        self.resizable(False, False)
        self.result = "cancel"
        w, h = 640, 420
        self.geometry(f"{w}x{h}+{(self.winfo_screenwidth() - w) // 2}+{(self.winfo_screenheight() - h) // 2}")
        try:
            self._ic = tk.PhotoImage(file=res("icon.png"))
            self.iconphoto(True, self._ic)
        except Exception:
            pass
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        fam = pick_font(self)

        cv = self.cv = tk.Canvas(self, width=w, height=h, highlightthickness=0, bd=0)
        cv.pack()
        self._bg = tk.PhotoImage(file=res("inst_bg.png"))
        self._shield = tk.PhotoImage(file=res("shield.png")).subsample(2, 2)
        cv.create_image(0, 0, image=self._bg, anchor="nw")
        cv.create_image(80, 66, image=self._shield)
        cv.create_text(152, 52, text=APP_TITLE, anchor="w", fill="#050d0f", font=(fam, 28, "bold"))
        cv.create_text(150, 50, text=APP_TITLE, anchor="w", fill="#cfd9e4", font=(fam, 28, "bold"))
        cv.create_text(150, 88, text="Установка лаунчера", anchor="w", fill="#9aabbd", font=(fam, 14))

        cv.create_rectangle(30, 126, 612, 292, fill="#071a20", outline="#2a6a70")
        cv.create_text(48, 138, text="Папка установки:", anchor="nw", fill="#9aabbd", font=(fam, 12))
        self.path_var = tk.StringVar(value=saved_install_dir() or DEFAULT_INSTALL_DIR)
        self.entry = tk.Entry(self, textvariable=self.path_var, bg="#0b252c", fg="#dfe8f0", insertbackground="#dfe8f0",
                              relief="flat", font=(fam, 11), highlightthickness=1,
                              highlightbackground="#2a6a70", highlightcolor="#7fb0c4")
        cv.create_window(48, 164, window=self.entry, anchor="nw", width=396, height=30)

        self.bar_bg = cv.create_rectangle(48, 252, 594, 260, outline="#2a6a70", fill="#06141a")
        self.bar = cv.create_rectangle(49, 253, 49, 259, outline="", fill="#9fb4cc", state="hidden")

        sets = {"s": {st: tk.PhotoImage(file=res(f"sbtn_{st}.png")) for st in ("normal", "hover", "pressed", "disabled")}}
        self._sets = sets
        f = (fam, 12, "bold")
        self.b_browse = RectButton(cv, 530, 179, sets, "s", "Обзор…", f, self.browse)
        self.b_install = RectButton(cv, 320, 346, sets, "s", "Установить", f, self.install)
        self.buttons = [self.b_browse, self.b_install]
        wire_buttons(cv, self.buttons)

    def browse(self):
        d = filedialog.askdirectory(title="Куда установить лаунчер", initialdir=os.path.dirname(self.path_var.get()) or "C:/")
        if d:
            d = os.path.normpath(d)
            self.path_var.set(d if os.path.basename(d).lower() == APP_TITLE.lower() else os.path.join(d, APP_TITLE))

    def _progress(self, frac):
        self.cv.itemconfig(self.bar, state="normal")
        self.cv.coords(self.bar, 49, 253, 49 + 544 * frac, 259)
        self.update_idletasks()

    def install(self):
        target = os.path.normpath(self.path_var.get().strip().strip('"'))
        if not target or target == ".":
            messagebox.showerror("Ошибка", "Укажи папку установки.")
            return
        for b in self.buttons:
            b.set_enabled(False)
        exe_src = os.path.abspath(sys.executable)
        exe_dst = os.path.join(target, INSTALL_EXE_NAME)
        try:
            os.makedirs(target, exist_ok=True)
            if os.path.normcase(exe_src) != os.path.normcase(exe_dst):
                total, done = os.path.getsize(exe_src), 0
                with open(exe_src, "rb") as fi, open(exe_dst, "wb") as fo:
                    while True:
                        chunk = fi.read(512 * 1024)
                        if not chunk:
                            break
                        fo.write(chunk)
                        done += len(chunk)
                        self._progress(done / total)
            with open(os.path.join(target, FLAG_NAME), "w", encoding="utf-8") as f:
                f.write("installed")
            make_shortcuts(exe_dst, target, True, True)
            save_install_dir(target)
        except PermissionError:
            messagebox.showerror("Ошибка", "Нет прав на запись в эту папку или лаунчер уже запущен оттуда.\n"
                                           "Выбери другую папку.")
            for b in self.buttons:
                b.set_enabled(True)
            return
        except Exception as e:
            messagebox.showerror("Ошибка установки", str(e))
            for b in self.buttons:
                b.set_enabled(True)
            return
        try:
            spawn_self(exe_dst)
        except Exception as e:
            messagebox.showerror("Ошибка", f"Лаунчер установлен в {target}, но запустить его не удалось: {e}")
        self.result = "installed"
        self.destroy()


# ------------------------------------------------------------------ главное окно
THEME = {"missing": ("red", "Скачать"), "update": ("yellow", "Обновить"),
         "ready": ("silver", "Играть"), "checking": ("silver", "Проверка…")}
PROGRESS_COLOR = {"red": "#b3322e", "yellow": "#c79a2a", "silver": "#8fa6c0"}


class Launcher(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(MODS[0]["title"] + " — " + APP_TITLE)
        self.resizable(False, False)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{WIN_W}x{WIN_H}+{(sw - WIN_W) // 2}+{(sh - WIN_H) // 2}")
        try:
            self._icon = tk.PhotoImage(file=res("icon.png"))
            self.iconphoto(True, self._icon)
        except Exception:
            pass

        self.cfg = load_config()
        self.game_dir = self.cfg.get("game_dir") or find_game_dir()
        if self.game_dir and os.path.isdir(self.game_dir):
            self.cfg["game_dir"] = self.game_dir
            save_config(self.cfg)
        else:
            self.game_dir = None
        self.busy = self.checking = False
        self._hist = []
        self.mod = MODS[0]
        self.sig_cache, self.checking_ids = {}, set()
        self.source_choice = self.load_source_choice()
        self.remote_sig = None
        self.state = "missing"

        cv = self.cv = tk.Canvas(self, width=WIN_W, height=WIN_H, highlightthickness=0, bd=0)
        cv.pack()
        self._bg = tk.PhotoImage(file=res("bg.png"))
        self._shield = tk.PhotoImage(file=res("shield.png"))
        cv.create_image(0, 0, image=self._bg, anchor="nw")
        self.make_ring()
        cv.create_image(775, 420, image=self._shield)

        fam = pick_font(self)
        self._fam = fam
        self.title_sh = cv.create_text(452, 227, text="", fill="#050d0f", font=(fam, 38, "bold"))
        self.title_tx = cv.create_text(450, 225, text="", fill="#cfd9e4", font=(fam, 38, "bold"))
        self.ver_sh = cv.create_text(451, 266, text="", fill="#050d0f", font=(fam, 15))
        self.ver_tx = cv.create_text(450, 265, text="", fill="#9aabbd", font=(fam, 15))

        self._main_sets = load_sets("btn_{k}", ("red", "yellow", "silver"))
        self._folder_sets = {"f": {st: tk.PhotoImage(file=res(f"folder_{st}.png"))
                                   for st in ("normal", "hover", "pressed", "disabled")}}
        self.main_btn = RectButton(cv, 450, 365, self._main_sets, "red", "Скачать", (fam, 17, "bold"),
                                   self.on_main, text_dx=16)
        self.folder_btn = RectButton(cv, 133, 470, self._folder_sets, "f", "Папка игры", (fam, 12, "bold"),
                                     self.on_folder, text_dx=12)
        self.path_id = cv.create_text(45, 500, anchor="nw", width=335, text="", fill="#8d9fb2", font=(fam, 10))
        self._small_sets = {"s": {st: tk.PhotoImage(file=res(f"sbtn_{st}.png"))
                                  for st in ("normal", "hover", "pressed", "disabled")}}
        self.source_btn = RectButton(cv, 133, 420, self._small_sets, "s", self.source_label(), (fam, 11, "bold"),
                                     self.on_source)
        # вкладки переключения модов (справа сверху)
        self.tab_btns = {}
        x_right = WIN_W - 20
        for m in reversed(MODS):
            w = m.get("tab_w", 132)
            sets = {k: {st: tk.PhotoImage(file=res(f"tab_{w}_{k}_{st}.png"))
                        for st in ("normal", "hover", "pressed", "disabled")} for k in ("on", "off")}
            self.tab_btns[m["id"]] = RectButton(cv, x_right - w // 2, 36, sets, "on" if m is self.mod else "off",
                                                m["tab"], (fam, 11, "bold"), lambda m=m: self.switch_mod(m))
            x_right -= w + 6
        if len(MODS) < 2:
            for b in self.tab_btns.values():
                cv.itemconfig(b.img_id, state="hidden"); cv.itemconfig(b.sh_id, state="hidden"); cv.itemconfig(b.tx_id, state="hidden")
        self.buttons = [self.main_btn, self.folder_btn, self.source_btn] + (list(self.tab_btns.values()) if len(MODS) > 1 else [])
        wire_buttons(cv, self.buttons)
        self.apply_mod_title()

        if APP_VERSION != "dev":
            cv.create_text(450, 551, text=f"Лаунчер {APP_VERSION}", fill="#5d7183", font=(fam, 9))
        self.refresh_state()
        self.start_check()
        self.after(300, self.after_start)

    # ---------- вращающееся кольцо рун ----------
    def make_ring(self):
        cx, cy = RING_C
        self.ring_big = None
        if HAVE_PIL:
            try:
                self.ring_big = Image.open(res("ring2x.png")).convert("RGBA")
                self.ring_size = (self.ring_big.width // 2, self.ring_big.height // 2)
                self.ring_tk = ImageTk.PhotoImage(self.ring_big.resize(self.ring_size, Image.LANCZOS))
                self.cv.create_image(cx, cy, image=self.ring_tk)
                self.ring_angle = 0.0
                self._ring_t = time.monotonic()
                self.spin()
                return
            except Exception:
                self.ring_big = None
        self._ring_static = tk.PhotoImage(file=res("ring.png"))
        self.cv.create_image(cx, cy, image=self._ring_static)

    def spin(self):
        t0 = time.monotonic()
        dt = min(t0 - self._ring_t, 0.25)
        self._ring_t = t0
        self.ring_angle = (self.ring_angle + RING_DPS * dt) % 360
        frame = self.ring_big.rotate(-self.ring_angle, resample=Image.BILINEAR).reduce(2)
        self.ring_tk.paste(frame)
        spent = int((time.monotonic() - t0) * 1000)
        self.after(max(10, 50 - spent), self.spin)

    # ---------- самообновление лаунчера ----------
    def after_start(self):
        prev = self.cfg.get("launcher_version")
        if APP_VERSION != "dev":
            self.cfg["launcher_version"] = APP_VERSION
            save_config(self.cfg)
            if prev and prev != APP_VERSION:
                messagebox.showinfo("Лаунчер обновлён", f"Лаунчер обновлён до версии {APP_VERSION}.")
        def work():
            try:
                info = check_launcher_update(choice=self.source_choice)
            except Exception:
                info = None
            if info and self.cfg.get("update_failed") != info["tag"]:
                self.ui(lambda: self.begin_self_update(info))
        threading.Thread(target=work, daemon=True).start()

    def begin_self_update(self, info):
        tag = info["tag"]
        if self.busy:
            return
        self.busy = True
        for b in self.buttons:
            b.set_enabled(False)
        messagebox.showinfo("Обновление лаунчера", f"Вышла новая версия лаунчера ({tag}).\n"
                                                   "Сейчас она скачается, и лаунчер перезапустится сам.")
        self.verb, self._hist = "Обновление лаунчера", []
        self.progress_color = PROGRESS_COLOR["silver"]
        self.main_btn.set_progress(0, self.progress_color)
        self.main_btn.set_text("Обновление лаунчера…")
        threading.Thread(target=self._self_update_worker, args=(tag, info["candidates"]), daemon=True).start()

    def _self_update_worker(self, tag, candidates):
        exe = os.path.abspath(sys.executable)
        new = exe + ".new"
        err, errors = None, []
        try:
            ok = False
            for name, url, sha in candidates:               # источники по очереди: если один не сработал — следующий
                try:
                    self.cur_source, self._hist = name, []
                    download_file(url, new, self.on_progress)
                    with open(new, "rb") as f:
                        magic = f.read(2)
                    if os.path.getsize(new) < 3_000_000 or magic != b"MZ":
                        raise RuntimeError("Скачанный файл повреждён.")
                    if sha and sha256_of(new).lower() != sha.lower():
                        raise RuntimeError("Контрольная сумма не совпала.")
                    ok = True
                    break
                except Exception as e:
                    errors.append(f"{name}: {str(e).splitlines()[0]}")
                    try:
                        os.remove(new)
                    except OSError:
                        pass
            if not ok:
                raise RuntimeError("\n".join(errors))
            apply_launcher_update(exe, new)
        except Exception as e:
            err = str(e)
            try:
                os.remove(new)
            except OSError:
                pass

        def done():
            if err is None:
                spawn_self(exe)
                self.destroy()
                sys.exit(0)
            self.busy = False
            self.cfg["update_failed"] = tag            # не мучаем одним и тем же сообщением при каждом запуске
            save_config(self.cfg)
            self.refresh_state()
            messagebox.showwarning("Обновление лаунчера",
                                   f"Не удалось обновить лаунчер автоматически:\n{err}\n\n"
                                   f"Скачай новую версию вручную: https://github.com/{UPDATE_REPO}/releases/latest")
        self.ui(done)

    # ---------- вкладки модов ----------
    def mkey(self):
        """Ключ записей о моде в настройках: у основного мода — как раньше (совместимость), у остальных с id."""
        return self.game_dir if self.mod is MODS[0] else f"{self.game_dir}::{self.mod['id']}"

    def apply_mod_title(self):
        t = self.mod["title"]
        size = 38 if len(t) <= 9 else 28
        try:                                    # подбираем размер, чтобы название поместилось внутри кольца рун
            size = 38
            f = tkfont.Font(root=self, family=self._fam, size=size, weight="bold")
            while size > 14 and f.measure(t) > 330:
                size -= 2
                f.configure(size=size)
        except Exception:
            pass
        for i in (self.title_sh, self.title_tx):
            self.cv.itemconfig(i, text=t, font=(self._fam, size, "bold"))
        self.title(f"{t} — {APP_TITLE}")

    def switch_mod(self, m):
        if self.busy or m is self.mod:
            return
        self.mod = m
        for mid, b in self.tab_btns.items():
            b.set_key("on" if mid == m["id"] else "off")
        self.source_choice = self.load_source_choice()
        self.remote_sig = self.sig_cache.get(m["id"])
        self.apply_mod_title()
        self.source_btn.set_text(self.source_label())
        self.refresh_state()
        if m["id"] not in self.sig_cache and m["id"] not in self.checking_ids:
            self.start_check()

    # ---------- выбор источника ----------
    SOURCE_TITLES = {"auto": "Авто", "github": "GitHub", "drive": "Диск"}

    def load_source_choice(self):
        by = self.cfg.get("source_by_mod", {})
        ch = by.get(self.mod["id"], self.cfg.get("source", "auto") if self.mod is MODS[0] else "auto")
        return ch if ch == "auto" or sources(ch, self.mod) else "auto"

    def source_label(self):
        keys = [k for k, _, _ in valid_sources(self.mod)]
        eff = keys[0] if len(keys) == 1 else self.source_choice       # единственный источник — его и показываем
        return "Источник: " + self.SOURCE_TITLES.get(eff, "Авто")

    def on_source(self):
        keys = [k for k, _, _ in valid_sources(self.mod)]
        if self.busy or len(keys) < 2:
            return
        order = ["auto"] + keys
        self.source_choice = order[(order.index(self.source_choice) + 1) % len(order)] if self.source_choice in order else "auto"
        self.cfg.setdefault("source_by_mod", {})[self.mod["id"]] = self.source_choice
        if self.mod is MODS[0]:
            self.cfg["source"] = self.source_choice
        save_config(self.cfg)
        self.source_btn.set_text(self.source_label())
        self.sig_cache.pop(self.mod["id"], None)
        self.remote_sig = None
        self.start_check()

    # ---------- состояние мода ----------
    def modules_dir(self):
        return os.path.join(self.game_dir, "Modules") if self.game_dir else None

    def installed_modules(self):
        """Имена установленных папок мода; пусто — мод не установлен или повреждён."""
        md = self.modules_dir()
        if not md:
            return []

        names = self.cfg.get("modules", {}).get(self.mkey(), [])
        if names:                                   # ставили лаунчером: достаточно, что папки на месте
            return list(names) if all(os.path.isdir(os.path.join(md, n)) for n in names) else []
        # ставили вручную: ищем по SubModule.xml
        folder = self.mod["folder"]
        return [folder] if os.path.isfile(os.path.join(md, folder, "SubModule.xml")) else []

    def installed_version(self):
        """None — мода нет; строка — версия из SubModule.xml (или '?')."""
        mods = self.installed_modules()
        if not mods:
            return None
        main = self.mod["folder"] if self.mod["folder"] in mods else mods[0]
        try:
            with open(os.path.join(self.modules_dir(), main, "SubModule.xml"), encoding="utf-8-sig", errors="ignore") as f:
                m = re.search(r'<Version\s+value="([^"]+)"', f.read())
            return m.group(1) if m else "?"
        except Exception:
            return "?"

    def set_version_text(self, text):
        self.cv.itemconfig(self.ver_sh, text=text)
        self.cv.itemconfig(self.ver_tx, text=text)

    def refresh_state(self):
        if self.busy:
            return
        ver = self.installed_version()
        saved = self.cfg.get("installed", {}).get(self.mkey() if self.game_dir else "")
        self.checking = self.mod["id"] in self.checking_ids
        self.state = decide_state(bool(self.game_dir), ver is not None, saved, self.remote_sig, self.checking)
        theme, label = THEME[self.state]
        self.main_btn.set_key(theme, label)
        self.main_btn.set_progress(None)
        self.main_btn.set_enabled(self.state != "checking")
        self.folder_btn.set_enabled(True)
        self.source_btn.set_enabled(len(valid_sources(self.mod)) > 1)
        for b in self.tab_btns.values():
            b.set_enabled(True)

        vt = f"Версия {ver}" if ver not in (None, "?") else "Мод установлен"
        if not self.game_dir:
            msg = "Игра не найдена — нажми «Папка игры»"
        elif self.state == "missing":
            msg = "Мод не установлен"
        elif self.state == "checking":
            msg = "Проверка обновлений…"
        elif self.state == "update":
            msg = (vt + " — доступно обновление") if ver not in (None, "?") else "Доступно обновление"
        elif self.remote_sig is None:
            msg = vt + " • нет связи, обновления не проверены"
        else:
            msg = vt + " • актуальная"
        self.set_version_text(msg)

        if self.game_dir:
            self.cv.itemconfig(self.path_id, text="Мод будет установлен в:\n" + self.modules_dir())
        else:
            self.cv.itemconfig(self.path_id, text="Папка игры не выбрана")

    def start_check(self):
        mod, choice = self.mod, self.source_choice
        self.checking_ids.add(mod["id"])
        self.refresh_state()

        def work():
            try:
                sig = remote_signature(normalize_url(sources(choice, mod)[0][1]))
            except Exception:
                sig = None

            def done():
                self.checking_ids.discard(mod["id"])
                self.sig_cache[mod["id"]] = sig
                if self.mod is mod:
                    self.remote_sig = sig
                self.refresh_state()
            self.ui(done)
        threading.Thread(target=work, daemon=True).start()

    # ---------- действия ----------
    def ui(self, fn):
        self.after(0, fn)

    def choose_dir(self):
        d = filedialog.askdirectory(title="Выбери папку «Mount & Blade II Bannerlord»",
                                    initialdir=self.game_dir or "C:/")
        if not d:
            return False
        d = os.path.normpath(d)
        if os.path.basename(d).lower() == "modules":
            d = os.path.dirname(d)
        if not os.path.isdir(os.path.join(d, "Modules")):
            messagebox.showerror("Ошибка", "В этой папке нет подпапки Modules.\n"
                                           "Выбери корневую папку игры (где лежат bin и Modules).")
            return False
        self.game_dir = d
        self.cfg["game_dir"] = d
        save_config(self.cfg)
        return True

    def on_folder(self):
        if self.busy:
            return
        if self.choose_dir():
            self.refresh_state()

    def on_main(self):
        if self.busy:
            return
        if self.state in ("missing", "update"):
            self.on_download()
        elif self.state == "ready":
            self.on_play()

    def on_play(self):
        try:
            os.startfile(f"steam://rungameid/{STEAM_APP_ID}")
        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось запустить Steam: {e}")

    def on_download(self):
        if not self.game_dir and not self.choose_dir():
            return
        self.was_update = self.state == "update"
        self.busy = True
        theme = THEME[self.state][0] if self.state in ("missing", "update") else "red"
        self.progress_color = PROGRESS_COLOR[theme]
        self.main_btn.set_enabled(False)
        self.folder_btn.set_enabled(False)
        self.source_btn.set_enabled(False)
        for b in self.tab_btns.values():
            b.set_enabled(False)
        self.main_btn.set_progress(0, self.progress_color)
        self.main_btn.set_text("Подключение…")
        self.set_version_text("Подключение к серверу…")
        threading.Thread(target=self.worker, daemon=True).start()

    def on_progress(self, done, total):
        now = time.monotonic()
        if now - getattr(self, "_last_ui", 0) < 0.12 and done < total:
            return                          # не засоряем окно слишком частыми обновлениями
        self._last_ui = now
        self.ui(lambda: self._show_progress(done, total, now))

    def _show_progress(self, done, total, now):
        hist = self._hist
        hist.append((now, done))
        while len(hist) > 2 and now - hist[0][0] > 4:
            hist.pop(0)
        speed = (done - hist[0][1]) / (now - hist[0][0]) / 1048576 if now > hist[0][0] else 0
        src = getattr(self, "cur_source", "")
        sp = f" • {speed:.1f} МБ/с" if speed > 0 else ""
        if total:
            self.main_btn.set_progress(done / total, self.progress_color)
            self.main_btn.set_text(f"{getattr(self, 'verb', 'Скачивание')} {int(done * 100 / total)}%")
            self.set_version_text(f"{src}: {done / 1048576:.0f} / {total / 1048576:.0f} МБ{sp}")
        else:
            self.main_btn.set_text("Скачивание…")
            self.set_version_text(f"{src}: {done / 1048576:.0f} МБ{sp}")

    def on_status(self, text, src):
        self.cur_source = src
        self._hist = []

        def upd():
            self.set_version_text(text)
            self.main_btn.set_progress(0, self.progress_color)
            self.main_btn.set_text("Подключение…")
        self.ui(upd)

    def on_extract(self, frac):
        def upd():
            self.main_btn.set_progress(frac, self.progress_color)
            self.main_btn.set_text(f"Распаковка {int(frac * 100)}%")
        self.ui(upd)

    def worker(self):
        mod, key = self.mod, self.mkey()
        tmp = os.path.join(self.game_dir, "Modules", ".vrg_tmp")      # на том же диске, что и игра
        modules_dir = os.path.join(self.game_dir, "Modules")
        error, sig, names, used_name, summary = None, None, [], "", ""
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            os.makedirs(tmp)
            srcs = sources(self.source_choice, mod)
            if not srcs:
                raise RuntimeError("Выбранный источник не настроен. Выбери другой кнопкой «Источник».")
            try:
                sig = remote_signature(normalize_url(srcs[0][1]))
            except Exception:
                sig = None

            result = None
            if getattr(self, "was_update", False) and self.installed_modules():
                self.verb = "Обновление"
                try:                                   # сначала пробуем обновить только изменившиеся файлы
                    result, used = delta_update(srcs, modules_dir, os.path.join(tmp, "delta"),
                                                load_manifest(key), self.on_progress, self.on_status, mod["folder"])
                except NoSpace:
                    raise
                except Exception:
                    result = None
            if result:
                used_name, names = srcs[used][0], result["names"]
                save_manifest(key, result["manifest"])
                if result["changed"] or result["removed"]:
                    summary = f"Обновлено файлов: {result['changed']} ({result['bytes'] / 1048576:.1f} МБ)"
                    if result["removed"]:
                        summary += f", удалено устаревших: {result['removed']}"
                else:
                    summary = "Все файлы уже актуальны."
                if used != 0:
                    sig = None      # обновились с запасного источника — версия не гарантирована
            else:
                self.verb = "Скачивание"
                zip_path = os.path.join(tmp, "mod.zip")
                used = download_with_fallback(srcs, zip_path, self.on_progress, self.on_status)
                used_name = srcs[used][0]
                if used != 0:
                    sig = None
                self.ui(lambda: (self.main_btn.set_text("Распаковка 0%"), self.set_version_text("Распаковка файлов…")))
                extracted = os.path.join(tmp, "x")
                os.makedirs(extracted)
                safe_extract(zip_path, extracted, self.on_extract)
                self.ui(lambda: (self.main_btn.set_text("Установка…"), self.set_version_text("Установка в Modules…")))
                names = install_mod(extracted, modules_dir, mod["folder"])
                try:
                    save_manifest(key, record_manifest_from_zip(zip_path, modules_dir, mod["folder"]))
                except Exception:
                    pass
        except Exception as e:
            error = str(e)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        def done():
            self.busy = False
            if error is None:
                self.cfg.setdefault("modules", {})[key] = names
                if sig:
                    self.cfg.setdefault("installed", {})[key] = sig
                    self.sig_cache[mod["id"]] = sig
                    self.remote_sig = sig
                else:
                    self.cfg.get("installed", {}).pop(key, None)
                save_config(self.cfg)
            self.refresh_state()
            if error:
                messagebox.showerror("Ошибка", error)
            else:
                messagebox.showinfo("Готово", (summary + "\n" if summary else "Мод установлен.\n") +
                                    f"Источник: {used_name}.\nНе забудь включить мод в лаунчере игры.")
        self.ui(done)


def main():
    if getattr(sys, "frozen", False):
        for suffix in (".old", ".new"):                 # хвосты прошлого обновления
            try:
                os.remove(sys.executable + suffix)
            except OSError:
                pass
    if getattr(sys, "frozen", False) and not os.path.exists(os.path.join(APP_DIR, FLAG_NAME)):
        InstallerWindow().mainloop()
        return
    Launcher().mainloop()


if __name__ == "__main__":
    main()
