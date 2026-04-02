from __future__ import annotations

from typing import Any

import pandas as pd

from db import Database


class FundBasicAnalyzer:
    """基金基础指标分析（净值趋势、年化波动、最大回撤）。"""

    def __init__(self, db: Database):
        """注入数据库访问对象。"""
        self.db = db

    def nav_trend_enhanced(
        self, fund_code: str, start_date: str, end_date: str
    ) -> pd.DataFrame:
        """
        增强版净值趋势查询，包含更多分析指标
        """
        sql = """
        SELECT
            fn.fund_code,
            fi.fund_name,
            fn.nav_date,
            fn.unit_nav,
            fn.accum_nav,
            fn.daily_return
        FROM fund_nav fn
        LEFT JOIN fund_info fi ON fn.fund_code = fi.fund_code
        WHERE fn.fund_code = :fund_code
            AND fn.nav_date BETWEEN :start_date AND :end_date
        ORDER BY fn.nav_date
        """
        df = self.db.query_df(
            sql,
            {"fund_code": fund_code, "start_date": start_date, "end_date": end_date},
        )

        # 计算技术指标
        if not df.empty:
            df = df.sort_values("nav_date").reset_index(drop=True)
            df["nav_date"] = pd.to_datetime(df["nav_date"])
            df["daily_return"] = pd.to_numeric(df["daily_return"], errors="coerce")
            df["unit_nav"] = pd.to_numeric(df["unit_nav"], errors="coerce")

            # 当原始数据缺少日收益时，用单位净值补算。
            fallback_ret = df["unit_nav"].pct_change()
            df["daily_return"] = df["daily_return"].fillna(fallback_ret).fillna(0.0)

            # 兼容低版本 MySQL：扩展指标改为 pandas 侧计算。
            first_nav = df["unit_nav"].iloc[0]
            if pd.notna(first_nav) and float(first_nav) != 0.0:
                df["cumulative_return_pct"] = (df["unit_nav"] / first_nav - 1) * 100
            else:
                df["cumulative_return_pct"] = pd.NA
            df["nav_high"] = df["unit_nav"].cummax()
            df["drawdown_pct"] = (df["unit_nav"] / df["nav_high"] - 1) * 100
            df["ma20"] = df["unit_nav"].rolling(window=20, min_periods=1).mean()
            df["vol_20d"] = (
                df["daily_return"].rolling(window=20, min_periods=2).std() * (252**0.5)
            )
            df["relative_strength"] = (
                (df["unit_nav"] / df["unit_nav"].expanding().mean()) * 100
            )

            # 计算RSI
            df["rsi"] = self._calculate_rsi(df["daily_return"])

            # 计算MACD
            macd_line, signal_line, macd_hist = self._calculate_macd(df["unit_nav"])
            df["macd_line"] = macd_line
            df["macd_signal"] = signal_line
            df["macd_hist"] = macd_hist

            # 计算布林带
            bb_middle, bb_upper, bb_lower = self._calculate_bollinger_bands(
                df["unit_nav"]
            )
            df["bb_middle"] = bb_middle
            df["bb_upper"] = bb_upper
            df["bb_lower"] = bb_lower

        return df

    def nav_trend_with_visualization(
        self,
        fund_code: str,
        start_date: str,
        end_date: str,
        output_format: str = "table",
    ) -> dict[str, Any] | str:
        """
        兼容主流程的净值分析入口，支持 table/json/markdown 三种返回格式。
        """
        trend = self.nav_trend_enhanced(fund_code, start_date, end_date)
        metrics = self._build_metrics_summary(trend)

        if output_format == "json":
            return {
                "fund_code": fund_code,
                "start_date": start_date,
                "end_date": end_date,
                "trend": trend.to_dict(orient="records"),
                "metrics": metrics.to_dict(orient="records"),
            }

        if output_format == "markdown":
            if trend.empty:
                return (
                    f"## 基金 {fund_code} 净值分析\n\n"
                    f"- 区间：{start_date} ~ {end_date}\n"
                    "- 结果：无可用数据\n"
                )
            parts = [
                f"## 基金 {fund_code} 净值分析",
                "",
                f"- 区间：{start_date} ~ {end_date}",
                "",
                "### 风险指标",
                metrics.to_markdown(index=False),
                "",
                "### 近期净值（最近10条）",
                trend.tail(10).to_markdown(index=False),
            ]
            return "\n".join(parts)

        return {"trend": trend, "metrics": metrics}

    @staticmethod
    def calc_volatility_and_drawdown(nav_df: pd.DataFrame) -> pd.DataFrame:
        """基于净值序列计算年化波动率和最大回撤。"""
        if nav_df.empty:
            return pd.DataFrame()
        out = nav_df.copy()
        out["nav_date"] = pd.to_datetime(out["nav_date"])
        # 使用单位净值计算日收益率。
        out["ret"] = out["unit_nav"].pct_change().fillna(0)
        volatility = out["ret"].std() * (252**0.5)
        # 最大回撤 = 当前净值 / 历史峰值 - 1 的最小值。
        out["cum_max"] = out["unit_nav"].cummax()
        out["drawdown"] = out["unit_nav"] / out["cum_max"] - 1
        max_drawdown = out["drawdown"].min()
        summary = pd.DataFrame(
            [{"volatility_annual": volatility, "max_drawdown": max_drawdown}]
        )
        return summary

    def _build_metrics_summary(self, nav_df: pd.DataFrame) -> pd.DataFrame:
        """构建 fund-nav 命令展示的关键指标汇总。"""
        if nav_df.empty:
            return pd.DataFrame()

        out = nav_df.copy()
        out["nav_date"] = pd.to_datetime(out["nav_date"])
        out["unit_nav"] = pd.to_numeric(out["unit_nav"], errors="coerce")
        out["ret"] = out["unit_nav"].pct_change().fillna(0.0)

        start_nav = out["unit_nav"].iloc[0]
        end_nav = out["unit_nav"].iloc[-1]
        period_return_pct = (end_nav / start_nav - 1) * 100 if start_nav else float("nan")
        annual_vol_pct = out["ret"].std() * (252**0.5) * 100
        drawdown = out["unit_nav"] / out["unit_nav"].cummax() - 1
        max_drawdown_pct = drawdown.min() * 100
        latest_rsi = pd.to_numeric(out.get("rsi"), errors="coerce").dropna()

        return pd.DataFrame(
            [
                {
                    "fund_code": str(out["fund_code"].iloc[0]),
                    "start_date": out["nav_date"].min().date().isoformat(),
                    "end_date": out["nav_date"].max().date().isoformat(),
                    "start_nav": round(float(start_nav), 4),
                    "end_nav": round(float(end_nav), 4),
                    "period_return_pct": round(float(period_return_pct), 4),
                    "annual_volatility_pct": round(float(annual_vol_pct), 4),
                    "max_drawdown_pct": round(float(max_drawdown_pct), 4),
                    "latest_rsi": round(float(latest_rsi.iloc[-1]), 2)
                    if not latest_rsi.empty
                    else None,
                }
            ]
        )

    @staticmethod
    def _calculate_rsi(return_series: pd.Series, period: int = 14) -> pd.Series:
        """RSI（相对强弱指标）。"""
        ret = pd.to_numeric(return_series, errors="coerce").fillna(0.0)
        gains = ret.clip(lower=0)
        losses = -ret.clip(upper=0)
        avg_gain = gains.rolling(window=period, min_periods=period).mean()
        avg_loss = losses.rolling(window=period, min_periods=period).mean()
        rs = avg_gain / avg_loss.replace(0, pd.NA)
        rsi = 100 - (100 / (1 + rs))
        return rsi.fillna(50.0)

    @staticmethod
    def _calculate_macd(
        price_series: pd.Series,
        short_span: int = 12,
        long_span: int = 26,
        signal_span: int = 9,
    ) -> tuple[pd.Series, pd.Series, pd.Series]:
        """MACD 指标（DIF、DEA、柱状图）。"""
        px = pd.to_numeric(price_series, errors="coerce")
        ema_short = px.ewm(span=short_span, adjust=False).mean()
        ema_long = px.ewm(span=long_span, adjust=False).mean()
        macd_line = ema_short - ema_long
        signal_line = macd_line.ewm(span=signal_span, adjust=False).mean()
        macd_hist = macd_line - signal_line
        return macd_line, signal_line, macd_hist

    @staticmethod
    def _calculate_bollinger_bands(
        price_series: pd.Series, window: int = 20, num_std: float = 2.0
    ) -> tuple[pd.Series, pd.Series, pd.Series]:
        """布林带（中轨、上轨、下轨）。"""
        px = pd.to_numeric(price_series, errors="coerce")
        middle = px.rolling(window=window, min_periods=1).mean()
        std = px.rolling(window=window, min_periods=1).std().fillna(0.0)
        upper = middle + num_std * std
        lower = middle - num_std * std
        return middle, upper, lower
