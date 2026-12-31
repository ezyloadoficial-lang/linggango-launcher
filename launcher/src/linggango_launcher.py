"""
Linggango Launcher v1.4.1 — Open Source Multi-Modpack Launcher (Premium & No Premium)
Powered by minecraft-launcher-lib + CustomTkinter + Pillow.
Supports official Microsoft accounts AND offline/non-premium nicknames,
isolated instances per modpack, LITE/COMPLETO switching, fast resumable downloads,
and incremental-only patch & delta mod updates.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import ctypes
import fnmatch
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import webbrowser
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

import requests

LAUNCHER_VERSION = "1.4.1"
DEFAULT_PACKS_URL = (
    "https://raw.githubusercontent.com/ezyloadoficial-lang/linggango-launcher/main/launcher/packs.json"
)
ADOPTIUM_JAVA17_URL = (
    "https://api.adoptium.net/v3/binary/latest/17/ga/windows/x64/jre/hotspot/normal/eclipse"
)
# Official public Minecraft Launcher OAuth2 client ID (no client secret required)
MS_CLIENT_ID = "00000000402b5328"
MS_REDIRECT_URI = "https://login.live.com/oauth20_desktop.srf"
USER_AGENT = f"LinggangoLauncher/{LAUNCHER_VERSION}"

APPDATA = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
BASE_DIR = APPDATA / "Linggango"
CONFIG_PATH = BASE_DIR / "config.json"
MS_ACCOUNT_PATH = BASE_DIR / "ms_account.json"
CACHE_DIR = BASE_DIR / "cache"
CACHE_PACKS_PATH = CACHE_DIR / "packs_cache.json"
RUNTIME_DIR = BASE_DIR / "runtime"
MC_DIR = BASE_DIR / "minecraft"
INSTANCES_DIR = BASE_DIR / "instances"


def resource_path(rel: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / rel


# ---------------------------------------------------------------------------
# System helpers
# ---------------------------------------------------------------------------

def get_total_ram_gb() -> int:
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        return max(4, round(stat.ullTotalPhys / (1024 ** 3)))
    except Exception:
        return 8


def offline_uuid(username: str) -> str:
    raw = f"OfflinePlayer:{username}".encode("utf-8")
    digest = bytearray(hashlib.md5(raw).digest())
    digest[6] = (digest[6] & 0x0F) | 0x30
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(digest)))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def check_tailscale_status() -> tuple[str, str]:
    exe = shutil.which("tailscale")
    if not exe:
        pf = Path(r"C:\Program Files\Tailscale\tailscale.exe")
        exe = str(pf) if pf.exists() else None
    if not exe:
        return "Red directa / Playit", "#94a3b8"
    try:
        kwargs: dict[str, Any] = {"capture_output": True, "text": True, "timeout": 3}
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000
        res = subprocess.run([exe, "status", "--json"], **kwargs)
        if res.returncode == 0 and res.stdout:
            data = json.loads(res.stdout)
            if data.get("BackendState") == "Running":
                return "Tailscale conectado", "#4ade80"
            return "Tailscale apagado", "#fbbf24"
    except Exception:
        pass
    return "Tailscale instalado", "#94a3b8"


def load_config() -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "auth_mode": "offline",
        "username": "Jugador",
        "saved_usernames": [],
        "selected_pack": "",
        "edition": "lite",
        "ram_gb": 6 if get_total_ram_gb() >= 12 else 4,
        "open_multiplayer": True,
        "on_play": "minimize",
        "fullscreen": False,
        "game_lang": "es_es",
        "extra_jvm_args": "",
        "banner_idx": 0,
        "packs_url": DEFAULT_PACKS_URL,
    }
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                defaults.update(saved)
        except Exception:
            pass
    # Auto-migrate saved packs_url from old maincraGG repo to public linggango-launcher repo
    if "ezyloadoficial-lang/maincraGG/" in str(defaults.get("packs_url", "")):
        defaults["packs_url"] = DEFAULT_PACKS_URL
    return defaults


def save_config(cfg: dict[str, Any]) -> None:
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


def load_ms_account() -> Optional[dict[str, Any]]:
    if not MS_ACCOUNT_PATH.exists():
        return None
    try:
        d = json.loads(MS_ACCOUNT_PATH.read_text(encoding="utf-8"))
        if isinstance(d, dict) and d.get("name") and d.get("refresh_token"):
            return d
    except Exception:
        pass
    return None


def save_ms_account(data: dict[str, Any]) -> None:
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MS_ACCOUNT_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, MS_ACCOUNT_PATH)


def _parse_ver(ver: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(ver or ""))
    return tuple(int(n) for n in nums[:4]) if nums else (0,)


def _format_eta(seconds: float) -> str:
    if seconds <= 0 or seconds > 86400:
        return ""
    s = int(seconds)
    if s >= 3600:
        return f" · ~{s // 3600}h {(s % 3600) // 60}m"
    if s >= 60:
        return f" · ~{s // 60}m {s % 60:02d}s"
    return f" · ~{s}s"


def _safe_subdir(instance_dir: Path, raw_rel: str) -> Path:
    rel = (raw_rel or "mods").replace("\\", "/").strip().strip("/")
    if not rel or rel.startswith("/") or ".." in rel.split("/"):
        rel = "mods"
    target = (instance_dir / rel).resolve()
    root = instance_dir.resolve()
    if not target.is_relative_to(root):
        return (instance_dir / "mods").resolve()
    return target


def load_instance_meta(instance_dir: Path) -> dict[str, Any]:
    meta_path = instance_dir / ".installed_meta.json"
    if meta_path.exists():
        try:
            d = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {"applied_patches": []}


def save_instance_meta(instance_dir: Path, meta: dict[str, Any]) -> None:
    instance_dir.mkdir(parents=True, exist_ok=True)
    meta_path = instance_dir / ".installed_meta.json"
    tmp = meta_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, meta_path)


def is_base_installed(instance_dir: Path, pack: dict[str, Any]) -> bool:
    base_ver = str(pack.get("base_version") or pack["version"])
    meta = load_instance_meta(instance_dir)
    if str(meta.get("base_version", "")) == base_ver and (instance_dir / "mods").exists():
        return True
    legacy = instance_dir / f".base_installed_{base_ver}"
    if legacy.exists() and (instance_dir / "mods").exists():
        return True
    legacy_v = instance_dir / f".base_installed_{pack['version']}"
    if legacy_v.exists() and (instance_dir / "mods").exists():
        return True
    # Auto-adopt pre-seeded instances that already have >=20 mod jars
    mods_dir = instance_dir / "mods"
    if mods_dir.exists() and len(list(mods_dir.glob("*.jar"))) >= 20:
        meta["pack_id"] = pack["id"]
        meta["base_version"] = base_ver
        meta.setdefault("installed_version", pack["version"])
        meta.setdefault("applied_patches", [])
        save_instance_meta(instance_dir, meta)
        legacy.write_text(time.strftime("%Y-%m-%dT%H:%M:%S"), encoding="utf-8")
        return True
    return False


def clear_ms_account() -> None:
    if MS_ACCOUNT_PATH.exists():
        try:
            MS_ACCOUNT_PATH.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Optional NBT servers.dat writer (used only if packs.json sets a non-empty IP)
# ---------------------------------------------------------------------------

def _nbt_write_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack(">H", len(b)) + b


def _nbt_read_str(buf: bytes, pos: int) -> tuple[str, int]:
    ln = struct.unpack_from(">H", buf, pos)[0]
    pos += 2
    return buf[pos:pos + ln].decode("utf-8", errors="replace"), pos + ln


def _nbt_read_payload(tag: int, buf: bytes, pos: int) -> tuple[Any, int]:
    if tag == 1: return struct.unpack_from(">b", buf, pos)[0], pos + 1
    if tag == 2: return struct.unpack_from(">h", buf, pos)[0], pos + 2
    if tag == 3: return struct.unpack_from(">i", buf, pos)[0], pos + 4
    if tag == 4: return struct.unpack_from(">q", buf, pos)[0], pos + 8
    if tag == 5: return struct.unpack_from(">f", buf, pos)[0], pos + 4
    if tag == 6: return struct.unpack_from(">d", buf, pos)[0], pos + 8
    if tag == 7:
        ln = struct.unpack_from(">i", buf, pos)[0]; pos += 4
        return buf[pos:pos + ln], pos + ln
    if tag == 8: return _nbt_read_str(buf, pos)
    if tag == 9:
        it = buf[pos]; pos += 1
        ln = struct.unpack_from(">i", buf, pos)[0]; pos += 4
        arr = []
        for _ in range(ln):
            v, pos = _nbt_read_payload(it, buf, pos)
            arr.append(v)
        return arr, pos
    if tag == 10:
        obj: dict[str, Any] = {}
        while pos < len(buf):
            t = buf[pos]; pos += 1
            if t == 0: break
            nm, pos = _nbt_read_str(buf, pos)
            v, pos = _nbt_read_payload(t, buf, pos)
            obj[nm] = v
        return obj, pos
    if tag == 11:
        ln = struct.unpack_from(">i", buf, pos)[0]; pos += 4
        return list(struct.unpack_from(f">{ln}i", buf, pos)), pos + 4 * ln
    if tag == 12:
        ln = struct.unpack_from(">i", buf, pos)[0]; pos += 4
        return list(struct.unpack_from(f">{ln}q", buf, pos)), pos + 8 * ln
    raise ValueError(f"Unsupported NBT tag: {tag}")


def read_servers_dat(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        buf = path.read_bytes()
        if not buf or buf[0] != 10:
            return []
        _, pos = _nbt_read_str(buf, 1)
        root, _ = _nbt_read_payload(10, buf, pos)
        return [s for s in root.get("servers", []) if isinstance(s, dict) and s.get("ip")]
    except Exception:
        return []


def write_servers_dat(path: Path, servers: list[dict[str, Any]]) -> None:
    out = bytearray([10])
    out.extend(_nbt_write_str(""))
    out.append(9)
    out.extend(_nbt_write_str("servers"))
    out.append(10)
    out.extend(struct.pack(">i", len(servers)))
    for srv in servers:
        out.append(8); out.extend(_nbt_write_str("name")); out.extend(_nbt_write_str(str(srv.get("name", "Server"))))
        out.append(8); out.extend(_nbt_write_str("ip")); out.extend(_nbt_write_str(str(srv.get("ip", ""))))
        out.append(1); out.extend(_nbt_write_str("hidden")); out.extend(struct.pack(">b", int(srv.get("hidden", 0))))
        if "acceptTextures" in srv:
            out.append(1); out.extend(_nbt_write_str("acceptTextures")); out.extend(struct.pack(">b", int(srv["acceptTextures"])))
        out.append(0)
    out.append(0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))


def sync_optional_server_entry(instance_dir: Path, name: str, ip: str) -> None:
    ip = (ip or "").strip()
    if not ip or ip.upper().startswith("PON-AQUI"):
        return
    path = instance_dir / "servers.dat"
    existing = read_servers_dat(path)
    filtered = [s for s in existing if s.get("name") != name and s.get("ip") != ip]
    write_servers_dat(path, [{"name": name, "ip": ip, "hidden": 0, "acceptTextures": 1}] + filtered)


# ---------------------------------------------------------------------------
# FancyMenu auto-open Multiplayer Server List (once per session)
# ---------------------------------------------------------------------------

def set_auto_multiplayer_layout(instance_dir: Path, enabled: bool) -> None:
    fm_dir = instance_dir / "config" / "fancymenu" / "customization"
    layout_path = fm_dir / "rintormell_auto_multiplayer.txt"
    if not enabled:
        if layout_path.exists():
            try:
                layout_path.unlink()
            except OSError:
                pass
        return
    if not fm_dir.exists():
        return
    content = """type = fancymenu_layout

layout-meta {
  identifier = title_screen
  render_custom_elements_behind_vanilla = true
  is_enabled = true
  randommode = false
  randomgroup = 1
  randomonlyfirsttime = false
  layout_index = 99
  [loading_requirement_container_meta:rm-auto-mp-req-0001] = [groups:][instances:]
}

