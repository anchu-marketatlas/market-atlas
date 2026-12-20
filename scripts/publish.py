"""Fetch official daily observations and build only public dashboard files."""
import argparse
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
from nowcast import parse_nowcast, SOURCE as NOWCAST_SOURCE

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


def export_series(rows, real, checked, destination, maturity):
    bei = derive_bei(rows, real)
    series = {'nominal': rows, 'real': real, 'bei': bei}
    for values in series.values():
        validate(values, checked)
    years = range(2026, checked.year + 1)
    sources = [base + str(y) for base in (SOURCE, REAL_SOURCE) for y in years]
    destination.mkdir(parents=True, exist_ok=True)
    names = {'nominal': (f'us{maturity}.json', f'US{maturity}Y CMT', SOURCE, f'BC_{maturity}YEAR'),
             'real': (f'us{maturity}-real.json', f'US{maturity}Y Real CMT', REAL_SOURCE, f'TC_{maturity}YEAR'),
             'bei': (f'us{maturity}-bei.json', f'US{maturity}Y BEI (calculated)', None, None)}
    for key, values in series.items():
        file, label, base, field = names[key]
        obj = {'series': label, 'unit': 'bp', 'received_utc': checked.isoformat(),
               'source': base + str(checked.year) if base else sources,
               'source_urls': [base + str(y) for y in years] if base else sources,
               'field': field, 'reference_timezone': 'America/New_York',
               'observations': [{'day': d, 'bp': v} for d, v in sorted(values.items())],
               'missing_value_policy': 'null; no filling; BEI requires both inputs on the same day'}
        if key == 'bei':
            obj['formula'] = f'BC_{maturity}YEAR - TC_{maturity}YEAR; same observation day; integer bp'
            obj['inputs'] = [f'us{maturity}.json', f'us{maturity}-real.json']
        (destination / file).write_text(json.dumps(obj, ensure_ascii=False), encoding='utf-8')
        print(maturity, key, len(values), 'latest valid', max(d for d, v in values.items() if v is not None))
    return [[d, rows.get(d), real.get(d), bei.get(d)] for d in sorted(rows.keys() | real.keys())]


def build(rows, real, rows5, real5, nowcast, checked, destination):
    data = {str(m): export_series(n, r, checked, destination, m)
            for m, n, r in ((10, rows, real), (5, rows5, real5))}
    (destination / 'inflation-nowcast.json').write_text(json.dumps(nowcast, ensure_ascii=False), encoding='utf-8')
    stamp = checked.astimezone(timezone(timedelta(hours=9))).strftime('%Y/%m/%d %H:%M')
    template = (ROOT / 'scripts/atlas.template').read_text(encoding='utf-8-sig')
    html = template.replace('CHART_DATA_HERE', json.dumps(data)).replace('NOWCAST_DATA_HERE', json.dumps(nowcast)).replace('STAMP', stamp)
    for name in ('MarketAtlas.html', 'index.html'):
        (destination / name).write_text(html, encoding='utf-8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixture', type=Path)
    parser.add_argument('--real-fixture', type=Path)
    parser.add_argument('--nowcast-fixture', type=Path)
    parser.add_argument('--checked-at')
    parser.add_argument('--output', type=Path, default=ROOT / 'site')
    parser.add_argument('--archive', type=Path)
    args = parser.parse_args()
    checked = datetime.fromisoformat(args.checked_at) if args.checked_at else datetime.now(timezone.utc)
    if checked.tzinfo is None:
        raise ValueError('Timestamp must include timezone')
    targets = {m: {'nominal': {}, 'real': {}} for m in (10, 5)}
    if args.fixture:
        if not args.real_fixture or not args.nowcast_fixture:
            raise ValueError('--fixture requires real and nowcast fixtures')
        for m in targets:
            targets[m]['nominal'] = parse(args.fixture.read_bytes(), checked.year, checked.date(), f'BC_{m}YEAR')
            targets[m]['real'] = parse(args.real_fixture.read_bytes(), checked.year, checked.date(), f'TC_{m}YEAR')
        nowcast_payload = args.nowcast_fixture.read_bytes()
    else:
        for year in range(2026, checked.year + 1):
            for base, kind, prefix in ((SOURCE, 'nominal', 'BC'), (REAL_SOURCE, 'real', 'TC')):
                request = Request(base + str(year), headers={'User-Agent': 'MarketAtlas/1.1'})
                with urlopen(request, timeout=60) as response:
                    payload = response.read(20_000_000)
                for m in targets:
                    yearly = parse(payload, year, checked.date(), f'{prefix}_{m}YEAR')
                    if year < checked.year and len(yearly) < 20:
                        raise ValueError('Incomplete historical year')
                    targets[m][kind].update(yearly)
        request = Request(NOWCAST_SOURCE, headers={'User-Agent': 'MarketAtlas/1.2'})
        with urlopen(request, timeout=60) as response:
            nowcast_payload = response.read(5_000_000)
    nowcast = parse_nowcast(nowcast_payload, checked)
    build(targets[10]['nominal'], targets[10]['real'], targets[5]['nominal'], targets[5]['real'], nowcast, checked, args.output)
    if args.archive:
        archive_snapshot(args.output / 'us10.json', args.archive, checked)
        archive_snapshot(args.output / 'us10-real.json', args.archive, checked, 'real')
        archive_snapshot(args.output / 'us10-bei.json', args.archive, checked, 'bei')
        archive_snapshot(args.output / 'us5.json', args.archive, checked, collection='us5')
        archive_snapshot(args.output / 'us5-real.json', args.archive, checked, 'real', 'us5')
        archive_snapshot(args.output / 'us5-bei.json', args.archive, checked, 'bei', 'us5')
        archive_snapshot(args.output / 'inflation-nowcast.json', args.archive, checked, collection='inflation-nowcast')


def archive_snapshot(source, archive, checked, kind=None, collection='us10'):
    """Keep each successful retrieval as a separate, versioned JSON snapshot."""
    payload = source.read_bytes()
    base = archive / collection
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
