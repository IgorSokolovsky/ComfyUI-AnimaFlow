// The edit lock of the open project: acquire, heartbeat, takeover and release.
import { api } from "./api.mjs";

const BEAT_MS = 30000;

function newToken() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export function tokenFor(projectId) {
  // Kept for this tab, so a page reload keeps its own lock.
  const name = "wtn-story-lock-" + projectId;
  let token = null;
  try { token = sessionStorage.getItem(name); } catch { /* storage may be blocked in a frame */ }
  if (!token) {
    token = newToken();
    try { sessionStorage.setItem(name, token); } catch { /* the token then lasts until reload */ }
  }
  return token;
}

export class ProjectLock {
  // onLost is called once when this page stops holding the lock.
  constructor(projectId, onLost) {
    this.path = "api/projects/" + projectId;
    this.token = tokenFor(projectId);
    this.onLost = onLost;
    this.held = false;
    this.timer = null;
    this.onVisible = () => { if (!document.hidden) this.beat(); };
    document.addEventListener("visibilitychange", this.onVisible);
  }

  async acquire(takeover = false) {
    const result = await api("POST", this.path + "/lock", { token: this.token, takeover });
    this.held = result.held;
    clearInterval(this.timer);
    if (this.held) this.timer = setInterval(() => this.beat(), BEAT_MS);
    return this.held;
  }

  async beat() {
    if (!this.held) return;
    try {
      await api("POST", this.path + "/heartbeat", { token: this.token });
    } catch (error) {
      if (error.code === "lock_lost") this.lost();
      // Anything else (a short disconnect) is retried at the next beat.
    }
  }

  lost() {
    if (!this.held) return;
    this.held = false;
    clearInterval(this.timer);
    this.onLost();
  }

  release() {
    clearInterval(this.timer);
    document.removeEventListener("visibilitychange", this.onVisible);
    return this.discard();
  }

  discard() {
    if (!this.held) return Promise.resolve();
    this.held = false;
    return api("POST", this.path + "/release", { token: this.token }, { keepalive: true }).catch(() => {});
  }
}
