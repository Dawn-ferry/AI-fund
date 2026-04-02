"""数据采集与加载包。

模块用途：
- `fund_fetcher`：负责基金数据的抓取、清洗、入库与去重。
- `fund_collection_service`：负责多阶段采集流程编排与容错降级。
- `fund_data_loader`：负责本地 CSV 数据导入数据库。
"""
