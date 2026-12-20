"""Official reserve week averages and SOFR minus same-effective-day IORB."""
import io
import json
import hashlib
from datetime import date
from decimal import Decimal
from urllib.request import Request, urlopen
from zipfile import ZipFile
import xml.etree.ElementTree as ET

RESERVES_URL = 'https://www.federalreserve.gov/releases/h41/data/FRB_h41_xml.zip'
IORB_URL = 'https://www.federalreserve.gov/releases/prates/data/FRB_PRATES_xml.zip'
SOFR_BASE = 'https://markets.newyorkfed.org/api/rates/secured/sofr/search.json'
ONRRP_BASE = 'https://markets.newyorkfed.org/api/rp/results/search.json'
SOFR_NOTICE = 'The SOFR data is subject to the Terms of Use posted at newyorkfed.org. The New York Fed is not responsible for publication of the SOFR data by Market Atlas, does not endorse any particular republication, and has no liability for your use.'
NYFED_NOTICE = 'Market Atlas is not affiliated with the New York Fed. The New York Fed does not sanction, endorse, or recommend any products or services offered by Market Atlas.'


def frb_series(payload, member, name, today):
    """Stream the large H41 file; no extraction and no mixing level/average series."""
    rows, matches, active, prepared = {}, 0, False, None
    with ZipFile(io.BytesIO(payload)) as archive:
        if archive.getinfo(member).file_size > 250_000_000:
            raise ValueError('FRB XML exceeds size limit')
        with archive.open(member) as stream:
            for event, node in ET.iterparse(stream, events=('start', 'end')):
                tag = node.tag.rsplit('}', 1)[-1]
                if event == 'start' and tag == 'Series':
                    active = node.attrib.get('SERIES_NAME') == name
                    if active:
                        matches += 1
                        if name in ('RESH4R_XAW_N.WW', 'RESPPLLDT_XAW_N.WW'):
                            expected = {'SERIESTYPE': 'A', 'UNIT_MULT': '1000000', 'CURRENCY': 'USD', 'FREQ': '19',
                                        'COMPONENT': 'RBFRB' if name == 'RESH4R_XAW_N.WW' else 'DEPUSTG'}
                        else:
                            expected = {'UNIT': 'Percent', 'FREQ': '8'}
                        if any(node.attrib.get(k) != v for k, v in expected.items()):
                            raise ValueError('FRB series definition changed')
                if event != 'end':
                    continue
                if tag == 'Prepared':
                    prepared = node.text
                elif tag == 'Obs' and active:
                    day = node.attrib['TIME_PERIOD']
                    d = date.fromisoformat(day)
                    if date(2026, 1, 1) <= d <= today:
                        if day in rows:
                            raise ValueError('Duplicate FRB observation')
                        status = node.attrib.get('OBS_STATUS')
                        if status == 'NA':
                            rows[day] = None
                        elif status == 'A':
                            value = Decimal(node.attrib['OBS_VALUE'])
                            if not value.is_finite() or value == -999999:
                                raise ValueError('Invalid FRB observation')
                            rows[day] = value
                        else:
                            raise ValueError('Unknown FRB observation status')
                elif tag == 'Series':
                    active = False
                node.clear()
    if matches != 1:
        raise ValueError('Expected exactly one FRB series')
    return rows, prepared


def reserves(payload, checked):
    rows, prepared = frb_series(payload, 'H41_data.xml', 'RESH4R_XAW_N.WW', checked.date())
    valid = {d: v for d, v in rows.items() if v is not None}
    if len(valid) < 20 or any(v < 0 or v != v.to_integral_value() for v in valid.values()):
        raise ValueError('Invalid reserve balances')
    if (checked.date() - date.fromisoformat(max(valid))).days > 17:
        raise ValueError('Reserve data stale')
    return {'source_status': 'success', 'received_utc': checked.isoformat(),
            'source_urls': [RESERVES_URL], 'series': 'RESH4R_XAW_N.WW',
            'unit': 'million USD', 'frequency': 'weekly, week average ending Wednesday',
            'seasonal_adjustment': 'not seasonally adjusted', 'source_prepared': prepared,
            'source_sha256': hashlib.sha256(payload).hexdigest(),
            'observations': [{'day': d, 'value': int(v) if v is not None else None} for d, v in sorted(rows.items())]}


