"""ZIP-Dateien direkt beim Herunterladen erzeugen, ohne Zwischendatei auf der Platte oder im Speicher."""

import zipfile
from collections.abc import Iterator
from pathlib import Path

CHUNK = 1024 * 1024
ALREADY_COMPRESSED = {".3mf", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".zip"}


class _Buffer:
    """Nimmt entgegen, was zipfile schreibt, bis es ausgeliefert ist (nicht zurückspulbar)."""

    def __init__(self):
        self.parts: list[bytes] = []

    def write(self, data) -> int:
        self.parts.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        data = b"".join(self.parts)
        self.parts.clear()
        return data


def stream_zip(files: list[tuple[str, Path]]) -> Iterator[bytes]:
    """files: (Name im ZIP, Pfad). Liefert das ZIP stückweise."""
    buffer = _Buffer()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, path in files:
            info = zipfile.ZipInfo.from_file(path, name, strict_timestamps=False)
            info.compress_type = zipfile.ZIP_DEFLATED
            # Schon komprimierte Formate nur einpacken, das spart dem Server viel Rechenzeit
            # (_compresslevel statt compress_level: gibt es auch vor Python 3.13)
            info._compresslevel = 0 if path.suffix.lower() in ALREADY_COMPRESSED else 6
            with path.open("rb") as src, zf.open(info, "w", force_zip64=info.file_size > 1 << 30) as dst:
                while chunk := src.read(CHUNK):
                    dst.write(chunk)
                    if data := buffer.take():
                        yield data
            if data := buffer.take():
                yield data
    yield buffer.take()
