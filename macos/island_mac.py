# Островок для macOS. Откуда берётся трек:
#   • Safari, Chrome, Brave, Edge — вкладки Яндекс Музыки, SoundCloud и VK читаются через AppleScript;
#   • Firefox — через расширение (extension/);
#   • Spotify и «Музыка» (Apple Music) — через их собственный AppleScript;
#   • остальные приложения (Яндекс Музыка для Mac и т.п.) — через системный Now Playing (mediaremote-adapter).
# Окно, тексты песен и анимации — общие с Windows (island.pyw).
# Запуск: приложение Music Island.app из релиза, или start.command / python3 island_mac.py. Выход: правый клик по островку → «Выход» или меню ♫.
import atexit, base64, contextlib, importlib.machinery, json, os, plistlib, subprocess, sys, threading, time, urllib.request
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
# Всё, что нужно island.pyw. Он подгружается во время работы, и сборщик приложения (PyInstaller) сам этих модулей
# не видит — без явного импорта их нет внутри Music Island.app («No module named 'asyncio'»).
import asyncio, bisect, ctypes, io, math, re, urllib.parse, concurrent.futures, difflib, html.parser, datetime  # noqa: F401
import tkinter, tkinter.font  # noqa: F401
from AppKit import (NSAlert, NSApplication, NSApplicationActivationPolicyAccessory, NSMenu, NSMenuItem, NSScreen,
                    NSStatusBar, NSStatusWindowLevel, NSVariableStatusItemLength,
                    NSWindowCollectionBehaviorCanJoinAllSpaces, NSWindowCollectionBehaviorFullScreenAuxiliary,
                    NSWindowCollectionBehaviorIgnoresCycle, NSWindowCollectionBehaviorStationary, NSWorkspace)
from Foundation import NSObject
from PIL import Image, ImageDraw, ImageOps, ImageTk  # noqa: F401

# общий код островка: рядом в репозитории или внутри собранного приложения (PyInstaller кладёт его в _MEIPASS)
ROOT = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
island = importlib.machinery.SourceFileLoader("island", os.path.join(ROOT, "island.pyw")).load_module()

PORT = 47823  # тот же порт прописан в extension/background.js и manifest.json
STALE = 5     # секунд без вестей от источника — значит, вкладку/плеер закрыли
BUNDLE_ID = "com.tractorenok.musicisland"
LOGIN_AGENT = os.path.expanduser(f"~/Library/LaunchAgents/{BUNDLE_ID}.plist")


def running_apps():
    return {app.bundleIdentifier() for app in NSWorkspace.sharedWorkspace().runningApplications()
            if app.bundleIdentifier()}


def osascript(script):
    """Текст, который вернул AppleScript, или None (приложение не ответило / macOS не разрешила)."""
    try:
        result = subprocess.run(["/usr/bin/osascript", "-l", "AppleScript"], input=script,
                                capture_output=True, text=True, timeout=4)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None if result.returncode else result.stdout


def itunes_artwork(title, artist):
    """Обложка из каталога iTunes, когда плеер свою не отдаёт (у «Музыки» она только в виде файла)."""
    query = urllib.parse.urlencode({"term": f"{artist} {title}", "entity": "song", "limit": 1})
    hits = json.loads(island.http_get("https://itunes.apple.com/search?" + query)).get("results") or []
    url = hits[0].get("artworkUrl100", "") if hits else ""
    return url.replace("100x100", "600x600") if url.startswith("https://") else ""


