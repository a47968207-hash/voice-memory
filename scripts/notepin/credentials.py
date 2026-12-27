"""Isolated macOS Keychain & private App Support credential manager for NotePin S.

Security rules:
1. All runtime files live outside the git repository under:
   `~/Library/Application Support/Voice Memory/notepin/` (`0700` dirs, `0600` files).
2. Per-device `sn_signature` and `bind_token` live in macOS login Keychain under
   dedicated service `"Voice Memory NotePin pairing"` (passed via `security -i` stdin,
   never exposed in `ps aux` process arguments, never written to git).
3. One-click offline migration (`migrate_from_openpin`) reads existing credentials from
   Keychain service `"Plaud V2 pairing"` (and fallback `~/Library/Application Support/Plaud V2/.plaud_v2_config.json`)
   plus copies the 4 RSA `.pem` files from `/Applications/Open Pin.app/Contents/Resources/keys/`
   without modifying or deleting Open Pin's data and without making any network calls.
"""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from typing import Any, Dict, List, Optional, Tuple

SECURITY = "/usr/bin/security"
VM_KEYCHAIN_SERVICE = "Voice Memory NotePin pairing"
LEGACY_OPENPIN_SERVICES = ("Plaud V2 pairing", "Plaud V2 (Dev) pairing")
INDEX_ACCOUNT = "index"
DEFAULT_DEVICE_NAME = "Plaud NotePin S"
KEYCHAIN_TIMEOUT_S = 15
_RC_NOT_FOUND = 44

REQUIRED_PEM_FILES = (
    "e2ee_private.pem",
    "e2ee_public.pem",
    "app_private.pem",
    "app_public.pem",
)

_SERIAL_RE = re.compile(r"^(?:[0-9A-F]{2}){4,32}$")
_BASE64_RE = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
_TOKEN_RE = re.compile(r"^[\x21-\x7e]{1,64}$")
_lock = threading.RLock()

PAIRING_EXPORT_FORMAT = "plaud-v2-pairing"
PAIRING_EXPORT_VERSION = 1


def get_notepin_dir() -> Path:
    env_v = os.environ.get("VOICE_MEMORY_NOTEPIN_DIR", "").strip()
    base = Path(env_v).expanduser() if env_v else (Path.home() / "Library/Application Support/Voice Memory/notepin")
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base, 0o700)
        os.chmod(base.parent, 0o700)
    except OSError:
        pass
    return base


def get_keys_dir() -> Path:
    kdir = get_notepin_dir() / "keys"
    kdir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(kdir, 0o700)
    except OSError:
        pass
    return kdir


def get_recordings_dir() -> Path:
    rdir = get_notepin_dir() / "recordings"
    rdir.mkdir(parents=True, exist_ok=True)
    return rdir


def get_staging_dir() -> Path:
    sdir = get_notepin_dir() / "staging"
    sdir.mkdir(parents=True, exist_ok=True)
    return sdir


def get_quarantine_dir() -> Path:
    qdir = get_notepin_dir() / "quarantine"
    qdir.mkdir(parents=True, exist_ok=True)
    return qdir


def _device_state_path() -> Path:
    return get_notepin_dir() / "device_state.json"


def _fallback_vault_path() -> Path:
    """Used ONLY when `VOICE_MEMORY_KEYCHAIN=0` in isolated unit tests."""
    return get_notepin_dir() / ".test_credentials.json"


def is_valid_serial(value: Any) -> bool:
    return isinstance(value, str) and bool(_SERIAL_RE.match(value))


def is_valid_signature(value: Any) -> bool:
    if not isinstance(value, str) or len(value) % 4 != 0 or not _BASE64_RE.match(value):
        return False
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return False
    return 16 <= len(raw) <= 2048


def is_valid_token(value: Any) -> bool:
    return isinstance(value, str) and bool(_TOKEN_RE.match(value))


def serial_tail(serial: Any) -> str:
    return str(serial or "")[-4:] or "????"


