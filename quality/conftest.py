"""测试只在临时目录运行，模型与收费请求由调用方显式注入。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from codepilot.catalog import Catalog
from codepilot.service import ReviewService


@pytest.fixture
def catalog():
    return Catalog.load()


@pytest.fixture
def service(tmp_path: Path):
    instance = ReviewService(tmp_path, database=os.getenv("CP_TEST_DATABASE"))
    try:
        yield instance
    finally:
        assert instance.manager.active_count == 0
        instance.close()
