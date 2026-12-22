import os
import re
import json
import time
import html
import hashlib
import requests
from datetime import datetime, date
from zoneinfo import ZoneInfo
from html.parser import HTMLParser
from urllib.parse import urljoin
from concurrent.futures import ThreadPoolExecutor, as_completed

VERSION = '5.0'
BASE_URL = 'https://tjkbulten.com'
TRACKS = {
    'Adana': 'adana',
    'Ankara': 'ankara',
    'Antalya': 'antalya',
    'Bursa': 'bursa',
    'İstanbul': 'istanbul',
    'İzmir': 'izmir',
    'Kocaeli': 'kocaeli'
}

TIMEOUT = 18
MAX_WORKERS = 7
PROFILE_WORKERS = 8
TOP_HORSES = 5
CLOSE_GAP = 3.0
STATE_FILE = 'tjk_state.json'
MAX_PROFILE_REQUESTS = 140

HISTORY_YEARS = 5
HISTORY_SCORE_WEIGHT = 0.15
HISTORY_MIN_MATCHES = 1
HISTORY_CACHE = {}

MIN_JOCKEY_RACES = 5
MIN_TRACK_RACES = 2

TELEGRAM_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN', '').strip()
TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID', '').strip()

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'tr-TR,tr;q=0.9,en-US;q=0.8'
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)

PROFILE_CACHE = {}
PROFILE_LOCK = __import__('threading').Lock()
PROFILE_REQUEST_COUNT = 0


def clean_text(value):
    value = html.unescape(str(value or ''))
    value = value.replace('\xa0', ' ')
    value = value.replace('\u200b', '')
    value = re.sub(r'\s+', ' ', value)
    return value.strip()


def normalize(value):
    value = clean_text(value).lower()
    replacements = {
        'ı': 'i',
        'ş': 's',
        'ğ': 'g',
        'ü': 'u',
        'ö': 'o',
        'ç': 'c'
    }
    for old, new in replacements.items():
        value = value.replace(old, new)
    return value


def parse_number(value):
    value = clean_text(value).replace(',', '.')
    match = re.search(r'-?\d+(?:\.\d+)?', value)

    if not match:
        return None

    try:
        return float(match.group(0))
    except Exception:
        return None


def safe_int(value):
    number = parse_number(value)

    if number is None:
        return None

    try:
        return int(number)
    except Exception:
        return None


class TableParser(HTMLParser):

    def __init__(self):
        super().__init__()

        self.tables = []
        self.current_table = None
        self.current_row = None
        self.current_cell = None

        self.in_cell = False
        self.in_anchor = False

        self.current_anchor = []
        self.current_anchor_href = ''

        self.current_links = []
        self.current_hrefs = []

        self.table_depth = 0
        self.loose_rows = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs = dict(attrs)

        if tag == 'table':
            if self.table_depth == 0:
                self.current_table = []

            self.table_depth += 1

        elif tag == 'tr':
            self.current_row = []

        elif tag in ('td', 'th'):
            self.current_cell = []
            self.current_links = []
            self.current_hrefs = []
            self.in_cell = True

        elif tag == 'a' and self.in_cell:
            self.in_anchor = True
            self.current_anchor = []
            self.current_anchor_href = attrs.get('href', '')

    def handle_data(self, data):
        if self.in_cell and self.current_cell is not None:
            self.current_cell.append(data)

        if self.in_anchor:
            self.current_anchor.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()

        if tag == 'a' and self.in_anchor:
            anchor_text = clean_text(' '.join(self.current_anchor))

            if anchor_text:
                self.current_links.append(anchor_text)

            if self.current_anchor_href:
                self.current_hrefs.append(self.current_anchor_href)

            self.in_anchor = False
            self.current_anchor = []
            self.current_anchor_href = ''

        elif tag in ('td', 'th') and self.in_cell:
            cell = {
                'text': clean_text(' '.join(self.current_cell or [])),
                'links': list(self.current_links),
                'hrefs': list(self.current_hrefs)
            }

            if self.current_row is not None:
                self.current_row.append(cell)

            self.current_cell = None
            self.current_links = []
            self.current_hrefs = []
            self.in_cell = False

        elif tag == 'tr':
            if self.current_row:
                if self.table_depth > 0 and self.current_table is not None:
                    self.current_table.append(self.current_row)
                else:
                    self.loose_rows.append(self.current_row)

            self.current_row = None

        elif tag == 'table':
            if self.table_depth > 0:
                self.table_depth -= 1

            if self.table_depth == 0 and self.current_table is not None:
                if self.current_table:
                    self.tables.append(self.current_table)

                self.current_table = None

    def close(self):
        super().close()

        if self.current_row and self.table_depth > 0:
            if self.current_table is not None:
                self.current_table.append(self.current_row)

        if self.current_table:
            self.tables.append(self.current_table)

        if self.loose_rows:
            self.tables.append(self.loose_rows)


def parse_tables(page):
    parser = TableParser()
    parser.feed(page)
    parser.close()
    return parser.tables


def get_race_date():
    manual_date = os.getenv('TJK_DATE', '').strip()

    if manual_date:
        try:
            dt = datetime.strptime(manual_date, '%Y-%m-%d')
        except ValueError:
            raise ValueError('TJK_DATE YYYY-MM-DD biciminde olmalidir.')
    else:
        dt = datetime.now(ZoneInfo('Europe/Istanbul'))

    months = {
        1: 'ocak',
        2: 'subat',
        3: 'mart',
        4: 'nisan',
        5: 'mayis',
        6: 'haziran',
        7: 'temmuz',
        8: 'agustos',
        9: 'eylul',
        10: 'ekim',
        11: 'kasim',
        12: 'aralik'
    }

    slug = f'{dt.day}-{months[dt.month]}-{dt.year}'
    label = dt.strftime('%d.%m.%Y')

    return slug, label


def fetch_page(url):
    response = SESSION.get(url, timeout=TIMEOUT)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or 'utf-8'
    return response.text


def get_profile_url(cell, base_url):
    for href in cell.get('hrefs', []):
        href = clean_text(href)

        if not href:
            continue

        full_url = urljoin(base_url, href)
        normalized_url = normalize(full_url)

        if '/at/' in normalized_url:
            return full_url

        if '/jokey/' in normalized_url:
            return full_url

    return None


def get_horse_name(cell):
    links = cell.get('links', [])

    if links:
        name = clean_text(links[0])

        if name and len(name) >= 2:
            return name

    value = clean_text(cell.get('text', ''))
    normalized = normalize(value)

    markers = [
        'kapali gozluk',
        'dil bagi',
        'starta kadar',
        'kulaklik',
        'burun bandi',
        'onden giris'
    ]

    positions = []

    for marker in markers:
        pos = normalized.find(marker)

        if pos >= 0:
            positions.append(pos)

    if positions:
        value = value[:min(positions)]

    pedigree = re.search(
        r'\b(?:USA|GB|IRE|AUS|FR|GER|JPN|NZ|ITY|ARG|BRZ)\s*[-–]',
        value,
        re.IGNORECASE
    )

    if pedigree:
        value = value[:pedigree.start()]

    return clean_text(value)


def get_jockey_name(cell):
    links = cell.get('links', [])

    if links:
        candidate = clean_text(links[0])

        if candidate:
            return candidate

    value = clean_text(cell.get('text', ''))
    match = re.match(r'^([A-ZÇĞİÖŞÜ]\.[A-ZÇĞİÖŞÜ]+)', value)

    if match:
        return match.group(1)

    return value


