"""Wilder RSI。與圖上既有的 SMA RSI(6/12) 分開，不取代它。"""

from __future__ import annotations

from indicators.slow_kd import round2


def compute_wilder_rsi(closes: list[float], period: int) -> list[float | None]:
    n = len(closes)
    result: list[float | None] = [None] * n
    if period <= 0 or n <= period:
        return result

    gain_sum = 0.0
    loss_sum = 0.0
    for i in range(1, period + 1):
        delta = closes[i] - closes[i - 1]
        if delta >= 0:
            gain_sum += delta
        else:
            loss_sum -= delta

    avg_gain = gain_sum / period
    avg_loss = loss_sum / period
    result[period] = _rsi(avg_gain, avg_loss)

    for i in range(period + 1, n):
        delta = closes[i] - closes[i - 1]
        gain = delta if delta > 0 else 0.0
        loss = -delta if delta < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        result[i] = _rsi(avg_gain, avg_loss)

    return [round2(v) for v in result]


def _rsi(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0 and avg_gain == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))
