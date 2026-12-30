"""Daily, bounded public data collection and honest 44-indicator coverage."""
import csv,io,json,re,hashlib,math,posixpath
from datetime import datetime,timezone,date
from email.utils import parsedate_to_datetime
from pathlib import Path
from zipfile import ZipFile
from urllib.request import Request,urlopen
from urllib.parse import urlencode
from concurrent.futures import ThreadPoolExecutor
import xml.etree.ElementTree as ET

URLS={
 'gdp.xlsx':'https://apps.bea.gov/national/Release/XLS/Survey/Section1All_xls.xlsx',
 'retail.xlsx':'https://www.census.gov/retail/mrts/www/mrtssales92-present.xlsx',
 'policy.zip':'https://data.bis.org/static/bulk/WS_CBPOL_csv_flat.zip',
 'cb-assets.zip':'https://data.bis.org/static/bulk/WS_CBTA_csv_flat.zip',
 'fsi.csv':'https://www.financialresearch.gov/financial-stress-index/data/fsi.csv',
 'fear.json':'https://api.alternative.me/fng/?limit=400&format=json',
 'gold-cot.json':'https://publicreporting.cftc.gov/resource/72hh-3qpy.json?'+urlencode({'$where':"cftc_contract_market_code='088691' AND report_date_as_yyyy_mm_dd >= '2023-01-01T00:00:00'",'$order':'report_date_as_yyyy_mm_dd','$limit':500}),
 'imm-cot.json':'https://publicreporting.cftc.gov/resource/6dca-aqww.json?'+urlencode({'$where':"cftc_contract_market_code in ('099741','097741','232741') AND report_date_as_yyyy_mm_dd >= '2023-01-01T00:00:00'",'$order':'report_date_as_yyyy_mm_dd','$limit':2000}),
 'z1.zip':'https://www.federalreserve.gov/releases/z1/current/z1_csv_files.zip',
 'tic.txt':'https://ticdata.treasury.gov/resource-center/data-chart-center/tic/Documents/slt_table1.txt',
 'fed-news.xml':'https://www.federalreserve.gov/feeds/press_monetary.xml',
 'fed-speeches.xml':'https://www.federalreserve.gov/feeds/speeches.xml',
 'spf.xlsx':'https://www.philadelphiafed.org/-/media/frbp/assets/surveys-and-data/survey-of-professional-forecasters/historical-data/medianlevel.xlsx',
 'auctions-v2.json':'https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/treasury_securities_auctions_v2?'+urlencode({'filter':'comp_auction_close_date:gte:2026-01-01','sort':'-comp_auction_close_date','page[size]':2000}),
 'btc.json':'https://api.alternative.me/v2/ticker/1/?convert=USD',
 'eth.json':'https://api.alternative.me/v2/ticker/1027/?convert=USD',
}
RIGHTS={'BIS':'https://data.bis.org/help/legal','CFTC':'https://www.cftc.gov/WebPolicy/index.htm','FRB':'https://www.federalreserve.gov/disclaimer.htm','BEA':'https://www.bea.gov/help/faq/145','Alternative.me':'https://alternative.me/crypto/fear-and-greed-index/','TradingView':'https://www.tradingview.com/widget/','Philadelphia Fed':'https://www.philadelphiafed.org/about-us/privacy-notice','OFR':'https://www.financialresearch.gov/legal/','Treasury':'https://fiscaldata.treasury.gov/about-us/'}
def numeric(v):
 if v in (None,'','null','ND','NA','ND.','#N/A','-999999','NaN','nan'):return None
 n=float(v)
 if not math.isfinite(n):raise ValueError('Nonfinite observation')
 return n
def series(label,unit,points,source,frequency,note='',**extra):
 rows=[];seen=set()
 for period,value in sorted(points):
  if period in seen:raise ValueError('Duplicate period '+label)
  seen.add(period);rows.append({'period':period,'value':numeric(value)})
 if not any(r['value'] is not None for r in rows):raise ValueError('No valid data '+label)
 return dict(label=label,unit=unit,observations=rows,source=source,frequency=frequency,note=note,**extra)
