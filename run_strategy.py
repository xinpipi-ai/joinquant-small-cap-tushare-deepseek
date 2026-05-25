from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

try:
    import tushare as ts
except ImportError as exc:
    raise SystemExit("Missing dependency: python3 -m pip install -r requirements.txt") from exc


ROOT = Path(__file__).resolve().parent
CACHE_DIR = ROOT / "data" / "cache"
OUTPUT_DIR = ROOT / "outputs"
DATE_FMT = "%Y%m%d"
CN_TZ = ZoneInfo("Asia/Shanghai")

BAD_INDUSTRY_NAMES = {"银行", "有色金属", "煤炭", "钢铁"}


@dataclass(frozen=True)
class Config:
    end_date: str
    lookback_days: int
    target_count: int
    group_num: int
    min_listing_days: int
    sleep: float


def read_env_value(key: str) -> str | None:
    value = os.getenv(key)
    if value:
        return value
    env_path = ROOT / ".env"
    if not env_path.exists():
        return None
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() == key:
            return value.strip().strip('"').strip("'")
    return None


def read_tushare_token() -> str:
    token = read_env_value("TUSHARE_TOKEN") or read_env_value("TUSHARE_API_KEY")
    if not token:
        raise RuntimeError("Missing TUSHARE_TOKEN. Put it in .env or export it in your shell.")
    return token


def pro_api():
    return ts.pro_api(read_tushare_token())


def cache_path(name: str) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR / f"{name}.csv"


def read_cache(name: str) -> pd.DataFrame | None:
    path = cache_path(name)
    if not path.exists():
        return None
    return pd.read_csv(path, dtype={"trade_date": str, "cal_date": str, "list_date": str})


def write_cache(name: str, df: pd.DataFrame) -> pd.DataFrame:
    path = cache_path(name)
    df.to_csv(path, index=False)
    return df


def call_with_retry(func, sleep: float, **kwargs) -> pd.DataFrame:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            df = func(**kwargs)
            time.sleep(sleep)
            return df if df is not None else pd.DataFrame()
        except Exception as exc:  # noqa: BLE001 - Tushare raises generic exceptions.
            last_error = exc
            time.sleep(max(1.0, sleep * (attempt + 2)))
    raise last_error  # type: ignore[misc]


def today_yyyymmdd() -> str:
    return datetime.now(CN_TZ).strftime(DATE_FMT)


def trade_dates(pro, cfg: Config) -> list[str]:
    start = (datetime.strptime(cfg.end_date, DATE_FMT) - timedelta(days=140)).strftime(DATE_FMT)
    key = f"trade_cal_{start}_{cfg.end_date}"
    cached = read_cache(key)
    if cached is None:
        cached = write_cache(
            key,
            call_with_retry(
                pro.trade_cal,
                cfg.sleep,
                exchange="SSE",
                start_date=start,
                end_date=cfg.end_date,
                is_open="1",
            ),
        )
    dates = sorted(cached["cal_date"].astype(str).tolist())
    return dates[-max(cfg.lookback_days + 5, 30) :]


def latest_trade_date(dates: list[str], end_date: str) -> str:
    valid = [date for date in dates if date <= end_date]
    if not valid:
        raise RuntimeError(f"No open trade date found on or before {end_date}.")
    return valid[-1]


def latest_trade_date_with_quotes(pro, dates: list[str], cfg: Config) -> tuple[str, pd.DataFrame]:
    """Tushare calendar can be ahead of quote availability intraday; step back if needed."""
    for trade_date in reversed([date for date in dates if date <= cfg.end_date]):
        close_df = daily_close_on(pro, trade_date, cfg.sleep)
        basic = daily_basic_on(pro, trade_date, cfg.sleep)
        if not close_df.empty and not basic.empty:
            return trade_date, basic
    raise RuntimeError(f"No quote/basic data found on or before {cfg.end_date}.")


