"""Fetch official daily observations and build only public dashboard files."""
import argparse
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
from nowcast import parse_nowcast, SOURCE as NOWCAST_SOURCE
from market_daily import build_market, ECB, GOLD
from liquidity import fetch_liquidity
from macro_actual import fetch_macro, update_catalog
from universe import collect, coverage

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


def build(rows, real, rows5, real5, nowcast, market, checked, destination, liquidity=None, extra_nominal=None, macro=None, expanded=None):
    data = {str(m): export_series(n, r, checked, destination, m)
            for m, n, r in ((10, rows, real), (5, rows5, real5))}
    (destination / 'inflation-nowcast.json').write_text(json.dumps(nowcast, ensure_ascii=False), encoding='utf-8')
    stamp = checked.astimezone(timezone(timedelta(hours=9))).strftime('%Y/%m/%d %H:%M')
    template = (ROOT / 'scripts/atlas.template').read_text(encoding='utf-8-sig')
    html = template.replace('CHART_DATA_HERE', json.dumps(data)).replace('NOWCAST_DATA_HERE', json.dumps(nowcast)).replace('STAMP', stamp)
    if extra_nominal is not None:
        terms = term_structure(extra_nominal[2], rows5, rows, extra_nominal[30], checked)
        (destination / 'treasury-terms.json').write_text(json.dumps(terms, ensure_ascii=False), encoding='utf-8')
        section = (ROOT / 'scripts/treasury-terms.template').read_text(encoding='utf-8').replace('TERMS_DATA_HERE', json.dumps(terms))
        catalog_data = json.loads((ROOT / 'scripts/indicator-catalog.json').read_text(encoding='utf-8'))
        if macro is not None:
            catalog_data = update_catalog(catalog_data, macro)
        catalog = (ROOT / 'scripts/indicator-catalog.template').read_text(encoding='utf-8').replace('CATALOG_DATA_HERE', json.dumps(catalog_data, ensure_ascii=False))
        if expanded is not None:
            dashboard = coverage(catalog_data, expanded, macro, liquidity, market, terms)
            (destination / 'coverage-data.json').write_text(json.dumps(dashboard, ensure_ascii=False), encoding='utf-8')
            (destination / 'universe-data.json').write_text(json.dumps(expanded, ensure_ascii=False), encoding='utf-8')
            catalog = (ROOT / 'scripts/universe.template').read_text(encoding='utf-8').replace('UNIVERSE_DATA_HERE', json.dumps(dashboard, ensure_ascii=False).replace('</', '<\\/'))
            (destination / 'coverage.html').write_text(template.split('<main>')[0] + '<main>' + catalog + '</main></html>', encoding='utf-8')
        html = html.replace('<section class="yield-group"', catalog + section + '<section class="yield-group"', 1)
        html = html.replace('data-years="10"', 'id="rates-10" data-years="10"', 1)
    if macro is not None:
        (destination / 'macro-actual.json').write_text(json.dumps(macro, ensure_ascii=False), encoding='utf-8')
        macro_html = (ROOT / 'scripts/macro-actual.template').read_text(encoding='utf-8').replace('MACRO_DATA_HERE', json.dumps(macro, ensure_ascii=False))
        html = html.replace('<section id="treasury-terms">', macro_html + '<section id="treasury-terms">', 1)
        style = template.split('<main>')[0]
        (destination / 'macro-actual.html').write_text(style + '<main>' + macro_html + '</main></html>', encoding='utf-8')
    for name in ('MarketAtlas.html', 'index.html'):
        (destination / name).write_text(html, encoding='utf-8')
    (destination / 'market-comparison.json').write_text(json.dumps(market, ensure_ascii=False), encoding='utf-8')
    relationship = (ROOT / 'scripts/comparison.template').read_text(encoding='utf-8')
    relationship = relationship.replace('COMPARISON_DATA_HERE', json.dumps(market, ensure_ascii=False))
    live = (ROOT / 'scripts/live_quotes.template').read_text(encoding='utf-8')
    trend_data = {'definitions': market['definitions'], 'daily_changes': market['daily_changes']}
    live = live.replace('PRICE_CHART_DATA_HERE', json.dumps(trend_data, ensure_ascii=False))
    style = template.split('<main>')[0].replace('Market Atlas｜金利とインフレ', 'Market Atlas｜市場の関係')
    warning = '<p class="muted">取得確認：' + market['received_utc'] + '（UTC）｜日次データは毎朝8時JST目安に更新。</p>'
    if market['source_status'] != 'success':
        warning += '<p role="status">最新の日次取得に失敗したため、前回保存分を表示しています。観測日を確認してください。</p>'
    attribution = '<p class="muted">日次の出典：<a href="https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html" target="_blank" rel="noopener">ECB参考為替レート</a>、<a href="https://www.metalsalpha.com/open-data" target="_blank" rel="noopener">MetalsAlpha (metalsalpha.com), CC BY 4.0</a>（gold-api.comの読み取りから集計した時間平均を20時UTCで選択）。参考ドル指数はECB為替から独自計算し、公式DXYは取得していません。最新配信値と日次系列は比較元が異なります。</p>'
    liquidity_html = ''
    if liquidity is not None:
        (destination / 'liquidity.json').write_text(json.dumps(liquidity, ensure_ascii=False), encoding='utf-8')
        liquidity_html = (ROOT / 'scripts/liquidity.template').read_text(encoding='utf-8')
        liquidity_html = liquidity_html.replace('LIQUIDITY_DATA_HERE', json.dumps(liquidity, ensure_ascii=False)).replace('LIQUIDITY_YEAR', str(checked.year))
        (destination / 'liquidity.html').write_text(style + '<main>' + liquidity_html + '</main></html>', encoding='utf-8')
    page = style + '<main><h1>日々の変化と市場の関係</h1>' + live + warning + liquidity_html + relationship + attribution + '</main></html>'
    (destination / 'relationships.html').write_text(page, encoding='utf-8')


