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

// "mute" stays on across videos and visits (watching in class, on the train, …)
const MUTE_KEY = 'epee.mute';
export const muteWanted = () => { try { return localStorage.getItem(MUTE_KEY) === '1'; } catch { return false; } };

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
            if (muteWanted()) { try { this.yt.mute(); } catch { /* ignore */ } }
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
  /** Toggle sound; returns the new muted state (also when the user changed it in YouTube's own controls). */
  toggleMute() {
    let muted = !muteWanted();
    try { if (this.ready) { muted = !this.yt.isMuted(); if (muted) this.yt.mute(); else this.yt.unMute(); } } catch { /* ignore */ }
    try { localStorage.setItem(MUTE_KEY, muted ? '1' : '0'); } catch { /* ignore */ }
    return muted;
  }
  playing() {
    try { return this.ready && this.yt.getPlayerState() === 1; } catch { return false; }
  }
  // --- slow motion / frame stepping (fractional seconds) ---
  get canSlow() { return true; }
  timeF() { try { if (this.ready) return this.yt.getCurrentTime() || 0; } catch { /* ignore */ } return this.pending ?? this.startT; }
  seekF(t, play = true) {
    t = Math.max(0, Number(t) || 0);
    if (!this.ready) { this.pending = Math.floor(t); return; }
    try { this.yt.seekTo(t, true); if (play) this.yt.playVideo(); } catch { /* ignore */ }
  }
  pause() { try { this.yt.pauseVideo(); } catch { /* ignore */ } }
  setRate(r) { try { this.yt.setPlaybackRate(r); } catch { /* ignore */ } }
  destroy() {
    this.destroyed = true;
    try { this.yt?.destroy(); } catch { /* ignore */ }
  }
}

/** A video file (club videos from Google Drive) in a plain <video>: same interface as the YouTube player. */
class FilePlayer {
  constructor(el, src, start = 0, opts = {}) {
    this.startT = Math.max(0, Math.floor(start) || 0);
    this.ready = false;
    this.el = el;
    el.textContent = '';
    const v = document.createElement('video');
    v.controls = true;
    v.playsInline = true;
    v.preload = 'metadata';
    v.muted = muteWanted();
    v.style.cssText = 'width:100%;height:100%;background:#000';
    v.addEventListener('loadedmetadata', () => {
      this.ready = true;
      if (this.startT) v.currentTime = this.startT;
      opts.onReady?.();
    }, { once: true });
    v.addEventListener('pause', () => opts.onState?.(2));   // same codes as YouTube: 2 paused, 0 ended
    v.addEventListener('ended', () => opts.onState?.(0));
    v.addEventListener('volumechange', () => { try { localStorage.setItem(MUTE_KEY, v.muted ? '1' : '0'); } catch { /* ignore */ } });
    // phones can't decode every camera format (e.g. HEVC on some Android): fall back to Drive's own player
    v.addEventListener('error', () => {
      if (!opts.fallback) return;
      el.textContent = '';
      const f = document.createElement('iframe');
      f.src = opts.fallback;
      f.allow = 'autoplay; fullscreen';
      f.style.cssText = 'width:100%;height:100%;border:0';
      el.appendChild(f);
      this.v = null;
    });
    v.src = src;
    el.appendChild(v);
    this.v = v;
  }
  seek(t) {
    t = Math.max(0, Math.floor(Number(t) || 0));
    if (!this.v) return;
    if (this.ready) { this.v.currentTime = t; this.v.play().catch(() => {}); } else this.startT = t;
  }
  time() { return this.v && this.ready ? Math.floor(this.v.currentTime || 0) : this.startT; }
  playing() { return !!this.v && !this.v.paused && !this.v.ended; }
  get canSlow() { return !!this.v; }   // not in Drive's own player (fallback)
  timeF() { return this.v && this.ready ? this.v.currentTime || 0 : this.startT; }
  seekF(t, play = true) {
    t = Math.max(0, Number(t) || 0);
    if (!this.v) return;
    if (!this.ready) { this.startT = t; return; }
    this.v.currentTime = t;
    if (play) this.v.play().catch(() => {});
  }
  pause() { this.v?.pause(); }
  setRate(r) { if (this.v) this.v.playbackRate = r; }
  toggleMute() {
    const muted = this.v ? !this.v.muted : !muteWanted();
    if (this.v) this.v.muted = muted;
    try { localStorage.setItem(MUTE_KEY, muted ? '1' : '0'); } catch { /* ignore */ }
    return muted;
  }
  destroy() {
    if (this.v) { this.v.pause(); this.v.removeAttribute('src'); this.v.load(); }
    this.v = null;
  }
}

let current = null;

/** ytId: YouTube id, or for a Drive video the item itself ({ stream, platform_id }). */
export function createPlayer(el, ytId, start, opts) {
  destroyPlayer();
  current = (typeof ytId === 'object' && ytId?.stream)
    ? new FilePlayer(el, ytId.stream, start, { ...opts, fallback: `https://drive.google.com/file/d/${encodeURIComponent(ytId.platform_id)}/preview` })
    : new Player(el, ytId, start, opts);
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