def sheets(payload):
 ns={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
 z=ZipFile(io.BytesIO(payload))
 if sum(i.file_size for i in z.infolist())>120_000_000:raise ValueError('Workbook size')
 shared=[''.join(s.itertext()) for s in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('m:si',ns)] if 'xl/sharedStrings.xml' in z.namelist() else []
 rels={r.attrib['Id']:r.attrib['Target'] for r in ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))}
 out={}
 for sheet in ET.fromstring(z.read('xl/workbook.xml')).findall('m:sheets/m:sheet',ns):
  rid=sheet.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'];t=rels[rid]
  path=posixpath.normpath(t.lstrip('/') if t.startswith('/') else 'xl/'+t)
  if not path.startswith('xl/worksheets/'):raise ValueError('Sheet path')
  out[sheet.attrib['name']]=path
 def read(name):
  cells={}
  for c in ET.fromstring(z.read(out[name])).findall('.//m:sheetData/m:row/m:c',ns):
   v=c.find('m:v',ns);s=v.text if v is not None else ''
   if c.attrib.get('t')=='s':s=shared[int(s)]
   if c.attrib.get('t')=='inlineStr':s=''.join(c.find('m:is',ns).itertext())
   cells[c.attrib['r']]=s
  return cells
 return out,read
def parse(name,payload,today):
 end=today.isoformat();out={}
 if name=='gdp.xlsx':
  _,read=sheets(payload);c=read('T10101-Q');assert 'annual rates' in c['A2']
  rr=[k[1:] for k,v in c.items() if re.fullmatch('C[0-9]+',k) and v=='A191RL'];assert len(rr)==1
  pts=[(v[:4]+'-Q'+v[-1],c.get(re.match('[A-Z]+',k)[0]+rr[0])) for k,v in c.items() if re.fullmatch('[A-Z]+8',k) and re.fullmatch(r'20(2[1-9]|[3-9][0-9])Q[1-4]',v)]
  out['gdp']=series('米実質GDP・前期比年率','％',pts,'BEA Table 1.1.1 A191RL','四半期','季節調整済み。改定値を含む。公表ラベル：'+c.get('A5',''))
 elif name=='retail.xlsx':
  names,read=sheets(payload);pts=[]
  for year in sorted(n for n in names if n.isdigit() and 2021<=int(n)<=today.year):
   c=read(year);markers=[int(k[1:]) for k,v in c.items() if re.fullmatch('B[0-9]+',k) and v.startswith('ADJUSTED')];assert len(markers)==1
   row=markers[0]+1;assert 'Retail and food services sales, total' in c['B'+str(row)]
   for col in 'CDEFGHIJKLMN':
    h=c.get(col+'5','');m=re.match(r'(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)',h)
    if m:
     month=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'].index(m[1])+1;p=year+f'-{month:02}'
     if p<=end[:7]:pts.append((p,numeric(c.get(col+str(row)))))
  valid={p:v for p,v in pts};level=[(p,v/1000 if v is not None else None) for p,v in pts];change=[]
  for p,v in pts:
   y,m=map(int,p.split('-'));a=y*12+m-2;prev=valid.get(f'{a//12:04}-{a%12+1:02}')
   change.append((p,(v/prev-1)*100 if v is not None and prev else None))
  out['retail']=series('米小売・飲食サービス売上高','十億ドル',level,'US Census MRTS','月次','季節・休日調整済み、名目額、物価調整なし。速報MARTSより遅いMRTS履歴。')
  out['retail_mom']=series('米小売・飲食サービス前月比','％',change,'US Census MRTS','月次','同じ季節調整済み額から(当月/前月−1)×100。')
 elif name in ('policy.zip','cb-assets.zip'):
  z=ZipFile(io.BytesIO(payload));member=z.namelist()[0];points={a:[] for a in ['US','JP','XM']};meta={}
  with z.open(member) as f:
   for r in csv.DictReader(io.TextIOWrapper(f,encoding='utf-8-sig')):
    area=r['REF_AREA:Reference area'].split(':')[0];freq=r['FREQ:Frequency'].split(':')[0];p=r['TIME_PERIOD:Time period or range']
    if area not in points or not ('2021'<=p<=end):continue
    if name=='policy.zip':ok=freq=='D';scale=1
    else:ok=freq=='M' and r['UNIT_MEASURE:Unit of measure'].startswith('XDC:') and r['TRANSFORMATION:Transformation'].startswith('N:') and r['COMP_METHOD:Compilation methodology'].startswith('B:');scale=1000
    if not ok:continue
    v=numeric(r['OBS_VALUE:Observation Value']);points[area].append((p,v/scale if v is not None else None));meta[area]=r.get('COMPILATION:Compilation') or r.get('DATA_COMP:Data compilation')
  for area,pts in points.items():
   label={'US':'米国','JP':'日本','XM':'ユーロ圏'}[area];policy=name=='policy.zip';key=('policy_' if policy else 'assets_')+area
   out[key]=series(label+('・政策金利' if policy else '・中央銀行総資産（月末）'),'％' if policy else {'US':'兆ドル','JP':'兆円','XM':'兆ユーロ'}[area],pts,'BIS','日次' if policy else '月次','米国はFF目標レンジ中央値。ユーロ圏は2024年9月以降DFR。制度変更を含む。' if policy else 'BIS接続系列、現地通貨・未ブレーク調整、月末値。為替換算せず同じ縦軸で比較しない。',compilation=meta.get(area),interpolation='step' if policy else 'linear')
 elif name=='fsi.csv':
  rows=list(csv.DictReader(io.StringIO(payload.decode('utf-8-sig'))))
  for key,label in [('OFR FSI','金融ストレス指数'),('Credit','信用要因の寄与'),('Volatility','変動率要因の寄与')]:
   out['fsi_'+key]=series('OFR '+label,'指数',[(r['Date'],r[key]) for r in rows if '2021-01-01'<=r['Date']<=end],'OFR Financial Stress Index','日次・約2営業日遅れ','0は平常水準。Creditは信用スプレッドそのものではなく指数への寄与。VIX/MOVEとは別の指標。')
 elif name=='fear.json':
  rows=json.loads(payload)['data'];pts=[]
  for r in rows:
   d=datetime.fromtimestamp(int(r['timestamp']),timezone.utc).date().isoformat();v=int(r['value']);assert 0<=v<=100
   if d<=end:pts.append((d,v))
  out['fear']=series('Crypto Fear & Greed','0–100',pts,'Alternative.me','日次・UTC','主にBitcoin対象。0は極端な恐怖、100は極端な強欲。売買推奨ではありません。')
 elif name in ('gold-cot.json','imm-cot.json'):
  rows=json.loads(payload);codes=['088691'] if name=='gold-cot.json' else ['099741','097741','232741']
  for code in codes:
   rs=sorted((r for r in rows if r['cftc_contract_market_code']==code and r['report_date_as_yyyy_mm_dd'][:10]<=end),key=lambda r:r['report_date_as_yyyy_mm_dd']);assert len(rs)>52
   gold=code=='088691';long='m_money_positions_long_all' if gold else 'noncomm_positions_long_all';short='m_money_positions_short_all' if gold else 'noncomm_positions_short_all'
   pts=[(r['report_date_as_yyyy_mm_dd'][:10],float(r[long])-float(r[short])) for r in rs];label={'088691':'金・Managed Money','099741':'ユーロ・非商業','097741':'円・非商業','232741':'豪ドル・非商業'}[code];note='CFTC先物のみ・全限月。通常火曜時点を金曜15:30 ET公表、休日例外あり。差引買い＝Long−Short。Managed Moneyと非商業は異なる分類。'
   out['cot_'+code]=series(label+'差引買い','枚',pts,'CFTC','週次',note,contract_code=code,market=rs[-1]['market_and_exchange_names'])
   if gold:
    out['gold_oi']=series('COMEX金先物・総建玉','枚',[(r['report_date_as_yyyy_mm_dd'][:10],r['open_interest_all']) for r in rs],'CFTC','週次','全限月合計。出来高ではありません。1枚100トロイオンスの標準金先物対象。')
    index=[]
    for i,(p,v) in enumerate(pts):
     window=[x[1] for x in pts[max(0,i-51):i+1]];lo=min(window);hi=max(window)
     index.append((p,(v-lo)/(hi-lo)*100 if i>=51 and hi!=lo else None))
    out['cot_index']=series('金・52週COT Index','0–100',index,'CFTC／Market Atlas計算','週次','100×(当週ネット−直近52報告最小)/(最大−最小)。当週を含み先の報告は使わない。52件未満・最大=最小は欠損。')
 elif name=='z1.zip':
  z=ZipFile(io.BytesIO(payload));d=z.read('data_dictionary/S124_3_t_tu.txt').decode();assert 'FU564090005.Q' in d and 'not seasonally adjusted' in d
  rows=list(csv.DictReader(io.StringIO(z.read('csv/S124_3_t_tu.csv').decode())))
  out['etf_assets_flow']=series('米ETF・金融資産の純取得','十億ドル',[(r['date'].replace(':','-'),numeric(r['FU564090005.Q'])/1000 if numeric(r['FU564090005.Q']) is not None else None) for r in rows if '2021:Q1'<=r['date']<=str(today.year)+':Q4'],'FRB Z.1 S124.3.t','四半期','FU564090005.Q、非季調・非年率の当該四半期取引。ETFの金融資産純取得であり個別ETFの日次設定解約フローではない。価格変化による残高差とも区別。')
 elif name=='tic.txt':
  lines=payload.decode('utf-8-sig').splitlines();start=next(i for i,l in enumerate(lines) if l.startswith('country\tcountry_code\tdate'))
  rows=list(csv.DictReader(io.StringIO('\n'.join(lines[start:])),delimiter='\t'));rs=[r for r in rows if r.get('country_code')=='99996' and re.fullmatch(r'20\d\d-\d\d',r.get('date','')) and '2023-02'<=r['date']<=end[:7]]
  assert len(rs)>12
  out['tic']=series('海外投資家の米長期証券・純購入','十億ドル',[(r['date'],numeric(r['for_lt_total_net'])/1000) for r in rs],'US Treasury TIC SLT Table 1','月次・約1.5カ月遅れ','Grand Total 99996。正は外国保有増となる米国側の純売却。株・長期債対象で、短期資本・直接投資は含まない。2023年2月の制度変更後のみ。')
 elif name in ('fed-news.xml','fed-speeches.xml'):
  items=[]
  for x in ET.fromstring(payload).findall('./channel/item')[:12]:
   dt=parsedate_to_datetime(x.findtext('pubDate')).astimezone(timezone.utc)
   if dt.date()<=today:items.append(dict(title=x.findtext('title'),url=x.findtext('link'),published_utc=dt.isoformat()))
  assert items;out['news' if name=='fed-news.xml' else 'speeches']={'items':items,'source':'Federal Reserve Board','frequency':'随時','note':'FRB公式発表・発言のみ。報道全体の収集や論調スコアではありません。'}
 elif name=='spf.xlsx':
  _,read=sheets(payload);c=read('CPI');assert c['E1']=='CPI3'
  pts=[]
  for k,v in c.items():
   if re.fullmatch('A[0-9]+',k) and re.fullmatch(r'\d{4}(\.0+)?',v) and 2021<=int(float(v))<=today.year:
    row=k[1:];q=int(float(c['B'+row]));pts.append((str(int(float(v)))+'-Q'+str(q),c.get('E'+row)))
  out['spf_cpi']=series('SPF・翌四半期CPI予想中央値','前期比年率％',pts,'Philadelphia Fed SPF','四半期','CPI3列。調査四半期を横軸とした翌四半期の予想。発表直前の市場コンセンサスや実績とは異なる。情報・教育目的の引用、非公認。')
 elif name=='auctions-v2.json':
  j=json.loads(payload);rs=j['data'];assert int(j['meta']['total-count'])==len(rs)
  rs=[r for r in rs if r['comp_auction_close_date']<=end and r['announcemt_date']<=end]
  offers={};seen=set();auctions=[]
  for r in rs:
   key=(r['cusip'],r['comp_auction_close_date']);assert key not in seen;seen.add(key)
   if numeric(r['bid_to_cover_ratio']) is not None:
    auctions.append({k:r[k] for k in ['comp_auction_close_date','security_desc','security_type','security_term','original_security_term','bid_to_cover_ratio','high_yield','offering_amt','issue_date','record_date','announcemt_date','inflation_protected']})
   if r['issue_date']<=end and numeric(r['offering_amt']) is not None:
    p=r['issue_date'][:7];offers[p]=offers.get(p,0)+float(r['offering_amt'])/1e9
  assert len(auctions)>20
  out['issuance']=series('米国債・入札募集額（月別発行日集計）','十億ドル',offers.items(),'US Treasury Fiscal Data','随時→月次集計','グロス募集額、償還控除なし。公開済み・当日までの発行日を集計。当月は途中集計、借換えを含む。資金純吸収額ではない。')
  pts=[(r['comp_auction_close_date'],r['bid_to_cover_ratio']) for r in auctions if r['original_security_term']=='10-Year' and r['security_type']=='Note' and r['inflation_protected']=='No']
  out['auction_cover']=series('米10年名目国債・応札倍率','倍',pts,'US Treasury Fiscal Data','入札ごと','10年名目Noteのみ。再発行を含む。日々の市場利回りとは別。')
  out['auctions']={'items':sorted(auctions,key=lambda r:r['comp_auction_close_date'],reverse=True)[:12],'source':'US Treasury Fiscal Data','frequency':'入札ごと','note':'公表済み結果のみ。今後の発行予定は公式日程を参照。'}
 elif name in ('btc.json','eth.json'):
  j=json.loads(payload);r=j['data']['1' if name=='btc.json' else '1027'];dt=datetime.fromtimestamp(r['last_updated'],timezone.utc)
  if abs((datetime.now(timezone.utc)-dt).total_seconds())>172800:raise ValueError('Crypto quote stale')
  for field,unit in [('price','ドル'),('volume_24h','十億ドル')]:
   value=float(r['quotes']['USD'][field])/(1e9 if field=='volume_24h' else 1)
   out[r['symbol']+'_'+field]=series(r['symbol']+('参考価格' if field=='price' else '参考24時間出来高'),unit,[(dt.isoformat(),value)],'Alternative.me','約5分・ブログ取得は日次','収録取引所の集計参考値。市場全体や単一取引所の実約定データとは呼ばない。出来高はローリング24時間で、日次売買量ではない。取得開始前の履歴は作らない。')
 return out

