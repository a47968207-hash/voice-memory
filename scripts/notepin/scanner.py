"""Parse Plaud NotePin S BLE advertising data.
Adapted from OpenPin (MIT License, Copyright (c) 2026 Ollie Bednal).
"""
from __future__ import annotations

import struct
from typing import Any, Dict, Optional

PROJECT_CODES = {
    712: "IzyRec",
    880: "PLAUD NotePin",
    881: "PLAUD Note Pro",
    882: "Plaud NotePin S",
    888: "Plaud Note",
    901: "G101 Glasses",
}


def parse_manufacturer_data(mfr_data: Dict[int, bytes]) -> Optional[Dict[str, Any]]:
    """Parse Plaud manufacturer-specific BLE advertising payload."""
    for company_id, data in (mfr_data or {}).items():
        if len(data) < 6:
            continue
        try:
            if len(data) >= 14 and data[1] == 0x56:  # 'V'
                version_number = struct.unpack_from("<H", data, 2)[0]
                sn_length = data[5]
                if 6 + sn_length <= len(data):
                    sn_raw = data[6 : 6 + sn_length]
                    serial_number = sn_raw.hex().upper()
                    model = "Unknown Plaud"
                    sn_prefix = serial_number[:3]
                    for code, name in PROJECT_CODES.items():
                        if serial_number.startswith(str(code)):
                            model = name
                            break
                    port_version = 0
                    pv_offset = 6 + sn_length + 1
                    if pv_offset < len(data):
                        port_version = data[pv_offset]
                    return {
                        "company_id": company_id,
                        "project_code": int(sn_prefix) if sn_prefix.isdigit() else 0,
                        "model": model,
                        "version_type": chr(data[1]),
                        "version": version_number,
                        "serial_number": serial_number,
                        "port_version": port_version,
                    }

            length = data[0]
            if length < 2 or length > len(data):
                continue
            project_code = struct.unpack_from("<H", data, 1)[0]
            if project_code in PROJECT_CODES:
                result: Dict[str, Any] = {
                    "company_id": company_id,
                    "project_code": project_code,
                    "model": PROJECT_CODES[project_code],
                }
                offset = 3
                if offset < len(data):
                    result["version_type"] = chr(data[offset]) if data[offset] < 128 else "?"
                    offset += 1
                if offset + 2 <= len(data):
                    result["version"] = struct.unpack_from("<H", data, offset)[0]
                    offset += 2
                if offset < len(data):
                    sn_bytes = data[offset:]
                    if len(sn_bytes) > 2:
                        result["serial_number"] = sn_bytes[:-2].decode("ascii", errors="replace")
                        result["port_version"] = struct.unpack_from("<H", sn_bytes, len(sn_bytes) - 2)[0]
                    else:
                        result["serial_number"] = sn_bytes.decode("ascii", errors="replace")
                return result
        except (struct.error, IndexError):
            continue
    return None
