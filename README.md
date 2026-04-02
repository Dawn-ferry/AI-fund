# 基金量化分析系统（Python + AkShare + MySQL）

## 功能
- 基金基础信息/净值/经理/持仓数据入库
- 基金市场统计：资金方向（真实申赎 + 估算）、情绪、热点
- 单基金策略诊断：综合评分、风险预警、同类对比、投资建议
- 基金筛选策略优化：动态权重、分类差异化、检查清单、周期优化建议
- 基金定投回测与多基金对比

## 初始化
```bash
python main.py init-db
```

## 数据抓取
```bash
# 全量抓取
python main.py fund-fetch-all --start 2025-01-01 --end 2026-03-31 --workers 8 --with-scale

# 增量抓取（只抓最近数据，默认回看 7 天）
python main.py fund-fetch-inc --as-of 2026-04-02 --lookback-days 7 --workers 8 --with-scale

# 每日定时增量抓取（常驻进程）
python main.py fund-fetch-inc --daily-at 18:30 --lookback-days 7 --workers 8 --with-scale --run-immediately
```

## 常用分析命令
```bash  
# 基金净值/波动/回撤  
python main.py fund-nav --code 006329 --start 2025-01-01 --end 2026-03-31

# 基金市场统计
python main.py fund-market --days 20 --top 10

# 单基金策略诊断
python main.py fund-strategy 006329

# 单基金分析报告（Markdown）
python main.py fund-single-analysis --code 003096 --start 2026-02-25 --end 2026-03-31 --format markdown

# 单基金分析报告（JSON）
python main.py fund-single-analysis --code 006329 --start 2025-01-01 --end 2026-03-31 --format json

# 基金筛选策略优化
python main.py fund-screen-opt --lookback 60 --top 20

# 基金定投
python main.py dca-fund --code 006329 --start 2025-01-01 --end 2026-03-31 --amount 1000 --freq M

# 多基金对比
python main.py dca-compare --funds 006329 110011 --start 2025-01-01 --end 2026-03-31 --amount 1000 --freq M
```

## 导出
所有分析命令可加 `--export`，结果写入 `outputs/`。
