#!/usr/bin/env python3
"""
Агрегатор квиз-игр по Караганде.

Собирает расписание с сайтов (полный список — в SITES ниже и в README):
- Квиз, плиз!   (krg.quizplease.com)      — Nuxt SPA
- Шейкер Квиз   (karaganda.shakerquiz.ru) — Next.js SPA
- Мохито Квиз   (krg.mohito-quiz.com)     — Tilda
- Смузи Квиз    (krg.smuzi-quiz.com)      — неизвестная платформа
- Chill Quiz    (chillquiz.kz)            — Next.js, игры всех городов в данных, фильтруем по городу
- Вау Квиз      (krg.wowquiz.ru)          — Nuxt SPA
- Эйнштейн Party (krg.albertparty.ru)     — сервер-рендер
- MozgoQuiz     (krg.mzgb.net)            — список игр строится в браузере
- Peace Quiz     (peacequizkrg.kz)         — Tilda, список строится в браузере

Стратегия для каждого сайта:
  1) Быстрый путь: скачать голый HTML и поискать встроенный JSON-стейт
     (Nuxt кладёт данные в <script id="__NUXT_DATA__">, Next.js — в
     <script id="__NEXT_DATA__">). Если нашли — парсим оттуда, браузер
     не нужен.
  2) Медленный путь (fallback): открыть страницу в headless-браузере
     через Playwright, дождаться отрисовки JS, сохранить видимый текст
     страницы в debug/<site>.txt — чтобы можно было руками (или вместе
     со мной) написать точный парсер под конкретную вёрстку.

ВАЖНО: сайты часто меняют вёрстку/API, поэтому здесь не готовый
"вечный" парсер, а прочный каркас + отладочные дампы. После первого
запуска пришлите мне debug/*.txt (или *.json) — я доточу извлечение
дат/времени/адресов под реальную структуру данных.

Установка:
    pip install playwright requests beautifulsoup4
    playwright install chromium

Запуск:
    python scrape.py
"""

import asyncio
import json
import re
import datetime as dt
from pathlib import Path

import requests
from bs4 import BeautifulSoup

DEBUG_DIR = Path.cwd() / "debug"
DEBUG_DIR.mkdir(exist_ok=True)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    )
}

SITES = [
    {
        "key": "quizplease",
        "name": "Квиз, плиз!",
        "url": "https://krg.quizplease.com/schedule",
        "engine": "nuxt",
        # Иногда страница отдаёт пустое расписание (сайт режет запросы
        # или карточки не успевают загрузиться) — пробуем ещё раз.
        "retries": 2,
        "retry_delay": 20,
        # Карточки игр иногда рисуются с задержкой — ждём, пока на
        # странице появится время игры ("19:30"), и только потом снимаем текст.
        "wait_regex": r"\d{1,2}:\d{2}",
    },
    {
        "key": "shakerquiz",
        "name": "Шейкер Квиз",
        "url": "https://karaganda.shakerquiz.ru/",
        "engine": "next",
    },
    {
        "key": "mohito",
        "name": "Мохито Квиз",
        "url": "https://krg.mohito-quiz.com/games",
        "engine": "tilda",
    },
    {
        "key": "smuzi",
        "name": "Смузи Квиз",
        "url": "https://krg.smuzi-quiz.com/games",
        "engine": "unknown",
    },
    {
        "key": "wowquiz",
        "name": "Вау Квиз",
        "url": "https://krg.wowquiz.ru/schedule",
        "engine": "nuxt",
        # __NUXT_DATA__ у них пустой — расписание подгружается отдельным
        # JS-запросом уже после первой отрисовки, поэтому встроенный
        # JSON бесполезен и нужно сразу идти в рендер браузером
        "skip_embedded_json": True,
    },
    {
        "key": "chillquiz",
        "name": "Chill Quiz",
        "url": "https://chillquiz.kz/quizzes",
        "engine": "next",
        # В странице лежат игры ВСЕХ городов сразу; город выбирается
        # только фильтром в браузере. Поэтому не кликаем по интерфейсу,
        # а фильтруем по данным — см. parse_chillquiz_html().
    },
    {
        "key": "albertparty",
        "name": "Эйнштейн Party",
        "url": "https://krg.albertparty.ru/schedule",
        "engine": "unknown",
    },
    {
        "key": "mzgb",
        "name": "MozgoQuiz",
        "url": "https://krg.mzgb.net/",
        "engine": "unknown",
        # список игр строится в браузере (на странице шаблоны вида
        # {{ upcomingGames }}), поэтому нужен рендер через Playwright
        "skip_embedded_json": True,
    },
    {
        "key": "peacequiz",
        "name": "Peace Quiz",
        "url": "https://peacequizkrg.kz/raspisanie_qaragandy",
        "engine": "tilda",
        # Tilda: в обычном HTML списка игр нет, он появляется в браузере
        "skip_embedded_json": True,
        # Под списком кнопка "ещё больше квизов": игры подгружаются
        # порциями. Нажимаем её, пока не пропадёт.
        "load_more_selector": ".js-cms-load-button",
    },
]


def try_fetch_embedded_json(url: str) -> dict | None:
    """Пытаемся скачать страницу без браузера и вытащить встроенный
    JSON-стейт (Nuxt / Next.js). Возвращает dict с сырыми данными или None."""
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        r.raise_for_status()
    except Exception as e:
        print(f"  [!] requests.get failed: {e}")
        return None

    html = r.text
    soup = BeautifulSoup(html, "html.parser")

    # Next.js: <script id="__NEXT_DATA__" type="application/json">{...}</script>
    tag = soup.find("script", id="__NEXT_DATA__")
    if tag and tag.string:
        try:
            return {"engine": "next", "data": json.loads(tag.string)}
        except json.JSONDecodeError:
            pass

    # Nuxt 3: <script id="__NUXT_DATA__" type="application/json">[...]</script>
    tag = soup.find("script", id="__NUXT_DATA__")
    if tag and tag.string:
        try:
            return {"engine": "nuxt3", "data": json.loads(tag.string)}
        except json.JSONDecodeError:
            pass

    # Nuxt 2: window.__NUXT__=(function(...){return {...}}(...))
    m = re.search(r"window\.__NUXT__\s*=\s*(\{.*?\});?\s*</script>", html, re.S)
    if m:
        # это JS-выражение, не всегда валидный JSON — сохраняем как текст
        return {"engine": "nuxt2_raw", "data": m.group(1)}

    return None


async def _wait_for_text(page, pattern: str, timeout_ms: int = 20000) -> bool:
    """Ждём, пока в видимом тексте страницы появится совпадение с
    регулярным выражением (например, время игры "19:30"). Так мы
    дожидаемся, когда карточки реально нарисованы, а не гадаем с
    фиксированной паузой. Возвращает False, если не дождались — тогда
    просто работаем с тем, что есть."""
    try:
        await page.wait_for_function(
            "p => new RegExp(p).test(document.body.innerText)",
            arg=pattern,
            timeout=timeout_ms,
        )
        return True
    except Exception:
        return False


