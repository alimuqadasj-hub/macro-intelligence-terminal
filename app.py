import os
from datetime import datetime, timezone
import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title='US Macro Dashboard', layout='wide')
st.title('US Macro Intelligence | BEA + BLS')
st.caption('Direct official agency data only. No third-party data fallback.')

def secret(name):
    try:
        return st.secrets.get(name, os.getenv(name, ''))
    except FileNotFoundError:
        return os.getenv(name, '')

@st.cache_data(ttl=900, show_spinner=False)
def bls_data(ids, key, years):
    end = datetime.now(timezone.utc).year
    result = {i: {} for i in ids}
    window = 20 if key else 10
    for start in range(end-years, end+1, window):
        body = {'seriesid': list(ids), 'startyear': str(start), 'endyear': str(min(end,start+window-1))}
        if key: body['registrationkey'] = key
        r = requests.post('https://api.bls.gov/publicAPI/v2/timeseries/data/' if key else 'https://api.bls.gov/publicAPI/v1/timeseries/data/', json=body, timeout=30)
        r.raise_for_status()
        payload = r.json()
        if payload.get('status') != 'REQUEST_SUCCEEDED':
            raise ValueError('BLS request failed; check credentials or quota.')
        for series in payload['Results']['series']:
            for row in series['data']:
                p = row['period']
                if p.startswith('M') and 1 <= int(p[1:]) <= 12:
                    date = pd.Timestamp(int(row['year']), int(p[1:]), 1)
                    result[series['seriesID']][date] = row['value']
    return {i: normalize(rows,'MS') for i,rows in result.items()}

def normalize(rows, freq):
    s = pd.to_numeric(pd.Series(rows, dtype='object'), errors='coerce').sort_index()
    if s.empty or s.last_valid_index() is None: return pd.Series(dtype=float)
    return s.loc[:s.last_valid_index()].asfreq(freq)

@st.cache_data(ttl=900, show_spinner=False)
def bea_data(table, frequency, key):
    r = requests.get('https://apps.bea.gov/api/data/', params={'UserID':key,'method':'GetData','datasetname':'NIPA','TableName':table,'Frequency':frequency,'Year':'ALL','ResultFormat':'JSON'}, timeout=45)
    if not r.ok: raise ValueError(f'BEA HTTP {r.status_code}')
    payload = r.json()['BEAAPI']['Results']
    if 'Data' not in payload: raise ValueError('BEA returned no data; verify activated API key and quota.')
    return pd.DataFrame(payload['Data'])

def bea_series(df, code, freq):
    rows = df[df['SeriesCode'].astype(str).str.strip() == code]
    values = {}
    for row in rows.to_dict('records'):
        p = str(row['TimePeriod'])
        if freq=='Q': date = pd.Period(p, freq='Q').start_time
        else: date = pd.Timestamp(int(p[:4]),int(p.split('M')[1]),1)
        values[date] = str(row['DataValue']).replace(',','')
    return normalize(values, 'QS' if freq=='Q' else 'MS')

# name: agency, series or table/code/frequency, calculation, unit, interpretation family
BLS = {
 'CPI inflation (YoY, NSA)': ('CUUR0000SA0','yoy','%','inflation'),
 'CPI inflation (MoM, SA)': ('CUSR0000SA0','mom','%','inflation'),
 'Core CPI inflation (YoY, NSA)': ('CUUR0000SA0L1E','yoy','%','inflation'),
 'Core CPI inflation (MoM, SA)': ('CUSR0000SA0L1E','mom','%','inflation'),
 'Unemployment rate (SA)': ('LNS14000000','level','%','unemployment'),
 'Nonfarm payroll gains (SA)': ('CES0000000001','diff','thousand jobs','jobs'),
 'Average hourly earnings growth (YoY, SA)': ('CES0500000003','yoy','%','wages'),
 'Labor force participation (SA)': ('LNS11300000','level','%','participation'),
 'PPI final demand inflation (YoY, NSA)': ('WPUFD4','yoy','%','inflation'),
}
BEA = {
 'Real GDP growth (annualized QoQ)': ('T10101','A191RL','Q','level','%','growth'),
 'PCE inflation (YoY)': ('T20804','DPCERG','M','yoy','%','inflation'),
 'PCE inflation (MoM)': ('T20804','DPCERG','M','mom','%','inflation'),
 'Core PCE inflation (YoY)': ('T20804','DPCCRG','M','yoy','%','inflation'),
 'Core PCE inflation (MoM)': ('T20804','DPCCRG','M','mom','%','inflation'),
 'Personal saving rate': ('T20600','A072RC','M','level','%','saving'),
}

def transform(s, method):
    if method=='level': return s.copy()
    if method=='diff': return s.diff()
    return s.pct_change(12 if method=='yoy' else 1, fill_method=None)*100

def fmt(x, unit):
    if pd.isna(x): return 'N/A'
    return f'{x:,.2f}%' if unit=='%' else f'{x:+,.0f} {unit}'

