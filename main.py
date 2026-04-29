from __future__ import annotations

import argparse
import os
from datetime import date
from pathlib import Path

import pandas as pd
from sqlalchemy.exc import OperationalError

from analysis.dca_backtester import DCABacktester
from analysis.fund_basic_analyzer import FundBasicAnalyzer
from analysis.fund_holding_analyzer import FundHoldingAnalyzer
from analysis.fund_market_analyzer import FundMarketAnalyzer
from analysis.fund_manager_analyzer import FundManagerAnalyzer
from analysis.fund_screening_optimizer import FundScreeningOptimizer
from analysis.fund_strategy_analyzer import FundStrategyAnalyzer, ScoreWeights
from data.fund_collection_service import FundCollectionOptions, FundCollectionService
from data.fund_data_loader import FundDataLoader
from data.fund_fetcher import FundFetcher
from db import Database
from utils.exporter import export_excel, print_df


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数定义。"""
    parser = argparse.ArgumentParser(description="基金量化分析系统")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-db", help="执行建表 SQL")

    p_nav = sub.add_parser("fund-nav", help="基金净值/波动率/回撤")
    p_nav.add_argument("--code", required=True)
    p_nav.add_argument("--start", required=True)
    p_nav.add_argument("--end", required=True)
    p_nav.add_argument(
        "--format",
        choices=["table", "json", "markdown"],
        default="table",
        help="输出格式，默认 table",
    )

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

    p_market = sub.add_parser(
        "fund-market", help="基金市场统计（资金方向估算/情绪/热点）"
    )
    p_market.add_argument("--days", type=int, default=20, help="最近交易日数量")
    p_market.add_argument("--top", type=int, default=10, help="热点榜单条数")
    p_market.add_argument(
        "--as-of", required=False, help="统计截止日期，默认使用库中最新净值日期"
    )

    p_strategy = sub.add_parser("fund-strategy", help="基金策略分析与综合评分")
    p_strategy.add_argument("code_pos", nargs="?", help="基金代码（简写）")
    p_strategy.add_argument("--code", required=False, help="基金代码（兼容旧参数）")
    p_strategy.add_argument(
        "--start", required=False, help="分析开始日期，默认截止日前1年"
    )
    p_strategy.add_argument(
        "--end", required=False, help="分析结束日期，默认基金最新净值日"
    )
    p_strategy.add_argument("--w-return", type=float, default=0.4, help="收益得分权重")
    p_strategy.add_argument("--w-risk", type=float, default=0.35, help="风险得分权重")
    p_strategy.add_argument(
        "--w-stability", type=float, default=0.25, help="稳定性得分权重"
    )

    p_single = sub.add_parser(
        "fund-single-analysis", help="单基金分析报告（收益/风险/建议）"
    )
    p_single.add_argument("--code", required=True, help="基金代码")
    p_single.add_argument("--start", required=False, help="分析开始日期，默认截止日前1年")
    p_single.add_argument("--end", required=False, help="分析结束日期，默认基金最新净值日")
    p_single.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        help="输出格式，默认 markdown",
    )

    p_screen_opt = sub.add_parser(
        "fund-screen-opt", help="基金筛选策略优化（含动态调权与检查清单）"
    )
    p_screen_opt.add_argument("--lookback", type=int, default=60, help="回看交易日数量")
    p_screen_opt.add_argument("--top", type=int, default=20, help="输出前N只基金")

    p_dca_fund = sub.add_parser("dca-fund", help="基金定投回测")
    p_dca_fund.add_argument("--code", required=True)
    p_dca_fund.add_argument("--start", required=True)
    p_dca_fund.add_argument("--end", required=True)
    p_dca_fund.add_argument("--amount", type=float, required=True)
    p_dca_fund.add_argument("--freq", default="M")

    p_cmp = sub.add_parser("dca-compare", help="多标的定投比较")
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
    p_load.add_argument("--benchmark-index")

    p_fetch_fund = sub.add_parser("fund-fetch-all", help="自动拉取基金数据并入库")
    p_fetch_fund.add_argument("--start", default="2024-01-01", help="净值开始日期")
    p_fetch_fund.add_argument(
        "--end", default=date.today().strftime("%Y-%m-%d"), help="净值结束日期"
    )
    p_fetch_fund.add_argument("--workers", type=int, default=8, help="并发线程数")
    p_fetch_fund.add_argument(
        "--limit", type=int, default=None, help="可选：仅拉取前 N 只基金用于测试"
    )
    p_fetch_fund.add_argument(
        "--with-holding", action="store_true", help="是否拉取持仓明细"
    )
    p_fetch_fund.add_argument(
        "--holding-years",
        nargs="*",
        type=int,
        default=None,
        help="持仓年份，如 2024 2025",
    )
    p_fetch_fund.add_argument(
        "--with-scale", action="store_true", help="是否拉取基金规模/申赎数据"
    )

    p_fetch_inc = sub.add_parser("fund-fetch-inc", help="增量抓取（只抓最新数据）")
    p_fetch_inc.add_argument(
        "--as-of",
        default=date.today().strftime("%Y-%m-%d"),
        help="增量截止日期，默认今天",
    )
    p_fetch_inc.add_argument(
        "--lookback-days",
        type=int,
        default=7,
        help="增量回看窗口天数，默认 7",
    )
    p_fetch_inc.add_argument("--workers", type=int, default=8, help="并发线程数")
    p_fetch_inc.add_argument(
        "--limit", type=int, default=None, help="可选：仅拉取前 N 只基金用于测试"
    )
    p_fetch_inc.add_argument(
        "--with-holding", action="store_true", help="是否拉取持仓明细"
    )
    p_fetch_inc.add_argument(
        "--holding-years",
        nargs="*",
        type=int,
        default=None,
        help="持仓年份，如 2025 2026",
    )
    p_fetch_inc.add_argument(
        "--with-scale", action="store_true", help="是否拉取基金规模/申赎数据"
    )
    p_fetch_inc.add_argument(
        "--daily-at",
        default=None,
        help="每日定时执行时间，格式 HH:MM，例如 18:30",
    )
    p_fetch_inc.add_argument(
        "--run-immediately",
        action="store_true",
        help="定时模式下先立刻执行一次，再进入每日调度",
    )

    p_bench = sub.add_parser("benchmark-fetch", help="抓取并入库基金基准指数日线")
    p_bench.add_argument("--fund-code", required=True, help="基金代码，如 006329")
    p_bench.add_argument(
        "--benchmark-code",
        required=True,
        help="指数代码，如 000300 / 000300.SH / sh000300",
    )
    p_bench.add_argument("--start", required=True, help="开始日期 YYYY-MM-DD")
    p_bench.add_argument("--end", required=True, help="结束日期 YYYY-MM-DD")
    p_bench.add_argument("--benchmark-name", required=False, help="指数名称，可选")

    p_bench_all = sub.add_parser(
        "benchmark-fetch-all", help="按 fund_info 全量抓取基金基准指数并入库"
    )
    p_bench_all.add_argument("--start", required=True, help="开始日期 YYYY-MM-DD")
    p_bench_all.add_argument("--end", required=True, help="结束日期 YYYY-MM-DD")
    p_bench_all.add_argument(
        "--limit", type=int, default=None, help="可选：仅处理前 N 只基金用于测试"
    )
    p_bench_all.add_argument(
        "--fallback-benchmark-code",
        default="000300",
        help="fund_info.benchmark 提取不到指数代码时的兜底指数，默认 000300",
    )

    sub.add_parser("fund-fix-duplicates", help="清理基金表重复数据")

    parser.add_argument("--export", action="store_true", help="导出 Excel")
    return parser


def maybe_export(df, prefix: str, do_export: bool):
    """按需导出结果到 Excel。"""
    if do_export and df is not None and not df.empty:
        export_excel(df, prefix)


def to_cn_columns(df, mapping: dict[str, str]):
    """将 DataFrame 列名按映射转为中文。"""
    if df is None or df.empty:
        return df
    return df.rename(columns={k: v for k, v in mapping.items() if k in df.columns})


def print_mysql_connection_hint(err: Exception) -> None:
    """输出数据库连接失败排查提示。"""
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


def render_single_fund_report_md(report: dict) -> str:
    """将单基金结构化报告渲染为 Markdown。"""
    basic = report.get("basic_info", {})
    ret = report.get("return_analysis", {})
    perf = ret.get("performance", {})
    decomp = ret.get("decomposition", [])
    risk = report.get("risk_analysis", {})
    risk_rows = risk.get("metrics", [])
    advice = str(report.get("investment_advice", "")).strip()
    focus_points = report.get("focus_points", [])
    score_summary = report.get("score_summary", {})

    lines: list[str] = []
    start_date = str(basic.get("start_date", ""))
    end_date = str(basic.get("end_date", ""))
    period_years = basic.get("period_years")
    if period_years is None and start_date and end_date:
        try:
            s = pd.to_datetime(start_date)
            e = pd.to_datetime(end_date)
            period_years = max((e - s).days, 1) / 365
        except Exception:
            period_years = 0
    lines.append("## 基本信息")
    lines.append(f"- 基金代码: {basic.get('fund_code', '')}")
    lines.append(f"- 基金名称: {basic.get('fund_name', '')}")
    lines.append(
        f"- 分析期间: {start_date} 至 {end_date}"
        f"（约{float(period_years or 0):.2f}年）"
    )
    lines.append("")
    lines.append("## 收益分析")
    lines.append("### 收益表现")
    lines.append(f"- 累计收益: {perf.get('cumulative_return', 0):.2f}%")
    lines.append(f"- 年化收益: {perf.get('annual_return', 0):.2f}%")
    lines.append(f"- 日均收益: {perf.get('daily_avg_return', 0):.4f}%")
    lines.append("")
    lines.append("### 收益分解")
    lines.append("| 收益来源 | 贡献度 | 说明 |")
    lines.append("|---------|--------|------|")
    for row in decomp:
        lines.append(
            f"| {row.get('source', '')} | {float(row.get('contribution', 0)):.2f}% | {row.get('description', '')} |"
        )
    lines.append("")
    lines.append("## 风险分析")
    lines.append("### 风险指标")
    lines.append("| 指标 | 数值 | 评价 |")
    lines.append("|------|------|------|")
    for row in risk_rows:
        metric = str(row.get("metric", ""))
        val = float(row.get("value", 0))
        suffix = "%" if metric in {"年化波动率", "最大回撤", "VaR(95%)"} else ""
        lines.append(f"| {metric} | {val:.2f}{suffix} | {row.get('judge', '')} |")
    lines.append("")
    lines.append("## 投资建议")
    lines.append(advice or "基于以上分析，建议结合风险承受能力进行配置。")
    if focus_points:
        lines.append("")
        lines.append("重点关注：")
        for p in focus_points:
            lines.append(f"- {p}")
    if score_summary:
        lines.append("")
        lines.append("## 评分结论")
        lines.append(f"- 综合评分（0~100）: {score_summary.get('overall_score', '')}")
        lines.append(f"- 等级: {score_summary.get('grade', '')}")
        tips = score_summary.get("risk_tips", [])
        if tips:
            lines.append(f"- 风险提示: {'；'.join([str(x) for x in tips])}")
        lines.append(
            f"- 是否建议换基: {'是' if score_summary.get('suggest_switch_fund') else '否'}"
        )
    return "\n".join(lines)


def main():
    """命令行入口：路由到各个分析/抓取子命令。"""
    args = build_parser().parse_args()
    db = Database()
    try:
        if args.cmd == "init-db":
            # 初始化数据库结构（建表）。
            db.execute_sql_file(Path("sql") / "schema.sql")
            print("[完成] 数据库表初始化成功")
            return

        # 在main.py中优化命令处理
        if args.cmd == "fund-nav":
            # 创建分析器
            analyzer = FundBasicAnalyzer(db)

            # 支持多种数据格式
            output_format = getattr(args, "format", "table")

            # 获取数据
            result = analyzer.nav_trend_with_visualization(
                args.code, args.start, args.end, output_format
            )

            if output_format == "json":
                import json

                print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
            elif output_format == "markdown":
                print(result)
            else:
                # 默认表格格式
                print("\n" + "=" * 60)
                print(f"基金代码: {args.code}")
                print(f"分析期间: {args.start} 至 {args.end}")
                print("=" * 60)

                trend_cn = to_cn_columns(
                    result["trend"].tail(10),
                    {
                        "fund_code": "基金代码",
                        "fund_name": "基金名称",
                        "nav_date": "净值日期",
                        "unit_nav": "单位净值",
                        "accum_nav": "累计净值",
                        "daily_return": "日收益率",
                        "cumulative_return_pct": "累计收益率(%)",
                        "nav_high": "净值新高",
                        "drawdown_pct": "回撤幅度(%)",
                        "ma20": "20日均线",
                        "vol_20d": "20日波动率",
                        "relative_strength": "相对强弱",
                        "rsi": "RSI",
                        "macd_line": "MACD线(DIF)",
                        "macd_signal": "MACD信号线(DEA)",
                        "macd_hist": "MACD柱状图",
                        "bb_middle": "布林带中轨",
                        "bb_upper": "布林带上轨",
                        "bb_lower": "布林带下轨",
                    },
                )
                metrics_cn = to_cn_columns(
                    result["metrics"],
                    {
                        "fund_code": "基金代码",
                        "start_date": "起始日期",
                        "end_date": "结束日期",
                        "start_nav": "起始净值",
                        "end_nav": "结束净值",
                        "period_return_pct": "区间收益率(%)",
                        "annual_volatility_pct": "年化波动率(%)",
                        "max_drawdown_pct": "最大回撤(%)",
                        "latest_rsi": "最新RSI",
                    },
                )

                print("\n[净值趋势]:")
                print_df(trend_cn)  # 只显示最近10天

                print("\n[风险指标汇总]:")
                print_df(metrics_cn)

                # 显示简单统计
                if not result["trend"].empty:
                    print("\n[净值统计]:")
                    stats = result["trend"]["unit_nav"].describe()
                    print(f"净值范围: {stats['min']:.4f} - {stats['max']:.4f}")
                    print(f"净值均值: {stats['mean']:.4f}")
                    print(f"净值标准差: {stats['std']:.4f}")

            # 导出
            if args.export:
                maybe_export(result["trend"], "fund_nav_trend", args.export)
                maybe_export(result["metrics"], "fund_nav_metrics", args.export)

            return

        # 处理命令: fund-nav（基金净值/波动率/回撤）
        # if args.cmd == "fund-nav":
        #     # 1) 创建分析器（传入数据库连接）
        #     analyzer = FundBasicAnalyzer(db)

        #     # 2) 查询指定基金在起止日期内的净值时间序列
        #     # args.code: 基金代码, args.start/args.end: 查询区间
        #     trend = analyzer.nav_trend(args.code, args.start, args.end)

        #     # 3) 基于净值序列计算风险指标（年化波动率、最大回撤）
        #     metrics = analyzer.calc_volatility_and_drawdown(trend)

        #     # 4) 打印净值明细
        #     print("\n===== NAV TREND =====")
        #     print_df(trend)

        #     # 5) 打印指标汇总
        #     print("\n===== METRICS =====")
        #     print_df(metrics)

        #     # 6) 如果命令带了 --export，则导出 Excel
        #     # 导出文件名前缀分别为 fund_nav_trend / fund_nav_metrics
        #     maybe_export(trend, "fund_nav_trend", args.export)
        #     maybe_export(metrics, "fund_nav_metrics", args.export)

        #     # 当前命令处理结束，返回
        #     return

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

        if args.cmd == "fund-market":
            analyzer = FundMarketAnalyzer(db)
            # 市场面输出分为：真实申赎、估算资金方向、情绪、热点。
            true_market_df = analyzer.true_market_flow_stats(
                periods=max(4, args.days // 5)
            )
            true_snapshot_df = analyzer.true_snapshot_flow_stats(
                days=args.days, as_of=args.as_of
            )
            flow_df = analyzer.recent_flow_stats(days=args.days, as_of=args.as_of)
            sentiment_df = analyzer.recent_sentiment_stats(
                days=args.days, as_of=args.as_of
            )
            hotspot = analyzer.recent_hotspot_stats(
                days=args.days, top=args.top, as_of=args.as_of
            )

            print("\n===== TRUE FLOW (MARKET SUBSCRIBE/REDEEM) =====")
            print_df(true_market_df)
            print("\n===== TRUE FLOW (SNAPSHOT SHARE CHANGE) =====")
            print_df(true_snapshot_df)
            print("\n===== FLOW (PROXY) =====")
            print_df(flow_df)
            print("\n===== SENTIMENT =====")
            print_df(sentiment_df)
            print("\n===== HOTSPOT BY FUND TYPE =====")
            print_df(hotspot["fund_type_hotspot"])
            print("\n===== HOTSPOT BY FUND =====")
            print_df(hotspot["fund_hotspot"])

            maybe_export(true_market_df, "fund_market_true_flow_market", args.export)
            maybe_export(
                true_snapshot_df, "fund_market_true_flow_snapshot", args.export
            )
            maybe_export(flow_df, "fund_market_flow_proxy", args.export)
            maybe_export(sentiment_df, "fund_market_sentiment", args.export)
            maybe_export(
                hotspot["fund_type_hotspot"], "fund_market_hotspot_type", args.export
            )
            maybe_export(
                hotspot["fund_hotspot"], "fund_market_hotspot_fund", args.export
            )
            return

        if args.cmd == "fund-strategy":
            fund_code = args.code_pos or args.code
            if not fund_code:
                print(
                    "[提示] 请提供基金代码，例如: python main.py fund-strategy 006329"
                )
                return
            analyzer = FundStrategyAnalyzer(db)
            # 单基金策略诊断，输出风险预警与同类对比。
            result = analyzer.analyze(
                code=fund_code,
                start_date=args.start,
                end_date=args.end,
                weights=ScoreWeights(
                    ret_weight=args.w_return,
                    risk_weight=args.w_risk,
                    stability_weight=args.w_stability,
                ),
            )
            if not result:
                print("[提示] 数据不足，无法完成评分。请检查基金代码或扩大分析区间。")
                return

            m = result["metrics"]
            mi = result["metric_icons"]

            print(f"\n基金代码：{result['fund_code']}")
            print(f"分析日期：{result['analysis_date']}")
            print(
                "综合评分：{:.0f}/100 {}".format(
                    result["overall_score"], result["risk_level"]
                )
            )
            print("\n[风险预警]")
            for i, alert in enumerate(result["alerts"], start=1):
                print(f"{i}. {alert}")

            print("\n[核心指标对比]")
            metric_df = pd.DataFrame(
                [
                    {
                        "指标": "年化收益(%)",
                        "当前值": round(m["annual_return"], 2),
                        "同类平均": round(m["peer_avg_annual_return"], 2),
                        "评价": mi["annual_return"],
                    },
                    {
                        "指标": "最大回撤(%)",
                        "当前值": round(m["max_drawdown"], 2),
                        "同类平均": round(m["peer_avg_max_drawdown"], 2),
                        "评价": mi["max_drawdown"],
                    },
                    {
                        "指标": "波动率(%)",
                        "当前值": round(m["annual_vol"], 2),
                        "同类平均": round(m["peer_avg_annual_vol"], 2),
                        "评价": mi["annual_vol"],
                    },
                    {
                        "指标": "夏普比率",
                        "当前值": round(m["sharpe"], 2),
                        "同类平均": round(m["peer_avg_sharpe"], 2),
                        "评价": mi["sharpe"],
                    },
                ]
            )
            print_df(metric_df)

            print(f"\n[投资建议] {result['recommendation']}")
            print("[替代基金筛选标准]")
            for i, rule in enumerate(result["alternative_rules"], start=1):
                print(f"{i}. {rule}")
            return

        if args.cmd == "fund-single-analysis":
            analyzer = FundStrategyAnalyzer(db)
            report = analyzer.build_single_fund_report(
                code=args.code,
                start_date=args.start,
                end_date=args.end,
            )
            if not report:
                print("[提示] 数据不足，无法生成单基金分析报告。")
                return
            if args.format == "json":
                import json

                print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
            else:
                print(render_single_fund_report_md(report))
            return

        if args.cmd == "fund-screen-opt":
            analyzer = FundScreeningOptimizer(db)
            # 筛选优化结果包括：候选池、检查清单、定期优化建议。
            res = analyzer.run(lookback_days=args.lookback, top=args.top)
            summary = res["summary"]
            weights = summary["weights"]
            candidate_cn = to_cn_columns(
                res["candidates"],
                {
                    "priority": "优先级",
                    "fund_code": "基金代码",
                    "fund_name": "基金名称",
                    "fund_type": "基金类型",
                    "profile": "风险画像",
                    "pass_base_filter": "通过基础筛选",
                    "strategy_score": "策略总分",
                    "return_score": "收益分",
                    "risk_score": "风险分",
                    "stability_score": "稳定性分",
                    "annual_return": "年化收益(%)",
                    "peer_avg_return": "同类平均年化(%)",
                    "excess_return": "超额收益(%)",
                    "fund_size_100m": "基金规模(亿元)",
                    "manager_tenure_years": "经理任职(年)",
                    "max_drawdown": "最大回撤(%)",
                    "annual_vol": "年化波动率(%)",
                    "obs_days": "样本天数",
                },
            )
            checklist_cn = to_cn_columns(
                res["checklist"],
                {
                    "priority": "优先级",
                    "item": "检查项",
                    "rule": "规则",
                    "status": "状态",
                    "frequency": "频率",
                },
            )
            advice_cn = to_cn_columns(
                res["advice"], {"cycle": "周期", "action": "优化建议"}
            )
            print("\n===== FUND SCREENING OPT SUMMARY =====")
            print(f"市场环境: {summary['regime']}")
            print(
                "动态权重: 收益={:.2f}, 风险={:.2f}, 稳定性={:.2f}".format(
                    weights.ret_weight, weights.risk_weight, weights.stability_weight
                )
            )
            print(f"基础筛选通过数: {summary['candidate_count']}")
            print("\n===== CANDIDATES =====")
            print_df(candidate_cn)
            print("\n===== CHECKLIST =====")
            print_df(checklist_cn)
            print("\n===== PERIODIC OPTIMIZATION ADVICE =====")
            print_df(advice_cn)

            maybe_export(candidate_cn, "fund_screen_opt_candidates", args.export)
            maybe_export(checklist_cn, "fund_screen_opt_checklist", args.export)
            maybe_export(advice_cn, "fund_screen_opt_advice", args.export)
            return

        if args.cmd == "dca-fund":
            bt = DCABacktester(db)
            df = bt.backtest_fund(
                args.code, args.start, args.end, args.amount, args.freq
            )
            print_df(df)
            maybe_export(df, "dca_fund", args.export)
            return

        if args.cmd == "dca-compare":
            bt = DCABacktester(db)
            results = []
            for code in args.funds:
                results.append(
                    bt.backtest_fund(code, args.start, args.end, args.amount, args.freq)
                )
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
                print(
                    f"[导入] fund_holding: {loader.load_fund_holding_csv(args.holding)}"
                )
            if args.manager:
                print(
                    f"[导入] fund_manager: {loader.load_fund_manager_csv(args.manager)}"
                )
            if args.benchmark_index:
                print(
                    "[导入] fund_benchmark_index: "
                    f"{loader.load_fund_benchmark_index_csv(args.benchmark_index)}"
                )
            return

        if args.cmd == "fund-fetch-all":
            fetcher = FundFetcher(db)
            collector = FundCollectionService(fetcher)
            # 一次性拉取：基础信息、净值、经理、持仓、规模（可选）。
            stats = collector.collect(
                FundCollectionOptions(
                    start_date=args.start,
                    end_date=args.end,
                    workers=args.workers,
                    limit=args.limit,
                    with_holding=args.with_holding,
                    holding_years=args.holding_years,
                    with_scale=args.with_scale,
                )
            )
            print("[完成] 基金数据拉取结果:")
            for k, v in stats.items():
                print(f"  - {k}: {v}")
            return

        if args.cmd == "fund-fetch-inc":
            fetcher = FundFetcher(db)
            collector = FundCollectionService(fetcher)
            if args.daily_at:
                print(f"[启动] 每日定时增量抓取已启动，执行时间: {args.daily_at}")
                collector.run_daily_incremental(
                    daily_at=args.daily_at,
                    lookback_days=args.lookback_days,
                    workers=args.workers,
                    limit=args.limit,
                    with_holding=args.with_holding,
                    holding_years=args.holding_years,
                    with_scale=args.with_scale,
                    run_immediately=args.run_immediately,
                )
                return

            stats = collector.collect_incremental(
                as_of=args.as_of,
                lookback_days=args.lookback_days,
                workers=args.workers,
                limit=args.limit,
                with_holding=args.with_holding,
                holding_years=args.holding_years,
                with_scale=args.with_scale,
            )
            print("[完成] 基金增量抓取结果:")
            for k, v in stats.items():
                print(f"  - {k}: {v}")
            return

        if args.cmd == "benchmark-fetch":
            fetcher = FundFetcher(db)
            n = fetcher.sync_fund_benchmark_index(
                fund_code=args.fund_code,
                benchmark_code=args.benchmark_code,
                start_date=args.start,
                end_date=args.end,
                benchmark_name=args.benchmark_name,
            )
            print("[完成] 基准指数抓取入库结果:")
            print(f"  - fund_code: {args.fund_code}")
            print(f"  - benchmark_code: {args.benchmark_code}")
            print(f"  - start: {args.start}")
            print(f"  - end: {args.end}")
            print(f"  - rows_written: {n}")
            return

        if args.cmd == "benchmark-fetch-all":
            fetcher = FundFetcher(db)
            stats = fetcher.sync_all_fund_benchmark_index(
                start_date=args.start,
                end_date=args.end,
                limit=args.limit,
                fallback_benchmark_code=args.fallback_benchmark_code,
            )
            print("[完成] 全量基准指数抓取入库结果:")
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
