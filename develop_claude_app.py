import streamlit as st      # Streamlit 라이브러리 가져오기
import pandas as pd         # 데이터 처리를 위한 pandas 가져오기
import plotly.express as px # 시각화를 위한 Plotly Express 가져오기
from pathlib import Path    # 파일 경로 처리를 위한 pathlib 가져오기

# 설정: Streamlit page
st.set_page_config(
    page_title="Data Dashboard",  # 브라우저 탭 제목
    layout="wide"                 # 와이드 레이아웃 사용
)

# ----------------------------------------------------------------------
# 상수 정의
# ----------------------------------------------------------------------
# CSV 파일 경로 (실행 위치와 관계없이 이 스크립트와 같은 폴더에서 찾음)
DATA_PATH = Path(__file__).parent / "sample_data.csv"

# 데이터에 반드시 있어야 하는 컬럼 (컬럼명은 app.py와 동일하게 유지)
REQUIRED_COLUMNS = [
    "date", "region", "category", "temperature", "humidity",
    "wind_speed", "rainfall", "risk_score", "risk_level",
]

# 위험 등급 정렬 순서 (낮음 -> 높음)
LEVEL_ORDER = ["Low", "Medium", "High", "Very High"]

# 위험 등급별 색상 (모든 차트에서 같은 색 사용)
LEVEL_COLORS = {
    "Low": "#2E9E6B",
    "Medium": "#F2C037",
    "High": "#F28C28",
    "Very High": "#D64545",
}

# 위험 등급 기준선 (트렌드 차트에 점선으로 표시, 필요하면 값 조정)
RISK_THRESHOLDS = {"Medium": 40, "High": 60, "Very High": 80}

# 관계 분석에 사용할 수치형 변수
NUMERIC_VARS = ["temperature", "humidity", "wind_speed", "rainfall"]

# 트렌드 집계 단위 -> pandas period 규칙 (None이면 일 단위 그대로)
FREQ_RULES = {"Daily": None, "Weekly": "W", "Monthly": "M"}

# 필터 조합별 캐시에 보관할 최대 개수 (메모리 사용량 제한)
MAX_ENTRIES = 64


# ----------------------------------------------------------------------
# Streamlit 버전 호환 처리
#   - 최신 버전: width="stretch" 사용
#   - 구버전: use_container_width=True 사용
# ----------------------------------------------------------------------
def get_stretch_kwargs():
    try:
        major, minor = (int(v) for v in st.__version__.split(".")[:2])
    except ValueError:
        return {"use_container_width": True}
    if (major, minor) >= (1, 50):
        return {"width": "stretch"}
    return {"use_container_width": True}

STRETCH = get_stretch_kwargs()

# 위젯이 바뀔 때 해당 영역만 다시 실행하는 st.fragment (구버전은 experimental 이름, 없으면 그대로 실행)
fragment = (
    getattr(st, "fragment", None)
    or getattr(st, "experimental_fragment", None)
    or (lambda func: func)
)

# 차트를 페이지 너비에 맞춰 표시
def show_chart(fig):
    st.plotly_chart(fig, **STRETCH)

# 테이블을 페이지 너비에 맞춰 표시 (행 인덱스 숨김)
def show_table(data, **kwargs):
    st.dataframe(data, hide_index=True, **STRETCH, **kwargs)


# ----------------------------------------------------------------------
# 데이터 로드: 필터와 무관한 값은 여기서 한 번만 미리 계산
# ----------------------------------------------------------------------
# 성능 향상을 위해 로드한 데이터 캐싱
# (version 인자는 계산에 쓰지 않고 캐시 키로만 사용: CSV가 바뀌면 자동으로 다시 로드)
@st.cache_data(show_spinner=False)
def load_data(version):
    # CSV 파일 읽기
    df = pd.read_csv(DATA_PATH, encoding="utf-8-sig")

    # 날짜 컬럼을 datetime 형식으로 변환
    df["date"] = pd.to_datetime(df["date"])

    # 날짜순 정렬
    df = df.sort_values("date").reset_index(drop=True)

    # 고위험(High, Very High) 여부를 미리 계산
    df["_is_high"] = df["risk_level"].isin(["High", "Very High"])

    # 일/주/월 집계용 기간 시작일을 미리 계산 (트렌드 탭에서 재계산하지 않도록)
    for freq_name, rule in FREQ_RULES.items():
        if rule is None:
            df[f"_period_{freq_name}"] = df["date"].dt.normalize()
        else:
            df[f"_period_{freq_name}"] = df["date"].dt.to_period(rule).dt.start_time

    return df

