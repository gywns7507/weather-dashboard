"""전국 시도별 날씨 대시보드 — 기상청 ASOS 일자료를 시도 단위로 집계한 summary.csv 를 보여 준다.

- 역할: data/summary.csv(시도 × 날짜)와 data/summary_meta.json(생성 시각)을 읽어
  요약 카드, 일별 / 월별 / 전년 대비 차트, 데이터 표를 그린다.
- 왜 분리: 이 저장소는 공개용이라 화면과 집계 결과만 둔다. 수집·전처리는 비공개 저장소
  weather-pipeline 이 맡고, 매일 16:00(KST) 이후 summary.csv 를 갱신해 이 저장소에 올린다.
- 실행: `streamlit run streamlit_app.py` (Streamlit Community Cloud 도 이 파일을 실행)

데이터 규칙 (weather-pipeline DECISIONS 참고):
  - 평균기온·강수량: 시도 안 지점들의 평균 / 최저·최고기온: 시도 안 지점 중 가장 낮은·높은 값
  - 결측 지점은 빼고 계산, 강수량 빈 값은 0mm (단 그날 평균기온도 없으면 결측)
  - *_ly: 1년 전 같은 월·일 값, *_diff: 올해 - 작년
"""

import json
from datetime import datetime
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

DATA_DIR = Path(__file__).parent / "data"
SUMMARY_CSV = DATA_DIR / "summary.csv"
META_JSON = DATA_DIR / "summary_meta.json"

MAX_REGIONS = 4  # 한 화면에서 구분 가능한 색 수 (색 4개까지 서로 구분되도록 검증된 팔레트)
DEFAULT_REGIONS = ["서울"]
PERIODS = {"최근 30일": 30, "최근 90일": 90, "최근 1년": 365, "전체": None}
DEFAULT_PERIOD = "최근 90일"

# ---------- 색 (지역 색은 지역에 고정, 밝은/어두운 테마별로 따로 고른 값) ----------
SERIES = {
    "light": ["#2a78d6", "#eb6834", "#1baf7a", "#eda100"],  # 파랑, 주황, 청록, 노랑
    "dark": ["#3987e5", "#d95926", "#199e70", "#c98500"],
}
WARM = {"light": "#e34948", "dark": "#e66767"}  # 작년보다 따뜻 / 강수량 적음(건조) 쪽
COOL = {"light": "#2a78d6", "dark": "#3987e5"}  # 작년보다 추움 / 강수량 많음 쪽
MUTED = "#898781"  # 보조선(작년 선, 십자선)


def theme_mode() -> str:
    """현재 화면 테마('light' / 'dark'). 알 수 없으면 light."""
    try:
        return "dark" if st.context.theme.type == "dark" else "light"
    except Exception:
        return "light"


# ---------- 데이터 읽기 ----------
@st.cache_data(ttl=3600)  # 1시간마다 다시 읽음 → 새 CSV가 1시간 안에 반영 (PLAN 4단계)
def load_summary() -> pd.DataFrame:
    """summary.csv → DataFrame (date 는 날짜 타입). 컬럼 약속은 weather-pipeline D-021."""
    return pd.read_csv(SUMMARY_CSV, parse_dates=["date"])


@st.cache_data(ttl=3600)
def load_meta() -> dict:
    """summary_meta.json → dict (생성 시각, 데이터 기간 등)."""
    return json.loads(META_JSON.read_text(encoding="utf-8"))


def fmt(value: float, unit: str) -> str:
    """숫자 → '12.3℃' 형식. 결측이면 '—'."""
    return "—" if pd.isna(value) else f"{value:.1f}{unit}"


def region_colors(selected: list[str]) -> dict[str, str]:
    """지역 → 색. 한 번 받은 색은 다른 지역을 추가·삭제해도 바뀌지 않는다 (색은 지역을 따라감)."""
    slots: dict[str, int] = st.session_state.setdefault("color_slots", {})
    for region in list(slots):
        if region not in selected:
            del slots[region]  # 빠진 지역의 색 칸을 비움
    for region in selected:
        if region not in slots:
            used = set(slots.values())
            slots[region] = next(i for i in range(MAX_REGIONS) if i not in used)
    palette = SERIES[theme_mode()]
    return {region: palette[slots[region]] for region in selected}


def color_scale(colors: dict[str, str]) -> alt.Scale:
    return alt.Scale(domain=list(colors), range=list(colors.values()))


