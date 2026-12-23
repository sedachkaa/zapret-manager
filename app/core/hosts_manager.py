"""
Безопасное управление системным файлом hosts.

Все записи приложения хранятся в одном блоке с маркерами:

    # >>> ZapretManager BEGIN (managed automatically) >>>
    74.125.205.207   discord-attachments-uploads-prd.storage.googleapis.com
    # <<< ZapretManager END <<<

Поэтому чужие строки (ручные записи, другие программы) не затрагиваются:
блок заменяется целиком, остальной файл сохраняется как есть.

Перед каждым изменением создаётся резервная копия рядом с hosts
(hosts.zm-backup-ГГГГММДД-ЧЧММСС). После записи сбрасывается DNS-кэш.
"""

from __future__ import annotations

import base64
import ctypes
import os
import re
import shutil
import socket
import ssl
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

BEGIN_MARKER = "# >>> ZapretManager BEGIN (managed automatically) >>>"
END_MARKER = "# <<< ZapretManager END <<<"

HOSTS_PATH = (
    Path(os.environ.get("SystemRoot", r"C:\Windows"))
    / "System32" / "drivers" / "etc" / "hosts"
)

BACKUP_KEEP = 10


@dataclass(frozen=True)
class HostEntry:
    """Одна строка hosts: IP и имя узла."""

    ip: str
    host: str

    def line(self) -> str:
        return f"{self.ip:<16} {self.host}"


@dataclass(frozen=True)
class HostsPreset:
    """Набор записей, который включается одной галочкой."""

    id: str
    title: str
    description: str
    entries: tuple[HostEntry, ...]
    # Способ проверки узла: "tls" — только сертификат, "discord_voice" —
    # TLS + WebSocket-рукопожатие и OP_HELLO голосового сервера Discord.
    probe_kind: str = "tls"


@dataclass
class HostsResult:
    action: str
    ok: bool
    message: str = ""
    backup: Path | None = None

    def summary(self) -> str:
        prefix = "OK" if self.ok else "ОШИБКА"
        text = f"[{self.action}] {prefix}"
        if self.message:
            text += f": {self.message}"
        return text


@dataclass
class HostsState:
    hosts_path: Path
    exists: bool
    is_admin: bool
    entries: list[HostEntry]
    last_backup: Path | None
    discord_active: bool
    spotify_ip: str | None
    error: str = ""
    manual_discord_ip: str | None = None
    manual_spotify_ip: str | None = None
    discord_voice_ip: str | None = None
    manual_discord_voice_ip: str | None = None


# --- Пресеты -------------------------------------------------------------

DISCORD_UPLOAD_HOST = "discord-attachments-uploads-prd.storage.googleapis.com"
DISCORD_UPLOAD_IP = "74.125.205.207"

DISCORD_PRESET = HostsPreset(
    id="discord",
    title="Discord — загрузка вложений",
    description=(
        "Discord заливает картинки и файлы в Google Cloud Storage, а GCS "
        "отдаёт для Крыма 403 «service is not available in your location». "
        f"Запись направляет {DISCORD_UPLOAD_HOST} на рабочий узел Google "
        f"({DISCORD_UPLOAD_IP}). Текстовые сообщения работают и без неё."
    ),
    entries=(HostEntry(DISCORD_UPLOAD_IP, DISCORD_UPLOAD_HOST),),
)

DISCORD_VOICE_HOST = "eeu.discord.media"

DISCORD_VOICE_DESCRIPTION = (
    "Голосовые чаты и звонки идут через "
    f"wss://{DISCORD_VOICE_HOST}. Если этот адрес не отвечает у вашего "
    "провайдера, запись направит его на узел Cloudflare с голосовым сервером "
    "Discord. После включения перезапустите Discord."
)

# Узлы Cloudflare, которые принимают SNI eeu.discord.media и отдают
# голосовой OP_HELLO. Основной проверен на живом подключении; остальные —
# резервные, их можно проверить кнопкой в интерфейсе.
_DISCORD_VOICE_IPS = (
    ("162.159.129.235", "Основной узел"),
    ("162.159.128.235", "Альтернатива 1"),
    ("162.159.130.235", "Альтернатива 2"),
    ("162.159.137.234", "Альтернатива 3"),
    ("162.159.138.234", "Альтернатива 4"),
)

DISCORD_VOICE_PRESETS: tuple[HostsPreset, ...] = tuple(
    HostsPreset(
        id=f"discord_voice:{ip}",
        title=f"{label} — {ip}",
        description=DISCORD_VOICE_DESCRIPTION,
        entries=(HostEntry(ip, DISCORD_VOICE_HOST),),
        probe_kind="discord_voice",
    )
    for ip, label in _DISCORD_VOICE_IPS
)

