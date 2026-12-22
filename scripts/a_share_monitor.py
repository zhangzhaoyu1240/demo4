from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import os, math, time
import numpy as np
import pandas as pd

TZ=ZoneInfo("Asia/Shanghai"); now=datetime.now(TZ)
os.makedirs("reports",exist_ok=True)
out=f"reports/a-share-{now:%Y%m%d-%H%M}.md"

def num(x):
    try:
        v=float(str(x).replace(",","").replace("%","").strip())
        return v if math.isfinite(v) else np.nan
    except Exception: return np.nan

def fmt(x): return "—" if pd.isna(x) else f"{x:,.2f}"
def mainboard(c): return str(c).zfill(6).startswith(("600","601","603","605","000","001","002","003"))

def get_tdx():
    from pytdx.hq import TdxHq_API
    servers=[("119.147.212.81",7709),("124.71.187.122",7709),("218.75.126.9",7709),("180.153.18.170",7709),("114.80.80.222",7709)]
    last=None
    for host,port in servers:
        api=TdxHq_API()
        try:
            if not api.connect(host,port,time_out=4): continue
            sec=[]
            for m in (0,1):
                start=0
                while True:
                    page=api.get_security_list(m,start) or []
                    if not page: break
                    sec.extend((m,str(x["code"]).zfill(6),x.get("name","")) for x in page)
                    start+=len(page)
                    if len(page)<1000: break
            sec=[x for x in sec if mainboard(x[1])]
            names={c:n for _,c,n in sec}; quotes=[]
            for i in range(0,len(sec),80):
                b=sec[i:i+80]
                quotes.extend(api.get_security_quotes([(m,c) for m,c,_ in b]) or [])
            rows=[]
            for q in quotes:
                c=str(q.get("code","")).zfill(6); p=num(q.get("price")); prev=num(q.get("last_close"))
                amt=num(q.get("amount")); vol=num(q.get("vol"))
                if np.isfinite(p) and p>0 and np.isfinite(amt) and amt>0:
                    rows.append({"代码":c,"名称":names.get(c,""),"最新价":p,"涨跌幅":(p/prev-1)*100 if prev>0 else np.nan,"成交额":amt,"成交量":vol})
            snap=pd.DataFrame(rows);
            if snap.empty or "成交额" not in snap.columns:
                raise RuntimeError("通达信未返回含成交额字段的有效行情快照")
            enriched=[]
            # TDX fallback: enrich only the top 150 stocks by turnover amount.
            finance_pool=snap.sort_values("成交额",ascending=False).head(150)
            for _,r in finance_pool.iterrows():
                try:
                    m=1 if r["代码"].startswith(("600","601","603","605")) else 0
                    fi=api.get_finance_info(m,r["代码"]) or {}
                    total=num(fi.get("zongguben")); floating=num(fi.get("liutongguben"))
                    if total<=0 or floating<=0: continue
                    x=r.to_dict(); x["总市值"]=r["最新价"]*total*10000
                    x["换手率"]=r["成交量"]*100/(floating*10000)*100
                    enriched.append(x)
                except Exception: continue
            if enriched: return pd.DataFrame(enriched),f"通达信公开行情服务器 {host}:{port}"
            raise RuntimeError("通达信快照有数据，但股本资料未能补齐")
        except Exception as e: last=e
        finally:
            try: api.disconnect()
            except Exception: pass
    raise RuntimeError(f"通达信备用源失败：{last}")

