"""Pure, independently testable normalization and validation.

Unknown regions/conditions are deliberately not guessed. All amounts are integers.
"""
from __future__ import annotations
import json
import re
import unicodedata
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

PRIORITIES = {'core': 'Ядро', 'high': 'Очень хочу', 'normal': 'Хотел бы иметь', 'opportunity': 'При случае'}
AVAILABILITY = {'active': 'Ищу', 'no_rush': 'Не спешу', 'too_expensive': 'Сейчас дорого', 'grail': 'Грааль', 'not_pursuing': 'Не преследую сейчас'}
CONDITIONS = ('New / Sealed', 'CIB', 'Boxed / Incomplete', 'Loose', 'Other')
COST_MODES = {'per_unit': 'За экземпляр', 'total': 'За всю строку'}
VERSION_KINDS = {'':'Не указан','original':'Оригинал','port':'Порт','remaster':'Ремастер',
                 'remake':'Ремейк','rerelease':'Переиздание','other':'Другая версия'}
REGIONS = ('', 'JP', 'PAL', 'NTSC-U', 'ASIA', 'KR', 'OTHER')
PLATFORM_ALIASES = {
    'ps1': 'PlayStation', 'psx': 'PlayStation', 'playstation 1': 'PlayStation', 'playstation': 'PlayStation',
    'ps2': 'PlayStation 2', 'playstation 2': 'PlayStation 2', 'ps3': 'PlayStation 3', 'playstation 3': 'PlayStation 3',
    'ps4': 'PlayStation 4', 'playstation 4': 'PlayStation 4', 'ps5': 'PlayStation 5', 'playstation 5': 'PlayStation 5',
    'psp': 'PSP', 'playstation portable': 'PSP', 'ps vita': 'PlayStation Vita', 'vita': 'PlayStation Vita', 'playstation vita': 'PlayStation Vita',
    'nintendo entertainment system': 'NES', 'nes': 'NES', 'famicom': 'Famicom',
    'snes': 'Super Nintendo', 'super nintendo': 'Super Nintendo', 'super nintendo entertainment system': 'Super Nintendo',
    'sfc': 'Super Famicom', 'super famicom': 'Super Famicom', 'n64': 'Nintendo 64', 'nintendo 64': 'Nintendo 64',
    'gameboy': 'Game Boy', 'game boy': 'Game Boy', 'gb': 'Game Boy', 'gbc': 'Game Boy Color', 'gameboy color': 'Game Boy Color',
    'game boy color': 'Game Boy Color', 'gba': 'Game Boy Advance', 'gameboy advance': 'Game Boy Advance', 'game boy advance': 'Game Boy Advance',
    'ds': 'Nintendo DS', 'nintendo ds': 'Nintendo DS', '3ds': 'Nintendo 3DS', 'nintendo 3ds': 'Nintendo 3DS',
    'gamecube': 'GameCube', 'nintendo gamecube': 'GameCube', 'wii': 'Wii', 'wii u': 'Wii U',
    'switch': 'Nintendo Switch', 'nintendo switch': 'Nintendo Switch', 'switch 2': 'Nintendo Switch 2',
    'saturn': 'Sega Saturn', 'sega saturn': 'Sega Saturn', 'dreamcast': 'Sega Dreamcast', 'sega dreamcast': 'Sega Dreamcast',
    'mega drive': 'Sega Genesis / Mega Drive', 'sega mega drive': 'Sega Genesis / Mega Drive', 'sega genesis': 'Sega Genesis / Mega Drive',
    'genesis': 'Sega Genesis / Mega Drive', 'sega genesis / mega drive': 'Sega Genesis / Mega Drive',
    'xbox': 'Xbox', 'xbox 360': 'Xbox 360', 'xbox one': 'Xbox One', 'xbox series x': 'Xbox Series X',
    'pc engine': 'PC Engine', 'turbografx-16': 'TurboGrafx-16', 'neo geo': 'Neo Geo', 'pc': 'PC',
}
EDITION_ALIASES = {
    'standard': '', 'standard edition': '', 'обычная': '', 'regular': '',
    'limited': 'Limited Edition', 'limited edition': 'Limited Edition',
    "collector's": "Collector's Edition", "collectors edition": "Collector's Edition", "collector's edition": "Collector's Edition",
    'platinum': 'Platinum', 'essentials': 'Essentials', 'greatest hits': 'Greatest Hits',
    'the best': 'The Best', 'playstation the best': 'The Best', 'best': 'The Best',
    'nintendo selects': 'Nintendo Selects', 'players choice': "Player's Choice", "player's choice": "Player's Choice",
}
# Add exact site-specific condition strings here; original strings are also retained.
CONDITION_MAP = {
    'new item, box, and manual': 'New / Sealed',
    'item, box, and manual': 'CIB', 'item, box and manual': 'CIB',
    'item and box': 'Boxed / Incomplete', 'item, box': 'Boxed / Incomplete',
    'item and manual': 'Boxed / Incomplete', 'item, manual': 'Boxed / Incomplete',
    'item': 'Loose', 'loose': 'Loose', 'cib': 'CIB', 'complete': 'CIB',
    'new': 'New / Sealed', 'sealed': 'New / Sealed',
}

class ValidationError(ValueError):
    """Safe user-facing validation error."""

class ImportCancelled(Exception):
    pass

def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

def norm(value: Any) -> str:
    text = unicodedata.normalize('NFKC', str(value or '')).casefold()
    text = text.translate(str.maketrans({'–': '-', '—': '-', '−': '-', '‐': '-', '‑': '-', '’': "'", '‘': "'", '\u00a0': ' '}))
    return ' '.join(text.split())