element {
  element_type = ticker
  instance_identifier = rm-auto-mp-ticker-0001
  appearance_delay = no_delay
  fade_in = false
  is_hidden = true
  tick_mode = ONCE_PER_SESSION
  tick_delay = 100
  is_async = false
  ticker_element_executable_block_identifier = rm-auto-mp-block-0001
  [executable_action_instance:rm-auto-mp-action-0001][action_type:opengui] = join_multiplayer_screen
  [executable_block:rm-auto-mp-block-0001][type:generic] = [executables:rm-auto-mp-action-0001;]
  [loading_requirement_container_meta:rm-auto-mp-elem-req-0001] = [groups:][instances:]
}
"""
    layout_path.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# Networking, extraction, Java & Modloader installation
# ---------------------------------------------------------------------------

def fetch_json(url: str, timeout: int = 12) -> dict[str, Any]:
    r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _resolve_download_target(url: str, timeout: int = 20) -> tuple[str, int, bool]:
    """Resolve redirects once to avoid hammering GitHub/CDN redirectors on every chunk."""
    try:
        with requests.head(
            url, headers={"User-Agent": USER_AGENT}, allow_redirects=True, timeout=timeout
        ) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length") or 0)
            accept_ranges = r.headers.get("Accept-Ranges", "").lower() == "bytes"
            return r.url, total, accept_ranges
    except Exception:
        # Fallback: GET with Range: bytes=0-0 to probe redirects & range support
        try:
            with requests.get(
                url,
                headers={"User-Agent": USER_AGENT, "Range": "bytes=0-0"},
                allow_redirects=True,
                stream=True,
                timeout=timeout,
            ) as r:
                cr = r.headers.get("Content-Range", "")
                if r.status_code == 206 and "/" in cr:
                    total_s = cr.rsplit("/", 1)[-1].strip()
                    total = int(total_s) if total_s.isdigit() else 0
                    return r.url, total, True
                total = int(r.headers.get("Content-Length") or 0)
                accept_ranges = r.headers.get("Accept-Ranges", "").lower() == "bytes"
                return r.url, total, accept_ranges
        except Exception:
            return url, 0, False


def _download_single_stream(
    url: str,
    tmp: Path,
    dest: Path,
    state_file: Path,
    total_hint: int,
    accept_ranges: bool,
    progress_cb: Optional[Callable[[float, str], None]],
    label: str,
) -> None:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    chunk_size = 512 * 1024
    max_retries = 4
    t_start = time.time()
    bytes_this_run = 0
    t_last = 0.0

    for attempt in range(1, max_retries + 1):
        try:
            existing = tmp.stat().st_size if tmp.exists() else 0
            headers: dict[str, str] = {}
            mode = "wb"
            if existing > 0 and accept_ranges:
                headers["Range"] = f"bytes={existing}-"
                mode = "ab"
            with session.get(url, headers=headers, stream=True, timeout=(15, 45)) as r:
                if r.status_code == 416 and total_hint > 0 and existing == total_hint:
                    return
                if mode == "ab" and r.status_code != 206:
                    # Server ignored Range; restart cleanly
                    existing = 0
                    mode = "wb"
                r.raise_for_status()
                total = total_hint
                if r.status_code == 206 and "/" in r.headers.get("Content-Range", ""):
                    ts = r.headers["Content-Range"].rsplit("/", 1)[-1].strip()
                    if ts.isdigit():
                        total = int(ts)
                elif not total:
                    cl = int(r.headers.get("Content-Length") or 0)
                    total = cl + (existing if mode == "ab" else 0)
                done = existing
                with open(tmp, mode) as out:
                    for chunk in r.iter_content(chunk_size=chunk_size):
                        if not chunk:
                            continue
                        out.write(chunk)
                        n = len(chunk)
                        done += n
                        bytes_this_run += n
                        now = time.time()
                        if progress_cb and (now - t_last > 0.12 or (total and done >= total)):
                            t_last = now
                            elapsed = max(0.05, now - t_start)
                            spd = (bytes_this_run / (1024 * 1024)) / elapsed
                            if total > 0:
                                eta = _format_eta((total - done) / max(1.0, bytes_this_run / elapsed))
                                progress_cb(
                                    min(1.0, done / total),
                                    f"{label}: {done/(1024*1024):.1f}/{total/(1024*1024):.1f} MB ({spd:.1f} MB/s{eta})",
                                )
                            else:
                                progress_cb(0.5, f"{label}: {done/(1024*1024):.1f} MB ({spd:.1f} MB/s)")
            state_file.unlink(missing_ok=True)
            return
        except Exception as e:
            if attempt >= max_retries:
                raise RuntimeError(f"Error descargando {dest.name}: {e}") from e
            time.sleep(1.5 * attempt)


def download_stream(
    url: str,
    dest: Path,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    label: str = "Descargando",
    expected_sha256: str = "",
    workers: int = 4,
) -> None:
    """Fast 4-connection resumable downloader with live MB/s + ETA and SHA-256 check."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    state_file = dest.with_suffix(dest.suffix + ".part.json")

    final_url, total_size, accept_ranges = _resolve_download_target(url)
    use_parallel = accept_ranges and total_size >= 8 * 1024 * 1024 and workers > 1

    if not use_parallel:
        _download_single_stream(final_url, tmp, dest, state_file, total_size, accept_ranges, progress_cb, label)
    else:
        # Load or initialize resumable range table
        ranges: list[list[int]] = []
        if tmp.exists() and state_file.exists():
            try:
                st = json.loads(state_file.read_text(encoding="utf-8"))
                if (
                    st.get("url") == url
                    and int(st.get("total", -1)) == total_size
                    and isinstance(st.get("ranges"), list)
                    and len(st["ranges"]) == workers
                ):
                    ranges = [[int(a), int(b), int(c)] for a, b, c in st["ranges"]]
            except Exception:
                ranges = []

        if not ranges:
            part_sz = total_size // workers
            ranges = []
            for i in range(workers):
                start = i * part_sz
                end = (total_size - 1) if i == workers - 1 else ((i + 1) * part_sz - 1)
                ranges.append([start, end, start])
            with open(tmp, "wb") as f:
                f.truncate(total_size)
            state_file.write_text(
                json.dumps({"url": url, "total": total_size, "ranges": ranges}),
                encoding="utf-8",
            )

        lock = threading.Lock()
        url_holder = {"url": final_url}
        done_total = sum(cur - start for start, _end, cur in ranges)
        bytes_this_run = 0
        t_start = time.time()
        t_last = {"val": 0.0}
        state_saved = {"val": time.time()}
        chunk_size = 512 * 1024

        def _save_state() -> None:
            try:
                st_tmp = state_file.with_suffix(".json.tmp")
                st_tmp.write_text(
                    json.dumps({"url": url, "total": total_size, "ranges": ranges}),
                    encoding="utf-8",
                )
                os.replace(st_tmp, state_file)
            except OSError:
                pass

        def _worker(idx: int) -> None:
            nonlocal done_total, bytes_this_run
            session = requests.Session()
            session.headers.update({"User-Agent": USER_AGENT})
            max_retries = 4
            for attempt in range(1, max_retries + 1):
                with lock:
                    _start, end, cur = ranges[idx]
                    active_url = url_holder["url"]
                if cur > end:
                    return
                try:
                    with session.get(
                        active_url,
                        headers={"Range": f"bytes={cur}-{end}"},
                        stream=True,
                        timeout=(15, 45),
                    ) as r:
                        if r.status_code in (403, 410):
                            new_u, _, _ = _resolve_download_target(url)
                            with lock:
                                url_holder["url"] = new_u
                            raise RuntimeError(f"URL firmada expirada ({r.status_code}), reintentando...")
                        if r.status_code != 206:
                            raise RuntimeError(f"El servidor respondió HTTP {r.status_code} (esperaba 206)")
                        with open(tmp, "r+b") as out:
                            out.seek(cur)
                            for chunk in r.iter_content(chunk_size=chunk_size):
                                if not chunk:
                                    continue
                                remain = end - cur + 1
                                if len(chunk) > remain:
                                    chunk = chunk[:remain]
                                out.write(chunk)
                                n = len(chunk)
                                cur += n
                                with lock:
                                    ranges[idx][2] = cur
                                    done_total += n
                                    bytes_this_run += n
                                    now = time.time()
                                    if now - state_saved["val"] > 1.5:
                                        state_saved["val"] = now
                                        _save_state()
                                    if progress_cb and (now - t_last["val"] > 0.12 or done_total >= total_size):
                                        t_last["val"] = now
                                        elapsed = max(0.05, now - t_start)
                                        spd = (bytes_this_run / (1024 * 1024)) / elapsed
                                        eta = _format_eta(
                                            (total_size - done_total) / max(1.0, bytes_this_run / elapsed)
                                        )
                                        progress_cb(
                                            min(1.0, done_total / total_size),
                                            f"{label}: {done_total/(1024*1024):.1f}/{total_size/(1024*1024):.1f} MB ({spd:.1f} MB/s{eta})",
                                        )
                                if cur > end:
                                    break
                    with lock:
                        _save_state()
                    return
                except Exception:
                    if attempt >= max_retries:
                        with lock:
                            _save_state()
                        raise
                    time.sleep(1.5 * attempt)

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(_worker, i) for i in range(workers)]
            for fut in as_completed(futs):
                fut.result()

    if expected_sha256:
        if progress_cb:
            progress_cb(0.99, f"Verificando integridad de {dest.name}...")
        actual = sha256_file(tmp)
        if actual.lower() != expected_sha256.lower():
            tmp.unlink(missing_ok=True)
            state_file.unlink(missing_ok=True)
            raise RuntimeError(f"Checksum SHA-256 inválido para {dest.name}")
    state_file.unlink(missing_ok=True)
    os.replace(tmp, dest)


def extract_zip_smart(
    zip_path: Path,
    dest_dir: Path,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    label: str = "Extrayendo",
) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_root = dest_dir.resolve()
    try:
        with zipfile.ZipFile(zip_path, "r") as z:
            members = z.infolist()
            top_names = {
                info.filename.replace("\\", "/").split("/", 1)[0]
                for info in members
                if info.filename and not info.filename.startswith("__MACOSX")
            }
            strip_prefix = ""
            if len(top_names) == 1:
                cand = next(iter(top_names))
                if cand not in {"mods", "config", "defaultconfigs", "kubejs", "resourcepacks", "shaderpacks", "scripts"}:
                    strip_prefix = cand + "/"
            total = max(1, len(members))
            for i, info in enumerate(members, 1):
                norm = info.filename.replace("\\", "/")
                if not norm or norm.endswith("/"):
                    continue
                rel = norm[len(strip_prefix):] if (strip_prefix and norm.startswith(strip_prefix)) else norm
                if not rel or ".." in rel.split("/"):
                    continue
                target = (dest_dir / rel).resolve()
                if not target.is_relative_to(dest_root):
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info, "r") as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 128)
                if progress_cb and (i % 80 == 0 or i == total):
                    progress_cb(i / total, f"{label}: {i}/{total} archivos")
    except zipfile.BadZipFile as e:
        raise RuntimeError(f"El archivo {zip_path.name} está dañado o incompleto. Intenta descargarlo de nuevo.") from e


def _dir_matches_java_major(name: str, java_major: int) -> bool:
    return bool(re.search(rf"(?:^|[^0-9]){java_major}(?:[^0-9]|$)", name))


def find_java_major(java_major: int = 17) -> Optional[Path]:
    candidates: list[Path] = []
    portable = RUNTIME_DIR / f"java{java_major}"
    if portable.exists():
        candidates.extend(portable.rglob("javaw.exe"))
    for root in (
        Path(r"C:\Program Files\Eclipse Adoptium"),
        Path(r"C:\Program Files\Java"),
        Path(r"C:\Program Files\Microsoft"),
        Path(r"C:\Program Files\Zulu"),
        Path(r"C:\Program Files\BellSoft"),
    ):
        if root.exists():
            for d in root.iterdir():
                if d.is_dir() and _dir_matches_java_major(d.name, java_major):
                    jw = d / "bin" / "javaw.exe"
                    if jw.exists():
                        candidates.append(jw)
    for jw in candidates:
        if jw.exists():
            return jw
    return None


def ensure_java(java_major: int, progress_cb: Optional[Callable[[float, str], None]] = None) -> Path:
    found = find_java_major(java_major)
    if found:
        return found
    url = (
        ADOPTIUM_JAVA17_URL
        if java_major == 17
        else f"https://api.adoptium.net/v3/binary/latest/{java_major}/ga/windows/x64/jre/hotspot/normal/eclipse"
    )
    zip_dest = RUNTIME_DIR / f"temurin-jre-{java_major}.zip"
    target_dir = RUNTIME_DIR / f"java{java_major}"
    download_stream(url, zip_dest, progress_cb=progress_cb, label=f"Descargando Java {java_major}")
    if target_dir.exists():
        shutil.rmtree(target_dir)
    extract_zip_smart(zip_dest, target_dir, progress_cb=progress_cb, label=f"Instalando Java {java_major}")
    zip_dest.unlink(missing_ok=True)
    found = find_java_major(java_major)
    if not found:
        raise RuntimeError(f"No se pudo localizar javaw.exe tras instalar Java {java_major}.")
    return found