# 데이터셋 로드 (파일이 없으면 안내 후 중단)
try:
    data_version = DATA_PATH.stat().st_mtime
    df = load_data(data_version)
except FileNotFoundError:
    st.error("sample_data.csv 파일을 찾을 수 없습니다. claude_app.py와 같은 폴더에 두세요.")
    st.stop()

# 필수 컬럼 확인
missing_cols = [c for c in REQUIRED_COLUMNS if c not in df.columns]
if missing_cols:
    st.error(f"CSV에 필요한 컬럼이 없습니다: {', '.join(missing_cols)}")
    st.stop()

# 화면 표시·CSV 저장에는 "_"로 시작하는 내부 계산용 컬럼을 제외
VIEW_COLS = [c for c in df.columns if not c.startswith("_")]

# 전체 데이터 기준 값 (KPI 비교용) - 한 번만 계산
@st.cache_data(show_spinner=False)
def get_overall_stats(version, _df):
    return {
        "avg": _df["risk_score"].mean(),
        "high_ratio": _df["_is_high"].mean() * 100,
    }

overall = get_overall_stats(data_version, df)


# ----------------------------------------------------------------------
# 필터 조건별 캐시 함수
#   - key: 필터 조건을 담은 튜플 (캐시 키). 같은 조건이면 계산 없이 결과를 재사용
#   - _filtered: 캐시 키에서 제외되는 데이터 (key에서 파생되므로 해시 비용 절약)
# ----------------------------------------------------------------------
# 필터 조건으로 데이터셋 필터링
@st.cache_data(max_entries=MAX_ENTRIES, show_spinner=False)
def get_filtered(key, _df):
    _, sel_regions, sel_categories, sel_levels, (low, high), start, end = key

    # 날짜는 Timestamp로 직접 비교 (행마다 .dt.date 객체를 만드는 것보다 빠름)
    mask = (
        _df["region"].isin(sel_regions) &
        _df["category"].isin(sel_categories) &
        _df["risk_level"].isin(sel_levels) &
        _df["risk_score"].between(low, high) &
        (_df["date"] >= pd.Timestamp(start)) &
        (_df["date"] < pd.Timestamp(end) + pd.Timedelta(days=1))
    )
    return _df[mask]

# KPI 요약 통계 계산
@st.cache_data(max_entries=MAX_ENTRIES, show_spinner=False)
def get_kpis(key, _filtered):
    return {
        "rows": len(_filtered),
        "avg": _filtered["risk_score"].mean(),
        "max": _filtered["risk_score"].max(),
        "high_ratio": _filtered["_is_high"].mean() * 100,
    }

# 추이 차트 생성 (집계 단위별)
@st.cache_data(max_entries=MAX_ENTRIES, show_spinner=False)
def get_trend_fig(key, freq, _filtered):
    # 미리 계산해 둔 기간 컬럼으로 집계
    period_col = f"_period_{freq}"
    trend = (
        _filtered
        .groupby(period_col, as_index=False)
        .agg(risk_score=("risk_score", "mean"), rows=("risk_score", "size"))
        .rename(columns={period_col: "period"})
    )

    # 라인 차트 생성
    fig = px.line(
        trend,
        x="period",
        y="risk_score",
        markers=True,
        hover_data=["rows"],
        title=f"Average score over time ({freq})"
    )

    # 위험 등급 기준선 표시
    for level_name, threshold in RISK_THRESHOLDS.items():
        fig.add_hline(
            y=threshold,
            line_dash="dot",
            line_color=LEVEL_COLORS[level_name],
            annotation_text=f"{level_name} ({threshold}+)",
            annotation_position="top left"
        )

    # 축 이름 지정
    fig.update_layout(xaxis_title="date", yaxis_title="average risk_score")
    return fig

