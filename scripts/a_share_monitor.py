from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import os, math, time
import akshare as ak
import numpy as np
import pandas as pd

now = datetime.now(ZoneInfo("Asia/Shanghai"))
os.makedirs("reports", exist_ok=True)
path = f"reports/a-share-{now:%Y%m%d-%H%M}.md"

def val(x):
    try:
        y = float(str(x).replace(",", "").replace("%", ""))
        return y if math.isfinite(y) else np.nan
    except Exception:
        return np.nan

def fmt(x):
    return "—" if pd.isna(x) else f"{x:,.2f}"

def get_snapshot():
    errors = []
    # Primary source: Eastmoney. Do not hammer it after a rate-limit response.
    try:
        return ak.stock_zh_a_spot_em(), "东方财富公开快照"
    except Exception as exc:
        errors.append(f"东方财富接口：{type(exc).__name__}: {exc}")
        message = str(exc).lower()
        if "ratelimit" in type(exc).__name__.lower() or "限流" in str(exc):
            errors.append("检测到行情服务器限流，本次不重复请求该接口。")
        else:
            # One delayed retry for transient network errors only.
            time.sleep(8)
            try:
                return ak.stock_zh_a_spot_em(), "东方财富公开快照（重试）"
            except Exception as retry_exc:
                errors.append(f"东方财富重试：{type(retry_exc).__name__}: {retry_exc}")

    # Secondary source: Tencent snapshot. It does not provide the total market
    # capitalization field required by the user's strict 30-150亿元 filter.
    # We use it only to diagnose source availability, never to invent that field.
    try:
        tx = ak.stock_zh_a_spot_tx()
        if tx is not None and not tx.empty:
            return tx, "腾讯公开快照（备用；缺少总市值字段）"
        errors.append("腾讯备用快照返回空数据。")
    except Exception as exc:
        errors.append(f"腾讯备用接口：{type(exc).__name__}: {exc}")
    raise RuntimeError("；".join(errors))

