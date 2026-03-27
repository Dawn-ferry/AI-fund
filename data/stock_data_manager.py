from __future__ import annotations

import os
import socket
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from math import ceil
from typing import Iterable, Sequence

import baostock as bs
import pandas as pd
from sqlalchemy import text

from config import DBConfig
from db import Database
from utils.cleaner import clean_stock_daily_df

FIELDS = "date,code,open,high,low,close,volume,amount,turn,pctChg"
A_SHARE_PREFIXES = ("sh.60", "sh.68", "sz.00", "sz.30", "bj.")
UPSERT_SQL = text(
    """
    INSERT INTO stock_daily
    (stock_code, stock_name, trade_date, open, high, low, close, volume, amount, turn, pct_chg)
    VALUES
    (:code, :code_name, :date, :open, :high, :low, :close, :volume, :amount, :turn, :pctChg)
    ON DUPLICATE KEY UPDATE
    stock_name = VALUES(stock_name),
    open = VALUES(open),
    high = VALUES(high),
    low = VALUES(low),
    close = VALUES(close),
    volume = VALUES(volume),
    amount = VALUES(amount),
    turn = VALUES(turn),
    pct_chg = VALUES(pct_chg),
    updated_at = CURRENT_TIMESTAMP
    """
)


def _safe_records(df: pd.DataFrame) -> list[dict]:
    if df.empty:
        return []
    safe_df = df.replace([float("inf"), float("-inf")], pd.NA)
    safe_df = safe_df.astype(object).where(pd.notnull(safe_df), None)
    return safe_df.to_dict(orient="records")


def _fetch_history_once(code: str, start_date: str, end_date: str) -> pd.DataFrame:
    rs = bs.query_history_k_data_plus(
        code,
        FIELDS,
        start_date=start_date,
        end_date=end_date,
        frequency="d",
        adjustflag="3",
    )
    if rs is None:
        raise RuntimeError("Baostock 返回空响应")
    if rs.error_code != "0":
        raise RuntimeError(f"{rs.error_code} {rs.error_msg}")

    rows = []
    while rs.error_code == "0" and rs.next():
        rows.append(rs.get_row_data())
    if not rows:
        return pd.DataFrame(columns=FIELDS.split(","))
    return pd.DataFrame(rows, columns=rs.fields)


def _fetch_history_with_retry(
    code: str,
    start_date: str,
    end_date: str,
    max_retries: int,
    retry_wait: float,
) -> pd.DataFrame:
    for attempt in range(1, max_retries + 1):
        try:
            return _fetch_history_once(code, start_date, end_date)
        except Exception:
            if attempt >= max_retries:
                raise
            time.sleep(retry_wait * attempt)
    return pd.DataFrame(columns=FIELDS.split(","))


def _split_chunks(items: Sequence, n_chunks: int) -> list[list]:
    if not items:
        return []
    size = max(1, ceil(len(items) / n_chunks))
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


def _worker_batch_chunk(
    tasks: list[tuple[str, str, str, str | None]],
    db_kwargs: dict,
    socket_timeout: float,
    max_retries: int,
    retry_wait: float,
) -> tuple[int, int]:
    socket.setdefaulttimeout(socket_timeout)
    lg = bs.login()
    if lg.error_code != "0":
        return 0, len(tasks)

    db = Database(DBConfig(**db_kwargs))
    total = 0
    failed = 0
    try:
        for code, start_date, end_date, code_name in tasks:
            try:
                df = _fetch_history_with_retry(code, start_date, end_date, max_retries, retry_wait)
                df = clean_stock_daily_df(df)
                if not df.empty:
                    df["code_name"] = code_name
                records = _safe_records(df)
                if records:
                    with db.engine.begin() as conn:
                        conn.execute(UPSERT_SQL, records)
                    total += len(records)
            except Exception:
                failed += 1
    finally:
        try:
            bs.logout()
        except BaseException:
            pass

    return total, failed