ALIASES = {
    'number': ['no', 'at no', 'numara'],
    'name': ['at ismi', 'at adi'],
    'age': ['yas'],
    'weight': ['kilo'],
    'jockey': ['jokey'],
    'form': ['son 6', 'son6'],
    'hp': ['hnd', 'hp', 'handikap'],
    'agf': ['agf'],
    'start': ['st', 'start'],
    'kgs': ['kgs'],
    'points': ['puan']
}


def find_column(headers, aliases):
    normalized_headers = [normalize(value) for value in headers]
    normalized_aliases = [normalize(value) for value in aliases]

    for alias in normalized_aliases:
        for index, header in enumerate(normalized_headers):
            if header == alias:
                return index

    for alias in normalized_aliases:
        if len(alias) < 4:
            continue

        for index, header in enumerate(normalized_headers):
            if alias in header:
                return index

    return None


def get_column_map(header_row):
    headers = [cell.get('text', '') for cell in header_row]
    columns = {}

    for key, aliases in ALIASES.items():
        columns[key] = find_column(headers, aliases)

    required = ['number', 'name', 'weight', 'jockey', 'form']

    if all(columns.get(key) is not None for key in required):
        return columns

    if len(headers) >= 12:
        return {
            'points': 0,
            'agf': 1,
            'number': 2,
            'name': 3,
            'age': 4,
            'weight': 5,
            'jockey': 6,
            'start': 8,
            'form': 9,
            'hp': 10,
            'kgs': 11
        }

    return None


def get_cell(row, index):
    if index is None or index < 0 or index >= len(row):
        return {
            'text': '',
            'links': [],
            'hrefs': []
        }

    return row[index]


def get_cell_text(row, index):
    return clean_text(get_cell(row, index).get('text', ''))


def parse_horse_row(row, columns, base_url):
    if not columns:
        return None

    required = ['number', 'name', 'weight', 'jockey', 'form']

    if any(columns.get(key) is None for key in required):
        return None

    max_index = max(columns[key] for key in required)

    if len(row) <= max_index:
        return None

    number_text = get_cell_text(row, columns['number'])

    if not re.fullmatch(r'\d{1,2}', number_text):
        return None

    number = int(number_text)

    if number < 1 or number > 30:
        return None

    name_cell = get_cell(row, columns['name'])
    jockey_cell = get_cell(row, columns['jockey'])

    name = get_horse_name(name_cell)

    if not name or len(name) < 2:
        return None

    weight = parse_number(get_cell_text(row, columns['weight']))

    if weight is None or not 35 <= weight <= 90:
        return None

    jockey = get_jockey_name(jockey_cell)

    if not jockey:
        return None

    hp = None

    if columns.get('hp') is not None:
        hp = parse_number(get_cell_text(row, columns['hp']))

        if hp is not None and (not 0 <= hp <= 200):
            hp = None

    form = get_cell_text(row, columns['form'])
    age = get_cell_text(row, columns.get('age'))
    agf = get_cell_text(row, columns.get('agf'))
    start = get_cell_text(row, columns.get('start'))
    kgs = get_cell_text(row, columns.get('kgs'))

    return {
        'number': number,
        'name': name,
        'age': age,
        'weight': weight,
        'jockey': jockey,
        'form': form,
        'hp': hp,
        'agf': agf,
        'start': start,
        'kgs': kgs,
        'horse_url': get_profile_url(name_cell, base_url),
        'jockey_url': get_profile_url(jockey_cell, base_url),
        'score': None,
        'eligible': False,
        'confidence': 'Dusuk veri',
        'missing': [],
        'jockey_stats': None,
        'horse_history': None,
        'track_score': None,
        'jockey_score': None
    }


def get_profile_tables(url):
    global PROFILE_REQUEST_COUNT

    if not url:
        return None

    with PROFILE_LOCK:
        if url in PROFILE_CACHE:
            return PROFILE_CACHE[url]

        if PROFILE_REQUEST_COUNT >= MAX_PROFILE_REQUESTS:
            PROFILE_CACHE[url] = None
            return None

        PROFILE_REQUEST_COUNT += 1

    try:
        page = fetch_page(url)
        tables = parse_tables(page)

        with PROFILE_LOCK:
            PROFILE_CACHE[url] = tables

        return tables

    except Exception:
        with PROFILE_LOCK:
            PROFILE_CACHE[url] = None

        return None


def extract_history_records(tables):
    records = []

    if not tables:
        return records

    for table in tables:
        header_index = None
        columns = {}

        for i, row in enumerate(table):
            texts = [normalize(cell.get('text', '')) for cell in row]
            joined = ' '.join(texts)

            if (
                'tarih' in joined
                and ('msf' in joined or 'pist' in joined)
                and ('drce' in joined or 'derece' in joined)
                and ('jokey' in joined or 'sehir' in joined or 'shr' in joined)
            ):
                header_index = i

                columns = {
                    'date': find_column(texts, ['tarih']),
                    'city': find_column(texts, ['shr', 'şehir', 'sehir']),
                    'distance': find_column(texts, ['msf/pst', 'msf', 'mesafe']),
                    'finish': find_column(texts, ['s', 'sıra', 'sira']),
                    'jockey': find_column(texts, ['jokey']),
                    'time': find_column(texts, ['drce', 'derece'])
                }

                break

        if header_index is None:
            continue

        for row in table[header_index + 1:]:
            if len(row) < 5:
                continue

            date_text = get_cell_text(row, columns.get('date'))

            if not re.search(r'\d{1,2}\.\d{1,2}\.\d{4}', date_text):
                continue

            distance_text = get_cell_text(row, columns.get('distance'))
            finish_text = get_cell_text(row, columns.get('finish'))

            finish = safe_int(finish_text)

            if finish is None or not 1 <= finish <= 30:
                continue

            distance_match = re.search(r'(\d{3,4})', distance_text)
            distance = int(distance_match.group(1)) if distance_match else None

            surface_text = normalize(distance_text)

            if 'sent' in surface_text:
                surface = 'sentetik'
            elif 'cim' in surface_text or 'ç' in distance_text:
                surface = 'cim'
            elif 'kum' in surface_text or re.search(r'\d+k\b', surface_text):
                surface = 'kum'
            else:
                surface = None

            records.append({
                'date': date_text,
                'city': get_cell_text(row, columns.get('city')),
                'distance': distance,
                'surface': surface,
                'finish': finish,
                'jockey': get_cell_text(row, columns.get('jockey')),
                'time': get_cell_text(row, columns.get('time'))
            })

    return records


def calculate_jockey_statistics(records):
    if not records:
        return None

    records = records[:30]
    total = len(records)

    if total < MIN_JOCKEY_RACES:
        return {
            'races': total,
            'wins': None,
            'top3': None,
            'win_rate': None,
            'top3_rate': None,
            'score': None
        }

    wins = sum(1 for item in records if item['finish'] == 1)
    top3 = sum(1 for item in records if item['finish'] <= 3)

    win_rate = wins / total * 100
    top3_rate = top3 / total * 100

    score = win_rate * 0.35 + top3_rate * 0.65

    return {
        'races': total,
        'wins': wins,
        'top3': top3,
        'win_rate': round(win_rate, 1),
        'top3_rate': round(top3_rate, 1),
        'score': round(score, 1)
    }


