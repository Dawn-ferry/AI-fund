from __future__ import annotations

import pandas as pd

from db import Database


class StockCustomAnalyzer:
    def __init__(self, db: Database):
        self.db = db

    def screen(
        self,
        start_date: str,
        end_date: str,
        min_pct_chg: float | None = None,
        max_pct_chg: float | None = None,
        min_volume: float | None = None,
        max_volume: float | None = None,
        min_turn: float | None = None,
        max_turn: float | None = None,
        min_price: float | None = None,
        max_price: float | None = None,
    ) -> pd.DataFrame:
        sql = """
        SELECT stock_code, stock_name, trade_date, open, high, low, close, volume, amount, turn, pct_chg
        FROM stock_daily
        WHERE trade_date BETWEEN :start_date AND :end_date
        """
        params = {"start_date": start_date, "end_date": end_date}

        if min_pct_chg is not None:
            sql += " AND pct_chg >= :min_pct_chg"
            params["min_pct_chg"] = min_pct_chg
        if max_pct_chg is not None:
            sql += " AND pct_chg <= :max_pct_chg"
            params["max_pct_chg"] = max_pct_chg
        if min_volume is not None:
            sql += " AND volume >= :min_volume"
            params["min_volume"] = min_volume
        if max_volume is not None:
            sql += " AND volume <= :max_volume"
            params["max_volume"] = max_volume
        if min_turn is not None:
            sql += " AND turn >= :min_turn"
            params["min_turn"] = min_turn
        if max_turn is not None:
            sql += " AND turn <= :max_turn"
            params["max_turn"] = max_turn
        if min_price is not None:
            sql += " AND close >= :min_price"
            params["min_price"] = min_price
        if max_price is not None:
            sql += " AND close <= :max_price"
            params["max_price"] = max_price

        sql += " ORDER BY trade_date DESC, pct_chg DESC"
        return self.db.query_df(sql, params)
