import os
import shutil
import subprocess
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext

import psutil

try:
    import winreg  # только для Windows
except ImportError:
    winreg = None

try:
    import keyboard  # pip install keyboard
except ImportError:
    keyboard = None

# ---------- Цвета и настройки ----------
BG = "#1b1d2a"
CARD = "#262a3d"
ACCENT = "#7aa2f7"
TEXT = "#e6e8f2"
MUTED = "#8b91a8"
GREEN = "#9ece6a"
YELLOW = "#e0af68"
RED = "#f7768e"
FONT = "Segoe UI"
HISTORY_LEN = 60
UPDATE_MS = 1000
HOTKEY = "alt+b"

PROTECTED = {
    "system", "system idle process", "registry", "smss.exe", "csrss.exe",
    "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe",
    "explorer.exe", "dwm.exe", "fontdrvhost.exe", "sihost.exe", "taskhostw.exe",
    "launchd", "kernel_task", "init", "systemd",
}

# Стандартные планы электропитания Windows (GUID)
POWER_PLANS = {
    "Энергосбережение": "a1841308-3541-4fab-bc81-f71556f20b4a",
    "Сбалансированный": "381b4222-f694-41f0-9685-ff5bb260df2e",
    "Высокая производительность": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
}

IS_WIN = os.name == "nt"


# ---------- Вспомогательные функции ----------

def format_size(num_bytes):
    for unit in ["Б", "КБ", "МБ", "ГБ"]:
        if num_bytes < 1024:
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024
    return f"{num_bytes:.1f} ТБ"


def format_uptime(seconds):
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    if days:
        return f"{days} д {hours} ч {minutes} мин"
    return f"{hours} ч {minutes} мин"


def get_temp_dirs():
    dirs = {tempfile.gettempdir()}
    if IS_WIN:
        dirs.add(os.path.expandvars(r"%WINDIR%\Temp"))
    return [d for d in dirs if os.path.isdir(d)]


def clean_temp_files():
    """Удаляет временные файлы. Возвращает (количество, освобождено байт)."""
    freed = 0
    deleted = 0
    for folder in get_temp_dirs():
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            try:
                if os.path.isfile(path) or os.path.islink(path):
                    size = os.path.getsize(path)
                    os.remove(path)
                    freed += size
                    deleted += 1
                elif os.path.isdir(path):
                    size = sum(
                        os.path.getsize(os.path.join(dp, f))
                        for dp, _, files in os.walk(path)
                        for f in files
                    )
                    shutil.rmtree(path)
                    freed += size
                    deleted += 1
            except OSError:
                continue
    return deleted, freed


def empty_recycle_bin():
    """Очищает корзину Windows через PowerShell. Возвращает True при успехе."""
    if not IS_WIN:
        return False
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Clear-RecycleBin -Force -ErrorAction SilentlyContinue"],
        capture_output=True, text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return result.returncode == 0


def get_active_power_plan():
    """Возвращает название активного плана электропитания или None."""
    if not IS_WIN:
        return None
    try:
        out = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True,
                             creationflags=subprocess.CREATE_NO_WINDOW).stdout
        guid = out.split(":")[1].split()[0].strip().lower() if ":" in out else ""
        for name, g in POWER_PLANS.items():
            if g == guid:
                return name
        return "Другой план"
    except (OSError, IndexError):
        return None


def set_power_plan(guid):
    """Переключает план электропитания. Возвращает True при успехе."""
    if not IS_WIN:
        return False
    result = subprocess.run(["powercfg", "/setactive", guid],
                            capture_output=True, text=True,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    return result.returncode == 0


def get_startup_items():
    """Записи автозагрузки текущего пользователя."""
    items = []
    if not IS_WIN or winreg is None:
        return items
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ) as key:
            i = 0
            while True:
                try:
                    name, value, _ = winreg.EnumValue(key, i)
                    items.append((name, str(value)))
                    i += 1
                except OSError:
                    break
    except OSError:
        pass
    return items


def remove_startup_item(name):
    """Удаляет запись автозагрузки текущего пользователя."""
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
        winreg.DeleteValue(key, name)


def get_installed_programs():
    """Список установленных программ из реестра Windows."""
    programs = []
    if not IS_WIN or winreg is None:
        return programs
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    seen = set()
    for root, path in roots:
        try:
            with winreg.OpenKey(root, path) as base:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(base, i)
                        i += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(base, sub) as k:
                            def val(n):
                                try:
                                    return str(winreg.QueryValueEx(k, n)[0])
                                except OSError:
                                    return ""
                            name = val("DisplayName")
                            uninstall = val("UninstallString")
                            if not name or not uninstall or name in seen:
                                continue
                            if val("SystemComponent") == "1":
                                continue
                            seen.add(name)
                            programs.append((name, val("DisplayVersion"), val("Publisher"), uninstall))
                    except OSError:
                        continue
        except OSError:
            continue
    programs.sort(key=lambda x: x[0].lower())
    return programs


def get_network_counters():
    c = psutil.net_io_counters()
    return c.bytes_recv, c.bytes_sent


def collect_processes():
    """Список (память, pid, имя), отсортированный по памяти."""
    procs = []
    for p in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            mem = p.info["memory_info"]
            if mem is None:
                continue
            procs.append((mem.rss, p.info["pid"], p.info["name"] or "?"))
        except (psutil.NoSuchProcess, psutil.AccessDenied, AttributeError):
            continue
    procs.sort(reverse=True)
    return procs


def ping_host(host="8.8.8.8"):
    """Пинг в миллисекундах или None."""
    if IS_WIN:
        cmd = ["ping", "-n", "1", "-w", "1500", host]
        flags = subprocess.CREATE_NO_WINDOW
    else:
        cmd = ["ping", "-c", "1", "-W", "1", host]
        flags = 0
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=3,
                             creationflags=flags).stdout
        for token in out.replace("=", " ").split():
            if token.endswith("ms") and token[:-2].isdigit():
                return int(token[:-2])
            if token.lower().startswith("время<") or token.lower().startswith("time<"):
                return int(token.split("<")[1].rstrip("ms"))
    except (subprocess.SubprocessError, OSError, ValueError, IndexError):
        pass
    return None