# 지역 탭 차트 생성 (막대 + 히트맵)
@st.cache_data(max_entries=MAX_ENTRIES, show_spinner=False)
def get_region_figs(key, _filtered):
    # 지역별 평균 위험 점수 계산
    region_summary = (
        _filtered
        .groupby("region", as_index=False)["risk_score"]
        .mean()
        .sort_values("risk_score", ascending=False)
    )
    bar_fig = px.bar(
        region_summary,
        x="region",
        y="risk_score",
        text_auto=".1f",
        title="Average score by region"
    )

    # 지역 x 카테고리 평균 점수 히트맵 생성
    heat = _filtered.pivot_table(
        index="region",
        columns="category",
        values="risk_score",
        aggfunc="mean"
    )
    heat_fig = px.imshow(
        heat,
        text_auto=".1f",
        aspect="auto",
        color_continuous_scale="OrRd",
        title="Average score: region x category"
    )
    return bar_fig, heat_fig

# 카테고리 탭 차트 생성 (건수 + 비율)
@st.cache_data(max_entries=MAX_ENTRIES, show_spinner=False)
def get_category_figs(key, _filtered):
    # 카테고리·위험 등급별 건수 집계
    level_summary = (
        _filtered
        .groupby(["category", "risk_level"], as_index=False)
        .size()
        .rename(columns={"size": "count"})
    )

    # 그룹 막대 차트 생성 (건수)
    count_fig = px.bar(
        level_summary,
        x="category",
        y="count",
        color="risk_level",
        barmode="group",
        category_orders={"risk_level": levels},
        color_discrete_map=LEVEL_COLORS,
        title="Level by category (count)"
    )

    # 100% 누적 막대 차트 생성 (비율)
    share_fig = px.bar(
        level_summary,
        x="category",
        y="count",
        color="risk_level",
        category_orders={"risk_level": levels},
        color_discrete_map=LEVEL_COLORS,
        title="Level by category (share %)"
    )
    # barnorm은 px.bar 인자가 아니라 레이아웃 속성이므로 update_layout으로 지정
    share_fig.update_layout(barnorm="percent", yaxis_title="percent")
    return count_fig, share_fig

# 산점도 생성 (X 변수별)
@st.cache_data(max_entries=MAX_ENTRIES, show_spinner=False)
def get_scatter_fig(key, x_var, _filtered):
    return px.scatter(
        _filtered,
        x=x_var,
        y="risk_score",
        color="risk_level",
        category_orders={"risk_level": levels},
        color_discrete_map=LEVEL_COLORS,
        hover_data=["date", "region", "category"],
        title=f"{x_var} and score"
    )

# 상관계수 히트맵 생성
@st.cache_data(max_entries=MAX_ENTRIES, show_spinner=False)
def get_corr_fig(key, _filtered):
    corr = _filtered[NUMERIC_VARS + ["risk_score"]].corr()
    return px.imshow(
        corr,
        text_auto=".2f",
        zmin=-1,
        zmax=1,
        color_continuous_scale="RdBu_r",
        title="Correlation matrix"
    )

# 분포 탭 차트 생성 (히스토그램 + 박스플롯)
@st.cache_data(max_entries=MAX_ENTRIES, show_spinner=False)
def get_distribution_figs(key, _filtered):
    # 위험 점수 분포를 보여주는 히스토그램 생성 (등급별 색상)
    hist_fig = px.histogram(
        _filtered,
        x="risk_score",
        color="risk_level",
        nbins=20,
        category_orders={"risk_level": levels},
        color_discrete_map=LEVEL_COLORS,
        title="Score distribution"
    )
    hist_fig.update_layout(xaxis_title="risk_score", yaxis_title="count")

    # 카테고리별 점수 분포 박스플롯 생성
    box_fig = px.box(
        _filtered,
        x="category",
        y="risk_score",
        color="category",
        title="Score spread by category"
    )
    box_fig.update_layout(showlegend=False)
    return hist_fig, box_fig

# 위험 점수 상위 N개 추출
@st.cache_data(max_entries=MAX_ENTRIES, show_spinner=False)
def get_top_rows(key, top_n, _filtered):
    return _filtered.nlargest(top_n, "risk_score")[VIEW_COLS]

