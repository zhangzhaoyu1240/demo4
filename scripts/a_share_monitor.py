from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import os, math, time
import akshare as ak
import numpy as np
import pandas as pd

TZ = ZoneInfo("Asia/Shanghai")
now = datetime.now(TZ)
os.makedirs("reports", exist_ok=True)
path = f"reports/a-share-{now:%Y%m%d-%H%M}.md"

def num(x):
    try:
        v = float(str(x).replace(",", "").replace("%", "").strip())
        return v if math.isfinite(v) else np.nan
    except Exception:
        return np.nan

def fmt(x):
    return "—" if pd.isna(x) else f"{x:,.2f}"

def is_rate_limited(exc):
    return "ratelimit" in type(exc).__name__.lower() or "限流" in str(exc)

def get_snapshot():
    errors = []
    # Try split exchange endpoints first to reduce one very large request.
    for label, fn in [
        ("上交所东方财富快照", ak.stock_sh_a_spot_em),
        ("深交所东方财富快照", ak.stock_sz_a_spot_em),
    ]:
        try:
            df = fn()
            if df is not None and not df.empty:
                return pd.concat([df.assign(_source=label)], ignore_index=True), label
        except Exception as exc:
            errors.append(f"{label}: {type(exc).__name__}: {exc}")
            if is_rate_limited(exc):
                break
            time.sleep(3)

    # One fallback request to Sina. It lacks market cap and turnover; enrich
    # only the most liquid main-board candidates using per-stock basic info.
    try:
        raw = ak.stock_zh_a_spot_sina()
        if raw is None or raw.empty:
            raise RuntimeError("新浪快照为空")
        raw = raw.copy()
        raw["代码"] = raw["代码"].astype(str).str.zfill(6)
        raw = raw[raw["代码"].str.startswith(("600","601","603","605","000","001","002","003"))].copy()
        for c in ["最新价", "涨跌幅", "成交额", "成交量"]:
            if c in raw.columns:
                raw[c] = raw[c].map(num)
        raw = raw[
            raw["最新价"].gt(0) & raw["成交额"].ge(5e7)
            & raw["涨跌幅"].between(-2, 7)
        ].sort_values("成交额", ascending=False).head(50)
        enriched = []
        for _, row in raw.iterrows():
            try:
                info = ak.stock_individual_info_em(symbol=row["代码"])
                if info is None or info.empty or not {"item", "value"}.issubset(info.columns):
                    continue
                pairs = dict(zip(info["item"].astype(str), info["value"]))
                cap = num(pairs.get("总市值"))
                shares = num(pairs.get("流通股"))
                if pd.isna(shares) or shares <= 0:
                    continue
                # Sina volume is shares; float shares is shares.
                turnover = float(row["成交量"]) / shares * 100
                item = row.to_dict()
                item["总市值"] = cap
                item["换手率"] = turnover
                enriched.append(item)
                time.sleep(0.35)
            except Exception:
                continue
        if enriched:
            return pd.DataFrame(enriched), "新浪行情 + 东方财富个股基本信息（备用）"
        errors.append("新浪快照可用，但个股市值/流通股本补充失败，无法完成严格筛选。")
    except Exception as exc:
        errors.append(f"新浪备用快照：{type(exc).__name__}: {exc}")
    raise RuntimeError("；".join(errors))