def show(chart: alt.Chart) -> None:
    """차트를 화면 폭에 맞춰 그린다. (Streamlit 버전에 따라 폭 옵션 이름이 달라 둘 다 지원)"""
    try:
        st.altair_chart(chart, theme="streamlit", width="stretch")
    except TypeError:
        st.altair_chart(chart, theme="streamlit", use_container_width=True)


def add_month_labels(out: pd.DataFrame) -> pd.DataFrame:
    """'YYYY-MM' 라벨을 붙이고, 1일~말일이 다 차지 않은 달은 '(1~22일)'처럼 실제 날짜 범위를 덧붙인다."""
    out = out.copy()
    full = (out["first"].dt.day == 1) & (out["last"].dt.day == out["last"].dt.days_in_month)
    out["label"] = [
        f"{m:%Y-%m}" if is_full else f"{m:%Y-%m} ({f.day}~{l.day}일)"
        for m, f, l, is_full in zip(out["month"].dt.to_timestamp(), out["first"], out["last"], full)
    ]
    return out


def crosshair(data: pd.DataFrame, x: alt.X, y: str, tooltip: list) -> list[alt.Chart]:
    """마우스를 올린 날짜에 세로선을 긋고 가장 가까운 점의 값을 툴팁으로 보여 주는 층."""
    hover = alt.selection_point(fields=["date"], nearest=True, on="pointerover",
                                clear="pointerout", empty=False)
    points = alt.Chart(data).mark_point(size=120, opacity=0).encode(
        x=x, y=alt.Y(f"{y}:Q"), tooltip=tooltip).add_params(hover)
    rule = alt.Chart(data).mark_rule(color=MUTED, strokeWidth=1).encode(x=x).transform_filter(hover)
    return [points, rule]


# ---------- 화면 구성 요소 ----------
def render_header(meta: dict) -> None:
    st.title("전국 시도별 날씨")
    generated = datetime.fromisoformat(meta["generated_at"])
    st.caption(
        f"데이터 기준: **{generated:%Y-%m-%d %H:%M} KST** · "
        f"관측 기간 {meta['data_start']} ~ {meta['data_end']} · "
        "출처: 기상청 지상(종관, ASOS) 일자료 (공공데이터포털)"
    )


def render_kpis(df: pd.DataFrame, region: str) -> None:
    """첫 번째 선택 지역의 마지막 날 요약 카드. 증감 색은 좋고 나쁨이 아니므로 끈다(delta_color='off')."""
    last = df[df["sido"] == region].sort_values("date").iloc[-1]
    st.markdown(f"**{region} · {last['date']:%Y-%m-%d}** (전년 같은 날 대비)")
    c1, c2, c3, c4 = st.columns(4)

    def delta(value: float, unit: str) -> str | None:
        # 차이가 없거나(0) 비교 값이 없으면 증감 줄을 숨긴다 (0인데 ↑ 화살표가 보이지 않게)
        return None if pd.isna(value) or value == 0 else f"{value:+.1f}{unit}"

    temp_delta = delta(last["avg_ta_diff"], "℃")
    rain_delta = delta(last["sum_rn_diff"], "mm")
    c1.metric("평균기온", fmt(last["avg_ta"], "℃"), temp_delta, delta_color="off")
    c2.metric("최저기온", fmt(last["min_ta"], "℃"), help="시도 안 지점 중 가장 낮은 값")
    c3.metric("최고기온", fmt(last["max_ta"], "℃"), help="시도 안 지점 중 가장 높은 값")
    c4.metric("일강수량", fmt(last["sum_rn"], "mm"), rain_delta, delta_color="off",
              help="시도 안 지점들의 평균")


