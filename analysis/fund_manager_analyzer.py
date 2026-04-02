from __future__ import annotations

import pandas as pd

from db import Database


class FundManagerAnalyzer:
    """基金经理区间业绩排名分析。"""

    def __init__(self, db: Database):
        """注入数据库访问对象。"""
        self.db = db

    def ranking(self, start_date: str, end_date: str) -> pd.DataFrame:
        """按区间收益率对经理-基金组合进行排序。"""
        sql = """
        SELECT
            fm.manager_name,
            fm.fund_code,
            fi.fund_name,
            fn_start.unit_nav AS nav_start,
            fn_end.unit_nav AS nav_end,
            (fn_end.unit_nav / fn_start.unit_nav - 1) * 100 AS period_return_pct,
            fm.max_drawdown
        FROM fund_manager fm
        JOIN fund_info fi ON fi.fund_code = fm.fund_code
        JOIN fund_nav fn_start
            ON fn_start.fund_code = fm.fund_code
            AND fn_start.nav_date = (
                SELECT MIN(nav_date) FROM fund_nav
                WHERE fund_code=fm.fund_code AND nav_date>=:start_date
            )
        JOIN fund_nav fn_end
            ON fn_end.fund_code = fm.fund_code
            AND fn_end.nav_date = (
                SELECT MAX(nav_date) FROM fund_nav
                WHERE fund_code=fm.fund_code AND nav_date<=:end_date
            )
        ORDER BY period_return_pct DESC
        """
        return self.db.query_df(sql, {"start_date": start_date, "end_date": end_date})
