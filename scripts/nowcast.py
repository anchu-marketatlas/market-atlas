"""Read only published numeric tables; never reconstruct historical vintages."""
from html.parser import HTMLParser
from datetime import date
from decimal import Decimal
import calendar
import hashlib

SOURCE = 'https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting'


class Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.table = None
        self.cell = None
        self.caption = False

    def handle_starttag(self, tag, attrs):
        if tag == 'table':
            self.table = {'caption': '', 'rows': []}
        elif self.table is not None:
            if tag == 'caption':
                self.caption = True
            elif tag == 'tr':
                self.table['rows'].append([])
            elif tag in ('td', 'th'):
                self.cell = ''

    def handle_data(self, data):
        if self.table is not None:
            if self.caption:
                self.table['caption'] += data
            elif self.cell is not None:
                self.cell += data

    def handle_endtag(self, tag):
        if self.table is None:
            return
        if tag == 'caption':
            self.caption = False
        elif tag in ('td', 'th') and self.cell is not None:
            self.table['rows'][-1].append(' '.join(self.cell.split()))
            self.cell = None
        elif tag == 'table':
            self.tables.append(self.table)
            self.table = None


def parse_nowcast(payload, checked):
    parser = Tables()
    parser.feed(payload.decode('utf-8-sig'))
    captions = {'mom': 'Inflation, month-over-month percent change',
                'yoy': 'Inflation, year-over-year percent change',
                'quarter': 'Quarterly annualized percent change'}
    result = {'source': SOURCE, 'provider': 'Federal Reserve Bank of Cleveland',
              'received_utc': checked.isoformat(), 'source_sha256': hashlib.sha256(payload).hexdigest(),
              'type': 'model nowcast; not actual releases or survey consensus',
              'source_update_timezone': 'America/New_York', 'tables': {}}
    months = {name: i for i, name in enumerate(calendar.month_name) if name}
    valid_updates = []
    for key, caption in captions.items():
        matching = [t for t in parser.tables if t['caption'].strip() == caption]
        if len(matching) != 1:
            raise ValueError('Missing or duplicate nowcast table: ' + caption)
        table = matching[0]
        expected = ['Quarter' if key == 'quarter' else 'Month', 'CPI', 'Core CPI', 'PCE', 'Core PCE', 'Updated']
        if table['rows'][0] != expected:
            raise ValueError('Unexpected nowcast columns')
        observations = []
        periods = set()
        for row in table['rows'][1:]:
            if len(row) == 1 and row[0].startswith('Note: If the cell is blank,'):
                continue
            if len(row) != 6 or row[0] in periods:
                raise ValueError('Invalid nowcast row')
            periods.add(row[0])
            if key != 'quarter':
                month, year = row[0].split()
                period = date(int(year), months[month], 1).strftime('%Y-%m')
            else:
                year, quarter = row[0].split(':Q')
                if not (1900 <= int(year) <= checked.year + 1 and quarter in '1234' and len(quarter) == 1):
                    raise ValueError('Invalid quarter')
                period = row[0]
            mm, dd = map(int, row[5].split('/'))
            possible = []
            for y in (checked.year - 1, checked.year):
                try:
                    d = date(y, mm, dd)
                except ValueError:
                    continue
                if d <= checked.date():
                    possible.append(d)
            if not possible:
                raise ValueError('Invalid source update date')
            update = max(possible)
            values = []
            for raw in row[1:5]:
                if raw == '':
                    values.append(None)
                else:
                    v = Decimal(raw)
                    if not v.is_finite() or abs(v) > 100 or v * 100 != (v * 100).to_integral_value():
                        raise ValueError('Invalid nowcast value')
                    values.append(float(v))
            if any(v is not None for v in values):
                valid_updates.append(update)
            observations.append({'period': period, 'source_period_label': row[0], 'values_percent': values,
                                 'updated_label': row[5], 'updated_day_inferred': update.isoformat()})
        result['tables'][key] = {'caption': caption, 'columns': expected[1:5], 'observations': observations}
    if not valid_updates or (checked.date() - max(valid_updates)).days > 10:
        raise ValueError('Nowcast source missing or stale')
    result['unit_notes'] = {'mom': 'percent change, seasonally adjusted, not annualized',
                            'yoy': 'percent change; CPI/Core CPI NSA; PCE/Core PCE SA',
                            'quarter': 'percent change at seasonally adjusted annual rate'}
    result['blank_policy'] = 'null: source says blank cells correspond to already released actual data; actual values not fetched here'
    result['update_date_note'] = 'Source shows MM/DD only; year inferred as most recent nonfuture occurrence. Exact release timestamp unavailable.'
    return result