class StockDataManager:
    def __init__(self, db: Database):
        self.db = db
        self.socket_timeout = float(os.getenv("BAOSTOCK_SOCKET_TIMEOUT", "60"))
        self.max_retries = int(os.getenv("BAOSTOCK_MAX_RETRIES", "3"))
        self.retry_wait = float(os.getenv("BAOSTOCK_RETRY_WAIT", "1.2"))

    def login(self) -> None:
        socket.setdefaulttimeout(self.socket_timeout)
        lg = bs.login()
        if lg.error_code != "0":
            raise RuntimeError(f"Baostock 登录失败: {lg.error_msg}")

    @staticmethod
    def logout() -> None:
        try:
            bs.logout()
        except BaseException:
            pass

    def _reconnect(self) -> None:
        self.logout()
        socket.setdefaulttimeout(self.socket_timeout)
        lg = bs.login()
        if lg.error_code != "0":
            raise RuntimeError(f"Baostock 重连失败: {lg.error_msg}")

    @staticmethod
    def _query_all_stock_df(on_date: str | None = None) -> pd.DataFrame:
        rs = bs.query_all_stock(day=on_date) if on_date else bs.query_all_stock()
        data = []
        while rs.error_code == "0" and rs.next():
            data.append(rs.get_row_data())
        if not data:
            return pd.DataFrame(columns=rs.fields)
        return pd.DataFrame(data, columns=rs.fields)

    @classmethod
    def _resolve_stock_snapshot(cls, preferred_date: str, lookback_days: int = 15) -> tuple[str, pd.DataFrame]:
        target = datetime.strptime(preferred_date, "%Y-%m-%d").date()
        for i in range(lookback_days + 1):
            day = (target - timedelta(days=i)).strftime("%Y-%m-%d")
            df = cls._query_all_stock_df(day)
            if not df.empty:
                if i > 0:
                    print(f"[提示] {preferred_date} 无可用列表，已回退到 {day}")
                return day, df
        latest_df = cls._query_all_stock_df(None)
        if not latest_df.empty:
            print("[提示] 使用 Baostock 最新可用股票列表（未指定交易日）")
            return "latest", latest_df
        raise RuntimeError("Baostock 未返回可用股票列表，请稍后重试。")

    @classmethod
    def _all_a_share_codes(cls, on_date: str) -> list[str]:
        _, df = cls._resolve_stock_snapshot(on_date)
        valid = df["code"].str.startswith(A_SHARE_PREFIXES)
        return sorted(df.loc[valid, "code"].unique().tolist())

    def _fetch_stock_history(self, code: str, start_date: str, end_date: str) -> pd.DataFrame:
        for attempt in range(1, self.max_retries + 1):
            try:
                return _fetch_history_once(code, start_date, end_date)
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                if attempt < self.max_retries:
                    print(f"[重试] {code} 第{attempt}次失败: {exc}")
                    try:
                        self._reconnect()
                    except Exception as reconnect_exc:
                        print(f"[重连警告] {reconnect_exc}")
                    time.sleep(self.retry_wait * attempt)
                    continue
                print(f"[警告] 拉取失败 {code}: {exc}")
                return pd.DataFrame(columns=FIELDS.split(","))
        return pd.DataFrame(columns=FIELDS.split(","))

    @staticmethod
    def _attach_stock_name(df: pd.DataFrame, name_map: dict[str, str]) -> pd.DataFrame:
        if df.empty:
            return df
        out = df.copy()
        out["code_name"] = out["code"].map(name_map)
        return out

    def _upsert_stock_daily(self, df: pd.DataFrame) -> int:
        records = _safe_records(df)
        if not records:
            return 0
        with self.db.engine.begin() as conn:
            conn.execute(UPSERT_SQL, records)
        return len(records)

    def _filter_missing_codes_for_range(self, code_list: list[str], start_date: str, end_date: str) -> list[str]:
        if not code_list:
            return []
        sql = """
        SELECT DISTINCT stock_code
        FROM stock_daily
        WHERE trade_date BETWEEN :start_date AND :end_date
        """
        exists_df = self.db.query_df(sql, {"start_date": start_date, "end_date": end_date})
        if exists_df.empty:
            return code_list
        done = set(exists_df["stock_code"].tolist())
        remaining = [c for c in code_list if c not in done]
        skipped = len(code_list) - len(remaining)
        if skipped > 0:
            print(f"[续跑] 已跳过已完成股票数: {skipped}")
        return remaining

    def _build_name_map(self, snapshot_df: pd.DataFrame) -> dict[str, str]:
        if snapshot_df.empty or "code_name" not in snapshot_df.columns:
            return {}
        return snapshot_df.set_index("code")["code_name"].to_dict()

    def batch_download_history(
        self,
        start_date: str,
        end_date: str,
        codes: Iterable[str] | None = None,
        workers: int | None = None,
    ) -> int:
        self.login()
        try:
            snapshot_date, snapshot_df = self._resolve_stock_snapshot(end_date)
            name_map = self._build_name_map(snapshot_df)
            if codes:
                code_list = list(codes)
            else:
                valid = snapshot_df["code"].str.startswith(A_SHARE_PREFIXES)
                code_list = sorted(snapshot_df.loc[valid, "code"].unique().tolist())
            if not code_list:
                raise RuntimeError(f"未获取到可下载股票列表（参考日: {snapshot_date}）")

            code_list = self._filter_missing_codes_for_range(code_list, start_date, end_date)
            if not code_list:
                print("[完成] 当前区间数据已齐全，无需下载。")
                return 0

            workers = workers or int(os.getenv("STOCK_BATCH_WORKERS", "4"))
            workers = max(1, workers)
            print(
                f"[开始] 批量下载股票数: {len(code_list)}，参考列表日期: {snapshot_date}，并行进程: {workers}"
            )

            if workers == 1:
                return self._batch_sequential(code_list, start_date, end_date, name_map)
            return self._batch_parallel(code_list, start_date, end_date, name_map, workers)
        finally:
            self.logout()

    def _batch_sequential(self, code_list: list[str], start_date: str, end_date: str, name_map: dict[str, str]) -> int:
        total = 0
        failed = 0
        started = time.time()
        try:
            for i, code in enumerate(code_list, 1):
                if i == 1 or i % 20 == 0:
                    elapsed = int(time.time() - started)
                    print(f"[进度] {i}/{len(code_list)} 当前: {code} 已耗时: {elapsed}s")
                try:
                    df = self._fetch_stock_history(code, start_date, end_date)
                    df = clean_stock_daily_df(df)
                    df = self._attach_stock_name(df, name_map)
                    total += self._upsert_stock_daily(df)
                except Exception as exc:
                    failed += 1
                    print(f"[警告] 处理失败 {code}: {exc}")
        except KeyboardInterrupt:
            print(f"\n[中断] 用户取消任务，当前已写入/更新记录数: {total}")
            return total

        if failed > 0:
            print(f"[完成提示] 失败股票数: {failed}")
        return total

    def _batch_parallel(
        self,
        code_list: list[str],
        start_date: str,
        end_date: str,
        name_map: dict[str, str],
        workers: int,
    ) -> int:
        tasks = [(c, start_date, end_date, name_map.get(c)) for c in code_list]
        chunks = _split_chunks(tasks, workers)
        db_kwargs = self.db.config.__dict__.copy()

        total = 0
        failed = 0
        finished = 0
        started = time.time()

        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(
                    _worker_batch_chunk,
                    chunk,
                    db_kwargs,
                    self.socket_timeout,
                    self.max_retries,
                    self.retry_wait,
                )
                for chunk in chunks
            ]
            try:
                for fut in as_completed(futures):
                    c_total, c_failed = fut.result()
                    total += c_total
                    failed += c_failed
                    finished += 1
                    elapsed = int(time.time() - started)
                    print(f"[并行进度] 已完成分片 {finished}/{len(chunks)}，累计耗时: {elapsed}s")
            except KeyboardInterrupt:
                for fut in futures:
                    fut.cancel()
                print(f"\n[中断] 用户取消任务，当前已写入/更新记录数: {total}")
                return total

        if failed > 0:
            print(f"[完成提示] 失败股票数: {failed}")
        return total

    def incremental_update(
        self,
        end_date: str | None = None,
        codes: Iterable[str] | None = None,
        workers: int | None = None,
    ) -> int:
        end_date = end_date or date.today().strftime("%Y-%m-%d")
        code_list = list(codes) if codes else self._query_existing_or_all_codes(end_date)
        self.login()
        try:
            snapshot_date, snapshot_df = self._resolve_stock_snapshot(end_date)
            name_map = self._build_name_map(snapshot_df)
            if not code_list:
                print(f"[提示] 未获取到股票列表（参考日: {snapshot_date}）")
                return 0

            update_tasks: list[tuple[str, str, str, str | None]] = []
            for code in code_list:
                last = self._query_last_trade_date(code)
                start = (last + timedelta(days=1)).strftime("%Y-%m-%d") if last else "1990-01-01"
                if start <= end_date:
                    update_tasks.append((code, start, end_date, name_map.get(code)))

            if not update_tasks:
                print("[完成] 无需增量更新，数据已是最新。")
                return 0

            workers = workers or int(os.getenv("STOCK_BATCH_WORKERS", "4"))
            workers = max(1, workers)
            print(
                f"[开始] 增量更新股票数: {len(update_tasks)}，参考列表日期: {snapshot_date}，并行进程: {workers}"
            )

            if workers == 1:
                return self._incremental_sequential(update_tasks)
            return self._incremental_parallel(update_tasks, workers)
        finally:
            self.logout()

    def _incremental_sequential(self, tasks: list[tuple[str, str, str, str | None]]) -> int:
        total = 0
        failed = 0
        started = time.time()
        try:
            for i, (code, start_date, end_date, code_name) in enumerate(tasks, 1):
                if i == 1 or i % 20 == 0:
                    elapsed = int(time.time() - started)
                    print(f"[进度] {i}/{len(tasks)} 当前: {code} 已耗时: {elapsed}s")
                try:
                    df = self._fetch_stock_history(code, start_date, end_date)
                    df = clean_stock_daily_df(df)
                    if not df.empty:
                        df["code_name"] = code_name
                    total += self._upsert_stock_daily(df)
                except Exception as exc:
                    failed += 1
                    print(f"[警告] 增量失败 {code}: {exc}")
        except KeyboardInterrupt:
            print(f"\n[中断] 用户取消任务，当前已写入/更新记录数: {total}")
            return total

        if failed > 0:
            print(f"[完成提示] 失败股票数: {failed}")
        return total

    def _incremental_parallel(self, tasks: list[tuple[str, str, str, str | None]], workers: int) -> int:
        chunks = _split_chunks(tasks, workers)
        db_kwargs = self.db.config.__dict__.copy()

        total = 0
        failed = 0
        finished = 0
        started = time.time()

        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(
                    _worker_batch_chunk,
                    chunk,
                    db_kwargs,
                    self.socket_timeout,
                    self.max_retries,
                    self.retry_wait,
                )
                for chunk in chunks
            ]
            try:
                for fut in as_completed(futures):
                    c_total, c_failed = fut.result()
                    total += c_total
                    failed += c_failed
                    finished += 1
                    elapsed = int(time.time() - started)
                    print(f"[并行进度] 已完成分片 {finished}/{len(chunks)}，累计耗时: {elapsed}s")
            except KeyboardInterrupt:
                for fut in futures:
                    fut.cancel()
                print(f"\n[中断] 用户取消任务，当前已写入/更新记录数: {total}")
                return total

        if failed > 0:
            print(f"[完成提示] 失败股票数: {failed}")
        return total

    def _query_existing_or_all_codes(self, ref_date: str) -> list[str]:
        sql = "SELECT DISTINCT stock_code FROM stock_daily"
        df = self.db.query_df(sql)
        if not df.empty:
            return sorted(df["stock_code"].tolist())
        self.login()
        try:
            return self._all_a_share_codes(ref_date)
        finally:
            self.logout()

    def _query_last_trade_date(self, code: str) -> date | None:
        sql = "SELECT MAX(trade_date) AS max_date FROM stock_daily WHERE stock_code=:code"
        df = self.db.query_df(sql, {"code": code})
        if df.empty or pd.isna(df.iloc[0]["max_date"]):
            return None
        raw = df.iloc[0]["max_date"]
        if isinstance(raw, datetime):
            return raw.date()
        return raw
