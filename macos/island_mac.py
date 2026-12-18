# Островок для macOS. Safari и Chromium-вкладки читаются через локальное управление браузером; Firefox — через расширение.
# Окно, тексты песен и анимации — общие с Windows (island.pyw).
# Запуск: приложение Music Island.app из релиза, или start.command / python3 island_mac.py. Выход: правый клик по островку.
import base64, importlib.machinery, json, os, queue, secrets, subprocess, sys, threading, time, urllib.request
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
# Всё, что нужно island.pyw. Он подгружается во время работы, и сборщик приложения (PyInstaller) сам этих модулей
# не видит — без явного импорта их нет внутри Music Island.app («No module named 'asyncio'»).
import asyncio, bisect, ctypes, io, math, re, urllib.parse, concurrent.futures, difflib, html.parser, datetime  # noqa: F401
import tkinter, tkinter.font  # noqa: F401
from AppKit import NSWorkspace  # noqa: F401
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

    def apply_system(self, payload):
        """Apply metadata published to macOS Now Playing (including standalone music apps)."""
        if not isinstance(payload, dict) or not payload.get("title"):
            return
        state = {
            "title": payload.get("title"), "artist": payload.get("artist"),
            "album": payload.get("album"), "duration": payload.get("duration") or 0,
            "position": payload.get("elapsedTimeNow", payload.get("elapsedTime", 0)) or 0,
            "playing": bool(payload.get("playing")), "artwork": "",
            "canPrev": True, "canNext": True, "canSeek": False,
        }
        with self.lock:
            self.apply(state)
            artwork = payload.get("artworkData")
            if artwork and (self.title == state["title"] and self.artist == (state["artist"] or "")):
                try:
                    image = base64.b64decode(artwork, validate=True)
                    if image != self.cover:
                        self.cover = image
                        self.version += 1
                except (ValueError, TypeError):
                    pass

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