def stock_universe(pro, sleep: float) -> pd.DataFrame:
    cached = read_cache("stock_basic_L")
    if cached is None:
        cached = write_cache(
            "stock_basic_L",
            call_with_retry(
                pro.stock_basic,
                sleep,
                list_status="L",
                fields="ts_code,symbol,name,area,industry,market,exchange,list_date",
            ),
        )
    out = cached.copy()
    out["list_date"] = out["list_date"].astype(str)
    out = out[~out["name"].fillna("").str.contains("ST|退", regex=True)]
    out = out[~out["ts_code"].str.startswith(("4", "8", "68"))]
    out = out[~out["ts_code"].str.endswith(".BJ")]
    out = out[out["exchange"].fillna("") != "BSE"]
    return out


def industry_members(pro, sleep: float) -> pd.DataFrame:
    cached = read_cache("sw2021_l1_members")
    if cached is not None:
        return cached

    industries = call_with_retry(pro.index_classify, sleep, level="L1", src="SW2021")
    frames: list[pd.DataFrame] = []
    for _, row in industries.iterrows():
        members = call_with_retry(pro.index_member_all, sleep, l1_code=row["index_code"], is_new="Y")
        if members.empty:
            continue
        frames.append(members[["ts_code", "l1_code", "l1_name"]].drop_duplicates())
    if not frames:
        raise RuntimeError("No SW2021 L1 industry members returned from Tushare.")
    return write_cache("sw2021_l1_members", pd.concat(frames, ignore_index=True).drop_duplicates("ts_code"))


def daily_basic_on(pro, trade_date: str, sleep: float) -> pd.DataFrame:
    key = f"daily_basic_{trade_date}"
    cached = read_cache(key)
    if cached is not None:
        return cached
    return write_cache(
        key,
        call_with_retry(
            pro.daily_basic,
            sleep,
            trade_date=trade_date,
            fields="ts_code,trade_date,close,total_mv,circ_mv,turnover_rate,pe_ttm,pb",
        ),
    )


def daily_close_on(pro, trade_date: str, sleep: float) -> pd.DataFrame:
    key = f"daily_close_{trade_date}"
    cached = read_cache(key)
    if cached is not None:
        return cached
    return write_cache(
        key,
        call_with_retry(pro.daily, sleep, trade_date=trade_date, fields="ts_code,trade_date,close"),
    )


def close_window(pro, dates: list[str], sleep: float, lookback_days: int) -> pd.DataFrame:
    frames = [daily_close_on(pro, date, sleep) for date in dates[-lookback_days:]]
    frames = [frame for frame in frames if not frame.empty]
    if not frames:
        raise RuntimeError("No daily close data returned.")
    return pd.concat(frames, ignore_index=True)


def above_ma20(close_df: pd.DataFrame, trade_date: str) -> pd.DataFrame:
    pivot = close_df.pivot(index="ts_code", columns="trade_date", values="close").sort_index(axis=1)
    if trade_date not in pivot.columns:
        raise RuntimeError(f"Close window does not contain latest trade date {trade_date}.")
    ma20 = pivot.iloc[:, -20:].mean(axis=1)
    latest_close = pivot[trade_date]
    out = pd.DataFrame(
        {
            "ts_code": latest_close.index,
            "close": latest_close.values,
            "ma20": ma20.reindex(latest_close.index).values,
        }
    )
    out["above_ma20"] = out["close"] > out["ma20"]
    return out.dropna(subset=["close", "ma20"])


def industry_breadth(above: pd.DataFrame, members: pd.DataFrame) -> pd.DataFrame:
    frame = above.merge(members, on="ts_code", how="inner")
    result = (
        frame.groupby(["l1_code", "l1_name"], as_index=False)
        .agg(stock_count=("ts_code", "count"), above_count=("above_ma20", "sum"), breadth=("above_ma20", "mean"))
        .sort_values("breadth", ascending=False)
    )
    result["breadth"] = result["breadth"] * 100
    return result.reset_index(drop=True)