def calc_indicators(h):
    for col in ["收盘", "最高", "最低"]:
        h[col] = h[col].map(num)
    h = h.dropna(subset=["收盘", "最高", "最低"]).copy()
    if len(h) < 35:
        return None
    close, high, low = h["收盘"], h["最高"], h["最低"]
    e12, e26 = close.ewm(span=12, adjust=False).mean(), close.ewm(span=26, adjust=False).mean()
    dif = e12 - e26
    dea = dif.ewm(span=9, adjust=False).mean()
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    dn = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rsi = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    low9, high9 = low.rolling(9).min(), high.rolling(9).max()
    rsv = (close - low9) / (high9 - low9).replace(0, np.nan) * 100
    k, d = rsv.ewm(alpha=1/3, adjust=False).mean(), None
    d = k.ewm(alpha=1/3, adjust=False).mean()
    tr = pd.concat([high-low, (high-close.shift()).abs(), (low-close.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean().iloc[-1]
    ma = [close.rolling(n).mean().iloc[-1] for n in (5,10,20)]
    if not np.isfinite(atr) or atr <= 0:
        return None
    return atr, rsi.iloc[-1], dif.iloc[-1]-dea.iloc[-1], k.iloc[-1], d.iloc[-1], *ma

def run():
    lines = [
        "# 沪深主板尾盘隔夜观察",
        f"- 报告生成时间：{now:%F %T}（北京时间）",
        "- 行情抓取时间仅代表本程序请求时间，不代表交易所逐笔时间戳。",
        "- 不自动下单；买卖前必须在券商端复核实时行情、盘口、公告及涨跌停状态。",
        ""
    ]
    if now.weekday() > 4:
        lines += ["## 结果：非交易日", "周末跳过。"]
    else:
        try:
            s, source = get_snapshot()
            lines.append(f"- 行情来源：{source}")
            required = ["代码","名称","最新价","涨跌幅","成交额","换手率","总市值"]
            missing = [c for c in required if c not in s.columns]
            if missing:
                raise RuntimeError("缺少筛选字段：" + ",".join(missing))
            for c in required[2:]:
                s[c] = s[c].map(num)
            s["代码"] = s["代码"].astype(str).str.zfill(6)
            board = s["代码"].str.startswith(("600","601","603","605","000","001","002","003"))
            clean = ~s["名称"].astype(str).str.contains(r"ST|退", case=False)
            p = s[board & clean].copy()
            p = p[
                p["最新价"].gt(0) & p["总市值"].between(3e9,15e9)
                & p["成交额"].ge(5e7) & p["换手率"].between(2,20)
                & p["涨跌幅"].between(-2,7)
            ].sort_values("成交额", ascending=False).head(25)

            picks, skipped = [], 0
            # Indicators use the latest completed daily bar, not an unfinished
            # current-day candle. Intraday quote remains the separate snapshot.
            end_day = now.date()
            start_day = end_day - timedelta(days=150)
            for _, row in p.iterrows():
                try:
                    h = ak.stock_zh_a_hist(
                        symbol=row["代码"], period="daily",
                        start_date=start_day.strftime("%Y%m%d"),
                        end_date=end_day.strftime("%Y%m%d"), adjust="qfq"
                    )
                    if h is None or h.empty:
                        skipped += 1
                        continue
                    if "日期" in h.columns:
                        h = h[pd.to_datetime(h["日期"], errors="coerce").dt.date < end_day]
                    ind = calc_indicators(h)
                    if ind is None:
                        skipped += 1
                        continue
                    atr, rsi, macd_hist, k, d, ma5, ma10, ma20 = ind
                    price = float(row["最新价"])
                    score = (
                        (2 if price > ma5 > ma10 else 0)
                        + (2 if price > ma20 else 0)
                        + (1 if macd_hist > 0 else 0)
                        + (1 if 45 <= rsi <= 75 else 0)
                        + (1 if k > d else 0)
                        + (1 if row["涨跌幅"] > 0 else 0)
                    )
                    if score >= 5:
                        picks.append((score,row,price,atr,rsi,macd_hist,k,d,ma5,ma10,ma20))
                    time.sleep(0.5)
                except Exception:
                    skipped += 1
                    continue

            picks.sort(key=lambda x:(x[0],x[1]["成交额"]), reverse=True)
            lines += [
                "## 筛选统计",
                f"- 快照股票数：{len(s)}；基础过滤：{len(p)}；技术通过：{len(picks)}；日线数据跳过：{skipped}。",
                "- 过滤条件：沪深主板、总市值30亿—150亿元、成交额≥5000万元、换手率2%—20%、涨幅-2%至7%。",
                "- 技术指标基于最近一个已完成日K线；最新价/涨幅来自运行时快照，两者时间口径不同。",
                "- 技术评分满分8分，不是上涨概率，也未经过回测验证。",
                ""
            ]
            if not picks:
                lines += ["## 结果：空仓观察", "没有标的同时通过筛选，不为凑数而交易。"]
            for i, item in enumerate(picks[:5],1):
                score,row,price,atr,rsi,macd_hist,k,d,ma5,ma10,ma20 = item
                lines += [
                    f"## {i}. {row['名称']}（{row['代码']}）",
                    f"- 市值：{fmt(row['总市值']/1e8)}亿元；涨幅：{fmt(row['涨跌幅'])}%；成交额：{fmt(row['成交额']/1e8)}亿元；换手率：{fmt(row['换手率'])}%。",
                    f"- 快照价：{fmt(price)}；技术分：{score}/8；MA5/10/20：{fmt(ma5)}/{fmt(ma10)}/{fmt(ma20)}；RSI14：{fmt(rsi)}；MACD柱：{fmt(macd_hist)}；K/D：{fmt(k)}/{fmt(d)}。",
                    f"- 观察买入参考：{fmt(price*.997)}—{fmt(price*1.003)}；次日止盈参考：{fmt(price+atr)} / {fmt(price+1.8*atr)}；风险退出参考：{fmt(max(price-1.5*atr,price*.97))}。",
                    "- 上述价格为机械观察区间，不是实时盘口支撑/阻力确认价；若价格偏离、盘口薄弱、公告异常或接近涨跌停，应放弃。",
                    ""
                ]
        except Exception as exc:
            lines += ["## 结果：数据不足，空仓观察",
                      f"- 错误：{type(exc).__name__}: {exc}",
                      "- 必要行情字段未完整核验，本次不输出股票及买卖价格。"]
    lines += [
        "## 数据边界",
        "- 免费公开行情可能延迟、限流或接口变更；本程序没有逐笔/Level-2行情。",
        "- 尚未接入完整资金流、实时行业/题材强度、公告与龙虎榜核验。",
        "- 未做历史回测和样本外验证，不提供上涨概率。",
        "- A股T+1、跳空、涨跌停、滑点和费用可能导致实际成交与参考价不同；不构成投资建议。"
    ]
    with open(path,"w",encoding="utf-8") as f:
        f.write("\n".join(lines)+"\n")
    print("Report:",path)

if __name__ == "__main__":
    run()
