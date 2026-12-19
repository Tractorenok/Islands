# Тесты общей логики островка: python test_island.py (на Windows и на Mac)
import importlib.machinery, os
importlib.machinery.SourceFileLoader("island", os.path.join(os.path.dirname(os.path.abspath(__file__)), "island.pyw")).load_module()
from island import patch_with_genius, genius_lines, is_square, line_at, lyric_state, parse_lrc, spread, word_progress

lrc = parse_lrc("[ar: x]\n[00:01.50]раз\n[00:05.00][01:00.00]припев\n[00:08.00]\n")
assert lrc == [(1.5, "раз"), (5.0, "припев"), (8.0, ""), (60.0, "припев")], lrc
assert line_at(lrc, 0.5) == "♪"      # вступление
assert line_at(lrc, 1.5) == "раз"    # ровно на метке
assert line_at(lrc, 6) == "припев"
assert line_at(lrc, 9) == "♪"        # пустая строка = проигрыш
assert line_at(lrc, 61) == "припев"  # одна строка с двумя метками
assert line_at([], 10) == ""         # нет текста = нет строки
html = ('<div data-lyrics-container="true"><div data-exclude-from-selection="true"><span>16 Contributors</span></div>'
        '[Куплет 1]<br/>Строка <i>раз</i><br>Строка &amp; два</div><p>не текст</p>'
        '<div data-lyrics-container="true">Припев<br/></div>')
assert genius_lines(html) == ["Строка раз", "Строка & два", "Припев"], genius_lines(html)
s = spread(["аа", "аааа"], 100)
assert [round(t, 1) for t, _ in s] == [0.0, 31.7], s  # с самого начала, дальше пропорционально длине
assert spread(["x"], 0) == []  # без длительности не угадать время

import io
from PIL import Image
def png(w, h):
    b = io.BytesIO(); Image.new("RGB", (w, h)).save(b, "PNG"); return b.getvalue()
assert is_square(png(300, 300)) and is_square(png(300, 290))  # обложка трека
assert not is_square(png(336, 188)) and not is_square(png(480, 360))  # превью YouTube
assert is_square(b"")  # битая картинка не прячет музыку
assert parse_lrc("[00:01.00]<00:01.00>раз <00:01.50>два") == [(1.0, "раз два")]  # пословные метки убраны
assert lyric_state(lrc, 6) == (1, "припев", 5.0, 8.0, "припев")  # текущая, её конец и следующая непустая
assert lyric_state(lrc, 0) == (-1, "♪", 0.0, 1.5, "раз")         # вступление
wp = word_progress(["аб", "вг"], 0, 10, 0.0)
assert wp == [0.0, 0.0]
assert word_progress(["аб", "вг"], 0, 10, 0.5) == [1.0, 0.0]    # первое слово спето, второе ещё нет
assert word_progress(["аб", "вг"], 0, 10, 5) == [1.0, 1.0]       # строка закончилась раньше следующей
assert word_progress(["аб", "вг"], 0, 0.4, 0.39)[1] > 0.9         # короткая строка успевает до следующей
import time
from island import Player
pl = Player.__new__(Player)  # без потоков: проверяем только подгонку текста
import island, tempfile
island.OFFSETS_PATH = os.path.join(tempfile.mkdtemp(), "lyrics_offsets.json")  # не трогаем настоящий файл
pl.title, pl.artist, pl.version = "Контрольный", "4K", 0
pl.lyrics, pl.playing, pl.anchor = [(10.0, "a"), (20.0, "b"), (30.0, "c")], False, (14.0, time.monotonic())
pl.shift_lyrics()                     # на 14 с жмём «следующая строка — сейчас»
assert [t for t, _ in pl.lyrics] == [4.0, 14.0, 24.0], pl.lyrics
pl.shift_lyrics(0.5)
assert [t for t, _ in pl.lyrics] == [4.5, 14.5, 24.5]
# сдвиг запомнен и применяется к этому треку при следующей загрузке текста
assert island.load_offsets() == {"4K — Контрольный": -5.5}, island.load_offsets()
pl.lyrics = []
pl._show_lyrics(("Контрольный", "4K"), [(10.0, "a")])
assert pl.lyrics == [(4.5, "a")], pl.lyrics
pl.shift_lyrics(5.5)                  # вернули как было — запись удаляется
assert island.load_offsets() == {} and pl.lyrics == [(10.0, "a")]
synced = [(0.2, "Чтобы ты хоть что-то из себя"), (5.0, "Как бы тебе не кажется"), (10.0, "Low Kick на суку фрик мясник"),
          (14.0, "Засунь все цифры себе"), (18.0, "Ты тупой социализируйся"), (22.0, "")]