def apply_patch_updates(
    pack: dict[str, Any],
    instance_dir: Path,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    log_cb: Optional[Callable[[str], None]] = None,
) -> int:
    """Apply only incremental patch zips that haven't been applied yet."""
    patches = pack.get("patch_updates") or []
    if not patches:
        return 0
    meta = load_instance_meta(instance_dir)
    applied: list[str] = list(meta.get("applied_patches") or [])
    downloads = BASE_DIR / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    count = 0
    inst_root = instance_dir.resolve()
    for patch in patches:
        pver = str(patch.get("version", "")).strip()
        if not pver or pver in applied:
            continue
        if log_cb:
            log_cb(f"Aplicando parche incremental v{pver}...")
        for rm_rel in patch.get("remove_files") or []:
            rm_norm = str(rm_rel).replace("\\", "/").strip().lstrip("/")
            if not rm_norm or ".." in rm_norm.split("/"):
                continue
            target = (instance_dir / rm_norm).resolve()
            if target.is_relative_to(inst_root) and target.is_file():
                try:
                    target.unlink()
                    if log_cb:
                        log_cb(f"  [-] Eliminado (parche): {rm_norm}")
                except OSError:
                    pass
        purl = str(patch.get("url", "")).strip()
        if purl:
            pzip = downloads / f"{pack['id']}-patch-{pver}.zip"
            download_stream(
                purl,
                pzip,
                progress_cb=progress_cb,
                label=f"Parche v{pver}",
                expected_sha256=str(patch.get("sha256", "")),
            )
            extract_zip_smart(pzip, instance_dir, progress_cb=progress_cb, label=f"Extrayendo parche v{pver}")
            pzip.unlink(missing_ok=True)
        applied.append(pver)
        meta["applied_patches"] = applied
        meta["installed_version"] = pver
        save_instance_meta(instance_dir, meta)
        count += 1
        if log_cb:
            log_cb(f"Parche v{pver} aplicado (sin re-descargar el pack completo).")
    return count


def sync_delta_mods(
    delta_url: str,
    instance_dir: Path,
    edition: str,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    log_cb: Optional[Callable[[str], None]] = None,
) -> tuple[int, int]:
    """Incremental-only sync: downloads only missing/updated entries in parallel."""
    mods_dir = instance_dir / "mods"
    mods_dir.mkdir(parents=True, exist_ok=True)
    state_path = instance_dir / ".delta_managed.json"
    managed: list[str] = []
    if state_path.exists():
        try:
            managed = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            managed = []
    try:
        data = fetch_json(delta_url, timeout=12)
    except Exception as e:
        if log_cb:
            log_cb(f"AVISO: No se pudo consultar delta_mods.json ({e}).")
        return 0, 0

    removed = 0
    new_managed: list[str] = []
    to_download: list[tuple[str, str, Path, str]] = []
    ed = edition.lower()

    for entry in data.get("mods", []):
        fname = str(entry.get("filename", "")).strip()
        if not fname:
            continue
        sub_dir = _safe_subdir(instance_dir, str(entry.get("path", "mods")))
        sub_dir.mkdir(parents=True, exist_ok=True)
        rel_key = f"{sub_dir.relative_to(instance_dir.resolve()).as_posix()}/{fname}" if sub_dir != mods_dir.resolve() else fname
        action = str(entry.get("action", "add")).lower()
        targets = [str(t).lower() for t in entry.get("targets", [])]
        dest = sub_dir / fname

        if action == "remove" or ed not in targets:
            if dest.exists() and (action == "remove" or fname in managed or rel_key in managed):
                try:
                    dest.unlink()
                    removed += 1
                    if log_cb:
                        log_cb(f"  [-] Quitado: {rel_key}")
                except OSError:
                    pass
            continue

        # Remove older replaced versions before downloading only the new jar
        for pat in entry.get("replaces") or []:
            pat_s = str(pat).strip()
            if not pat_s:
                continue
            for existing_f in list(sub_dir.iterdir()):
                if existing_f.is_file() and existing_f.name != fname and fnmatch.fnmatch(existing_f.name.lower(), pat_s.lower()):
                    try:
                        existing_f.unlink()
                        removed += 1
                        if log_cb:
                            log_cb(f"  [-] Versión anterior reemplazada: {existing_f.name}")
                    except OSError:
                        pass

        new_managed.append(rel_key)
        exp_sha = str(entry.get("sha256", "")).strip().lower()
        if dest.exists() and (not exp_sha or sha256_file(dest).lower() == exp_sha):
            continue
        url = str(entry.get("url", "")).strip()
        if not url:
            continue
        to_download.append((fname, url, dest, exp_sha))

    added = 0
    if to_download:
        total_dl = len(to_download)
        done_dl = 0
        dl_lock = threading.Lock()
        if log_cb:
            log_cb(f"Descargando solo {total_dl} archivo(s) nuevo(s)/actualizado(s)...")

        def _fetch_one(item: tuple[str, str, Path, str]) -> str:
            nonlocal done_dl
            fn, u, d, sha = item
            download_stream(u, d, progress_cb=None, label=fn, expected_sha256=sha, workers=2)
            with dl_lock:
                done_dl += 1
                if progress_cb:
                    progress_cb(done_dl / total_dl, f"Actualizando mods: {done_dl}/{total_dl} ({fn})")
            return fn

        with ThreadPoolExecutor(max_workers=min(4, total_dl)) as ex:
            futs = [ex.submit(_fetch_one, it) for it in to_download]
            for fut in as_completed(futs):
                fn_ok = fut.result()
                added += 1
                if log_cb:
                    log_cb(f"  [+] Actualizado: {fn_ok}")

    tmp_st = state_path.with_suffix(".tmp")
    tmp_st.write_text(json.dumps(sorted(set(new_managed)), indent=2), encoding="utf-8")
    os.replace(tmp_st, state_path)
    return added, removed


def switch_to_lite_cleanup(instance_dir: Path, pack: dict[str, Any], log_cb: Callable[[str], None]) -> None:
    mods_dir = instance_dir / "mods"
    rp_dir = instance_dir / "resourcepacks"
    sh_dir = instance_dir / "shaderpacks"
    removed = 0
    for fn in pack.get("completo_only_mods", []):
        p = mods_dir / fn
        if p.exists():
            p.unlink(); removed += 1
    for fn in pack.get("completo_only_resourcepacks", []):
        p = rp_dir / fn
        if p.exists():
            p.unlink(); removed += 1
    if sh_dir.exists():
        for fn in pack.get("completo_only_shaderpacks", []):
            p = sh_dir / fn
            if p.exists():
                p.unlink(); removed += 1
    (instance_dir / "config" / "oculus.properties").unlink(missing_ok=True)
    sfv = instance_dir / "config" / "sprezfarview.json"
    has_sfv_mod = mods_dir.exists() and any(mods_dir.glob("sprezfarview*.jar"))
    if sfv.exists() or has_sfv_mod:
        sfv.parent.mkdir(parents=True, exist_ok=True)
        sfv.write_text(json.dumps({"enabled": True, "preset": "POTATO", "vanillaWorlds": True}, indent=2) + "\n", encoding="utf-8")
    (instance_dir / f".completo_installed_{pack['version']}").unlink(missing_ok=True)
    meta = load_instance_meta(instance_dir)
    meta["edition"] = "lite"
    save_instance_meta(instance_dir, meta)
    log_cb(f"Cambiado a LITE al instante (-{removed} archivos visuales).")


def _is_mc_base_complete(mc_ver: str) -> bool:
    v_dir = MC_DIR / "versions" / mc_ver
    v_json = v_dir / f"{mc_ver}.json"
    v_jar = v_dir / f"{mc_ver}.jar"
    if not (v_json.exists() and v_jar.exists()):
        return False
    try:
        data = json.loads(v_json.read_text(encoding="utf-8"))
        idx_id = str(data.get("assetIndex", {}).get("id", ""))
        if idx_id and not (MC_DIR / "assets" / "indexes" / f"{idx_id}.json").exists():
            return False
    except Exception:
        return False
    return True


def _is_loader_complete(version_id: str) -> bool:
    import minecraft_launcher_lib as mll

    v_json = MC_DIR / "versions" / version_id / f"{version_id}.json"
    if not v_json.exists():
        return False
    try:
        cmd = mll.command.get_minecraft_command(
            version_id,
            str(MC_DIR),
            {"username": "Check", "uuid": "0", "token": "0"},
        )
        for flag in ("-cp", "-p"):
            if flag in cmd:
                raw_paths = cmd[cmd.index(flag) + 1]
                for p in raw_paths.split(os.pathsep):
                    if p and not Path(p).exists():
                        return False
    except Exception:
        return False
    return True


def sync_instance_options(
    instance_dir: Path,
    edition: str,
    cfg: dict[str, Any],
    log_cb: Callable[[str], None],
    force_rp: bool = False,
) -> None:
    """Sync default language, fullscreen, and required COMPLETO/Spanish resource packs in options.txt."""
    opt_path = instance_dir / "options.txt"
    rp_dir = instance_dir / "resourcepacks"
    rp_marker = instance_dir / ".rp_initialized_v2"
    lang_marker = instance_dir / ".lang_initialized"
    game_lang = str(cfg.get("game_lang", "es_es")).strip().lower() or "es_es"
    fullscreen_val = "true" if bool(cfg.get("fullscreen", False)) else "false"
    deprecated_rps = ["file/Linggango_Espanol_UI.zip"]
    auto_rps = [
        "file/Fluid & Foolish 1.0.2.zip",
        "file/FreshAnimations_v1.11.3_1.20+.zip",
        "file/HyperPunchy-v2.8.zip",
        "file/Linggango_Espanol_Completo.zip",
    ]
    enable_rps = force_rp or (not rp_marker.exists())
    try:
        lines = opt_path.read_text(encoding="utf-8", errors="replace").splitlines() if opt_path.exists() else []
        found_lang = found_fs = found_rp = False
        new_lines: list[str] = []
        changed = False
        for ln in lines:
            if ln.startswith("lang:"):
                found_lang = True
                target = f"lang:{game_lang}"
                if ln.strip() != target:
                    changed = True
                new_lines.append(target)
            elif ln.startswith("fullscreen:"):
                found_fs = True
                target = f"fullscreen:{fullscreen_val}"
                if ln.strip() != target:
                    changed = True
                new_lines.append(target)
            elif ln.startswith("resourcePacks:"):
                found_rp = True
                if enable_rps and rp_dir.exists():
                    try:
                        arr = json.loads(ln.split(":", 1)[1].strip())
                    except Exception:
                        arr = ["vanilla", "mod_resources"]
                    for old_item in deprecated_rps:
                        if old_item in arr:
                            arr = [x for x in arr if x != old_item]
                            changed = True
                    for item in auto_rps:
                        zip_fn = item.replace("file/", "")
                        if (rp_dir / zip_fn).exists():
                            if item == "file/Linggango_Espanol_Completo.zip":
                                if not arr or arr[-1] != item:
                                    arr = [x for x in arr if x != item] + [item]
                                    changed = True
                            elif item not in arr:
                                arr.append(item)
                                changed = True
                    new_lines.append("resourcePacks:" + json.dumps(arr, ensure_ascii=False))
                else:
                    new_lines.append(ln)
            else:
                new_lines.append(ln)
        if not found_lang:
            new_lines.append(f"lang:{game_lang}")
            changed = True
        if not found_fs:
            new_lines.append(f"fullscreen:{fullscreen_val}")
            changed = True
        if not found_rp and enable_rps and rp_dir.exists():
            arr = ["vanilla", "mod_resources"] + [
                i for i in auto_rps if (rp_dir / i.replace("file/", "")).exists()
            ]
            new_lines.append("resourcePacks:" + json.dumps(arr, ensure_ascii=False))
            changed = True
        if changed or not opt_path.exists():
            tmp = opt_path.with_suffix(".tmp")
            tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
            os.replace(tmp, opt_path)
            log_cb(f"Opciones sincronizadas (idioma={game_lang}, pantalla completa={fullscreen_val}).")
        lang_marker.write_text(time.strftime("%Y-%m-%dT%H:%M:%S"), encoding="utf-8")
        if enable_rps and rp_dir.exists():
            rp_marker.write_text(time.strftime("%Y-%m-%dT%H:%M:%S"), encoding="utf-8")
    except Exception as e:
        log_cb(f"AVISO sincronizando options.txt: {e}")


def ensure_default_spanish_lang(instance_dir: Path, log_cb: Callable[[str], None]) -> None:
    """Backward-compatible wrapper."""
    sync_instance_options(instance_dir, "completo", {"game_lang": "es_es", "fullscreen": False}, log_cb)


