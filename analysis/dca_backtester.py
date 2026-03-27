from __future__ import annotations

import pandas as pd

from db import Database


class DCABacktester:
    def __init__(self, db: Database):
        self.db = db

    def backtest_stock(
        self,
        stock_code: str,
        start_date: str,
        end_date: str,
        amount_per_period: float,
        frequency: str = "M",
    ) -> pd.DataFrame:
        sql = """
        SELECT trade_date, close
        FROM stock_daily
        WHERE stock_code=:code AND trade_date BETWEEN :start_date AND :end_date
        ORDER BY trade_date
        """
        df = self.db.query_df(sql, {"code": stock_code, "start_date": start_date, "end_date": end_date})
        return self._run_dca(df, "trade_date", "close", amount_per_period, frequency, stock_code)

    def backtest_fund(
        self,
        fund_code: str,
        start_date: str,
        end_date: str,
        amount_per_period: float,
        frequency: str = "M",
    ) -> pd.DataFrame:
        sql = """
        SELECT nav_date, unit_nav
        FROM fund_nav
        WHERE fund_code=:code AND nav_date BETWEEN :start_date AND :end_date
        ORDER BY nav_date
        """
        df = self.db.query_df(sql, {"code": fund_code, "start_date": start_date, "end_date": end_date})
        return self._run_dca(df, "nav_date", "unit_nav", amount_per_period, frequency, fund_code)

    @staticmethod
    def _run_dca(
        df: pd.DataFrame,
        date_col: str,
        price_col: str,
        amount_per_period: float,
        frequency: str,
        symbol: str,
    ) -> pd.DataFrame:
        if df.empty:
            return pd.DataFrame()

        out = df.copy()
        out[date_col] = pd.to_datetime(out[date_col])
        out = out.set_index(date_col)

        period_prices = out[price_col].resample(frequency).last().dropna()
        if period_prices.empty:
            return pd.DataFrame()

        units = amount_per_period / period_prices
        cum_units = units.cumsum()
        invested = pd.Series(amount_per_period, index=period_prices.index).cumsum()
        asset_value = cum_units * period_prices
        profit = asset_value - invested
        ret = profit / invested

        result = pd.DataFrame(
            {
                "symbol": symbol,
                "date": period_prices.index,
                "price": period_prices.values,
                "invested": invested.values,
                "units": cum_units.values,
                "asset_value": asset_value.values,
                "profit": profit.values,
                "return_pct": ret.values * 100,
            }
        )
        return result

    @staticmethod
    def compare_best(results: list[pd.DataFrame]) -> pd.DataFrame:
        valid = [r for r in results if not r.empty]
        if not valid:
            return pd.DataFrame()
        summary = []
        for r in valid:
            last = r.iloc[-1]
            summary.append(
                {
                    "symbol": last["symbol"],
                    "invested": float(last["invested"]),
                    "asset_value": float(last["asset_value"]),
                    "profit": float(last["profit"]),
                    "return_pct": float(last["return_pct"]),
                }
            )
        df = pd.DataFrame(summary).sort_values("return_pct", ascending=False)
        return df
