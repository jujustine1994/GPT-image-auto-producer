"""把 ChatGPT 回傳的圖片位元組存成 PNG。"""
import io
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from fsutil import atomic_write_bytes

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def save_png(data: bytes, dest: Path) -> None:
    """PNG 原樣寫入；其他格式（webp/jpg）先轉 PNG，確保副檔名與內容一致。"""
    if not data.startswith(PNG_MAGIC):
        try:
            img = Image.open(io.BytesIO(data))
            img.load()
        except (UnidentifiedImageError, OSError) as exc:
            raise ValueError("not an image") from exc
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
        buf = io.BytesIO()
        img.save(buf, "PNG")
        data = buf.getvalue()
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(Path(dest), data)