def get_distance_group(distance):
    if distance is None:
        return None

    if distance < 1400:
        return 'kisa'

    if distance <= 1800:
        return 'orta'

    return 'uzun'


def calculate_track_statistics(records, race_surface, race_distance):
    if not records or not race_surface or not race_distance:
        return None

    target_group = get_distance_group(race_distance)

    same_surface = [
        item for item in records
        if item['surface'] == race_surface
    ]

    same_distance = [
        item for item in same_surface
        if item['distance'] is not None
        and abs(item['distance'] - race_distance) <= 200
    ]

    same_group = [
        item for item in same_surface
        if get_distance_group(item['distance']) == target_group
    ]

    if len(same_distance) >= MIN_TRACK_RACES:
        selected = same_distance
        match_type = 'Ayni pist ve yakin mesafe'

    elif len(same_group) >= MIN_TRACK_RACES:
        selected = same_group
        match_type = 'Ayni pist ve mesafe grubu'

    elif len(same_surface) >= MIN_TRACK_RACES:
        selected = same_surface
        match_type = 'Ayni pist'

    else:
        return None

    total = len(selected)
    wins = sum(1 for item in selected if item['finish'] == 1)
    top3 = sum(1 for item in selected if item['finish'] <= 3)

    win_rate = wins / total * 100
    top3_rate = top3 / total * 100

    score = win_rate * 0.35 + top3_rate * 0.65

    return {
        'races': total,
        'wins': wins,
        'top3': top3,
        'win_rate': round(win_rate, 1),
        'top3_rate': round(top3_rate, 1),
        'score': round(score, 1),
        'match_type': match_type,
        'surface': race_surface,
        'distance': race_distance
    }


def enrich_horse(horse, race_surface, race_distance):
    horse_tables = get_profile_tables(horse.get('horse_url'))
    horse_records = extract_history_records(horse_tables)

    jockey_tables = get_profile_tables(horse.get('jockey_url'))
    jockey_records = extract_history_records(jockey_tables)

    horse['horse_history'] = horse_records
    horse['jockey_stats'] = calculate_jockey_statistics(jockey_records)
    horse['track_stats'] = calculate_track_statistics(
        horse_records,
        race_surface,
        race_distance
    )

    if horse['jockey_stats']:
        horse['jockey_score'] = horse['jockey_stats']['score']

    if horse['track_stats']:
        horse['track_score'] = horse['track_stats']['score']


def calculate_form_score(form):
    digits = re.findall(r'\d', clean_text(form))

    if not digits:
        return None

    digits = digits[-6:]

    points = {
        '1': 100,
        '2': 80,
        '3': 60,
        '4': 45,
        '5': 35,
        '6': 25,
        '7': 15,
        '8': 5,
        '9': 0,
        '0': 0
    }

    weights = list(range(1, len(digits) + 1))
    total = 0
    weight_total = 0

    for digit, weight in zip(digits, weights):
        total += points.get(digit, 0) * weight
        weight_total += weight

    if weight_total == 0:
        return None

    return total / weight_total


def calculate_race_scores(horses):
    hp_values = [
        h['hp'] for h in horses
        if h['hp'] is not None
    ]

    weight_values = [
        h['weight'] for h in horses
        if h['weight'] is not None
    ]

    hp_min = min(hp_values) if hp_values else None
    hp_max = max(hp_values) if hp_values else None

    weight_min = min(weight_values) if weight_values else None
    weight_max = max(weight_values) if weight_values else None

    for horse in horses:
        missing = []

        form_score = calculate_form_score(horse['form'])
        hp = horse['hp']
        weight = horse['weight']

        if form_score is None:
            missing.append('Form')

        if hp is None:
            missing.append('HP')

        if weight is None:
            weight_score = None
            missing.append('Kilo')

        elif weight_max == weight_min:
            weight_score = 50.0

        else:
            weight_score = (
                (weight_max - weight)
                / (weight_max - weight_min)
                * 100
            )

        if hp is None:
            hp_score = None

        elif hp_max == hp_min:
            hp_score = 50.0

        else:
            hp_score = (
                (hp - hp_min)
                / (hp_max - hp_min)
                * 100
            )

        jockey_score = horse.get('jockey_score')
        track_score = horse.get('track_score')

        if jockey_score is None:
            missing.append('Jokey istatistigi')

        if track_score is None:
            missing.append('Pist/mesafe istatistigi')

        if form_score is None or hp_score is None:
            horse['score'] = None
            horse['eligible'] = False
            horse['confidence'] = 'Siralamaya uygun degil'

        else:
            components = [
                (form_score, 0.35),
                (hp_score, 0.2)
            ]

            if jockey_score is not None:
                components.append((jockey_score, 0.15))

            if track_score is not None:
                components.append((track_score, 0.2))

            if weight_score is not None:
                components.append((weight_score, 0.1))

            total_weight = sum(
                item[1] for item in components
            )

            score = sum(
                value * component_weight
                for value, component_weight in components
            ) / total_weight

            horse['score'] = round(score, 1)
            horse['eligible'] = True

            available_count = len(components)

            if available_count >= 5:
                horse['confidence'] = 'Tam veri'

            elif available_count >= 4:
                horse['confidence'] = 'Iyi veri'

            elif available_count == 3:
                horse['confidence'] = 'Orta veri'

            else:
                horse['confidence'] = 'Sinirli veri'

        horse['form_score'] = (
            round(form_score, 1)
            if form_score is not None
            else None
        )

        horse['hp_score'] = (
            round(hp_score, 1)
            if hp_score is not None
            else None
        )

        horse['weight_score'] = (
            round(weight_score, 1)
            if weight_score is not None
            else None
        )

        horse['missing'] = missing

    horses.sort(
        key=lambda horse: (
            horse['eligible'],
            horse['score'] if horse['score'] is not None else -1
        ),
        reverse=True
    )

    return horses


def extract_race_conditions(page):
    text = clean_text(re.sub(r'<[^>]+>', ' ', page))

    pattern = re.compile(
        r'(\d{3,4})\s*m\s*[·•\-]?\s*(Kum|Çim|Cim|Sentetik)',
        re.IGNORECASE
    )

    conditions = []

    for match in pattern.finditer(text):
        distance = int(match.group(1))
        surface_text = normalize(match.group(2))

        if 'sent' in surface_text:
            surface = 'sentetik'

        elif 'cim' in surface_text:
            surface = 'cim'

        else:
            surface = 'kum'

        conditions.append({
            'distance': distance,
            'surface': surface
        })

    unique = []
    seen = set()

    for item in conditions:
        key = (item['distance'], item['surface'])

        if key not in seen:
            seen.add(key)
            unique.append(item)

    return unique


def is_header_row(row):
    texts = [
        normalize(cell.get('text', ''))
        for cell in row
    ]

    joined = ' '.join(texts)

    return (
        ('at ismi' in joined or 'at adi' in joined)
        and 'kilo' in joined
        and 'jokey' in joined
        and ('son 6' in joined or 'son6' in joined)
    )