async def _click_load_more(page, selector: str, max_clicks: int = 15) -> int:
    """Нажимаем кнопку «показать ещё», пока она видна и после клика на
    странице появляется новый текст. Возвращает число успешных нажатий.
    Ограничение max_clicks защищает от бесконечного цикла, если кнопка
    по какой-то причине не исчезает."""
    clicks = 0
    for _ in range(max_clicks):
        button = page.locator(selector).first
        try:
            if not await button.is_visible():
                break
            before = len(await page.inner_text("body"))
            await button.click(timeout=5000)
        except Exception:
            break
        await page.wait_for_timeout(1500)
        try:
            await page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
        after = len(await page.inner_text("body"))
        if after <= before:
            break  # клик ничего не добавил — дальше нажимать нет смысла
        clicks += 1
    return clicks


async def render_with_playwright(url: str, wait_selector: str | None = None, city_click: str | None = None, load_more: str | None = None, wait_regex: str | None = None):
    """Открываем страницу настоящим headless-браузером, ждём отрисовки
    и возвращаем видимый текст body. Требует `playwright install chromium`.

    Используем ИМЕННО async API: в Colab/Jupyter уже крутится свой
    event loop, а синхронный Playwright API с этим несовместим и
    падает с ошибкой "Sync API inside the asyncio loop".

    city_click: если задано (например, "Караганда") — перед снятием
    текста пытаемся кликнуть по элементу "Город", затем по элементу с
    этим названием города (для сайтов, где список игр зависит от
    выбранного в интерфейсе города, а не от URL)."""
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(user_agent=HEADERS["User-Agent"])
        await page.goto(url, wait_until="networkidle", timeout=45000)
        try:
            await page.wait_for_timeout(2000)  # доп. пауза на подгрузку списков
            if wait_selector:
                await page.wait_for_selector(wait_selector, timeout=10000)
        except Exception:
            pass

        if city_click:
            try:
                # Диалог выбора города (Radix Dialog) обычно открывается
                # сам по себе при первой загрузке. Кликаем по кнопке с
                # точным текстом города именно ВНУТРИ диалога, чтобы не
                # промахнуться мимо других мест на странице с похожим
                # текстом.
                dialog = page.get_by_role("dialog")
                clicked = False
                try:
                    await dialog.wait_for(state="visible", timeout=4000)
                    await dialog.get_by_role("button", name=city_click, exact=True).click(timeout=4000)
                    clicked = True
                except Exception:
                    pass

                if not clicked:
                    # Диалога не было сам по себе — открываем через "Город"
                    await page.click("text=Город", timeout=5000)
                    await page.wait_for_timeout(500)
                    dialog = page.get_by_role("dialog")
                    await dialog.get_by_role("button", name=city_click, exact=True).click(timeout=5000)

                # Ждём, пока диалог реально закроется — это подтверждает,
                # что выбор города применился, а не просто промахнулся клик.
                await dialog.wait_for(state="hidden", timeout=8000)
                await page.wait_for_timeout(1500)
                await page.wait_for_load_state("networkidle", timeout=15000)
                print(f"      [+] Город «{city_click}» выбран, диалог закрылся.")
            except Exception as e:
                print(f"      [!] Не удалось выбрать город «{city_click}»: {e}")

        if wait_regex:
            await _wait_for_text(page, wait_regex)

        if load_more:
            await _click_load_more(page, load_more)

        # прокрутим страницу вниз — вдруг список игр подгружается лениво
        for _ in range(5):
            await page.mouse.wheel(0, 2000)
            await page.wait_for_timeout(300)
        text = await page.inner_text("body")
        html = await page.content()
        await browser.close()
        return text, html


MONTHS_RU = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}


def parse_shakerquiz(next_data: dict) -> list[dict]:
    """Парсер для Шейкер Квиз (Next.js). Данные лежат в
    props.pageProps.store — это список пар [запрос, результат],
    имитирующий Map. Нужные нам ключи:
      'GET/games/search'              -> список игр (дата, цена, статус)
      'GET/games/venue/:venue/search' -> список мест проведения по game_id
    Время в event_time помечено суффиксом "Z", но по факту это уже
    локальное время Караганды (а не настоящий UTC) — конвертацию не делаем.
    """
    store = dict(next_data["props"]["pageProps"]["store"])
    games = store.get("GET/games/search", [])
    venues = store.get("GET/games/venue/:venue/search", [])
    venue_by_game = {v["game_id"]: v for v in venues}

    events = []
    for g in games:
        if g.get("status") not in ("Publish", "Invite"):
            continue  # пропускаем прошедшие/черновые игры
        when = dt.datetime.fromisoformat(g["event_time"].replace("Z", ""))
        venue = venue_by_game.get(g["id"])
        place = (
            f"{venue['name'].strip()}, {venue['street'].strip()} {venue['house_number']}"
            if venue else None
        )
        events.append({
            "source": "Шейкер Квиз",
            "when": when,
            "title": g["name"],
            "price": g.get("price"),
            "place": place,
        })
    return events


# Парсеры для конкретных площадок: engine -> функция(next_data) -> [event, ...]
SITE_PARSERS = {
    "shakerquiz": parse_shakerquiz,
}


def _today_almaty() -> dt.date:
    """Сегодняшняя дата по Казахстану (UTC+5). Сервер GitHub Actions живёт
    в UTC, и вечером по местному времени его "сегодня" ещё вчерашнее."""
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Asia/Almaty")
    except Exception:
        tz = dt.timezone(dt.timedelta(hours=5))
    return dt.datetime.now(tz).date()


def _resolve_year(month: int, day: int, today: dt.date) -> int:
    """Сайты не пишут год в расписании. Берём текущий год; если дата уже
    в прошлом (например, декабрь при просмотре в январе) — значит, речь
    о следующем годе."""
    year = today.year
    candidate = dt.date(year, month, day)
    if candidate < today - dt.timedelta(days=2):
        year += 1
    return year