def get_snapshot():
    errors=[]
    # Tencent's newer all-A-share ranking endpoint, wrapped by current AKShare.
    # Normalize only explicitly recognized fields; never infer market-cap units.
    try:
        import akshare as ak
        raw=ak.stock_zh_a_spot_tx()
        if raw is None or raw.empty:
            raise RuntimeError("腾讯沪深行情返回空表")
        raw=raw.copy()
        aliases={
            "代码":["代码","code","symbol","股票代码"],
            "名称":["名称","name","股票名称"],
            "最新价":["最新价","zxj","price","trade","last"],
            "涨跌幅":["涨跌幅","zdf","change_rate","change_pct","changepercent","pct_chg"],
            "成交额":["成交额","amount","turnover_amount","turnover"],
            "换手率":["换手率","hsl","turnover_rate","turnoverratio"],
            "总市值":["总市值","zsz","total_mv","total_market_cap"],
            "成交量":["成交量","volume","vol"],
        }
        mapped={}; source_columns={}
        for target,choices in aliases.items():
            src=next((x for x in choices if x in raw.columns),None)
            if src is not None:
                mapped[target]=raw[src]; source_columns[target]=src
        d=pd.DataFrame(mapped)
        if "代码" not in d or "名称" not in d:
            raise RuntimeError("腾讯字段缺少代码/名称，实际字段："+",".join(map(str,raw.columns)))
        # The returned quote schema uses code/name/zxj/zdf/turnover/hsl/zsz.
        # In this feed turnover is in 10-thousand RMB and zsz is in 100-million RMB.
        d["代码"]=d["代码"].astype(str).str.extract(r"(\d{6})",expand=False)
        for col in ("最新价","涨跌幅","成交额","换手率","总市值","成交量"):
            if col in d: d[col]=d[col].map(num)
        if source_columns.get("成交额")=="turnover":
            d["成交额"]=d["成交额"]*10000
        if source_columns.get("总市值")=="zsz":
            d["总市值"]=d["总市值"]*1e8
        d=d[d["代码"].notna() & d["代码"].map(mainboard)].copy()
        required=["最新价","涨跌幅","成交额","换手率","总市值"]
        missing=[x for x in required if x not in d.columns or d[x].notna().sum()==0]
        if missing:
            raise RuntimeError("腾讯行情缺少可核验字段："+",".join(missing)+"；实际字段："+",".join(map(str,raw.columns)))
        if d.empty:
            raise RuntimeError("腾讯行情字段已识别，但沪深主板代码解析后为空；请检查代码格式")
        if (d["总市值"]<=0).all() or (d["成交额"]<0).all():
            raise RuntimeError("腾讯行情市值/成交额单位或数值校验失败")
        return d,"腾讯证券沪深A股行情（AKShare stock_zh_a_spot_tx）"
    except Exception as e: errors.append(f"腾讯行情：{type(e).__name__}: {e}")
    # Secondary source. Guard empty/partial responses before sorting or field access.
    try:
        return get_tdx()
    except Exception as e: errors.append(f"通达信：{type(e).__name__}: {e}")
    raise RuntimeError("；".join(errors))

def history(code,start,end):
    """Daily bars: BaoStock primary, Sina historical bars as independent fallback."""
    errors=[]
    try:
        import baostock as bs
        c=("sh." if str(code).startswith(("600","601","603","605")) else "sz.")+str(code)
        lg=bs.login()
        if lg.error_code!="0": raise RuntimeError(lg.error_msg)
        try:
            rs=bs.query_history_k_data_plus(c,"date,open,high,low,close,volume,amount,turn,tradestatus,pctChg",
                start_date=start.strftime("%Y-%m-%d"),end_date=end.strftime("%Y-%m-%d"),frequency="d",adjustflag="1")
            if rs.error_code!="0": raise RuntimeError(rs.error_msg)
            rows=[]
            while rs.next(): rows.append(rs.get_row_data())
            if rows:
                h=pd.DataFrame(rows,columns=rs.fields)
                return h.rename(columns={"date":"日期","open":"开盘","high":"最高","low":"最低","close":"收盘"})
            raise RuntimeError("BaoStock返回空日线")
        finally: bs.logout()
    except Exception as e:
        errors.append(f"BaoStock: {type(e).__name__}: {e}")
    try:
        import akshare as ak
        prefix="sh" if str(code).startswith(("600","601","603","605")) else "sz"
        df=ak.stock_zh_a_hist_sina(symbol=prefix+str(code),period="daily",
                                  start_date=start.strftime("%Y%m%d"),end_date=end.strftime("%Y%m%d"),adjust="")
        if df is None or df.empty: raise RuntimeError("新浪历史日线返回空表")
        aliases={"日期":"date","开盘":"open","最高":"high","最低":"low","收盘":"close"}
        for target,source in aliases.items():
            if target not in df.columns and source in df.columns: df[target]=df[source]
        missing=[x for x in ("日期","开盘","最高","最低","收盘") if x not in df.columns]
        if missing: raise RuntimeError("新浪历史日线缺少字段："+",".join(missing))
        return df
    except Exception as e:
        errors.append(f"新浪: {type(e).__name__}: {e}")
    raise RuntimeError("；".join(errors))

