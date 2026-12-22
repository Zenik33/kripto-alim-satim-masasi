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

# =========================================================
# TJK AT YARISI ANALIZI v5.1
# SON 5 YIL ARSIV KARSILASTIRMASI
# AYNI HIPODROM + AYNI KOSU NO + KOSUL + PIST/MESAFE
# DISI VE ERKEK ISTATISTIKLERI AYRI
# GERCEK BAHIS ISLEMI YAPMAZ
# =========================================================

VERSION = '5.1'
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

MAX_PROFILE_REQUESTS = 500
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
    jockey = get_jockey_name(jockey_cell)

    if not name:
        return None

    weight = parse_number(get_cell_text(row, columns['weight']))
    age = get_cell_text(row, columns.get('age'))
    form = get_cell_text(row, columns['form'])

    hp_text = get_cell_text(row, columns.get('hp'))
    hp = parse_number(hp_text)

    # Standart TJK program tablosunda Hnd/HP sutunu 10. hucredir.
    # Sutun basligi eslesmezse yalnizca bu sabit Hnd hucre konumu kullanilir.
    # KGS degeri kesinlikle HP yerine kullanilmaz.
    if hp is None and len(row) >= 11:
        fallback_hp_text = get_cell_text(row, 10)
        fallback_hp = parse_number(fallback_hp_text)

        if fallback_hp is not None and 0 <= fallback_hp <= 200:
            hp = fallback_hp

    if hp is not None and not (0 <= hp <= 200):
        hp = None

    start = get_cell_text(row, columns.get('start'))
    kgs = get_cell_text(row, columns.get('kgs'))
    agf = parse_number(get_cell_text(row, columns.get('agf')))
    points = parse_number(get_cell_text(row, columns.get('points')))

    horse_url = get_profile_url(name_cell, base_url)
    jockey_url = get_profile_url(jockey_cell, base_url)

    return {
        'number': number,
        'name': name,
        'age': age,
        'weight': weight,
        'jockey': jockey,
        'form': form,
        'hp': hp,
        'hp_raw': hp_text,
        'start': start,
        'kgs': kgs,
        'agf': agf,
        'points': points,
        'horse_url': horse_url,
        'jockey_url': jockey_url
    }


def detect_surface(distance_text):
    value = normalize(distance_text)

    if any(x in value for x in ['sentetik', 'sent', 'sen']):
        return 'sentetik'

    if any(x in value for x in ['cim', 'grass']):
        return 'cim'

    if any(x in value for x in ['kum', 'dirt']):
        return 'kum'

    compact = re.sub(r'\s+', '', value)

    if re.search(r'\d+sen$', compact):
        return 'sentetik'

    if re.search(r'\d+c$', compact):
        return 'cim'

    if re.search(r'\d+k$', compact):
        return 'kum'

    return None


def extract_distance(value):
    value = clean_text(value)
    match = re.search(r'(\d{3,4})', value)

    if not match:
        return None

    distance = safe_int(match.group(1))

    if distance is None or distance < 600 or distance > 5000:
        return None

    return distance


def extract_history_records(tables):
    records = []

    for table in tables:
        if not table:
            continue

        headers = [normalize(cell.get('text', '')) for cell in table[0]]

        date_idx = find_column(headers, ['tarih'])
        city_idx = find_column(headers, ['shr', 'sehir', 'hipodrom'])
        distance_idx = find_column(headers, ['msf', 'pst', 'pist', 'mesafe'])
        result_idx = find_column(headers, ['drce', 'derece'])
        rank_idx = find_column(headers, ['s', 'sira', 'sonuc'])
        jockey_idx = find_column(headers, ['jokey'])

        if date_idx is None or distance_idx is None:
            continue

        for row in table[1:]:
            if len(row) <= max(date_idx, distance_idx):
                continue

            date_text = get_cell_text(row, date_idx)
            distance_text = get_cell_text(row, distance_idx)

            race_date = parse_date(date_text)
            distance = extract_distance(distance_text)
            surface = detect_surface(distance_text)

            if not race_date or not distance:
                continue

            city = get_cell_text(row, city_idx) if city_idx is not None else ''
            result = get_cell_text(row, result_idx) if result_idx is not None else ''
            rank = get_cell_text(row, rank_idx) if rank_idx is not None else ''
            jockey = get_cell_text(row, jockey_idx) if jockey_idx is not None else ''

            records.append({
                'date': race_date,
                'city': city,
                'distance': distance,
                'surface': surface,
                'result': result,
                'rank': rank,
                'jockey': jockey
            })

    return records