def term_structure(two, five, ten, thirty, checked):
    for series in (two, five, ten, thirty):
        validate(series, checked)
    dates = sorted(two.keys() | five.keys() | ten.keys() | thirty.keys())
    return {'received_utc': checked.isoformat(), 'unit': 'bp', 'reference_timezone': 'America/New_York',
            'source_urls': [SOURCE + str(y) for y in range(2026, checked.year + 1)],
            'fields': ['BC_2YEAR', 'BC_5YEAR', 'BC_10YEAR', 'BC_30YEAR'],
            'spread_formula': 'BC_10YEAR - BC_2YEAR, same observation date; bp; no filling',
            'observations': [{'day': d, 'y2': two.get(d), 'y5': five.get(d), 'y10': ten.get(d), 'y30': thirty.get(d),
                              'spread_10_2': ten[d] - two[d] if ten.get(d) is not None and two.get(d) is not None else None} for d in dates]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixture', type=Path)
    parser.add_argument('--real-fixture', type=Path)
    parser.add_argument('--nowcast-fixture', type=Path)
    parser.add_argument('--market-fixtures', type=Path)
    parser.add_argument('--liquidity-fixtures', type=Path)
    parser.add_argument('--macro-fixtures', type=Path)
    parser.add_argument('--expansion-fixtures', type=Path)
    parser.add_argument('--checked-at')
    parser.add_argument('--output', type=Path, default=ROOT / 'site')
    parser.add_argument('--archive', type=Path)
    args = parser.parse_args()
    checked = datetime.fromisoformat(args.checked_at) if args.checked_at else datetime.now(timezone.utc)
    if checked.tzinfo is None:
        raise ValueError('Timestamp must include timezone')
    targets = {m: {'nominal': {}, 'real': {}} for m in (10, 5)}
    extra_nominal = {2: {}, 30: {}}
    if args.fixture:
        if not args.real_fixture or not args.nowcast_fixture:
            raise ValueError('--fixture requires real and nowcast fixtures')
        for m in targets:
            targets[m]['nominal'] = parse(args.fixture.read_bytes(), checked.year, checked.date(), f'BC_{m}YEAR')
            targets[m]['real'] = parse(args.real_fixture.read_bytes(), checked.year, checked.date(), f'TC_{m}YEAR')
        for m in extra_nominal:
            extra_nominal[m] = parse(args.fixture.read_bytes(), checked.year, checked.date(), f'BC_{m}YEAR')
        nowcast_payload = args.nowcast_fixture.read_bytes()
    else:
        for year in range(2026, checked.year + 1):
            for base, kind, prefix in ((SOURCE, 'nominal', 'BC'), (REAL_SOURCE, 'real', 'TC')):
                request = Request(base + str(year), headers={'User-Agent': 'MarketAtlas/1.1'})
                with urlopen(request, timeout=60) as response:
                    payload = response.read(20_000_000)
                if kind == 'nominal':
                    for m in extra_nominal:
                        yearly_extra = parse(payload, year, checked.date(), f'BC_{m}YEAR')
                        if year < checked.year and len(yearly_extra) < 20:
                            raise ValueError('Incomplete historical extra Treasury year')
                        extra_nominal[m].update(yearly_extra)
                for m in targets:
                    yearly = parse(payload, year, checked.date(), f'{prefix}_{m}YEAR')
                    if year < checked.year and len(yearly) < 20:
                        raise ValueError('Incomplete historical year')
                    targets[m][kind].update(yearly)
        request = Request(NOWCAST_SOURCE, headers={'User-Agent': 'MarketAtlas/1.2'})
        with urlopen(request, timeout=60) as response:
            nowcast_payload = response.read(5_000_000)
    nowcast = parse_nowcast(nowcast_payload, checked)
    treasury = {m: {**kinds, 'bei': derive_bei(kinds['nominal'], kinds['real'])}
                for m, kinds in targets.items()}
    try:
        if args.fixture:
            if not args.market_fixtures:
                raise ValueError('Market fixtures required for offline build')
            ecb_payload = (args.market_fixtures / 'ecb-fx-history.xml').read_bytes()
            gold_payload = (args.market_fixtures / 'spot-hourly.csv').read_bytes()
        else:
            payloads = []
            for url in (ECB, GOLD):
                with urlopen(Request(url, headers={'User-Agent': 'MarketAtlas/1.3'}), timeout=60) as response:
                    payloads.append(response.read(20_000_000))
            ecb_payload, gold_payload = payloads
        market = build_market(ecb_payload, gold_payload, treasury, checked)
    except Exception:
        previous = args.archive / 'market-comparison/latest.json' if args.archive else None
        if args.fixture or not previous or not previous.exists():
            raise
        market = json.loads(previous.read_text(encoding='utf-8'))
        market['source_status'] = 'retained_previous_snapshot'
        print('::warning::Market comparison refresh failed; retaining prior observations and displaying a stale-data notice')
    previous_liquidity = args.archive / 'liquidity/latest.json' if args.archive else None
    previous_liquidity = json.loads(previous_liquidity.read_text(encoding='utf-8')) if previous_liquidity and previous_liquidity.exists() else None
    liquidity = fetch_liquidity(checked, fixtures=(args.liquidity_fixtures or args.fixture.parent / 'liquidity') if args.fixture else None, previous=previous_liquidity)
    previous_macro = args.archive / 'us10/macro-actual/latest.json' if args.archive else None
    previous_macro = json.loads(previous_macro.read_text(encoding='utf-8')) if previous_macro and previous_macro.exists() else None
    macro = fetch_macro(checked, fixtures=(args.macro_fixtures or args.fixture.parent / 'macro') if args.fixture else None, previous=previous_macro)
    previous_expanded = args.archive / 'us10/universe/latest.json' if args.archive else None
    previous_expanded = json.loads(previous_expanded.read_text(encoding='utf-8')) if previous_expanded and previous_expanded.exists() else None
    expanded = collect(checked, fixtures=(args.expansion_fixtures or args.fixture.parent / 'expansion') if args.fixture else None, previous=previous_expanded)
    build(targets[10]['nominal'], targets[10]['real'], targets[5]['nominal'], targets[5]['real'], nowcast, market, checked, args.output, liquidity, extra_nominal, macro, expanded)
    if args.archive:
        archive_snapshot(args.output / 'us10.json', args.archive, checked)
        archive_snapshot(args.output / 'us10-real.json', args.archive, checked, 'real')
        archive_snapshot(args.output / 'us10-bei.json', args.archive, checked, 'bei')
        archive_snapshot(args.output / 'us5.json', args.archive, checked, collection='us5')
        archive_snapshot(args.output / 'us5-real.json', args.archive, checked, 'real', 'us5')
        archive_snapshot(args.output / 'us5-bei.json', args.archive, checked, 'bei', 'us5')
        archive_snapshot(args.output / 'inflation-nowcast.json', args.archive, checked, collection='inflation-nowcast')
        if market['source_status'] == 'success':
            archive_snapshot(args.output / 'market-comparison.json', args.archive, checked, collection='market-comparison')
        archive_snapshot(args.output / 'liquidity.json', args.archive, checked, collection='liquidity')
        archive_snapshot(args.output / 'treasury-terms.json', args.archive, checked, collection='us10/term-structure')
        archive_snapshot(args.output / 'macro-actual.json', args.archive, checked, collection='us10/macro-actual')
        archive_snapshot(args.output / 'universe-data.json', args.archive, checked, collection='us10/universe')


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