def parse_one_table(table, base_url):
    races = []
    current_horses = []
    columns = None

    for row in table:
        if is_header_row(row):
            if len(current_horses) >= 2:
                races.append(current_horses)

            current_horses = []
            columns = get_column_map(row)
            continue

        if columns is None and len(row) >= 12:
            columns = {
                'points': 0,
                'agf': 1,
                'number': 2,
                'name': 3,
                'age': 4,
                'weight': 5,
                'jockey': 6,
                'start': 8,
                'form': 9,
                'hp': 10,
                'kgs': 11
            }

        if columns is None:
            continue

        horse = parse_horse_row(row, columns, base_url)

        if horse:
            current_horses.append(horse)

    if len(current_horses) >= 2:
        races.append(current_horses)

    clean_races = []

    for race in races:
        unique = {}

        for horse in race:
            key = (
                horse['number'],
                normalize(horse['name'])
            )

            unique[key] = horse

        race = list(unique.values())

        if len(race) >= 2:
            clean_races.append(race)

    return clean_races


def parse_page_tables(page, base_url):
    tables = parse_tables(page)
    all_races = []

    for table in tables:
        races = parse_one_table(table, base_url)
        all_races.extend(races)

    diagnostics = {
        'table_count': len(tables),
        'row_count': sum(len(table) for table in tables),
        'race_count': len(all_races),
        'horse_count': sum(len(race) for race in all_races)
    }

    return all_races, diagnostics


def page_says_no_program(page):
    text = normalize(re.sub(r'<[^>]+>', ' ', page))

    phrases = [
        'bugun yaris yok',
        'bugun program yok',
        'yaris programi bulunamadi',
        'bu tarihte yaris yok',
        'program bulunmamaktadir'
    ]

    return any(phrase in text for phrase in phrases)


MONTH_SLUGS = {
    1: 'ocak',
    2: 'subat',
    3: 'mart',
    4: 'nisan',
    5: 'mayis',
    6: 'haziran',
    7: 'temmuz',
    8: 'agustos',
    9: 'eylul',
    10: 'ekim',
    11: 'kasim',
    12: 'aralik'
}


def make_date_slug(dt):
    return f'{dt.day}-{MONTH_SLUGS[dt.month]}-{dt.year}'


def normalize_race_class(text):
    value = normalize(text)
    value = re.sub(r'\s+', ' ', value)

    patterns = [
        r'handikap\s*\d+',
        r'maiden',
        r'sartli\s*\d+',
        r'kv\s*[- ]?\s*\d+',
        r'kisa\s*vade\s*\d+',
        r'grup\s*[- ]?\s*[ıivx0-9]+',
        r'(g|gr)\s*[- ]?\s*[ıivx0-9]+',
        r'open\s*\d*',
        r'satis\s*\d*',
        r'satis\s*\w*',
        r'acik\s*[- ]?\s*[a-z0-9ıivx]+',
        r'arastirma\s*\d*',
        r'ingiliz\s*\w*'
    ]

    found = []

    for pat in patterns:
        match = re.search(pat, value)

        if match:
            token = re.sub(r'\s+', '', match.group(0))

            if token not in found:
                found.append(token)

    return '|'.join(found[:2]) if found else ''


def normalize_age_condition(text):
    value = normalize(text)

    matches = re.findall(
        r'\b(2|3|4|5|6)\s*(?:yas|yasli)\b',
        value
    )

    if matches:
        return ','.join(
            sorted(set(matches), key=int)
        )

    if re.search(
        r'\b(3|4|5|6)\s*(?:ve|veya)\s*(yukari|buyuk)\b',
        value
    ):
        match = re.search(
            r'\b(3|4|5|6)\s*(?:ve|veya)\s*(?:yukari|buyuk)\b',
            value
        )

        return match.group(1) + '+'

    if re.search(r'\bher yas\b', value):
        return 'her-yas'

    return ''


def normalize_sex_condition(text):
    value = normalize(text)

    has_female = bool(re.search(r'disi|kisir?', value))
    has_male = bool(re.search(r'erkek|disi olmayan', value))

    if has_female and has_male:
        return 'karma'

    if has_female:
        return 'disi'

    if has_male:
        return 'erkek'

    return ''


def extract_race_sections(page):
    plain = clean_text(re.sub(r'<[^>]+>', ' ', page))
    plain = re.sub(r'\s+', ' ', plain)

    matches = list(
        re.finditer(
            r'(?:^|\b)(\d{1,2})\s*\.\s*(?:kosu|koşu)\b',
            plain,
            re.I
        )
    )

    sections = {}

    for i, match in enumerate(matches):
        start = match.start()

        if i + 1 < len(matches):
            end = matches[i + 1].start()
        else:
            end = min(len(plain), start + 1800)

        sections[int(match.group(1))] = plain[start:end]

    return sections


def extract_race_metadata(section, condition=None):
    text = normalize(section or '')
    condition = condition or {}

    class_name = normalize_race_class(text)
    age_condition = normalize_age_condition(text)
    sex_condition = normalize_sex_condition(text)

    distance = condition.get('distance')
    surface = condition.get('surface')

    return {
        'class': class_name,
        'age': age_condition,
        'sex_condition': sex_condition,
        'distance': distance,
        'surface': surface
    }


def horse_sex_from_text(text):
    value = normalize(text)

    if re.search(r'\b(dis|disi|d|f|filly|mare)\b', value):
        return 'disi'

    if re.search(r'\b(erk|e|c|colt|horse|gelding)\b', value):
        return 'erkek'

    return 'bilinmiyor'


def metadata_is_exact_match(today, past):
    required = (
        'class',
        'age',
        'distance',
        'surface'
    )

    for key in required:
        if not today.get(key) or not past.get(key):
            return False

        if today.get(key) != past.get(key):
            return False

    if today.get('sex_condition') != past.get('sex_condition'):
        return False

    return True


def parse_historical_winner(page):
    """Sonuc sayfasindaki birinciyi tablo satirindan ihtiyatli bicimde bulur."""

    tables = parse_tables(page)

    for table in tables:
        for row in table:
            cells = [
                clean_text(cell)
                for cell in row
            ]

            if len(cells) < 3:
                continue

            first = normalize(cells[0])

            if first not in ('1', '1.', '1 inci', '1. inci'):
                continue

            name = cells[1].strip()

            if (
                not name
                or len(name) < 2
                or re.search(r'at ismi|at adi', normalize(name))
            ):
                continue

            sex_source = ' '.join(cells[:5])

            return {
                'winner': name,
                'sex': horse_sex_from_text(sex_source)
            }

    return None


def fetch_historical_race(track_slug, race_number, dt):
    key = (
        track_slug,
        race_number,
        dt.isoformat()
    )

    if key in HISTORY_CACHE:
        return HISTORY_CACHE[key]

    url = (
        f'{BASE_URL}/sonuclar/'
        f'{make_date_slug(dt)}/'
        f'{track_slug}/'
        f'{race_number}-kosu'
    )

    try:
        page = fetch_page(url)

        sections = extract_race_sections(page)

        section = sections.get(
            race_number,
            clean_text(re.sub(r'<[^>]+>', ' ', page))[:1800]
        )

        plain = normalize(
            clean_text(re.sub(r'<[^>]+>', ' ', page))
        )

        distance_match = re.search(
            r'(\d{3,4})\s*m\s*(kum|cim|sentetik)',
            plain
        )

        condition = {}

        if distance_match:
            condition = {
                'distance': int(distance_match.group(1)),
                'surface': (
                    'sentetik'
                    if 'sent' in distance_match.group(2)
                    else 'cim'
                    if distance_match.group(2) == 'cim'
                    else 'kum'
                )
            }

        meta = extract_race_metadata(
            section + ' ' + plain[:1200],
            condition
        )

        winner = parse_historical_winner(page)

        result = {
            'metadata': meta,
            'winner': winner,
            'url': url
        }

        HISTORY_CACHE[key] = result
        return result

    except Exception:
        HISTORY_CACHE[key] = None
        return None