def market_cap_group_breadth(above: pd.DataFrame, daily_basic: pd.DataFrame, group_num: int) -> pd.DataFrame:
    frame = above.merge(daily_basic[["ts_code", "total_mv"]], on="ts_code", how="inner")
    frame = frame.dropna(subset=["total_mv"]).sort_values("total_mv", ascending=False).reset_index(drop=True)
    groups = np.array_split(frame, group_num)
    rows = []
    for index, group in enumerate(groups, start=1):
        rows.append(
            {
                "group": index,
                "stock_count": int(len(group)),
                "avg_total_mv": float(group["total_mv"].mean()) if len(group) else 0.0,
                "breadth": float(group["above_ma20"].mean() * 100) if len(group) else 0.0,
            }
        )
    return pd.DataFrame(rows).sort_values("breadth", ascending=False).reset_index(drop=True)


def is_bad_industry(name: str) -> bool:
    return any(keyword in str(name) for keyword in BAD_INDUSTRY_NAMES)


def pick_small_caps(
    cfg: Config,
    trade_date: str,
    universe: pd.DataFrame,
    members: pd.DataFrame,
    daily_basic: pd.DataFrame,
) -> pd.DataFrame:
    min_list_date = datetime.strptime(trade_date, DATE_FMT) - timedelta(days=cfg.min_listing_days)
    listed = universe[pd.to_datetime(universe["list_date"], format=DATE_FMT, errors="coerce") <= min_list_date]
    frame = (
        daily_basic.merge(listed[["ts_code", "name", "market", "exchange", "list_date"]], on="ts_code", how="inner")
        .merge(members, on="ts_code", how="left")
        .replace([np.inf, -np.inf], np.nan)
    )
    frame = frame.dropna(subset=["circ_mv"])
    frame = frame.sort_values("circ_mv", ascending=True)
    columns = [
        "ts_code",
        "name",
        "l1_name",
        "circ_mv",
        "total_mv",
        "turnover_rate",
        "pe_ttm",
        "pb",
        "list_date",
    ]
    return frame[columns].head(cfg.target_count).reset_index(drop=True)


def to_markdown_table(df: pd.DataFrame) -> str:
    if df.empty:
        return "_No rows._"
    rows = ["| " + " | ".join(df.columns) + " |", "|" + "|".join(["---"] * len(df.columns)) + "|"]
    for _, row in df.iterrows():
        values = []
        for value in row:
            if isinstance(value, float):
                values.append(f"{value:.2f}")
            else:
                values.append("" if pd.isna(value) else str(value))
        rows.append("| " + " | ".join(values) + " |")
    return "\n".join(rows)


def write_outputs(
    payload: dict,
    active_picks: pd.DataFrame,
    candidates_if_allowed: pd.DataFrame,
    industry: pd.DataFrame,
    groups: pd.DataFrame,
) -> tuple[Path, Path]:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    json_path = OUTPUT_DIR / "signal.json"
    md_path = OUTPUT_DIR / "current_signal.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        "# Small-Cap Market Breadth Signal",
        "",
        f"Trade date: `{payload['trade_date']}`",
        f"Final action: `{payload['final_action']}`",
        "",
        "## Timing",
        "",
        f"- Industry timing: `{payload['industry_timing']['action']}`; top industry: {payload['industry_timing']['top_industry_name']} ({payload['industry_timing']['top_breadth']:.2f}%).",
        f"- Market-cap timing: `{payload['market_cap_timing']['action']}`; top group: {payload['market_cap_timing']['top_group']} ({payload['market_cap_timing']['top_breadth']:.2f}%).",
        "",
        "## Active Picks",
        "",
        to_markdown_table(active_picks),
        "",
        "## Small-Cap Candidates If Timing Allowed",
        "",
        to_markdown_table(candidates_if_allowed),
        "",
        "## Top Industry Breadth",
        "",
        to_markdown_table(industry.head(10)),
        "",
        "## Market-Cap Group Breadth",
        "",
        to_markdown_table(groups),
        "",
    ]
    md_path.write_text("\n".join(md), encoding="utf-8")
    return json_path, md_path