def seed_from_existing_minecraft(mc_ver: str, version_id: str, log_cb: Callable[[str], None]) -> None:
    """Copy already-installed version/libraries/assets from %APPDATA%\\.minecraft (read-only)."""
    src_mc = APPDATA / ".minecraft"
    if not src_mc.exists():
        return
    src_ver_json = src_mc / "versions" / version_id / f"{version_id}.json"
    if not src_ver_json.exists():
        return
    copied = 0
    for vid in (mc_ver, version_id):
        sv = src_mc / "versions" / vid
        dv = MC_DIR / "versions" / vid
        # Never seed a partial version folder lacking its manifest JSON (e.g. SKlauncher cache)
        if sv.exists() and (sv / f"{vid}.json").exists() and not (dv / f"{vid}.json").exists():
            shutil.copytree(sv, dv, dirs_exist_ok=True)
            copied += 1
    slib = src_mc / "libraries"
    dlib = MC_DIR / "libraries"
    if slib.exists():
        for f in slib.rglob("*"):
            if f.is_file():
                t = dlib / f.relative_to(slib)
                if not t.exists():
                    t.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, t)
                    copied += 1
    # Copy matching asset index + referenced objects if present
    try:
        mc_json = src_mc / "versions" / mc_ver / f"{mc_ver}.json"
        if mc_json.exists():
            vj = json.loads(mc_json.read_text(encoding="utf-8"))
            idx_id = str(vj.get("assetIndex", {}).get("id", ""))
            if idx_id:
                sidx = src_mc / "assets" / "indexes" / f"{idx_id}.json"
                if sidx.exists():
                    didx = MC_DIR / "assets" / "indexes" / f"{idx_id}.json"
                    didx.parent.mkdir(parents=True, exist_ok=True)
                    if not didx.exists():
                        shutil.copy2(sidx, didx)
                    data = json.loads(sidx.read_text(encoding="utf-8"))
                    sobj = src_mc / "assets" / "objects"
                    dobj = MC_DIR / "assets" / "objects"
                    for info in data.get("objects", {}).values():
                        h = info.get("hash", "")
                        if len(h) >= 2:
                            sf = sobj / h[:2] / h
                            df = dobj / h[:2] / h
                            if sf.exists() and not df.exists():
                                df.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(sf, df)
                                copied += 1
    except Exception:
        pass
    if copied:
        log_cb(f"Runtime base reutilizado desde .minecraft (+{copied} elementos).")


def ensure_loader_installed(
    pack: dict[str, Any],
    java_gui: Path,
    progress_cb: Callable[[float, str], None],
    log_cb: Callable[[str], None],
) -> str:
    import minecraft_launcher_lib as mll

    mc_ver = pack["mc_version"]
    loader = pack["loader"].lower()
    loader_ver = pack["loader_version"]
    version_id = pack["version_id"]
    seed_from_existing_minecraft(mc_ver, version_id, log_cb)

    MC_DIR.mkdir(parents=True, exist_ok=True)
    java_cli = java_gui.with_name("java.exe")
    java_str = str(java_cli if java_cli.exists() else java_gui)
    state = {"max": 100, "status": f"Instalando {loader} {loader_ver}..."}

    def _set_status(s: str) -> None:
        state["status"] = s
        log_cb(s)

    cb = {
        "setStatus": _set_status,
        "setMax": lambda m: state.__setitem__("max", max(1, m)),
        "setProgress": lambda p: progress_cb(min(1.0, max(0.0, p / state["max"])), state["status"]),
    }

    # Always verify vanilla base manifest, jar, libraries & asset index exist
    if not _is_mc_base_complete(mc_ver):
        log_cb(f"Completando archivos base de Minecraft {mc_ver} (manifest, assets, librerías)...")
        mll.install.install_minecraft_version(mc_ver, str(MC_DIR), callback=cb)

    # Verify loader manifest + every classpath jar exists on disk
    if not _is_loader_complete(version_id):
        log_cb(f"Instalando/reparando {loader} {loader_ver}...")
        if loader == "forge":
            mll.forge.install_forge_version(f"{mc_ver}-{loader_ver}", str(MC_DIR), callback=cb, java=java_str)
        elif loader == "fabric":
            mll.fabric.install_fabric(mc_ver, str(MC_DIR), loader_version=loader_ver, callback=cb, java=java_str)
        elif loader == "neoforge":
            mll.neoforge.install_neoforge_version(loader_ver, str(MC_DIR), callback=cb, java=java_str)
    return version_id


# ---------------------------------------------------------------------------
# Artwork helpers (Pillow hero gradient + rounded thumbnails)
# ---------------------------------------------------------------------------