def extract_jockey_records(tables):
    records = []

    for table in tables:
        if not table:
            continue

        headers = [normalize(cell.get('text', '')) for cell in table[0]]

        date_idx = find_column(headers, ['tarih'])
        city_idx = find_column(headers, ['hipodrom', 'sehir', 'shr'])
        horse_idx = find_column(headers, ['at'])
        surface_idx = find_column(headers, ['pist'])
        result_idx = find_column(headers, ['sonuc', 'sira', 'derece'])

        if date_idx is None or result_idx is None:
            continue

        for row in table[1:]:
            if len(row) <= max(date_idx, result_idx):
                continue

            date_text = get_cell_text(row, date_idx)
            race_date = parse_date(date_text)

            if not race_date:
                continue

            city = get_cell_text(row, city_idx) if city_idx is not None else ''
            horse = get_cell_text(row, horse_idx) if horse_idx is not None else ''
            surface = get_cell_text(row, surface_idx) if surface_idx is not None else ''
            result = get_cell_text(row, result_idx) if result_idx is not None else ''

            rank = parse_number(result)

            records.append({
                'date': race_date,
                'city': city,
                'horse': horse,
                'surface': surface,
                'result': rank,
                'result_text': result
            })

    return records


def parse_date(value):
    value = clean_text(value)

    patterns = [
        '%d.%m.%Y',
        '%d/%m/%Y',
        '%Y-%m-%d',
        '%d-%m-%Y'
    ]

    for pattern in patterns:
        try:
            return datetime.strptime(value[:10], pattern).date()
        except Exception:
            pass

    return None


def get_profile_page(url):
    global PROFILE_REQUEST_COUNT

    if not url:
        return ''

    with PROFILE_LOCK:
        if url in PROFILE_CACHE:
            return PROFILE_CACHE[url]

        if PROFILE_REQUEST_COUNT >= MAX_PROFILE_REQUESTS:
            return ''

        PROFILE_REQUEST_COUNT += 1

    try:
        page = fetch_page(url)

        with PROFILE_LOCK:
            PROFILE_CACHE[url] = page

        return page

    except Exception:
        return ''


def extract_profile_tables(url):
    page = get_profile_page(url)

    if not page:
        return []

    return parse_tables(page)


def get_age_group(age_text):
    value = normalize(age_text)

    match = re.search(r'(\d+)', value)

    if not match:
        return None

    return safe_int(match.group(1))


def get_sex_group(name, age_text='', profile_page=''):
    text = normalize(' '.join([
        clean_text(name),
        clean_text(age_text),
        clean_text(profile_page[:1500])
    ]))

    if any(word in text for word in ['disi', 'kismet', 'filly', 'mare']):
        return 'disi'

    if any(word in text for word in ['erkek', 'aygir', 'horse', 'colt', 'stallion']):
        return 'erkek'

    return None


def calculate_jockey_stats(records):
    if not records:
        return None

    usable = [
        record for record in records
        if record.get('result') is not None
    ]

    if not usable:
        return None

    usable = usable[:30]

    wins = sum(1 for record in usable if record['result'] == 1)
    places = sum(1 for record in usable if record['result'] in (1, 2, 3))

    total = len(usable)

    win_rate = wins / total * 100
    place_rate = places / total * 100

    score = min(
        100,
        win_rate * 2.5 + place_rate * 0.65
    )

    return {
        'races': total,
        'wins': wins,
        'places': places,
        'win_rate': round(win_rate, 1),
        'place_rate': round(place_rate, 1),
        'score': round(score, 1)
    }