def analyze_five_year_history(
    track_slug,
    race_number,
    race_date,
    today_meta,
    horses
):
    stats = {
        'checked': HISTORY_YEARS,
        'matched_races': 0,
        'female_wins': 0,
        'male_wins': 0,
        'unknown_wins': 0,
        'female_rate': None,
        'male_rate': None,
        'details': []
    }

    for years_back in range(1, HISTORY_YEARS + 1):
        try:
            past_date = race_date.replace(
                year=race_date.year - years_back
            )

        except ValueError:
            past_date = race_date.replace(
                year=race_date.year - years_back,
                day=28
            )

        past = fetch_historical_race(
            track_slug,
            race_number,
            past_date
        )

        if not past or not past.get('winner'):
            continue

        if not metadata_is_exact_match(
            today_meta,
            past.get('metadata', {})
        ):
            continue

        stats['matched_races'] += 1

        sex = past['winner'].get(
            'sex',
            'bilinmiyor'
        )

        if sex == 'disi':
            stats['female_wins'] += 1

        elif sex == 'erkek':
            stats['male_wins'] += 1

        else:
            stats['unknown_wins'] += 1

        stats['details'].append({
            'year': past_date.year,
            'winner': past['winner']['winner'],
            'sex': sex
        })

    known = (
        stats['female_wins']
        + stats['male_wins']
    )

    if known:
        stats['female_rate'] = (
            stats['female_wins'] / known * 100
        )

        stats['male_rate'] = (
            stats['male_wins'] / known * 100
        )

    for horse in horses:
        sex = horse_sex_from_text(
            horse.get('age', '')
        )

        horse['sex_group'] = sex
        horse['history_stats'] = stats
        horse['history_score'] = None

        if (
            stats['matched_races'] >= HISTORY_MIN_MATCHES
            and known
        ):
            if sex == 'disi':
                horse['history_score'] = round(
                    stats['female_rate'],
                    1
                )

            elif sex == 'erkek':
                horse['history_score'] = round(
                    stats['male_rate'],
                    1
                )

    return stats


def analyze_track(track_name, slug, date_slug):
    url = f'{BASE_URL}/{slug}/{date_slug}'

    try:
        race_date = datetime.strptime(
            date_slug,
            '%d-%B-%Y'
        )

    except ValueError:
        month_lookup = {
            value: key
            for key, value in MONTH_SLUGS.items()
        }

        parts = date_slug.split('-')

        race_date = date(
            int(parts[2]),
            month_lookup[parts[1]],
            int(parts[0])
        )

    result = {
        'track': track_name,
        'status': 'error',
        'races': [],
        'url': url,
        'error': '',
        'diagnostics': {}
    }

    try:
        page = fetch_page(url)

        if page_says_no_program(page):
            result['status'] = 'no_program'
            return result

        races, diagnostics = parse_page_tables(
            page,
            url
        )

        conditions = extract_race_conditions(page)
        race_sections = extract_race_sections(page)

        result['diagnostics'] = diagnostics

        if not races:
            result['status'] = 'unreadable'
            result['error'] = (
                f"Tablo: {diagnostics['table_count']} | "
                f"Satir: {diagnostics['row_count']}"
            )

            return result

        for race_index, horses in enumerate(races):
            condition = (
                conditions[race_index]
                if race_index < len(conditions)
                else {
                    'distance': None,
                    'surface': None
                }
            )

            race_surface = condition['surface']
            race_distance = condition['distance']

            profile_jobs = []

            for horse in horses:
                profile_jobs.append((
                    horse,
                    race_surface,
                    race_distance
                ))

            with ThreadPoolExecutor(
                max_workers=PROFILE_WORKERS
            ) as executor:

                futures = [
                    executor.submit(
                        enrich_horse,
                        horse,
                        surface,
                        distance
                    )
                    for horse, surface, distance in profile_jobs
                ]

                for future in as_completed(futures):
                    try:
                        future.result()
                    except Exception:
                        pass

            section = race_sections.get(
                race_index + 1,
                ''
            )

            race_meta = extract_race_metadata(
                section,
                condition
            )

            history_stats = analyze_five_year_history(
                slug,
                race_index + 1,
                race_date,
                race_meta,
                horses
            )

            for horse in horses:
                horse['race_history_meta'] = race_meta

            calculate_race_scores(horses)

            for horse in horses:
                if (
                    horse.get('eligible')
                    and horse.get('history_score') is not None
                ):
                    base_score = horse['score']

                    horse['score_before_history'] = base_score

                    horse['score'] = round(
                        base_score * (1 - HISTORY_SCORE_WEIGHT)
                        + horse['history_score'] * HISTORY_SCORE_WEIGHT,
                        1
                    )

                    horse['history_applied'] = True

                else:
                    horse['history_applied'] = False

            horses.sort(
                key=lambda h: (
                    h['eligible'],
                    h['score'] if h['score'] is not None else -1
                ),
                reverse=True
            )

            if not result.get('history_summary'):
                result['history_summary'] = []

            result['history_summary'].append({
                'race_number': race_index + 1,
                **history_stats,
                'metadata': race_meta
            })

        result['status'] = 'ok'
        result['races'] = races
        result['conditions'] = conditions

        return result

    except requests.HTTPError as exc:
        status = (
            exc.response.status_code
            if exc.response is not None
            else 0
        )

        if status == 404:
            result['status'] = 'not_found'
            result['error'] = 'HTTP 404'

        else:
            result['status'] = 'error'
            result['error'] = f'HTTP {status}'

        return result

    except requests.RequestException as exc:
        result['status'] = 'error'
        result['error'] = str(exc)[:180]
        return result

    except Exception as exc:
        result['status'] = 'error'
        result['error'] = str(exc)[:180]
        return result


def gap_label(gap):
    if gap >= 10:
        return 'Belirgin puan farki'

    if gap >= 5:
        return 'Orta puan farki'

    if gap >= 2:
        return 'Yakin rakipler var'

    return 'Cok yakin puanlama'


def format_percent(value):
    if value is None:
        return 'Veri yok'

    return f'%{value:.1f}'


def format_jockey_stats(horse):
    stats = horse.get('jockey_stats')

    if not stats:
        return 'Jokey istatistigi: Veri yok'

    if stats.get('score') is None:
        return (
            f"Jokey istatistigi: {stats['races']} "
            f"gecmis kosu (guvenilir oran icin yetersiz)"
        )

    return (
        f"Jokey: {stats['races']} kosu | "
        f"{stats['wins']} birincilik | "
        f"Ilk 3: {stats['top3']} | "
        f"Kazanma: {format_percent(stats['win_rate'])} | "
        f"Ilk 3: {format_percent(stats['top3_rate'])}"
    )


def format_track_stats(horse):
    stats = horse.get('track_stats')

    if not stats:
        return 'Pist/mesafe uyumu: Veri yok'

    return (
        f"Pist/mesafe: {stats['match_type']} | "
        f"{stats['races']} kosu | "
        f"1.lik: {stats['wins']} | "
        f"Ilk 3: {stats['top3']} | "
        f"Kazanma: {format_percent(stats['win_rate'])}"
    )


