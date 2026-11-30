import math

import numpy as np
import pandas as pd
import pytest

from fund.engine import _stats


def series(n=1260, seed=1):
    idx = pd.bdate_range("2020-01-01", periods=n)
    rng = np.random.default_rng(seed)
    r = pd.Series(rng.normal(0.0006, 0.01, n), index=idx)
    r.iloc[0] = 0.0
    return idx, (1 + r).cumprod()


def test_sharpe_uses_excess_return_volatility_and_series_frequency():
    idx, eq = series()
    rf = pd.Series(0.0002, index=idx)
    st = _stats(eq, rf, eq)
    r = eq.pct_change().dropna()
    ex = r - 0.0002
    yrs = (idx[-1] - idx[0]).days / 365.25
    ppy = len(r) / yrs
    assert 255 < ppy < 263                                    # business days per calendar year
    assert st["sharpe"] == pytest.approx(ex.mean() / ex.std() * math.sqrt(ppy), abs=1e-4)
    assert st["periods_per_year"] == pytest.approx(ppy, abs=0.1)


def test_cagr_uses_calendar_time_and_start_value():
    idx = pd.date_range("2020-01-01", "2024-01-01", freq="D")       # a 7-day series (crypto-style calendar)
    eq = pd.Series(np.linspace(2.0, 4.0, len(idx)), index=idx)      # doubles in ~4 years, starts at 2
    st = _stats(eq, pd.Series(0.0, index=idx), eq)
    yrs = (idx[-1] - idx[0]).days / 365.25
    assert st["cagr"] == pytest.approx(2 ** (1 / yrs) - 1, abs=1e-4)
    assert st["periods_per_year"] == pytest.approx(365.25, abs=0.5)
    assert st["growth_of_10k"] == 20000


def test_flat_excess_return_has_no_sharpe():
    idx = pd.bdate_range("2021-01-01", periods=300)
    eq = pd.Series((1.0001) ** np.arange(300), index=idx)
    st = _stats(eq, eq.pct_change().fillna(0.0), eq)               # fund return == T-bill return every day
    assert st["sharpe"] is None