def funding(sofr_payload, iorb_payload, checked, sofr_url):
    iorb, prepared = frb_series(iorb_payload, 'PRATES_data.xml', 'RESBM_N.D', checked.date())
    source = json.loads(sofr_payload)['refRates']
    seen, rows = set(), []
    for item in source:
        if item.get('type') != 'SOFR':
            raise ValueError('Unexpected reference rate')
        day = item['effectiveDate']
        d = date.fromisoformat(day)
        if not date(2026, 1, 1) <= d <= checked.date():
            continue
        if day in seen:
            raise ValueError('Duplicate SOFR effective date')
        seen.add(day)
        sofr = Decimal(str(item['percentRate']))
        other = iorb.get(day)
        if not sofr.is_finite() or abs(sofr) > 100 or (other is not None and abs(other) > 100):
            raise ValueError('Invalid funding rate')
        spread = (sofr - other) * 100 if other is not None else None
        rows.append({'day': day, 'sofr_percent': float(sofr),
                     'iorb_percent': float(other) if other is not None else None,
                     'spread_bp': float(spread) if spread is not None else None,
                     'sofr_revision_indicator': item.get('revisionIndicator', '')})
    rows.sort(key=lambda r: r['day'])
    valid = [r for r in rows if r['spread_bp'] is not None]
    if len(valid) < 20 or (checked.date() - date.fromisoformat(valid[-1]['day'])).days > 10:
        raise ValueError('Funding data insufficient or stale')
    return {'source_status': 'success', 'received_utc': checked.isoformat(),
            'source_urls': [sofr_url, IORB_URL], 'iorb_series': 'RESBM_N.D',
            'formula': '(SOFR percent - IORB percent) * 100; exact effective-date join',
            'unit': 'bp', 'reference_timezone': 'America/New_York',
            'iorb_source_prepared': prepared,
            'source_sha256': {'sofr': hashlib.sha256(sofr_payload).hexdigest(), 'iorb': hashlib.sha256(iorb_payload).hexdigest()},
            'missing_value_policy': 'null if same-day IORB missing; no filling',
            'inputs': {'iorb': [{'day': d, 'percent': float(v) if v is not None else None} for d, v in sorted(iorb.items())]},
            'observations': rows}


def tga(payload, checked):
    rows, prepared = frb_series(payload, 'H41_data.xml', 'RESPPLLDT_XAW_N.WW', checked.date())
    valid = {d: v for d, v in rows.items() if v is not None}
    if len(valid) < 20 or any(v < 0 or v != v.to_integral_value() for v in valid.values()):
        raise ValueError('Invalid TGA balances')
    if (checked.date() - date.fromisoformat(max(valid))).days > 17:
        raise ValueError('TGA data stale')
    return {'source_status': 'success', 'received_utc': checked.isoformat(),
            'source_urls': [RESERVES_URL], 'series': 'RESPPLLDT_XAW_N.WW',
            'unit': 'million USD', 'frequency': 'weekly, week average ending Wednesday',
            'seasonal_adjustment': 'not seasonally adjusted', 'source_prepared': prepared,
            'source_sha256': hashlib.sha256(payload).hexdigest(),
            'observations': [{'day': d, 'value': int(v) if v is not None else None} for d, v in sorted(rows.items())]}


