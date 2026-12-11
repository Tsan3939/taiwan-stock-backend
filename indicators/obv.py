"""OBV。第一根為 0；收盤上漲加當日成交量，下跌則減，持平不變。"""

from __future__ import annotations


def compute_obv(closes: list[float], volumes: list[float]) -> list[float]:
    if not closes:
        return []
    obv = 0.0
    result = [0.0]
    for index in range(1, len(closes)):
        close = closes[index]
        previous = closes[index - 1]
        volume = volumes[index] if index < len(volumes) else 0.0
        if close > previous:
            obv += volume
        elif close < previous:
            obv -= volume
        result.append(obv)
    return result
