from __future__ import annotations

import argparse
import os
from datetime import date
from pathlib import Path

from sqlalchemy.exc import OperationalError

from analysis.dca_backtester import DCABacktester
from analysis.fund_basic_analyzer import FundBasicAnalyzer
from analysis.fund_holding_analyzer import FundHoldingAnalyzer
from analysis.fund_manager_analyzer import FundManagerAnalyzer
from analysis.stock_custom_analyzer import StockCustomAnalyzer
from data.fund_data_loader import FundDataLoader
from data.fund_fetcher import FundFetcher
from data.realtime_analyzer import RealtimeAnalyzer
from data.stock_data_manager import StockDataManager
from db import Database
from utils.exporter import export_excel, print_df


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="A股+基金量化分析系统")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-db", help="执行建表 SQL")

    p_batch = sub.add_parser("stock-batch", help="A股批量下载")
    p_batch.add_argument("--start", required=True)
    p_batch.add_argument("--end", required=True)
    p_batch.add_argument("--codes", nargs="*", help="可选：只下载指定股票代码，如 sh.600000 sz.000001")
    p_batch.add_argument("--workers", type=int, default=None, help="可选：并行进程数，如 4")

    p_inc = sub.add_parser("stock-inc", help="A股增量更新")
    p_inc.add_argument("--end", required=False)
    p_inc.add_argument("--codes", nargs="*", help="可选：只更新指定股票代码，如 sh.600000 sz.000001")
    p_inc.add_argument("--workers", type=int, default=None, help="可选：并行进程数，如 4")

    p_rt = sub.add_parser("stock-realtime", help="A股当日行情排行榜")
    p_rt.add_argument("--date", required=False)
    p_rt.add_argument("--top", type=int, default=20)

    p_screen = sub.add_parser("stock-screen", help="A股自定义筛选")
    p_screen.add_argument("--start", required=True)
    p_screen.add_argument("--end", required=True)
    p_screen.add_argument("--min-pct", type=float)
    p_screen.add_argument("--max-pct", type=float)
    p_screen.add_argument("--min-vol", type=float)
    p_screen.add_argument("--max-vol", type=float)
    p_screen.add_argument("--min-turn", type=float)
    p_screen.add_argument("--max-turn", type=float)
    p_screen.add_argument("--min-price", type=float)
    p_screen.add_argument("--max-price", type=float)

    p_nav = sub.add_parser("fund-nav", help="基金净值/波动率/回撤")
    p_nav.add_argument("--code", required=True)
    p_nav.add_argument("--start", required=True)
    p_nav.add_argument("--end", required=True)

    p_hold = sub.add_parser("fund-holding", help="基金持仓")
    p_hold.add_argument("--code", required=True)
    p_hold.add_argument("--period", required=True)

    p_reb = sub.add_parser("fund-rebalance", help="基金调仓分析")
    p_reb.add_argument("--code", required=True)
    p_reb.add_argument("--old", required=True)
    p_reb.add_argument("--new", required=True)

    p_mgr = sub.add_parser("fund-manager-rank", help="基金经理排名")
    p_mgr.add_argument("--start", required=True)
    p_mgr.add_argument("--end", required=True)

    p_dca_stock = sub.add_parser("dca-stock", help="股票定投回测")
    p_dca_stock.add_argument("--code", required=True)
    p_dca_stock.add_argument("--start", required=True)
    p_dca_stock.add_argument("--end", required=True)
    p_dca_stock.add_argument("--amount", type=float, required=True)
    p_dca_stock.add_argument("--freq", default="M")

    p_dca_fund = sub.add_parser("dca-fund", help="基金定投回测")
    p_dca_fund.add_argument("--code", required=True)
    p_dca_fund.add_argument("--start", required=True)
    p_dca_fund.add_argument("--end", required=True)
    p_dca_fund.add_argument("--amount", type=float, required=True)
    p_dca_fund.add_argument("--freq", default="M")

    p_cmp = sub.add_parser("dca-compare", help="多标的定投比较")
    p_cmp.add_argument("--stocks", nargs="*", default=[])
    p_cmp.add_argument("--funds", nargs="*", default=[])
    p_cmp.add_argument("--start", required=True)
    p_cmp.add_argument("--end", required=True)
    p_cmp.add_argument("--amount", type=float, required=True)
    p_cmp.add_argument("--freq", default="M")

    p_load = sub.add_parser("fund-load", help="导入基金 CSV")
    p_load.add_argument("--info")
    p_load.add_argument("--nav")
    p_load.add_argument("--holding")
    p_load.add_argument("--manager")

    p_fetch_fund = sub.add_parser("fund-fetch-all", help="自动拉取基金数据并入库")
    p_fetch_fund.add_argument("--start", default="2024-01-01", help="净值开始日期")
    p_fetch_fund.add_argument("--end", default=date.today().strftime("%Y-%m-%d"), help="净值结束日期")
    p_fetch_fund.add_argument("--workers", type=int, default=8, help="并发线程数")
    p_fetch_fund.add_argument("--limit", type=int, default=None, help="可选：仅拉取前 N 只基金用于测试")
    p_fetch_fund.add_argument("--with-holding", action="store_true", help="是否拉取持仓明细")
    p_fetch_fund.add_argument("--holding-years", nargs="*", type=int, default=None, help="持仓年份，如 2024 2025")

    sub.add_parser("fund-fix-duplicates", help="清理基金表重复数据")

    parser.add_argument("--export", action="store_true", help="导出 Excel")
    return parser


