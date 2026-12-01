"""Attachments of a Matrix account, downloaded once into its media directory.

No libpurple/PyGObject imports. The homeserver serves media only to authenticated requests, so this runs on
the asyncio thread with the account's client.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from pathlib import Path
import nio
from nio.crypto import decrypt_attachment
from nio.exceptions import EncryptionError

log = logging.getLogger(__name__)

MAX_BYTES = 100 * 1024 * 1024  # bigger files are not downloaded (they would only fill the disk)
PARALLEL = 4
TIMEOUT_S = 60.0
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_NAME_LIMIT = 80


def _safe_name(name: str | None, fallback: str) -> str:
    """A file name that cannot leave the directory and is not too long for any file system."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = _SAFE.sub("_", base).strip("._-")
    if not base:
        base = fallback
    if len(base) > _NAME_LIMIT:
        stem, dot, suffix = base.rpartition(".")
        base = (stem[: _NAME_LIMIT - len(suffix) - 1] + "." + suffix) if dot and len(suffix) <= 8 else base[:_NAME_LIMIT]
    return base


class MediaFiles:
    """The attachments of one account: ``<media dir>/<hash of the mxc>-<name>``, downloaded once."""

    def __init__(self, directory: Path, client: nio.AsyncClient) -> None:
        self.directory = directory
        self._client = client
        self._paths: dict[str, str | None] = {}  # mxc -> local file (None: not available)
        self._slots = asyncio.Semaphore(PARALLEL)

    def known(self, mxc: str) -> str | None:
        return self._paths.get(mxc)

    async def fetch(self, mxc: str, name: str | None = None, encrypted: dict | None = None,
                    mimetype: str | None = None) -> str | None:
        """The local file for ``mxc`` (downloading it if needed), or ``None`` when it cannot be had.

        ``encrypted`` is the ``file`` object of a Matrix message: those uploads are AES-CTR encrypted on the
        server (Element X and most mobile clients send pictures that way) and have to be decrypted here.
        """
        if mxc in self._paths:
            return self._paths[mxc]
        self._paths[mxc] = None  # a second request while this one runs does not download twice
        path = self._existing(mxc, encrypted is not None)
        if path is None:
            async with self._slots:
                path = await self._download(mxc, name, encrypted, mimetype)
        self._paths[mxc] = str(path) if path is not None else None
        return self._paths[mxc]

    def _name_for(self, mxc: str, name: str | None, encrypted: bool) -> str:
        # "e-" marks a decrypted file: files saved before 0.7.1 (ciphertext of an encrypted upload) are never
        # taken for one of them.
        digest = hashlib.sha1(mxc.encode()).hexdigest()[:12]
        return digest + ("-e-" if encrypted else "-") + name

    def _existing(self, mxc: str, encrypted: bool) -> Path | None:
        digest = hashlib.sha1(mxc.encode()).hexdigest()[:12]
        found = sorted(self.directory.glob(digest + "-*")) if self.directory.is_dir() else []
        marked = digest + "-e-"
        found = [p for p in found if p.name.startswith(marked) == encrypted]
        return found[0] if found else None

    async def _download(self, mxc: str, name: str | None, encrypted: dict | None,
                        mimetype: str | None) -> Path | None:
        try:
            resp = await asyncio.wait_for(self._client.download(mxc=mxc), TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("could not download %s: %s", mxc, exc)
            return None
        if not isinstance(resp, nio.MemoryDownloadResponse):
            log.warning("could not download %s: %s", mxc, resp)
            return None
        if len(resp.body) > MAX_BYTES:
            log.warning("not downloading %s: %d bytes is too large", mxc, len(resp.body))
            return None
        body = resp.body
        if encrypted is not None:
            try:
                body = _decrypt(resp.body, encrypted)
            except (EncryptionError, KeyError, TypeError, ValueError) as exc:
                log.warning("could not decrypt the attachment %s: %s", mxc, exc)
                return None
        fallback = "attachment" + _suffix(mimetype or resp.content_type)
        file = self.directory / self._name_for(mxc, _safe_name(name or resp.filename, fallback), encrypted is not None)
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = file.with_name(file.name + ".part")
            tmp.write_bytes(body)
            tmp.replace(file)
        except OSError as exc:
            log.warning("could not save %s: %s", mxc, exc)
            return None
        log.info("downloaded %s to %s", mxc, file)
        return file


def _decrypt(body: bytes, file_info: dict) -> bytes:
    """The plaintext of an AES-CTR encrypted attachment (``content.file`` of a Matrix message)."""
    key = file_info.get("key")
    if isinstance(key, dict):  # a JWK object
        key = key.get("k")
    iv = file_info.get("iv")
    hashes = file_info.get("hashes") if isinstance(file_info.get("hashes"), dict) else {}
    digest = hashes.get("sha256")
    if not (isinstance(key, str) and isinstance(iv, str) and isinstance(digest, str)):
        raise ValueError("incomplete encryption info")
    return decrypt_attachment(body, key, digest, iv)


def _suffix(content_type: str | None) -> str:
    known = {
        "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp",
        "image/svg+xml": ".svg", "application/pdf": ".pdf", "text/plain": ".txt",
        "video/mp4": ".mp4", "audio/ogg": ".ogg", "audio/mpeg": ".mp3",
    }
    return known.get((content_type or "").split(";")[0].strip().lower(), "")