def run():
    lines = [
        "# 沪深主板尾盘隔夜观察",
        f"- 报告生成时间：{now:%F %T}（北京时间）",
        "- 本报告只使用可实际取得的数据；不把生成时间冒充行情源时间戳。",
        "- 不自动下单；买卖前必须在券商端复核实时行情、盘口及公告。",
        ""
    ]
    if now.weekday() > 4:
        lines += ["## 结果：非交易日", "周末不执行选股。"]
    else:
        try:
            s, source = get_snapshot()
            lines.append(f"- 行情源：{source}")
            if s is None or s.empty:
                raise RuntimeError("行情接口返回空数据")
            required = ["代码", "名称", "最新价", "涨跌幅", "成交额", "换手率", "总市值"]
            missing = [c for c in required if c not in s.columns]
            if missing:
                lines += [
                    "## 结果：数据条件不足，空仓观察",
                    f"- 当前备用行情源可用，但缺少严格筛选所需字段：{', '.join(missing)}。",
                    "- 因无法核验30亿—150亿元总市值及换手率，不输出候选股或买卖价格。",
                    "- 不用估算值补齐缺失字段。"
                ]
            else:
                for c in required[2:]:
                    s[c] = s[c].map(val)
                s["代码"] = s["代码"].astype(str).str.zfill(6)
                board = s["代码"].str.startswith(("600", "601", "603", "605", "000", "001", "002", "003"))
                clean = ~s["名称"].astype(str).str.contains(r"ST|退", case=False)
                p = s[board & clean].copy()
                p = p[
                    p["最新价"].gt(0)
                    & p["总市值"].between(3e9, 15e9)
                    & p["成交额"].ge(5e7)
                    & p["换手率"].between(2, 20)
                    & p["涨跌幅"].between(-2, 7)
                ].sort_values("成交额", ascending=False).head(20)

                picks = []
                for _, r in p.iterrows():
                    try:
                        h = ak.stock_zh_a_hist(
                            symbol=r["代码"], period="daily",
                            start_date=(now.date() - timedelta(days=120)).strftime("%Y%m%d"),
                            end_date=now.strftime("%Y%m%d"), adjust="qfq"
                        )
                        if h is None or len(h) < 35:
                            continue
                        for c in ["收盘", "最高", "最低"]:
                            h[c] = h[c].map(val)
                        close, high, low = h["收盘"], h["最高"], h["最低"]
                        e12 = close.ewm(span=12, adjust=False).mean()
                        e26 = close.ewm(span=26, adjust=False).mean()
                        dif = e12 - e26
                        dea = dif.ewm(span=9, adjust=False).mean()
                        delta = close.diff()
                        up = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
                        dn = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
                        rsi = 100 - 100 / (1 + up / dn.replace(0, np.nan))
                        low9, high9 = low.rolling(9).min(), high.rolling(9).max()
                        rsv = (close - low9) / (high9 - low9).replace(0, np.nan) * 100
                        k = rsv.ewm(alpha=1/3, adjust=False).mean()
                        d = k.ewm(alpha=1/3, adjust=False).mean()
                        tr = pd.concat([
                            high - low, (high - close.shift()).abs(),
                            (low - close.shift()).abs()
                        ], axis=1).max(axis=1)
                        atr = tr.rolling(14).mean().iloc[-1]
                        m5, m10, m20 = [close.rolling(n).mean().iloc[-1] for n in (5, 10, 20)]
                        price = float(r["最新价"])
                        if not np.isfinite(atr) or atr <= 0:
                            continue
                        score = (
                            (2 if price > m5 > m10 else 0)
                            + (2 if price > m20 else 0)
                            + (1 if dif.iloc[-1] > dea.iloc[-1] else 0)
                            + (1 if 45 <= rsi.iloc[-1] <= 75 else 0)
                            + (1 if k.iloc[-1] > d.iloc[-1] else 0)
                            + (1 if r["涨跌幅"] > 0 else 0)
                        )
                        if score >= 5:
                            picks.append((score, r, price, atr, rsi.iloc[-1],
                                          dif.iloc[-1] - dea.iloc[-1], k.iloc[-1],
                                          d.iloc[-1], m5, m10, m20))
                        time.sleep(0.6)
                    except Exception:
                        continue

                picks.sort(key=lambda z: (z[0], z[1]["成交额"]), reverse=True)
                lines += [
                    "## 筛选统计",
                    f"- 快照股票数：{len(s)}；基础过滤：{len(p)}；技术规则通过：{len(picks)}。",
                    "- 条件：沪深主板、总市值30亿—150亿元、成交额至少5000万元、换手率2%—20%。",
                    "- 技术评分满分8分，不是回测胜率。",
                    ""
                ]
                if not picks:
                    lines += ["## 结果：空仓观察", "没有标的同时通过筛选，不为凑数而交易。"]
                for i, z in enumerate(picks[:5], 1):
                    score, r, price, atr, rv, mc, kv, dv, m5, m10, m20 = z
                    lines += [
                        f"## {i}. {r['名称']}（{r['代码']}）",
                        f"- 市值：{fmt(r['总市值']/1e8)}亿元；涨幅：{fmt(r['涨跌幅'])}%；成交额：{fmt(r['成交额']/1e8)}亿元；换手率：{fmt(r['换手率'])}%。",
                        f"- 快照价：{fmt(price)}；技术分：{score}/8；MA5/10/20：{fmt(m5)}/{fmt(m10)}/{fmt(m20)}；RSI14：{fmt(rv)}；MACD柱：{fmt(mc)}；K/D：{fmt(kv)}/{fmt(dv)}。",
                        f"- 公式观察买入区间：{fmt(price*.997)}—{fmt(price*1.003)}；次日止盈参考：{fmt(price+atr)} / {fmt(price+1.8*atr)}；风险退出参考：{fmt(max(price-1.5*atr, price*.97))}。",
                        "- 参考价由快照价和日线ATR推导，不保证成交；券商端价格偏离、盘口不足、涨跌停或公告风险时放弃。",
                        ""
                    ]

        except Exception as exc:
            lines += [
                "## 结果：行情获取失败，空仓观察",
                f"- 错误：{type(exc).__name__}: {exc}",
                "- 已尝试备用行情源；若备用源缺少市值/换手率等必要字段，不会猜测或补造。",
                "- 本次不提供候选股及买卖价格。"
            ]

    lines += [
        "## 限制与风险",
        "- 免费公开接口可能延迟、限流或变更；抓取时间不等于行情源逐笔时间戳。",
        "- 未接入Level-2、完整资金流、实时板块强度、公告及龙虎榜全量核验。",
        "- 未做历史回测及样本外验证，不提供上涨概率；技术评分不等于胜率。",
        "- A股T+1、跳空、涨跌停、滑点和费用可能使止损无法按参考价成交；不构成投资建议。"
    ]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("Report:", path)

if __name__ == "__main__":
    run()
