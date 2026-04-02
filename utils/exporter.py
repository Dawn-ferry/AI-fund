from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd


def print_df(df: pd.DataFrame, max_rows: int = 20) -> None:
    """控制台打印 DataFrame（限制最大行数）。"""
    if df.empty:
        print("[提示] 无数据")
        return
    print(df.head(max_rows).to_string(index=False))


def export_excel(df: pd.DataFrame, file_prefix: str, output_dir: str = "outputs") -> Path:
    """将 DataFrame 导出为带时间戳的 Excel 文件。"""
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    filename = f"{file_prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    path = Path(output_dir) / filename
    df.to_excel(path, index=False)
    print(f"[导出] {path}")
    return path
