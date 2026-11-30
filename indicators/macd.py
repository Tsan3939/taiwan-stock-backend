"""MACD 指標：DIF(6,9) / MACD(3) / OSC，與凱基證券參數一致。"""

from __future__ import annotations

import logging

import pandas as pd
import pandas_ta as ta

logger = logging.getLogger(__name__)

MACD_FAST = 6
MACD_SLOW = 9
MACD_SIGNAL = 3


def _macd_dataframe(close_s: pd.Series) -> pd.DataFrame:
    """pandas_ta.macd(fast=6, slow=9, signal=3)。NaN 由呼叫端略過。"""
    frame = ta.macd(
        close_s,
        fast=MACD_FAST,
        slow=MACD_SLOW,
        signal=MACD_SIGNAL,
    )
    columns = ["dif", "macd", "osc"]
    if frame is None or getattr(frame, "empty", True):
        return pd.DataFrame(columns=columns)

    dif_col = f"MACD_{MACD_FAST}_{MACD_SLOW}_{MACD_SIGNAL}"
    sig_col = f"MACDs_{MACD_FAST}_{MACD_SLOW}_{MACD_SIGNAL}"
    osc_col = f"MACDh_{MACD_FAST}_{MACD_SLOW}_{MACD_SIGNAL}"
    missing = [
        name for name in (dif_col, sig_col, osc_col) if name not in frame.columns
    ]
    if missing:
        logger.warning(
            "pandas_ta MACD 缺少欄位 %s，現有 %s", missing, list(frame.columns)
        )
        return pd.DataFrame(columns=columns)

    return pd.DataFrame(
        {
            "dif": frame[dif_col],
            "macd": frame[sig_col],
            "osc": frame[osc_col],
        }
    )


def compute_macd(
    closes: list[float],
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """
    計算 MACD。
    DIF = EMA(6) - EMA(9)
    MACD 信號線 = DIF 的 EMA(3)
    OSC = DIF - MACD 信號線
    """
    n = len(closes)
    if n == 0:
        return [], [], []

    macd_df = _macd_dataframe(pd.Series(closes, dtype="float64"))
    if macd_df.empty:
        return [None] * n, [None] * n, [None] * n

    difs: list[float | None] = []
    macds: list[float | None] = []
    oscs: list[float | None] = []

    for dif_v, sig_v, hist_v in zip(
        macd_df["dif"].tolist(),
        macd_df["macd"].tolist(),
        macd_df["osc"].tolist(),
    ):
        difs.append(round(float(dif_v), 2) if pd.notna(dif_v) else None)
        macds.append(round(float(sig_v), 2) if pd.notna(sig_v) else None)
        oscs.append(round(float(hist_v), 2) if pd.notna(hist_v) else None)

    return difs, macds, oscs