def calculate_track_stats(records, city, surface, distance):
    if not records:
        return None

    city_norm = normalize(city)
    surface_norm = normalize(surface or '')

    matched = []

    for record in records:
        record_city = normalize(record.get('city', ''))
        record_surface = normalize(record.get('surface', ''))

        if city_norm and record_city and city_norm not in record_city and record_city not in city_norm:
            continue

        if surface_norm and record_surface and surface_norm not in record_surface:
            continue

        record_distance = record.get('distance')

        if distance and record_distance:
            if abs(record_distance - distance) > 200:
                continue

        matched.append(record)

    if len(matched) < MIN_TRACK_RACES:
        return None

    wins = sum(
        1 for record in matched
        if safe_int(record.get('rank')) == 1
    )

    places = sum(
        1 for record in matched
        if safe_int(record.get('rank')) in (1, 2, 3)
    )

    total = len(matched)

    win_rate = wins / total * 100
    place_rate = places / total * 100

    score = min(
        100,
        win_rate * 2.5 + place_rate * 0.65
    )

    return {
        'races': total,
        'wins': wins,
        'places': places,
        'win_rate': round(win_rate, 1),
        'place_rate': round(place_rate, 1),
        'score': round(score, 1)
    }


def get_form_score(form):
    value = normalize(form)

    if not value or value in ('-', 'yok', 'veri yok'):
        return None

    digits = re.findall(r'\d+', value)

    if not digits:
        return None

    results = []

    for digit in digits[:6]:
        rank = safe_int(digit)

        if rank is None:
            continue

        if rank == 1:
            results.append(100)
        elif rank == 2:
            results.append(85)
        elif rank == 3:
            results.append(75)
        elif rank == 4:
            results.append(65)
        elif rank == 5:
            results.append(55)
        elif rank == 6:
            results.append(45)
        elif rank <= 10:
            results.append(30)
        else:
            results.append(15)

    if not results:
        return None

    weights = list(range(len(results), 0, -1))
    total_weight = sum(weights)

    return round(
        sum(score * weight for score, weight in zip(results, weights)) / total_weight,
        1
    )


def get_hp_score(hp):
    if hp is None:
        return None

    return round(max(0, min(100, hp / 120 * 100)), 1)


def get_weight_score(weight, horses):
    weights = [
        horse.get('weight')
        for horse in horses
        if horse.get('weight') is not None
    ]

    if weight is None or not weights:
        return None

    minimum = min(weights)
    maximum = max(weights)

    if maximum == minimum:
        return 50.0

    score = 100 - ((weight - minimum) / (maximum - minimum) * 100)

    return round(max(0, min(100, score)), 1)


def get_close_group(ranked):
    if not ranked:
        return []

    leader = ranked[0]['score']

    return [
        horse for horse in ranked
        if leader - horse['score'] <= CLOSE_GAP
    ]


def gap_label(gap):
    if gap <= 1:
        return 'Cok yakin'
    if gap <= 3:
        return 'Yakin'
    if gap <= 7:
        return 'Belirgin fark'
    return 'Acik fark'


def get_race_conditions(page, tables):
    conditions = []

    for table in tables:
        for row in table:
            row_text = ' '.join(cell.get('text', '') for cell in row)
            normalized = normalize(row_text)

            distance = extract_distance(row_text)
            surface = detect_surface(row_text)

            if distance and surface:
                conditions.append({
                    'distance': distance,
                    'surface': surface,
                    'raw': row_text
                })

    return conditions


def parse_race_tables(page, base_url):
    tables = parse_tables(page)
    races = []
    conditions = []

    for table in tables:
        if len(table) < 2:
            continue

        columns = None
        header_index = None

        for index, row in enumerate(table[:5]):
            candidate = get_column_map(row)

            if candidate:
                columns = candidate
                header_index = index
                break

        if not columns:
            continue

        horses = []

        for row in table[header_index + 1:]:
            horse = parse_horse_row(row, columns, base_url)

            if horse:
                horses.append(horse)

        if horses:
            horses.sort(key=lambda item: item['number'])

            if len(horses) >= 2:
                races.append(horses)

                table_text = ' '.join(
                    cell.get('text', '')
                    for row in table[:header_index + 1]
                    for cell in row
                )

                distance = extract_distance(table_text)
                surface = detect_surface(table_text)

                conditions.append({
                    'distance': distance,
                    'surface': surface
                })

    return races, conditions, tables


