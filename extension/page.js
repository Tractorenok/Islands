// Работает внутри страницы Яндекс Музыки / SoundCloud до их скриптов: запоминает, что сайт сообщает
// браузеру о треке (Media Session), и умеет нажимать те же кнопки, что и системные медиа-клавиши.
(() => {
  const ms = navigator.mediaSession;
  if (!ms) return;
  const handlers = {};
  let media = null, pos = null, posAt = 0;

  const setHandler = ms.setActionHandler.bind(ms);
  ms.setActionHandler = (action, fn) => { handlers[action] = fn; return setHandler(action, fn); };
  if (ms.setPositionState) {
    const setPos = ms.setPositionState.bind(ms);
    ms.setPositionState = (state) => { pos = state || null; posAt = performance.now(); return setPos(state); };
  }
  const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function (...args) { media = this; return play.apply(this, args); };

  const isPlaying = () => ms.playbackState === "playing" || (ms.playbackState === "none" && !!media && !media.paused);

  function state() {
    const m = ms.metadata;
    if (!m || !m.title) return null;
    const playing = isPlaying();
    let position = 0, duration = 0;
    if (pos && pos.duration) {  // сайт сам сообщает позицию — она точнее всего
      duration = pos.duration;
      position = (pos.position || 0) + (playing ? (performance.now() - posAt) / 1000 * (pos.playbackRate || 1) : 0);
    } else if (media && isFinite(media.duration)) {
      duration = media.duration;
      position = media.currentTime;
    }
    const art = [...(m.artwork || [])].sort((a, b) => (parseInt(b.sizes) || 0) - (parseInt(a.sizes) || 0))[0];
    return {
      title: m.title, artist: m.artist || "", album: m.album || "", artwork: art ? art.src : "",
      position: Math.min(position, duration || position), duration, playing,
      canPrev: !!handlers.previoustrack, canNext: !!handlers.nexttrack, canSeek: !!handlers.seekto || !!media,
    };
  }

  function seek(seconds) {
    if (handlers.seekto) handlers.seekto({ action: "seekto", seekTime: seconds });
    else if (media) media.currentTime = seconds;
  }

  function run(cmd) {
    const call = (action) => handlers[action] && (handlers[action]({ action }), true);
    if (cmd.name === "toggle") {
      if (!call(isPlaying() ? "pause" : "play") && media) isPlaying() ? media.pause() : media.play();
    } else if (cmd.name === "next") call("nexttrack");
    else if (cmd.name === "prev") { if (!call("previoustrack")) seek(0.01); }
    else if (cmd.name === "seek") seek(Math.max(0.01, +cmd.seconds || 0));
  }

  setInterval(() => window.postMessage({ __island: "state", state: state() }, location.origin), 500);
  window.addEventListener("message", (e) => {
    if (e.source === window && e.data && e.data.__island === "cmd") run(e.data.cmd);
  });
})();
