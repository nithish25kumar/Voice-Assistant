(() => {
  "use strict";

  const PAGE_META = {
    desk: {
      title: "Reception Desk",
      subtitle: "Talk by voice or chat — directly linked to clinic.db, LiveKit, and Sarvam speech",
    },
    book: {
      title: "Book Appointment",
      subtitle: "Choose a doctor, pick a live IST slot, and confirm with digit-by-digit read-back",
    },
    lookup: {
      title: "My Appointments",
      subtitle: "Find, reschedule, or cancel upcoming appointments by phone number",
    },
    schedule: {
      title: "Staff Schedule",
      subtitle: "Real-time appointment list read directly from clinic.db",
    },
    analytics: {
      title: "Calls & Safety",
      subtitle: "Live call log analytics and emergency escalation rules from receptionist_features.py",
    },
  };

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
    lkMuted: false,
    lkTimerId: null,
    lkSeconds: 0,
    lkAudioEls: [],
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

  function spacedDigits(phone) {
    const d = cleanDigits(phone);
    return d ? d.split("").join(" ") : "—";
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

  function nextMondayDate() {
    const todayStr = dateWithOffset(0);
    const d = new Date(todayStr + "T12:00:00Z");
    const wd = (d.getUTCDay() + 6) % 7; // Mon=0..Sun=6
    const add = 7 - wd;
    return dateWithOffset(add);
  }

  // -------------------------------------------------------------------------
  // Navigation & Clock
  // -------------------------------------------------------------------------

  function switchView(viewName) {
    if (!PAGE_META[viewName]) return;
    $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === viewName));
    $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${viewName}`));
    $("#pageTitle").textContent = PAGE_META[viewName].title;
    $("#pageSubtitle").textContent = PAGE_META[viewName].subtitle;
    closeMobileSidebar();

    if (viewName === "book") {
      if (!state.booking.day) {
        state.booking.day = state.config?.today || dateWithOffset(0);
        $("#bookDate").value = state.booking.day;
      }
      renderBookingSummary();
      if (state.booking.doctor && state.booking.day) loadBookingSlots();
    } else if (viewName === "schedule") {
      loadSchedule();
    } else if (viewName === "analytics") {
      loadAnalytics();
    } else if (viewName === "desk") {
      refreshDeskStats();
    }
  }

  function closeMobileSidebar() {
    $("#sidebar").classList.remove("open");
    $("#sidebarBackdrop").classList.remove("open");
  }

  function updateClock() {
    const fmt = new Intl.DateTimeFormat("en-GB", {
      timeZone: "Asia/Kolkata",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    });
    $("#clockIst").textContent = `${fmt.format(new Date())} IST`;
  }

  // -------------------------------------------------------------------------
  // Config & Stats
  // -------------------------------------------------------------------------

  async function loadConfig() {
    const cfg = await api("/api/config");
    state.config = cfg;

    $("#openDot").className = `dot ${cfg.is_open ? "open" : "closed"}`;
    $("#openText").textContent = cfg.status_label;
    $("#sidebarEmergencyNum").textContent = cfg.emergency_number;
    $("#anEmergencyNum").textContent = `Escalation: ${cfg.emergency_number}`;

    const { livekit_configured, sarvam_configured, sip_configured } = cfg.integrations;
    $("#statVoiceStatus").textContent = livekit_configured ? "Configured" : "Setup needed";
    $("#statVoiceMeta").textContent = sarvam_configured
      ? "LiveKit + Sarvam ready"
      : "Add SARVAM_API_KEY in .env";

    $("#integrationPills").innerHTML = [
      pillHtml("LiveKit", livekit_configured),
      pillHtml("Sarvam Speech", sarvam_configured),
      pillHtml("SIP Transfer", sip_configured),
    ].join("");

    $("#safetyIntegrationList").innerHTML = [
      `<div class="integration-item"><span>Emergency Number</span><strong>${esc(cfg.emergency_number)}</strong></div>`,
      `<div class="integration-item"><span>LiveKit Cloud</span>${pillHtml(livekit_configured ? "Ready" : "Missing", livekit_configured)}</div>`,
      `<div class="integration-item"><span>Sarvam AI (EN / தமிழ்)</span>${pillHtml(sarvam_configured ? "Ready" : "Missing", sarvam_configured)}</div>`,
      `<div class="integration-item"><span>SIP Staff Transfer</span>${pillHtml(sip_configured ? "Ready" : "Not set", sip_configured)}</div>`,
    ].join("");

    renderDoctorCards();
    if (!state.booking.day) {
      state.booking.day = cfg.today;
      $("#bookDate").value = cfg.today;
      $("#scheduleDay").value = cfg.today;
    }
    if (!state.booking.doctor && cfg.doctors.length) {
      state.booking.doctor = cfg.doctors[0].name;
      renderDoctorCards();
    }
  }

  function pillHtml(label, ok) {
    return `<span class="badge ${ok ? "badge-green" : "badge-amber"}">${esc(label)}</span>`;
  }

  async function refreshDeskStats() {
    try {
      const data = await api("/api/analytics");
      state.analyticsData = data;
      $("#statTodayAppts").textContent = data.today_appointments;
      $("#statUpcomingMeta").textContent = `${data.upcoming_appointments} upcoming total`;
      $("#statFreeSlots").textContent = data.free_slots_today;
      $("#statTotalSlotsMeta").textContent =
        data.total_slots_today > 0
          ? `of ${data.total_slots_today} slots today`
          : "Closed today (Sunday)";
      $("#statTotalCalls").textContent = data.total_calls;
    } catch (err) {
      console.error("Failed to load stats:", err);
    }
  }

  // -------------------------------------------------------------------------
  // Language Switch
  // -------------------------------------------------------------------------

  function setLanguage(lang) {
    state.language = lang;
    $$(".lang-btn").forEach((b) => b.classList.toggle("active", b.dataset.lang === lang));
    $("#chatInput").placeholder =
      lang === "tamil"
        ? "செய்தி தட்டச்சு செய்க… எ.கா. 'நாளை பல் மருத்துவர் முன்பதிவு'"
        : "Type a message… e.g. 'Book Dr. Priya tomorrow at 10:00'";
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

  function setVoiceUI(mode, message) {
    const badge = $("#voiceStateBadge");
    const orb = $("#voiceOrbWrap");
    orb.classList.remove("live", "connecting");

    if (mode === "idle") {
      badge.className = "badge badge-neutral";
      badge.textContent = "Ready";
      $("#startVoiceBtn").classList.remove("hidden");
      $("#muteVoiceBtn").classList.add("hidden");
      $("#endVoiceBtn").classList.add("hidden");
      $("#voiceTimer").classList.add("hidden");
      $("#voiceRoomInfo").classList.add("hidden");
    } else if (mode === "connecting") {
      badge.className = "badge badge-amber";
      badge.textContent = "Connecting";
      orb.classList.add("connecting");
      $("#startVoiceBtn").classList.add("hidden");
      $("#muteVoiceBtn").classList.add("hidden");
      $("#endVoiceBtn").classList.remove("hidden");
      $("#voiceTimer").classList.add("hidden");
    } else if (mode === "live") {
      badge.className = "badge badge-green";
      badge.textContent = "Live";
      orb.classList.add("live");
      $("#startVoiceBtn").classList.add("hidden");
      $("#muteVoiceBtn").classList.remove("hidden");
      $("#endVoiceBtn").classList.remove("hidden");
      $("#voiceTimer").classList.remove("hidden");
      $("#voiceRoomInfo").classList.remove("hidden");
    } else if (mode === "error") {
      badge.className = "badge badge-red";
      badge.textContent = "Error";
      $("#startVoiceBtn").classList.remove("hidden");
      $("#muteVoiceBtn").classList.add("hidden");
      $("#endVoiceBtn").classList.add("hidden");
    }
    if (message) $("#voiceStatusText").textContent = message;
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
        "LiveKit browser SDK failed to load. Check internet connection or use Instant Chat on the right."
      );
      return;
    }

    setVoiceUI("connecting", "Requesting secure LiveKit room token…");
    try {
      const callerName = $("#callerNameInput").value.trim() || "Website Visitor";
      const tokenData = await api("/api/livekit/token", {
        method: "POST",
        body: { name: callerName, language: state.language },
      });

      const LK = window.LivekitClient;
      const room = new LK.Room({ adaptiveStream: true, dynacast: true });
      state.lkRoom = room;
      state.lkMuted = false;
      $("#muteVoiceBtn").textContent = "Mute";

      room.on(LK.RoomEvent.TrackSubscribed, (track) => {
        if (track.kind === "audio") {
          const el = track.attach();
          el.autoplay = true;
          document.body.appendChild(el);
          state.lkAudioEls.push(el);
          $("#voiceAgentStatus").textContent = "Connected & speaking";
        }
      });

      room.on(LK.RoomEvent.ParticipantConnected, (p) => {
        if (p.identity.startsWith("agent") || p.isAgent) {
          $("#voiceAgentStatus").textContent = "Receptionist joined";
        }
      });

      room.on(LK.RoomEvent.Disconnected, () => {
        cleanupVoice();
        setVoiceUI("idle", "Call ended. Click below to start another voice call.");
        refreshDeskStats();
      });

      await room.connect(tokenData.url, tokenData.token);
      await room.localParticipant.setMicrophoneEnabled(true);

      $("#voiceRoomName").textContent = tokenData.room;
      const hasRemote = room.remoteParticipants.size > 0;
      $("#voiceAgentStatus").textContent = hasRemote
        ? "Receptionist joined"
        : "Waiting for agent.py dev…";

      setVoiceUI("live", "Microphone live — say hello in English or Tamil.");
      startTimer();
      toast("Connected to LiveKit room", "success");
    } catch (err) {
      cleanupVoice();
      setVoiceUI("error", err.message || "Could not start voice call.");
      toast(err.message || "Voice connection failed", "error");
    }
  }

  function cleanupVoice() {
    stopTimer();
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

  async function toggleMute() {
    if (!state.lkRoom) return;
    state.lkMuted = !state.lkMuted;
    await state.lkRoom.localParticipant.setMicrophoneEnabled(!state.lkMuted);
    $("#muteVoiceBtn").textContent = state.lkMuted ? "Unmute" : "Mute";
    $("#voiceStatusText").textContent = state.lkMuted
      ? "Microphone muted."
      : "Microphone live — say hello in English or Tamil.";
  }

  // -------------------------------------------------------------------------
  // Instant Receptionist Chat
  // -------------------------------------------------------------------------

  function addChatMessage(sender, text, extra = {}) {
    const box = $("#chatMessages");
    const div = document.createElement("div");
    div.className = `msg ${sender === "user" ? "msg-user" : "msg-bot"} ${extra.emergency ? "msg-emergency" : ""}`;
    const p = document.createElement("div");
    p.textContent = text;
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
        b.textContent = s;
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
      yes.className = "btn btn-primary btn-xs";
      yes.textContent = "Yes, confirm";
      yes.addEventListener("click", () => sendChat("Yes"));
      const no = document.createElement("button");
      no.type = "button";
      no.className = "btn btn-outline btn-xs";
      no.textContent = "No, cancel";
      no.addEventListener("click", () => sendChat("No"));
      row.append(yes, no);
      div.appendChild(row);
    }

    if (Array.isArray(extra.appointments) && extra.appointments.length) {
      const list = document.createElement("div");
      list.className = "msg-appt-list";
      extra.appointments.forEach((a) => {
        const card = document.createElement("div");
        card.className = "msg-appt-card";
        card.innerHTML = `<strong>#${esc(a.id)} · ${esc(a.doctor)}</strong><span class="tabular">${esc(a.start)}</span>`;
        list.appendChild(card);
      });
      div.appendChild(list);
    }

    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
  }

  function initChatWelcome() {
    $("#chatMessages").innerHTML = "";
    addChatMessage(
      "bot",
      "Welcome to CareDesk Clinic! Would you like to continue in English or தமிழ்? I can book, check, or manage appointments directly in clinic.db."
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
      if (res.event) {
        refreshDeskStats();
      }
      if (res.action_result?.type === "booked") {
        toast(`Booked appointment #${res.action_result.id}`, "success");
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
        const initials = doc.name
          .replace(/^Dr\.\s*/i, "")
          .slice(0, 2)
          .toUpperCase();
        const selected = state.booking.doctor === doc.name ? "selected" : "";
        return `
          <button type="button" class="doctor-card ${selected}" data-doc="${esc(doc.name)}">
            <div class="doc-avatar">${esc(initials)}</div>
            <div class="doc-info">
              <strong>${esc(doc.name)}</strong>
              <span>${esc(doc.specialty)}</span>
            </div>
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

  async function loadBookingSlots() {
    const { doctor, day } = state.booking;
    if (!doctor || !day) return;
    const box = $("#slotContainer");
    box.innerHTML = `<div class="empty-inline">Loading live slots…</div>`;
    try {
      const data = await api(
        `/api/slots?doctor=${encodeURIComponent(doctor)}&day=${encodeURIComponent(day)}`
      );
      if (data.closed) {
        box.innerHTML = `<div class="empty-inline"><strong>Closed on Sundays.</strong> Please choose Monday to Saturday.</div>`;
        state.booking.time = null;
        renderBookingSummary();
        return;
      }

      const morning = data.slots.filter((s) => s.session === "morning");
      const evening = data.slots.filter((s) => s.session === "evening");

      const groupHtml = (title, items) => `
        <div>
          <div class="slot-group-label">${title}</div>
          <div class="slot-grid">
            ${items
              .map((s) => {
                const sel = state.booking.time === s.time && s.status === "free" ? "selected" : "";
                const disabled = s.status !== "free" ? "disabled" : "";
                const label =
                  s.status === "booked" ? "Booked" : s.status === "past" ? "Passed" : "Available";
                return `<button type="button" class="slot-btn ${sel}" data-time="${esc(s.time)}" title="${label}" ${disabled}>${esc(s.time)}</button>`;
              })
              .join("")}
          </div>
        </div>`;

      box.innerHTML =
        groupHtml("Morning session · 10:00–13:00", morning) +
        groupHtml("Evening session · 16:00–19:00", evening) +
        `<div class="slot-legend"><span>${data.free_slots.length} open slot(s)</span><span>Struck-through slots are booked or passed</span></div>`;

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
      box.innerHTML = `<div class="empty-inline">${esc(err.message)}</div>`;
    }
  }

  function renderBookingSummary() {
    const doc = state.config?.doctors.find((d) => d.name === state.booking.doctor);
    $("#sumDoctor").textContent = state.booking.doctor || "Not selected";
    $("#sumSpecialty").textContent = doc ? doc.specialty : "—";
    $("#sumDate").textContent = state.booking.day || "—";
    $("#sumTime").textContent = state.booking.time || "Not selected";
    $("#sumName").textContent = $("#bookName").value.trim() || "—";
    const digits = cleanDigits($("#bookPhone").value);
    $("#sumPhone").textContent = digits.length === 10 ? digits : $("#bookPhone").value.trim() || "—";
  }

  function handleBookingReview(e) {
    e.preventDefault();
    const errEl = $("#bookError");
    errEl.classList.add("hidden");
    $("#bookingReceipt").classList.add("hidden");

    const name = $("#bookName").value.trim();
    const phone = cleanDigits($("#bookPhone").value);

    if (!state.booking.doctor) return showFormErr(errEl, "Please choose a doctor.");
    if (!state.booking.day) return showFormErr(errEl, "Please choose a date.");
    if (!state.booking.time) return showFormErr(errEl, "Please select an available time slot.");
    if (!name) return showFormErr(errEl, "Please enter the patient's full name.");
    if (phone.length !== 10) return showFormErr(errEl, "A 10-digit phone number is required.");

    $("#confirmModalBody").innerHTML = `
      <p class="modal-subtitle">Please verify these details (including the phone number digit by digit) before saving:</p>
      <div class="readback-box">
        <div><strong>Doctor:</strong> ${esc(state.booking.doctor)}</div>
        <div><strong>Date &amp; Time:</strong> <span class="tabular">${esc(state.booking.day)} at ${esc(state.booking.time)} IST</span></div>
        <div><strong>Patient:</strong> ${esc(name)}</div>
        <div><strong>Phone (digit by digit):</strong></div>
        <div class="readback-phone tabular">${esc(spacedDigits(phone))}</div>
      </div>
    `;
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
      $("#bookingReceipt").classList.remove("hidden");
      $("#receiptText").textContent =
        `ID #${result.id} · ${result.doctor} on ${result.day} at ${result.time} for ${result.name}.`;
      toast(`Booked appointment #${result.id}!`, "success");
      state.booking.time = null;
      loadBookingSlots();
      renderBookingSummary();
      refreshDeskStats();
    } catch (err) {
      closeModal("confirmModal");
      showFormErr($("#bookError"), err.message);
      toast(err.message, "error");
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
        container.innerHTML = `<div class="empty-state"><p>No upcoming appointments found for <strong>${esc(data.phone)}</strong>.</p></div>`;
        return;
      }
      container.innerHTML = data.appointments
        .map(
          (a) => `
          <article class="appt-card">
            <div class="appt-card-top">
              <div>
                <h3>${esc(a.doctor)}</h3>
                <span>${esc(a.specialty)}</span>
              </div>
              <span class="badge badge-teal tabular">#${esc(a.id)}</span>
            </div>
            <div class="appt-meta">
              <div><small>Date</small><strong class="tabular">${esc(a.day)}</strong></div>
              <div><small>Time (IST)</small><strong class="tabular">${esc(a.time)}</strong></div>
              <div><small>Patient</small><strong>${esc(a.name)}</strong></div>
              <div><small>Phone</small><strong class="tabular">${esc(data.phone)}</strong></div>
            </div>
            <div class="appt-actions">
              <button class="btn btn-outline btn-sm" data-reschedule='${esc(JSON.stringify({ id: a.id, doctor: a.doctor, day: a.day, time: a.time, name: a.name, phone: data.phone }))}'>Reschedule</button>
              <button class="btn btn-danger-outline btn-sm" data-cancel='${esc(JSON.stringify({ id: a.id, doctor: a.doctor, start: a.start, name: a.name, phone: data.phone }))}'>Cancel</button>
            </div>
          </article>`
        )
        .join("");
      bindApptActionButtons(container);
    } catch (err) {
      showFormErr(errEl, err.message);
    }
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
      tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">No matching appointments found.</td></tr>`;
      return;
    }

    tbody.innerHTML = rows
      .map(
        (a) => `
        <tr>
          <td class="tabular"><strong>#${esc(a.id)}</strong></td>
          <td class="tabular">${esc(a.day)} · <strong>${esc(a.time)}</strong></td>
          <td>${esc(a.doctor)}</td>
          <td>${esc(a.name)}</td>
          <td class="tabular">${esc(mask ? a.phone_masked : a.phone)}</td>
          <td><span class="badge ${a.is_upcoming ? "badge-green" : "badge-neutral"}">${a.is_upcoming ? "Upcoming" : "Past"}</span></td>
          <td class="align-right">
            ${
              a.is_upcoming
                ? `<div class="row-actions">
                    <button class="btn btn-outline btn-xs" data-reschedule='${esc(JSON.stringify({ id: a.id, doctor: a.doctor, day: a.day, time: a.time, name: a.name, phone: a.phone }))}'>Move</button>
                    <button class="btn btn-danger-outline btn-xs" data-cancel='${esc(JSON.stringify({ id: a.id, doctor: a.doctor, start: a.start, name: a.name, phone: a.phone }))}'>Cancel</button>
                  </div>`
                : `<span class="badge badge-neutral">Done</span>`
            }
          </td>
        </tr>`
      )
      .join("");
    bindApptActionButtons(tbody);
  }

  // -------------------------------------------------------------------------
  // Analytics View
  // -------------------------------------------------------------------------

  async function loadAnalytics() {
    try {
      const data = await api("/api/analytics");
      state.analyticsData = data;
      $("#anCalls").textContent = data.total_calls;
      $("#anEvents").textContent = data.total_events;
      $("#anLogFile").textContent = data.log_file;
      $("#anEmergencies").textContent = data.events.emergency || 0;
      const handoffReq = data.events.handoff_requested || 0;
      const handoffFail = data.events.handoff_failed || 0;
      $("#anHandoffs").textContent = handoffReq;
      $("#anHandoffFailMeta").textContent = `${handoffFail} unavailable/failed`;

      const entries = Object.entries(data.events);
      const maxVal = Math.max(1, ...entries.map(([, n]) => n));
      const bars = $("#eventBars");
      if (!entries.length) {
        bars.innerHTML = `<div class="empty-inline">No events recorded in calls.jsonl yet.</div>`;
      } else {
        bars.innerHTML = entries
          .map(([ev, n]) => {
            const pct = Math.round((n / maxVal) * 100);
            const cls =
              ev === "emergency"
                ? "emergency"
                : ev.startsWith("handoff")
                ? "handoff"
                : ev === "booked"
                ? "booked"
                : "";
            return `
              <div class="bar-row">
                <span><code>${esc(ev)}</code></span>
                <div class="bar-track"><div class="bar-fill ${cls}" style="width:${pct}%"></div></div>
                <strong class="tabular">${n}</strong>
              </div>`;
          })
          .join("");
      }

      renderAnalyticsTable();
      refreshDeskStats();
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
      tbody.innerHTML = `<tr><td colspan="3" class="empty-cell">No matching events logged.</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((r) => {
        let cls = "badge-neutral";
        if (r.event === "emergency" || r.event === "handoff_failed") cls = "badge-red";
        else if (r.event === "handoff_requested" || r.event === "cancelled") cls = "badge-amber";
        else if (r.event === "booked") cls = "badge-green";
        else if (r.event === "call_started") cls = "badge-teal";
        return `
          <tr>
            <td class="tabular">${esc(r.ts_ist || "—")}</td>
            <td><code>${esc(r.call)}</code></td>
            <td><span class="badge ${cls}">${esc(r.event)}</span></td>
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
      out.textContent = `EMERGENCY TRIGGERED (matched "${res.matched}") → Direct caller to call ${res.emergency_number} immediately.`;
    } else {
      out.classList.add("safe");
      out.textContent = "No emergency keyword matched. Handled by normal booking flow.";
    }
  }

  // -------------------------------------------------------------------------
  // Modals (Confirm, Reschedule, Cancel)
  // -------------------------------------------------------------------------

  function openModal(id) {
    $(`#${id}`).classList.remove("hidden");
  }

  function closeModal(id) {
    $(`#${id}`).classList.add("hidden");
  }

  async function openRescheduleModal(item) {
    state.rescheduleTarget = item;
    state.rescheduleTime = null;
    $("#rescheduleInfo").textContent = `Moving #${item.id} (${item.name} with ${item.doctor}), currently ${item.day} at ${item.time}.`;
    $("#rescheduleDate").value = item.day;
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
    box.innerHTML = `<span class="field-hint">Loading…</span>`;
    state.rescheduleTime = null;
    $("#rescheduleSaveBtn").disabled = true;
    try {
      const data = await api(
        `/api/slots?doctor=${encodeURIComponent(item.doctor)}&day=${encodeURIComponent(day)}`
      );
      if (data.closed || !data.free_slots.length) {
        box.innerHTML = `<span class="field-hint">${data.closed ? "Closed on Sundays." : "No free slots on this day."}</span>`;
        return;
      }
      box.innerHTML = data.free_slots
        .map((t) => `<button type="button" class="slot-btn" data-rt="${esc(t)}">${esc(t)}</button>`)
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
      box.innerHTML = `<span class="field-hint">${esc(err.message)}</span>`;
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
      toast(`Appointment #${item.id} moved to ${day} ${time}`, "success");
      refreshDeskStats();
      if ($("#view-lookup").classList.contains("active")) handleLookup();
      if ($("#view-schedule").classList.contains("active")) loadSchedule();
    } catch (err) {
      showFormErr($("#rescheduleError"), err.message);
      btn.disabled = false;
    }
  }

  function openCancelModal(item) {
    state.cancelTarget = item;
    $("#cancelModalText").textContent = `Are you sure you want to cancel appointment #${item.id} for ${item.name} with ${item.doctor} on ${item.start}?`;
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
      toast(`Appointment #${item.id} cancelled`, "success");
      refreshDeskStats();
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
    $("#quickBookBtn").addEventListener("click", () => switchView("book"));
    $("#menuBtn").addEventListener("click", () => {
      $("#sidebar").classList.add("open");
      $("#sidebarBackdrop").classList.add("open");
    });
    $("#sidebarClose").addEventListener("click", closeMobileSidebar);
    $("#sidebarBackdrop").addEventListener("click", closeMobileSidebar);

    $$(".lang-btn").forEach((btn) =>
      btn.addEventListener("click", () => setLanguage(btn.dataset.lang))
    );
    $("#dismissEmergency").addEventListener("click", () =>
      $("#emergencyBanner").classList.add("hidden")
    );

    // Voice controls
    $("#startVoiceBtn").addEventListener("click", startVoiceCall);
    $("#muteVoiceBtn").addEventListener("click", toggleMute);
    $("#endVoiceBtn").addEventListener("click", () => {
      cleanupVoice();
      setVoiceUI("idle", "Call ended. Click below to start another voice call.");
      refreshDeskStats();
    });
    $("#copyAgentCmd").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("#agentCmd").textContent);
        toast("Command copied", "success");
      } catch (_) {
        toast("Copy failed — select and copy manually");
      }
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
    $("#bookDate").addEventListener("change", (e) => {
      state.booking.day = e.target.value;
      state.booking.time = null;
      renderBookingSummary();
      loadBookingSlots();
    });
    $$("[data-day-offset]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const d = dateWithOffset(Number(btn.dataset.dayOffset));
        state.booking.day = d;
        state.booking.time = null;
        $("#bookDate").value = d;
        renderBookingSummary();
        loadBookingSlots();
      })
    );
    $("#nextMonChip").addEventListener("click", () => {
      const d = nextMondayDate();
      state.booking.day = d;
      state.booking.time = null;
      $("#bookDate").value = d;
      renderBookingSummary();
      loadBookingSlots();
    });
    $("#bookName").addEventListener("input", renderBookingSummary);
    $("#bookPhone").addEventListener("input", renderBookingSummary);
    $("#bookForm").addEventListener("submit", handleBookingReview);
    $("#confirmModalProceed").addEventListener("click", submitConfirmedBooking);
    $("#receiptAnotherBtn").addEventListener("click", () => {
      $("#bookingReceipt").classList.add("hidden");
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
        $$("#scheduleDoctorFilter .pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        loadSchedule();
      })
    );
    $("#scheduleSearch").addEventListener("input", renderScheduleTable);
    $("#maskPhonesToggle").addEventListener("change", renderScheduleTable);
    $("#refreshScheduleBtn").addEventListener("click", loadSchedule);

    // Analytics
    $("#refreshAnalyticsBtn").addEventListener("click", loadAnalytics);
    $("#eventTypeFilter").addEventListener("change", renderAnalyticsTable);
    $("#emergencyTestForm").addEventListener("submit", handleEmergencyTest);

    // Modals
    $$("[data-close]").forEach((btn) =>
      btn.addEventListener("click", () => closeModal(btn.dataset.close))
    );
    $$(".modal-backdrop").forEach((bg) =>
      bg.addEventListener("click", (e) => {
        if (e.target === bg) bg.classList.add("hidden");
      })
    );
    $("#rescheduleDate").addEventListener("change", loadRescheduleSlots);
    $("#rescheduleSaveBtn").addEventListener("click", saveReschedule);
    $("#cancelConfirmBtn").addEventListener("click", confirmCancel);
  }

  // -------------------------------------------------------------------------
  // Boot
  // -------------------------------------------------------------------------

  async function boot() {
    bindEvents();
    initChatWelcome();
    updateClock();
    setInterval(updateClock, 1000);
    try {
      await loadConfig();
      await refreshDeskStats();
    } catch (err) {
      toast("Failed to connect to backend server", "error");
      console.error(err);
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