def previous_lhb(candidate_codes):
    """Return the most recent available pre-today LHB rows for the candidate set."""
    import akshare as ak
    end=now.date()-timedelta(days=1)
    start=end-timedelta(days=10)
    df=ak.stock_lhb_detail_em(start_date=start.strftime("%Y%m%d"),end_date=end.strftime("%Y%m%d"))
    if df is None or df.empty:
        return pd.DataFrame(), None
    code_col=next((x for x in ("代码","证券代码","股票代码") if x in df.columns),None)
    date_col=next((x for x in ("上榜日期","交易日期","龙虎榜日期","上榜日") if x in df.columns),None)
    if not code_col or not date_col:
        raise RuntimeError("龙虎榜返回缺少代码/日期字段："+",".join(map(str,df.columns)))
    d=df.copy()
    d[code_col]=d[code_col].astype(str).str.extract(r"(\d{6})",expand=False)
    d["_date"]=pd.to_datetime(d[date_col],errors="coerce")
    d=d[d[code_col].isin(set(map(str,candidate_codes))) & d["_date"].notna()]
    if d.empty:
        return d, None
    latest=d["_date"].max()
    return d[d["_date"].eq(latest)].drop(columns=["_date"]),latest.strftime("%Y-%m-%d")

def archive_candidate_pool(pool, technical_rows):
    """Persist every run's candidate snapshot; minute bars are best-effort and never gate screening."""
    import baostock as bs
    folder="data/a_share_archive"
    os.makedirs(folder,exist_ok=True)
    stamp=now.strftime("%Y%m%d")
    snapshot=pool.copy()
    snapshot["采集时间"]=now.isoformat()
    snapshot["行情日期"]=stamp
    if technical_rows:
        snapshot=snapshot.merge(pd.DataFrame(technical_rows),on="代码",how="left")
    candidate_path=f"{folder}/candidates_{stamp}.csv"
    snapshot.to_csv(candidate_path,index=False,encoding="utf-8-sig")
    minute_rows=[]
    lg=bs.login()
    if lg.error_code!="0":
        raise RuntimeError("BaoStock登录失败，候选快照已保存但分钟线未归档："+str(lg.error_msg))
    try:
        cal=bs.query_trade_dates(start_date=now.strftime("%Y-%m-%d"),end_date=now.strftime("%Y-%m-%d"))
        calendar_rows=[]
        while cal.next():
            calendar_rows.append(cal.get_row_data())
        if not calendar_rows or len(calendar_rows[0])<2 or str(calendar_rows[0][1])!="1":
            return "候选快照已保存；BaoStock交易日历未确认今天为交易日，跳过分钟线归档。"
        minute_pool=pool.sort_values("成交额",ascending=False).head(100)
        for rank, (_, row) in enumerate(minute_pool.iterrows(),1):
            code=str(row["代码"]).zfill(6)
            market="sh." if code.startswith(("600","601","603","605")) else "sz."
            try:
                rs=bs.query_history_k_data_plus(
                    market+code,"date,time,code,open,high,low,close,volume,amount",
                    start_date=stamp[:4]+"-"+stamp[4:6]+"-"+stamp[6:],
                    end_date=stamp[:4]+"-"+stamp[4:6]+"-"+stamp[6:],
                    frequency="5",adjustflag="3")
                if rs.error_code!="0":
                    continue
                while rs.next():
                    item=dict(zip(rs.fields,rs.get_row_data()))
                    item["snapshot_time"]=now.isoformat()
                    item["candidate_rank_by_amount"]=rank
                    minute_rows.append(item)
                time.sleep(.08)
            except Exception:
                continue
    finally:
        bs.logout()
    bars_path=f"{folder}/bars5m_{stamp}.csv"
    cols=["date","time","code","open","high","low","close","volume","amount","snapshot_time","candidate_rank_by_amount"]
    pd.DataFrame(minute_rows,columns=cols).to_csv(bars_path,index=False,encoding="utf-8-sig")
    return f"已保存{len(snapshot)}只全量基础候选；对成交额前{len(minute_pool)}只尽力采集5分钟K线，共{len(minute_rows)}条。文件：{candidate_path}、{bars_path}。缺失分钟线不补零。"


