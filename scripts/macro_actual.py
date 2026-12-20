"""US official actual macro series. Standard library only; no API key."""
import io,json,re,hashlib,calendar,posixpath
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
from pathlib import Path
from urllib.request import Request,urlopen
from zipfile import ZipFile
import xml.etree.ElementTree as ET

BLS='https://api.bls.gov/publicAPI/v2/timeseries/data/'
BEA='https://apps.bea.gov/national/Release/XLS/Survey/Section2All_xls.xlsx'
H41='https://www.federalreserve.gov/releases/h41/data/FRB_h41_xml.zip'
H6='https://www.federalreserve.gov/releases/h6/data/FRB_h6_xml.zip'
BLS_IDS=['CUUR0000SA0','CUUR0000SA0L1E','CUSR0000SA0','CUSR0000SA0L1E','CES0000000001','LNS14000000']
DEFS={
 'cpi':dict(name='CPI（総合）実績',source='BLS',frequency='monthly',unit='index 1982-1984=100',adjustment='YoY: NSA; MoM: SA',series=['CUUR0000SA0','CUSR0000SA0'],default='yoy',modes={'yoy':['前年比','％'],'mom':['前月比','％'],'level':['指数（季調前）','指数']}),
 'core_cpi':dict(name='コアCPI 実績',source='BLS',frequency='monthly',unit='index 1982-1984=100',adjustment='YoY: NSA; MoM: SA',series=['CUUR0000SA0L1E','CUSR0000SA0L1E'],default='yoy',modes={'yoy':['前年比','％'],'mom':['前月比','％'],'level':['指数（季調前）','指数']}),
 'pce':dict(name='PCE物価 実績',source='BEA',frequency='monthly',unit='index 2017=100',adjustment='SA',series=['T20804-M/DPCERG'],default='yoy',modes={'yoy':['前年比','％'],'mom':['前月比','％'],'level':['指数（季調済）','指数']}),
 'core_pce':dict(name='コアPCE物価 実績',source='BEA',frequency='monthly',unit='index 2017=100',adjustment='SA',series=['T20804-M/DPCCRG'],default='yoy',modes={'yoy':['前年比','％'],'mom':['前月比','％'],'level':['指数（季調済）','指数']}),
 'payroll':dict(name='非農業部門の雇用者数',source='BLS',frequency='monthly',unit='thousand jobs',adjustment='SA',series=['CES0000000001'],default='change',modes={'change':['前月差','万人'],'level':['雇用者数','万人']}),
 'unemployment':dict(name='失業率（U-3）',source='BLS',frequency='monthly',unit='percent',adjustment='SA',series=['LNS14000000'],default='level',modes={'level':['失業率','％'],'change':['前月差','ポイント']}),
 'fed_assets':dict(name='FRB総資産（連結調整後）',source='FRB H.4.1',frequency='weekly Wednesday level',unit='million USD',adjustment='NSA',series=['RESPPMA_N.WW'],default='level',modes={'level':['水曜時点残高','兆ドル'],'change':['前週差','億ドル']}),
 'm2':dict(name='米マネーサプライ M2',source='FRB H.6',frequency='monthly',unit='billion USD',adjustment='SA',series=['M2.M'],default='level',modes={'level':['月次残高','兆ドル'],'yoy':['前年比','％']})}

def number(value):
 d=Decimal(str(value))
 if not d.is_finite() or d==-999999:raise ValueError('Nonfinite or sentinel macro value')
 return d

def previous_month(period,n):
 y,m=map(int,period.split('-'));a=y*12+m-1-n
 return f'{a//12:04d}-{a%12+1:02d}'

