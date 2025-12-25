import streamlit as st
import pandas as pd
import numpy as np
import plotly.express as px
import plotly.graph_objects as go
import io
from datetime import date, timedelta

# --------------------------------------------------------------------------------
# 1. 페이지 설정 및 디자인
# --------------------------------------------------------------------------------
st.set_page_config(page_title="K-IFRS 1019 Actuarial Engine", layout="wide", page_icon="📊")

st.markdown("""
    <style>
    /* 전체 배경 및 폰트 설정 */
    .main { background-color: #f8f9fa; }
    h1, h2, h3 { color: #2c3e50; font-family: 'Helvetica Neue', sans-serif; }
    
    /* 카드 스타일 */
    .metric-container {
        background-color: white;
        padding: 20px;
        border-radius: 10px;
        box-shadow: 0 4px 6px rgba(0,0,0,0.1);
        text-align: center;
    }
    
    /* 탭 스타일 */
    .stTabs [data-baseweb="tab-list"] { gap: 10px; }
    .stTabs [data-baseweb="tab"] {
        height: 50px;
        white-space: pre-wrap;
        background-color: white;
        border-radius: 5px;
        box-shadow: 0 2px 4px rgba(0,0,0,0.05); 
    }
    .stTabs [aria-selected="true"] {
        background-color: #e3f2fd;
        color: #1976d2;
    }
    </style>
""", unsafe_allow_html=True)

# --------------------------------------------------------------------------------
# 2. 핵심 계산 로직 (Engine)
# --------------------------------------------------------------------------------

def get_mortality_rate(age, type='standard', custom_table=None):
    """
    사망률/퇴직률 조회 함수
    - Standard: 간편법(연령별 단순 증가 모델)
    - Custom: 사용자 업로드 테이블 사용
    """
    if type == 'custom' and custom_table is not None:
        # custom_table은 age를 인덱스로 가진 Series라고 가정
        return custom_table.get(age, 0.005) # 없으면 기본값
    else:
        # 예시용 표준 경험률 (나이가 들수록 증가)
        return min(0.0005 * np.exp(0.08 * (age - 20)), 1.0)

def calculate_puc(df, params, rate_option, benefit_option, custom_rates=None):
    """
    Projected Unit Credit (PUC) 방식 계산 엔진
    """
    results = []
    base_date = pd.to_datetime(params['base_date'])
    r = params['discount_rate']
    g = params['salary_increase']
    
    for _, emp in df.iterrows():
        # 데이터 파싱
        birth_date = pd.to_datetime(emp['생년월일'])
        join_date = pd.to_datetime(emp['입사일'])
        curr_salary = emp['현재연봉']
        
        # 나이 및 근속 계산
        age_days = (base_date - birth_date).days
        current_age = age_days / 365.25
        service_days = (base_date - join_date).days
        past_service_years = service_days / 365.25
        
        # 퇴직 시점 추정 (만 60세 가정)
        retire_date = birth_date + timedelta(days=60*365.25)
        remaining_years = (retire_date - base_date).days / 365.25
        if remaining_years < 0: remaining_years = 0
        
        total_service_years = past_service_years + remaining_years
        
        # 1. 미래 급여 추정 (Projected Salary)
        projected_final_salary = curr_salary * ((1 + g) ** remaining_years)
        
        # 2. 퇴직급여 추계액 (Benefit Obligation) - 옵션 적용
        # 법정: 월평균임금(연봉/12) * 근속연수 * 1.0
        # 누진: 10년 이상 근속 시 가산율 1.2배 적용 (예시)
        if benefit_option == 'progressive':
            multiplier = 1.2 if total_service_years >= 10 else 1.0
        else:
            multiplier = 1.0
            
        estimated_benefit = (projected_final_salary / 12) * total_service_years * multiplier
        
        # 3. 보험수리적 가정 (할인 및 확률)
        # 간소화를 위해 '잔존 기간 동안 생존/재직할 확률'을 누적 계산
        prob_survival = 1.0
        curr_iter_age = int(current_age)
        for y in range(int(remaining_years)):
            m_rate = get_mortality_rate(curr_iter_age + y, rate_option, custom_rates)
            prob_survival *= (1 - m_rate) # 생존확률 누적
            
        # 4. 확정급여채무(PV DBO) 산출
        # PV = 미래지급액 * 확률 / (1+할인율)^기간
        pv_dbo = estimated_benefit * prob_survival / ((1 + r) ** remaining_years)
        
        # 5. 당기근무원가 (Current Service Cost)
        # 전체 DBO 중 당기(1년) 귀속분
        csc = pv_dbo / total_service_years if total_service_years > 0 else 0
        
        # 6. 이자원가 (Interest Cost) - 기초 DBO에 대한 이자 (간편법: 기말DBO 기준 역산 근사치 사용)
        # 실제로는 (기초DBO * r)이나, 여기서는 시뮬레이션상 기말 기준으로 추정
        interest_cost = pv_dbo * r 
        
        results.append({
            '사원번호': emp['사원번호'],
            '성명': emp['성명'],
            '근속연수': round(past_service_years, 2),
            '잔여기간': round(remaining_years, 2),
            '예상퇴직급여': round(estimated_benefit, 0),
            '확정급여채무(DBO)': round(pv_dbo, 0),
            '당기근무원가(CSC)': round(csc, 0),
            '이자원가(IC)': round(interest_cost, 0)
        })
        
    return pd.DataFrame(results)