def compose_hero_image(img_path: Path, width: int = 820, height: int = 192):
    from PIL import Image, ImageDraw
    im = Image.open(img_path).convert("RGBA")
    # Cover-crop to exact hero size
    sw, sh = im.size
    tr, sr = width / height, sw / sh
    if sr > tr:
        nw = int(sh * tr)
        im = im.crop(((sw - nw) // 2, 0, (sw - nw) // 2 + nw, sh))
    else:
        nh = int(sw / tr)
        im = im.crop((0, (sh - nh) // 2, sw, (sh - nh) // 2 + nh))
    im = im.resize((width, height), Image.Resampling.LANCZOS)

    # Smooth top & bottom dark gradient so overlaid pills/title pop sharply
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for y in range(height):
        if y < 65:
            alpha = int(130 * (1 - y / 65))
        elif y > height * 0.32:
            t = (y - height * 0.32) / (height * 0.68)
            alpha = int(242 * (t ** 1.25))
        else:
            alpha = 0
        draw.line([(0, y), (width, y)], fill=(11, 17, 32, alpha))
    return Image.alpha_composite(im, overlay)


def make_thumb_image(img_path: Path, w: int = 68, h: int = 40, active: bool = False):
    from PIL import Image, ImageDraw
    im = Image.open(img_path).convert("RGBA")
    sw, sh = im.size
    tr, sr = w / h, sw / sh
    if sr > tr:
        nw = int(sh * tr)
        im = im.crop(((sw - nw) // 2, 0, (sw - nw) // 2 + nw, sh))
    else:
        nh = int(sw / tr)
        im = im.crop((0, (sh - nh) // 2, sw, (sh - nh) // 2 + nh))
    im = im.resize((w, h), Image.Resampling.LANCZOS)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=7, fill=255)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    border_col = (74, 222, 128, 255) if active else (148, 163, 184, 140)
    ImageDraw.Draw(out).rounded_rectangle([0, 0, w - 1, h - 1], radius=7, outline=border_col, width=2 if active else 1)
    return out


# ---------------------------------------------------------------------------
# Self-test mode (--self-test)
# ---------------------------------------------------------------------------

def run_self_test() -> int:
    from PIL import Image
    import minecraft_launcher_lib as mll

    print(f"Linggango Launcher v{LAUNCHER_VERSION} self-test")
    # 1. Bundled assets
    for fn in ("linggango.ico", "linggango_logo.png", "banner_1.jpg", "banner_2.jpg", "banner_3.jpg"):
        p = resource_path(f"assets/{fn}")
        assert p.exists(), f"Missing bundled asset: {p}"
        with Image.open(p) as im:
            im.verify()
    print("  [OK] 5 bundled assets verified via Pillow")

    # 2. Live catalog & delta
    packs_data = fetch_json(DEFAULT_PACKS_URL, timeout=15)
    assert packs_data.get("packs"), "No packs in packs.json"
    p0 = packs_data["packs"][0]
    delta_data = fetch_json(packs_data["delta_manifest_url"], timeout=15)
    assert isinstance(delta_data.get("mods"), list)
    print(f"  [OK] packs.json: {p0['id']} ({p0['name']}) | delta_mods={len(delta_data['mods'])}")

    # 3. Microsoft OAuth2 login URL generation (Premium)
    login_url, state, verifier = mll.microsoft_account.get_secure_login_data(MS_CLIENT_ID, MS_REDIRECT_URI)
    assert login_url.startswith("https://login.microsoftonline.com/") and state and verifier
    print("  [OK] Microsoft OAuth2 URL generated (Premium ready)")

    # 4. NBT servers.dat round-trip
    tmp = BASE_DIR / "_selftest_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        sf = tmp / "servers.dat"
        write_servers_dat(sf, [{"name": "Linggango", "ip": "100.64.0.1:25565", "hidden": 0, "acceptTextures": 1}])
        assert read_servers_dat(sf)[0]["ip"] == "100.64.0.1:25565"
        print("  [OK] servers.dat NBT round-trip")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 5. Java regex, requests, Range probe & Tailscale
    assert _dir_matches_java_major("jre-17.0.21", 17)
    assert not _dir_matches_java_major("jre-1.8.0_171", 17)
    assert _dir_matches_java_major("jdk-21.0.2", 21)
    assert not _dir_matches_java_major("jdk-210", 21)
    addon_url = p0.get("completo_addon_url", "")
    if addon_url:
        _fu, _sz, _rng = _resolve_download_target(addon_url, timeout=15)
        print(f"  [OK] Fast downloader probe: size={_sz/1048576:.1f} MB | range={_rng} | requests={requests.__version__}")
    j17 = find_java_major(17)
    ts_txt, _ = check_tailscale_status()
    print(f"  [OK] Java 17: {j17} | Red: {ts_txt} | RAM: {get_total_ram_gb()} GB | UUID3={offline_uuid('Linggango')}")
    return 0


# ---------------------------------------------------------------------------
# GUI Application — CobbleWorld-Style Hero + Premium / No-Premium
# ---------------------------------------------------------------------------

def run_gui() -> None:
    import customtkinter as ctk
    import minecraft_launcher_lib as mll
    from PIL import Image

    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")

    cfg = load_config()
    total_ram = get_total_ram_gb()
    max_ram_slider = max(4, min(14, total_ram - 2))

    class LinggangoApp(ctk.CTk):
        def __init__(self) -> None:
            super().__init__()
            self.title("Linggango")
            self.geometry("820x610")
            self.minsize(780, 560)
            self.resizable(True, True)
            self.configure(fg_color="#0b1120")

            ico_path = resource_path("assets/linggango.ico")
            if ico_path.exists():
                try:
                    self.iconbitmap(str(ico_path))
                except Exception:
                    pass

            self.packs_data: dict[str, Any] = {}
            self.packs_by_name: dict[str, dict[str, Any]] = {}
            self.ms_account: Optional[dict[str, Any]] = load_ms_account()
            self.busy = False
            self.game_running = False
            self.game_proc: Optional[subprocess.Popen[Any]] = None
            self._ui_ready = False
            self._save_after_id: Optional[str] = None
            self.log_history: list[str] = []
            self.log_win: Optional[ctk.CTkToplevel] = None
            self.log_box: Optional[ctk.CTkTextbox] = None

            self.banner_paths = [
                resource_path("assets/banner_1.jpg"),
                resource_path("assets/banner_2.jpg"),
                resource_path("assets/banner_3.jpg"),
            ]
            self.active_banner_idx = 0
            self._hero_ctk_img = None
            self._logo_ctk_img = None
            self._thumb_ctk_imgs: list[Any] = []
            self._thumb_btns: list[ctk.CTkButton] = []

            # ---------------- HERO BANNER (820 x 192) ----------------
            self.hero = ctk.CTkFrame(self, width=820, height=192, corner_radius=0, fg_color="#0b1120")
            self.hero.pack(side="top", fill="x", padx=0, pady=0)
            self.hero.pack_propagate(False)

            self.hero_bg_lbl = ctk.CTkLabel(self.hero, text="", width=820, height=192)
            self.hero_bg_lbl.place(x=0, y=0)

            # Top overlay: Modpack dropdown + Tailscale pill
            self.pack_var = ctk.StringVar(value="Linggango 6.6.9")
            self.pack_menu = ctk.CTkOptionMenu(
                self.hero,
                variable=self.pack_var,
                values=["Linggango 6.6.9"],
                command=self._on_pack_changed,
                width=235,
                height=30,
                fg_color="#111827",
                button_color="#1f2937",
                button_hover_color="#334155",
                font=ctk.CTkFont(size=12, weight="bold"),
            )
            self.pack_menu.place(x=18, y=12)

            self.net_badge = ctk.CTkLabel(
                self.hero,
                text="●  Verificando red...",
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color="#94a3b8",
                fg_color="#111827",
                corner_radius=12,
                padx=12,
                pady=4,
            )
            self.net_badge.place(relx=1.0, x=-18, y=12, anchor="ne")

            def _async_net_check() -> None:
                ts_txt, ts_col = check_tailscale_status()
                self.after(0, lambda: self.net_badge.configure(text=f"●  {ts_txt}", text_color=ts_col))

            threading.Thread(target=_async_net_check, daemon=True).start()

            # Bottom-left overlay: Rounded Logo + Title + Pills
            logo_path = resource_path("assets/linggango_logo.png")
            if logo_path.exists():
                self._logo_ctk_img = ctk.CTkImage(Image.open(logo_path), size=(62, 62))
                self.logo_lbl = ctk.CTkLabel(self.hero, text="", image=self._logo_ctk_img)
                self.logo_lbl.place(x=20, y=114)

            self.hero_title = ctk.CTkLabel(
                self.hero,
                text="Linggango",
                font=ctk.CTkFont(size=28, weight="bold"),
                text_color="#f8fafc",
                fg_color="transparent",
            )
            self.hero_title.place(x=96, y=114)

            self.hero_sub = ctk.CTkLabel(
                self.hero,
                text="v6.6.9  ·  Forge 1.20.1  ·  Instancia Aislada",
                font=ctk.CTkFont(size=12, weight="bold"),
                text_color="#a7f3d0",
                fg_color="transparent",
            )
            self.hero_sub.place(x=98, y=152)

            # Bottom-right overlay: 3 clickable screenshot thumbnails
            thumb_frame = ctk.CTkFrame(self.hero, fg_color="transparent")
            thumb_frame.place(relx=1.0, x=-18, y=134, anchor="ne")
            for idx in range(len(self.banner_paths)):
                b = ctk.CTkButton(
                    thumb_frame,
                    text="",
                    width=68,
                    height=40,
                    fg_color="transparent",
                    hover_color="#1f2937",
                    border_width=0,
                    corner_radius=8,
                    command=lambda i=idx: self._select_banner(i),
                )
                b.pack(side="left", padx=4)
                self._thumb_btns.append(b)
            try:
                init_banner = int(cfg.get("banner_idx", 0))
            except (TypeError, ValueError):
                init_banner = 0
            init_banner = max(0, min(len(self.banner_paths) - 1, init_banner))
            self._select_banner(init_banner)

            # ---------------- BOTTOM ACTION DOCK (packed FIRST so it is never clipped) ----------------
            dock = ctk.CTkFrame(self, fg_color="#111827", corner_radius=14, border_width=1, border_color="#1f2937")
            dock.pack(side="bottom", fill="x", padx=18, pady=(0, 14))

            top_prog = ctk.CTkFrame(dock, fg_color="transparent")
            top_prog.pack(fill="x", padx=16, pady=(8, 4))
            self.status_lbl = ctk.CTkLabel(
                top_prog, text="Conectando con GitHub...", font=ctk.CTkFont(size=12), text_color="#38bdf8"
            )
            self.status_lbl.pack(side="left")
            self.ver_lbl = ctk.CTkLabel(
                top_prog, text=f"v{LAUNCHER_VERSION}", font=ctk.CTkFont(size=11), text_color="#64748b"
            )
            self.ver_lbl.pack(side="right")

            self.progress = ctk.CTkProgressBar(dock, height=8, progress_color="#22c55e", fg_color="#1e293b")
            self.progress.set(0)
            self.progress.pack(fill="x", padx=16, pady=(0, 8))

            btns = ctk.CTkFrame(dock, fg_color="transparent")
            btns.pack(fill="x", padx=16, pady=(0, 12))

            self.play_btn = ctk.CTkButton(
                btns,
                text="▶   JUGAR",
                height=46,
                font=ctk.CTkFont(size=17, weight="bold"),
                fg_color="#16a34a",
                hover_color="#15803d",
                corner_radius=10,
                command=self._start_play,
            )
            self.play_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))

            self.sync_btn = ctk.CTkButton(
                btns, text="🔄 Sync", height=46, width=88, corner_radius=10,
                fg_color="#1f2937", hover_color="#334155", command=self._start_sync_only
            )
            self.sync_btn.pack(side="left", padx=3)

            self.mods_btn = ctk.CTkButton(
                btns, text="🧩 Mods", height=46, width=90, corner_radius=10,
                fg_color="#1f2937", hover_color="#334155", command=self._open_optional_mods_dialog
            )
            self.mods_btn.pack(side="left", padx=3)

            self.settings_btn = ctk.CTkButton(
                btns, text="⚙ Ajustes", height=46, width=96, corner_radius=10,
                fg_color="#1f2937", hover_color="#334155", command=self._open_settings_dialog
            )
            self.settings_btn.pack(side="left", padx=3)

            ctk.CTkButton(
                btns, text="📁", height=46, width=44, corner_radius=10,
                fg_color="#1f2937", hover_color="#334155", command=self._open_instance_dir
            ).pack(side="left", padx=3)

            ctk.CTkButton(
                btns, text="📋", height=46, width=44, corner_radius=10,
                fg_color="#1f2937", hover_color="#334155", command=self._toggle_log_window
            ).pack(side="left", padx=(3, 0))

            # ---------------- TWO-COLUMN CONTROL DECK ----------------
            deck = ctk.CTkFrame(self, fg_color="transparent")
            deck.pack(side="top", fill="both", expand=True, padx=18, pady=(12, 10))
            deck.grid_columnconfigure(0, weight=1, uniform="col")
            deck.grid_columnconfigure(1, weight=1, uniform="col")
            deck.grid_rowconfigure(0, weight=1)

            # LEFT CARD: Cuenta (No Premium + Premium Microsoft)
            acc_card = ctk.CTkFrame(deck, fg_color="#162033", corner_radius=14, border_width=1, border_color="#24324b")
            acc_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

            ctk.CTkLabel(
                acc_card, text="Cuenta de Minecraft", font=ctk.CTkFont(size=14, weight="bold"), text_color="#f1f5f9"
            ).pack(anchor="w", padx=16, pady=(10, 6))

            self.auth_var = ctk.StringVar(
                value="Premium (Microsoft)" if cfg.get("auth_mode") == "microsoft" else "No Premium"
            )
            self.auth_seg = ctk.CTkSegmentedButton(
                acc_card,
                values=["No Premium", "Premium (Microsoft)"],
                variable=self.auth_var,
                command=self._refresh_auth_panel,
                height=34,
                selected_color="#2563eb",
                selected_hover_color="#1d4ed8",
            )
            self.auth_seg.pack(fill="x", padx=16, pady=(0, 8))

            self.auth_container = ctk.CTkFrame(acc_card, fg_color="transparent")
            self.auth_container.pack(fill="both", expand=True, padx=16, pady=(0, 10))

            # Offline widgets
            self.offline_frame = ctk.CTkFrame(self.auth_container, fg_color="transparent")
            ctk.CTkLabel(
                self.offline_frame, text="Nickname (sin cuenta oficial):", font=ctk.CTkFont(size=12), text_color="#cbd5e1"
            ).pack(anchor="w", pady=(2, 4))
            saved_names = [str(n).strip() for n in (cfg.get("saved_usernames") or []) if str(n).strip()]
            cur_name = str(cfg.get("username", "Jugador")).strip() or "Jugador"
            if cur_name not in saved_names:
                saved_names.insert(0, cur_name)
            saved_names = saved_names[:6]
            self.user_entry = ctk.CTkComboBox(
                self.offline_frame,
                values=saved_names,
                height=36,
                fg_color="#0f172a",
                border_color="#334155",
                button_color="#1f2937",
                button_hover_color="#334155",
                font=ctk.CTkFont(size=13),
                command=lambda _v: self._persist_ui(),
            )
            self.user_entry.set(cur_name)
            self.user_entry.bind("<KeyRelease>", lambda _e: self._schedule_persist())
            self.user_entry.bind("<FocusOut>", lambda _e: self._persist_ui())
            self.user_entry.pack(fill="x", pady=(0, 6))
            ctk.CTkLabel(
                self.offline_frame,
                text="Compatible con servidores no premium (online-mode=false).",
                font=ctk.CTkFont(size=11),
                text_color="#94a3b8",
                wraplength=330,
                justify="left",
            ).pack(anchor="w")

            # Microsoft widgets
            self.ms_frame = ctk.CTkFrame(self.auth_container, fg_color="transparent")
            self.ms_status_lbl = ctk.CTkLabel(
                self.ms_frame, text="", font=ctk.CTkFont(size=12, weight="bold"), text_color="#e2e8f0", wraplength=330, justify="left"
            )
            self.ms_status_lbl.pack(anchor="w", pady=(2, 6))
            self.ms_login_btn = ctk.CTkButton(
                self.ms_frame,
                text="Iniciar sesión con Microsoft",
                height=36,
                fg_color="#2563eb",
                hover_color="#1d4ed8",
                font=ctk.CTkFont(size=13, weight="bold"),
                command=self._open_ms_login_dialog,
            )
            self.ms_logout_btn = ctk.CTkButton(
                self.ms_frame,
                text="Cerrar sesión",
                height=32,
                fg_color="#334155",
                hover_color="#475569",
                command=self._logout_ms,
            )
            self.ms_hint_lbl = ctk.CTkLabel(
                self.ms_frame,
                text="Usa tu cuenta oficial de Minecraft / Microsoft. Se guarda para que no tengas que volver a entrar.",
                font=ctk.CTkFont(size=11),
                text_color="#94a3b8",
                wraplength=330,
                justify="left",
            )
            self._refresh_auth_panel()

            # RIGHT CARD: Edición y Rendimiento
            opt_card = ctk.CTkFrame(deck, fg_color="#162033", corner_radius=14, border_width=1, border_color="#24324b")
            opt_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))

            ctk.CTkLabel(
                opt_card, text="Edición y Rendimiento", font=ctk.CTkFont(size=14, weight="bold"), text_color="#f1f5f9"
            ).pack(anchor="w", padx=16, pady=(10, 6))

            self.ed_var = ctk.StringVar(
                value="COMPLETO" if str(cfg.get("edition", "lite")).lower() == "completo" else "LITE"
            )
            self.ed_seg = ctk.CTkSegmentedButton(
                opt_card,
                values=["LITE", "COMPLETO"],
                variable=self.ed_var,
                command=self._on_edition_changed,
                height=34,
                selected_color="#16a34a",
                selected_hover_color="#15803d",
            )
            self.ed_seg.pack(fill="x", padx=16, pady=(0, 6))

            self.ed_desc = ctk.CTkLabel(
                opt_card, text="", font=ctk.CTkFont(size=11), text_color="#94a3b8", wraplength=330, justify="left"
            )
            self.ed_desc.pack(anchor="w", padx=16, pady=(0, 8))

            ram_init = min(max_ram_slider, max(4, int(cfg.get("ram_gb", 6))))
            self.ram_label = ctk.CTkLabel(
                opt_card, text=f"RAM asignada: {ram_init} GB  (PC: {total_ram} GB)", font=ctk.CTkFont(size=12, weight="bold"), text_color="#e2e8f0"
            )
            self.ram_label.pack(anchor="w", padx=16, pady=(2, 2))
            self.ram_slider = ctk.CTkSlider(
                opt_card, from_=4, to=max_ram_slider, number_of_steps=max(1, max_ram_slider - 4),
                command=self._on_ram_changed, button_color="#22c55e", progress_color="#16a34a"
            )
            self.ram_slider.set(ram_init)
            self.ram_slider.pack(fill="x", padx=16, pady=(0, 8))

            self.mp_var = ctk.BooleanVar(value=bool(cfg.get("open_multiplayer", True)))
            ctk.CTkCheckBox(
                opt_card,
                text="Abrir directo en Lista de Servidores",
                variable=self.mp_var,
                command=self._persist_ui,
                font=ctk.CTkFont(size=12),
                checkbox_width=20,
                checkbox_height=20,
                fg_color="#16a34a",
                hover_color="#15803d",
            ).pack(anchor="w", padx=16, pady=(2, 4))
            ctk.CTkLabel(
                opt_card,
                text="Solo pega la IP del día en Multijugador → Conexión directa.",
                font=ctk.CTkFont(size=11),
                text_color="#94a3b8",
                wraplength=330,
                justify="left",
            ).pack(anchor="w", padx=16, pady=(0, 10))
            self._update_ed_desc()

            self._ui_ready = True
            self.protocol("WM_DELETE_WINDOW", self._on_close)

            threading.Thread(target=self._load_catalog, daemon=True).start()

        # ---------------- UI helpers ----------------

        def _select_banner(self, idx: int) -> None:
            import customtkinter as ctk
            if idx < 0 or idx >= len(self.banner_paths) or not self.banner_paths[idx].exists():
                return
            self.active_banner_idx = idx
            hero_pil = compose_hero_image(self.banner_paths[idx], 820, 192)
            self._hero_ctk_img = ctk.CTkImage(hero_pil, size=(820, 192))
            self.hero_bg_lbl.configure(image=self._hero_ctk_img)

            self._thumb_ctk_imgs.clear()
            for i, btn in enumerate(self._thumb_btns):
                if self.banner_paths[i].exists():
                    th_pil = make_thumb_image(self.banner_paths[i], 68, 40, active=(i == idx))
                    ti = ctk.CTkImage(th_pil, size=(68, 40))
                    self._thumb_ctk_imgs.append(ti)
                    btn.configure(image=ti)
            self._persist_ui()

        def _log(self, msg: str) -> None:
            line = f"[{time.strftime('%H:%M:%S')}] {msg}"
            self.log_history.append(line)
            if len(self.log_history) > 300:
                self.log_history = self.log_history[-300:]

            def _do() -> None:
                if self.log_box and self.log_box.winfo_exists():
                    self.log_box.insert("end", line + "\n")
                    self.log_box.see("end")
            self.after(0, _do)

        def _toggle_log_window(self) -> None:
            import customtkinter as ctk
            if self.log_win and self.log_win.winfo_exists():
                self.log_win.focus()
                return
            win = ctk.CTkToplevel(self)
            win.title("Registro — Linggango")
            win.geometry("680x360")
            win.configure(fg_color="#0b1120")
            tb = ctk.CTkTextbox(win, fg_color="#0f172a", text_color="#cbd5e1", font=ctk.CTkFont(family="Consolas", size=11))
            tb.pack(fill="both", expand=True, padx=12, pady=12)
            tb.insert("end", "\n".join(self.log_history) + ("\n" if self.log_history else ""))
            tb.see("end")
            self.log_win = win
            self.log_box = tb

        def _set_progress(self, val: float, text: str) -> None:
            def _do() -> None:
                self.progress.set(max(0.0, min(1.0, val)))
                self.status_lbl.configure(text=text)
            self.after(0, _do)

        def _set_busy(self, flag: bool) -> None:
            self.busy = flag
            def _do() -> None:
                if self.game_running:
                    self.play_btn.configure(state="disabled", text="🎮   JUGANDO...", fg_color="#334155", hover_color="#334155")
                    self.sync_btn.configure(state="disabled")
                else:
                    st = "disabled" if flag else "normal"
                    self.play_btn.configure(state=st)
                    self.sync_btn.configure(state=st)
            self.after(0, _do)

        def _set_game_running(self, running: bool) -> None:
            self.game_running = running
            if running:
                self.busy = False
                self.play_btn.configure(state="disabled", text="🎮   JUGANDO...", fg_color="#334155", hover_color="#334155")
                self.sync_btn.configure(state="disabled")
                if cfg.get("on_play", "minimize") == "minimize":
                    try:
                        self.iconify()
                    except Exception:
                        pass
            else:
                self.busy = False
                self.play_btn.configure(state="normal", text="▶   JUGAR", fg_color="#16a34a", hover_color="#15803d")
                self.sync_btn.configure(state="normal")
                try:
                    self.deiconify()
                    self.lift()
                    self.focus_force()
                except Exception:
                    pass

        def _on_game_exited(self, exit_code: int, log_file: Path, launch_ts: float = 0.0) -> None:
            self._set_game_running(False)
            if exit_code == 0:
                self._log("Minecraft se cerró correctamente.")
                self._set_progress(1.0, "Juego cerrado. Listo para jugar.")
            else:
                pack = self._current_pack()
                inst = INSTANCES_DIR / (pack["id"] if pack else "")
                tail = ""
                try:
                    tail = "\n".join(log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-8:])
                except Exception:
                    pass
                self._log(f"Minecraft terminó con código {exit_code}.\n{tail}")
                self._set_progress(0, f"Minecraft se cerró (código {exit_code}).")
                self._show_crash_dialog(exit_code, inst, log_file, launch_ts)

        def _show_crash_dialog(self, exit_code: int, inst: Path, launch_log: Path, launch_ts: float) -> None:
            import customtkinter as ctk
            cr_dir = inst / "crash-reports"
            report_file: Optional[Path] = None
            if cr_dir.exists():
                cands = sorted(cr_dir.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
                if cands and (launch_ts <= 0 or cands[0].stat().st_mtime >= launch_ts - 5):
                    report_file = cands[0]
            if not report_file:
                latest = inst / "logs" / "latest.log"
                report_file = latest if latest.exists() else (launch_log if launch_log.exists() else None)
            text = ""
            title_src = report_file.name if report_file else "log"
            if report_file and report_file.exists():
                lines = report_file.read_text(encoding="utf-8", errors="replace").splitlines()
                text = "\n".join(lines[:90] if "crash-reports" in report_file.as_posix() else lines[-90:])
            else:
                text = f"El juego terminó con código {exit_code}."

            dlg = ctk.CTkToplevel(self)
            dlg.title(f"Reporte de cierre — código {exit_code}")
            dlg.geometry("700x430")
            dlg.configure(fg_color="#0b1120")
            dlg.transient(self)
            ctk.CTkLabel(
                dlg,
                text=f"Minecraft se cerró con error (código {exit_code}) · {title_src}",
                font=ctk.CTkFont(size=14, weight="bold"),
                text_color="#f87171",
            ).pack(anchor="w", padx=16, pady=(14, 8))
            tb = ctk.CTkTextbox(dlg, fg_color="#0f172a", text_color="#e2e8f0", font=ctk.CTkFont(family="Consolas", size=11))
            tb.pack(fill="both", expand=True, padx=16, pady=(0, 10))
            tb.insert("end", text)
            row = ctk.CTkFrame(dlg, fg_color="transparent")
            row.pack(fill="x", padx=16, pady=(0, 14))

            def _copy() -> None:
                self.clipboard_clear()
                self.clipboard_append(text)
                copy_btn.configure(text="✓ Copiado")

            def _open_cr() -> None:
                target = cr_dir if cr_dir.exists() else (inst / "logs")
                target.mkdir(parents=True, exist_ok=True)
                os.startfile(str(target))

            copy_btn = ctk.CTkButton(row, text="📋 Copiar reporte", fg_color="#2563eb", hover_color="#1d4ed8", command=_copy)
            copy_btn.pack(side="left")
            ctk.CTkButton(row, text="📂 Abrir crash-reports", fg_color="#334155", hover_color="#475569", command=_open_cr).pack(side="left", padx=8)
            ctk.CTkButton(row, text="Cerrar", fg_color="#1f2937", hover_color="#334155", command=dlg.destroy).pack(side="right")

        def _open_optional_mods_dialog(self) -> None:
            import customtkinter as ctk
            pack = self._current_pack()
            if not pack:
                return
            inst = INSTANCES_DIR / pack["id"]
            mods_dir = inst / "mods"
            off_dir = inst / "optional-off" / "mods"
            mods_dir.mkdir(parents=True, exist_ok=True)
            off_dir.mkdir(parents=True, exist_ok=True)

            opt_set = set(pack.get("completo_only_mods") or [])
            items: dict[str, bool] = {}
            for fn in sorted(opt_set):
                if (mods_dir / fn).exists():
                    items[fn] = True
                elif (off_dir / fn).exists():
                    items[fn] = False
            for f in sorted(off_dir.glob("*.jar")):
                items.setdefault(f.name, False)

            dlg = ctk.CTkToplevel(self)
            dlg.title("Mods opcionales — Linggango")
            dlg.geometry("560x440")
            dlg.configure(fg_color="#0b1120")
            dlg.transient(self)
            dlg.grab_set()
            ctk.CTkLabel(
                dlg, text="Mods opcionales visuales / extras", font=ctk.CTkFont(size=15, weight="bold"), text_color="#f1f5f9"
            ).pack(anchor="w", padx=16, pady=(14, 4))
            ctk.CTkLabel(
                dlg, text="Activa o desactiva mods sin borrar tus mundos ni tus mods propios (se guardan en optional-off/).",
                font=ctk.CTkFont(size=11), text_color="#94a3b8", wraplength=520, justify="left"
            ).pack(anchor="w", padx=16, pady=(0, 8))

            search_var = ctk.StringVar(value="")
            search_entry = ctk.CTkEntry(dlg, placeholder_text="Buscar mod...", textvariable=search_var, height=34, fg_color="#0f172a")
            search_entry.pack(fill="x", padx=16, pady=(0, 8))
            scroll = ctk.CTkScrollableFrame(dlg, fg_color="#111827")
            scroll.pack(fill="both", expand=True, padx=16, pady=(0, 10))

            def _toggle(fn: str, var: ctk.BooleanVar) -> None:
                want_on = bool(var.get())
                src = (off_dir / fn) if want_on else (mods_dir / fn)
                dst = (mods_dir / fn) if want_on else (off_dir / fn)
                if src.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dst))
                    items[fn] = want_on
                    self._log(f"Mod opcional {'activado' if want_on else 'desactivado'}: {fn}")

            def _render(*_args: Any) -> None:
                for w in scroll.winfo_children():
                    w.destroy()
                q = search_var.get().strip().lower()
                shown = [(fn, on) for fn, on in sorted(items.items()) if not q or q in fn.lower()]
                if not shown:
                    ctk.CTkLabel(scroll, text="No hay mods opcionales instalados aún.", text_color="#94a3b8").pack(pady=16)
                    return
                for fn, on in shown:
                    row = ctk.CTkFrame(scroll, fg_color="#162033", corner_radius=8)
                    row.pack(fill="x", pady=3, padx=2)
                    var = ctk.BooleanVar(value=on)
                    lbl = fn[:-4] if fn.endswith(".jar") else fn
                    sw = ctk.CTkSwitch(
                        row, text=lbl, variable=var, progress_color="#16a34a",
                        command=lambda f=fn, v=var: _toggle(f, v),
                    )
                    sw.pack(anchor="w", padx=12, pady=8)

            search_var.trace_add("write", _render)
            _render()
            ctk.CTkButton(dlg, text="Cerrar", fg_color="#334155", hover_color="#475569", command=dlg.destroy).pack(anchor="e", padx=16, pady=(0, 12))

        def _open_settings_dialog(self) -> None:
            import customtkinter as ctk
            dlg = ctk.CTkToplevel(self)
            dlg.title("Ajustes y Reparación — Linggango")
            dlg.geometry("500x450")
            dlg.configure(fg_color="#0b1120")
            dlg.transient(self)
            dlg.grab_set()
            ctk.CTkLabel(dlg, text="Ajustes del Launcher", font=ctk.CTkFont(size=16, weight="bold")).pack(anchor="w", padx=18, pady=(14, 10))

            ctk.CTkLabel(dlg, text="Al pulsar JUGAR:", font=ctk.CTkFont(size=12, weight="bold"), text_color="#cbd5e1").pack(anchor="w", padx=18, pady=(0, 4))
            on_play_var = ctk.StringVar(value="Minimizar" if cfg.get("on_play", "minimize") == "minimize" else "Mantener abierto")
            on_play_seg = ctk.CTkSegmentedButton(dlg, values=["Minimizar", "Mantener abierto"], variable=on_play_var, height=32)
            on_play_seg.pack(fill="x", padx=18, pady=(0, 10))

            ctk.CTkLabel(dlg, text="Idioma del juego:", font=ctk.CTkFont(size=12, weight="bold"), text_color="#cbd5e1").pack(anchor="w", padx=18, pady=(0, 4))
            lang_var = ctk.StringVar(value="Español (es_es)" if cfg.get("game_lang", "es_es") == "es_es" else "English (en_us)")
            lang_seg = ctk.CTkSegmentedButton(dlg, values=["Español (es_es)", "English (en_us)"], variable=lang_var, height=32)
            lang_seg.pack(fill="x", padx=18, pady=(0, 10))

            fs_var = ctk.BooleanVar(value=bool(cfg.get("fullscreen", False)))
            ctk.CTkCheckBox(dlg, text="Iniciar en pantalla completa", variable=fs_var, fg_color="#16a34a").pack(anchor="w", padx=18, pady=(2, 10))

            ctk.CTkLabel(dlg, text="Argumentos JVM extra (opcional):", font=ctk.CTkFont(size=12, weight="bold"), text_color="#cbd5e1").pack(anchor="w", padx=18, pady=(0, 4))
            jvm_entry = ctk.CTkEntry(dlg, placeholder_text="Ej: -Dsun.java2d.noddraw=true", height=34, fg_color="#0f172a")
            jvm_entry.insert(0, str(cfg.get("extra_jvm_args", "")))
            jvm_entry.pack(fill="x", padx=18, pady=(0, 14))

            ctk.CTkLabel(dlg, text="Mantenimiento", font=ctk.CTkFont(size=12, weight="bold"), text_color="#94a3b8").pack(anchor="w", padx=18, pady=(0, 6))
            maint = ctk.CTkFrame(dlg, fg_color="transparent")
            maint.pack(fill="x", padx=18, pady=(0, 14))

            def _repair() -> None:
                dlg.destroy()
                self._start_repair()

            def _open_logs() -> None:
                pack = self._current_pack()
                target = INSTANCES_DIR / (pack["id"] if pack else "") / "logs"
                target.mkdir(parents=True, exist_ok=True)
                os.startfile(str(target))

            def _reset() -> None:
                cfg["on_play"] = "minimize"
                cfg["fullscreen"] = False
                cfg["game_lang"] = "es_es"
                cfg["extra_jvm_args"] = ""
                save_config(cfg)
                self._log("Ajustes del launcher restablecidos (cuentas y mundos intactos).")
                dlg.destroy()

            ctk.CTkButton(maint, text="🔧 Reparar instalación", fg_color="#b45309", hover_color="#92400e", command=_repair).pack(side="left", fill="x", expand=True, padx=(0, 6))
            ctk.CTkButton(maint, text="📂 Abrir logs", fg_color="#334155", hover_color="#475569", width=110, command=_open_logs).pack(side="left", padx=4)
            ctk.CTkButton(maint, text="Restablecer", fg_color="#1f2937", hover_color="#334155", width=100, command=_reset).pack(side="left", padx=(4, 0))

            def _save_close() -> None:
                cfg["on_play"] = "minimize" if on_play_var.get() == "Minimizar" else "keep-open"
                cfg["game_lang"] = "es_es" if "es_es" in lang_var.get() else "en_us"
                cfg["fullscreen"] = bool(fs_var.get())
                cfg["extra_jvm_args"] = jvm_entry.get().strip()
                save_config(cfg)
                pack = self._current_pack()
                if pack:
                    inst = INSTANCES_DIR / pack["id"]
                    if inst.exists():
                        sync_instance_options(inst, self._current_edition(), cfg, self._log)
                dlg.destroy()

            b_row = ctk.CTkFrame(dlg, fg_color="transparent")
            b_row.pack(fill="x", padx=18, pady=(6, 14))
            ctk.CTkButton(b_row, text="Cancelar", fg_color="#1f2937", hover_color="#334155", command=dlg.destroy).pack(side="left")
            ctk.CTkButton(b_row, text="Guardar", fg_color="#16a34a", hover_color="#15803d", font=ctk.CTkFont(weight="bold"), command=_save_close).pack(side="right")

        def _start_repair(self) -> None:
            if self.busy or self.game_running:
                return
            pack = self._current_pack()
            if not pack:
                return
            self._set_busy(True)
            threading.Thread(target=self._run_repair, args=(pack,), daemon=True).start()

        def _run_repair(self, pack: dict[str, Any]) -> None:
            try:
                inst = INSTANCES_DIR / pack["id"]
                inst.mkdir(parents=True, exist_ok=True)
                downloads = BASE_DIR / "downloads"
                if downloads.exists():
                    for pf in list(downloads.glob("*.part")) + list(downloads.glob("*.part.json")):
                        pf.unlink(missing_ok=True)
                self._set_progress(0.15, "Reparando Java y runtime...")
                java_gui = ensure_java(int(pack["java_major"]), self._set_progress)
                ensure_loader_installed(pack, java_gui, self._set_progress, self._log)
                self._set_progress(0.65, "Re-verificando parches y mods...")
                apply_patch_updates(pack, inst, self._set_progress, self._log)
                delta_url = str(pack.get("delta_manifest_url") or self.packs_data.get("delta_manifest_url", "")).strip()
                if delta_url:
                    sync_delta_mods(delta_url, inst, self._current_edition(), self._set_progress, self._log)
                sync_instance_options(inst, self._current_edition(), cfg, self._log, force_rp=True)
                self._log("Reparación completada (mundos y mods propios intactos).")
                self._set_progress(1.0, "Instalación reparada y verificada.")
            except Exception as e:
                self._log(f"ERROR reparando: {e}")
                self._set_progress(0, f"Error reparando: {e}")
            finally:
                self._set_busy(False)

        def _start_self_update(self, url: str, new_ver: str) -> None:
            if not getattr(sys, "frozen", False):
                webbrowser.open(url)
                return
            if self.busy or self.game_running:
                return
            self._set_busy(True)
            threading.Thread(target=self._run_self_update, args=(url, new_ver), daemon=True).start()

        def _run_self_update(self, url: str, new_ver: str) -> None:
            try:
                dl_dir = BASE_DIR / "downloads"
                dl_dir.mkdir(parents=True, exist_ok=True)
                new_exe = dl_dir / f"Linggango_v{new_ver}.exe"
                self._log(f"Descargando actualización del launcher v{new_ver}...")
                download_stream(url, new_exe, self._set_progress, label=f"Launcher v{new_ver}")
                if new_exe.stat().st_size < 5 * 1024 * 1024 or new_exe.read_bytes()[:2] != b"MZ":
                    new_exe.unlink(missing_ok=True)
                    raise RuntimeError("El archivo descargado no es un ejecutable válido.")
                cur_exe = Path(sys.executable).resolve()
                bat = Path(os.environ.get("TEMP", str(dl_dir))) / "linggango_update.bat"
                bat_txt = (
                    "@echo off\n"
                    "ping 127.0.0.1 -n 3 > nul\n"
                    f'copy /y "{new_exe}" "{cur_exe}" > nul\n'
                    f'start "" "{cur_exe}"\n'
                    f'del /f /q "{new_exe}" > nul 2>&1\n'
                    'del "%~f0" > nul 2>&1\n'
                )
                bat.write_text(bat_txt, encoding="utf-8")
                self._log(f"Reiniciando en Linggango v{new_ver}...")
                subprocess.Popen(["cmd", "/c", str(bat)], creationflags=0x08000000)
                self.after(200, self.destroy)
            except Exception as e:
                self._log(f"ERROR actualizando launcher: {e}")
                self._set_progress(0, f"Error actualizando: {e}")
                self._set_busy(False)

        def _is_ms_mode(self) -> bool:
            return "Microsoft" in self.auth_var.get()

        def _current_edition(self) -> str:
            return "completo" if self.ed_var.get() == "COMPLETO" else "lite"

        def _current_pack(self) -> Optional[dict[str, Any]]:
            return self.packs_by_name.get(self.pack_var.get())

        def _update_ed_desc(self) -> None:
            if self._current_edition() == "completo":
                self.ed_desc.configure(
                    text="COMPLETO (+52 MB): Shaders Mellow/Bliss, F5 libre, Punchy!, Fresh Animations, Cinematic Interactions y Show the Lyrics."
                )
            else:
                self.ed_desc.configure(
                    text="LITE (Recomendado): ~421 mods optimizados, sin shaders ni visuales pesados. 100% compatible con el servidor."
                )

        def _refresh_auth_panel(self, _val: str = "") -> None:
            self.offline_frame.pack_forget()
            self.ms_frame.pack_forget()
            if self._is_ms_mode():
                self.ms_login_btn.pack_forget()
                self.ms_logout_btn.pack_forget()
                self.ms_hint_lbl.pack_forget()
                if self.ms_account:
                    self.ms_status_lbl.configure(
                        text=f"Conectado:  {self.ms_account['name']}", text_color="#4ade80"
                    )
                    self.ms_logout_btn.pack(fill="x", pady=(0, 8))
                else:
                    self.ms_status_lbl.configure(
                        text="No has iniciado sesión todavía.", text_color="#fbbf24"
                    )
                    self.ms_login_btn.pack(fill="x", pady=(0, 8))
                self.ms_hint_lbl.pack(anchor="w")
                self.ms_frame.pack(fill="both", expand=True)
            else:
                self.offline_frame.pack(fill="both", expand=True)
            self._persist_ui()

        def _logout_ms(self) -> None:
            clear_ms_account()
            self.ms_account = None
            self._log("Sesión de Microsoft cerrada.")
            self._refresh_auth_panel()

        def _open_ms_login_dialog(self) -> None:
            import customtkinter as ctk
            import minecraft_launcher_lib as mll

            login_url, state, code_verifier = mll.microsoft_account.get_secure_login_data(
                MS_CLIENT_ID, MS_REDIRECT_URI
            )
            try:
                webbrowser.open(login_url)
            except Exception:
                pass

            dlg = ctk.CTkToplevel(self)
            dlg.title("Iniciar sesión con Microsoft")
            dlg.geometry("560x260")
            dlg.configure(fg_color="#0f172a")
            dlg.transient(self)
            dlg.grab_set()

            ctk.CTkLabel(
                dlg, text="Inicio de sesión Premium (Microsoft)", font=ctk.CTkFont(size=16, weight="bold")
            ).pack(anchor="w", padx=18, pady=(16, 6))
            ctk.CTkLabel(
                dlg,
                text=(
                    "1. Se abrió tu navegador para iniciar sesión en Microsoft.\n"
                    "2. Al terminar verás una página en blanco (login.live.com/oauth20_desktop.srf?code=...).\n"
                    "3. Copia la URL completa de la barra de direcciones y pégala aquí:"
                ),
                font=ctk.CTkFont(size=12),
                text_color="#cbd5e1",
                justify="left",
            ).pack(anchor="w", padx=18, pady=(0, 10))

            url_entry = ctk.CTkEntry(dlg, height=36, placeholder_text="https://login.live.com/oauth20_desktop.srf?code=...")
            url_entry.pack(fill="x", padx=18, pady=(0, 6))
            err_lbl = ctk.CTkLabel(dlg, text="", font=ctk.CTkFont(size=11), text_color="#f87171")
            err_lbl.pack(anchor="w", padx=18, pady=(0, 8))

            btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
            btn_row.pack(fill="x", padx=18, pady=(0, 14))

            def _reopen() -> None:
                webbrowser.open(login_url)

            def _confirm() -> None:
                raw_url = url_entry.get().strip()
                if not raw_url:
                    err_lbl.configure(text="Pega la URL de redirección completa.")
                    return
                err_lbl.configure(text="Validando cuenta...", text_color="#38bdf8")

                def _worker() -> None:
                    try:
                        auth_code = mll.microsoft_account.parse_auth_code_url(raw_url, state)
                        login_data = mll.microsoft_account.complete_login(
                            MS_CLIENT_ID, None, MS_REDIRECT_URI, auth_code, code_verifier
                        )
                        acc = {
                            "name": login_data["name"],
                            "id": login_data["id"],
                            "access_token": login_data["access_token"],
                            "refresh_token": login_data["refresh_token"],
                        }
                        save_ms_account(acc)
                        self.ms_account = acc
                        self._log(f"Cuenta Microsoft conectada: {acc['name']}")
                        self.after(0, lambda: (self._refresh_auth_panel(), dlg.destroy()))
                    except Exception as e:
                        self.after(0, lambda: err_lbl.configure(text=f"Error: {e}", text_color="#f87171"))

                threading.Thread(target=_worker, daemon=True).start()

            ctk.CTkButton(btn_row, text="Abrir navegador otra vez", fg_color="#334155", hover_color="#475569", command=_reopen).pack(side="left")
            ctk.CTkButton(btn_row, text="Confirmar", fg_color="#16a34a", hover_color="#15803d", font=ctk.CTkFont(weight="bold"), command=_confirm).pack(side="right")

        def _on_ram_changed(self, v: float) -> None:
            gb = int(round(v))
            self.ram_label.configure(text=f"RAM asignada: {gb} GB  (PC: {total_ram} GB)")
            self._schedule_persist()

        def _on_edition_changed(self, _val: str) -> None:
            self._update_ed_desc()
            pack = self._current_pack()
            if pack:
                rec = pack.get("recommended_ram_completo", 7) if self._current_edition() == "completo" else pack.get("recommended_ram_lite", 6)
                rec = min(max_ram_slider, max(4, int(rec)))
                self.ram_slider.set(rec)
                self._on_ram_changed(rec)
            self._persist_ui()

        def _on_pack_changed(self, name: str) -> None:
            pack = self.packs_by_name.get(name)
            if not pack:
                return
            short_title = pack.get("short_name") or pack["name"].split(" (")[0]
            self.title(short_title)
            self.hero_title.configure(text=short_title)
            loader_lbl = f"{pack['loader'].capitalize()} {pack['mc_version']}"
            self.hero_sub.configure(text=f"v{pack['version']}  ·  {loader_lbl}  ·  Instancia Aislada")
            self._persist_ui()

        def _schedule_persist(self, delay_ms: int = 250) -> None:
            if not getattr(self, "_ui_ready", False):
                return
            if self._save_after_id is not None:
                try:
                    self.after_cancel(self._save_after_id)
                except Exception:
                    pass
                self._save_after_id = None
            self._save_after_id = self.after(delay_ms, self._persist_ui)

        def _persist_ui(self) -> None:
            if not getattr(self, "_ui_ready", False):
                return
            if self._save_after_id is not None:
                try:
                    self.after_cancel(self._save_after_id)
                except Exception:
                    pass
                self._save_after_id = None
            cfg["auth_mode"] = "microsoft" if self._is_ms_mode() else "offline"
            typed_name = self.user_entry.get().strip()
            if typed_name:
                cfg["username"] = typed_name
                hist = [str(n).strip() for n in (cfg.get("saved_usernames") or []) if str(n).strip() and str(n).strip() != typed_name]
                cfg["saved_usernames"] = ([typed_name] + hist)[:6]
            cfg["edition"] = self._current_edition()
            cfg["ram_gb"] = int(round(self.ram_slider.get()))
            cfg["open_multiplayer"] = bool(self.mp_var.get())
            cfg["banner_idx"] = int(self.active_banner_idx)
            pack = self._current_pack()
            if pack:
                cfg["selected_pack"] = pack["id"]
            save_config(cfg)

        def _on_close(self) -> None:
            self._persist_ui()
            self.destroy()

        def _load_catalog(self) -> None:
            self._log("Obteniendo catálogo packs.json desde GitHub...")
            url = cfg.get("packs_url", DEFAULT_PACKS_URL)
            data = None
            try:
                data = fetch_json(url, timeout=12)
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                CACHE_PACKS_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception as e:
                self._log(f"Sin conexión al catálogo ({e}), usando caché local.")
                if CACHE_PACKS_PATH.exists():
                    data = json.loads(CACHE_PACKS_PATH.read_text(encoding="utf-8"))
            if not data or not data.get("packs"):
                self._set_progress(0, "Sin conexión: no se pudo cargar packs.json.")
                return
            self.packs_data = data
            self.packs_by_name = {p["name"]: p for p in data["packs"]}
            names = list(self.packs_by_name.keys())
            selected_name = names[0]
            saved_id = cfg.get("selected_pack", "")
            for p in data["packs"]:
                if p["id"] == saved_id:
                    selected_name = p["name"]
                    break
            lv = str(data.get("launcher_latest_version", LAUNCHER_VERSION))
            dl_update_url = str(data.get("launcher_download_url", "")).strip()
            has_update = _parse_ver(lv) > _parse_ver(LAUNCHER_VERSION)
            if has_update:
                self._log(f"Nueva versión disponible: v{lv} ({dl_update_url})")

            def _apply() -> None:
                self.pack_menu.configure(values=names)
                self.pack_var.set(selected_name)
                self._on_pack_changed(selected_name)
                if has_update and dl_update_url:
                    self.ver_lbl.configure(
                        text=f"⬇ Actualizar v{lv}", text_color="#fbbf24", cursor="hand2"
                    )
                    self.ver_lbl.bind("<Button-1>", lambda _e, u=dl_update_url, v=lv: self._start_self_update(u, v))
                self._set_progress(1.0, "Listo para jugar.")
                self._log(f"Catálogo listo ({len(names)} modpack(s)).")
            self.after(0, _apply)

        def _open_instance_dir(self) -> None:
            pack = self._current_pack()
            target = INSTANCES_DIR / (pack["id"] if pack else "")
            target.mkdir(parents=True, exist_ok=True)
            os.startfile(str(target))

        def _start_sync_only(self) -> None:
            if self.busy or self.game_running:
                return
            pack = self._current_pack()
            if not pack:
                return
            self._persist_ui()
            self._set_busy(True)
            threading.Thread(target=self._run_sync_only, args=(pack,), daemon=True).start()

        def _run_sync_only(self, pack: dict[str, Any]) -> None:
            try:
                inst = INSTANCES_DIR / pack["id"]
                inst.mkdir(parents=True, exist_ok=True)
                p_cnt = apply_patch_updates(pack, inst, self._set_progress, self._log)
                delta_url = str(pack.get("delta_manifest_url") or self.packs_data.get("delta_manifest_url", "")).strip()
                a = r = 0
                if delta_url:
                    self._set_progress(0.35, "Comprobando solo mods nuevos/actualizados...")
                    a, r = sync_delta_mods(delta_url, inst, self._current_edition(), self._set_progress, self._log)
                self._log(f"Sync OK: {p_cnt} parche(s), +{a} añadidos/actualizados, -{r} quitados.")
                self._set_progress(1.0, f"Al día ({p_cnt} parche(s), +{a} / -{r}).")
            except Exception as e:
                self._log(f"ERROR sync: {e}")
                self._set_progress(0, f"Error: {e}")
            finally:
                self._set_busy(False)

        def _start_play(self) -> None:
            if self.busy or self.game_running:
                return
            pack = self._current_pack()
            if not pack:
                self._set_progress(0, "Espera un segundo a que cargue el catálogo.")
                return
            if self._is_ms_mode():
                if not self.ms_account:
                    self._set_progress(0, "Inicia sesión con Microsoft o cambia a No Premium.")
                    self._open_ms_login_dialog()
                    return
            else:
                if len(self.user_entry.get().strip()) < 2:
                    self._set_progress(0, "Escribe un nickname válido (mínimo 2 letras).")
                    return
            self._persist_ui()
            self._set_busy(True)
            threading.Thread(target=self._run_play, args=(pack,), daemon=True).start()

        def _resolve_auth_options(self) -> dict[str, str]:
            import minecraft_launcher_lib as mll
            if self._is_ms_mode() and self.ms_account:
                self._set_progress(0.03, "Verificando sesión de Microsoft...")
                try:
                    ref = mll.microsoft_account.complete_refresh(
                        MS_CLIENT_ID, None, MS_REDIRECT_URI, self.ms_account["refresh_token"]
                    )
                    acc = {
                        "name": ref["name"],
                        "id": ref["id"],
                        "access_token": ref["access_token"],
                        "refresh_token": ref["refresh_token"],
                    }
                    save_ms_account(acc)
                    self.ms_account = acc
                    self.after(0, self._refresh_auth_panel)
                except Exception as e:
                    raise RuntimeError(f"La sesión de Microsoft expiró; vuelve a iniciar sesión. ({e})")
                return {
                    "username": acc["name"],
                    "uuid": acc["id"],
                    "token": acc["access_token"],
                }
            name = self.user_entry.get().strip() or "Jugador"
            return {"username": name, "uuid": offline_uuid(name), "token": "0"}

        def _run_play(self, pack: dict[str, Any]) -> None:
            import minecraft_launcher_lib as mll
            try:
                auth_opts = self._resolve_auth_options()
                edition = self._current_edition()
                ram_gb = int(round(self.ram_slider.get()))
                inst = INSTANCES_DIR / pack["id"]
                inst.mkdir(parents=True, exist_ok=True)
                downloads = BASE_DIR / "downloads"
                downloads.mkdir(parents=True, exist_ok=True)

                # 1. Java
                self._set_progress(0.08, f"Verificando Java {pack['java_major']}...")
                java_gui = ensure_java(int(pack["java_major"]), self._set_progress)
                self._log(f"Java listo: {java_gui}")

                # 2. Base LITE pack (auto-adopts pre-seeded instances so mods are never re-downloaded)
                base_ver = str(pack.get("base_version") or pack["version"])
                if not is_base_installed(inst, pack):
                    base_zip = downloads / f"{pack['id']}-base.zip"
                    self._log("Descargando paquete base LITE (solo la primera vez, 4 conexiones)...")
                    download_stream(
                        pack["base_zip_url"], base_zip, self._set_progress,
                        label="Base LITE", expected_sha256=pack.get("base_zip_sha256", "")
                    )
                    extract_zip_smart(base_zip, inst, self._set_progress, label="Extrayendo base")
                    base_zip.unlink(missing_ok=True)
                    (inst / f".base_installed_{base_ver}").write_text(time.strftime("%Y-%m-%dT%H:%M:%S"), encoding="utf-8")
                    meta = load_instance_meta(inst)
                    meta.update({"pack_id": pack["id"], "base_version": base_ver, "installed_version": pack["version"]})
                    meta.setdefault("applied_patches", [])
                    save_instance_meta(inst, meta)
                    self._log("Base LITE instalada correctamente.")
                else:
                    self._log("Base del modpack ya instalada; omitiendo descarga completa.")

                # 3. Edition addon / toggle
                comp_marker = inst / f".completo_installed_{base_ver}"
                legacy_comp_marker = inst / f".completo_installed_{pack['version']}"
                has_comp = comp_marker.exists() or legacy_comp_marker.exists()
                if edition == "completo":
                    if not has_comp and pack.get("completo_addon_url"):
                        addon_zip = downloads / f"{pack['id']}-completo-addon.zip"
                        self._log("Descargando complemento COMPLETO (~52 MB, 4 conexiones)...")
                        download_stream(
                            pack["completo_addon_url"], addon_zip, self._set_progress,
                            label="Addon COMPLETO", expected_sha256=pack.get("completo_addon_sha256", "")
                        )
                        extract_zip_smart(addon_zip, inst, self._set_progress, label="Aplicando COMPLETO")
                        addon_zip.unlink(missing_ok=True)
                        comp_marker.write_text(time.strftime("%Y-%m-%dT%H:%M:%S"), encoding="utf-8")
                        meta = load_instance_meta(inst)
                        meta["edition"] = "completo"
                        save_instance_meta(inst, meta)
                        self._log("Edición COMPLETO lista.")
                elif has_comp:
                    switch_to_lite_cleanup(inst, pack, self._log)

                # 4. Incremental patch updates & parallel delta mods sync
                apply_patch_updates(pack, inst, self._set_progress, self._log)
                delta_url = str(pack.get("delta_manifest_url") or self.packs_data.get("delta_manifest_url", "")).strip()
                if delta_url:
                    self._set_progress(0.80, "Comprobando mods nuevos/actualizados...")
                    a, r = sync_delta_mods(delta_url, inst, edition, self._set_progress, self._log)
                    if a or r:
                        self._log(f"Mods extra sincronizados: +{a}, -{r}")

                # 5. Spanish/fullscreen/COMPLETO resourcepacks, optional servers.dat + direct Multiplayer screen
                sync_instance_options(inst, edition, cfg, self._log)
                srv_info = pack.get("server", {})
                sync_optional_server_entry(inst, srv_info.get("name", pack["name"]), srv_info.get("ip", ""))
                set_auto_multiplayer_layout(inst, bool(self.mp_var.get()))

                # 6. Install MC + loader (reuses %APPDATA%\.minecraft if present)
                self._set_progress(0.85, f"Preparando {pack['loader']} {pack['loader_version']}...")
                version_id = ensure_loader_installed(pack, java_gui, self._set_progress, self._log)

                # 7. Launch game with crash log capture, lock Play button, minimize & restore on exit
                xms = max(2, min(4, ram_gb // 2))
                jvm_args = [
                    f"-Xmx{ram_gb}G", f"-Xms{xms}G",
                    "-XX:+UseG1GC", "-XX:+ParallelRefProcEnabled", "-XX:MaxGCPauseMillis=50",
                    "-XX:+UnlockExperimentalVMOptions", "-XX:+DisableExplicitGC",
                    "-XX:G1NewSizePercent=30", "-XX:G1MaxNewSizePercent=40", "-XX:G1HeapRegionSize=8M",
                    "-XX:G1ReservePercent=20", "-XX:G1MixedGCCountTarget=4",
                    "-XX:InitiatingHeapOccupancyPercent=15", "-XX:G1MixedGCLiveThresholdPercent=90",
                    "-XX:SurvivorRatio=32",
                ]
                extra_jvm = str(cfg.get("extra_jvm_args", "")).strip()
                if extra_jvm:
                    jvm_args.extend(extra_jvm.split())
                options = {
                    **auth_opts,
                    "executablePath": str(java_gui),
                    "jvmArguments": jvm_args,
                    "gameDirectory": str(inst),
                    "launcherName": "Linggango",
                    "launcherVersion": LAUNCHER_VERSION,
                }
                cmd = mll.command.get_minecraft_command(version_id, str(MC_DIR), options)
                log_file = inst / "logs" / "launcher_launch.log"
                log_file.parent.mkdir(parents=True, exist_ok=True)
                self._log(f"Iniciando {pack['name']} ({edition.upper()}, {ram_gb} GB) como '{auth_opts['username']}'...")
                self._set_progress(1.0, "¡Abriendo Minecraft!")
                launch_ts = time.time()
                lf = open(log_file, "w", encoding="utf-8", errors="replace")
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(inst),
                    stdout=lf,
                    stderr=subprocess.STDOUT,
                    creationflags=(0x00000008 if os.name == "nt" else 0),
                )
                time.sleep(2.5)
                rc = proc.poll()
                if rc is not None and rc != 0:
                    lf.close()
                    self.after(0, lambda: self._on_game_exited(rc, log_file, launch_ts))
                elif rc is None:
                    self.game_proc = proc
                    self.game_running = True
                    self.after(0, lambda: self._set_game_running(True))
                    self._set_progress(1.0, "Minecraft en ejecución...")

                    def _watch_game() -> None:
                        exit_code = proc.wait()
                        try:
                            lf.close()
                        except Exception:
                            pass
                        self.game_proc = None
                        self.after(0, lambda: self._on_game_exited(exit_code, log_file, launch_ts))

                    threading.Thread(target=_watch_game, daemon=True).start()
                else:
                    lf.close()
                    self._set_progress(1.0, "Juego cerrado. Listo para jugar.")
            except Exception as e:
                self._log(f"ERROR: {e}")
                self._set_progress(0, f"Error: {e}")
            finally:
                if not self.game_running:
                    self._set_busy(False)

    app = LinggangoApp()
    app.mainloop()


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(run_self_test())
    run_gui()
