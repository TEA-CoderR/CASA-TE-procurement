"""
所有测试共用（pytest 自动读）：测试绝不能碰这台电脑真实的设置和密码。

2026-11-29：test_width_memory 关「替换记录」窗口时 save_settings({"show_images": False, ...})，
把程序文件夹里真实的 settings.json 整个盖掉了 → 用户每次重启程序，填的邮箱地址、文件夹等全没了。
这里给每个测试一个临时的 settings.json 和临时的密码保管处。
"""
import pytest

import settings as _S


@pytest.fixture(autouse=True)
def _isolate_user_files(tmp_path_factory, monkeypatch):
    d = tmp_path_factory.mktemp("userfiles")
    monkeypatch.setattr(_S, "SETTINGS_PATH", str(d / "settings.json"))
    monkeypatch.setenv("CASATE_CRED_DIR", str(d / "cred"))
    yield