def parse_mohito_text(text: str, today: dt.date | None = None) -> list[dict]:
    """Парсер для Мохито Квиз. Сайт рендерит расписание сразу целиком
    (без пагинации/календаря), поэтому достаточно видимого текста
    страницы. Формат одной игры:
        15 августа СБ 16:30 Сваты №2
        3 000KZT/ЧЕЛ
        <описание, может быть многострочным>
        Место проведения:
        Бар E33 (ул. Ермекова, 33)
        РЕГИСТРАЦИЯ
        ПОДРОБНЕЕ
    """
    today = today or dt.date.today()
    header_re = re.compile(
        r'^(\d{1,2}) ([а-яё]+) (ПН|ВТ|СР|ЧТ|ПТ|СБ|ВС) (\d{1,2}:\d{2}) (.+)$'
    )
    lines = [l.strip() for l in text.splitlines()]
    events = []
    i, n = 0, len(lines)
    while i < n:
        m = header_re.match(lines[i])
        if not m:
            i += 1
            continue
        day, month_name, _wd, time_str, title = m.groups()
        month = MONTHS_RU.get(month_name.lower())
        if not month:
            i += 1
            continue
        hh, mm = map(int, time_str.split(":"))
        year = _resolve_year(month, int(day), today)
        when = dt.datetime(year, month, int(day), hh, mm)

        j = i + 1
        price = None
        if j < n and "KZT" in lines[j].upper():
            pm = re.search(r'([\d\s]+)', lines[j])
            if pm:
                price = int(pm.group(1).replace(" ", ""))
            j += 1
        place = None
        while j < n and not header_re.match(lines[j]):
            if lines[j] == "Место проведения:":
                if j + 1 < n:
                    place = lines[j + 1]
                j += 2
                break
            j += 1
        events.append({
            "source": "Мохито Квиз", "when": when, "title": title.strip(),
            "price": price, "place": place,
        })
        i = j
    return events


def parse_smuzi_text(text: str, today: dt.date | None = None) -> list[dict]:
    """Парсер для Смузи Квиз. Тоже без пагинации — весь список сразу в
    видимом тексте. Формат:
        13 августа (ЧТ) 19:30 (Fragment) Караоке-квиз: ... №1
        3 000тңг/чел
        <описание>
        Место проведения:
        ПАБ «FRAGMENT» (Университетская улица, ст-е 28/11)
        ЗАПИСАТЬСЯ НА ИГРУ
        ПОДРОБНЕЕ
    """
    today = today or dt.date.today()
    header_re = re.compile(
        r'^(\d{1,2}) ([а-яё]+) \((ПН|ВТ|СР|ЧТ|ПТ|СБ|ВС)\) (\d{1,2}:\d{2}) (.+)$'
    )
    lines = [l.strip() for l in text.splitlines()]
    events = []
    i, n = 0, len(lines)
    while i < n:
        m = header_re.match(lines[i])
        if not m:
            i += 1
            continue
        day, month_name, _wd, time_str, title = m.groups()
        month = MONTHS_RU.get(month_name.lower())
        if not month:
            i += 1
            continue
        hh, mm = map(int, time_str.split(":"))
        year = _resolve_year(month, int(day), today)
        when = dt.datetime(year, month, int(day), hh, mm)
        # заголовок вида "(Fragment) Название" — убираем префикс площадки
        title = re.sub(r'^\([^)]*\)\s*', '', title.strip())

        j = i + 1
        price = None
        if j < n and ("тңг" in lines[j] or "тенге" in lines[j].lower()):
            pm = re.search(r'([\d\s]+)', lines[j])
            if pm:
                price = int(pm.group(1).replace(" ", ""))
            j += 1
        place = None
        while j < n and not header_re.match(lines[j]):
            if lines[j] == "Место проведения:":
                if j + 1 < n:
                    place = lines[j + 1]
                j += 2
                break
            j += 1
        events.append({
            "source": "Смузи Квиз", "when": when, "title": title,
            "price": price, "place": place,
        })
        i = j
    return events


WEEKDAYS_FULL = {"Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"}


def _parse_quizplease_old_format(text: str, today: dt.date | None = None) -> list[dict]:
    """Парсер для Квиз, плиз!. Страница расписания сразу показывает ВСЕ
    игры, на которые открыта регистрация (их может быть одна, а может
    быть и несколько — зависит от того, сколько уже опубликовано
    организаторами). Календарь/доп. клики не нужны. Формат одной карточки:
        16 августа, Воскресенье
        [кино и музыка] изи KRG
        #11                              (необязательно — номер игры)
        <описание, может быть многострочным>
        Три толстяка Информация о площадке
        Назарбаева 74/1 Где это?
        в 19:30
        3000 ₸
        с человека оплата наличными
        ЗАПИСАТЬСЯ НА ИГРУ
        ПОДРОБНЕЕ
    """
    today = today or dt.date.today()
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    date_re = re.compile(r'^(\d{1,2}) ([а-яё]+), (.+)$')
    venue_re = re.compile(r'^(.+) Информация о площадке$')
    address_re = re.compile(r'^(.+) Где это\?$')
    time_re = re.compile(r'^в (\d{1,2}:\d{2})$')
    price_re = re.compile(r'^([\d\s]+)\s*₸$')

    events = []
    i, n = 0, len(lines)
    while i < n:
        m = date_re.match(lines[i])
        if not (m and m.group(3) in WEEKDAYS_FULL):
            i += 1
            continue
        day, month_name, _wd = m.groups()
        month = MONTHS_RU.get(month_name.lower())
        if not month:
            i += 1
            continue

        j = i + 1
        title = lines[j] if j < n else None
        j += 1
        if j < n and re.match(r'^#\d+$', lines[j]):
            j += 1  # номер игры, не нужен

        venue_name = None
        while j < n:
            vm = venue_re.match(lines[j])
            if vm:
                venue_name = vm.group(1)
                j += 1
                break
            j += 1
        else:
            i = j
            continue

        address = None
        if j < n:
            am = address_re.match(lines[j])
            if am:
                address = am.group(1)
                j += 1

        hh_mm = None
        if j < n:
            tm = time_re.match(lines[j])
            if tm:
                hh_mm = tm.group(1)
                j += 1

        price = None
        if j < n:
            pm = price_re.match(lines[j])
            if pm:
                price = int(pm.group(1).replace(" ", ""))
                j += 1

        if hh_mm:
            hh, mm = map(int, hh_mm.split(":"))
            year = _resolve_year(month, int(day), today)
            when = dt.datetime(year, month, int(day), hh, mm)
            place = f"{venue_name}, {address}" if venue_name and address else (venue_name or address)
            events.append({
                "source": "Квиз, плиз!", "when": when, "title": title,
                "price": price, "place": place,
            })
        i = j
    return events


CHILLQUIZ_CITY = "Караганда"


