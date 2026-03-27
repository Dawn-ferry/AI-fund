from __future__ import annotations

from datetime import date

import baostock as bs
import pandas as pd

from data.stock_data_manager import StockDataManager


class RealtimeAnalyzer:
    @staticmethod
    def fetch_today_snapshot(codes: list[str] | None = None, trade_date: str | None = None) -> pd.DataFrame:
        ref_date = trade_date or date.today().strftime("%Y-%m-%d")
        StockDataManager.login()
        try:
            if not codes:
                codes = StockDataManager._all_a_share_codes(ref_date)
            rows = []
            fields = "date,code,open,high,low,close,volume,amount,turn,pctChg"
            for code in codes:
                rs = bs.query_history_k_data_plus(
                    code,
                    fields,
                    start_date=ref_date,
                    end_date=ref_date,
                    frequency="d",
                    adjustflag="3",
                )
                one = []
                while rs.error_code == "0" and rs.next():
                    one.append(rs.get_row_data())
                if one:
                    rows.append(one[-1])
            if not rows:
                return pd.DataFrame(columns=fields.split(","))
            df = pd.DataFrame(rows, columns=fields.split(","))
            for col in ["open", "high", "low", "close", "volume", "amount", "turn", "pctChg"]:
                df[col] = pd.to_numeric(df[col], errors="coerce")
            return df
        finally:
            StockDataManager.logout()

    @staticmethod
    def rankings(df: pd.DataFrame, top_n: int = 20) -> dict[str, pd.DataFrame]:
        if df.empty:
            return {
                "rise_top": df,
                "fall_top": df,
                "volume_top": df,
                "turn_top": df,
            }
        return {
            "rise_top": df.sort_values("pctChg", ascending=False).head(top_n),
            "fall_top": df.sort_values("pctChg", ascending=True).head(top_n),
            "volume_top": df.sort_values("volume", ascending=False).head(top_n),
            "turn_top": df.sort_values("turn", ascending=False).head(top_n),
        }
