from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd


def print_df(df: pd.DataFrame, max_rows: int = 20) -> None:
    if df.empty:
        print("[提示] 无数据")
        return
    print(df.head(max_rows).to_string(index=False))


def export_excel(df: pd.DataFrame, file_prefix: str, output_dir: str = "outputs") -> Path:
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    filename = f"{file_prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    path = Path(output_dir) / filename
    df.to_excel(path, index=False)
    print(f"[导出] {path}")
    return path
