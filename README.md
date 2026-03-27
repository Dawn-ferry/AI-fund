# A股 + 公募基金量化分析系统（Python + Baostock + MySQL）

## 1. 项目功能
- A股历史日线数据：批量下载、增量更新、自动去重、清洗
- A股当日行情分析：涨幅/跌幅/成交量/换手率排行榜（实时接口调用，不入库）
- A股自定义筛选：按时间、涨跌幅、成交量、换手率、价格多条件筛选
- 基金基础分析：净值走势、波动率、最大回撤
- 基金持仓与调仓分析：新增/剔除/增持/减持
- 基金经理业绩排名：自定义周期收益率 + 回撤字段
- 定投回测：支持基金/股票，按金额+周期回测，并可多标的对比最优
- 所有分析结果：控制台打印 + 可选导出 Excel

## 2. 目录结构
- `main.py`：命令行入口
- `config.py`：MySQL 配置
- `db.py`：数据库连接与执行
- `sql/schema.sql`：建表 SQL
- `data/stock_data_manager.py`：A股历史数据管理
- `data/realtime_analyzer.py`：A股当日行情排行
- `data/fund_data_loader.py`：基金 CSV 导入
- `data/fund_fetcher.py`：基金数据自动拉取（全量/增量）
- `analysis/stock_custom_analyzer.py`：A股自定义筛选
- `analysis/fund_basic_analyzer.py`：基金净值/波动率/回撤
- `analysis/fund_holding_analyzer.py`：基金持仓与调仓分析
- `analysis/fund_manager_analyzer.py`：基金经理业绩排名
- `analysis/dca_backtester.py`：定投回测
- `utils/exporter.py`：打印与 Excel 导出
- `utils/cleaner.py`：行情数据清洗

## 3. 环境准备
推荐 Python 3.10+（Python 3.14 也可）。

```bash
pip install -r requirements.txt
```

配置 MySQL 连接（可选，不配则用默认值）：
- `MYSQL_HOST`（默认 `127.0.0.1`）
- `MYSQL_PORT`（默认 `3306`）
- `MYSQL_USER`（默认 `root`）
- `MYSQL_PASSWORD`（默认 `123456`）
- `MYSQL_DATABASE`（默认 `quant_analysis`）
- `BAOSTOCK_SOCKET_TIMEOUT`（默认 `60` 秒，单次网络请求超时）
- `STOCK_BATCH_WORKERS`（默认 `4`，批量下载并行进程数）

## 4. 初始化数据库
```bash
python main.py init-db
```

建表 SQL 文件：`sql/schema.sql`

## 5. A股历史数据管理
1) 批量下载：
```bash
python main.py stock-batch --start 2018-01-01 --end 2026-03-25
# 小样本验证
python main.py stock-batch --start 2026-03-01 --end 2026-03-25 --codes sh.600000 sz.000001
```

2) 增量更新：
```bash
python main.py stock-inc --end 2026-03-25
# 小样本增量
python main.py stock-inc --end 2026-03-25 --codes sh.600000 sz.000001
```

说明：
- `stock_daily` 表唯一键 `(stock_code, trade_date)`，自动去重
- 清洗逻辑包含：空值过滤、数值转换、价格区间校验、重复记录去重

## 6. A股当日实时行情排行（不入库）
```bash
python main.py stock-realtime --date 2026-03-25 --top 20 --export
```

## 7. A股自定义筛选
```bash
python main.py stock-screen --start 2026-01-01 --end 2026-03-25 --min-pct 3 --min-turn 5 --max-price 50 --export
```

## 8. 基金数据导入（CSV）
本系统基金分析基于本地库，先导入 CSV：

```bash
python main.py fund-load --info data/fund_info.csv --nav data/fund_nav.csv --holding data/fund_holding.csv --manager data/fund_manager.csv
```

CSV 最低字段要求：
- `fund_info.csv`：`fund_code,fund_name`
- `fund_nav.csv`：`fund_code,nav_date,unit_nav`
- `fund_holding.csv`：`fund_code,report_period,stock_code`
- `fund_manager.csv`：`fund_code,manager_name,start_date`

可选补充字段请参考 `sql/schema.sql` 对应列名。

## 8.1 基金数据自动拉取（推荐）
可直接拉取基金基础信息、基金净值、基金经理数据并入库：

```bash
python main.py fund-fetch-all --start 2024-01-01 --end 2026-03-25 --workers 8
```

调试小样本（先验证链路）：

```bash
python main.py fund-fetch-all --start 2026-03-01 --end 2026-03-25 --limit 100 --workers 4
```

若需要同时拉取基金持仓（耗时较长）：

```bash
python main.py fund-fetch-all --start 2024-01-01 --end 2026-03-25 --workers 8 --with-holding --holding-years 2024 2025
```

## 9. 基金分析
1) 基金基础行情（净值、走势、波动率、最大回撤）：
```bash
python main.py fund-nav --code 000001 --start 2024-01-01 --end 2026-03-25 --export
```

2) 基金持仓：
```bash
python main.py fund-holding --code 000001 --period 2025Q4 --export
```

3) 调仓分析（新增/剔除/增持/减持）：
```bash
python main.py fund-rebalance --code 000001 --old 2025Q3 --new 2025Q4 --export
```

4) 基金经理业绩排名：
```bash
python main.py fund-manager-rank --start 2025-01-01 --end 2026-03-25 --export
```

## 10. 定投回测
1) 股票定投：
```bash
python main.py dca-stock --code sh.600519 --start 2020-01-01 --end 2026-03-25 --amount 1000 --freq M --export
```

2) 基金定投：
```bash
python main.py dca-fund --code 000001 --start 2020-01-01 --end 2026-03-25 --amount 1000 --freq M --export
```

3) 多标的对比最优：
```bash
python main.py dca-compare --stocks sh.600519 sz.000858 --funds 000001 110011 --start 2020-01-01 --end 2026-03-25 --amount 1000 --freq M --export
```

## 11. Excel 导出
所有分析命令附加 `--export` 参数会把结果写入 `outputs/` 目录。

## 12. 常见问题
- `metadata-generation-failed (pandas)`：通常是固定了过老 pandas 版本。当前 `requirements.txt` 已改为 `pandas>=2.3.3`，直接重新执行 `pip install -r requirements.txt` 即可。
- Baostock 数据可用性受交易日与接口更新节奏影响；非交易日可能无“当日”数据
- 实时/当日行情只做接口分析，不入库
- 首次全量下载数据量大，建议分年份或分批执行





