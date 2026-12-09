// The service tells us which port its live connection uses (normally 8765,
// another one if some other program on the Mac already has 8765).
let WS_URL = "ws://127.0.0.1:8765";

// Photos come straight from the service's local web server (same origin):
//   full.jpg    = the camera's original JPEG (100%/200% zoom, focus checker)
//   preview.jpg = upright ~2000 px version (fit view)
//   ?raw=1      = the same, rendered from the shot's RAW file (RAW VIEW; slow)
let rawView = false; // set from prefs at start-up
const useRaw = (id) => rawView && !!(galleryItems.get(id) || {}).hasRaw;
const jpegFullUrl = (id) => `/capture/${id}/full.jpg`;
const fullUrl = (id) => jpegFullUrl(id) + (useRaw(id) ? "?raw=1" : "");
const previewUrl = (id) => `/capture/${id}/preview.jpg` + (useRaw(id) ? "?raw=1" : "");
const focusUrl = (id) => `/capture/${id}/focus.json`;

const $ = (id) => document.getElementById(id);

const stage = $("stage");
const previewImage = $("preview-image");
const hiresImage = $("preview-hires");
const afOverlay = $("af-overlay");
const emptyState = $("empty-state");
const statusDot = $("status-dot");
const hudDot = $("hud-dot");
const statusText = $("status-text");
const modelText = $("model-text");
const batteryText = $("battery-text");
const sessionText = $("session-text");
const lastError = $("last-error");
const captureState = $("capture-state");
const rawPendingEl = $("raw-pending");
const zoomBadge = $("zoom-badge");
const shootBtn = $("shoot-btn");
const settingsBtn = $("settings-btn");
const settingsRefreshBtn = $("settings-refresh-btn");
const fullscreenBtn = $("fullscreen-btn");
const settingsList = $("settings-list");
const filmstripTrack = $("filmstrip-track");
const filterButtons = document.querySelectorAll(".filter-btn");
const autoShowToggle = $("auto-show-toggle");
const newSessionBtn = $("new-session-btn");
const focusBtn = $("focus-btn");
const loupe = $("loupe");
const loupeHeader = $("loupe-header");
const loupeLabel = $("loupe-label");
const loupeView = $("loupe-view");
const loupeBox = $("loupe-box");
const loupeMsg = $("loupe-msg");
const rawBtn = $("raw-btn");
const destButtons = document.querySelectorAll("#dest-group button");
let destination = "both"; // SAVE TO: card / computer / both
const rightPanel = $("right-panel");
const filmstripEl = $("filmstrip");
const stripSideBtn = $("strip-side-btn");
const srcBadge = $("src-badge");

let socket = null;
let cameraConnected = false;
let galleryItems = new Map(); // captureId -> { ...capture fields, thumbBase64, elem }
let activeFilterMin = 0;
let activeCaptureId = null;
let autoShowEnabled = true;
let pendingNewCaptureId = null; // a live shot that arrived while we were zoomed in
let lastSettingsRequestAt = 0;
let sessionFolder = "";

// ---- small persistent preferences (per browser) ----
const PREFS_KEY = "cameratether.prefs";
const prefs = (() => {
  try { return JSON.parse(localStorage.getItem(PREFS_KEY)) || {}; } catch (e) { return {}; }
})();
function savePrefs() {
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch (e) { /* not persisted */ }
}

// ====================================================================
// Connection
// ====================================================================

function connect() {
  fetch("/service.json", { cache: "no-store" })
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error("starting"))))
    .then((j) => { if (j && j.wsPort) WS_URL = `ws://127.0.0.1:${j.wsPort}`; openSocket(); })
    .catch(() => setTimeout(connect, 700));
}

function openSocket() {
  socket = new WebSocket(WS_URL);

  socket.addEventListener("open", () => {
    setStatus("disconnected", "Connected to service, waiting for camera…");
    requestGallery();
    // SAVE TO (remembered). 4.7 remembered COPY RAW: off = card, on = both.
    if (!prefs.destination && typeof prefs.copyRaw === "boolean") prefs.destination = prefs.copyRaw ? "both" : "card";
    if (prefs.destination) send({ type: "set_destination", mode: prefs.destination });
  });

  socket.addEventListener("close", () => {
    if (quitting) {
      $("quit-text").textContent = nativeBridge ? "Closing…" : "CameraTether has closed. You can close this window.";
      return;
    }
    setStatus("disconnected", "Service connection lost — retrying…");
    cameraConnected = false;
    shootBtn.disabled = true;
    setTimeout(connect, 1500);
  });

  socket.addEventListener("error", () => {
    // 'close' fires right after; no separate handling needed.
  });

  socket.addEventListener("message", (ev) => {
    handleEvent(JSON.parse(ev.data));
  });
}

function send(obj) {
  if (!socket || socket.readyState !== WebSocket.OPEN) return false;
  socket.send(JSON.stringify(obj));
  return true;
}

function handleEvent(event) {
  switch (event.type) {
    case "camera_status":
      if (event.status === "READY") {
        cameraConnected = true;
        setStatus("ready", "Ready");
        modelText.textContent = event.model || "";
        batteryText.textContent = event.battery ? `Battery: ${event.battery}` : "";
        shootBtn.disabled = false;
        lastError.textContent = "";
      } else if (event.status === "PREPARING") {
        cameraConnected = false;
        setStatus("disconnected", "Camera found — getting the card ready for tethering…");
        modelText.textContent = event.model || "";
        shootBtn.disabled = true;
      } else {
        cameraConnected = false;
        setStatus("disconnected", "Camera disconnected");
        modelText.textContent = "";
        batteryText.textContent = "";
        shootBtn.disabled = true;
      }
      break;

    case "capture_started":
      setCaptureState("Capturing…");
      break;

    case "file_received": {
      const cap = event.capture;
      if (!event.isRaw && !galleryItems.has(cap.captureId)) {
        // A brand-new shot: its thumbnail and photo appear together, one shot
        // at a time (see "New shots arrive one at a time" below).
        if (event.previewPending) {
          awaitingPreview.set(cap.captureId, { capture: cap, thumb: event.thumbBase64 || null, preview: null });
        } else {
          queueArrival({ capture: cap, thumb: event.thumbBase64 || null, preview: null });
        }
        break;
      }
      if (mergeIntoArrival(cap)) break; // its RAW, before the shot itself is on screen
      // (no message over the photo: shot timing is in the top bar)
      upsertGalleryItem(cap, { thumbBase64: event.thumbBase64 });
      if (event.isRaw && rawView && view.captureId === event.capture.captureId) {
        reshowCurrent();
      } else if (view.captureId === event.capture.captureId) {
        updateSrcBadge();
      }
      break;
    }

    case "gallery":
      for (const cap of event.captures) upsertGalleryItem(cap, { skipRender: true });
      renderFilmstrip();
      break;

    case "thumbnail":
      updateThumbImage(event.captureId, event.imageBase64);
      break;

    case "rated_copy":
      if (event.state === "none") setCaptureState("No rated shots with a RAW still on the card — nothing to copy.");
      else if (event.state === "started") setCaptureState(event.why === "COPY RATED RAWS pressed"
        ? `Copying ${event.count} rated RAW${event.count === 1 ? "" : "s"} from the card…`
        : `Copying ${event.count} rated RAW${event.count === 1 ? "" : "s"} from the card (${event.why})…`);
      else if (event.state === "done") setCaptureState(`Rated RAWs copied: ${event.copied} — saved next to their JPEGs, with their stars.`);
      scheduleRatedCount();
      break;

    case "rating_changed": {
      scheduleRatedCount();
      const queued = findArrival(event.captureId);
      if (queued) queued.capture.rating = event.rating;
      const item = galleryItems.get(event.captureId);
      if (item) {
        item.rating = event.rating;
        updateThumbStars(event.captureId);
        applyFilter();
        setCaptureState(event.rating > 0
          ? `${item.baseName}: ${"★".repeat(event.rating)}`
          : `${item.baseName}: rating cleared`);
      }
      break;
    }

    case "preview_ready": {
      const waiting = awaitingPreview.get(event.captureId);
      if (waiting) {
        awaitingPreview.delete(event.captureId);
        waiting.preview = event;
        queueArrival(waiting);
        break;
      }
      if (!galleryItems.has(event.captureId)) break; // from before "Start new session"
      showNewShot(event.captureId, event);
      break;
    }

    case "preview_ready_from_gallery":
      // Older request path (images now load over HTTP); nothing to do.
      break;

    case "transfer_status": {
      // Safety net: downloads that failed are retried, never dropped.
      const el = $("transfer-status");
      const parts = [];
      if (event.retrying) parts.push(`⚠ ${event.retrying} file${event.retrying === 1 ? "" : "s"} not copied yet — retrying`);
      const stuck = (event.stuck || []).length;
      if (stuck) {
        parts.push(`⚠ ${stuck} file${stuck === 1 ? "" : "s"} not copied, still on the card (` +
                   event.stuck.slice(0, 4).join(", ") + (stuck > 4 ? "…" : "") +
                   ") — press RETRY in the top bar, or it tries again when the camera reconnects");
      }
      el.textContent = parts.join(" · ");
      const rb = $("retry-btn");
      rb.classList.toggle("hidden", !stuck);
      rb.textContent = `RETRY ${stuck} FILE${stuck === 1 ? "" : "S"}`;
      el.title = event.reason ? `Last problem: ${event.reason}` : "";
      if (event.recovered) setCaptureState(`${event.recovered} copied (after a retry)`);
      break;
    }

    case "notice":
      setCaptureState(event.message);
      break;

    case "liveview":
      lvState(event.state, event);
      break;

    case "liveview_af":
      lvAfResult(event.ok, event.detail);
      break;

    case "liveview_afpoint":
      if (!event.ok) { lv.pendingAf = null; setCaptureState(event.detail || "The focus point didn't move."); lvDrawAf(); }
      break;

    case "liveview_focus_support":
      lv.focusSupport = !!event.available;
      lvEl.classList.toggle("can-click", lv.focusSupport);
      if (!event.available) setCaptureState("Live view on — this camera connection doesn't report the focus point, so it can't be shown or moved by clicking.");
      break;

    case "liveview_zoom":
      lv.zoomValue = event.value;
      lvRenderZoom();
      lvDrawAf();
      break;

    case "raw_queue":
      rawPendingEl.textContent = event.count ? `${event.count} RAW waiting to copy` : "";
      if (quitting) showQuitting(event.count);
      break;

    case "copy_raw":
      updateSrcBadge();
      break;

    case "destination":
      setDestinationButtons(event.mode);
      if (event.ok === false && event.detail) setCaptureState(event.detail);
      break;

    case "quitting":
      quitting = true;
      showQuitting(event.rawCount);
      break;

    case "quit_done":
      $("quit-text").textContent = nativeBridge ? "Closing…" : "CameraTether has closed. You can close this window.";
      break;

    case "session":
      setSession(event.folder);
      break;

    case "app_info":
      $("version-text").textContent = event.version ? `CameraTether ${event.version}` : "";
      break;

    case "session_started":
      clearSessionView();
      setSession(event.folder);
      setCaptureState(`New session started — photos now go to “${event.folder}”`);
      break;

    case "camera_settings":
      renderSettings(event.settings);
      break;

    case "setting_changed":
      updateSettingControl(event.name, event.value);
      break;

    case "error":
      setStatus(cameraConnected ? "ready" : "error", cameraConnected ? "Ready" : "Error");
      lastError.textContent = event.message;
      clearTimeout(errorTimer);
      errorTimer = setTimeout(() => { lastError.textContent = ""; }, 12000);
      captureState.textContent = "";
      break;

    default:
      console.log("Unhandled event:", event);
  }
}

