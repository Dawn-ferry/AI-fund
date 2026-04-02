from __future__ import annotations

from datetime import timedelta
from math import log1p

import pandas as pd

from db import Database


class FundMarketAnalyzer:
    """基金市场面分析器。

    产出三类结果：
    1) 资金方向：真实申赎口径 + 净值估算口径
    2) 市场情绪：上涨占比、均值收益、波动综合打分
    3) 热点：基金类型热度与单基金热度排行
    """

    def __init__(self, db: Database):
        """注入数据库访问对象。"""
        self.db = db

    def _safe_query_df(self, sql: str, params: dict | None = None) -> pd.DataFrame:
        """安全查询：遇到表不存在等异常时返回空表，避免主流程中断。"""
        try:
            return self.db.query_df(sql, params)
        except Exception:
            return pd.DataFrame()

    def _recent_trade_dates(self, days: int, as_of: str | None = None) -> list[pd.Timestamp]:
        """获取最近 N 个净值交易日。"""
        as_of_clause = "AND nav_date <= :as_of" if as_of else ""
        sql = f"""
        SELECT DISTINCT nav_date
        FROM fund_nav
        WHERE 1=1 {as_of_clause}
        ORDER BY nav_date DESC
        LIMIT :days
        """
        params: dict[str, object] = {"days": max(days, 1)}
        if as_of:
            params["as_of"] = as_of
        dates = self._safe_query_df(sql, params)
        if dates.empty:
            return []
        return pd.to_datetime(dates["nav_date"]).sort_values().tolist()

    def _recent_nav_data(self, days: int, as_of: str | None = None) -> pd.DataFrame:
        """读取最近交易日的基金净值收益横截面数据。"""
        dates = self._recent_trade_dates(days, as_of)
        if not dates:
            return pd.DataFrame()
        start_date = (dates[0] - timedelta(days=1)).strftime("%Y-%m-%d")
        end_date = dates[-1].strftime("%Y-%m-%d")
        sql = """
        SELECT
            fn.nav_date,
            fn.fund_code,
            fi.fund_name,
            COALESCE(fi.fund_type, '未知类型') AS fund_type,
            fn.daily_return
        FROM fund_nav fn
        LEFT JOIN fund_info fi ON fi.fund_code = fn.fund_code
        WHERE fn.nav_date BETWEEN :start_date AND :end_date
          AND fn.daily_return IS NOT NULL
        """
        df = self._safe_query_df(sql, {"start_date": start_date, "end_date": end_date})
        if df.empty:
            return df
        df["nav_date"] = pd.to_datetime(df["nav_date"])
        df["daily_return"] = pd.to_numeric(df["daily_return"], errors="coerce")
        df = df.dropna(subset=["daily_return"])
        date_set = set(dates)
        return df[df["nav_date"].isin(date_set)].copy()

    @staticmethod
    def _calc_sentiment_score(avg_return: float, up_ratio: float, std_return: float) -> float:
        """情绪分：收益越高、上涨占比越高、波动越小，得分越高。"""
        score = 50 + avg_return * 10 + (up_ratio - 0.5) * 60 - std_return * 3
        return max(0.0, min(100.0, score))

    @staticmethod
    def _sentiment_label(score: float) -> str:
        """把情绪分映射为标签。"""
        if score >= 65:
            return "乐观"
        if score <= 35:
            return "谨慎"
        return "中性"

    def recent_flow_stats(self, days: int = 20, as_of: str | None = None) -> pd.DataFrame:
        """估算口径资金方向（仅基于日涨跌方向，不是现金申赎真值）。"""
        df = self._recent_nav_data(days, as_of)
        if df.empty:
            return pd.DataFrame()
        df["inflow_proxy"] = df["daily_return"].clip(lower=0)
        df["outflow_proxy"] = -df["daily_return"].clip(upper=0)

        out = (
            df.groupby("nav_date", as_index=False)
            .agg(
                fund_count=("fund_code", "nunique"),
                inflow_strength=("inflow_proxy", "sum"),
                outflow_strength=("outflow_proxy", "sum"),
                avg_return=("daily_return", "mean"),
                up_ratio=("daily_return", lambda x: (x > 0).mean()),
            )
            .sort_values("nav_date")
        )
        out["net_flow_strength"] = out["inflow_strength"] - out["outflow_strength"]
        out["flow_bias"] = out["net_flow_strength"].apply(lambda x: "净流入" if x >= 0 else "净流出")
        out["nav_date"] = out["nav_date"].dt.strftime("%Y-%m-%d")
        return out[
            [
                "nav_date",
                "fund_count",
                "inflow_strength",
                "outflow_strength",
                "net_flow_strength",
                "flow_bias",
                "avg_return",
                "up_ratio",
            ]
        ]

    def true_market_flow_stats(self, periods: int = 8) -> pd.DataFrame:
        """真实口径（市场总量）：来自 fund_scale_market 的期间申购/赎回。"""
        sql = """
        SELECT
            stat_date,
            fund_count,
            period_subscribe,
            period_redeem,
            (COALESCE(period_subscribe, 0) - COALESCE(period_redeem, 0)) AS net_subscribe
        FROM fund_scale_market
        ORDER BY stat_date DESC
        LIMIT :periods
        """
        df = self._safe_query_df(sql, {"periods": max(periods, 1)})
        if df.empty:
            return df
        df = df.sort_values("stat_date")
        df["flow_bias"] = df["net_subscribe"].apply(lambda x: "净申购" if x >= 0 else "净赎回")
        df["stat_date"] = pd.to_datetime(df["stat_date"]).dt.strftime("%Y-%m-%d")
        return df

    def true_snapshot_flow_stats(self, days: int = 20, as_of: str | None = None) -> pd.DataFrame:
        """真实口径（快照差分）：通过份额变化估算净申赎金额。"""
        as_of_clause = "AND stat_date <= :as_of" if as_of else ""
        sql_dates = f"""
        SELECT DISTINCT stat_date
        FROM fund_scale_snapshot
        WHERE 1=1 {as_of_clause}
        ORDER BY stat_date DESC
        LIMIT :days
        """
        params: dict[str, object] = {"days": max(days + 1, 2)}
        if as_of:
            params["as_of"] = as_of
        dates_df = self._safe_query_df(sql_dates, params)
        if dates_df.empty or len(dates_df) < 2:
            return pd.DataFrame()

        dates = pd.to_datetime(dates_df["stat_date"]).sort_values().dt.strftime("%Y-%m-%d").tolist()
        sql = """
        SELECT fund_code, stat_date, unit_nav, latest_total_shares
        FROM fund_scale_snapshot
        WHERE stat_date BETWEEN :start_date AND :end_date
          AND latest_total_shares IS NOT NULL
        """
        snap = self._safe_query_df(sql, {"start_date": dates[0], "end_date": dates[-1]})
        if snap.empty:
            return snap

        snap["stat_date"] = pd.to_datetime(snap["stat_date"])
        snap["latest_total_shares"] = pd.to_numeric(snap["latest_total_shares"], errors="coerce")
        snap["unit_nav"] = pd.to_numeric(snap["unit_nav"], errors="coerce")
        snap = snap.dropna(subset=["latest_total_shares"]).sort_values(["fund_code", "stat_date"])
        snap["prev_shares"] = snap.groupby("fund_code")["latest_total_shares"].shift(1)
        snap["share_change"] = snap["latest_total_shares"] - snap["prev_shares"]
        snap = snap.dropna(subset=["prev_shares", "share_change"])
        if snap.empty:
            return pd.DataFrame()

        # 份额变化 * 单位净值，作为净申赎金额近似值（单位随源数据）。
        snap["flow_amount_est"] = snap["share_change"] * snap["unit_nav"].fillna(0)
        out = (
            snap.groupby("stat_date", as_index=False)
            .agg(
                fund_count=("fund_code", "nunique"),
                net_share_change=("share_change", "sum"),
                flow_amount_est=("flow_amount_est", "sum"),
            )
            .sort_values("stat_date")
        )
        out["flow_bias"] = out["net_share_change"].apply(lambda x: "净申购" if x >= 0 else "净赎回")
        out["stat_date"] = out["stat_date"].dt.strftime("%Y-%m-%d")
        return out

    def recent_sentiment_stats(self, days: int = 20, as_of: str | None = None) -> pd.DataFrame:
        """计算最近交易日的市场情绪指标。"""
        df = self._recent_nav_data(days, as_of)
        if df.empty:
            return pd.DataFrame()

        out = (
            df.groupby("nav_date", as_index=False)
            .agg(
                fund_count=("fund_code", "nunique"),
                avg_return=("daily_return", "mean"),
                median_return=("daily_return", "median"),
                std_return=("daily_return", "std"),
                up_count=("daily_return", lambda x: (x > 0).sum()),
                down_count=("daily_return", lambda x: (x < 0).sum()),
            )
            .sort_values("nav_date")
        )
        out["std_return"] = out["std_return"].fillna(0.0)
        out["up_ratio"] = (out["up_count"] / out["fund_count"]).fillna(0.0)
        out["sentiment_score"] = out.apply(
            lambda r: self._calc_sentiment_score(r["avg_return"], r["up_ratio"], r["std_return"]),
            axis=1,
        )
        out["sentiment"] = out["sentiment_score"].apply(self._sentiment_label)
        out["nav_date"] = out["nav_date"].dt.strftime("%Y-%m-%d")
        return out[
            [
                "nav_date",
                "fund_count",
                "avg_return",
                "median_return",
                "std_return",
                "up_count",
                "down_count",
                "up_ratio",
                "sentiment_score",
                "sentiment",
            ]
        ]

    def recent_hotspot_stats(self, days: int = 20, top: int = 10, as_of: str | None = None) -> dict[str, pd.DataFrame]:
        """输出热点类型榜与热点基金榜。"""
        df = self._recent_nav_data(days, as_of)
        if df.empty:
            return {"fund_type_hotspot": pd.DataFrame(), "fund_hotspot": pd.DataFrame()}

        type_df = (
            df.groupby("fund_type", as_index=False)
            .agg(
                fund_count=("fund_code", "nunique"),
                avg_return=("daily_return", "mean"),
                up_ratio=("daily_return", lambda x: (x > 0).mean()),
                volatility=("daily_return", "std"),
            )
            .fillna({"volatility": 0.0})
        )
        # 类型热度由收益、上涨占比、覆盖基金数和波动综合构成。
        type_df["heat_score"] = (
            type_df["avg_return"] * 8
            + type_df["up_ratio"] * 50
            + type_df["fund_count"].apply(lambda x: log1p(float(x)))
            - type_df["volatility"] * 2
        )
        type_df = type_df.sort_values("heat_score", ascending=False).head(top)

        fund_df = df.copy()
        fund_df["ret_factor"] = 1 + fund_df["daily_return"] / 100.0
        fund_hot = (
            fund_df.groupby(["fund_code", "fund_name", "fund_type"], as_index=False)
            .agg(
                trading_days=("nav_date", "nunique"),
                avg_return=("daily_return", "mean"),
                win_ratio=("daily_return", lambda x: (x > 0).mean()),
                cum_return=("ret_factor", "prod"),
            )
        )
        fund_hot["cum_return"] = (fund_hot["cum_return"] - 1) * 100
        min_days = max(3, days // 3)
        fund_hot = fund_hot[fund_hot["trading_days"] >= min_days]
        fund_hot["heat_score"] = (
            fund_hot["cum_return"] * 0.6 + fund_hot["avg_return"] * 0.4 + fund_hot["win_ratio"] * 20
        )
        fund_hot = fund_hot.sort_values("heat_score", ascending=False).head(top)

        return {"fund_type_hotspot": type_df, "fund_hotspot": fund_hot}
