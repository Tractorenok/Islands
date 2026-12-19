# Островок как на iPhone: музыка (обложка, трек, кнопки, текст из lrclib.net или Genius) и уведомления Windows.
# Видео (YouTube и т.п.) не показывает: у них прямоугольная обложка, у музыки — квадратная.
# На паузе через 10 с сворачивается в таблетку (клик — развернуть и нажать ▶).
# Запуск: двойной клик (pythonw, без консоли). Правый клик по островку — меню: «Настройки…» и «Выход».
# Стрелка внизу — свернуть в таблетку, клик по таблетке — развернуть. ✕ — спрятать совсем до следующего трека.
# Клик по уведомлению — скрыть его.
# Полоска под названием — перемотка. Текст отстаёт: клик по строке (следующая строка — сейчас) или колесо мыши (±0.5 с).
# Зависимости Windows: requirements-windows.txt. На Mac этот файл подключает macos/island_mac.py (музыка из браузера).
import asyncio, bisect, ctypes, io, json, math, os, re, sys, threading, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from html.parser import HTMLParser
import tkinter as tk, tkinter.font as tkfont
from datetime import datetime, timezone
from PIL import Image, ImageDraw, ImageOps, ImageTk

WINDOWS = sys.platform == "win32"
if WINDOWS:  # что играет, уведомления — системные API Windows
    from winrt.windows.foundation import Size
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as Manager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status)
    from winrt.windows.storage.streams import Buffer, InputStreamOptions
    from winrt.windows.ui.notifications import KnownNotificationBindings, NotificationKinds
    from winrt.windows.ui.notifications.management import UserNotificationListener, UserNotificationListenerAccessStatus

KEY = "#010203"  # цвет, который Windows делает прозрачным (скруглённые углы)
W, TOP, RADIUS = 400, 68, 22         # развёрнутый островок
BAR_Y, LYR_Y = TOP - 1, TOP + 9      # полоска перемотки и строка текста
MIN_SEEK = 100_000  # 0.01 с в тиках: перемотку ровно на 0:00 браузер молча игнорирует
SMALL_W, SMALL_H = 130, 34           # из такой «таблетки» он вырастает и в неё же сворачивается
OX = 30 if WINDOWS else 0            # на Mac окно по ширине островка: края обрезает само окно
WIN_W, WIN_H = W + 2 * OX, 240       # окно с запасом под отскок пружины; прозрачная часть пропускает клики
NOTE_SECONDS = 5
# база уведомлений Windows: её журнал меняется при каждом новом уведомлении — смотреть на него почти бесплатно
WPN_WAL = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Notifications\wpndatabase.db-wal")
if WINDOWS:
    PREV, PLAY, PAUSE, NEXT, CHEVRON, CLOSE = "\uE892", "\uF5B0", "\uF8AE", "\uE893", "\uE70E", "\uE711"  # Segoe Fluent Icons
    ICONS, REGULAR, SEMIBOLD = "Segoe Fluent Icons", dict(family="Segoe UI"), dict(family="Segoe UI Semibold")
else:  # \uFE0E — значок как символ, а не цветной эмодзи
    PREV, PLAY, PAUSE, NEXT, CHEVRON, CLOSE = "\u23EE\uFE0E", "\u25B6\uFE0E", "\u23F8\uFE0E", "\u23ED\uFE0E", "\u2303", "\u2715"
    ICONS, REGULAR, SEMIBOLD = "Helvetica Neue", dict(family="Helvetica Neue"), dict(family="Helvetica Neue", weight="bold")
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
STAMP = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
WORD_STAMP = re.compile(r"<\d+:\d+(?:\.\d+)?>")  # пословные метки расширенного LRC: убираем, слова считаем сами

# Настройки: JSON-файл, его правит окно «Настройки…» (правый клик по островку)
SETTINGS_PATH = (os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Music Island", "settings.json")
                 if WINDOWS else os.path.expanduser("~/Library/Application Support/Music Island/settings.json"))
SETTINGS_TITLE = "Music Island — настройки"
DEFAULTS = dict(theme="dark", accent="cover", style="floating", position="center", scale=1.0, lyrics=True,
                lyrics_size=12, collapse_after=10, notifications=True,
                src_browsers=True, src_apps=True, src_nowplaying=True)
CHOICES = dict(theme=("dark", "light"), style=("floating", "attached"), position=("left", "center", "right"),
               scale=(0.85, 1.0, 1.2))
RANGES = dict(lyrics_size=(9, 20), collapse_after=(3, 600))
HEX = re.compile(r"#[0-9a-fA-F]{6}")


def clean_settings(raw):
    """Только известные ключи нужного типа и в допустимых пределах: файл могли поправить руками."""
    out = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        value = raw.get(key) if isinstance(raw, dict) else None
        if isinstance(default, bool):
            ok = isinstance(value, bool)
        elif isinstance(default, (int, float)):
            lo, hi = RANGES.get(key, (-math.inf, math.inf))
            ok = isinstance(value, (int, float)) and not isinstance(value, bool) and lo <= value <= hi
        else:
            ok = isinstance(value, str)
        if ok and key in CHOICES:
            ok = value in CHOICES[key]
        if ok and key == "accent":
            ok = value in ("cover", "white") or bool(HEX.fullmatch(value))
        if ok:
            out[key] = value if isinstance(default, bool) else type(default)(value)
    return out


def load_settings():
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return clean_settings(json.load(f))
    except (OSError, ValueError):  # файла ещё нет или он испорчен — настройки по умолчанию
        return dict(DEFAULTS)


def save_settings():
    os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
    tmp = SETTINGS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(SETTINGS, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SETTINGS_PATH)  # целиком или никак: файл не останется записанным наполовину


SETTINGS = load_settings()
OFFSETS_PATH = os.path.join(os.path.dirname(SETTINGS_PATH), "lyrics_offsets.json")


def load_offsets():
    """Сдвиг текста по трекам («артист — название» → секунды), заданный кликом по строке или колесом мыши."""
    try:
        with open(OFFSETS_PATH, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: float(v) for k, v in raw.items() if isinstance(raw, dict) and isinstance(k, str)
            and isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 600}


def save_offsets():
    os.makedirs(os.path.dirname(OFFSETS_PATH), exist_ok=True)
    tmp = OFFSETS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(OFFSETS, f, ensure_ascii=False, indent=2)
    os.replace(tmp, OFFSETS_PATH)


OFFSETS = load_offsets()
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"  # автозапуск Windows для текущего пользователя