class BrowserPlayer(island.Player):
    """То же, что Player на Windows, только трек приходит из браузера/приложений, а кнопки уходят туда же."""

    def __init__(self):  # Player.__init__ не зовём: он запускает системные API Windows
        self.session, self.title, self.artist, self.cover, self.lyrics = None, "", "", None, []
        self.playing, self.paused_at, self.version, self.notes, self.can = False, 0.0, 0, [], (True, True)
        self.is_music, self.decided, self.lyrics_asked = True, True, False  # с этих источников — всегда музыка
        self.end, self.can_seek, self.cache = 0.0, False, {}
        self.anchor = (0.0, time.monotonic())
        self.tabs, self.active, self.commands, self.lock = {}, None, [], threading.Lock()
        threading.Thread(target=self.forget_closed_tabs, daemon=True).start()

    def receive(self, tab, state):
        """Состояние вкладки/плеера; в ответ — накопленные команды кнопок, если это активный источник."""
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
        art = s.get("artwork") or ""
        if (title, artist) != (self.title, self.artist):
            self.title, self.artist, self.cover, self.lyrics = title, artist, None, []
            self.version += 1
            if not isinstance(art, bytes):
                threading.Thread(target=self.load_cover, args=(str(art), title, artist), daemon=True).start()
            threading.Thread(target=self._load_lyrics, args=(title, artist, str(s.get("album") or ""), self.end),
                             daemon=True).start()
        if isinstance(art, bytes) and art != self.cover:  # Now Playing отдаёт саму картинку, иногда с опозданием
            self.cover = art
            self.version += 1
        self.can_seek = bool(s.get("canSeek"))
        self.can = (bool(s.get("canPrev")) or self.can_seek, bool(s.get("canNext")))
        playing, now, pos = bool(s.get("playing")), time.monotonic(), float(s.get("position") or 0)
        if not (playing and self.playing and abs(pos - self.position()) < 0.5):  # мелкие поправки не применяем
            self.anchor = (pos, now)
        if self.playing and not playing:
            self.paused_at = now
        self.playing = playing

    def load_cover(self, url, title, artist):
        try:
            if not url.startswith("https://"):  # обложку берём только по https; нет своей — ищем в iTunes
                url = itunes_artwork(title, artist)
            data = island.http_get(url, island.BROWSER_UA) if url else None
        except (OSError, ValueError, KeyError, AttributeError):
            return
        if data and (title, artist) == (self.title, self.artist):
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
            self.anchor = (seconds, time.monotonic())  # сразу двигаем свои часы, не дожидаясь плеера
            with self.lock:
                self.commands.append({"name": "seek", "seconds": max(0.01, seconds)})