// ====================================================================
// New shots arrive one at a time
//
// The service sends each new shot (thumbnail + photo) in shot order. If the
// camera delivers several close together (e.g. it stalled while writing),
// they are put on screen one after another -- never several at once -- a
// little faster while more are waiting, so the window never falls behind.
// ====================================================================

const REVEAL_GAP_MS = 220;          // at least this long between two new shots appearing
const REVEAL_GAP_CATCHUP_MS = 110;  // ...while 3 or more are waiting
const awaitingPreview = new Map();  // captureId -> arrival still waiting for its photo
const arrivalQueue = [];            // arrivals ready to go on screen, oldest first
let lastRevealAt = 0;
let revealTimer = null;

function queueArrival(a) {
  arrivalQueue.push(a);
  scheduleReveal();
}

function scheduleReveal() {
  if (revealTimer || !arrivalQueue.length) return;
  const gap = arrivalQueue.length >= 3 ? REVEAL_GAP_CATCHUP_MS : REVEAL_GAP_MS;
  const wait = Math.max(0, lastRevealAt + gap - Date.now());
  revealTimer = setTimeout(() => {
    revealTimer = null;
    revealNext();
    scheduleReveal();
  }, wait);
}

function revealNext() {
  const a = arrivalQueue.shift();
  if (!a) return;
  lastRevealAt = Date.now();
  if (captureState.textContent === "Capturing…") setCaptureState("");
  const id = a.capture.captureId;
  // A shot that only arrives now because its download needed a retry: it goes
  // into its place in the filmstrip, but doesn't pull the view back from newer shots.
  const late = [...galleryItems.values()].some((it) => it.capturedAt > a.capture.capturedAt && it.hasJpeg);
  upsertGalleryItem(a.capture, { thumbBase64: a.thumb });
  if (late) setCaptureState(`${a.capture.baseName} arrived late (after a retry) — it's in the filmstrip`);
  else if (a.preview) showNewShot(id, a.preview);
  else setCaptureState(`${a.capture.baseName} received`);
}

function findArrival(captureId) {
  return awaitingPreview.get(captureId) || arrivalQueue.find((a) => a.capture.captureId === captureId) || null;
}

// A RAW (or other update) for a shot that isn't on screen yet: fold it in.
function mergeIntoArrival(capture) {
  const a = findArrival(capture.captureId);
  if (!a) return false;
  const rating = a.capture.rating;
  a.capture = Object.assign({}, capture, { rating: capture.rating || rating });
  return true;
}

function clearArrivals() {
  awaitingPreview.clear();
  arrivalQueue.length = 0;
  clearTimeout(revealTimer);
  revealTimer = null;
}

// Put a newly arrived shot on screen (auto-show) and highlight it.
function showNewShot(captureId, ev) {
  const shotName = (galleryItems.get(captureId) || {}).baseName || "New shot";
  if (lv.on) lvSetLast(captureId, shotName);
  if (!autoShowEnabled) {
    if (ev.timing) showShotTiming(`${shotName} (auto-show off)`, ev.timing);
    else setCaptureState(`New capture ready (auto-show off) — ${ev.generationTimeSec}s`);
  } else if (view.level > 0 || view.browse) {
    // Reviewing a zoomed shot: don't yank it away. Show the newest one as
    // soon as the zoom is reset.
    pendingNewCaptureId = captureId;
    if (ev.timing) showShotTiming(`${shotName} (reset zoom to view it)`, ev.timing);
    else setCaptureState("New capture ready — reset zoom (double-click / Esc) to view it");
  } else {
    setActiveThumb(captureId);
    const item = galleryItems.get(captureId);
    const name = item ? item.baseName : "New shot";
    showLow(captureId, useRaw(captureId) ? previewUrl(captureId) : base64ToBlobUrl(ev.imageBase64),
            () => { if (ev.timing) showShotTiming(name, ev.timing); });
  }
}

// Where the time went for the last shot, shown in the top bar next to the
// version, e.g. "DSC_0123 · camera 1.20 s · transfer 0.25 s · prepare 0.05 s ·
// on screen 1.55 s after SHOOT · 2.1 MB". The camera part is only known for
// shots fired from the app (SHOOT / Space). (Also in the log: SHOT TIMING.)
const fmtS = (x) => `${Number(x).toFixed(2)} s`;
function showShotTiming(name, t) {
  const now = Date.now() / 1000;
  const parts = [name];
  if (t.camera != null) parts.push(`camera ${fmtS(t.camera)}`);
  if (t.waited != null && t.waited >= 0.05) parts.push(`queued ${fmtS(t.waited)}`);
  let transfer = `transfer ${fmtS(t.transfer)}`;
  if (t.busy >= 0.05) transfer += ` (camera busy ${fmtS(t.busy)})`;
  parts.push(transfer);
  parts.push(`prepare ${fmtS((t.prepare || 0) + (t.save || 0))}`);
  if (t.trigger) parts.push(`on screen ${fmtS(now - t.trigger)} after SHOOT`);
  else if (t.announced) parts.push(`on screen ${fmtS(now - t.announced)} after the camera announced it`);
  parts.push(`${(t.bytes / 1e6).toFixed(1)} MB`);
  const el = $("timing-text");
  el.textContent = "· " + parts.join(" · ");
  el.title = parts.join(" · ");
}

let errorTimer = null;
let captureStateTimer = null;
function setCaptureState(text) {
  captureState.textContent = text;
  clearTimeout(captureStateTimer);
  if (text) captureStateTimer = setTimeout(() => { captureState.textContent = ""; }, 8000);
}

function setStatus(dotClass, text) {
  statusDot.className = "dot " + dotClass;
  hudDot.className = "dot " + dotClass;
  statusText.textContent = text;
}

function setSession(folder) {
  sessionFolder = folder || "";
  sessionText.textContent = sessionFolder;
}

// ====================================================================
// Requests
// ====================================================================

function requestGallery() { send({ type: "get_gallery" }); }
function requestThumbnail(captureId) { send({ type: "get_thumbnail", captureId }); }
function sendRating(captureId, rating) { send({ type: "set_rating", captureId, rating }); }
function rateShownShot(n) {
  const id = view.captureId;
  if (!id || !galleryItems.has(id)) { setCaptureState("No photo on screen to rate."); return; }
  sendRating(id, n);
}
function shoot() {
  if (!cameraConnected) return;
  send({ type: "capture" });
}
function setCameraSetting(name, value) { send({ type: "set_camera_setting", name, value }); }
function requestSettings() {
  lastSettingsRequestAt = Date.now();
  send({ type: "get_camera_settings" });
}

// ====================================================================
// Image loading (HTTP, cached by the browser)
// ====================================================================

// captureId -> Promise<{ url, w, h }> for the full-resolution original.
// A few are kept so arrowing back and forth while zoomed is instant.
const fullCache = new Map();
const FULL_CACHE_MAX = 6;

function loadImage(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = async () => {
      try { await img.decode(); } catch (e) { /* render anyway */ }
      resolve({ url, w: img.naturalWidth, h: img.naturalHeight, img });
    };
    img.onerror = () => reject(new Error("load failed: " + url));
    img.src = url;
  });
}

function loadFull(captureId) {
  const url = fullUrl(captureId);
  let p = fullCache.get(url);
  if (!p) {
    p = loadImage(url);
    if (url !== jpegFullUrl(captureId)) {
      // RAW couldn't be rendered: fall back to the camera JPEG
      p = p.catch(() => {
        setCaptureState("Couldn't render the RAW for this shot — showing the JPEG");
        return loadImage(jpegFullUrl(captureId));
      });
    }
    p.catch(() => fullCache.delete(url));
    fullCache.set(url, p);
    while (fullCache.size > FULL_CACHE_MAX) fullCache.delete(fullCache.keys().next().value);
  } else {
    fullCache.delete(url); // refresh LRU position
    fullCache.set(url, p);
  }
  return p;
}

function base64ToBlobUrl(b64) {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return URL.createObjectURL(new Blob([bytes], { type: "image/jpeg" }));
}

// ====================================================================
// Photo view: fit / 100% / 200% zoom
//
// Two <img> elements: #preview-image is the ~2000px preview shown in "fit"
// mode; #preview-hires shows the camera's full-resolution JPEG when zoomed,
// so 100% really means 1 image pixel per screen pixel. Both are positioned
// with a CSS transform.
//
// Browsing (arrows / filmstrip) while zoomed keeps the zoom level AND the same
// spot of the frame (e.g. the eye), loading the next shot's full-resolution
// file directly.
// ====================================================================

