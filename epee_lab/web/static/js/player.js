// YouTube IFrame Player API wrapper. One active player at a time.
let apiPromise = null;

function loadYT() {
  if (window.YT?.Player) return Promise.resolve(window.YT);
  if (!apiPromise) {
    apiPromise = new Promise((resolve, reject) => {
      const prev = window.onYouTubeIframeAPIReady;
      window.onYouTubeIframeAPIReady = () => { try { prev?.(); } catch { /* ignore */ } resolve(window.YT); };
      const s = document.createElement('script');
      s.src = 'https://www.youtube.com/iframe_api';
      s.async = true;
      s.onerror = () => { apiPromise = null; reject(new Error('YouTube API の読み込みに失敗しました')); };
      document.head.appendChild(s);
    });
  }
  return apiPromise;
}

class Player {
  constructor(el, ytId, start = 0, opts = {}) {
    this.ready = false;
    this.pending = null;
    this.startT = Math.max(0, Math.floor(start) || 0);
    this.destroyed = false;
    this.yt = null;
    this.el = el;
    el.textContent = '';
    const target = document.createElement('div');
    el.appendChild(target);
    loadYT().then((YT) => {
      if (this.destroyed) return;
      this.yt = new YT.Player(target, {
        videoId: ytId,
        width: '100%',
        height: '100%',
        playerVars: { playsinline: 1, start: this.startT, rel: 0, modestbranding: 1 },
        events: {
          onReady: () => {
            this.ready = true;
            if (this.pending != null) { this._seek(this.pending); this.pending = null; }
            opts.onReady?.();
          },
          onStateChange: (e) => opts.onState?.(e.data),
        },
      });
    }).catch((e) => {
      if (this.destroyed) return;
      const d = document.createElement('div');
      d.className = 'player-err';
      d.textContent = e.message;
      el.textContent = '';
      el.appendChild(d);
    });
  }
  seek(t) {
    t = Math.max(0, Math.floor(Number(t) || 0));
    if (this.ready) this._seek(t); else this.pending = t;
  }
  _seek(t) {
    try { this.yt.seekTo(t, true); this.yt.playVideo(); } catch { /* ignore */ }
  }
  time() {
    try {
      if (this.ready) return Math.floor(this.yt.getCurrentTime() || 0);
    } catch { /* ignore */ }
    return this.pending ?? this.startT;
  }
  playing() {
    try { return this.ready && this.yt.getPlayerState() === 1; } catch { return false; }
  }
  destroy() {
    this.destroyed = true;
    try { this.yt?.destroy(); } catch { /* ignore */ }
  }
}

let current = null;

export function createPlayer(el, ytId, start, opts) {
  destroyPlayer();
  current = new Player(el, ytId, start, opts);
  return current;
}
export function destroyPlayer() {
  current?.destroy();
  current = null;
}
export const getPlayer = () => current;
export const curTime = () => (current ? current.time() : 0);
export function seek(t) {
  if (!current) return false;
  current.seek(t);
  return true;
}
