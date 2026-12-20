"""Fetch official daily observations and build only public dashboard files."""
import argparse
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SOURCE = 'https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value='
REAL_SOURCE = SOURCE.replace('daily_treasury_yield_curve', 'daily_treasury_real_yield_curve')


def parse(payload, year, today, field='BC_10YEAR'):
    rows = {}
    for p in ET.fromstring(payload).findall('.//{*}properties'):
        raw_day = p.findtext('{*}NEW_DATE')
        if not raw_day:
            raise ValueError('Missing observation date')
        day = date.fromisoformat(raw_day[:10])
        if day.year != year or day > today or day.isoformat() in rows:
            raise ValueError('Invalid or duplicate observation date')
        value = p.find('{*}' + field)
        if value is None:
            raise ValueError('Missing field: ' + field)
        if not value.text:
            rows[day.isoformat()] = None
            continue
        bp = Decimal(value.text) * 100
        if not bp.is_finite() or bp != bp.to_integral_value():
            raise ValueError('Invalid interest rate')
        rows[day.isoformat()] = int(bp)
    return rows


def derive_bei(nominal, real):
    return {d: nominal[d] - real[d] if nominal.get(d) is not None and real.get(d) is not None else None
            for d in sorted(nominal.keys() | real.keys())}


def validate(rows, checked):
    valid = sorted(d for d, v in rows.items() if v is not None)
    if len(valid) < 20:
        raise ValueError('Insufficient valid observations; refusing to publish')
    if (checked.date() - date.fromisoformat(valid[-1])).days > 10:
        raise ValueError('Source appears stale; retaining previous published site')


def build(rows, real, checked, destination):
    bei = derive_bei(rows, real)
    series = {'nominal': rows, 'real': real, 'bei': bei}
    for values in series.values():
        validate(values, checked)
    years = range(2026, checked.year + 1)
    sources = [base + str(y) for base in (SOURCE, REAL_SOURCE) for y in years]
    chart = [[d, rows.get(d), real.get(d), bei.get(d)] for d in sorted(rows.keys() | real.keys())]
    stamp = checked.astimezone(timezone(timedelta(hours=9))).strftime('%Y/%m/%d %H:%M')
    template = (ROOT / 'scripts/atlas.template').read_text(encoding='utf-8-sig')
    html = template.replace('CHART_DATA_HERE', json.dumps(chart)).replace('STAMP', stamp)
    destination.mkdir(parents=True, exist_ok=True)
    for name in ('MarketAtlas.html', 'index.html'):
        (destination / name).write_text(html, encoding='utf-8')
    names = {'nominal': ('us10.json', 'US10Y CMT', SOURCE, 'BC_10YEAR'),
             'real': ('us10-real.json', 'US10Y Real CMT', REAL_SOURCE, 'TC_10YEAR'),
             'bei': ('us10-bei.json', 'US10Y BEI (calculated)', None, None)}
    for key, values in series.items():
        file, label, base, field = names[key]
        obj = {'series': label, 'unit': 'bp', 'received_utc': checked.isoformat(),
               'source': base + str(checked.year) if base else sources,
               'source_urls': [base + str(y) for y in years] if base else sources,
               'field': field, 'reference_timezone': 'America/New_York',
               'observations': [{'day': d, 'bp': v} for d, v in sorted(values.items())],
               'missing_value_policy': 'null; no filling; BEI requires both inputs on the same day'}
        if key == 'bei':
            obj['formula'] = 'BC_10YEAR - TC_10YEAR; same observation day; integer bp'
            obj['inputs'] = ['us10.json', 'us10-real.json']
        (destination / file).write_text(json.dumps(obj, ensure_ascii=False), encoding='utf-8')
        print(key, len(values), 'latest valid', max(d for d, v in values.items() if v is not None))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixture', type=Path)
    parser.add_argument('--real-fixture', type=Path)
    parser.add_argument('--checked-at')
    parser.add_argument('--output', type=Path, default=ROOT / 'site')
    parser.add_argument('--archive', type=Path)
    args = parser.parse_args()
    checked = datetime.fromisoformat(args.checked_at) if args.checked_at else datetime.now(timezone.utc)
    if checked.tzinfo is None:
        raise ValueError('Timestamp must include timezone')
    if args.fixture:
        if not args.real_fixture:
            raise ValueError('--fixture requires --real-fixture')
        rows = parse(args.fixture.read_bytes(), checked.year, checked.date())
        real = parse(args.real_fixture.read_bytes(), checked.year, checked.date(), 'TC_10YEAR')
    else:
        rows = {}
        real = {}
        for year in range(2026, checked.year + 1):
            for base, field, target in ((SOURCE, 'BC_10YEAR', rows), (REAL_SOURCE, 'TC_10YEAR', real)):
                request = Request(base + str(year), headers={'User-Agent': 'MarketAtlas/1.1'})
                with urlopen(request, timeout=60) as response:
                    payload = response.read(20_000_000)
                yearly = parse(payload, year, checked.date(), field)
                if year < checked.year and len(yearly) < 20:
                    raise ValueError('Incomplete historical year')
                target.update(yearly)
    build(rows, real, checked, args.output)
    if args.archive:
        archive_snapshot(args.output / 'us10.json', args.archive, checked)
        archive_snapshot(args.output / 'us10-real.json', args.archive, checked, 'real')
        archive_snapshot(args.output / 'us10-bei.json', args.archive, checked, 'bei')


def archive_snapshot(source, archive, checked, kind=None):
    """Keep each successful retrieval as a separate, versioned JSON snapshot."""
    payload = source.read_bytes()
    base = archive / 'us10'
    if kind:
        base = base / kind
    folder = base / checked.strftime('%Y/%m')
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / checked.strftime('%Y%m%dT%H%M%S%fZ.json')
    if target.exists():
        if target.read_bytes() != payload:
            raise ValueError('Refusing to replace an existing retrieval snapshot')
    else:
        target.write_bytes(payload)
    (base / 'latest.json').write_bytes(payload)


if __name__ == '__main__':
    main()
