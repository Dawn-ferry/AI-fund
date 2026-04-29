CREATE DATABASE IF NOT EXISTS quant_analysis DEFAULT CHARACTER SET utf8mb4;
USE quant_analysis;

CREATE TABLE IF NOT EXISTS fund_info (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT COMMENT '主键ID',
    fund_code VARCHAR(16) NOT NULL COMMENT '基金代码',
    fund_name VARCHAR(128) NOT NULL COMMENT '基金名称',
    fund_type VARCHAR(64) NULL COMMENT '基金类型',
    setup_date DATE NULL COMMENT '成立日期',
    risk_level VARCHAR(32) NULL COMMENT '风险等级',
    benchmark VARCHAR(255) NULL COMMENT '业绩比较基准',
    management_company VARCHAR(128) NULL COMMENT '管理人',
    custodian VARCHAR(128) NULL COMMENT '托管人',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uk_fund_code (fund_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='基金基础信息';

CREATE TABLE IF NOT EXISTS fund_nav (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT COMMENT '主键ID',
    fund_code VARCHAR(16) NOT NULL COMMENT '基金代码',
    nav_date DATE NOT NULL COMMENT '净值日期',
    unit_nav DECIMAL(16,6) NOT NULL COMMENT '单位净值',
    accum_nav DECIMAL(16,6) NULL COMMENT '累计净值',
    daily_return DECIMAL(10,4) NULL COMMENT '日增长率(%)',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uk_fund_nav (fund_code, nav_date),
    KEY idx_nav_date (nav_date),
    CONSTRAINT fk_fund_nav_info FOREIGN KEY (fund_code) REFERENCES fund_info(fund_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='基金净值';

CREATE TABLE IF NOT EXISTS fund_benchmark_index (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT COMMENT '主键ID',
    fund_code VARCHAR(16) NOT NULL COMMENT '基金代码',
    benchmark_code VARCHAR(32) NOT NULL COMMENT '基准指数代码',
    benchmark_name VARCHAR(128) NULL COMMENT '基准指数名称',
    nav_date DATE NOT NULL COMMENT '交易日期',
    close_value DECIMAL(16,6) NULL COMMENT '指数收盘点位',
    daily_return DECIMAL(10,4) NULL COMMENT '指数日涨跌幅(%)',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uk_fund_benchmark_index (fund_code, nav_date),
    KEY idx_benchmark_code_date (benchmark_code, nav_date),
    KEY idx_fund_benchmark_date (fund_code, nav_date),
    CONSTRAINT fk_fund_benchmark_info FOREIGN KEY (fund_code) REFERENCES fund_info(fund_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='基金对应基准指数行情（用于Alpha计算）';

CREATE TABLE IF NOT EXISTS fund_holding (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT COMMENT '主键ID',
    fund_code VARCHAR(16) NOT NULL COMMENT '基金代码',
    report_period VARCHAR(16) NOT NULL COMMENT '报告期，如 2024Q4',
    stock_code VARCHAR(16) NOT NULL COMMENT '持仓证券代码',
    stock_name VARCHAR(128) NULL COMMENT '持仓证券名称',
    shares DECIMAL(20,2) NULL COMMENT '持股数量',
    market_value DECIMAL(20,2) NULL COMMENT '持仓市值',
    holding_ratio DECIMAL(10,4) NULL COMMENT '占基金净值比(%)',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uk_fund_holding (fund_code, report_period, stock_code),
    KEY idx_holding_period (report_period),
    CONSTRAINT fk_fund_holding_info FOREIGN KEY (fund_code) REFERENCES fund_info(fund_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='基金持仓';

CREATE TABLE IF NOT EXISTS fund_manager (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT COMMENT '主键ID',
    fund_code VARCHAR(16) NOT NULL COMMENT '基金代码',
    manager_name VARCHAR(64) NOT NULL COMMENT '基金经理姓名',
    start_date DATE NOT NULL COMMENT '任职开始日期',
    end_date DATE NULL COMMENT '任职结束日期',
    tenure_return DECIMAL(10,4) NULL COMMENT '任职回报(%)',
    annual_return DECIMAL(10,4) NULL COMMENT '年化回报(%)',
    max_drawdown DECIMAL(10,4) NULL COMMENT '最大回撤(%)',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uk_fund_manager (fund_code, manager_name, start_date),
    KEY idx_manager_name (manager_name),
    CONSTRAINT fk_fund_manager_info FOREIGN KEY (fund_code) REFERENCES fund_info(fund_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='基金经理';

CREATE TABLE IF NOT EXISTS fund_scale_market (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT COMMENT '主键ID',
    stat_date DATE NOT NULL COMMENT '统计截止日',
    fund_count INT NULL COMMENT '基金家数',
    period_subscribe DECIMAL(20,2) NULL COMMENT '期间申购(亿份)',
    period_redeem DECIMAL(20,2) NULL COMMENT '期间赎回(亿份)',
    end_total_share DECIMAL(20,2) NULL COMMENT '期末总份额(亿份)',
    end_net_asset DECIMAL(20,2) NULL COMMENT '期末净资产(亿元)',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uk_fund_scale_market_date (stat_date),
    KEY idx_fund_scale_market_date (stat_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='公募基金市场规模与申赎';

CREATE TABLE IF NOT EXISTS fund_scale_snapshot (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT COMMENT '主键ID',
    fund_code VARCHAR(16) NOT NULL COMMENT '基金代码',
    stat_date DATE NOT NULL COMMENT '更新日期',
    fund_name VARCHAR(128) NULL COMMENT '基金简称',
    unit_nav DECIMAL(16,6) NULL COMMENT '单位净值',
    latest_total_shares DECIMAL(24,2) NULL COMMENT '最近总份额',
    total_raised_scale DECIMAL(24,2) NULL COMMENT '总募集规模',
    manager_name VARCHAR(64) NULL COMMENT '基金经理',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uk_fund_scale_snapshot (fund_code, stat_date),
    KEY idx_fund_scale_snapshot_date (stat_date),
    CONSTRAINT fk_fund_scale_snapshot_info FOREIGN KEY (fund_code) REFERENCES fund_info(fund_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='基金份额快照';
