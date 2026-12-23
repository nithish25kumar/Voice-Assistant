(() => {
  "use strict";

  const PAGE_TITLES = {
    desk: "Talk to reception",
    book: "Book a visit",
    lookup: "My visits",
    schedule: "Staff schedule",
    analytics: "Activity",
  };

  const EVENT_LABELS = {
    call_started: "Call started",
    booked: "Booked",
    rescheduled: "Moved",
    cancelled: "Cancelled",
    emergency: "Emergency alert",
    handoff_requested: "Asked for staff",
    handoff_done: "Put through to staff",
    handoff_failed: "Staff not reached",
    caller_silent: "Caller went silent",
  };
  const ALERTS = ["emergency", "handoff_failed"];

  function eventLabel(ev) {
    return EVENT_LABELS[ev] || String(ev || "Activity").replace(/_/g, " ");
  }

  const state = {
    config: null,
    language: "english",
    chatSessionId: "web-" + Math.random().toString(36).slice(2, 10),
    booking: {
      doctor: null,
      day: null,
      time: null,
    },
    rescheduleTarget: null,
    rescheduleTime: null,
    cancelTarget: null,
    scheduleDoctor: "",
    scheduleItems: [],
    analyticsData: null,
    // LiveKit voice state
    lkRoom: null,
    lkAttempt: 0, // changes when a call starts or ends, so a slow connect can tell it was dropped
    lkMuted: false,
    lkAgentState: "",
    lkTimerId: null,
    lkWaitId: null,
    lkSeconds: 0,
    lkAudioEls: [],
    lkAnalysers: {}, // "agent" and "caller"
    captions: new Map(), // transcript segment id -> message element
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function cleanDigits(phone) {
    return String(phone || "").replace(/\D/g, "").slice(-10);
  }

  // Days and times as people say them: "Thu 24 Dec", "4:30 pm".
  function fmtDay(day, long = false) {
    const locale = state.language === "tamil" && !long ? "ta-IN" : "en-GB";
    return new Intl.DateTimeFormat(locale, {
      timeZone: "UTC",
      weekday: long ? "long" : "short",
      day: "numeric",
      month: long ? "long" : "short",
    })
      .format(new Date(`${day}T12:00:00Z`))
      .replace(",", "");
  }

  function fmtTime(time) {
    const [h, m] = time.split(":").map(Number);
    return `${h % 12 || 12}:${String(m).padStart(2, "0")} ${h < 12 ? "am" : "pm"}`;
  }

  function relativeDay(day) {
    if (day === dateWithOffset(0)) return "Today";
    if (day === dateWithOffset(1)) return "Tomorrow";
    return fmtDay(day, true);
  }

  // The same, for the middle of a sentence.
  function onDay(day) {
    return relativeDay(day).replace(/^To/, "to");
  }

  function friendly(text) {
    return String(text || "")
      .replace(/\b\d{4}-\d{2}-\d{2}\b/g, (d) => (isNaN(Date.parse(d)) ? d : fmtDay(d)))
      .replace(/\b([01]\d|2[0-3]):[0-5]\d\b/g, fmtTime);
  }

  function toast(message, type = "") {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    $("#toastContainer").appendChild(el);
    setTimeout(() => el.remove(), 3400);
  }

  async function api(url, options = {}) {
    const opts = { ...options, headers: { ...(options.headers || {}) } };
    if (opts.body && typeof opts.body !== "string") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  function dateWithOffset(days) {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Kolkata",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(new Date(Date.now() + days * 86400000));
    const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
    return `${map.year}-${map.month}-${map.day}`;
  }

  // -------------------------------------------------------------------------
  // Navigation & Clock
  // -------------------------------------------------------------------------

  function switchView(viewName) {
    if (!PAGE_TITLES[viewName]) return;
    $$(".nav-item").forEach((b) => {
      const on = b.dataset.view === viewName;
      b.classList.toggle("active", on);
      if (on) b.setAttribute("aria-current", "page");
      else b.removeAttribute("aria-current");
    });
    $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${viewName}`));
    $("#pageTitle").textContent = PAGE_TITLES[viewName];
    window.scrollTo(0, 0);

    if (viewName === "book") {
      if (!state.booking.day) {
        state.booking.day = state.config?.today || dateWithOffset(0);
      }
      renderDays();
      renderBookingSummary();
      if (state.booking.doctor && state.booking.day) loadBookingSlots();
    } else if (viewName === "schedule") {
      loadSchedule();
      refreshStats();
    } else if (viewName === "analytics") {
      loadAnalytics();
    } else if (viewName === "desk") {
      loadNextFree();
    }
  }

  function updateClock() {
    const fmt = new Intl.DateTimeFormat("en-GB", {
      timeZone: "Asia/Kolkata",
      hour: "numeric",
      minute: "2-digit",
      hour12: true,
    });
    $("#clockIst").textContent = `· ${fmt.format(new Date())} IST`;
  }

  // -------------------------------------------------------------------------
  // Config & Stats
  // -------------------------------------------------------------------------

  async function loadConfig() {
    const cfg = await api("/api/config");
    state.config = cfg;

    $("#openDot").className = `dot ${cfg.is_open ? "open" : "closed"}`;
    $("#openText").textContent = cfg.is_open ? "Open now" : cfg.status_label;
    $("#emergencyNum").textContent = cfg.emergency_number;
    $("#emergencyCallBtn").textContent = `Call ${cfg.emergency_number}`;
    $("#emergencyLink").href = $("#emergencyCallBtn").href = `tel:${cfg.emergency_number}`;
    try {
      state.emergency = new RegExp(cfg.emergency_pattern, "i");
    } catch (_) {
      state.emergency = null;
    }
    if (!cfg.integrations.livekit_configured) voiceUnavailable();

    renderDoctorCards();
    if (!state.booking.day) {
      state.booking.day = cfg.today;
      $("#scheduleDay").value = cfg.today;
    }
    if (!state.booking.doctor && cfg.doctors.length) {
      state.booking.doctor = cfg.doctors[0].name;
      renderDoctorCards();
    }
  }

  async function refreshStats() {
    try {
      const data = await api("/api/analytics");
      $("#statTodayAppts").textContent = data.today_appointments;
      $("#statFreeSlots").textContent = data.total_slots_today ? data.free_slots_today : "Closed";
      $("#statUpcoming").textContent = data.upcoming_appointments;
    } catch (err) {
      console.error("Failed to load stats:", err);
    }
  }

  // The next few free times for each doctor; tapping one starts a booking.
  async function loadNextFree() {
    if (!state.config) return;
    const rows = await Promise.all(
      state.config.doctors.map(async (doc) => {
        for (let n = 0; n < 7; n += 1) {
          const day = dateWithOffset(n);
          const data = await api(
            `/api/slots?doctor=${encodeURIComponent(doc.name)}&day=${day}`
          ).catch(() => null);
          if (data?.free_slots.length) return { doc, day, times: data.free_slots.slice(0, 4) };
        }
        return { doc, times: [] };
      })
    );
    $("#nextFree").innerHTML = rows
      .map(
        ({ doc, day, times }) => `
        <div class="next-row">
          <div><strong>${esc(doc.name)}</strong><span>${esc(capital(doc.specialty))}</span></div>
          <div class="next-times">
            <span>${day ? esc(relativeDay(day)) : "Nothing free this week"}</span>
            ${times
              .map(
                (t) =>
                  `<button class="chip" data-doc="${esc(doc.name)}" data-day="${esc(day)}" data-time="${esc(t)}">${esc(fmtTime(t))}</button>`
              )
              .join("")}
          </div>
        </div>`
      )
      .join("");
  }

  function capital(text) {
    return text.charAt(0).toUpperCase() + text.slice(1);
  }

  // -------------------------------------------------------------------------
  // Language Switch
  // -------------------------------------------------------------------------

  function setLanguage(lang) {
    state.language = lang;
    $$(".lang-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.lang === lang);
      b.setAttribute("aria-pressed", b.dataset.lang === lang);
    });
    $("#chatInput").placeholder =
      lang === "tamil"
        ? "நாளை பல் மருத்துவர் முன்பதிவு"
        : "Book Dr. Priya tomorrow at 10:00";
  }

  // -------------------------------------------------------------------------
  // Emergency Banner
  // -------------------------------------------------------------------------

  function showEmergencyBanner(text) {
    $("#emergencyBannerText").textContent = text;
    $("#emergencyBanner").classList.remove("hidden");
  }

  // -------------------------------------------------------------------------
  // LiveKit Voice Receptionist
  // -------------------------------------------------------------------------

  const VOICE = {
    idle: ["Voice call", "Book your visit by talking", "Speak English or Tamil. The receptionist finds a time and books it for you."],
    connecting: ["Connecting", "Calling the receptionist…", "Allow the microphone if your browser asks."],
    waiting: ["Connecting", "Waiting for the receptionist…", "This can take a few seconds."],
    listening: ["On a call", "Listening", "Go ahead, just talk normally."],
    thinking: ["On a call", "One moment…", ""],
    speaking: ["On a call", "Receptionist speaking", "You can interrupt at any time."],
    muted: ["On a call", "You are muted", "The receptionist can't hear you."],
  };
  const LIVE_MODES = ["waiting", "listening", "thinking", "speaking", "muted"];

  function setVoiceUI(mode, title, hint) {
    const [label, defaultTitle, defaultHint] = VOICE[mode] || VOICE.idle;
    const live = LIVE_MODES.includes(mode);
    const calling = live || mode === "connecting";
    $("#callPanel").dataset.mode = mode === "waiting" ? "connecting" : mode;
    $("#voiceState").textContent = label;
    $("#voiceStatusText").textContent = title || defaultTitle;
    $("#voiceHint").textContent = hint ?? defaultHint;
    $("#callerNameRow").classList.toggle("hidden", calling);
    $("#startVoiceBtn").classList.toggle("hidden", calling);
    $("#muteVoiceBtn").classList.toggle("hidden", !live);
    $("#endVoiceBtn").classList.toggle("hidden", !calling);
    $("#voiceTimer").classList.toggle("hidden", !live);
    // Typed chat is a separate assistant, so it steps aside during a call.
    $("#chatControls").classList.toggle("hidden", calling);
    $("#langSwitch").classList.toggle("hidden", calling);
    $("#resetChatBtn").classList.toggle("hidden", calling);
    // A screen reader must not talk over the receptionist.
    $("#chatMessages").setAttribute("aria-live", calling ? "off" : "polite");
    $("#talkTitle").textContent = calling ? "What's being said" : "Type instead";
  }

  function voiceUnavailable() {
    setVoiceUI(
      "unavailable",
      "Voice calls are off right now",
      "You can still type a message, or book from the free times below."
    );
    $("#callerNameRow").classList.add("hidden");
    $("#startVoiceBtn").disabled = true;
  }

  function showCallState() {
    if (!state.lkRoom) return;
    const s = state.lkAgentState;
    if (!["listening", "thinking", "speaking"].includes(s)) return;
    clearTimeout(state.lkWaitId);
    setVoiceUI(state.lkMuted && s === "listening" ? "muted" : s);
  }

  function readAgentState(participant) {
    const s = participant.attributes?.["lk.agent.state"];
    if (!s) return;
    state.lkAgentState = s;
    showCallState();
  }

  // --- waveform: real sound levels from whoever is talking -------------------

  const BARS = 36;

  function buildWave() {
    $("#wave").innerHTML = Array.from({ length: BARS }, (_, i) => {
      const x = (i / (BARS - 1)) * Math.PI;
      const rest = 0.05 + 0.32 * Math.sin(x) ** 2 * (0.55 + 0.45 * Math.sin(i * 1.9));
      return `<i style="--i:${i};--rest:${rest.toFixed(3)}"></i>`;
    }).join("");
  }

  function listenTo(who, track) {
    try {
      state.lkAnalysers[who]?.cleanup();
      state.lkAnalysers[who] = window.LivekitClient.createAudioAnalyser(track, {
        cloneTrack: true,
        fftSize: 256,
        smoothingTimeConstant: 0.6,
      });
    } catch (err) {
      console.warn("No waveform for this track:", err); // the call itself is unaffected
    }
  }

  function drawWave() {
    const bars = $$("#wave i");
    if (!state.lkRoom) {
      bars.forEach((b) => (b.style.transform = ""));
      return;
    }
    const mode = $("#callPanel").dataset.mode;
    const source = state.lkAnalysers[mode === "speaking" ? "agent" : "caller"];
    if (source && (mode === "speaking" || mode === "listening")) {
      const levels = new Uint8Array(source.analyser.frequencyBinCount);
      source.analyser.getByteFrequencyData(levels);
      bars.forEach((b, i) => {
        // Low notes in the middle, high notes at the edges; speech sits in the lower half.
        const fromCentre = Math.abs(i - (BARS - 1) / 2) / (BARS / 2);
        const level = levels[2 + Math.floor(fromCentre * levels.length * 0.45)] / 255;
        b.style.transform = `scaleY(${Math.max(0.05, level).toFixed(3)})`;
      });
    } else {
      bars.forEach((b) => (b.style.transform = ""));
    }
    requestAnimationFrame(drawWave);
  }

  // --- captions --------------------------------------------------------------

  function caption(id, mine, text, final) {
    if (!text.trim()) return;
    let el = state.captions.get(id);
    if (el?.dataset.final && !final) return; // a late interim must not undo the final text
    if (!el) {
      el = document.createElement("div");
      el.className = `msg ${mine ? "msg-user spoken" : "msg-bot"}`;
      appendMessage(el);
      state.captions.set(id, el);
    }
    el.textContent = text.trim();
    el.classList.toggle("interim", mine && !final);
    if (final) el.dataset.final = "1";
    scrollChat();
    if (mine && final && state.emergency?.test(text)) {
      showEmergencyBanner(
        `This may be an emergency. Call ${state.config.emergency_number} now or go to the nearest emergency department.`
      );
    }
  }

  async function readTranscript(room, reader, sender) {
    const { id, attributes = {} } = reader.info;
    const segment = attributes["lk.segment_id"] || id;
    const mine = sender.identity === room.localParticipant.identity;
    let text = "";
    try {
      for await (const chunk of reader) {
        text += chunk;
        if (state.lkRoom === room) caption(segment, mine, text, false);
      }
    } catch (_) {
      // The call ended mid-sentence; keep what was heard.
    }
    caption(segment, mine, text, !mine || attributes["lk.transcription_final"] === "true");
  }

  function startTimer() {
    stopTimer();
    state.lkSeconds = 0;
    $("#voiceTimer").textContent = "00:00";
    state.lkTimerId = setInterval(() => {
      state.lkSeconds += 1;
      const m = String(Math.floor(state.lkSeconds / 60)).padStart(2, "0");
      const s = String(state.lkSeconds % 60).padStart(2, "0");
      $("#voiceTimer").textContent = `${m}:${s}`;
    }, 1000);
  }

  function stopTimer() {
    if (state.lkTimerId) {
      clearInterval(state.lkTimerId);
      state.lkTimerId = null;
    }
  }

  async function startVoiceCall() {
    if (!window.LivekitClient || !window.LivekitClient.Room) {
      setVoiceUI(
        "error",
        "The call could not start",
        "The calling service did not load. Refresh the page, or type a message instead."
      );
      return;
    }

    const attempt = ++state.lkAttempt;
    const dropped = () => attempt !== state.lkAttempt;
    let connected = false;
    let room = null;
    setVoiceUI("connecting");
    try {
      const callerName = $("#callerNameInput").value.trim() || "Website Visitor";
      const tokenData = await api("/api/livekit/token", {
        method: "POST",
        body: { name: callerName, language: state.language },
      });

      if (dropped()) return;

      const LK = window.LivekitClient;
      room = new LK.Room({ adaptiveStream: true, dynacast: true });
      state.lkRoom = room;
      state.lkAgentState = "";
      setMuted(false);
      state.captions.clear();
      $("#chatMessages").innerHTML = "";
      requestAnimationFrame(drawWave);
      room.registerTextStreamHandler("lk.transcription", (reader, sender) =>
        readTranscript(room, reader, sender)
      );

      room.on(LK.RoomEvent.TrackSubscribed, (track) => {
        if (track.kind === "audio") {
          const el = track.attach();
          el.autoplay = true;
          document.body.appendChild(el);
          state.lkAudioEls.push(el);
          listenTo("agent", track);
        }
      });

      room.on(LK.RoomEvent.LocalTrackPublished, (pub) => {
        if (pub.track?.kind === "audio") listenTo("caller", pub.track);
      });

      room.on(LK.RoomEvent.ParticipantConnected, readAgentState);
      room.on(LK.RoomEvent.ParticipantAttributesChanged, (_, p) => readAgentState(p));

      room.on(LK.RoomEvent.Disconnected, () => {
        // The receptionist hung up, or the line dropped. A failed connect is reported below.
        if (connected && !dropped()) endCall();
      });

      await room.connect(tokenData.url, tokenData.token);
      connected = true;
      await room.localParticipant.setMicrophoneEnabled(true);

      if (dropped()) return;
      setVoiceUI("waiting");
      startTimer();
      state.lkWaitId = setTimeout(
        () =>
          setVoiceUI(
            "waiting",
            "Still waiting for the receptionist",
            "This is taking longer than usual. You can keep waiting, or end the call and type instead."
          ),
        15000
      );
      room.remoteParticipants.forEach(readAgentState);
    } catch (err) {
      if (dropped()) return;
      cleanupVoice();
      initChatWelcome();
      const blocked = err.name === "NotAllowedError";
      setVoiceUI(
        "error",
        blocked ? "Your microphone is blocked" : "The call could not start",
        blocked
          ? "Allow the microphone for this site in your browser, then start the call again."
          : room
            ? "We couldn't reach the receptionist. Check your internet and try again, or type instead."
            : err.message
      );
    }
  }

  function cleanupVoice() {
    stopTimer();
    clearTimeout(state.lkWaitId);
    Object.values(state.lkAnalysers).forEach((a) => a.cleanup());
    state.lkAnalysers = {};
    state.lkAudioEls.forEach((el) => el.remove());
    state.lkAudioEls = [];
    if (state.lkRoom) {
      const r = state.lkRoom;
      state.lkRoom = null;
      try {
        r.disconnect();
      } catch (_) {}
    }
  }

  function endCall() {
    state.lkAttempt += 1;
    const talked = LIVE_MODES.slice(1).includes(state.lkAgentState);
    const length = $("#voiceTimer").textContent;
    cleanupVoice();
    if (talked) {
      addNote(`Call ended after ${length}`);
      setVoiceUI("idle", "Call ended", "Your conversation stays here until you start another call or clear it.");
    } else {
      initChatWelcome();
      setVoiceUI("idle");
    }
    loadNextFree();
  }

  function setMuted(muted) {
    state.lkMuted = muted;
    $("#muteVoiceBtn").textContent = muted ? "Unmute" : "Mute";
    $("#muteVoiceBtn").setAttribute("aria-pressed", muted);
  }

  async function toggleMute() {
    if (!state.lkRoom) return;
    const muted = !state.lkMuted;
    try {
      await state.lkRoom.localParticipant.setMicrophoneEnabled(!muted);
    } catch (err) {
      return toast("Could not change the microphone.", "error");
    }
    setMuted(muted);
    showCallState();
  }

  // -------------------------------------------------------------------------
  // Instant Receptionist Chat
  // -------------------------------------------------------------------------

  function scrollChat() {
    const box = $("#chatMessages");
    box.scrollTop = box.scrollHeight;
  }

  function appendMessage(el) {
    $("#chatMessages").appendChild(el);
    scrollChat();
  }

  function addNote(text) {
    const el = document.createElement("p");
    el.className = "msg-note";
    el.textContent = text;
    appendMessage(el);
  }

  function addChatMessage(sender, text, extra = {}) {
    const div = document.createElement("div");
    div.className = `msg ${sender === "user" ? "msg-user" : "msg-bot"} ${extra.emergency ? "msg-emergency" : ""}`;
    const p = document.createElement("div");
    p.textContent = sender === "user" ? text : friendly(text);
    div.appendChild(p);

    if (Array.isArray(extra.choices) && extra.choices.length) {
      const row = document.createElement("div");
      row.className = "msg-actions";
      extra.choices.forEach((c) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "chip";
        b.textContent = c;
        b.addEventListener("click", () => sendChat(c));
        row.appendChild(b);
      });
      div.appendChild(row);
    }

    if (Array.isArray(extra.slots) && extra.slots.length) {
      const row = document.createElement("div");
      row.className = "msg-actions";
      extra.slots.forEach((s) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "chip";
        b.textContent = fmtTime(s);
        b.addEventListener("click", () => sendChat(s));
        row.appendChild(b);
      });
      div.appendChild(row);
    }

    if (extra.pending) {
      const row = document.createElement("div");
      row.className = "msg-actions";
      const yes = document.createElement("button");
      yes.type = "button";
      yes.className = "btn btn-primary";
      yes.textContent = "Yes, confirm";
      yes.addEventListener("click", () => sendChat("Yes"));
      const no = document.createElement("button");
      no.type = "button";
      no.className = "btn btn-outline";
      no.textContent = "No, cancel";
      no.addEventListener("click", () => sendChat("No"));
      row.append(yes, no);
      div.appendChild(row);
    }

    if (Array.isArray(extra.appointments) && extra.appointments.length) {
      const list = document.createElement("ul");
      list.className = "msg-appts";
      extra.appointments.forEach((a) => {
        const li = document.createElement("li");
        li.textContent = `${friendly(a.start)}, ${a.doctor} (ID ${a.id})`;
        list.appendChild(li);
      });
      div.appendChild(list);
    }

    appendMessage(div);
  }

  function initChatWelcome() {
    $("#chatMessages").innerHTML = "";
    addChatMessage(
      "bot",
      "Hello, this is CareDesk Clinic. I can book a visit, or find one you already have. What do you need?"
    );
  }

  async function sendChat(text) {
    const msg = String(text || "").trim();
    if (!msg) return;
    addChatMessage("user", msg);
    $("#chatInput").value = "";
    $("#chatSendBtn").disabled = true;
    try {
      const res = await api("/api/chat", {
        method: "POST",
        body: {
          session_id: state.chatSessionId,
          message: msg,
          language: state.language,
        },
      });
      if (res.language) setLanguage(res.language);
      addChatMessage("bot", res.reply, res);
      if (res.emergency) {
        showEmergencyBanner(res.reply);
      }
      if (res.event) loadNextFree();
      if (res.action_result?.type === "booked") {
        toast("Appointment booked");
      }
    } catch (err) {
      addChatMessage("bot", err.message || "Something went wrong.");
    } finally {
      $("#chatSendBtn").disabled = false;
      $("#chatInput").focus();
    }
  }

  // -------------------------------------------------------------------------
  // Booking View
  // -------------------------------------------------------------------------

  function renderDoctorCards() {
    if (!state.config) return;
    const grid = $("#doctorGrid");
    grid.innerHTML = state.config.doctors
      .map((doc) => {
        const on = state.booking.doctor === doc.name;
        return `
          <button type="button" class="doctor-card ${on ? "selected" : ""}" aria-pressed="${on}" data-doc="${esc(doc.name)}">
            <strong>${esc(doc.name)}</strong>${esc(capital(doc.specialty))}
          </button>`;
      })
      .join("");

    grid.querySelectorAll(".doctor-card").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.booking.doctor = btn.dataset.doc;
        state.booking.time = null;
        renderDoctorCards();
        renderBookingSummary();
        loadBookingSlots();
      });
    });
  }

  function renderDays() {
    $("#bookDate").value = state.booking.day;
    $("#bookDate").min = dateWithOffset(0);
    $("#dayStrip").innerHTML = Array.from({ length: 7 }, (_, n) => {
      const day = dateWithOffset(n);
      const [weekday, date, month] = fmtDay(day, true).split(" ").map((w) => w.slice(0, 3));
      const closed = new Date(`${day}T12:00:00Z`).getUTCDay() === 0;
      const on = state.booking.day === day;
      return `
        <button type="button" class="day-btn ${on ? "selected" : ""}" aria-pressed="${on}" data-day="${day}" ${closed ? "disabled" : ""}>
          ${n === 0 ? "Today" : esc(weekday)}<strong>${esc(date)}</strong>${closed ? "Closed" : esc(month)}
        </button>`;
    }).join("");
  }

  function pickDay(day) {
    if (!day) return;
    state.booking.day = day;
    state.booking.time = null;
    renderDays();
    renderBookingSummary();
    loadBookingSlots();
  }

  async function loadBookingSlots() {
    const { doctor, day } = state.booking;
    if (!doctor || !day) return;
    const box = $("#slotContainer");
    box.innerHTML = `<p class="empty">Loading times…</p>`;
    try {
      const data = await api(
        `/api/slots?doctor=${encodeURIComponent(doctor)}&day=${encodeURIComponent(day)}`
      );
      if (doctor !== state.booking.doctor || day !== state.booking.day) return; // already moved on
      if (data.closed) {
        box.innerHTML = `<p class="empty">The clinic is closed on Sundays. Please choose another day.</p>`;
        state.booking.time = null;
        renderBookingSummary();
        return;
      }

      const morning = data.slots.filter((s) => s.session === "morning");
      const evening = data.slots.filter((s) => s.session === "evening");

      const groupHtml = (title, items) => `
        <div>
          <h3>${title}</h3>
          <div class="slot-grid">
            ${items
              .map((s) => {
                const sel = state.booking.time === s.time && s.status === "free" ? "selected" : "";
                const disabled = s.status !== "free" ? "disabled" : "";
                const label =
                  s.status === "booked" ? "Booked" : s.status === "past" ? "Passed" : "Available";
                return `<button type="button" class="slot-btn ${sel}" data-time="${esc(s.time)}" aria-label="${esc(fmtTime(s.time))}, ${label}" ${disabled}>${esc(fmtTime(s.time))}</button>`;
              })
              .join("")}
          </div>
        </div>`;

      box.innerHTML =
        (data.free_slots.length ? "" : `<p>Nothing is free this day. Please try another.</p>`) +
        groupHtml("Morning", morning) +
        groupHtml("Evening", evening);

      box.querySelectorAll(".slot-btn:not(:disabled)").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.booking.time = btn.dataset.time;
          box.querySelectorAll(".slot-btn").forEach((x) => x.classList.remove("selected"));
          btn.classList.add("selected");
          $("#bookError").classList.add("hidden");
          renderBookingSummary();
        });
      });
    } catch (err) {
      box.innerHTML = `<p class="empty">${esc(err.message)}</p>`;
    }
  }

  function renderBookingSummary() {
    const { doctor, day, time } = state.booking;
    const doc = state.config?.doctors.find((d) => d.name === doctor);
    if (time) {
      // Starting on another booking, so the last receipt has done its job.
      $("#bookingReceipt").classList.add("hidden");
      $("#summaryRows").classList.remove("hidden");
    }
    $("#sumWhen").textContent = !day
      ? "Choose a time"
      : `${relativeDay(day)}, ${time ? fmtTime(time) : "choose a time"}`;
    $("#sumDoctor").textContent = doc ? `${doc.name}, ${doc.specialty}` : "";
    $("#sumPatient").textContent = [$("#bookName").value.trim(), $("#bookPhone").value.trim()]
      .filter(Boolean)
      .join(", ");
  }

  function handleBookingReview(e) {
    e.preventDefault();
    const errEl = $("#bookError");
    errEl.classList.add("hidden");

    const name = $("#bookName").value.trim();
    const phone = cleanDigits($("#bookPhone").value);

    if (!state.booking.doctor) return showFormErr(errEl, "Please choose a doctor.");
    if (!state.booking.day) return showFormErr(errEl, "Please choose a date.");
    if (!state.booking.time) return showFormErr(errEl, "Please select an available time slot.");
    if (!name) return showFormErr(errEl, "Please enter the patient's full name.");
    if (phone.length !== 10) return showFormErr(errEl, "A 10-digit phone number is required.");

    $("#confirmModalBody").innerHTML = `
      <div class="readback">
        <strong>${esc(relativeDay(state.booking.day))} at ${esc(fmtTime(state.booking.time))}</strong>
        <span>${esc(state.booking.doctor)}, for ${esc(name)}</span>
        <span class="digits">${esc(phone.replace(/(\d{5})(\d{5})/, "$1 $2"))}</span>
      </div>`;
    openModal("confirmModal");
  }

  async function submitConfirmedBooking() {
    const btn = $("#confirmModalProceed");
    btn.disabled = true;
    try {
      const result = await api("/api/appointments", {
        method: "POST",
        body: {
          doctor: state.booking.doctor,
          day: state.booking.day,
          time: state.booking.time,
          name: $("#bookName").value.trim(),
          phone: $("#bookPhone").value.trim(),
          source: "website",
        },
      });
      closeModal("confirmModal");
      $("#summaryRows").classList.add("hidden");
      $("#receiptWhen").textContent = `${relativeDay(result.day)}, ${fmtTime(result.time)}`;
      $("#receiptText").textContent = `${result.doctor}, for ${result.name}. Appointment ID ${result.id}.`;
      $("#bookingReceipt").classList.remove("hidden");
      $("#bookingReceipt").focus();
      $("#bookingReceipt").scrollIntoView({ block: "center" });
      state.booking.time = null;
      loadBookingSlots();
      renderBookingSummary();
    } catch (err) {
      closeModal("confirmModal");
      showFormErr($("#bookError"), friendly(err.message));
      loadBookingSlots();
    } finally {
      btn.disabled = false;
    }
  }

  function showFormErr(el, msg) {
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  // -------------------------------------------------------------------------
  // Lookup View (My Appointments)
  // -------------------------------------------------------------------------

  async function handleLookup(e) {
    if (e) e.preventDefault();
    const errEl = $("#lookupError");
    errEl.classList.add("hidden");
    const phone = $("#lookupPhone").value.trim();
    if (!phone) return;
    try {
      const data = await api(`/api/appointments/find?phone=${encodeURIComponent(phone)}`);
      const container = $("#lookupResults");
      if (!data.appointments.length) {
        container.innerHTML = `<p class="empty">No upcoming visits for ${esc(data.phone)}.</p>`;
        return;
      }
      container.innerHTML = data.appointments
        .map(
          (a) => `
          <article class="visit">
            <p class="visit-when">${esc(relativeDay(a.day))}<span>${esc(fmtTime(a.time))}</span></p>
            <div>
              <h3>${esc(a.doctor)}, ${esc(a.specialty)}</h3>
              <p>For ${esc(a.name)}. ID ${esc(a.id)}</p>
            </div>
            <div class="actions">${actionButtons(a, data.phone)}</div>
          </article>`
        )
        .join("");
      bindApptActionButtons(container);
    } catch (err) {
      showFormErr(errEl, err.message);
    }
  }

  function actionButtons(a, phone) {
    const item = esc(JSON.stringify({ id: a.id, doctor: a.doctor, day: a.day, time: a.time, name: a.name, phone }));
    return `
      <button class="btn btn-ghost" data-reschedule='${item}' aria-label="Move ${esc(a.name)}'s appointment">Move</button>
      <button class="btn btn-danger-text" data-cancel='${item}' aria-label="Cancel ${esc(a.name)}'s appointment">Cancel</button>`;
  }

  function bindApptActionButtons(root) {
    root.querySelectorAll("[data-reschedule]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const item = JSON.parse(btn.dataset.reschedule);
        openRescheduleModal(item);
      });
    });
    root.querySelectorAll("[data-cancel]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const item = JSON.parse(btn.dataset.cancel);
        openCancelModal(item);
      });
    });
  }

  // -------------------------------------------------------------------------
  // Staff Schedule View
  // -------------------------------------------------------------------------

  async function loadSchedule() {
    const mode = $("#scheduleMode").value;
    const params = new URLSearchParams();
    if (mode === "upcoming") params.set("upcoming", "1");
    if (mode === "day") params.set("day", $("#scheduleDay").value || dateWithOffset(0));
    if (state.scheduleDoctor) params.set("doctor", state.scheduleDoctor);
    try {
      const data = await api(`/api/appointments/schedule?${params.toString()}`);
      state.scheduleItems = data.appointments;
      renderScheduleTable();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function renderScheduleTable() {
    const q = $("#scheduleSearch").value.trim().toLowerCase();
    const mask = $("#maskPhonesToggle").checked;
    const rows = state.scheduleItems.filter((item) => {
      if (!q) return true;
      return (
        item.name.toLowerCase().includes(q) ||
        item.phone.includes(q) ||
        item.doctor.toLowerCase().includes(q) ||
        String(item.id) === q
      );
    });

    const tbody = $("#scheduleTbody");
    if (!rows.length) {
      tbody.innerHTML = `<tr class="day-row"><td colspan="6" class="empty">No appointments match.</td></tr>`;
      return;
    }

    let lastDay = "";
    tbody.innerHTML = rows
      .map((a) => {
        const heading =
          a.day === lastDay
            ? ""
            : `<tr class="day-row"><td colspan="6">${esc(relativeDay(a.day))}${a.is_upcoming || a.day === dateWithOffset(0) ? "" : ` ${esc(a.day.slice(0, 4))}`}</td></tr>`;
        lastDay = a.day;
        return `${heading}
        <tr class="${a.is_upcoming ? "" : "is-past"}">
          <td><strong>${esc(fmtTime(a.time))}</strong></td>
          <td>${esc(a.name)}</td>
          <td>${esc(a.doctor)}</td>
          <td>${esc(mask ? a.phone_masked.replace(/\*+/, "•••••• ") : a.phone)}</td>
          <td>#${esc(a.id)}</td>
          <td>${a.is_upcoming ? `<div class="actions">${actionButtons(a, a.phone)}</div>` : ""}</td>
        </tr>`;
      })
      .join("");
    bindApptActionButtons(tbody);
  }

  // -------------------------------------------------------------------------
  // Analytics View
  // -------------------------------------------------------------------------

  function cameFrom(call) {
    if (call.startsWith("webchat-")) return "Typed chat";
    if (call.startsWith("website-")) return "Booking form";
    return "Voice call";
  }

  async function loadAnalytics() {
    try {
      const data = await api("/api/analytics");
      state.analyticsData = data;
      $("#anCalls").textContent = data.total_calls;
      $("#anEmergencies").textContent = data.events.emergency || 0;
      $("#anHandoffs").textContent = data.events.handoff_requested || 0;
      $("#anHandoffFails").textContent = data.events.handoff_failed || 0;

      const entries = Object.entries(data.events);
      const maxVal = Math.max(1, ...entries.map(([, n]) => n));
      const bars = $("#eventBars");
      if (!entries.length) {
        bars.innerHTML = `<p class="empty">No activity recorded yet.</p>`;
      } else {
        bars.innerHTML = entries
          .map(([ev, n]) => {
            const pct = Math.round((n / maxVal) * 100);
            return `
              <div class="bar-row">
                <span>${esc(eventLabel(ev))}</span>
                <div><div class="bar-fill ${ALERTS.includes(ev) ? "alert" : ""}" style="width:${pct}%"></div></div>
                <strong>${n}</strong>
              </div>`;
          })
          .join("");
      }

      renderAnalyticsTable();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function renderAnalyticsTable() {
    const filter = $("#eventTypeFilter").value;
    const rows = (state.analyticsData?.recent || []).filter(
      (r) => !filter || r.event === filter
    );
    const tbody = $("#analyticsTbody");
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="3" class="empty">No activity matches.</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((r) => {
        const [day, time] = (r.ts_ist || "").split(" ");
        return `
          <tr>
            <td>${day ? `${esc(fmtDay(day, true).replace(/^\w+ /, ""))}, ${esc(fmtTime(time))}` : "Unknown"}</td>
            <td title="${esc(r.call)}">${esc(cameFrom(r.call))}</td>
            <td class="${ALERTS.includes(r.event) ? "event-alert" : ""}">${esc(eventLabel(r.event))}</td>
          </tr>`;
      })
      .join("");
  }

  async function handleEmergencyTest(e) {
    e.preventDefault();
    const text = $("#emergencyTestInput").value.trim();
    if (!text) return;
    const res = await api("/api/emergency-check", {
      method: "POST",
      body: { text },
    });
    const out = $("#emergencyTestResult");
    out.classList.remove("hidden", "safe", "alert");
    if (res.is_emergency) {
      out.classList.add("alert");
      out.textContent = `Emergency: matched "${res.matched}". The caller is told to call ${res.emergency_number}.`;
    } else {
      out.classList.add("safe");
      out.textContent = "Not an emergency. It is handled as a normal request.";
    }
  }

  // -------------------------------------------------------------------------
  // Modals (Confirm, Reschedule, Cancel)
  // -------------------------------------------------------------------------

  let returnFocus = null;

  function openModal(id) {
    returnFocus = document.activeElement;
    $(`#${id}`).classList.remove("hidden");
    $(`#${id} [data-close]`).focus();
  }

  function closeModal(id) {
    $(`#${id}`).classList.add("hidden");
    returnFocus?.focus();
  }

  function modalKeys(e) {
    const open = $(".modal-backdrop:not(.hidden)");
    if (!open) return;
    if (e.key === "Escape") closeModal(open.id);
    if (e.key !== "Tab") return;
    const items = Array.from(open.querySelectorAll("button:not(:disabled), input"));
    const edge = e.shiftKey ? items[0] : items[items.length - 1];
    if (document.activeElement === edge) {
      e.preventDefault();
      (e.shiftKey ? items[items.length - 1] : items[0]).focus();
    }
  }

  async function openRescheduleModal(item) {
    state.rescheduleTarget = item;
    state.rescheduleTime = null;
    $("#rescheduleInfo").textContent = `${item.name} with ${item.doctor}, now ${onDay(item.day)} at ${fmtTime(item.time)}.`;
    $("#rescheduleDate").value = item.day;
    $("#rescheduleDate").min = dateWithOffset(0);
    $("#rescheduleError").classList.add("hidden");
    $("#rescheduleSaveBtn").disabled = true;
    openModal("rescheduleModal");
    await loadRescheduleSlots();
  }

  async function loadRescheduleSlots() {
    const item = state.rescheduleTarget;
    if (!item) return;
    const day = $("#rescheduleDate").value;
    const box = $("#rescheduleSlots");
    box.innerHTML = `<span class="note">Loading…</span>`;
    state.rescheduleTime = null;
    $("#rescheduleSaveBtn").disabled = true;
    try {
      const data = await api(
        `/api/slots?doctor=${encodeURIComponent(item.doctor)}&day=${encodeURIComponent(day)}`
      );
      if (data.closed || !data.free_slots.length) {
        box.innerHTML = `<span class="note">${data.closed ? "Closed on Sundays." : "No free slots on this day."}</span>`;
        return;
      }
      box.innerHTML = data.free_slots
        .map((t) => `<button type="button" class="slot-btn" data-rt="${esc(t)}">${esc(fmtTime(t))}</button>`)
        .join("");
      box.querySelectorAll(".slot-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.rescheduleTime = btn.dataset.rt;
          box.querySelectorAll(".slot-btn").forEach((b) => b.classList.remove("selected"));
          btn.classList.add("selected");
          $("#rescheduleSaveBtn").disabled = false;
        });
      });
    } catch (err) {
      box.innerHTML = `<span class="note">${esc(err.message)}</span>`;
    }
  }

  async function saveReschedule() {
    const item = state.rescheduleTarget;
    const day = $("#rescheduleDate").value;
    const time = state.rescheduleTime;
    if (!item || !day || !time) return;
    const btn = $("#rescheduleSaveBtn");
    btn.disabled = true;
    try {
      await api(`/api/appointments/${item.id}/reschedule`, {
        method: "PATCH",
        body: { phone: item.phone, day, time },
      });
      closeModal("rescheduleModal");
      toast(`Moved to ${onDay(day)}, ${fmtTime(time)}`);
      refreshStats();
      if ($("#view-lookup").classList.contains("active")) handleLookup();
      if ($("#view-schedule").classList.contains("active")) loadSchedule();
    } catch (err) {
      showFormErr($("#rescheduleError"), err.message);
      btn.disabled = false;
    }
  }

  function openCancelModal(item) {
    state.cancelTarget = item;
    $("#cancelModalText").textContent = `${item.name} with ${item.doctor}, ${onDay(item.day)} at ${fmtTime(item.time)}. The time will be offered to someone else.`;
    $("#cancelError").classList.add("hidden");
    openModal("cancelModal");
  }

  async function confirmCancel() {
    const item = state.cancelTarget;
    if (!item) return;
    const btn = $("#cancelConfirmBtn");
    btn.disabled = true;
    try {
      await api(`/api/appointments/${item.id}?phone=${encodeURIComponent(item.phone)}`, {
        method: "DELETE",
      });
      closeModal("cancelModal");
      toast("Appointment cancelled");
      refreshStats();
      if ($("#view-lookup").classList.contains("active")) handleLookup();
      if ($("#view-schedule").classList.contains("active")) loadSchedule();
    } catch (err) {
      showFormErr($("#cancelError"), err.message);
    } finally {
      btn.disabled = false;
    }
  }

  // -------------------------------------------------------------------------
  // Event Wiring
  // -------------------------------------------------------------------------

  function bindEvents() {
    $$(".nav-item").forEach((btn) =>
      btn.addEventListener("click", () => switchView(btn.dataset.view))
    );
    $$(".lang-btn").forEach((btn) =>
      btn.addEventListener("click", () => setLanguage(btn.dataset.lang))
    );
    $("#dismissEmergency").addEventListener("click", () =>
      $("#emergencyBanner").classList.add("hidden")
    );

    // Voice controls
    $("#startVoiceBtn").addEventListener("click", startVoiceCall);
    $("#muteVoiceBtn").addEventListener("click", toggleMute);
    $("#endVoiceBtn").addEventListener("click", endCall);
    $("#nextFree").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-time]");
      if (!btn) return;
      state.booking = { doctor: btn.dataset.doc, day: btn.dataset.day, time: btn.dataset.time };
      renderDoctorCards();
      switchView("book");
    });

    // Chat
    $("#chatForm").addEventListener("submit", (e) => {
      e.preventDefault();
      sendChat($("#chatInput").value);
    });
    $$("#chatChips .chip").forEach((chip) =>
      chip.addEventListener("click", () => sendChat(chip.dataset.prompt))
    );
    $("#resetChatBtn").addEventListener("click", () => {
      state.chatSessionId = "web-" + Math.random().toString(36).slice(2, 10);
      initChatWelcome();
    });

    // Booking
    $("#bookDate").addEventListener("change", (e) => pickDay(e.target.value));
    $("#dayStrip").addEventListener("click", (e) => pickDay(e.target.closest("[data-day]")?.dataset.day));
    $("#bookName").addEventListener("input", renderBookingSummary);
    $("#bookPhone").addEventListener("input", renderBookingSummary);
    $("#bookForm").addEventListener("submit", handleBookingReview);
    $("#confirmModalProceed").addEventListener("click", submitConfirmedBooking);
    $("#receiptAnotherBtn").addEventListener("click", () => {
      $("#bookingReceipt").classList.add("hidden");
      $("#summaryRows").classList.remove("hidden");
      $("#bookName").value = "";
      $("#bookPhone").value = "";
      renderBookingSummary();
    });

    // Lookup
    $("#lookupForm").addEventListener("submit", handleLookup);

    // Schedule
    $("#scheduleMode").addEventListener("change", (e) => {
      $("#scheduleDay").classList.toggle("hidden", e.target.value !== "day");
      loadSchedule();
    });
    $("#scheduleDay").addEventListener("change", loadSchedule);
    $$("#scheduleDoctorFilter .pill").forEach((pill) =>
      pill.addEventListener("click", () => {
        state.scheduleDoctor = pill.dataset.doc;
        $$("#scheduleDoctorFilter .pill").forEach((p) => {
          p.classList.toggle("active", p === pill);
          p.setAttribute("aria-pressed", p === pill);
        });
        loadSchedule();
      })
    );
    $("#scheduleSearch").addEventListener("input", renderScheduleTable);
    $("#maskPhonesToggle").addEventListener("change", renderScheduleTable);
    $("#refreshScheduleBtn").addEventListener("click", () => {
      loadSchedule();
      refreshStats();
    });

    // Analytics
    $("#refreshAnalyticsBtn").addEventListener("click", loadAnalytics);
    $("#eventTypeFilter").insertAdjacentHTML(
      "beforeend",
      Object.entries(EVENT_LABELS).map(([id, label]) => `<option value="${id}">${label}</option>`).join("")
    );
    $("#eventTypeFilter").addEventListener("change", renderAnalyticsTable);
    $("#emergencyTestForm").addEventListener("submit", handleEmergencyTest);

    // Modals
    $$("[data-close]").forEach((btn) =>
      btn.addEventListener("click", () => closeModal(btn.dataset.close))
    );
    $$(".modal-backdrop").forEach((bg) =>
      bg.addEventListener("click", (e) => {
        if (e.target === bg) closeModal(bg.id);
      })
    );
    document.addEventListener("keydown", modalKeys);
    $("#rescheduleDate").addEventListener("change", loadRescheduleSlots);
    $("#rescheduleSaveBtn").addEventListener("click", saveReschedule);
    $("#cancelConfirmBtn").addEventListener("click", confirmCancel);
  }

  // -------------------------------------------------------------------------
  // Boot
  // -------------------------------------------------------------------------

  async function boot() {
    buildWave();
    bindEvents();
    initChatWelcome();
    updateClock();
    setInterval(updateClock, 1000);
    try {
      await loadConfig();
      await loadNextFree();
    } catch (err) {
      toast("Unable to reach the clinic service. Please refresh.", "error");
      console.error(err);
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