const view = {
  level: 0,            // 0 = whole shot (fit), 1 = 100%, 2 = 200%
  tx: 0, ty: 0,        // top-left of the displayed image, in stage px
  captureId: null,     // capture currently shown
  low: { url: null, w: 0, h: 0, captureId: null },
  hi: { url: null, w: 0, h: 0, captureId: null },
  hiPending: null,     // { captureId, level, cx, cy, uv } while the first zoom loads
  browse: null,        // { captureId, token } while a zoomed browse loads
  nativeScale: true,   // false if the image is smaller than 100% would need
  lowToken: 0,
};

function stageSize() { return { W: stage.clientWidth, H: stage.clientHeight }; }

function setLowSrc(url) {
  const old = view.low.url;
  if (old && old !== url && old.startsWith("blob:")) setTimeout(() => URL.revokeObjectURL(old), 1000);
}

// Show a shot in fit view (resets zoom). `url` = preview URL or blob URL.
function showLow(captureId, url, onShown) {
  const token = ++view.lowToken;
  // A previous new-shot image that never finished loading (replaced by a newer
  // shot first): free it.
  const stale = view.loadingUrl;
  if (stale && stale !== url && stale !== view.low.url && stale.startsWith("blob:")) URL.revokeObjectURL(stale);
  view.loadingUrl = url;
  view.browse = null;
  clearHiPending();
  const isRaw = typeof url === "string" && url.includes("raw=1");
  const slow = isRaw ? setTimeout(() => {
    if (token === view.lowToken) setCaptureState("Decoding RAW… (a few seconds per shot)");
  }, 300) : null;
  previewImage.onload = () => {
    clearTimeout(slow);
    if (token !== view.lowToken) return;
    if (isRaw) setCaptureState("");
    setLowSrc(url);
    view.low = { url, w: previewImage.naturalWidth, h: previewImage.naturalHeight, captureId };
    view.captureId = captureId;
    view.level = 0;
    releaseHi();
    previewImage.classList.add("visible");
    emptyState.classList.add("hidden");
    render();
    onShotChanged();
    if (onShown) onShown();
  };
  previewImage.onerror = () => {
    clearTimeout(slow);
    if (token !== view.lowToken) return;
    if (isRaw) {
      setCaptureState("Couldn't render the RAW for this shot — showing the JPEG");
      previewImage.src = `/capture/${captureId}/preview.jpg`;
      return;
    }
    setCaptureState("Couldn't load that photo.");
  };
  previewImage.src = url;
}

// Load a shot's fit-view preview in the background without touching zoom.
function refreshLowSilently(captureId) {
  const token = ++view.lowToken;
  const url = previewUrl(captureId);
  previewImage.onload = () => {
    if (token !== view.lowToken || view.captureId !== captureId) return;
    setLowSrc(url);
    view.low = { url, w: previewImage.naturalWidth, h: previewImage.naturalHeight, captureId };
    if (view.level === 0) render();
  };
  previewImage.onerror = null;
  previewImage.src = url;
}

function releaseHi() {
  view.hi = { url: null, w: 0, h: 0, captureId: null };
  hiresImage.classList.remove("visible");
  hiresImage.removeAttribute("src");
}

// Width kept free on the right for the docked focus checker in fit view.
function rightPanelWidth() {
  return document.body.classList.contains("strip-right") && rightPanel.classList.contains("open")
    ? rightPanel.offsetWidth : 0;
}
function rightInset() {
  const strip = rightPanelWidth();
  if (!focusCheck.enabled || !focusCheck.docked) return strip;
  return strip + loupe.offsetWidth + 24;
}

// Height of the filmstrip panel while it is showing. In "fit" view the photo
// shrinks to the space above it so the whole shot stays visible.
function bottomInset() {
  const p = $("bottom-panel");
  return p.classList.contains("open") ? p.offsetHeight : 0;
}

function fitScale(src, inset = bottomInset(), right = rightInset()) {
  const { W, H } = stageSize();
  return Math.min(Math.max(50, W - right) / src.w, Math.max(50, H - inset) / src.h);
}

// Display scale for zoom level 1 (100%) or 2 (200%), in CSS px per image px.
// 100% = one image pixel per physical screen pixel. If the image is smaller
// than that would need, fall back to a sensible enlargement.
function levelScale(level, src = view.hi) {
  const native = level / (window.devicePixelRatio || 1);
  const floor = fitScale(src, 0, 0) * (level === 1 ? 1.5 : 3);
  view.nativeScale = native >= floor;
  return Math.max(native, floor);
}

function currentScale() {
  return view.level === 0 ? fitScale(view.low) : levelScale(view.level);
}

function render(animate = false) {
  if (!view.low.url && !view.hi.url) return;
  const { W, H } = stageSize();
  const zoomed = view.level > 0 && !!view.hi.url;
  const src = zoomed ? view.hi : view.low;
  const s = zoomed ? levelScale(view.level) : fitScale(view.low);
  const dw = src.w * s;
  const dh = src.h * s;

  if (!zoomed) {
    view.tx = (Math.max(50, W - rightInset()) - dw) / 2;
    view.ty = (Math.max(50, H - bottomInset()) - dh) / 2;
  } else {
    view.tx = dw <= W ? (W - dw) / 2 : Math.min(0, Math.max(W - dw, view.tx));
    view.ty = dh <= H ? (H - dh) / 2 : Math.min(0, Math.max(H - dh, view.ty));
  }

  const img = zoomed ? hiresImage : previewImage;
  img.style.transition = animate ? "transform 0.18s ease" : "none"; // glide in step with the panel
  img.style.transform = `translate3d(${view.tx}px, ${view.ty}px, 0) scale(${s})`;
  previewImage.classList.toggle("visible", !zoomed);
  hiresImage.classList.toggle("visible", zoomed);
  stage.classList.toggle("zoomed", zoomed);
  updateBadge();
  renderAfOverlay(dw, dh);
}

function updateBadge() {
  if (view.level === 0) {
    zoomBadge.classList.add("hidden");
    return;
  }
  zoomBadge.textContent = `${view.level * 100}%` + (view.nativeScale ? "" : " (preview res)");
  zoomBadge.classList.remove("hidden");
}

// Which fraction of the image is under stage point (cx, cy) right now.
function normalizedPoint(cx, cy) {
  const zoomed = view.level > 0 && !!view.hi.url;
  const src = zoomed ? view.hi : view.low;
  const s = currentScale();
  const u = (cx - view.tx) / (src.w * s);
  const v = (cy - view.ty) / (src.h * s);
  return { u: Math.min(1, Math.max(0, u)), v: Math.min(1, Math.max(0, v)) };
}

function applyLevel(level, cx, cy, uv) {
  const { u, v } = uv || normalizedPoint(cx, cy);
  view.level = level;
  const s = levelScale(level);
  // Keep the point under the cursor (or the stage center) fixed while zooming.
  view.tx = cx - u * view.hi.w * s;
  view.ty = cy - v * view.hi.h * s;
  render();
}

function resetZoom() {
  if (view.level === 0 && !view.hiPending && !view.browse) return;
  clearHiPending();
  view.browse = null;
  view.level = 0;
  if (pendingNewCaptureId && autoShowEnabled) {
    const id = pendingNewCaptureId;
    pendingNewCaptureId = null;
    setActiveThumb(id);
    showLow(id, previewUrl(id));
  } else if (view.captureId && view.low.captureId !== view.captureId) {
    // Browsed while zoomed and the fit-size preview isn't in yet: load it now.
    showLow(view.captureId, previewUrl(view.captureId));
  }
  // Leave the zoomed image up until the fit-view image for the right shot is in.
  if (view.low.captureId === view.captureId) render();
}

function goToLevel(level, cx, cy) {
  if (!view.low.url) return;
  if (level === 0) { resetZoom(); return; }
  if (view.hiPending || view.browse) return; // already loading
  if (view.hi.url && view.hi.captureId === view.captureId) {
    applyLevel(level, cx, cy);
    return;
  }
  // First zoom on this shot: load the full-resolution original, then zoom in
  // on the spot that was clicked.
  const uv = normalizedPoint(cx, cy);
  const pending = { captureId: view.captureId, level, cx, cy, uv };
  view.hiPending = pending;
  const slow = setTimeout(() => { if (view.hiPending === pending) setCaptureState(slowMsg(pending.captureId)); }, 250);
  loadFull(pending.captureId).then((full) => {
    clearTimeout(slow);
    if (view.hiPending !== pending || view.captureId !== pending.captureId) return; // moved on
    setHi(pending.captureId, full);
    clearHiPending();
    setCaptureState("");
    applyLevel(pending.level, pending.cx, pending.cy, pending.uv);
  }).catch(() => {
    clearTimeout(slow);
    if (view.hiPending === pending) {
      clearHiPending();
      setCaptureState("Couldn't load the full-resolution photo.");
    }
  });
}

function setHi(captureId, full) {
  view.hi = { url: full.url, w: full.w, h: full.h, captureId };
  if (hiresImage.getAttribute("src") !== full.url) hiresImage.src = full.url; // cached + decoded
}

function clearHiPending() {
  view.hiPending = null;
}

function cycleZoom(cx, cy) {
  goToLevel((view.level + 1) % 3, cx, cy);
}

// Show another shot. In fit view this is a normal preview load; while zoomed,
// the new shot opens at the SAME zoom level on the SAME spot of the frame.
function showShot(captureId) {
  pendingNewCaptureId = null;
  if (lv.showing) lvShow(false); // looking at a shot: the live picture steps aside (L brings it back)
  setActiveThumb(captureId);
  if (view.level > 0 && view.hi.url) {
    browseZoomed(captureId);
  } else {
    showLow(captureId, previewUrl(captureId));
  }
}

