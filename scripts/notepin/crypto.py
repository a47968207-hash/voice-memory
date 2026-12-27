"""RSA & ChaCha20-Poly1305 handshake helpers for Plaud NotePin S.
Adapted from OpenPin (MIT License, Copyright (c) 2026 Ollie Bednal).

Security boundary:
- Private/public PEM keys are NEVER stored inside the git repository.
- They are loaded strictly from `~/Library/Application Support/Voice Memory/notepin/keys/`
  (or `VOICE_MEMORY_NOTEPIN_DIR/keys/`).
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from .credentials import get_keys_dir


def get_known_private_key_paths(keys_dir: Optional[Path] = None) -> List[Path]:
    kdir = keys_dir or get_keys_dir()
    return [kdir / "e2ee_private.pem", kdir / "app_private.pem"]


def get_primary_public_key_path(keys_dir: Optional[Path] = None) -> Path:
    kdir = keys_dir or get_keys_dir()
    return kdir / "e2ee_public.pem"


def load_rsa_private_key(path: Optional[Path] = None):
    target = Path(path) if path else (get_keys_dir() / "e2ee_private.pem")
    with target.open("rb") as f:
        return load_pem_private_key(f.read(), password=None)


def get_public_key_full_pem(keys_dir: Optional[Path] = None) -> str:
    pub_path = get_primary_public_key_path(keys_dir)
    return pub_path.read_text(encoding="utf-8").strip()


def rsa_decrypt(encrypted_data: bytes, private_key=None) -> bytes:
    key = private_key if private_key is not None else load_rsa_private_key()
    return key.decrypt(encrypted_data, asym_padding.PKCS1v15())


def open_session_blob(
    blob: bytes,
    keys_dir: Optional[Path] = None,
) -> Optional[Tuple[bytes, bytes, bytes, Path]]:
    """Decrypt NotePin session blob with available private keys and verify `PLAUD.AI` tag."""
    for path in get_known_private_key_paths(keys_dir):
        if not path.exists():
            continue
        try:
            dec = rsa_decrypt(blob, load_rsa_private_key(path))
        except (OSError, ValueError):
            continue
        key, nonce, aad, ct = dec[:32], dec[32:44], dec[44:56], dec[56:]
        try:
            if len(dec) > 56 and ChaCha20Poly1305(key).decrypt(nonce, ct, aad) == b"PLAUD.AI":
                return key, nonce, aad, path
        except InvalidTag:
            continue
    return None