def format_ranked_horse(horse, rank, leader_score):
    gap = round(
        leader_score - horse['score'],
        1
    )

    hp = (
        str(int(horse['hp']))
        if horse['hp'] is not None
        else 'Veri yok'
    )

    weight = (
        f"{horse['weight']:g}"
        if horse['weight'] is not None
        else '-'
    )

    return '\n'.join([
        f"{rank}) No {horse['number']} {horse['name']}",
        f"Puan: {horse['score']:.1f} | Liderden fark: {gap:.1f}",
        f"Jokey: {horse['jockey']}",
        f'HP: {hp} | Kilo: {weight}',
        f"Son 6: {horse['form'] or '-'}",
        format_jockey_stats(horse),
        format_track_stats(horse),
        f"Veri durumu: {horse['confidence']}"
    ])


def format_unranked_horse(horse):
    hp = (
        str(int(horse['hp']))
        if horse['hp'] is not None
        else 'Veri yok'
    )

    missing = (
        ', '.join(horse['missing'])
        if horse['missing']
        else 'Bilinmiyor'
    )

    return (
        f"No {horse['number']} {horse['name']} | "
        f"Jokey: {horse['jockey']} | "
        f"HP: {hp} | "
        f"Eksik veri: {missing}"
    )


def get_close_group(ranked):
    if not ranked:
        return []

    leader_score = ranked[0]['score']

    return [
        horse for horse in ranked
        if leader_score - horse['score'] <= CLOSE_GAP
    ]


ALTILI_BUDGET_TL = 100.0
ALTILI_MAX_COMBINATIONS = 100


def get_ranked_races(results):
    """Yalnizca puanlanabilir atlari bulunan kosulari duzgun sirayla getirir."""

    ranked_races = []

    for result in results:
        if result.get('status') != 'ok':
            continue

        for race_index, horses in enumerate(
            result.get('races', []),
            start=1
        ):
            ranked = sorted(
                [
                    horse for horse in horses
                    if horse.get('eligible')
                    and horse.get('score') is not None
                ],
                key=lambda horse: horse['score'],
                reverse=True
            )

            if len(ranked) >= 2:
                ranked_races.append({
                    'track': result['track'],
                    'race_number': race_index,
                    'horses': ranked
                })

    return ranked_races


def choose_six_leg_window(results):
    """
    Ayni hipodromdaki alti ardisik kosuyu arar.
    Birden fazla uygun program varsa puan ve veri kalitesi toplamı en
    yuksek olan pencereyi secer.
    """

    best_window = None
    best_value = None

    for result in results:
        if result.get('status') != 'ok':
            continue

        races = []

        for race_index, horses in enumerate(
            result.get('races', []),
            start=1
        ):
            ranked = sorted(
                [
                    horse for horse in horses
                    if horse.get('eligible')
                    and horse.get('score') is not None
                ],
                key=lambda horse: horse['score'],
                reverse=True
            )

            races.append({
                'track': result['track'],
                'race_number': race_index,
                'horses': ranked
            })

        if len(races) < 6:
            continue

        for start in range(0, len(races) - 5):
            window = races[start:start + 6]

            if any(len(race['horses']) < 2 for race in window):
                continue

            value = 0.0

            for race in window:
                top = race['horses'][0]
                second = race['horses'][1]

                gap = top['score'] - second['score']

                value += top['score'] * 0.7
                value += min(gap, 15.0) * 0.3
                value += min(len(race['horses']), 8) * 0.2

            if best_value is None or value > best_value:
                best_value = value
                best_window = window

    return best_window


def initial_leg_selections(race):
    ranked = race['horses']

    leader = ranked[0]['score']
    second = ranked[1]['score']

    gap = leader - second

    if len(ranked) == 2:
        count = 2

    elif gap >= 8.0:
        count = 1

    elif gap >= 4.0:
        count = 2

    else:
        count = 3

    return ranked[:count]


def build_altili_coupon(results):
    window = choose_six_leg_window(results)

    if not window:
        return None

    selections = [
        initial_leg_selections(race)
        for race in window
    ]

    def combination_count():
        total = 1

        for leg in selections:
            total *= len(leg)

        return total

    while combination_count() > ALTILI_MAX_COMBINATIONS:
        removable = []

        for index, leg in enumerate(selections):
            if len(leg) <= 1:
                continue

            ranked = window[index]['horses']
            weakest_selected = leg[-1]

            penalty = (
                ranked[0]['score']
                - weakest_selected['score']
            )

            removable.append((penalty, index))

        if not removable:
            break

        _, leg_index = max(
            removable,
            key=lambda item: item[0]
        )

        selections[leg_index].pop()

    combinations = combination_count()

    per_combination = (
        ALTILI_BUDGET_TL / combinations
        if combinations
        else 0
    )

    return {
        'track': window[0]['track'],
        'first_race': window[0]['race_number'],
        'last_race': window[-1]['race_number'],
        'races': window,
        'selections': selections,
        'combinations': combinations,
        'budget': ALTILI_BUDGET_TL,
        'per_combination': per_combination
    }


def choose_ordered_double(results):
    """
    En güçlü görünen sıralı ikiliyi, puan lideri + ikinci at şeklinde seçer.
    Üçüncü at alternatif olarak belirtilir.
    """

    ranked_races = get_ranked_races(results)

    best = None
    best_value = None

    for race in ranked_races:
        horses = race['horses']

        if len(horses) < 2:
            continue

        first = horses[0]
        second = horses[1]

        gap = first['score'] - second['score']

        confidence_bonus = {
            'Tam veri': 5.0,
            'Iyi veri': 3.0,
            'Orta veri': 1.5,
            'Sinirli veri': 0.0
        }.get(first.get('confidence'), 0.0)

        value = (
            first['score'] * 0.45
            + second['score'] * 0.35
            + min(gap, 15.0) * 0.7
            + confidence_bonus
        )

        if best_value is None or value > best_value:
            best_value = value

            best = {
                'track': race['track'],
                'race_number': race['race_number'],
                'first': first,
                'second': second,
                'alternative': (
                    horses[2]
                    if len(horses) >= 3
                    else None
                ),
                'gap': gap
            }

    return best


