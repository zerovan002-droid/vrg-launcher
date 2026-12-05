"""
VRG Launcher — лаунчер мода для Mount & Blade II: Bannerlord.

Одна кнопка по центру меняется по статусу мода:
  красная «Скачать»  — мода нет в папке игры;
  жёлтая «Обновить»  — на Google Диске лежит другая версия;
  серебряная «Играть» — всё актуально, запуск игры через Steam.

Собранный exe при первом запуске открывает окно установки (выбор папки).
"""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.request
import zipfile
from tkinter import filedialog, messagebox
from tkinter import font as tkfont

try:
    from PIL import Image, ImageTk
    HAVE_PIL = True
except Exception:          # без Pillow кольцо рун будет неподвижным
    HAVE_PIL = False

# ============================ НАСТРОЙКИ ============================
MOD_NAME = "VRG MOD"                                   # Название над кнопкой
GDRIVE_FILE_ID = "1ioRYxdj99yURFirrU2IqhyWxzARreCF-"   # ID файла (ZIP!) на Google Диске
MOD_FOLDER_NAME = "VrgMod"                             # Папка мода в Modules (как в архиве)
STEAM_APP_ID = "261550"                                # Bannerlord
GAME_DIR_NAME = "Mount & Blade II Bannerlord"
# ===================================================================

APP_TITLE = "VRG Launcher"
WIN_W, WIN_H = 900, 560
RING_C, RING_DPS = (450, 280), 2.4                     # центр кольца рун; скорость, градусов в секунду

APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CONFIG_PATH = os.path.join(APP_DIR, "launcher_config.json")

INSTALL_EXE_NAME = APP_TITLE + ".exe"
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


# ------------------------------------------------------------------ Google Диск
def drive_url(file_id):
    return f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"