# ---------- Стили и виджеты ----------

def setup_styles(root):
    style = ttk.Style(root)
    style.theme_use("clam")

    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD)
    style.configure("TLabel", background=BG, foreground=TEXT, font=(FONT, 10))
    style.configure("Title.TLabel", background=BG, foreground=TEXT, font=(FONT, 20, "bold"))
    style.configure("Muted.TLabel", background=BG, foreground=MUTED, font=(FONT, 10))
    style.configure("CardTitle.TLabel", background=CARD, foreground=TEXT, font=(FONT, 12, "bold"))
    style.configure("CardMuted.TLabel", background=CARD, foreground=MUTED, font=(FONT, 10))
    style.configure("CardValue.TLabel", background=CARD, foreground=TEXT, font=(FONT, 11, "bold"))
    style.configure("Big.TLabel", background=CARD, foreground=TEXT, font=(FONT, 28, "bold"))

    style.configure("TNotebook", background=BG, borderwidth=0)
    style.configure("TNotebook.Tab", background=CARD, foreground=MUTED,
                    padding=(18, 8), font=(FONT, 10, "bold"))
    style.map("TNotebook.Tab",
              background=[("selected", ACCENT)],
              foreground=[("selected", BG)])

    style.configure("TButton", background=ACCENT, foreground=BG, borderwidth=0,
                    padding=(14, 8), font=(FONT, 10, "bold"), focuscolor=BG)
    style.map("TButton",
              background=[("active", "#9bb8ff"), ("disabled", CARD)],
              foreground=[("disabled", MUTED)])

    style.configure("Treeview", background=CARD, fieldbackground=CARD,
                    foreground=TEXT, rowheight=26, borderwidth=0)
    style.configure("Treeview.Heading", background=BG, foreground=MUTED,
                    font=(FONT, 10, "bold"), relief="flat")
    style.map("Treeview",
              background=[("selected", ACCENT)],
              foreground=[("selected", BG)])

    style.configure("Vertical.TScrollbar", background=CARD, troughcolor=BG,
                    bordercolor=BG, arrowcolor=MUTED)

    for name, color in (("Green", GREEN), ("Yellow", YELLOW), ("Red", RED)):
        style.configure(f"{name}.Horizontal.TProgressbar", background=color,
                        troughcolor=BG, borderwidth=0, thickness=10)


def bar_style(percent):
    if percent < 60:
        return "Green.Horizontal.TProgressbar"
    if percent < 85:
        return "Yellow.Horizontal.TProgressbar"
    return "Red.Horizontal.TProgressbar"


def set_bar(bar, percent):
    bar["value"] = percent
    bar.configure(style=bar_style(percent))


def make_bar(parent):
    return ttk.Progressbar(parent, maximum=100, style="Green.Horizontal.TProgressbar")


def make_card(parent, title=None):
    card = ttk.Frame(parent, style="Card.TFrame", padding=16)
    if title:
        ttk.Label(card, text=title, style="CardTitle.TLabel").pack(anchor="w")
    return card