def daily_tab(df: pd.DataFrame, colors: dict[str, str]) -> pd.DataFrame:
    """일별 기온·강수량. 화면에 보인 데이터(표 보기용)를 돌려준다."""
    period = st.radio("기간", list(PERIODS), index=list(PERIODS).index(DEFAULT_PERIOD),
                      horizontal=True, label_visibility="collapsed")
    days = PERIODS[period]
    view = df if days is None else df[df["date"] > df["date"].max() - pd.Timedelta(days=days)]
    x = alt.X("date:T", title=None, axis=alt.Axis(format="%m/%d" if days and days <= 90 else "%Y-%m"))
    tooltip = [alt.Tooltip("date:T", title="날짜", format="%Y-%m-%d"),
               alt.Tooltip("sido:N", title="지역"),
               alt.Tooltip("avg_ta:Q", title="평균기온(℃)", format=".1f"),
               alt.Tooltip("min_ta:Q", title="최저기온(℃)", format=".1f"),
               alt.Tooltip("max_ta:Q", title="최고기온(℃)", format=".1f"),
               alt.Tooltip("sum_rn:Q", title="일강수량(mm)", format=".1f")]
    color = alt.Color("sido:N", scale=color_scale(colors), title="지역", sort=list(colors))

    # ① 기온: 평균기온 선 (+ 지역이 1개면 최저~최고 범위 띠)
    st.subheader("기온 (℃)")
    layers = []
    if len(colors) == 1:
        only = next(iter(colors.values()))
        layers.append(alt.Chart(view).mark_area(opacity=0.18, color=only).encode(
            x=x, y=alt.Y("min_ta:Q", title=None), y2="max_ta:Q"))
        st.caption("선: 평균기온 · 옅은 띠: 최저기온 ~ 최고기온")
    layers.append(alt.Chart(view).mark_line(strokeWidth=2).encode(
        x=x, y=alt.Y("avg_ta:Q", title=None), color=color))
    show(alt.layer(*layers, *crosshair(view, x, "avg_ta", tooltip)).properties(height=320))

    # ② 일강수량: 막대 (지역이 여러 개면 지역마다 작은 차트로)
    st.subheader("일강수량 (mm)")
    bars = alt.Chart(view).mark_bar(cornerRadiusEnd=2).encode(
        x=x, y=alt.Y("sum_rn:Q", title=None), color=alt.Color("sido:N", scale=color_scale(colors), legend=None),
        tooltip=tooltip)
    if len(colors) == 1:
        show(bars.properties(height=200))
    else:
        show(bars.properties(height=110).facet(
            row=alt.Row("sido:N", title=None, sort=list(colors), header=alt.Header(labelAngle=0))))
    return view


def monthly_frame(df: pd.DataFrame) -> pd.DataFrame:
    """일별 → 월별 (기온 평균, 최저의 최저, 최고의 최고, 강수량 합계). 덜 찬 달은 표시를 붙인다."""
    m = df.assign(month=df["date"].dt.to_period("M"))
    out = m.groupby(["sido", "month"], as_index=False).agg(
        avg_ta=("avg_ta", "mean"), min_ta=("min_ta", "min"), max_ta=("max_ta", "max"),
        sum_rn=("sum_rn", lambda s: s.sum(min_count=1)), first=("date", "min"), last=("date", "max"))
    out = add_month_labels(out)
    out["month"] = out["month"].dt.to_timestamp()
    return out


def monthly_tab(df: pd.DataFrame, colors: dict[str, str]) -> None:
    m = monthly_frame(df)
    color = alt.Color("sido:N", scale=color_scale(colors), title="지역", sort=list(colors))
    tooltip = [alt.Tooltip("label:N", title="월"), alt.Tooltip("sido:N", title="지역"),
               alt.Tooltip("avg_ta:Q", title="월평균기온(℃)", format=".1f"),
               alt.Tooltip("min_ta:Q", title="월최저기온(℃)", format=".1f"),
               alt.Tooltip("max_ta:Q", title="월최고기온(℃)", format=".1f"),
               alt.Tooltip("sum_rn:Q", title="월강수량(mm)", format=".1f")]

    st.subheader("월평균기온 (℃)")
    show(alt.Chart(m).mark_line(strokeWidth=2, point=alt.OverlayMarkDef(size=64, filled=True)).encode(
        x=alt.X("month:T", title=None, axis=alt.Axis(format="%Y-%m")),
        y=alt.Y("avg_ta:Q", title=None), color=color, tooltip=tooltip).properties(height=300))

    st.subheader("월강수량 합계 (mm)")
    show(alt.Chart(m).mark_bar(cornerRadiusEnd=3).encode(
        x=alt.X("label:O", title=None, sort=None, axis=alt.Axis(labelAngle=-45)),
        xOffset=alt.XOffset("sido:N", sort=list(colors)),
        y=alt.Y("sum_rn:Q", title=None), color=color, tooltip=tooltip).properties(height=300))
    partial = m.loc[m["label"].str.contains("일"), "label"].unique()
    if len(partial):
        st.caption(f"{', '.join(partial)}: 아직 다 차지 않은 달이라 합계가 작게 보일 수 있습니다.")