# --------------------------------------------------------------------------------
# 3. UI 구성
# --------------------------------------------------------------------------------

st.title("📊 K-IFRS 1019 퇴직급여 평가 시스템")
st.markdown("---")

# [Sidebar] 입력 및 설정
with st.sidebar:
    st.header("1. 설정 및 가정 (Assumptions)")
    
    # 3.1. 사용자 선택 옵션 (요구사항 반영)
    st.subheader("⚙️ 평가 방법론 선택")
    rate_option = st.radio("보험수리적 가정 (사망/퇴직률)", 
                           ('standard', 'custom'), 
                           captions=["내장된 표준 테이블 사용", "사용자 정의 테이블 업로드"])
    
    custom_rates_df = None
    if rate_option == 'custom':
        rate_file = st.file_uploader("가정 테이블 업로드 (csv)", type=['csv'])
        if rate_file:
            custom_rates_df = pd.read_csv(rate_file)
            st.success("테이블 로드 완료")
            # Series로 변환 (Index: Age, Value: Rate) 가정
            custom_rates_df = custom_rates_df.set_index('Age')['Rate']

    benefit_option = st.radio("퇴직급여 지급 규정", 
                              ('legal', 'progressive'),
                              captions=["법정 퇴직금 (1배수)", "누진제 (장기근속 우대 등)"])

    st.subheader("📈 경제적 가정")
    base_date_input = st.date_input("평가 기준일", date(2024, 12, 31))
    disc_rate = st.slider("할인율 (Discount Rate)", 1.0, 8.0, 4.5, 0.1) / 100
    sal_increase = st.slider("임금인상률 (Salary Increase)", 0.0, 10.0, 3.0, 0.1) / 100

    st.markdown("---")
    st.header("2. 데이터 입력")
    
    # 샘플 데이터 생성 버튼
    if st.button("테스트용 샘플 엑셀 다운로드"):
        # 샘플 데이터 생성
        sample_data = []
        for i in range(100):
            sample_data.append({
                '사원번호': f'E{i+1:03d}', '성명': f'직원{i+1}', 
                '생년월일': date(1970 + (i%20), 1, 1), 
                '입사일': date(2010 + (i%10), 1, 1), 
                '현재연봉': 40000000 + (i * 500000)
            })
        df_sample = pd.DataFrame(sample_data)
        
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine='xlsxwriter') as writer:
            df_sample.to_excel(writer, index=False)
        
        st.download_button(
            label="📥 엑셀 파일 받기",
            data=buffer.getvalue(),
            file_name="sample_employee_data.xlsx",
            mime="application/vnd.ms-excel"
        )

    uploaded_file = st.file_uploader("직원 데이터 업로드 (Excel)", type=['xlsx'])