function browseZoomed(captureId) {
  const { W, H } = stageSize();
  const level = view.level;
  const uv = normalizedPoint(W / 2, H / 2);
  const token = {};
  view.browse = { captureId, token };
  clearHiPending();
  const slow = setTimeout(() => { if (view.browse && view.browse.token === token) setCaptureState(slowMsg(captureId)); }, 250);
  loadFull(captureId).then((full) => {
    clearTimeout(slow);
    if (!view.browse || view.browse.token !== token) return; // user moved on again
    view.browse = null;
    view.captureId = captureId;
    setHi(captureId, full);
    setCaptureState("");
    applyLevel(level, W / 2, H / 2, uv);
    refreshLowSilently(captureId); // so zooming back out shows this shot
    onShotChanged();
    preloadNeighbours(captureId);
  }).catch(() => {
    clearTimeout(slow);
    if (view.browse && view.browse.token === token) {
      view.browse = null;
      setCaptureState("Couldn't load that photo at full resolution.");
    }
  });
}

function slowMsg(captureId) {
  return useRaw(captureId) ? "Decoding RAW… (a few seconds per shot)" : "Loading full resolution…";
}

function preloadNeighbours(captureId) {
  if (rawView) return; // RAW decodes are heavy -- only decode what's asked for
  const items = getFilteredSortedItems();
  const i = items.findIndex((it) => it.captureId === captureId);
  for (const j of [i + 1, i - 1]) {
    if (j >= 0 && j < items.length && items[j].hasJpeg) loadFull(items[j].captureId).catch(() => {});
  }
}

// Called whenever the shot on screen changes.
function onShotChanged() {
  updateSrcBadge();
  if (focusCheck.enabled) updateLoupe();
  if (view.level > 0) preloadNeighbours(view.captureId);
}

function clearSessionView() {
  clearArrivals();
  galleryItems = new Map();
  activeCaptureId = null;
  pendingNewCaptureId = null;
  fullCache.clear();
  focusCache.clear();
  view.lowToken++;
  view.browse = null;
  clearHiPending();
  view.level = 0;
  view.captureId = null;
  setLowSrc(null);
  view.low = { url: null, w: 0, h: 0, captureId: null };
  releaseHi();
  previewImage.classList.remove("visible");
  previewImage.removeAttribute("src");
  emptyState.classList.remove("hidden");
  stage.classList.remove("zoomed");
  updateBadge();
  renderFilmstrip();
  afOverlay.innerHTML = "";
  if (focusCheck.enabled) updateLoupe();
}

// --- interaction: double-click, drag, trackpad scroll, resize ---

stage.addEventListener("dblclick", (ev) => cycleZoom(ev.clientX, ev.clientY));

let drag = null;
stage.addEventListener("mousedown", (ev) => {
  if (ev.button !== 0 || view.level === 0) return;
  drag = { x: ev.clientX, y: ev.clientY, tx: view.tx, ty: view.ty, moved: false };
});
window.addEventListener("mousemove", (ev) => {
  if (!drag) return;
  const dx = ev.clientX - drag.x;
  const dy = ev.clientY - drag.y;
  if (!drag.moved && Math.hypot(dx, dy) < 4) return;
  drag.moved = true;
  stage.classList.add("panning");
  view.tx = drag.tx + dx;
  view.ty = drag.ty + dy;
  render();
});
window.addEventListener("mouseup", () => {
  drag = null;
  stage.classList.remove("panning");
});

stage.addEventListener("wheel", (ev) => {
  ev.preventDefault(); // also blocks trackpad pinch from zooming the whole page
  if (view.level === 0 || ev.ctrlKey) return;
  view.tx -= ev.deltaX;
  view.ty -= ev.deltaY;
  render();
}, { passive: false });

window.addEventListener("resize", () => { render(); if (focusCheck.enabled) updateLoupe(); });

// ====================================================================
// Focus checker
//
// A small window showing the camera's AF point at 100% (or 200%) of the
// full-resolution photo, plus the AF box drawn on the main photo. It starts
// "docked" in the top-right corner; while docked, the fit view leaves room for
// it so it never covers the photo. Drag it anywhere (it then floats), resize it
// from the corner, and double-click its title bar to snap it back.
// ====================================================================

const focusCache = new Map(); // captureId -> Promise<focus json>
const focusCheck = {
  enabled: !!prefs.focusCheck,
  docked: prefs.loupeDocked !== false,
  zoom: prefs.loupeZoom === 2 ? 2 : 1,
  data: null,          // focus json for view.captureId (or null)
  dataFor: null,
  full: null,          // { url, w, h } full-res of view.captureId
  token: 0,
};