def indicators(h):
    for c in ("收盘","最高","最低"): h[c]=h[c].map(num)
    h=h.dropna(subset=["收盘","最高","最低"])
    if len(h)<35: return None
    c,hi,lo=h["收盘"],h["最高"],h["最低"]
    dif=c.ewm(span=12,adjust=False).mean()-c.ewm(span=26,adjust=False).mean()
    dea=dif.ewm(span=9,adjust=False).mean(); delta=c.diff()
    up=delta.clip(lower=0).ewm(alpha=1/14,adjust=False).mean()
    dn=(-delta.clip(upper=0)).ewm(alpha=1/14,adjust=False).mean()
    rsi=100-100/(1+up/dn.replace(0,np.nan))
    rsv=(c-lo.rolling(9).min())/(hi.rolling(9).max()-lo.rolling(9).min()).replace(0,np.nan)*100
    k=rsv.ewm(alpha=1/3,adjust=False).mean(); d=k.ewm(alpha=1/3,adjust=False).mean()
    tr=pd.concat([hi-lo,(hi-c.shift()).abs(),(lo-c.shift()).abs()],axis=1).max(axis=1)
    atr=tr.rolling(14).mean().iloc[-1]; ma=[c.rolling(n).mean().iloc[-1] for n in (5,10,20)]
    if not np.isfinite(atr) or atr<=0: return None
    return atr,rsi.iloc[-1],(dif-dea).iloc[-1],k.iloc[-1],d.iloc[-1],*ma

def fetch_market_context():
    """Fetch THS sector/theme flow snapshots. Each source fails independently."""
    import akshare as ak
    result = {"industry": None, "concept": None, "errors": []}
    for key, fn_name in (("industry", "stock_fund_flow_industry_ths"),
                         ("concept", "stock_fund_flow_concept_ths")):
        try:
            fn = getattr(ak, fn_name)
            df = fn(symbol="即时")
            if df is None or df.empty:
                raise RuntimeError("返回空表")
            result[key] = df.copy()
        except Exception as e:
            result["errors"].append(f"{key}({fn_name}): {type(e).__name__}: {e}")
    return result

def fetch_candidate_notices(codes):
    """Fetch the public notice index and report its coverage before exact-code matching."""
    import akshare as ak
    df=ak.stock_notice_report(symbol="全部")
    if df is None or df.empty:
        raise RuntimeError("公告接口返回空表")
    code_col=next((x for x in ("代码","证券代码","股票代码") if x in df.columns),None)
    if not code_col:
        raise RuntimeError("公告列表缺少证券代码字段："+",".join(map(str,df.columns)))
    d=df.copy()
    d[code_col]=d[code_col].astype(str).str.extract(r"(\d{6})",expand=False)
    all_rows=len(d)
    date_col=next((x for x in ("公告日期","日期","发布时间") if x in d.columns),None)
    date_min=date_max="未提供"
    if date_col:
        dates=pd.to_datetime(d[date_col],errors="coerce").dropna()
        if not dates.empty:
            date_min=dates.min().strftime("%Y-%m-%d")
            date_max=dates.max().strftime("%Y-%m-%d")
    d=d[d[code_col].isin(set(map(str,codes)))].copy()
    d.attrs["source_rows"]=all_rows
    d.attrs["source_date_range"]=f"{date_min}至{date_max}"
    d.attrs["matched_codes"]=sorted(d[code_col].dropna().astype(str).unique().tolist())
    return d

