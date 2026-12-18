from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import importlib.metadata
import json
import os
import traceback

import pandas as pd

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime.now(TZ)
os.makedirs("reports", exist_ok=True)
OUT = f"reports/a-share-data-audit-{NOW:%Y%m%d-%H%M}.md"

results = []

def record(name, status, detail, rows=None, columns=None, note=None):
    results.append({
        "name": name, "status": status, "detail": str(detail)[:1000],
        "rows": rows, "columns": columns, "note": note
    })

def probe_akshare():
    import akshare as ak
    record("AKShare版本", "INFO", importlib.metadata.version("akshare"))

    # Snapshot: inspect the actual live schema and sample presence; do not infer undocumented units.
    try:
        df = ak.stock_zh_a_spot_tx()
        if df is None:
            raise RuntimeError("返回 None")
        record("腾讯沪深A股快照 stock_zh_a_spot_tx", "PASS" if not df.empty else "EMPTY",
               "已返回数据；字段="+", ".join(map(str, df.columns)),
               rows=len(df), columns=list(map(str, df.columns)),
               note="公开行情快照；以接口返回时间为准，不等同交易所逐笔/Level-2。")
    except Exception as e:
        record("腾讯沪深A股快照 stock_zh_a_spot_tx", "FAIL", repr(e))

    # Independent Sina quote source and daily-history fallback.
    try:
        df = ak.stock_zh_a_spot_sina()
        if df is None:
            raise RuntimeError("返回 None")
        record("新浪A股快照 stock_zh_a_spot_sina", "PASS" if not df.empty else "EMPTY",
               "字段=" + ", ".join(map(str, df.columns)),
               rows=len(df), columns=list(map(str, df.columns)),
               note="独立于腾讯的公开快照源；需核对沪深主板过滤及市值/换手率字段是否齐全。")
    except Exception as e:
        record("新浪A股快照 stock_zh_a_spot_sina", "FAIL", repr(e))
    try:
        df = ak.stock_zh_a_hist_sina(symbol="sh600000", period="daily",
                                     start_date=(NOW.date()-timedelta(days=30)).strftime("%Y%m%d"),
                                     end_date=NOW.date().strftime("%Y%m%d"), adjust="")
        if df is None:
            raise RuntimeError("返回 None")
        record("新浪历史日线 stock_zh_a_hist_sina", "PASS" if not df.empty else "EMPTY",
               "浦发银行样本；字段=" + ", ".join(map(str, df.columns)),
               rows=len(df), columns=list(map(str, df.columns)),
               note="作为BaoStock日线备用源；字段映射需在实际运行中核验。")
    except Exception as e:
        record("新浪历史日线 stock_zh_a_hist_sina", "FAIL", repr(e))

    # Sector and theme breadth.
    for label, fn_name in [
        ("行业列表 stock_board_industry_name_ths", "stock_board_industry_name_ths"),
        ("概念列表 stock_board_concept_name_ths", "stock_board_concept_name_ths"),
    ]:
        try:
            fn = getattr(ak, fn_name)
            df = fn()
            if df is None:
                raise RuntimeError("返回 None")
            record(label, "PASS" if not df.empty else "EMPTY",
                   "字段="+", ".join(map(str, df.columns)),
                   rows=len(df), columns=list(map(str, df.columns)))
        except Exception as e:
            record(label, "FAIL", repr(e))

    # Fund flow endpoints. These are platform-calculated public statistics, not exchange-certified flows.
    for label, fn_name in [
        ("行业资金流向 stock_fund_flow_industry_ths", "stock_fund_flow_industry_ths"),
        ("概念资金流向 stock_fund_flow_concept_ths", "stock_fund_flow_concept_ths"),
    ]:
        try:
            fn = getattr(ak, fn_name)
            df = fn(symbol="即时")
            if df is None:
                raise RuntimeError("返回 None")
            record(label, "PASS" if not df.empty else "EMPTY",
                   "字段="+", ".join(map(str, df.columns)),
                   rows=len(df), columns=list(map(str, df.columns)),
                   note="平台统计口径；不是交易所官方逐笔资金流。")
        except Exception as e:
            record(label, "FAIL", repr(e))

    # Notice endpoint: try known public API signature, but explicitly record schema/errors.
    try:
        fn = getattr(ak, "stock_notice_report")
        df = fn(symbol="全部")
        if df is None:
            raise RuntimeError("返回 None")
        record("公告列表 stock_notice_report", "PASS" if not df.empty else "EMPTY",
               "字段="+", ".join(map(str, df.columns)),
               rows=len(df), columns=list(map(str, df.columns)),
               note="需按公告发布时间和证券代码过滤；此探测不等于逐只候选股公告尽调。")
    except Exception as e:
        record("公告列表 stock_notice_report", "FAIL", repr(e))

    # LHB recent disclosed date; never pretend this is today's data unless actually returned.
    try:
        end = NOW.date() - timedelta(days=1)
        start = end - timedelta(days=10)
        df = ak.stock_lhb_detail_em(start_date=start.strftime("%Y%m%d"),
                                    end_date=end.strftime("%Y%m%d"))
        if df is None:
            raise RuntimeError("返回 None")
        record("最近已披露龙虎榜 stock_lhb_detail_em", "PASS" if not df.empty else "EMPTY",
               "查询区间="+start.isoformat()+"至"+end.isoformat()+"；字段="+", ".join(map(str, df.columns)),
               rows=len(df), columns=list(map(str, df.columns)),
               note="只查询最近过去区间；当日龙虎榜需收盘后另行核验。")
    except Exception as e:
        record("最近已披露龙虎榜 stock_lhb_detail_em", "FAIL", repr(e))

