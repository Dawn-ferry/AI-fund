"""基金数据抓取模块。

这个模块负责“具体抓取与入库动作”，涵盖：
1. 基金基础信息、净值、经理、持仓、规模数据的抓取。
2. 数据清洗、标准化与批量 UPSERT 入库。
3. 重试、并发抓取、增量更新与重复数据清理。
"""

from __future__ import annotations

import math
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from io import StringIO
from typing import Iterable

import akshare as ak
import pandas as pd
import requests
from sqlalchemy import text

from db import Database


class FundFetcher:
    """基金数据抓取与入库服务。

    负责从 AkShare/东财接口抓取基金基础信息、净值、经理、持仓、规模，
    并通过 UPSERT 方式写入本地 MySQL。
    """

    def __init__(self, db: Database):
        """初始化抓取器及网络/批处理参数。"""
        self.db = db
        self.nav_headers = {"Referer": "https://fundf10.eastmoney.com/", "User-Agent": "Mozilla/5.0"}
        self.request_retries = 3
        self.request_timeout = 40
        self.api_retry_wait = 1.5
        self.nav_flush_batch = 5000

    def _ensure_scale_tables(self) -> None:
        """确保规模相关表存在（向后兼容老库结构）。"""
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS fund_scale_market (
                id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
                stat_date DATE NOT NULL,
                fund_count INT NULL,
                period_subscribe DECIMAL(20,2) NULL,
                period_redeem DECIMAL(20,2) NULL,
                end_total_share DECIMAL(20,2) NULL,
                end_net_asset DECIMAL(20,2) NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                UNIQUE KEY uk_fund_scale_market_date (stat_date),
                KEY idx_fund_scale_market_date (stat_date)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """
        )
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS fund_scale_snapshot (
                id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
                fund_code VARCHAR(16) NOT NULL,
                stat_date DATE NOT NULL,
                fund_name VARCHAR(128) NULL,
                unit_nav DECIMAL(16,6) NULL,
                latest_total_shares DECIMAL(24,2) NULL,
                total_raised_scale DECIMAL(24,2) NULL,
                manager_name VARCHAR(64) NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                UNIQUE KEY uk_fund_scale_snapshot (fund_code, stat_date),
                KEY idx_fund_scale_snapshot_date (stat_date),
                CONSTRAINT fk_fund_scale_snapshot_info
                    FOREIGN KEY (fund_code) REFERENCES fund_info(fund_code)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """
        )

    def _ensure_benchmark_table(self) -> None:
        """确保基金基准指数表存在（向后兼容老库结构）。"""
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS fund_benchmark_index (
                id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
                fund_code VARCHAR(16) NOT NULL,
                benchmark_code VARCHAR(32) NOT NULL,
                benchmark_name VARCHAR(128) NULL,
                nav_date DATE NOT NULL,
                close_value DECIMAL(16,6) NULL,
                daily_return DECIMAL(10,4) NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                UNIQUE KEY uk_fund_benchmark_index (fund_code, nav_date),
                KEY idx_benchmark_code_date (benchmark_code, nav_date),
                KEY idx_fund_benchmark_date (fund_code, nav_date),
                CONSTRAINT fk_fund_benchmark_info
                    FOREIGN KEY (fund_code) REFERENCES fund_info(fund_code)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """
        )

    def _retry_call(self, func, *args, retries: int | None = None, name: str = "接口"):
        """通用重试调用封装，失败时抛出包含接口名的错误。"""
        retries = retries or self.request_retries
        last_err = None
        for attempt in range(1, retries + 1):
            try:
                return func(*args)
            except Exception as exc:
                last_err = exc
                if attempt < retries:
                    time.sleep(self.api_retry_wait * attempt)
                    continue
        raise RuntimeError(f"{name}失败: {last_err}")

    def _load_fund_codes_from_db(self, limit: int | None = None) -> list[str]:
        """从库内基金基础表读取代码列表。"""
        sql = "SELECT DISTINCT fund_code FROM fund_info ORDER BY fund_code"
        if limit:
            sql += f" LIMIT {int(limit)}"
        df = self.db.query_df(sql)
        if df.empty:
            return []
        return [str(x).zfill(6) for x in df["fund_code"].tolist() if self._to_str(x)]

    def _load_open_fund_code_set(self) -> set[str]:
        """
        开放式基金日行情列表可作为“有净值数据”的快速白名单。
        这样能减少大量无效净值请求（例如某些特殊代码）。
        """
        df = self._retry_call(ak.fund_open_fund_daily_em, name="开放式基金列表")
        if df is None or df.empty:
            return set()
        code_col = df.columns.tolist()[0]
        return {str(x).zfill(6) for x in df[code_col].tolist() if self._to_str(x)}

    @staticmethod
    def _to_float(v):
        """把原始值安全转换为 float；无效值返回 None。"""
        if v is None or v == "" or (isinstance(v, float) and math.isnan(v)):
            return None
        if isinstance(v, str):
            v = v.strip().replace("%", "")
            if not v:
                return None
        try:
            return float(v)
        except Exception:
            return None

    @staticmethod
    def _to_str(v) -> str | None:
        """把原始值安全转换为字符串；无效值返回 None。"""
        if v is None:
            return None
        s = str(v).strip()
        if not s or s.lower() == "nan":
            return None
        return s

    @staticmethod
    def _to_date_str(v) -> str | None:
        """把日期值标准化为 YYYY-MM-DD。"""
        s = FundFetcher._to_str(v)
        if not s:
            return None
        try:
            dt = pd.to_datetime(s)
        except Exception:
            return None
        if pd.isna(dt):
            return None
        return dt.strftime("%Y-%m-%d")

    @staticmethod
    def _norm_code(v) -> str | None:
        """标准化基金代码为 6 位字符串。"""
        s = FundFetcher._to_str(v)
        if not s:
            return None
        if s.isdigit():
            return s.zfill(6)
        if "." in s and s.split(".")[-1].isdigit():
            return s.split(".")[-1].zfill(6)
        return s

    @staticmethod
    def _norm_index_symbol(v) -> str | None:
        """标准化指数代码到 AkShare 常用形态（优先 6 位数字）。"""
        s = FundFetcher._to_str(v)
        if not s:
            return None
        s = s.strip()
        if "." in s:
            left = s.split(".")[0]
            if left.isdigit():
                return left.zfill(6)
            return left
        if s.lower().startswith(("sh", "sz")) and s[2:].isdigit():
            return s[2:].zfill(6)
        if s.isdigit():
            return s.zfill(6)
        return s

    @staticmethod
    def _to_em_index_symbol(v) -> str | None:
        """转换为东财指数接口常用 symbol，如 sh000300 / sz399001。"""
        s = FundFetcher._to_str(v)
        if not s:
            return None
        s = s.strip().lower()
        if s.startswith(("sh", "sz")) and s[2:].isdigit():
            return s
        core = FundFetcher._norm_index_symbol(s)
        if not core:
            return None
        if core.startswith("399"):
            return f"sz{core}"
        return f"sh{core}"

    @staticmethod
    def _extract_index_code_from_text(v) -> str | None:
        """从业绩基准文本中提取 6 位指数代码。"""
        s = FundFetcher._to_str(v)
        if not s:
            return None
        m = re.search(r"(\d{6})", s)
        if not m:
            return None
        return m.group(1)

    def _fetch_index_hist_df(
        self, benchmark_code: str, start_date: str, end_date: str
    ) -> pd.DataFrame:
        """抓取指数日线并返回标准化后的 DataFrame。"""
        symbol = self._norm_index_symbol(benchmark_code)
        if not symbol:
            return pd.DataFrame()
        s_dt = pd.to_datetime(start_date)
        e_dt = pd.to_datetime(end_date)

        def _std_from_df(df_raw: pd.DataFrame) -> pd.DataFrame:
            if df_raw is None or df_raw.empty:
                return pd.DataFrame()
            col_map = {str(c): c for c in df_raw.columns}
            date_col = col_map.get("日期") or col_map.get("date")
            close_col = col_map.get("收盘") or col_map.get("close")
            pct_col = col_map.get("涨跌幅") or col_map.get("pct_chg")
            if not date_col:
                return pd.DataFrame()

            out = pd.DataFrame()
            out["nav_date"] = pd.to_datetime(df_raw[date_col], errors="coerce")
            if close_col:
                out["close_value"] = df_raw[close_col].map(self._to_float)
            else:
                out["close_value"] = None
            if pct_col:
                out["daily_return"] = df_raw[pct_col].map(self._to_float)
            else:
                out["daily_return"] = None
            out = out.dropna(subset=["nav_date"])
            if out.empty:
                return out
            out = out[(out["nav_date"] >= s_dt) & (out["nav_date"] <= e_dt)]
            out["nav_date"] = out["nav_date"].dt.strftime("%Y-%m-%d")
            return out

        em_symbol = self._to_em_index_symbol(symbol)
        if em_symbol:
            try:
                df1 = self._retry_call(
                    ak.stock_zh_index_daily_em,
                    em_symbol,
                    name=f"指数行情(stock_zh_index_daily_em:{em_symbol})",
                )
                out1 = _std_from_df(df1)
                if not out1.empty:
                    return out1
            except Exception:
                pass

        if em_symbol:
            try:
                df2 = self._retry_call(
                    ak.stock_zh_index_daily,
                    em_symbol,
                    name=f"指数行情(stock_zh_index_daily:{em_symbol})",
                )
                out2 = _std_from_df(df2)
                if not out2.empty:
                    return out2
            except Exception:
                pass

        start_compact = s_dt.strftime("%Y%m%d")
        end_compact = e_dt.strftime("%Y%m%d")
        try:
            df3 = self._retry_call(
                ak.index_zh_a_hist,
                symbol,
                "daily",
                start_compact,
                end_compact,
                name=f"指数行情(index_zh_a_hist:{symbol})",
            )
            return _std_from_df(df3)
        except Exception:
            return pd.DataFrame()

    def _upsert(self, sql: str, records: list[dict], batch_size: int = 1000) -> int:
        """按批执行 UPSERT，返回处理记录数。"""
        if not records:
            return 0
        stmt = text(sql)
        total = 0
        with self.db.engine.begin() as conn:
            for i in range(0, len(records), batch_size):
                batch = records[i : i + batch_size]
                conn.execute(stmt, batch)
                total += len(batch)
        return total

    def _duplicate_extra_count(self, table: str, key_cols: list[str]) -> int:
        """统计某表按唯一键应删的重复“多余行”数量。"""
        cols = ", ".join(key_cols)
        sql = f"""
        SELECT COALESCE(SUM(c - 1), 0) AS dup_cnt
        FROM (
            SELECT COUNT(*) AS c
            FROM {table}
            GROUP BY {cols}
            HAVING COUNT(*) > 1
        ) t
        """
        df = self.db.query_df(sql)
        return int(df.iloc[0]["dup_cnt"]) if not df.empty else 0

    def _delete_duplicate_rows(self, table: str, key_cols: list[str]) -> int:
        """删除重复行，保留每组唯一键最小 id 的记录。"""
        extras = self._duplicate_extra_count(table, key_cols)
        if extras <= 0:
            return 0
        on_clause = " AND ".join([f"a.{c}=b.{c}" for c in key_cols])
        sql = f"""
        DELETE a
        FROM {table} a
        INNER JOIN {table} b
            ON {on_clause}
           AND a.id > b.id
        """
        self.db.execute(sql)
        return extras

    def fix_duplicates(self) -> dict:
        """清理各基金表重复数据并返回清理统计。"""
        self._ensure_scale_tables()
        self._ensure_benchmark_table()
        result = {
            "fund_info_removed": self._delete_duplicate_rows("fund_info", ["fund_code"]),
            "fund_nav_removed": self._delete_duplicate_rows("fund_nav", ["fund_code", "nav_date"]),
            "fund_holding_removed": self._delete_duplicate_rows("fund_holding", ["fund_code", "report_period", "stock_code"]),
            "fund_manager_removed": self._delete_duplicate_rows("fund_manager", ["fund_code", "manager_name", "start_date"]),
            "fund_scale_market_removed": self._delete_duplicate_rows("fund_scale_market", ["stat_date"]),
            "fund_scale_snapshot_removed": self._delete_duplicate_rows("fund_scale_snapshot", ["fund_code", "stat_date"]),
            "fund_benchmark_index_removed": self._delete_duplicate_rows("fund_benchmark_index", ["fund_code", "nav_date"]),
        }
        # 同名基金可能是不同份额(A/C/I等)，默认不做语义删除，避免误删与锁冲突
        result["fund_info_semantic_removed"] = 0
        return result

    def sync_fund_benchmark_index(
        self,
        fund_code: str,
        benchmark_code: str,
        start_date: str,
        end_date: str,
        benchmark_name: str | None = None,
    ) -> int:
        """抓取并入库单只基金对应基准指数日线。"""
        self._ensure_benchmark_table()
        fund = self._norm_code(fund_code)
        if not fund:
            raise ValueError("fund_code 或 benchmark_code 无效")
        hist = self._fetch_index_hist_df(benchmark_code, start_date, end_date)
        if hist.empty:
            return 0

        records: list[dict] = []
        for _, r in hist.iterrows():
            records.append(
                {
                    "fund_code": fund,
                    "benchmark_code": self._to_str(benchmark_code)
                    or self._norm_index_symbol(benchmark_code),
                    "benchmark_name": self._to_str(benchmark_name),
                    "nav_date": r.get("nav_date"),
                    "close_value": self._to_float(r.get("close_value")),
                    "daily_return": self._to_float(r.get("daily_return")),
                }
            )

        sql = """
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
        return self._upsert(sql, records)

    def sync_all_fund_benchmark_index(
        self,
        start_date: str,
        end_date: str,
        limit: int | None = None,
        fallback_benchmark_code: str = "000300",
    ) -> dict:
        """批量抓取全部基金基准指数并入库。"""
        self._ensure_benchmark_table()
        sql = """
        SELECT fund_code, benchmark, fund_name
        FROM fund_info
        ORDER BY fund_code
        """
        if limit:
            sql += f" LIMIT {int(limit)}"
        info = self.db.query_df(sql)
        if info.empty:
            return {
                "fund_count": 0,
                "symbol_count": 0,
                "rows_written": 0,
                "fallback_count": 0,
                "failed_symbols": [],
            }

        resolved: list[dict] = []
        fallback_count = 0
        for _, r in info.iterrows():
            fund_code = self._norm_code(r.get("fund_code"))
            if not fund_code:
                continue
            bench_text = self._to_str(r.get("benchmark"))
            extracted = self._extract_index_code_from_text(bench_text)
            symbol = extracted or self._norm_index_symbol(fallback_benchmark_code)
            if not symbol:
                continue
            if extracted is None:
                fallback_count += 1
            resolved.append(
                {
                    "fund_code": fund_code,
                    "benchmark_code": symbol,
                    "benchmark_name": bench_text,
                }
            )
        if not resolved:
            return {
                "fund_count": 0,
                "symbol_count": 0,
                "rows_written": 0,
                "fallback_count": fallback_count,
                "failed_symbols": [],
            }

        target_df = pd.DataFrame(resolved)
        grouped = target_df.groupby("benchmark_code")
        total_rows = 0
        failed_symbols: list[str] = []

        sql_upsert = """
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

        for symbol, g in grouped:
            try:
                hist = self._fetch_index_hist_df(symbol, start_date, end_date)
            except Exception:
                hist = pd.DataFrame()
            if hist.empty:
                failed_symbols.append(str(symbol))
                continue
            recs: list[dict] = []
            for _, fund_row in g.iterrows():
                for _, idx_row in hist.iterrows():
                    recs.append(
                        {
                            "fund_code": fund_row["fund_code"],
                            "benchmark_code": fund_row["benchmark_code"],
                            "benchmark_name": fund_row["benchmark_name"],
                            "nav_date": idx_row["nav_date"],
                            "close_value": self._to_float(idx_row["close_value"]),
                            "daily_return": self._to_float(idx_row["daily_return"]),
                        }
                    )
            total_rows += self._upsert(sql_upsert, recs)

        return {
            "fund_count": int(target_df["fund_code"].nunique()),
            "symbol_count": int(target_df["benchmark_code"].nunique()),
            "rows_written": int(total_rows),
            "fallback_count": int(fallback_count),
            "failed_symbols": failed_symbols,
        }

    def fetch_fund_info(self, limit: int | None = None) -> pd.DataFrame:
        """抓取基金基础列表（代码、名称、类型）。"""
        df = self._retry_call(ak.fund_name_em, name="基金基础列表")
        # 兼容不同列顺序，仅取前 4 列中的关键字段
        cols = df.columns.tolist()
        code_col = cols[0]
        name_col = cols[2] if len(cols) >= 3 else cols[1]
        type_col = cols[3] if len(cols) >= 4 else None

        out = pd.DataFrame()
        out["fund_code"] = df[code_col].astype(str).str.zfill(6)
        out["fund_name"] = df[name_col].astype(str)
        out["fund_type"] = df[type_col].astype(str) if type_col else None
        out = out.drop_duplicates(subset=["fund_code"], keep="first")
        if limit:
            out = out.head(limit)
        return out

    def sync_fund_info(self, limit: int | None = None) -> tuple[int, list[str]]:
        """同步基金基础信息到数据库，并返回写入条数与代码列表。"""
        try:
            info_df = self.fetch_fund_info(limit=limit)
        except Exception as exc:
            print(f"[警告] 基金基础信息拉取失败: {exc}")
            codes = self._load_fund_codes_from_db(limit=limit)
            if codes:
                print(f"[降级] 使用库内基金代码继续执行，数量: {len(codes)}")
            return 0, codes

        records = []
        for _, r in info_df.iterrows():
            records.append(
                {
                    "fund_code": self._norm_code(r["fund_code"]),
                    "fund_name": self._to_str(r["fund_name"]),
                    "fund_type": self._to_str(r.get("fund_type")),
                    "setup_date": None,
                    "risk_level": None,
                    "benchmark": None,
                    "management_company": None,
                    "custodian": None,
                }
            )

        # 源数据里可能存在重复代码/同名条目，这里先内存去重再入库
        unique_by_code: dict[str, dict] = {}
        for row in records:
            code = row["fund_code"]
            if code:
                unique_by_code[code] = row
        dedup_records = list(unique_by_code.values())

        unique_by_name_type: dict[tuple[str | None, str | None], dict] = {}
        for row in dedup_records:
            key = (row.get("fund_name"), row.get("fund_type"))
            if key not in unique_by_name_type:
                unique_by_name_type[key] = row
        dedup_records = list(unique_by_name_type.values())

        sql = """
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
        cnt = self._upsert(sql, dedup_records)
        return cnt, [r["fund_code"] for r in dedup_records if r["fund_code"]]

    def _query_existing_nav_bounds(self, fund_codes: Iterable[str]) -> dict[str, tuple[date, date]]:
        """查询每只基金已入库净值的最早/最晚日期。"""
        codes = list(set(fund_codes))
        if not codes:
            return {}
        code_list = ",".join([f"'{c}'" for c in codes])
        sql = f"""
        SELECT fund_code, MIN(nav_date) AS min_date, MAX(nav_date) AS max_date
        FROM fund_nav
        WHERE fund_code IN ({code_list})
        GROUP BY fund_code
        """
        df = self.db.query_df(sql)
        if df.empty:
            return {}
        out = {}
        for _, r in df.iterrows():
            if pd.notna(r["min_date"]) and pd.notna(r["max_date"]):
                out[str(r["fund_code"])] = (
                    pd.to_datetime(r["min_date"]).date(),
                    pd.to_datetime(r["max_date"]).date(),
                )
        return out

    def _fetch_nav_from_pingzhongdata(
        self, code: str, start_date: str, end_date: str
    ) -> list[dict]:
        """从 EastMoney pingzhongdata 拉取基金全历史净值并按区间过滤。"""
        import json

        rows: list[dict] = []
        session = requests.Session()
        session.trust_env = False
        ts = int(time.time() * 1000)
        url = f"https://fund.eastmoney.com/pingzhongdata/{code}.js?v={ts}"
        resp = session.get(url, headers=self.nav_headers, timeout=self.request_timeout)
        resp.raise_for_status()
        txt = resp.text

        m_net = re.search(r"Data_netWorthTrend\s*=\s*(\[.*?\]);", txt, re.S)
        if not m_net:
            return rows
        net_arr = json.loads(m_net.group(1))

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
        for item in net_arr:
            try:
                ts_ms = int(item.get("x"))
                dt = pd.to_datetime(ts_ms, unit="ms")
                if dt < s or dt > e:
                    continue
                unit_nav = self._to_float(item.get("y"))
                if unit_nav is None:
                    continue
                daily_ret = self._to_float(item.get("equityReturn"))
                rows.append(
                    {
                        "fund_code": code,
                        "nav_date": dt.strftime("%Y-%m-%d"),
                        "unit_nav": unit_nav,
                        "accum_nav": accum_map.get(ts_ms),
                        "daily_return": daily_ret,
                    }
                )
            except Exception:
                continue
        return rows

    def _fetch_nav_for_code(self, code: str, start_date: str, end_date: str) -> list[dict]:
        """按代码抓取净值区间数据（分页）。"""
        rows: list[dict] = []
        page = 1
        page_size = 200
        total_pages = None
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
            last_err = None
            for attempt in range(1, self.request_retries + 1):
                try:
                    # 先 https，失败回退 http
                    try_urls = ["https://api.fund.eastmoney.com/f10/lsjz", "http://api.fund.eastmoney.com/f10/lsjz"]
                    resp = None
                    for u in try_urls:
                        try:
                            resp = session.get(u, params=params, headers=self.nav_headers, timeout=self.request_timeout)
                            resp.raise_for_status()
                            break
                        except Exception:
                            resp = None
                            continue
                    if resp is None:
                        raise RuntimeError("基金净值接口 https/http 均失败")
                    resp.raise_for_status()
                    payload = resp.json()
                    break
                except Exception as exc:
                    last_err = exc
                    if attempt < self.request_retries:
                        continue
            if payload is None:
                raise RuntimeError(last_err)
            data = payload.get("Data") or {}
            nav_list = data.get("LSJZList") or []
            if not nav_list:
                break

            for item in nav_list:
                nav_date = self._to_str(item.get("FSRQ"))
                unit_nav = self._to_float(item.get("DWJZ"))
                accum_nav = self._to_float(item.get("LJJZ"))
                daily_ret = self._to_float(item.get("JZZZL"))
                if not nav_date or unit_nav is None:
                    continue
                rows.append(
                    {
                        "fund_code": code,
                        "nav_date": nav_date,
                        "unit_nav": unit_nav,
                        "accum_nav": accum_nav,
                        "daily_return": daily_ret,
                    }
                )

            if total_pages is None:
                total_count = int(data.get("TotalCount") or 0)
                total_pages = math.ceil(total_count / page_size) if total_count > 0 else 1

            if page >= total_pages:
                break
            page += 1

        # 东财该接口在部分基金上只返回“最近数据”。若覆盖不足则回退到全历史源。
        req_start = pd.to_datetime(start_date)
        req_end = pd.to_datetime(end_date)
        req_days = max((req_end - req_start).days, 1)
        fallback = False
        if not rows:
            fallback = True
        else:
            tmp = pd.DataFrame(rows)
            got_start = pd.to_datetime(tmp["nav_date"]).min()
            got_end = pd.to_datetime(tmp["nav_date"]).max()
            got_days = max((got_end - got_start).days, 1)
            if (got_start - req_start).days > 10 or got_days < int(req_days * 0.6):
                fallback = True

        if fallback:
            try:
                fallback_rows = self._fetch_nav_from_pingzhongdata(code, start_date, end_date)
                if fallback_rows:
                    return fallback_rows
            except Exception:
                pass
        return rows

    def sync_fund_nav(
        self,
        fund_codes: list[str],
        start_date: str,
        end_date: str,
        workers: int = 8,
    ) -> int:
        """并发同步基金净值（增量更新）。"""
        # 预过滤：仅保留在开放式基金日行情里出现的代码，显著减少无效请求
        open_code_set: set[str] = set()
        try:
            open_code_set = self._load_open_fund_code_set()
        except Exception as exc:
            print(f"[警告] 开放式基金列表拉取失败，继续全量尝试: {exc}")

        raw_count = len(fund_codes)
        if open_code_set:
            fund_codes = [c for c in fund_codes if c in open_code_set]
            skipped = raw_count - len(fund_codes)
            if skipped > 0:
                print(f"[基金净值] 预过滤跳过 {skipped} 只无净值代码")

        existing_bounds = self._query_existing_nav_bounds(fund_codes)
        tasks = []
        for code in fund_codes:
            if code not in existing_bounds:
                tasks.append((code, start_date, end_date))
                continue
            min_d, max_d = existing_bounds[code]
            req_start = pd.to_datetime(start_date).date()
            req_end = pd.to_datetime(end_date).date()

            # 补历史缺口：请求起始日早于库内最早日期。
            if req_start < min_d:
                left_end = min_d - timedelta(days=1)
                if req_start <= left_end:
                    tasks.append((code, req_start.strftime("%Y-%m-%d"), left_end.strftime("%Y-%m-%d")))

            # 补最新缺口：请求截止日晚于库内最新日期。
            if max_d < req_end:
                right_start = max_d + timedelta(days=1)
                if right_start <= req_end:
                    tasks.append((code, right_start.strftime("%Y-%m-%d"), req_end.strftime("%Y-%m-%d")))

        if not tasks:
            print("[基金净值] 无需更新")
            return 0

        workers = max(1, min(workers, 32))
        print(f"[基金净值] 待拉取基金数: {len(tasks)} (并发: {workers})")

        done = 0
        total_written = 0
        pending_records: list[dict] = []

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            future_map = {
                pool.submit(self._fetch_nav_for_code, code, s, e): code
                for code, s, e in tasks
            }
            for fut in as_completed(future_map):
                code = future_map[fut]
                done += 1
                try:
                    recs = fut.result()
                    if recs:
                        pending_records.extend(recs)
                        if len(pending_records) >= self.nav_flush_batch:
                            total_written += self._upsert_nav_records(pending_records)
                            pending_records = []
                except Exception as exc:
                    print(f"[警告] 基金净值拉取失败 {code}: {exc}")
                if done % 100 == 0:
                    print(f"[基金净值进度] {done}/{len(tasks)}")

        if pending_records:
            total_written += self._upsert_nav_records(pending_records)

        return total_written

    def _upsert_nav_records(self, records: list[dict]) -> int:
        """统一处理净值 UPSERT，降低重复 SQL 维护成本。"""
        sql = """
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
        return self._upsert(sql, records)

    def sync_fund_manager(self, valid_codes: set[str]) -> int:
        """同步基金经理信息。"""
        try:
            df = self._retry_call(ak.fund_manager_em, name="基金经理列表")
        except Exception as exc:
            print(f"[警告] 基金经理拉取失败: {exc}")
            return 0

        records = []
        for _, r in df.iterrows():
            manager_name = self._to_str(r.iloc[1])
            fund_code = self._norm_code(r.iloc[3])
            if not manager_name or not fund_code or fund_code not in valid_codes:
                continue
            annual_ret = self._to_float(r.iloc[7]) if len(r) > 7 else None
            records.append(
                {
                    "fund_code": fund_code,
                    "manager_name": manager_name,
                    "start_date": "1900-01-01",
                    "end_date": None,
                    "tenure_return": None,
                    "annual_return": annual_ret,
                    "max_drawdown": None,
                }
            )

        sql = """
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
        return self._upsert(sql, records)

    def _fetch_holding_for_code_year(self, code: str, year: int) -> list[dict]:
        """抓取单只基金某年度的季度持仓明细。"""
        params = {
            "type": "jjcc",
            "code": code,
            "topline": "10000",
            "year": str(year),
            "month": "",
            "rt": "0.123",
        }
        session = requests.Session()
        session.trust_env = False
        resp = session.get("http://fundf10.eastmoney.com/FundArchivesDatas.aspx", params=params, timeout=25)
        resp.raise_for_status()
        txt = resp.text
        m = re.search(r'content:"(.*)",arryear', txt, re.S)
        if not m:
            return []
        html = m.group(1).replace("\\/", "/").replace('\\"', '"').replace("\\r", "").replace("\\n", "")
        period_match = re.findall(r"(\d{4})年([1-4])季度股票投资明细", html)
        period_list = [f"{y}Q{q}" for y, q in period_match]

        try:
            tables = pd.read_html(StringIO(html))
        except Exception:
            return []

        records: list[dict] = []
        for idx, table in enumerate(tables):
            report_period = period_list[idx] if idx < len(period_list) else f"{year}Q4"
            for _, r in table.iterrows():
                stock_code = self._norm_code(r.iloc[1])
                stock_name = self._to_str(r.iloc[2])
                ratio = self._to_float(r.iloc[4])
                shares = self._to_float(r.iloc[5])
                market_value = self._to_float(r.iloc[6])
                if not stock_code:
                    continue
                records.append(
                    {
                        "fund_code": code,
                        "report_period": report_period,
                        "stock_code": stock_code,
                        "stock_name": stock_name,
                        "shares": shares,
                        "market_value": market_value,
                        "holding_ratio": ratio,
                    }
                )
        return records

    def sync_fund_holding(self, fund_codes: list[str], years: list[int], workers: int = 6) -> int:
        """并发同步基金持仓明细。"""
        if not years:
            return 0
        tasks = [(c, y) for c in fund_codes for y in years]
        print(f"[基金持仓] 待拉取任务数: {len(tasks)}")
        all_records: list[dict] = []
        done = 0

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            future_map = {pool.submit(self._fetch_holding_for_code_year, c, y): (c, y) for c, y in tasks}
            for fut in as_completed(future_map):
                c, y = future_map[fut]
                done += 1
                try:
                    recs = fut.result()
                    if recs:
                        all_records.extend(recs)
                except Exception as exc:
                    print(f"[警告] 基金持仓拉取失败 {c}-{y}: {exc}")
                if done % 200 == 0:
                    print(f"[基金持仓进度] {done}/{len(tasks)}")

        sql = """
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
        return self._upsert(sql, all_records)

    def fetch_all(
        self,
        start_date: str,
        end_date: str,
        workers: int = 8,
        limit: int | None = None,
        with_holding: bool = False,
        holding_years: list[int] | None = None,
        with_scale: bool = False,
    ) -> dict:
        """兼容旧接口：委托给独立的采集编排模块。"""
        from data.fund_collection_service import FundCollectionOptions, FundCollectionService

        collector = FundCollectionService(self)
        return collector.collect(
            FundCollectionOptions(
                start_date=start_date,
                end_date=end_date,
                workers=workers,
                limit=limit,
                with_holding=with_holding,
                holding_years=holding_years,
                with_scale=with_scale,
            )
        )

    def sync_fund_scale_market(self) -> int:
        """同步市场总规模与期间申赎（季度口径）。"""
        df = self._retry_call(ak.fund_scale_change_em, name="基金规模变动")
        if df is None or df.empty:
            return 0
        records = []
        for _, r in df.iterrows():
            stat_date = self._to_date_str(r.get("截止日期"))
            if not stat_date:
                continue
            records.append(
                {
                    "stat_date": stat_date,
                    "fund_count": int(r.get("基金家数")) if pd.notna(r.get("基金家数")) else None,
                    "period_subscribe": self._to_float(r.get("期间申购")),
                    "period_redeem": self._to_float(r.get("期间赎回")),
                    "end_total_share": self._to_float(r.get("期末总份额")),
                    "end_net_asset": self._to_float(r.get("期末净资产")),
                }
            )
        sql = """
        INSERT INTO fund_scale_market
        (stat_date, fund_count, period_subscribe, period_redeem, end_total_share, end_net_asset)
        VALUES
        (:stat_date, :fund_count, :period_subscribe, :period_redeem, :end_total_share, :end_net_asset)
        ON DUPLICATE KEY UPDATE
        fund_count=VALUES(fund_count),
        period_subscribe=VALUES(period_subscribe),
        period_redeem=VALUES(period_redeem),
        end_total_share=VALUES(end_total_share),
        end_net_asset=VALUES(end_net_asset),
        updated_at=CURRENT_TIMESTAMP
        """
        return self._upsert(sql, records)

    def sync_fund_scale_snapshot(self, valid_codes: set[str] | None = None) -> int:
        """同步基金规模快照（日口径）。"""
        df = self._retry_call(ak.fund_scale_open_sina, name="基金规模快照")
        if df is None or df.empty:
            return 0
        valid_codes = valid_codes or set()
        records = []
        for _, r in df.iterrows():
            fund_code = self._norm_code(r.get("基金代码"))
            if not fund_code:
                continue
            if valid_codes and fund_code not in valid_codes:
                continue
            stat_date = self._to_date_str(r.get("更新日期"))
            if not stat_date:
                continue
            records.append(
                {
                    "fund_code": fund_code,
                    "stat_date": stat_date,
                    "fund_name": self._to_str(r.get("基金简称")),
                    "unit_nav": self._to_float(r.get("单位净值")),
                    "latest_total_shares": self._to_float(r.get("最近总份额")),
                    "total_raised_scale": self._to_float(r.get("总募集规模")),
                    "manager_name": self._to_str(r.get("基金经理")),
                }
            )
        sql = """
        INSERT INTO fund_scale_snapshot
        (fund_code, stat_date, fund_name, unit_nav, latest_total_shares, total_raised_scale, manager_name)
        VALUES
        (:fund_code, :stat_date, :fund_name, :unit_nav, :latest_total_shares, :total_raised_scale, :manager_name)
        ON DUPLICATE KEY UPDATE
        fund_name=VALUES(fund_name),
        unit_nav=VALUES(unit_nav),
        latest_total_shares=VALUES(latest_total_shares),
        total_raised_scale=VALUES(total_raised_scale),
        manager_name=VALUES(manager_name),
        updated_at=CURRENT_TIMESTAMP
        """
        return self._upsert(sql, records)


