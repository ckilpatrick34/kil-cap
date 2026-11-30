"""NHL: ESPN's +/-1.5 puck line must never be read as the book's expected goal margin."""
import pytest

from kil_capital.sports import model as M
from kil_capital.sports.leagues import LEAGUES

NHL, NBA = LEAGUES["nhl"], LEAGUES["nba"]


def test_pickem_with_puck_line_is_not_a_1_5_goal_margin():
    # Home is the puck-line dog (+1.5) but the moneyline is a pick'em: expected margin ~0, not -1.5.
    v = M.book_view(NHL, {"ml_home": -105, "ml_away": -105, "spread_home": 1.5, "total": 6.0})
    assert abs(v["p_home"] - 0.5) < 1e-9
    assert abs(v["margin"]) < 1e-9
    assert v["margin"] != -1.5


def test_nhl_margin_is_inverse_of_win_probability():
    odds = {"ml_home": -200, "ml_away": 170, "spread_home": -1.5}
    v = M.book_view(NHL, odds)
    assert 0 < v["margin"] < 1.5                                   # a -200 fav is not a 1.5-goal fav
    assert M.p_home_win(NHL, v["margin"]) == pytest.approx(v["p_home"], abs=1e-6)
    # the puck line sign does not move the margin at all
    flipped = M.book_view(NHL, {**odds, "spread_home": 1.5})
    assert flipped["margin"] == pytest.approx(v["margin"])


def test_nhl_without_moneyline_has_no_margin():
    assert M.book_margin(NHL, {"spread_home": -1.5}) is None
    assert "margin" not in M.book_view(NHL, {"spread_home": -1.5, "total": 6.5})


def test_other_leagues_still_use_the_spread():
    v = M.book_view(NBA, {"ml_home": -300, "ml_away": 240, "spread_home": -7.5, "total": 228.5})
    assert v["margin"] == 7.5 and v["total"] == 228.5


def test_learn_rows_use_book_margin():
    import inspect
    from kil_capital.sports import learn
    assert "book_margin(lg" in inspect.getsource(learn)