def maybe_export(df, prefix: str, do_export: bool):
    if do_export and df is not None and not df.empty:
        export_excel(df, prefix)


def print_mysql_connection_hint(err: Exception) -> None:
    host = os.getenv("MYSQL_HOST", "127.0.0.1")
    port = os.getenv("MYSQL_PORT", "3306")
    db_name = os.getenv("MYSQL_DATABASE", "quant_analysis")
    print("\n[错误] MySQL 连接失败，无法继续执行。")
    print(f"[当前配置] host={host}, port={port}, database={db_name}")
    print("[排查建议]")
    print("1) 确认 MySQL 服务已启动，并监听对应端口。")
    print("2) 如果 MySQL 不在本机，请设置 MYSQL_HOST/MYSQL_PORT 环境变量。")
    print("3) 确认 MYSQL_USER / MYSQL_PASSWORD 正确。")
    print(f"[底层错误] {err}")


def main():
    args = build_parser().parse_args()
    db = Database()
    try:
        if args.cmd == "init-db":
            db.execute_sql_file(Path("sql") / "schema.sql")
            print("[完成] 数据库表初始化成功")
            return

        if args.cmd == "stock-batch":
            manager = StockDataManager(db)
            cnt = manager.batch_download_history(args.start, args.end, codes=args.codes, workers=args.workers)
            print(f"[完成] 写入/更新记录数: {cnt}")
            return

        if args.cmd == "stock-inc":
            manager = StockDataManager(db)
            cnt = manager.incremental_update(args.end, codes=args.codes, workers=args.workers)
            print(f"[完成] 增量写入/更新记录数: {cnt}")
            return

        if args.cmd == "stock-realtime":
            df = RealtimeAnalyzer.fetch_today_snapshot(trade_date=args.date)
            ranks = RealtimeAnalyzer.rankings(df, args.top)
            for k, v in ranks.items():
                print(f"\n===== {k} =====")
                print_df(v)
                maybe_export(v, f"stock_{k}", args.export)
            return

        if args.cmd == "stock-screen":
            analyzer = StockCustomAnalyzer(db)
            df = analyzer.screen(
                start_date=args.start,
                end_date=args.end,
                min_pct_chg=args.min_pct,
                max_pct_chg=args.max_pct,
                min_volume=args.min_vol,
                max_volume=args.max_vol,
                min_turn=args.min_turn,
                max_turn=args.max_turn,
                min_price=args.min_price,
                max_price=args.max_price,
            )
            print_df(df)
            maybe_export(df, "stock_screen", args.export)
            return

        if args.cmd == "fund-nav":
            analyzer = FundBasicAnalyzer(db)
            trend = analyzer.nav_trend(args.code, args.start, args.end)
            metrics = analyzer.calc_volatility_and_drawdown(trend)
            print("\n===== NAV TREND =====")
            print_df(trend)
            print("\n===== METRICS =====")
            print_df(metrics)
            maybe_export(trend, "fund_nav_trend", args.export)
            maybe_export(metrics, "fund_nav_metrics", args.export)
            return

        if args.cmd == "fund-holding":
            analyzer = FundHoldingAnalyzer(db)
            df = analyzer.query_holding(args.code, args.period)
            print_df(df)
            maybe_export(df, "fund_holding", args.export)
            return

        if args.cmd == "fund-rebalance":
            analyzer = FundHoldingAnalyzer(db)
            df = analyzer.rebalance_changes(args.code, args.old, args.new)
            print_df(df)
            maybe_export(df, "fund_rebalance", args.export)
            return

        if args.cmd == "fund-manager-rank":
            analyzer = FundManagerAnalyzer(db)
            df = analyzer.ranking(args.start, args.end)
            print_df(df)
            maybe_export(df, "fund_manager_rank", args.export)
            return

        if args.cmd == "dca-stock":
            bt = DCABacktester(db)
            df = bt.backtest_stock(args.code, args.start, args.end, args.amount, args.freq)
            print_df(df)
            maybe_export(df, "dca_stock", args.export)
            return

        if args.cmd == "dca-fund":
            bt = DCABacktester(db)
            df = bt.backtest_fund(args.code, args.start, args.end, args.amount, args.freq)
            print_df(df)
            maybe_export(df, "dca_fund", args.export)
            return

        if args.cmd == "dca-compare":
            bt = DCABacktester(db)
            results = []
            for code in args.stocks:
                results.append(bt.backtest_stock(code, args.start, args.end, args.amount, args.freq))
            for code in args.funds:
                results.append(bt.backtest_fund(code, args.start, args.end, args.amount, args.freq))
            df = bt.compare_best(results)
            print_df(df)
            maybe_export(df, "dca_compare", args.export)
            return

        if args.cmd == "fund-load":
            loader = FundDataLoader(db)
            if args.info:
                print(f"[导入] fund_info: {loader.load_fund_info_csv(args.info)}")
            if args.nav:
                print(f"[导入] fund_nav: {loader.load_fund_nav_csv(args.nav)}")
            if args.holding:
                print(f"[导入] fund_holding: {loader.load_fund_holding_csv(args.holding)}")
            if args.manager:
                print(f"[导入] fund_manager: {loader.load_fund_manager_csv(args.manager)}")
            return

        if args.cmd == "fund-fetch-all":
            fetcher = FundFetcher(db)
            stats = fetcher.fetch_all(
                start_date=args.start,
                end_date=args.end,
                workers=args.workers,
                limit=args.limit,
                with_holding=args.with_holding,
                holding_years=args.holding_years,
            )
            print("[完成] 基金数据拉取结果:")
            for k, v in stats.items():
                print(f"  - {k}: {v}")
            return

        if args.cmd == "fund-fix-duplicates":
            fetcher = FundFetcher(db)
            stats = fetcher.fix_duplicates()
            print("[完成] 重复数据清理结果:")
            for k, v in stats.items():
                print(f"  - {k}: {v}")
            return
    except OperationalError as exc:
        msg = str(exc)
        if "Can't connect to MySQL server" in msg or "Unknown database" in msg:
            print_mysql_connection_hint(exc)
        else:
            print(f"\n[错误] 数据库操作失败: {exc}")
        raise SystemExit(1) from exc
    except KeyboardInterrupt:
        print("\n[中断] 用户主动取消任务。")
        raise SystemExit(1)
    except Exception as exc:
        print(f"\n[错误] 任务执行失败: {exc}")
        print("[建议] 可降低并发后重试，例如: --workers 2")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
