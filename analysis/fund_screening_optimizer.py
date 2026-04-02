from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from analysis.fund_market_analyzer import FundMarketAnalyzer
from db import Database


@dataclass
class DynamicWeights:
    """动态权重配置。"""

    ret_weight: float
    risk_weight: float
    stability_weight: float
    regime: str


class FundScreeningOptimizer:
    """基金筛选策略优化器。

    覆盖能力：
    1) 基础筛选（收益相对同类、规模、经理任职、风控阈值）
    2) 分类差异化（稳健/均衡/进取不同阈值）
    3) 市场环境动态调权（风险偏好/中性/风险收缩）
    4) 输出候选池 + 检查清单 + 周期优化建议
    """

    def __init__(self, db: Database):
        """注入数据库访问对象，并复用市场分析器。"""
        self.db = db
        self.market = FundMarketAnalyzer(db)

    @staticmethod
    def _score_linear(value: float, good: float, bad: float, higher_better: bool = True) -> float:
        """线性打分函数，把指标映射到 0-100。"""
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
    def _classify_profile(fund_type: str | None) -> str:
        """把基金类型映射到风险画像。"""
        t = str(fund_type or "")
        if "货币" in t or "债券" in t:
            return "稳健"
        if "指数" in t or "股票" in t or "QDII" in t:
            return "进取"
        return "均衡"

    @staticmethod
    def _profile_threshold(profile: str) -> dict[str, float]:
        """按风险画像给出回撤/波动阈值。"""
        if profile == "稳健":
            return {"max_drawdown": 8.0, "annual_vol": 10.0}
        if profile == "进取":
            return {"max_drawdown": 30.0, "annual_vol": 45.0}
        return {"max_drawdown": 18.0, "annual_vol": 25.0}

    def _load_recent_nav(self, lookback_days: int) -> pd.DataFrame:
        """加载最近窗口内净值数据。"""
        sql_dates = """
        SELECT DISTINCT nav_date
        FROM fund_nav
        ORDER BY nav_date DESC
        LIMIT :n
        """
        d = self.db.query_df(sql_dates, {"n": max(lookback_days, 10)})
        if d.empty:
            return pd.DataFrame()

        dates = pd.to_datetime(d["nav_date"]).sort_values()
        sql_nav = """
        SELECT fn.fund_code, fi.fund_name, fi.fund_type, fn.nav_date, fn.unit_nav, fn.daily_return
        FROM fund_nav fn
        JOIN fund_info fi ON fi.fund_code=fn.fund_code
        WHERE fn.nav_date BETWEEN :start_date AND :end_date
        """
        df = self.db.query_df(
            sql_nav,
            {"start_date": dates.iloc[0].strftime("%Y-%m-%d"), "end_date": dates.iloc[-1].strftime("%Y-%m-%d")},
        )
        if df.empty:
            return df
        df["nav_date"] = pd.to_datetime(df["nav_date"])
        df["unit_nav"] = pd.to_numeric(df["unit_nav"], errors="coerce")
        df["daily_return"] = pd.to_numeric(df["daily_return"], errors="coerce")
        df = df.dropna(subset=["unit_nav"]).sort_values(["fund_code", "nav_date"])
        fill_ret = df.groupby("fund_code")["unit_nav"].pct_change() * 100
        df["daily_return"] = df["daily_return"].where(df["daily_return"].notna(), fill_ret)
        return df

    def _calc_metrics(self, nav_df: pd.DataFrame) -> pd.DataFrame:
        """把时序净值转成筛选所需横截面指标。"""
        recs: list[dict] = []
        for code, g in nav_df.groupby("fund_code"):
            g = g.sort_values("nav_date")
            if len(g) < 8:
                continue
            start_nav = float(g["unit_nav"].iloc[0])
            end_nav = float(g["unit_nav"].iloc[-1])
            if start_nav <= 0 or end_nav <= 0:
                continue

            rets = g["unit_nav"].pct_change().fillna(0.0)
            days = max((g["nav_date"].iloc[-1] - g["nav_date"].iloc[0]).days, 1)
            total_ret = end_nav / start_nav - 1
            annual_return = ((1 + total_ret) ** (365 / days) - 1) * 100
            annual_return = float(min(300.0, max(-100.0, annual_return)))
            annual_vol = float(rets.std() * (252 ** 0.5) * 100)
            drawdown = g["unit_nav"] / g["unit_nav"].cummax() - 1
            max_drawdown = float(abs(drawdown.min()) * 100)
            neg = rets.where(rets < 0, 0.0)
            downside_risk = float((neg.pow(2).mean() ** 0.5) * (252 ** 0.5) * 100)
            win_ratio = float((g["daily_return"] > 0).mean())
            rolling_vol = rets.rolling(10).std().dropna()
            style_cv = float(rolling_vol.std() / rolling_vol.mean()) if (not rolling_vol.empty and rolling_vol.mean() != 0) else 1.0

            recs.append(
                {
                    "fund_code": code,
                    "fund_name": g["fund_name"].iloc[0],
                    "fund_type": g["fund_type"].iloc[0],
                    "obs_days": len(g),
                    "annual_return": annual_return,
                    "annual_vol": annual_vol,
                    "max_drawdown": max_drawdown,
                    "downside_risk": downside_risk,
                    "win_ratio": win_ratio,
                    "style_cv": style_cv,
                    "nav_end_date": g["nav_date"].iloc[-1],
                }
            )
        return pd.DataFrame(recs)

    def _load_latest_scale(self) -> pd.DataFrame:
        """读取最新规模快照，并估算规模(亿元)。"""
        sql = """
        SELECT s.fund_code, s.latest_total_shares, s.unit_nav
        FROM fund_scale_snapshot s
        JOIN (
            SELECT fund_code, MAX(stat_date) AS max_date
            FROM fund_scale_snapshot
            GROUP BY fund_code
        ) t ON s.fund_code=t.fund_code AND s.stat_date=t.max_date
        """
        try:
            df = self.db.query_df(sql)
        except Exception:
            return pd.DataFrame(columns=["fund_code", "fund_size_100m"])
        if df.empty:
            return pd.DataFrame(columns=["fund_code", "fund_size_100m"])
        df["latest_total_shares"] = pd.to_numeric(df["latest_total_shares"], errors="coerce")
        df["unit_nav"] = pd.to_numeric(df["unit_nav"], errors="coerce")
        # 规模估算(亿元)=份额*净值/1e8
        df["fund_size_100m"] = (df["latest_total_shares"] * df["unit_nav"]) / 1e8
        return df[["fund_code", "fund_size_100m"]]

    def _load_manager_tenure(self) -> pd.DataFrame:
        """读取经理任职起始时间，输出每只基金当前主经理起始日。"""
        sql = """
        SELECT fund_code, manager_name, start_date, end_date
        FROM fund_manager
        """
        try:
            df = self.db.query_df(sql)
        except Exception:
            return pd.DataFrame(columns=["fund_code", "manager_start"])
        if df.empty:
            return pd.DataFrame(columns=["fund_code", "manager_start"])

        df["start_date"] = pd.to_datetime(df["start_date"], errors="coerce")
        df["end_date"] = pd.to_datetime(df["end_date"], errors="coerce")
        # 过滤占位日期（例如 1900-01-01）
        df = df[df["start_date"] >= pd.Timestamp("1950-01-01")]
        if df.empty:
            return pd.DataFrame(columns=["fund_code", "manager_start"])

        recs = []
        for code, g in df.groupby("fund_code"):
            active = g[g["end_date"].isna()]
            manager_start = active["start_date"].min() if not active.empty else g["start_date"].max()
            recs.append({"fund_code": code, "manager_start": manager_start})
        return pd.DataFrame(recs)

    def _dynamic_weights(self) -> DynamicWeights:
        """根据最近情绪和真实申赎自动调权。"""
        sent = self.market.recent_sentiment_stats(days=5)
        market = self.market.true_market_flow_stats(periods=1)
        sent_score = float(sent["sentiment_score"].tail(3).mean()) if not sent.empty else 50.0
        net_sub = float(market["net_subscribe"].iloc[-1]) if not market.empty else 0.0
        if sent_score >= 60 and net_sub >= 0:
            return DynamicWeights(0.50, 0.25, 0.25, "风险偏好")
        if sent_score <= 40 or net_sub < 0:
            return DynamicWeights(0.25, 0.50, 0.25, "风险收缩")
        return DynamicWeights(0.40, 0.35, 0.25, "中性平衡")

    def _build_checklist(self, regime: str) -> pd.DataFrame:
        """输出可执行检查清单。"""
        rows = [
            {"priority": "P0", "item": "收益相对基准", "rule": "年化收益 > 同类平均收益", "status": "必选", "frequency": "每次筛选"},
            {"priority": "P0", "item": "规模过滤", "rule": "基金规模在2-200亿元", "status": "必选", "frequency": "每次筛选"},
            {"priority": "P0", "item": "经理稳定性", "rule": "基金经理任职 >= 2年", "status": "必选", "frequency": "每次筛选"},
            {"priority": "P1", "item": "分类风控阈值", "rule": "按基金类型应用回撤和波动阈值", "status": "必选", "frequency": "每次筛选"},
            {"priority": "P2", "item": "市场环境动态调权", "rule": f"当前环境={regime}", "status": "建议", "frequency": "每周"},
            {"priority": "P3", "item": "人工复核", "rule": "核查公告、经理变更、限购状态", "status": "建议", "frequency": "每月"},
        ]
        return pd.DataFrame(rows)

    @staticmethod
    def _build_optimization_advice() -> pd.DataFrame:
        """输出周期性优化建议。"""
        rows = [
            {"cycle": "每周", "action": "重跑筛选并记录Top池变化，复盘新入围/剔除原因"},
            {"cycle": "每月", "action": "重估分类阈值与规模上下限，校准策略灵敏度"},
            {"cycle": "每季度", "action": "复盘动态权重效果，更新收益/风险/稳定性占比"},
            {"cycle": "每半年", "action": "执行滚动回测，验证收益回撤比和命中率"},
        ]
        return pd.DataFrame(rows)

    def run(self, lookback_days: int = 60, top: int = 20) -> dict[str, pd.DataFrame | dict]:
        """执行筛选并返回候选池、摘要、检查清单与优化建议。"""
        nav = self._load_recent_nav(lookback_days=lookback_days)
        if nav.empty:
            return {
                "summary": {"regime": "未知", "weights": DynamicWeights(0.4, 0.35, 0.25, "未知"), "candidate_count": 0},
                "candidates": pd.DataFrame(),
                "checklist": self._build_checklist("未知"),
                "advice": self._build_optimization_advice(),
            }

        metrics = self._calc_metrics(nav)
        if metrics.empty:
            return {
                "summary": {"regime": "未知", "weights": DynamicWeights(0.4, 0.35, 0.25, "未知"), "candidate_count": 0},
                "candidates": pd.DataFrame(),
                "checklist": self._build_checklist("未知"),
                "advice": self._build_optimization_advice(),
            }

        metrics = metrics.merge(self._load_latest_scale(), on="fund_code", how="left")
        metrics = metrics.merge(self._load_manager_tenure(), on="fund_code", how="left")
        metrics["manager_tenure_years"] = (
            (pd.to_datetime(metrics["nav_end_date"]) - pd.to_datetime(metrics["manager_start"])).dt.days / 365.0
        ).fillna(0.0)

        metrics["profile"] = metrics["fund_type"].apply(self._classify_profile)
        type_avg = metrics.groupby("fund_type")["annual_return"].mean().to_dict()
        weights = self._dynamic_weights()

        rows: list[dict] = []
        for _, r in metrics.iterrows():
            th = self._profile_threshold(r["profile"])
            peer_avg = float(type_avg.get(r["fund_type"], r["annual_return"]))
            excess = float(r["annual_return"] - peer_avg)
            size_ok = pd.notna(r["fund_size_100m"]) and (2.0 <= float(r["fund_size_100m"]) <= 200.0)
            tenure_ok = float(r["manager_tenure_years"]) >= 2.0

            pass_base = (
                r["obs_days"] >= 8
                and float(r["annual_return"]) > peer_avg
                and size_ok
                and tenure_ok
                and float(r["max_drawdown"]) <= th["max_drawdown"]
                and float(r["annual_vol"]) <= th["annual_vol"]
            )

            return_score = (
                0.55 * self._score_linear(excess, good=12, bad=-12, higher_better=True)
                + 0.25 * (float(r["win_ratio"]) * 100)
                + 0.20 * self._score_linear(float(r["annual_return"]), good=25, bad=-15, higher_better=True)
            )
            risk_score = (
                0.40 * self._score_linear(float(r["max_drawdown"]), good=5, bad=35, higher_better=False)
                + 0.35 * self._score_linear(float(r["annual_vol"]), good=8, bad=45, higher_better=False)
                + 0.25 * self._score_linear(float(r["downside_risk"]), good=5, bad=30, higher_better=False)
            )
            stability_score = (
                0.40 * (float(r["win_ratio"]) * 100)
                + 0.30 * self._score_linear(float(r["style_cv"]), good=0.25, bad=1.2, higher_better=False)
                + 0.30 * self._score_linear(float(r["manager_tenure_years"]), good=5, bad=0.5, higher_better=True)
            )
            final_score = (
                weights.ret_weight * return_score
                + weights.risk_weight * risk_score
                + weights.stability_weight * stability_score
            )
            priority = "P1" if pass_base and final_score >= 70 else ("P2" if pass_base and final_score >= 55 else "P3")

            rows.append(
                {
                    "priority": priority,
                    "fund_code": r["fund_code"],
                    "fund_name": r["fund_name"],
                    "fund_type": r["fund_type"],
                    "profile": r["profile"],
                    "pass_base_filter": int(pass_base),
                    "strategy_score": round(final_score, 2),
                    "return_score": round(return_score, 2),
                    "risk_score": round(risk_score, 2),
                    "stability_score": round(stability_score, 2),
                    "annual_return": round(float(r["annual_return"]), 3),
                    "peer_avg_return": round(peer_avg, 3),
                    "excess_return": round(excess, 3),
                    "fund_size_100m": round(float(r["fund_size_100m"]), 3) if pd.notna(r["fund_size_100m"]) else None,
                    "manager_tenure_years": round(float(r["manager_tenure_years"]), 2),
                    "max_drawdown": round(float(r["max_drawdown"]), 3),
                    "annual_vol": round(float(r["annual_vol"]), 3),
                    "obs_days": int(r["obs_days"]),
                }
            )

        candidates = pd.DataFrame(rows)
        if candidates.empty:
            candidates = pd.DataFrame(
                columns=[
                    "priority",
                    "fund_code",
                    "fund_name",
                    "fund_type",
                    "profile",
                    "pass_base_filter",
                    "strategy_score",
                ]
            )
        else:
            candidates = candidates.sort_values(["priority", "strategy_score"], ascending=[True, False]).head(top)

        return {
            "summary": {
                "regime": weights.regime,
                "weights": weights,
                "candidate_count": int((candidates["pass_base_filter"] == 1).sum()) if "pass_base_filter" in candidates else 0,
            },
            "candidates": candidates,
            "checklist": self._build_checklist(weights.regime),
            "advice": self._build_optimization_advice(),
        }