def has_required_pem_keys(keys_dir: Optional[Path] = None) -> bool:
    kdir = keys_dir or get_keys_dir()
    return (kdir / "e2ee_private.pem").exists() and (kdir / "e2ee_public.pem").exists()


def _atomic_write_json_0600(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def load_device_state() -> Dict[str, Any]:
    p = _device_state_path()
    if not p.exists():
        return {"paired_devices": {}, "deleted_ids": []}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {"paired_devices": {}, "deleted_ids": []}
    except Exception:
        return {"paired_devices": {}, "deleted_ids": []}


def update_device_state(mutator) -> Dict[str, Any]:
    with _lock:
        st = load_device_state()
        mutator(st)
        _atomic_write_json_0600(_device_state_path(), st)
        return st


def _keychain_available() -> bool:
    if os.environ.get("VOICE_MEMORY_KEYCHAIN", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    return sys.platform == "darwin" and os.access(SECURITY, os.X_OK)


def _quote(arg: str) -> str:
    if "\n" in arg or "\r" in arg or "\x00" in arg:
        raise ValueError("Invalid line break in Keychain argument")
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _kc_read(service: str, account: str) -> Tuple[str, Optional[str]]:
    if not _keychain_available():
        return "disabled", None
    try:
        r = subprocess.run(
            [SECURITY, "find-generic-password", "-s", service, "-a", account, "-w"],
            capture_output=True,
            text=True,
            timeout=KEYCHAIN_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return "error", None
    if r.returncode == 0:
        out = r.stdout[:-1] if r.stdout.endswith("\n") else r.stdout
        return "ok", out
    if r.returncode == _RC_NOT_FOUND:
        return "missing", None
    return "error", None


def _kc_write(service: str, account: str, secret: str, label: str) -> bool:
    if not _keychain_available():
        with _lock:
            p = _fallback_vault_path()
            cur = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
            cur.setdefault(service, {})[account] = secret
            _atomic_write_json_0600(p, cur)
        return True
    words = [
        "add-generic-password",
        "-U",
        "-s",
        _quote(service),
        "-a",
        _quote(account),
        "-l",
        _quote(label),
        "-X",
        secret.encode("utf-8").hex(),
    ]
    try:
        r = subprocess.run(
            [SECURITY, "-i"],
            input=" ".join(words) + "\n",
            capture_output=True,
            text=True,
            timeout=KEYCHAIN_TIMEOUT_S,
        )
        return r.returncode == 0 and "returned -" not in (r.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return False


def _kc_read_with_test_fallback(service: str, account: str) -> Optional[str]:
    if not _keychain_available():
        p = _fallback_vault_path()
        if not p.exists():
            return None
        try:
            return (json.loads(p.read_text(encoding="utf-8")).get(service) or {}).get(account)
        except Exception:
            return None
    st, val = _kc_read(service, account)
    return val if st == "ok" else None


def save_device_credentials(
    serial: str,
    sn_signature: str,
    bind_token: str,
    name: str = DEFAULT_DEVICE_NAME,
    last_address: str = "",
) -> bool:
    serial = serial.strip().upper()
    if not (is_valid_serial(serial) and is_valid_signature(sn_signature) and is_valid_token(bind_token)):
        raise ValueError(f"无效的 NotePin 配对凭据格式（尾号 {serial_tail(serial)}）")
    payload = json.dumps(
        {
            "serial": serial,
            "name": (name or DEFAULT_DEVICE_NAME).strip()[:64],
            "sn_signature": sn_signature,
            "bind_token": bind_token,
            "saved_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        },
        ensure_ascii=False,
    )
    with _lock:
        ok = _kc_write(
            VM_KEYCHAIN_SERVICE,
            serial,
            payload,
            f"Voice Memory NotePin ({serial_tail(serial)})",
        )
        if not ok:
            return False
        idx_raw = _kc_read_with_test_fallback(VM_KEYCHAIN_SERVICE, INDEX_ACCOUNT)
        try:
            serials = set(json.loads(idx_raw)) if idx_raw else set()
        except Exception:
            serials = set()
        serials.add(serial)
        _kc_write(
            VM_KEYCHAIN_SERVICE,
            INDEX_ACCOUNT,
            json.dumps(sorted(s for s in serials if is_valid_serial(s))),
            "Voice Memory NotePin index",
        )

        def _upd(st: Dict[str, Any]) -> None:
            paired = st.setdefault("paired_devices", {})
            prev = paired.get(serial) if isinstance(paired.get(serial), dict) else {}
            paired[serial] = {
                "name": (name or prev.get("name") or DEFAULT_DEVICE_NAME).strip()[:64],
                "serial_tail": serial_tail(serial),
                "last_address": last_address or prev.get("last_address") or "",
                "updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            }

        update_device_state(_upd)
    return True


def load_device_credentials(serial: str) -> Optional[Dict[str, str]]:
    serial = (serial or "").strip().upper()
    if not is_valid_serial(serial):
        return None
    raw = _kc_read_with_test_fallback(VM_KEYCHAIN_SERVICE, serial)
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except Exception:
        return None
    if (
        not isinstance(obj, dict)
        or obj.get("serial") != serial
        or not is_valid_signature(obj.get("sn_signature"))
        or not is_valid_token(obj.get("bind_token"))
    ):
        return None
    return {
        "serial": serial,
        "name": str(obj.get("name") or DEFAULT_DEVICE_NAME),
        "sn_signature": str(obj["sn_signature"]),
        "bind_token": str(obj["bind_token"]),
    }


def list_paired_serials() -> List[str]:
    serials: set[str] = set()
    idx_raw = _kc_read_with_test_fallback(VM_KEYCHAIN_SERVICE, INDEX_ACCOUNT)
    if idx_raw:
        try:
            for s in json.loads(idx_raw):
                if is_valid_serial(s):
                    serials.add(s)
        except Exception:
            pass
    st = load_device_state()
    for s in (st.get("paired_devices") or {}).keys():
        if is_valid_serial(s) and load_device_credentials(s) is not None:
            serials.add(s)
    return sorted(serials)


def list_paired_devices() -> List[Dict[str, Any]]:
    """Safe summary list for UI/JSON-RPC (never includes sn_signature or bind_token)."""
    st = load_device_state()
    paired_meta = st.get("paired_devices") or {}
    out: List[Dict[str, Any]] = []
    for sn in list_paired_serials():
        cred = load_device_credentials(sn)
        meta = paired_meta.get(sn) if isinstance(paired_meta.get(sn), dict) else {}
        out.append(
            {
                "serial": sn,
                "serial_tail": serial_tail(sn),
                "name": meta.get("name") or (cred or {}).get("name") or DEFAULT_DEVICE_NAME,
                "last_address": meta.get("last_address") or "",
                "last_connected": meta.get("last_connected") or "",
                "has_credentials": cred is not None,
            }
        )
    return out


def remember_connected_device(
    serial: str,
    address: str,
    name: Optional[str] = None,
    port_version: Optional[int] = None,
) -> None:
    serial = (serial or "").strip().upper()
    if not is_valid_serial(serial):
        return

    def _upd(st: Dict[str, Any]) -> None:
        paired = st.setdefault("paired_devices", {})
        cur = paired.get(serial) if isinstance(paired.get(serial), dict) else {}
        cur["name"] = (name or cur.get("name") or DEFAULT_DEVICE_NAME).strip()[:64]
        cur["serial_tail"] = serial_tail(serial)
        if address:
            cur["last_address"] = address
        if port_version is not None:
            cur["port_version"] = int(port_version)
        cur["last_connected"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        paired[serial] = cur

    update_device_state(_upd)


def paired_serial_for_address(address: str) -> Optional[str]:
    if not address:
        return None
    paired = load_device_state().get("paired_devices") or {}
    matches = [
        sn
        for sn, info in paired.items()
        if isinstance(info, dict) and info.get("last_address") == address and load_device_credentials(sn) is not None
    ]
    return matches[0] if len(matches) == 1 else None


def _candidate_openpin_key_dirs() -> List[Path]:
    cands = [
        Path("/Applications/Open Pin.app/Contents/Resources/keys"),
        Path.home() / "Applications/Open Pin.app/Contents/Resources/keys",
        Path.home() / "Applications/Open Pin (English Backup).app/Contents/Resources/keys",
    ]
    env_src = os.environ.get("OPENPIN_KEYS_SOURCE_DIR", "").strip()
    if env_src:
        cands.insert(0, Path(env_src).expanduser())
    return [p for p in cands if p.exists() and p.is_dir()]


def migrate_from_openpin() -> Dict[str, Any]:
    """Read-only offline migration of PEM keys and NotePin S credentials from Open Pin into Voice Memory."""
    keys_dst = get_keys_dir()
    copied_keys: List[str] = []
    if not has_required_pem_keys(keys_dst):
        for src_dir in _candidate_openpin_key_dirs():
            for fname in REQUIRED_PEM_FILES:
                sp = src_dir / fname
                dp = keys_dst / fname
                if sp.exists() and not dp.exists():
                    shutil.copy2(sp, dp)
                    os.chmod(dp, 0o600)
                    copied_keys.append(fname)
            if has_required_pem_keys(keys_dst):
                break

    found_devices: Dict[str, Dict[str, str]] = {}

    # 1. Read explicit Open Pin release & dev Keychain services ("Plaud V2 pairing")
    for svc in LEGACY_OPENPIN_SERVICES:
        st, idx_txt = _kc_read(svc, INDEX_ACCOUNT)
        if st != "ok" or not idx_txt:
            continue
        try:
            sn_list = json.loads(idx_txt)
        except Exception:
            sn_list = []
        if not isinstance(sn_list, list):
            continue
        for sn in sn_list:
            if not is_valid_serial(sn) or sn in found_devices:
                continue
            st_item, raw_item = _kc_read(svc, sn)
            if st_item != "ok" or not raw_item:
                continue
            try:
                obj = json.loads(raw_item)
            except Exception:
                continue
            if (
                isinstance(obj, dict)
                and is_valid_signature(obj.get("sn_signature"))
                and is_valid_token(obj.get("bind_token"))
            ):
                found_devices[sn] = {
                    "serial": sn,
                    "name": str(obj.get("name") or DEFAULT_DEVICE_NAME),
                    "sn_signature": str(obj["sn_signature"]),
                    "bind_token": str(obj["bind_token"]),
                    "last_address": "",
                    "source": f"keychain:{svc}",
                }

    # 2. Enrich last_address (or fallback credentials) from ~/Library/Application Support/Plaud V2/.plaud_v2_config.json
    legacy_dir = Path(os.environ.get("OPENPIN_DATA_DIR") or (Path.home() / "Library/Application Support/Plaud V2")).expanduser()
    cfg_p = legacy_dir / ".plaud_v2_config.json"
    if cfg_p.exists():
        try:
            cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
        if isinstance(cfg, dict):
            sigs = cfg.get("device_sn_signatures") if isinstance(cfg.get("device_sn_signatures"), dict) else {}
            toks = cfg.get("device_bind_tokens") if isinstance(cfg.get("device_bind_tokens"), dict) else {}
            paired = cfg.get("paired_devices") if isinstance(cfg.get("paired_devices"), dict) else {}
            all_sns = set(sigs.keys()) | set(paired.keys())
            for sn in sorted(all_sns):
                if not is_valid_serial(sn):
                    continue
                pinfo = paired.get(sn) if isinstance(paired.get(sn), dict) else {}
                addr = str(pinfo.get("last_address") or "")
                nm = str(pinfo.get("name") or DEFAULT_DEVICE_NAME)
                if sn in found_devices:
                    if addr and not found_devices[sn].get("last_address"):
                        found_devices[sn]["last_address"] = addr
                    continue
                sig_v = sigs.get(sn)
                tok_v = toks.get(sn)
                if is_valid_signature(sig_v) and is_valid_token(tok_v):
                    found_devices[sn] = {
                        "serial": sn,
                        "name": nm,
                        "sn_signature": str(sig_v),
                        "bind_token": str(tok_v),
                        "last_address": addr,
                        "source": "openpin_config",
                    }

    migrated_tails: List[str] = []
    for sn, d in sorted(found_devices.items()):
        if save_device_credentials(
            serial=sn,
            sn_signature=d["sn_signature"],
            bind_token=d["bind_token"],
            name=d["name"],
            last_address=d["last_address"],
        ):
            migrated_tails.append(serial_tail(sn))

    return {
        "ok": has_required_pem_keys(keys_dst) and (len(migrated_tails) > 0 or len(list_paired_serials()) > 0),
        "has_pem_keys": has_required_pem_keys(keys_dst),
        "copied_pem_files": copied_keys,
        "migrated_devices_count": len(migrated_tails),
        "migrated_serial_tails": migrated_tails,
        "active_paired_devices": [
            {"serial_tail": d["serial_tail"], "name": d["name"]} for d in list_paired_devices()
        ],
    }


def import_pairing_file(file_path: Path) -> Dict[str, Any]:
    """Import an offline `plaud-v2-pairing` v1 JSON file into Voice Memory Keychain."""
    p = Path(file_path).expanduser().resolve(strict=True)
    if not p.is_file() or p.stat().st_size > 64 * 1024:
        raise ValueError("配对文件不存在或体积超出 64KB 限制")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("format") != PAIRING_EXPORT_FORMAT or data.get("version") != PAIRING_EXPORT_VERSION:
        raise ValueError("不是有效的 NotePin 配对导出文件 (plaud-v2-pairing v1)")
    devices = data.get("devices")
    if not isinstance(devices, list) or not devices:
        raise ValueError("配对文件中未包含任何设备")
    imported_tails: List[str] = []
    for d in devices[:32]:
        if not isinstance(d, dict):
            continue
        sn = str(d.get("serial") or "").strip().upper()
        sig = d.get("sn_signature")
        tok = d.get("bind_token")
        nm = str(d.get("name") or DEFAULT_DEVICE_NAME)
        if save_device_credentials(sn, sig, tok, name=nm):
            imported_tails.append(serial_tail(sn))
    return {"imported_count": len(imported_tails), "serial_tails": imported_tails}


def export_pairing_file(file_path: Path) -> Dict[str, Any]:
    """Export paired NotePin S credentials to an offline `0600` JSON backup outside repo & app support."""
    target = Path(file_path).expanduser()
    if not target.is_absolute() or target.suffix.lower() != ".json":
        raise ValueError("导出路径必须是 .json 绝对路径")
    notepin_root = get_notepin_dir().resolve()
    repo_root = Path(__file__).resolve().parents[2]
    parent = target.parent.resolve(strict=True)
    resolved_target = parent / target.name
    for forbidden in (notepin_root, repo_root):
        if resolved_target == forbidden or forbidden in resolved_target.parents:
            raise ValueError("为防止密钥泄漏或被误删，请导出到代码仓库与应用数据目录之外的位置")
    devices_payload = []
    for sn in list_paired_serials():
        cred = load_device_credentials(sn)
        if cred:
            devices_payload.append(cred)
    if not devices_payload:
        raise ValueError("当前尚无已配对的 NotePin S 设备可导出")
    export_obj = {
        "format": PAIRING_EXPORT_FORMAT,
        "version": PAIRING_EXPORT_VERSION,
        "exported_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "devices": devices_payload,
    }
    _atomic_write_json_0600(resolved_target, export_obj)
    return {
        "exported_count": len(devices_payload),
        "serial_tails": [serial_tail(d["serial"]) for d in devices_payload],
        "path": str(resolved_target),
    }