def append_betting_examples(lines, results):
    lines.extend([
        '',
        'ORNEK ALTILI GANYAN KUPONU',
        'Toplam ornek butce: 100 TL',
        'Bu bolum yalnizca puanlamaya dayali ornek kombinasyon dagilimidir.'
    ])

    coupon = build_altili_coupon(results)

    if coupon:
        lines.append(
            f"Program: {coupon['track']} | "
            f"{coupon['first_race']}-{coupon['last_race']}. kosular"
        )

        for index, (race, selected) in enumerate(
            zip(coupon['races'], coupon['selections']),
            start=1
        ):
            horse_text = ' - '.join(
                f"{horse['number']} {horse['name']} ({horse['score']:.1f})"
                for horse in selected
            )

            lines.append(
                f"{index}. Ayak / {race['race_number']}. Kosu: {horse_text}"
            )

        lines.extend([
            f"Toplam kombinasyon: {coupon['combinations']}",
            f"100 TL butcenin kombinasyon basina teorik dagilimi: {coupon['per_combination']:.2f} TL",
            'Not: Bu dagilim resmi bahis birim fiyati veya oynanabilir kupon fiyati iddiasi degildir; yalnizca 100 TL ornek butcenin matematiksel paylastirilmasidir.'
        ])

    else:
        lines.append(
            'Altılı kuponu olusturulamadi: Ayni hipodromda en az alti ardisik ve puanlamaya uygun kosu bulunamadi.'
        )

    lines.extend([
        '',
        'EN GUCLU SIRALI IKILI TAHMINI'
    ])

    ordered = choose_ordered_double(results)

    if ordered:
        first = ordered['first']
        second = ordered['second']

        lines.append(
            f"{ordered['track']} | {ordered['race_number']}. Kosu"
        )

        lines.append(
            f"1. {first['number']} {first['name']} ({first['score']:.1f} puan)"
        )

        lines.append(
            f"2. {second['number']} {second['name']} ({second['score']:.1f} puan)"
        )

        if ordered['alternative']:
            alt = ordered['alternative']

            lines.append(
                f"Alternatif at: {alt['number']} {alt['name']} ({alt['score']:.1f} puan)"
            )

        else:
            lines.append(
                'Alternatif at: Yeterli ucuncu sirali at bulunamadi.'
            )

        lines.append(
            f"Ilk iki at arasindaki puan farki: {ordered['gap']:.1f}"
        )

    else:
        lines.append(
            'Sıralı İkili tahmini üretilemedi: En az iki puanlı at bulunan uygun koşu yok.'
        )

    lines.extend([
        'Sıralı İkili için tutar belirtilmez; seçim kullanıcıya aittir.',
        'Bu tahminler kesin sonuç veya kazanç garantisi değildir. Gerçek bahis işlemi yapılmaz.',
        ''
    ])


def build_report(results, date_label):
    lines = [
        f'TJK AT YARISI ANALIZI v{VERSION}',
        f'Tarih: {date_label}',
        'Veri: Program/profil ve arsivlenmis sonuc sayfalari (tjkbulten.com)',
        'Gecmis karsilastirma: Son 5 yilin ayni takvim gunu + ayni hipodrom + ayni kosu numarasi; kosul/pist/mesafe/yas ve cinsiyet ayri eslestirilir.',
        'Puanlar kazanma olasiligi degildir.',
        'Gercek bahis islemi yapilmaz.',
        'Temel puanlama: Form %35 | HP %20 | Jokey %15 | Pist/Mesafe %20 | Kilo %10; tarihsel veri varsa ek agirlik %15.',
        'Eksik istatistiklerin agirligi mevcut kriterlere dagitilir.',
        'Form veya HP eksikse at puan siralamasina girmez.',
        f'Siralanan atlarda ilk {TOP_HORSES} gosterilir.',
        f'Lidere {CLOSE_GAP:.1f} puan yakin atlar yakin aday grubudur.',
        '--------------------------',
        ''
    ]

    program_tracks = 0
    no_program_tracks = 0
    missing_tracks = 0
    unreadable_tracks = 0
    error_tracks = 0

    total_races = 0
    total_horses = 0
    ranked_horses = 0
    unranked_horses = 0

    close_group_count = 0
    jockey_data_count = 0
    track_data_count = 0
    horse_profile_count = 0

    for result in results:
        track = result['track']
        status = result['status']

        if status == 'no_program':
            no_program_tracks += 1

            lines.extend([
                f'{track}: Program olmadigi sayfada acikca belirtiliyor.',
                ''
            ])

            continue

        if status == 'not_found':
            missing_tracks += 1

            lines.extend([
                f'{track}: Sayfa bulunamadi (HTTP 404). Program durumu kesin degil.',
                ''
            ])

            continue

        if status == 'unreadable':
            unreadable_tracks += 1

            lines.extend([
                f'{track}: Sayfa bulundu ancak veri okunamadi.',
                result.get('error', ''),
                ''
            ])

            continue

        if status == 'error':
            error_tracks += 1

            lines.extend([
                f"{track}: Erisim hatasi - {result.get('error', 'Bilinmeyen hata')}",
                ''
            ])

            continue

        if status != 'ok':
            continue

        program_tracks += 1

        lines.extend([
            track.upper(),
            ''
        ])

        conditions = result.get('conditions', [])

        for race_index, horses in enumerate(
            result['races'],
            start=1
        ):
            total_races += 1
            total_horses += len(horses)

            condition = (
                conditions[race_index - 1]
                if race_index - 1 < len(conditions)
                else {}
            )

            distance = condition.get('distance')
            surface = condition.get('surface')

            ranked = [
                horse for horse in horses
                if horse['eligible']
            ]

            unranked = [
                horse for horse in horses
                if not horse['eligible']
            ]

            ranked_horses += len(ranked)
            unranked_horses += len(unranked)

            for horse in horses:
                if (
                    horse.get('jockey_stats')
                    and horse['jockey_stats'].get('score') is not None
                ):
                    jockey_data_count += 1

                if horse.get('track_stats'):
                    track_data_count += 1

                if horse.get('horse_history'):
                    horse_profile_count += 1

            race_title = (
                f'{race_index}. Kosu | {len(horses)} at'
            )

            if distance and surface:
                race_title += (
                    f' | {distance} m {surface.upper()}'
                )

            else:
                race_title += ' | Pist/mesafe bilgisi yok'

            lines.append(race_title)

            history_rows = result.get('history_summary', [])

            race_history = next(
                (
                    item for item in history_rows
                    if item.get('race_number') == race_index
                ),
                None
            )

            if race_history:
                lines.append(
                    f"Son 5 yil ayni kosu eslesmesi: {race_history.get('matched_races', 0)} | "
                    f"Dişi kazanan: {race_history.get('female_wins', 0)} | "
                    f"Erkek kazanan: {race_history.get('male_wins', 0)}"
                )

                if race_history.get('matched_races', 0) == 0:
                    lines.append(
                        'Tarihsel kosul eslesmesi bulunamadi; gecmis kosu puani uygulanmadi.'
                    )

            lines.append(
                f'Puan siralamasina uygun: {len(ranked)} | Eksik verili: {len(unranked)}'
            )

            close_group = get_close_group(ranked)
            close_group_count += len(close_group)

            if ranked:
                leader_score = ranked[0]['score']

                if len(ranked) >= 2:
                    gap = round(
                        ranked[0]['score'] - ranked[1]['score'],
                        1
                    )

                    lines.append(
                        f'1.-2. puan farki: {gap:.1f} | {gap_label(gap)}'
                    )

                for rank, horse in enumerate(
                    ranked[:TOP_HORSES],
                    start=1
                ):
                    lines.append('')
                    lines.append(
                        format_ranked_horse(
                            horse,
                            rank,
                            leader_score
                        )
                    )

                    if horse.get('sex_group') in ('disi', 'erkek'):
                        lines.append(
                            'Cinsiyet grubu: '
                            + (
                                'Dişi'
                                if horse['sex_group'] == 'disi'
                                else 'Erkek'
                            )
                        )

                    if horse.get('history_applied'):
                        lines.append(
                            f"Ayni kosu 5 yil cinsiyet istatistigi puani: {horse['history_score']:.1f}/100"
                        )

                if len(close_group) >= 2:
                    lines.extend([
                        '',
                        'YAKIN ADAY GRUBU'
                    ])

                    for horse in close_group:
                        difference = round(
                            leader_score - horse['score'],
                            1
                        )

                        lines.append(
                            f"No {horse['number']} {horse['name']} "
                            f"({horse['score']:.1f} puan, liderden {difference:.1f} puan geride)"
                        )

                elif len(close_group) == 1:
                    lines.extend([
                        '',
                        'Yakin aday grubu olusmadi; lider tek basina bu esigi karsiliyor.'
                    ])

            else:
                lines.append(
                    'Bu kosuda puan siralamasina uygun at bulunamadi.'
                )

            if unranked:
                lines.extend([
                    '',
                    'EKSIK VERILI ATLAR - PUAN SIRALAMASINA ALINMADI'
                ])

                for horse in unranked:
                    lines.append(
                        format_unranked_horse(horse)
                    )

            lines.append('')

        lines.extend([
            '--------------------------',
            ''
        ])

    append_betting_examples(lines, results)

    lines.extend([
        'OZET',
        f'Program bulunan hipodrom: {program_tracks}',
        f'Program olmadigi acikca belirtilen: {no_program_tracks}',
        f'Sayfasi bulunamayan: {missing_tracks}',
        f'Verisi okunamayan: {unreadable_tracks}',
        f'Erisim hatasi: {error_tracks}',
        f'Analiz edilen kosu: {total_races}',
        f'Analiz edilen at: {total_horses}',
        f'Puan siralamasina giren at: {ranked_horses}',
        f'Eksik veri nedeniyle siralanmayan at: {unranked_horses}',
        f'Jokey istatistigi kullanilabilen at kaydi: {jockey_data_count}',
        f'Pist/mesafe istatistigi kullanilabilen at kaydi: {track_data_count}',
        f'At profili okunabilen kayit: {horse_profile_count}',
        f'Yakin aday grubundaki at sayisi: {close_group_count}',
        '',
        'Not: Jokey istatistigi son 30 okunabilen gecmis kosuya dayanir.',
        'Tarihsel arsiv eslesmesi yalnizca kosu sartlari kesin okunabildiginde kullanilir; eksik/eslesmeyen veri puana katilmaz.',
        'Cinsiyet gruplari ayri tutulur; dişi ve erkek kazanan istatistikleri birbirine aktarilmaz.',
        'Pist/mesafe uyumu ayni pist ve yakin mesafe gecmisine oncelik verir.',
        'Yeterli gecmis veri yoksa ilgili kriter puanlamaya alinmaz.',
        'Puanlar kazanma olasiligi veya kazanc garantisi degildir.',
        'Yakin aday grubu kesin sonuc veya bahis tavsiyesi degildir.',
        'Sistem gercek bahis islemi yapmaz.'
    ])

    return '\n'.join(lines)


