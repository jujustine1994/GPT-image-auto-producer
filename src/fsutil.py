"""檔案寫入共用工具：暫存檔 + 替換，Windows 檔案被鎖時重試。"""
import os
import time
from pathlib import Path


def atomic_write_bytes(dest: Path, data: bytes, retries: int = 5, delay: float = 0.2) -> None:
    """寫到同資料夾暫存檔再 os.replace，避免寫一半當機壞檔。

    防毒軟體、雲端同步或編輯器短暫鎖住檔案時 os.replace 會丟 PermissionError，
    所以重試幾次（間隔倍增）；全部失敗才往外丟。
    """
    dest = Path(dest)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_bytes(data)
    wait = delay
    for attempt in range(retries):
        try:
            os.replace(tmp, dest)
            return
        except PermissionError:
            if attempt == retries - 1:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            time.sleep(wait)
            wait *= 2
