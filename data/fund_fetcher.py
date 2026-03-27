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
    def __init__(self, db: Database):
        self.db = db
        self.nav_headers = {"Referer": "https://fundf10.eastmoney.com/", "User-Agent": "Mozilla/5.0"}
        self.request_retries = 3
        self.request_timeout = 40
        self.api_retry_wait = 1.5
        self.nav_flush_batch = 5000

    def _retry_call(self, func, *args, retries: int | None = None, name: str = "接口"):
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
        if v is None:
            return None
        s = str(v).strip()
        if not s or s.lower() == "nan":
            return None
        return s

    @staticmethod
    def _norm_code(v) -> str | None:
        s = FundFetcher._to_str(v)
        if not s:
            return None
        if s.isdigit():
            return s.zfill(6)
        if "." in s and s.split(".")[-1].isdigit():
            return s.split(".")[-1].zfill(6)
        return s

    def _upsert(self, sql: str, records: list[dict], batch_size: int = 1000) -> int:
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
        result = {
            "fund_info_removed": self._delete_duplicate_rows("fund_info", ["fund_code"]),
            "fund_nav_removed": self._delete_duplicate_rows("fund_nav", ["fund_code", "nav_date"]),
            "fund_holding_removed": self._delete_duplicate_rows("fund_holding", ["fund_code", "report_period", "stock_code"]),
            "fund_manager_removed": self._delete_duplicate_rows("fund_manager", ["fund_code", "manager_name", "start_date"]),
        }
        # 同名基金可能是不同份额(A/C/I等)，默认不做语义删除，避免误删与锁冲突
        result["fund_info_semantic_removed"] = 0
        return result

    def fetch_fund_info(self, limit: int | None = None) -> pd.DataFrame:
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

    def _query_existing_max_nav_date(self, fund_codes: Iterable[str]) -> dict[str, date]:
        codes = list(set(fund_codes))
        if not codes:
            return {}
        code_list = ",".join([f"'{c}'" for c in codes])
        sql = f"""
        SELECT fund_code, MAX(nav_date) AS max_date
        FROM fund_nav
        WHERE fund_code IN ({code_list})
        GROUP BY fund_code
        """
        df = self.db.query_df(sql)
        if df.empty:
            return {}
        out = {}
        for _, r in df.iterrows():
            if pd.notna(r["max_date"]):
                out[str(r["fund_code"])] = pd.to_datetime(r["max_date"]).date()
        return out

    def _fetch_nav_for_code(self, code: str, start_date: str, end_date: str) -> list[dict]:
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

        return rows

    def sync_fund_nav(
        self,
        fund_codes: list[str],
        start_date: str,
        end_date: str,
        workers: int = 8,
    ) -> int:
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

        existing_map = self._query_existing_max_nav_date(fund_codes)
        tasks = []
        for code in fund_codes:
            s = start_date
            if code in existing_map:
                nxt = (existing_map[code] + timedelta(days=1)).strftime("%Y-%m-%d")
                if nxt > s:
                    s = nxt
            if s <= end_date:
                tasks.append((code, s, end_date))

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
                            total_written += self._upsert(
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
                                """,
                                pending_records,
                            )
                            pending_records = []
                except Exception as exc:
                    print(f"[警告] 基金净值拉取失败 {code}: {exc}")
                if done % 100 == 0:
                    print(f"[基金净值进度] {done}/{len(tasks)}")

        if pending_records:
            total_written += self._upsert(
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
                """,
                pending_records,
            )

        return total_written

    def sync_fund_manager(self, valid_codes: set[str]) -> int:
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
    ) -> dict:
        info_cnt, fund_codes = self.sync_fund_info(limit=limit)
        code_set = set(fund_codes)

        nav_cnt = 0
        if fund_codes:
            try:
                nav_cnt = self.sync_fund_nav(fund_codes, start_date=start_date, end_date=end_date, workers=workers)
            except Exception as exc:
                print(f"[警告] 基金净值阶段失败: {exc}")
        else:
            print("[警告] 可用基金代码为空，跳过净值/持仓拉取")

        manager_cnt = 0
        if code_set:
            try:
                manager_cnt = self.sync_fund_manager(code_set)
            except Exception as exc:
                print(f"[警告] 基金经理阶段失败: {exc}")

        holding_cnt = 0
        if with_holding and fund_codes:
            years = holding_years or [date.today().year]
            try:
                holding_cnt = self.sync_fund_holding(fund_codes, years=years, workers=max(2, workers // 2))
            except Exception as exc:
                print(f"[警告] 基金持仓阶段失败: {exc}")

        return {
            "fund_info": info_cnt,
            "fund_nav": nav_cnt,
            "fund_manager": manager_cnt,
            "fund_holding": holding_cnt,
            "fund_count": len(fund_codes),
        }