function loadFocus(captureId) {
  let p = focusCache.get(captureId);
  if (!p) {
    p = fetch(focusUrl(captureId)).then((r) => {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then((d) => {
      // "still reading" answers shouldn't be cached
      if (!d.found && /try again/i.test(d.reason || "")) focusCache.delete(captureId);
      return d;
    });
    p.catch(() => focusCache.delete(captureId));
    focusCache.set(captureId, p);
  }
  return p;
}

function applyLoupeGeometry() {
  const size = prefs.loupeSize;
  if (size && size.w && size.h) {
    loupe.style.width = `${Math.max(180, size.w)}px`;
    loupe.style.height = `${Math.max(200, size.h)}px`;
  }
  if (focusCheck.docked || !prefs.loupePos) {
    loupe.style.left = "";
    loupe.style.top = "12px";
    loupe.style.right = `${12 + rightPanelWidth()}px`; // beside the filmstrip panel when it's open
  } else {
    const { x, y } = clampLoupePos(prefs.loupePos.x, prefs.loupePos.y);
    loupe.style.right = "";
    loupe.style.left = `${x}px`;
    loupe.style.top = `${y}px`;
  }
}

function clampLoupePos(x, y) {
  const maxX = Math.max(0, window.innerWidth - 60);
  const maxY = Math.max(0, window.innerHeight - 40);
  return { x: Math.min(maxX, Math.max(0, x)), y: Math.min(maxY, Math.max(0, y)) };
}

function setFocusCheck(on) {
  focusCheck.enabled = on;
  prefs.focusCheck = on;
  savePrefs();
  focusBtn.classList.toggle("on", on);
  loupe.classList.toggle("hidden", !on);
  if (on) {
    applyLoupeGeometry();
    updateLoupe();
  } else {
    afOverlay.innerHTML = "";
  }
  render(true);
}

function setLoupeZoom(z) {
  focusCheck.zoom = z;
  prefs.loupeZoom = z;
  savePrefs();
  loupe.querySelectorAll(".loupe-zoom").forEach((b) => b.classList.toggle("active", Number(b.dataset.zoom) === z));
  drawLoupe();
}

function updateLoupe() {
  const id = view.captureId;
  const token = ++focusCheck.token;
  focusCheck.data = null;
  focusCheck.dataFor = id;
  focusCheck.full = null;
  loupeLabel.textContent = "";
  if (!id) {
    loupeView.style.backgroundImage = "none";
    loupeBox.style.display = "none";
    loupeMsg.textContent = "No photo yet.";
    afOverlay.innerHTML = "";
    return;
  }
  const item = galleryItems.get(id);
  loupeMsg.textContent = "Reading focus point…";
  loadFocus(id).then((d) => {
    if (token !== focusCheck.token) return;
    focusCheck.data = d;
    loupeLabel.textContent = (item ? item.baseName + " · " : "") + (d.label || "");
    render();
    loupeMsg.textContent = d.found ? "Loading…" : "";
    return loadFull(id).then((full) => {
      if (token !== focusCheck.token) return;
      focusCheck.full = full;
      drawLoupe();
    });
  }).catch(() => {
    if (token !== focusCheck.token) return;
    loupeMsg.textContent = "Couldn't read the focus point for this shot.";
  });
}

function drawLoupe() {
  const d = focusCheck.data;
  const full = focusCheck.full;
  if (!d || !full) return;
  const vw = loupeView.clientWidth;
  const vh = loupeView.clientHeight;
  const s = focusCheck.zoom / (window.devicePixelRatio || 1); // CSS px per image px
  const center = d.found ? d.primary : { x: 0.5, y: 0.5, w: 0, h: 0 };
  const cx = center.x * full.w;
  const cy = center.y * full.h;
  loupeView.style.backgroundImage = `url("${full.url}")`;
  loupeView.style.backgroundSize = `${full.w * s}px ${full.h * s}px`;
  loupeView.style.backgroundPosition = `${vw / 2 - cx * s}px ${vh / 2 - cy * s}px`;
  if (d.found) {
    const bw = center.w * full.w * s;
    const bh = center.h * full.h * s;
    loupeBox.style.display = "block";
    loupeBox.style.width = `${bw}px`;
    loupeBox.style.height = `${bh}px`;
    loupeBox.style.left = `${vw / 2 - bw / 2}px`;
    loupeBox.style.top = `${vh / 2 - bh / 2}px`;
    loupeMsg.textContent = "";
  } else {
    loupeBox.style.display = "none";
    loupeMsg.textContent = (d.reason || "No focus point recorded.") + " Showing the center of the frame.";
  }
}

// AF boxes on the main photo, in stage px (dw x dh = displayed image size).
function renderAfOverlay(dw, dh) {
  const d = focusCheck.data;
  if (!focusCheck.enabled || !d || !d.found || focusCheck.dataFor !== view.captureId) {
    if (afOverlay.firstChild) afOverlay.innerHTML = "";
    return;
  }
  const boxes = [[d.primary, ""], ...(d.others || []).map((b) => [b, "other"])];
  afOverlay.innerHTML = "";
  for (const [b, cls] of boxes) {
    const el = document.createElement("div");
    el.className = "af-box" + (cls ? " " + cls : "");
    const w = Math.max(6, b.w * dw);
    const h = Math.max(6, b.h * dh);
    el.style.left = `${view.tx + b.x * dw - w / 2}px`;
    el.style.top = `${view.ty + b.y * dh - h / 2}px`;
    el.style.width = `${w}px`;
    el.style.height = `${h}px`;
    afOverlay.appendChild(el);
  }
}

// dragging the loupe by its title bar
let loupeDrag = null;
loupeHeader.addEventListener("mousedown", (ev) => {
  if (ev.button !== 0 || ev.target.closest("button")) return;
  const r = loupe.getBoundingClientRect();
  loupeDrag = { dx: ev.clientX - r.left, dy: ev.clientY - r.top, moved: false };
  ev.preventDefault();
});
window.addEventListener("mousemove", (ev) => {
  if (!loupeDrag) return;
  const { x, y } = clampLoupePos(ev.clientX - loupeDrag.dx, ev.clientY - loupeDrag.dy);
  if (!loupeDrag.moved) {
    loupeDrag.moved = true;
    focusCheck.docked = false;
    loupe.style.right = "";
  }
  loupe.style.left = `${x}px`;
  loupe.style.top = `${y}px`;
});
window.addEventListener("mouseup", () => {
  if (!loupeDrag) return;
  const moved = loupeDrag.moved;
  loupeDrag = null;
  if (!moved) return;
  const r = loupe.getBoundingClientRect();
  prefs.loupeDocked = false;
  prefs.loupePos = { x: r.left, y: r.top };
  savePrefs();
  render(true); // photo can use the full width again
});
loupeHeader.addEventListener("dblclick", (ev) => {
  if (ev.target.closest("button")) return;
  focusCheck.docked = true;
  prefs.loupeDocked = true;
  savePrefs();
  applyLoupeGeometry();
  render(true);
});
loupe.querySelectorAll(".loupe-zoom").forEach((b) => {
  b.addEventListener("click", () => setLoupeZoom(Number(b.dataset.zoom)));
});
$("loupe-close").addEventListener("click", () => setFocusCheck(false));
focusBtn.addEventListener("click", () => setFocusCheck(!focusCheck.enabled));

// Resizing from the corner: redraw, remember the size, re-fit the photo.
if (window.ResizeObserver) {
  let lastW = 0, lastH = 0;
  new ResizeObserver(() => {
    if (!focusCheck.enabled) return;
    const w = loupe.offsetWidth, h = loupe.offsetHeight;
    if (w === lastW && h === lastH) return;
    lastW = w; lastH = h;
    prefs.loupeSize = { w, h };
    savePrefs();
    drawLoupe();
    if (focusCheck.docked) render();
  }).observe(loupe);
}

// ====================================================================
// Edge-triggered retractable panels
// ====================================================================

const PIN_STORAGE_KEY = "cameratether.pinnedPanels";
const SHOW_DELAY_MS = 120;
const HIDE_DELAY_MS = 450;

function loadPins() {
  try { return JSON.parse(localStorage.getItem(PIN_STORAGE_KEY)) || {}; } catch (e) { return {}; }
}
function savePins() {
  try {
    const pins = {};
    for (const [name, p] of Object.entries(panels)) pins[name] = p.pinned;
    localStorage.setItem(PIN_STORAGE_KEY, JSON.stringify(pins));
  } catch (e) { /* storage unavailable -- pins just won't persist */ }
}

const panels = {};

// How close to a window edge the pointer has to come to slide a panel out.
// Generous, so in full screen the panel opens well before the pointer reaches
// the very top (where macOS drops its menu bar over it).
const EDGE_PX = 38;

function setupPanel(name, el, onOpen) {
  const p = { name, el, onOpen, pinned: false, hover: false, atEdge: false, showTimer: null, hideTimer: null };
  panels[name] = p;

  const scheduleHide = () => {
    clearTimeout(p.hideTimer);
    p.hideTimer = setTimeout(() => closePanel(p), HIDE_DELAY_MS);
  };

  p.edgeEnter = () => {
    p.atEdge = true;
    p.hover = true;
    clearTimeout(p.hideTimer);
    clearTimeout(p.showTimer);
    p.showTimer = setTimeout(() => openPanel(p), SHOW_DELAY_MS);
  };
  p.edgeLeave = () => {
    p.atEdge = false;
    p.hover = p.el.matches(":hover");
    clearTimeout(p.showTimer);
    if (!p.hover) scheduleHide();
  };
  el.addEventListener("mouseenter", () => {
    p.hover = true;
    clearTimeout(p.hideTimer);
  });
  el.addEventListener("mouseleave", () => {
    p.hover = false;
    scheduleHide();
  });
  // If a control inside was holding it open (e.g. a dropdown), retract once
  // focus leaves and the pointer is elsewhere.
  el.addEventListener("focusout", () => {
    setTimeout(() => { if (!p.hover) scheduleHide(); }, 0);
  });
  return p;
}

// Which edge (if any) the pointer is near. Corners go to the nearer edge.
function edgeAt(x, y) {
  const W = window.innerWidth, H = window.innerHeight;
  const cands = [];
  if (y < EDGE_PX) cands.push(["top", y]);
  if (H - y < EDGE_PX) cands.push(["bottom", H - y]);
  if (x < EDGE_PX) cands.push(["left", x]);
  if (W - x < EDGE_PX && document.body.classList.contains("strip-right")) cands.push(["right", W - x]);
  cands.sort((a, b) => a[1] - b[1]);
  return cands.length ? cands[0][0] : null;
}
function updateEdges(edge) {
  for (const p of Object.values(panels)) {
    const hot = edge === p.name;
    if (hot && !p.atEdge) p.edgeEnter();
    else if (!hot && p.atEdge) p.edgeLeave();
  }
}
window.addEventListener("mousemove", (ev) => {
  if (ev.buttons || drag || loupeDrag) return; // don't pop panels open mid-drag
  if (!$("confirm").classList.contains("hidden")) return;
  updateEdges(edgeAt(ev.clientX, ev.clientY));
});
document.documentElement.addEventListener("mouseleave", () => updateEdges(null));

function isEditable(node) {
  return !!node && ["INPUT", "SELECT", "TEXTAREA"].includes(node.tagName) &&
    !(node.tagName === "INPUT" && node.type === "checkbox");
}

// The small readout at the top left (messages, shot timing, errors, zoom)
// sits just below the top bar while that bar is out, instead of under it.
function placeHud() {
  const top = $("top-panel");
  const y = top.classList.contains("open") ? `${top.offsetHeight + 8}px` : "";
  $("hud").style.top = y;
  $("lv-bar").style.top = y;
  $("lv-back-btn").style.top = y;
}

function openPanel(p) {
  clearTimeout(p.hideTimer);
  p.el.classList.add("open");
  if (p.name === "top") placeHud();
  if (p.name === "left") document.body.classList.add("left-open");
  if (p.name === "right") { document.body.classList.add("right-open"); applyLoupeGeometry(); }
  if (p.name === "bottom" || p.name === "right") render(true);
  if (p.onOpen) p.onOpen();
}

function closePanel(p) {
  if (p.pinned || p.hover) return;
  if (p.el.contains(document.activeElement) && isEditable(document.activeElement)) return;
  p.el.classList.remove("open");
  if (p.name === "top") placeHud();
  if (p.name === "left") document.body.classList.remove("left-open");
  if (p.name === "right") { document.body.classList.remove("right-open"); applyLoupeGeometry(); }
  if (p.name === "bottom" || p.name === "right") render(true);
}

function setPinned(p, pinned) {
  p.pinned = pinned;
  p.el.querySelectorAll(".pin-btn").forEach((b) => {
    b.classList.toggle("pinned", pinned);
    b.textContent = pinned ? "PINNED" : "PIN";
  });
  if (pinned) openPanel(p);
  else closePanel(p);
  savePins();
}

setupPanel("top", $("top-panel"));
setupPanel("bottom", $("bottom-panel"));
setupPanel("right", rightPanel);
setupPanel("left", $("left-panel"), () => {
  // Settings are cached from connect time; refresh at most every 30 s so
  // brushing the screen edge doesn't hammer the camera with sessions.
  if (cameraConnected && Date.now() - lastSettingsRequestAt > 30000) requestSettings();
});

document.querySelectorAll(".pin-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const p = panels[btn.dataset.panel];
    setPinned(p, !p.pinned);
  });
});

settingsBtn.addEventListener("click", () => {
  const p = panels.left;
  setPinned(p, !p.pinned);
});
settingsRefreshBtn.addEventListener("click", requestSettings);

// ---- filmstrip along the bottom, or as its own panel on the right ----
function setStripSide(side, save = true) {
  const right = side === "right";
  document.body.classList.toggle("strip-right", right);
  if (right) rightPanel.appendChild(filmstripEl);
  else $("bottom-panel").insertBefore(filmstripEl, $("controls"));
  stripSideBtn.textContent = right ? "MOVE TO BOTTOM" : "MOVE TO RIGHT";
  stripSideBtn.title = right ? "Put the filmstrip back along the bottom"
                             : "Show the filmstrip as a panel on the right instead of along the bottom";
  if (save) { prefs.stripSide = right ? "right" : "bottom"; savePrefs(); }
  if (right && save) openPanel(panels.right);
  if (!right) {
    panels.right.pinned = false;
    rightPanel.classList.remove("open");
    document.body.classList.remove("right-open");
  }
  applyLoupeGeometry();
  scrollStripToEnd();
  render(true);
}
function scrollStripToEnd() {
  requestAnimationFrame(() => {
    filmstripTrack.scrollLeft = filmstripTrack.scrollWidth;
    filmstripTrack.scrollTop = filmstripTrack.scrollHeight;
  });
}
stripSideBtn.addEventListener("click", () => {
  setStripSide(document.body.classList.contains("strip-right") ? "bottom" : "right");
});
setStripSide(prefs.stripSide === "right" ? "right" : "bottom", false);

{
  const pins = loadPins();
  for (const [name, p] of Object.entries(panels)) {
    if (name === "right" && prefs.stripSide !== "right") continue;
    if (pins[name]) setPinned(p, true);
  }
}

// ====================================================================
// Full screen
// ====================================================================

// Inside the CameraTether app window the native window goes full screen
// (Mac green button behaviour); in a browser, the page does.
const nativeBridge = (window.webkit && window.webkit.messageHandlers &&
                      window.webkit.messageHandlers.cameratether) || null;
if (nativeBridge) document.documentElement.classList.add("in-app");

