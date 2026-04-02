"""基金数据采集编排模块。

这个模块不直接处理底层抓取细节，而是负责把采集流程组织起来：
1. 统一接收采集参数（日期区间、并发、是否采集持仓/规模等）。
2. 按阶段调度 FundFetcher（基础信息、净值、经理、持仓、规模）。
3. 处理阶段级容错与降级，输出统一统计结果。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from data.fund_fetcher import FundFetcher


@dataclass(frozen=True)
class FundCollectionOptions:
    """数据采集编排参数。"""

    start_date: str
    end_date: str
    workers: int = 8
    limit: int | None = None
    with_holding: bool = False
    holding_years: list[int] | None = None
    with_scale: bool = False


class FundCollectionService:
    """基金数据采集编排服务。

    职责边界：
    - 本类负责“流程编排”：阶段顺序、失败降级、参数规范化。
    - FundFetcher 负责“单项能力”：抓取与入库。
    """

    def __init__(self, fetcher: FundFetcher):
        """注入底层抓取器实例。"""
        self.fetcher = fetcher

    @staticmethod
    def _normalize_workers(workers: int) -> int:
        """规范并发参数到安全范围 [1, 32]。"""
        return max(1, min(int(workers), 32))

    @staticmethod
    def _resolve_holding_years(years: list[int] | None) -> list[int]:
        """规范持仓年份：默认当年、去重并升序。"""
        if not years:
            return [date.today().year]
        out: list[int] = []
        seen: set[int] = set()
        for y in years:
            yi = int(y)
            if yi not in seen:
                seen.add(yi)
                out.append(yi)
        out.sort()
        return out

    @staticmethod
    def _resolve_as_of_date(as_of: str | None) -> date:
        """将增量抓取截止日解析为 date；默认使用当天。"""
        if not as_of:
            return date.today()
        return datetime.strptime(as_of, "%Y-%m-%d").date()

    @staticmethod
    def _next_run_time(daily_at: str, now: datetime | None = None) -> datetime:
        """计算下一次定时执行时间（格式 HH:MM）。"""
        now = now or datetime.now()
        run_time = datetime.strptime(daily_at, "%H:%M").time()
        target = datetime.combine(now.date(), run_time)
        if target <= now:
            target = target + timedelta(days=1)
        return target

    def collect(self, options: FundCollectionOptions) -> dict:
        """一站式采集：基础信息、净值、经理、持仓、规模。"""
        workers = self._normalize_workers(options.workers)

        info_cnt, fund_codes = self.fetcher.sync_fund_info(limit=options.limit)
        code_set = set(fund_codes)

        nav_cnt = 0
        if fund_codes:
            try:
                nav_cnt = self.fetcher.sync_fund_nav(
                    fund_codes,
                    start_date=options.start_date,
                    end_date=options.end_date,
                    workers=workers,
                )
            except Exception as exc:
                print(f"[警告] 基金净值阶段失败: {exc}")
        else:
            print("[警告] 可用基金代码为空，跳过净值/持仓拉取")

        manager_cnt = 0
        if code_set:
            try:
                manager_cnt = self.fetcher.sync_fund_manager(code_set)
            except Exception as exc:
                print(f"[警告] 基金经理阶段失败: {exc}")

        holding_cnt = 0
        if options.with_holding and fund_codes:
            years = self._resolve_holding_years(options.holding_years)
            try:
                holding_cnt = self.fetcher.sync_fund_holding(
                    fund_codes, years=years, workers=max(2, workers // 2)
                )
            except Exception as exc:
                print(f"[警告] 基金持仓阶段失败: {exc}")

        scale_market_cnt = 0
        scale_snapshot_cnt = 0
        if options.with_scale:
            self.fetcher._ensure_scale_tables()
            try:
                scale_market_cnt = self.fetcher.sync_fund_scale_market()
            except Exception as exc:
                print(f"[警告] 基金规模(市场)阶段失败: {exc}")
            try:
                scale_snapshot_cnt = self.fetcher.sync_fund_scale_snapshot(
                    valid_codes=code_set
                )
            except Exception as exc:
                print(f"[警告] 基金规模(快照)阶段失败: {exc}")

        return {
            "fund_info": info_cnt,
            "fund_nav": nav_cnt,
            "fund_manager": manager_cnt,
            "fund_holding": holding_cnt,
            "fund_scale_market": scale_market_cnt,
            "fund_scale_snapshot": scale_snapshot_cnt,
            "fund_count": len(fund_codes),
        }

    def collect_incremental(
        self,
        as_of: str | None = None,
        lookback_days: int = 7,
        workers: int = 8,
        limit: int | None = None,
        with_holding: bool = False,
        holding_years: list[int] | None = None,
        with_scale: bool = True,
    ) -> dict:
        """增量采集入口：只抓最近窗口数据并依赖 UPSERT 去重。"""
        as_of_date = self._resolve_as_of_date(as_of)
        lookback_days = max(1, int(lookback_days))
        start_date = (as_of_date - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
        end_date = as_of_date.strftime("%Y-%m-%d")
        return self.collect(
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

    def run_daily_incremental(
        self,
        daily_at: str,
        lookback_days: int = 7,
        workers: int = 8,
        limit: int | None = None,
        with_holding: bool = False,
        holding_years: list[int] | None = None,
        with_scale: bool = True,
        run_immediately: bool = False,
    ) -> None:
        """每日定时执行增量采集（常驻进程模式）。"""
        # 先校验时间格式，避免进入循环后才失败。
        datetime.strptime(daily_at, "%H:%M")

        if run_immediately:
            now_as_of = date.today().strftime("%Y-%m-%d")
            print(f"[定时] 立即执行一次增量抓取，截止日: {now_as_of}")
            stats = self.collect_incremental(
                as_of=now_as_of,
                lookback_days=lookback_days,
                workers=workers,
                limit=limit,
                with_holding=with_holding,
                holding_years=holding_years,
                with_scale=with_scale,
            )
            print(f"[定时] 本次完成: {stats}")

        while True:
            now = datetime.now()
            target = self._next_run_time(daily_at, now=now)
            wait_seconds = max(1, int((target - now).total_seconds()))
            print(
                f"[定时] 下一次执行时间: {target.strftime('%Y-%m-%d %H:%M:%S')} "
                f"(约 {wait_seconds} 秒后)"
            )
            time.sleep(wait_seconds)

            as_of = date.today().strftime("%Y-%m-%d")
            print(f"[定时] 开始执行增量抓取，截止日: {as_of}")
            stats = self.collect_incremental(
                as_of=as_of,
                lookback_days=lookback_days,
                workers=workers,
                limit=limit,
                with_holding=with_holding,
                holding_years=holding_years,
                with_scale=with_scale,
            )
            print(f"[定时] 本次完成: {stats}")
