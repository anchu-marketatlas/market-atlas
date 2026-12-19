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


def parse(payload, year, today):
    rows = {}
    for p in ET.fromstring(payload).findall('.//{*}properties'):
        raw_day = p.findtext('{*}NEW_DATE')
        if not raw_day:
            raise ValueError('Missing observation date')
        day = date.fromisoformat(raw_day[:10])
        if day.year != year or day > today or day.isoformat() in rows:
            raise ValueError('Invalid or duplicate observation date')
        value = p.find('{*}BC_10YEAR')
        if value is None:
            raise ValueError('Missing BC_10YEAR field')
        if not value.text:
            continue
        bp = Decimal(value.text) * 100
        if not bp.is_finite() or bp != bp.to_integral_value():
            raise ValueError('Invalid interest rate')
        rows[day.isoformat()] = int(bp)
    return rows


def build(rows, checked, destination):
    data = sorted(rows.items())
    if len(data) < 20:
        raise ValueError('Insufficient observations; refusing to publish')
    if (checked.date() - date.fromisoformat(data[-1][0])).days > 10:
        raise ValueError('Source appears stale; retaining previous published site')
    template = (ROOT / 'scripts/atlas.template').read_text(encoding='utf-8-sig')
    stamp = checked.astimezone(timezone(timedelta(hours=9))).strftime('%Y/%m/%d %H:%M')
    html = template.replace('DATA_HERE', json.dumps(data)).replace('STAMP', stamp)
    destination.mkdir(parents=True, exist_ok=True)
    (destination / 'MarketAtlas.html').write_text(html, encoding='utf-8')
    (destination / 'index.html').write_text(html, encoding='utf-8')
    (destination / 'us10.json').write_text(json.dumps({
        'series': 'US10Y CMT', 'unit': 'bp', 'received_utc': checked.isoformat(),
        'source': SOURCE + str(checked.year), 'reference_timezone': 'America/New_York',
        'observations': [{'day': d, 'bp': b} for d, b in data],
        'missing_value_policy': 'no filling',
    }, ensure_ascii=False), encoding='utf-8')
    print(f'Built {len(data)} observations, latest {data[-1][0]}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixture', type=Path)
    parser.add_argument('--checked-at')
    parser.add_argument('--output', type=Path, default=ROOT / 'site')
    parser.add_argument('--archive', type=Path)
    args = parser.parse_args()
    checked = datetime.fromisoformat(args.checked_at) if args.checked_at else datetime.now(timezone.utc)
    if checked.tzinfo is None:
        raise ValueError('Timestamp must include timezone')
    if args.fixture:
        rows = parse(args.fixture.read_bytes(), checked.year, checked.date())
    else:
        rows = {}
        for year in range(2026, checked.year + 1):
            request = Request(SOURCE + str(year), headers={'User-Agent': 'MarketAtlas/1.0'})
            with urlopen(request, timeout=60) as response:
                payload = response.read(20_000_000)
            yearly = parse(payload, year, checked.date())
            if year < checked.year and len(yearly) < 20:
                raise ValueError('Incomplete historical year')
            rows.update(yearly)
    build(rows, checked, args.output)
    if args.archive:
        archive_snapshot(args.output / 'us10.json', args.archive, checked)


def archive_snapshot(source, archive, checked):
    """Keep each successful retrieval as a separate, versioned JSON snapshot."""
    payload = source.read_bytes()
    folder = archive / 'us10' / checked.strftime('%Y/%m')
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / checked.strftime('%Y%m%dT%H%M%S%fZ.json')
    if target.exists():
        if target.read_bytes() != payload:
            raise ValueError('Refusing to replace an existing retrieval snapshot')
    else:
        target.write_bytes(payload)
    (archive / 'us10/latest.json').write_bytes(payload)


if __name__ == '__main__':
    main()
