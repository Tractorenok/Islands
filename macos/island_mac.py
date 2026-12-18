# Островок для macOS. Что играет на Яндекс Музыке или SoundCloud, сообщает расширение браузера (папка extension/):
# оно шлёт трек сюда, на 127.0.0.1 — наружу ничего не уходит. Окно, тексты песен и анимации — общие с Windows (island.pyw).
# Запуск: приложение Music Island.app из релиза, или start.command / python3 island_mac.py. Выход: правый клик по островку.
import importlib.machinery, json, os, sys, threading, time, urllib.request
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
# Всё, что нужно island.pyw. Он подгружается во время работы, и сборщик приложения (PyInstaller) сам этих модулей
# не видит — без явного импорта их нет внутри Music Island.app («No module named 'asyncio'»).
import asyncio, bisect, ctypes, io, math, re, urllib.parse, concurrent.futures, difflib, html.parser, datetime  # noqa: F401
import tkinter, tkinter.font  # noqa: F401
from PIL import Image, ImageDraw, ImageOps, ImageTk  # noqa: F401

try:
    import rumps
except ImportError:
    rumps = None

# общий код островка: рядом в репозитории или внутри собранного приложения (PyInstaller кладёт его в _MEIPASS)
ROOT = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
island = importlib.machinery.SourceFileLoader("island", os.path.join(ROOT, "island.pyw")).load_module()

PORT = 47823  # тот же порт прописан в extension/background.js и manifest.json
STALE = 3     # секунд без вестей от вкладки — значит, её закрыли


class BrowserPlayer(island.Player):
    """То же, что Player на Windows, только трек приходит из браузера, а кнопки уходят туда же."""

    def __init__(self):  # Player.__init__ не зовём: он запускает системные API Windows
        self.session, self.title, self.artist, self.cover, self.lyrics = None, "", "", None, []
        self.playing, self.paused_at, self.version, self.notes, self.can = False, 0.0, 0, [], (True, True)
        self.is_music, self.decided, self.lyrics_asked = True, True, False  # с этих сайтов — всегда музыка
        self.end, self.can_seek, self.cache = 0.0, False, {}
        self.anchor = (0.0, time.monotonic())
        self.tabs, self.active, self.commands, self.lock = {}, None, [], threading.Lock()
        threading.Thread(target=self.forget_closed_tabs, daemon=True).start()

    def receive(self, tab, state):
        """Состояние вкладки от расширения; в ответ — накопленные команды кнопок для активной вкладки."""
        with self.lock:
            now = time.monotonic()
            if isinstance(state, dict) and state.get("title"):
                self.tabs[tab] = (now, state)
            else:
                self.tabs.pop(tab, None)
            fresh = {t: s for t, (at, s) in self.tabs.items() if now - at < STALE}
            playing = [t for t, s in fresh.items() if s.get("playing")]
            # играющая вкладка главнее; если ничего не играет — остаёмся на прежней
            self.active = playing[0] if playing else self.active if self.active in fresh else next(iter(fresh), None)
            if tab != self.active:
                return []
            if tab in fresh:
                self.apply(fresh[tab])
            commands, self.commands = self.commands, []
            return commands

    def apply(self, s):
        title, artist = str(s.get("title") or ""), str(s.get("artist") or "")
        self.end = float(s.get("duration") or 0)
        if (title, artist) != (self.title, self.artist):
            self.title, self.artist, self.cover, self.lyrics = title, artist, None, []
            self.version += 1
            threading.Thread(target=self.load_cover, args=(str(s.get("artwork") or ""), title, artist), daemon=True).start()
            threading.Thread(target=self._load_lyrics, args=(title, artist, str(s.get("album") or ""), self.end),
                             daemon=True).start()
        self.can_seek = bool(s.get("canSeek"))
        self.can = (bool(s.get("canPrev")) or self.can_seek, bool(s.get("canNext")))
        playing, now, pos = bool(s.get("playing")), time.monotonic(), float(s.get("position") or 0)
        if not (playing and self.playing and abs(pos - self.position()) < 0.5):  # мелкие поправки не применяем
            self.anchor = (pos, now)
        if self.playing and not playing:
            self.paused_at = now
        self.playing = playing

    def load_cover(self, url, title, artist):
        if not url.startswith("https://"):  # обложку берём только с сайта по https
            return
        try:
            data = island.http_get(url, island.BROWSER_UA)
        except OSError:
            return
        if (title, artist) == (self.title, self.artist):
            self.cover = data
            self.version += 1

    def forget_closed_tabs(self):
        while True:
            time.sleep(1)
            with self.lock:
                at = self.tabs.get(self.active, (0, None))[0]
                if self.title and time.monotonic() - at >= STALE:  # вкладку закрыли или браузер выключили
                    self.title, self.playing, self.active = "", False, None

    def command(self, name):
        with self.lock:
            self.commands.append({"name": name})

    def seek(self, seconds):
        if self.can_seek:
            self.anchor = (seconds, time.monotonic())  # сразу двигаем свои часы, не дожидаясь сайта
            with self.lock:
                self.commands.append({"name": "seek", "seconds": max(0.01, seconds)})


