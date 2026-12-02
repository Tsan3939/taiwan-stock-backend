"""%B。中軌為 N 日收盤均線，標準差為母體標準差（除以 N）。"""

from __future__ import annotations

import math

from indicators.slow_kd import round2


def compute_percent_b(
    closes: list[float],
    period: int = 3,
    upper_mult: float = 2.0,
    lower_mult: float = 2.0,
    ma_period: int = 3,
) -> tuple[list[float | None], list[float | None]]:
    n = len(closes)
    percent_b: list[float | None] = [None] * n
    for i in range(period - 1, n):
        window = closes[i - period + 1 : i + 1]
        mid = sum(window) / period
        var = sum((value - mid) ** 2 for value in window) / period
        std = math.sqrt(var)
        upper = mid + upper_mult * std
        lower = mid - lower_mult * std
        width = upper - lower
        if width == 0:
            percent_b[i] = None
        else:
            percent_b[i] = (closes[i] - lower) / width

    ma: list[float | None] = [None] * n
    for i in range(ma_period - 1, n):
        window = percent_b[i - ma_period + 1 : i + 1]
        if any(value is None for value in window):
            continue
        ma[i] = sum(value for value in window if value is not None) / ma_period

    return [round2(v) for v in percent_b], [round2(v) for v in ma]