def page_says_no_program(page):
    value = normalize(re.sub(r'<[^>]+>', ' ', page))

    if 'program bulunamadi' in value:
        return True

    if 'bugun yaris yok' in value:
        return True

    # "Bugün Bursa Osmangazi Hipodromu'nda yarış yok" gibi
    # hipodrom adinin araya girdigi ifadeleri de yakalar.
    if re.search(r'bugun.{0,180}yaris yok', value):
        return True

    if re.search(r'yaris programi.{0,100}bulunmuyor', value):
        return True

    if re.search(r'program.{0,100}mevcut degil', value):
        return True

    return False


def get_program_url(track_slug, date_slug):
    return f'{BASE_URL}/{track_slug}/{date_slug}'


def get_historical_url(track_slug, date_slug):
    return f'{BASE_URL}/{track_slug}/{date_slug}'


def parse_historical_race_conditions(page):
    tables = parse_tables(page)
    races = []

    for table in tables:
        if len(table) < 2:
            continue

        headers = [normalize(cell.get('text', '')) for cell in table[0]]

        number_idx = find_column(headers, ['kosu', 'kosu no', 'no'])
        condition_idx = find_column(headers, ['kosu turu', 'sinif', 'sart'])
        distance_idx = find_column(headers, ['mesafe', 'msf', 'pist'])
        age_idx = find_column(headers, ['yas'])
        sex_idx = find_column(headers, ['cinsiyet', 'cins'])

        for row in table[1:]:
            if number_idx is None or len(row) <= number_idx:
                continue

            race_number = safe_int(get_cell_text(row, number_idx))

            if race_number is None:
                continue

            condition = get_cell_text(row, condition_idx) if condition_idx is not None else ''
            distance_text = get_cell_text(row, distance_idx) if distance_idx is not None else ''
            age_text = get_cell_text(row, age_idx) if age_idx is not None else ''
            sex_text = get_cell_text(row, sex_idx) if sex_idx is not None else ''

            races.append({
                'race_number': race_number,
                'condition': condition,
                'distance': extract_distance(distance_text),
                'surface': detect_surface(distance_text),
                'age': age_text,
                'sex': sex_text
            })

    return races


def match_race_conditions(current, historical):
    if not current or not historical:
        return False

    current_condition = normalize(current.get('condition', ''))
    historical_condition = normalize(historical.get('condition', ''))

    if current_condition and historical_condition:
        if current_condition != historical_condition:
            return False

    current_distance = current.get('distance')
    historical_distance = historical.get('distance')

    if current_distance and historical_distance:
        if current_distance != historical_distance:
            return False

    current_surface = normalize(current.get('surface') or '')
    historical_surface = normalize(historical.get('surface') or '')

    if current_surface and historical_surface:
        if current_surface != historical_surface:
            return False

    current_age = normalize(current.get('age', ''))
    historical_age = normalize(historical.get('age', ''))

    if current_age and historical_age and current_age != historical_age:
        return False

    return True


def get_historical_results(track_slug, date_slug):
    cache_key = f'{track_slug}|{date_slug}'

    if cache_key in HISTORY_CACHE:
        return HISTORY_CACHE[cache_key]

    try:
        url = get_historical_url(track_slug, date_slug)
        page = fetch_page(url)
        tables = parse_tables(page)
        HISTORY_CACHE[cache_key] = tables
        return tables

    except Exception:
        HISTORY_CACHE[cache_key] = []
        return []


def get_horse_history_stats(records, city, distance, surface, sex_group):
    if not records:
        return None

    city_norm = normalize(city)
    surface_norm = normalize(surface or '')

    matched = []

    for record in records:
        record_city = normalize(record.get('city', ''))

        if city_norm and record_city:
            if city_norm not in record_city and record_city not in city_norm:
                continue

        if distance and record.get('distance'):
            if record['distance'] != distance:
                continue

        if surface_norm and record.get('surface'):
            if surface_norm != normalize(record['surface']):
                continue

        record_sex = record.get('sex_group')

        if sex_group and record_sex and record_sex != sex_group:
            continue

        matched.append(record)

    if not matched:
        return None

    wins = sum(
        1 for record in matched
        if safe_int(record.get('rank')) == 1
    )

    places = sum(
        1 for record in matched
        if safe_int(record.get('rank')) in (1, 2, 3)
    )

    total = len(matched)

    return {
        'races': total,
        'wins': wins,
        'places': places,
        'win_rate': round(wins / total * 100, 1),
        'place_rate': round(places / total * 100, 1)
    }