def fetch_sina_quote_check(codes):
    """Independent public Sina snapshot for candidate quote cross-checking."""
    import akshare as ak
    df=ak.stock_zh_a_spot_sina()
    if df is None or df.empty:
        raise RuntimeError("新浪A股快照返回空表")
    required=("代码","最新价","涨跌幅","成交额")
    missing=[x for x in required if x not in df.columns]
    if missing:
        raise RuntimeError("新浪快照缺少字段："+",".join(missing))
    d=df.copy()
    d["代码"]=d["代码"].astype(str).str.extract(r"(\d{6})",expand=False)
    for col in ("最新价","涨跌幅","成交额"):
        d[col]=d[col].map(num)
    return d[d["代码"].isin(set(map(str,codes)))].copy()

def describe_flow(df, label):
    if df is None or df.empty:
        return [f"- {label}：本次未取得有效数据，不以缺失值代替0。"]
    name_col = next((x for x in ("行业", "概念", "板块") if x in df.columns), None)
    net_col = next((x for x in ("净额", "净流入", "主力净流入") if x in df.columns), None)
    pct_col = next((x for x in ("行业-涨跌幅", "概念-涨跌幅", "涨跌幅") if x in df.columns), None)
    if not name_col or not net_col:
        return [f"- {label}：接口有返回，但缺少可识别的名称/净额字段；字段={','.join(map(str, df.columns))}"]
    d = df.copy()
    d["_net"] = d[net_col].map(num)
    d = d.dropna(subset=["_net"]).sort_values("_net", ascending=False).head(5)
    lines = [f"- {label}净额靠前（同花顺平台统计口径，原始单位）："]
    if d.empty:
        lines.append("  - 无可解析数值；不推断为资金流入/流出为0。")
    for _, row in d.iterrows():
        pct = f"，涨跌幅{row[pct_col]}" if pct_col and pd.notna(row.get(pct_col)) else ""
        lines.append(f"  - {row[name_col]}：净额{row[net_col]}{pct}")
    return lines

