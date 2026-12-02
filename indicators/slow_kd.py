"""KD（非快速 KD）。確認數值前不要改這份公式。

RSV：回看 n 日（含當日）最高價 HH、最低價 LL。
RSV = (收盤 - LL) / (HH - LL) * 100。
HH == LL 時沿用前一日 RSV；還沒有前值則用 seed（50）。

第一筆有效 RSV 之前，K = D = seed，這兩個種子不輸出。
K = (rsv_weight * 前一日 K + RSV) / (rsv_weight + 1)
D = (k_weight * 前一日 D + 當日 K) / (k_weight + 1)
預設 rsv_weight = 2、k_weight = 2，即 K = 2/3*前K + 1/3*RSV。
遞迴使用未四捨五入的值，輸出才四捨五入到小數兩位。
"""

from __future__ import annotations


def round2(value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value) + 0.0, 2)


def compute_slow_kd(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    days: int = 3,
    rsv_weight: int = 2,
    k_weight: int = 2,
    seed: float = 50.0,
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    n = len(closes)
    rsvs: list[float | None] = [None] * n
    prev_rsv: float | None = None
    for i in range(n):
        if i < days - 1:
            continue
        window_high = max(highs[i - days + 1 : i + 1])
        window_low = min(lows[i - days + 1 : i + 1])
        if window_high == window_low:
            rsv = seed if prev_rsv is None else prev_rsv
        else:
            rsv = (closes[i] - window_low) / (window_high - window_low) * 100.0
        prev_rsv = rsv
        rsvs[i] = rsv

    k = seed
    d = seed
    ks: list[float | None] = [None] * n
    ds: list[float | None] = [None] * n
    for i, rsv in enumerate(rsvs):
        if rsv is None:
            continue
        k = (rsv_weight * k + rsv) / (rsv_weight + 1)
        d = (k_weight * d + k) / (k_weight + 1)
        ks[i] = k
        ds[i] = d

    return (
        [round2(v) for v in ks],
        [round2(v) for v in ds],
        [round2(v) for v in rsvs],
    )