def normalize_region(region: str) -> str:
    r = norm(region)
    return {'': '', 'unknown': '', 'неизвестно': '', 'jp': 'JP', 'japan': 'JP', 'japanese': 'JP', 'ntsc-j': 'JP',
            'pal': 'PAL', 'eu': 'PAL', 'europe': 'PAL', 'european': 'PAL', 'us': 'NTSC-U', 'usa': 'NTSC-U',
            'ntsc-u': 'NTSC-U', 'ntsc u': 'NTSC-U', 'north america': 'NTSC-U', 'asia': 'ASIA',
            'kr': 'KR', 'korea': 'KR'}.get(r, str(region or '').strip().upper())

def normalize_platform(platform: str, region: str = '', default_region: str = '') -> tuple[str, str]:
    p = norm(platform)
    parsed_region = ''
    for prefix, inferred in [('ntsc-u ', 'NTSC-U'), ('ntsc-j ', 'JP'), ('japanese ', 'JP'), ('japan ', 'JP'), ('jp ', 'JP'), ('pal ', 'PAL'), ('us ', 'NTSC-U')]:
        if p.startswith(prefix):
            p, parsed_region = p[len(prefix):].strip(), inferred
            break
    explicit = normalize_region(region)
    if explicit and parsed_region and explicit != parsed_region:
        raise ValidationError(f'Конфликт региона: платформа «{platform}», регион «{region}».')
    canonical = PLATFORM_ALIASES.get(p, p if not p else ' '.join(str(platform).strip().split()))
    if p not in PLATFORM_ALIASES and parsed_region:
        canonical = p
    return canonical, explicit or parsed_region or normalize_region(default_region)

def split_edition(title: str, edition: str = '') -> tuple[str, str]:
    base = str(title).strip()
    explicit = EDITION_ALIASES.get(norm(edition), str(edition or '').strip())
    suffix = re.search(r'\s*[\[(]([^\[\]()]+)[\])]\s*$', base)
    inferred = None
    if suffix and norm(suffix.group(1)) in EDITION_ALIASES:
        inferred = EDITION_ALIASES[norm(suffix.group(1))]
        base = base[:suffix.start()].strip()
    if explicit and inferred and norm(explicit) != norm(inferred):
        raise ValidationError(f'Конфликт издания: «{title}» / «{edition}».')
    return base, explicit or inferred or ''

def game_fields(data: dict) -> dict:
    title = str(data.get('title') or '').strip()
    platform, region = normalize_platform(str(data.get('platform') or ''), str(data.get('region') or ''))
    if not title or not platform:
        raise ValidationError('Название и платформа обязательны.')
    if len(title) > 2000 or len(platform) > 200:
        raise ValidationError('Слишком длинное название или платформа.')
    base, edition = split_edition(title, str(data.get('edition') or ''))
    result = {'title': title, 'platform': platform, 'region': region, 'edition': edition,
              'pricecharting_id': str(data.get('pricecharting_id') or '').strip() or None,
              'external_key': str(data.get('external_key') or '').strip() or None,
              'notes': str(data.get('notes') or ''), 'norm_title': norm(base),
              'norm_platform': norm(platform), 'norm_region': norm(region), 'norm_edition': norm(edition)}
    result['search_text'] = norm(' '.join(str(result[k] or '') for k in ['title', 'platform', 'region', 'edition', 'notes']))
    return result

def game_key(data: dict) -> tuple[str, str, str, str]:
    return tuple(data[k] for k in ('norm_title', 'norm_platform', 'norm_region', 'norm_edition'))

def condition_from_raw(include: str) -> str:
    return CONDITION_MAP.get(norm(include), 'Other')

def cents(value: Any, *, already_cents: bool = False) -> int | None:
    text = str(value if value is not None else '').strip()
    if not text:
        return None
    if already_cents:
        if not re.fullmatch(r'\d+', text):
            raise ValidationError(f'Ожидалось целое число центов: «{text}».')
        out = int(text)
    else:
        text = text.removeprefix('$').strip().replace(',', '.')
        if not re.fullmatch(r'\d+(?:\.\d{1,2})?', text):
            raise ValidationError('Введите неотрицательную цену, например 45 или 12,50; без разделителей тысяч.')
        try:
            out = int(Decimal(text) * 100)
        except (InvalidOperation, ValueError):
            raise ValidationError('Некорректная цена.') from None
    if out > 10**12:
        raise ValidationError('Цена превышает допустимый предел (10 млрд).')
    return out

def quantity(value: Any) -> int:
    text = str(value if value is not None else '1').strip() or '1'
    if not re.fullmatch(r'\d+', text) or not 1 <= int(text) <= 100000:
        raise ValidationError(f'Количество должно быть целым числом от 1 до 100000: «{text}».')
    return int(text)

def money(value: int | None, symbol: str = '$') -> str:
    if value is None:
        return '—'
    return f'{symbol}{value // 100:,}.{value % 100:02d}'.replace(',', ' ')

def money_edit(value: int | None) -> str:
    return '' if value is None else f'{value // 100}.{value % 100:02d}'

def valid_date(value: str) -> str:
    value = str(value or '').strip()
    if value:
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValidationError('Дата должна быть в формате ГГГГ-ММ-ДД или пустой.') from None
    return value

def merge_notes(old: str | None, new: str | None) -> str:
    old, new = old or '', new or ''
    if not new.strip() or new == old or new in old.split('\n\n---\n\n'):
        return old
    return new if not old else old + '\n\n---\n\n' + new

def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
