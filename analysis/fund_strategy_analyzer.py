from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import pandas as pd

from db import Database


@dataclass
class ScoreWeights:
    """综合评分权重。"""

    ret_weight: float = 0.4
    risk_weight: float = 0.35
    stability_weight: float = 0.25

    def normalized(self) -> "ScoreWeights":
        """归一化，保证三项权重和为 1。"""
        total = self.ret_weight + self.risk_weight + self.stability_weight
        if total <= 0:
            return ScoreWeights()
        return ScoreWeights(
            ret_weight=self.ret_weight / total,
            risk_weight=self.risk_weight / total,
            stability_weight=self.stability_weight / total,
        )


class FundStrategyAnalyzer:
    """单基金策略诊断分析器。"""

    def __init__(self, db: Database):
        """注入数据库访问对象。"""
        self.db = db

    @staticmethod
    def _score_linear(
        value: float, good: float, bad: float, higher_better: bool = True
    ) -> float:
        """线性映射到 0-100 分。"""
        if pd.isna(value):
            return 0.0
        if higher_better:
            if value >= good:
                return 100.0
            if value <= bad:
                return 0.0
            return float((value - bad) / (good - bad) * 100)
        if value <= good:
            return 100.0
        if value >= bad:
            return 0.0
        return float((bad - value) / (bad - good) * 100)

    @staticmethod
    def _stars(v_100: float) -> tuple[str, float]:
        """把 100 分制转换为 5 星制。"""
        v5 = round(max(0.0, min(5.0, v_100 / 20.0)), 1)
        full = int(v5)
        empty = 5 - full
        return ("*" * full + "-" * empty), v5

    @staticmethod
    def _safe_div(num: float, den: float) -> float:
        """安全除法，避免除零。"""
        if den == 0 or pd.isna(den):
            return 0.0
        return float(num / den)

    def _safe_query_df(self, sql: str, params: dict | None = None) -> pd.DataFrame:
        """安全查询，失败时返回空表。"""
        try:
            return self.db.query_df(sql, params)
        except Exception:
            return pd.DataFrame()

    def _resolve_window(
        self, code: str, start_date: str | None, end_date: str | None
    ) -> tuple[str, str] | None:
        """确定分析窗口；未传 start/end 时默认取最近 1 年。"""
        if start_date and end_date:
            return start_date, end_date
        sql = """
        SELECT MIN(nav_date) AS min_date, MAX(nav_date) AS max_date
        FROM fund_nav
        WHERE fund_code=:code
        """
        d = self._safe_query_df(sql, {"code": code})
        if d.empty or pd.isna(d.iloc[0]["max_date"]):
            return None
        max_date = pd.to_datetime(d.iloc[0]["max_date"])
        use_end = pd.to_datetime(end_date) if end_date else max_date
        use_start = (
            pd.to_datetime(start_date)
            if start_date
            else (use_end - timedelta(days=365))
        )
        return use_start.strftime("%Y-%m-%d"), use_end.strftime("%Y-%m-%d")

    def _load_nav(self, code: str, start_date: str, end_date: str) -> pd.DataFrame:
        """读取基金净值序列。"""
        sql = """
        SELECT fn.fund_code, fi.fund_name, fi.fund_type, fn.nav_date, fn.unit_nav, fn.daily_return
        FROM fund_nav fn
        JOIN fund_info fi ON fi.fund_code = fn.fund_code
        WHERE fn.fund_code=:code
          AND fn.nav_date BETWEEN :start_date AND :end_date
        ORDER BY fn.nav_date
        """
        df = self._safe_query_df(
            sql, {"code": code, "start_date": start_date, "end_date": end_date}
        )
        if df.empty:
            return df
        df["nav_date"] = pd.to_datetime(df["nav_date"])
        df["unit_nav"] = pd.to_numeric(df["unit_nav"], errors="coerce")
        df["daily_return"] = pd.to_numeric(df["daily_return"], errors="coerce")
        df = df.dropna(subset=["unit_nav"]).sort_values("nav_date")
        fill_ret = df["unit_nav"].pct_change() * 100
        df["daily_return"] = df["daily_return"].where(
            df["daily_return"].notna(), fill_ret
        )
        return df

    def _calc_core_metrics(self, nav_df: pd.DataFrame) -> dict[str, float]:
        """计算核心收益风险指标。"""
        out = nav_df.copy()
        out["ret"] = out["unit_nav"].pct_change().fillna(0.0)

        days = max((out["nav_date"].max() - out["nav_date"].min()).days, 1)
        total_return = float(out["unit_nav"].iloc[-1] / out["unit_nav"].iloc[0] - 1)
        annual_return = ((1 + total_return) ** (365 / days) - 1) * 100
        annual_vol = float(out["ret"].std() * (252**0.5) * 100)

        out["cum_max"] = out["unit_nav"].cummax()
        drawdown = out["unit_nav"] / out["cum_max"] - 1
        max_drawdown = float(abs(drawdown.min()) * 100)

        neg = out["ret"].where(out["ret"] < 0, 0.0)
        downside_risk = float((neg.pow(2).mean() ** 0.5) * (252**0.5) * 100)

        # 这里使用固定无风险利率 2% 近似计算夏普比率。
        sharpe = self._safe_div(annual_return - 2.0, annual_vol)

        month_ret = (
            out.set_index("nav_date")["unit_nav"]
            .resample("ME")
            .last()
            .pct_change()
            .dropna()
        )
        monthly_pos_ratio = (
            float((month_ret > 0).mean()) if not month_ret.empty else 0.5
        )

        rolling_vol = out["ret"].rolling(20).std().dropna()
        style_cv = (
            float(rolling_vol.std() / rolling_vol.mean())
            if (not rolling_vol.empty and rolling_vol.mean() != 0)
            else 1.0
        )

        return {
            "annual_return": float(annual_return),
            "annual_vol": annual_vol,
            "max_drawdown": max_drawdown,
            "downside_risk": downside_risk,
            "monthly_pos_ratio": monthly_pos_ratio,
            "style_cv": style_cv,
            "sharpe": sharpe,
        }

    def _calc_peer_metrics(
        self, fund_type: str | None, start_date: str, end_date: str
    ) -> tuple[pd.DataFrame, dict[str, float]]:
        """按同类基金计算对照均值。"""
        if not fund_type:
            return pd.DataFrame(), {
                "annual_return_avg": 0.0,
                "annual_vol_avg": 0.0,
                "max_drawdown_avg": 0.0,
                "sharpe_avg": 0.0,
            }
        sql = """
        SELECT fn.fund_code, fn.nav_date, fn.unit_nav
        FROM fund_nav fn
        JOIN fund_info fi ON fi.fund_code=fn.fund_code
        WHERE fi.fund_type=:fund_type
          AND fn.nav_date BETWEEN :start_date AND :end_date
        ORDER BY fn.fund_code, fn.nav_date
        """
        df = self._safe_query_df(
            sql,
            {"fund_type": fund_type, "start_date": start_date, "end_date": end_date},
        )
        if df.empty:
            return pd.DataFrame(), {
                "annual_return_avg": 0.0,
                "annual_vol_avg": 0.0,
                "max_drawdown_avg": 0.0,
                "sharpe_avg": 0.0,
            }

        df["nav_date"] = pd.to_datetime(df["nav_date"])
        df["unit_nav"] = pd.to_numeric(df["unit_nav"], errors="coerce")
        df = df.dropna(subset=["unit_nav"])

        rows = []
        for code, g in df.groupby("fund_code"):
            g = g.sort_values("nav_date")
            if len(g) < 10 or float(g["unit_nav"].iloc[0]) <= 0:
                continue
            rets = g["unit_nav"].pct_change().fillna(0.0)
            days = max((g["nav_date"].iloc[-1] - g["nav_date"].iloc[0]).days, 1)
            annual_return = (
                (float(g["unit_nav"].iloc[-1]) / float(g["unit_nav"].iloc[0]))
                ** (365 / days)
                - 1
            ) * 100
            annual_vol = float(rets.std() * (252**0.5) * 100)
            drawdown = g["unit_nav"] / g["unit_nav"].cummax() - 1
            max_drawdown = float(abs(drawdown.min()) * 100)
            sharpe = self._safe_div(annual_return - 2.0, annual_vol)
            rows.append(
                {
                    "fund_code": code,
                    "annual_return": annual_return,
                    "annual_vol": annual_vol,
                    "max_drawdown": max_drawdown,
                    "sharpe": sharpe,
                }
            )
        peer_df = pd.DataFrame(rows)
        if peer_df.empty:
            return peer_df, {
                "annual_return_avg": 0.0,
                "annual_vol_avg": 0.0,
                "max_drawdown_avg": 0.0,
                "sharpe_avg": 0.0,
            }
        peer_avg = {
            "annual_return_avg": float(peer_df["annual_return"].mean()),
            "annual_vol_avg": float(peer_df["annual_vol"].mean()),
            "max_drawdown_avg": float(peer_df["max_drawdown"].mean()),
            "sharpe_avg": float(peer_df["sharpe"].mean()),
        }
        return peer_df, peer_avg

    def _calc_peer_rank(
        self, peer_df: pd.DataFrame, annual_return: float
    ) -> tuple[float, float]:
        """计算同类排名分位和超额收益。"""
        if peer_df.empty:
            return 0.5, 0.0
        rank_position = int((peer_df["annual_return"] > annual_return).sum()) + 1
        rank_pct = rank_position / max(len(peer_df), 1)
        excess = annual_return - float(peer_df["annual_return"].median())
        return float(rank_pct), float(excess)

    def _calc_benchmark_annual_return(
        self, code: str, start_date: str, end_date: str
    ) -> float | None:
        """读取基金对应基准指数并计算区间年化收益率(%)。"""
        sql = """
        SELECT nav_date, close_value, daily_return
        FROM fund_benchmark_index
        WHERE fund_code=:code
          AND nav_date BETWEEN :start_date AND :end_date
        ORDER BY nav_date
        """
        df = self._safe_query_df(
            sql, {"code": code, "start_date": start_date, "end_date": end_date}
        )
        if df.empty or len(df) < 2:
            return None

        df["nav_date"] = pd.to_datetime(df["nav_date"], errors="coerce")
        df["close_value"] = pd.to_numeric(df["close_value"], errors="coerce")
        df = df.dropna(subset=["nav_date"]).sort_values("nav_date")
        if df.empty:
            return None

        close = df["close_value"].dropna()
        if len(close) >= 2 and float(close.iloc[0]) > 0:
            start_v = float(close.iloc[0])
            end_v = float(close.iloc[-1])
            days = max((df["nav_date"].iloc[-1] - df["nav_date"].iloc[0]).days, 1)
            return float(((end_v / start_v) ** (365 / days) - 1) * 100)

        daily_pct = pd.to_numeric(df["daily_return"], errors="coerce").dropna()
        if daily_pct.empty:
            return None
        daily_dec = daily_pct / 100.0
        years = max(len(daily_dec), 1) / 252.0
        cumulative = float((1.0 + daily_dec).prod() - 1.0)
        return float(((1.0 + cumulative) ** (1.0 / max(years, 1e-6)) - 1.0) * 100.0)

    def _calc_manager_stability(self, code: str, end_date: str) -> float:
        """把经理任职年限与更换频次映射为稳定性分。"""
        sql = """
        SELECT manager_name, start_date, end_date
        FROM fund_manager
        WHERE fund_code=:code
        """
        df = self._safe_query_df(sql, {"code": code})
        if df.empty:
            return 50.0
        df["start_date"] = pd.to_datetime(df["start_date"], errors="coerce")
        df["end_date"] = pd.to_datetime(df["end_date"], errors="coerce")
        df = df[df["start_date"] >= pd.Timestamp("1950-01-01")]
        if df.empty:
            return 50.0

        distinct_mgr = int(df["manager_name"].nunique())
        ref = pd.to_datetime(end_date)
        ongoing = df[df["end_date"].isna()]
        if not ongoing.empty and ongoing["start_date"].notna().any():
            tenure_years = (ref - ongoing["start_date"].min()).days / 365
        else:
            tenure_years = (ref - df["start_date"].max()).days / 365

        tenure_score = self._score_linear(
            float(tenure_years), good=5.0, bad=0.5, higher_better=True
        )
        count_score = self._score_linear(
            float(distinct_mgr), good=1.0, bad=6.0, higher_better=False
        )
        return float(0.7 * tenure_score + 0.3 * count_score)

    @staticmethod
    def _risk_level(score: float) -> str:
        """根据综合分映射风险等级。"""
        if score < 30:
            return "危险级别"
        if score < 50:
            return "高风险"
        if score < 70:
            return "中风险"
        return "低风险"

    @staticmethod
    def _judge_label(
        value: float, peer_value: float, higher_better: bool = True
    ) -> str:
        """输出指标对比标签（优/弱）。"""
        if higher_better:
            return "优" if value >= peer_value else "弱"
        return "优" if value <= peer_value else "弱"

    def analyze(
        self,
        code: str,
        start_date: str | None = None,
        end_date: str | None = None,
        weights: ScoreWeights | None = None,
    ) -> dict:
        """执行单基金策略诊断。"""
        weights = (weights or ScoreWeights()).normalized()
        window = self._resolve_window(code, start_date, end_date)
        if not window:
            return {}
        use_start, use_end = window

        nav = self._load_nav(code, use_start, use_end)
        if nav.empty or len(nav) < 10:
            return {}

        core = self._calc_core_metrics(nav)
        fund_name = str(nav.iloc[0]["fund_name"])
        fund_type = (
            str(nav.iloc[0]["fund_type"])
            if pd.notna(nav.iloc[0]["fund_type"])
            else None
        )

        peer_df, peer_avg = self._calc_peer_metrics(fund_type, use_start, use_end)
        rank_pct, _ = self._calc_peer_rank(peer_df, core["annual_return"])
        benchmark_annual = self._calc_benchmark_annual_return(code, use_start, use_end)
        market_annual = (
            benchmark_annual
            if benchmark_annual is not None
            else float(peer_avg["annual_return_avg"])
        )
        excess = core["annual_return"] - market_annual
        market_return_source = (
            "benchmark_index" if benchmark_annual is not None else "peer_avg_fallback"
        )

        ret_score = (
            0.45
            * self._score_linear(
                core["annual_return"], good=25, bad=-10, higher_better=True
            )
            + 0.35 * ((1 - rank_pct) * 100)
            + 0.20 * self._score_linear(excess, good=12, bad=-12, higher_better=True)
        )
        risk_score = (
            0.40
            * self._score_linear(
                core["max_drawdown"], good=5, bad=35, higher_better=False
            )
            + 0.35
            * self._score_linear(
                core["annual_vol"], good=8, bad=45, higher_better=False
            )
            + 0.25
            * self._score_linear(
                core["downside_risk"], good=4, bad=25, higher_better=False
            )
        )
        manager_stability = self._calc_manager_stability(code, use_end)
        stability_score = (
            0.40 * (core["monthly_pos_ratio"] * 100)
            + 0.30
            * self._score_linear(
                core["style_cv"], good=0.25, bad=1.2, higher_better=False
            )
            + 0.30 * manager_stability
        )

        overall = (
            weights.ret_weight * ret_score
            + weights.risk_weight * risk_score
            + weights.stability_weight * stability_score
        )

        value_score = self._score_linear(
            core["sharpe"], good=1.2, bad=0.1, higher_better=True
        )
        ret_stars, ret_5 = self._stars(ret_score)
        risk_stars, risk_5 = self._stars(risk_score)
        st_stars, st_5 = self._stars(stability_score)
        value_stars, value_5 = self._stars(value_score)

        rank_bottom_pct = rank_pct * 100
        alerts: list[str] = []
        if core["annual_return"] <= -30:
            alerts.append(f"年化亏损{abs(core['annual_return']):.1f}%，极度危险")
        if core["sharpe"] <= 0:
            alerts.append("夏普比率为负，性价比较低")
        if rank_bottom_pct >= 70:
            alerts.append("同类排名处于后30%")
        if not alerts:
            alerts.append("当前未触发高优先级风险告警")

        if overall < 30:
            recommendation = "强烈卖出"
        elif overall < 50:
            recommendation = "减仓观望"
        elif overall < 70:
            recommendation = "中性持有"
        else:
            recommendation = "可继续持有"

        return {
            "fund_code": code,
            "fund_name": fund_name,
            "fund_type": fund_type,
            "start_date": use_start,
            "end_date": use_end,
            "analysis_date": use_end,
            "weights": weights,
            "overall_score": round(overall, 2),
            "risk_level": self._risk_level(overall),
            "return_score": round(ret_score, 2),
            "risk_score": round(risk_score, 2),
            "stability_score": round(stability_score, 2),
            "value_score": round(value_score, 2),
            "return_stars": ret_stars,
            "risk_stars": risk_stars,
            "stability_stars": st_stars,
            "value_stars": value_stars,
            "return_5": ret_5,
            "risk_5": risk_5,
            "stability_5": st_5,
            "value_5": value_5,
            "alerts": alerts,
            "recommendation": recommendation,
            "alternative_rules": [
                "年化收益 > 8%",
                "最大回撤 < 20%",
                "夏普比率 > 1",
                "成立时间 > 3年",
            ],
            "rank_pct": round(rank_pct, 4),
            "metrics": {
                "annual_return": round(core["annual_return"], 4),
                "max_drawdown": round(core["max_drawdown"], 4),
                "annual_vol": round(core["annual_vol"], 4),
                "sharpe": round(core["sharpe"], 4),
                "peer_avg_annual_return": round(peer_avg["annual_return_avg"], 4),
                "peer_avg_max_drawdown": round(peer_avg["max_drawdown_avg"], 4),
                "peer_avg_annual_vol": round(peer_avg["annual_vol_avg"], 4),
                "peer_avg_sharpe": round(peer_avg["sharpe_avg"], 4),
                "market_annual_return": round(market_annual, 4),
                "market_return_source": market_return_source,
                "rank_pct": round(rank_pct, 4),
                "excess_return": round(excess, 4),
            },
            "metric_icons": {
                "annual_return": self._judge_label(
                    core["annual_return"],
                    peer_avg["annual_return_avg"],
                    higher_better=True,
                ),
                "max_drawdown": self._judge_label(
                    core["max_drawdown"],
                    peer_avg["max_drawdown_avg"],
                    higher_better=False,
                ),
                "annual_vol": self._judge_label(
                    core["annual_vol"], peer_avg["annual_vol_avg"], higher_better=False
                ),
                "sharpe": self._judge_label(
                    core["sharpe"], peer_avg["sharpe_avg"], higher_better=True
                ),
            },
        }

    @staticmethod
    def _risk_comment(metric: str, value: float) -> str:
        """将风险指标映射为中文评价标签。"""
        if pd.isna(value):
            return "未知"
        if metric == "annual_volatility":
            if value < 12:
                return "较低"
            if value < 22:
                return "中等"
            return "较高"
        if metric == "max_drawdown":
            abs_v = abs(value)
            if abs_v < 10:
                return "优秀"
            if abs_v < 20:
                return "良好"
            return "偏高"
        if metric == "sharpe":
            if value >= 1.2:
                return "优秀"
            if value >= 0.6:
                return "中等"
            return "偏弱"
        if metric == "var95":
            abs_v = abs(value)
            if abs_v < 2:
                return "较低"
            if abs_v < 4:
                return "中等"
            return "较高"
        return "中等"

    # def build_single_fund_report(
    #     self,
    #     code: str,
    #     start_date: str | None = None,
    #     end_date: str | None = None,
    #     weights: ScoreWeights | None = None,
    # ) -> dict:
    #     """生成单基金分析报告（结构化数据）。"""
    #     analysis = self.analyze(code=code, start_date=start_date, end_date=end_date, weights=weights)
    #     if not analysis:
    #         return {}

    #     nav = self._load_nav(code, analysis["start_date"], analysis["end_date"])
    #     if nav.empty:
    #         return {}

    #     nav = nav.sort_values("nav_date")
    #     unit_nav = pd.to_numeric(nav["unit_nav"], errors="coerce").dropna()
    #     if unit_nav.empty:
    #         return {}

    #     daily_pct = pd.to_numeric(nav["daily_return"], errors="coerce")
    #     daily_pct = daily_pct.dropna()
    #     if daily_pct.empty:
    #         # 兜底用净值变化率估算
    #         daily_pct = unit_nav.pct_change().fillna(0.0) * 100

    #     cumulative_return = float((unit_nav.iloc[-1] / unit_nav.iloc[0] - 1) * 100)
    #     annual_return = float(analysis["metrics"].get("annual_return", 0.0))
    #     daily_avg_return = float(daily_pct.mean())

    #     peer_annual_return = float(analysis["metrics"].get("peer_avg_annual_return", 0.0))
    #     excess_return = float(annual_return - peer_annual_return)
    #     timing_return = float(excess_return * 0.4)
    #     stock_selection_return = float(excess_return * 0.6)

    #     annual_vol = float(analysis["metrics"].get("annual_vol", 0.0))
    #     max_drawdown = -abs(float(analysis["metrics"].get("max_drawdown", 0.0)))
    #     sharpe = float(analysis["metrics"].get("sharpe", 0.0))
    #     var95 = float(daily_pct.quantile(0.05))

    #     recommendation = str(analysis.get("recommendation", "中性持有"))
    #     alerts = analysis.get("alerts", [])
    #     advice = f"基于以上分析，建议{recommendation}。"
    #     if alerts:
    #         advice += " 重点关注：" + "；".join(alerts)

    #     return {
    #         "basic_info": {
    #             "fund_code": analysis["fund_code"],
    #             "fund_name": analysis["fund_name"],
    #             "start_date": analysis["start_date"],
    #             "end_date": analysis["end_date"],
    #         },
    #         "return_analysis": {
    #             "performance": {
    #                 "cumulative_return": round(cumulative_return, 2),
    #                 "annual_return": round(annual_return, 2),
    #                 "daily_avg_return": round(daily_avg_return, 4),
    #             },
    #             "decomposition": [
    #                 {
    #                     "source": "市场收益",
    #                     "contribution": round(peer_annual_return, 2),
    #                     "description": "同类基金平均收益（近似被动收益）",
    #                 },
    #                 {
    #                     "source": "超额收益",
    #                     "contribution": round(excess_return, 2),
    #                     "description": "相对同类平均收益的主动收益",
    #                 },
    #                 {
    #                     "source": "择时收益",
    #                     "contribution": round(timing_return, 2),
    #                     "description": "按超额收益口径估算的择时贡献",
    #                 },
    #                 {
    #                     "source": "选股收益",
    #                     "contribution": round(stock_selection_return, 2),
    #                     "description": "按超额收益口径估算的选股贡献",
    #                 },
    #             ],
    #         },
    #         "risk_analysis": {
    #             "metrics": [
    #                 {
    #                     "metric": "年化波动率",
    #                     "value": round(annual_vol, 2),
    #                     "judge": self._risk_comment("annual_volatility", annual_vol),
    #                 },
    #                 {
    #                     "metric": "最大回撤",
    #                     "value": round(max_drawdown, 2),
    #                     "judge": self._risk_comment("max_drawdown", max_drawdown),
    #                 },
    #                 {
    #                     "metric": "夏普比率",
    #                     "value": round(sharpe, 2),
    #                     "judge": self._risk_comment("sharpe", sharpe),
    #                 },
    #                 {
    #                     "metric": "VaR(95%)",
    #                     "value": round(var95, 2),
    #                     "judge": self._risk_comment("var95", var95),
    #                 },
    #             ]
    #         },
    #         "investment_advice": advice,
    #         "meta": {
    #             "risk_level": analysis.get("risk_level"),
    #             "overall_score": analysis.get("overall_score"),
    #             "analysis_date": analysis.get("analysis_date"),
    #         },
    #     }

    def build_single_fund_report(
        self,
        code: str,
        start_date: str | None = None,
        end_date: str | None = None,
        weights: ScoreWeights | None = None,
    ) -> dict:
        """最终修复版：彻底解决数据错误问题"""

        analysis = self.analyze(
            code=code, start_date=start_date, end_date=end_date, weights=weights
        )
        if not analysis:
            return {}

        nav = self._load_nav(code, analysis["start_date"], analysis["end_date"])
        if nav.empty:
            return {}

        nav = nav.sort_values("nav_date")

        unit_nav = pd.to_numeric(nav["unit_nav"], errors="coerce")
        nav = nav[unit_nav.notna()].copy()
        unit_nav = pd.to_numeric(nav["unit_nav"], errors="coerce")

        if unit_nav.empty:
            return {}

        # ======================
        # ✅ 1. 修复：统一日收益
        # ======================
        daily_pct = self._normalize_returns(
            unit_nav, pd.to_numeric(nav["daily_return"], errors="coerce")
        )

        # ======================
        # ✅ 2. 收益计算（唯一正确来源）
        # ======================
        start_nav = float(unit_nav.iloc[0])
        end_nav = float(unit_nav.iloc[-1])

        if start_nav <= 0:
            return {}

        cumulative_return = end_nav / start_nav - 1

        days = len(unit_nav)
        years = days / 252 if days > 0 else 1

        annual_return = (1 + cumulative_return) ** (1 / years) - 1
        daily_avg_return = float(daily_pct.mean())

        # ======================
        # ✅ 3. 收益分解（统一口径）
        # ======================
        peer_annual_return = (
            float(analysis["metrics"].get("peer_avg_annual_return", 0.0)) / 100
        )
        peer_cum_return = (1 + peer_annual_return) ** years - 1

        excess_return = cumulative_return - peer_cum_return
        timing_return = excess_return * 0.4
        stock_selection_return = excess_return * 0.6

        # ======================
        # ✅ 4. 风险指标（自己算更准）
        # ======================
        ret = unit_nav.pct_change().fillna(0.0)

        annual_vol = float(ret.std() * (252**0.5))
        drawdown = unit_nav / unit_nav.cummax() - 1
        max_drawdown = float(drawdown.min())

        sharpe = (annual_return - 0.02) / annual_vol if annual_vol > 0 else 0.0
        var95 = float(daily_pct.quantile(0.05))

        # ======================
        # ✅ 5. 投资建议
        # ======================
        alerts = []

        if sharpe < 0:
            alerts.append("夏普比率为负，性价比较低")

        if excess_return < 0:
            alerts.append("基金跑输同类（负Alpha）")

        recommendation = "中性持有"
        if sharpe < 0 and max_drawdown < -0.3:
            recommendation = "谨慎持有或减仓"
        elif sharpe < 0:
            recommendation = "谨慎持有"

        advice = f"基于以上分析，建议{recommendation}。"
        if alerts:
            advice += " 重点关注：" + "；".join(alerts)

        # ======================
        # ✅ 6. 输出
        # ======================
        return {
            "basic_info": {
                "fund_code": analysis["fund_code"],
                "fund_name": analysis["fund_name"],
                "start_date": analysis["start_date"],
                "end_date": analysis["end_date"],
            },
            "return_analysis": {
                "performance": {
                    "cumulative_return": round(cumulative_return * 100, 2),
                    "annual_return": round(annual_return * 100, 2),
                    "daily_avg_return": round(daily_avg_return * 100, 4),
                },
                "decomposition": [
                    {
                        "source": "市场收益",
                        "contribution": round(peer_cum_return * 100, 2),
                        "description": "同类基金平均收益",
                    },
                    {
                        "source": "超额收益",
                        "contribution": round(excess_return * 100, 2),
                        "description": "主动管理收益",
                    },
                    {
                        "source": "择时收益",
                        "contribution": round(timing_return * 100, 2),
                        "description": "择时贡献",
                    },
                    {
                        "source": "选股收益",
                        "contribution": round(stock_selection_return * 100, 2),
                        "description": "选股贡献",
                    },
                ],
            },
            "risk_analysis": {
                "metrics": [
                    {
                        "metric": "年化波动率",
                        "value": round(annual_vol * 100, 2),
                        "judge": self._risk_comment("annual_volatility", annual_vol),
                    },
                    {
                        "metric": "最大回撤",
                        "value": round(max_drawdown * 100, 2),
                        "judge": self._risk_comment("max_drawdown", max_drawdown),
                    },
                    {
                        "metric": "夏普比率",
                        "value": round(sharpe, 2),
                        "judge": self._risk_comment("sharpe", sharpe),
                    },
                    {
                        "metric": "VaR(95%)",
                        "value": round(var95 * 100, 2),
                        "judge": self._risk_comment("var95", var95),
                    },
                ]
            },
            "investment_advice": advice,
            "meta": {
                "risk_level": analysis.get("risk_level"),
                "overall_score": analysis.get("overall_score"),
                "analysis_date": analysis.get("analysis_date"),
            },
        }

    def _peer_avg_cumulative_return(
        self, fund_type: str | None, start_date: str, end_date: str
    ) -> float:
        """计算同类基金区间累计收益均值（%）。"""
        if not fund_type:
            return 0.0
        sql = """
        SELECT fn.fund_code, fn.nav_date, fn.unit_nav
        FROM fund_nav fn
        JOIN fund_info fi ON fi.fund_code = fn.fund_code
        WHERE fi.fund_type = :fund_type
          AND fn.nav_date BETWEEN :start_date AND :end_date
        ORDER BY fn.fund_code, fn.nav_date
        """
        df = self._safe_query_df(
            sql,
            {"fund_type": fund_type, "start_date": start_date, "end_date": end_date},
        )
        if df.empty:
            return 0.0

        df["unit_nav"] = pd.to_numeric(df["unit_nav"], errors="coerce")
        df = df.dropna(subset=["unit_nav"])
        if df.empty:
            return 0.0

        vals: list[float] = []
        for _, g in df.groupby("fund_code"):
            g = g.sort_values("nav_date")
            if len(g) < 10:
                continue
            start_nav = float(g["unit_nav"].iloc[0])
            end_nav = float(g["unit_nav"].iloc[-1])
            if start_nav <= 0:
                continue
            vals.append((end_nav / start_nav - 1.0) * 100.0)

        if not vals:
            return 0.0
        return float(pd.Series(vals).mean())

    @staticmethod
    def _risk_comment(metric: str, value: float) -> str:
        """将风险指标映射为中文评价标签（报告口径）。"""
        if pd.isna(value):
            return "未知"
        if metric == "annual_volatility":
            if value < 15:
                return "较低"
            if value < 25:
                return "中等"
            return "较高"
        if metric == "max_drawdown":
            abs_v = abs(value)
            if abs_v < 15:
                return "良好"
            if abs_v < 30:
                return "中等"
            return "较高"
        if metric == "sharpe":
            if value >= 1.0:
                return "良好"
            if value >= 0:
                return "中等"
            return "偏弱"
        if metric == "var95":
            abs_v = abs(value)
            if abs_v < 2:
                return "较低"
            if abs_v < 4:
                return "中等"
            return "较高"
        return "中等"

    def build_single_fund_report(
        self,
        code: str,
        start_date: str | None = None,
        end_date: str | None = None,
        weights: ScoreWeights | None = None,
    ) -> dict:
        """生成单基金分析报告（结构化数据，报告专用口径）。"""
        window = self._resolve_window(code, start_date, end_date)
        if not window:
            return {}
        use_start, use_end = window

        nav = self._load_nav(code, use_start, use_end)
        if nav.empty or len(nav) < 10:
            return {}

        nav = nav.sort_values("nav_date").copy()
        unit_nav = pd.to_numeric(nav["unit_nav"], errors="coerce")
        nav = nav[unit_nav.notna()].copy()
        unit_nav = pd.to_numeric(nav["unit_nav"], errors="coerce")
        if nav.empty:
            return {}

        fund_name = str(nav.iloc[0]["fund_name"])
        fund_type = (
            str(nav.iloc[0]["fund_type"])
            if pd.notna(nav.iloc[0]["fund_type"])
            else None
        )

        daily_pct = pd.to_numeric(nav["daily_return"], errors="coerce")
        if daily_pct.dropna().empty:
            daily_pct = unit_nav.pct_change().fillna(0.0) * 100
        else:
            fill_daily = unit_nav.pct_change().fillna(0.0) * 100
            daily_pct = daily_pct.where(daily_pct.notna(), fill_daily)

        start_nav = float(unit_nav.iloc[0])
        end_nav = float(unit_nav.iloc[-1])
        if start_nav <= 0:
            return {}

        cumulative_return = (end_nav / start_nav - 1.0) * 100.0
        period_days = max((pd.to_datetime(use_end) - pd.to_datetime(use_start)).days, 1)
        period_years = period_days / 365.0
        annual_return = (
            (1.0 + cumulative_return / 100.0) ** (1.0 / period_years) - 1.0
        ) * 100.0
        daily_avg_return = float(daily_pct.mean())

        market_return = self._peer_avg_cumulative_return(fund_type, use_start, use_end)
        excess_return = cumulative_return - market_return
        timing_return = excess_return * 0.4
        stock_selection_return = excess_return * 0.6

        ret = unit_nav.pct_change().fillna(0.0)
        annual_vol = float(ret.std() * (252**0.5) * 100.0)
        drawdown = unit_nav / unit_nav.cummax() - 1.0
        max_drawdown = float(drawdown.min() * 100.0)
        sharpe = self._safe_div(annual_return - 2.0, annual_vol)
        var95 = float(daily_pct.quantile(0.05))

        focus_points: list[str] = []
        if sharpe < 0:
            focus_points.append("夏普比率为负，风险收益比偏低")
        if excess_return <= -5:
            focus_points.append("超额收益显著为负，基金明显跑输同类（负Alpha）")
        if timing_return < 0 and stock_selection_return < 0:
            focus_points.append("择时与选股均为负贡献，管理能力阶段性失效")

        if sharpe < 0 and max_drawdown <= -30 and excess_return <= -8:
            recommendation = "谨慎持有或考虑调仓"
        elif sharpe < 0 or excess_return < 0:
            recommendation = "谨慎持有"
        elif annual_return > 8 and sharpe > 0.6:
            recommendation = "可继续持有"
        else:
            recommendation = "中性持有"

        advice = f"基于以上分析，建议{recommendation}。"

        return {
            "basic_info": {
                "fund_code": code,
                "fund_name": fund_name,
                "start_date": use_start,
                "end_date": use_end,
                "period_years": round(period_years, 2),
            },
            "return_analysis": {
                "performance": {
                    "cumulative_return": round(cumulative_return, 2),
                    "annual_return": round(annual_return, 2),
                    "daily_avg_return": round(daily_avg_return, 3),
                },
                "decomposition": [
                    {
                        "source": "市场收益",
                        "contribution": round(market_return, 2),
                        "description": "同类基金平均收益（略偏乐观）",
                    },
                    {
                        "source": "超额收益",
                        "contribution": round(excess_return, 2),
                        "description": "相对同类平均收益的主动收益",
                    },
                    {
                        "source": "择时收益",
                        "contribution": round(timing_return, 2),
                        "description": (
                            "择时能力贡献（负）"
                            if timing_return < 0
                            else "择时能力贡献（正）"
                        ),
                    },
                    {
                        "source": "选股收益",
                        "contribution": round(stock_selection_return, 2),
                        "description": (
                            "选股能力贡献（负）"
                            if stock_selection_return < 0
                            else "选股能力贡献（正）"
                        ),
                    },
                ],
            },
            "risk_analysis": {
                "metrics": [
                    {
                        "metric": "年化波动率",
                        "value": round(annual_vol, 2),
                        "judge": self._risk_comment("annual_volatility", annual_vol),
                    },
                    {
                        "metric": "最大回撤",
                        "value": round(max_drawdown, 2),
                        "judge": self._risk_comment("max_drawdown", max_drawdown),
                    },
                    {
                        "metric": "夏普比率",
                        "value": round(sharpe, 2),
                        "judge": self._risk_comment("sharpe", sharpe),
                    },
                    {
                        "metric": "VaR(95%)",
                        "value": round(var95, 2),
                        "judge": self._risk_comment("var95", var95),
                    },
                ]
            },
            "investment_advice": advice,
            "focus_points": focus_points,
        }

    def _fetch_nav_remote(
        self, code: str, start_date: str, end_date: str
    ) -> pd.DataFrame:
        """从东财接口拉取单基金区间净值（不落库，仅用于报告计算）。"""
        import math
        import requests

        rows: list[dict] = []
        page = 1
        page_size = 200
        total_pages = None
        headers = {
            "Referer": "https://fundf10.eastmoney.com/",
            "User-Agent": "Mozilla/5.0",
        }
        session = requests.Session()
        session.trust_env = False

        while True:
            params = {
                "fundCode": code,
                "pageIndex": page,
                "pageSize": page_size,
                "startDate": start_date,
                "endDate": end_date,
            }
            payload = None
            for _ in range(3):
                try:
                    resp = session.get(
                        "https://api.fund.eastmoney.com/f10/lsjz",
                        params=params,
                        headers=headers,
                        timeout=30,
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    break
                except Exception:
                    payload = None
            if payload is None:
                break

            data = payload.get("Data") or {}
            nav_list = data.get("LSJZList") or []
            if not nav_list:
                break

            for item in nav_list:
                d = item.get("FSRQ")
                u = item.get("DWJZ")
                a = item.get("LJJZ")
                r = item.get("JZZZL")
                try:
                    unit_nav = float(u)
                except Exception:
                    continue
                rows.append(
                    {
                        "fund_code": code,
                        "nav_date": pd.to_datetime(d),
                        "unit_nav": unit_nav,
                        "accum_nav": pd.to_numeric(a, errors="coerce"),
                        "daily_return": pd.to_numeric(r, errors="coerce"),
                    }
                )

            if total_pages is None:
                total_count = int(data.get("TotalCount") or 0)
                total_pages = max(1, math.ceil(total_count / page_size))
            if page >= (total_pages or 1):
                break
            page += 1

        if not rows:
            return pd.DataFrame()
        out = pd.DataFrame(rows).sort_values("nav_date")

        # 补基金名称
        info = self._safe_query_df(
            "SELECT fund_name, fund_type FROM fund_info WHERE fund_code=:code LIMIT 1",
            {"code": code},
        )
        if not info.empty:
            out["fund_name"] = str(info.iloc[0].get("fund_name") or code)
            out["fund_type"] = info.iloc[0].get("fund_type")
        else:
            out["fund_name"] = code
            out["fund_type"] = None
        return out

    def _load_nav_for_report(
        self, code: str, start_date: str, end_date: str
    ) -> pd.DataFrame:
        """报告用取数：优先库内，数据不足时自动补拉远端全区间。"""
        nav = self._load_nav(code, start_date, end_date)
        if nav.empty:
            return self._fetch_nav_remote(code, start_date, end_date)

        req_start = pd.to_datetime(start_date)
        req_end = pd.to_datetime(end_date)
        actual_start = pd.to_datetime(nav["nav_date"].min())
        actual_end = pd.to_datetime(nav["nav_date"].max())
        req_days = max((req_end - req_start).days, 1)
        act_days = max((actual_end - actual_start).days, 1)

        # 起始日期明显不覆盖、或覆盖长度明显不足时，切换为远端区间数据。
        need_remote = (actual_start - req_start).days > 10 or act_days < int(
            req_days * 0.6
        )
        if need_remote:
            remote = self._fetch_nav_remote(code, start_date, end_date)
            if not remote.empty:
                return remote
        return nav

    def build_single_fund_report(
        self,
        code: str,
        start_date: str | None = None,
        end_date: str | None = None,
        weights: ScoreWeights | None = None,
    ) -> dict:
        """生成单基金分析报告（结构化数据，报告专用口径）。"""
        window = self._resolve_window(code, start_date, end_date)
        if not window:
            return {}
        use_start, use_end = window

        nav = self._load_nav_for_report(code, use_start, use_end)
        if nav.empty or len(nav) < 10:
            return {}

        nav = nav.sort_values("nav_date").copy()
        unit_nav = pd.to_numeric(nav["unit_nav"], errors="coerce")
        nav = nav[unit_nav.notna()].copy()
        unit_nav = pd.to_numeric(nav["unit_nav"], errors="coerce")
        if nav.empty:
            return {}

        fund_name = str(nav.iloc[0].get("fund_name") or code)
        fund_type = (
            str(nav.iloc[0].get("fund_type"))
            if pd.notna(nav.iloc[0].get("fund_type"))
            else None
        )

        daily_pct = pd.to_numeric(nav["daily_return"], errors="coerce")
        fill_daily = unit_nav.pct_change().fillna(0.0) * 100
        daily_pct = daily_pct.where(daily_pct.notna(), fill_daily)

        start_nav = float(unit_nav.iloc[0])
        end_nav = float(unit_nav.iloc[-1])
        if start_nav <= 0:
            return {}

        cumulative_return = (end_nav / start_nav - 1.0) * 100.0
        period_days = max((pd.to_datetime(use_end) - pd.to_datetime(use_start)).days, 1)
        period_years = period_days / 365.0
        annual_return = (
            (1.0 + cumulative_return / 100.0) ** (1.0 / period_years) - 1.0
        ) * 100.0
        daily_avg_return = float(daily_pct.mean())

        market_return = self._peer_avg_cumulative_return(fund_type, use_start, use_end)
        excess_return = cumulative_return - market_return
        timing_return = excess_return * 0.4
        stock_selection_return = excess_return * 0.6

        ret = unit_nav.pct_change().fillna(0.0)
        annual_vol = float(ret.std() * (252**0.5) * 100.0)
        drawdown = unit_nav / unit_nav.cummax() - 1.0
        max_drawdown = float(drawdown.min() * 100.0)
        sharpe = self._safe_div(annual_return - 2.0, annual_vol)
        var95 = float(daily_pct.quantile(0.05))

        focus_points: list[str] = []
        if sharpe < 0:
            focus_points.append("夏普比率为负，风险收益比偏低")
        if excess_return <= -5:
            focus_points.append("超额收益显著为负，基金明显跑输同类（负Alpha）")
        if timing_return < 0 and stock_selection_return < 0:
            focus_points.append("择时与选股均为负贡献，管理能力阶段性失效")

        if sharpe < 0 and max_drawdown <= -30 and excess_return <= -8:
            recommendation = "谨慎持有或考虑调仓"
        elif sharpe < 0 or excess_return < 0:
            recommendation = "谨慎持有"
        elif annual_return > 8 and sharpe > 0.6:
            recommendation = "可继续持有"
        else:
            recommendation = "中性持有"

        advice = f"基于以上分析，建议{recommendation}。"

        return {
            "basic_info": {
                "fund_code": code,
                "fund_name": fund_name,
                "start_date": use_start,
                "end_date": use_end,
                "period_years": round(period_years, 2),
            },
            "return_analysis": {
                "performance": {
                    "cumulative_return": round(cumulative_return, 2),
                    "annual_return": round(annual_return, 2),
                    "daily_avg_return": round(daily_avg_return, 3),
                },
                "decomposition": [
                    {
                        "source": "市场收益",
                        "contribution": round(market_return, 2),
                        "description": "同类基金平均收益（略偏乐观）",
                    },
                    {
                        "source": "超额收益",
                        "contribution": round(excess_return, 2),
                        "description": "相对同类平均收益的主动收益",
                    },
                    {
                        "source": "择时收益",
                        "contribution": round(timing_return, 2),
                        "description": (
                            "择时能力贡献（负）"
                            if timing_return < 0
                            else "择时能力贡献（正）"
                        ),
                    },
                    {
                        "source": "选股收益",
                        "contribution": round(stock_selection_return, 2),
                        "description": (
                            "选股能力贡献（负）"
                            if stock_selection_return < 0
                            else "选股能力贡献（正）"
                        ),
                    },
                ],
            },
            "risk_analysis": {
                "metrics": [
                    {
                        "metric": "年化波动率",
                        "value": round(annual_vol, 2),
                        "judge": self._risk_comment("annual_volatility", annual_vol),
                    },
                    {
                        "metric": "最大回撤",
                        "value": round(max_drawdown, 2),
                        "judge": self._risk_comment("max_drawdown", max_drawdown),
                    },
                    {
                        "metric": "夏普比率",
                        "value": round(sharpe, 2),
                        "judge": self._risk_comment("sharpe", sharpe),
                    },
                    {
                        "metric": "VaR(95%)",
                        "value": round(var95, 2),
                        "judge": self._risk_comment("var95", var95),
                    },
                ]
            },
            "investment_advice": advice,
            "focus_points": focus_points,
        }

    def _fetch_nav_remote(
        self, code: str, start_date: str, end_date: str
    ) -> pd.DataFrame:
        """从 EastMoney pingzhongdata 拉取单基金全历史净值并按区间过滤。"""
        import json
        import re
        import requests

        url = f"https://fund.eastmoney.com/pingzhongdata/{code}.js?v=20260402120000"
        try:
            txt = requests.get(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Referer": "https://fund.eastmoney.com/",
                },
                timeout=30,
            ).text
        except Exception:
            return pd.DataFrame()

        m_name = re.search(r'fS_name\s*=\s*"(.*?)";', txt)
        fund_name = m_name.group(1) if m_name else code

        m_net = re.search(r"Data_netWorthTrend\s*=\s*(\[.*?\]);", txt, re.S)
        if not m_net:
            return pd.DataFrame()
        try:
            net_arr = json.loads(m_net.group(1))
        except Exception:
            return pd.DataFrame()

        accum_map: dict[int, float] = {}
        m_acc = re.search(r"Data_ACWorthTrend\s*=\s*(\[.*?\]);", txt, re.S)
        if m_acc:
            try:
                acc_arr = json.loads(m_acc.group(1))
                for pair in acc_arr:
                    if isinstance(pair, list) and len(pair) >= 2:
                        accum_map[int(pair[0])] = float(pair[1])
            except Exception:
                accum_map = {}

        s = pd.to_datetime(start_date)
        e = pd.to_datetime(end_date)
        rows: list[dict] = []
        for item in net_arr:
            try:
                ts = int(item.get("x"))
                dt = pd.to_datetime(ts, unit="ms")
                if dt < s or dt > e:
                    continue
                unit_nav = float(item.get("y"))
                daily_ret = pd.to_numeric(item.get("equityReturn"), errors="coerce")
                rows.append(
                    {
                        "fund_code": code,
                        "fund_name": fund_name,
                        "fund_type": None,
                        "nav_date": dt,
                        "unit_nav": unit_nav,
                        "accum_nav": accum_map.get(ts),
                        "daily_return": daily_ret,
                    }
                )
            except Exception:
                continue

        if not rows:
            return pd.DataFrame()

        out = pd.DataFrame(rows).sort_values("nav_date")

        # 若库内有 fund_type，补上以便同类收益计算。
        info = self._safe_query_df(
            "SELECT fund_type FROM fund_info WHERE fund_code=:code LIMIT 1",
            {"code": code},
        )
        if not info.empty and pd.notna(info.iloc[0].get("fund_type")):
            out["fund_type"] = str(info.iloc[0].get("fund_type"))
        return out

    def build_single_fund_report(
        self,
        code: str,
        start_date: str | None = None,
        end_date: str | None = None,
        weights: ScoreWeights | None = None,
    ) -> dict:
        """生成单基金分析报告（结构化数据，已修复收益/风险计算问题）"""
        analysis = self.analyze(
            code=code, start_date=start_date, end_date=end_date, weights=weights
        )
        if not analysis:
            return {}

        nav = self._load_nav(code, analysis["start_date"], analysis["end_date"])
        if nav.empty:
            return {}

        nav = nav.sort_values("nav_date")
        unit_nav = pd.to_numeric(nav["unit_nav"], errors="coerce").dropna()
        if unit_nav.empty:
            return {}

        # ======================
        # ✅ 1. 日收益统一为“小数”
        # ======================
        daily_pct = pd.to_numeric(nav["daily_return"], errors="coerce").dropna()

        if daily_pct.empty:
            daily_pct = unit_nav.pct_change().fillna(0.0)
        else:
            # 如果是百分数（如 -0.07），转为小数（-0.0007）
            if daily_pct.abs().mean() > 0.5:
                daily_pct = daily_pct / 100

        # ======================
        # ✅ 2. 收益重新计算（统一口径）
        # ======================
        cumulative_return = float(unit_nav.iloc[-1] / unit_nav.iloc[0] - 1)

        days = len(unit_nav)
        years = days / 252 if days > 0 else 1

        annual_return = float((1 + cumulative_return) ** (1 / years) - 1)

        daily_avg_return = float(daily_pct.mean())

        # ======================
        # ✅ 3. 收益分解（统一累计收益口径）
        # ======================
        peer_annual_return = (
            float(analysis["metrics"].get("peer_avg_annual_return", 0.0)) / 100
        )

        peer_cum_return = (1 + peer_annual_return) ** years - 1

        excess_return = cumulative_return - peer_cum_return

        timing_return = excess_return * 0.4
        stock_selection_return = excess_return * 0.6

        # ======================
        # ✅ 4. 风险指标（统一单位）
        # ======================
        annual_vol = float(analysis["metrics"].get("annual_vol", 0.0)) / 100

        max_drawdown = -abs(float(analysis["metrics"].get("max_drawdown", 0.0)) / 100)

        sharpe = float(analysis["metrics"].get("sharpe", 0.0))

        var95 = float(daily_pct.quantile(0.05))

        # ======================
        # ✅ 5. 投资建议
        # ======================
        recommendation = str(analysis.get("recommendation", "中性持有"))
        alerts = analysis.get("alerts", [])

        advice = f"基于以上分析，建议{recommendation}。"
        if alerts:
            advice += " 重点关注：" + "；".join(alerts)

        # ======================
        # ✅ 6. 输出（统一转%）
        # ======================
        return {
            "basic_info": {
                "fund_code": analysis["fund_code"],
                "fund_name": analysis["fund_name"],
                "start_date": analysis["start_date"],
                "end_date": analysis["end_date"],
            },
            "return_analysis": {
                "performance": {
                    "cumulative_return": round(cumulative_return * 100, 2),
                    "annual_return": round(annual_return * 100, 2),
                    "daily_avg_return": round(daily_avg_return * 100, 4),
                },
                "decomposition": [
                    {
                        "source": "市场收益",
                        "contribution": round(peer_cum_return * 100, 2),
                        "description": "同类基金平均收益（近似被动收益）",
                    },
                    {
                        "source": "超额收益",
                        "contribution": round(excess_return * 100, 2),
                        "description": "相对同类平均收益的主动收益",
                    },
                    {
                        "source": "择时收益",
                        "contribution": round(timing_return * 100, 2),
                        "description": "按超额收益口径估算的择时贡献",
                    },
                    {
                        "source": "选股收益",
                        "contribution": round(stock_selection_return * 100, 2),
                        "description": "按超额收益口径估算的选股贡献",
                    },
                ],
            },
            "risk_analysis": {
                "metrics": [
                    {
                        "metric": "年化波动率",
                        "value": round(annual_vol * 100, 2),
                        "judge": self._risk_comment("annual_volatility", annual_vol),
                    },
                    {
                        "metric": "最大回撤",
                        "value": round(max_drawdown * 100, 2),
                        "judge": self._risk_comment("max_drawdown", max_drawdown),
                    },
                    {
                        "metric": "夏普比率",
                        "value": round(sharpe, 2),
                        "judge": self._risk_comment("sharpe", sharpe),
                    },
                    {
                        "metric": "VaR(95%)",
                        "value": round(var95 * 100, 2),
                        "judge": self._risk_comment("var95", var95),
                    },
                ]
            },
            "investment_advice": advice,
            "meta": {
                "risk_level": analysis.get("risk_level"),
                "overall_score": analysis.get("overall_score"),
                "analysis_date": analysis.get("analysis_date"),
            },
        }

    def _normalize_returns(self, unit_nav: pd.Series, daily_return: pd.Series):
        """统一日收益（彻底防止单位错乱）"""
        real_daily = unit_nav.pct_change().fillna(0.0)

        if daily_return is None or daily_return.dropna().empty:
            return real_daily

        daily_return = daily_return.copy()

        # 如果是百分数（如 -0.07），转小数
        if daily_return.abs().mean() > 0.5:
            daily_return = daily_return / 100

        # 如果和真实收益偏差太大 → 用真实收益
        diff = (daily_return - real_daily).abs().mean()
        if diff > 0.02:
            return real_daily

        return daily_return

    def _risk_comment(self, metric, value):
        """修复风险评价标准"""
        if metric == "annual_volatility":
            if value < 0.15:
                return "较低"
            elif value < 0.25:
                return "中等"
            else:
                return "较高"

        if metric == "max_drawdown":
            if value > -0.1:
                return "优秀"
            elif value > -0.2:
                return "良好"
            else:
                return "较高"

        if metric == "sharpe":
            if value > 1:
                return "优秀"
            elif value > 0:
                return "正常"
            else:
                return "偏弱"

        if metric == "var95":
            if value > -0.015:
                return "较低"
            elif value > -0.03:
                return "中等"
            else:
                return "较高"

        return ""

    def build_single_fund_report(
        self,
        code: str,
        start_date: str | None = None,
        end_date: str | None = None,
        weights: ScoreWeights | None = None,
    ) -> dict:
        """生成单基金分析报告（结构化数据，已修复收益/风险计算问题）"""
        analysis = self.analyze(code=code, start_date=start_date, end_date=end_date, weights=weights)
        if not analysis:
            return {}

        nav = self._load_nav(code, analysis["start_date"], analysis["end_date"])
        if nav.empty:
            return {}

        nav = nav.sort_values("nav_date")
        unit_nav = pd.to_numeric(nav["unit_nav"], errors="coerce").dropna()
        if unit_nav.empty:
            return {}

        # 1) 日收益统一为小数（自动检测单位并校验偏差）
        raw_daily = pd.to_numeric(nav["daily_return"], errors="coerce")
        daily_pct = self._normalize_returns(unit_nav, raw_daily)

        # 2) 收益重新计算（统一口径）
        cumulative_return = float(unit_nav.iloc[-1] / unit_nav.iloc[0] - 1)
        days = len(unit_nav)
        years = days / 252 if days > 0 else 1
        annual_return = float((1 + cumulative_return) ** (1 / years) - 1)
        daily_avg_return = float(daily_pct.mean())

        # 3) 收益分解（统一累计收益口径）
        market_annual_return = (
            float(
                analysis["metrics"].get(
                    "market_annual_return",
                    analysis["metrics"].get("peer_avg_annual_return", 0.0),
                )
            )
            / 100
        )
        market_cum_return = (1 + market_annual_return) ** years - 1
        excess_return = cumulative_return - market_cum_return
        timing_return = excess_return * 0.4
        stock_selection_return = excess_return * 0.6

        # 4) 风险指标（统一单位）
        annual_vol = float(analysis["metrics"].get("annual_vol", 0.0)) / 100
        max_drawdown = -abs(float(analysis["metrics"].get("max_drawdown", 0.0)) / 100)
        sharpe = float(analysis["metrics"].get("sharpe", 0.0))
        var95 = float(daily_pct.quantile(0.05))

        # 5) 投资建议
        recommendation = str(analysis.get("recommendation", "中性持有"))
        alerts = analysis.get("alerts", [])
        advice = f"基于以上分析，建议{recommendation}。"
        if alerts:
            advice += " 重点关注：" + "；".join(alerts)

        # 6) 输出（统一转 %）
        return {
            "basic_info": {
                "fund_code": analysis["fund_code"],
                "fund_name": analysis["fund_name"],
                "start_date": analysis["start_date"],
                "end_date": analysis["end_date"],
            },
            "return_analysis": {
                "performance": {
                    "cumulative_return": round(cumulative_return * 100, 2),
                    "annual_return": round(annual_return * 100, 2),
                    "daily_avg_return": round(daily_avg_return * 100, 4),
                },
                "decomposition": [
                    {
                        "source": "市场收益",
                        "contribution": round(peer_cum_return * 100, 2),
                        "description": "同类基金平均收益（近似被动收益）",
                    },
                    {
                        "source": "超额收益",
                        "contribution": round(excess_return * 100, 2),
                        "description": "相对同类平均收益的主动收益",
                    },
                    {
                        "source": "择时收益",
                        "contribution": round(timing_return * 100, 2),
                        "description": "按超额收益口径估算的择时贡献",
                    },
                    {
                        "source": "选股收益",
                        "contribution": round(stock_selection_return * 100, 2),
                        "description": "按超额收益口径估算的选股贡献",
                    },
                ],
            },
            "risk_analysis": {
                "metrics": [
                    {
                        "metric": "年化波动率",
                        "value": round(annual_vol * 100, 2),
                        "judge": self._risk_comment("annual_volatility", annual_vol),
                    },
                    {
                        "metric": "最大回撤",
                        "value": round(max_drawdown * 100, 2),
                        "judge": self._risk_comment("max_drawdown", max_drawdown),
                    },
                    {
                        "metric": "夏普比率",
                        "value": round(sharpe, 2),
                        "judge": self._risk_comment("sharpe", sharpe),
                    },
                    {
                        "metric": "VaR(95%)",
                        "value": round(var95 * 100, 2),
                        "judge": self._risk_comment("var95", var95),
                    },
                ]
            },
            "investment_advice": advice,
            "meta": {
                "risk_level": analysis.get("risk_level"),
                "overall_score": analysis.get("overall_score"),
                "analysis_date": analysis.get("analysis_date"),
            },
        }

    def _score_fund(self, cumulative_return, annual_return, excess_return, sharpe, max_drawdown):
        """基金评分模型（核心算法）"""
        score = 50  # 基础分

        # 1) 收益能力（30分）
        if annual_return > 0.15:
            score += 30
        elif annual_return > 0.08:
            score += 20
        elif annual_return > 0:
            score += 10
        else:
            score -= 10

        # 2) 超额收益（20分）
        if excess_return > 0.1:
            score += 20
        elif excess_return > 0:
            score += 10
        elif excess_return < -0.1:
            score -= 15
        else:
            score -= 5

        # 3) 风险收益比（20分）
        if sharpe > 1:
            score += 20
        elif sharpe > 0.5:
            score += 10
        elif sharpe < 0:
            score -= 10

        # 4) 回撤控制（15分）
        if max_drawdown > -0.1:
            score += 15
        elif max_drawdown > -0.2:
            score += 10
        elif max_drawdown < -0.3:
            score -= 10

        # 5) 稳定性（15分）
        if cumulative_return > 0:
            score += 10
        else:
            score -= 5

        return max(0, min(100, score))

    def _grade_fund(self, score):
        """评分 → 等级 + 建议"""
        if score >= 80:
            return "A", "优质基金，可作为核心持仓"
        elif score >= 65:
            return "B", "中上水平，可继续持有"
        elif score >= 50:
            return "C", "表现一般，建议观察"
        else:
            return "D", "表现较差，建议考虑换基"

    def build_single_fund_report(
        self,
        code: str,
        start_date: str | None = None,
        end_date: str | None = None,
        weights: ScoreWeights | None = None,
    ) -> dict:
        """生成单基金分析报告（结构化数据，含评分/等级/风险提示/换基建议）。"""
        analysis = self.analyze(code=code, start_date=start_date, end_date=end_date, weights=weights)
        if not analysis:
            return {}

        nav = self._load_nav(code, analysis["start_date"], analysis["end_date"])
        if nav.empty:
            return {}

        nav = nav.sort_values("nav_date")
        unit_nav = pd.to_numeric(nav["unit_nav"], errors="coerce").dropna()
        if unit_nav.empty:
            return {}

        raw_daily = pd.to_numeric(nav["daily_return"], errors="coerce")
        daily_pct = self._normalize_returns(unit_nav, raw_daily)

        cumulative_return = float(unit_nav.iloc[-1] / unit_nav.iloc[0] - 1)
        days = len(unit_nav)
        years = days / 252 if days > 0 else 1
        annual_return = float((1 + cumulative_return) ** (1 / years) - 1)
        daily_avg_return = float(daily_pct.mean())

        market_annual_return = (
            float(
                analysis["metrics"].get(
                    "market_annual_return",
                    analysis["metrics"].get("peer_avg_annual_return", 0.0),
                )
            )
            / 100
        )
        market_cum_return = (1 + market_annual_return) ** years - 1
        excess_return = cumulative_return - market_cum_return
        timing_return = excess_return * 0.4
        stock_selection_return = excess_return * 0.6

        annual_vol = float(analysis["metrics"].get("annual_vol", 0.0)) / 100
        max_drawdown = -abs(float(analysis["metrics"].get("max_drawdown", 0.0)) / 100)
        sharpe = float(analysis["metrics"].get("sharpe", 0.0))
        var95 = float(daily_pct.quantile(0.05))

        score = self._score_fund(cumulative_return, annual_return, excess_return, sharpe, max_drawdown)
        grade, grade_advice = self._grade_fund(score)

        risk_tips: list[str] = []
        if sharpe < 0:
            risk_tips.append("夏普比率为负，风险收益比偏低")
        if excess_return < 0:
            risk_tips.append("超额收益为负，基金跑输同类")
        if max_drawdown <= -0.3:
            risk_tips.append("最大回撤较大，净值修复周期可能较长")
        if timing_return < 0 and stock_selection_return < 0:
            risk_tips.append("择时与选股贡献均为负，需关注管理有效性")
        if not risk_tips:
            risk_tips.append("当前未触发高优先级风险提示")

        suggest_switch = grade == "D" or (excess_return < -0.1 and sharpe < 0)
        recommendation = str(analysis.get("recommendation", "中性持有"))
        advice = f"基于以上分析，建议{recommendation}。{grade_advice}"

        return {
            "basic_info": {
                "fund_code": analysis["fund_code"],
                "fund_name": analysis["fund_name"],
                "start_date": analysis["start_date"],
                "end_date": analysis["end_date"],
            },
            "return_analysis": {
                "performance": {
                    "cumulative_return": round(cumulative_return * 100, 2),
                    "annual_return": round(annual_return * 100, 2),
                    "daily_avg_return": round(daily_avg_return * 100, 4),
                },
                "decomposition": [
                    {"source": "市场收益", "contribution": round(market_cum_return * 100, 2), "description": "优先使用基准指数收益，缺失时回退同类平均收益"},
                    {"source": "超额收益", "contribution": round(excess_return * 100, 2), "description": "相对同类平均收益的主动收益"},
                    {"source": "择时收益", "contribution": round(timing_return * 100, 2), "description": "按超额收益口径估算的择时贡献"},
                    {"source": "选股收益", "contribution": round(stock_selection_return * 100, 2), "description": "按超额收益口径估算的选股贡献"},
                ],
            },
            "risk_analysis": {
                "metrics": [
                    {"metric": "年化波动率", "value": round(annual_vol * 100, 2), "judge": self._risk_comment("annual_volatility", annual_vol)},
                    {"metric": "最大回撤", "value": round(max_drawdown * 100, 2), "judge": self._risk_comment("max_drawdown", max_drawdown)},
                    {"metric": "夏普比率", "value": round(sharpe, 2), "judge": self._risk_comment("sharpe", sharpe)},
                    {"metric": "VaR(95%)", "value": round(var95 * 100, 2), "judge": self._risk_comment("var95", var95)},
                ]
            },
            "investment_advice": advice,
            "score_summary": {
                "overall_score": int(round(score)),
                "grade": grade,
                "risk_tips": risk_tips,
                "suggest_switch_fund": suggest_switch,
            },
            "meta": {
                "risk_level": analysis.get("risk_level"),
                "overall_score": analysis.get("overall_score"),
                "analysis_date": analysis.get("analysis_date"),
            },
        }
