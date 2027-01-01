"""
Главное окно приложения Zapret Manager.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from tkinter import messagebox
from typing import Callable

import customtkinter as ctk

from app.core import autostart, hosts_manager, self_updater, updater
from app.core.config import APP_DATA_DIR, APP_INSTALL_DIR, Config
from app.core.tgproxy_manager import TgProxyManager
from app.core.zapret_manager import BUNDLED_CONFIG_VERSION, ZapretManager
from app.version import __version__ as APP_VERSION


WINDOW_TITLE = "Zapret Manager"
WINDOW_SIZE = "1180x880"
MIN_SIZE = (1000, 740)
AUTO_REFRESH_MS = 5000
WRAPPER_CHECK_INTERVAL = 3600
MAX_LOG_LINES = 500

CARD_FG = ("gray92", "gray17")
CARD_BORDER = ("gray80", "gray25")
TILE_FG = ("gray86", "gray20")
STATUS_OK = ("#1f7a1f", "#4cd964")
STATUS_WARN = ("#c47f00", "#ffb340")
STATUS_ERROR = ("#b91c1c", "#ef4444")
STATUS_NEUTRAL = ("gray45", "gray60")

PAD_SECTION = 10
PAD_CARD = 14
PAD_BTN = 6


class MainWindow(ctk.CTk):
    def __init__(self, cfg: Config) -> None:
        super().__init__()

        self.cfg = cfg
        self.zapret = ZapretManager(cfg)
        self.tgproxy = TgProxyManager(cfg)
        self.hosts = hosts_manager.HostsManager()

        # ---- журнал в файл ----
        self.log_dir = APP_DATA_DIR / "logs"
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.log_dir = Path(os.environ.get("TEMP", ".")) / "zapret-manager-logs"
            self.log_dir.mkdir(parents=True, exist_ok=True)
        self._session_start = datetime.now()
        self.log_file = self.log_dir / self._session_start.strftime("session_%Y-%m-%d_%H-%M-%S.log")

        # ---- кэш для оптимизации ----
        self._last_zapret_text: str = ""
        self._last_zapret_color: tuple | None = None
        self._last_zapret_details: str = ""
        self._last_zapret_version: str = ""
        self._last_tgproxy_text: str = ""
        self._last_tgproxy_color: tuple | None = None
        self._last_tgproxy_details: str = ""
        self._last_status_text: str = ""

        ctk.set_appearance_mode(cfg.get("theme", "dark"))
        ctk.set_default_color_theme("blue")

        self.title(f"{WINDOW_TITLE} v{APP_VERSION}")
        self.geometry(WINDOW_SIZE)
        self.minsize(*MIN_SIZE)

        self.after(50, self._maximize_window)

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(1, weight=1)

        self._build_sidebar()
        self._build_header()

        self.content = ctk.CTkFrame(self, fg_color="transparent")
        self.content.grid(row=1, column=1, padx=16, pady=(0, 8), sticky="nsew")
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)

        self.tab_zapret = ctk.CTkFrame(self.content, fg_color="transparent")
        self.tab_tgproxy = ctk.CTkFrame(self.content, fg_color="transparent")
        self.tab_hosts = ctk.CTkFrame(self.content, fg_color="transparent")
        self.tab_updates = ctk.CTkFrame(self.content, fg_color="transparent")
        self.tab_settings = ctk.CTkFrame(self.content, fg_color="transparent")

        self._pages = {
            "zapret": self.tab_zapret,
            "tgproxy": self.tab_tgproxy,
            "hosts": self.tab_hosts,
            "updates": self.tab_updates,
            "settings": self.tab_settings,
        }
        for frame in self._pages.values():
            frame.grid(row=0, column=0, sticky="nsew")

        self._build_zapret_tab()
        self._build_tgproxy_tab()
        self._build_hosts_tab()
        self._build_updates_tab()
        self._build_settings_tab()
        self._build_status_bar()
        self._show_page("zapret")
        self.set_status(f"Готово. Репозиторий: {cfg.github_repo}")

        self.log("updates", f"=== Сессия запущена: {self._session_start:%Y-%m-%d %H:%M:%S} ===")
        self.log("updates", f"Файл журнала: {self.log_file}")
        self.log("updates", f"Версия: {APP_VERSION}, frozen: {self_updater.is_supported()}")
        self.log("updates", f"GitHub-токен: {'настроен' if updater.has_github_token() else 'не настроен'}")

        self.after(300, self._auto_refresh)
        self.after(800, self._check_first_launch)
        self.after(2500, self._ensure_bundled_config)
        self.after(2000, self._check_wrapper_update_on_start)

    # ============================================================
    #  Управление окном
    # ============================================================

    def _maximize_window(self) -> None:
        try:
            self.state("zoomed")
        except Exception as e:
            print(f"[gui] не удалось максимизировать окно: {e}")

    # ============================================================
    #  Хедер / статус-бар
    # ============================================================

    def _build_sidebar(self) -> None:
        sidebar = ctk.CTkFrame(self, width=210, corner_radius=0,
                               fg_color=("gray90", "gray12"))
        sidebar.grid(row=0, column=0, rowspan=3, sticky="ns")
        sidebar.grid_propagate(False)
        sidebar.grid_rowconfigure(7, weight=1)

        ctk.CTkLabel(sidebar, text="Zapret", anchor="w",
                     font=ctk.CTkFont(size=22, weight="bold")).grid(
            row=0, column=0, padx=20, pady=(22, 0), sticky="ew")
        ctk.CTkLabel(sidebar, text="MANAGER", anchor="w",
                     font=ctk.CTkFont(size=10, weight="bold"),
                     text_color=("gray45", "gray60")).grid(
            row=1, column=0, padx=20, pady=(0, 18), sticky="ew")

        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        items = [
            ("zapret", "Zapret"),
            ("tgproxy", "Telegram Proxy"),
            ("hosts", "Hosts-фиксы"),
            ("updates", "Обновления"),
            ("settings", "Настройки"),
        ]
        for i, (key, label) in enumerate(items, start=2):
            btn = ctk.CTkButton(
                sidebar, text=label, anchor="w",
                command=lambda k=key: self._show_page(k),
                height=40, corner_radius=8,
                fg_color="transparent",
                hover_color=("gray80", "gray22"),
                text_color=("gray20", "gray85"),
                font=ctk.CTkFont(size=13),
            )
            btn.grid(row=i, column=0, padx=12, pady=2, sticky="ew")
            self._nav_buttons[key] = btn

        ctk.CTkLabel(sidebar, text=f"v{APP_VERSION}", anchor="w",
                     text_color=("gray45", "gray60"),
                     font=ctk.CTkFont(size=11)).grid(
            row=8, column=0, padx=20, pady=(0, 16), sticky="w")

    def _show_page(self, name: str) -> None:
        if name == "hosts":
            self._refresh_hosts_status()
        for key, frame in self._pages.items():
            if key == name:
                frame.tkraise()
        for key, btn in self._nav_buttons.items():
            if key == name:
                btn.configure(fg_color=("#2563eb", "#2563eb"),
                              text_color="white")
            else:
                btn.configure(fg_color="transparent",
                              text_color=("gray20", "gray85"))

    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, height=64, corner_radius=0)
        header.grid(row=0, column=1, sticky="ew")
        header.grid_columnconfigure(1, weight=1)

        title_block = ctk.CTkFrame(header, fg_color="transparent")
        title_block.grid(row=0, column=0, padx=20, pady=12, sticky="w")
        ctk.CTkLabel(title_block, text="Zapret Manager",
                     font=ctk.CTkFont(size=20, weight="bold")).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(title_block, text="обёртка для zapret-discord-youtube и tg-ws-proxy",
                     font=ctk.CTkFont(size=11),
                     text_color=("gray45", "gray60")).grid(row=1, column=0, sticky="w")

        ctk.CTkLabel(header, text=f"v{APP_VERSION}",
                     font=ctk.CTkFont(size=12, weight="bold"),
                     text_color=("gray45", "gray60")).grid(
            row=0, column=2, padx=20, pady=12, sticky="e")

    def _build_status_bar(self) -> None:
        bar = ctk.CTkFrame(self, height=32, corner_radius=0, fg_color=("gray88", "gray14"))
        bar.grid(row=2, column=1, sticky="ew")
        bar.grid_columnconfigure(0, weight=1)
        self.status_bar = ctk.CTkLabel(bar, text="", anchor="w",
                                        text_color=("gray35", "gray70"),
                                        font=ctk.CTkFont(size=11))
        self.status_bar.grid(row=0, column=0, padx=16, pady=4, sticky="ew")

        ctk.CTkLabel(bar, text="by KSD",
                     font=ctk.CTkFont(size=11, weight="bold"),
                     text_color=("gray45", "gray55")).grid(
            row=0, column=1, padx=(0, 12), pady=3, sticky="e")

        ctk.CTkButton(bar, text="📂 Открыть журнал", command=self._open_logs_folder,
                      width=150, height=22,
                      font=ctk.CTkFont(size=11)).grid(
            row=0, column=2, padx=(0, 8), pady=3, sticky="e")

    def set_status(self, text: str) -> None:
        if text == self._last_status_text:
            return
        self._last_status_text = text
        self.status_bar.configure(text=text)

    def _open_logs_folder(self) -> None:
        try:
            os.startfile(str(self.log_dir))
        except Exception as e:
            self.set_status(f"Не удалось открыть: {e}")

    def _make_card(self, parent, *, title: str):
        card = ctk.CTkFrame(parent, corner_radius=10, fg_color=CARD_FG,
                            border_width=1, border_color=CARD_BORDER)
        card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(card, text=title, anchor="w",
                     font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=0, column=0, padx=PAD_CARD + 4, pady=(PAD_CARD, 8), sticky="ew")
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.grid(row=1, column=0, padx=PAD_CARD, pady=(0, PAD_CARD), sticky="ew")
        body.grid_columnconfigure(0, weight=1)
        return card, body

    # ============================================================
    #  Автообновление статусов
    # ============================================================

    def _auto_refresh(self) -> None:
        for refresh in (self._refresh_zapret_status, self._refresh_tgproxy_status):
            try:
                refresh()
            except Exception as e:
                print("[auto_refresh] error:", e)
        self.after(AUTO_REFRESH_MS, self._auto_refresh)

    # ============================================================
    #  ВКЛАДКА ZAPRET
    # ============================================================

    def _build_zapret_tab(self) -> None:
        tab = self.tab_zapret
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(4, weight=1)

        status_card = ctk.CTkFrame(
            tab, corner_radius=12, fg_color=CARD_FG,
            border_width=1, border_color=CARD_BORDER)
        status_card.grid(row=0, column=0, padx=PAD_SECTION,
                         pady=(PAD_SECTION, 6), sticky="ew")
        status_card.grid_columnconfigure(1, weight=1)

        self.zapret_indicator = ctk.CTkLabel(
            status_card, text="●", width=28,
            font=ctk.CTkFont(size=22),
            text_color=STATUS_NEUTRAL)
        self.zapret_indicator.grid(row=0, column=0, rowspan=2,
                                   padx=(18, 8), pady=14, sticky="w")

        self.zapret_status = ctk.CTkLabel(
            status_card, text="Проверка…", anchor="w",
            font=ctk.CTkFont(size=18, weight="bold"))
        self.zapret_status.grid(row=0, column=1, padx=(0, 12),
                                pady=(14, 0), sticky="ew")

        self.zapret_details = ctk.CTkLabel(
            status_card, text="", anchor="w",
            text_color=("gray45", "gray60"),
            font=ctk.CTkFont(size=11))
        self.zapret_details.grid(row=1, column=1, padx=(0, 12),
                                 pady=(0, 14), sticky="ew")

        self.zapret_version_label = ctk.CTkLabel(
            status_card, text="", anchor="e",
            text_color=("gray45", "gray60"),
            font=ctk.CTkFont(size=12, weight="bold"))
        self.zapret_version_label.grid(row=0, column=2, padx=(0, 14),
                                       pady=(14, 0), sticky="e")

        ctk.CTkButton(
            status_card, text="↻  Обновить", command=self._refresh_zapret_status,
            width=110, height=30, fg_color="transparent",
            border_width=1, border_color=CARD_BORDER,
            hover_color=("gray82", "gray24"),
            text_color=("gray25", "gray85"),
            font=ctk.CTkFont(size=11)).grid(
            row=1, column=2, padx=(0, 14), pady=(0, 14), sticky="e")

        self.zapret_buttons: list[ctk.CTkButton] = []

        action = ctk.CTkFrame(
            tab, corner_radius=12, fg_color=CARD_FG,
            border_width=1, border_color=CARD_BORDER)
        action.grid(row=1, column=0, padx=PAD_SECTION, pady=6, sticky="ew")
        action.grid_columnconfigure((0, 1, 2), weight=1, uniform="actions")

        ctk.CTkLabel(
            action, text="Управление zapret", anchor="w",
            font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=0, column=0, columnspan=3,
            padx=PAD_CARD, pady=(PAD_CARD, 2), sticky="ew")

        ctk.CTkLabel(
            action,
            text="Запуск, остановка, выбор стратегии и диагностика — в service.bat.",
            anchor="w", text_color=("gray45", "gray60"),
            font=ctk.CTkFont(size=11)).grid(
            row=1, column=0, columnspan=3,
            padx=PAD_CARD, pady=(0, 10), sticky="ew")

        primary = ctk.CTkButton(
            action, text="⚙  Открыть service.bat",
            command=self._on_zapret_open_service_bat,
            height=54, corner_radius=10,
            font=ctk.CTkFont(size=14, weight="bold"))
        primary.grid(row=2, column=0, padx=(PAD_CARD, 6),
                     pady=(0, PAD_CARD), sticky="nsew")
        self.zapret_buttons.append(primary)

        for col, (label, cmd) in enumerate([
            ("📁  Папка zapret", self._on_zapret_open_folder),
            ("📁  Папка lists", self._on_zapret_open_lists),
        ], start=1):
            btn = ctk.CTkButton(
                action, text=label, command=cmd,
                height=54, corner_radius=10,
                fg_color=TILE_FG, hover_color=("gray78", "gray27"),
                text_color=("gray15", "gray90"),
                border_width=1, border_color=CARD_BORDER,
                font=ctk.CTkFont(size=12, weight="bold"))
            padx = ((6, PAD_CARD) if col == 2 else (6, 6))
            btn.grid(row=2, column=col, padx=padx,
                     pady=(0, PAD_CARD), sticky="nsew")
            self.zapret_buttons.append(btn)

        ctk.CTkLabel(tab, text="Журнал", anchor="w",
                     font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=3, column=0, padx=PAD_SECTION + 6, pady=(8, 0), sticky="w")
        self.zapret_log = ctk.CTkTextbox(tab, wrap="word", corner_radius=10)
        self.zapret_log.grid(row=4, column=0, padx=PAD_SECTION,
                             pady=(4, PAD_SECTION), sticky="nsew")

    def _refresh_zapret_status(self) -> None:
        try:
            installed = self.zapret.is_installed()
            service_installed = self.zapret.is_service_installed()
            service_running = self.zapret.is_service_running()
            own_process = self.zapret.is_our_process()
            winws_pid = self.zapret.get_winws_pid() if installed else None
            version = self.zapret.get_local_version() if installed else ""
            strategy = (self.zapret.get_active_strategy_name()
                        if (installed or service_installed) else "")
        except Exception as e:
            self._show_zapret_error(f"Не удалось проверить статус: {e}")
            return

        if service_running:
            text, color = "Служба zapret работает", STATUS_OK
        elif winws_pid:
            text = f"zapret запущен (PID {winws_pid})"
            color = STATUS_OK
        elif not installed:
            text, color = "Не установлен", STATUS_WARN
        elif service_installed:
            text, color = "Служба остановлена", STATUS_NEUTRAL
        else:
            text, color = "Не активен", STATUS_NEUTRAL

        details: list[str] = []
        if strategy:
            details.append(f"Стратегия: {strategy}")
        elif installed:
            details.append("Стратегия не определена")
        if not installed:
            details.append("Компоненты не найдены — откройте «Обновления»")
        details_text = "  ·  ".join(details) if details else "Готово к работе"
        version_text = (f"v{version}" if version and version != "?"
                        else ("v?" if installed else ""))

        state_changed = (text != self._last_zapret_text
                         or color != self._last_zapret_color)
        details_changed = details_text != self._last_zapret_details
        if state_changed:
            self._last_zapret_text = text
            self._last_zapret_color = color
            self.zapret_status.configure(text=text, text_color=color)
            self.zapret_indicator.configure(text_color=color)
        if details_changed:
            self._last_zapret_details = details_text
            self.zapret_details.configure(text=details_text)
        if version_text != self._last_zapret_version:
            self._last_zapret_version = version_text
            self.zapret_version_label.configure(text=version_text)
        if state_changed or details_changed:
            self.log("zapret", f"Статус: {text} — {details_text}")

    def _show_zapret_error(self, message: str) -> None:
        was_error = self._last_zapret_text == "Ошибка проверки статуса"
        self._last_zapret_text = "Ошибка проверки статуса"
        self._last_zapret_color = STATUS_ERROR
        self._last_zapret_details = message
        self._last_zapret_version = ""
        self.zapret_status.configure(text="Ошибка проверки статуса", text_color=STATUS_ERROR)
        self.zapret_indicator.configure(text_color=STATUS_ERROR)
        self.zapret_details.configure(text=message)
        self.zapret_version_label.configure(text="")
        if not was_error:
            self.log("zapret", f"✗ {message}")

    def _on_zapret_open_folder(self) -> None:
        if self.zapret.open_folder():
            self.log("zapret", "→ Открыта папка zapret/")
            self.set_status("Открыта папка zapret")
        else:
            self.log("zapret", "✗ Папка zapret/ не найдена")
            self.set_status("Папка zapret не найдена")

    def _on_zapret_open_lists(self) -> None:
        if self.zapret.open_lists_folder():
            self.log("zapret", "→ Открыта папка lists/")
            self.set_status("Открыта папка lists")
        else:
            self.log("zapret", "✗ Папка lists/ не найдена")
            self.set_status("Папка lists не найдена")

    def _on_zapret_open_service_bat(self) -> None:
        res = self.zapret.open_service_bat()
        self.log("zapret", f"→ {res.summary()}")
        if res.details:
            self.log("zapret", res.details)
        if res.ok:
            self.set_status("service.bat открыт — выберите действие в консоли")
            for delay in (800, 2500, 6000, 12000):
                self.after(delay, self._refresh_zapret_status)
        else:
            self.set_status(f"Не удалось открыть service.bat: {res.message}")

    # ============================================================
    #  ВКЛАДКА TELEGRAM PROXY
    # ============================================================

    def _build_tgproxy_tab(self) -> None:
        tab = self.tab_tgproxy
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(3, weight=1)

        status_card = ctk.CTkFrame(tab, corner_radius=10, fg_color=CARD_FG,
                                    border_width=1, border_color=CARD_BORDER)
        status_card.grid(row=0, column=0, padx=PAD_SECTION, pady=(PAD_SECTION, 4), sticky="ew")
        status_card.grid_columnconfigure(1, weight=1)

        self.tgproxy_indicator = ctk.CTkLabel(
            status_card, text="●", font=ctk.CTkFont(size=18),
            text_color=("gray60", "gray50"))
        self.tgproxy_indicator.grid(row=0, column=0, padx=(14, 6), pady=(10, 2), sticky="w")

        self.tgproxy_status = ctk.CTkLabel(
            status_card, text="проверка...", anchor="w",
            font=ctk.CTkFont(size=13, weight="bold"))
        self.tgproxy_status.grid(row=0, column=1, padx=(0, 12), pady=(10, 2), sticky="ew")

        self.tgproxy_details = ctk.CTkLabel(
            status_card, text="", anchor="w", justify="left",
            text_color=("gray45", "gray60"),
            font=ctk.CTkFont(size=11),
            wraplength=1000,
        )
        self.tgproxy_details.grid(row=1, column=0, columnspan=2,
                                   padx=16, pady=(0, 10), sticky="w")

        card, body = self._make_card(tab, title="Управление")
        card.grid(row=1, column=0, padx=PAD_SECTION, pady=4, sticky="ew")
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.grid(row=0, column=0, sticky="ew")

        self.tgproxy_buttons: list[ctk.CTkButton] = []
        for i, (label, cmd) in enumerate([
            ("▶  Запустить", self._on_tgproxy_start),
            ("⏹  Остановить", self._on_tgproxy_stop),
            ("⟳  Перезапустить", self._on_tgproxy_restart),
            ("🔄  Обновить статус", self._on_tgproxy_refresh),
        ]):
            btn = ctk.CTkButton(row, text=label, command=cmd, width=190, height=36,
                                 font=ctk.CTkFont(size=12, weight="bold"))
            btn.grid(row=0, column=i, padx=4, pady=PAD_BTN, sticky="w")
            self.tgproxy_buttons.append(btn)

        ctk.CTkLabel(tab, text="Журнал:", anchor="w",
                     font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=2, column=0, padx=PAD_SECTION + 6, pady=(6, 0), sticky="w")
        self.tgproxy_log = ctk.CTkTextbox(tab, wrap="word")
        self.tgproxy_log.grid(row=3, column=0, padx=PAD_SECTION, pady=(4, PAD_SECTION), sticky="nsew")

    def _refresh_tgproxy_status(self) -> None:
        running = self.tgproxy.is_running()
        installed = self.tgproxy.is_installed()

        if running:
            pid = self.tgproxy.pid
            first = f"Запущен (PID {pid})" if pid else "Запущен"
            color = STATUS_OK
        elif not installed:
            first = "Не установлен"
            color = STATUS_WARN
        else:
            version = self.tgproxy.get_version() or "?"
            first = f"Остановлен (v{version})"
            color = STATUS_NEUTRAL

        if first != self._last_tgproxy_text or color != self._last_tgproxy_color:
            self._last_tgproxy_text = first
            self._last_tgproxy_color = color
            self.tgproxy_status.configure(text=first, text_color=color)
            self.tgproxy_indicator.configure(text_color=color)

    def _on_tgproxy_start(self) -> None:
        res = self.tgproxy.start()
        self.log("tgproxy", f"→ {res.summary()}")
        self._refresh_tgproxy_status()

    def _on_tgproxy_stop(self) -> None:
        res = self.tgproxy.stop()
        self.log("tgproxy", f"→ {res.summary()}")
        self._refresh_tgproxy_status()

    def _on_tgproxy_restart(self) -> None:
        res = self.tgproxy.restart()
        self.log("tgproxy", f"→ {res.summary()}")
        self._refresh_tgproxy_status()

    def _on_tgproxy_refresh(self) -> None:
        self.set_status("Обновление статуса tg-ws-proxy…")
        self._set_buttons_state("tgproxy", False)

        def work():
            return self.tgproxy.get_process_info(full=True)

        def done(procs):
            self._set_buttons_state("tgproxy", True)

            if not procs:
                self._last_tgproxy_details = ""
                self.tgproxy_details.configure(text="")
                self.log("tgproxy", "→ Процессы не найдены")
                self.set_status("Готово")
                return

            lines: list[str] = []
            for p in procs:
                entry = f"PID {p.pid} — {p.name}"
                if p.exe_path:
                    entry += f" | {p.exe_path}"
                if p.start_time:
                    entry += f" | старт: {p.start_time}"
                lines.append(entry)
                self.log("tgproxy", "→ " + entry)

            details_text = "  •  ".join(lines)
            self._last_tgproxy_details = details_text
            self.tgproxy_details.configure(text=details_text)
            self.set_status("Статус обновлён")

        def runner():
            try:
                result = work()
                self.after(0, lambda: done(result))
            except Exception as e:
                err = str(e)
                self.after(0, lambda: self._tgproxy_refresh_error(err))

        threading.Thread(target=runner, daemon=True).start()

    def _tgproxy_refresh_error(self, err: str) -> None:
        self._set_buttons_state("tgproxy", True)
        self.log("tgproxy", f"✗ Ошибка обновления статуса: {err}")
        self.set_status("Ошибка обновления статуса")

    # ============================================================
    #  ВКЛАДКА ОБНОВЛЕНИЯ
    # ============================================================

    def _build_updates_tab(self) -> None:
        tab = self.tab_updates
        tab.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(tab, corner_radius=10, fg_color=CARD_FG,
                           border_width=1, border_color=CARD_BORDER)
        top.grid(row=0, column=0, padx=PAD_SECTION, pady=(PAD_SECTION, 4), sticky="ew")
        top.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(top, text="⬇  Обновления компонентов", anchor="w",
                     font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=0, column=0, padx=PAD_CARD + 4, pady=(PAD_CARD, 4), sticky="w")
        ctk.CTkLabel(top, text="Проверьте наличие новых версий и обновите компоненты в один клик.",
                     anchor="w", font=ctk.CTkFont(size=11),
                     text_color=("gray45", "gray60")).grid(
            row=1, column=0, padx=PAD_CARD + 4, pady=(0, 8), sticky="w")

        btns = ctk.CTkFrame(top, fg_color="transparent")
        btns.grid(row=2, column=0, padx=PAD_CARD, pady=(0, PAD_CARD), sticky="ew")

        self.updates_buttons: list[ctk.CTkButton] = []
        btn = ctk.CTkButton(btns, text="🔍  Проверить всё",
                            command=self._on_check_all, width=200, height=36,
                            font=ctk.CTkFont(size=13, weight="bold"))
        btn.grid(row=0, column=0, padx=4, pady=PAD_BTN, sticky="w")
        self.updates_buttons.append(btn)

        btn = ctk.CTkButton(btns, text="⬇  Обновить всё",
                            command=self._on_update_all, width=200, height=36,
                            font=ctk.CTkFont(size=13, weight="bold"))
        btn.grid(row=0, column=1, padx=4, pady=PAD_BTN, sticky="w")
        self.updates_buttons.append(btn)

        cards = ctk.CTkFrame(tab, fg_color="transparent")
        cards.grid(row=1, column=0, padx=PAD_SECTION, pady=4, sticky="ew")
        cards.grid_columnconfigure((0, 1, 2), weight=1, uniform="cards")

        self.update_cards: dict[str, dict] = {}
        self._make_update_card(cards, key="wrapper", title="📦  Обёртка",
                                col=0, current=APP_VERSION)
        self._make_update_card(cards, key="zapret", title="🛡  zapret-discord-youtube",
                                col=1, current=self.zapret.get_local_version())
        self._make_update_card(cards, key="tgproxy", title="✈  tg-ws-proxy",
                                col=2, current=self.tgproxy.get_version() or "—")

        ctk.CTkLabel(tab, text="Журнал:", anchor="w",
                     font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=2, column=0, padx=PAD_SECTION + 6, pady=(6, 0), sticky="w")
        self.updates_log = ctk.CTkTextbox(tab, wrap="word", height=200)
        self.updates_log.grid(row=3, column=0, padx=PAD_SECTION, pady=(4, PAD_SECTION), sticky="nsew")
        tab.grid_rowconfigure(3, weight=1)

    def _make_update_card(self, parent, *, key: str, title: str, col: int, current: str) -> None:
        card = ctk.CTkFrame(parent, corner_radius=10, fg_color=CARD_FG,
                            border_width=1, border_color=CARD_BORDER)
        card.grid(row=0, column=col, padx=6, pady=4, sticky="nsew")
        card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(card, text=title, anchor="w",
                     font=ctk.CTkFont(size=13, weight="bold")).grid(
            row=0, column=0, padx=PAD_CARD, pady=(PAD_CARD, 6), sticky="ew")

        row_cur = ctk.CTkFrame(card, fg_color="transparent")
        row_cur.grid(row=1, column=0, padx=PAD_CARD, pady=2, sticky="ew")
        row_cur.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(row_cur, text="Установлено:", anchor="w",
                     text_color=("gray45", "gray60"), font=ctk.CTkFont(size=11)).grid(
            row=0, column=0, sticky="w")
        cur_lbl = ctk.CTkLabel(row_cur, text=current, anchor="e",
                                font=ctk.CTkFont(size=12, weight="bold"))
        cur_lbl.grid(row=0, column=1, sticky="e")

        row_new = ctk.CTkFrame(card, fg_color="transparent")
        row_new.grid(row=2, column=0, padx=PAD_CARD, pady=2, sticky="ew")
        row_new.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(row_new, text="Последняя:", anchor="w",
                     text_color=("gray45", "gray60"), font=ctk.CTkFont(size=11)).grid(
            row=0, column=0, sticky="w")
        new_lbl = ctk.CTkLabel(row_new, text="—", anchor="e",
                                font=ctk.CTkFont(size=12))
        new_lbl.grid(row=0, column=1, sticky="e")

        status_lbl = ctk.CTkLabel(card, text="○  Не проверено", text_color=STATUS_NEUTRAL,
                                   font=ctk.CTkFont(size=11))
        status_lbl.grid(row=3, column=0, padx=PAD_CARD, pady=(8, 4), sticky="w")

        btn = ctk.CTkButton(card, text="⬇  Обновить", width=140, height=32,
                            command=lambda k=key: self._on_update_single(k))
        btn.grid(row=4, column=0, padx=PAD_CARD, pady=(4, PAD_CARD), sticky="ew")
        btn.configure(state="disabled")

        self.update_cards[key] = {
            "current_label": cur_lbl,
            "latest_label": new_lbl,
            "status_label": status_lbl,
            "update_btn": btn,
            "release": None,
        }

    def _get_current_version(self, key: str) -> str:
        if key == "wrapper":
            return APP_VERSION
        if key == "zapret":
            return self.zapret.get_local_version()
        if key == "tgproxy":
            return self.tgproxy.get_version() or ""
        return ""

    def _on_check_all(self) -> None:
        self._run_async("Проверка обновлений", work=self._work_check_all,
                        on_done=self._after_check_all, tab="updates")

    def _work_check_all(self):
        result = {}
        for key, repo in (("wrapper", self.cfg.github_repo),
                          ("zapret", "Flowseal/zapret-discord-youtube"),
                          ("tgproxy", "Flowseal/tg-ws-proxy")):
            try:
                result[key] = updater.fetch_latest_release(repo) if repo else None
            except Exception as e:
                print(f"{key} check error:", e)
                result[key] = None
        return result

    def _after_check_all(self, result: dict) -> None:
        for key, rel in result.items():
            card = self.update_cards[key]
            current = self._get_current_version(key)

            if rel:
                card["latest_label"].configure(text=rel.tag)
                if current and updater.version_matches(current, rel.tag):
                    card["status_label"].configure(text="●  Актуальная версия",
                                                    text_color=STATUS_OK)
                    card["update_btn"].configure(state="disabled")
                    card["release"] = None
                    self.log("updates", f"{key}: актуальная версия {rel.tag}")
                else:
                    if key == "wrapper" and not self_updater.is_supported():
                        card["status_label"].configure(
                            text="●  Доступно (только для .exe)", text_color=STATUS_WARN)
                        card["update_btn"].configure(state="disabled")
                        card["release"] = None
                        self.log("updates", f"{key}: доступна {rel.tag}, но обновление только для .exe")
                    else:
                        card["status_label"].configure(text="●  Доступно обновление",
                                                        text_color=STATUS_WARN)
                        card["update_btn"].configure(state="normal")
                        card["release"] = rel
                        self.log("updates",
                                 f"{key}: доступна {rel.tag} (у вас {current}) — {rel.html_url}")
            else:
                card["latest_label"].configure(text="—")
                msg = "○  Релизов ещё нет" if key == "wrapper" else "○  Нет данных"
                card["status_label"].configure(text=msg, text_color=STATUS_NEUTRAL)
                card["update_btn"].configure(state="disabled")
                card["release"] = None
                self.log("updates", f"{key}: релизов не найдено")
        self.set_status("Проверка завершена")

    def _on_update_single(self, key: str) -> None:
        card = self.update_cards[key]
        release = card.get("release")
        if not release:
            self.log("updates", f"✗ {key}: нет данных о релизе")
            return
        self._run_async(f"Обновление {key}",
                        work=lambda: self._work_update_single(key, release),
                        on_done=self._after_update_single, tab="updates")

    def _work_update_single(self, key: str, release) -> tuple[str, str]:
        try:
            if key == "wrapper":
                if not self_updater.is_supported():
                    return (key, "обновление обёртки доступно только для .exe")
                installer_path = self_updater.download_release(release)
                if not installer_path:
                    return (key, "не удалось скачать обновление")
                res = self_updater.apply_update(installer_path)
                if not res.ok:
                    return (key, res.message)
                return (key, res.message)
            if key == "zapret":
                stop_res = self.zapret.stop_before_update()
                written, skipped = updater.apply_release(
                    release, target_dir=self.zapret.zapret_dir,
                    excludes=self.cfg.exclude_from_update)
                config_res = self.zapret.install_bundled_config()
                return (key, f"zapret обновлён до {release.tag} "
                             f"(w:{written}, s:{skipped}). {stop_res.message}. "
                             f"{config_res.message}")
            if key == "tgproxy":
                res = self.tgproxy.apply_update(release)
                return (key, res.message)
            return (key, "неизвестный компонент")
        except Exception as e:
            import traceback as tb
            tb.print_exc()
            return (key, f"ОШИБКА: {e}")

    def _after_update_single(self, result: tuple[str, str]) -> None:
        key, msg = result
        self.log("updates", f"{key}: {msg}")

        if key == "wrapper":
            if "установка началась" in msg:
                self.set_status("Установка началась. Приложение закроется...")
                self.after(1000, lambda: os._exit(0))
            else:
                self.set_status("Обновление обёртки не удалось")
            return

        if key == "zapret":
            new_ver = self.zapret.get_local_version()
            self.update_cards["zapret"]["current_label"].configure(text=new_ver)
            self.update_cards["zapret"]["status_label"].configure(
                text="○  Обновлено, требуется переустановка службы",
                text_color=STATUS_WARN)
        elif key == "tgproxy":
            self.tgproxy.clear_version_cache()
            new_ver = self.tgproxy.get_version() or "—"
            self.update_cards["tgproxy"]["current_label"].configure(text=new_ver)
            self.update_cards["tgproxy"]["status_label"].configure(
                text="○  Обновлено", text_color=STATUS_OK)

        self._refresh_zapret_status()
        self._refresh_tgproxy_status()
        self.set_status("Готово")

    def _on_update_all(self) -> None:
        self._run_async("Обновление компонентов", work=self._work_update_all,
                        on_done=self._after_update_all, tab="updates")

    def _work_update_all(self):
        log: list[str] = []
        try:
            rel = updater.fetch_latest_release(
                "Flowseal/zapret-discord-youtube",
                fallback_assets=[("zapret-discord-youtube-{tag_no_v}.zip", "zip")],
            )
            if rel:
                self.zapret.stop_before_update()
                written, skipped = updater.apply_release(
                    rel, target_dir=self.zapret.zapret_dir,
                    excludes=self.cfg.exclude_from_update)
                config_res = self.zapret.install_bundled_config()
                log.append(f"zapret → {rel.tag} (w:{written}, s:{skipped}); "
                           f"{config_res.message}")
            else:
                log.append("zapret → релиз не найден")
        except Exception as e:
            log.append(f"zapret → ОШИБКА: {e}")

        try:
            res = self.tgproxy.apply_update()
            log.append(f"tgproxy → {res.message}")
        except Exception as e:
            log.append(f"tgproxy → ОШИБКА: {e}")
        return log

    def _after_update_all(self, log: list[str]) -> None:
        for line in log:
            self.log("updates", "→ " + line)
        self._refresh_zapret_status()
        self._refresh_tgproxy_status()
        self.update_cards["zapret"]["current_label"].configure(
            text=self.zapret.get_local_version())
        self.update_cards["zapret"]["status_label"].configure(
            text="○  Обновлено, требуется переустановка службы", text_color=STATUS_WARN)
        self.tgproxy.clear_version_cache()
        self.update_cards["tgproxy"]["current_label"].configure(
            text=self.tgproxy.get_version() or "—")
        self.set_status("Готово")

    # ============================================================
    #  МАСТЕР ПЕРВОГО ЗАПУСКА
    # ============================================================

    def _check_first_launch(self) -> None:
        if self.cfg.get("first_launch_done", False):
            return

        try:
            if self.zapret.is_installed() and self.tgproxy.is_installed():
                self.cfg.set("first_launch_done", True)
                self.cfg.save()
                self._ensure_bundled_config()
                self.log("updates", "Компоненты уже установлены — подготовка пропущена")
                return
        except Exception as e:
            print(f"[first_launch] ошибка проверки: {e}")

        try:
            from app.gui.first_launch import FirstLaunchDialog
            FirstLaunchDialog(self, self.cfg, self.zapret, self.tgproxy)
            self.log("updates", "Автоматическая подготовка компонентов запущена")
        except Exception as e:
            self.log("updates", f"✗ Не удалось запустить подготовку: {e}")
            self.cfg.set("first_launch_done", True)
            self.cfg.save()

    # ============================================================
    #  АВТОМАТИЧЕСКИЙ РАБОЧИЙ КОНФИГ
    # ============================================================

    def _ensure_bundled_config(self) -> None:
        if not self.cfg.get("first_launch_done", False):
            return
        if not self.zapret.is_installed():
            return
        if self.cfg.get("last_creator_config_version") == BUNDLED_CONFIG_VERSION:
            return

        try:
            res = self.zapret.install_bundled_config()
            self.log("zapret", f"→ {res.summary()}")
            self.set_status("Рабочий конфиг обновлён")
        except Exception as e:
            self.log("zapret", f"✗ Ошибка установки конфига: {e}")

    # ============================================================
    #  САМООБНОВЛЕНИЕ ОБЁРТКИ
    # ============================================================

    def _check_wrapper_update_on_start(self, *, force: bool = False) -> None:
        if not self_updater.is_supported():
            self.log("updates", "ℹ Обновление обёртки недоступно (запуск из исходников)")
            return

        if not force:
            last_check = self.cfg.get("last_wrapper_check", 0)
            if time.time() - last_check < WRAPPER_CHECK_INTERVAL:
                return

        def work():
            return self_updater.check_for_update(APP_VERSION, self.cfg)

        def done(release):
            self.cfg.set("last_wrapper_check", time.time())
            self.cfg.save()
            if release:
                self._prompt_self_update(release)

        self._run_async("Проверка обновления обёртки", work=work,
                        on_done=done, tab="updates")

    def _prompt_self_update(self, release) -> None:
        msg = (
            f"Доступна новая версия Zapret Manager: {release.tag}\n"
            f"У вас установлена {APP_VERSION}.\n\n"
            f"Обновить сейчас?\n\n"
            f"Приложение закроется, установщик сам заменит файлы "
            f"и запустит новую версию."
        )
        if not messagebox.askyesno("Обновление обёртки", msg, parent=self):
            self.log("updates", f"→ Обновление до {release.tag} отклонено")
            return
        self._run_async(
            "Загрузка обновления",
            work=lambda: self_updater.download_release(
                release,
                progress_cb=self._on_download_progress,
            ),
            on_done=self._after_download_release,
            tab="updates",
        )

    def _on_download_progress(self, percent: float) -> None:
        try:
            self.after(0, lambda p=percent: self.set_status(f"Загрузка обновления: {p:5.1f}%"))
        except Exception:
            pass

    def _after_download_release(self, installer_path) -> None:
        if not installer_path:
            self.log("updates", "✗ Не удалось скачать обновление")
            self.set_status("Ошибка загрузки обновления")
            return

        res = self_updater.apply_update(installer_path)
        self.log("updates", f"→ {res.summary()}")

        if res.ok:
            self.set_status("Установка началась. Приложение закроется...")
            self.after(1000, lambda: os._exit(0))
        else:
            self.set_status("Ошибка обновления — подробности в журнале")

    # ============================================================
    #  ВКЛАДКА HOSTS
    # ============================================================

    def _build_hosts_tab(self) -> None:
        tab = self.tab_hosts
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(5, weight=1)

        status_card = ctk.CTkFrame(
            tab, corner_radius=10, fg_color=CARD_FG,
            border_width=1, border_color=CARD_BORDER)
        status_card.grid(row=0, column=0, padx=PAD_SECTION,
                         pady=(PAD_SECTION, 4), sticky="ew")
        status_card.grid_columnconfigure(1, weight=1)

        self.hosts_indicator = ctk.CTkLabel(
            status_card, text="●", font=ctk.CTkFont(size=18),
            text_color=("gray60", "gray50"))
        self.hosts_indicator.grid(row=0, column=0, padx=(14, 6),
                                  pady=(10, 2), sticky="nw")

        self.hosts_status = ctk.CTkLabel(
            status_card, text="проверка...", anchor="w",
            font=ctk.CTkFont(size=13, weight="bold"))
        self.hosts_status.grid(row=0, column=1, padx=(0, 12),
                               pady=(10, 2), sticky="ew")

        self.hosts_details = ctk.CTkLabel(
            status_card, text="", anchor="w", justify="left",
            text_color=("gray45", "gray60"), font=ctk.CTkFont(size=11),
            wraplength=1000)
        self.hosts_details.grid(row=1, column=0, columnspan=2,
                                padx=16, pady=(0, 8), sticky="w")

        row = ctk.CTkFrame(status_card, fg_color="transparent")
        row.grid(row=2, column=0, columnspan=2, padx=14,
                 pady=(0, 12), sticky="ew")

        self.hosts_buttons: list[ctk.CTkButton] = []
        for i, (label, command, bold) in enumerate([
            ("✅  Применить", self._on_hosts_apply, True),
            ("🔄  Обновить", self._refresh_hosts_status, False),
            ("📂  Открыть hosts", self._on_hosts_open, False),
            ("🧹  Удалить правки", self._on_hosts_clear, False),
        ]):
            btn = ctk.CTkButton(
                row, text=label, command=command,
                width=200 if i == 0 else 165, height=36,
                font=ctk.CTkFont(size=12,
                                 weight="bold" if bold else "normal"))
            btn.grid(row=0, column=i, padx=4, pady=PAD_BTN, sticky="w")
            self.hosts_buttons.append(btn)
            if i == 0:
                self.hosts_apply_btn = btn

        # ---- Discord ----
        card, body = self._make_card(tab, title="Discord — вложения и голосовые чаты")
        card.grid(row=1, column=0, padx=PAD_SECTION, pady=4, sticky="ew")

        self.hosts_discord_var = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            body, text="Включить фикс загрузки вложений",
            variable=self.hosts_discord_var,
            font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=0, column=0, padx=4, pady=(0, 4), sticky="w")

        ctk.CTkLabel(
            body, text=hosts_manager.DISCORD_PRESET.description,
            anchor="w", justify="left", wraplength=980,
            text_color=("gray45", "gray60"), font=ctk.CTkFont(size=11)).grid(
            row=1, column=0, padx=4, pady=0, sticky="w")

        voice_row = ctk.CTkFrame(body, fg_color="transparent")
        voice_row.grid(row=2, column=0, padx=4, pady=(8, 4), sticky="ew")

        self.hosts_discord_voice_var = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            voice_row, text="Включить фикс голосовых чатов",
            variable=self.hosts_discord_voice_var,
            font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=0, column=0, padx=(0, 14), sticky="w")

        ctk.CTkLabel(voice_row, text="Узел:",
                     font=ctk.CTkFont(size=11)).grid(
            row=0, column=1, padx=(0, 6), sticky="w")

        voice_titles = [
            preset.title for preset in hosts_manager.DISCORD_VOICE_PRESETS
        ]
        self.hosts_discord_voice_preset = ctk.CTkOptionMenu(
            voice_row, values=voice_titles, width=300,
            font=ctk.CTkFont(size=11), dropdown_font=ctk.CTkFont(size=11))
        self.hosts_discord_voice_preset.grid(
            row=0, column=2, padx=(0, 8), sticky="w")

        preferred_voice = self.cfg.get("hosts_discord_voice_ip",
                                       hosts_manager.DEFAULT_DISCORD_VOICE_IP)
        voice_preset = hosts_manager.DISCORD_VOICE_PRESET_BY_IP.get(
            str(preferred_voice))
        if voice_preset:
            self.hosts_discord_voice_preset.set(voice_preset.title)

        self.hosts_discord_voice_test_btn = ctk.CTkButton(
            voice_row, text="🔍  Проверить узлы",
            command=self._on_hosts_test_discord_voice, width=160, height=30)
        self.hosts_discord_voice_test_btn.grid(
            row=0, column=3, padx=(0, 8), sticky="w")
        self.hosts_buttons.append(self.hosts_discord_voice_test_btn)

        ctk.CTkLabel(
            body, text=hosts_manager.DISCORD_VOICE_DESCRIPTION,
            anchor="w", justify="left", wraplength=980,
            text_color=("gray45", "gray60"), font=ctk.CTkFont(size=11)).grid(
            row=3, column=0, padx=4, pady=0, sticky="w")

        self.hosts_discord_voice_test = ctk.CTkLabel(
            body, text="Проверка узлов: TLS + WebSocket OP_HELLO.",
            anchor="w", justify="left", wraplength=980,
            text_color=("gray45", "gray60"), font=ctk.CTkFont(size=11))
        self.hosts_discord_voice_test.grid(
            row=4, column=0, padx=4, pady=(2, 0), sticky="w")

        # ---- Spotify ----
        card, body = self._make_card(tab, title="Spotify — обход блокировки")
        card.grid(row=2, column=0, padx=PAD_SECTION, pady=4, sticky="ew")

        self.hosts_spotify_var = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            body, text="Включить hosts-фикс Spotify",
            variable=self.hosts_spotify_var,
            font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=0, column=0, columnspan=2, padx=4, pady=(0, 6), sticky="w")

        preset_row = ctk.CTkFrame(body, fg_color="transparent")
        preset_row.grid(row=1, column=0, columnspan=2, padx=4,
                        pady=(0, 6), sticky="ew")

        ctk.CTkLabel(preset_row, text="Пресет:",
                     font=ctk.CTkFont(size=11)).grid(
            row=0, column=0, padx=(0, 8), sticky="w")

        titles = [preset.title for preset in hosts_manager.SPOTIFY_PRESETS]
        self.hosts_spotify_preset = ctk.CTkOptionMenu(
            preset_row, values=titles, width=320,
            font=ctk.CTkFont(size=11), dropdown_font=ctk.CTkFont(size=11))
        self.hosts_spotify_preset.grid(row=0, column=1, padx=(0, 8), sticky="w")

        preferred = self.cfg.get("hosts_spotify_ip",
                                 hosts_manager.DEFAULT_SPOTIFY_IP)
        preset = hosts_manager.SPOTIFY_PRESET_BY_IP.get(str(preferred))
        if preset:
            self.hosts_spotify_preset.set(preset.title)

        self.hosts_test_btn = ctk.CTkButton(
            preset_row, text="🔍  Проверить пресеты",
            command=self._on_hosts_test_spotify, width=180, height=30)
        self.hosts_test_btn.grid(row=0, column=2, padx=(0, 8), sticky="w")
        self.hosts_buttons.append(self.hosts_test_btn)

        self.hosts_spotify_test = ctk.CTkLabel(
            body, text="Проверка покажет, какие IP сейчас отвечают TLS.",
            anchor="w", justify="left", wraplength=980,
            text_color=("gray45", "gray60"), font=ctk.CTkFont(size=11))
        self.hosts_spotify_test.grid(row=2, column=0, columnspan=2,
                                     padx=4, pady=(0, 6), sticky="w")

        ctk.CTkLabel(
            body,
            text=("После включения перезапустите Spotify. Регион аккаунта "
                  "(Account → Edit personal info) должен совпадать с регионом "
                  "прокси. Чтобы статус появился в Discord, отвяжите и заново "
                  "привяжите Spotify в Manage Apps."),
            anchor="w", justify="left", wraplength=980,
            text_color=("gray45", "gray60"), font=ctk.CTkFont(size=11)).grid(
            row=3, column=0, columnspan=2, padx=4, pady=0, sticky="w")

        # ---- Как это устроено ----
        card, body = self._make_card(tab, title="Как это устроено")
        card.grid(row=3, column=0, padx=PAD_SECTION, pady=4, sticky="ew")
        ctk.CTkLabel(
            body,
            text=("Записи хранятся одним блоком между маркерами "
                  "«ZapretManager BEGIN/END». Остальной hosts, включая ваши "
                  "ручные строки, не меняется. Перед каждой записью создаётся "
                  "резервная копия рядом с файлом (hosts.zm-backup-…), после "
                  "записи сбрасывается DNS-кэш. Для изменения нужны права "
                  "администратора — приложение запрашивает их при старте."),
            anchor="w", justify="left", wraplength=980,
            text_color=("gray45", "gray60"), font=ctk.CTkFont(size=11)).grid(
            row=0, column=0, padx=4, pady=0, sticky="w")

        ctk.CTkLabel(tab, text="Журнал:", anchor="w",
                     font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=4, column=0, padx=PAD_SECTION + 6, pady=(6, 0), sticky="w")
        self.hosts_log = ctk.CTkTextbox(tab, wrap="word", height=110)
        self.hosts_log.grid(row=5, column=0, padx=PAD_SECTION,
                            pady=(4, PAD_SECTION), sticky="nsew")

    def _selected_spotify_preset(self):
        title = self.hosts_spotify_preset.get()
        return hosts_manager.SPOTIFY_PRESET_BY_TITLE.get(title)

    def _selected_discord_voice_preset(self):
        title = self.hosts_discord_voice_preset.get()
        return hosts_manager.DISCORD_VOICE_PRESET_BY_TITLE.get(title)

    def _refresh_hosts_status(self) -> None:
        state = self.hosts.check()

        active = []
        if state.discord_active:
            active.append("Discord")
        if state.discord_voice_ip:
            active.append(f"голос Discord ({state.discord_voice_ip})")
        if state.spotify_ip:
            active.append(f"Spotify ({state.spotify_ip})")

        if state.error:
            status = "Не удалось прочитать hosts"
            color = STATUS_ERROR
        elif active:
            status = ("Активен: " if len(active) == 1 else "Активны: ") + \
                ", ".join(active)
            color = STATUS_OK
        elif state.entries:
            status = "В hosts есть записи Zapret Manager"
            color = STATUS_WARN
        elif (state.manual_discord_ip or state.manual_spotify_ip
              or state.manual_discord_voice_ip):
            parts = []
            if state.manual_discord_ip:
                parts.append(f"Discord вручную: {state.manual_discord_ip}")
            if state.manual_discord_voice_ip:
                parts.append(
                    f"Голос Discord вручную: {state.manual_discord_voice_ip}")
            if state.manual_spotify_ip:
                parts.append(f"Spotify вручную: {state.manual_spotify_ip}")
            status = " • ".join(parts) + " (не в блоке)"
            color = STATUS_WARN
        else:
            status = "Фиксы не включены"
            color = STATUS_NEUTRAL

        self.hosts_status.configure(text=status, text_color=color)
        self.hosts_indicator.configure(text_color=color)

        details = [f"Файл: {state.hosts_path}"]
        if not state.is_admin:
            details.append("нет прав администратора — запись недоступна")
        if state.last_backup:
            details.append(f"последний бэкап: {state.last_backup.name}")
        details.append(f"записей в блоке: {len(state.entries)}")
        if state.error:
            details.append(state.error)
        self.hosts_details.configure(text="   •   ".join(details))

        if self.hosts_discord_var.get() != state.discord_active:
            self.hosts_discord_var.set(state.discord_active)

        voice_preset = (
            hosts_manager.DISCORD_VOICE_PRESET_BY_IP.get(state.discord_voice_ip)
            if state.discord_voice_ip else None
        )
        if self.hosts_discord_voice_var.get() != bool(voice_preset):
            self.hosts_discord_voice_var.set(bool(voice_preset))
        if voice_preset:
            self.hosts_discord_voice_preset.set(voice_preset.title)

        spotify_preset = (
            hosts_manager.SPOTIFY_PRESET_BY_IP.get(state.spotify_ip)
            if state.spotify_ip else None
        )
        if self.hosts_spotify_var.get() != bool(spotify_preset):
            self.hosts_spotify_var.set(bool(spotify_preset))
        if spotify_preset:
            self.hosts_spotify_preset.set(spotify_preset.title)

        try:
            self.hosts_apply_btn.configure(
                state="normal" if state.is_admin else "disabled")
        except Exception:
            pass

    def _on_hosts_apply(self) -> None:
        entries: list[hosts_manager.HostEntry] = []
        if self.hosts_discord_var.get():
            entries.extend(hosts_manager.DISCORD_PRESET.entries)

        voice_preset = None
        if self.hosts_discord_voice_var.get():
            voice_preset = self._selected_discord_voice_preset()
            if voice_preset is None:
                messagebox.showwarning("Hosts",
                                       "Не выбран узел для голоса Discord.",
                                       parent=self)
                return
            entries.extend(voice_preset.entries)

        spotify_preset = None
        if self.hosts_spotify_var.get():
            spotify_preset = self._selected_spotify_preset()
            if spotify_preset is None:
                messagebox.showwarning("Hosts",
                                       "Не выбран пресет Spotify.",
                                       parent=self)
                return
            entries.extend(spotify_preset.entries)

        if not entries:
            messagebox.showinfo(
                "Hosts", "Сначала включите хотя бы один фикс.", parent=self)
            return

        if not messagebox.askyesno(
            "Изменить hosts",
            f"Будет изменён системный файл hosts.\n\n"
            f"Записей: {len(entries)}.\n"
            f"Перед изменением создаётся резервная копия.\n\nПродолжить?",
            parent=self,
        ):
            return

        def done(res) -> None:
            self.log("hosts", f"→ {res.summary()}")
            if res.backup:
                self.log("hosts", f"   бэкап: {res.backup.name}")
            self._refresh_hosts_status()
            if res.ok:
                self.cfg.set("hosts_discord_enabled",
                             self.hosts_discord_var.get())
                self.cfg.set("hosts_discord_voice_enabled",
                             self.hosts_discord_voice_var.get())
                if voice_preset:
                    self.cfg.set("hosts_discord_voice_ip",
                                 voice_preset.entries[0].ip)
                self.cfg.set("hosts_spotify_enabled",
                             self.hosts_spotify_var.get())
                if spotify_preset:
                    self.cfg.set("hosts_spotify_ip",
                                 spotify_preset.entries[0].ip)
                self.cfg.save()
                self.set_status("hosts обновлён")
                extra = ("\n\nПерезапустите Discord, чтобы подключились "
                         "голосовые чаты." if voice_preset else "")
                messagebox.showinfo(
                    "Hosts",
                    "Готово. Записи применены, DNS-кэш сброшен." + extra,
                    parent=self)
            else:
                self.set_status("Не удалось изменить hosts")
                messagebox.showerror("Hosts", res.message, parent=self)

        self._run_async(
            "Обновление hosts",
            work=lambda: self.hosts.apply(entries),
            on_done=done,
            tab="hosts",
        )

    def _on_hosts_clear(self) -> None:
        if not messagebox.askyesno(
            "Удалить правки",
            "Удалить все записи Zapret Manager из hosts?\n"
            "Остальные строки файла останутся как есть.",
            parent=self,
        ):
            return

        def done(res) -> None:
            self.log("hosts", f"→ {res.summary()}")
            self._refresh_hosts_status()
            if res.ok:
                self.cfg.set("hosts_discord_enabled", False)
                self.cfg.set("hosts_discord_voice_enabled", False)
                self.cfg.set("hosts_spotify_enabled", False)
                self.cfg.save()
                self.set_status("Записи удалены")
            else:
                self.set_status("Не удалось изменить hosts")

        self._run_async("Удаление записей", work=self.hosts.clear,
                        on_done=done, tab="hosts")

    def _on_hosts_open(self) -> None:
        try:
            subprocess.Popen(["notepad.exe", str(self.hosts.path)])
        except Exception:
            try:
                os.startfile(str(self.hosts.path))
            except Exception as e:
                self.set_status(f"Не удалось открыть hosts: {e}")

    def _on_hosts_test_spotify(self) -> None:
        def work():
            results = []
            for preset in hosts_manager.SPOTIFY_PRESETS:
                ok, error = self.hosts.test_preset(preset)
                results.append((preset, ok, error))
            return results

        def done(results) -> None:
            lines = []
            working = []
            for preset, ok, error in results:
                ip = preset.entries[0].ip
                mark = "✓" if ok else "✗"
                line = f"{mark} {ip}"
                if not ok:
                    line += f" — {error}"
                lines.append(line)
                if ok:
                    working.append(preset)
                self.log("hosts",
                         f"проверка {ip}: {'OK' if ok else error}")

            color = STATUS_OK if working else STATUS_ERROR
            self.hosts_spotify_test.configure(text="\n".join(lines),
                                              text_color=color)

            if working:
                self.hosts_spotify_preset.set(working[0].title)
                self.hosts_spotify_var.set(True)
                self.set_status(f"Рабочих пресетов Spotify: {len(working)}")
            else:
                self.set_status("Ни один пресет Spotify не ответил")

        self._run_async("Проверка пресетов Spotify", work=work,
                        on_done=done, tab="hosts")

    def _on_hosts_test_discord_voice(self) -> None:
        def work():
            results = []
            for preset in hosts_manager.DISCORD_VOICE_PRESETS:
                ok, error = self.hosts.test_preset(preset)
                results.append((preset, ok, error))
            return results

        def done(results) -> None:
            lines = []
            working = []
            for preset, ok, error in results:
                ip = preset.entries[0].ip
                mark = "✓" if ok else "✗"
                line = f"{mark} {ip}"
                if not ok:
                    line += f" — {error}"
                lines.append(line)
                if ok:
                    working.append(preset)
                self.log("hosts",
                         f"проверка голоса {ip}: {'OK' if ok else error}")

            color = STATUS_OK if working else STATUS_ERROR
            self.hosts_discord_voice_test.configure(
                text="   ".join(lines), text_color=color)

            if working:
                self.hosts_discord_voice_preset.set(working[0].title)
                self.hosts_discord_voice_var.set(True)
                self.set_status(
                    f"Рабочих узлов голоса Discord: {len(working)}")
            else:
                self.set_status("Ни один узел голоса Discord не ответил")

        self._run_async("Проверка узлов голоса Discord", work=work,
                        on_done=done, tab="hosts")

    # ============================================================
    #  ВКЛАДКА НАСТРОЙКИ
    # ============================================================

    def _build_settings_tab(self) -> None:
        tab = self.tab_settings
        tab.grid_columnconfigure(0, weight=1)

        card, body = self._make_card(tab, title="Рабочие папки")
        card.grid(row=0, column=0, padx=PAD_SECTION, pady=(PAD_SECTION, 4), sticky="ew")

        tiles = ctk.CTkFrame(body, fg_color="transparent")
        tiles.grid(row=0, column=0, sticky="ew")
        tiles.grid_columnconfigure((0, 1), weight=1, uniform="tiles")

        self._make_path_tile(
            tiles, col=0,
            icon="📂",
            title="Рабочая папка",
            subtitle="config, logs, zapret, tgproxy",
            path=APP_DATA_DIR,
            command=self._on_open_data_dir,
        )
        self._make_path_tile(
            tiles, col=1,
            icon="💾",
            title="Папка приложения",
            subtitle="exe и библиотеки",
            path=APP_INSTALL_DIR,
            command=self._on_open_install_dir,
        )

        card, body = self._make_card(tab, title="Автозапуск с Windows")
        card.grid(row=1, column=0, padx=PAD_SECTION, pady=4, sticky="ew")

        self.autostart_var = ctk.BooleanVar(value=autostart.is_enabled())
        self.autostart_checkbox = ctk.CTkCheckBox(
            body, text="Запускать Zapret Manager при входе в Windows",
            variable=self.autostart_var, command=self._on_toggle_autostart,
            font=ctk.CTkFont(size=12, weight="bold"))
        self.autostart_checkbox.grid(row=0, column=0, padx=4, pady=(0, 8), sticky="w")

        ctk.CTkLabel(
            body,
            text=("Приложение будет запускаться автоматически при входе в систему. "
                  "Настройка хранится в HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run."),
            anchor="w", justify="left", wraplength=900,
            text_color=("gray45", "gray60"), font=ctk.CTkFont(size=11)).grid(
            row=1, column=0, padx=4, pady=0, sticky="w")

    def _make_path_tile(self, parent, *, col, icon, title, subtitle, path, command) -> None:
        tile = ctk.CTkFrame(parent, corner_radius=10, fg_color=TILE_FG,
                            border_width=1, border_color=CARD_BORDER)
        tile.grid(row=0, column=col, padx=6, pady=4, sticky="nsew")
        tile.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(tile, text=icon, font=ctk.CTkFont(size=26)).grid(
            row=0, column=0, rowspan=2, padx=(14, 10), pady=(14, 0), sticky="n")

        ctk.CTkLabel(tile, text=title, anchor="w",
                     font=ctk.CTkFont(size=13, weight="bold")).grid(
            row=0, column=1, padx=(0, 14), pady=(14, 2), sticky="ew")
        ctk.CTkLabel(tile, text=subtitle, anchor="w",
                     text_color=("gray45", "gray60"), font=ctk.CTkFont(size=10)).grid(
            row=1, column=1, padx=(0, 14), pady=(0, 8), sticky="ew")

        ctk.CTkLabel(tile, text=str(path), anchor="w", justify="left",
                     font=ctk.CTkFont(size=10, family="Consolas"),
                     text_color=("gray30", "gray70"),
                     wraplength=400).grid(
            row=2, column=0, columnspan=2, padx=14, pady=(0, 10), sticky="ew")

        ctk.CTkButton(tile, text="Открыть папку", command=command,
                      width=180, height=32).grid(
            row=3, column=0, columnspan=2, padx=14, pady=(0, 14), sticky="w")

    # ---- Автозапуск ----

    def _on_toggle_autostart(self) -> None:
        desired = self.autostart_var.get()
        if desired:
            ok = autostart.enable()
            if ok:
                self.log("updates", "→ Автозапуск включён")
                self.set_status("Автозапуск включён")
            else:
                self.autostart_var.set(False)
                self.set_status("Не удалось включить автозапуск")
        else:
            ok = autostart.disable()
            if ok:
                self.log("updates", "→ Автозапуск выключен")
                self.set_status("Автозапуск выключен")
            else:
                self.autostart_var.set(True)
                self.set_status("Не удалось выключить автозапуск")

    def _on_open_data_dir(self) -> None:
        try:
            os.startfile(str(APP_DATA_DIR))
        except Exception as e:
            self.set_status(f"Не удалось открыть: {e}")

    def _on_open_install_dir(self) -> None:
        try:
            os.startfile(str(APP_INSTALL_DIR))
        except Exception as e:
            self.set_status(f"Не удалось открыть: {e}")

    # ============================================================
    #  Общие утилиты
    # ============================================================

    def log(self, tab: str, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")

        target = {"zapret": self.zapret_log, "tgproxy": self.tgproxy_log,
                  "hosts": self.hosts_log, "updates": self.updates_log}.get(tab)
        if target is not None:
            target.insert("end", message + "\n")
            try:
                total = int(target.index("end-1c").split(".")[0])
                if total > MAX_LOG_LINES:
                    target.delete("1.0", f"{total - MAX_LOG_LINES}.0")
            except Exception:
                pass
            target.see("end")
        else:
            print(f"[log/{tab}] {message}")

        try:
            with self.log_file.open("a", encoding="utf-8") as f:
                for line in message.splitlines() or [""]:
                    f.write(f"[{ts}] [{tab}] {line}\n")
        except OSError as e:
            print(f"[log] не удалось записать в файл: {e}")

    def _set_buttons_state(self, tab: str, enabled: bool) -> None:
        buttons_map = {
            "zapret": getattr(self, "zapret_buttons", []),
            "tgproxy": getattr(self, "tgproxy_buttons", []),
            "hosts": getattr(self, "hosts_buttons", []),
            "updates": getattr(self, "updates_buttons", []),
        }
        for btn in buttons_map.get(tab, []):
            try:
                btn.configure(state="normal" if enabled else "disabled")
            except Exception:
                pass

    def _run_async(self, description: str, work: Callable,
                   on_done: Callable, tab: str) -> None:
        self.set_status(f"{description}...")
        self._set_buttons_state(tab, False)

        def runner() -> None:
            try:
                result = work()
                self.after(0, lambda: self._finish_async(tab, on_done, result, None))
            except Exception as e:
                err = "".join(traceback.format_exception_only(type(e), e)).strip()
                self.after(0, lambda: self._finish_async(tab, on_done, None, err))

        threading.Thread(target=runner, daemon=True).start()

    def _finish_async(self, tab: str, on_done: Callable, result, error: str | None) -> None:
        self._set_buttons_state(tab, True)
        if error:
            self.log(tab, f"✗ Ошибка: {error}")
            self.set_status("Ошибка — подробности в журнале")
            return
        try:
            on_done(result)
        except Exception as e:
            self.log(tab, f"✗ Ошибка обработчика: {e}")
            self.set_status("Ошибка — подробности в журнале")
