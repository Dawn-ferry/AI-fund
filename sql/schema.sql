CREATE DATABASE IF NOT EXISTS quant_analysis DEFAULT CHARACTER SET utf8mb4;
USE quant_analysis;

CREATE TABLE IF NOT EXISTS stock_daily (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    stock_code VARCHAR(16) NOT NULL COMMENT '证券代码，如 sh.600000',
    stock_name VARCHAR(64) NULL COMMENT '股票名称',
    trade_date DATE NOT NULL COMMENT '交易日期',
    open DECIMAL(16,4) NULL COMMENT '开盘价',
    high DECIMAL(16,4) NULL COMMENT '最高价',
    low DECIMAL(16,4) NULL COMMENT '最低价',
    close DECIMAL(16,4) NULL COMMENT '收盘价',
    volume BIGINT NULL COMMENT '成交量',
    amount DECIMAL(20,2) NULL COMMENT '成交额',
    turn DECIMAL(10,4) NULL COMMENT '换手率',
    pct_chg DECIMAL(10,4) NULL COMMENT '涨跌幅',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_code_date (stock_code, trade_date),
    KEY idx_trade_date (trade_date),
    KEY idx_code (stock_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='A股日线行情';

CREATE TABLE IF NOT EXISTS fund_info (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    fund_code VARCHAR(16) NOT NULL,
    fund_name VARCHAR(128) NOT NULL,
    fund_type VARCHAR(64) NULL,
    setup_date DATE NULL,
    risk_level VARCHAR(32) NULL,
    benchmark VARCHAR(255) NULL,
    management_company VARCHAR(128) NULL,
    custodian VARCHAR(128) NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_fund_code (fund_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='基金基础信息';

CREATE TABLE IF NOT EXISTS fund_nav (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    fund_code VARCHAR(16) NOT NULL,
    nav_date DATE NOT NULL,
    unit_nav DECIMAL(16,6) NOT NULL COMMENT '单位净值',
    accum_nav DECIMAL(16,6) NULL COMMENT '累计净值',
    daily_return DECIMAL(10,4) NULL COMMENT '日增长率(%)',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_fund_nav (fund_code, nav_date),
    KEY idx_nav_date (nav_date),
    CONSTRAINT fk_fund_nav_info FOREIGN KEY (fund_code) REFERENCES fund_info(fund_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='基金净值';

CREATE TABLE IF NOT EXISTS fund_holding (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    fund_code VARCHAR(16) NOT NULL,
    report_period VARCHAR(16) NOT NULL COMMENT '报告期，如 2024Q4',
    stock_code VARCHAR(16) NOT NULL,
    stock_name VARCHAR(128) NULL,
    shares DECIMAL(20,2) NULL COMMENT '持股数量',
    market_value DECIMAL(20,2) NULL COMMENT '持仓市值',
    holding_ratio DECIMAL(10,4) NULL COMMENT '占基金净值比(%)',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_fund_holding (fund_code, report_period, stock_code),
    KEY idx_holding_period (report_period),
    CONSTRAINT fk_fund_holding_info FOREIGN KEY (fund_code) REFERENCES fund_info(fund_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='基金持仓';

CREATE TABLE IF NOT EXISTS fund_manager (
    id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
    fund_code VARCHAR(16) NOT NULL,
    manager_name VARCHAR(64) NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NULL,
    tenure_return DECIMAL(10,4) NULL COMMENT '任职回报(%)',
    annual_return DECIMAL(10,4) NULL COMMENT '年化回报(%)',
    max_drawdown DECIMAL(10,4) NULL COMMENT '最大回撤(%)',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_fund_manager (fund_code, manager_name, start_date),
    KEY idx_manager_name (manager_name),
    CONSTRAINT fk_fund_manager_info FOREIGN KEY (fund_code) REFERENCES fund_info(fund_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='基金经理';