def onrrp(payload, checked, source_url):
    # Explicit local filtering: API queries can also return repo operations.
    rows, seen_ids, seen_days = [], set(), set()
    for item in json.loads(payload)['repo']['operations']:
        if item.get('operationType') != 'Reverse Repo' or item.get('term') != 'Overnight':
            continue
        if item.get('auctionStatus') != 'Results':
            continue
        if 'small value' in item.get('note', '').lower():
            continue  # Operational readiness exercise, not regular daily ON RRP usage.
        day = item['operationDate']
        d = date.fromisoformat(day)
        if not date(2026, 1, 1) <= d <= checked.date():
            continue
        if item.get('operationMethod') != 'Fixed Rate' or item['settlementDate'] != day:
            raise ValueError('Unexpected ON RRP operation definition')
        if date.fromisoformat(item['maturityDate']) <= d:
            raise ValueError('Invalid ON RRP maturity')
        if item['operationId'] in seen_ids or day in seen_days:
            raise ValueError('Duplicate ON RRP operation/date; do not double count')
        seen_ids.add(item['operationId']); seen_days.add(day)
        value = Decimal(str(item['totalAmtAccepted']))
        details = item['details']
        if not value.is_finite() or value < 0 or value != value.to_integral_value():
            raise ValueError('Invalid ON RRP accepted amount')
        if len(details) != 1 or details[0].get('securityType') != 'Treasury' or Decimal(str(details[0]['amtAccepted'])) != value:
            raise ValueError('ON RRP Treasury amount mismatch')
        rows.append({'day': day, 'value': int(value), 'operation_id': item['operationId'],
                     'settlement_date': item['settlementDate'], 'maturity_date': item['maturityDate'],
                     'source_last_updated': item.get('lastUpdated'), 'term': item['term']})
    rows.sort(key=lambda r: r['day'])
    if len(rows) < 20 or (checked.date() - date.fromisoformat(rows[-1]['day'])).days > 10:
        raise ValueError('ON RRP data insufficient or stale')
    return {'source_status': 'success', 'received_utc': checked.isoformat(),
            'source_urls': [source_url], 'unit': 'USD', 'frequency': 'daily operations, business days',
            'reference_timezone': 'America/New_York',
            'definition': 'Regular fixed-rate overnight reverse repo Treasury totalAmtAccepted; excludes repo, term RRP, small-value exercises and foreign official pool',
            'source_sha256': hashlib.sha256(payload).hexdigest(), 'observations': rows}


def fetch_liquidity(checked, fixtures=None, previous=None):
    sofr_url = SOFR_BASE + '?startDate=2026-01-01&endDate=' + checked.date().isoformat()
    onrrp_url = ONRRP_BASE + '?startDate=2026-01-01&endDate=' + checked.date().isoformat() + '&term=overnight'
    cache = {}
    def get(name, url):
        if name in cache:
            return cache[name]
        if fixtures:
            return (fixtures / name).read_bytes()
        with urlopen(Request(url, headers={'User-Agent': 'MarketAtlas/1.4'}), timeout=60) as response:
            data = response.read(40_000_001)
        if len(data) > 40_000_000:
            raise ValueError('Liquidity source exceeds limit')
        cache[name] = data
        return data
    obj = {'attempted_utc': checked.isoformat(), 'panels': {},
           'history_note': 'Historical observations are the source versions available at retrieval, not reconstructed original-release vintages.',
           'usage': {'frb_source': 'Board of Governors of the Federal Reserve System',
                     'frb_terms': 'https://www.federalreserve.gov/disclaimer.htm',
                     'sofr_copyright': f'Copyright {checked.year} Federal Reserve Bank of New York',
                     'sofr_terms': 'https://www.newyorkfed.org/privacy/termsofuse.html',
                     'sofr_notice': SOFR_NOTICE, 'affiliation_notice': NYFED_NOTICE,
                     'modification': 'SOFR minus same-effective-day IORB is calculated by Market Atlas; not a New York Fed series.',
                     'dtcc_notice': 'SOFR data are calculated using data provided under a license granted to the New York Fed by DTCC Solutions LLC, an affiliate of The Depository Trust & Clearing Corporation. DTCC Solutions LLC, its affiliates, and third parties from which they obtained data have no liability for the content of this material.',
                     'redistribution': 'NY Fed data retains the same permissions, conditions and restrictions described in the linked terms.'}}
    obj['usage']['onrrp_source'] = 'Federal Reserve Bank of New York, Reverse Repo Operations; same NY Fed terms and non-affiliation notice apply.'
    for key in ('reserves', 'funding', 'tga', 'onrrp'):
        try:
            if key == 'reserves':
                panel = reserves(get('h41.zip', RESERVES_URL), checked)
            elif key == 'funding':
                panel = funding(get('sofr.json', sofr_url), get('prates.zip', IORB_URL), checked, sofr_url)
            elif key == 'tga':
                panel = tga(get('h41.zip', RESERVES_URL), checked)
            else:
                panel = onrrp(get('onrrp.json', onrrp_url), checked, onrrp_url)
        except Exception as error:
            if fixtures:
                raise
            prior = (previous or {}).get('panels', {}).get(key)
            if prior and prior.get('observations'):
                panel = dict(prior, source_status='retained_previous_snapshot')
            else:
                panel = {'source_status': 'unavailable', 'observations': []}
            panel['last_attempt_utc'] = checked.isoformat()
            print('::warning::Liquidity ' + key + ' refresh failed: ' + type(error).__name__)
        obj['panels'][key] = panel
    return obj