def _nextjs_flight_rows(html: str) -> dict:
    """Достаём из HTML страницы на Next.js (app router) «flight»-данные —
    поток сериализованных объектов, который сервер кладёт в inline-скрипты
    `self.__next_f.push([1, "..."])`. Возвращает {id_ряда: распарсенный JSON}."""
    decoder = json.JSONDecoder()
    chunks = []
    for m in re.finditer(r"self\.__next_f\.push\(", html):
        try:
            arr, _ = decoder.raw_decode(html[m.end():])
        except ValueError:
            continue
        if isinstance(arr, list) and len(arr) >= 2 and arr[0] == 1 and isinstance(arr[1], str):
            chunks.append(arr[1])
    rows = {}
    for line in "".join(chunks).split("\n"):
        m = re.match(r"^([0-9a-f]+):(.*)$", line, re.S)
        if m and m.group(2)[:1] in '[{"':
            try:
                rows[m.group(1)] = json.loads(m.group(2))
            except ValueError:
                pass
    return rows


_FLIGHT_REF = re.compile(r"^\$([0-9a-f]+)((?::[^:]+)*)$")


def _resolve_flight_ref(value, rows: dict):
    """В flight-данных повторяющиеся объекты не дублируются, а заменяются
    ссылками вида "$5:1:props:children:props:initialQuizzes:0:location:city".
    Идём по такой ссылке до настоящего объекта. Сегмент "props" у
    React-элемента ["$", тип, ключ, props] означает индекс 3."""
    for _ in range(12):  # защита от циклов
        if not (isinstance(value, str) and _FLIGHT_REF.match(value)):
            return value
        m = _FLIGHT_REF.match(value)
        try:
            obj = rows[m.group(1)]
            for seg in [s for s in m.group(2).split(":") if s]:
                if isinstance(obj, list):
                    obj = obj[3] if seg == "props" else obj[int(seg)]
                else:
                    obj = obj[seg]
        except (KeyError, IndexError, ValueError, TypeError):
            return value
        value = obj
    return value