def monthly(raw,kind,other=None):
 """Calendar lookup, never shift over missing months or fill missing values."""
 if not raw:return []
 rows=[];period=min(raw);last=max(raw)
 while period<=last:
  value=raw.get(period);prior=raw.get(previous_month(period,1));year=raw.get(previous_month(period,12))
  sa=other if other is not None else raw;sv=sa.get(period);sp=sa.get(previous_month(period,1))
  yoy=(value/year-1)*100 if value is not None and year is not None and year!=0 else None
  mom=(sv/sp-1)*100 if sv is not None and sp is not None and sp!=0 else None
  change=value-prior if value is not None and prior is not None else None
  scale=Decimal(10) if kind=='payroll' else Decimal(1000) if kind=='m2' else Decimal(1)
  if kind=='payroll':change=change/10 if change is not None else None
  rows.append(dict(period=period,level=float(value/scale) if value is not None else None,
                   yoy=float(yoy) if yoy is not None else None,mom=float(mom) if mom is not None else None,
                   change=float(change) if change is not None else None))
  period=previous_month(period,-1)
 return rows

def parse_bls(payload,today):
 j=json.loads(payload)
 if j.get('status')!='REQUEST_SUCCEEDED':raise ValueError('BLS request not successful')
 result={};footnotes={}
 for item in j['Results']['series']:
  sid=item['seriesID']
  if sid not in BLS_IDS or sid in result:raise ValueError('Unexpected/duplicate BLS series')
  rows={};notes={}
  for o in item['data']:
   if not re.fullmatch(r'M(0[1-9]|1[0-2])',o['period']):continue
   period=o['year']+'-'+o['period'][1:]
   if period<'2021-01' or period>today.isoformat()[:7]:continue
   if period in rows:raise ValueError('Duplicate BLS month')
   rows[period]=None if o['value'] in ('','-','.') else number(o['value'])
   if any(n.get('code') for n in o.get('footnotes',[])):notes[period]=o['footnotes']
  if len(rows)<24:raise ValueError('Insufficient BLS history')
  result[sid]=rows;footnotes[sid]=notes
 if set(result)!=set(BLS_IDS):raise ValueError('Missing BLS series')
 return result,footnotes,j.get('message',[])