def make_table(parent, columns, widths, height=None):
    """Таблица с полосой прокрутки и множественным выделением (Ctrl / Shift + клик)."""
    frame = ttk.Frame(parent, style="Card.TFrame")
    tree = ttk.Treeview(frame, columns=[c[0] for c in columns],
                        show="headings", selectmode="extended",
                        height=height or 10)
    for (cid, title), width in zip(columns, widths):
        tree.heading(cid, text=title)
        tree.column(cid, width=width, anchor="w")
    sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    tree.pack(side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")
    return frame, tree


# ---------- Оверлей (Alt + B) ----------

class Overlay:
    """Окно в левом верхнем углу: CPU, RAM, сеть. Показ и скрытие по Alt + B."""

    def __init__(self, root):
        self.root = root
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-alpha", 0.8)
        self.win.geometry("+10+10")
        self.win.configure(bg=CARD)
        self.visible = False

        self.cpu_var = tk.StringVar(value="CPU: --")
        self.ram_var = tk.StringVar(value="RAM: --")
        self.net_var = tk.StringVar(value="Сеть: --")

        frame = tk.Frame(self.win, bg=CARD, padx=12, pady=8)
        frame.pack()
        for var, color in ((self.cpu_var, TEXT), (self.ram_var, TEXT), (self.net_var, MUTED)):
            tk.Label(frame, textvariable=var, bg=CARD, fg=color,
                     font=(FONT, 10, "bold"), anchor="w").pack(anchor="w")

        for w in (frame, *frame.winfo_children()):
            w.bind("<ButtonPress-1>", self._start_drag)
            w.bind("<B1-Motion>", self._on_drag)

        self._drag_x = self._drag_y = 0
        self.win.withdraw()

    def _start_drag(self, event):
        self._drag_x, self._drag_y = event.x, event.y

    def _on_drag(self, event):
        x = self.win.winfo_x() + event.x - self._drag_x
        y = self.win.winfo_y() + event.y - self._drag_y
        self.win.geometry(f"+{x}+{y}")

    def toggle(self):
        if self.visible:
            self.win.withdraw()
        else:
            self.win.deiconify()
            self.win.attributes("-topmost", True)
        self.visible = not self.visible

    def update_values(self, cpu, ram, net_down, net_up):
        self.cpu_var.set(f"CPU: {cpu:.0f}%")
        self.ram_var.set(f"RAM: {ram:.0f}%")
        self.net_var.set(f"Сеть: ↓ {format_size(net_down)}/с  ↑ {format_size(net_up)}/с")


# ---------- Главное приложение ----------

class SpeedUpApp:
    def __init__(self, root):
        self.root = root
        root.title("Ускорение ПК")
        root.geometry("1000x940")
        root.minsize(850, 800)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.on_exit)
        setup_styles(root)

        self.cpu_history = [0] * HISTORY_LEN
        self.net_prev = get_network_counters()
        self.net_prev_time = time.time()
        self.net_speed = (0, 0)
        self.suspended = {}   # pid -> имя процессов, приостановленных игровым режимом
        self.saved_priorities = {}  # pid -> исходный приоритет (для энергосбережения)
        self.saved_plan = None      # план электропитания до включения энергосбережения

        header = ttk.Frame(root, padding=(20, 16, 20, 4))
        header.pack(fill="x")
        ttk.Label(header, text="Ускорение ПК", style="Title.TLabel").pack(anchor="w")
        ttk.Label(header, text="Мониторинг системы, очистка и управление",
                  style="Muted.TLabel").pack(anchor="w")

        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True, padx=16, pady=(8, 16))

        self.overlay = Overlay(root)

        self.build_overview_tab()
        self.build_cpu_tab()
        self.build_processes_tab()
        self.build_game_tab()
        self.build_power_tab()
        self.build_network_tab()
        self.build_disk_tab()
        self.build_startup_tab()
        self.build_programs_tab()
        self.build_clean_tab()

        self.register_hotkey()

        psutil.cpu_percent(interval=None, percpu=True)
        self.refresh_processes()
        self.refresh_game_list()
        self.refresh_power_list()
        self.refresh_startup()
        self.refresh_programs()
        self.root.after(UPDATE_MS, self.update_stats)

    def on_exit(self):
        # Возвращаем всё, что изменили игровой режим и энергосбережение
        for pid in list(self.suspended):
            try:
                psutil.Process(pid).resume()
            except psutil.Error:
                pass
        self.suspended.clear()
        self.restore_power_saving(silent=True)
        self.root.destroy()

    def register_hotkey(self):
        if keyboard is None:
            self.log("Alt + B недоступна: установите keyboard (py -m pip install keyboard).")
            return
        try:
            keyboard.add_hotkey(HOTKEY, lambda: self.root.after(0, self.overlay.toggle))
            self.log("Оверлей: Alt + B показать или скрыть.")
        except Exception as e:
            self.log(f"Не удалось назначить Alt + B: {e}. Попробуйте запустить от администратора.")

    # ---------- Обзор ----------

    def build_overview_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="  Обзор  ")

        row = ttk.Frame(tab)
        row.pack(fill="both", expand=True)
        row.rowconfigure(0, weight=1)

        self.ov = {}
        cards = (("cpu", "Процессор"), ("mem", "Память"), ("disk", "Диск"))
        for col, (key, title) in enumerate(cards):
            row.columnconfigure(col, weight=1)
            card = make_card(row, title)
            card.grid(row=0, column=col, sticky="nsew", padx=8, pady=8)

            big = tk.StringVar(value="--")
            ttk.Label(card, textvariable=big, style="Big.TLabel").pack(anchor="w", pady=(16, 10))
            bar = make_bar(card)
            bar.pack(fill="x", pady=4)
            detail = tk.StringVar(value="")
            ttk.Label(card, textvariable=detail, style="CardMuted.TLabel").pack(anchor="w", pady=(10, 0))
            self.ov[key] = (big, bar, detail)

        quick = make_card(tab, "Быстрые действия")
        quick.pack(fill="x", padx=8, pady=8)
        ttk.Button(quick, text="Очистить временные файлы",
                   command=self.on_clean).pack(side="left")
        ttk.Button(quick, text="Очистить корзину",
                   command=self.on_empty_bin).pack(side="left", padx=8)
        ttk.Button(quick, text="Проверить диск",
                   command=lambda: self.notebook.select(self.disk_tab)).pack(side="left")
        ttk.Button(quick, text="Показать оверлей (Alt + B)",
                   command=self.overlay.toggle).pack(side="left", padx=8)

    # ---------- Процессор ----------

    def build_cpu_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="  Процессор  ")

        top = ttk.Frame(tab)
        top.pack(fill="both", expand=True)
        top.columnconfigure(0, weight=3)
        top.columnconfigure(1, weight=2)
        top.rowconfigure(0, weight=1)

        graph_card = make_card(top, "Загрузка за последнюю минуту")
        graph_card.grid(row=0, column=0, sticky="nsew", padx=(8, 4), pady=8)
        self.cpu_big = tk.StringVar(value="0%")
        ttk.Label(graph_card, textvariable=self.cpu_big, style="Big.TLabel").pack(anchor="w", pady=(8, 8))
        self.cpu_bar = make_bar(graph_card)
        self.cpu_bar.pack(fill="x", pady=(0, 12))
        self.graph = tk.Canvas(graph_card, bg=CARD, height=170, highlightthickness=0)
        self.graph.pack(fill="both", expand=True)
        self.graph.bind("<Configure>", lambda e: self.draw_graph())

        info_card = make_card(top, "Сведения")
        info_card.grid(row=0, column=1, sticky="nsew", padx=(4, 8), pady=8)

        physical = psutil.cpu_count(logical=False) or "?"
        logical = psutil.cpu_count(logical=True) or "?"
        freq_info = psutil.cpu_freq()
        max_mhz = f"{freq_info.max:.0f} МГц" if freq_info and freq_info.max else "недоступна"

        self.physical_var = tk.StringVar(value=str(physical))
        self.logical_var = tk.StringVar(value=str(logical))
        self.max_freq_var = tk.StringVar(value=max_mhz)
        self.freq_var = tk.StringVar(value="--")
        self.uptime_var = tk.StringVar(value="--")
        self.procs_var = tk.StringVar(value="--")

        items = (
            ("Физические ядра", self.physical_var),
            ("Логические потоки", self.logical_var),
            ("Макс. частота", self.max_freq_var),
            ("Текущая частота", self.freq_var),
            ("Время работы", self.uptime_var),
            ("Запущено процессов", self.procs_var),
        )
        for title, var in items:
            ttk.Label(info_card, text=title, style="CardMuted.TLabel").pack(anchor="w", pady=(12, 0))
            ttk.Label(info_card, textvariable=var, style="CardValue.TLabel").pack(anchor="w")

        cores_card = make_card(tab, "Загрузка по ядрам")
        cores_card.pack(fill="x", padx=8, pady=(0, 8))
        grid = ttk.Frame(cores_card, style="Card.TFrame")
        grid.pack(fill="x")
        count = psutil.cpu_count(logical=True) or 1
        groups = 4 if count > 8 else 2
        self.core_widgets = []
        for i in range(count):
            r, g = divmod(i, groups)
            base = g * 3
            ttk.Label(grid, text=f"Ядро {i + 1}", style="CardMuted.TLabel", width=9).grid(
                row=r, column=base, sticky="w", padx=(0, 6), pady=3)
            bar = make_bar(grid)
            bar.grid(row=r, column=base + 1, sticky="ew", padx=(0, 6), pady=3)
            pct = ttk.Label(grid, text="0%", style="CardValue.TLabel", width=5)
            pct.grid(row=r, column=base + 2, sticky="e", padx=(0, 18), pady=3)
            self.core_widgets.append((bar, pct))
        for g in range(groups):
            grid.columnconfigure(g * 3 + 1, weight=1)

        load_card = make_card(tab, "Самые загруженные процессы")
        load_card.pack(fill="x", padx=8, pady=(0, 8))
        frame, self.cpu_tree = make_table(
            load_card,
            [("pid", "PID"), ("name", "Название"), ("cpu", "Загрузка CPU")],
            [90, 420, 140], height=6)
        frame.pack(fill="x")
        actions = ttk.Frame(load_card, style="Card.TFrame")
        actions.pack(fill="x", pady=(10, 0))
        ttk.Button(actions, text="Снизить приоритет",
                   command=lambda: self.on_lower_priority(self.cpu_tree)).pack(side="left")
        ttk.Button(actions, text="Вернуть приоритет",
                   command=lambda: self.on_restore_priority(self.cpu_tree)).pack(side="left", padx=8)
        ttk.Button(actions, text="Закрыть процесс",
                   command=lambda: self.on_close_process(self.cpu_tree)).pack(side="left")

    def draw_graph(self):
        c = self.graph
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 10 or h < 10:
            return
        for pct in (25, 50, 75):
            y = h - h * pct / 100
            c.create_line(0, y, w, y, fill="#343a55", dash=(2, 4))
        step = w / (HISTORY_LEN - 1)
        points = []
        for i, value in enumerate(self.cpu_history):
            points.extend((i * step, h - h * value / 100))
        c.create_polygon(0, h, *points, w, h, fill="#2c3960", outline="")
        c.create_line(*points, fill=ACCENT, width=2, smooth=True)

    # ---------- Процессы ----------

    def build_processes_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="  Процессы  ")

        toolbar = ttk.Frame(tab)
        toolbar.pack(fill="x", pady=(0, 10), padx=8)
        ttk.Button(toolbar, text="Обновить список", command=self.refresh_processes).pack(side="left")
        ttk.Button(toolbar, text="Закрыть выбранные",
                   command=lambda: self.on_close_process(self.tree)).pack(side="left", padx=8)
        self.proc_count_var = tk.StringVar()
        ttk.Label(toolbar, textvariable=self.proc_count_var, style="Muted.TLabel").pack(side="right")

        frame, self.tree = make_table(
            tab,
            [("pid", "PID"), ("name", "Название"), ("memory", "Память")],
            [90, 480, 140])
        frame.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    def refresh_processes(self, limit=100):
        self.tree.delete(*self.tree.get_children())
        procs = collect_processes()
        for rss, pid, name in procs[:limit]:
            self.tree.insert("", "end", values=(pid, name, format_size(rss)))
        self.proc_count_var.set(f"Всего процессов: {len(procs)}")

    # ---------- Игровой режим ----------

    def build_game_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="  Игровой режим  ")

        info = make_card(tab, "Подготовка к игре")
        info.pack(fill="x", padx=8, pady=8)
        ttk.Label(info,
                  text="1. Выберите игру в списке и нажмите «Сделать игровым»: ей дадут высокий приоритет.\n"
                       "2. Выберите фоновые программы (браузер, мессенджеры, торрент) и нажмите «Приостановить».\n"
                       "3. После игры нажмите «Вернуть все». Программа не изменяет память игры и не вмешивается "
                       "в её работу.",
                  style="CardMuted.TLabel", wraplength=880, justify="left").pack(anchor="w", pady=(6, 12))

        btns = ttk.Frame(info, style="Card.TFrame")
        btns.pack(anchor="w")
        ttk.Button(btns, text="Очистить перед игрой",
                   command=self.on_clean_before_game).pack(side="left")
        ttk.Button(btns, text="Сделать игровым",
                   command=self.on_game_priority).pack(side="left", padx=8)
        ttk.Button(btns, text="Приостановить фоновые",
                   command=self.on_suspend).pack(side="left")
        ttk.Button(btns, text="Вернуть выбранные",
                   command=self.on_resume_selected).pack(side="left", padx=8)
        ttk.Button(btns, text="Вернуть все",
                   command=self.on_resume_all).pack(side="left")

        self.game_status_var = tk.StringVar(value="Приостановлено: 0")
        ttk.Label(info, textvariable=self.game_status_var, style="CardValue.TLabel").pack(anchor="w", pady=(12, 0))

        lst = make_card(tab, "Процессы")
        lst.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        toolbar = ttk.Frame(lst, style="Card.TFrame")
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Button(toolbar, text="Обновить список", command=self.refresh_game_list).pack(side="left")
        self.game_count_var = tk.StringVar()
        ttk.Label(toolbar, textvariable=self.game_count_var, style="CardMuted.TLabel").pack(side="right")

        frame, self.game_tree = make_table(
            lst,
            [("pid", "PID"), ("name", "Название"), ("memory", "Память")],
            [90, 480, 140], height=12)
        frame.pack(fill="both", expand=True)

    def refresh_game_list(self):
        self.game_tree.delete(*self.game_tree.get_children())
        procs = collect_processes()
        for rss, pid, name in procs[:150]:
            self.game_tree.insert("", "end", values=(pid, name, format_size(rss)))
        self.game_count_var.set(f"Всего процессов: {len(procs)}")

    def game_selected(self):
        sel = self.game_tree.selection()
        if not sel:
            messagebox.showinfo("Выбор", "Сначала выберите процессы в списке.")
            return []
        result = []
        for item in sel:
            pid, name = self.game_tree.item(item, "values")[:2]
            pid = int(pid)
            if pid == os.getpid():
                continue
            if str(name).lower() in PROTECTED:
                continue
            result.append((pid, str(name)))
        if not result:
            messagebox.showwarning("Нельзя",
                                   "Выбранные процессы системные или принадлежат этой программе.")
        return result

    def on_game_priority(self):
        for pid, name in self.game_selected():
            try:
                p = psutil.Process(pid)
                if IS_WIN:
                    p.nice(psutil.HIGH_PRIORITY_CLASS)
                else:
                    p.nice(-5)
                self.log(f"«{name}» (PID {pid}) получил высокий приоритет.")
            except psutil.NoSuchProcess:
                self.log(f"Процесс {name} уже не запущен.")
            except psutil.AccessDenied:
                self.log(f"Нет прав для изменения приоритета {name}. Попробуйте от администратора.")

    def on_suspend(self):
        for pid, name in self.game_selected():
            if pid in self.suspended:
                continue
            try:
                psutil.Process(pid).suspend()
                self.suspended[pid] = name
                self.log(f"«{name}» (PID {pid}) приостановлен.")
            except psutil.NoSuchProcess:
                self.log(f"Процесс {name} уже не запущен.")
            except psutil.AccessDenied:
                self.log(f"Нет прав для приостановки {name} (PID {pid}).")
        self.update_suspended_status()

    def on_resume_selected(self):
        for pid, name in self.game_selected():
            if pid not in self.suspended:
                continue
            try:
                psutil.Process(pid).resume()
                self.log(f"«{name}» (PID {pid}) снова работает.")
            except psutil.Error:
                self.log(f"Не удалось вернуть «{name}» (PID {pid}).")
            self.suspended.pop(pid, None)
        self.update_suspended_status()

    def on_resume_all(self):
        if not self.suspended:
            self.log("Нет приостановленных процессов.")
            return
        for pid, name in list(self.suspended.items()):
            try:
                psutil.Process(pid).resume()
                self.log(f"«{name}» (PID {pid}) снова работает.")
            except psutil.Error:
                self.log(f"«{name}» (PID {pid}) уже не запущен.")
        self.suspended.clear()
        self.update_suspended_status()

    def update_suspended_status(self):
        self.game_status_var.set(f"Приостановлено: {len(self.suspended)}")

    def on_clean_before_game(self):
        self.log("Подготовка к игре: очистка временных файлов и корзины...")

        def worker():
            deleted, freed = clean_temp_files()
            ok = empty_recycle_bin()
            self.root.after(0, lambda: self.log(
                f"Готово: удалено объектов {deleted}, освобождено {format_size(freed)}."
                + ("" if ok else " Корзина не очищена.")))

        threading.Thread(target=worker, daemon=True).start()

    # ---------- Энергосбережение ----------

    def build_power_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="  Энергосбережение  ")

        info = make_card(tab, "Режим энергосбережения")
        info.pack(fill="x", padx=8, pady=8)
        ttk.Label(info,
                  text="«Включить экономию» переключает план электропитания на «Энергосбережение» "
                       "и снижает приоритет выбранных фоновых программ. «Вернуть обычный режим» "
                       "восстанавливает прежний план и приоритеты.",
                  style="CardMuted.TLabel", wraplength=880, justify="left").pack(anchor="w", pady=(6, 12))

        self.power_plan_var = tk.StringVar(value="План электропитания: ...")
        ttk.Label(info, textvariable=self.power_plan_var, style="CardValue.TLabel").pack(anchor="w", pady=(0, 12))

        btns = ttk.Frame(info, style="Card.TFrame")
        btns.pack(anchor="w")
        ttk.Button(btns, text="Включить экономию", command=self.on_power_save).pack(side="left")
        ttk.Button(btns, text="Вернуть обычный режим",
                   command=self.restore_power_saving).pack(side="left", padx=8)
        ttk.Button(btns, text="Высокая производительность",
                   command=lambda: self.switch_plan("Высокая производительность")).pack(side="left")
        ttk.Button(btns, text="Сбалансированный",
                   command=lambda: self.switch_plan("Сбалансированный")).pack(side="left", padx=8)

        self.power_status_var = tk.StringVar(value="Экономия выключена")
        ttk.Label(info, textvariable=self.power_status_var, style="CardMuted.TLabel").pack(anchor="w", pady=(12, 0))

        lst = make_card(tab, "Фоновые программы (выберите, что снизить по приоритету)")
        lst.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        toolbar = ttk.Frame(lst, style="Card.TFrame")
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Button(toolbar, text="Обновить список", command=self.refresh_power_list).pack(side="left")
        self.power_count_var = tk.StringVar()
        ttk.Label(toolbar, textvariable=self.power_count_var, style="CardMuted.TLabel").pack(side="right")

        frame, self.power_tree = make_table(
            lst,
            [("pid", "PID"), ("name", "Название"), ("memory", "Память")],
            [90, 480, 140], height=10)
        frame.pack(fill="both", expand=True)

    def refresh_power_list(self):
        self.power_tree.delete(*self.power_tree.get_children())
        procs = collect_processes()
        for rss, pid, name in procs[:150]:
            self.power_tree.insert("", "end", values=(pid, name, format_size(rss)))
        self.power_count_var.set(f"Всего процессов: {len(procs)}")
        self.power_plan_var.set(f"План электропитания: {get_active_power_plan() or 'недоступно'}")

    def switch_plan(self, name):
        if not IS_WIN:
            messagebox.showinfo("Недоступно", "Управление планами доступно только в Windows.")
            return
        guid = POWER_PLANS[name]
        if set_power_plan(guid):
            self.log(f"План электропитания: «{name}».")
        else:
            self.log(f"Не удалось переключить план «{name}». Попробуйте от администратора.")
        self.refresh_power_list()

    def on_power_save(self):
        if not IS_WIN:
            messagebox.showinfo("Недоступно", "Энергосбережение доступно только в Windows.")
            return
        if self.saved_plan is None:
            self.saved_plan = get_active_power_plan()
        if not set_power_plan(POWER_PLANS["Энергосбережение"]):
            self.log("Не удалось включить план «Энергосбережение». Попробуйте от администратора.")
            return

        lowered = 0
        for item in self.power_tree.selection():
            pid, name = self.power_tree.item(item, "values")[:2]
            pid = int(pid)
            if pid == os.getpid() or str(name).lower() in PROTECTED:
                continue
            try:
                p = psutil.Process(pid)
                if pid not in self.saved_priorities:
                    self.saved_priorities[pid] = p.nice()
                p.nice(psutil.IDLE_PRIORITY_CLASS if IS_WIN else 19)
                lowered += 1
            except psutil.Error:
                continue

        self.power_status_var.set(f"Экономия включена. Приоритет снижен у {lowered} программ.")
        self.log(f"Экономия включена: план «Энергосбережение», снижено приоритетов: {lowered}.")
        self.refresh_power_list()

    def restore_power_saving(self, silent=False):
        if self.saved_plan and IS_WIN:
            guid = POWER_PLANS.get(self.saved_plan)
            if guid:
                set_power_plan(guid)
        elif IS_WIN:
            set_power_plan(POWER_PLANS["Сбалансированный"])

        for pid, nice in list(self.saved_priorities.items()):
            try:
                psutil.Process(pid).nice(nice)
            except psutil.Error:
                pass
        self.saved_priorities.clear()
        self.saved_plan = None

        if not silent:
            self.power_status_var.set("Экономия выключена")
            self.log("Обычный режим восстановлен: план электропитания и приоритеты возвращены.")
            self.refresh_power_list()

    # ---------- Сеть ----------

    def build_network_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="  Сеть  ")

        top = ttk.Frame(tab)
        top.pack(fill="x", padx=8, pady=8)
        top.columnconfigure(0, weight=1)
        top.columnconfigure(1, weight=1)

        speed_card = make_card(top, "Скорость сети")
        speed_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.down_var = tk.StringVar(value="0 Б/с")
        self.up_var = tk.StringVar(value="0 Б/с")
        ttk.Label(speed_card, text="Загрузка (входящий)", style="CardMuted.TLabel").pack(anchor="w", pady=(10, 0))
        ttk.Label(speed_card, textvariable=self.down_var, style="Big.TLabel").pack(anchor="w")
        ttk.Label(speed_card, text="Отдача (исходящий)", style="CardMuted.TLabel").pack(anchor="w", pady=(10, 0))
        ttk.Label(speed_card, textvariable=self.up_var, style="CardValue.TLabel").pack(anchor="w")

        ping_card = make_card(top, "Качество связи")
        ping_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.ping_var = tk.StringVar(value="не проверялось")
        ttk.Label(ping_card, text="Пинг до 8.8.8.8", style="CardMuted.TLabel").pack(anchor="w", pady=(10, 0))
        ttk.Label(ping_card, textvariable=self.ping_var, style="Big.TLabel").pack(anchor="w")
        ttk.Button(ping_card, text="Измерить пинг", command=self.on_ping).pack(anchor="w", pady=(14, 0))

        ifaces = make_card(tab, "Сетевые адаптеры")
        ifaces.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        frame, self.iface_tree = make_table(
            ifaces, [("name", "Адаптер"), ("status", "Статус"), ("ip", "IP-адрес")],
            [300, 120, 260], height=8)
        frame.pack(fill="both", expand=True)
        self.refresh_interfaces()

    def refresh_interfaces(self):
        self.iface_tree.delete(*self.iface_tree.get_children())
        stats = psutil.net_if_stats()
        addrs = psutil.net_if_addrs()
        for name, st in stats.items():
            ip = "—"
            for a in addrs.get(name, []):
                if a.family.name == "AF_INET" and a.address:
                    ip = a.address
                    break
            self.iface_tree.insert("", "end", values=(name, "подключён" if st.isup else "выключен", ip))

    def on_ping(self):
        self.ping_var.set("измеряется...")

        def worker():
            ms = ping_host()
            text = f"{ms} мс" if ms is not None else "нет ответа"
            self.root.after(0, lambda: self.ping_var.set(text))

        threading.Thread(target=worker, daemon=True).start()

    def update_network(self):
        recv, sent = get_network_counters()
        now = time.time()
        dt = max(now - self.net_prev_time, 0.001)
        down = (recv - self.net_prev[0]) / dt
        up = (sent - self.net_prev[1]) / dt
        self.net_prev = (recv, sent)
        self.net_prev_time = now
        self.net_speed = (down, up)
        self.down_var.set(f"{format_size(down)}/с")
        self.up_var.set(f"{format_size(up)}/с")

    # ---------- Диск ----------

    def build_disk_tab(self):
        self.disk_tab = ttk.Frame(self.notebook, padding=12)
        tab = self.disk_tab
        self.notebook.add(tab, text="  Диск  ")

        info = make_card(tab, "Диски")
        info.pack(fill="x", padx=8, pady=8)
        frame, self.disk_tree = make_table(
            info, [("mount", "Диск"), ("total", "Всего"), ("used", "Занято"),
                   ("free", "Свободно"), ("pct", "Заполнено")],
            [160, 130, 130, 130, 120], height=5)
        frame.pack(fill="x")
        self.refresh_disks()

        check = make_card(tab, "Проверка диска")
        check.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        ttk.Label(check,
                  text="Проверка файловой системы системной утилитой chkdsk только читает данные "
                       "(без исправлений). Для полной проверки с исправлением запустите cmd "
                       "от администратора и выполните chkdsk C: /f.",
                  style="CardMuted.TLabel", wraplength=880).pack(anchor="w", pady=(6, 12))
        ttk.Button(check, text="Проверить системный диск (только чтение)",
                   command=self.on_chkdsk).pack(anchor="w")
        self.chk_log = scrolledtext.ScrolledText(
            check, height=10, state="disabled", font=("Consolas", 10),
            bg=BG, fg=TEXT, relief="flat", borderwidth=0, padx=10, pady=8)
        self.chk_log.pack(fill="both", expand=True, pady=(12, 0))

    def refresh_disks(self):
        self.disk_tree.delete(*self.disk_tree.get_children())
        for part in psutil.disk_partitions():
            try:
                u = psutil.disk_usage(part.mountpoint)
            except (PermissionError, OSError):
                continue
            self.disk_tree.insert("", "end", values=(
                part.device, format_size(u.total), format_size(u.used),
                format_size(u.free), f"{u.percent:.0f}%"))

    def on_chkdsk(self):
        if not IS_WIN:
            messagebox.showinfo("Недоступно", "Проверка доступна только в Windows.")
            return
        self.chk_log.configure(state="normal")
        self.chk_log.delete("1.0", "end")
        self.chk_log.insert("end", "Проверка выполняется, подождите...\n")
        self.chk_log.configure(state="disabled")

        def worker():
            out = subprocess.run(["chkdsk", "C:"], capture_output=True, text=True,
                                 creationflags=subprocess.CREATE_NO_WINDOW).stdout
            self.root.after(0, lambda: self.show_chk(out))

        threading.Thread(target=worker, daemon=True).start()

    def show_chk(self, text):
        self.chk_log.configure(state="normal")
        self.chk_log.delete("1.0", "end")
        self.chk_log.insert("end", text or "Нет результата.")
        self.chk_log.configure(state="disabled")

    # ---------- Автозагрузка ----------

    def build_startup_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="  Автозагрузка  ")

        card = make_card(tab, "Программы, которые запускаются с Windows")
        card.pack(fill="both", expand=True, padx=8, pady=8)
        ttk.Label(card,
                  text="Показаны записи текущего пользователя. Отключение удаляет запись из автозагрузки, "
                       "сама программа остаётся на компьютере.",
                  style="CardMuted.TLabel", wraplength=880).pack(anchor="w", pady=(6, 10))

        frame, self.startup_tree = make_table(
            card, [("name", "Название"), ("path", "Путь запуска")], [260, 600], height=10)
        frame.pack(fill="both", expand=True)

        actions = ttk.Frame(card, style="Card.TFrame")
        actions.pack(fill="x", pady=(10, 0))
        ttk.Button(actions, text="Обновить", command=self.refresh_startup).pack(side="left")
        ttk.Button(actions, text="Отключить выбранное",
                   command=self.on_disable_startup).pack(side="left", padx=8)

    def refresh_startup(self):
        self.startup_tree.delete(*self.startup_tree.get_children())
        for name, path in get_startup_items():
            self.startup_tree.insert("", "end", values=(name, path))

    def on_disable_startup(self):
        sel = self.startup_tree.selection()
        if not sel:
            messagebox.showinfo("Выбор", "Сначала выберите программу в списке.")
            return
        if not IS_WIN or winreg is None:
            messagebox.showinfo("Недоступно", "Эта функция работает только в Windows.")
            return
        for item in sel:
            name = self.startup_tree.item(item, "values")[0]
            try:
                remove_startup_item(name)
                self.log(f"«{name}» удалена из автозагрузки.")
            except OSError as e:
                self.log(f"Не удалось удалить «{name}»: {e}")
        self.refresh_startup()

    # ---------- Программы ----------

    def build_programs_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="  Программы  ")

        toolbar = ttk.Frame(tab)
        toolbar.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(toolbar, text="Обновить список", command=self.refresh_programs).pack(side="left")
        ttk.Button(toolbar, text="Удалить выбранную",
                   command=self.on_uninstall).pack(side="left", padx=8)
        self.prog_count_var = tk.StringVar()
        ttk.Label(toolbar, textvariable=self.prog_count_var, style="Muted.TLabel").pack(side="right")

        frame, self.prog_tree = make_table(
            tab,
            [("name", "Название"), ("version", "Версия"), ("publisher", "Издатель")],
            [380, 140, 300])
        frame.pack(fill="both", expand=True, padx=8)
        self.programs = []

    def refresh_programs(self):
        self.prog_tree.delete(*self.prog_tree.get_children())
        self.programs = get_installed_programs()
        for i, (name, ver, pub, _) in enumerate(self.programs):
            self.prog_tree.insert("", "end", iid=str(i), values=(name, ver, pub))
        self.prog_count_var.set(f"Найдено программ: {len(self.programs)}")

    def on_uninstall(self):
        sel = self.prog_tree.selection()
        if not sel:
            messagebox.showinfo("Выбор", "Сначала выберите программу в списке.")
            return
        for item in sel:
            name, _, _, uninstall = self.programs[int(item)]
            try:
                subprocess.Popen(uninstall, shell=True)
                self.log(f"Запущено удаление «{name}».")
            except OSError as e:
                self.log(f"Не удалось запустить удаление «{name}»: {e}")

    # ---------- Очистка ----------

    def build_clean_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="  Очистка  ")

        card = make_card(tab, "Временные файлы и корзина")
        card.pack(fill="x", padx=8, pady=8)
        ttk.Label(card,
                  text="Удаляет содержимое временных папок пользователя и Windows, а также очищает корзину. "
                       "Файлы, занятые другими программами, пропускаются.",
                  style="CardMuted.TLabel", wraplength=880).pack(anchor="w", pady=(6, 14))
        btns = ttk.Frame(card, style="Card.TFrame")
        btns.pack(anchor="w")
        self.clean_btn = ttk.Button(btns, text="Очистить временные файлы", command=self.on_clean)
        self.clean_btn.pack(side="left")
        ttk.Button(btns, text="Очистить корзину", command=self.on_empty_bin).pack(side="left", padx=8)

        log_card = make_card(tab, "Журнал")
        log_card.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.log_text = scrolledtext.ScrolledText(
            log_card, height=10, state="disabled", font=("Consolas", 10),
            bg=BG, fg=TEXT, insertbackground=TEXT, relief="flat",
            borderwidth=0, padx=10, pady=8)
        self.log_text.pack(fill="both", expand=True)

    def log(self, message):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", message + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def on_clean(self):
        self.clean_btn.configure(state="disabled")
        self.log("Очистка временных файлов...")

        def worker():
            deleted, freed = clean_temp_files()
            self.root.after(0, lambda: self.on_clean_done(deleted, freed))

        threading.Thread(target=worker, daemon=True).start()

    def on_clean_done(self, deleted, freed):
        self.log(f"Готово. Удалено объектов: {deleted}, освобождено: {format_size(freed)}")
        self.clean_btn.configure(state="normal")

    def on_empty_bin(self):
        def worker():
            ok = empty_recycle_bin()
            self.root.after(0, lambda: self.log("Корзина очищена." if ok
                                                else "Не удалось очистить корзину."))

        threading.Thread(target=worker, daemon=True).start()

    # ---------- Процессор: действия с процессами ----------

    def selected_process(self, tree):
        sel = tree.selection()
        if not sel:
            messagebox.showinfo("Выбор процесса", "Сначала выберите процессы в списке.")
            return []
        result = []
        for item in sel:
            pid, name = tree.item(item, "values")[:2]
            pid = int(pid)
            if pid == os.getpid():
                continue
            if str(name).lower() in PROTECTED:
                continue
            result.append((pid, str(name)))
        if not result:
            messagebox.showwarning("Нельзя",
                                   "Выбранные процессы системные или принадлежат этой программе.")
        return result

    def on_lower_priority(self, tree):
        for pid, name in self.selected_process(tree):
            try:
                psutil.Process(pid).nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if IS_WIN else 10)
                self.log(f"Приоритет «{name}» (PID {pid}) снижен.")
            except psutil.NoSuchProcess:
                self.log(f"Процесс {name} уже не запущен.")
            except psutil.AccessDenied:
                self.log(f"Нет прав для изменения приоритета {name} (PID {pid}).")

    def on_restore_priority(self, tree):
        for pid, name in self.selected_process(tree):
            try:
                psutil.Process(pid).nice(psutil.NORMAL_PRIORITY_CLASS if IS_WIN else 0)
                self.log(f"Обычный приоритет возвращён для «{name}» (PID {pid}).")
            except psutil.NoSuchProcess:
                self.log(f"Процесс {name} уже не запущен.")
            except psutil.AccessDenied:
                self.log(f"Нет прав для изменения приоритета {name} (PID {pid}).")

    def on_close_process(self, tree):
        for pid, name in self.selected_process(tree):
            try:
                p = psutil.Process(pid)
                p.terminate()
                p.wait(timeout=5)
                self.log(f"Процесс {name} (PID {pid}) закрыт.")
            except psutil.NoSuchProcess:
                self.log(f"Процесс {name} уже не запущен.")
            except psutil.AccessDenied:
                self.log(f"Нет прав для закрытия {name} (PID {pid}).")
            except psutil.TimeoutExpired:
                self.log(f"Процесс {name} не закрылся за 5 секунд.")
        self.refresh_processes()
        self.refresh_game_list()

    def update_top_cpu(self):
        ncpu = psutil.cpu_count(logical=True) or 1
        rows = []
        for p in psutil.process_iter(["pid", "name"]):
            try:
                pct = p.cpu_percent(None) / ncpu
                if pct >= 0.1:
                    rows.append((pct, p.info["pid"], p.info["name"] or "?"))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        rows.sort(reverse=True)
        rows = rows[:8]
        selected = self.cpu_tree.selection()
        self.cpu_tree.delete(*self.cpu_tree.get_children())
        for pct, pid, name in rows:
            self.cpu_tree.insert("", "end", iid=str(pid), values=(pid, name, f"{pct:.1f}%"))
        keep = [i for i in selected if self.cpu_tree.exists(i)]
        if keep:
            self.cpu_tree.selection_set(keep)

    # ---------- Обновление данных ----------

    def update_stats(self):
        per_core = psutil.cpu_percent(interval=None, percpu=True)
        total = sum(per_core) / len(per_core) if per_core else 0
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage(os.path.abspath(os.sep))
        freq = psutil.cpu_freq()

        big, bar, detail = self.ov["cpu"]
        big.set(f"{total:.0f}%")
        set_bar(bar, total)
        detail.set(f"Частота: {freq.current / 1000:.2f} ГГц" if freq else "Частота: недоступна")

        big, bar, detail = self.ov["mem"]
        big.set(f"{mem.percent:.0f}%")
        set_bar(bar, mem.percent)
        detail.set(f"{format_size(mem.used)} из {format_size(mem.total)}")

        big, bar, detail = self.ov["disk"]
        big.set(f"{disk.percent:.0f}%")
        set_bar(bar, disk.percent)
        detail.set(f"Свободно {format_size(disk.free)}")

        self.cpu_big.set(f"{total:.0f}%")
        set_bar(self.cpu_bar, total)
        for (bar, pct_label), value in zip(self.core_widgets, per_core):
            set_bar(bar, value)
            pct_label.configure(text=f"{value:.0f}%")

        self.freq_var.set(f"{freq.current:.0f} МГц" if freq else "недоступна")
        self.uptime_var.set(format_uptime(time.time() - psutil.boot_time()))
        self.procs_var.set(str(len(psutil.pids())))

        self.cpu_history.append(total)
        del self.cpu_history[0]
        self.draw_graph()
        self.update_top_cpu()
        self.update_network()

        down, up = self.net_speed
        self.overlay.update_values(total, mem.percent, down, up)

        self.root.after(UPDATE_MS, self.update_stats)


def main():
    root = tk.Tk()
    SpeedUpApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