function toggleFullscreen() {
  if (nativeBridge) { nativeBridge.postMessage("fullscreen"); return; }
  if (document.fullscreenElement) document.exitFullscreen();
  else if (document.documentElement.requestFullscreen) document.documentElement.requestFullscreen().catch(() => {});
}
// Called by the app window when it enters/leaves full screen.
window.ctNativeFullscreen = (on) => {
  fullscreenBtn.textContent = on ? "EXIT FULL SCREEN" : "FULL SCREEN";
  setTimeout(render, 50);
};
fullscreenBtn.addEventListener("click", toggleFullscreen);
document.addEventListener("fullscreenchange", () => {
  fullscreenBtn.textContent = document.fullscreenElement ? "EXIT FULL SCREEN" : "FULL SCREEN";
  render();
});

// ====================================================================
// Filmstrip / gallery
// ====================================================================

function upsertGalleryItem(capture, opts = {}) {
  const existing = galleryItems.get(capture.captureId);
  const item = existing || { captureId: capture.captureId, thumbBase64: null, elem: null };
  item.baseName = capture.baseName;
  item.capturedAt = capture.capturedAt;
  item.hasJpeg = capture.hasJpeg;
  item.hasRaw = capture.hasRaw;
  item.rating = capture.rating || 0;
  item.rawPending = !!capture.rawPending; // RAW still on the card, copied once shooting pauses
  item.previewFromRaw = !!capture.previewFromRaw; // RAW-only shot: camera JPEG from inside the RAW
  item.rawOnCard = !!capture.rawOnCard; // its RAW is on the card, not (yet) on the computer
  scheduleRatedCount();
  if (opts.thumbBase64) item.thumbBase64 = opts.thumbBase64;
  const isNew = !existing;
  galleryItems.set(capture.captureId, item);

  if (!opts.skipRender) {
    if (existing && existing.elem && existing.elem.parentNode) {
      const fresh = buildThumbElement(item);
      existing.elem.parentNode.replaceChild(fresh, existing.elem);
      item.elem = fresh;
    } else {
      // Add just this one thumbnail (4.6 rebuilt the whole strip -- every
      // picture in it -- for each new shot, which got slower as a session grew).
      insertThumb(item);
    }
  }
  if (item.hasJpeg && !item.thumbBase64) requestThumbnail(capture.captureId);
  if (isNew && !opts.skipRender) {
    // A brand-new live capture -- scroll it into view at the end of the strip.
    scrollStripToEnd();
  }
}

function renderFilmstrip() {
  filmstripTrack.innerHTML = "";
  // Oldest left, newest right -- matches natural chronological reading order.
  const items = Array.from(galleryItems.values()).sort((a, b) => a.capturedAt - b.capturedAt);
  for (const item of items) {
    const thumb = buildThumbElement(item);
    item.elem = thumb;
    filmstripTrack.appendChild(thumb);
  }
  applyFilter();
}

// Oldest left, newest right; a new shot almost always goes at the end.
function insertThumb(item) {
  const el = buildThumbElement(item);
  item.elem = el;
  let before = null;
  for (let n = filmstripTrack.lastElementChild; n; n = n.previousElementSibling) {
    const other = galleryItems.get(n.dataset.captureId);
    if (!other || other.capturedAt <= item.capturedAt) break;
    before = n;
  }
  filmstripTrack.insertBefore(el, before);
}

function buildThumbElement(item) {
  const thumb = document.createElement("div");
  thumb.className = "thumb";
  thumb.dataset.captureId = item.captureId;
  if (item.captureId === activeCaptureId) thumb.classList.add("active");
  if (item.rating < activeFilterMin) thumb.classList.add("filtered-out");

  if (item.thumbBase64) {
    const img = document.createElement("img");
    img.src = `data:image/jpeg;base64,${item.thumbBase64}`;
    thumb.appendChild(img);
  } else {
    const placeholder = document.createElement("div");
    placeholder.className = "thumb-placeholder";
    placeholder.textContent = "…";
    thumb.appendChild(placeholder);
  }

  if (item.rawPending) {
    const badge = document.createElement("div");
    badge.className = "thumb-raw";
    badge.textContent = "RAW…";
    thumb.appendChild(badge);
  }

  const name = document.createElement("div");
  name.className = "thumb-name";
  name.textContent = item.baseName || "";
  name.title = item.baseName || "";
  thumb.appendChild(name);

  const stars = document.createElement("div");
  stars.className = "thumb-stars";
  for (let n = 1; n <= 4; n++) {
    const star = document.createElement("span");
    star.textContent = "★";
    star.dataset.star = String(n);
    if (n <= item.rating) star.classList.add("filled");
    star.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const newRating = item.rating === n ? 0 : n; // click the same star again to clear
      sendRating(item.captureId, newRating);
    });
    stars.appendChild(star);
  }
  thumb.appendChild(stars);

  thumb.addEventListener("click", () => { if (item.hasJpeg) showShot(item.captureId); });
  return thumb;
}

function updateThumbImage(captureId, base64) {
  const item = galleryItems.get(captureId);
  if (!item) return;
  item.thumbBase64 = base64;
  if (item.elem && item.elem.parentNode) {
    const src = `data:image/jpeg;base64,${base64}`;
    const img = item.elem.querySelector("img");
    const placeholder = item.elem.querySelector(".thumb-placeholder");
    if (img) img.src = src;
    else if (placeholder) {
      const fresh = document.createElement("img");
      fresh.src = src;
      item.elem.replaceChild(fresh, placeholder);
    }
  }
}

function updateThumbStars(captureId) {
  const item = galleryItems.get(captureId);
  if (!item || !item.elem) return;
  item.elem.querySelectorAll(".thumb-stars span").forEach((el) => {
    el.classList.toggle("filled", parseInt(el.dataset.star, 10) <= item.rating);
  });
}

function setActiveThumb(captureId) {
  activeCaptureId = captureId;
  for (const item of galleryItems.values()) {
    if (item.elem) item.elem.classList.toggle("active", item.captureId === captureId);
  }
}

function applyFilter() {
  for (const item of galleryItems.values()) {
    if (!item.elem) continue;
    item.elem.classList.toggle("filtered-out", item.rating < activeFilterMin);
  }
}

filterButtons.forEach((btn) => {
  btn.addEventListener("click", () => {
    filterButtons.forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    activeFilterMin = parseInt(btn.dataset.min, 10);
    applyFilter();
  });
});

function getFilteredSortedItems() {
  return Array.from(galleryItems.values())
    .filter((item) => item.rating >= activeFilterMin && item.hasJpeg)
    .sort((a, b) => a.capturedAt - b.capturedAt);
}

function navigate(direction) {
  // direction: -1 = older (left), +1 = newer (right).
  const items = getFilteredSortedItems();
  if (items.length === 0) return;

  const current = (view.browse && view.browse.captureId) || activeCaptureId;
  let index = items.findIndex((i) => i.captureId === current);
  if (index === -1) {
    index = items.length - 1; // nothing selected yet -- start at the newest
  } else {
    index = direction > 0 ? Math.min(items.length - 1, index + 1) : Math.max(0, index - 1);
  }

  const target = items[index];
  if (target.captureId === current && view.captureId === target.captureId) return;
  showShot(target.captureId);
  if (target.elem) target.elem.scrollIntoView({ inline: "center", block: "nearest" });
}

autoShowToggle.addEventListener("change", () => {
  autoShowEnabled = autoShowToggle.checked;
});


// In-page yes/no dialog (the app window has no browser dialogs).
function askConfirm(title, text, okLabel) {
  return new Promise((resolve) => {
    const box = $("confirm");
    $("confirm-title").textContent = title;
    $("confirm-text").textContent = text;
    const ok = $("confirm-ok");
    const cancel = $("confirm-cancel");
    ok.textContent = okLabel || "OK";
    const done = (v) => {
      box.classList.add("hidden");
      ok.onclick = cancel.onclick = null;
      window.removeEventListener("keydown", onKey, true);
      resolve(v);
    };
    const onKey = (ev) => {
      if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); done(false); }
      else if (ev.key === "Enter") { ev.preventDefault(); ev.stopPropagation(); done(true); }
      else ev.stopPropagation(); // no shooting / rating while the dialog is up
    };
    ok.onclick = () => done(true);
    cancel.onclick = () => done(false);
    window.addEventListener("keydown", onKey, true);
    box.classList.remove("hidden");
    ok.focus();
  });
}

newSessionBtn.addEventListener("click", async () => {
  const where = sessionFolder ? `“${sessionFolder}”` : "the current session folder";
  const ok = await askConfirm("Start a new session?",
    "The filmstrip will be cleared. Photos already taken stay saved in " + where +
    ". New photos will go into a new session folder.", "Start New Session");
  if (ok) send({ type: "new_session" });
});

// ---- Quit ----
let quitting = false;
$("quit-btn").addEventListener("click", async () => {
  if (quitting) return;
  const ok = await askConfirm("Quit CameraTether?",
    "The camera connection is closed properly and any RAW files still on the card are copied first.",
    "Quit");
  if (!ok) return;
  if (!send({ type: "quit_app" })) {
    if (nativeBridge) nativeBridge.postMessage("quit"); // service already gone
    return;
  }
  quitting = true;
  showQuitting(null);
});
// Called by the app window when quitting from the menu / Cmd-Q / close button.
window.ctNativeQuitting = () => { quitting = true; showQuitting(null); };

function showQuitting(rawCount) {
  $("quit-overlay").classList.remove("hidden");
  $("quit-text").textContent = rawCount
    ? `Closing the camera connection and copying ${rawCount} RAW file${rawCount === 1 ? "" : "s"} still on the card…`
    : "Closing the camera connection…";
}

// ====================================================================
// Camera settings panel
// ====================================================================

function formatShutterSpeedLabel(raw) {
  // Camera reports shutter speed as decimal seconds -- convert to the
  // traditional display (fractions for fast speeds, "Ns" for slow ones).
  // DISPLAY ONLY: the <option value> stays the raw string the camera expects.
  const num = parseFloat(raw);
  if (Number.isNaN(num) || num <= 0) return raw;
  if (num >= 1) return `${parseFloat(num.toFixed(3))}s`;
  return `1/${Math.round(1 / num)}`;
}