# --------------------------------------------------------------------------------
# 4. 메인 로직 실행
# --------------------------------------------------------------------------------

if uploaded_file:
    df_emp = pd.read_excel(uploaded_file)
    
    # 기본 파라미터 패키징
    base_params = {
        'base_date': base_date_input,
        'discount_rate': disc_rate,
        'salary_increase': sal_increase
    }
    
    # 탭 구성
    tab1, tab2, tab3 = st.tabs(["📋 평가 결과 (Valuation)", "🔄 변동 내역 (Roll-Forward)", "🎯 민감도 분석 (Sensitivity)"])
    
    # --- Tab 1: 평가 결과 ---
    with tab1:
        # 계산 실행
        df_result = calculate_puc(df_emp, base_params, rate_option, benefit_option, custom_rates_df)
        
        # KPI 카드 표시
        total_dbo = df_result['확정급여채무(DBO)'].sum()
        total_csc = df_result['당기근무원가(CSC)'].sum()
        total_ic = df_result['이자원가(IC)'].sum()
        
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("총 확정급여채무 (DBO)", f"{total_dbo:,.0f} 원")
        c2.metric("당기근무원가 (CSC)", f"{total_csc:,.0f} 원")
        c3.metric("이자원가 (Interest)", f"{total_ic:,.0f} 원")
        c4.metric("평가 인원", f"{len(df_result)} 명")
        
        # 차트 시각화
        col_chart1, col_chart2 = st.columns(2)
        with col_chart1:
            fig_hist = px.histogram(df_result, x="확정급여채무(DBO)", nbins=20, title="직원별 부채 분포 (Histogram)")
            st.plotly_chart(fig_hist, use_container_width=True)
        with col_chart2:
            # 근속연수별 DBO 산점도
            fig_scat = px.scatter(df_result, x="근속연수", y="확정급여채무(DBO)", color="당기근무원가(CSC)", title="근속연수 vs DBO 상관관계")
            st.plotly_chart(fig_scat, use_container_width=True)
            
        st.dataframe(df_result.style.format("{:,.0f}", subset=['예상퇴직급여', '확정급여채무(DBO)', '당기근무원가(CSC)', '이자원가(IC)']))

    # --- Tab 2: Roll-Forward (변동표) ---
    with tab2:
        st.markdown("### 📅 확정급여채무 변동 내역 (Reconciliation)")
        st.info("기초 시점의 데이터가 없으므로, 시뮬레이션을 위해 기초 DBO는 기말 DBO의 90%로 가정합니다.")
        
        opening_dbo = total_dbo * 0.9  # 가정
        benefit_paid = total_dbo * 0.05 # 가정 (지급액)
        actuarial_loss = total_dbo - (opening_dbo + total_csc + total_ic - benefit_paid) # 차액을 보험수리적손익으로
        
        waterfall_data = [
            dict(Measure="relative", X="기초 DBO", Y=opening_dbo),
            dict(Measure="relative", X="+ 당기근무원가", Y=total_csc),
            dict(Measure="relative", X="+ 이자원가", Y=total_ic),
            dict(Measure="relative", X="- 퇴직급여지급", Y=-benefit_paid),
            dict(Measure="relative", X="± 보험수리적손익", Y=actuarial_loss),
            dict(Measure="total", X="기말 DBO", Y=total_dbo)
        ]
        
        fig_water = go.Figure(go.Waterfall(
            name = "Roll-Forward", orientation = "v",
            measure = [d['Measure'] for d in waterfall_data],
            x = [d['X'] for d in waterfall_data],
            y = [d['Y'] for d in waterfall_data],
            connector = {"line":{"color":"rgb(63, 63, 63)"}},
        ))
        fig_water.update_layout(title = "확정급여채무 변동 요인 분석 (Waterfall Chart)")
        st.plotly_chart(fig_water, use_container_width=True)
        
        # 분개 정보
        st.markdown("#### 📝 회계처리 (Journal Entry)")
        st.code(f"""
        (차) 퇴직급여(비용)  {total_csc + total_ic:,.0f}   / (대) 확정급여채무  {total_csc + total_ic:,.0f}
             - 당기근무원가: {total_csc:,.0f}
             - 이자원가:    {total_ic:,.0f}
             
        (차) 확정급여채무    {benefit_paid:,.0f}   / (대) 현금/사외적립자산 {benefit_paid:,.0f}
        
        (차/대) 기타포괄손익 {actuarial_loss:,.0f}  / (대/차) 확정급여채무   {actuarial_loss:,.0f}
        """)

    # --- Tab 3: 민감도 분석 (Sensitivity Analysis) ---
    with tab3:
        st.markdown("### 🎯 주요 가정 변경에 따른 DBO 민감도")
        st.write("할인율과 임금인상률이 ±0.5%p 변동할 때 부채가 얼마나 변하는지 분석합니다.")
        
        sensitivity_results = []
        
        # 시나리오 정의
        scenarios = [
            ("Base", 0, 0),
            ("할인율 +0.5%", 0.005, 0),
            ("할인율 -0.5%", -0.005, 0),
            ("임금인상률 +0.5%", 0, 0.005),
            ("임금인상률 -0.5%", 0, -0.005),
        ]
        
        for name, d_delta, s_delta in scenarios:
            # 파라미터 복사 및 수정
            temp_params = base_params.copy()
            temp_params['discount_rate'] += d_delta
            temp_params['salary_increase'] += s_delta
            
            # 재계산
            temp_df = calculate_puc(df_emp, temp_params, rate_option, benefit_option, custom_rates_df)
            temp_dbo = temp_df['확정급여채무(DBO)'].sum()
            
            diff = temp_dbo - total_dbo
            diff_pct = (diff / total_dbo) * 100
            
            sensitivity_results.append({
                "구분": name,
                "확정급여채무(DBO)": temp_dbo,
                "변동액": diff,
                "변동률(%)": diff_pct
            })
            
        df_sens = pd.DataFrame(sensitivity_results)
        
        # 스타일링하여 출력
        def color_change(val):
            color = 'red' if val > 0 else 'blue'
            return f'color: {color}'
            
        st.table(df_sens.style.format({
            "확정급여채무(DBO)": "{:,.0f}",
            "변동액": "{:+,.0f}",
            "변동률(%)": "{:+.2f}%"
        }).applymap(color_change, subset=['변동률(%)']))
        
        # 민감도 차트
        fig_sens = px.bar(df_sens[df_sens['구분'] != 'Base'], x='구분', y='변동률(%)', 
                          text='변동률(%)', title="민감도 분석 결과",
                          color='변동률(%)', color_continuous_scale='RdBu_r')
        st.plotly_chart(fig_sens, use_container_width=True)

    # --------------------------------------------------------------------------------
    # 5. 결과 내보내기
    # --------------------------------------------------------------------------------
    st.markdown("---")
    
    # 엑셀 다운로드 로직
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='xlsxwriter') as writer:
        df_result.to_excel(writer, sheet_name='Valuation_Result', index=False)
        df_sens.to_excel(writer, sheet_name='Sensitivity_Analysis', index=False)
        
    st.download_button(
        label="💾 최종 결과 보고서 다운로드 (Excel)",
        data=output.getvalue(),
        file_name=f"Actuarial_Report_{base_date_input}.xlsx",
        mime="application/vnd.ms-excel"
    )

else:
    # 파일 업로드 전 초기 화면
    st.info("👈 왼쪽 사이드바에서 [테스트용 샘플 엑셀 다운로드]를 받아 업로드하여 테스트해보세요.")
    st.markdown("""
    ### 👋 시스템 사용 가이드
    1. **옵션 선택**: 사이드바에서 퇴직급여 규정과 가정 테이블 종류를 선택하세요.
    2. **데이터 입력**: 엑셀 파일을 업로드합니다. (필수 컬럼: 사원번호, 성명, 생년월일, 입사일, 현재연봉)
    3. **결과 확인**:
        - **Valuation**: 직원별 DBO 산출 내역 확인
        - **Roll-Forward**: 기초에서 기말까지 부채 변동 내역 시각화
        - **Sensitivity**: 할인율/임금인상률 변동에 따른 민감도 분석 (자동 수행)
    """)