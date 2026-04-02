from __future__ import annotations

import pandas as pd

from db import Database


class FundHoldingAnalyzer:
    """基金持仓与调仓分析。"""

    def __init__(self, db: Database):
        """注入数据库访问对象。"""
        self.db = db

    def query_holding(self, fund_code: str, report_period: str) -> pd.DataFrame:
        """查询单基金某报告期持仓明细。"""
        sql = """
        SELECT fund_code, report_period, stock_code, stock_name, shares, market_value, holding_ratio
        FROM fund_holding
        WHERE fund_code=:fund_code AND report_period=:report_period
        ORDER BY holding_ratio DESC
        """
        return self.db.query_df(sql, {"fund_code": fund_code, "report_period": report_period})

    def rebalance_changes(self, fund_code: str, period_old: str, period_new: str) -> pd.DataFrame:
        """对比两个报告期，识别新增/剔除/增持/减持。"""
        sql = """
        SELECT
            COALESCE(n.stock_code, o.stock_code) AS stock_code,
            COALESCE(n.stock_name, o.stock_name) AS stock_name,
            o.holding_ratio AS old_ratio,
            n.holding_ratio AS new_ratio
        FROM
            (SELECT * FROM fund_holding WHERE fund_code=:fund_code AND report_period=:period_old) o
        FULL OUTER JOIN
            (SELECT * FROM fund_holding WHERE fund_code=:fund_code AND report_period=:period_new) n
        ON o.stock_code = n.stock_code
        """
        # MySQL 不支持 FULL OUTER JOIN，这里通过 UNION ALL 模拟全量对比。
        sql = """
        SELECT
            t.stock_code,
            t.stock_name,
            t.old_ratio,
            t.new_ratio,
            CASE
                WHEN t.old_ratio IS NULL THEN '新增'
                WHEN t.new_ratio IS NULL THEN '剔除'
                WHEN t.new_ratio > t.old_ratio THEN '增持'
                WHEN t.new_ratio < t.old_ratio THEN '减持'
                ELSE '不变'
            END AS action,
            (COALESCE(t.new_ratio, 0) - COALESCE(t.old_ratio, 0)) AS ratio_change
        FROM (
            SELECT
                n.stock_code,
                n.stock_name,
                o.holding_ratio AS old_ratio,
                n.holding_ratio AS new_ratio
            FROM fund_holding n
            LEFT JOIN fund_holding o
                ON n.fund_code=o.fund_code
                AND o.report_period=:period_old
                AND n.stock_code=o.stock_code
            WHERE n.fund_code=:fund_code
              AND n.report_period=:period_new
            UNION ALL
            SELECT
                o.stock_code,
                o.stock_name,
                o.holding_ratio AS old_ratio,
                NULL AS new_ratio
            FROM fund_holding o
            LEFT JOIN fund_holding n
                ON n.fund_code=o.fund_code
                AND n.report_period=:period_new
                AND n.stock_code=o.stock_code
            WHERE o.fund_code=:fund_code
              AND o.report_period=:period_old
              AND n.stock_code IS NULL
        ) t
        ORDER BY ratio_change DESC
        """
        return self.db.query_df(
            sql,
            {"fund_code": fund_code, "period_old": period_old, "period_new": period_new},
        )
