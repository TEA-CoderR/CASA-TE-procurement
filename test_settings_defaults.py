import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settings as S


def _load_from(content):
    d = tempfile.mkdtemp()
    p = os.path.join(d, "settings.json")
    if content is not None:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(content, f, ensure_ascii=False)
    old = S.SETTINGS_PATH
    old_cred = os.environ.get("CASATE_CRED_DIR")
    S.SETTINGS_PATH = p
    os.environ["CASATE_CRED_DIR"] = os.path.join(d, "cred")   # 不读这台电脑真的密码保管处（不然会带上本机的数据库密码）
    try:
        return S.load_settings(), p
    finally:
        S.SETTINGS_PATH = old
        if old_cred is None:
            os.environ.pop("CASATE_CRED_DIR", None)
        else:
            os.environ["CASATE_CRED_DIR"] = old_cred


def test_new_install_gets_company_defaults():
    data, p = _load_from(None)
    assert data["algo"]["engine"] == "v2"
    assert [r["keyword"] for r in data["rules"]] == [r["keyword"] for r in S.COMPANY_DEFAULTS["rules"]]
    assert data["company_defaults_ver"] == S.COMPANY_DEFAULTS_VER and os.path.isfile(p)


def test_update_overrides_business_keeps_personal():
    old = {"language": "it", "db": {"host": "x"}, "algo": {"engine": "v1"}, "rules": [{"name": "OLD", "keyword": "old"}],
           "store_orders": {"folder": "D:\\\\CasaTe", "fill": {"borrow_min_days": 7, "max_stock_days": 90}},
           "reorder": {"last_dir": "D:\\\\x", "use_supplier_cycles": True}}
    data, _ = _load_from(old)
    assert data["algo"]["engine"] == "v2" and data["rules"][0]["name"] == "MEGA CASH"
    assert data["store_orders"]["folder"] == "D:\\\\CasaTe" and data["store_orders"]["fill"]["borrow_min_days"] == 30
    assert data["reorder"]["last_dir"] == "D:\\\\x"                      # 个人的保留
    assert data["reorder"]["use_supplier_cycles"] is S.COMPANY_DEFAULTS["reorder"]["use_supplier_cycles"]
    assert data["language"] == "it" and data["db"] == {"host": "x"}


def test_applied_only_once():
    mine = {"company_defaults_ver": S.COMPANY_DEFAULTS_VER, "algo": {"engine": "v1"}, "rules": []}
    data, _ = _load_from(mine)
    assert data["algo"]["engine"] == "v1" and data["rules"] == []         # 套用过以后自己改的保留
