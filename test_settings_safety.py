"""settings.json 不会被测试 / 残缺的设置盖掉（2026-11-29：重启后邮箱地址没了）"""
import json
import os

import settings as S


def test_tests_never_touch_real_settings():
    assert os.path.abspath(S.SETTINGS_PATH) != os.path.abspath(S._REAL_PATH)


def test_refuses_real_path_under_pytest(monkeypatch):
    monkeypatch.setattr(S, "SETTINGS_PATH", S._REAL_PATH)
    before = open(S._REAL_PATH, "rb").read() if os.path.exists(S._REAL_PATH) else None
    assert S.save_settings({"show_images": False}) is False
    after = open(S._REAL_PATH, "rb").read() if os.path.exists(S._REAL_PATH) else None
    assert before == after


def test_save_roundtrip_keeps_mail():
    data = S.load_settings()
    data["mail"] = {"accounts": [{"address": "a@b.it", "host": "imap.x", "port": 993}]}
    assert S.save_settings(data)
    assert S.load_settings()["mail"]["accounts"][0]["address"] == "a@b.it"
    assert not os.path.exists(S.SETTINGS_PATH + ".tmp")


def test_backup_when_overwritten_with_partial_settings():
    full = S.load_settings()
    full["mail"] = {"accounts": [{"address": "a@b.it"}]}
    S.save_settings(full)
    S.save_settings({"show_images": False})          # 残缺的设置
    bak = os.path.join(os.path.dirname(S.SETTINGS_PATH), S.BACKUP_NAME)
    assert json.load(open(bak, encoding="utf-8"))["mail"]["accounts"][0]["address"] == "a@b.it"


def test_no_backup_for_normal_save():
    full = S.load_settings()
    S.save_settings(full)
    full["theme"] = "dark"
    S.save_settings(full)
    assert not os.path.exists(os.path.join(os.path.dirname(S.SETTINGS_PATH), S.BACKUP_NAME))
