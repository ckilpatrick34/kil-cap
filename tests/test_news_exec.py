import pytest

from kil_capital.sports import news as N
from kil_capital.sports.espn import odds_entry
from kil_capital.sports.execution import exec_info
from kil_capital.sports.kalshi_games import _quote


def test_sharp_spread_move_holds_the_game():
    f = N.flags("nba", {"spread_open": -3.0, "spread_home": -6.5, "total_open": 220, "total": 221}, {})
    assert f["spread_move"] == -3.5 and f["hold"].startswith("verify news: spread moved -3.5")


def test_game_hold_text_names_the_side_held():
    f = N.flags("nba", {"spread_open": -3.0, "spread_home": -6.5}, {})   # moved toward home
    assert f["hold"].endswith("(away spread picks held)")


# ---- against-only holds (pick_hold) ----
TOWARD_AWAY = {"spread_move": 3.5}    # home -6.5 -> -3.0: home less favoured = AGAINST home
TOWARD_HOME = {"spread_move": -3.5}   # home -3.0 -> -6.5: WITH home, AGAINST away


def test_spread_move_against_home_holds_home_not_away():
    assert N.pick_hold("nba", TOWARD_AWAY, "spread", "home", "yes")       # YES home cover
    assert N.pick_hold("nba", TOWARD_AWAY, "spread", "away", "no")        # NO on away cover = backs home
    assert N.pick_hold("nba", TOWARD_AWAY, "spread", "away", "yes") is None
    assert N.pick_hold("nba", TOWARD_AWAY, "winner", "home", "no") is None


def test_spread_move_with_home_holds_away_not_home():
    assert N.pick_hold("nba", TOWARD_HOME, "spread", "home", "yes") is None
    assert N.pick_hold("nba", TOWARD_HOME, "winner", "home", "yes") is None
    assert "against away" in N.pick_hold("nba", TOWARD_HOME, "spread", "away", "yes")
    assert N.pick_hold("nba", TOWARD_HOME, "spread", "home", "no")


def test_total_move_up_holds_under_not_over_and_vice_versa():
    up, down = {"total_move": 4.5}, {"total_move": -4.5}
    assert "against the under" in N.pick_hold("nba", up, "total", None, "no")
    assert N.pick_hold("nba", up, "total", None, "yes") is None
    assert "against the over" in N.pick_hold("nba", down, "total", None, "yes")
    assert N.pick_hold("nba", down, "total", None, "no") is None
    assert N.pick_hold("nba", up, "team_total", "home", "no") and N.pick_hold("nba", up, "team_total", "home", "yes") is None


def test_ml_prob_move_holds_the_side_it_moved_against():
    f = N.flags("nhl", {"ml_home_open": 110, "ml_away_open": -130, "ml_home": -160, "ml_away": 135}, {})
    assert f["prob_move"] > 0.06                                            # home win chance rose
    assert "against away" in N.pick_hold("nhl", f, "winner", "away", "yes")
    assert N.pick_hold("nhl", f, "winner", "home", "no")                    # NO home = backs away
    assert N.pick_hold("nhl", f, "winner", "home", "yes") is None
    assert N.pick_hold("nhl", {"prob_move": -0.08}, "winner", "home", "yes")
    assert N.pick_hold("nhl", {"prob_move": -0.08}, "winner", "away", "yes") is None


def test_spread_move_does_not_hold_totals_and_small_moves_hold_nothing():
    assert N.pick_hold("nba", TOWARD_AWAY, "total", None, "no") is None
    assert N.pick_hold("nba", {"spread_move": 1.5, "total_move": 2.0}, "spread", "home", "yes") is None
    assert N.pick_hold("cfb", {"spread_move": 2.5}, "spread", "home", "yes") is None   # CFB needs 3
    assert N.pick_hold("cbb", None, "spread", "home", "yes") is None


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