def commentary(now, prev, family):
    if pd.isna(now): return 'The latest reference period cannot be calculated because a required observation is missing. No older value is substituted.'
    if pd.isna(prev): return 'Previous reference period unavailable; direction cannot be assessed.'
    direction = 'rose' if now>prev else 'fell' if now<prev else 'was unchanged'
    if abs(now-prev)<1e-9: return 'The indicator was unchanged from the preceding period.'
    up = now>prev
    texts = {
      'inflation': ('Price growth accelerated; persistent inflation could limit monetary easing.', 'Price growth moderated; if still positive, prices are rising more slowly.'),
      'unemployment': ('This may signal softer labor demand.', 'This may indicate stronger labor market conditions; participation also matters.'),
      'jobs': ('Monthly payroll gains increased, or job losses narrowed.', 'Monthly payroll gains slowed, or job losses deepened.'),
      'growth': ('Real output growth accelerated, or contraction eased.', 'Real output growth slowed, or contraction deepened.'),
      'wages': ('Annual nominal wage growth accelerated.', 'Annual nominal wage growth moderated.'),
      'participation': ('A larger share of the population participates in the labor force.', 'A smaller share of the population participates in the labor force.'),
      'saving': ('Households saved a larger share of disposable income.', 'Households saved a smaller share of disposable income.')}
    return f'The indicator {direction}. '+texts[family][0 if up else 1]

with st.sidebar:
    st.header('Settings')
    bea_key=secret('BEA_API_KEY')
    bls_key=secret('BLS_API_KEY')
    if not bea_key: st.warning('Add BEA_API_KEY in Streamlit Secrets to enable BEA data.')
    if not bls_key: st.caption('BLS uses public, unregistered access with lower limits.')
    years=st.slider('History (years)',2,30,5)
    selected=st.multiselect('Indicators',list(BEA)+list(BLS),default=['Real GDP growth (annualized QoQ)','CPI inflation (YoY, NSA)','CPI inflation (MoM, SA)','PCE inflation (YoY)','Unemployment rate (SA)','Nonfarm payroll gains (SA)'])
    if st.button('Refresh official data'):
        st.cache_data.clear()
        st.rerun()

raw_bls={}
ids=tuple(sorted({BLS[n][0] for n in selected if n in BLS}))
if ids:
    try: raw_bls=bls_data(ids,bls_key,years+1)
    except Exception: st.error('BLS retrieval failed. Check network access, key and API quota.')
records=[]
histories={}
notes=[]
for name in selected:
    try:
        if name in BLS:
            code,method,unit,family=BLS[name]
            raw=raw_bls.get(code,pd.Series(dtype=float))
            agency='BLS'; freq='M'; source=f'https://data.bls.gov/timeseries/{code}'
        else:
            table,code,freq,method,unit,family=BEA[name]
            if not bea_key: continue
            raw=bea_series(bea_data(table,freq,bea_key),code,freq)
            agency='BEA'; source='https://apps.bea.gov/iTable/?ReqID=19&step=2'
        if raw.empty: raise ValueError('No observations')
        s=transform(raw,method)
        date=raw.last_valid_index(); current=s.loc[date]
        previous=s.iloc[-2] if len(s)>1 else float('nan')
        delta=current-previous
        valid=s.dropna()
        period=lambda d: str(d.to_period('Q' if freq=='Q' else 'M'))
        records.append({'Indicator':name,'Agency':agency,'Period':period(date),'Latest':fmt(current,unit),'Previous period':period(s.index[-2]) if len(s)>1 else 'N/A','Previous':fmt(previous,unit),'Change':('N/A' if pd.isna(delta) else f'{delta:+,.2f} '+('pp' if unit=='%' else unit)),'Latest valid period':period(valid.index[-1]) if len(valid) else 'N/A','Latest valid value':fmt(valid.iloc[-1],unit) if len(valid) else 'N/A'})
        histories[name]=pd.DataFrame({'Raw observation':raw,'Calculated indicator':s}).loc[date-pd.DateOffset(years=years):]
        notes.append((name,commentary(current,previous,family),source))
    except Exception:
        st.warning(f'{name}: official data unavailable. No substitute source used.')

st.subheader('Latest official observations')
if records:
    for i in range(0,len(records),3):
        for col, row in zip(st.columns(3),records[i:i+3]):
            col.metric(row['Indicator'],row['Latest'],row['Change'],delta_color='off')
            col.caption(f"{row['Agency']} | {row['Period']} | Previous: {row['Previous']}")
    summary=pd.DataFrame(records)
    st.dataframe(summary,hide_index=True,use_container_width=True)
    st.download_button('Download snapshot CSV',summary.to_csv(index=False),'macro_snapshot.csv','text/csv')
    st.subheader('Economic commentary')
    for name,note,source in notes:
        st.markdown(f'**{name}:** {note} [Official source]({source})')
    st.subheader('Historical data explorer')
    name=st.selectbox('Select indicator',list(histories))
    history=histories[name]
    st.line_chart(history['Calculated indicator'])
    st.dataframe(history.sort_index(ascending=False))
    st.download_button('Download historical CSV',history.to_csv(),'macro_history.csv','text/csv')
else: st.info('Select indicators and configure BEA credentials if needed.')
st.caption('Reference periods are not publication dates. Data may be revised. CPI annual rates use unadjusted indexes; monthly rates use seasonally adjusted indexes. Missing periods are preserved. Commentary is rule-based, not a forecast.')