def split_message(message, limit=3800):
    chunks = []
    current = ''

    for line in message.splitlines():
        candidate = current + line + '\n'

        if len(candidate) > limit and current:
            chunks.append(current.rstrip())
            current = line + '\n'

        else:
            current = candidate

    if current.strip():
        chunks.append(current.rstrip())

    return chunks


def send_telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print('Telegram bilgileri eksik. Rapor konsola yazildi.')
        return False

    url = (
        f'https://api.telegram.org/bot'
        f'{TELEGRAM_TOKEN}/sendMessage'
    )

    for chunk in split_message(message):
        payload = {
            'chat_id': TELEGRAM_CHAT_ID,
            'text': chunk,
            'disable_web_page_preview': True
        }

        try:
            response = requests.post(
                url,
                json=payload,
                timeout=25
            )

            response.raise_for_status()
            result = response.json()

            if not result.get('ok'):
                print('Telegram API hatasi:', result)
                return False

        except Exception as exc:
            print('Telegram gonderim hatasi:', exc)
            return False

        time.sleep(1)

    return True


def save_state(results, date_label):
    state = {
        'version': VERSION,
        'date': date_label,
        'updated_at': datetime.now(
            ZoneInfo('Europe/Istanbul')
        ).isoformat(),
        'tracks': []
    }

    for result in results:
        track_data = {
            'track': result['track'],
            'status': result['status'],
            'races': [],
            'diagnostics': result.get('diagnostics', {})
        }

        for race_index, horses in enumerate(
            result.get('races', []),
            start=1
        ):
            race_data = {
                'race': race_index,
                'horses': []
            }

            ranked = [
                horse for horse in horses
                if horse['eligible']
            ]

            close_group = get_close_group(ranked)

            close_numbers = {
                horse['number']
                for horse in close_group
            }

            for horse in horses:
                race_data['horses'].append({
                    'number': horse['number'],
                    'name': horse['name'],
                    'jockey': horse['jockey'],
                    'score': horse['score'],
                    'eligible': horse['eligible'],
                    'close_group': horse['number'] in close_numbers,
                    'hp': horse['hp'],
                    'weight': horse['weight'],
                    'form': horse['form'],
                    'confidence': horse['confidence'],
                    'missing': horse['missing'],
                    'jockey_stats': horse.get('jockey_stats'),
                    'track_stats': horse.get('track_stats'),
                    'form_score': horse.get('form_score'),
                    'hp_score': horse.get('hp_score'),
                    'weight_score': horse.get('weight_score')
                })

            track_data['races'].append(race_data)

        state['tracks'].append(track_data)

    temp_file = STATE_FILE + '.tmp'

    with open(temp_file, 'w', encoding='utf-8') as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temp_file, STATE_FILE)


def main():
    date_slug, date_label = get_race_date()

    print('TJK ANALIZ v' + VERSION)
    print('Tarih:', date_label)
    print('Hipodrom sayisi:', len(TRACKS))
    print('Veri kaynagi:', BASE_URL)
    print('Jokey ve at profilleri okunacak.')
    print('Maksimum profil istegi:', MAX_PROFILE_REQUESTS)

    results = []

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = {}

        for track_name, slug in TRACKS.items():
            future = executor.submit(
                analyze_track,
                track_name,
                slug,
                date_slug
            )

            futures[future] = track_name

        for future in as_completed(futures):
            track_name = futures[future]

            try:
                result = future.result()

            except Exception as exc:
                result = {
                    'track': track_name,
                    'status': 'error',
                    'races': [],
                    'error': str(exc)[:180],
                    'diagnostics': {}
                }

            results.append(result)

            diagnostics = result.get(
                'diagnostics',
                {}
            )

            print(
                track_name,
                '| Durum:',
                result['status'],
                '| Tablo:',
                diagnostics.get('table_count', 0),
                '| Satir:',
                diagnostics.get('row_count', 0),
                '| Kosu:',
                len(result.get('races', [])),
                '| At:',
                sum(
                    len(race)
                    for race in result.get('races', [])
                )
            )

    order = list(TRACKS.keys())

    results.sort(
        key=lambda item: order.index(item['track'])
    )

    report = build_report(
        results,
        date_label
    )

    print('\n' + report)

    print(
        '\nToplam profil istegi:',
        PROFILE_REQUEST_COUNT
    )

    print(
        'Onbellekteki profil:',
        len(PROFILE_CACHE)
    )

    try:
        save_state(
            results,
            date_label
        )

        print(
            '\nDurum dosyasi kaydedildi:',
            STATE_FILE
        )

    except Exception as exc:
        print(
            'Durum kaydi hatasi:',
            exc
        )

    sent = send_telegram(report)

    if sent:
        print('Telegram raporu gonderildi.')

    else:
        print('Telegram raporu gonderilemedi.')


if __name__ == '__main__':
    main()
