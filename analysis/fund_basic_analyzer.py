from __future__ import annotations

import pandas as pd

from db import Database


class FundBasicAnalyzer:
    def __init__(self, db: Database):
        self.db = db

    def nav_trend(self, fund_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        sql = """
        SELECT fn.fund_code, fi.fund_name, fn.nav_date, fn.unit_nav, fn.accum_nav, fn.daily_return
        FROM fund_nav fn
        LEFT JOIN fund_info fi ON fn.fund_code = fi.fund_code
        WHERE fn.fund_code=:fund_code
          AND fn.nav_date BETWEEN :start_date AND :end_date
        ORDER BY fn.nav_date
        """
        return self.db.query_df(sql, {"fund_code": fund_code, "start_date": start_date, "end_date": end_date})

    @staticmethod
    def calc_volatility_and_drawdown(nav_df: pd.DataFrame) -> pd.DataFrame:
        if nav_df.empty:
            return pd.DataFrame()
        out = nav_df.copy()
        out["nav_date"] = pd.to_datetime(out["nav_date"])
        out["ret"] = out["unit_nav"].pct_change().fillna(0)
        volatility = out["ret"].std() * (252 ** 0.5)
        out["cum_max"] = out["unit_nav"].cummax()
        out["drawdown"] = out["unit_nav"] / out["cum_max"] - 1
        max_drawdown = out["drawdown"].min()
        summary = pd.DataFrame(
            [{"volatility_annual": volatility, "max_drawdown": max_drawdown}]
        )
        return summary
