"""测试隔离约定：各测试模块用独立临时库，避免共享 CORKFLOAT_DB 互相污染。

模块在 import 期设置的 CORKFLOAT_DB 会被后收集的模块覆盖，因此真正的
环境钉住由 autouse 的 _pin_module_db 在每个模块运行前完成：按模块对象上的
DB_PATH 重设环境变量并重置 app 连接单例。
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest


def isolated_db_path(name: str) -> Path:
    fd, path = tempfile.mkstemp(prefix=f"corkfloat_{name}_", suffix=".db")
    Path(path).unlink(missing_ok=True)
    return Path(path)


@pytest.fixture(autouse=True)
def _pin_module_db(request):
    db_path = getattr(request.module, "DB_PATH", None)
    if db_path is not None:
        import os

        os.environ["CORKFLOAT_DB"] = str(db_path)
        try:
            import app as appmod

            appmod.reset_conn()
        except Exception:
            pass
    yield
