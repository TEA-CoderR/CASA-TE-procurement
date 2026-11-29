import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import griglia_timeline as TL

A, B, C, N1, N2 = "8000000000011", "8000000000028", "8000000000035", "7000000000001", "7000000000002"


def _seen():
    # 10-28 开始记；B 11-09 最后一次在报价里；N1 10-28 就有（原有的）；N2 11-15 才第一次出现
    return {"MELONI": {"since": "2026-10-28", "eans": {A: ["2026-10-28", "2026-11-20"], B: ["2026-10-28", "2026-11-09"],
                                                       N1: ["2026-10-28", "2026-11-20"], N2: ["2026-11-15", "2026-11-20"]}},
            "PETRILLO": {"since": "2026-11-07", "eans": {A: ["2026-11-07", "2026-11-15"]}}}


def test_first_run_guesses_from_seen():
    tl, res = TL.update({}, "2026-11-20", ["MELONI", "PETRILLO"], {A, N1, N2},
                        {B: {"name": "B", "supplier": "MELONI"}, C: {"name": "C"}}, {N1: ["MELONI"], N2: ["MELONI"]}, _seen())
    it = tl["items"]
    assert it[B]["ev"] == [["2026-11-15", "gone", "est"]]        # 最后一次见到（11-09）之后的下一次读报价
    assert it[C]["ev"] == [["2026-10-28", "gone", "before"]]     # 一次都没见过：记录开始以前
    assert it[N1]["ev"] == [["2026-10-28", "new", "before"]]
    assert it[N2]["ev"] == [["2026-11-15", "new", "est"]]
    assert res["gone"] == [] and res["back"] == []                # 第一次只是补记，不算这次新停售
    assert tl["since"] == "2026-10-28" and tl["labels"] == ["MELONI", "PETRILLO"]


def test_gone_then_back():
    tl, _ = TL.update({}, "2026-11-20", ["M"], {A}, {}, {})
    tl, res = TL.update(tl, "2026-11-27", ["M"], set(), {A: {"name": "A"}}, {})
    assert res["gone"] == [A]
    assert TL.state(tl["items"][A]) == "gone"
    tl, res = TL.update(tl, "2026-11-27", ["M"], set(), {A: {"name": "A"}}, {})     # 同一天再刷新：不重复记
    assert res["gone"] == [] and len(tl["items"][A]["ev"]) == 1
    tl, res = TL.update(tl, "2026-12-04", ["M"], {A}, {}, {})
    assert res["back"] == [A]
    assert TL.recent_back(tl, "2026-12-10") == {A: "2026-12-04"}
    assert TL.recent_back(tl, "2027-01-30") == {}
    ev = TL.events(tl)
    assert [r["kind"] for r in ev] == ["back", "gone"]
    assert ev[0]["gone_since"] == ("2026-11-27", "")
    tl, res = TL.update(tl, "2026-12-11", ["M"], set(), {A: {}}, {})                 # 又停售一次
    assert res["gone"] == [A] and TL.state(tl["items"][A]) == "gone"


def test_missing_wholesaler_does_not_mark_gone():
    tl, _ = TL.update({}, "2026-11-20", ["M", "P"], {A, B}, {}, {})
    tl, res = TL.update(tl, "2026-11-27", ["M"], {A}, {B: {"name": "B"}}, {})
    assert res["skipped"] == ["P"] and res["gone"] == [] and B not in tl["items"]
    tl, res = TL.update(tl, "2026-12-04", ["M"], {A}, {B: {"name": "B"}}, {})        # 下次照常记
    assert res["gone"] == [B]


def test_new_first_seen_kept():
    tl, _ = TL.update({}, "2026-11-20", ["M"], {N1}, {}, {N1: ["M"]})
    tl, _ = TL.update(tl, "2026-11-27", ["M", "Q"], {N1, N2, C}, {}, {N1: ["M"], N2: ["M", "Q"], C: ["Q"]})
    assert TL.first_of(tl["items"][N1], "new")[0] == "2026-11-20"
    assert tl["items"][N2]["ev"] == [["2026-11-27", "new", ""]]
    assert tl["items"][C]["ev"] == [["2026-11-27", "new", "before"]]     # 只有新加的批发商 Q 有：不算这天才出现
    assert [r["ean"] for r in TL.events(tl) if r["kind"] == "new" and r["flag"] != "before"] == [N2]


def test_merge_and_shared_files():
    a, _ = TL.update({}, "2026-11-20", ["M"], set(), {A: {"name": "A"}}, {})
    b, _ = TL.update({}, "2026-11-20", ["M"], {A}, {}, {})
    b, _ = TL.update(b, "2026-11-22", ["M"], set(), {A: {"name": "A"}}, {})
    m = TL.merge(a, b)
    assert m["items"][A]["ev"][0][0] == "2026-11-20" and len(m["items"][A]["ev"]) == 1   # 两台电脑都记停售：留早的
    with tempfile.TemporaryDirectory() as d:
        sh = os.path.join(d, "shared")
        TL.save_all(os.path.join(d, "local.json"), a, sh, pc="PC1")
        TL.save_all(os.path.join(d, "local2.json"), b, sh, pc="PC2")
        assert len(TL.shared_files(sh)) == 2
        got = TL.load_all(os.path.join(d, "nothing.json"), sh)
        assert TL.state(got["items"][A]) == "gone" and got["last"] == "2026-11-22"


def test_groups_by_date():
    evs = [["2026-11-27", "gone", ""], ["2026-11-27", "gone", "est"], ["2026-11-11", "gone", "est"],
           ["2026-10-28", "gone", "before"], None, ["2026-10-28", "gone", "est"]]
    g = TL.groups(evs)
    assert [(k, f, n) for k, _d, f, n in g] == [("2026-11-27", "", 2), ("2026-11-11", "est", 1), ("2026-10-28", "est", 1),
                                               ("2026-10-28|before", "before", 1), ("", "", 1)]
    assert TL.date_key(["2026-10-28", "new", "before"]) == "2026-10-28|before" and TL.date_key(None) == ""