def parse_bea(payload,today):
 """Read only official Table 2.8.4 monthly PCE codes from XLSX XML."""
 ns={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
 with ZipFile(io.BytesIO(payload)) as z:
  if sum(i.file_size for i in z.infolist())>100_000_000:raise ValueError('BEA workbook too large')
  strings=[''.join(x.itertext()) for x in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('m:si',ns)]
  book=ET.fromstring(z.read('xl/workbook.xml'));sheets=[s for s in book.findall('m:sheets/m:sheet',ns) if s.attrib['name']=='T20804-M']
  if len(sheets)!=1:raise ValueError('BEA monthly table missing')
  rid=sheets[0].attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']
  rels=ET.fromstring(z.read('xl/_rels/workbook.xml.rels'));targets=[r.attrib['Target'] for r in rels if r.attrib['Id']==rid]
  if len(targets)!=1:raise ValueError('BEA sheet relationship missing')
  target=targets[0];path=posixpath.normpath(target.lstrip('/') if target.startswith('/') else 'xl/'+target)
  if not path.startswith('xl/worksheets/'):raise ValueError('Unexpected BEA sheet path')
  cells={}
  for c in ET.fromstring(z.read(path)).findall('.//m:sheetData/m:row/m:c',ns):
   v=c.find('m:v',ns);text=v.text if v is not None else ''
   if c.attrib.get('t')=='s':text=strings[int(text)]
   elif c.attrib.get('t')=='inlineStr':text=''.join(c.find('m:is',ns).itertext())
   cells[c.attrib['r']]=text
  if '2.8.4.' not in cells.get('A1','') or '2017=100' not in cells.get('A2','') or 'seasonally adjusted' not in cells.get('A2','').lower():raise ValueError('BEA table definition changed')
  headers={re.match('[A-Z]+',k)[0]:v[:4]+'-'+v[5:] for k,v in cells.items() if re.fullmatch('[A-Z]+8',k) and re.fullmatch(r'\d{4}M\d{2}',v)}
  result={}
  for code in ('DPCERG','DPCCRG'):
   matches=[k for k,v in cells.items() if re.fullmatch('C[0-9]+',k) and v==code]
   if len(matches)!=1:raise ValueError('BEA PCE code missing or duplicate')
   row=matches[0][1:];values={}
   for col,period in headers.items():
    if '2021-01'<=period<=today.isoformat()[:7]:
     val=cells.get(col+row,'');values[period]=None if val in ('','.....','---') else number(val)
   if len(values)<24:raise ValueError('BEA history insufficient')
   result[code]=values
 return result,{'published_label':cells.get('A5'),'file_created_label':cells.get('A6'),'table':'T20804-M'}

def parse_frb(payload,member,name,expected,today,monthly_series=False):
 rows={};active=False;matches=0;prepared=None;original_dates={}
 with ZipFile(io.BytesIO(payload)) as z:
  if z.getinfo(member).file_size>250_000_000:raise ValueError('FRB XML too large')
  with z.open(member) as f:
   for event,node in ET.iterparse(f,events=('start','end')):
    tag=node.tag.rsplit('}',1)[-1]
    if event=='start' and tag=='Series':
     active=node.attrib.get('SERIES_NAME')==name
     if active:
      matches+=1
      if any(node.attrib.get(k)!=v for k,v in expected.items()):raise ValueError('FRB macro definition changed')
    if event!='end':continue
    if tag=='Prepared':prepared=node.text
    if tag=='Obs' and active:
     day=node.attrib['TIME_PERIOD'];d=date.fromisoformat(day)
     if date(2021,1,1)<=d<=today:
      period=day[:7] if monthly_series else day
      if period in rows:raise ValueError('Duplicate FRB period')
      status=node.attrib.get('OBS_STATUS')
      if status not in ('A','NA'):raise ValueError('Unknown FRB status')
      rows[period]=None if status=='NA' else number(node.attrib['OBS_VALUE']);original_dates[period]=day
    if tag=='Series':active=False
    node.clear()
 if matches!=1 or len(rows)<24:raise ValueError('FRB macro history missing')
 return rows,{'source_prepared':prepared,'source_observation_dates':original_dates}

def verify(panel,checked):
 rows=[r for r in panel['observations'] if r['level'] is not None]
 if len(rows)<24:raise ValueError('Macro history insufficient')
 period=rows[-1]['period'];latest=date.fromisoformat(period+'-01' if len(period)==7 else period)
 if (checked.date()-latest).days>(110 if panel['frequency']=='monthly' else 21):raise ValueError('Macro source stale')
 if any(r['level']<0 for r in rows):raise ValueError('Negative macro level')
 if panel['name'].startswith('失業率') and any(r['level']>100 for r in rows):raise ValueError('Invalid unemployment percent')

def fetch_macro(checked,fixtures=None,previous=None):
 obj={'attempted_utc':checked.isoformat(),'panels':{},'usage':{'BLS':'https://www.bls.gov/bls/linksite.htm','BEA':'https://www.bea.gov/about/policies-and-information','FRB':'https://www.federalreserve.gov/disclaimer.htm'},
      'history_note':'Latest official revised versions at retrieval; not original-release vintages. No consensus forecasts collected.'}
 def get(name,url,body=None):
  if fixtures:return (fixtures/name).read_bytes(),checked.isoformat()
  headers={'User-Agent':'MarketAtlas/1.6'}
  if body is not None:headers['Content-Type']='application/json'
  with urlopen(Request(url,data=body,headers=headers),timeout=45) as r:payload=r.read(40_000_001)
  if len(payload)>40_000_000:raise ValueError('Macro payload too large')
  return payload,datetime.now(timezone.utc).isoformat()
 groups=[('bls',['cpi','core_cpi','payroll','unemployment']),('bea',['pce','core_pce']),('h41',['fed_assets']),('h6',['m2'])]
 for group,keys in groups:
  try:
   if group=='bls':
    request={'seriesid':BLS_IDS,'startyear':str(max(2021,checked.year-9)),'endyear':str(checked.year)}
    payload,received=get('bls.json',BLS,json.dumps(request).encode());raw,notes,messages=parse_bls(payload,checked.date())
    inputs={'cpi':(raw[BLS_IDS[0]],raw[BLS_IDS[2]]),'core_cpi':(raw[BLS_IDS[1]],raw[BLS_IDS[3]]),'payroll':(raw[BLS_IDS[4]],None),'unemployment':(raw[BLS_IDS[5]],None)}
    meta={'request':request,'footnotes':notes,'api_messages':messages,'release_datetime':None,'release_note':'BLS response does not provide original release timestamp'};url=BLS
   elif group=='bea':
    payload,received=get('bea.xlsx',BEA);raw,meta=parse_bea(payload,checked.date());inputs={'pce':(raw['DPCERG'],None),'core_pce':(raw['DPCCRG'],None)};url=BEA
   else:
    url=H41 if group=='h41' else H6;payload,received=get(group+'.zip',url)
    if group=='h41':
     raw,meta=parse_frb(payload,'H41_data.xml','RESPPMA_N.WW',{'SERIESTYPE':'L','DISTRIBUTION':'TOTC','COMPONENT':'TA','FREQ':'19','UNIT_MULT':'1000000'},checked.date())
    else:
     raw,meta=parse_frb(payload,'H6_data.xml','M2.M',{'ADJUSTED':'SA','FREQ':'129','UNIT_MULT':'1e+09'},checked.date(),True)
    inputs={keys[0]:(raw,None)}
   for key in keys:
    raw,other=inputs[key]
    if key=='fed_assets':
     obs=[]
     for period,value in sorted(raw.items()):
      prior=raw.get((date.fromisoformat(period)-timedelta(days=7)).isoformat())
      obs.append({'period':period,'level':float(value/1_000_000) if value is not None else None,'change':float((value-prior)/100) if value is not None and prior is not None else None})
    else:obs=monthly(raw,key,other)
    panel=dict(DEFS[key],source_status='success',received_utc=received,source_urls=[url],source_sha256=hashlib.sha256(payload).hexdigest(),source_metadata=meta,observations=obs,
               inputs={'primary':{p:float(v) if v is not None else None for p,v in raw.items()},'mom_sa':{p:float(v) if v is not None else None for p,v in other.items()} if other is not None else None})
    verify(panel,checked);obj['panels'][key]=panel
  except Exception as e:
   if fixtures:raise
   print('::warning::Macro '+group+' refresh failed: '+type(e).__name__)
   for key in keys:
    old=(previous or {}).get('panels',{}).get(key)
    panel=dict(old,source_status='retained_previous_snapshot') if old and old.get('observations') else dict(DEFS[key],source_status='unavailable',observations=[])
    panel['last_attempt_utc']=checked.isoformat();obj['panels'][key]=panel
 return obj

def update_catalog(catalog,macro):
 definitions={1:(['cpi','core_cpi','pce','core_pce'],'CPI・PCEと各コアの公表実績。推計は別枠。'),2:(['payroll','unemployment'],'米非農業部門雇用者数・失業率（季節調整済み）。'),6:(['m2'],'米国M2（月次・季節調整済み）。他国の通貨供給は含みません。'),7:(['fed_assets'],'FRB総資産を掲載。日銀・ECB等は未取得。')}
 for item in catalog['items']:
  if item['id'] not in definitions:continue
  keys,note=definitions[item['id']];available=sum(bool(macro['panels'].get(k,{}).get('observations')) for k in keys)
  item['status']='ready' if available==len(keys) and item['id']!=7 else 'partial' if available else 'pending'
  item['note']=note if available else '公式データを取得できていません。グラフの状態表示を確認してください。'
  item['href']='#macro-actual' if available else None
 return catalog