# 다운로드용 CSV 변환 (버튼을 누르지 않아도 매번 인코딩하지 않도록 캐싱)
@st.cache_data(max_entries=MAX_ENTRIES, show_spinner=False)
def get_csv(key, _filtered):
    return _filtered[VIEW_COLS].to_csv(index=False).encode("utf-8-sig")


# 메인 페이지 제목 표시
st.title("Data Dashboard")

# 짧은 설명 표시
st.write("Python streamlit 클로드 디벨롭 버전.")

# 섹션 제목 표시
st.subheader("Data Preview")

# 상위 20개 행 표시: DataFrame
show_table(df[VIEW_COLS].head(20))

# 필터 옵션용 고유값 추출
regions = sorted(df["region"].dropna().unique())
categories = sorted(df["category"].dropna().unique())

# 위험 등급은 낮은 순서대로 정렬 (데이터에 존재하는 값만 사용)
levels = [lv for lv in LEVEL_ORDER if lv in df["risk_level"].unique()]
# 정해진 순서에 없는 등급이 있으면 뒤에 추가
levels += sorted(set(df["risk_level"].dropna().unique()) - set(levels))

# 사용 가능한 날짜 범위 추출
min_date = df["date"].min().date()
max_date = df["date"].max().date()

# 모든 필터값을 기본값으로 초기화
def reset_filters():
    st.session_state["region_filter"] = regions
    st.session_state["category_filter"] = categories
    st.session_state["level_filter"] = levels
    st.session_state["score_filter"] = (0, 100)
    st.session_state["date_filter"] = (min_date, max_date)

# 앱 최초 실행 시 필터 초기화
if "region_filter" not in st.session_state:
    reset_filters()

# 인터랙티브 필터용 사이드바 생성
with st.sidebar:
    # 필터 섹션 제목 표시
    st.header("Filters")

    # 모든 필터를 기본값으로 초기화 (on_click 콜백이라 별도 rerun 불필요)
    st.button("Reset filters", on_click=reset_filters)

    # 지역 한 개 이상 선택
    selected_regions = st.multiselect(
        "Region",
        options=regions,
        key="region_filter"
    )

    # 카테고리 한 개 이상 선택
    selected_categories = st.multiselect(
        "Category",
        options=categories,
        key="category_filter"
    )

    # 위험 등급 한 개 이상 선택
    selected_levels = st.multiselect(
        "Risk level",
        options=levels,
        key="level_filter"
    )

    # 점수 범위 선택
    score_range = st.slider(
        "Score range",
        min_value=0,
        max_value=100,
        key="score_filter"
    )

    # 날짜 범위 선택
    date_range = st.date_input(
        "Date range",
        min_value=min_date,
        max_value=max_date,
        key="date_filter"
    )

# 시작일과 종료일이 모두 선택됐는지 확인
if isinstance(date_range, tuple) and len(date_range) == 2:
    start_date, end_date = date_range
else:
    # 날짜 범위가 불완전하면 앱 중단
    st.warning("시작일과 종료일을 모두 선택하세요.")
    st.stop()

# 캐시 키 생성: 선택 순서가 달라도 같은 조건이면 같은 키가 되도록 정렬
filter_key = (
    data_version,
    tuple(sorted(selected_regions)),
    tuple(sorted(selected_categories)),
    tuple(sorted(selected_levels)),
    tuple(score_range),
    start_date,
    end_date,
)

# 선택된 조건으로 데이터셋 필터링 (같은 조건이면 캐시 재사용)
filtered = get_filtered(filter_key, df)

# 선택된 행 수 표시 (전체 대비)
st.write(f"Selected rows: {len(filtered):,} / {len(df):,}")

# 조건에 맞는 데이터가 없으면 앱 중단
if filtered.empty:
    st.warning("선택한 조건에 맞는 데이터가 없습니다.")
    st.stop()

# 요약 통계 가져오기 (캐시)
kpi = get_kpis(filter_key, filtered)

# KPI 컬럼 4개 생성
col1, col2, col3, col4 = st.columns(4)