DEFAULT_DISCORD_VOICE_IP = _DISCORD_VOICE_IPS[0][0]

DISCORD_VOICE_PRESET_BY_IP = {
    preset.entries[0].ip: preset for preset in DISCORD_VOICE_PRESETS
}
DISCORD_VOICE_PRESET_BY_TITLE = {
    preset.title: preset for preset in DISCORD_VOICE_PRESETS
}

SPOTIFY_DOMAINS = (
    "gew1-spclient.spotify.com",
    "login5.spotify.com",
    "api.spotify.com",
    "accounts.spotify.com",
    "aet.spotify.com",
    "open.spotify.com",
    "spotifycdn.com",
    "www.spotify.com",
    "spclient.wg.spotify.com",
    "api-partner.spotify.com",
    "encore.scdn.co",
    "i.scdn.co",
    "image-cdn-ak.spotifycdn.com",
)

# IP-адреса из гайда. На момент релиза рабочим был 217.60.179.6 —
# остальные оставлены как альтернативы и проверяются кнопкой в интерфейсе.
_SPOTIFY_IPS = (
    ("217.60.179.6", "Альтернатива 1 — проверена"),
    ("193.233.112.68", "Основная из гайда"),
    ("188.130.251.99", "Альтернатива 2"),
    ("37.221.93.141", "Альтернатива 3"),
    ("45.13.237.213", "Альтернатива 4"),
    ("5.175.161.3", "Альтернатива 5"),
)

SPOTIFY_PRESETS: tuple[HostsPreset, ...] = tuple(
    HostsPreset(
        id=f"spotify:{ip}",
        title=f"{label} — {ip}",
        description=(
            "Все домены Spotify направляются на выбранный прокси-узел. "
            "После включения перезапустите Spotify."
        ),
        entries=tuple(HostEntry(ip, domain) for domain in SPOTIFY_DOMAINS),
    )
    for ip, label in _SPOTIFY_IPS
)

DEFAULT_SPOTIFY_IP = _SPOTIFY_IPS[0][0]

SPOTIFY_PRESET_BY_IP = {preset.entries[0].ip: preset for preset in SPOTIFY_PRESETS}
SPOTIFY_PRESET_BY_TITLE = {preset.title: preset for preset in SPOTIFY_PRESETS}


# --- Менеджер ------------------------------------------------------------

