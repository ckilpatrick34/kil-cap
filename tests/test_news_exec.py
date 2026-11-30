import pytest

from kil_capital.sports import news as N
from kil_capital.sports.espn import odds_entry
from kil_capital.sports.execution import exec_info
from kil_capital.sports.kalshi_games import _quote


def test_sharp_spread_move_holds_the_game():
    f = N.flags("nba", {"spread_open": -3.0, "spread_home": -6.5, "total_open": 220, "total": 221}, {})
    assert f["spread_move"] == -3.5 and f["hold"].startswith("verify news: spread moved -3.5")


def test_small_moves_do_not_hold():
    f = N.flags("nba", {"spread_open": -3.0, "spread_home": -4.0, "total_open": 220, "total": 222}, {})
    assert f["hold"] is None


def test_nhl_ignores_puck_line_but_watches_moneyline():
    f = N.flags("nhl", {"spread_open": 1.5, "spread_home": -1.5, "ml_home_open": 110, "ml_away_open": -130,
                        "ml_home": -160, "ml_away": 135}, {})
    assert f["spread_move"] is None and "moneyline moved" in f["hold"]


def test_no_opening_line_means_no_flag():
    assert N.flags("cbb", {"spread_home": -5.0, "total": 140}, None)["hold"] is None


def test_questionable_players_warn_only():
    summ = {"injuries": [{"team": {"abbreviation": "MIN"}, "injuries": [
        {"status": "Questionable", "athlete": {"displayName": "A. Edwards"}},
        {"status": "Out", "athlete": {"displayName": "B. Player"}}]}]}
    f = N.flags("nba", {}, summ)
    assert f["unsure"] == ["MIN: A. Edwards (questionable)"] and f["hold"] is None


def test_espn_odds_entry_keeps_opening_lines():
    o = {"pointSpread": {"home": {"open": {"line": "-3"}, "close": {"line": "-6.5"}}},
         "total": {"over": {"open": {"line": "o220"}, "close": {"line": "o224.5"}}},
         "moneyline": {"home": {"open": {"odds": "-150"}, "close": {"odds": "-250"}},
                       "away": {"open": {"odds": "+130"}, "close": {"odds": "+205"}}}}
    e = odds_entry(o)
    assert e["spread_home"] == -6.5 and e["spread_open"] == -3.0
    assert e["ml_home_open"] == -150 and e["ml_home"] == -250


def test_exec_info_depth_and_breakeven():
    c = {"yes_bid": 0.40, "yes_ask": 0.43, "yes_bid_size": 120.0, "yes_ask_size": 35.0}
    y = exec_info(c, "yes")
    assert y["price"] == 0.43 and y["depth"] == 35.0
    assert y["breakeven"] == pytest.approx(0.43 + 0.07 * 0.43 * 0.57, abs=1e-4)
    assert y["depth_usd"] == pytest.approx(35 * y["breakeven"], abs=0.01)
    n = exec_info(c, "no")                                   # buying NO hits the YES bid
    assert n["price"] == 0.60 and n["depth"] == 120.0
    assert exec_info({"yes_ask": None}, "yes") is None
    assert exec_info({"yes_ask": 0.5}, "yes")["depth"] is None   # size not reported: say so, don't guess


def test_quote_reads_top_of_book_size():
    q = _quote({"ticker": "T", "yes_bid_dollars": "0.40", "yes_ask_dollars": "0.43",
                "yes_bid_size_fp": "120.00", "yes_ask_size_fp": "35.00"})
    assert q["yes_bid_size"] == 120.0 and q["yes_ask_size"] == 35.0
    assert _quote({"ticker": "T"})["yes_ask_size"] is None