def run():
    L=["# 沪深主板尾盘隔夜观察",f"- 报告生成时间：{now:%F %T}（北京时间）","- 不自动下单；快照请求时间不等于交易所逐笔时间戳。",""]
    if now.weekday()>4: L+=["## 结果：非交易日","周末跳过。"]
    else:
        try:
            s,src=get_snapshot(); L.append(f"- 行情来源：{src}")
            req=["代码","名称","最新价","涨跌幅","成交额","换手率","总市值"]
            for c in req[2:]: s[c]=s[c].map(num)
            s["代码"]=s["代码"].astype(str).str.zfill(6)
            clean=~s["名称"].astype(str).str.contains(r"ST|退",case=False)
            # Define the screening universe first: top 150 eligible Shanghai/Shenzhen main-board stocks by turnover.
            # Apply every fundamental/liquidity/price filter only inside this fixed 150-stock universe.
            eligible=s[s["代码"].map(mainboard)&clean].copy()
            top150=eligible.sort_values("成交额",ascending=False).head(150).copy()
            p=top150[top150["最新价"].gt(0)&top150["总市值"].between(3e9,15e9)&top150["成交额"].ge(5e7)&top150["换手率"].between(2,20)&top150["涨跌幅"].between(-2,7)].sort_values("成交额",ascending=False).copy()
            picks=[]; skipped=0; technical_rows=[]; tech_errors={}; archive_note="未执行"
            # All stocks passing the base filters within the top-150 universe receive technical analysis.
            analysis_pool=p.copy()
            end=now.date(); start=end-timedelta(days=180)
            for _,r in analysis_pool.iterrows():
                code=str(r["代码"])
                try:
                    h=history(code,start,end)
                    if h.empty: raise RuntimeError("历史日线为空")
                    h=h[pd.to_datetime(h["日期"],errors="coerce").dt.date<end]
                    z=indicators(h)
                    if z is None: raise RuntimeError("有效历史K线不足或ATR无法计算")
                    atr,rsi,mh,k,d,m5,m10,m20=z; price=float(r["最新价"])
                    score=(2 if price>m5>m10 else 0)+(2 if price>m20 else 0)+(mh>0)+(45<=rsi<=75)+(k>d)+(r["涨跌幅"]>0)
                    reasons=[]
                    if not (price>m5>m10): reasons.append("价格未同时站上MA5且MA5未高于MA10")
                    if not (price>m20): reasons.append("价格未站上MA20")
                    if not (mh>0): reasons.append("MACD柱未转正")
                    if not (45<=rsi<=75): reasons.append("RSI不在45—75区间")
                    if not (k>d): reasons.append("KDJ未形成K>D")
                    if not (r["涨跌幅"]>0): reasons.append("当日涨幅不为正")
                    technical_rows.append({"代码":code,"名称":str(r["名称"]),"技术评分":score,"ATR14":atr,"RSI14":rsi,"MACD柱":mh,"K":k,"D":d,"MA5":m5,"MA10":m10,"MA20":m20,"技术结论":"通过" if score>=5 else "未通过","未通过原因":"；".join(reasons) if reasons else "达到评分门槛"})
                    if score>=5: picks.append((score,r,price,atr,rsi,mh,k,d,m5,m10,m20))
                    if len(technical_rows)%50==0:
                        print(f"Technical screening progress: {len(technical_rows)}/{len(analysis_pool)}")
                    time.sleep(.15)
                except Exception as e:
                    skipped+=1
                    tech_errors[code]=f"{type(e).__name__}: {e}"
                    technical_rows.append({"代码":code,"名称":str(r["名称"]),"技术评分":None,"技术结论":"数据不足","未通过原因":tech_errors[code]})
            picks.sort(key=lambda x:(x[0],x[1]["成交额"]),reverse=True)
            try:
                archive_note=archive_candidate_pool(p,technical_rows)
            except Exception as ae:
                archive_note=f"归档异常：{type(ae).__name__}: {ae}"
            lhb_rows=pd.DataFrame(); lhb_date=None; lhb_error=None
            market_context={"industry":None,"concept":None,"errors":[]}
            notice_rows=pd.DataFrame(); notice_error=None
            sina_rows=pd.DataFrame(); sina_error=None
            if not analysis_pool.empty:
                codes=analysis_pool["代码"].astype(str).tolist()
                try:
                    sina_rows=fetch_sina_quote_check(codes)
                except Exception as se:
                    sina_error=f"{type(se).__name__}: {se}"
                try:
                    lhb_rows,lhb_date=previous_lhb(codes)
                except Exception as le:
                    lhb_error=f"{type(le).__name__}: {le}"
                try:
                    market_context=fetch_market_context()
                except Exception as me:
                    market_context["errors"].append(f"{type(me).__name__}: {me}")
                try:
                    notice_rows=fetch_candidate_notices(codes)
                except Exception as ne:
                    notice_error=f"{type(ne).__name__}: {ne}"
            L+=["## 筛选统计",f"- 快照：{len(s)}只；沪深主板非ST初始池：{len(eligible)}只；先按成交额取前150只；这150只中基础条件通过：{len(p)}只；技术分析：{len(analysis_pool)}只；技术通过：{len(picks)}只；日线跳过：{skipped}只.",
                "- 范围：先从本次行情快照中筛出沪深主板非ST股票，按成交额降序只取前150只；市值、成交额、换手率、涨跌幅等基础条件仅在这150只内执行；再对其中通过基础条件的股票逐只做技术分析。不会先对全市场做基础条件筛选后再扩展到150只。通达信备用源补充股本/市值也仅处理成交额前150只。",
                "- 条件：沪深主板、市值30亿—150亿元、成交额≥5000万元、换手率2%—20%、涨幅-2%至7%。",
                "- 技术指标优先使用BaoStock最近一个已完成日K线；价格/涨幅来自盘中快照。技术分不是上涨概率，未做回测。",
                f"- 历史样本归档：{archive_note}",
                "- 每次运行均保存基础候选及技术诊断；当日5分钟K线为尽力获取，非交易时段无分钟数据不影响选股。",""]
            L += ["## 前150只范围内通过基础条件股票的技术分析诊断","- 下表只包含全市场成交额排名前150只中通过基础条件的股票；不代表买入推荐。"]
            if technical_rows:
                td=pd.DataFrame(technical_rows)
                for _,tr in td.iterrows():
                    if pd.notna(tr.get("技术评分")):
                        L.append(f"- {tr['代码']} {tr['名称']}｜评分{int(tr['技术评分'])}/8｜RSI14 {fmt(tr.get('RSI14'))}｜MACD柱 {fmt(tr.get('MACD柱'))}｜K/D {fmt(tr.get('K'))}/{fmt(tr.get('D'))}｜MA5/10/20 {fmt(tr.get('MA5'))}/{fmt(tr.get('MA10'))}/{fmt(tr.get('MA20'))}｜{tr.get('技术结论')}｜{tr.get('未通过原因')}")
                    else:
                        L.append(f"- {tr['代码']} {tr['名称']}｜技术数据不足｜{tr.get('未通过原因')}")
            else:
                L.append("- 无基础候选。")
            L.append("")
            if picks:
                L += ["## 行业与题材资金环境（同花顺）"]
                L += describe_flow(market_context.get("industry"), "行业")
                L += describe_flow(market_context.get("concept"), "概念")
                for err in market_context.get("errors", []):
                    L.append("- 数据源异常："+err)
                L.append("- 资金流向为平台统计口径，不能视为交易所官方逐笔资金流。")
                L.append("")
                L.append("## 独立行情交叉核验（新浪公开快照）")
                if sina_error:
                    L += ["- 新浪核验失败："+sina_error, "- 未完成双源核验时，候选仅供观察。", ""]
                elif sina_rows.empty:
                    L += ["- 新浪快照未匹配到候选股票；不推断为行情为0。", ""]
                else:
                    for _, sr in sina_rows.iterrows():
                        L.append(f"- {sr['代码']}：新浪价{fmt(sr['最新价'])}，涨幅{fmt(sr['涨跌幅'])}%，成交额{fmt(sr['成交额']/1e8)}亿元，时间戳{sr.get('时间戳','未提供')}")
                    L.append("- 两家快照时间可能不同；若与腾讯价格/涨幅差异较大，应放弃该候选，不把单一报价当成已验证价格。")
                    L.append("")
                L.append("## 候选股公告核验")
                if notice_error:
                    L += ["- 公告获取失败："+notice_error, "- 不以缺失数据推断为没有公告。",""]
                elif notice_rows.empty:
                    L += [f"- 公告接口返回{notice_rows.attrs.get('source_rows','未知')}条记录，覆盖日期{notice_rows.attrs.get('source_date_range','未知')}；候选股未匹配到记录。",
                          "- 这只表示本次公开列表未匹配，不代表不存在公告；公告正文仍需按候选证券代码在交易所/巨潮资讯原文复核。",""]
                else:
                    L.append(f"- 公告接口总记录数：{notice_rows.attrs.get('source_rows','未知')}；覆盖日期：{notice_rows.attrs.get('source_date_range','未知')}；匹配证券：{','.join(notice_rows.attrs.get('matched_codes',[])) or '无'}。")
                    code_col=next(x for x in ("代码","证券代码","股票代码") if x in notice_rows.columns)
                    for _, nr in notice_rows.head(20).iterrows():
                        title=next((nr.get(x) for x in ("公告标题","标题","公告名称") if x in notice_rows.columns), "公告标题缺失")
                        date=next((nr.get(x) for x in ("公告日期","日期","发布时间") if x in notice_rows.columns), "日期缺失")
                        name=next((nr.get(x) for x in ("名称","证券简称") if x in notice_rows.columns), "")
                        L.append(f"- {nr.get(code_col,'')} {name}｜{date}｜{title}")
                    L.append("- 公告列表匹配仅为初筛，仍需打开原文核验公告内容及发布时间。")
                    L.append("")
            if lhb_error:
                L += ["## 龙虎榜核验","- 最近已披露龙虎榜获取失败："+lhb_error,"- 不以缺失数据推断股票未上榜。",""]
            elif not p.empty and lhb_rows.empty:
                L += ["## 龙虎榜核验","- 最近可查询的已披露龙虎榜中，候选股未查到记录；这不代表当日盘后榜单已发布。",""]
            elif not lhb_rows.empty:
                L += [f"## 最近已披露龙虎榜（数据日期：{lhb_date}）","- 仅展示入选候选股的匹配记录；此处不是当日尚未公布的龙虎榜。","\x60\x60\x60text",lhb_rows.to_string(index=False),"\x60\x60\x60",""]
            if not picks: L+=["## 结果：空仓观察","无标的达到当前技术评分门槛；请结合上方逐股诊断判断是否放宽技术条件，不为凑数交易。"]
            for i,x in enumerate(picks[:5],1):
                sc,r,pr,a,rs,mh,k,d,m5,m10,m20=x
                sr=sina_rows[sina_rows["代码"].eq(str(r["代码"]))] if not sina_rows.empty else pd.DataFrame()
                cross_ok=False
                cross_note="新浪独立快照未取得，不能完成双源核验。"
                if not sr.empty and np.isfinite(num(sr.iloc[0]["最新价"])) and pr>0:
                    sp=float(sr.iloc[0]["最新价"])
                    price_gap=abs(sp-pr)/pr*100
                    pct_gap=abs(float(sr.iloc[0]["涨跌幅"])-float(r["涨跌幅"]))
                    cross_ok=price_gap<=0.5 and pct_gap<=0.5
                    cross_note=f"腾讯/新浪价格差{price_gap:.3f}%，涨幅差{pct_gap:.3f}个百分点。"
                L += [f"## {i}. {r['名称']}（{r['代码']}）",
                    f"- 市值{fmt(r['总市值']/1e8)}亿元；涨幅{fmt(r['涨跌幅'])}%；成交额{fmt(r['成交额']/1e8)}亿元；换手率{fmt(r['换手率'])}%。",
                    f"- 快照价{fmt(pr)}；技术分{sc}/8；MA5/10/20 {fmt(m5)}/{fmt(m10)}/{fmt(m20)}；RSI14 {fmt(rs)}；MACD柱 {fmt(mh)}；K/D {fmt(k)}/{fmt(d)}。",
                    f"- 独立行情核验：{cross_note}"]
                if cross_ok:
                    L.append(f"- 机械观察区间（非盘口确认）：买入{fmt(pr*.997)}—{fmt(pr*1.003)}；次日止盈{fmt(pr+a)}/{fmt(pr+1.8*a)}；风险退出{fmt(max(pr-1.5*a,pr*.97))}。")
                else:
                    L.append("- 双源价格未通过/未完成核验：不提供具体买入价、止盈价或止损价，只列为观察对象。")
                L += ["- 价格不是盘口支撑阻力确认价，须券商端复核；偏离、公告异常、盘口薄弱或临近涨跌停则放弃。",""]
        except Exception as e: L+=["## 结果：数据不足，空仓观察",f"- 错误：{type(e).__name__}: {e}","- 必要字段未核实，不输出股票及买卖价。"]
    L+=["## 数据边界","- 免费数据可能延迟、限流或变更；无逐笔/Level-2行情。\n- 免费数据源：腾讯公开行情快照；新浪公开行情快照作候选股交叉核验；BaoStock历史日线（失败时尝试新浪历史日线）；同花顺THS行业/概念资金流；公开公告与龙虎榜列表。","- 不依赖任何付费数据订阅或个人行情账号；新浪交叉核验缺失或价差超过0.5%时，不输出具体买卖参考价。","- 未接入完整盘中资金流、实时行业题材强度及公告全量核验；当日龙虎榜另由盘后任务补充。","- 未做历史回测和样本外验证，不提供上涨概率。","- A股T+1、跳空、涨跌停、滑点及费用均影响成交；不构成投资建议。"]
    with open(out,"w",encoding="utf-8") as f: f.write("\n".join(L)+"\n")
    print("Report:",out)

if __name__=="__main__": run()