def get_history_score(stats):
    if not stats:
        return None

    win_rate = stats.get('win_rate', 0)
    place_rate = stats.get('place_rate', 0)

    score = win_rate * 2.5 + place_rate * 0.65

    return round(max(0, min(100, score)), 1)


def enrich_horse(horse, city, distance, surface, all_horses):
    horse_tables = extract_profile_tables(horse.get('horse_url'))
    jockey_tables = extract_profile_tables(horse.get('jockey_url'))

    horse_page = get_profile_page(horse.get('horse_url')) if horse.get('horse_url') else ''
    jockey_records = extract_jockey_records(jockey_tables)
    horse_history = extract_history_records(horse_tables)

    sex_group = get_sex_group(
        horse.get('name', ''),
        horse.get('age', ''),
        horse_page
    )

    jockey_stats = calculate_jockey_stats(jockey_records)

    track_stats = calculate_track_stats(
        horse_history,
        city,
        surface,
        distance
    )

    horse['sex_group'] = sex_group
    horse['jockey_stats'] = jockey_stats
    horse['track_stats'] = track_stats
    horse['horse_history'] = horse_history

    return horse


def calculate_horse_score(horse, horses):
    form_score = get_form_score(horse.get('form'))
    hp_score = get_hp_score(horse.get('hp'))
    weight_score = get_weight_score(horse.get('weight'), horses)

    jockey_score = None
    if horse.get('jockey_stats'):
        jockey_score = horse['jockey_stats'].get('score')

    track_score = None
    if horse.get('track_stats'):
        track_score = horse['track_stats'].get('score')

    history_score = None
    history_stats = horse.get('history_stats')

    if history_stats:
        history_score = get_history_score(history_stats)

    components = [
        (form_score, 0.35),
        (hp_score, 0.20),
        (jockey_score, 0.15),
        (track_score, 0.20),
        (weight_score, 0.10)
    ]

    if history_score is not None:
        components.append((history_score, HISTORY_SCORE_WEIGHT))

    available = [
        (score, weight)
        for score, weight in components
        if score is not None
    ]

    required = [
        form_score,
        hp_score
    ]

    if any(value is None for value in required):
        horse['eligible'] = False
        horse['score'] = None
        horse['missing'] = [
            name for name, value in [
                ('Form', form_score),
                ('HP', hp_score)
            ] if value is None
        ]
        return horse

    if not available:
        horse['eligible'] = False
        horse['score'] = None
        horse['missing'] = ['Puanlama verisi']
        return horse

    total_weight = sum(weight for _, weight in available)

    if total_weight <= 0:
        horse['eligible'] = False
        horse['score'] = None
        horse['missing'] = ['Puanlama agirligi']
        return horse

    score = sum(
        value * weight
        for value, weight in available
    ) / total_weight

    horse['form_score'] = form_score
    horse['hp_score'] = hp_score
    horse['weight_score'] = weight_score
    horse['jockey_score'] = jockey_score
    horse['track_score'] = track_score
    horse['history_score'] = history_score
    horse['score'] = round(score, 1)
    horse['eligible'] = True

    horse['missing'] = [
        name for name, value in [
            ('Jokey', jockey_score),
            ('Pist/Mesafe', track_score),
            ('Kilo', weight_score),
            ('Tarihsel arsiv', history_score)
        ] if value is None
    ]

    horse['confidence'] = round(
        sum(weight for value, weight in available),
        2
    )

    return horse


