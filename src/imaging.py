"""把 ChatGPT 回傳的圖片位元組存成 PNG。"""
import io
import os
import tempfile
from pathlib import Path

from PIL import Image, UnidentifiedImageError

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def save_png(data: bytes, dest: Path) -> Path:
    """存成 PNG 並回傳實際路徑；同名改加 _02、_03，不覆蓋既有檔案。"""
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
    dest = Path(dest)
    # 每次用獨立暫存檔，寫完才發布；多個分頁同時存圖也不能互相覆蓋。
    with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".gip-", suffix=".tmp", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
        except OSError:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        candidate = dest
        number = 2
        while True:
            try:
                if os.name == "nt":
                    os.rename(tmp, candidate)  # Windows rename 遇同名會失敗，不會覆蓋
                else:
                    os.link(tmp, candidate)  # 其他平台也維持不覆蓋的原子操作
                return candidate
            except FileExistsError:
                candidate = dest.with_name(f"{dest.stem}_{number:02d}{dest.suffix}")
                number += 1
    finally:
        tmp.unlink(missing_ok=True)