genius = ["Этот dick этот dick", "Dab что это", "Лоу-кик на суку, фрик-мясник", "Засунь все цифры себе", "Этот dick снова"]
m = patch_with_genius(synced, genius)
assert [l for _, l in m] == ["Этот dick этот dick", "Dab что это", "Low Kick на суку фрик мясник", "Засунь все цифры себе",
                             "Этот dick снова", ""], m                       # чужие начало и конец заменены, середина — lrclib
assert m[0][0] == 0.2 and m[2][0] == 10.0 and m[4][0] == 18.0 and m[-1] == (22.0, "")  # тайминги отрезков сохранены
assert patch_with_genius(synced, []) == synced and patch_with_genius(synced[2:4], genius) == synced[2:4]
print("ok")

# настройки: чужие ключи, неверные типы и значения вне пределов — отбрасываются
from island import lookalikes
assert lookalikes("4К") == ["4К", "4K"] and lookalikes("Баста") == ["Баста", "Бacтa"] and lookalikes("xyz")[0] == "xyz"
from island import DEFAULTS, accent_of, clean_settings, readable, shape
import io as _io
from PIL import Image as _Image
cs = clean_settings({"theme": "light", "scale": 1.2, "lyrics_size": 99, "lyrics": "yes", "accent": "#FF375F",
                     "position": "top", "evil": 1, "collapse_after": 30})
assert (cs["theme"], cs["scale"], cs["accent"], cs["collapse_after"]) == ("light", 1.2, "#FF375F", 30), cs
assert (cs["lyrics_size"], cs["lyrics"], cs["position"]) == (12, True, "center") and "evil" not in cs, cs
assert clean_settings("мусор") == DEFAULTS and clean_settings({"accent": "red"})["accent"] == "cover"
assert clean_settings({"lyrics_size": True})["lyrics_size"] == 12  # bool — не число
# акцент из обложки: красная — красный, серая — нет акцента
png = lambda color: (lambda b: (_Image.new("RGB", (60, 60), color).save(b, "PNG"), b.getvalue())[1])(_io.BytesIO())
assert accent_of(png((200, 30, 40))) == (200, 30, 40), accent_of(png((200, 30, 40)))
assert accent_of(png((128, 128, 128))) is None and accent_of(None) is None
assert max(readable((100, 20, 20), light=False)) == 210 and max(readable((250, 200, 200), light=True)) == 150
assert len(shape("pause", 0, 0, 10)) == 2 and len(shape("next", 0, 0, 10)) == 2 and len(shape("play", 0, 0, 10)) == 1

import sys
if sys.platform == "darwin":  # Mac: разбор ответов Spotify/«Музыки» и системного Now Playing
    mac = importlib.machinery.SourceFileLoader(
        "island_mac", os.path.join(os.path.dirname(os.path.abspath(__file__)), "macos", "island_mac.py")).load_module()
    st = mac.parse_app_state("Song\tArtist\tAlbum\t215,5\t12,25\tplaying\thttps://i.scdn.co/x\n")
    assert (st["duration"], st["position"], st["playing"], st["artwork"]) == (215.5, 12.25, True, "https://i.scdn.co/x"), st
    assert mac.parse_app_state("Song\tArtist\tAlbum\t1.0E+4\t0\tpaused")["duration"] == 10000.0
    assert mac.parse_app_state("") is None and mac.parse_app_state("\t\t\t\t\t") is None
    np = mac.now_playing_state({"title": "T", "playing": True, "elapsedTimeMicros": 10_000_000,
                                "timestampEpochMicros": 100_000_000, "durationMicros": 200_000_000,
                                "supportedCommands": [{"id": 4, "enabled": True}, {"id": 5, "enabled": False}]}, 102.0)
    assert (np["position"], np["duration"], np["canNext"], np["canPrev"]) == (12.0, 200.0, True, False), np
    assert mac.now_playing_state({"title": "T", "mediaType": "MRMediaRemoteMediaTypeVideo"}, 0) is None
