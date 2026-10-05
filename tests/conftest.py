"""pytest 全局夹具: 把主流程心跳写到临时区, 防止测试跑起来踩真实 runtime/heartbeat.json。"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _redirect_heartbeat(tmp_path_factory):
    from src import scheduler

    tmp = Path(tempfile.mkdtemp(prefix="hb-")) / "heartbeat.json"
    old = scheduler._HEARTBEAT_FILE
    scheduler._HEARTBEAT_FILE = tmp
    yield
    scheduler._HEARTBEAT_FILE = old