def parse_track_page(track_name, track_slug, date_slug):
    url = get_program_url(track_slug, date_slug)

    try:
        page = fetch_page(url)
    except requests.HTTPError as exc:
        status = getattr(exc.response, 'status_code', None)

        if status == 404:
            return {
                'track': track_name,
                'status': 'missing',
                'races': [],
                'diagnostics': {
                    'table_count': 0,
                    'row_count': 0
                }
            }

        return {
            'track': track_name,
            'status': 'error',
            'races': [],
            'error': str(exc)[:180],
            'diagnostics': {
                'table_count': 0,
                'row_count': 0
            }
        }

    except Exception as exc:
        return {
            'track': track_name,
            'status': 'error',
            'races': [],
            'error': str(exc)[:180],
            'diagnostics': {
                'table_count': 0,
                'row_count': 0
            }
        }

    if page_says_no_program(page):
        return {
            'track': track_name,
            'status': 'no_program',
            'races': [],
            'diagnostics': {
                'table_count': len(parse_tables(page)),
                'row_count': 0
            }
        }

    races, conditions, tables = parse_race_tables(page, url)

    row_count = sum(
        len(table)
        for table in tables
    )

    if not races:
        return {
            'track': track_name,
            'status': 'unreadable',
            'races': [],
            'diagnostics': {
                'table_count': len(tables),
                'row_count': row_count
            }
        }

    return {
        'track': track_name,
        'status': 'ok',
        'races': races,
        'conditions': conditions,
        'diagnostics': {
            'table_count': len(tables),
            'row_count': row_count
        }
    }


def analyze_track(track_name, track_slug, date_slug):
    result = parse_track_page(track_name, track_slug, date_slug)

    if result.get('status') != 'ok':
        return result

    city = track_name

    all_horses = [
        horse
        for race in result['races']
        for horse in race
    ]

    tasks = []

    with ThreadPoolExecutor(max_workers=PROFILE_WORKERS) as executor:
        for race_index, horses in enumerate(result['races']):
            condition = (
                result['conditions'][race_index]
                if race_index < len(result['conditions'])
                else {}
            )

            distance = condition.get('distance')
            surface = condition.get('surface')

            for horse in horses:
                tasks.append(
                    executor.submit(
                        enrich_horse,
                        horse,
                        city,
                        distance,
                        surface,
                        all_horses
                    )
                )

        for task in as_completed(tasks):
            try:
                task.result()
            except Exception:
                pass

    for race_index, horses in enumerate(result['races']):
        condition = (
            result['conditions'][race_index]
            if race_index < len(result['conditions'])
            else {}
        )

        distance = condition.get('distance')
        surface = condition.get('surface')

        for horse in horses:
            horse['history_stats'] = get_horse_history_stats(
                horse.get('horse_history', []),
                city,
                distance,
                surface,
                horse.get('sex_group')
            )

        for horse in horses:
            calculate_horse_score(horse, horses)

        horses.sort(
            key=lambda item: (
                item.get('eligible', False),
                item.get('score') or -1
            ),
            reverse=True
        )

    return result


def format_ranked_horse(horse, rank, leader_score):
    parts = [
        f"{rank}. {horse['number']} - {horse['name']}",
        f"Puan: {horse['score']:.1f}"
    ]

    if horse.get('hp') is not None:
        parts.append(f"HP: {horse['hp']:.0f}")
    else:
        parts.append('HP: Veri yok')

    if horse.get('weight') is not None:
        parts.append(f"Kilo: {horse['weight']:.1f}")

    if horse.get('form'):
        parts.append(f"Form: {horse['form']}")

    if horse.get('jockey'):
        parts.append(f"Jokey: {horse['jockey']}")

    if horse.get('jockey_stats'):
        stats = horse['jockey_stats']
        parts.append(
            f"Jokey son {stats['races']} kosu: "
            f"{stats['wins']} birincilik, "
            f"%{stats['win_rate']} kazanma"
        )

    if horse.get('track_stats'):
        stats = horse['track_stats']
        parts.append(
            f"Pist/mesafe: {stats['races']} kosu, "
            f"%{stats['win_rate']} birincilik"
        )

    if horse.get('history_stats'):
        stats = horse['history_stats']
        parts.append(
            f"Arsiv: {stats['races']} eslesme, "
            f"%{stats['win_rate']} birincilik"
        )

    if horse.get('missing'):
        parts.append(
            'Eksik kriter: ' + ', '.join(horse['missing'])
        )

    return ' | '.join(parts)


