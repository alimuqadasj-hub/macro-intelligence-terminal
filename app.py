import os
from io import StringIO
from datetime import datetime, timezone
import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title='US Macro Intelligence', layout='wide', page_icon='📊')
# label: FRED ID, frequency, transformation, unit, primary producer
IND = {
 'Real GDP growth': ('GDPC1','Q','annualized','%','BEA'),
 'CPI inflation (YoY)': ('CPIAUCSL','M','yoy','%','BLS'),
 'CPI inflation (MoM)': ('CPIAUCSL','M','mom','%','BLS'),
 'Core CPI inflation (YoY)': ('CPILFESL','M','yoy','%','BLS'),
 'PCE inflation (YoY)': ('PCEPI','M','yoy','%','BEA'),
 'PCE inflation (MoM)': ('PCEPI','M','mom','%','BEA'),
 'Core PCE inflation (YoY)': ('PCEPILFE','M','yoy','%','BEA'),
 'Real consumer spending growth': ('PCEC96','M','mom','%','BEA'),
 'Personal saving rate': ('PSAVERT','M','level','%','BEA'),
 'Unemployment rate': ('UNRATE','M','level','%','BLS'),
 'Nonfarm payroll gains': ('PAYEMS','M','diff','thousand jobs','BLS'),
 'Federal funds rate': ('DFF','D','level','%','Federal Reserve'),
 '10-year Treasury yield': ('DGS10','D','level','%','Federal Reserve'),
 '2-year Treasury yield': ('DGS2','D','level','%','Federal Reserve'),
 'Yield curve (10Y minus 2Y)': ('T10Y2Y','D','level','pp','Federal Reserve'),
 'Retail sales growth': ('RSAFS','M','mom','%','Census'),
 'Industrial production growth': ('INDPRO','M','mom','%','Federal Reserve'),
 'Initial jobless claims': ('ICSA','W','level','claims','Department of Labor'),
}
FREQ = {'M':'Monthly','Q':'Quarterly','D':'Daily','W':'Weekly'}
# Direct BEA table mappings use series codes, not mutable row numbers.
BEA = {'Real GDP growth': ('T10101','Q','A191RL','level'),
       'PCE inflation (YoY)': ('T20804','M','DPCERG','yoy'),
       'PCE inflation (MoM)': ('T20804','M','DPCERG','mom'),
       'Core PCE inflation (YoY)': ('T20804','M','DPCCRG','yoy')}

@st.cache_data(ttl=900, show_spinner=False)
def fred(series_id):
    r = requests.get('https://fred.stlouisfed.org/graph/fredgraph.csv', params={'id':series_id}, timeout=25)
    r.raise_for_status()
    df = pd.read_csv(StringIO(r.text))
    s = pd.Series(pd.to_numeric(df[series_id], errors='coerce').to_numpy(), index=pd.to_datetime(df.iloc[:,0], errors='coerce'))
    return s[~s.index.isna()].sort_index(), datetime.now(timezone.utc)

@st.cache_data(ttl=900, show_spinner=False)
def bea_table(key, table, frequency):
    try:
        r = requests.get('https://apps.bea.gov/api/data/', params={'UserID':key,'method':'GetData','datasetname':'NIPA','TableName':table,'Frequency':frequency,'Year':'ALL','ResultFormat':'JSON'}, timeout=40)
        r.raise_for_status()
        rows = r.json()['BEAAPI']['Results']['Data']
        return pd.DataFrame(rows), datetime.now(timezone.utc)
    except (requests.RequestException, ValueError, KeyError, TypeError):
        # Never display an exception URL containing the API key.
        raise ValueError('BEA request unsuccessful; check key activation or service availability.') from None

def bea_series(df, code, freq):
    df = df.loc[df['SeriesCode'].astype(str).str.strip().eq(code)]
    if df.empty: raise ValueError('BEA series code not found in returned table.')
    dates = pd.PeriodIndex(df['TimePeriod'].str.replace('M','-',regex=False), freq=freq).to_timestamp()
    values = pd.to_numeric(df['DataValue'].astype(str).str.replace(',','',regex=False), errors='coerce')
    return pd.Series(values.to_numpy(), index=dates).sort_index()

