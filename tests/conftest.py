"""Make src/ importable for tests."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import pytest  # noqa: E402

import logger  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_log(tmp_path, monkeypatch):
    """測試不寫進專案的 logs/app.log。"""
    monkeypatch.setattr(logger, "LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(logger, "LOG_FILE", str(tmp_path / "logs" / "app.log"))