def format_unranked_horse(horse):
    parts = [
        f"No {horse['number']} {horse['name']}"
    ]

    if horse.get('hp') is not None:
        parts.append(f"HP: {horse['hp']:.0f}")
    else:
        parts.append('HP: Veri yok')

    if horse.get('form'):
        parts.append(f"Form: {horse['form']}")

    if horse.get('jockey'):
        parts.append(f"Jokey: {horse['jockey']}")

    if horse.get('missing'):
        parts.append(
            'Eksik: ' + ', '.join(horse['missing'])
        )

    return ' | '.join(parts)


def build_history_summary(result):
    summary = []

    for race_index, horses in enumerate(result.get('races', []), start=1):
        all_records = []

        for horse in horses:
            all_records.extend(horse.get('horse_history', []))

        unique = {}

        for record in all_records:
            key = (
                record.get('date'),
                record.get('city'),
                record.get('distance'),
                record.get('surface'),
                record.get('rank')
            )
            unique[key] = record

        records = list(unique.values())

        female_wins = sum(
            1 for record in records
            if record.get('sex_group') == 'disi'
            and safe_int(record.get('rank')) == 1
        )

        male_wins = sum(
            1 for record in records
            if record.get('sex_group') == 'erkek'
            and safe_int(record.get('rank')) == 1
        )

        summary.append({
            'race_number': race_index,
            'matched_races': len(records),
            'female_wins': female_wins,
            'male_wins': male_wins
        })

    return summary


def append_betting_examples(lines, results):
    lines.extend([
        '',
        '==========================',
        'ORNEK ALTILI GANYAN KUPONU',
        'Toplam ornek butce: 100 TL',
        'Bu kupon yalnizca analiz amaclidir; gercek bahis oynanmaz.',
        ''
    ])

    available_races = []

    for result in results:
        if result.get('status') != 'ok':
            continue

        for race_index, horses in enumerate(result.get('races', []), start=1):
            ranked = [
                horse for horse in horses
                if horse.get('eligible')
            ]

            if ranked:
                available_races.append({
                    'track': result['track'],
                    'race': race_index,
                    'horses': ranked
                })

    if len(available_races) >= 6:
        selected = available_races[:6]

        for index, item in enumerate(selected, start=1):
            horses = item['horses'][:3]

            selections = ' - '.join(
                str(horse['number'])
                for horse in horses
            )

            lines.append(
                f"{index}. Ayak: {item['track']} {item['race']}. kosu | "
                f"{selections}"
            )

        lines.append('Ornek toplam butce: 100 TL')

    else:
        lines.append(
            'Altı ayakli ornek kupon icin yeterli sayida siralanabilir kosu bulunamadi.'
        )

    lines.extend([
        '',
        'EN GUCLU SIRALI IKILI TAHMINI',
        'Birinci ve ikinci sirasi ayri ayri belirtilmistir.'
    ])

    candidates = []

    for result in results:
        if result.get('status') != 'ok':
            continue

        for race_index, horses in enumerate(result.get('races', []), start=1):
            ranked = [
                horse for horse in horses
                if horse.get('eligible')
            ]

            if len(ranked) >= 2:
                candidates.append({
                    'track': result['track'],
                    'race': race_index,
                    'horses': ranked
                })

    if candidates:
        candidates.sort(
            key=lambda item: (
                item['horses'][0]['score'] - item['horses'][1]['score'],
                item['horses'][0]['score']
            ),
            reverse=True
        )

        best = candidates[0]
        horses = best['horses']

        lines.append(
            f"{best['track']} {best['race']}. kosu:"
        )

        lines.append(
            f"1. {horses[0]['number']} {horses[0]['name']}"
        )

        lines.append(
            f"2. {horses[1]['number']} {horses[1]['name']}"
        )

        if len(horses) >= 3:
            lines.append(
                f"Alternatif: {horses[2]['number']} {horses[2]['name']}"
            )

    else:
        lines.append(
            'Sıralı ikili tahmini icin yeterli siralanabilir kosu bulunamadi.'
        )

    lines.extend([
        '',
        'Sıralı ikili tahmini kesin sonuc veya garanti degildir.',
        'Puanlar kazanma olasiligi degildir.',
        'Gercek bahis islemi yapilmaz.',
        '==========================',
        ''
    ])