def run(cfg: Config) -> tuple[dict, Path, Path]:
    pro = pro_api()
    dates = trade_dates(pro, cfg)
    latest_trade_date(dates, cfg.end_date)
    universe = stock_universe(pro, cfg.sleep)
    members = industry_members(pro, cfg.sleep)
    trade_date, basic = latest_trade_date_with_quotes(pro, dates, cfg)
    quote_dates = [date for date in dates if date <= trade_date]
    closes = close_window(pro, quote_dates, cfg.sleep, cfg.lookback_days)
    above = above_ma20(closes, trade_date)

    industry = industry_breadth(above, members)
    groups = market_cap_group_breadth(above, basic, cfg.group_num)

    top_industry = industry.iloc[0].to_dict()
    top_group = groups.iloc[0].to_dict()
    industry_block = is_bad_industry(str(top_industry["l1_name"]))
    group_block = int(top_group["group"]) == 1

    final_action = "empty" if industry_block or group_block else "hold_small_caps"
    candidates_if_allowed = pick_small_caps(cfg, trade_date, universe, members, basic)
    active_picks = candidates_if_allowed if final_action != "empty" else candidates_if_allowed.iloc[0:0].copy()

    payload = {
        "trade_date": trade_date,
        "final_action": final_action,
        "industry_timing": {
            "action": "empty" if industry_block else "allow",
            "top_industry_code": top_industry["l1_code"],
            "top_industry_name": top_industry["l1_name"],
            "top_breadth": float(top_industry["breadth"]),
        },
        "market_cap_timing": {
            "action": "empty" if group_block else "allow",
            "top_group": int(top_group["group"]),
            "top_breadth": float(top_group["breadth"]),
        },
        "active_picks": active_picks.to_dict(orient="records"),
        "candidates_if_timing_allowed": candidates_if_allowed.to_dict(orient="records"),
        "picks": active_picks.to_dict(orient="records"),
        "industry_breadth_top10": industry.head(10).to_dict(orient="records"),
        "market_cap_group_breadth": groups.to_dict(orient="records"),
        "notes": [
            "Industry timing blocks when bank, nonferrous metals, coal, or steel has the highest breadth.",
            "Market-cap timing blocks when the largest-cap group has the highest breadth.",
            "This local version is a signal and candidate generator, not a full execution backtest.",
        ],
    }
    json_path, md_path = write_outputs(payload, active_picks, candidates_if_allowed, industry, groups)
    return payload, json_path, md_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run local Tushare small-cap market breadth signal.")
    parser.add_argument("--end-date", default=today_yyyymmdd(), help="Use latest trade day on or before YYYYMMDD.")
    parser.add_argument("--lookback-days", type=int, default=25, help="Trading-day close window for MA20.")
    parser.add_argument("--target-count", type=int, default=10)
    parser.add_argument("--group-num", type=int, default=10)
    parser.add_argument("--min-listing-days", type=int, default=250)
    parser.add_argument("--sleep", type=float, default=0.12)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = Config(
        end_date=args.end_date,
        lookback_days=args.lookback_days,
        target_count=args.target_count,
        group_num=args.group_num,
        min_listing_days=args.min_listing_days,
        sleep=args.sleep,
    )
    payload, json_path, md_path = run(cfg)
    print(f"Trade date: {payload['trade_date']}")
    print(f"Final action: {payload['final_action']}")
    print(
        "Industry timing:",
        payload["industry_timing"]["action"],
        payload["industry_timing"]["top_industry_name"],
        f"{payload['industry_timing']['top_breadth']:.2f}%",
    )
    print(
        "Market-cap timing:",
        payload["market_cap_timing"]["action"],
        "group",
        payload["market_cap_timing"]["top_group"],
        f"{payload['market_cap_timing']['top_breadth']:.2f}%",
    )
    print(f"Wrote: {json_path}")
    print(f"Wrote: {md_path}")


if __name__ == "__main__":
    main()