function renderSettings(settings) {
  settingsList.innerHTML = "";
  if (!settings || settings.length === 0) {
    const empty = document.createElement("div");
    empty.id = "settings-empty";
    empty.textContent = "This camera didn't report any of the known adjustable settings.";
    settingsList.appendChild(empty);
    return;
  }

  for (const s of settings) {
    const row = document.createElement("div");
    row.className = "setting-row" + (s.readonly ? " readonly" : "");
    row.dataset.settingName = s.name;

    const label = document.createElement("label");
    label.textContent = s.label;
    row.appendChild(label);

    const isShutterSpeed = s.name === "shutterspeed";

    let control;
    if (s.choices && s.choices.length > 0) {
      control = document.createElement("select");
      for (const choice of s.choices) {
        const opt = document.createElement("option");
        opt.value = choice; // raw value -- always what gets sent back to the camera
        opt.textContent = isShutterSpeed ? formatShutterSpeedLabel(choice) : choice;
        if (choice === s.current) opt.selected = true;
        control.appendChild(opt);
      }
    } else if (s.range) {
      control = document.createElement("input");
      control.type = "number";
      control.min = s.range.min;
      control.max = s.range.max;
      control.step = s.range.step;
      control.value = s.current ?? "";
    } else {
      control = document.createElement("input");
      control.type = "text";
      control.value = (isShutterSpeed ? formatShutterSpeedLabel(s.current) : s.current) ?? "";
    }
    control.disabled = !!s.readonly;
    control.addEventListener("change", () => {
      setCameraSetting(s.name, control.value);
      // Hand keyboard focus back to the app so Space/arrow shortcuts work
      // again right after changing a setting.
      control.blur();
    });
    row.appendChild(control);
    settingsList.appendChild(row);
  }
}

function updateSettingControl(name, value) {
  const row = settingsList.querySelector(`.setting-row[data-setting-name="${CSS.escape(name)}"]`);
  if (!row) return;
  const control = row.querySelector("select, input");
  if (!control) return;
  if (value === null || value === undefined) return; // camera didn't confirm -- keep what's shown
  if (control.tagName === "SELECT") {
    const v = String(value);
    if (![...control.options].some((o) => o.value === v)) {
      // A value the camera reports that isn't in the list: add it rather than blank the menu.
      const opt = document.createElement("option");
      opt.value = v;
      opt.textContent = name === "shutterspeed" ? formatShutterSpeedLabel(v) : v;
      control.appendChild(opt);
    }
    control.value = v;
    return;
  }
  control.value = value;
}

// ====================================================================
// Keyboard
// ====================================================================

// Buttons shouldn't keep keyboard focus after a click (a focused SHOOT button
// would otherwise react to Space a second time).
document.addEventListener("click", (ev) => {
  const b = ev.target.closest && ev.target.closest("button, input[type=checkbox]");
  if (b) b.blur();
});

shootBtn.addEventListener("click", shoot);

window.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") {
    resetZoom();
    return;
  }
  if (isEditable(ev.target)) return; // typing/choosing in a settings control
  if (ev.metaKey || ev.ctrlKey || ev.altKey) return;

  switch (ev.code) {
    case "Space":
      ev.preventDefault();
      if (!ev.repeat) shoot(); // holding the key must not machine-gun the shutter
      break;
    case "ArrowLeft":
      ev.preventDefault();
      navigate(-1);
      break;
    case "ArrowRight":
      ev.preventDefault();
      navigate(1);
      break;
    case "KeyF":
      toggleFullscreen();
      break;
    case "KeyC":
      if (!ev.repeat) setFocusCheck(!focusCheck.enabled);
      break;
    case "KeyR":
      if (!ev.repeat) setRawView(!rawView);
      break;
    case "KeyL":
      if (ev.repeat) break;
      if (lv.on && !lv.showing) lvShow(true);
      else setLiveView(!lv.on);
      break;
    case "KeyA":
      if (!ev.repeat && lv.on) lvAutofocus();
      break;
    case "KeyG":
      if (!ev.repeat && lv.on) lvSetGrid(!lv.grid);
      break;
    case "KeyZ":
      if (!ev.repeat && lv.on) lvStepZoom(ev.shiftKey ? -1 : 1);
      break;
    case "Digit0": case "Numpad0":
    case "Digit1": case "Numpad1":
    case "Digit2": case "Numpad2":
    case "Digit3": case "Numpad3":
    case "Digit4": case "Numpad4":
      // 1-4 = star rating for the shot on screen, 0 = clear it.
      if (!ev.repeat) rateShownShot(parseInt(ev.code.slice(-1), 10));
      break;
  }
});


// ====================================================================
// RAW VIEW: show a rendering of the RAW file instead of the camera JPEG
// ====================================================================

function reshowCurrent() {
  const id = view.captureId;
  if (!id) { updateSrcBadge(); return; }
  if (view.level > 0 && view.hi.url) browseZoomed(id);
  else showLow(id, previewUrl(id));
  if (focusCheck.enabled) updateLoupe();
}

function updateSrcBadge() {
  const id = view.captureId;
  const item = id ? galleryItems.get(id) : null;
  if (!rawView || !item) { srcBadge.classList.add("hidden"); return; }
  srcBadge.classList.remove("hidden");
  if (item.hasRaw) { srcBadge.textContent = "RAW"; srcBadge.className = "raw"; }
  else {
    srcBadge.textContent = item.rawPending ? "JPEG · RAW still on card"
      : (destination === "card" ? "JPEG · RAW stays on the card" : "JPEG · no RAW");
    srcBadge.className = "jpeg";
  }
}

function setRawView(on) {
  rawView = on;
  prefs.rawView = on;
  savePrefs();
  rawBtn.classList.toggle("on", on);
  setCaptureState(on ? "RAW view on — shots are decoded from the RAW file (slower)" : "RAW view off — showing the camera JPEG");
  reshowCurrent();
}
rawBtn.addEventListener("click", () => setRawView(!rawView));

$("retry-btn").addEventListener("click", () => {
  send({ type: "retry_failed" });
  setCaptureState("Trying the files that weren't copied again…");
});

// ---- SAVE TO: card / computer / both ----
const DEST_MSG = {
  card: "SAVE TO CARD — the camera keeps everything on its card; the app shows each shot (RAWs stay on the card)",
  computer: "SAVE TO COMPUTER — straight to the computer, nothing on the card (no card needed)",
  both: "SAVE TO BOTH — on the card and copied to the computer, RAWs included",
};
function setDestinationButtons(mode) {
  destination = mode;
  destButtons.forEach((b) => b.classList.toggle("on", b.dataset.dest === mode));
  updateSrcBadge();
}
destButtons.forEach((b) => b.addEventListener("click", () => {
  const mode = b.dataset.dest;
  prefs.destination = mode;
  savePrefs();
  setDestinationButtons(mode);
  send({ type: "set_destination", mode });
  setCaptureState(DEST_MSG[mode]);
}));
setDestinationButtons(prefs.destination || (prefs.copyRaw === false ? "card" : "both"));


// ====================================================================
// LIVE VIEW (4.9): the camera's live picture, fetched frame by frame
// ====================================================================
// The service grabs frames from the camera between shots and events; the
// window asks for the next one (/liveview.jpg?after=<n>) only once it has
// drawn the last, so frames never pile up and the picture is always current.
// The D810 sends 640x424 frames; Z (zoom) magnifies around the camera's focus
// point on the camera itself, which shows real detail rather than blowing
// the small frame up.

const lv = {
  on: false, running: false, showing: false, token: 0, seq: 0,
  shown: [], lastFrameAt: 0, grid: !!prefs.lvGrid,
  focus: null, focusSupport: null, pendingAf: null, afFlash: null, afOnClick: !!prefs.lvAfOnClick,
  zoomChoices: null, zoomValue: null, lastShotId: null,
};
const lvEl = $("liveview");
const lvImg = $("lv-img");
const lvBtn = $("lv-btn");
const lvAfBtn = $("lv-af-btn");
const ZOOM_LABEL = (c) => (/entire|full|fit/i.test(c) ? "FIT" : c.replace(/\s+/g, ""));

function setLiveView(on) {
  if (on && !cameraConnected) { setCaptureState("Connect the camera to use live view."); return; }
  send({ type: "liveview", on });
  if (on) lvState("starting", {});
  else lvState("off", {});
}

function lvState(state, ev) {
  if (state === "starting" || state === "on") {
    const was = lv.on;
    lv.on = true;
    lv.running = state === "on";
    lvBtn.classList.add("on");
    if (!was) {
      lv.seq = 0;
      lv.shown = [];
      lv.lastShotId = null;
      lv.focus = null;
      lv.pendingAf = null;
      lv.afFlash = null;
      $("lv-af").classList.add("hidden");
      $("lv-last").classList.add("hidden");
      $("lv-wait").classList.remove("hidden");
      $("lv-wait").textContent = "Starting live view…";
      lvImg.removeAttribute("src");
      lvShow(true);
      lvLoop(++lv.token);
      setCaptureState("Live view on — click the picture to move the focus point, A focuses, Z zooms, G grid, L turns it off");
    }
    if (state === "on") {
      lv.zoomChoices = ev.zoomChoices ? ev.zoomChoices.choices : null;
      lv.zoomValue = ev.zoomChoices ? ev.zoomChoices.value : null;
      lvRenderZoom();
    }
    return;
  }
  // off
  const was = lv.on;
  lv.on = lv.running = false;
  lv.token++;
  lvBtn.classList.remove("on");
  lvShow(false);
  $("lv-back-btn").classList.add("hidden");
  const old = lvImg.dataset.url;
  lvImg.removeAttribute("src");
  if (old) { URL.revokeObjectURL(old); delete lvImg.dataset.url; }
  if (was) setCaptureState(ev.reason ? `Live view off — ${ev.reason}` : "Live view off");
}

function lvShow(show) {
  lv.showing = show && lv.on;
  lvEl.classList.toggle("hidden", !lv.showing);
  $("lv-back-btn").classList.toggle("hidden", !lv.on || lv.showing);
  if (lv.showing) lvLayoutGrid();
}

const lvSleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function lvLoop(token) {
  while (lv.token === token) {
    let r;
    try {
      r = await fetch(`/liveview.jpg?after=${lv.seq}`, { cache: "no-store" });
    } catch (e) {
      await lvSleep(300);
      continue;
    }
    if (lv.token !== token) return;
    if (r.status === 204) { lvTick(); continue; }  // no new frame within a second
    if (!r.ok) { await lvSleep(300); continue; }
    const seq = parseInt(r.headers.get("X-Frame-Seq") || "0", 10);
    const fh = r.headers.get("X-Focus");
    const url = URL.createObjectURL(await r.blob());
    const im = new Image();
    im.src = url;
    try { await im.decode(); } catch (e) { URL.revokeObjectURL(url); continue; }
    if (lv.token !== token) { URL.revokeObjectURL(url); return; }
    const old = lvImg.dataset.url;
    lvImg.src = url;
    lvImg.dataset.url = url;
    if (old) URL.revokeObjectURL(old);
    if (seq > lv.seq) lv.seq = seq;
    lvSetFocus(fh);
    if (!lv.natural || lv.natural[0] !== im.naturalWidth || lv.natural[1] !== im.naturalHeight) {
      lv.natural = [im.naturalWidth, im.naturalHeight];
      lvLayoutGrid();
    }
    $("lv-wait").classList.add("hidden");
    const now = performance.now();
    lv.lastFrameAt = now;
    lv.shown.push(now);
    lvTick();
  }
}

function lvTick() {
  const now = performance.now();
  lv.shown = lv.shown.filter((t) => now - t < 2000);
  const stalled = !lv.lastFrameAt || now - lv.lastFrameAt > 1500;
  lvEl.classList.toggle("stalled", stalled);
  $("lv-fps").textContent = stalled ? (lv.lastFrameAt ? "waiting…" : "") : `${(lv.shown.length / 2).toFixed(0)} fps`;
}
setInterval(() => { if (lv.on) lvTick(); }, 500);

// Where the picture itself sits on screen (object-fit leaves black bars).
function lvPicRect() {
  const [nw, nh] = lv.natural || [3, 2];
  const W = window.innerWidth, H = window.innerHeight;
  const a = nw / nh;
  const w = W / H > a ? H * a : W, h = W / H > a ? H : W / a;
  return { left: (W - w) / 2, top: (H - h) / 2, width: w, height: h };
}

// The grid covers the picture itself.
function lvLayoutGrid() {
  const g = $("lv-grid");
  g.classList.toggle("hidden", !lv.grid);
  $("lv-grid-btn").classList.toggle("on", lv.grid);
  lvDrawAf();
  if (!lv.grid) return;
  const r = lvPicRect();
  Object.assign(g.style, { left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, height: `${r.height}px` });
}

// ---- the camera's focus point (from the header of each live view frame) ----
const lvAtFit = () => !lv.zoomChoices || !lv.zoomValue || /entire|full|fit/i.test(lv.zoomValue);

function lvSetFocus(header) {
  if (!header) { lv.focus = null; lvDrawAf(); return; }
  const [x, y, w, h, W, H, f] = header.split(",").map(Number);
  lv.focus = { x, y, w, h, W, H, focused: f === 1 };
  // a click moved it: the camera has caught up once its frames show the new spot
  if (lv.pendingAf && Math.abs(x - lv.pendingAf.x) <= w / 2 && Math.abs(y - lv.pendingAf.y) <= h / 2) lv.pendingAf = null;
  if (lv.pendingAf && performance.now() - lv.pendingAf.t > 2000) lv.pendingAf = null;
  lvDrawAf();
}

function lvDrawAf() {
  const box = $("lv-af");
  const f = lv.focus;
  if (!f || !lv.on || !lvAtFit()) { box.classList.add("hidden"); return; }
  const r = lvPicRect();
  const at = lv.pendingAf || f;
  const bw = (f.w / f.W) * r.width, bh = (f.h / f.H) * r.height;
  Object.assign(box.style, {
    left: `${r.left + (at.x / f.W) * r.width - bw / 2}px`, top: `${r.top + (at.y / f.H) * r.height - bh / 2}px`,
    width: `${bw}px`, height: `${bh}px`,
  });
  box.classList.remove("hidden");
  box.classList.toggle("moving", !!lv.pendingAf);
  const flash = lv.afFlash && performance.now() - lv.afFlash.t < 2500 ? lv.afFlash.ok : null;
  box.classList.toggle("focused", flash === true);
  box.classList.toggle("failed", flash === false);
}

function lvClickFocus(ev) {
  if (!lv.running) return;
  if (lv.focusSupport === false || !lv.focus) {
    setCaptureState("The focus point isn't reported by this camera connection, so it can't be moved by clicking.");
    return;
  }
  if (!lvAtFit()) { setCaptureState("Zoom back to FIT (Z) to move the focus point by clicking."); return; }
  const r = lvPicRect();
  const fx = (ev.clientX - r.left) / r.width, fy = (ev.clientY - r.top) / r.height;
  if (fx < 0 || fx > 1 || fy < 0 || fy > 1) return;  // on the black bars
  const f = lv.focus;
  lv.pendingAf = {
    x: Math.min(Math.max(fx * f.W, f.w / 2), f.W - f.w / 2),
    y: Math.min(Math.max(fy * f.H, f.h / 2), f.H - f.h / 2), t: performance.now(),
  };
  lv.afFlash = null;
  lvDrawAf();
  send({ type: "liveview_afpoint", fx, fy, af: lv.afOnClick });
  if (lv.afOnClick) lvAfBusy();
}

function lvSetAfOnClick(on) {
  lv.afOnClick = on;
  prefs.lvAfOnClick = on;
  savePrefs();
  $("lv-afclick-btn").classList.toggle("on", on);
}
window.addEventListener("resize", () => { if (lv.on) lvLayoutGrid(); });

function lvSetGrid(on) {
  lv.grid = on;
  prefs.lvGrid = on;
  savePrefs();
  lvLayoutGrid();
}

function lvAfBusy() {
  lvAfBtn.classList.remove("ok", "fail");
  lvAfBtn.classList.add("busy");
  lvAfBtn.textContent = "AF…";
}

function lvAutofocus() {
  if (!lv.running) { setCaptureState("Autofocus works once the live picture is showing."); return; }
  lvAfBusy();
  send({ type: "liveview_af" });
}

function lvAfResult(ok, detail) {
  lvAfBtn.classList.remove("busy");
  lvAfBtn.classList.add(ok ? "ok" : "fail");
  lvAfBtn.textContent = ok ? "AF ✓" : "AF ✗";
  lv.afFlash = { ok: !!ok, t: performance.now() };
  lvDrawAf();
  setTimeout(lvDrawAf, 2600);
  if (!ok) setCaptureState("The camera couldn't focus there (or its lens is set to manual focus).");
  setTimeout(() => { lvAfBtn.classList.remove("ok", "fail"); lvAfBtn.textContent = "AF"; }, 1500);
}

function lvRenderZoom() {
  const box = $("lv-zoom");
  box.innerHTML = "";
  const choices = lv.zoomChoices || [];
  box.classList.toggle("hidden", choices.length < 2);
  for (const c of choices) {
    const b = document.createElement("button");
    b.textContent = ZOOM_LABEL(c);
    b.classList.toggle("on", c === lv.zoomValue);
    b.addEventListener("click", () => lvSetZoom(c));
    box.appendChild(b);
  }
}

function lvSetZoom(c) {
  lv.zoomValue = c;
  lvRenderZoom();
  lvDrawAf();
  send({ type: "liveview_zoom", value: c });
}

function lvStepZoom(dir) {
  const choices = lv.zoomChoices || [];
  if (choices.length < 2) return;
  const i = Math.max(0, choices.indexOf(lv.zoomValue));
  lvSetZoom(choices[(i + dir + choices.length) % choices.length]);
}

function lvSetLast(captureId, name) {
  lv.lastShotId = captureId;
  const box = $("lv-last");
  box.classList.remove("hidden");
  $("lv-last-name").textContent = `${name} — click to look at it`;
  const img = $("lv-last-img");
  // its thumbnail now, the sharper preview once the file is saved
  const item = galleryItems.get(captureId);
  if (item && item.thumbBase64) img.src = `data:image/jpeg;base64,${item.thumbBase64}`;
  setTimeout(() => { if (lv.lastShotId === captureId) img.src = previewUrl(captureId); }, 400);
}

lvBtn.addEventListener("click", () => setLiveView(!lv.on));
$("lv-off-btn").addEventListener("click", () => setLiveView(false));
$("lv-back-btn").addEventListener("click", () => lvShow(true));
lvAfBtn.addEventListener("click", lvAutofocus);
$("lv-grid-btn").addEventListener("click", () => lvSetGrid(!lv.grid));
$("lv-last").addEventListener("click", () => { if (lv.lastShotId) showShot(lv.lastShotId); });
lvImg.addEventListener("click", lvClickFocus);
$("lv-afclick-btn").addEventListener("click", () => lvSetAfOnClick(!lv.afOnClick));
lvSetAfOnClick(lv.afOnClick);

// ---- COPY RATED RAWS (4.9.4) ----
// Rated shots whose RAW is still only on the card; the button copies those.
let ratedCountTimer = null;
function scheduleRatedCount() {
  if (ratedCountTimer) return;
  ratedCountTimer = setTimeout(() => { ratedCountTimer = null; updateRatedCount(); }, 150);
}
function updateRatedCount() {
  const n = [...galleryItems.values()].filter((i) => i.rating > 0 && i.rawOnCard && !i.rawPending).length;
  const btn = $("rated-copy-btn");
  btn.textContent = n ? `COPY RATED RAWS (${n})` : "COPY RATED RAWS";
  btn.classList.toggle("on", n > 0);
}
$("rated-copy-btn").addEventListener("click", () => {
  send({ type: "copy_rated_raws" });
});

// ---- start-up ----
rawView = !!prefs.rawView;
rawBtn.classList.toggle("on", rawView);
setLoupeZoom(focusCheck.zoom);
if (focusCheck.enabled) setFocusCheck(true);
connect();