def _find_key(obj, key):
    """Ищем значение по ключу в произвольно вложенной структуре."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            found = _find_key(v, key)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _find_key(v, key)
            if found is not None:
                return found
    return None


def parse_chillquiz_html(html: str, city: str = CHILLQUIZ_CITY) -> list[dict]:
    """Парсер для Chill Quiz (chillquiz.kz) — по данным, а не по тексту.

    Сайт отдаёт в одной странице игры ВСЕХ городов (Алматы, Астана,
    Караганда, Усть-Каменогорск) сразу, а выбор города в интерфейсе лишь
    фильтрует их в браузере. Поэтому кликать по диалогу выбора города не
    нужно (это было ненадёжно) — берём полный список из встроенных данных
    Next.js и сами оставляем только игры нужного города.

    У игры есть поля: title, quizDate (дата, время суток там условное —
    12:00Z), quizTime ("19:30" или просто "18"), pricePerPerson,
    eventStatus ("upcoming"), location {name, address, city}."""
    rows = _nextjs_flight_rows(html)
    quizzes = None
    for row in rows.values():
        quizzes = _find_key(row, "initialQuizzes")
        if quizzes:
            break
    if not quizzes:
        return []

    events = []
    for q in quizzes:
        q = _resolve_flight_ref(q, rows)
        if not isinstance(q, dict):
            continue
        loc = _resolve_flight_ref(q.get("location"), rows)
        if not isinstance(loc, dict):
            continue
        loc_city = _resolve_flight_ref(loc.get("city"), rows)
        quiz_city = _resolve_flight_ref(q.get("city"), rows)
        names = {c.get("name") for c in (loc_city, quiz_city) if isinstance(c, dict)}
        if city not in names:
            continue
        if q.get("eventStatus") != "upcoming" or q.get("cancelledAt"):
            continue

        tm = re.match(r"^(\d{1,2})(?::(\d{2}))?$", str(q.get("quizTime", "")).strip())
        if not tm or not q.get("quizDate"):
            continue
        hh = int(tm.group(1))
        mm = int(tm.group(2)) if tm.group(2) else 0
        try:
            day = dt.date.fromisoformat(str(q["quizDate"])[:10])
        except ValueError:
            continue

        place = ", ".join(p for p in (loc.get("name"), loc.get("address")) if p) or None
        events.append({
            "source": "Chill Quiz",
            "when": dt.datetime(day.year, day.month, day.day, hh, mm),
            "title": str(q.get("title", "")).strip(),
            "price": q.get("pricePerPerson"),
            "place": place,
        })
    return events


_WOW_BOILERPLATE = re.compile(
    r"^(подробнее|правила|страница игры|/|·|места есть|мест нет|нет мест|мало мест|"
    r"запись в резерв|резерв)\b", re.I
)


def _wowquiz_title(lines: list[str], date_idx: int) -> str | None:
    """Название игры в карточке Вау Квиз. Между названием и датой стоят
    служебные строки (ссылки "Подробнее", "Правила", "Страница игры",
    разделитель "/", статус "Места есть"), и их набор и число меняются от
    версии сайта к версии. Поэтому не отсчитываем строки от даты, а:
    1) ищем выше даты ссылку "Подробнее" — название стоит над ней;
    2) если ссылки нет — поднимаемся от даты;
    и в обоих случаях пропускаем служебные строки."""
    start = date_idx - 1
    for k in range(date_idx - 1, max(date_idx - 9, -1), -1):
        if lines[k].lower().startswith("подробнее"):
            start = k - 1
            break
    for k in range(start, max(date_idx - 10, -1), -1):
        if not _WOW_BOILERPLATE.match(lines[k]):
            return lines[k]
    return None


def parse_wowquiz_text(text: str, today: dt.date | None = None) -> list[dict]:
    """Парсер для Вау Квиз. Список сразу весь на странице (без
    пагинации). Формат одной карточки:
        Вау Детектив
        Подробнее / Правила /
        Страница игры
        Места есть
        16 августа, воскресенье
        19:30
        3000 ₸/чел.
        MODE
        Толепова 3/12
        Проложить маршрут
        Регистрация
        Иду без команды
    Цена пишется с неразрывным пробелом (\\xa0) перед "₸"."""
    today = today or dt.date.today()
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    date_re = re.compile(r'^(\d{1,2}) ([а-яё]+), (\S+)$')
    price_re = re.compile(r'^([\d\s\xa0]+)\s*₸')
    events = []
    n = len(lines)
    for i, l in enumerate(lines):
        m = date_re.match(l)
        if not m or i < 1 or i + 4 >= n:
            continue
        day, month_name, _wd = m.groups()
        month = MONTHS_RU.get(month_name.lower())
        if not month:
            continue
        # если название не нашлось, всё равно показываем игру, а не теряем её
        title = _wowquiz_title(lines, i) or "Игра"
        time_line = lines[i + 1]
        tm = re.match(r'^(\d{1,2}):(\d{2})$', time_line)
        if not tm:
            continue
        hh, mm = int(tm.group(1)), int(tm.group(2))
        pm = price_re.match(lines[i + 2])
        price = int(re.sub(r'[\s\xa0]', '', pm.group(1))) if pm else None
        venue = lines[i + 3]
        address = lines[i + 4]
        year = _resolve_year(month, int(day), today)
        when = dt.datetime(year, month, int(day), hh, mm)
        events.append({
            "source": "Вау Квиз", "when": when, "title": title,
            "price": price, "place": f"{venue}, {address}",
        })
    return events


def parse_albertparty_text(text: str, today: dt.date | None = None) -> list[dict]:
    """Парсер для Эйнштейн Party (albertparty.ru). Список сразу весь на
    странице (без пагинации). Формат одной карточки:
        СОВЕТСКИЕ КИНО И МУЛЬТФИЛЬМЫ
        правила
        18 августа
        вторник
        19:30
        THE "БАНКА" BAR УЛ. САТТАРА ЕРУБАЕВА, 48
        Где это?
        3000 ₸
        РЕГИСТРАЦИЯ
        БЕЗ КОМАНДЫ
        МЕСТА ЕСТЬ
    Год в дате не пишется — вычисляем через _resolve_year(). Весь текст
    на странице капсом, поэтому причёсываем через .title()."""
    today = today or dt.date.today()
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    date_re = re.compile(r'^(\d{1,2}) ([а-яё]+)$')
    price_re = re.compile(r'^([\d\s]+)\s*₸$')
    events = []
    n = len(lines)
    for i, l in enumerate(lines):
        m = date_re.match(l)
        if not m or i < 2 or i + 5 >= n:
            continue
        day, month_name = m.groups()
        month = MONTHS_RU.get(month_name.lower())
        if not month:
            continue
        # Проверяем контекст (время сразу после, "правила" сразу до),
        # чтобы не поймать случайную дату не из карточки игры.
        time_line = lines[i + 2]
        tm = re.match(r'^(\d{1,2}):(\d{2})$', time_line)
        if not tm or lines[i - 1].lower() != "правила":
            continue
        title = lines[i - 2]
        hh, mm = int(tm.group(1)), int(tm.group(2))
        venue_line = lines[i + 3]
        pm = price_re.match(lines[i + 5]) if i + 5 < n else None
        price = int(pm.group(1).replace(" ", "")) if pm else None
        year = _resolve_year(month, int(day), today)
        when = dt.datetime(year, month, int(day), hh, mm)
        events.append({
            "source": "Эйнштейн Party", "when": when, "title": title.title(),
            "price": price, "place": venue_line.title(),
        })
    return events


def _parse_quizplease_new_format(text: str, today: dt.date | None = None) -> list[dict]:
    """Актуальная вёрстка Квиз, плиз! (с осени 2026). Расписание — лента
    карточек, сгруппированных по датам. Над карточками дня стоит заголовок
    группы ("14 октября" и под ним "Среда, 14 октября"). Внутри карточки:
        Квиз, плиз! KRG #321                   <- название
        Не знаете, какую игру выбрать? ...      <- описание (1+ строк)
        Banka bar                               <- заведение
        Ерубаева 48                             <- адрес
        14 октября, 19:30 (Среда)               <- дата, время, день недели
        3000₸ с человека
        Записаться
        Подробнее
    Для ближайших дней сайт вместо даты пишет слово: "Сегодня, 19:30",
    "Завтра, 19:30". Тогда дату берём из заголовка группы ("Среда,
    21 октября") — это точнее, чем считать от часов сервера, которые
    могут жить в другом часовом поясе.
    Отталкиваемся от строки со временем: заведение и адрес стоят прямо
    перед ней, название ищем выше по тексту (в нём есть "KRG #<номер>")."""
    today = today or _today_almaty()
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    weekdays = "понедельник|вторник|среда|четверг|пятница|суббота|воскресенье"
    absolute_re = re.compile(r"^(\d{1,2}) ([а-яё]+), (\d{1,2}):(\d{2}) \(([^)]+)\)$", re.I)
    relative_re = re.compile(r"^(сегодня|завтра|послезавтра), (\d{1,2}):(\d{2})$", re.I)
    group_re = re.compile(rf"^(?:{weekdays}), (\d{{1,2}}) ([а-яё]+)$", re.I)
    price_re = re.compile(r"^([\d\s\xa0]+)\s*₸")
    title_res = [re.compile(r"KRG\s*#\s*\d+", re.I), re.compile(r"#\s*\d+")]
    offsets = {"сегодня": 0, "завтра": 1, "послезавтра": 2}

    events = []
    n = len(lines)
    group_date = None  # дата последнего встреченного заголовка группы
    for i, l in enumerate(lines):
        gm = group_re.match(l)
        if gm:
            g_month = MONTHS_RU.get(gm.group(2).lower())
            if g_month:
                g_day = int(gm.group(1))
                group_date = dt.date(_resolve_year(g_month, g_day, today), g_month, g_day)
            continue

        am = absolute_re.match(l)
        rm = None if am else relative_re.match(l)
        if not (am or rm) or i < 4:
            continue

        if am:
            day, month_name, hh, mm, _wd = am.groups()
            month = MONTHS_RU.get(month_name.lower())
            if not month:
                continue
            game_date = dt.date(_resolve_year(month, int(day), today), month, int(day))
        else:
            word, hh, mm = rm.groups()
            # абсолютная дата из заголовка группы надёжнее, чем "сегодня"
            # по часам сервера; если заголовка нет — считаем от today
            game_date = group_date or (today + dt.timedelta(days=offsets[word.lower()]))

        address, venue = lines[i - 1], lines[i - 2]
        title_search_end = i - 2  # строки до заведения
        # Если заведение и адрес склеены в одну строку, то "venue" на
        # самом деле — хвост описания: берём одну строку как место.
        if len(venue) > 60:
            venue, address = "", lines[i - 1]
            title_search_end = i - 1

        title = None
        for rx in title_res:
            for j in range(title_search_end - 1, max(title_search_end - 10, -1), -1):
                if rx.search(lines[j]):
                    title = lines[j]
                    break
            if title:
                break
        if title is None:
            title = lines[max(title_search_end - 2, 0)]

        price = None
        for j in range(i + 1, min(i + 4, n)):
            pm = price_re.match(lines[j])
            if pm:
                price = int(re.sub(r"[\s\xa0]", "", pm.group(1)))
                break

        when = dt.datetime(game_date.year, game_date.month, game_date.day, int(hh), int(mm))
        place = ", ".join(p for p in (venue, address) if p) or None
        events.append({
            "source": "Квиз, плиз!", "when": when, "title": title,
            "price": price, "place": place,
        })
    return events


def _parse_quizplease_current_format(text: str, today: dt.date | None = None) -> list[dict]:
    """Вёрстка Квиз, плиз! с ноября 2026. Лента карточек по датам. Карточка:
        22 ноября                              <- заголовок группы дня
        Воскресенье · 1 игра
        Квиз, плиз! [изи] KRG #17              <- название
        Вопросы на самые разные темы ...        <- описание
        Тематика
        Классика
        вс, 22 ноября                          <- дата карточки
        ·
        19:30                                  <- время (отдельной строкой)
        Бочонок                                <- заведение
        Караганда, улица Чкалова, 6а           <- адрес
        На карте
        Записаться
        3000 ₸/чел.
        Подробнее
    Для ближайших дней вместо даты пишется слово и день недели:
    "Сегодня, вс" / "·" / "17:00" (или "Завтра, пн"). Тогда дату считаем
    от сегодняшней и сверяем по дню недели: если страница (она могла
    открыться на сервере в другом часовом поясе) считает "сегодня" другим
    днём, сдвигаем на сутки к тому дню, чей день недели совпал.
    Вверху страницы ещё есть полоска дат ("19 / сегодня / 20 / пт ...") —
    её строки не похожи на карточку, потому что после них нет времени."""
    today = today or _today_almaty()
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    wd = "пн|вт|ср|чт|пт|сб|вс"
    # Строка с датой карточки. Варианты:
    #   "вс, 22 ноября"   "Сегодня, вс"   "сегодня"   "Сегодня, вс · 17:00"
    date_line_re = re.compile(
        rf"^(?:(?P<wd1>{wd})|(?P<rel>сегодня|завтра|послезавтра))"
        rf"(?:,\s*(?:(?P<wd2>{wd})|(?P<day>\d{{1,2}}) (?P<month>[а-яё]+)))?"
        rf"(?:\s*·\s*(?P<hh>\d{{1,2}}):(?P<mm>\d{{2}}))?$",
        re.I,
    )
    time_re = re.compile(r"^(\d{1,2}):(\d{2})$")
    price_re = re.compile(r"^([\d\s\xa0]+)\s*₸")
    title_res = [re.compile(r"KRG\s*#\s*\d+", re.I), re.compile(r"#\s*\d+")]
    offsets = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
    weekday_num = {"пн": 0, "вт": 1, "ср": 2, "чт": 3, "пт": 4, "сб": 5, "вс": 6}

    events = []
    n = len(lines)
    for i, l in enumerate(lines):
        m = date_line_re.match(l)
        if not m:
            continue

        # Время: либо в этой же строке ("... · 17:00"), либо в следующих
        # (возможно, после разделителя "·").
        if m.group("hh"):
            hh, mm, j = m.group("hh"), m.group("mm"), i
        else:
            j = i + 1
            if j < n and lines[j] == "·":
                j += 1
            if j >= n:
                continue
            tm = time_re.match(lines[j])
            if not tm:
                continue
            hh, mm = tm.group(1), tm.group(2)

        day_s, month_name = m.group("day"), m.group("month")
        rel = (m.group("rel") or "").lower()
        if day_s and month_name and MONTHS_RU.get(month_name.lower()):
            month = MONTHS_RU[month_name.lower()]
            game_date = dt.date(_resolve_year(month, int(day_s), today), month, int(day_s))
        elif rel:
            game_date = today + dt.timedelta(days=offsets[rel])
            wd_word = (m.group("wd2") or "").lower()
            if wd_word in weekday_num and game_date.weekday() != weekday_num[wd_word]:
                for delta in (-1, 1):
                    cand = game_date + dt.timedelta(days=delta)
                    if cand.weekday() == weekday_num[wd_word]:
                        game_date = cand
                        break
        else:
            continue  # просто "пн" без даты — это не карточка

        # название: ближайшая выше строка с "KRG #<номер>"
        title = None
        for rx in title_res:
            for k in range(i - 1, max(i - 12, -1), -1):
                if rx.search(lines[k]):
                    title = lines[k]
                    break
            if title:
                break
        if title is None:
            # запасной путь: название стоит за две строки до метки "Тематика"
            for k in range(i - 1, max(i - 8, 1), -1):
                if lines[k] == "Тематика":
                    title = lines[k - 2]
                    break
        if title is None:
            title = lines[i - 1] if i else "Квиз, плиз!"

        venue = lines[j + 1] if j + 1 < n else ""
        address = lines[j + 2] if j + 2 < n else ""
        if address in ("На карте", "Записаться", "Подробнее"):
            address = ""
        # город в адресе лишний: "Караганда, улица Чкалова, 6а" -> "улица Чкалова, 6а"
        address = re.sub(r"^Караганда,\s*", "", address)

        price = None
        for k in range(j + 1, min(j + 9, n)):
            pm = price_re.match(lines[k])
            if pm:
                price = int(re.sub(r"[\s\xa0]", "", pm.group(1)))
                break

        when = dt.datetime(game_date.year, game_date.month, game_date.day, int(hh), int(mm))
        place = ", ".join(p for p in (venue, address) if p) or None
        events.append({
            "source": "Квиз, плиз!", "when": when, "title": title,
            "price": price, "place": place,
        })
    return events


def parse_quizplease_text(text: str, today: dt.date | None = None) -> list[dict]:
    """Квиз, плиз!: сайт несколько раз менял вёрстку, поэтому пробуем по
    очереди актуальный вид и два прежних — берём первый, где нашлись игры."""
    return (
        _parse_quizplease_current_format(text, today)
        or _parse_quizplease_new_format(text, today)
        or _parse_quizplease_old_format(text, today)
    )


def parse_mzgb_text(text: str, today: dt.date | None = None) -> list[dict]:
    """Парсер для MozgoQuiz (krg.mzgb.net). Список строится в браузере и
    сразу весь лежит на главной странице в блоке "Ближайшие игры".
    Формат одной карточки:
        ПОСЛЕЗАВТРА                    <- сколько осталось (может не быть)
        ТЕМАТИКА                       <- тип игры (может не быть)
        18+                            <- название
        17 октября, сб, 17:00          <- дата, день недели, время
        Бочонок                        <- заведение
        Чкалова, 6а                    <- адрес
        3000 KZT
        Регистрация уже идёт
        ЗАРЕГИСТРИРОВАТЬСЯ
    Название у тематических игр короткое ("18+"), поэтому добавляем к
    нему тип игры: "Тематика: 18+"."""
    today = today or dt.date.today()
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    date_re = re.compile(
        r"^(\d{1,2}) ([а-яё]+), (?:пн|вт|ср|чт|пт|сб|вс), (\d{1,2}):(\d{2})$", re.I
    )
    relative_re = re.compile(r"^(СЕГОДНЯ|ЗАВТРА|ПОСЛЕЗАВТРА|ЧЕРЕЗ\b.*)$", re.I)
    price_re = re.compile(r"^([\d\s\xa0]+)\s*(?:KZT|₸|тг|тенге)", re.I)

    events = []
    n = len(lines)
    for i, l in enumerate(lines):
        m = date_re.match(l)
        if not m or i < 1 or i + 2 >= n:
            continue
        day, month_name, hh, mm = m.groups()
        month = MONTHS_RU.get(month_name.lower())
        if not month:
            continue

        title = lines[i - 1]
        # строка перед названием — тип игры ("ТЕМАТИКА", "КЛАССИКА"...),
        # но только если это не надпись "ПОСЛЕЗАВТРА"/"ЗАВТРА" и т.п.
        kind = lines[i - 2] if i >= 2 else ""
        if kind and (relative_re.match(kind) or not kind.isupper() or len(kind) > 30):
            kind = ""
        if kind:
            title = f"{kind.capitalize()}: {title}"

        venue, address = lines[i + 1], lines[i + 2]
        price = None
        for j in range(i + 3, min(i + 6, n)):
            pm = price_re.match(lines[j])
            if pm:
                price = int(re.sub(r"[\s\xa0]", "", pm.group(1)))
                break

        year = _resolve_year(month, int(day), today)
        when = dt.datetime(year, month, int(day), int(hh), int(mm))
        events.append({
            "source": "MozgoQuiz", "when": when, "title": title,
            "price": price, "place": f"{venue}, {address}",
        })
    return events


def _sentence_case(text: str) -> str:
    """"УГАДАЙ МЕЛОДИЮ: ROCK №1" -> "Угадай мелодию: ROCK №1". Текст на сайте
    набран капсом; приводим русские слова к обычному виду, а слова с
    латиницей (ROCK, K-POP) оставляем как есть."""
    words = [w if re.search(r"[A-Za-z]", w) else w.lower() for w in text.split()]
    result = " ".join(words)
    for idx, ch in enumerate(result):
        if ch.isalpha():
            return result[:idx] + ch.upper() + result[idx + 1:]
    return result


def parse_peacequiz_text(text: str, today: dt.date | None = None) -> list[dict]:
    """Парсер для Peace Quiz (peacequizkrg.kz, Tilda). Игры подгружаются
    порциями по кнопке «ещё больше квизов» — её нажимает
    _click_load_more(). Формат одной карточки:
        ТЕОРИЯ БОЛЬШОГО ВЗРЫВА №1
        8 ноября (воскресенье) | 17:00
        3000тг/с игрока
        То место, Абдирова, 5
        ЗАРЕГИСТРИРОВАТЬСЯ
        ПОДРОБНЕЕ
    Названия на сайте набраны капсом, приводим к обычному виду."""
    today = today or _today_almaty()
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    date_re = re.compile(r"^(\d{1,2}) ([а-яё]+) \([а-яё]+\) \| (\d{1,2}):(\d{2})$", re.I)
    price_re = re.compile(r"^([\d\s\xa0]+)\s*(?:тг|тенге|₸|KZT)", re.I)
    buttons = {"ЗАРЕГИСТРИРОВАТЬСЯ", "ПОДРОБНЕЕ"}

    events = []
    n = len(lines)
    for i, l in enumerate(lines):
        m = date_re.match(l)
        if not m or i < 1 or i + 2 >= n:
            continue
        day, month_name, hh, mm = m.groups()
        month = MONTHS_RU.get(month_name.lower())
        if not month:
            continue

        pm = price_re.match(lines[i + 1])
        price = int(re.sub(r"[\s\xa0]", "", pm.group(1))) if pm else None
        place = lines[i + 2]
        if place.upper() in buttons:
            place = None

        year = _resolve_year(month, int(day), today)
        when = dt.datetime(year, month, int(day), int(hh), int(mm))
        events.append({
            "source": "Peace Quiz", "when": when, "title": _sentence_case(lines[i - 1]),
            "price": price, "place": place,
        })
    return events


# Парсеры, которые работают не с видимым текстом, а с исходным HTML страницы
# (например, с данными, встроенными в страницу самим сайтом)
RENDER_HTML_PARSERS = {
    "chillquiz": parse_chillquiz_html,
}

# Парсеры, применяемые к тексту, полученному через рендер в браузере
RENDER_TEXT_PARSERS = {
    "mohito": parse_mohito_text,
    "smuzi": parse_smuzi_text,
    "quizplease": parse_quizplease_text,
    "wowquiz": parse_wowquiz_text,
    "albertparty": parse_albertparty_text,
    "mzgb": parse_mzgb_text,
    "peacequiz": parse_peacequiz_text,
}


def _describe_page(text: str, html: str) -> str:
    """Короткая сводка о том, что вернул сайт: заголовок вкладки, объём
    текста и его начало. Если сайт отдал заглушку вместо расписания
    ("Access denied", "Just a moment", капча), это будет видно прямо в логе,
    без скачивания артефакта."""
    m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.S | re.I)
    title = re.sub(r"\s+", " ", m.group(1)).strip() if m else "—"
    snippet = re.sub(r"\s+", " ", text or "").strip()[:160]
    return f"заголовок вкладки: {title!r}; текста на странице: {len(text or '')} симв.; начало: {snippet!r}"


async def process_html_site(site: dict, html_parser) -> list[dict]:
    """Сайты, у которых расписание лежит в самом HTML (в данных страницы).
    Сначала пробуем обычный HTTP-запрос — он быстрее и не требует браузера;
    если игр там не нашлось (например, сайт отдаёт другую версию страницы
    без браузера) — рендерим через Playwright и парсим уже его HTML."""
    try:
        r = requests.get(site["url"], headers=HEADERS, timeout=30)
        r.raise_for_status()
        events = html_parser(r.text)
        if events:
            print(f"  [+] Данные получены обычным запросом, без браузера. Распарсили {len(events)} игр(ы).")
            return events
        print("  [i] В ответе обычного запроса игр не нашли — пробуем через браузер...")
    except Exception as e:
        print(f"  [i] Обычный запрос не сработал ({e}) — пробуем через браузер...")

    try:
        text, html = await render_with_playwright(site["url"])
    except ModuleNotFoundError:
        print("  [!] Playwright не установлен. Выполните:")
        print("        pip install playwright")
        print("        playwright install chromium")
        return []
    except Exception as e:
        print(f"  [!] Не получилось отрендерить страницу: {e}")
        return []

    # Сохраняем для разбора, если что-то пойдёт не так
    (DEBUG_DIR / f"{site['key']}_rendered.txt").write_text(text, encoding="utf-8")
    (DEBUG_DIR / f"{site['key']}_rendered.html").write_text(html, encoding="utf-8")
    try:
        events = html_parser(html)
    except Exception as e:
        print(f"  [!] Не смогли распарсить HTML: {e}")
        return []
    print(f"  [+] Распарсили {len(events)} игр(ы) через браузер.")
    if not events:
        print(f"      [i] Игр не найдено. {_describe_page(text, html)}")
    return events


async def process_site(site: dict) -> list[dict]:
    print(f"\n=== {site['name']} ({site['url']}) ===")

    html_parser = RENDER_HTML_PARSERS.get(site["key"])
    if html_parser:
        return await process_html_site(site, html_parser)

    # Сайты, где список игр зависит от выбранного в интерфейсе города
    # (а не от URL) — встроенный JSON пропускаем, он покажет не тот
    # город, сразу идём в рендер с кликом по городу.
    city_click = site.get("needs_city_click")
    skip_embedded = city_click or site.get("skip_embedded_json")
    if not skip_embedded:
        embedded = try_fetch_embedded_json(site["url"])
        if embedded:
            out_path = DEBUG_DIR / f"{site['key']}_embedded.json"
            with open(out_path, "w", encoding="utf-8") as f:
                if isinstance(embedded["data"], str):
                    f.write(embedded["data"])
                else:
                    json.dump(embedded["data"], f, ensure_ascii=False, indent=2)
            print(f"  [+] Нашли встроенный JSON-стейт ({embedded['engine']}) -> {out_path}")

            parser = SITE_PARSERS.get(site["key"])
            if parser and isinstance(embedded["data"], dict):
                try:
                    events = parser(embedded["data"])
                    print(f"      Распарсили {len(events)} игр(ы).")
                    return events
                except Exception as e:
                    print(f"      [!] Не смогли распарсить встроенный JSON: {e}")
            else:
                print("      Пришлите этот файл мне — извлеку из него расписание точечно.")
            return []

    if city_click:
        print(f"  [i] Сайт зависит от выбора города в интерфейсе — рендерим через браузер, выбираем «{city_click}»...")
    else:
        print("  [i] Встроенного JSON не нашли, рендерим через браузер (Playwright)...")

    text_parser = RENDER_TEXT_PARSERS.get(site["key"])
    attempts = 1 + int(site.get("retries", 0))
    delay = int(site.get("retry_delay", 20))
    text = html = None
    events: list[dict] = []

    for attempt in range(1, attempts + 1):
        try:
            text, html = await render_with_playwright(
                site["url"], city_click=city_click, load_more=site.get("load_more_selector"),
                wait_regex=site.get("wait_regex"),
            )
        except ModuleNotFoundError:
            print("  [!] Playwright не установлен. Выполните:")
            print("        pip install playwright")
            print("        playwright install chromium")
            return []
        except Exception as e:
            print(f"  [!] Не получилось отрендерить страницу: {e}")
            text = html = None

        if text is not None:
            # Файлы для разбора; при повторных попытках перезаписываем
            (DEBUG_DIR / f"{site['key']}_rendered.txt").write_text(text, encoding="utf-8")
            (DEBUG_DIR / f"{site['key']}_rendered.html").write_text(html, encoding="utf-8")
            if not text_parser:
                break
            try:
                events = text_parser(text)
            except Exception as e:
                print(f"      [!] Не смогли распарсить текст: {e}")
                events = []
            if events:
                break

        if attempt < attempts:
            what = _describe_page(text, html) if text is not None else "страница не загрузилась"
            print(f"  [i] Игр не найдено (попытка {attempt} из {attempts}). {what}")
            print(f"      Пробуем ещё раз через {delay} с...")
            await asyncio.sleep(delay)

    if text is None:
        return []

    print(f"  [+] Сохранили видимый текст -> {DEBUG_DIR / (site['key'] + '_rendered.txt')}")
    print(f"  [+] Сохранили полный HTML   -> {DEBUG_DIR / (site['key'] + '_rendered.html')}")
    if not text_parser:
        print("      Пришлите эти файлы (или хотя бы кусок с расписанием) — доточу парсер.")
        return []
    print(f"      Распарсили {len(events)} игр(ы).")
    if not events:
        print(f"      [i] {_describe_page(text, html)}")
    return events


def print_weekly_summary(events: list[dict]) -> None:
    """Печатает сводку по дням на ближайшую неделю."""
    if not events:
        return
    events = sorted(events, key=lambda e: e["when"])
    today = dt.date.today()
    week_end = today + dt.timedelta(days=7)

    by_day: dict[dt.date, list[dict]] = {}
    for e in events:
        d = e["when"].date()
        if today <= d <= week_end:
            by_day.setdefault(d, []).append(e)

    print("\n" + "=" * 60)
    print("СВОДКА ПО ИГРАМ НА БЛИЖАЙШУЮ НЕДЕЛЮ")
    print("=" * 60)
    if not by_day:
        print("(в собранных данных нет игр на ближайшие 7 дней)")
        return

    weekdays_ru = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]
    for d in sorted(by_day):
        print(f"\n--- {weekdays_ru[d.weekday()]}, {d.strftime('%d.%m.%Y')} ---")
        for e in sorted(by_day[d], key=lambda x: x["when"]):
            time_str = e["when"].strftime("%H:%M")
            price = f", {e['price']}₸" if e.get("price") else ""
            place = f" — {e['place']}" if e.get("place") else ""
            print(f"  {time_str} [{e['source']}] {e['title']}{price}{place}")


def events_to_json(events: list[dict]) -> list[dict]:
    """Готовим события к сериализации в JSON: datetime -> ISO-строка."""
    return [
        {
            "source": e["source"],
            "when": e["when"].isoformat(),
            "title": e["title"],
            "price": e.get("price"),
            "place": e.get("place"),
        }
        for e in sorted(events, key=lambda e: e["when"])
    ]


def save_schedule_json(events: list[dict], path: str = "schedule.json") -> None:
    payload = {
        "generated_at": dt.datetime.now().isoformat(),
        "events": events_to_json(events),
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n[+] Сохранили общий файл расписания -> {path} ({len(events)} игр)")


async def main():
    print("Собираю данные расписаний по 4 сайтам квизов Караганды...")
    print(f"Сегодня: {dt.date.today().isoformat()}")

    all_events: list[dict] = []
    for site in SITES:
        all_events.extend(await process_site(site))

    print_weekly_summary(all_events)
    save_schedule_json(all_events)

    print("\n" + "-" * 60)
    print("Готово. Сырые файлы (для сайтов без готового парсера) — в ./debug/")
    print("Пришлите их мне, и я допишу парсер для оставшихся площадок —")
    print("тогда они тоже появятся в сводке выше.")


if __name__ == "__main__":
    import asyncio

    try:
        # Обычный запуск: python scrape.py (своего event loop ещё нет)
        asyncio.run(main())
    except RuntimeError:
        # Colab / Jupyter: event loop уже запущен ноутбуком,
        # используем nest_asyncio, чтобы можно было запустить наш
        # asyncio-код поверх него.
        import nest_asyncio
        nest_asyncio.apply()
        asyncio.get_event_loop().run_until_complete(main())