def launch_command():
    """Чем Windows запустит островок при входе: собранный exe или pythonw с этим файлом."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return f'"{pythonw}" "{os.path.abspath(__file__)}"'

# Цвета темы: фон, текст, второстепенный текст, недоступная кнопка / дорожка перемотки.
# WHITE — исторически «цвет текста»; в светлой теме он тёмный.
PALETTES = {
    "dark": ((0x1C, 0x1C, 0x1E), (255, 255, 255), (154, 154, 159), (70, 70, 74)),
    "light": ((0xF2, 0xF2, 0xF7), (28, 28, 30), (110, 110, 115), (196, 196, 202)),
}


def set_palette(theme, black=False):
    global BG, BG_RGB, WHITE, GRAY, DIM
    BG_RGB, WHITE, GRAY, DIM = PALETTES[theme]
    if black and theme == "dark":
        BG_RGB = (0, 0, 0)  # островок у выреза камеры MacBook: чисто чёрный, сливается с вырезом
    BG = "#%02x%02x%02x" % BG_RGB


set_palette("dark")


def accent_of(data):
    """Самый насыщенный цвет обложки (как подсветка плеера на iPhone) или None, если обложка серая."""
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB").resize((24, 24))
    except (OSError, TypeError, ValueError):
        return None
    top = sorted(img.getdata(), key=lambda c: max(c) - min(c), reverse=True)[:30]
    avg = tuple(round(sum(c[i] for c in top) / len(top)) for i in range(3))
    return avg if max(avg) - min(avg) >= 40 else None


def readable(rgb, light):
    """Акцент, заметный на фоне: на тёмном фоне — не темнее 210, на светлом — не светлее 150."""
    hi = max(rgb) or 1
    k = (min(hi, 150) if light else max(hi, 210)) / hi
    return tuple(min(255, round(c * k)) for c in rgb)


def shape(kind, cx, cy, r):
    """Кнопки на Mac фигурами (точки многоугольников): ▶ ⏸ ⏭ ⏮ как на iPhone. Чёткие и на Retina."""
    if kind == "play":
        return [(cx - 0.75 * r, cy - r, cx + r, cy, cx - 0.75 * r, cy + r)]
    if kind == "pause":
        return [(x - 0.28 * r, cy - r, x + 0.28 * r, cy - r, x + 0.28 * r, cy + r, x - 0.28 * r, cy + r)
                for x in (cx - 0.5 * r, cx + 0.5 * r)]
    sign = 1 if kind == "next" else -1  # два треугольника: вправо — следующий, влево — предыдущий
    return [(cx + sign * (dx - r), cy - 0.75 * r, cx + sign * dx, cy, cx + sign * (dx - r), cy + 0.75 * r)
            for dx in (0, r)]


def round_rect(x0, y0, x1, y1, r):
    """Точки скруглённого прямоугольника для create_polygon(smooth=True): векторный фон, чёткий на Retina."""
    return (x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
            x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0)


def parse_lrc(text):
    out = []
    for line in (text or "").splitlines():
        words = WORD_STAMP.sub("", STAMP.sub("", line)).strip()
        out += [(int(m) * 60 + float(s), words) for m, s in STAMP.findall(line)]
    return sorted(out)


def lyric_state(lyrics, pos):
    """(номер строки, текст, начало, начало следующей, следующая непустая строка) или None, если текста нет."""
    if not lyrics:
        return None
    i = bisect.bisect_right(lyrics, pos, key=lambda l: l[0]) - 1
    t0 = lyrics[i][0] if i >= 0 else 0.0
    t1 = lyrics[i + 1][0] if i + 1 < len(lyrics) else t0 + 5
    nxt = next((l for _, l in lyrics[i + 1:] if l), "")
    return i, (lyrics[i][1] if i >= 0 else "") or "♪", t0, t1, nxt


def line_at(lyrics, pos):
    st = lyric_state(lyrics, pos)
    return st[1] if st else ""


def word_progress(words, t0, t1, pos):
    """Сколько спето каждого слова (0..1). У строки есть только время начала, поэтому слова идут
    в темпе речи (~0.07 с на букву), но строка успевает «спеться» до начала следующей."""
    total = sum(len(w) + 1 for w in words) or 1
    dur = max(0.3, min(t1 - t0, 0.6 + 0.07 * total))
    out, done = [], 0
    for w in words:
        a, b = t0 + dur * done / total, t0 + dur * (done + len(w)) / total
        out.append(min(1.0, max(0.0, (pos - a) / max(b - a, 1e-3))))
        done += len(w) + 1
    return out


POOL = ThreadPoolExecutor(6)  # сетевые запросы за текстом идут одновременно, а не по очереди


def lrclib(ep, params, duration):
    try:
        data = json.loads(http_get(f"https://lrclib.net/api/{ep}?" + urllib.parse.urlencode(params)))
    except (OSError, ValueError):  # 404 = не нашли, сеть упала = просто без текста
        return []
    found = [i for i in (data if isinstance(data, list) else [data]) if i.get("syncedLyrics")]
    if not found:
        return []
    best = min(found, key=lambda i: abs((i.get("duration") or 0) - duration))  # ближайшая по длительности версия
    return parse_lrc(best["syncedLyrics"])


# одинаково выглядящие буквы: плеер может прислать «4К» (русская К), а в базе текстов — «4K» (латинская)
CYR, LAT = "АВЕКМНОРСТХаеорсух", "ABEKMHOPCTXaeopcyx"
TO_LAT, TO_CYR = str.maketrans(CYR, LAT), str.maketrans(LAT, CYR)


def lookalikes(text):
    """Сам текст и его варианты, где похожие буквы заменены на латинские / на русские (без повторов)."""
    return list(dict.fromkeys((text, text.translate(TO_LAT), text.translate(TO_CYR))))


def fetch_lyrics(title, artist, album, duration):
    reqs = [("get", dict(track_name=title, artist_name=artist, album_name=album, duration=round(duration)))] if duration else []
    reqs += [("search", dict(track_name=title, artist_name=artist)), ("search", dict(q=f"{artist} {title}"))]
    reqs += [("search", dict(track_name=title, artist_name=a)) for a in lookalikes(artist)[1:]]
    futures = [POOL.submit(lrclib, ep, params, duration) for ep, params in reqs]
    return next((r for r in (f.result() for f in futures) if r), [])  # первый по точности, но ждём параллельно


def http_get(url, ua="music-island/1.0"):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": ua}), timeout=5) as r:
        return r.read()


class GeniusLyrics(HTMLParser):
    """Текст из блоков data-lyrics-container, без шапки (data-exclude-from-selection)."""
    VOID = {"br", "img", "hr", "input", "meta", "link", "wbr", "source", "area", "col", "embed"}

    def __init__(self):
        super().__init__()
        self.out, self.depth, self.skip = [], 0, 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "br" and self.depth and not self.skip:
            self.out.append("\n")
        if tag in self.VOID:
            return
        if self.depth:
            self.depth += 1
            if self.skip or a.get("data-exclude-from-selection") == "true":
                self.skip += 1
        elif a.get("data-lyrics-container") == "true":
            self.depth = 1
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.VOID or not self.depth:
            return
        self.depth -= 1
        self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if self.depth and not self.skip:
            self.out.append(data)


def genius_lines(html):
    parser = GeniusLyrics()
    parser.feed(html)
    lines = (l.strip() for l in "".join(parser.out).splitlines())
    return [l for l in lines if l and not (l.startswith("[") and l.endswith("]"))]  # без [Куплет 1] и т.п.


def spread_between(lines, start, stop):
    """Строки без таймингов: раскладываем по длине между start и stop."""
    total, out, t = sum(map(len, lines)) or 1, [], start
    for line in lines:
        out.append((t, line))
        t += (stop - start) * len(line) / total
    return out


def spread(lines, duration):
    # shortcut: у Genius нет таймингов — строки раскладываются по длине с самого начала до 95% трека
    # (многие треки начинаются сразу с припева; вступление догоняется кликом по строке). Точно — только с lrclib
    return spread_between(lines, 0.0, duration * 0.95) if lines and duration else []


def same_line(a, b):
    norm = lambda s: " ".join(re.findall(r"\w+", s.lower().replace("ё", "е")))
    return SequenceMatcher(None, norm(a), norm(b)).ratio() >= 0.6


def patch_with_genius(synced, lines):
    """lrclib иногда подписывает вступление или концовку не тем (разговорный сэмпл вместо припева).
    Если начало/конец lrclib не совпадает с Genius ни одной строкой, а у Genius там свои строки —
    берём их, разложив по тому же отрезку времени. Совпавшая середина остаётся с точными таймингами."""
    sung = [i for i, (_, line) in enumerate(synced) if line]
    match = {i: [j for j, g in enumerate(lines) if same_line(synced[i][1], g)] for i in sung}
    hits = [i for i in sung if match[i]]
    if not hits:
        return synced
    first, last = hits[0], hits[-1]
    j0, j1 = match[first][0], match[last][-1]
    head = spread_between(lines[:j0], synced[sung[0]][0], synced[first][0]) if first != sung[0] and j0 else synced[:first]
    after = next((i for i in range(sung[-1] + 1, len(synced))), None)  # пустая строка-конец после последней
    stop = synced[after][0] if after is not None else synced[sung[-1]][0] + 4
    tail_lines = lines[j1 + 1:]
    if last != sung[-1] and tail_lines:
        tail = spread_between(tail_lines, synced[last + 1][0], stop) + synced[after:] if after is not None else \
            spread_between(tail_lines, synced[last + 1][0], stop)
    else:
        tail = synced[last + 1:]
    return head + synced[first:last + 1] + tail


def genius_song_lines(title, artist):
    try:
        data = json.loads(http_get("https://genius.com/api/search/multi?" + urllib.parse.urlencode({"q": f"{artist} {title}"}), BROWSER_UA))
        hits = [h["result"] for sec in data["response"]["sections"] for h in sec["hits"] if h["type"] == "song"]
        a, t = artist.lower(), title.lower()
        song = next((h for h in hits if (a in h["artist_names"].lower() or h["primary_artist"]["name"].lower() in a)
                     and (t in h["title"].lower() or h["title"].lower() in t)), None)
        return genius_lines(http_get(song["url"], BROWSER_UA).decode("utf-8", "replace")) if song else []
    except (OSError, ValueError, KeyError, TypeError):  # сеть, другой формат ответа: просто без текста
        return []


def is_square(data):
    try:
        w, h = Image.open(io.BytesIO(data)).size
    except OSError:  # нет/битая картинка — не повод прятать музыку
        return True
    return abs(w - h) <= 0.1 * max(w, h)


async def read_stream(ref):
    stream = await ref.open_read_async()
    buf = Buffer(stream.size)
    await stream.read_async(buf, buf.capacity, InputStreamOptions.READ_AHEAD)
    return bytes(buf)


async def read_note(n):
    visual = n.notification.visual  # старые шаблоны тостов (ToastText02 и т.п.) не имеют ToastGeneric
    binding = visual.get_binding(KnownNotificationBindings.toast_generic) or next(iter(visual.bindings), None)
    texts = [t.text for t in binding.get_text_elements()] if binding else []
    info = n.app_info.display_info
    logo = info.get_logo(Size(64, 64))  # у части приложений иконки нет
    try:
        icon = await read_stream(logo) if logo else None
    except OSError:
        icon = None
    return info.display_name, (texts or [""])[0], " ".join(texts[1:]), icon


class Player:
    """Фоновый поток: опрашивает Windows (что играет, новые уведомления) и держит состояние для окна."""

    def __init__(self):
        self.session, self.title, self.artist, self.cover, self.lyrics = None, "", "", None, []
        self.playing, self.paused_at, self.version, self.notes, self.can = False, 0.0, 0, [], (True, True)
        self.is_music, self.changed_at, self.lyrics_asked, self.decided = None, 0.0, False, False
        self.end, self.can_seek, self.cache = 0.0, False, {}
        self.anchor, self._tl = (0.0, time.monotonic()), None
        self.loop = asyncio.new_event_loop()
        for watcher in (self.watch_media(), self.watch_notes()):  # отдельные задачи: сбой одной не гасит другую
            self.loop.create_task(watcher)
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def position(self):
        pos, t = self.anchor
        return pos + (time.monotonic() - t) if self.playing else pos

    def command(self, name):
        if self.session:
            asyncio.run_coroutine_threadsafe(self._call(self.session, name), self.loop)

    async def _call(self, s, name):
        c = s.get_playback_info().controls
        if name == "toggle":
            await s.try_toggle_play_pause_async()
        elif name == "next" and c.is_next_enabled:
            await s.try_skip_next_async()
        elif name == "prev" and c.is_previous_enabled:
            await s.try_skip_previous_async()
        elif name == "prev" and c.is_playback_position_enabled:
            await s.try_change_playback_position_async(MIN_SEEK)  # как на iPhone: в начало трека
        else:  # плеер запретил переключение через Windows: пробуем медиа-клавишу
            vk = 0xB0 if name == "next" else 0xB1  # VK_MEDIA_NEXT_TRACK / VK_MEDIA_PREV_TRACK
            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
            ctypes.windll.user32.keybd_event(vk, 0, 2, 0)

    async def watch_media(self):
        mgr = await Manager.request_async()
        while True:
            try:
                await self.update(mgr)
            except OSError:  # сессия закрылась посреди чтения: следующий опрос всё поправит
                pass
            await asyncio.sleep(0.5)

    async def watch_notes(self):
        listener = UserNotificationListener.current
        try:
            if await listener.request_access_async() != UserNotificationListenerAccessStatus.ALLOWED:
                return  # выключено в Параметры → Конфиденциальность → Уведомления: островок будет только музыкальным
            seen = {n.id for n in await listener.get_notifications_async(NotificationKinds.TOAST)}
        except OSError:
            return
        last, checked = None, time.monotonic()
        while True:
            await asyncio.sleep(1)
            try:
                st = os.stat(WPN_WAL)
                stamp = (st.st_mtime_ns, st.st_size)
            except OSError:
                stamp = None  # файла нет: тогда просто спрашиваем раз в 3 с
            idle = time.monotonic() - checked
            # список уведомлений дорогой (~25 мс процессора): берём его, только если база изменилась (и раз в 30 с на всякий случай)
            if not (stamp != last or (stamp is None and idle > 3) or idle > 30):
                continue
            last, checked = stamp, time.monotonic()
            try:
                current = await listener.get_notifications_async(NotificationKinds.TOAST)
            except OSError:
                continue
            for n in current:
                if n.id not in seen:
                    seen.add(n.id)
                    if not SETTINGS["notifications"]:  # выключены в настройках: только помечаем как виденные
                        continue
                    try:
                        self.notes.append(await read_note(n))
                    except OSError:  # приложение закрыло уведомление, пока читали
                        pass

    async def update(self, mgr):
        s = self.session = mgr.get_current_session()
        if not s:
            self.title, self.playing = "", False
            return
        props = await s.try_get_media_properties_async()
        info, tl = s.get_playback_info(), s.get_timeline_properties()
        end = self.end = tl.end_time.total_seconds()
        if (props.title, props.artist) != (self.title, self.artist):
            self.title, self.artist, self.cover, self.lyrics = props.title, props.artist, None, []
            # is_music не сбрасываем: иначе островок прячется на секунду, пока ждём новую обложку
            self.changed_at, self.lyrics_asked, self.decided = time.monotonic(), False, False
            self.version += 1
        waited = time.monotonic() - self.changed_at
        # браузер сначала меняет название, а картинку ещё отдаёт от прошлого трека: первые 5 с перечитываем обложку
        if props.thumbnail and (self.cover is None or waited < 5):
            cover = await read_stream(props.thumbnail)
            if cover != self.cover:
                self.cover, self.version = cover, self.version + 1
                if self.decided:
                    self.is_music = is_square(cover)
        # музыка или видео решаем по обложке (квадратная = музыка), дав ей полсекунды прийти
        if not self.decided and waited > 0.6:
            self.is_music, self.decided = self.cover is None or is_square(self.cover), True
        # текст ищем сразу при смене трека, если до этого играла музыка (не ждём обложку); видео — не ищем
        if self.is_music and not self.lyrics_asked:
            self.lyrics_asked = True
            self.loop.run_in_executor(None, self._load_lyrics, props.title, props.artist, props.album_title, end)

        c = info.controls
        self.can = (c.is_previous_enabled or c.is_playback_position_enabled, c.is_next_enabled)
        self.can_seek = c.is_playback_position_enabled
        playing, now = info.playback_status == Status.PLAYING, time.monotonic()
        if (tl.position, tl.last_updated_time) != self._tl:  # плеер сообщил новую позицию
            self._tl = (tl.position, tl.last_updated_time)
            pos = tl.position.total_seconds()
            if playing and tl.last_updated_time.year > 2000:  # позиция была на момент last_updated_time
                pos += max(0.0, (datetime.now(timezone.utc) - tl.last_updated_time).total_seconds())
            pos = min(pos, end) if end else pos
            if not (playing and self.playing and abs(pos - self.position()) < 0.5):  # мелкие поправки не применяем: текст не дёргается
                self.anchor = (pos, now)
        elif playing != self.playing:  # пауза/плей без новой позиции: замораживаем/продолжаем свои часы
            self.anchor = (self.position(), now)
        if self.playing and not playing:
            self.paused_at = now
        self.playing = playing

    def shift_lyrics(self, seconds=None):
        """Ручная подгонка текста (у Genius нет таймингов): без аргумента — следующая строка начинается сейчас."""
        pos = self.position()
        if seconds is None:
            nxt = next((t for t, _ in self.lyrics if t > pos), None)
            if nxt is None:
                return
            seconds = pos - nxt
        self.lyrics = [(t + seconds, line) for t, line in self.lyrics]
        # запоминаем: в следующий раз этот трек начнётся уже с подогнанным текстом
        track = f"{self.artist} — {self.title}"
        OFFSETS[track] = round(OFFSETS.get(track, 0.0) + seconds, 2)
        if not OFFSETS[track]:
            del OFFSETS[track]
        try:
            save_offsets()
        except OSError:
            pass

    def seek(self, seconds):
        if self.session and self.can_seek:
            self.anchor = (seconds, time.monotonic())  # сразу двигаем свои часы, не дожидаясь плеера
            asyncio.run_coroutine_threadsafe(self._seek(self.session, max(MIN_SEEK, round(seconds * 10_000_000))), self.loop)

    async def _seek(self, s, ticks):
        await s.try_change_playback_position_async(ticks)

    def _load_lyrics(self, title, artist, album, end):
        key = (title, artist)
        lyrics = self.cache.get(key)
        if lyrics is None:
            genius = POOL.submit(genius_song_lines, title, artist)  # Genius ищем параллельно с lrclib
            lyrics = fetch_lyrics(title, artist, album, end)
            if lyrics:  # сначала сразу показываем lrclib, потом сверяем начало/конец с Genius
                self._show_lyrics(key, lyrics)
                lyrics = patch_with_genius(lyrics, genius.result())
            else:
                lines = genius.result()
                for _ in range(40):  # длительность браузер иногда сообщает позже, а без неё строки Genius не разложить
                    if self.end or key != (self.title, self.artist):
                        break
                    time.sleep(0.5)
                lyrics = spread(lines, self.end)
            self.cache[key] = lyrics  # повтор трека — текст сразу
        self._show_lyrics(key, lyrics)

    def _show_lyrics(self, key, lyrics):
        offset = OFFSETS.get(f"{key[1]} — {key[0]}", 0.0)
        lyrics = [(t + offset, line) for t, line in lyrics] if offset else lyrics
        if key == (self.title, self.artist) and lyrics != self.lyrics:
            self.lyrics = lyrics
            self.version += 1


def guid(text):
    buf = (ctypes.c_byte * 16)()
    ctypes.oledll.ole32.CLSIDFromString(text, ctypes.byref(buf))
    return buf


def com(obj, index, *argtypes):
    """Метод COM-объекта по номеру в его таблице (без лишних библиотек)."""
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return lambda *a: ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)(table[index])(obj, *a)


class AudioMeter:
    """Громкость звука на динамиках прямо сейчас (как индикатор в микшере громкости Windows)."""

    def __init__(self):
        ctypes.windll.ole32.CoInitialize(None)
        enum, dev, self.meter = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        ctypes.oledll.ole32.CoCreateInstance(ctypes.byref(guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")), None, 23,
                                             ctypes.byref(guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")), ctypes.byref(enum))
        try:
            com(enum, 4, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(0, 1, ctypes.byref(dev))
            com(dev, 3, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
                ctypes.byref(guid("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")), 23, None, ctypes.byref(self.meter))
        finally:
            for obj in (dev, enum):
                if obj:
                    com(obj, 2)()

    def peak(self):
        value = ctypes.c_float()
        com(self.meter, 3, ctypes.POINTER(ctypes.c_float))(ctypes.byref(value))
        return value.value

    def close(self):
        com(self.meter, 2)()


def fit(text, font, width):
    if font.measure(text) <= width:
        return text
    while text and font.measure(text + "…") > width:
        text = text[:-1]
    return text + "…"


def mix(rgb, a):
    return "#%02x%02x%02x" % tuple(round(b + (c - b) * a) for c, b in zip(rgb, BG_RGB))


def rounded(data, size, radius):
    try:
        img = ImageOps.fit(Image.open(io.BytesIO(data)).convert("RGB"), (size, size))
    except (OSError, TypeError):  # нет картинки или битая
        img = Image.new("RGB", (size, size), "#3a3a3c")
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size * 4 - 1, size * 4 - 1), radius * 4, fill=255)
    out = Image.new("RGB", (size, size), BG)
    out.paste(img, mask=mask.resize((size, size), Image.LANCZOS))
    return out


class Island:
    def __init__(self, player):
        self.p, self.mode, self.alpha, self.win_a, self.shown = player, None, 0.0, 0.0, False
        self.note, self.note_until, self.version, self.line, self.lyr_a, self.lyr_dy = None, 0, -1, None, 1.0, 0.0
        self.collapsed, self.pause_open = False, False  # pause_open: развернули таблетку на паузе
        self.hidden_track = None  # ✕: этот трек не показываем совсем — до следующего
        self.settings_win, self.accent, self.pad, self.btn_roles = None, WHITE, 0, None
        self.scale = SETTINGS["scale"]  # размер меняется только после перезапуска
        set_palette(SETTINGS["theme"], self.black())
        self.root = root = tk.Tk()
        root.title("Music Island")
        if not WINDOWS:
            root.tk.call("tk", "scaling", 96 / 72)  # те же размеры шрифтов, что на Windows
        self.s = (root.winfo_fpixels("1i") / 96 if WINDOWS else 1.0) * self.scale
        px, pt = self.px, self.pt
        self.size, self.vel, self.drawn, self.painted = [px(SMALL_W), px(SMALL_H)], [0.0, 0.0], None, None
        root.overrideredirect(True)
        if WINDOWS:
            root.attributes("-topmost", True, "-transparentcolor", KEY, "-alpha", 0.0)
        else:  # на Mac у окна настоящая прозрачность
            root.attributes("-topmost", True, "-transparent", True, "-alpha", 0.0)
            root.config(bg="systemTransparent")
        root.withdraw()
        self.c = c = tk.Canvas(root, bg=KEY if WINDOWS else "systemTransparent", highlightthickness=0,
                               width=px(WIN_W), height=px(WIN_H))
        c.pack()
        self.place()

        if WINDOWS:
            regular, semibold = REGULAR, SEMIBOLD
        else:  # системный шрифт Mac (SF), как у остального интерфейса
            family = tkfont.nametofont("TkDefaultFont").actual("family")
            regular, semibold = dict(family=family), dict(family=family, weight="bold")
        self.f_title = tkfont.Font(size=pt(10), **semibold)
        self.f_small = tkfont.Font(size=pt(9), **regular)
        # цвет элемента задаётся ролью (fg, gray, dim, accent): смена темы просто перекрашивает всё по ролям
        self.colors, self.plain = {}, []  # plain — залитые цветом фона: их перекрашиваем при смене темы

        def text(x, y, role, tag, **kw):
            item = c.create_text(px(OX + x), px(y), fill=BG, tags=tag, state="hidden", **kw)
            self.colors[item] = role
            return item

        if WINDOWS:
            self.bg = c.create_image(0, 0, anchor="nw")
        else:  # фон фигурой, а не картинкой: картинки Tk на Retina размыты
            self.bg = c.create_polygon(0, 0, 0, 0, 0, 0, smooth=True, fill=BG, outline="")
        # музыка
        self.cov = c.create_image(px(OX + 12), px(12), anchor="nw", tags="music", state="hidden")
        self.ttl = text(66, 14, "fg", "music", anchor="nw", font=self.f_title)
        self.art = text(66, 35, "gray", "music", anchor="nw", font=self.f_small)
        self.buttons = {}
        for x, glyph, cmd, size in ((W - 96, PREV, "prev", 13), (W - 60, PAUSE, "toggle", 17), (W - 24, NEXT, "next", 13)):
            tag = "b_" + cmd
            if WINDOWS:
                items = [text(x, 34, "fg", ("music", tag), text=glyph, font=(ICONS, pt(size)))]
            else:  # символы ⏮⏸⏭ в шрифтах Mac разные и мелкие — рисуем фигурами
                hit = c.create_rectangle(px(OX + x - 14), px(34 - 14), px(OX + x + 14), px(34 + 14), fill=BG, width=0,
                                         tags=("music", tag), state="hidden")  # зона клика больше самой фигуры
                self.plain.append(hit)
                items = []
                for kind in (("play", "pause") if cmd == "toggle" else (cmd,)):
                    for points in shape(kind, px(OX + x), px(34), px(size * 0.5)):
                        items.append(c.create_polygon(*points, fill=BG, outline="", tags=("music", tag, "g_" + kind),
                                                      state="hidden"))
                        self.colors[items[-1]] = "fg"
            self.buttons[cmd] = items
            c.tag_bind(tag, "<Button-1>", lambda e, n=cmd: self.p.command(n))
        self.f_lyr = tkfont.Font(size=pt(SETTINGS["lyrics_size"]), **semibold)
        self.words, self.line_key, self.lyr_state, self.lyr_h, self.pos = [], None, None, 0, 0.0
        self.glyph, self.alpha_set, self.singing, self.row_w, self.overflow, self.scroll = None, None, False, 0, 0, 0.0
        self.scrolling, self.old_words, self.placed = False, [], (0, 0)
        # маски по бокам строки текста: цвет фона внутри островка и прозрачный снаружи — так длинная строка обрезается
        self.masks = [(c.create_rectangle(0, 0, 0, 0, fill=color, width=0, tags="mask", state="hidden"), px(x0), px(x1))
                      for x0, x1, color in ((0, OX, KEY), (OX, OX + 16, BG), (OX + W - 16, OX + W, BG), (OX + W, WIN_W, KEY))]
        self.plain += [self.masks[1][0], self.masks[2][0]]
        self.masked, self.mask_y = False, None
        # полоска перемотки: •────●────•  (клик — перейти, тянуть — ползунок за мышью)
        self.bar_x0, self.bar_x1, self.drag, self.bar_at = px(OX + 16), px(OX + W - 16), None, None
        hit = c.create_rectangle(self.bar_x0 - px(6), px(BAR_Y - 7), self.bar_x1 + px(6), px(BAR_Y + 7),
                                 fill=BG, width=0, tags="music", state="hidden")  # невидимая зона, чтобы легко попасть
        self.plain.append(hit)
        self.bar_bg = c.create_line(self.bar_x0, px(BAR_Y), self.bar_x1, px(BAR_Y), width=px(3), capstyle="round",
                                    fill=BG, tags="music", state="hidden")
        self.bar_fg = c.create_line(self.bar_x0, px(BAR_Y), self.bar_x0, px(BAR_Y), width=px(3), capstyle="round",
                                    fill=BG, tags="music", state="hidden")
        self.knob = c.create_oval(0, 0, 0, 0, width=0, fill=BG, tags="music", state="hidden")
        self.colors.update({self.bar_bg: "dim", self.bar_fg: "accent", self.knob: "accent"})
        for item in (hit, self.bar_bg, self.bar_fg, self.knob):
            c.tag_bind(item, "<Button-1>", self.drag_bar)
            c.tag_bind(item, "<B1-Motion>", self.drag_bar)
            c.tag_bind(item, "<ButtonRelease-1>", self.drop_bar)
        self.hide = text(W / 2, 0, "gray", "music", text=CHEVRON, font=(ICONS, pt(9)))
        c.tag_bind(self.hide, "<Button-1>", lambda e: setattr(self, "collapsed", True))
        # свёрнутый: маленькая таблетка, клик — развернуть
        self.eq = [c.create_line(0, 0, 0, 0, width=px(3), capstyle="round", fill=BG, tags="mini", state="hidden")
                   for _ in range(7)]  # полоски цвета обложки, «играют» под громкость звука
        self.colors.update({bar: "accent" for bar in self.eq})
        self.meter, self.level = None, 0.0
        c.tag_bind(self.bg, "<Button-1>", lambda e: self.expand() if self.mode == "mini" else None)
        c.tag_bind("mini", "<Button-1>", lambda e: None if "x" in c.gettags("current") else self.expand())
        # ✕ — спрятать совсем, чтобы не перекрывал, например, вкладки браузера; вернётся со следующим треком
        self.close = text(W - 22, 0, "gray", "music", text=CLOSE, font=(ICONS, pt(8)))
        mini_close = text(W / 2 + 50, SMALL_H / 2, "gray", ("mini", "x"), text=CLOSE, font=(ICONS, pt(8)))
        for item in (self.close, mini_close):
            c.tag_bind(item, "<Button-1>", lambda e: setattr(self, "hidden_track", (self.p.title, self.p.artist)))
        # уведомление
        self.icon = c.create_image(px(OX + 12), px(14), anchor="nw", tags="note", state="hidden")
        self.n_app = text(66, 10, "gray", "note", anchor="nw", font=self.f_small)
        self.n_title = text(66, 28, "fg", "note", anchor="nw", font=self.f_title)
        self.n_body = text(66, 49, "gray", "note", anchor="nw", width=px(W - 80), font=self.f_small)
        self.cov_src, self.icon_src, self.imgs = None, None, {}
        c.tag_bind("note", "<Button-1>", lambda e: setattr(self, "note_until", 0))
        self.menu = tk.Menu(root, tearoff=0)
        self.menu.add_command(label="Настройки…", command=self.open_settings)
        self.menu.add_separator()
        self.menu.add_command(label="Выход", command=root.destroy)
        for button in ("<Button-3>",) if WINDOWS else ("<Button-2>", "<Button-3>"):  # правый клик на Mac — Button-2
            c.bind(button, lambda e: self.menu.tk_popup(e.x_root, e.y_root))
        # текст отстаёт/спешит: клик по строке — «следующая строка поётся сейчас», колесо — сдвиг на ±0.5 с
        c.tag_bind("lw", "<Button-1>", lambda e: self.p.shift_lyrics())
        c.bind("<MouseWheel>", lambda e: self.p.shift_lyrics(-0.5 if e.delta > 0 else 0.5) if self.mode == "music" else None)
        self.frame()

    def pt(self, v):
        return max(1, round(v * self.scale))

    def rgb(self, role):
        return {"fg": WHITE, "gray": GRAY, "dim": DIM, "accent": self.accent}[role]

    # то, что на Mac переопределяет island_mac.py
    def black(self):  # чёрный фон, чтобы слиться с вырезом камеры
        return False

    def notch(self):  # высота выреза камеры: прилегающий островок начинается под ним
        return 0

    def top_margin(self):  # отступ плавающего островка от верха экрана
        return self.px(8)

    def activate(self):  # вывести окно настроек на передний план
        pass

    def can_autostart(self):
        return True

    def autostart(self):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                winreg.QueryValueEx(key, "MusicIsland")
            return True
        except OSError:
            return False

    def set_autostart(self, on):
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if on:
                winreg.SetValueEx(key, "MusicIsland", 0, winreg.REG_SZ, launch_command())
            else:
                try:
                    winreg.DeleteValue(key, "MusicIsland")
                except FileNotFoundError:
                    pass

    def place(self):
        """Окно по настройкам: слева / по центру / справа; плавающий или прилегающий к верху экрана."""
        px, sw = self.px, self.root.winfo_screenwidth()
        attached = SETTINGS["style"] == "attached"
        self.pad = self.notch() if attached else 0
        x = {"left": px(16 - OX), "right": sw - px(WIN_W) - px(16 - OX)}.get(SETTINGS["position"], (sw - px(WIN_W)) // 2)
        self.root.geometry(f"{px(WIN_W)}x{px(WIN_H)}+{x}+{0 if attached else self.top_margin()}")
        # содержимое сдвигаем под вырез прокруткой холста — координаты элементов не меняются
        self.c.configure(scrollregion=(0, -self.pad, px(WIN_W), px(WIN_H) - self.pad))
        self.c.yview_moveto(0)
        self.drawn = None

    def apply_settings(self):
        set_palette(SETTINGS["theme"], self.black())
        for item in self.plain:
            self.c.itemconfig(item, fill=BG)
        self.f_lyr.configure(size=self.pt(SETTINGS["lyrics_size"]))
        self.line_key = None  # перестроить строку текста
        self.version = -1     # перерисовать обложку (её углы — цвета фона) и пересчитать акцент
        self.painted = self.drawn = None
        self.place()

    def open_settings(self):
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.deiconify()
            self.settings_win.lift()
            self.activate()
            return
        from tkinter import colorchooser, ttk
        win = self.settings_win = tk.Toplevel(self.root)
        win.title(SETTINGS_TITLE)
        win.resizable(False, False)
        win.attributes("-topmost", True)
        frame = ttk.Frame(win, padding=16)
        frame.pack(fill="both", expand=True)
        rows = iter(range(100))

        def bind(key):
            default = DEFAULTS[key]
            kind = (tk.BooleanVar if isinstance(default, bool) else tk.DoubleVar if isinstance(default, float)
                    else tk.IntVar if isinstance(default, int) else tk.StringVar)
            var = kind(win, value=SETTINGS[key])

            def store(*_):
                try:
                    value = var.get()
                except tk.TclError:  # в поле числа пока стёрли цифры
                    return
                if clean_settings({**SETTINGS, key: value})[key] != value:  # вне допустимых значений
                    return
                SETTINGS[key] = value
                try:
                    save_settings()
                except OSError:  # не смогли записать — настройки всё равно действуют до выхода
                    pass
                self.apply_settings()
            var.trace_add("write", store)
            return var

        def label(text):
            row = next(rows)
            ttk.Label(frame, text=text).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=4)
            box = ttk.Frame(frame)
            box.grid(row=row, column=1, sticky="w", pady=4)
            return box

        def radios(text, key, options):
            box, var = label(text), bind(key)
            for value, caption in options:
                ttk.Radiobutton(box, text=caption, value=value, variable=var).pack(side="left", padx=(0, 10))
            return box, var

        def check(text, key):
            ttk.Checkbutton(label(""), text=text, variable=bind(key)).pack(side="left")

        def spin(text, key, suffix):
            box = label(text)
            lo, hi = RANGES[key]
            ttk.Spinbox(box, from_=lo, to=hi, width=5, textvariable=bind(key)).pack(side="left")
            ttk.Label(box, text=suffix).pack(side="left", padx=(6, 0))

        radios("Тема", "theme", (("dark", "Тёмная"), ("light", "Светлая")))
        box, accent = radios("Цвет", "accent", (("cover", "Из обложки"), ("white", "Без цвета")))

        def pick():
            chosen = colorchooser.askcolor(parent=win, title="Цвет островка")[1]
            if chosen:
                accent.set(chosen.lower())
        ttk.Button(box, text="Свой цвет…", command=pick).pack(side="left")
        radios("Вид", "style", (("floating", "Плавающий"), ("attached", "У верхнего края")))
        radios("Положение", "position", (("left", "Слева"), ("center", "По центру"), ("right", "Справа")))
        radios("Размер", "scale", ((0.85, "Маленький"), (1.0, "Обычный"), (1.2, "Большой")))
        ttk.Label(frame, text="Размер меняется после перезапуска", foreground="gray").grid(
            row=next(rows), column=1, sticky="w")
        check("Показывать текст песен", "lyrics")
        spin("Шрифт текста", "lyrics_size", "pt")
        spin("Сворачивать на паузе через", "collapse_after", "с")
        if WINDOWS:
            check("Показывать уведомления Windows", "notifications")
        else:
            check("Браузеры (Safari, Chrome, Brave, Edge, Firefox)", "src_browsers")
            check("Spotify и «Музыка»", "src_apps")
            check("Другие плееры (Яндекс Музыка и др.)", "src_nowplaying")
        auto = tk.BooleanVar(win, value=self.autostart())

        def toggle_auto(*_):
            try:
                self.set_autostart(auto.get())
            except OSError:
                auto.set(self.autostart())
        auto.trace_add("write", toggle_auto)
        start = ttk.Checkbutton(label(""), text="Запускать вместе с системой", variable=auto)
        start.pack(side="left")
        if not self.can_autostart():
            start.state(["disabled"])
        self.activate()

    def px(self, v):
        return round(v * self.s)

    def frame(self):
        p, now, c = self.p, time.monotonic(), self.c
        if self.note and now > self.note_until:
            self.note = None
        if not self.note and p.notes and self.mode != "note":  # следующее — только когда прошлое погасло
            self.note = p.notes.pop(0)
            self.show_note(self.note)
            self.note_until = now + NOTE_SECONDS
        # на паузе не прячемся (сворачиваемся в таблетку); прячемся, только если трек скрыли крестиком
        music = bool(p.title) and p.is_music and (p.title, p.artist) != self.hidden_track
        if p.playing:
            self.pause_open = False
        paused_long = not p.playing and now - p.paused_at >= SETTINGS["collapse_after"] and not self.pause_open
        want = "note" if self.note else ("mini" if self.collapsed or paused_long else "music") if music else None
        roles = tuple("fg" if ok else "dim" for ok in p.can)  # dim — плеер не даёт переключать треки
        if roles != self.btn_roles:
            self.btn_roles = roles
            for cmd, role in zip(("prev", "next"), roles):
                for item in self.buttons[cmd]:
                    self.colors[item] = role
            self.painted = None

        if p.version != self.version:
            self.version = p.version
            width = self.px(W - 66 - 118)
            c.itemconfig(self.ttl, text=fit(p.title, self.f_title, width))
            c.itemconfig(self.art, text=fit(p.artist, self.f_small, width))
            self.cov_src, self.painted = rounded(p.cover, self.px(44), self.px(9)), None
            self.accent = self.pick_accent()
        if self.glyph != (glyph := PAUSE if p.playing else PLAY):  # трогаем Tk только при изменениях
            self.glyph = glyph
            self.show_glyph()
        self.pos = p.position()
        self.lyr_state = st = lyric_state(p.lyrics if SETTINGS["lyrics"] else [], self.pos)
        key = (id(p.lyrics), st[0]) if st else None
        if key != self.line_key:
            self.line_key, self.lyr_a, self.lyr_dy = key, 0.0, 10.0
            self.layout(st)

        # смена режима: старое содержимое гаснет, островок меняет форму, новое проявляется
        if self.mode != want:
            self.alpha = max(0.0, self.alpha - 0.2)
            if self.alpha == 0:
                self.mode, self.painted = want, None
                if self.meter:
                    self.meter.close()
                    self.meter = None
                if want == "mini" and WINDOWS:  # громкость читаем только пока островок свёрнут
                    try:
                        self.meter = AudioMeter()
                    except OSError:  # нет устройства вывода: полоски просто лежат
                        pass
                for tag in ("music", "note", "mini"):
                    c.itemconfig(tag, state="normal" if tag == want else "hidden")
                self.show_glyph()  # на Mac из пары ▶/⏸ видна только одна фигура
        target = self.target()
        for i in (0, 1):  # пружина с лёгким отскоком
            self.vel[i] = (self.vel[i] + (target[i] - self.size[i]) * 0.16) * 0.68
            self.size[i] += self.vel[i]
        settled = abs(target[0] - self.size[0]) + abs(target[1] - self.size[1]) < self.px(8)
        if want and self.mode == want and settled:
            self.alpha = min(1.0, self.alpha + 0.12)
        self.lyr_a, self.lyr_dy = min(1.0, self.lyr_a + 0.06), self.lyr_dy * 0.87  # смена строки ~0.3 с

        show = bool(want or self.mode or not settled)
        self.win_a = min(1.0, self.win_a + 0.12) if show else max(0.0, self.win_a - 0.12)
        if show and not self.shown:
            self.shown = True
            self.root.deiconify()
            self.pin()
        elif not show and self.shown and self.win_a == 0:
            self.shown = False
            self.root.withdraw()
            if WINDOWS:
                k = ctypes.windll.kernel32  # скрытому островку память не нужна: отдаём её системе
                k.GetCurrentProcess.restype = ctypes.c_void_p
                k.K32EmptyWorkingSet(ctypes.c_void_p(k.GetCurrentProcess()))
        if self.shown:
            self.paint()
        # частота кадров по делу: 60 — анимация, 30 — подсветка слов, 20 — эквалайзер, 10 — покой, 4 — скрыт
        busy = (not settled or 0 < self.alpha < 1 or 0 < self.win_a < 1 or self.lyr_a < 1 or self.lyr_dy > 0.3
                or self.scrolling)
        playing_fps = 50 if self.mode == "mini" else 33  # эквалайзеру хватает 20 кадров/с
        self.root.after(250 if not self.shown else 16 if busy else playing_fps if self.singing else 100, self.frame)

    def pin(self):
        """Поверх остальных окон. На Mac island_mac.py ещё поднимает окно над строкой меню и полноэкранными приложениями."""
        self.root.attributes("-topmost", True)

    def show_glyph(self):
        if self.glyph is None:
            return
        if WINDOWS:
            self.c.itemconfig(self.buttons["toggle"][0], text=self.glyph)
        elif self.mode == "music":
            self.c.itemconfig("g_play", state="hidden" if self.glyph == PAUSE else "normal")
            self.c.itemconfig("g_pause", state="normal" if self.glyph == PAUSE else "hidden")

    def pick_accent(self):
        """Цвет полоски перемотки и эквалайзера: из обложки, без цвета или выбранный в настройках."""
        choice = SETTINGS["accent"]
        if choice.startswith("#"):
            return tuple(int(choice[i:i + 2], 16) for i in (1, 3, 5))
        rgb = accent_of(self.p.cover) if choice == "cover" else None
        return readable(rgb, SETTINGS["theme"] == "light") if rgb else WHITE

    def target(self):
        px = self.px
        if self.mode == "music":
            return px(W), (px(LYR_Y + 16) + self.lyr_h) if self.lyr_h else px(TOP + 20)  # снизу место под стрелку
        if self.mode == "note":
            body = self.c.bbox(self.n_body) if self.c.itemcget(self.n_body, "text") else None
            return px(W), max(px(TOP), body[3] + px(12)) if body else px(TOP)
        return px(SMALL_W), px(SMALL_H)

    def layout(self, st):
        """Текущая строка одной строкой, по словам (у каждого слова свой цвет). Длинная уезжает влево по мере пения."""
        c, px = self.c, self.px
        c.delete("lw_old")  # прошлая строка уезжает влево и гаснет, новая въезжает справа
        shift = self.placed[0]
        self.old_words = [(w[0], w[1] - shift, w[2], w[5]) for w in self.words]
        for w in self.words:
            c.itemconfig(w[0], tags=("music", "lw_old"))
        self.words = []
        if not st:
            self.lyr_h = 0
            return
        self.space = space = self.f_lyr.measure(" ")
        width = px(W - 32)
        sizes = [(word, self.f_lyr.measure(word)) for word in st[1].split()]
        self.row_w = sum(ww for _, ww in sizes) + space * (len(sizes) - 1)
        self.overflow, self.scroll = max(0, self.row_w - width), 0.0
        x = px(OX + 16) if self.overflow else px(OX + W / 2) - self.row_w // 2  # длинная — от левого края
        y, line_h = px(LYR_Y), self.f_lyr.metrics("linespace")
        state = "normal" if self.mode == "music" else "hidden"
        for word, ww in sizes:
            item = c.create_text(x, y, text=word, anchor="nw", font=self.f_lyr, fill=BG, tags=("music", "lw"), state=state)
            self.words.append([item, x, y, None, ww, 0.35])  # цвет (None — ещё не задан), ширина, яркость
            x += ww + space
        self.placed = (0, 0)
        # новая строка сначала невидима (цвет фона) — она не должна затирать гаснущую старую: старую кладём сверху
        c.tag_raise("lw_old")
        c.tag_raise("mask")  # маски поверх слов: обрезают то, что за краями
        self.lyr_h = line_h
        self.painted = None

    def expand(self):
        self.collapsed = False
        self.pause_open = not self.p.playing  # развернули на паузе — не сворачиваем обратно, пока не нажмут ▶

    def drag_bar(self, event):
        if self.p.end:
            frac = min(1.0, max(0.0, (event.x - self.bar_x0) / (self.bar_x1 - self.bar_x0)))
            self.drag = frac * self.p.end

    def drop_bar(self, event):
        if self.drag is not None:
            self.p.seek(self.drag)
            self.drag = None

    def show_note(self, note):
        app, title, body, icon = note
        width = self.px(W - 80)
        self.c.itemconfig(self.n_app, text=fit(app, self.f_small, width))
        self.c.itemconfig(self.n_title, text=fit(title, self.f_title, width))
        self.c.itemconfig(self.n_body, text=body[:110] + ("…" if len(body) > 110 else ""))
        self.icon_src = rounded(icon, self.px(40), self.px(10))

    def paint(self):
        c, px = self.c, self.px
        if self.alpha_set != round(self.win_a, 2):
            self.alpha_set = round(self.win_a, 2)
            self.root.attributes("-alpha", self.win_a)
        w, h = (max(1, min(round(v), m)) for v, m in zip(self.size, (px(WIN_W), px(WIN_H))))
        if (w, h) != self.drawn:
            self.drawn = (w, h)
            x0, r = (px(WIN_W) - w) // 2, min(px(RADIUS), h // 2)
            attached = SETTINGS["style"] == "attached"  # у верхнего края: верхние углы прямые
            if WINDOWS:
                img = Image.new("RGB", (px(WIN_W), px(WIN_H)), KEY)
                draw = ImageDraw.Draw(img)
                draw.rounded_rectangle((x0, 0, x0 + w - 1, h - 1), r, fill=BG)
                if attached:
                    draw.rectangle((x0, 0, x0 + w - 1, r), fill=BG)
                self.bg_img = ImageTk.PhotoImage(img)
                c.itemconfig(self.bg, image=self.bg_img)
            else:  # под вырезом фон уходит выше края окна (-pad), сам вырез закрывает эту часть
                top = -self.pad - r if attached else 0
                c.coords(self.bg, *round_rect(x0, top, x0 + w, h, r))
                c.itemconfig(self.bg, fill=BG)
            c.coords(self.hide, px(OX + W / 2), h - px(9))
            c.coords(self.close, px(OX + W - 22), h - px(9))
        self.singing = self.scrolling = False
        if self.old_words:
            if self.lyr_a >= 0.4:  # старая погасла полностью — убираем, чтобы не закрывала проявляющуюся новую
                c.delete("lw_old")
                self.old_words = []
            else:
                fade = max(0.0, 1 - self.lyr_a / 0.4) ** 2  # старая гаснет за первые 40% перехода
                for item, x, y, bright in self.old_words:
                    c.coords(item, x - px(40) * self.lyr_a, y)
                    c.itemconfig(item, fill=mix(WHITE, self.alpha * bright * fade))
        if self.mode == "music" and self.words:  # караоке: спетое белое, остальное полупрозрачное
            st, dx = self.lyr_state, px(self.lyr_dy * 4)
            progress = word_progress(st[1].split(), st[2], st[3], self.pos)
            if self.overflow:  # спетое место держим на ~40% ширины: строка плавно едет влево
                sung = sum(w[4] * wp + self.space * (wp == 1) for w, wp in zip(self.words, progress))
                target = min(self.overflow, max(0.0, sung - px(W - 32) * 0.4))
                self.scroll += (target - self.scroll) * 0.15
                self.scrolling = abs(target - self.scroll) > 0.5
            shift = round(self.scroll)
            moved, self.placed = (shift, dx) != self.placed, (shift, dx)  # двигаем слова только при реальном сдвиге
            for word, wp in zip(self.words, progress):
                item, x, y, last, ww, _ = word
                word[5] = 0.35 + 0.65 * wp
                appear = max(0.0, (self.lyr_a - 0.35) / 0.65)  # новая проявляется, когда старая почти ушла
                color = mix(WHITE, self.alpha * appear * word[5])
                if color != last:
                    word[3] = color
                    c.itemconfig(item, fill=color)
                if moved:
                    c.coords(item, x - shift + dx, y)
                self.singing |= 0 < wp < 1
        masked = self.mode == "music" and self.alpha > 0 and bool(self.words or self.old_words)  # строки въезжают из-за краёв
        if masked:  # маска строго по строке текста и выше скругления углов — иначе торчит по бокам
            y0 = px(LYR_Y - 3)
            y1 = min(px(LYR_Y + 3) + self.f_lyr.metrics("linespace"), h - px(14))
            masked = y1 > y0
            if masked and (y0, y1) != self.mask_y:
                self.mask_y = (y0, y1)
                for item, x0, x1 in self.masks:
                    c.coords(item, x0, y0, x1, y1)
        if masked != self.masked:
            self.masked = masked
            c.itemconfig("mask", state="normal" if masked else "hidden")
        if self.mode == "music":
            p = self.p
            pos = self.drag if self.drag is not None else self.pos
            x = round(self.bar_x0 + (self.bar_x1 - self.bar_x0) * (min(1.0, max(0.0, pos / p.end)) if p.end else 0))
            if x != self.bar_at:
                self.bar_at, r = x, px(4)
                c.coords(self.bar_fg, self.bar_x0, px(BAR_Y), x, px(BAR_Y))
                c.coords(self.knob, x - r, px(BAR_Y) - r, x + r, px(BAR_Y) + r)
        if self.mode == "mini":
            peak = 0.0
            if self.meter and self.p.playing:
                try:
                    peak = self.meter.peak()
                except OSError:  # устройство отключили
                    self.meter = None
            elif self.p.playing and not WINDOWS:  # на Mac громкость не читаем: полоски просто «играют»
                peak = 0.4
            self.level += (peak - self.level) * (0.5 if peak > self.level else 0.15)  # быстро вверх, плавно вниз
            t, cx, cy, top = time.monotonic(), px(OX + W / 2), px(SMALL_H / 2), px(16)
            for i, bar in enumerate(self.eq):
                wave = 0.35 + 0.65 * abs(math.sin(t * (4.5 + i * 1.3) + i * 1.7))  # у каждой полоски свой ритм
                half = (px(3) + (top - px(3)) * min(1.0, math.sqrt(self.level) * 1.2) * wave) / 2
                x = cx + (i - 3) * px(7)
                c.coords(bar, x, cy - half, x, cy + half)
            self.singing |= self.level > 0.01
        state = (self.mode, round(self.alpha, 2), round(self.lyr_a, 2))
        if state == self.painted:
            return
        self.painted = state
        for item in c.find_withtag(self.mode or "none"):
            if item in self.colors:
                c.itemconfig(item, fill=mix(self.rgb(self.colors[item]), self.alpha))
        src, item = {"music": (self.cov_src, self.cov), "note": (self.icon_src, self.icon)}.get(self.mode, (None, None))
        if src:
            self.imgs[item] = ImageTk.PhotoImage(Image.blend(Image.new("RGB", src.size, BG), src, self.alpha))
            c.itemconfig(item, image=self.imgs[item])  # Tk удаляет картинку без живой ссылки из Python


if __name__ == "__main__" and WINDOWS:
    ctypes.windll.kernel32.CreateMutexW(None, False, "MusicIsland")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS: островок уже запущен
        raise SystemExit
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # чёткий текст на экранах с масштабом 125–200%
    Island(Player()).root.mainloop()