def yoy_frame(df: pd.DataFrame) -> pd.DataFrame:
    """월별 전년 대비. 올해·작년 값이 둘 다 있는 '같은 날짜'끼리만 모아 비교한다 (덜 찬 달도 공정하게)."""
    m = df.assign(month=df["date"].dt.to_period("M"))
    both_temp = m["avg_ta"].notna() & m["avg_ta_ly"].notna()  # 기온: 올해·작년 값이 다 있는 날
    both_rain = m["sum_rn"].notna() & m["sum_rn_ly"].notna()  # 강수량: 올해·작년 값이 다 있는 날
    m = m.assign(
        t_cur=m["avg_ta"].where(both_temp), t_ly=m["avg_ta_ly"].where(both_temp),
        r_cur=m["sum_rn"].where(both_rain), r_ly=m["sum_rn_ly"].where(both_rain),
    )[both_temp | both_rain]
    if m.empty:
        return pd.DataFrame()
    out = m.groupby(["sido", "month"], as_index=False).agg(
        avg_ta=("t_cur", "mean"), avg_ta_ly=("t_ly", "mean"),
        sum_rn=("r_cur", lambda s: s.sum(min_count=1)), sum_rn_ly=("r_ly", lambda s: s.sum(min_count=1)),
        first=("date", "min"), last=("date", "max"))
    # 반올림한 값끼리 빼서, 툴팁에 보이는 '올해 - 작년'과 '차'가 정확히 맞게 한다
    for col in ["avg_ta", "avg_ta_ly", "sum_rn", "sum_rn_ly"]:
        out[col] = out[col].round(1)
    out["avg_ta_diff"] = (out["avg_ta"] - out["avg_ta_ly"]).round(1)
    out["sum_rn_diff"] = (out["sum_rn"] - out["sum_rn_ly"]).round(1)
    return add_month_labels(out)


def diverging_bars(data: pd.DataFrame, field: str, labels: tuple[str, str], colors: tuple[str, str],
                   tooltip: list, regions: list[str]) -> alt.Chart:
    """0을 기준으로 위/아래로 뻗는 막대. 부호에 따라 두 색 (labels[0]=양수 쪽)."""
    data = data.assign(sign=data[field].apply(lambda v: labels[0] if v > 0 else labels[1]))
    base = alt.Chart(data)  # 막대와 0 기준선이 같은 데이터를 써야 지역별로 나눠 그릴(facet) 수 있다
    bars = base.mark_bar(cornerRadiusEnd=3).encode(
        x=alt.X("label:O", title=None, sort=None, axis=alt.Axis(labelAngle=-45)),
        y=alt.Y(f"{field}:Q", title=None),
        color=alt.Color("sign:N", scale=alt.Scale(domain=list(labels), range=list(colors)), title=None),
        tooltip=tooltip)
    zero = base.mark_rule(color=MUTED).encode(y=alt.datum(0))
    chart = alt.layer(bars, zero).properties(height=220 if len(regions) == 1 else 130)
    if len(regions) > 1:
        chart = chart.facet(row=alt.Row("sido:N", title=None, sort=regions, header=alt.Header(labelAngle=0)))
    return chart