# 요약 지표 표시 (delta_color="inverse": 위험 지표는 올라가면 빨간색)
col1.metric(
    "Rows",
    f"{kpi['rows']:,}",
    delta=f"{kpi['rows'] / len(df) * 100:.0f}% of all",
    delta_color="off"
)
col2.metric(
    "Average score",
    f"{kpi['avg']:.1f}",
    delta=f"{kpi['avg'] - overall['avg']:+.1f} vs all",
    delta_color="inverse"
)
col3.metric("Max score", f"{kpi['max']:.1f}")
col4.metric(
    "High ratio",
    f"{kpi['high_ratio']:.1f}%",
    delta=f"{kpi['high_ratio'] - overall['high_ratio']:+.1f}%p vs all",
    delta_color="inverse"
)


# ----------------------------------------------------------------------
# 탭별 화면
#   - 자체 위젯이 있는 탭은 @fragment로 분리:
#     위젯을 바꿔도 해당 탭만 다시 실행되고 앱 전체는 다시 실행되지 않음
# ----------------------------------------------------------------------
# 추이 탭: 집계 단위(일/주/월) 선택
@fragment
def render_trend(key, data):
    # 집계 단위 선택 (일/주/월)
    freq = st.radio(
        "Aggregation",
        options=list(FREQ_RULES.keys()),
        horizontal=True
    )
    show_chart(get_trend_fig(key, freq, data))

# 지역 탭
def render_region(key, data):
    bar_fig, heat_fig = get_region_figs(key, data)

    # 차트를 좌우로 나란히 배치
    left, right = st.columns(2)
    with left:
        show_chart(bar_fig)
    with right:
        show_chart(heat_fig)

# 카테고리 탭
def render_category(key, data):
    count_fig, share_fig = get_category_figs(key, data)

    # 차트를 좌우로 나란히 배치
    left, right = st.columns(2)
    with left:
        show_chart(count_fig)
    with right:
        show_chart(share_fig)

# 관계 탭: 산점도 X축 변수 선택
@fragment
def render_relationship(key, data):
    # 차트를 좌우로 나란히 배치
    left, right = st.columns(2)

    with left:
        # 산점도의 x축 변수 선택
        x_var = st.selectbox("X variable", options=NUMERIC_VARS, index=2)
        show_chart(get_scatter_fig(key, x_var, data))

    with right:
        # 상관계수 히트맵은 x축 변수와 무관하므로 캐시를 그대로 재사용
        show_chart(get_corr_fig(key, data))

# 분포 탭
def render_distribution(key, data):
    hist_fig, box_fig = get_distribution_figs(key, data)

    # 차트를 좌우로 나란히 배치
    left, right = st.columns(2)
    with left:
        show_chart(hist_fig)
    with right:
        show_chart(box_fig)

# 위험 점수 상위 기록 탭: 표시 건수 선택
@fragment
def render_top_risk(key, data):
    # 표시할 상위 건수 선택
    top_n = st.slider("Top N", min_value=5, max_value=50, value=10, step=5)

    # 점수는 진행 막대로 표시
    show_table(
        get_top_rows(key, top_n, data),
        column_config={
            "date": st.column_config.DateColumn("date"),
            "risk_score": st.column_config.ProgressColumn(
                "risk_score",
                min_value=0,
                max_value=100,
                format="%.1f"
            ),
        }
    )

# 데이터 화면별 탭 생성
tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs([
    "Trend",         # 추이 분석
    "Region",        # 지역 분석
    "Category",      # 카테고리 분석
    "Relationship",  # 관계 분석
    "Distribution",  # 점수 분포
    "Top Risk"       # 위험 점수 상위 기록
])

with tab1:
    render_trend(filter_key, filtered)

with tab2:
    render_region(filter_key, filtered)

with tab3:
    render_category(filter_key, filtered)

with tab4:
    render_relationship(filter_key, filtered)

with tab5:
    render_distribution(filter_key, filtered)

with tab6:
    render_top_risk(filter_key, filtered)

# 펼침 영역에 필터링된 데이터셋 표시
with st.expander("Show filtered data"):
    show_table(filtered[VIEW_COLS])

# 필터링된 데이터를 CSV 형식으로 변환 (캐시)
csv = get_csv(filter_key, filtered)

# 필터링된 데이터 다운로드 버튼 생성 (파일명에 기간 포함)
st.download_button(
    label="Download filtered CSV",
    data=csv,
    file_name=f"filtered_data_{start_date}_{end_date}.csv",
    mime="text/csv"
)
