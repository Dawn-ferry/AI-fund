from __future__ import annotations

import pandas as pd


STOCK_NUMERIC_COLS = [
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "turn",
    "pctChg",
]


def clean_stock_daily_df(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df

    out = df.copy()
    out = out[out["date"].notna()]
    out = out[out["code"].notna()]

    for col in STOCK_NUMERIC_COLS:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")

    out["date"] = pd.to_datetime(out["date"], errors="coerce").dt.date
    out = out.dropna(subset=["date", "code", "close"])

    if "low" in out.columns and "high" in out.columns:
        out = out[out["low"] <= out["high"]]
    if "open" in out.columns and "high" in out.columns:
        out = out[out["open"] <= out["high"]]
    if "open" in out.columns and "low" in out.columns:
        out = out[out["open"] >= out["low"]]

    out = out.drop_duplicates(subset=["code", "date"], keep="last")
    return out