class ScriptableBrowserTabs:
    """Read the current media session from Safari/Chromium tabs without an extension.

    macOS/browser automation must be explicitly allowed by the user. Firefox does not expose a
    comparable AppleScript API, so it continues to use the optional browser extension.
    """

    JS = r'''(() => {
      const commands = __COMMANDS_BY_URL__[location.href] || [];
      const media = [...document.querySelectorAll("audio,video")].find(m => !m.paused && !m.ended)
        || document.querySelector("audio,video");
      const meta = navigator.mediaSession && navigator.mediaSession.metadata;
      const click = (pattern) => {
        const nodes = [...document.querySelectorAll("button,[role=button]")];
        const node = nodes.find(n => pattern.test([
          n.getAttribute("aria-label"), n.getAttribute("title"), n.getAttribute("data-testid"), n.innerText
        ].filter(Boolean).join(" ")));
        if (node) node.click();
        return !!node;
      };
      for (const cmd of commands) {
        if (cmd.name === "seek" && media && Number.isFinite(media.duration))
          media.currentTime = Math.max(0, Math.min(media.duration, Number(cmd.seconds) || 0));
        else if (cmd.name === "toggle") {
          const playing = (navigator.mediaSession && navigator.mediaSession.playbackState === "playing")
            || !!(media && !media.paused);
          if (!click(playing ? /pause|пауза/i : /play|воспроизвести|продолжить/i) && media)
            playing ? media.pause() : media.play();
        } else if (cmd.name === "next") click(/next|следующ/i);
        else if (cmd.name === "prev") click(/previous|prev|предыдущ/i);
      }
      if (!meta || !meta.title) return "";
      const art = [...(meta.artwork || [])].sort((a,b) => (parseInt(b.sizes)||0)-(parseInt(a.sizes)||0))[0];
      const duration = media && Number.isFinite(media.duration) ? media.duration : 0;
      return JSON.stringify({
        _tab: location.href, title: meta.title, artist: meta.artist || "", album: meta.album || "",
        artwork: art ? art.src : "", duration, position: media ? media.currentTime : 0,
        playing: (navigator.mediaSession.playbackState === "playing") || !!(media && !media.paused),
        canPrev: !!(meta && document.querySelector('button[aria-label*="previous" i],button[aria-label*="предыдущ" i]')),
        canNext: !!(meta && document.querySelector('button[aria-label*="next" i],button[aria-label*="следующ" i]')),
        canSeek: !!media
      });
    })()'''
    BROWSERS = (
        ("Safari", "safari", "com.apple.Safari"),
        ("Google Chrome", "chrome", "com.google.Chrome"),
        ("Brave Browser", "chrome", "com.brave.Browser"),
        ("Microsoft Edge", "chrome", "com.microsoft.edgemac"),
    )
    DOMAINS = ("soundcloud.com", "music.yandex.", "vk.com", "vk.ru", "music.vk.com")

    def __init__(self, player):
        self.player = player
        self.pending, self.seen, self.retry_after = {}, {}, {}
        threading.Thread(target=self.run, name="MusicIslandBrowserReader", daemon=True).start()

    @staticmethod
    def as_string(value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'

    def script(self, app_name, kind):
        app = self.as_string(app_name)
        pending = {key.split(":", 1)[1]: commands for key, commands in self.pending.items()
                   if key.startswith(app_name + ":")}
        self.pending = {key: commands for key, commands in self.pending.items()
                        if not key.startswith(app_name + ":")}
        js_literal = self.as_string(self.JS.replace("__COMMANDS_BY_URL__", json.dumps(pending)))
        if kind == "safari":
            expr = f"do JavaScript {js_literal} in t"
        else:
            expr = f"execute t javascript {js_literal}"
        domains = " or ".join(f"pageUrl contains {self.as_string(d)}" for d in self.DOMAINS)
        return f'''set resultText to ""
tell application {app}
  if it is running then
    repeat with w in windows
      repeat with t in tabs of w
        try
          set pageUrl to URL of t
          if {domains} then
            set itemState to {expr}
            if itemState is not missing value and itemState is not "" then
              set resultText to resultText & itemState & linefeed
            end if
          end if
        end try
      end repeat
    end repeat
  end if
end tell
return resultText'''

    def scan(self, app_name, kind):
        if time.monotonic() < self.retry_after.get(app_name, 0):
            return None
        script = self.script(app_name, kind)
        try:
            result = subprocess.run(["/usr/bin/osascript", "-l", "AppleScript"], input=script,
                                    capture_output=True, text=True, timeout=4)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode:
            self.retry_after[app_name] = time.monotonic() + 10
            return None
        self.retry_after.pop(app_name, None)
        states = []
        for line in result.stdout.splitlines():
            try:
                state = json.loads(line)
            except ValueError:
                continue
            tab = state.pop("_tab", None)
            if tab:
                states.append((f"{app_name}:{tab}", state))
        return states

    def run(self):
        while True:
            current = set()
            successful_apps = set()
            running_ids = {app.bundleIdentifier() for app in NSWorkspace.sharedWorkspace().runningApplications()
                           if app.bundleIdentifier()}
            for app_name, kind, bundle_id in self.BROWSERS:
                if bundle_id not in running_ids:
                    successful_apps.add(app_name)
                    continue
                states = self.scan(app_name, kind)
                if states is None:
                    continue
                successful_apps.add(app_name)
                for tab, state in states:
                    current.add(tab)
                    commands = self.player.receive(tab, state)
                    if commands:
                        self.pending[tab] = commands
            retained = {}
            for tab in self.seen.keys() - current:
                app_name = tab.partition(":")[0]
                if app_name in successful_apps:
                    self.player.receive(tab, None)
                else:
                    retained[tab] = True
            self.seen = retained | {tab: True for tab in current}
            time.sleep(1)


class SystemNowPlaying:
    """Read the macOS system media session through the bundled MediaRemote adapter."""

    def __init__(self, player):
        self.player = player
        root = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        self.runtime = os.path.join(root, "mediaremote-runtime")
        self.framework = os.path.join(self.runtime, "MediaRemoteAdapter.framework")
        self.script = os.path.join(self.runtime, "mediaremote-adapter.pl")
        threading.Thread(target=self.run, name="MusicIslandNowPlaying", daemon=True).start()

    def run(self):
        if not (os.path.isfile(self.script) and os.path.isdir(self.framework)):
            return  # source/dev run without the optional native adapter
        while True:
            proc = None
            try:
                proc = subprocess.Popen(
                    ["/usr/bin/perl", self.script, self.framework, "stream", "--no-diff"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
                )
                for line in proc.stdout:
                    try:
                        event = json.loads(line)
                        payload = event.get("payload", event)
                        if event.get("type") == "data" and isinstance(payload, dict):
                            self.player.apply_system(payload)
                    except (ValueError, AttributeError):
                        continue
            except (OSError, subprocess.SubprocessError):
                pass
            finally:
                if proc and proc.poll() is None:
                    proc.terminate()
            time.sleep(5)


class MenuBar:
    """Run the AppKit menu bar in its own process, isolated from Tk's Cocoa event loop."""

    def __init__(self):
        self.app = rumps.App("Music Island", title="♫", quit_button=None, menu=[
            "Now Playing", None, "Previous Track", "Play / Pause", "Next Track",
            "Show Island", "Browser setup help", "Quit Music Island",
        ])
        self.app.menu["Previous Track"].set_callback(lambda _: self.command("prev"))
        self.app.menu["Play / Pause"].set_callback(lambda _: self.command("toggle"))
        self.app.menu["Next Track"].set_callback(lambda _: self.command("next"))
        self.app.menu["Show Island"].set_callback(lambda _: self.command("show"))
        self.app.menu["Browser setup help"].set_callback(lambda _: self.browser_help())
        self.app.menu["Quit Music Island"].set_callback(lambda _: self.quit())
        self.app.menu["Now Playing"].set_callback(None)
        self.app.menu["Now Playing"].title = "No track playing"
        rumps.timer(1)(self.refresh)

    def request(self, path, payload=None):
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{PORT}{path}",
                data=json.dumps(payload).encode() if payload is not None else None,
                headers={"X-Island-Control": os.environ.get("MUSIC_ISLAND_CONTROL_TOKEN", ""),
                         "Content-Type": "application/json"},
                method="POST" if payload is not None else "GET",
            )
            with urllib.request.urlopen(req, timeout=1) as response:
                return json.loads(response.read().decode())
        except (OSError, ValueError):
            return None

    def command(self, name):
        self.request("/control", {"name": name})

    def refresh(self, _):
        state = self.request("/now-playing")
        if state:
            title, artist = state.get("title", ""), state.get("artist", "")
            self.app.menu["Now Playing"].title = (f"{artist} — {title}" if artist and title else title)[:80]
            self.app.title = "♫" if state.get("playing") else "♪"

    def browser_help(self):
        rumps.alert(
            title="Music Island browser access",
            message=("For Safari, first enable developer features in Safari Settings → Advanced, "
                     "then turn on Develop → Allow JavaScript from Apple Events. "
                     "For Chrome, use View → Developer → Allow JavaScript from Apple Events. "
                     "Then allow Music Island to control that browser when macOS asks. "
                     "This reads supported music tabs locally. Firefox requires the Music Island extension."),
        )

    def quit(self):
        self.command("quit")
        rumps.quit_application()

    def run(self):
        self.app.run()


def handler_for(player, ui_actions, control_token):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/now-playing" or self.headers.get("X-Island-Control") != control_token:
                return self.send_error(403)
            body = json.dumps({"title": player.title, "artist": player.artist,
                               "playing": player.playing}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path == "/control":
                if self.headers.get("X-Island-Control") != control_token:
                    return self.send_error(403)
                size = int(self.headers.get("Content-Length") or 0)
                try:
                    name = json.loads(self.rfile.read(size)).get("name")
                except (ValueError, AttributeError):
                    return self.send_error(400)
                if name in ("show", "quit"):
                    ui_actions.put(name)
                elif name in ("prev", "toggle", "next"):
                    player.command(name)
                self.send_response(204)
                self.end_headers()
                return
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
    if sys.argv[1:] == ["--menu-agent"]:
        MenuBar().run()
        return
    player = BrowserPlayer()
    ui = island.Island(player)
    control_token = secrets.token_urlsafe(24)
    ui_actions = queue.Queue()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), handler_for(player, ui_actions, control_token))
    except OSError:  # порт занят — островок уже запущен
        raise SystemExit("Островок уже запущен.")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ScriptableBrowserTabs(player)
    SystemNowPlaying(player)
    env = os.environ.copy()
    env["MUSIC_ISLAND_CONTROL_TOKEN"] = control_token
    menu = subprocess.Popen([sys.executable, "--menu-agent"], env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    def process_ui_actions():
        try:
            while True:
                action = ui_actions.get_nowait()
                if action == "show":
                    ui.root.deiconify()
                    ui.root.attributes("-topmost", True)
                elif action == "quit":
                    ui.root.destroy()
                    return
        except queue.Empty:
            pass
        ui.root.after(50, process_ui_actions)
    ui.root.after(50, process_ui_actions)
    try:
        ui.root.mainloop()
    finally:
        menu.terminate()
        server.shutdown()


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
