import json
import struct
from dataclasses import dataclass
from pathlib import Path


# leading bytes of common formats, for checking an unencrypted payload is what its header says it is
MAGIC_BYTES = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),
    "image/heic": (b"\x00\x00\x00",),
    "application/pdf": (b"%PDF",),
    "application/zip": (b"PK\x03\x04",),
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (b"PK\x03\x04",),
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": (b"PK\x03\x04",),
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": (b"PK\x03\x04",),
    "application/msword": (b"\xd0\xcf\x11\xe0",),
    "application/vnd.ms-excel": (b"\xd0\xcf\x11\xe0",),
    "application/vnd.ms-outlook": (b"\xd0\xcf\x11\xe0",),
    "audio/flac": (b"fLaC",),
    "audio/mpeg": (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"),
    "audio/wav": (b"RIFF",),
    "video/mp4": (b"\x00\x00\x00",),
}


@dataclass(frozen=True)
class FileHeader:
    """
    Some Auxilium 1 files start with a plaintext header before their content:
        u16 LE  MIME type length
        u16 LE  original filename length
        MIME type (ASCII), then filename (UTF-8)
    """
    mime_type: str | None
    file_name: str | None
    payload: bytes

    @staticmethod
    def parse(raw: bytes) -> "FileHeader | None":
        if len(raw) < 4:
            return None
        mime_length, name_length = struct.unpack_from("<HH", raw, 0)
        end = 4 + mime_length + name_length
        if end > len(raw) or mime_length + name_length == 0:
            return None
        mime_bytes = raw[4:4 + mime_length]
        if mime_length and (b"/" not in mime_bytes or not all(0x21 <= b < 0x7f for b in mime_bytes)):
            return None
        try:
            file_name = raw[4 + mime_length:end].decode("utf-8")
        except UnicodeDecodeError:
            return None
        if any(ord(c) < 0x20 for c in file_name):
            return None
        return FileHeader(
            mime_type=mime_bytes.decode("ascii") or None,
            file_name=file_name.strip() or None,
            payload=raw[end:],
        )

    def payload_looks_like_its_type(self) -> bool | None:
        """
        True/False if the MIME type has a known signature, None if it can't be checked.
        """
        if self.mime_type == "message/rfc822":
            head = self.payload[:2048]
            try:
                text = head.decode("utf-8")
            except UnicodeDecodeError:
                text = head.decode("latin-1")
            return ":" in text.split("\n", 1)[0] and all(c.isprintable() or c in "\r\n\t" for c in text[:200])
        signatures = MAGIC_BYTES.get(self.mime_type or "")
        if signatures is None:
            return None
        return self.payload.startswith(signatures)

    def write_metadata(self, decrypted_path: Path) -> None:
        metadata_path(decrypted_path).write_text(
            json.dumps({"mimeType": self.mime_type, "fileName": self.file_name}, ensure_ascii=False),
            encoding="utf-8",
        )


def metadata_path(decrypted_path: Path) -> Path:
    return decrypted_path.with_name(decrypted_path.name + ".meta.json")


def read_metadata(decrypted_path: Path) -> dict:
    path = metadata_path(decrypted_path)
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))