class MenuBar:
    """Keep the Mac app visible and controllable from the menu bar, like the Windows tray app."""

    def __init__(self, player, root):
        self.player, self.root = player, root
        self.app = rumps.App("Music Island", title="♫", quit_button=None, menu=[
            "Now Playing", None, "Previous Track", "Play / Pause", "Next Track",
            "Show Island", "Quit Music Island",
        ])
        self.app.menu["Previous Track"].set_callback(lambda _: player.command("prev"))
        self.app.menu["Play / Pause"].set_callback(lambda _: player.command("toggle"))
        self.app.menu["Next Track"].set_callback(lambda _: player.command("next"))
        self.app.menu["Show Island"].set_callback(lambda _: self.show_island())
        self.app.menu["Quit Music Island"].set_callback(lambda _: self.quit())
        self.app.menu["Now Playing"].set_callback(None)
        self.app.menu["Now Playing"].title = "No track playing"
        # Tk and AppKit must be serviced on the same main thread on macOS.
        # Pump Tk from rumps' main run loop instead of starting Tk in a worker thread.
        rumps.timer(1 / 60)(self.pump_tk)

    def pump_tk(self, _):
        try:
            self.root.update()
        except tkinter.TclError:
            rumps.quit_application()
            return
        title = self.player.title.strip()
        artist = self.player.artist.strip()
        label = f"{artist} — {title}" if artist and title else title or "No track playing"
        self.app.menu["Now Playing"].title = label[:80]
        self.app.title = "♫" if self.player.playing else "♪"

    def show_island(self):
        self.root.deiconify()
        self.root.attributes("-topmost", True)

    def quit(self):
        try:
            self.root.destroy()
        finally:
            rumps.quit_application()

    def run(self):
        self.app.run()


def handler_for(player):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            # свой заголовок: обычная веб-страница не сможет прислать его на 127.0.0.1 без разрешения
            if self.path != "/state" or self.headers.get("X-Island") != "1":
                return self.send_error(403)
            size = int(self.headers.get("Content-Length") or 0)
            if size > 200_000:
                return self.send_error(413)
            try:
                msg = json.loads(self.rfile.read(size))
            except ValueError:
                return self.send_error(400)
            body = json.dumps({"commands": player.receive(msg.get("tab"), msg.get("state"))}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # без логов в консоль
            pass

    return Handler


def main():
    if rumps is None:
        raise SystemExit("rumps is required for the macOS menu bar app. Install macos/requirements.txt.")
    player = BrowserPlayer()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), handler_for(player))
    except OSError:  # порт занят — островок уже запущен
        raise SystemExit("Островок уже запущен.")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ui = island.Island(player)
    MenuBar(player, ui.root).run()


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        log_path = os.path.expanduser("~/Library/Logs/Music Island.log")
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as log:
                log.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
                traceback.print_exc(file=log)
        except OSError:
            pass
        raise
