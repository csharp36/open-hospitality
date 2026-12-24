"""Per-org encrypted archive storage for Admin Night-Audit Inbox attachments.

Mirrors `PhotoStore` without sharing `photo_store.org_from_key()`:
- Every object key MUST match `inbox/org-{org_id}/...`; malformed keys raise
  `ValueError` and NEVER fall back to org 1.
- Every org (including org 1) derives its own AES-256-GCM key via HKDF-SHA256
  with salt `str(org_id)` and fixed domain label `b"usali-inbox-blob-key-v1"`.
- Production writes ciphertext into the CMEK-encrypted GCS bucket (double-layer
  encryption) with a 90-day lifecycle expiry on `inbox/`. Local dev writes
  ciphertext under `settings.inbox_store_dir`.
"""

import base64
import os
import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from usali.config import get_settings

if TYPE_CHECKING:
    from usali.config import Settings

_NONCE_BYTES = 12
_GCM_TAG_BYTES = 16
_INBOX_HKDF_INFO = b"usali-inbox-blob-key-v1"
_INBOX_KEY_RE = re.compile(r"^inbox/org-([1-9]\d*)/([^\x00]+)$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")


class InboxBlobNotFound(FileNotFoundError):
    """No archived inbox file exists under that key (missing or expired)."""


def inbox_key(
    org_id: int, item_id: int, sha256: str, received_at: datetime
) -> str:
    """Build the canonical per-org archive object key for an `inbox_item`."""
    oid = int(org_id)
    iid = int(item_id)
    if oid < 1:
        raise ValueError(f"org_id must be >= 1, got {org_id!r}")
    if iid < 1:
        raise ValueError(f"item_id must be >= 1, got {item_id!r}")
    digest = sha256.strip().lower()
    if len(digest) < 12 or not _HEX_RE.fullmatch(digest):
        raise ValueError(f"sha256 must be a hex digest of at least 12 chars: {sha256!r}")
    return f"inbox/org-{oid}/{received_at:%Y/%m}/{iid}-{digest[:12]}"


def parse_org_from_inbox_key(key: str) -> int:
    """Strictly parse `org_id` from `inbox/org-{org_id}/...`.

    Refuses anything outside that shape (including path traversal, empty path
    segments, org 0, or un-prefixed keys) with `ValueError` — never falls back
    to the founding org.
    """
    match = _INBOX_KEY_RE.fullmatch(key)
    if match is None or "\\" in key:
        raise ValueError(f"malformed inbox object key: {key!r}")
    segments = key.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise ValueError(f"unsafe inbox object key: {key!r}")
    return int(match.group(1))


def _master_key() -> bytes:
    raw = base64.b64decode(get_settings().field_encryption_key)
    if len(raw) != 32:
        raise ValueError("field_encryption_key must decode to 32 bytes (AES-256)")
    return raw


def _inbox_data_key(org_id: int) -> bytes:
    """Derive a per-org 32-byte AES-256-GCM key for inbox archive blobs."""
    oid = int(org_id)
    if oid < 1:
        raise ValueError(f"org_id must be >= 1, got {org_id!r}")
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=str(oid).encode("ascii"),
        info=_INBOX_HKDF_INFO,
    ).derive(_master_key())


def encrypt_inbox_blob(data: bytes, org_id: int) -> bytes:
    """AES-256-GCM encrypt raw inbox attachment bytes under `org_id`'s key."""
    nonce = os.urandom(_NONCE_BYTES)
    return nonce + AESGCM(_inbox_data_key(org_id)).encrypt(nonce, data, None)


def decrypt_inbox_blob(blob: bytes, org_id: int) -> bytes:
    """Decrypt ciphertext sealed by `encrypt_inbox_blob` for `org_id`."""
    if len(blob) < _NONCE_BYTES + _GCM_TAG_BYTES:
        raise ValueError("malformed inbox ciphertext")
    nonce, ct = blob[:_NONCE_BYTES], blob[_NONCE_BYTES:]
    return AESGCM(_inbox_data_key(org_id)).decrypt(nonce, ct, None)


class InboxStore(Protocol):
    def put(self, key: str, data: bytes) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


class GCSInboxStore:
    """CMEK GCS-backed inbox archive with app-side per-org AES-256-GCM encryption.

    The storage client is constructed lazily so tests and non-GCP environments
    never touch metadata credentials at app startup.
    """

    def __init__(self, bucket_name: str, client: Any | None = None) -> None:
        self.bucket_name = bucket_name
        self._client = client

    def _bucket(self) -> Any:
        if self._client is None:
            from google.cloud import storage  # type: ignore[import-untyped]

            self._client = storage.Client()
        return self._client.bucket(self.bucket_name)

    def put(self, key: str, data: bytes) -> None:
        org_id = parse_org_from_inbox_key(key)
        self._bucket().blob(key).upload_from_string(
            encrypt_inbox_blob(data, org_id),
            content_type="application/octet-stream",
        )

    def get(self, key: str) -> bytes:
        from google.api_core.exceptions import NotFound

        org_id = parse_org_from_inbox_key(key)
        try:
            blob = self._bucket().blob(key).download_as_bytes()
        except NotFound:
            raise InboxBlobNotFound(key) from None
        return decrypt_inbox_blob(bytes(blob), org_id)

    def delete(self, key: str) -> None:
        from google.api_core.exceptions import NotFound

        parse_org_from_inbox_key(key)
        try:
            self._bucket().blob(key).delete()
        except NotFound:
            pass


class LocalInboxStore:
    """Encrypted local filesystem archive fallback for dev and single-node installs."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    def _resolve(self, key: str) -> tuple[Path, int]:
        org_id = parse_org_from_inbox_key(key)
        root_resolved = self._root.resolve()
        path = (self._root / key).resolve()
        if not path.is_relative_to(root_resolved):
            raise ValueError(f"inbox key escapes the store root: {key!r}")
        return path, org_id

    def put(self, key: str, data: bytes) -> None:
        path, org_id = self._resolve(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(encrypt_inbox_blob(data, org_id))

    def get(self, key: str) -> bytes:
        path, org_id = self._resolve(key)
        if not path.is_file():
            raise InboxBlobNotFound(key)
        return decrypt_inbox_blob(path.read_bytes(), org_id)

    def delete(self, key: str) -> None:
        path, _org_id = self._resolve(key)
        path.unlink(missing_ok=True)


class InMemoryInboxStore:
    """In-memory per-org encrypted test double."""

    def __init__(self) -> None:
        self._blobs: dict[str, bytes] = {}

    def put(self, key: str, data: bytes) -> None:
        org_id = parse_org_from_inbox_key(key)
        self._blobs[key] = encrypt_inbox_blob(data, org_id)

    def get(self, key: str) -> bytes:
        org_id = parse_org_from_inbox_key(key)
        if key not in self._blobs:
            raise InboxBlobNotFound(key)
        return decrypt_inbox_blob(self._blobs[key], org_id)

    def delete(self, key: str) -> None:
        parse_org_from_inbox_key(key)
        self._blobs.pop(key, None)

    def keys(self) -> set[str]:
        return set(self._blobs)

    def raw_ciphertext(self, key: str) -> bytes:
        if key not in self._blobs:
            raise InboxBlobNotFound(key)
        return self._blobs[key]


def inbox_store_from_settings(settings: "Settings") -> InboxStore:
    """Select GCS when `photo_store_gcs_bucket` is set, else encrypted local dir."""
    if settings.photo_store_gcs_bucket:
        return GCSInboxStore(settings.photo_store_gcs_bucket)
    return LocalInboxStore(settings.inbox_store_dir)