def collect(checked,fixtures=None,previous=None):
 def work(job):
  name,url=job
  try:
   if fixtures:payload=(fixtures/name).read_bytes();stamp=json.loads((fixtures/'manifest.json').read_text(encoding='utf-8'))[name]['received_utc']
   else:
    with urlopen(Request(url,headers={'User-Agent':'MarketAtlas/2.0'}),timeout=45) as r:payload=r.read(60_000_001)
    stamp=datetime.now(timezone.utc).isoformat()
   if len(payload)>60_000_000:raise ValueError('Download size')
   result=parse(name,payload,checked.date())
   for k,s in result.items():
    if s.get('observations'):
     valid=[r for r in s['observations'] if r['value'] is not None];last=valid[-1]['period']
     if '-Q' in last:latest=date(int(last[:4]),int(last[-1])*3-2,1);limit=270
     else:latest=date.fromisoformat(last[:10] if len(last)>=10 else last+'-01');limit=140 if len(last)==7 else 30 if k.startswith('policy_') else 25 if k.startswith('cot_') or k=='gold_oi' else 60 if k=='auction_cover' else 14
     if (checked.date()-latest).days>limit:raise ValueError('Stale source '+k)
    s.update(source_urls=[url],received_utc=stamp,source_sha256=hashlib.sha256(payload).hexdigest(),source_status='success')
    if k.endswith('_price') or k.endswith('_volume_24h'):
     prior=(previous or {}).get('series',{}).get(k,{}).get('observations',[]);day=s['observations'][0]['period'][:10]
     s['observations']=[r for r in prior if r['period'][:10]!=day]+s['observations']
   return name,result,None
  except Exception as e:
   if fixtures:raise
   return name,{},type(e).__name__+': '+str(e)[:120]
 obj={'attempted_utc':checked.isoformat(),'series':{},'sources':{},'rights':RIGHTS}
 with ThreadPoolExecutor(max_workers=4) as pool:
  for name,result,error in pool.map(work,URLS.items()):
   obj['sources'][name]={'url':URLS[name],'status':'failed' if error else 'success','error':error}
   if error:
    print('::warning::Universe source failed '+name)
    for k,s in (previous or {}).get('series',{}).items():
     if URLS[name] in s.get('source_urls',[]):result[k]=dict(s,source_status='retained_previous_snapshot',last_attempt_utc=checked.isoformat())
   obj['series'].update(result)
 return obj