class ScriptableBrowserTabs:
    """Read the current media session from Safari/Chromium tabs without an extension.

    macOS/browser automation must be explicitly allowed by the user. Firefox does not expose a
    comparable AppleScript API, so it continues to use the optional browser extension.
    """

    # Кнопки ищем по точной подписи (aria-label / title), а не по любому тексту: иначе «play» находит
    # «Add to playlist» или название песни в списке. Из нескольких подходящих берём последнюю — панель плеера
    # обычно в конце страницы, а кнопки «Play» у треков в списках — выше.
    JS = r'''(() => {
      const commands = __COMMANDS_BY_URL__[location.href] || [];
      const media = [...document.querySelectorAll("audio,video")].find(m => !m.paused && !m.ended)
        || document.querySelector("audio,video");
      const meta = navigator.mediaSession && navigator.mediaSession.metadata;
      const PLAY = /^(play|play current|resume|воспроизве\S*|играть|продолжить)$/i;
      const PAUSE = /^(pause|pause current|пауза|приостановить)$/i;
      const NEXT = /^(skip to next|next|next track|next song|следующ\S*( \S+)?)$/i;
      const PREV = /^(skip to previous|previous|prev|previous track|previous song|предыдущ\S*( \S+)?)$/i;
      const find = (pattern) => [...document.querySelectorAll("button,[role=button]")]
        .filter(n => [n.getAttribute("aria-label"), n.getAttribute("title")].some(s => s && pattern.test(s.trim())))
        .pop();
      const click = (pattern) => { const node = find(pattern); if (node) node.click(); return !!node; };
      const playing = (navigator.mediaSession && navigator.mediaSession.playbackState === "playing")
        || !!(media && !media.paused);
      for (const cmd of commands) {
        if (cmd.name === "seek" && media && Number.isFinite(media.duration))
          media.currentTime = Math.max(0, Math.min(media.duration, Number(cmd.seconds) || 0));
        else if (cmd.name === "toggle") {
          if (playing && media && !media.paused) media.pause();  // играющий элемент ставим на паузу напрямую
          else if (!click(playing ? PAUSE : PLAY) && media) playing ? media.pause() : media.play();
        } else if (cmd.name === "next") click(NEXT);
        else if (cmd.name === "prev") click(PREV);
      }
      if (!meta || !meta.title) return "";
      const art = [...(meta.artwork || [])].sort((a,b) => (parseInt(b.sizes)||0)-(parseInt(a.sizes)||0))[0];
      const duration = media && Number.isFinite(media.duration) ? media.duration : 0;
      return JSON.stringify({
        _tab: location.href, title: meta.title, artist: meta.artist || "", album: meta.album || "",
        artwork: art ? art.src : "", duration, position: media ? media.currentTime : 0,
        playing: (navigator.mediaSession.playbackState === "playing") || !!(media && !media.paused),
        canPrev: !!find(PREV), canNext: !!find(NEXT), canSeek: !!media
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
        output = osascript(self.script(app_name, kind))
        if output is None:
            self.retry_after[app_name] = time.monotonic() + 10
            return None
        self.retry_after.pop(app_name, None)
        states = []
        for line in output.splitlines():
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
            running_ids = running_apps() if island.SETTINGS["src_browsers"] else set()  # выключены — как будто закрыты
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
            time.sleep(1 if self.player.playing else 2)  # ничего не играет — опрашиваем вдвое реже


def parse_app_state(text):
    """Ответ AppleScript «название⇥артист⇥альбом⇥длительность⇥позиция⇥состояние[⇥обложка]» → состояние плеера."""
    parts = (text or "").rstrip("\r\n").split("\t")
    if len(parts) < 6 or not parts[0]:
        return None
    try:  # при русской локали AppleScript пишет дробные числа с запятой
        duration, position = (float(v.replace(",", ".")) if v.strip() else 0.0 for v in parts[3:5])
    except ValueError:
        return None
    return {"title": parts[0], "artist": parts[1], "album": parts[2], "duration": duration, "position": position,
            "playing": parts[5] == "playing", "artwork": parts[6] if len(parts) > 6 else "",
            "canPrev": True, "canNext": True, "canSeek": True}


class MusicApps:
    """Spotify и «Музыка» (Apple Music): у них свой AppleScript — трек, позиция и кнопки без обходных путей."""

    APPS = {  # имя: (bundle id, во сколько раз длительность больше секунд, дополнительное поле)
        "Spotify": ("com.spotify.client", 1000, " & tab & (artwork url of t)"),
        "Music": ("com.apple.Music", 1, ""),
    }
    COMMANDS = {"toggle": "playpause", "next": "next track", "prev": "previous track"}

    def __init__(self, player):
        self.player, self.pending = player, {}
        threading.Thread(target=self.run, name="MusicIslandAppReader", daemon=True).start()

    def script(self, name, scale, extra):
        actions = []
        for cmd in self.pending.pop(name, []):
            if cmd["name"] == "seek":
                actions.append(f"set player position to {float(cmd['seconds']):.2f}")
            elif cmd["name"] in self.COMMANDS:
                actions.append(self.COMMANDS[cmd["name"]])
        actions = "\n  ".join(actions)
        return f'''tell application "{name}"
  {actions}
  if player state is stopped then return ""
  try
    set t to current track
    return (name of t) & tab & (artist of t) & tab & (album of t) & tab & ((duration of t) / {scale}) & tab & player position & tab & (player state as text){extra}
  on error
    return ""
  end try