class HostsManager:
    """Чтение и безопасное изменение файла hosts."""

    def __init__(self, path: Path | None = None) -> None:
        self.path: Path = Path(path) if path else HOSTS_PATH

    # ---- проверки ------------------------------------------------------

    def is_admin(self) -> bool:
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    def exists(self) -> bool:
        return self.path.exists()

    # ---- чтение / запись ----------------------------------------------

    def _read(self) -> tuple[str, str]:
        raw = self.path.read_bytes()
        for encoding in ("utf-8", "cp1251"):
            try:
                return raw.decode(encoding), encoding
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace"), "utf-8"

    def _split_block(self, text: str,
                     managed_hosts: set[str] | None = None) -> tuple[str, str]:
        """
        Убирает управляемый блок из текста.

        Если передан managed_hosts, заодно убирает строки вне блока,
        которые уже привязывают эти же имена (чтобы не было дублей и
        старых записей с другим IP, которые перекрыли бы новые).

        Возвращает (остальной текст без лишних пустых строк в конце,
        используемый перевод строки).
        """
        newline = "\r\n" if "\r\n" in text else "\n"
        kept: list[str] = []
        inside = False

        for line in text.splitlines():
            stripped = line.strip()
            if stripped == BEGIN_MARKER:
                inside = True
                continue
            if stripped == END_MARKER:
                inside = False
                continue
            if inside:
                continue
            if managed_hosts:
                content = stripped.split("#", 1)[0].strip()
                parts = content.split()
                if len(parts) >= 2 and any(
                    token.lower() in managed_hosts for token in parts[1:]
                ):
                    continue
            kept.append(line)

        while kept and not kept[-1].strip():
            kept.pop()

        return newline.join(kept), newline

    def managed_entries(self) -> list[HostEntry]:
        """Записи внутри блока Zapret Manager (без чтения всего файла в UI)."""
        try:
            text, _ = self._read()
        except OSError:
            return []
        return self._parse_entries(text)

    def _parse_entries(self, text: str) -> list[HostEntry]:
        entries: list[HostEntry] = []
        inside = False
        for line in text.splitlines():
            stripped = line.strip()
            if stripped == BEGIN_MARKER:
                inside = True
                continue
            if stripped == END_MARKER:
                inside = False
                continue
            if not inside:
                continue
            content = stripped.split("#", 1)[0].strip()
            parts = content.split()
            if len(parts) >= 2:
                entries.append(HostEntry(parts[0], parts[1]))
        return entries

    @staticmethod
    def _manual_ip(text: str, host: str) -> str | None:
        """IP из ручной (вне блока) строки hosts для указанного имени."""
        inside = False
        target = host.lower()
        for line in text.splitlines():
            stripped = line.strip()
            if stripped == BEGIN_MARKER:
                inside = True
                continue
            if stripped == END_MARKER:
                inside = False
                continue
            if inside:
                continue
            content = stripped.split("#", 1)[0].strip()
            parts = content.split()
            if len(parts) >= 2 and parts[1].lower() == target:
                return parts[0]
        return None

    def _backup(self) -> Path | None:
        try:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            dst = self.path.with_name(f"{self.path.name}.zm-backup-{stamp}")
            counter = 2
            while dst.exists():
                dst = self.path.with_name(f"{self.path.name}.zm-backup-{stamp}-{counter}")
                counter += 1
            shutil.copy2(self.path, dst)
            self._prune_backups()
            return dst
        except OSError as e:
            print(f"[hosts] не удалось сделать бэкап: {e}")
            return None

    def _prune_backups(self) -> None:
        try:
            backups = sorted(
                self.path.parent.glob(f"{self.path.name}.zm-backup-*"),
                key=lambda p: p.stat().st_mtime,
            )
            for old in backups[:-BACKUP_KEEP]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def _write(self, text: str, encoding: str) -> None:
        data = text.encode(encoding, errors="replace")
        tmp = self.path.with_name(self.path.name + ".zm-tmp")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, self.path)
        except OSError:
            # Фолбэк: прямая запись, если заменить файл не дали.
            try:
                tmp.unlink()
            except OSError:
                pass
            with self.path.open("wb") as f:
                f.write(data)

    @staticmethod
    def _flush_dns() -> None:
        try:
            subprocess.run(
                ["ipconfig", "/flushdns"],
                capture_output=True,
                timeout=15,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as e:
            print(f"[hosts] не удалось сбросить DNS-кэш: {e}")

    @staticmethod
    def _dedupe(entries: Iterable[HostEntry]) -> list[HostEntry]:
        seen: set[tuple[str, str]] = set()
        result: list[HostEntry] = []
        for entry in entries:
            key = (entry.ip, entry.host)
            if key not in seen:
                seen.add(key)
                result.append(entry)
        return result

    # ---- публичные операции -------------------------------------------

    def apply(self, entries: Iterable[HostEntry], *, action: str = "apply") -> HostsResult:
        """Заменить управляемый блок новым набором записей."""
        entries = self._dedupe(entries)

        if not self.path.exists():
            return HostsResult(action, False, f"файл не найден: {self.path}")

        try:
            original, encoding = self._read()
        except OSError as e:
            return HostsResult(action, False, f"не удалось прочитать hosts: {e}")

        body, newline = self._split_block(
            original,
            {entry.host.lower() for entry in entries} if entries else None,
        )

        block = ""
        if entries:
            lines = [BEGIN_MARKER]
            lines.extend(entry.line() for entry in entries)
            lines.append(END_MARKER)
            block = newline.join(lines)

        parts = [part for part in (body, block) if part]
        new_text = newline.join(parts)
        if new_text:
            new_text += newline

        if new_text == original:
            return HostsResult(action, True, "изменений нет")

        backup = self._backup()
        try:
            self._write(new_text, encoding)
        except OSError as e:
            return HostsResult(action, False, f"не удалось записать hosts: {e}", backup)

        self._flush_dns()
        return HostsResult(action, True, f"записей: {len(entries)}", backup)

    def clear(self) -> HostsResult:
        """Убрать все записи Zapret Manager, не трогая остальной файл."""
        return self.apply([], action="clear")

    def check(self) -> HostsState:
        exists = self.path.exists()
        is_admin = self.is_admin()

        if not exists:
            return HostsState(self.path, False, is_admin, [], None, False, None,
                              error="файл hosts не найден")

        try:
            text, _ = self._read()
        except OSError as e:
            return HostsState(self.path, True, is_admin, [], None, False, None,
                              error=f"не удалось прочитать hosts: {e}")

        entries = self._parse_entries(text)
        present = {(entry.ip, entry.host) for entry in entries}

        discord_active = all(
            (entry.ip, entry.host) in present for entry in DISCORD_PRESET.entries
        )

        discord_voice_ip: str | None = None
        for preset in DISCORD_VOICE_PRESETS:
            if all((entry.ip, entry.host) in present for entry in preset.entries):
                discord_voice_ip = preset.entries[0].ip
                break

        spotify_ip: str | None = None
        for preset in SPOTIFY_PRESETS:
            if all((entry.ip, entry.host) in present for entry in preset.entries):
                spotify_ip = preset.entries[0].ip
                break

        manual_discord_ip = self._manual_ip(text, DISCORD_UPLOAD_HOST)
        manual_discord_voice_ip = self._manual_ip(text, DISCORD_VOICE_HOST)
        manual_spotify_ip = None
        for domain in SPOTIFY_DOMAINS:
            manual_spotify_ip = self._manual_ip(text, domain)
            if manual_spotify_ip:
                break

        try:
            backups = sorted(
                self.path.parent.glob(f"{self.path.name}.zm-backup-*"),
                key=lambda p: p.stat().st_mtime,
            )
            last_backup = backups[-1] if backups else None
        except OSError:
            last_backup = None

        return HostsState(
            hosts_path=self.path,
            exists=True,
            is_admin=is_admin,
            entries=entries,
            last_backup=last_backup,
            discord_active=discord_active,
            spotify_ip=spotify_ip,
            manual_discord_ip=manual_discord_ip,
            manual_spotify_ip=manual_spotify_ip,
            discord_voice_ip=discord_voice_ip,
            manual_discord_voice_ip=manual_discord_voice_ip,
        )

    # ---- проверка доступности -----------------------------------------

    @staticmethod
    def probe(host: str, ip: str, *, timeout: float = 6.0) -> tuple[bool, str]:
        """
        Проверяет, что по адресу ip:443 отвечает TLS с сертификатом для host.

        Именно TLS-рукопожатие отличает рабочий прокси-узел от заглушки:
        заглушки рвут соединение или отдают чужой сертификат.
        """
        context = ssl.create_default_context()
        try:
            with socket.create_connection((ip, 443), timeout=timeout) as raw:
                with context.wrap_socket(raw, server_hostname=host) as tls:
                    if not tls.getpeercert():
                        return False, "нет сертификата"
            return True, ""
        except ssl.SSLError as e:
            reason = getattr(e, "reason", None) or str(e)
            return False, f"TLS: {reason}"
        except OSError as e:
            return False, str(e)

    @staticmethod
    def probe_voice(host: str, ip: str, *, timeout: float = 6.0) -> tuple[bool, str]:
        """
        Проверяет голосовой узел Discord: TLS с сертификатом для host,
        WebSocket-рукопожатие (101) и OP_HELLO от голосового сервера.

        Одного TLS недостаточно: прокси может отдать сертификат,
        но не пропустить WebSocket до голосового бэкенда Discord.
        """
        context = ssl.create_default_context()
        try:
            with socket.create_connection((ip, 443), timeout=timeout) as raw:
                with context.wrap_socket(raw, server_hostname=host) as tls:
                    if not tls.getpeercert():
                        return False, "нет сертификата"
                    tls.settimeout(timeout)
                    key = base64.b64encode(os.urandom(16)).decode("ascii")
                    request = (
                        "GET /1/ HTTP/1.1\r\n"
                        f"Host: {host}\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\n"
                        "Sec-WebSocket-Version: 13\r\n\r\n"
                    )
                    tls.sendall(request.encode("ascii"))

                    data = b""
                    while b"\r\n\r\n" not in data and len(data) < 16384:
                        chunk = tls.recv(4096)
                        if not chunk:
                            break
                        data += chunk

                    head, sep, rest = data.partition(b"\r\n\r\n")
                    if not sep:
                        return False, "нет ответа WebSocket"
                    status = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
                    parts = status.split()
                    if len(parts) < 2 or parts[1] != "101":
                        return False, f"WebSocket: {status}"

                    # OP_HELLO может прийти отдельным пакетом после заголовков.
                    while not re.search(r'"op"\s*:\s*8', rest.decode("latin-1", "replace")):
                        try:
                            chunk = tls.recv(4096)
                        except socket.timeout:
                            break
                        if not chunk:
                            break
                        rest += chunk
                        if len(rest) >= 4096:
                            break
                    if not re.search(r'"op"\s*:\s*8', rest.decode("latin-1", "replace")):
                        return False, "нет OP_HELLO"
            return True, ""
        except ssl.SSLError as e:
            reason = getattr(e, "reason", None) or str(e)
            return False, f"TLS: {reason}"
        except OSError as e:
            return False, str(e)

    def test_preset(self, preset: HostsPreset, *, timeout: float = 6.0) -> tuple[bool, str]:
        if not preset.entries:
            return False, "пустой пресет"
        first = preset.entries[0]
        if preset.probe_kind == "discord_voice":
            return self.probe_voice(first.host, first.ip, timeout=timeout)
        return self.probe(first.host, first.ip, timeout=timeout)