def yoy_tab(df: pd.DataFrame, colors: dict[str, str]) -> None:
    mode = theme_mode()
    regions = list(colors)
    y = yoy_frame(df)
    if y.empty:
        st.info("전년 같은 날 자료가 있는 기간이 아직 없습니다.")
        return
    st.caption(f"{y['label'].iloc[0][:4]}년부터 비교 가능 · 올해와 작년 값이 모두 있는 날짜끼리만 비교합니다.")
    tooltip = [alt.Tooltip("label:N", title="월"), alt.Tooltip("sido:N", title="지역"),
               alt.Tooltip("avg_ta:Q", title="올해 평균기온(℃)", format=".1f"),
               alt.Tooltip("avg_ta_ly:Q", title="작년 평균기온(℃)", format=".1f"),
               alt.Tooltip("avg_ta_diff:Q", title="기온 차(℃)", format="+.1f"),
               alt.Tooltip("sum_rn:Q", title="올해 강수량(mm)", format=".1f"),
               alt.Tooltip("sum_rn_ly:Q", title="작년 강수량(mm)", format=".1f"),
               alt.Tooltip("sum_rn_diff:Q", title="강수량 차(mm)", format="+.1f")]

    st.subheader("월평균기온 차 (올해 − 작년, ℃)")
    show(diverging_bars(y.dropna(subset=["avg_ta_diff"]), "avg_ta_diff",
                        ("작년보다 따뜻", "작년보다 추움"), (WARM[mode], COOL[mode]), tooltip, regions))

    st.subheader("월강수량 차 (올해 − 작년, mm)")
    show(diverging_bars(y.dropna(subset=["sum_rn_diff"]), "sum_rn_diff",
                        ("작년보다 많음", "작년보다 적음"), (COOL[mode], WARM[mode]), tooltip, regions))

    # ③ 올해 vs 작년 겹쳐보기 (지역 1개 선택)
    st.subheader("올해 vs 작년 일평균기온 (℃)")
    region = st.selectbox("지역", regions, label_visibility="collapsed") if len(regions) > 1 else regions[0]
    year = df["date"].max().year
    this = df[(df["sido"] == region) & (df["date"].dt.year == year)]
    long = pd.concat([
        this.assign(series=f"{year}년", value=this["avg_ta"]),
        this.assign(series=f"{year - 1}년", value=this["avg_ta_ly"]),
    ])[["date", "series", "value", "avg_ta", "avg_ta_ly", "avg_ta_diff"]]
    x = alt.X("date:T", title=None, axis=alt.Axis(format="%m월"))
    tip = [alt.Tooltip("date:T", title="날짜(월·일)", format="%m-%d"),
           alt.Tooltip("avg_ta:Q", title=f"{year}년(℃)", format=".1f"),
           alt.Tooltip("avg_ta_ly:Q", title=f"{year - 1}년(℃)", format=".1f"),
           alt.Tooltip("avg_ta_diff:Q", title="차이(℃)", format="+.1f")]
    lines = alt.Chart(long).mark_line(strokeWidth=2).encode(
        x=x, y=alt.Y("value:Q", title=None),
        color=alt.Color("series:N", title=None, sort=[f"{year}년", f"{year - 1}년"],
                        scale=alt.Scale(domain=[f"{year}년", f"{year - 1}년"], range=[colors[region], MUTED])))
    show(alt.layer(lines, *crosshair(this, x, "avg_ta", tip)).properties(height=300))
    st.caption(f"{region} · {year - 1}년 선은 1년 전 같은 월·일 값입니다.")


TABLE_COLUMNS = {
    "date": "날짜", "sido": "지역", "stn_count": "지점 수", "avg_ta": "평균기온(℃)", "min_ta": "최저기온(℃)",
    "max_ta": "최고기온(℃)", "sum_rn": "일강수량(mm)", "avg_ta_ly": "작년 평균기온(℃)",
    "sum_rn_ly": "작년 일강수량(mm)", "avg_ta_diff": "기온 차(℃)", "sum_rn_diff": "강수량 차(mm)",
}


def render_table(view: pd.DataFrame) -> None:
    with st.expander("데이터 표 보기"):
        table = view.sort_values(["date", "sido"], ascending=[False, True]).rename(columns=TABLE_COLUMNS)
        config = {"날짜": st.column_config.DateColumn(format="YYYY-MM-DD")}
        for name in TABLE_COLUMNS.values():
            if name.endswith(("(℃)", "(mm)")):  # 기온·강수량은 0.0, -12.0 처럼 소수점 1자리로
                config[name] = st.column_config.NumberColumn(format="%.1f")
        st.dataframe(table, hide_index=True, column_config=config)


# ---------- 메인 ----------
def main() -> None:
    st.set_page_config(page_title="전국 시도별 날씨", page_icon="🌤️", layout="wide")
    df, meta = load_summary(), load_meta()
    render_header(meta)

    sido_list = sorted(df["sido"].unique())
    selected = st.multiselect("지역 (최대 4개)", sido_list, default=DEFAULT_REGIONS,
                              max_selections=MAX_REGIONS)
    if not selected:
        st.info("지역을 하나 이상 선택하세요.")
        st.stop()
    colors = region_colors(selected)
    data = df[df["sido"].isin(selected)]

    render_kpis(data, selected[0])
    daily, monthly, yoy = st.tabs(["일별", "월별", "전년 대비"])
    with daily:
        view = daily_tab(data, colors)
    with monthly:
        monthly_tab(data, colors)
    with yoy:
        yoy_tab(data, colors)

    render_table(view)
    st.caption("최저·최고기온은 시도 안 관측 지점 중 가장 낮은·높은 값, 평균기온·강수량은 지점 평균입니다. "
               "관측이 비어 있는 지점은 계산에서 빠집니다.")


main()