def transform(raw, freq, method):
    s = raw.sort_index()
    if freq in ('M','Q'): s = s.asfreq({'M':'MS','Q':'QS'}[freq])
    if freq == 'W': s = s.asfreq('7D')
    if method == 'yoy': return s.pct_change(12, fill_method=None)*100
    if method == 'mom': return s.pct_change(fill_method=None)*100
    if method == 'annualized': return ((s/s.shift(1))**4-1)*100
    if method == 'diff': return s.diff()
    return s

def fmt(v, unit):
    if pd.isna(v): return 'N/A'
    return f'{v:,.2f}%' if unit=='%' else f'{v:,.2f} pp' if unit=='pp' else f'{v:,.0f} {unit}'

def commentary(name, current, previous):
    if pd.isna(current): return 'Latest calculation unavailable: a required observation is missing. No value has been imputed.'
    if pd.isna(previous): return 'Previous comparable observation unavailable; no directional inference is made.'
    d = current-previous
    if abs(d)<1e-9: return 'Unchanged from the comparison period.'
    up = d>0
    if 'inflation' in name:
        return ('Inflation accelerated; persistent price pressure could limit monetary easing.' if up else 'Inflation moderated; positive inflation still means prices are rising over the measured period.') + (' The measured price index fell over the period.' if current<0 else '')
    if name=='Unemployment rate': return 'Higher unemployment may signal labor market softening.' if up else 'Lower unemployment may indicate a stronger labor market; participation also matters.'
    if name=='Nonfarm payroll gains': return ('Net job gains. ' if current>0 else 'Net job losses. ' if current<0 else 'No net job change. ') + ('Payroll momentum improved.' if up else 'Payroll momentum weakened.')
    if 'growth' in name: return ('Activity expanded. ' if current>0 else 'Activity contracted. ' if current<0 else 'Activity was flat. ') + ('Growth accelerated.' if up else 'Growth decelerated.')
    if 'Treasury yield' in name: return 'Higher yields generally lower existing fixed-rate bond prices, all else equal.' if up else 'Lower yields generally support existing fixed-rate bond prices, all else equal.'
    if name=='Federal funds rate': return 'Effective overnight rates rose; funding costs may increase.' if up else 'Effective overnight rates fell; funding costs may decrease.'
    if 'Yield curve' in name: return ('The curve steepened. ' if up else 'The curve flattened. ') + ('The spread remains inverted.' if current<0 else 'The spread is nonnegative.')
    if 'claims' in name: return 'Claims rose, potentially signaling more layoffs; weekly data are volatile.' if up else 'Claims fell, potentially signaling fewer layoffs; weekly data are volatile.'
    return 'The saving rate rose, indicating a larger share of disposable income was saved.' if up else 'The saving rate fell, indicating a smaller share of disposable income was saved.'

def snapshot(raw, s, freq):
    date = raw.last_valid_index()
    if date is None: raise ValueError('No usable observations.')
    current = s.get(date, float('nan'))
    if freq=='D':
        earlier = s.loc[s.index<date].dropna()
        prevdate = earlier.index[-1] if len(earlier) else None
    else:
        prevdate = date - {'M':pd.DateOffset(months=1),'Q':pd.DateOffset(months=3),'W':pd.DateOffset(days=7)}[freq]
    previous = s.get(prevdate,float('nan'))
    return date,current,prevdate,previous

st.title('US Macro Intelligence Terminal')
st.caption('BEA + FRED | Current-vintage economic observations and conditional market commentary')
try: secret = st.secrets.get('BEA_API_KEY','')
except FileNotFoundError: secret = ''
with st.sidebar:
    st.header('Dashboard settings')
    key = secret or os.getenv('BEA_API_KEY','')
    if not key: key = st.text_input('BEA API key (optional)', type='password').strip()
    direct = st.checkbox('Prefer direct BEA data', value=True, disabled=not bool(key))
    st.caption('Without a key, all indicators use FRED. Direct BEA is enabled for GDP and selected PCE series.')
    names = st.multiselect('Economic indicators', list(IND), default=['Real GDP growth','CPI inflation (YoY)','CPI inflation (MoM)','PCE inflation (YoY)','Unemployment rate','Nonfarm payroll gains','Federal funds rate','10-year Treasury yield'])
    years = st.slider('Historical chart (years)',1,30,5)
    if st.button('Refresh all data'):
        fred.clear(); bea_table.clear()
    st.markdown('[Free BEA key](https://apps.bea.gov/API/signup/index.cfm) · [BEA releases](https://www.bea.gov/news/schedule) · [BLS releases](https://www.bls.gov/schedule/)')
    st.caption('Cache: 15 minutes. Observation dates are not publication dates.')
