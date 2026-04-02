from __future__ import annotations

import pandas as pd

from db import Database


class DCABacktester:
    """基金定投回测器。"""

    def __init__(self, db: Database):
        """注入数据库访问对象。"""
        self.db = db

    def backtest_fund(
        self,
        fund_code: str,
        start_date: str,
        end_date: str,
        amount_per_period: float,
        frequency: str = "M",
    ) -> pd.DataFrame:
        """读取基金净值并执行定投回测。"""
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
        """通用定投计算内核。"""
        if df.empty:
            return pd.DataFrame()

        out = df.copy()
        out[date_col] = pd.to_datetime(out[date_col])
        out = out.set_index(date_col)

        period_prices = out[price_col].resample(frequency).last().dropna()
        if period_prices.empty:
            return pd.DataFrame()

        # 以重采样后的期末价格作为每期定投成交价。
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
        """多标的回测结果汇总，按收益率降序排序。"""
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
