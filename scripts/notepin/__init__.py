"""Built-in offline Plaud NotePin S BLE & optional manual Wi-Fi receiver for Voice Memory."""
from __future__ import annotations

from .credentials import (
    export_pairing_file,
    get_notepin_dir,
    has_required_pem_keys,
    import_pairing_file,
    list_paired_devices,
    migrate_from_openpin,
)
from .driver import (
    abort_ble_sync,
    connect_notepin,
    disconnect_notepin,
    get_driver_status,
    get_sync_progress,
    list_notepin_files,
    scan_notepin_devices,
    set_notepin_find_my,
    sync_notepin_ble,
)

__all__ = [
    "abort_ble_sync",
    "connect_notepin",
    "disconnect_notepin",
    "export_pairing_file",
    "get_driver_status",
    "get_notepin_dir",
    "get_sync_progress",
    "has_required_pem_keys",
    "import_pairing_file",
    "list_notepin_files",
    "list_paired_devices",
    "migrate_from_openpin",
    "scan_notepin_devices",
    "set_notepin_find_my",
    "sync_notepin_ble",
]
