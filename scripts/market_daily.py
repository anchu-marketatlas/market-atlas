"""Reusable public daily references, not intraday execution prices."""
import csv
import io
import hashlib
import math
from datetime import date, datetime
import xml.etree.ElementTree as ET
from comparison import build_comparison

ECB = 'https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.xml'
GOLD = 'https://raw.githubusercontent.com/PJWilkinson/metalsalpha-data/main/spot-hourly.csv'


def parse_ecb(payload, today):
    fx, index, inputs = {}, {}, {}
    for node in ET.fromstring(payload).iter():
        day = node.attrib.get('time')
        if not day:
            continue
        d = date.fromisoformat(day)
        if d.year < 2026 or d > today:
            continue
        if day in inputs:
            raise ValueError('Duplicate ECB date')
        rates = {c.attrib['currency']: float(c.attrib['rate']) for c in node if 'currency' in c.attrib}
        needed = ('USD', 'JPY', 'GBP', 'CAD', 'SEK', 'CHF')
        selected = {k: rates.get(k) for k in needed}
        inputs[day] = selected
        valid = lambda x: x is not None and math.isfinite(x) and x > 0
        fx[day] = rates['JPY'] / rates['USD'] if all(valid(rates.get(k)) for k in ('JPY', 'USD')) else None
        if all(valid(rates.get(k)) for k in needed):
            u = rates['USD']
            index[day] = (50.14348112 * u ** -.576 * (rates['JPY'] / u) ** .136
                          * (u / rates['GBP']) ** -.119 * (rates['CAD'] / u) ** .091
                          * (rates['SEK'] / u) ** .042 * (rates['CHF'] / u) ** .036)
        else:
            index[day] = None
    return fx, index, inputs


def parse_gold(payload, today):
    rows = csv.DictReader(io.StringIO(payload.decode('utf-8-sig')))
    if not {'metal', 'hour', 'usd'}.issubset(rows.fieldnames or []):
        raise ValueError('Gold CSV schema changed')
    values, observations = {}, {}
    for row in rows:
        if row['metal'] != 'gold':
            continue
        stamp = datetime.fromisoformat(row['hour'].replace('Z', '+00:00'))
        # Fixed hour, no choosing whichever observation makes a result look better.
        if stamp.hour != 20 or stamp.date().weekday() >= 5 or stamp.date() >= today:
            continue
        day = stamp.date().isoformat()
        if stamp.year < 2026:
            continue
        value = float(row['usd'])
        if not math.isfinite(value) or value <= 0 or day in values:
            raise ValueError('Invalid or duplicate gold observation')
        values[day] = value
        observations[day] = {'hour_utc': row['hour'], 'usd_per_troy_ounce': value}
    return values, observations


def build_market(ecb_payload, gold_payload, treasury, checked):
    fx, dollar, inputs = parse_ecb(ecb_payload, checked.date())
    gold, gold_inputs = parse_gold(gold_payload, checked.date())
    for name, values in (('ECB FX', fx), ('gold', gold)):
        valid = [d for d, v in values.items() if v is not None]
        if len(valid) < 20 or (checked.date() - date.fromisoformat(max(valid))).days > 10:
            raise ValueError(name + ' missing or stale')
    series, definitions = {}, {}
    for m, kinds in treasury.items():
        for kind, label in (('nominal', '名目'), ('real', '実質'), ('bei', 'BEI')):
            key = f'us{m}_{kind}'
            series[key] = kinds[kind]
            definitions[key] = {'label': f'米{m}年{label}', 'change_unit': 'bp'}
    for key, values, label in (('dollar_index', dollar, '参考ドル指数（6通貨）'),
                                ('usdjpy', fx, 'ドル円（ECB参考）'),
                                ('gold', gold, '金（20時UTC・時間平均）')):
        series[key] = values
        definitions[key] = {'label': label, 'change_unit': 'percent'}
    obj = build_comparison(series, definitions)
    obj.update({'received_utc': checked.isoformat(), 'source_status': 'success',
                'scope': '日次比較：ドル円・参考ドル指数はECB基準、金はMetalsAlphaの20時UTCの時間平均。観測時刻は非同期です。ICE公式DXYではありません。最新価格の配信値とは系列を分けています。',
                'sources': {'ecb': ECB, 'gold': GOLD},
                'source_sha256': {'ecb': hashlib.sha256(ecb_payload).hexdigest(),
                                  'gold': hashlib.sha256(gold_payload).hexdigest()},
                'attribution': 'MetalsAlpha (metalsalpha.com), CC BY 4.0; hourly USD data selected at 20:00 UTC weekdays. ECB reference exchange rates; independently calculated basket.',
                'formula': '50.14348112 * EURUSD^-0.576 * USDJPY^0.136 * GBPUSD^-0.119 * USDCAD^0.091 * USDSEK^0.042 * USDCHF^0.036; ECB cross rates, not official ICE DXY',
                'source_inputs': {'ecb_currency_per_eur': inputs, 'gold_hourly_usd': gold_inputs},
                'latest_observation_dates': {k: max(d for d,v in vals.items() if v is not None)
                                             for k, vals in series.items()}})
    return obj