def build_report(results, date_label):
    lines = [
        f'TJK AT YARISI ANALIZI v{VERSION}',
        f'Tarih: {date_label}',
        f'Veri: Program/profil ve arsivlenmis sonuc sayfalari ({BASE_URL})',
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
    jockey_data_count = 0
    track_data_count = 0
    horse_profile_count = 0
    close_group_count = 0

    for result in results:
        track = result['track']
        status = result['status']
        diagnostics = result.get('diagnostics', {})

        if status == 'no_program':
            no_program_tracks += 1
            lines.extend([
                f'{track}: Bugun program bulunmuyor.',
                ''
            ])
            continue

        if status == 'missing':
            missing_tracks += 1
            lines.extend([
                f'{track}: Program sayfasi bulunamadi.',
                ''
            ])
            continue

        if status == 'unreadable':
            unreadable_tracks += 1
            lines.extend([
                f"{track}: Sayfa bulundu ancak veri okunamadi. "
                f"Tablo: {diagnostics.get('table_count', 0)} | "
                f"Satir: {diagnostics.get('row_count', 0)}",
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

        for race_index, horses in enumerate(result['races'], start=1):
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
                if horse.get('jockey_stats') and horse['jockey_stats'].get('score') is not None:
                    jockey_data_count += 1

                if horse.get('track_stats'):
                    track_data_count += 1

                if horse.get('horse_history'):
                    horse_profile_count += 1

            race_title = f'{race_index}. Kosu | {len(horses)} at'

            if distance and surface:
                race_title += f' | {distance} m {surface.upper()}'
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
                    f"Son 5 yil ayni kosu eslesmesi: "
                    f"{race_history.get('matched_races', 0)} | "
                    f"Disi kazanan: {race_history.get('female_wins', 0)} | "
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

                for rank, horse in enumerate(ranked[:TOP_HORSES], start=1):
                    lines.append('')
                    lines.append(
                        format_ranked_horse(horse, rank, leader_score)
                    )

                    if horse.get('sex_group') in ('disi', 'erkek'):
                        lines.append(
                            'Cinsiyet grubu: ' +
                            ('Disi' if horse['sex_group'] == 'disi' else 'Erkek')
                        )

                    if horse.get('history_applied'):
                        lines.append(
                            f"Ayni kosu 5 yil cinsiyet istatistigi puani: "
                            f"{horse['history_score']:.1f}/100"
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
                            f"({horse['score']:.1f} puan, "
                            f"liderden {difference:.1f} puan geride)"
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
        'Cinsiyet gruplari ayri tutulur; disi ve erkek kazanan istatistikleri birbirine aktarilmaz.',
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

    url = f'https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage'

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
                    'confidence': horse.get('confidence'),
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

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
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

            diagnostics = result.get('diagnostics', {})

            print(
                track_name,
                '| Durum:', result['status'],
                '| Tablo:', diagnostics.get('table_count', 0),
                '| Satir:', diagnostics.get('row_count', 0),
                '| Kosu:', len(result.get('races', [])),
                '| At:', sum(
                    len(race)
                    for race in result.get('races', [])
                )
            )

    order = list(TRACKS.keys())

    results.sort(
        key=lambda item: order.index(item['track'])
    )

    report = build_report(results, date_label)

    print('\n' + report)
    print('\nToplam profil istegi:', PROFILE_REQUEST_COUNT)
    print('Onbellekteki profil:', len(PROFILE_CACHE))

    try:
        save_state(results, date_label)
        print('\nDurum dosyasi kaydedildi:', STATE_FILE)

    except Exception as exc:
        print('Durum kaydi hatasi:', exc)

    sent = send_telegram(report)

    if sent:
        print('Telegram raporu gonderildi.')
    else:
        print('Telegram raporu gonderilemedi.')


if __name__ == '__main__':
    main()