results={}; rows=[]
with st.spinner('Retrieving economic data...'):
    for name in names:
        sid,freq,method,unit,producer=IND[name]
        source='FRED'; link=f'https://fred.stlouisfed.org/series/{sid}'
        try:
            if key and direct and name in BEA:
                table,bfreq,code,bmethod=BEA[name]
                try:
                    df,stamp=bea_table(key,table,bfreq)
                    raw=bea_series(df,code,bfreq)
                    if raw.dropna().empty: raise ValueError('Empty BEA series')
                    method=bmethod; source='BEA direct'; link='https://apps.bea.gov/iTable/'
                except (ValueError,KeyError,TypeError):
                    st.warning(f'{name}: direct BEA unavailable; using FRED instead.')
                    raw,stamp=fred(sid)
            else: raw,stamp=fred(sid)
            s=transform(raw,freq,method)
            date,current,prevdate,previous=snapshot(raw,s,freq)
            valid=s.loc[s.index<=date].dropna()
            change=current-previous
            note=commentary(name,current,previous)
            results[name]=(raw,s,unit,link,source,stamp,valid)
            rows.append({'Indicator':name,'Current':current,'Previous':previous,'Change':change,'Unit':unit,'Observation':date.date(),'Previous period':prevdate.date() if prevdate is not None else None,'Source':source,'Producer':producer,'Frequency':FREQ[freq],'Retrieved UTC':stamp.isoformat(),'Commentary':note})
        except (requests.RequestException,ValueError,KeyError,TypeError,IndexError):
            st.warning(f'{name}: data unavailable. Try refreshing or visit the original source.')
if not rows: st.info('Select indicators or check data connectivity.'); st.stop()
st.subheader('Economic snapshot')
cols=st.columns(3)
for i,row in enumerate(rows):
    name=row['Indicator']; raw,s,unit,link,source,stamp,valid=results[name]
    change=row['Change']; delta_unit='pp' if unit in ('%','pp') else unit
    with cols[i%3]:
        st.metric(name,fmt(row['Current'],unit),None if pd.isna(change) else f'{change:+,.2f} {delta_unit}',delta_color='off')
        st.caption(f"Previous: {fmt(row['Previous'],unit)} | {row['Observation']} | {source}")
        if pd.isna(row['Current']) and len(valid): st.warning(f'Latest valid calculation: {fmt(valid.iloc[-1],unit)} ({valid.index[-1]:%Y-%m-%d})')
        st.markdown(f'[Source data]({link})')
st.subheader('Economic commentary')
for row in rows: st.write(f"**{row['Indicator']}** — {row['Commentary']}")
st.subheader('Comparison table')
summary=pd.DataFrame(rows)
st.dataframe(summary.drop(columns=['Commentary']),hide_index=True,use_container_width=True)
st.download_button('Download economic snapshot CSV',summary.to_csv(index=False),'macro_snapshot.csv','text/csv')
st.subheader('Historical data explorer')
name=st.selectbox('Choose indicator',list(results))
raw,s,unit,link,source,stamp,valid=results[name]
cutoff=pd.Timestamp.today().normalize()-pd.DateOffset(years=years)
history=pd.concat([raw.rename('Raw observation'),s.rename('Calculated indicator')],axis=1).loc[cutoff:]
st.line_chart(history['Calculated indicator'])
st.caption(f'Unit: {unit} | Retrieved: {stamp:%Y-%m-%d %H:%M} UTC | Missing periods are not filled.')
with st.expander('Raw observations and calculated data'):
    st.dataframe(history.sort_index(ascending=False))
st.download_button('Download historical data CSV',history.to_csv(index_label='Date'), 'macro_history.csv','text/csv')
st.caption('Current-vintage data may be revised. Commentary is rule-based, not a forecast or investment recommendation. Release dates and market expectations are not retrieved.')
