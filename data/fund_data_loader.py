from __future__ import annotations

from pathlib import Path

import pandas as pd
from sqlalchemy import text

from db import Database


class FundDataLoader:
    """CSV 导入器：把外部基金数据写入数据库。"""

    def __init__(self, db: Database):
        """注入数据库访问对象。"""
        self.db = db

    def load_fund_info_csv(self, csv_path: str) -> int:
        """导入基金基础信息 CSV。"""
        df = pd.read_csv(csv_path)
        needed = ["fund_code", "fund_name"]
        self._check_cols(df, needed, csv_path)
        records = df.where(pd.notnull(df), None).to_dict(orient="records")
        sql = text(
            """
            INSERT INTO fund_info
            (fund_code, fund_name, fund_type, setup_date, risk_level, benchmark, management_company, custodian)
            VALUES
            (:fund_code, :fund_name, :fund_type, :setup_date, :risk_level, :benchmark, :management_company, :custodian)
            ON DUPLICATE KEY UPDATE
            fund_name=VALUES(fund_name),
            fund_type=VALUES(fund_type),
            setup_date=VALUES(setup_date),
            risk_level=VALUES(risk_level),
            benchmark=VALUES(benchmark),
            management_company=VALUES(management_company),
            custodian=VALUES(custodian),
            updated_at=CURRENT_TIMESTAMP
            """
        )
        with self.db.engine.begin() as conn:
            conn.execute(sql, records)
        return len(records)

    def load_fund_nav_csv(self, csv_path: str) -> int:
        """导入基金净值 CSV。"""
        df = pd.read_csv(csv_path)
        needed = ["fund_code", "nav_date", "unit_nav"]
        self._check_cols(df, needed, csv_path)
        records = df.where(pd.notnull(df), None).to_dict(orient="records")
        sql = text(
            """
            INSERT INTO fund_nav
            (fund_code, nav_date, unit_nav, accum_nav, daily_return)
            VALUES
            (:fund_code, :nav_date, :unit_nav, :accum_nav, :daily_return)
            ON DUPLICATE KEY UPDATE
            unit_nav=VALUES(unit_nav),
            accum_nav=VALUES(accum_nav),
            daily_return=VALUES(daily_return),
            updated_at=CURRENT_TIMESTAMP
            """
        )
        with self.db.engine.begin() as conn:
            conn.execute(sql, records)
        return len(records)

    def load_fund_holding_csv(self, csv_path: str) -> int:
        """导入基金持仓 CSV。"""
        df = pd.read_csv(csv_path)
        needed = ["fund_code", "report_period", "stock_code"]
        self._check_cols(df, needed, csv_path)
        records = df.where(pd.notnull(df), None).to_dict(orient="records")
        sql = text(
            """
            INSERT INTO fund_holding
            (fund_code, report_period, stock_code, stock_name, shares, market_value, holding_ratio)
            VALUES
            (:fund_code, :report_period, :stock_code, :stock_name, :shares, :market_value, :holding_ratio)
            ON DUPLICATE KEY UPDATE
            stock_name=VALUES(stock_name),
            shares=VALUES(shares),
            market_value=VALUES(market_value),
            holding_ratio=VALUES(holding_ratio),
            updated_at=CURRENT_TIMESTAMP
            """
        )
        with self.db.engine.begin() as conn:
            conn.execute(sql, records)
        return len(records)

    def load_fund_manager_csv(self, csv_path: str) -> int:
        """导入基金经理 CSV。"""
        df = pd.read_csv(csv_path)
        needed = ["fund_code", "manager_name", "start_date"]
        self._check_cols(df, needed, csv_path)
        records = df.where(pd.notnull(df), None).to_dict(orient="records")
        sql = text(
            """
            INSERT INTO fund_manager
            (fund_code, manager_name, start_date, end_date, tenure_return, annual_return, max_drawdown)
            VALUES
            (:fund_code, :manager_name, :start_date, :end_date, :tenure_return, :annual_return, :max_drawdown)
            ON DUPLICATE KEY UPDATE
            end_date=VALUES(end_date),
            tenure_return=VALUES(tenure_return),
            annual_return=VALUES(annual_return),
            max_drawdown=VALUES(max_drawdown),
            updated_at=CURRENT_TIMESTAMP
            """
        )
        with self.db.engine.begin() as conn:
            conn.execute(sql, records)
        return len(records)

    def load_fund_benchmark_index_csv(self, csv_path: str) -> int:
        """导入基金基准指数行情 CSV。"""
        df = pd.read_csv(csv_path)
        needed = ["fund_code", "benchmark_code", "nav_date"]
        self._check_cols(df, needed, csv_path)
        records = df.where(pd.notnull(df), None).to_dict(orient="records")
        sql = text(
            """
            INSERT INTO fund_benchmark_index
            (fund_code, benchmark_code, benchmark_name, nav_date, close_value, daily_return)
            VALUES
            (:fund_code, :benchmark_code, :benchmark_name, :nav_date, :close_value, :daily_return)
            ON DUPLICATE KEY UPDATE
            benchmark_code=VALUES(benchmark_code),
            benchmark_name=VALUES(benchmark_name),
            close_value=VALUES(close_value),
            daily_return=VALUES(daily_return),
            updated_at=CURRENT_TIMESTAMP
            """
        )
        with self.db.engine.begin() as conn:
            conn.execute(sql, records)
        return len(records)

    @staticmethod
    def _check_cols(df: pd.DataFrame, needed: list[str], path: str) -> None:
        """校验 CSV 必需字段。"""
        missing = [c for c in needed if c not in df.columns]
        if missing:
            p = Path(path).name
            raise ValueError(f"{p} 缺少字段: {missing}")
