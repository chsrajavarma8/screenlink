/* ScreenLink web client.
 *
 * Latency design:
 *  - Frames are decoded with createImageBitmap (off the main thread) and drawn
 *    the moment they're ready (no requestAnimationFrame wait).
 *  - A newer key frame discards frames still waiting to be decoded.
 *  - Each frame is ACKed after it is drawn, so the server's in-flight window
 *    also throttles for slow decoding, not just slow networks.
 *  - Mouse moves go out at most every 8 ms (latest position wins), normalized
 *    to 0..1 so they're independent of scaling, CSS size and DPI.
 */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const MIME = ["image/jpeg", "image/webp", "image/png"];
  const FLAG_KEY = 1, FLAG_PATCH = 2, HEADER = 40;
  const PRESET_LABEL = { "ultra-low-latency": "Smooth", balanced: "Balanced", "high-clarity": "Sharp" };

  const S = {
    ws: null, token: sessionStorage.getItem("sl_token") || "", role: "controller", wantViewer: false,
    connected: false, settings: {}, safety: {}, control: true, relative: false, hud: false, showCursor: true,
    offset: 0, rtt: 0, rttSamples: [], reqId: 1, pending: new Map(),
    queue: [], decoding: false, w: 0, h: 0,
    stats: { drawn: [], ages: [], decode: [], clientDropped: 0, bytes: 0 },
    serverMetrics: null, hostMetrics: null, lastMove: 0, moveTimer: null, moveTarget: null,
    wheel: { dx: 0, dy: 0, timer: null }, downloads: new Map(), recording: false, macroRecording: false,
    reconnectDelay: 500, manualClose: false, approvalTimer: null, windows: [], monitors: [],
  };
  const canvas = $("screen");
  const ctx = canvas.getContext("2d", { alpha: false, desynchronized: true });

  // ================================================================ helpers
  function toast(msg, err = false) {
    const t = $("toast");
    t.textContent = msg;
    t.className = "show" + (err ? " err" : "");
    clearTimeout(t._h);
    t._h = setTimeout(() => (t.className = ""), err ? 4200 : 2400);
  }
  const avg = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : 0);
  const pct = (a, p) => {
    if (!a.length) return 0;
    const s = [...a].sort((x, y) => x - y);
    return s[Math.min(s.length - 1, Math.round((p / 100) * (s.length - 1)))];
  };
  function el(tag, props = {}, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (k === "class") e.className = v;
      else if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v);
    }
    for (const k of kids) if (k != null) e.append(k);
    return e;
  }
  function banner(text) {
    const b = $("banner");
    if (text) { b.textContent = text; b.classList.remove("hidden"); } else b.classList.add("hidden");
  }
  function setStatus(text, state) {
    $("status-text").textContent = text;
    $("status-dot").className = "dot " + state;
  }
  function loginStatus(html, cls = "") {
    const s = $("login-status");
    s.className = "status " + cls;
    s.replaceChildren();
    if (cls === "wait") s.append(el("span", { class: "spinner" }));
    s.append(html);
  }
  function showLogin(msg, cls) {
    $("login").classList.remove("hidden");
    $("login-btn").disabled = false;
    if (msg !== undefined) loginStatus(msg, cls);
    setTimeout(() => $("login-token").focus(), 50);
  }

  // ================================================================ connection
  function send(obj) {
    if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify(obj));
  }
  function request(type, fields = {}, timeout = 15000) {
    return new Promise((resolve, reject) => {
      const id = S.reqId++;
      const t = setTimeout(() => { S.pending.delete(id); reject(new Error("No answer from the remote computer")); }, timeout);
      S.pending.set(id, { resolve, reject, t });
      send({ type, id, ...fields });
    });
  }
  async function cmd(type, fields = {}, okMsg = null) {
    try {
      const r = await request(type, fields);
      if (okMsg) toast(okMsg);
      return r;
    } catch (e) { toast(e.message, true); throw e; }
  }

  async function login(input) {
    input = input.trim();
    if (!input) throw new Error("Enter the pairing code");
    $("login-btn").disabled = true;
    loginStatus("Checking code…", "wait");
    if (/^\d{6}$/.test(input)) {
      let r;
      try {
        r = await fetch("/api/pair", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code: input }) });
      } catch (e) { throw new Error("Can't reach the computer. Are you on the same Wi-Fi?"); }
      if (r.status === 503) throw new Error("Sharing was stopped on the other computer (emergency stop). Ask them to click “Resume sharing” there, then enter the new code.");
      if (!r.ok) throw new Error(r.status === 403 ? "Wrong or expired code — ask for the new one" : "Pairing failed (" + r.status + ")");
      input = (await r.json()).token;
    }
    S.token = input;
    sessionStorage.setItem("sl_token", input);
    connect();
  }

  function connect() {
    S.manualClose = false;
    loginStatus("Connecting…", "wait");
    const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
    ws.binaryType = "arraybuffer";
    S.ws = ws;
    ws.onopen = () => ws.send(JSON.stringify({ type: "auth", token: S.token, role: S.wantViewer ? "viewer" : "controller" }));
    ws.onmessage = (ev) => (typeof ev.data === "string" ? onJson(JSON.parse(ev.data)) : onFrame(ev.data));
    ws.onclose = (ev) => onClose(ev);
  }

  function onClose(ev) {
    const wasConnected = S.connected;
    S.connected = false;
    clearInterval(S.approvalTimer);
    setStatus("Offline", "off");
    for (const p of S.pending.values()) { clearTimeout(p.t); p.reject(new Error("Disconnected")); }
    S.pending.clear();
    closeAllPanels();
    showBar(0);
    if (ev.code === 4003) {
      sessionStorage.removeItem("sl_token");
      return showLogin("That code or token was not accepted.", "error");
    }
    if (ev.code === 4004) {
      sessionStorage.removeItem("sl_token");
      return showLogin("The other person declined the connection.", "error");
    }
    if (ev.code === 4005) {  // this token was logged out (here or in another tab)
      sessionStorage.removeItem("sl_token");
      if (S.manualClose) return showLogin("Disconnected.", "");
      return showLogin("You were signed out. Enter a new code to reconnect.", "error");
    }
    if (ev.code === 4001) {
      sessionStorage.removeItem("sl_token");
      return showLogin("Sharing was stopped (emergency stop). To connect again, the other person clicks "
        + "“Resume sharing” and gives you the new code.", "error");
    }
    if (S.manualClose) return showLogin("Disconnected.", "");
    if (!wasConnected) {
      // never got in: say why if the host is in emergency stop, else don't loop silently
      showLogin("Couldn't connect. Check the code and that you're on the same network.", "error");
      fetch("/api/health").then((r) => r.json()).then((h) => {
        if (h.panicked) showLogin("Sharing was stopped on the other computer (emergency stop). Ask them to click “Resume sharing” there, then enter the new code.", "error");
      }).catch(() => {});
      return;
    }
    banner("Connection lost — reconnecting…");
    setStatus("Reconnecting", "wait");
    setTimeout(connect, S.reconnectDelay);
    S.reconnectDelay = Math.min(5000, S.reconnectDelay * 2);
  }

  // ================================================================ clock sync
  function ping() { send({ type: "ping", t: Date.now() / 1000 }); }
  function onPong(m) {
    const now = Date.now() / 1000, rtt = now - m.t;
    S.rttSamples.push({ rtt, off: m.server - (m.t + now) / 2 });
    if (S.rttSamples.length > 10) S.rttSamples.shift();
    const best = S.rttSamples.reduce((a, b) => (b.rtt < a.rtt ? b : a));
    S.offset = best.off;
    S.rtt = best.rtt * 1000;
  }

  // ================================================================ messages
  function onJson(m) {
    switch (m.type) {
      case "approval": {
        let left = m.timeout_s || 30;
        const tick = () => loginStatus(`Waiting for the other person to click “Allow”… (${left}s)`, "wait");
        tick();
        clearInterval(S.approvalTimer);
        S.approvalTimer = setInterval(() => { left = Math.max(0, left - 1); tick(); }, 1000);
        break;
      }
      case "hello":
        clearInterval(S.approvalTimer);
        S.connected = true; S.reconnectDelay = 500;
        $("login").classList.add("hidden"); banner(null);
        S.role = m.role; S.safety = m.safety;
        document.body.classList.toggle("viewer", m.role === "viewer");
        if (m.host && m.host.recording) onRecordingStatus(m.host.recording);
        setStatus(m.role === "viewer" ? "Watching" : "Live", "live");
        applySettings(m.settings); updateSafety();
        $("clip-sync").checked = m.clipboard.enabled; $("clip-dir").value = m.clipboard.direction;
        S.hostMetrics = m.host;
        for (let i = 0; i < 5; i++) setTimeout(ping, i * 120);
        if (m.role === "controller") loadMonitors();
        if (m.role === "viewer") toast("You can watch only — mouse and keyboard are disabled");
        showBar(2500);
        canvas.focus();
        break;
      case "pong": onPong(m); break;
      case "result": {
        const p = S.pending.get(m.id);
        if (p) {
          S.pending.delete(m.id); clearTimeout(p.t);
          m.ok ? p.resolve(m.data) : p.reject(new Error(m.error));
        } else if (!m.ok) toast(friendlyError(m.error), true);
        break;
      }
      case "settings": applySettings(m.settings); break;
      case "metrics":
        S.serverMetrics = m.session; S.hostMetrics = { ...S.hostMetrics, ...m.host }; S.safety = m.host.safety;
        updateSafety(); break;
      case "safety": S.safety = m; updateSafety(); break;
      case "cursor": drawCursor(m); break;
      case "lag_guard":
        // tell the user once a minute at most; the stats overlay shows every step
        if (m.action === "down" && Date.now() - (S.lagToastAt || 0) > 60000) {
          S.lagToastAt = Date.now();
          toast("Connection busy — lowered image quality to keep it smooth");
        }
        break;
      case "clipboard": onRemoteClipboard(m.text); break;
      case "clipboard.state": $("clip-sync").checked = m.enabled; $("clip-dir").value = m.direction; break;
      case "file.chunk": onDownloadChunk(m); break;
      case "file.done": onDownloadDone(m); break;
      case "macro.error": toast(`Macro stopped: ${m.error}`, true); break;
      case "recording": onRecordingStatus(m); break;
      case "record.export": onExportProgress(m); break;
      case "error": toast(m.error, true); break;
    }
  }
  function friendlyError(e) {
    if (/view-only/.test(e)) return "Control is turned off on the remote computer";
    if (/panic/.test(e)) return "The session was stopped";
    return e;
  }

  // ================================================================ frames
  function onFrame(buf) {
    const dv = new DataView(buf);
    if (buf.byteLength < HEADER || dv.getUint32(0) !== 0x534c4631) return; // "SLF1"
    const f = {
      fmt: dv.getUint8(5), flags: dv.getUint16(6), seq: dv.getUint32(8), ts: dv.getFloat64(12),
      x: dv.getUint16(28), y: dv.getUint16(30), fw: dv.getUint16(36), fh: dv.getUint16(38),
      data: new Uint8Array(buf, HEADER),
    };
    S.stats.bytes += buf.byteLength;
    if (f.flags & FLAG_KEY) {
      for (const old of S.queue) { S.stats.clientDropped++; send({ type: "ack", seq: old.seq }); }
      S.queue.length = 0;
    }
    S.queue.push(f);
    if (!S.decoding) pump();
  }

  async function pump() {
    S.decoding = true;
    while (S.queue.length) {
      const f = S.queue.shift();
      const t0 = performance.now();
      try {
        const bmp = await createImageBitmap(new Blob([f.data], { type: MIME[f.fmt] || "image/jpeg" }));
        const isPatch = f.flags & FLAG_PATCH;
        if (!isPatch && (canvas.width !== f.fw || canvas.height !== f.fh)) {
          canvas.width = f.fw; canvas.height = f.fh;
          fitCanvas();
        }
        if (!isPatch || (canvas.width === f.fw && canvas.height === f.fh)) ctx.drawImage(bmp, f.x, f.y);
        S.w = canvas.width; S.h = canvas.height;
        if (bmp.close) bmp.close();
      } catch (e) { send({ type: "stream.keyframe" }); }
      const now = performance.now(), dec = now - t0;
      const age = Date.now() + S.offset * 1000 - f.ts * 1000;
      S.stats.drawn.push(now); S.stats.ages.push(age); S.stats.decode.push(dec);
      if (S.stats.ages.length > 240) { S.stats.ages.shift(); S.stats.decode.shift(); }
      while (S.stats.drawn.length && now - S.stats.drawn[0] > 1000) S.stats.drawn.shift();
      send({ type: "ack", seq: f.seq, age_ms: Math.round(age * 10) / 10, decode_ms: Math.round(dec * 10) / 10 });
    }
    S.decoding = false;
  }

  // The stream's pixel size changes when quality adapts (e.g. 1440x900 -> 960x600).
  // Always display it fitted to the window so the picture never jumps or "zooms".
  function fitCanvas() {
    if (!canvas.width || !canvas.height) return;
    const st = $("stage");
    const s = Math.min(st.clientWidth / canvas.width, st.clientHeight / canvas.height);
    canvas.style.width = Math.floor(canvas.width * s) + "px";
    canvas.style.height = Math.floor(canvas.height * s) + "px";
  }
  new ResizeObserver(fitCanvas).observe($("stage"));

  function drawCursor(m) {
    const c = $("cursor");
    if (!S.showCursor || !m.inside || !canvas.width) { c.style.display = "none"; return; }
    const r = canvas.getBoundingClientRect();
    c.style.display = "block";
    c.style.left = (r.left + m.x * r.width) + "px";
    c.style.top = (r.top + m.y * r.height) + "px";
  }

  // ================================================================ status chip + stats
  let lastBytes = 0;
  setInterval(() => {
    const kbps = (S.stats.bytes - lastBytes) / 1024; lastBytes = S.stats.bytes;
    if (S.connected) {
      const fps = S.stats.drawn.length, age = avg(S.stats.ages);
      setStatus(`${S.role === "viewer" ? "Watching" : "Live"} · ${fps} fps · ${age.toFixed(0)} ms`,
        S.safety.view_only && S.role !== "viewer" ? "wait" : "live");
    }
    if (!S.hud) return;
    const sm = S.serverMetrics || {}, g = sm.lag_guard || {};
    const f = (o) => (o ? `${o.avg} (p95 ${o.p95})` : "-");
    $("hud").textContent = [
      `target ${S.settings.fps ?? "-"} fps · shown ${S.stats.drawn.length} fps · sent ${sm.actual_fps ?? "-"} fps`,
      `delay   ${avg(S.stats.ages).toFixed(1)} ms (p95 ${pct(S.stats.ages, 95).toFixed(1)})  budget ${sm.budget_ms ?? "-"} ms`,
      `capture ${f(sm.capture_ms)} ms`,
      `encode  ${f(sm.encode_ms)} ms`,
      `send    ${f(sm.send_ms)} ms · round trip ${f(sm.rtt_ms)} ms`,
      `decode  ${avg(S.stats.decode).toFixed(1)} ms · ping ${S.rtt.toFixed(1)} ms`,
      `data    ${kbps.toFixed(0)} KB/s (${(kbps * 8 / 1000).toFixed(2)} Mbps)`,
      `dropped server ${sm.frames_dropped ?? 0} · here ${S.stats.clientDropped} · unchanged ${sm.frames_unchanged ?? 0}`,
      `image   ${S.w}×${S.h} q${g.quality ?? "-"} ×${g.scale ? (+g.scale).toFixed(2) : "-"}${g.level ? " (auto-lowered)" : ""}`,
    ].join("\n");
  }, 1000);
  setInterval(() => S.connected && ping(), 5000);

  // ================================================================ settings
  function applySettings(s) {
    S.settings = s;
    for (const b of document.querySelectorAll(".seg button")) b.classList.toggle("active", Number(b.dataset.fps) === s.fps);
    const q = $("quality");
    q.value = PRESET_LABEL[s.preset] ? s.preset : "";
    $("fps-custom").value = s.fps;
    const sc = $("scale");
    if (s.width || s.height) { sc.value = "custom"; $("res-w").value = s.width || ""; $("res-h").value = s.height || ""; }
    else sc.value = [...sc.options].some((o) => Math.abs(Number(o.value) - s.scale) < 0.001)
      ? [...sc.options].find((o) => Math.abs(Number(o.value) - s.scale) < 0.001).value : "custom";
    $("res-row").classList.toggle("hidden", sc.value !== "custom");
    $("q-range").value = s.quality; $("q-val").textContent = s.quality;
    $("format").value = s.format;
    $("change-detect").checked = s.change_detect; $("auto-quality").checked = s.auto_quality;
    if ($("monitor").options.length) $("monitor").value = String(s.monitor);
    $("btn-pause").textContent = s.paused ? "Resume stream" : "Pause stream";
    if (s.paused) banner("Stream paused"); else if ($("banner").textContent === "Stream paused") banner(null);
  }
  const setStream = (fields) => cmd("stream.settings", fields).catch(() => {});

  for (const b of document.querySelectorAll(".seg button")) b.onclick = () => setStream({ fps: Number(b.dataset.fps) });
  $("quality").onchange = (e) => e.target.value && setStream({ preset: e.target.value });
  $("fps-custom").onchange = (e) => { const v = Number(e.target.value); if (v >= 1 && v <= 240) setStream({ fps: v }); };
  $("scale").onchange = (e) => {
    const custom = e.target.value === "custom";
    $("res-row").classList.toggle("hidden", !custom);
    if (!custom) setStream({ scale: Number(e.target.value), width: null, height: null });
  };
  for (const id of ["res-w", "res-h"]) $(id).onchange = () => {
    const w = Number($("res-w").value) || null, h = Number($("res-h").value) || null;
    if (w || h) setStream({ width: w, height: h });
  };
  $("q-range").oninput = (e) => ($("q-val").textContent = e.target.value);
  $("q-range").onchange = (e) => setStream({ quality: Number(e.target.value) });
  $("format").onchange = (e) => setStream({ format: e.target.value });
  $("monitor").onchange = (e) => setStream({ monitor: Number(e.target.value), region: null });
  $("change-detect").onchange = (e) => setStream({ change_detect: e.target.checked });
  $("auto-quality").onchange = (e) => setStream({ auto_quality: e.target.checked });
  $("btn-pause").onclick = () => cmd(S.settings.paused ? "stream.resume" : "stream.pause").catch(() => {});
  $("btn-keyframe").onclick = () => send({ type: "stream.keyframe" });
  $("show-cursor").onchange = (e) => { S.showCursor = e.target.checked; if (!S.showCursor) $("cursor").style.display = "none"; };
  $("relative").onchange = (e) => {
    if (e.target.checked) { closeAllPanels(); canvas.requestPointerLock(); } else if (document.pointerLockElement) document.exitPointerLock();
  };
  document.addEventListener("pointerlockchange", () => {
    S.relative = document.pointerLockElement === canvas;
    $("relative").checked = S.relative;
    if (S.relative) toast("Relative mouse on — press Esc to release");
  });

  async function loadMonitors() {
    const r = await request("monitors.list").catch(() => null);
    if (!r) return;
    const sel = $("monitor");
    sel.replaceChildren(...r.monitors.map((m) => el("option", { value: m.index,
      text: m.index === 0 ? `All screens (${m.width}×${m.height})` : `Screen ${m.index} (${m.width}×${m.height})` })));
    sel.value = String(r.current);
  }

  // ================================================================ toolbar
  function updateControlBtn() {
    const on = S.control && S.role === "controller" && !S.safety.view_only;
    const b = $("btn-control");
    b.classList.toggle("on", on);
    b.title = S.role === "viewer" ? "You are watching only" : S.safety.view_only ? "Control is locked on the remote computer"
      : `Mouse & keyboard control (${S.control ? "on" : "off"})`;
    canvas.classList.toggle("no-control", !on);
  }
  $("btn-control").onclick = () => {
    if (S.role === "viewer") return toast("You joined as a viewer — reconnect to get control", true);
    if (S.safety.view_only) return toast("Control is locked on the remote computer", true);
    S.control = !S.control;
    if (!S.control) send({ type: "input.release_all" });
    toast(S.control ? "Control on — your mouse and keyboard work remotely" : "Control off — watching only");
    updateControlBtn();
  };
  function updateSafety() {
    $("m-viewonly").textContent = S.safety.view_only ? "Unlock remote input" : "Lock remote input (view only)";
    updateControlBtn();
    if (S.safety.panicked) banner("Session stopped");
  }
  $("btn-fullscreen").onclick = async () => {
    if (document.fullscreenElement) return document.exitFullscreen();
    await document.documentElement.requestFullscreen().catch(() => {});
    if (navigator.keyboard && navigator.keyboard.lock) navigator.keyboard.lock().catch(() => {});
    canvas.focus();
  };
  document.addEventListener("fullscreenchange", () => {
    document.body.classList.toggle("fs", !!document.fullscreenElement);
    if (S.connected) showBar(1500);
  });

  // ---- toolbar auto-hide: once connected, the remote screen gets the whole window.
  // The toolbar slides away after a moment; move the pointer to the top edge (bottom on
  // phones) or tap the small handle to bring it back.
  const bar = $("bar");
  let tuckTimer = 0, tuckHintShown = false;
  function barBusy() {
    return bar.matches(":hover") || bar.contains(document.activeElement) && document.activeElement.tagName === "SELECT"
      || !$("pop-menu").classList.contains("hidden") || !$("dialog-wrap").classList.contains("hidden");
  }
  function tuckBar() {
    if (!S.connected) return;
    if (barBusy()) { tuckTimer = setTimeout(tuckBar, 1500); return; }
    bar.classList.add("tucked");
    document.body.classList.add("bar-tucked");
    if (!tuckHintShown) {
      tuckHintShown = true;
      toast(matchMedia("(max-width: 560px)").matches ? "Tap the handle at the bottom to show the toolbar"
        : "Move the pointer to the top edge to show the toolbar");
    }
  }
  function showBar(hideAfterMs = 3000) {
    clearTimeout(tuckTimer);
    bar.classList.remove("tucked");
    document.body.classList.remove("bar-tucked");
    if (hideAfterMs > 0 && S.connected) tuckTimer = setTimeout(tuckBar, hideAfterMs);
  }
  $("bar-handle").onclick = () => showBar(4000);
  bar.addEventListener("pointerleave", () => { if (S.connected) showBar(1500); });
  bar.addEventListener("pointerdown", () => { if (S.connected) showBar(4000); });
  document.addEventListener("mousemove", (e) => {
    if (!S.connected || !bar.classList.contains("tucked")) return;
    const bottomBar = matchMedia("(max-width: 560px)").matches;
    if (bottomBar ? e.clientY > innerHeight - 8 : e.clientY < 8) showBar(2000);
  });
  $("btn-disconnect").onclick = () => {
    S.manualClose = true;
    send({ type: "input.release_all" });
    // secure logout: the pairing token stops working right away
    fetch("/api/logout", { method: "POST", headers: { Authorization: "Bearer " + S.token } }).catch(() => {});
    if (S.ws) S.ws.close();
    sessionStorage.removeItem("sl_token");
  };
  $("btn-panic").onclick = () => {
    if (!confirm("Stop the session now? The remote computer will lock remote access until it is restarted there.")) return;
    send({ type: "safety.panic" });
    fetch("/api/panic", { method: "POST", headers: { Authorization: "Bearer " + S.token } }).catch(() => {});
  };

  // ================================================================ popovers & dialogs
  function placePopover(pop, btn) {
    const r = btn.getBoundingClientRect();
    if (window.innerWidth > 560) {
      pop.style.left = Math.max(8, Math.min(window.innerWidth - pop.offsetWidth - 8, r.left + r.width / 2 - pop.offsetWidth / 2)) + "px";
    }
  }
  function togglePopover(id, btn) {
    const pop = $(id), show = pop.classList.contains("hidden");
    closeAllPanels();
    if (show) { pop.classList.remove("hidden"); placePopover(pop, btn); btn.classList.add("on"); }
  }
  function closeAllPanels() {
    for (const p of document.querySelectorAll(".popover")) p.classList.add("hidden");
    $("btn-menu").classList.remove("on");
  }
  $("btn-keys").onclick = (e) => { e.stopPropagation(); closeAllPanels(); showKeyboard($("kbd").classList.contains("hidden")); };
  $("btn-menu").onclick = (e) => { e.stopPropagation(); togglePopover("pop-menu", $("btn-menu")); };
  for (const p of document.querySelectorAll(".popover")) p.addEventListener("pointerdown", (e) => e.stopPropagation());
  document.addEventListener("pointerdown", (e) => { if (!e.target.closest("#bar")) closeAllPanels(); });

  const OPENERS = { windows: refreshWindows, macros: () => { refreshMacros(); refreshLayouts(); }, files: refreshFiles,
    recordings: () => refreshRecordings() };
  function openDialog(name) {
    closeAllPanels();
    for (const d of document.querySelectorAll(".dlg")) d.classList.toggle("active", d.dataset.dlg === name);
    $("dlg-title").textContent = document.querySelector(`.dlg[data-dlg="${name}"]`).dataset.title;
    $("dialog-wrap").classList.remove("hidden");
    if (OPENERS[name]) OPENERS[name]();
  }
  function closeDialog() { $("dialog-wrap").classList.add("hidden"); canvas.focus(); }
  for (const b of document.querySelectorAll("[data-open]")) b.onclick = () => openDialog(b.dataset.open);
  $("dlg-close").onclick = closeDialog;
  $("dialog-wrap").addEventListener("pointerdown", (e) => { if (e.target.id === "dialog-wrap") closeDialog(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("dialog-wrap").classList.contains("hidden") && document.activeElement !== canvas) closeDialog();
  });

  // menu actions
  $("m-snapshot").onclick = async () => {
    closeAllPanels();
    const r = await cmd("snapshot").catch(() => null);
    if (!r) return;
    const res = await fetch(r.url, { headers: { Authorization: "Bearer " + S.token } });
    if (!res.ok) return toast("Screenshot download failed", true);
    saveBlob(await res.blob(), r.name);
    toast(`Screenshot saved (${r.width}×${r.height})`);
  };
  $("m-stats").onclick = () => {
    S.hud = !S.hud;
    $("hud").classList.toggle("hidden", !S.hud);
    $("m-stats").textContent = S.hud ? "Hide performance stats" : "Show performance stats";
    closeAllPanels();
  };
  $("m-viewonly").onclick = () => { closeAllPanels(); cmd("safety.view_only", { enabled: !S.safety.view_only }).catch(() => {}); };

  // ================================================================ input forwarding
  const canControl = () => S.control && S.connected && S.role === "controller" && !S.safety.view_only;
  function norm(e) {
    const r = canvas.getBoundingClientRect();
    return {
      x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)),
      y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)),
    };
  }
  function flushMove() {
    clearTimeout(S.moveTimer);
    S.moveTimer = null;
    if (!S.moveTarget) return;
    S.lastMove = performance.now();
    send({ type: "input.mouse.move", ...S.moveTarget });
    S.moveTarget = null;
  }
  canvas.addEventListener("pointermove", (e) => {
    if (e.pointerType === "touch" || !canControl()) return;
    if (S.relative) {
      const r = canvas.getBoundingClientRect();
      const dx = e.movementX * (canvas.width / r.width), dy = e.movementY * (canvas.height / r.height);
      if (dx || dy) send({ type: "input.mouse.move_rel", dx, dy });
      return;
    }
    S.moveTarget = norm(e);
    const since = performance.now() - S.lastMove;
    if (since >= 8) flushMove();
    else if (!S.moveTimer) S.moveTimer = setTimeout(flushMove, 8 - since);
  });
  const BTN = ["left", "middle", "right", "x1", "x2"];
  canvas.addEventListener("pointerdown", (e) => {
    closeAllPanels();
    canvas.focus();
    if (e.pointerType === "touch" || !canControl()) return;
    e.preventDefault();
    canvas.setPointerCapture(e.pointerId);
    S.moveTarget = S.relative ? null : norm(e);
    flushMove();
    send({ type: "input.mouse.button", button: BTN[e.button] || "left", action: "down", ...(S.relative ? {} : norm(e)) });
  });
  canvas.addEventListener("pointerup", (e) => {
    if (e.pointerType === "touch" || !canControl()) return;
    e.preventDefault();
    flushMove();
    send({ type: "input.mouse.button", button: BTN[e.button] || "left", action: "up", ...(S.relative ? {} : norm(e)) });
  });
  canvas.addEventListener("contextmenu", (e) => e.preventDefault());
  canvas.addEventListener("auxclick", (e) => e.preventDefault());
  canvas.addEventListener("wheel", (e) => {
    if (!canControl()) return;
    e.preventDefault();
    const unit = e.deltaMode === 1 ? 1 / 3 : e.deltaMode === 2 ? 3 : 1 / 100;
    S.wheel.dx += e.deltaX * unit; S.wheel.dy += e.deltaY * unit;
    if (!S.wheel.timer) S.wheel.timer = setTimeout(() => {
      const { dx, dy } = S.wheel;
      S.wheel = { dx: 0, dy: 0, timer: null };
      const clamp = (v) => Math.max(-100, Math.min(100, Math.round(v * 100) / 100));
      if (dx || dy) send({ type: "input.mouse.scroll", dx: clamp(dx), dy: clamp(dy) });
    }, 16);
  }, { passive: false });

  // ================================================================ touch gestures (phones, tablets)
  // 1 finger: tap = click (two quick taps = double-click), long-press = right-click, drag = left drag
  //           (pans instead when zoomed in without control). 2 fingers: drag = scroll, pinch = zoom + pan.
  // Zoom is a CSS transform on the canvas; norm() uses getBoundingClientRect, so clicks stay exact.
  const T = { pts: new Map(), mode: null, lp: 0, consumed: false, dragging: false, moved: false,
              start: null, last: null, d0: 0, c0: null, z0: 1, t0: null, lastTap: null, scroll: { x: 0, y: 0 },
              zoom: 1, tx: 0, ty: 0, hinted: false };
  const zoomBtn = $("zoom-reset");
  function applyZoom() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (T.zoom <= 1.01) { T.zoom = 1; T.tx = 0; T.ty = 0; }
    T.tx = Math.min(0, Math.max(w * (1 - T.zoom), T.tx));
    T.ty = Math.min(0, Math.max(h * (1 - T.zoom), T.ty));
    canvas.style.transformOrigin = "0 0";
    canvas.style.transform = T.zoom === 1 ? "" : `translate(${T.tx}px, ${T.ty}px) scale(${T.zoom})`;
    zoomBtn.classList.toggle("hidden", T.zoom === 1);
  }
  zoomBtn.onclick = () => { T.zoom = 1; applyZoom(); };
  new ResizeObserver(() => applyZoom()).observe(canvas);
  const centroid = () => {
    const p = [...T.pts.values()];
    return { x: (p[0].x + p[1].x) / 2, y: (p[0].y + p[1].y) / 2 };
  };
  const spread = () => { const p = [...T.pts.values()]; return Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y); };
  const touchNorm = (pt) => norm({ clientX: pt.x, clientY: pt.y });
  function mouseAt(pt) { send({ type: "input.mouse.move", ...touchNorm(pt) }); }
  function click(pt, button) {
    const n = touchNorm(pt);
    send({ type: "input.mouse.move", ...n });
    send({ type: "input.mouse.button", button, action: "down", ...n });
    send({ type: "input.mouse.button", button, action: "up", ...n });
  }
  function endDrag() {
    if (T.dragging) send({ type: "input.mouse.button", button: "left", action: "up", ...touchNorm(T.last) });
    T.dragging = false;
  }
  canvas.addEventListener("pointerdown", (e) => {
    if (e.pointerType !== "touch") return;
    e.preventDefault();
    canvas.setPointerCapture(e.pointerId);
    T.pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (!T.hinted && canControl()) {
      T.hinted = true;
      toast("Tap = click · Hold = right-click · Two fingers = scroll · Pinch = zoom");
    }
    if (T.pts.size === 1) {
      T.start = T.last = { x: e.clientX, y: e.clientY };
      T.consumed = false; T.dragging = false; T.moved = false; T.mode = null;
      clearTimeout(T.lp);
      T.lp = setTimeout(() => {           // long-press: right-click
        if (T.pts.size === 1 && !T.moved && canControl()) {
          T.consumed = true;
          click(T.start, "right");
          if (navigator.vibrate) navigator.vibrate(30);
        }
      }, 550);
    } else if (T.pts.size === 2) {
      clearTimeout(T.lp);
      endDrag();
      T.consumed = true;
      T.mode = null; T.d0 = spread(); T.c0 = centroid(); T.last = T.c0; T.z0 = T.zoom;
      T.t0 = { x: T.tx, y: T.ty }; T.scroll = { x: 0, y: 0 };
    }
  });
  canvas.addEventListener("pointermove", (e) => {
    if (e.pointerType !== "touch" || !T.pts.has(e.pointerId)) return;
    e.preventDefault();
    const prev = T.pts.get(e.pointerId);
    T.pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (T.pts.size === 1) {
      const p = { x: e.clientX, y: e.clientY };
      if (!T.moved && Math.hypot(p.x - T.start.x, p.y - T.start.y) < 10) return;
      T.moved = true;
      clearTimeout(T.lp);
      if (T.consumed) return;
      if (!canControl()) {                // watching: one finger pans a zoomed picture
        if (T.zoom > 1) { T.tx += p.x - prev.x; T.ty += p.y - prev.y; applyZoom(); }
        T.last = p;
        return;
      }
      if (!T.dragging) {
        T.dragging = true;
        mouseAt(T.start);
        send({ type: "input.mouse.button", button: "left", action: "down", ...touchNorm(T.start) });
      }
      T.last = p;
      S.moveTarget = touchNorm(p);
      const since = performance.now() - S.lastMove;
      if (since >= 8) flushMove();
      else if (!S.moveTimer) S.moveTimer = setTimeout(flushMove, 8 - since);
      return;
    }
    if (T.pts.size !== 2) return;
    const c = centroid(), d = spread();
    if (!T.mode) {
      if (Math.abs(d - T.d0) > 24) T.mode = "pinch";
      else if (Math.hypot(c.x - T.c0.x, c.y - T.c0.y) > 10) T.mode = canControl() ? "scroll" : "pinch";
      else return;
    }
    if (T.mode === "pinch") {
      // keep the point under the fingers' centre fixed while zooming, and follow the fingers
      const r = canvas.getBoundingClientRect();
      const bx = r.left - T.tx, by = r.top - T.ty;
      const px = (T.c0.x - bx - T.t0.x) / T.z0, py = (T.c0.y - by - T.t0.y) / T.z0;
      T.zoom = Math.max(1, Math.min(5, T.z0 * d / T.d0));
      T.tx = c.x - bx - px * T.zoom; T.ty = c.y - by - py * T.zoom;
      applyZoom();
    } else {
      T.scroll.x += c.x - T.last.x; T.scroll.y += c.y - T.last.y;
      const step = 40;                    // finger pixels per wheel notch
      const nx = Math.trunc(T.scroll.x / step), ny = Math.trunc(T.scroll.y / step);
      if (nx || ny) {
        T.scroll.x -= nx * step; T.scroll.y -= ny * step;
        mouseAt(c);
        send({ type: "input.mouse.scroll", dx: -nx, dy: -ny });
      }
    }
    T.last = c;
  });
  function touchEnd(e) {
    if (e.pointerType !== "touch" || !T.pts.has(e.pointerId)) return;
    e.preventDefault();
    T.pts.delete(e.pointerId);
    clearTimeout(T.lp);
    if (T.pts.size > 0) {                 // one finger of a two-finger gesture lifted
      const rest = [...T.pts.values()][0];
      T.start = T.last = rest; T.moved = true;
      return;
    }
    if (T.dragging) { endDrag(); return; }
    if (T.consumed || T.moved || !canControl() || e.type === "pointercancel") return;
    // tap: click. A second tap soon after and close by lands on the same spot (= double-click)
    let pt = T.start;
    const now = performance.now();
    if (T.lastTap && now - T.lastTap.t < 350 && Math.hypot(pt.x - T.lastTap.x, pt.y - T.lastTap.y) < 24) {
      pt = { x: T.lastTap.x, y: T.lastTap.y };
    }
    T.lastTap = { x: pt.x, y: pt.y, t: now };
    click(pt, "left");
  }
  canvas.addEventListener("pointerup", touchEnd);
  canvas.addEventListener("pointercancel", touchEnd);
  // iOS Safari: stop the page itself from zooming on pinch
  document.addEventListener("gesturestart", (e) => e.preventDefault());

  const CODE = {
    Minus: "-", Equal: "=", BracketLeft: "[", BracketRight: "]", Backslash: "\\", Semicolon: ";",
    Quote: "'", Comma: ",", Period: ".", Slash: "/", Backquote: "`", IntlBackslash: "\\",
    ShiftLeft: "shift", ShiftRight: "shift_r", ControlLeft: "ctrl", ControlRight: "ctrl_r",
    AltLeft: "alt", AltRight: "alt_r", MetaLeft: "win", MetaRight: "win_r", OSLeft: "win", OSRight: "win_r",
    NumpadEnter: "enter", NumpadAdd: "+", NumpadSubtract: "-", NumpadMultiply: "*", NumpadDivide: "/",
    NumpadDecimal: ".", Space: "space", ContextMenu: "apps",
  };
  const KEY = {
    Enter: "enter", Escape: "escape", Tab: "tab", Backspace: "backspace", Delete: "delete", Insert: "insert",
    Home: "home", End: "end", PageUp: "pageup", PageDown: "pagedown", ArrowLeft: "left", ArrowRight: "right",
    ArrowUp: "up", ArrowDown: "down", CapsLock: "capslock", PrintScreen: "printscreen", Pause: "pause",
    NumLock: "numlock", ScrollLock: "scrolllock", AudioVolumeUp: "volumeup", AudioVolumeDown: "volumedown",
    AudioVolumeMute: "volumemute", MediaPlayPause: "mediaplay", MediaTrackNext: "medianext",
    MediaTrackPrevious: "mediaprev",
  };
  function keyName(e) {
    if (CODE[e.code]) return CODE[e.code];
    let m = /^Key([A-Z])$/.exec(e.code); if (m) return m[1].toLowerCase();
    m = /^(?:Digit|Numpad)(\d)$/.exec(e.code); if (m) return m[1];
    m = /^F(\d{1,2})$/.exec(e.key); if (m) return "f" + m[1];
    if (KEY[e.key]) return KEY[e.key];
    if (e.key && e.key.length === 1) return e.key;
    return null;
  }
  const downKeys = new Set();
  const MODS = new Set(["shift", "shift_r", "ctrl", "ctrl_r", "alt", "alt_r", "win", "win_r"]);
  // Send keys from the physical keyboard whenever you're not typing into one of this page's own fields.
  function physicalTarget(e) {
    if (!canControl()) return false;
    if (!$("dialog-wrap").classList.contains("hidden") || !$("login").classList.contains("hidden")
        || !$("player").classList.contains("hidden")) return false;
    const t = e.target;
    return !(t && t.closest && t.closest("input, textarea, select, [contenteditable]"));
  }
  document.addEventListener("keydown", (e) => {
    if (!physicalTarget(e)) return;
    const k = keyName(e);
    if (!k) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.repeat && downKeys.has(k)) { send({ type: "input.key", key: k, action: "down" }); return; }
    downKeys.add(k);
    send({ type: "input.key", key: k, action: "down" });
  }, true);
  document.addEventListener("keyup", (e) => {
    if (!physicalTarget(e)) return;
    const k = keyName(e);
    if (!k) return;
    e.preventDefault();
    e.stopPropagation();
    downKeys.delete(k);
    send({ type: "input.key", key: k, action: "up" });
    if (!MODS.has(k)) releaseLatched();   // on-screen Ctrl/Shift/... + a physical key
  }, true);
  const releaseAll = () => { if (downKeys.size) { downKeys.clear(); send({ type: "input.release_all" }); } };
  window.addEventListener("blur", releaseAll);
  document.addEventListener("visibilitychange", () => document.hidden && releaseAll());

  // ================================================================ on-screen keyboard
  // [label, key, shifted label, width, kind]
  const K = (label, key, shifted, w, kind) => ({ label, key, shifted, w: w || 1, kind });
  const chars = (s, sh) => [...s].map((c, i) => K(c, c, sh ? sh[i] : c.toUpperCase()));
  const KB_ROWS = [
    { cls: "fn gap", keys: [K("Esc", "escape"), ...Array.from({ length: 12 }, (_, i) => K("F" + (i + 1), "f" + (i + 1))),
      K("PrtSc", "printscreen"), K("Ins", "insert"), K("Del", "delete"), K("Home", "home"), K("End", "end"),
      K("PgUp", "pageup"), K("PgDn", "pagedown")] },
    { keys: [...chars("`1234567890-=", "~!@#$%^&*()_+"), K("⌫ Backspace", "backspace", null, 2)] },
    { keys: [K("Tab ⇥", "tab", null, 1.5), ...chars("qwertyuiop"), ...chars("[]", "{}"), K("\\", "\\", "|", 1.5)] },
    { keys: [K("Caps", "capslock", null, 1.8), ...chars("asdfghjkl"), ...chars(";'", ':"'), K("Enter ↵", "enter", null, 2.2)] },
    { keys: [K("Shift", "shift", null, 2.3, "mod"), ...chars("zxcvbnm"), ...chars(",./", "<>?"), K("Shift", "shift_r", null, 1.7, "mod"),
      K("↑", "up")] },
    { keys: [K("Ctrl", "ctrl", null, 1.3, "mod"), K("Win ⊞", "win", null, 1.3, "mod"), K("Alt", "alt", null, 1.3, "mod"),
      K("Space", "space", null, 5.5), K("Alt", "alt_r", null, 1.2, "mod"), K("Menu", "apps", null, 1.1), K("Ctrl", "ctrl_r", null, 1.2, "mod"),
      K("←", "left"), K("↓", "down"), K("→", "right")] },
  ];
  const modState = new Map();   // key -> "latched" | "locked"
  const keyEls = [];
  function vkSend(key, action) { if (canControl()) send({ type: "input.key", key, action }); }
  function refreshKeyLabels() {
    const shift = modState.has("shift") || modState.has("shift_r");
    for (const { el: b, def } of keyEls) {
      if (def.kind === "mod") {
        b.classList.toggle("latched", modState.get(def.key) === "latched");
        b.classList.toggle("locked", modState.get(def.key) === "locked");
      } else if (def.shifted && def.label.length === 1) b.textContent = shift ? def.shifted : def.label;
    }
  }
  function releaseLatched() {
    let changed = false;
    for (const [k, st] of [...modState]) if (st === "latched") { vkSend(k, "up"); modState.delete(k); changed = true; }
    if (changed) refreshKeyLabels();
  }
  function tapModifier(k) {
    const st = modState.get(k);
    if (!st) { modState.set(k, "latched"); vkSend(k, "down"); }        // once: hold for the next key
    else if (st === "latched") modState.set(k, "locked");               // twice: lock
    else { modState.delete(k); vkSend(k, "up"); }                       // third: release
    refreshKeyLabels();
  }
  function buildKeyboard() {
    const host = $("kbd-keys");
    for (const row of KB_ROWS) {
      const r = el("div", { class: "krow " + (row.cls || "").replace("fn", "") });
      for (const def of row.keys) {
        const b = el("button", { class: "key" + (row.cls && row.cls.includes("fn") ? " fn" : "") + (def.kind === "mod" ? " mod" : ""),
          text: def.label, title: def.key, tabindex: "-1" });
        b.style.flexGrow = def.w;
        let repeatT = null, held = false;
        const stop = () => {
          clearTimeout(repeatT); clearInterval(repeatT); repeatT = null;
          if (!held) return;
          held = false; b.classList.remove("down");
          vkSend(def.key, "up");
          releaseLatched();
        };
        b.addEventListener("pointerdown", (e) => {
          e.preventDefault();          // keep focus (and your physical keyboard) on the remote screen
          if (!canControl()) return toast(S.connected ? "Control is off" : "Not connected", true);
          if (def.kind === "mod") return tapModifier(def.key);
          b.setPointerCapture(e.pointerId);
          held = true; b.classList.add("down");
          vkSend(def.key, "down");
          // hold to auto-repeat, like a real keyboard
          repeatT = setTimeout(() => { repeatT = setInterval(() => vkSend(def.key, "down"), 45); }, 450);
        });
        b.addEventListener("pointerup", stop);
        b.addEventListener("pointercancel", stop);
        b.addEventListener("lostpointercapture", stop);
        b.addEventListener("click", (e) => e.preventDefault());
        keyEls.push({ el: b, def });
        r.append(b);
      }
      host.append(r);
    }
  }
  buildKeyboard();
  function showKeyboard(show) {
    $("kbd").classList.toggle("hidden", !show);
    $("btn-keys").classList.toggle("on", show);
    document.body.classList.toggle("kb-open", show);
    document.documentElement.style.setProperty("--kbh", show ? $("kbd").offsetHeight + "px" : "0px");
    if (!show) { for (const k of [...modState.keys()]) vkSend(k, "up"); modState.clear(); refreshKeyLabels(); }
    fitCanvas();
  }
  new ResizeObserver(() => { if (!$("kbd").classList.contains("hidden")) showKeyboard(true); }).observe($("kbd"));
  $("kbd-close").onclick = () => showKeyboard(false);
  for (const t of document.querySelectorAll("[data-kbtab]")) t.onclick = () => {
    for (const x of document.querySelectorAll("[data-kbtab]")) x.classList.toggle("active", x === t);
    for (const p of document.querySelectorAll("[data-kbpane]")) p.classList.toggle("hidden", p.dataset.kbpane !== t.dataset.kbtab);
  };
  $("kbd").addEventListener("pointerdown", (e) => e.stopPropagation());

  // ================================================================ shortcuts & text
  const HOTKEYS = [["Alt+Tab", "alt+tab"], ["Start menu", "win"], ["Desktop", "win+d"], ["Task view", "win+tab"],
    ["Close app", "alt+f4"], ["Task Manager", "ctrl+shift+escape"], ["Copy", "ctrl+c"], ["Paste", "ctrl+v"],
    ["Undo", "ctrl+z"], ["Redo", "ctrl+y"], ["Select all", "ctrl+a"], ["Cut", "ctrl+x"], ["Save", "ctrl+s"], ["Find", "ctrl+f"],
    ["Refresh", "f5"], ["Run…", "win+r"], ["File Explorer", "win+e"], ["Settings", "win+i"], ["Lock screen", "win+l"],
    ["Screenshot tool", "win+shift+s"], ["Snap left", "win+left"], ["Snap right", "win+right"], ["Maximize", "win+up"],
    ["Minimize", "win+down"], ["New tab", "ctrl+t"], ["Close tab", "ctrl+w"], ["Switch tab", "ctrl+tab"], ["Escape", "escape"]];
  for (const [label, keys] of HOTKEYS)
    $("hotkeys").append(el("button", { class: "btn", text: label, title: keys,
      onclick: () => cmd("input.hotkey", { keys }).then(() => toast("Sent " + label)).catch(() => {}) }));
  $("combo-send").onclick = () => $("combo").value.trim() && cmd("input.hotkey", { keys: $("combo").value.trim() }, "Sent").catch(() => {});
  $("combo").addEventListener("keydown", (e) => { if (e.key === "Enter") $("combo-send").click(); });
  $("type-send").onclick = () => $("type-text").value && cmd("input.text", { text: $("type-text").value }, "Typed on the remote computer")
    .then(() => ($("type-text").value = "")).catch(() => {});
  $("release-all").onclick = () => cmd("input.release_all", {}, "All keys released").catch(() => {});

  // ================================================================ windows dialog
  const LAYOUTS = [["left", "Left half"], ["right", "Right half"], ["top", "Top half"], ["bottom", "Bottom half"],
    ["top-left", "Top left"], ["top-right", "Top right"], ["bottom-left", "Bottom left"], ["bottom-right", "Bottom right"],
    ["left-third", "Left third"], ["center-third", "Center third"], ["right-third", "Right third"],
    ["left-two-thirds", "Left ⅔"], ["right-two-thirds", "Right ⅔"], ["center", "Center"], ["full", "Fill screen"]];
  async function refreshWindows() {
    const r = await request("window.list").catch((e) => (toast(e.message, true), null));
    if (!r) return;
    S.windows = r.windows; S.monitors = r.monitors;
    renderWindows();
  }
  function winAct(id, action, extra = {}) {
    return cmd("window.action", { window: id, action, ...extra }).then(() => setTimeout(refreshWindows, 200)).catch(() => {});
  }
  function renderWindows() {
    const f = $("win-filter").value.toLowerCase();
    const items = S.windows.filter((w) => !f || (w.title + " " + w.process).toLowerCase().includes(f));
    $("win-list").replaceChildren(...items.map((w) => {
      const snap = el("select", { title: "Snap" }, el("option", { value: "", text: "Snap…" }),
        ...LAYOUTS.map(([v, t]) => el("option", { value: v, text: t })));
      snap.onchange = () => snap.value && winAct(w.id, "snap", { layout: snap.value });
      const mon = S.monitors.length > 1 ? el("select", { title: "Move to screen" }, el("option", { value: "", text: "Screen…" }),
        ...S.monitors.map((_, i) => el("option", { value: i + 1, text: "Screen " + (i + 1) }))) : null;
      if (mon) mon.onchange = () => mon.value && winAct(w.id, "to_monitor", { monitor: Number(mon.value) });
      const state = [w.focused && "active", w.maximized && "maximized", w.minimized && "minimized"].filter(Boolean).join(" · ");
      return el("li", { class: w.focused ? "focused" : "" },
        el("input", { type: "checkbox", class: "tile-pick", "data-id": w.id, title: "Select for tiling" }),
        el("div", { class: "info" },
          el("div", { class: "title", title: w.title, text: w.title }),
          el("div", { class: "meta", text: `${w.process || "app"} · ${w.width}×${w.height}${state ? " · " + state : ""}` })),
        el("div", { class: "actions" },
          el("button", { class: "btn", text: "Focus", onclick: () => winAct(w.id, "focus") }),
          el("button", { class: "btn ghost", text: "—", title: "Minimize", onclick: () => winAct(w.id, "minimize") }),
          el("button", { class: "btn ghost", text: "▢", title: w.maximized ? "Restore" : "Maximize",
            onclick: () => winAct(w.id, w.maximized ? "restore" : "maximize") }),
          el("button", { class: "btn ghost", text: "✕", title: "Close",
            onclick: () => confirm(`Close “${w.title}”?`) && winAct(w.id, "close") }),
          snap, mon));
    }));
    if (!items.length) $("win-list").append(el("li", { class: "muted", text: "No windows found" }));
  }
  $("win-refresh").onclick = refreshWindows;
  $("win-filter").oninput = renderWindows;
  $("win-tile").onclick = () => {
    const ids = [...document.querySelectorAll(".tile-pick:checked")].map((c) => c.dataset.id);
    if (!ids.length) return toast("Tick the windows you want to tile", true);
    cmd("window.tile", { windows: ids, mode: $("tile-mode").value }, "Tiled").then(() => setTimeout(refreshWindows, 250)).catch(() => {});
  };
  $("ws-left").onclick = () => cmd("workspace.switch", { direction: "left" }).catch(() => {});
  $("ws-right").onclick = () => cmd("workspace.switch", { direction: "right" }).catch(() => {});

  // ================================================================ macros & layouts
  async function refreshMacros() {
    const r = await request("macro.list").catch(() => null);
    if (!r) return;
    $("macro-list").replaceChildren(...r.macros.map((m) => el("li", {},
      el("div", { class: "info" }, el("div", { class: "title", text: m.name }),
        el("div", { class: "meta", text: `${m.steps} step${m.steps === 1 ? "" : "s"}${m.description ? " · " + m.description : ""}` })),
      el("div", { class: "actions" },
        el("button", { class: "btn primary", text: "Run", onclick: () => cmd("macro.run", { name: m.name }, "Running " + m.name).catch(() => {}) }),
        m.builtin ? null : el("button", { class: "btn ghost", text: "Delete",
          onclick: () => cmd("macro.delete", { name: m.name }).then(refreshMacros).catch(() => {}) })))));
  }
  $("macro-rec").onclick = async () => {
    if (!S.macroRecording) {
      if (await cmd("macro.record.start").catch(() => null) === null) return;
      S.macroRecording = true;
      closeDialog();
      toast("Recording — do your steps on the remote screen, then open Macros and press Stop");
    } else {
      const name = $("macro-name").value.trim() || "Recorded " + new Date().toLocaleTimeString();
      const r = await cmd("macro.record.stop", { name }).catch(() => null);
      S.macroRecording = false;
      if (r) toast(`Saved “${name}” (${r.steps} steps)`);
      refreshMacros();
    }
    $("macro-rec").textContent = S.macroRecording ? "■ Stop" : "● Record";
  };
  $("macro-save").onclick = () => {
    const name = $("macro-name").value.trim();
    if (!name) return toast("Enter a macro name first", true);
    let steps;
    try { steps = JSON.parse($("macro-json").value); } catch (e) { return toast("That JSON isn't valid", true); }
    cmd("macro.save", { name, steps }, "Macro saved").then(refreshMacros).catch(() => {});
  };
  async function refreshLayouts() {
    const r = await request("layout.list").catch(() => null);
    if (!r) return;
    $("layout-list").replaceChildren(...r.layouts.map((l) => el("li", {},
      el("div", { class: "info" }, el("div", { class: "title", text: l.name }),
        el("div", { class: "meta", text: `${l.rules.length} rule${l.rules.length === 1 ? "" : "s"}${l.builtin ? " · built-in" : ""}` })),
      el("div", { class: "actions" },
        el("button", { class: "btn primary", text: "Apply", onclick: async () => {
          const res = await cmd("layout.apply", { name: l.name }).catch(() => null);
          if (res) toast(`${l.name}: arranged ${res.report.filter((x) => x.ok).length} window(s)`);
        } }),
        l.builtin ? null : el("button", { class: "btn ghost", text: "Delete",
          onclick: () => cmd("layout.delete", { name: l.name }).then(refreshLayouts).catch(() => {}) })))));
  }
  $("layout-capture").onclick = () => {
    const name = $("layout-name").value.trim();
    if (!name) return toast("Enter a name for this layout", true);
    cmd("layout.save", { name, capture: true }, "Layout saved").then(refreshLayouts).catch(() => {});
  };

  // ================================================================ clipboard
  const syncClip = () => cmd("clipboard.sync", { enabled: $("clip-sync").checked, direction: $("clip-dir").value }).catch(() => {});
  $("clip-sync").onchange = syncClip;
  $("clip-dir").onchange = syncClip;
  $("clip-get").onclick = async () => {
    const r = await cmd("clipboard.get").catch(() => null);
    if (!r) return;
    $("clip-text").value = r.text;
    try { await navigator.clipboard.writeText(r.text); toast("Copied to your clipboard"); }
    catch (e) { toast("Shown below — copy it with Ctrl+C"); }
  };
  $("clip-set").onclick = () => cmd("clipboard.set", { text: $("clip-text").value }, "Sent to the remote clipboard").catch(() => {});
  $("clip-paste").onclick = async () => {
    try {
      const t = await navigator.clipboard.readText();
      $("clip-text").value = t;
      await cmd("clipboard.set", { text: t }, "Your clipboard was sent");
    } catch (e) {
      toast(window.isSecureContext ? "Your browser blocked clipboard access" : "Paste into the box and use “Send this text” (needs https for direct access)", true);
    }
  };
  function onRemoteClipboard(text) {
    $("clip-text").value = text;
    if (document.hasFocus() && navigator.clipboard) navigator.clipboard.writeText(text).catch(() => {});
  }

  // ================================================================ files
  async function refreshFiles() {
    const r = await request("file.list", { path: $("file-path").value.trim() }).catch((e) => (toast(e.message, true), null));
    if (!r) return;
    $("file-list").replaceChildren(...r.entries.map((f) => el("li", {},
      el("div", { class: "info" }, el("div", { class: "title", text: (f.dir ? "📁 " : "📄 ") + f.name }),
        el("div", { class: "meta", text: f.dir ? "Folder" : fmtSize(f.size) })),
      el("div", { class: "actions" }, f.dir
        ? el("button", { class: "btn", text: "Open", onclick: () => { $("file-path").value = f.path; refreshFiles(); } })
        : el("button", { class: "btn", text: "Download", onclick: () => download(f.path) })))));
    if (!r.entries.length) $("file-list").append(el("li", { class: "muted", text: "No files yet" }));
  }
  const fmtSize = (n) => (n >= 1073741824 ? (n / 1073741824).toFixed(1) + " GB"
    : n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(0, n / 1024).toFixed(n ? 1 : 0) + " KB");
  $("file-refresh").onclick = refreshFiles;
  $("file-input").onchange = () => uploadFiles([...$("file-input").files]);
  const drop = $("drop");
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); uploadFiles([...e.dataTransfer.files]); });
  function b64(bytes) {
    let s = "";
    for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(s);
  }
  async function sha256hex(buf) {
    if (!crypto.subtle) return undefined;
    const d = await crypto.subtle.digest("SHA-256", buf);
    return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
  }
  function progress(name, frac) {
    $("file-progress").classList.remove("hidden");
    $("file-progress").value = frac;
    $("file-status").textContent = `${name}: ${(frac * 100).toFixed(0)} %`;
  }
  async function uploadFiles(files) {
    for (const file of files) {
      const begin = await cmd("file.upload.begin", { name: file.name, size: file.size, path: $("file-path").value.trim() }).catch(() => null);
      if (!begin) return;
      const buf = new Uint8Array(await file.arrayBuffer());
      try {
        for (let off = 0, seq = 0; off < buf.length; off += begin.chunk_bytes, seq++) {
          const r = await request("file.upload.chunk", { upload: begin.id, seq, data: b64(buf.subarray(off, off + begin.chunk_bytes)) });
          progress(file.name, r.progress);
        }
        const sha = await sha256hex(buf);
        const done = await request("file.upload.end", sha ? { upload: begin.id, sha256: sha } : { upload: begin.id });
        progress(file.name, 1);
        toast(`Sent ${done.path}`);
      } catch (e) {
        send({ type: "file.upload.abort", upload: begin.id });
        toast("Upload failed: " + e.message, true);
      }
    }
    $("file-input").value = "";
    refreshFiles();
  }
  async function download(path) {
    const r = await cmd("file.download", { path }).catch(() => null);
    if (r) S.downloads.set(r.download, { name: r.name, size: r.size, parts: [] });
  }
  function onDownloadChunk(m) {
    const d = S.downloads.get(m.download);
    if (!d) return;
    d.parts.push(Uint8Array.from(atob(m.data), (c) => c.charCodeAt(0)));
    progress(d.name, m.progress);
  }
  function onDownloadDone(m) {
    const d = S.downloads.get(m.download);
    if (!d) return;
    S.downloads.delete(m.download);
    saveBlob(new Blob(d.parts), d.name);
    toast(`Downloaded ${d.name}`);
  }
  function saveBlob(blob, name) {
    const a = el("a", { href: URL.createObjectURL(blob), download: name });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  }

  // ================================================================ recordings (on the remote computer)
  const fmtTime = (sec) => {
    sec = Math.max(0, Math.floor(sec));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s2 = sec % 60;
    return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(s2).padStart(2, "0");
  };
  const REC = { status: { recording: false }, at: 0, timer: null, exports: {}, items: [], formats: null };
  function recElapsed() {
    const st = REC.status;
    return (st.elapsed || 0) + (st.recording && !st.paused ? (performance.now() - REC.at) / 1000 : 0);
  }
  function renderRecTimer() {
    const t = fmtTime(recElapsed());
    $("rec-timer").textContent = t + (REC.status.paused ? " (paused)" : "");
    $("rec-chip-text").textContent = (REC.status.paused ? "PAUSED " : "REC ") + t;
  }
  function onRecordingStatus(st) {
    const wasRecording = REC.status.recording;
    REC.status = st; REC.at = performance.now();
    $("rec-chip").classList.toggle("hidden", !st.recording);
    $("rec-idle").classList.toggle("hidden", !!st.recording);
    $("rec-live").classList.toggle("hidden", !st.recording);
    $("rec-pause").textContent = st.paused ? "Resume" : "Pause";
    $("rec-live-name").textContent = st.name || "";
    clearInterval(REC.timer);
    if (st.recording) { renderRecTimer(); REC.timer = setInterval(renderRecTimer, 500); }
    if (wasRecording && !st.recording && !$("dialog-wrap").classList.contains("hidden")) refreshRecordings();
  }
  $("rec-chip").onclick = () => openDialog("recordings");
  $("rec-start").onclick = async () => {
    const r = await cmd("record.start", { quality: $("rec-quality").value, name: $("rec-name").value.trim() }).catch(() => null);
    if (r) { onRecordingStatus(r); $("rec-name").value = ""; toast("Recording started"); }
  };
  $("rec-pause").onclick = async () => {
    const r = await cmd(REC.status.paused ? "record.resume" : "record.pause").catch(() => null);
    if (r) onRecordingStatus(r);
  };
  $("rec-stop").onclick = async () => {
    const r = await cmd("record.stop").catch(() => null);
    if (r) { toast(`Saved “${r.saved.name}” (${fmtTime(r.saved.duration)})`); refreshRecordings(); }
  };
  $("rec-cancel").onclick = async () => {
    if (!confirm("Discard this recording? It will be deleted.")) return;
    if (await cmd("record.cancel").catch(() => null)) { toast("Recording discarded"); refreshRecordings(); }
  };
  let recSearchT = null;
  $("rec-search").oninput = () => { clearTimeout(recSearchT); recSearchT = setTimeout(refreshRecordings, 200); };
  $("rec-sort").onchange = refreshRecordings;

  async function refreshRecordings() {
    const [list, storage, status] = await Promise.all([
      request("record.list", { query: $("rec-search").value.trim(), sort: $("rec-sort").value }).catch((e) => (toast(e.message, true), null)),
      request("record.storage").catch(() => null), request("record.status").catch(() => null)]);
    if (status) { REC.formats = status.export_formats; REC.exports = status.exports || {}; onRecordingStatus(status); }
    if (storage) {
      const lim = storage.max_total_bytes, used = storage.recordings_bytes;
      $("rec-storage").replaceChildren(
        el("span", { text: `${storage.count} recording${storage.count === 1 ? "" : "s"} · ${fmtSize(used)}` +
          (lim ? ` of ${fmtSize(lim)}` : "") + ` · ${fmtSize(storage.disk_free_bytes)} free on disk` +
          (storage.retention_days ? ` · kept ${storage.retention_days} days` : "") }),
        lim ? el("div", { class: "meter" }, (() => { const d = el("div"); d.style.width = Math.min(100, used / lim * 100) + "%"; return d; })()) : null);
    }
    if (!list) return;
    REC.items = list.recordings;
    renderRecordings(list.active);
  }
  function renderRecordings(activeId) {
    const items = REC.items;
    $("rec-list").replaceChildren(...items.map((m) => {
      const live = m.id === activeId;
      const date = new Date(m.created).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
      const exp = REC.exports[m.id];
      const exported = (m.exports || [])[0];
      const actions = el("div", { class: "actions" });
      if (!live) {
        actions.append(el("button", { class: "btn primary", text: "▶ Play", onclick: () => openPlayer(m) }));
        if (exported) actions.append(el("button", { class: "btn", text: "Download video", title: exported,
          onclick: () => downloadUrl(`/api/recordings/${m.id}/${exported}?download=1`) }));
        else if (exp !== undefined) actions.append(el("button", { class: "btn", text: `Exporting ${Math.round(exp * 100)} %`, disabled: "" }));
        else if (REC.formats && (REC.formats.mp4 || REC.formats.webm)) actions.append(el("button", { class: "btn",
          text: "Export " + (REC.formats.mp4 ? "MP4" : "WebM"), title: "Convert to a normal video file",
          onclick: async () => { if (await cmd("record.export", { recording: m.id }).catch(() => null)) { REC.exports[m.id] = 0; renderRecordings(activeId); } } }));
        actions.append(
          el("button", { class: "btn ghost", text: "Rename", onclick: async () => {
            const name = prompt("New name", m.name);
            if (name && name.trim()) { await cmd("record.rename", { recording: m.id, name: name.trim() }).catch(() => null); refreshRecordings(); }
          } }),
          el("button", { class: "btn ghost", text: "Delete", onclick: async () => {
            if (!confirm(`Delete “${m.name}”? This can't be undone.`)) return;
            if (await cmd("record.delete", { recording: m.id }).catch(() => null)) { toast("Deleted"); refreshRecordings(); }
          } }));
      }
      const badge = live ? el("span", { class: "badge warn", text: "recording now" })
        : m.status === "recovered" ? el("span", { class: "badge warn", text: "recovered after a crash" })
        : m.status && m.status !== "complete" ? el("span", { class: "badge", text: m.status }) : null;
      return el("li", {},
        el("div", { class: "info" },
          el("div", { class: "title" }, el("span", { text: m.name }), badge),
          el("div", { class: "meta", text: `${date} · ${fmtTime(m.duration)} · ${fmtSize(m.size)} · ${m.width}×${m.height} · ${m.quality}` })),
        actions);
    }));
    if (!items.length) $("rec-list").append(el("li", { class: "muted", text: $("rec-search").value ? "No recordings match." : "No recordings yet." }));
  }
  function onExportProgress(m) {
    if (m.done) {
      delete REC.exports[m.recording];
      if (m.error) toast("Export failed: " + m.error, true); else toast("Video ready — click Download video");
      if (!$("dialog-wrap").classList.contains("hidden")) refreshRecordings();
    } else {
      REC.exports[m.recording] = m.progress;
      if (!$("dialog-wrap").classList.contains("hidden")) renderRecordings(REC.status.recording ? REC.status.id : null);
    }
  }
  async function downloadUrl(url) {
    toast("Downloading…");
    const res = await fetch(url, { headers: { Authorization: "Bearer " + S.token } });
    if (!res.ok) return toast("Download failed (" + res.status + ")", true);
    const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "");
    saveBlob(await res.blob(), name ? name[1] : "recording");
  }

  // ---- record what you see, on this device (no server involved) ----
  const LOCAL = { rec: null, chunks: [] };
  $("rec-local").onclick = () => {
    if (LOCAL.rec) { LOCAL.rec.stop(); return; }
    if (!canvas.captureStream || !window.MediaRecorder) return toast("This browser can't record the screen view", true);
    const mime = ["video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm", "video/mp4"].find((t) => MediaRecorder.isTypeSupported(t));
    const stream = canvas.captureStream(30);
    LOCAL.chunks = [];
    LOCAL.rec = new MediaRecorder(stream, mime ? { mimeType: mime, videoBitsPerSecond: 6e6 } : {});
    LOCAL.rec.ondataavailable = (e) => e.data.size && LOCAL.chunks.push(e.data);
    LOCAL.rec.onstop = () => {
      stream.getTracks().forEach((t) => t.stop());
      const type = LOCAL.rec.mimeType || "video/webm";
      saveBlob(new Blob(LOCAL.chunks, { type }), `screenlink-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.${type.includes("mp4") ? "mp4" : "webm"}`);
      LOCAL.rec = null; LOCAL.chunks = [];
      $("rec-local").textContent = "Or record what you see to this device";
      toast("Saved to your downloads");
    };
    LOCAL.rec.onerror = (e) => { toast("Recording error: " + (e.error && e.error.message), true); };
    LOCAL.rec.start(1000);
    $("rec-local").textContent = "■ Stop recording on this device";
    toast("Recording what you see on this device…");
  };

  // ================================================================ player
  // Streams the recording with HTTP Range requests: a chunk of ~60 frames at a time,
  // decoded on demand, so even hour-long recordings play without downloading them first.
  const PL = { meta: null, index: [], chunks: new Map(), loading: new Map(), t: 0, playing: false, speed: 1,
               shown: -1, decoding: false, want: -1, raf: 0, last: 0, duration: 0 };
  const CHUNK = 60, MAX_CHUNKS = 8;
  const plCanvas = $("pl-canvas"), plCtx = plCanvas.getContext("2d", { alpha: false });
  function plFit() {
    if (!plCanvas.width) return;
    const st = $("pl-stage"), s2 = Math.min(st.clientWidth / plCanvas.width, st.clientHeight / plCanvas.height);
    plCanvas.style.width = Math.floor(plCanvas.width * s2) + "px";
    plCanvas.style.height = Math.floor(plCanvas.height * s2) + "px";
  }
  new ResizeObserver(plFit).observe($("pl-stage"));
  async function openPlayer(m) {
    closeDialog();
    Object.assign(PL, { meta: m, index: [], t: 0, playing: false, shown: -1, want: -1 });
    PL.chunks.clear(); PL.loading.clear();
    $("player").classList.remove("hidden");
    $("pl-title").textContent = m.name;
    $("pl-meta").textContent = `${fmtTime(m.duration)} · ${m.width}×${m.height} · ${m.quality} · no audio`;
    $("pl-loading").classList.remove("hidden");
    plCanvas.width = m.width || 960; plCanvas.height = m.height || 600; plFit();
    const res = await fetch(`/api/recordings/${m.id}/index`, { headers: { Authorization: "Bearer " + S.token } });
    if (!res.ok) { toast("Can't load recording (" + res.status + ")", true); return closePlayer(); }
    PL.index = (await res.text()).split("\n").filter(Boolean).map((l) => { try { return JSON.parse(l); } catch (e) { return null; } }).filter(Boolean);
    if (!PL.index.length) { toast("This recording has no frames", true); return closePlayer(); }
    PL.duration = Math.max(m.duration || 0, PL.index[PL.index.length - 1].t);
    plShow(0);
    plPlay(true);
  }
  function closePlayer() {
    plPlay(false);
    $("player").classList.add("hidden");
    PL.chunks.clear(); PL.loading.clear(); PL.index = [];
    if (document.fullscreenElement === $("player")) document.exitFullscreen();
  }
  function frameAt(t) {  // last frame with index.t <= t (binary search)
    let lo = 0, hi = PL.index.length - 1;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (PL.index[mid].t <= t) lo = mid; else hi = mid - 1; }
    return lo;
  }
  function loadChunk(c) {
    if (PL.chunks.has(c)) return Promise.resolve(PL.chunks.get(c));
    if (PL.loading.has(c)) return PL.loading.get(c);
    const a = PL.index[c * CHUNK], b = PL.index[Math.min(PL.index.length, (c + 1) * CHUNK) - 1];
    if (!a) return Promise.resolve(null);
    const p = fetch(`/api/recordings/${PL.meta.id}/video`, { headers: { Authorization: "Bearer " + S.token,
      Range: `bytes=${a.o}-${b.o + b.n - 1}` } }).then((r) => {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.arrayBuffer();
    }).then((buf) => {
      PL.loading.delete(c);
      PL.chunks.set(c, { base: a.o, buf });
      while (PL.chunks.size > MAX_CHUNKS) PL.chunks.delete(PL.chunks.keys().next().value);  // forget the oldest
      return PL.chunks.get(c);
    }).catch((e) => { PL.loading.delete(c); toast("Loading failed: " + e.message, true); return null; });
    PL.loading.set(c, p);
    return p;
  }
  async function plShow(i) {
    PL.want = i;
    if (PL.decoding) return;           // the running decode picks up PL.want when done
    PL.decoding = true;
    try {
      while (PL.want !== PL.shown && PL.want >= 0) {
        const target = PL.want, c = Math.floor(target / CHUNK);
        const chunk = await loadChunk(c);
        loadChunk(c + 1);              // prefetch
        if (!chunk || PL.index.length === 0) break;
        const e = PL.index[target];
        const bmp = await createImageBitmap(new Blob([new Uint8Array(chunk.buf, e.o - chunk.base, e.n)], { type: "image/jpeg" }));
        if (plCanvas.width !== bmp.width || plCanvas.height !== bmp.height) { plCanvas.width = bmp.width; plCanvas.height = bmp.height; plFit(); }
        plCtx.drawImage(bmp, 0, 0);
        bmp.close && bmp.close();
        PL.shown = target;
        $("pl-loading").classList.add("hidden");
      }
    } finally { PL.decoding = false; }
  }
  function plUpdateUi() {
    $("pl-time").textContent = `${fmtTime(PL.t)} / ${fmtTime(PL.duration)}`;
    if (document.activeElement !== $("pl-seek")) $("pl-seek").value = PL.duration ? Math.round(PL.t / PL.duration * 1000) : 0;
  }
  function plTick(now) {
    if (!PL.playing) return;
    PL.t += (now - PL.last) / 1000 * PL.speed;
    PL.last = now;
    if (PL.t >= PL.duration) { PL.t = PL.duration; plPlay(false); }
    plShow(frameAt(PL.t));
    plUpdateUi();
    if (PL.playing) PL.raf = requestAnimationFrame(plTick);
  }
  function plPlay(on) {
    if (on && PL.t >= PL.duration) PL.t = 0;
    PL.playing = on;
    cancelAnimationFrame(PL.raf);
    const NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg"), use = document.createElementNS(NS, "use");
    use.setAttribute("href", on ? "#i-pause" : "#i-play");
    svg.append(use);
    $("pl-play").replaceChildren(svg);
    if (on) { PL.last = performance.now(); PL.raf = requestAnimationFrame(plTick); }
    plUpdateUi();
  }
  function plSeek(t) {
    PL.t = Math.max(0, Math.min(PL.duration, t));
    plShow(frameAt(PL.t));
    plUpdateUi();
  }
  $("pl-play").onclick = () => plPlay(!PL.playing);
  $("pl-back").onclick = () => plSeek(PL.t - 5);
  $("pl-fwd").onclick = () => plSeek(PL.t + 5);
  $("pl-seek").oninput = (e) => plSeek(e.target.value / 1000 * PL.duration);
  $("pl-speed").onchange = (e) => (PL.speed = Number(e.target.value));
  $("pl-full").onclick = () => document.fullscreenElement ? document.exitFullscreen() : $("player").requestFullscreen().catch(() => {});
  $("pl-close").onclick = closePlayer;
  $("pl-download").onclick = () => {
    const exported = (PL.meta.exports || [])[0];
    downloadUrl(`/api/recordings/${PL.meta.id}/${exported || "video"}?download=1`);
  };
  document.addEventListener("keydown", (e) => {
    if ($("player").classList.contains("hidden")) return;
    const k = e.key;
    if (k === " " || k === "k") plPlay(!PL.playing);
    else if (k === "ArrowLeft") plSeek(PL.t - 5);
    else if (k === "ArrowRight") plSeek(PL.t + 5);
    else if (k === "f") $("pl-full").click();
    else if (k === "Escape" && !document.fullscreenElement) closePlayer();
    else return;
    e.preventDefault(); e.stopPropagation();
  }, true);

  // ================================================================ boot
  $("login-form").onsubmit = (e) => {
    e.preventDefault();
    S.wantViewer = $("login-viewer").checked;
    login($("login-token").value).catch((err) => showLogin(err.message, "error"));
  };
  const m = /token=([^&]+)/.exec(location.hash);
  if (m) {
    S.token = decodeURIComponent(m[1]);
    sessionStorage.setItem("sl_token", S.token);
    history.replaceState(null, "", location.pathname);
  }
  // one-click link: #code=123456 pairs straight away (the code never reaches the server's logs)
  const qc = /code=(\d{6})/.exec(location.hash);
  const quickCode = qc ? qc[1] : null;
  if (quickCode) {
    $("login-viewer").checked = /view=1/.test(location.hash);
    history.replaceState(null, "", location.pathname);
    $("login-token").value = quickCode;
  }
  updateControlBtn();
  fetch("/api/health").then((r) => r.json()).then((h) => {
    if (h.panicked) return showLogin("Sharing was stopped on the other computer (emergency stop). Ask them to click “Resume sharing” there, then enter the new code.", "error");
    if (!h.auth) { S.token = "-"; connect(); }
    else if (quickCode) {
      S.wantViewer = $("login-viewer").checked;
      login(quickCode).catch((err) => showLogin(err.message, "error"));
    } else if (S.token) connect();
  }).catch(() => showLogin("Can't reach the computer.", "error"));
})();