end tell'''

    def run(self):
        while True:
            running = running_apps() if island.SETTINGS["src_apps"] else set()
            for name, (bundle_id, scale, extra) in self.APPS.items():
                # не запущен — не трогаем: AppleScript сам запустил бы приложение
                state = parse_app_state(osascript(self.script(name, scale, extra))) if bundle_id in running else None
                commands = self.player.receive(f"app:{name}", state)
                if commands:
                    self.pending[name] = commands
            time.sleep(1 if self.player.playing else 2)


def app_bundle():
    """Путь к Music Island.app, если запущено собранное приложение, а не исходник."""
    head, sep, _ = sys.executable.partition(".app/Contents/MacOS/")
    return head + ".app" if getattr(sys, "frozen", False) and sep else None


def adapter_paths():
    """MediaRemoteAdapter.framework и mediaremote-adapter.pl: внутри приложения или рядом с этим файлом."""
    bundle = app_bundle()
    if bundle:
        paths = (f"{bundle}/Contents/Frameworks/MediaRemoteAdapter.framework",
                 f"{bundle}/Contents/Resources/mediaremote-adapter.pl")
    else:
        here = os.path.dirname(os.path.abspath(__file__))
        paths = (os.path.join(here, "MediaRemoteAdapter.framework"), os.path.join(here, "mediaremote-adapter.pl"))
    return paths if all(os.path.exists(p) for p in paths) else None


def now_playing_state(info, now_epoch):
    """Данные Now Playing (mediaremote-adapter, ключи с --micros) → состояние плеера или None."""
    if not info or not info.get("title") or "video" in str(info.get("mediaType") or "").lower():
        return None
    playing = bool(info.get("playing"))
    position = (info.get("elapsedTimeMicros") or 0) / 1e6
    stamp = info.get("timestampEpochMicros")
    if playing and stamp:  # позиция дана на момент timestamp — досчитываем до «сейчас»
        position += max(0.0, now_epoch - stamp / 1e6) * float(info.get("playbackRate") or 1)
    commands = {c.get("id") for c in info.get("supportedCommands") or [] if c.get("enabled")}
    art = info.get("artworkData")
    try:
        art = base64.b64decode(art) if art else ""
    except ValueError:
        art = ""
    return {"title": info["title"], "artist": info.get("artist") or "", "album": info.get("album") or "",
            "duration": (info.get("durationMicros") or 0) / 1e6, "position": position, "playing": playing,
            "artwork": art, "canPrev": NowPlaying.PREV in commands, "canNext": NowPlaying.NEXT in commands,
            "canSeek": bool(info.get("durationMicros"))}


class NowPlaying:
    """Системный Now Playing — любые другие плееры (Яндекс Музыка для Mac и т.п.).

    С macOS 15.4 Apple закрыла его для сторонних приложений; mediaremote-adapter читает его через /usr/bin/perl.
    Это обходной путь: если Apple закроет и его, островок просто продолжит работать с остальными источниками.
    """

    TOGGLE, NEXT, PREV = 2, 4, 5  # MRMediaRemoteCommand: togglePlayPause, nextTrack, previousTrack
    SKIP = {"com.apple.Safari", "com.google.Chrome", "com.brave.Browser", "com.microsoft.edgemac",
            "com.spotify.client", "com.apple.Music"}  # их уже читаем напрямую — точнее и с кнопками

    def __init__(self, player, paths):
        self.player, self.cmd, self.info, self.lock = player, ["/usr/bin/perl", paths[1], paths[0]], {}, threading.Lock()
        self.proc = None
        atexit.register(lambda: self.proc and self.proc.terminate())  # иначе perl останется работать после выхода
        threading.Thread(target=self.read, name="MusicIslandNowPlaying", daemon=True).start()
        threading.Thread(target=self.run, name="MusicIslandNowPlayingTick", daemon=True).start()

    def read(self):
        while True:
            try:
                proc = self.proc = subprocess.Popen(self.cmd + ["stream", "--micros", "--debounce=100"],
                                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            except OSError:
                return
            for line in proc.stdout:
                try:
                    msg = json.loads(line)
                    payload = msg["payload"]
                except (ValueError, KeyError, TypeError):
                    continue
                with self.lock:
                    info = dict(self.info) if msg.get("diff") else {}
                    info.update(payload)  # diff: пришли только изменившиеся ключи; null — ключ пропал
                    self.info = {k: v for k, v in info.items() if v is not None}
            proc.wait()
            with self.lock:
                self.info = {}
            time.sleep(10)  # адаптер упал или не работает на этой macOS — пробуем позже

    def send(self, args):
        try:
            subprocess.run(self.cmd + args, capture_output=True, timeout=4)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def run(self):
        while True:
            with self.lock:
                info = self.info
            skip = not island.SETTINGS["src_nowplaying"] or info.get("bundleIdentifier") in self.SKIP
            state = None if skip else now_playing_state(info, time.time())
            for cmd in self.player.receive("nowplaying", state):
                if cmd["name"] == "seek":
                    self.send(["seek", str(round(float(cmd["seconds"]) * 1e6))])
                else:
                    ids = {"toggle": self.TOGGLE, "next": self.NEXT, "prev": self.PREV}
                    if cmd["name"] in ids:
                        self.send(["send", str(ids[cmd["name"]])])
            time.sleep(1)


class MacIsland(island.Island):
    """Окно островка на Mac: под строкой меню (или у выреза камеры), поверх полноэкранных приложений и на всех
    рабочих столах."""

    @staticmethod
    def screen():
        return NSScreen.screens()[0]  # главный экран, на нём строка меню

    def black(self):
        return island.SETTINGS["style"] == "attached"

    def notch(self):
        try:  # macOS 12+: высота выреза камеры; без выреза — 0
            return round(self.screen().safeAreaInsets().top)
        except AttributeError:
            return 0

    def top_margin(self):
        frame, visible = self.screen().frame(), self.screen().visibleFrame()
        menu_bar = frame.origin.y + frame.size.height - (visible.origin.y + visible.size.height)
        # раньше стоял на 8 px от верха и наполовину прятался под строку меню (на MacBook с вырезом — под вырез)
        return round(max(0.0, menu_bar)) + 6

    def activate(self):
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)  # фоновое приложение: окно иначе позади

    def can_autostart(self):
        return app_bundle() is not None  # из исходников автозапуск не настраиваем

    def autostart(self):
        return login_item_enabled()

    def set_autostart(self, on):
        set_login_item(on)

    def pin(self):
        super().pin()  # -topmost в Tk ставит уровень ниже строки меню, поэтому поднимаем окно сами
        for window in NSApplication.sharedApplication().windows():
            if str(window.className()).startswith("TK") and window.title() != island.SETTINGS_TITLE:
                window.setLevel_(NSStatusWindowLevel)
                window.setCollectionBehavior_(
                    NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorStationary
                    | NSWindowCollectionBehaviorFullScreenAuxiliary | NSWindowCollectionBehaviorIgnoresCycle)
                window.setHasShadow_(False)


def login_item_enabled():
    return os.path.exists(LOGIN_AGENT)


def set_login_item(on):
    """Автозапуск при входе в систему: LaunchAgent, который открывает приложение в фоне."""
    if not on:
        with contextlib.suppress(FileNotFoundError):
            os.remove(LOGIN_AGENT)
        return
    os.makedirs(os.path.dirname(LOGIN_AGENT), exist_ok=True)
    with open(LOGIN_AGENT, "wb") as f:
        plistlib.dump({"Label": BUNDLE_ID, "ProgramArguments": ["/usr/bin/open", "-g", app_bundle()],
                       "RunAtLoad": True}, f)


MENU_ACTIONS = []  # номер пункта меню (tag) → что сделать


class MenuTarget(NSObject):
    def pick_(self, item):
        MENU_ACTIONS[item.tag()]()


class MenuBar:
    """Значок ♫ в строке меню. Сделан прямо на AppKit внутри цикла Tk: раньше rumps и Tk делили главный цикл
    приложения, и Tk приходилось «проворачивать» 60 раз в секунду (отсюда был вылет в v1.1.3)."""

    def __init__(self, player, ui):
        self.player, self.ui = player, ui
        self.target = MenuTarget.alloc().init()  # меню держит цель слабой ссылкой — храним сами
        self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        menu = NSMenu.alloc().init()
        menu.setAutoenablesItems_(False)
        self.now = self.add(menu, "No track playing", None)
        self.now.setEnabled_(False)
        menu.addItem_(NSMenuItem.separatorItem())
        self.add(menu, "Previous Track", lambda: player.command("prev"))
        self.add(menu, "Play / Pause", lambda: player.command("toggle"))
        self.add(menu, "Next Track", lambda: player.command("next"))
        self.add(menu, "Show Island", self.show_island)
        menu.addItem_(NSMenuItem.separatorItem())
        self.login = self.add(menu, "Start at Login", self.toggle_login)
        self.login.setState_(1 if login_item_enabled() else 0)
        self.login.setEnabled_(app_bundle() is not None)  # из исходников автозапуск не настраиваем
        self.add(menu, "Settings…", ui.open_settings)
        self.add(menu, "Setup Help…", self.help)
        menu.addItem_(NSMenuItem.separatorItem())
        self.add(menu, "Quit Music Island", ui.root.destroy)
        self.item.setMenu_(menu)
        self.refresh()

    def add(self, menu, title, action):
        item = menu.addItemWithTitle_action_keyEquivalent_(title, "pick:" if action else None, "")
        if action:
            MENU_ACTIONS.append(action)
            item.setTag_(len(MENU_ACTIONS) - 1)
            item.setTarget_(self.target)
        return item

    def refresh(self):
        title, artist = self.player.title.strip(), self.player.artist.strip()
        label = f"{artist} — {title}" if artist and title else title or "No track playing"
        self.now.setTitle_(label[:80])
        self.item.button().setTitle_("♫" if self.player.playing else "♪")
        self.login.setState_(1 if login_item_enabled() else 0)  # могли переключить в окне настроек
        self.ui.root.after(1000, self.refresh)

    def show_island(self):
        self.ui.hidden_track = None  # снять ✕
        self.ui.expand()

    def toggle_login(self):
        on = not login_item_enabled()
        set_login_item(on)
        self.login.setState_(1 if on else 0)

    @staticmethod
    def help():
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)  # иначе окно может оказаться позади
        alert = NSAlert.alloc().init()
        alert.setMessageText_("Music Island: access to players")
        alert.setInformativeText_(
            "Safari: Settings → Advanced → show Develop menu, then Develop → Allow JavaScript from Apple Events. "
            "Chrome, Brave, Edge: View → Developer → Allow JavaScript from Apple Events. "
            "Spotify and Music work without setup. "
            "When macOS asks whether Music Island may control a browser or player, click Allow "
            "(System Settings → Privacy & Security → Automation). "
            "Firefox requires the Music Island extension.")
        alert.runModal()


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
            state = msg.get("state") if island.SETTINGS["src_browsers"] else None  # Firefox-расширение — тоже браузер
            body = json.dumps({"commands": player.receive(msg.get("tab"), state)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # без логов в консоль
            pass

    return Handler


def main():
    player = BrowserPlayer()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), handler_for(player))
    except OSError:  # порт занят — островок уже запущен
        raise SystemExit("Островок уже запущен.")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ScriptableBrowserTabs(player)
    MusicApps(player)
    if paths := adapter_paths():
        NowPlaying(player, paths)
    ui = MacIsland(player)
    # фоновое приложение без значка в Dock (Tk иначе может сам включить обычный режим)
    NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    MenuBar(player, ui)
    ui.root.mainloop()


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
