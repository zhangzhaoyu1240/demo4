from datetime import datetime
from zoneinfo import ZoneInfo
import os
import pandas as pd

TZ=ZoneInfo("Asia/Shanghai")
now=datetime.now(TZ)
day=now.strftime("%Y%m%d")
os.makedirs("reports",exist_ok=True)
out=f"reports/a-share-lhb-{now:%Y%m%d-%H%M}.md"

def mainboard(code):
    s=str(code).strip().zfill(6)
    return s.startswith(("600","601","603","605","000","001","002","003"))

def main():
    lines=[
        "# 沪深主板当日龙虎榜盘后补充报告",
        f"- 运行时间：{now:%Y-%m-%d %H:%M:%S}（北京时间）",
        f"- 查询交易日期：{now:%Y-%m-%d}",
        "- 说明：当日龙虎榜属于收盘后披露信息，不能用于当日14:30—14:50的买入决策；本报告用于盘后复核及下一交易日风险评估。",
        "- 数据源：AKShare stock_lhb_detail_em（东方财富数据中心公开龙虎榜详情）；数据可能分批更新，需以沪深交易所交易公开信息为最终依据。",
        ""
    ]
    try:
        import akshare as ak
        df=ak.stock_lhb_detail_em(start_date=day,end_date=day)
        if df is None or df.empty:
            lines += ["## 状态：当日榜单尚未获取到","- 当前接口返回空表。可能是当日未有符合披露条件的股票，也可能是数据源尚未更新；不能据此断言全市场无人上榜。"]
        else:
            code_col=next((c for c in ["代码","证券代码","股票代码"] if c in df.columns),None)
            if not code_col:
                raise RuntimeError("返回龙虎榜数据缺少股票代码字段；实际字段："+",".join(map(str,df.columns)))
            d=df.copy()
            d[code_col]=d[code_col].astype(str).str.extract(r"(\d{6})",expand=False)
            d=d[d[code_col].notna() & d[code_col].map(mainboard)].copy()
            lines += [f"## 获取结果：{len(d)}条沪深主板龙虎榜记录",f"- 原始返回：{len(df)}条；主板过滤后：{len(d)}条。",""]
            if d.empty:
                lines += ["当日返回记录中没有沪深主板股票。"]
            else:
                lines += ["## 龙虎榜明细","\x60\x60\x60text",d.head(150).to_string(index=False),"\x60\x60\x60",""]
                lines += ["## 字段口径","- 金额、上榜原因及席位字段沿用数据源原始值，不自行推断单位。","- 若接口返回多日/多原因记录，按原始行展示，不合并成未经核验的单日席位结论。"]
    except Exception as e:
        lines += ["## 状态：获取失败",f"- {type(e).__name__}: {e}","- 未用旧数据冒充当日数据；请稍后重试或核对交易所官网交易公开信息。"]
    with open(out,"w",encoding="utf-8") as f:
        f.write("\\n".join(lines)+"\\n")
    print("Report:",out)

if __name__=="__main__":
    main()