def coverage(catalog,extra,macro,liquidity,market,terms):
 """Source data, authorized external displays, proxies and references stay distinct."""
 data=dict(extra['series']);refs={};widgets={};notes={};proxy=set()
 def add(n,keys=(),note='',links=(),symbols=(),partial=False):
  refs[n]=list(links);widgets[n]=list(symbols);notes[n]=(list(keys),note)
  if partial:proxy.add(n)
 for key,p in macro['panels'].items():
  metric=p['default'];unit=p['modes'][metric][1]
  data['macro_'+key]=dict(p,label=p['name']+'・'+p['modes'][metric][0],unit=unit,observations=[dict(period=r['period'],value=r.get(metric)) for r in p['observations']],note=p['adjustment']+'。対象月と公表日・取得日は異なります。改定値を含みます。')
 def lp(key,field,label,unit,div=1):
  p=liquidity['panels'][key];data['liq_'+field]=dict(p,label=label,unit=unit,note=p.get('formula',p.get('definition',p.get('frequency',''))),observations=[dict(period=r['day'],value=r.get(field)/div if r.get(field) is not None else None) for r in p['observations']])
 for key,label in [('reserves','準備預金・週平均'),('tga','TGA・週平均'),('onrrp','ON RRP利用額')]:
  p=liquidity['panels'][key];data['liq_'+key]=dict(p,label=label,unit='兆ドル' if key!='onrrp' else '十億ドル',note=p.get('definition',p.get('frequency','')),observations=[dict(period=r['day'],value=r.get('value')/(1e9 if key=='onrrp' else 1e6) if r.get('value') is not None else None) for r in p['observations']])
 for field,label,unit in [('sofr_percent','SOFR','％'),('iorb_percent','IORB','％'),('spread_bp','SOFR−IORB','bp')]:lp('funding',field,label,unit)
 for y in [2,5,10,30]:data['yield'+str(y)]=dict(label=f'米{y}年名目利回り',unit='％',frequency='米営業日',source='US Treasury',source_urls=terms['source_urls'],received_utc=terms['received_utc'],source_status='success',note='日次パー利回り、リアルタイムではない。',observations=[dict(period=r['day'],value=r['y'+str(y)]/100 if r['y'+str(y)] is not None else None) for r in terms['observations']])
 for key,label,unit,div in [('us10_real','米10年実質','％',100),('us5_real','米5年実質','％',100),('dollar_index','参考ドル指数','指数',1),('usdjpy','ドル円・ECB参考','円/ドル',1),('gold','金現物参考・20時UTC時間平均','ドル/トロイオンス',1)]:
  data[key]=dict(label=label,unit=unit,frequency='日次',source='MetalsAlpha (CC BY 4.0)' if key=='gold' else 'ECB／US Treasury／Market Atlas計算',source_urls=terms['source_urls'] if key.startswith('us') and key!='usdjpy' else ['https://www.metalsalpha.com/open-data'] if key=='gold' else ['https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html'],source_status=market['source_status'],received_utc=market['received_utc'],note='gold-api.com読み取りの時間平均から固定時刻を選択。価格変更・集計あり。' if key=='gold' else '公式DXYではありません。' if key=='dollar_index' else '対象日が同じ観測値。',observations=[dict(period=r['day'],value=r['series'][key]['value']/div if r['series'].get(key) else None) for r in market['daily_changes']])
 data['curve_spread']=dict(data['yield10'],label='米10年−2年',unit='bp',note='同日の名目利回りの差。欠損補完なし。',observations=[dict(period=r['day'],value=r['spread_10_2']) for r in terms['observations']])
 add(1,['macro_cpi','macro_core_cpi','macro_pce','macro_core_pce'],'公表実績。推計ナウキャストは下段に別掲。')
 add(2,['macro_payroll','macro_unemployment'],'非農業雇用は事業所調査、U-3失業率は家計調査。')
 add(3,['gdp'],'GDPは実質・季調済み前期比年率。PMIは再掲載条件の確認が必要なため公式リンク。',[['ISM PMI','https://www.ismworld.org/supply-management-news-and-reports/reports/ism-report-on-business/']],partial=True)
 add(4,['retail','retail_mom'],'米国・名目小売＋飲食サービス、季節調整済み。速報値とは公表時期が違います。')
 add(5,['policy_US','policy_JP','policy_XM'],'BIS集計。米国はFFレンジ中央、日本は短期政策金利、ユーロ圏は預金ファシリティ。制度の異なる金利です。')
 add(6,['macro_m2'],'米国M2・季調済み。世界全体のマネーサプライではありません。')
 add(7,['macro_fed_assets','assets_US','assets_JP','assets_XM'],'FRBの水曜時点残高とBISの月末値を区別。国ごとの通貨単位のまま表示。')
 add(8,['liq_sofr_percent','liq_iorb_percent','liq_spread_bp'],'SOFRとIORBを同じ適用日で比較。1bp＝0.01ポイント。')
 add(9,['liq_reserves','liq_tga','liq_onrrp'],'準備預金・TGAは週平均、ON RRPは日次の通常翌日物利用額。')
 add(10,['yield2','yield10','yield30'],'米財務省の日次パー利回り。')
 add(11,['us5_real','us10_real'],'米5年・10年TIPS実質利回り。')
 add(12,['curve_spread'],'10年−2年の差。2・5・10・30年のカーブは下段にも掲載。')
 add(13,note='米社債ETFの市場価格。分配金再投資収益や社債スプレッドではありません。',symbols=['AMEX:HYG','AMEX:LQD'])
 add(14,['fsi_Credit'],'OFRの信用要因寄与を補助表示。HY OAS等の信用スプレッドそのものは再掲載条件確認待ち。',[['OFR FSI','https://www.financialresearch.gov/financial-stress-index/']],partial=True)
 add(15,['dollar_index','usdjpy'],'独自参考ドル指数とECB参考ドル円。外部表示は配信元・遅延が異なる主要通貨。ICE公式DXYは未取得。',symbols=['FX:USDJPY','FX:EURJPY','FX:AUDJPY','FX:EURUSD','FX:AUDUSD'],partial=True)
 add(16,note='指数本体は外部埋め込み不可のため、米国SPY・QQQ、ドイツEWG、日本EWJ、英国EWUのETF価格を補助表示。国別ETFは元の代表指数と構成・通貨・費用が違います。すべて米ドル建てで、現地通貨指数ではありません。',symbols=['AMEX:SPY','NASDAQ:QQQ','AMEX:EWG','AMEX:EWJ','AMEX:EWU'],partial=True)
 add(17,note='業種指数そのものの代わりに米国SPDRセクターETFの価格を補助表示。分配金・経費・追随差を含みます。',symbols=['AMEX:XLK','AMEX:XLF','AMEX:XLE','AMEX:XLV','AMEX:XLI','AMEX:XLY','AMEX:XLP','AMEX:XLU','AMEX:XLB','AMEX:XLRE','AMEX:XLC'],partial=True)
 add(18,['gold'],'金現物参考値と、金銀プラチナのCFD参考表示。異なる商品・配信元を同一価格とみなしません。',symbols=['OANDA:XAUUSD','OANDA:XAGUSD','OANDA:XPTUSD'],partial=True)
 add(19,note='先物本体は外部埋め込み不可のため、原油USO・天然ガスUNG・銅CPERのファンド価格を補助表示。ドル/バレル等の商品価格ではありません。先物ロール・経費・保有構成で価格追随がずれます。',symbols=['AMEX:USO','AMEX:UNG','AMEX:CPER'],partial=True)
 add(20,['BTC_price','ETH_price'],'集計参考価格とCoinbase現物チャート。配信元が異なるので同じ観測値とは扱いません。',symbols=['COINBASE:BTCUSD','COINBASE:ETHUSD'])
 add(21,['fsi_OFR FSI','fsi_Volatility'],'OFR金融ストレスを補助表示。VIXは外部埋め込み不可、MOVEは再掲載条件未確認のため公式参照。OFRはVIX/MOVEそのものではありません。',[['Cboe VIX','https://www.cboe.com/tradable_products/vix/'],['ICE MOVE','https://www.ice.com/fixed-income-data-services/index-solutions/bond-index-futures'] ],[],True)
 add(22,['etf_assets_flow'],'米ETF全体の金融資産純取得（四半期）を補助表示。BTC・金ETFなど個別商品の日次フローは含みません。',partial=True)
 add(23,['tic'],'海外投資家の米長期証券の純購入。短期資本・直接投資を含む国際資本移動全体ではありません。')
 add(24,['BTC_volume_24h','ETH_volume_24h'],'BTC/ETHの集計参考24時間出来高。ゴールド先物の約定数量は未取得。',[['CME金・出来高','https://www.cmegroup.com/markets/metals/precious/gold.volume.html']],partial=True)
 add(25,['gold_oi'],'COMEX標準金先物の全限月合計、CFTC週次。市場全体の先物建玉ではありません。')
 add(26,['cot_088691'],'COMEX金・Managed Money差引買い。ヘッジや他市場のポジションを含むため、単独で相場方向を決めません。')
 add(27,note='現物と同時刻・同単位の固定限月先物を揃えてから計算する必要があります。連続先物と現物の単純差を掲載しません。',links=[['CME金・限月別価格','https://www.cmegroup.com/markets/metals/precious/gold.quotes.html']],partial=True)
 add(28,['news'],'FRB公式の金融政策ニュースを掲載。世界の経済報道を網羅したものではありません。',partial=True)
 add(29,['speeches'],'FRB高官の公式発言へのリンク。発言全文の解釈・強弱判定は自動で付けません。')
 add(30,note='検索語・地域・期間を固定して確認する指標。SNS投稿量や市場参加者全体の関心とは異なります。自動取得は未接続。',links=[['Google Trends・Gold/BTC/USD','https://trends.google.com/trends/explore?date=today%203-m&geo=US&q=gold,bitcoin,US%20dollar']],partial=True)
 add(31,['spf_cpi'],'四半期SPFの専門家予想を掲載。イベント直前の市場コンセンサスは外部経済カレンダーで別途確認。',links=[['SPF・調査仕様','https://www.philadelphiafed.org/surveys-and-data/real-time-data-research/survey-of-professional-forecasters']],partial=True)
 add(32,note='CNN独自指数。数値履歴の商用再掲載条件を確認できていないため、公式ページで確認します。Crypto指数とは別物。',links=[['CNN Fear & Greed','https://www.cnn.com/markets/fear-and-greed']],partial=True)
 add(33,['fear'],'Data from Alternative.me。Bitcoin中心の独自指数、0〜100。各表示の直近に出典を保持。')
 add(34,note='個人投資家の今後6カ月への強気・中立・弱気を調べる週次調査。再掲載許諾未確認のため公式へ。',links=[['AAII公式調査','https://www.aaii.com/sentimentsurvey']],partial=True)
 add(35,['cot_099741','cot_097741','cot_232741'],'CME通貨先物・非商業の差引買い。通貨ごとに契約単位が違うので、枚数を通貨間の資金額として比較しません。')
 add(36,['cot_index'],'金Managed Moneyの直近52報告による独自計算。過去の範囲内での位置で、勝率ではありません。')
 add(37,note='Put出来高÷Call出来高。株式・指数・合計を区別。再掲載許諾未確認のためCboe公式へ。',links=[['Cboe Put/Call','https://www.cboe.com/data/mktstat.aspx']],partial=True)
 add(38,note='VIX先物は限月別価格が必要。VIX現物との差や連続足だけでは期間構造になりません。再掲載許諾未確認。',links=[['Cboe先物決済値','https://www.cboe.com/us/futures/market_statistics/settlement/']],partial=True)
 add(39,note='Cboe SKEWなど、どの商品・満期の歪みかを確認します。再掲載許諾未確認のため公式へ。',links=[['Cboe SKEW','https://www.cboe.com/us/indices/dashboard/skew/']],partial=True)
 add(40,note='空売り残高と日々の空売り出来高は別です。対象銘柄・残高公表日を固定するまで自動集計しません。',links=[['FINRA Short Interest','https://www.finra.org/finra-data/browse-catalog/equity-short-interest']],partial=True)
 add(41,note='将来EPS予想と実績利益は別です。アナリスト予想・修正履歴の無料商用再掲載条件は未確認。',links=[['FactSet Earnings Insight','https://advantage.factset.com/earningsinsight']],partial=True)
 add(42,note='報道量や論調を市場の事実・売買方向と混同しません。GDELTはAPI移行案内中のため自動取得を接続していません。',links=[['GDELT・提供状況','https://blog.gdeltproject.org/data-tools/']],partial=True)
 add(43,['issuance'],'当月は発行日到来分の途中集計。グロス募集額で、償還控除後の純発行額ではありません。',[['今後の入札予定','https://www.treasurydirect.gov/auctions/upcoming/']])
 add(44,['auction_cover','auctions'],'米10年名目国債の応札倍率と、直近の入札結果。入札時刻とデータ更新時刻は異なります。')
 items=[]
 for original in catalog['items']:
  n=original['id'];keys,note=notes[n];available=[k for k in keys if k in data and (data[k].get('items') or data[k].get('observations'))];missing=[k for k in keys if k not in available]
  method='data' if available else 'widget' if widgets[n] else 'reference'
  item=dict(original,keys=available,widgets=widgets[n],links=refs[n],note=note,method=method,status='partial' if n in proxy or missing or method=='reference' else 'ready',href='#obs-'+str(n),missing_series=missing)
  items.append(item)
 assert [i['id'] for i in items]==list(range(1,45))
 return dict(items=items,series=data,attempted_utc=extra['attempted_utc'],sources=extra['sources'],rights=RIGHTS)