def probe_baostock():
    try:
        import baostock as bs
        import importlib.metadata
        record("BaoStock版本", "INFO", importlib.metadata.version("baostock"))
        lg = bs.login()
        if lg.error_code != "0":
            raise RuntimeError(lg.error_msg)
        try:
            # Verify daily history availability for a liquid main-board reference symbol.
            rs = bs.query_history_k_data_plus(
                "sh.600000", "date,code,open,high,low,close,volume,amount,turn",
                start_date=(NOW.date()-timedelta(days=30)).isoformat(),
                end_date=NOW.date().isoformat(), frequency="d", adjustflag="3")
            if rs.error_code != "0":
                raise RuntimeError(rs.error_msg)
            rows=[]
            while rs.next():
                rows.append(rs.get_row_data())
            record("BaoStock日线历史", "PASS" if rows else "EMPTY",
                   "浦发银行样本；最近30日查询；字段="+", ".join(rs.fields),
                   rows=len(rows), columns=list(rs.fields))
            # Probe 5-minute bars. Availability and history depth are empirically checked, not assumed.
            rs5 = bs.query_history_k_data_plus(
                "sh.600000", "date,time,code,open,high,low,close,volume,amount",
                start_date=(NOW.date()-timedelta(days=30)).isoformat(),
                end_date=NOW.date().isoformat(), frequency="5", adjustflag="3")
            if rs5.error_code != "0":
                raise RuntimeError("5分钟接口错误："+rs5.error_msg)
            rows5=[]
            while rs5.next():
                rows5.append(rs5.get_row_data())
            record("BaoStock 5分钟历史探测", "PASS" if rows5 else "EMPTY",
                   "浦发银行样本；最近30日查询；字段="+", ".join(rs5.fields),
                   rows=len(rows5), columns=list(rs5.fields),
                   note="只验证接口是否返回数据；不代表具有足够长历史或Level-2逐笔委托。")
        finally:
            bs.logout()
    except Exception as e:
        record("BaoStock历史行情探测", "FAIL", repr(e))

def probe_tdx():
    try:
        from pytdx.hq import TdxHq_API
        hosts=[("119.147.212.81",7709),("124.71.187.122",7709),
               ("218.75.126.9",7709),("180.153.18.170",7709)]
        success=False
        errors=[]
        for host, port in hosts:
            api=TdxHq_API()
            try:
                if not api.connect(host,port,time_out=4):
                    errors.append(f"{host}: connect false")
                    continue
                q=api.get_security_quotes([(1,"600000")])
                if q:
                    record("通达信公开行情服务器", "PASS",
                           f"{host}:{port} 返回浦发银行快照字段：{', '.join(map(str,q[0].keys()))}",
                           rows=len(q), columns=list(map(str,q[0].keys())),
                           note="第三方公开行情服务器；不是东方财富Level-2授权接口。")
                    success=True
                    break
                errors.append(f"{host}: quote empty")
            except Exception as e:
                errors.append(f"{host}: {e!r}")
            finally:
                try: api.disconnect()
                except Exception: pass
        if not success:
            record("通达信公开行情服务器", "FAIL", "; ".join(errors))
    except Exception as e:
        record("通达信公开行情服务器", "FAIL", repr(e))

def main():
    try:
        probe_akshare()
    except Exception as e:
        record("AKShare总探测", "FAIL", repr(e))
    probe_baostock()
    probe_tdx()

    lines=[
        "# A股免费数据源与接口可用性审计",
        f"- 检查时间：{NOW:%Y-%m-%d %H:%M:%S}（Asia/Shanghai）",
        "- 本报告只验证当前运行环境能否调用公开数据端点，不代表数据授权、完整性或实时性保证。",
        "- 手机超级Level-2会员权限不会自动传递给GitHub Actions；本程序没有读取东方财富App登录态、Cookie或个人账号。",
        "- 未使用账号密码、抓包、非公开接口或绕过访问控制的方式。",
        ""
    ]
    for item in results:
        lines += [f"## {item['name']}", f"- 状态：{item['status']}", f"- 结果：{item['detail']}"]
        if item.get("rows") is not None: lines.append(f"- 返回行数：{item['rows']}")
        if item.get("note"): lines.append(f"- 说明：{item['note']}")
        lines.append("")
    lines += [
        "## 结论边界",
        "- 免费行情快照、同花顺板块列表、同花顺平台资金流向、公告列表、龙虎榜和历史日线/分钟线分别验证；某一接口成功不代表其他接口成功。",\n        "- 新浪快照与新浪历史日线作为腾讯/BaoStock之外的独立备选端点单独审计；快照字段若缺少市值或换手率，不可直接用于满足选股硬性条件。",
        "- 平台资金流向属于供应商统计口径，不等同交易所官方资金流。",
        "- 公告列表必须进一步按候选证券代码、公告时间和公告正文筛选；仅接口可用不等于公告完整核验。",
        "- 龙虎榜只在披露后核验；当日榜单不能用于当日尾盘决策。",
        "- 只有在取得足够历史分钟数据、处理复权/停牌/涨跌停/交易成本/滑点及历史成分股后，才可开展尾盘策略回测。",
        "- Level-2逐笔委托、队列和历史逐笔数据不在本次免费公开接口能力声明范围内；须由东方财富确认官方授权数据接口后才能自动接入。",
        "- 未通过样本外验证前，不输出经验证的次日上涨概率。"
    ]
    with open(OUT,"w",encoding="utf-8") as f:
        f.write("\n".join(lines)+"\n")
    print("AUDIT_REPORT="+OUT)
    print("AUDIT_SUMMARY="+json.dumps(
        {x["name"]:x["status"] for x in results},
        ensure_ascii=False))

if __name__ == "__main__":
    main()