def remote_signature(file_id):
    """Размер файла на Диске без скачивания. Меняется размер — значит, мод обновили."""
    req = urllib.request.Request(drive_url(file_id), headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        if "text/html" in resp.headers.get("Content-Type", ""):
            raise RuntimeError("Google Диск вернул страницу вместо файла.")
        total = None
        cr = resp.headers.get("Content-Range")
        if cr and "/" in cr:
            total = cr.rsplit("/", 1)[1].strip()
        if not total or total == "*":
            total = resp.headers.get("Content-Length")
        if not total:
            raise RuntimeError("Не удалось узнать размер файла.")
        return f"size:{total}"


def download_from_gdrive(file_id, dest, progress):
    req = urllib.request.Request(drive_url(file_id), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        if "text/html" in resp.headers.get("Content-Type", ""):
            raise RuntimeError("Google Диск вернул страницу вместо файла.\n"
                               "Проверь ID и доступ: «Все, у кого есть ссылка».")
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with open(dest, "wb") as out:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                progress(done, total)


def safe_extract(zip_path, target):
    if not zipfile.is_zipfile(zip_path):
        raise RuntimeError("Файл на Google Диске не является ZIP-архивом (похоже на RAR или 7z).\n"
                           "Перепакуй мод в формат .zip и загрузи на Диск заново.")
    target = os.path.abspath(target)
    with zipfile.ZipFile(zip_path) as z:
        for member in z.namelist():
            dest = os.path.abspath(os.path.join(target, member))
            if not dest.startswith(target + os.sep) and dest != target:
                raise RuntimeError("Небезопасный путь в архиве: " + member)
        z.extractall(target)


def install_mod(extracted, modules_dir):
    os.makedirs(modules_dir, exist_ok=True)
    if os.path.isfile(os.path.join(extracted, "SubModule.xml")):
        items = [(extracted, MOD_FOLDER_NAME)]
    else:
        items = [(os.path.join(extracted, d), d) for d in os.listdir(extracted)
                 if os.path.isdir(os.path.join(extracted, d))]
    if not items:
        raise RuntimeError("В архиве не найдено папок с модом.")
    for src, name in items:
        dst = os.path.join(modules_dir, name)
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        shutil.copytree(src, dst)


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
        self.cv.itemconfig(self.tx_id, fill={"disabled": TXT_OFF, "hover": TXT_HOVER}.get(st, TXT_NORMAL))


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

        cv.create_rectangle(30, 126, 612, 336, fill="#071a20", outline="#2a6a70")
        cv.create_text(48, 138, text="Папка установки:", anchor="nw", fill="#9aabbd", font=(fam, 12))
        self.path_var = tk.StringVar(value=saved_install_dir() or DEFAULT_INSTALL_DIR)
        self.entry = tk.Entry(self, textvariable=self.path_var, bg="#0b252c", fg="#dfe8f0", insertbackground="#dfe8f0",
                              relief="flat", font=(fam, 11), highlightthickness=1,
                              highlightbackground="#2a6a70", highlightcolor="#7fb0c4")
        cv.create_window(48, 164, window=self.entry, anchor="nw", width=396, height=30)

        self.v_desktop, self.v_start, self.v_run = tk.BooleanVar(value=True), tk.BooleanVar(value=True), tk.BooleanVar(value=True)
        for i, (text, var) in enumerate([("Ярлык на рабочем столе", self.v_desktop),
                                         ("Ярлык в меню «Пуск»", self.v_start),
                                         ("Запустить лаунчер после установки", self.v_run)]):
            cb = tk.Checkbutton(self, text=text, variable=var, bg="#071a20", fg="#c3cfdb", selectcolor="#0b252c",
                                activebackground="#071a20", activeforeground="#ffffff", font=(fam, 11),
                                highlightthickness=0, bd=0)
            cv.create_window(46, 214 + i * 30, window=cb, anchor="nw")

        self.bar_bg = cv.create_rectangle(48, 316, 594, 324, outline="#2a6a70", fill="#06141a")
        self.bar = cv.create_rectangle(49, 317, 49, 323, outline="", fill="#9fb4cc", state="hidden")

        sets = {"s": {st: tk.PhotoImage(file=res(f"sbtn_{st}.png")) for st in ("normal", "hover", "pressed", "disabled")}}
        self._sets = sets
        f = (fam, 12, "bold")
        self.b_browse = RectButton(cv, 530, 179, sets, "s", "Обзор…", f, self.browse)
        self.b_install = RectButton(cv, 200, 376, sets, "s", "Установить", f, self.install)
        self.b_portable = RectButton(cv, 440, 376, sets, "s", "Без установки", f, self.portable)
        self.buttons = [self.b_browse, self.b_install, self.b_portable]
        wire_buttons(cv, self.buttons)

    def browse(self):
        d = filedialog.askdirectory(title="Куда установить лаунчер", initialdir=os.path.dirname(self.path_var.get()) or "C:/")
        if d:
            d = os.path.normpath(d)
            self.path_var.set(d if os.path.basename(d).lower() == APP_TITLE.lower() else os.path.join(d, APP_TITLE))

    def portable(self):
        self.result = "portable"
        self.destroy()

    def _progress(self, frac):
        self.cv.itemconfig(self.bar, state="normal")
        self.cv.coords(self.bar, 49, 317, 49 + 544 * frac, 323)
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
            make_shortcuts(exe_dst, target, self.v_desktop.get(), self.v_start.get())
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
        messagebox.showinfo(APP_TITLE, "Лаунчер установлен в:\n" + target)
        if self.v_run.get():
            try:
                subprocess.Popen([exe_dst], cwd=target, creationflags=0x00000008)
            except Exception as e:
                messagebox.showerror("Ошибка", f"Не удалось запустить лаунчер: {e}")
        self.result = "installed"
        self.destroy()


# ------------------------------------------------------------------ главное окно
THEME = {"missing": ("red", "Скачать"), "update": ("yellow", "Обновить"),
         "ready": ("silver", "Играть"), "checking": ("silver", "Проверка…")}
PROGRESS_COLOR = {"red": "#b3322e", "yellow": "#c79a2a", "silver": "#8fa6c0"}


class Launcher(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(MOD_NAME + " — " + APP_TITLE)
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
        cv.create_text(452, 227, text=MOD_NAME, fill="#050d0f", font=(fam, 38, "bold"))
        cv.create_text(450, 225, text=MOD_NAME, fill="#cfd9e4", font=(fam, 38, "bold"))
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
        self.buttons = [self.main_btn, self.folder_btn]
        wire_buttons(cv, self.buttons)

        self.refresh_state()
        self.start_check()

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

    # ---------- состояние мода ----------
    def mod_path(self):
        return os.path.join(self.game_dir, "Modules", MOD_FOLDER_NAME) if self.game_dir else None

    def installed_version(self):
        """None — мода нет; строка — версия из SubModule.xml (или '?')."""
        p = self.mod_path()
        if not p:
            return None
        xml = os.path.join(p, "SubModule.xml")
        if not os.path.isfile(xml):
            return None
        try:
            with open(xml, encoding="utf-8-sig", errors="ignore") as f:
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
        saved = self.cfg.get("installed", {}).get(self.game_dir or "")
        self.state = decide_state(bool(self.game_dir), ver is not None, saved, self.remote_sig, self.checking)
        theme, label = THEME[self.state]
        self.main_btn.set_key(theme, label)
        self.main_btn.set_progress(None)
        self.main_btn.set_enabled(self.state != "checking")
        self.folder_btn.set_enabled(True)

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
            self.cv.itemconfig(self.path_id, text="Мод будет установлен в:\n" + self.mod_path())
        else:
            self.cv.itemconfig(self.path_id, text="Папка игры не выбрана")

    def start_check(self):
        self.checking = True
        self.refresh_state()

        def work():
            try:
                sig = remote_signature(GDRIVE_FILE_ID)
            except Exception:
                sig = None

            def done():
                self.checking = False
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
        self.busy = True
        theme = THEME[self.state][0] if self.state in ("missing", "update") else "red"
        self.progress_color = PROGRESS_COLOR[theme]
        self.main_btn.set_enabled(False)
        self.folder_btn.set_enabled(False)
        self.main_btn.set_progress(0, self.progress_color)
        self.main_btn.set_text("Подключение…")
        self.set_version_text("Подключение к Google Диску…")
        threading.Thread(target=self.worker, daemon=True).start()

    def on_progress(self, done, total):
        def upd():
            if total:
                self.main_btn.set_progress(done / total, self.progress_color)
                self.main_btn.set_text(f"Скачивание {int(done * 100 / total)}%")
                self.set_version_text(f"{done / 1048576:.1f} / {total / 1048576:.1f} МБ")
            else:
                self.main_btn.set_text("Скачивание…")
                self.set_version_text(f"{done / 1048576:.1f} МБ")
        self.ui(upd)

    def worker(self):
        tmp = tempfile.mkdtemp(prefix="bl_mod_")
        error, sig = None, None
        try:
            zip_path = os.path.join(tmp, "mod.zip")
            download_from_gdrive(GDRIVE_FILE_ID, zip_path, self.on_progress)
            sig = f"size:{os.path.getsize(zip_path)}"
            self.ui(lambda: (self.main_btn.set_text("Установка…"), self.set_version_text("Распаковка и установка…")))
            extracted = os.path.join(tmp, "x")
            os.makedirs(extracted)
            safe_extract(zip_path, extracted)
            install_mod(extracted, os.path.join(self.game_dir, "Modules"))
        except Exception as e:
            error = str(e)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        def done():
            self.busy = False
            if error is None:
                self.cfg.setdefault("installed", {})[self.game_dir] = sig
                save_config(self.cfg)
                self.remote_sig = sig
            self.refresh_state()
            if error:
                messagebox.showerror("Ошибка", error)
            else:
                messagebox.showinfo("Готово", "Мод установлен.\nНе забудь включить его в лаунчере игры.")
        self.ui(done)


def main():
    if getattr(sys, "frozen", False) and not os.path.exists(os.path.join(APP_DIR, FLAG_NAME)):
        inst = InstallerWindow()
        inst.mainloop()
        if inst.result != "portable":
            return
    Launcher().mainloop()


if __name__ == "__main__":
    main()
