(() => {
  "use strict";

  const isLocalHost =
    window.location.hostname === "127.0.0.1" ||
    window.location.hostname === "localhost" ||
    window.location.protocol === "file:";
  const API_BASE =
    typeof window.API_BASE_URL === "string" && window.API_BASE_URL.trim()
      ? window.API_BASE_URL.replace(/\/+$/, "")
      : isLocalHost
      ? window.location.protocol === "file:"
        ? "http://127.0.0.1:8000"
        : ""
      : "https://quizprep-mvp.onrender.com";

  const ADMIN_SESSION_KEY = "quizprep_admin_session_v1";
  const MAX_UPLOAD_BYTES = 2 * 1024 * 1024;

  const state = {
    adminKey: "",
    activeTab: "overview",
    exams: [],
    collections: [],
    users: [],
    attempts: [],
    reports: [],
    reportStatusFilter: "all",
    examSearch: "",
    collectionSearch: "",
    userSearch: "",
    uploadMode: "file",
    selectedFile: null,
    editingExam: null,
    statsTimer: null,
    confirmCallback: null,
  };

  const $ = (id) => document.getElementById(id);

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearChildren(node) {
    while (node && node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  const CURRENCY_SENTINEL = "\uE001";
  function renderMathInElementSafe(targetEl) {
    if (!targetEl || typeof window.renderMathInElement !== "function") return;
    try {
      const walker = document.createTreeWalker(targetEl, NodeFilter.SHOW_TEXT);
      let node = walker.nextNode();
      while (node) {
        const parentTag = (node.parentElement && node.parentElement.tagName) || "";
        if (!/^(SCRIPT|STYLE|TEXTAREA|CODE|PRE|NOSCRIPT)$/i.test(parentTag)) {
          const orig = node.nodeValue || "";
          if (orig.includes("$")) {
            node.nodeValue = orig
              .replace(/(\d[\d.,]*)\$(?!\S*[a-zA-Z\\^_=+\-*/()])/g, `$1${CURRENCY_SENTINEL}`)
              .replace(/(^|[\s(])\$(\d[\d.,]*)(?=\s|[.,;:!?)]|$)/g, `$1${CURRENCY_SENTINEL}$2`);
          }
        }
        node = walker.nextNode();
      }
      window.renderMathInElement(targetEl, {
        delimiters: [
          { left: "$$", right: "$$", display: true },
          { left: "$", right: "$", display: false },
          { left: "\\(", right: "\\)", display: false },
          { left: "\\[", right: "\\]", display: true },
        ],
        throwOnError: false,
        strict: "ignore",
        ignoredTags: ["script", "noscript", "style", "textarea", "pre", "code"],
      });
    } catch (_) {
      // ignore
    } finally {
      const w2 = document.createTreeWalker(targetEl, NodeFilter.SHOW_TEXT);
      let n2 = w2.nextNode();
      while (n2) {
        if (n2.nodeValue && n2.nodeValue.includes(CURRENCY_SENTINEL)) {
          n2.nodeValue = n2.nodeValue.split(CURRENCY_SENTINEL).join("$");
        }
        n2 = w2.nextNode();
      }
    }
  }

  function openAdminLightbox(src) {
    if (!src) return;
    const modal = $("admin-image-lightbox");
    const img = $("admin-image-lightbox-img");
    if (!modal || !img) return;
    img.src = src;
    modal.classList.remove("hidden");
  }

  function closeAdminLightbox() {
    const modal = $("admin-image-lightbox");
    const img = $("admin-image-lightbox-img");
    if (!modal || !img) return;
    modal.classList.add("hidden");
    img.removeAttribute("src");
  }

  function createAdminQuestionImageBox(imageData) {
    if (!imageData) return null;
    const wrap = el("div", "rounded-2xl border border-[#E5E2D9] bg-[#FAF9F5] p-2.5 space-y-1 text-center");
    const img = document.createElement("img");
    img.src = imageData;
    img.alt = "Hình ảnh minh họa câu hỏi";
    img.loading = "lazy";
    img.className = "max-h-56 w-auto max-w-full mx-auto rounded-xl object-contain cursor-zoom-in";
    img.addEventListener("click", () => openAdminLightbox(imageData));
    wrap.appendChild(img);
    wrap.appendChild(el("p", "text-[11px] text-slate-500", "Chạm vào ảnh để phóng to"));
    return wrap;
  }

  function compressAdminImageFile(file) {
    return new Promise((resolve, reject) => {
      if (!file || !file.type || !file.type.startsWith("image/")) {
        reject(new Error("Vui lòng chọn file ảnh hợp lệ (PNG, JPG, WebP)."));
        return;
      }
      const reader = new FileReader();
      reader.onerror = () => reject(new Error("Không thể đọc file ảnh."));
      reader.onload = () => {
        const img = new Image();
        img.onerror = () => reject(new Error("Ảnh bị lỗi hoặc không được hỗ trợ."));
        img.onload = () => {
          const maxW = 1000;
          let targetW = img.naturalWidth || img.width;
          let targetH = img.naturalHeight || img.height;
          if (targetW > maxW) {
            targetH = Math.max(1, Math.round((targetH * maxW) / targetW));
            targetW = maxW;
          }
          const canvas = document.createElement("canvas");
          canvas.width = targetW;
          canvas.height = targetH;
          const ctx = canvas.getContext("2d");
          ctx.fillStyle = "#FFFFFF";
          ctx.fillRect(0, 0, targetW, targetH);
          ctx.drawImage(img, 0, 0, targetW, targetH);
          resolve(canvas.toDataURL("image/jpeg", 0.78));
        };
        img.src = reader.result;
      };
      reader.readAsDataURL(file);
    });
  }

  let toastTimer = null;
  function showToast(msg) {
    const box = $("admin-toast");
    if (!box) return;
    box.textContent = msg;
    box.classList.remove("hidden");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => box.classList.add("hidden"), 2600);
  }

  function formatDateTimeVN(isoStr) {
    if (!isoStr) return "—";
    try {
      const d = new Date(isoStr);
      if (Number.isNaN(d.getTime())) return String(isoStr);
      return d.toLocaleString("vi-VN", {
        timeZone: "Asia/Ho_Chi_Minh",
        day: "2-digit",
        month: "2-digit",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch (_) {
      return String(isoStr);
    }
  }

  function formatDuration(sec) {
    if (sec === null || sec === undefined) return "—";
    const s = Math.max(0, Math.floor(Number(sec)));
    const m = Math.floor(s / 60);
    const rem = s % 60;
    if (m === 0) return `${rem}s`;
    return `${m}p ${String(rem).padStart(2, "0")}s`;
  }

  async function copyShareLink(examId) {
    const shareUrl = `${window.location.origin}/exam/${encodeURIComponent(examId)}`;
    try {
      await navigator.clipboard.writeText(shareUrl);
      showToast("Đã copy link chia sẻ đề!");
    } catch (_) {
      showToast(`Link: ${shareUrl}`);
    }
  }

  // ==================== SESSION & API ====================
  function getSavedSessionKey() {
    try {
      return sessionStorage.getItem(ADMIN_SESSION_KEY) || "";
    } catch (_) {
      return "";
    }
  }

  function saveSessionKey(key) {
    state.adminKey = key || "";
    try {
      if (key) sessionStorage.setItem(ADMIN_SESSION_KEY, key);
      else sessionStorage.removeItem(ADMIN_SESSION_KEY);
    } catch (_) {
      // Ignore storage error
    }
  }

  async function adminFetch(path, options = {}, overrideKey = null) {
    const url = `${API_BASE}${path}`;
    const headers = new Headers(options.headers || {});
    const keyToUse = overrideKey !== null ? overrideKey : state.adminKey;
    if (keyToUse) {
      headers.set("X-Admin-Key", keyToUse);
    }
    const res = await fetch(url, { ...options, headers });
    const ct = res.headers.get("content-type") || "";
    const data = ct.includes("application/json")
      ? await res.json()
      : { detail: await res.text() };

    if (!res.ok) {
      let msg = `Lỗi HTTP ${res.status}`;
      if (data && typeof data.detail === "string") msg = data.detail;
      else if (data && Array.isArray(data.detail)) {
        msg = data.detail.map((i) => i.msg || JSON.stringify(i)).join("; ");
      }
      const err = new Error(msg);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  // ==================== GATE AUTHENTICATION ====================
  function showGateView(errorMsg = "") {
    stopStatsPolling();
    $("admin-workspace-view").classList.add("hidden");
    $("admin-gate-view").classList.remove("hidden");
    const errBox = $("gate-error-box");
    if (errorMsg) {
      errBox.textContent = errorMsg;
      errBox.classList.remove("hidden");
    } else {
      errBox.classList.add("hidden");
    }
    setTimeout(() => $("gate-secret-input").focus(), 40);
  }

  function enterWorkspace(initialStats) {
    $("admin-gate-view").classList.add("hidden");
    $("admin-workspace-view").classList.remove("hidden");
    if (initialStats) {
      applyStatsToDOM(initialStats);
    }
    startStatsPolling();
    loadAllWorkspaceData();
  }

  async function handleGateSubmit(event) {
    event.preventDefault();
    const secret = $("gate-secret-input").value.trim();
    const errBox = $("gate-error-box");
    const btn = $("btn-gate-submit");
    errBox.classList.add("hidden");
    if (!secret) return;

    btn.disabled = true;
    btn.textContent = "Đang xác thực...";
    try {
      const stats = await adminFetch("/api/admin/stats", {}, secret);
      saveSessionKey(secret);
      $("gate-secret-input").value = "";
      enterWorkspace(stats);
    } catch (err) {
      errBox.textContent = err.message || "Mã quản trị không chính xác.";
      errBox.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Mở không gian quản trị →";
    }
  }

  function handleLogout() {
    saveSessionKey("");
    state.editingExam = null;
    showGateView();
    showToast("Đã đăng xuất khỏi Admin Workspace.");
  }

  // ==================== REALTIME STATS ====================
  function applyStatsToDOM(stats) {
    $("kpi-online").textContent = String(stats.online_users ?? 0);
    $("kpi-exams").textContent = String(stats.total_exams ?? 0);
    $("kpi-attempts-today").textContent = String(stats.total_attempts_today ?? 0);
    $("kpi-attempts-total").textContent = `/ ${stats.total_attempts_all_time ?? 0}`;
    $("kpi-users").textContent = String(stats.total_users ?? 0);

    const now = new Date();
    const hh = String(now.getHours()).padStart(2, "0");
    const mm = String(now.getMinutes()).padStart(2, "0");
    const ss = String(now.getSeconds()).padStart(2, "0");
    $("stats-updated-label").textContent = `· cập nhật ${hh}:${mm}:${ss}`;
  }

  async function refreshStats() {
    if (!state.adminKey) return;
    try {
      const stats = await adminFetch("/api/admin/stats");
      applyStatsToDOM(stats);
    } catch (err) {
      if (err.status === 401 || err.status === 403) {
        saveSessionKey("");
        showGateView("Phiên quản trị không còn hợp lệ. Vui lòng đăng nhập lại.");
      }
    }
  }

  function startStatsPolling() {
    stopStatsPolling();
    state.statsTimer = setInterval(() => {
      if (!document.hidden && state.adminKey) {
        refreshStats();
      }
    }, 30000);
  }

  function stopStatsPolling() {
    if (state.statsTimer) {
      clearInterval(state.statsTimer);
      state.statsTimer = null;
    }
  }

  // ==================== TABS ====================
  function switchTab(tabName) {
    state.activeTab = tabName;
    ["overview", "exams", "collections", "users", "attempts", "reports"].forEach((name) => {
      const panel = $(`panel-${name}`);
      if (panel) panel.classList.toggle("hidden", name !== tabName);
    });
    document.querySelectorAll(".admin-nav-tab").forEach((btn) => {
      const active = btn.dataset.tab === tabName;
      btn.className = active
        ? "admin-nav-tab inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs sm:text-sm font-semibold bg-white text-slate-900 border border-[#DFDBD0] shadow-sm whitespace-nowrap transition-colors"
        : "admin-nav-tab inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs sm:text-sm font-semibold text-slate-600 hover:text-slate-900 hover:bg-white/60 border border-transparent whitespace-nowrap transition-colors";
    });
    if (tabName === "exams" && state.editingExam) {
      closeExamEditor();
    }
  }

  async function loadAllWorkspaceData() {
    await Promise.all([
      loadExamsData(),
      loadCollectionsData(),
      loadUsersData(),
      loadAttemptsData(),
      loadReportsData(),
    ]);
    renderOverviewSnapshots();
  }

  // ==================== OVERVIEW SNAPSHOTS ====================
  function renderOverviewSnapshots() {
    const attBox = $("overview-attempts-list");
    const exBox = $("overview-exams-list");
    clearChildren(attBox);
    clearChildren(exBox);

    const topAttempts = state.attempts.slice(0, 6);
    if (topAttempts.length === 0) {
      attBox.appendChild(el("p", "p-5 text-xs sm:text-sm text-slate-500 text-center", "Chưa có lượt nộp bài nào."));
    } else {
      topAttempts.forEach((a) => {
        const row = el("div", "px-4 sm:px-5 py-3 flex items-center justify-between gap-3");
        const left = el("div", "min-w-0");
        left.appendChild(el("p", "text-xs sm:text-sm font-bold text-slate-900 truncate", a.exam_title));
        left.appendChild(
          el(
            "p",
            "text-xs text-slate-500 truncate",
            `${a.user_name} · ${formatDateTimeVN(a.created_at)}`
          )
        );
        const scoreBadge = el(
          "span",
          "px-2.5 py-1 rounded-lg font-code text-xs font-bold bg-blue-50 text-blue-700 border border-blue-200 shrink-0",
          `${Number(a.score).toFixed(2)}đ`
        );
        row.appendChild(left);
        row.appendChild(scoreBadge);
        attBox.appendChild(row);
      });
    }

    const topExams = state.exams.slice(0, 6);
    if (topExams.length === 0) {
      exBox.appendChild(el("p", "p-5 text-xs sm:text-sm text-slate-500 text-center", "Chưa có bộ đề nào."));
    } else {
      topExams.forEach((e) => {
        const row = el("div", "px-4 sm:px-5 py-3 flex items-center justify-between gap-3");
        const left = el("div", "min-w-0");
        left.appendChild(el("p", "text-xs sm:text-sm font-bold text-slate-900 truncate", e.title));
        const creator = e.owner_name ? `${e.owner_name}` : "Hệ thống / Khách";
        left.appendChild(
          el("p", "text-xs text-slate-500 truncate", `${e.total_questions} câu · Tạo bởi: ${creator}`)
        );
        const editBtn = el(
          "button",
          "px-2.5 py-1 rounded-lg text-xs font-semibold bg-[#FAF9F5] hover:bg-[#EFECE2] text-slate-700 border border-[#DFDBD0] shrink-0 transition-colors",
          "Sửa đề"
        );
        editBtn.type = "button";
        editBtn.addEventListener("click", () => {
          switchTab("exams");
          openExamEditor(e.id);
        });
        row.appendChild(left);
        row.appendChild(editBtn);
        exBox.appendChild(row);
      });
    }
  }

  // ==================== AREA 2: EXAMS FULL CRUD ====================
  async function loadExamsData() {
    try {
      state.exams = await adminFetch("/api/admin/exams");
      renderExamsTable();
      renderOverviewSnapshots();
    } catch (err) {
      showToast(`Lỗi tải danh sách đề: ${err.message}`);
    }
  }

  function renderExamsTable() {
    const tbody = $("admin-exams-tbody");
    clearChildren(tbody);

    const q = state.examSearch.trim().toLowerCase();
    const filtered = state.exams.filter((e) => {
      if (!q) return true;
      const hay = `${e.id} ${e.title || ""} ${e.subject || ""} ${e.tags || ""} ${e.owner_name || ""} ${e.owner_email || ""}`.toLowerCase();
      return hay.includes(q);
    });

    if (filtered.length === 0) {
      const tr = el("tr");
      const td = el("td", "py-8 px-4 text-center text-sm text-slate-500", "Không có bộ đề nào khớp tìm kiếm.");
      td.colSpan = 7;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    filtered.forEach((exam) => {
      const tr = el("tr", "hover:bg-[#FAF9F5] transition-colors");

      // Title
      const tdTitle = el("td", "py-3.5 px-4 max-w-xs");
      tdTitle.appendChild(el("p", "font-bold text-slate-900 break-anywhere", exam.title));
      const metaRow = el("div", "flex items-center gap-1.5 flex-wrap mt-0.5");
      metaRow.appendChild(el("span", "text-[11px] font-code text-slate-400", `ID #${exam.id}`));
      const vis = exam.visibility || "public";
      if (vis === "unlisted") {
        metaRow.appendChild(
          el("span", "px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-50 text-amber-800 border border-amber-200", "Chỉ có link")
        );
      } else if (vis === "private") {
        metaRow.appendChild(
          el("span", "px-2 py-0.5 rounded-full text-[10px] font-semibold bg-slate-100 text-slate-700 border border-slate-300", "Riêng tư")
        );
      } else {
        metaRow.appendChild(
          el("span", "px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200", "Công khai")
        );
      }
      tdTitle.appendChild(metaRow);
      tr.appendChild(tdTitle);

      // Subject / Tags
      const tdSubj = el("td", "py-3.5 px-3");
      tdSubj.appendChild(el("p", "text-xs font-semibold text-slate-700", exam.subject || "—"));
      if (exam.tags) {
        tdSubj.appendChild(el("p", "text-[11px] text-slate-500 truncate max-w-[160px]", exam.tags));
      }
      tr.appendChild(tdSubj);

      // Question count
      tr.appendChild(el("td", "py-3.5 px-3 text-center font-code font-bold text-slate-800", String(exam.total_questions)));

      // Creator
      const tdOwner = el("td", "py-3.5 px-3");
      if (exam.owner_name || exam.owner_email) {
        tdOwner.appendChild(el("p", "text-xs font-semibold text-slate-800", exam.owner_name || "Người dùng"));
        if (exam.owner_email) {
          tdOwner.appendChild(el("p", "text-[11px] text-slate-500", exam.owner_email));
        }
      } else {
        tdOwner.appendChild(
          el("span", "px-2 py-0.5 rounded-md bg-[#F3F1EA] text-slate-600 text-[11px] font-medium", "Hệ thống / Khách")
        );
      }
      tr.appendChild(tdOwner);

      // Attempts
      tr.appendChild(el("td", "py-3.5 px-3 text-center font-code text-slate-700", String(exam.attempt_count || 0)));

      // Created at
      tr.appendChild(el("td", "py-3.5 px-3 text-xs text-slate-500 whitespace-nowrap", formatDateTimeVN(exam.created_at)));

      // Actions
      const tdAct = el("td", "py-3.5 px-4 text-right whitespace-nowrap");
      const btnGroup = el("div", "inline-flex items-center gap-1.5");

      const editBtn = el(
        "button",
        "px-2.5 py-1.5 rounded-lg bg-amber-50 hover:bg-amber-100 text-amber-800 border border-amber-200 text-xs font-semibold transition-colors",
        "Sửa đề"
      );
      editBtn.type = "button";
      editBtn.addEventListener("click", () => openExamEditor(exam.id));

      const shareBtn = el(
        "button",
        "px-2.5 py-1.5 rounded-lg bg-[#FAF9F5] hover:bg-[#EFECE2] text-slate-700 border border-[#DFDBD0] text-xs font-semibold transition-colors",
        "Copy link"
      );
      shareBtn.type = "button";
      shareBtn.addEventListener("click", () => copyShareLink(exam.id));

      const delBtn = el(
        "button",
        "px-2.5 py-1.5 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-semibold transition-colors",
        "Xóa"
      );
      delBtn.type = "button";
      delBtn.addEventListener("click", () => confirmDeleteExam(exam.id, exam.title));

      btnGroup.appendChild(editBtn);
      btnGroup.appendChild(shareBtn);
      btnGroup.appendChild(delBtn);
      tdAct.appendChild(btnGroup);
      tr.appendChild(tdAct);

      tbody.appendChild(tr);
    });
  }

  function setAdminUploadMode(mode) {
    state.uploadMode = mode;
    const isFile = mode === "file";
    $("admin-panel-file").classList.toggle("hidden", !isFile);
    $("admin-panel-text").classList.toggle("hidden", isFile);
    $("admin-tab-upload-file").className = isFile
      ? "px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-white text-slate-900 shadow-sm transition-colors"
      : "px-3.5 py-1.5 rounded-lg text-xs font-semibold text-slate-600 hover:text-slate-900 transition-colors";
    $("admin-tab-upload-text").className = !isFile
      ? "px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-white text-slate-900 shadow-sm transition-colors"
      : "px-3.5 py-1.5 rounded-lg text-xs font-semibold text-slate-600 hover:text-slate-900 transition-colors";
  }

  async function handleAdminCreateExam(event) {
    event.preventDefault();
    const fb = $("admin-upload-feedback");
    const submitBtn = $("btn-admin-upload-submit");
    fb.classList.add("hidden");

    const formData = new FormData();
    const title = $("admin-upload-title").value.trim();
    const subject = $("admin-upload-subject").value.trim();
    const tags = $("admin-upload-tags").value.trim();
    const visibility = $("admin-upload-visibility").value || "public";
    if (title) formData.append("title", title);
    if (subject) formData.append("subject", subject);
    if (tags) formData.append("tags", tags);
    formData.append("visibility", visibility);

    if (state.uploadMode === "file") {
      if (!state.selectedFile) {
        fb.className = "rounded-xl p-3 text-xs bg-rose-50 border border-rose-200 text-rose-800";
        fb.textContent = "Vui lòng chọn file .pdf, .docx hoặc .txt.";
        fb.classList.remove("hidden");
        return;
      }
      if (state.selectedFile.size > MAX_UPLOAD_BYTES) {
        fb.className = "rounded-xl p-3 text-xs bg-rose-50 border border-rose-200 text-rose-800";
        fb.textContent = "File vượt quá giới hạn tối đa 2MB.";
        fb.classList.remove("hidden");
        return;
      }
      formData.append("file", state.selectedFile);
    } else {
      const raw = $("admin-raw-text").value.trim();
      if (!raw) {
        fb.className = "rounded-xl p-3 text-xs bg-rose-50 border border-rose-200 text-rose-800";
        fb.textContent = "Vui lòng dán nội dung câu hỏi.";
        fb.classList.remove("hidden");
        return;
      }
      formData.append("raw_text", raw);
    }

    submitBtn.disabled = true;
    submitBtn.textContent = "Đang bóc tách...";
    try {
      const res = await adminFetch("/api/exams/upload", {
        method: "POST",
        body: formData,
      });
      $("admin-upload-form").reset();
      state.selectedFile = null;
      $("admin-selected-file").classList.add("hidden");
      fb.className = "rounded-xl p-3 text-xs bg-emerald-50 border border-emerald-200 text-emerald-900 font-semibold";
      fb.textContent = `Đã tạo ${res.exams.length} bộ đề (${res.total_questions} câu hỏi)!`;
      fb.classList.remove("hidden");
      await Promise.all([loadExamsData(), refreshStats()]);
    } catch (err) {
      fb.className = "rounded-xl p-3 text-xs bg-rose-50 border border-rose-200 text-rose-800";
      fb.textContent = err.message;
      fb.classList.remove("hidden");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Bóc tách & Lưu bộ đề";
    }
  }

  function closeExamEditor() {
    state.editingExam = null;
    $("admin-exam-editor-view").classList.add("hidden");
    $("admin-exams-list-view").classList.remove("hidden");
  }

  async function openExamEditor(examId) {
    $("admin-exams-list-view").classList.add("hidden");
    $("admin-exam-editor-view").classList.remove("hidden");
    $("editor-meta-status").classList.add("hidden");
    const qBox = $("editor-questions-container");
    clearChildren(qBox);
    qBox.appendChild(el("p", "text-sm text-slate-500 py-4", "Đang tải chi tiết câu hỏi..."));

    try {
      const detail = await adminFetch(`/api/exams/${examId}/study?shuffle=false`);
      state.editingExam = detail;
      $("editor-question-count").textContent = `${detail.total_questions} câu hỏi`;
      $("editor-title").value = detail.title || "";
      $("editor-subject").value = detail.subject || "";
      $("editor-tags").value = detail.tags || "";
      $("editor-visibility").value = detail.visibility || "public";
      $("editor-desc").value = detail.description || "";
      renderEditorQuestions(detail.questions || []);
    } catch (err) {
      clearChildren(qBox);
      qBox.appendChild(el("p", "text-sm text-rose-700 py-4", `Không thể tải đề: ${err.message}`));
    }
  }

  async function handleSaveExamMeta(event) {
    event.preventDefault();
    if (!state.editingExam) return;
    const btn = $("btn-editor-save-meta");
    const st = $("editor-meta-status");
    st.classList.add("hidden");

    btn.disabled = true;
    btn.textContent = "Đang lưu...";
    try {
      const updated = await adminFetch(`/api/exams/${state.editingExam.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: $("editor-title").value.trim(),
          subject: $("editor-subject").value.trim() || null,
          tags: $("editor-tags").value.trim() || null,
          visibility: $("editor-visibility").value || "public",
          description: $("editor-desc").value.trim() || null,
        }),
      });
      state.editingExam.title = updated.title;
      state.editingExam.visibility = updated.visibility;
      st.className = "rounded-xl p-2.5 text-xs bg-emerald-50 border border-emerald-200 text-emerald-800 font-semibold";
      st.textContent = "Đã cập nhật thông tin bộ đề!";
      st.classList.remove("hidden");
      await loadExamsData();
    } catch (err) {
      st.className = "rounded-xl p-2.5 text-xs bg-rose-50 border border-rose-200 text-rose-800";
      st.textContent = err.message;
      st.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Lưu thông tin đề";
    }
  }

  function renderEditorQuestions(questions) {
    const container = $("editor-questions-container");
    clearChildren(container);

    if (!questions || questions.length === 0) {
      container.appendChild(
        el("div", "bg-white border border-[#E5E2D9] rounded-2xl p-6 text-center text-sm text-slate-500", "Bộ đề hiện không còn câu hỏi nào.")
      );
      return;
    }

    questions.forEach((q, idx) => {
      const card = el("article", "bg-white border border-[#E5E2D9] rounded-2xl p-4 sm:p-5 space-y-3.5");

      const top = el("div", "flex items-center justify-between gap-2");
      top.appendChild(
        el("span", "px-2.5 py-1 rounded-lg bg-slate-900 text-white text-xs font-bold", `Câu ${idx + 1} (ID #${q.id})`)
      );
      const delQBtn = el(
        "button",
        "px-2.5 py-1 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-semibold transition-colors",
        "Xóa câu hỏi"
      );
      delQBtn.type = "button";
      top.appendChild(delQBtn);
      card.appendChild(top);

      // Content
      const cId = `ed-q-content-${q.id}`;
      const cWrap = el("div", "space-y-1");
      const cLbl = el("label", "block text-xs font-semibold text-slate-700", "Nội dung câu hỏi");
      cLbl.setAttribute("for", cId);
      const cArea = document.createElement("textarea");
      cArea.id = cId;
      cArea.rows = 2;
      cArea.value = q.content || "";
      cArea.className = "w-full px-3 py-2 rounded-xl border border-[#D8D4C8] bg-[#FAF9F5] focus:bg-white text-xs sm:text-sm focus:outline-none focus:ring-2 focus:ring-blue-600";
      cWrap.appendChild(cLbl);
      cWrap.appendChild(cArea);
      card.appendChild(cWrap);

      // Admin question image preview + upload/remove
      let edImgData = q.image_data || null;
      const edImgWrap = el("div", "space-y-2");
      const edImgPreview = el("div");
      const edImgCtrl = el("div", "flex flex-wrap items-center gap-2");
      const edImgId = `ed-q-img-${q.id}`;
      const edImgLbl = el(
        "label",
        "inline-flex items-center px-3 py-1.5 rounded-xl bg-[#FAF9F5] hover:bg-[#EFECE2] text-slate-700 border border-[#DFDBD0] text-xs font-semibold cursor-pointer transition-colors",
        edImgData ? "Đổi ảnh minh họa" : "+ Thêm ảnh minh họa"
      );
      edImgLbl.setAttribute("for", edImgId);
      const edImgInp = document.createElement("input");
      edImgInp.type = "file";
      edImgInp.id = edImgId;
      edImgInp.accept = "image/*";
      edImgInp.className = "hidden";
      const edImgDel = el(
        "button",
        edImgData
          ? "px-3 py-1.5 rounded-xl bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-semibold transition-colors"
          : "hidden px-3 py-1.5 rounded-xl bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-semibold transition-colors",
        "Xóa ảnh"
      );
      edImgDel.type = "button";
      function renderEdImg() {
        clearChildren(edImgPreview);
        if (edImgData) {
          const box = createAdminQuestionImageBox(edImgData);
          if (box) edImgPreview.appendChild(box);
          edImgLbl.textContent = "Đổi ảnh minh họa";
          edImgDel.classList.remove("hidden");
        } else {
          edImgLbl.textContent = "+ Thêm ảnh minh họa";
          edImgDel.classList.add("hidden");
        }
      }
      edImgInp.addEventListener("change", async (e) => {
        const f = e.target.files && e.target.files[0];
        if (!f) return;
        try {
          edImgData = await compressAdminImageFile(f);
          renderEdImg();
        } catch (err) {
          showToast(err.message);
        } finally {
          edImgInp.value = "";
        }
      });
      edImgDel.addEventListener("click", () => {
        edImgData = null;
        renderEdImg();
      });
      edImgCtrl.appendChild(edImgLbl);
      edImgCtrl.appendChild(edImgInp);
      edImgCtrl.appendChild(edImgDel);
      edImgWrap.appendChild(edImgPreview);
      edImgWrap.appendChild(edImgCtrl);
      renderEdImg();
      card.appendChild(edImgWrap);

      // Options
      const optsWrap = el("div", "space-y-2");
      optsWrap.appendChild(el("p", "text-xs font-semibold text-slate-700", "Phương án & Đáp án đúng (tích ô vuông nếu là đáp án đúng)"));
      const optInputs = {};
      const optChecks = {};
      const correctSet = new Set(q.correct_answers || []);
      const optKeys = Object.keys(q.options_json || {}).sort();

      optKeys.forEach((key) => {
        const row = el("div", "flex items-center gap-2");
        const chkLbl = el("label", "flex items-center gap-1.5 px-2.5 py-2 rounded-xl bg-[#F3F1EA] border border-[#DFDBD0] cursor-pointer shrink-0");
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.checked = correctSet.has(key);
        chk.className = "w-4 h-4 text-emerald-600 rounded border-slate-300 focus:ring-emerald-600";
        chkLbl.appendChild(chk);
        chkLbl.appendChild(el("span", "text-xs font-bold text-slate-800", key));
        optChecks[key] = chk;

        const inpId = `ed-q-opt-${q.id}-${key}`;
        const srLbl = el("label", "sr-only", `Phương án ${key}`);
        srLbl.setAttribute("for", inpId);
        const inp = document.createElement("input");
        inp.id = inpId;
        inp.type = "text";
        inp.value = q.options_json[key] || "";
        inp.className = "flex-1 min-w-0 px-3 py-2 rounded-xl border border-[#D8D4C8] bg-[#FAF9F5] focus:bg-white text-xs sm:text-sm focus:outline-none focus:ring-2 focus:ring-blue-600";
        optInputs[key] = inp;

        row.appendChild(chkLbl);
        row.appendChild(srLbl);
        row.appendChild(inp);
        optsWrap.appendChild(row);
      });
      card.appendChild(optsWrap);

      // Explanation + Admin force-regenerate AI button
      const eId = `ed-q-exp-${q.id}`;
      const eWrap = el("div", "space-y-1.5");
      const eHead = el("div", "flex items-center justify-between gap-2 flex-wrap");
      const eLbl = el("label", "block text-xs font-semibold text-slate-700", "Giải thích (tùy chọn)");
      eLbl.setAttribute("for", eId);
      const regenAiBtn = el(
        "button",
        "px-2.5 py-1 rounded-lg bg-blue-50 hover:bg-blue-100 text-blue-700 border border-blue-200 text-[11px] font-semibold transition-colors",
        "Tạo lại giải thích AI"
      );
      regenAiBtn.type = "button";
      eHead.appendChild(eLbl);
      eHead.appendChild(regenAiBtn);

      const eArea = document.createElement("textarea");
      eArea.id = eId;
      eArea.rows = 2;
      eArea.value = q.explanation || "";
      eArea.placeholder = "Giải thích đáp án nếu có...";
      eArea.className = "w-full px-3 py-2 rounded-xl border border-[#D8D4C8] bg-[#FAF9F5] focus:bg-white text-xs sm:text-sm focus:outline-none focus:ring-2 focus:ring-blue-600";
      eWrap.appendChild(eHead);
      eWrap.appendChild(eArea);
      card.appendChild(eWrap);

      regenAiBtn.addEventListener("click", async () => {
        statusMsg.classList.add("hidden");
        regenAiBtn.disabled = true;
        regenAiBtn.textContent = "Đang tạo lại bằng AI...";
        try {
          const resAi = await adminFetch(`/api/questions/${q.id}/explain`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ force: true }),
          });
          eArea.value = resAi.explanation || "";
          q.explanation = resAi.explanation || null;
          statusMsg.className = "rounded-xl p-2.5 text-xs bg-emerald-50 border border-emerald-200 text-emerald-800 font-semibold";
          statusMsg.textContent = "Đã tạo lại giải thích bằng AI và lưu vào cơ sở dữ liệu!";
          statusMsg.classList.remove("hidden");
        } catch (err) {
          statusMsg.className = "rounded-xl p-2.5 text-xs bg-rose-50 border border-rose-200 text-rose-800";
          statusMsg.textContent = err.message;
          statusMsg.classList.remove("hidden");
        } finally {
          regenAiBtn.disabled = false;
          regenAiBtn.textContent = "Tạo lại giải thích AI";
        }
      });

      const statusMsg = el("div", "hidden rounded-xl p-2.5 text-xs");
      card.appendChild(statusMsg);

      const foot = el("div", "flex justify-end");
      const saveQBtn = el(
        "button",
        "px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-700 disabled:bg-blue-400 text-white text-xs font-semibold transition-colors",
        "Lưu câu hỏi"
      );
      saveQBtn.type = "button";
      foot.appendChild(saveQBtn);
      card.appendChild(foot);

      saveQBtn.addEventListener("click", async () => {
        statusMsg.classList.add("hidden");
        const optionsPayload = {};
        const correctPayload = [];
        optKeys.forEach((k) => {
          const v = optInputs[k].value.trim();
          if (v) {
            optionsPayload[k] = v;
            if (optChecks[k].checked) correctPayload.push(k);
          }
        });

        saveQBtn.disabled = true;
        saveQBtn.textContent = "Đang lưu...";
        try {
          await adminFetch(`/api/questions/${q.id}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              content: cArea.value,
              options_json: optionsPayload,
              correct_answers_json: correctPayload,
              explanation: eArea.value.trim() || null,
              image_data: edImgData,
            }),
          });
          statusMsg.className = "rounded-xl p-2.5 text-xs bg-emerald-50 border border-emerald-200 text-emerald-800 font-semibold";
          statusMsg.textContent = "Đã lưu câu hỏi!";
          statusMsg.classList.remove("hidden");
        } catch (err) {
          statusMsg.className = "rounded-xl p-2.5 text-xs bg-rose-50 border border-rose-200 text-rose-800";
          statusMsg.textContent = err.message;
          statusMsg.classList.remove("hidden");
        } finally {
          saveQBtn.disabled = false;
          saveQBtn.textContent = "Lưu câu hỏi";
        }
      });

      delQBtn.addEventListener("click", () => {
        openConfirmModal(
          "Xóa câu hỏi",
          `Bạn chắc chắn muốn xóa Câu ${idx + 1} (ID #${q.id}) khỏi bộ đề này?`,
          "Xóa câu hỏi",
          async () => {
            try {
              const res = await adminFetch(`/api/questions/${q.id}`, { method: "DELETE" });
              card.remove();
              $("editor-question-count").textContent = `${res.total_questions} câu hỏi`;
              showToast("Đã xóa câu hỏi.");
              await loadExamsData();
            } catch (err) {
              showToast(`Lỗi xóa câu hỏi: ${err.message}`);
            }
          }
        );
      });

      container.appendChild(card);
    });
    renderMathInElementSafe(container);
  }

  function confirmDeleteExam(examId, examTitle) {
    openConfirmModal(
      "Xóa bộ đề",
      `Bạn có chắc chắn muốn xóa vĩnh viễn bộ đề "${examTitle}" cùng toàn bộ câu hỏi và lịch sử nộp bài của đề này không?`,
      "Xóa vĩnh viễn",
      async () => {
        try {
          await adminFetch(`/api/exams/${examId}`, { method: "DELETE" });
          if (state.editingExam && state.editingExam.id === examId) {
            closeExamEditor();
          }
          showToast("Đã xóa bộ đề thành công.");
          await Promise.all([loadExamsData(), loadAttemptsData(), refreshStats()]);
        } catch (err) {
          showToast(`Không thể xóa đề: ${err.message}`);
        }
      }
    );
  }

  // ==================== AREA 3: USERS MANAGEMENT ====================
  async function loadUsersData() {
    try {
      state.users = await adminFetch("/api/admin/users");
      renderUsersTable();
    } catch (err) {
      showToast(`Lỗi tải danh sách tài khoản: ${err.message}`);
    }
  }

  function renderUsersTable() {
    const tbody = $("admin-users-tbody");
    clearChildren(tbody);

    const q = state.userSearch.trim().toLowerCase();
    const filtered = state.users.filter((u) => {
      if (!q) return true;
      return `${u.full_name || ""} ${u.email || ""}`.toLowerCase().includes(q);
    });

    if (filtered.length === 0) {
      const tr = el("tr");
      const td = el("td", "py-8 px-4 text-center text-sm text-slate-500", "Không có tài khoản nào.");
      td.colSpan = 6;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    filtered.forEach((user) => {
      const tr = el("tr", "hover:bg-[#FAF9F5] transition-colors");

      const tdInfo = el("td", "py-3.5 px-4");
      tdInfo.appendChild(el("p", "font-bold text-slate-900", user.full_name));
      tdInfo.appendChild(el("p", "text-xs text-slate-500 break-anywhere", user.email));
      tr.appendChild(tdInfo);

      const tdAuth = el("td", "py-3.5 px-3");
      const badgeCls =
        user.auth_method === "Google"
          ? "px-2 py-0.5 rounded-md bg-blue-50 text-blue-700 border border-blue-200 text-xs font-semibold"
          : "px-2 py-0.5 rounded-md bg-[#F3F1EA] text-slate-700 border border-[#DFDBD0] text-xs font-semibold";
      tdAuth.appendChild(el("span", badgeCls, user.auth_method));
      if (!user.is_verified) {
        tdAuth.appendChild(el("span", "ml-1.5 text-[11px] text-amber-700 font-medium", "(Chưa OTP)"));
      }
      tr.appendChild(tdAuth);

      tr.appendChild(el("td", "py-3.5 px-3 text-center font-code text-slate-700", String(user.exam_count || 0)));
      tr.appendChild(el("td", "py-3.5 px-3 text-center font-code font-bold text-slate-800", String(user.attempt_count || 0)));
      tr.appendChild(el("td", "py-3.5 px-3 text-xs text-slate-500 whitespace-nowrap", formatDateTimeVN(user.created_at)));

      const tdAct = el("td", "py-3.5 px-4 text-right whitespace-nowrap");
      const delBtn = el(
        "button",
        "px-2.5 py-1.5 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-semibold transition-colors",
        "Xóa tài khoản"
      );
      delBtn.type = "button";
      delBtn.addEventListener("click", () => {
        openConfirmModal(
          "Xóa tài khoản người dùng",
          `Xác nhận xóa tài khoản "${user.full_name}" (${user.email})? Các bộ đề và lượt thi cũ của tài khoản này sẽ được giữ lại ở chế độ ẩn danh.`,
          "Xóa tài khoản",
          async () => {
            try {
              await adminFetch(`/api/admin/users/${user.id}`, { method: "DELETE" });
              showToast(`Đã xóa tài khoản ${user.email}.`);
              await Promise.all([loadUsersData(), loadExamsData(), loadAttemptsData(), refreshStats()]);
            } catch (err) {
              showToast(`Không thể xóa tài khoản: ${err.message}`);
            }
          }
        );
      });
      tdAct.appendChild(delBtn);
      tr.appendChild(tdAct);

      tbody.appendChild(tr);
    });
  }

  // ==================== AREA 4: RECENT ATTEMPTS ====================
  async function loadAttemptsData() {
    try {
      state.attempts = await adminFetch("/api/admin/attempts?limit=20");
      renderAttemptsTable();
      renderOverviewSnapshots();
    } catch (err) {
      showToast(`Lỗi tải lịch sử nộp bài: ${err.message}`);
    }
  }

  function renderAttemptsTable() {
    const tbody = $("admin-attempts-tbody");
    clearChildren(tbody);

    if (!state.attempts || state.attempts.length === 0) {
      const tr = el("tr");
      const td = el("td", "py-8 px-4 text-center text-sm text-slate-500", "Chưa có lượt nộp bài nào trên hệ thống.");
      td.colSpan = 7;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    state.attempts.forEach((att) => {
      const tr = el("tr", "hover:bg-[#FAF9F5] transition-colors");
      tr.appendChild(el("td", "py-3.5 px-4 font-code text-xs text-slate-500", `#${att.id}`));
      tr.appendChild(el("td", "py-3.5 px-3 font-bold text-slate-900 max-w-xs break-anywhere", att.exam_title));

      const tdUser = el("td", "py-3.5 px-3");
      if (att.is_guest) {
        tdUser.appendChild(
          el("span", "px-2 py-0.5 rounded-md bg-[#F3F1EA] text-slate-600 text-xs font-medium", "Khách")
        );
      } else {
        tdUser.appendChild(el("p", "text-xs font-semibold text-slate-900", att.user_name));
        if (att.user_email) {
          tdUser.appendChild(el("p", "text-[11px] text-slate-500", att.user_email));
        }
      }
      tr.appendChild(tdUser);

      const tdScore = el("td", "py-3.5 px-3 text-center");
      const scoreVal = Number(att.score);
      const scoreCls =
        scoreVal >= 8
          ? "px-2.5 py-0.5 rounded-lg font-code text-xs font-bold bg-emerald-50 text-emerald-700 border border-emerald-200"
          : scoreVal >= 5
          ? "px-2.5 py-0.5 rounded-lg font-code text-xs font-bold bg-blue-50 text-blue-700 border border-blue-200"
          : "px-2.5 py-0.5 rounded-lg font-code text-xs font-bold bg-amber-50 text-amber-800 border border-amber-200";
      tdScore.appendChild(el("span", scoreCls, scoreVal.toFixed(2)));
      tr.appendChild(tdScore);

      tr.appendChild(
        el("td", "py-3.5 px-3 text-center font-code text-xs text-slate-700", `${att.correct_count}/${att.total_questions}`)
      );
      tr.appendChild(el("td", "py-3.5 px-3 text-xs text-slate-600 font-code", formatDuration(att.duration_seconds)));
      tr.appendChild(el("td", "py-3.5 px-4 text-right text-xs text-slate-500 whitespace-nowrap", formatDateTimeVN(att.created_at)));

      tbody.appendChild(tr);
    });
  }

  // ==================== AREA 5: QUESTION REPORTS & ADMIN EXPORT ====================
  function updatePendingReportsBadge(count) {
    const badge = $("admin-reports-pending-badge");
    if (!badge) return;
    const n = Number(count) || 0;
    badge.textContent = String(n);
    badge.classList.toggle("hidden", n <= 0);
  }

  async function loadReportsData() {
    try {
      state.reports = await adminFetch("/api/admin/reports");
      const pendingCnt = state.reports.filter((r) => r.status === "pending").length;
      updatePendingReportsBadge(pendingCnt);
      renderReportsList();
    } catch (err) {
      showToast(`Lỗi tải danh sách báo lỗi: ${err.message}`);
    }
  }

  function renderReportsList() {
    const container = $("admin-reports-list");
    clearChildren(container);

    const filter = state.reportStatusFilter || "all";
    const items = state.reports.filter((r) => (filter === "all" ? true : r.status === filter));

    if (items.length === 0) {
      container.appendChild(
        el(
          "div",
          "bg-white border border-[#E5E2D9] rounded-2xl p-8 text-center text-sm text-slate-500",
          "Không có báo lỗi câu hỏi nào trong mục này."
        )
      );
      return;
    }

    items.forEach((rep) => {
      const isPending = rep.status === "pending";
      const card = el(
        "article",
        isPending
          ? "bg-white border-2 border-amber-300 rounded-2xl p-4 sm:p-5 space-y-3.5"
          : "bg-white border border-[#E5E2D9] rounded-2xl p-4 sm:p-5 space-y-3.5"
      );

      // Header row
      const head = el("div", "flex flex-wrap items-center justify-between gap-2 border-b border-[#EFECE2] pb-2.5");
      const left = el("div", "flex items-center gap-2 flex-wrap");
      left.appendChild(
        el("span", "px-2.5 py-0.5 rounded-lg bg-slate-900 text-white text-xs font-bold", `Báo lỗi #${rep.id}`)
      );
      left.appendChild(
        el("span", "text-xs font-semibold text-slate-700", `${rep.exam_title} (Câu #${rep.question_order_index})`)
      );
      head.appendChild(left);

      const statusText =
        rep.status === "pending"
          ? "Chờ duyệt"
          : rep.status === "resolved"
          ? "Đã duyệt & sửa"
          : "Đã bỏ qua";
      const statusCls =
        rep.status === "pending"
          ? "px-2.5 py-0.5 rounded-full text-xs font-semibold bg-amber-50 text-amber-800 border border-amber-300"
          : rep.status === "resolved"
          ? "px-2.5 py-0.5 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-800 border border-emerald-200"
          : "px-2.5 py-0.5 rounded-full text-xs font-semibold bg-slate-100 text-slate-600 border border-slate-200";
      head.appendChild(el("span", statusCls, statusText));
      card.appendChild(head);

      // Question content & options
      card.appendChild(el("p", "text-sm font-bold text-slate-900 whitespace-pre-wrap break-anywhere", rep.question_content));
      const optsGrid = el("div", "grid grid-cols-1 sm:grid-cols-2 gap-1.5 text-xs text-slate-700");
      Object.keys(rep.question_options || {})
        .sort()
        .forEach((k) => {
          optsGrid.appendChild(
            el(
              "div",
              "px-2.5 py-1.5 rounded-xl bg-[#FAF9F5] border border-[#EAE7DE] break-anywhere",
              `${k}. ${rep.question_options[k]}`
            )
          );
        });
      card.appendChild(optsGrid);

      // Side-by-side Answer Comparison
      const compareRow = el("div", "grid grid-cols-1 sm:grid-cols-2 gap-3");
      const curBox = el("div", "rounded-xl bg-rose-50/70 border border-rose-200 p-3 space-y-1");
      curBox.appendChild(el("p", "text-[11px] font-semibold text-rose-800", "Đáp án hiện tại trong DB"));
      curBox.appendChild(
        el(
          "p",
          "text-sm font-extrabold font-code text-rose-900",
          (rep.current_correct_answers || []).join(", ") || "Chưa có"
        )
      );

      const sugBox = el("div", "rounded-xl bg-emerald-50/70 border border-emerald-200 p-3 space-y-1");
      sugBox.appendChild(el("p", "text-[11px] font-semibold text-emerald-800", "Đáp án gợi ý từ người báo lỗi"));
      sugBox.appendChild(
        el(
          "p",
          "text-sm font-extrabold font-code text-emerald-900",
          (rep.suggested_answers || []).join(", ") || "Không gợi ý cụ thể"
        )
      );
      compareRow.appendChild(curBox);
      compareRow.appendChild(sugBox);
      card.appendChild(compareRow);

      // Reason & Reporter
      const reasonBox = el("div", "rounded-xl bg-[#FAF9F5] border border-[#E5E2D9] p-3 text-xs text-slate-700 space-y-1");
      reasonBox.appendChild(
        el(
          "p",
          "font-semibold text-slate-900",
          `Gửi bởi: ${rep.reporter_name} (${formatDateTimeVN(rep.created_at)})`
        )
      );
      reasonBox.appendChild(el("p", "whitespace-pre-wrap break-anywhere", rep.reason));
      card.appendChild(reasonBox);

      // Action bar for pending reports
      if (isPending) {
        const actionWrap = el("div", "space-y-3 pt-1 border-t border-[#EFECE2]");
        const pickRow = el("div", "flex flex-wrap items-center gap-2");
        pickRow.appendChild(el("span", "text-xs font-semibold text-slate-700", "Chọn đáp án cuối cùng để lưu:"));

        const defaultSet = new Set(
          (rep.suggested_answers && rep.suggested_answers.length > 0
            ? rep.suggested_answers
            : rep.current_correct_answers) || []
        );
        const answerCheckboxes = {};
        Object.keys(rep.question_options || {})
          .sort()
          .forEach((k) => {
            const cId = `rep-${rep.id}-ans-${k}`;
            const lbl = el(
              "label",
              "inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-[#D8D4C8] bg-[#FAF9F5] text-xs font-bold text-slate-800 cursor-pointer"
            );
            lbl.setAttribute("for", cId);
            const chk = document.createElement("input");
            chk.type = "checkbox";
            chk.id = cId;
            chk.checked = defaultSet.has(k);
            chk.className = "accent-emerald-600";
            answerCheckboxes[k] = chk;
            lbl.appendChild(chk);
            lbl.appendChild(document.createTextNode(k));
            pickRow.appendChild(lbl);
          });
        actionWrap.appendChild(pickRow);

        const expId = `rep-${rep.id}-exp`;
        const expLbl = el("label", "block text-xs font-semibold text-slate-700", "Cập nhật giải thích (tùy chọn)");
        expLbl.setAttribute("for", expId);
        const expInput = document.createElement("input");
        expInput.type = "text";
        expInput.id = expId;
        expInput.value = rep.current_explanation || "";
        expInput.placeholder = "Ghi chú hiệu đính đáp án...";
        expInput.className = "w-full px-3 py-1.5 rounded-xl border border-[#D8D4C8] bg-[#FAF9F5] focus:bg-white text-xs sm:text-sm focus:outline-none focus:ring-2 focus:ring-blue-600";
        actionWrap.appendChild(expLbl);
        actionWrap.appendChild(expInput);

        const btns = el("div", "flex flex-wrap items-center justify-end gap-2");
        const dismissBtn = el(
          "button",
          "px-3.5 py-2 rounded-xl bg-white hover:bg-[#F3F1EA] text-slate-700 border border-[#DFDBD0] text-xs font-semibold transition-colors",
          "Bỏ qua"
        );
        dismissBtn.type = "button";
        dismissBtn.addEventListener("click", async () => {
          dismissBtn.disabled = true;
          try {
            await adminFetch(`/api/admin/reports/${rep.id}/dismiss`, { method: "POST" });
            showToast(`Đã bỏ qua báo lỗi #${rep.id}.`);
            await loadReportsData();
          } catch (err) {
            showToast(err.message);
            dismissBtn.disabled = false;
          }
        });

        const approveBtn = el(
          "button",
          "px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 disabled:bg-emerald-400 text-white text-xs font-semibold shadow-sm transition-colors",
          "Duyệt & Cập nhật đáp án"
        );
        approveBtn.type = "button";
        approveBtn.addEventListener("click", async () => {
          const finalAnswers = Object.entries(answerCheckboxes)
            .filter(([, chk]) => chk.checked)
            .map(([k]) => k);
          if (finalAnswers.length === 0) {
            showToast("Vui lòng chọn ít nhất 1 đáp án đúng trước khi duyệt.");
            return;
          }
          approveBtn.disabled = true;
          approveBtn.textContent = "Đang cập nhật...";
          try {
            await adminFetch(`/api/admin/reports/${rep.id}/approve`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                correct_answers: finalAnswers,
                explanation: expInput.value.trim() || null,
              }),
            });
            showToast(`Đã duyệt báo lỗi #${rep.id} và cập nhật đáp án thành ${finalAnswers.join(", ")}!`);
            await loadReportsData();
          } catch (err) {
            showToast(err.message);
            approveBtn.disabled = false;
            approveBtn.textContent = "Duyệt & Cập nhật đáp án";
          }
        });

        btns.appendChild(dismissBtn);
        btns.appendChild(approveBtn);
        actionWrap.appendChild(btns);
        card.appendChild(actionWrap);
      }

      container.appendChild(card);
    });
    renderMathInElementSafe(container);
  }

  async function exportExamFromAdmin(examId, fmt, includeAnswers) {
    try {
      const resp = await fetch(
        `${API_BASE}/api/exams/${examId}/export?format=${encodeURIComponent(fmt)}&include_answers=${includeAnswers ? "true" : "false"}`,
        { headers: { "X-Admin-Key": state.adminKey } }
      );
      if (!resp.ok) {
        let msg = `Lỗi xuất file (HTTP ${resp.status})`;
        try {
          const data = await resp.json();
          if (data && data.detail) msg = data.detail;
        } catch (_) {
          // ignore
        }
        throw new Error(msg);
      }
      const blob = await resp.blob();
      const disp = resp.headers.get("Content-Disposition") || "";
      const match = disp.match(/filename="([^"]+)"/i);
      const filename = match ? match[1] : `QuizPrep_exam_${examId}.${fmt}`;
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      showToast(`Đã tải xuống ${filename}!`);
    } catch (err) {
      showToast(err.message);
    }
  }

  // ==================== CONFIRMATION MODAL ====================
  function openConfirmModal(title, body, okLabel, onConfirm) {
    $("admin-confirm-title").textContent = title;
    $("admin-confirm-body").textContent = body;
    $("btn-confirm-ok").textContent = okLabel;
    state.confirmCallback = onConfirm;
    $("admin-confirm-modal").classList.remove("hidden");
  }

  function closeConfirmModal() {
    $("admin-confirm-modal").classList.add("hidden");
    state.confirmCallback = null;
  }

  // ==================== EVENTS & INIT ====================
  function bindEvents() {
    $("admin-gate-form").addEventListener("submit", handleGateSubmit);
    $("btn-admin-logout").addEventListener("click", handleLogout);
    $("btn-refresh-stats").addEventListener("click", () => {
      refreshStats();
      loadAllWorkspaceData();
      showToast("Đã làm mới dữ liệu quản trị.");
    });

    document.querySelectorAll(".admin-nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
    document.querySelectorAll("[data-jump-tab]").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.jumpTab));
    });

    // Exams tab controls
    $("admin-exam-search").addEventListener("input", (e) => {
      state.examSearch = e.target.value || "";
      renderExamsTable();
    });
    $("btn-reload-exams").addEventListener("click", loadExamsData);
    $("btn-toggle-create-exam").addEventListener("click", () => {
      $("admin-create-exam-box").classList.toggle("hidden");
    });
    $("btn-close-create-exam").addEventListener("click", () => {
      $("admin-create-exam-box").classList.add("hidden");
    });
    $("admin-tab-upload-file").addEventListener("click", () => setAdminUploadMode("file"));
    $("admin-tab-upload-text").addEventListener("click", () => setAdminUploadMode("text"));
    $("admin-file-input").addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      state.selectedFile = f || null;
      const badge = $("admin-selected-file");
      if (f) {
        badge.textContent = `${f.name} (${(f.size / 1024).toFixed(1)} KB)`;
        badge.classList.remove("hidden");
      } else {
        badge.classList.add("hidden");
      }
    });
    $("admin-upload-form").addEventListener("submit", handleAdminCreateExam);

    // Editor controls
    $("btn-editor-back").addEventListener("click", closeExamEditor);
    $("admin-edit-exam-form").addEventListener("submit", handleSaveExamMeta);
    $("btn-editor-export-docx").addEventListener("click", () => {
      if (state.editingExam) {
        exportExamFromAdmin(state.editingExam.id, "docx", $("editor-export-with-answers").checked);
      }
    });
    $("btn-editor-export-pdf").addEventListener("click", () => {
      if (state.editingExam) {
        exportExamFromAdmin(state.editingExam.id, "pdf", $("editor-export-with-answers").checked);
      }
    });
    $("btn-editor-share").addEventListener("click", () => {
      if (state.editingExam) copyShareLink(state.editingExam.id);
    });
    $("btn-editor-delete-exam").addEventListener("click", () => {
      if (state.editingExam) confirmDeleteExam(state.editingExam.id, state.editingExam.title);
    });

    // Users, Attempts & Reports controls
    if ($("admin-collection-search")) {
      $("admin-collection-search").addEventListener("input", (e) => {
        state.collectionSearch = e.target.value || "";
        renderCollectionsTable();
      });
    }
    if ($("btn-reload-collections")) {
      $("btn-reload-collections").addEventListener("click", loadCollectionsData);
    }
    $("admin-user-search").addEventListener("input", (e) => {
      state.userSearch = e.target.value || "";
      renderUsersTable();
    });
    $("btn-reload-users").addEventListener("click", loadUsersData);
    $("btn-reload-attempts").addEventListener("click", loadAttemptsData);
    $("admin-report-status-filter").addEventListener("change", (e) => {
      state.reportStatusFilter = e.target.value || "all";
      renderReportsList();
    });
    $("btn-reload-reports").addEventListener("click", loadReportsData);

    // Confirm modal
    $("btn-confirm-cancel").addEventListener("click", closeConfirmModal);
    $("btn-confirm-ok").addEventListener("click", async () => {
      const cb = state.confirmCallback;
      closeConfirmModal();
      if (typeof cb === "function") await cb();
    });
    $("admin-confirm-modal").addEventListener("click", (e) => {
      if (e.target === $("admin-confirm-modal")) closeConfirmModal();
    });
    $("btn-admin-lightbox-close").addEventListener("click", closeAdminLightbox);
    $("admin-image-lightbox").addEventListener("click", (e) => {
      if (e.target === $("admin-image-lightbox")) closeAdminLightbox();
    });
    const themeBtn = $("btn-admin-theme");
    if (themeBtn) {
      const syncAdminThemeLabel = () => {
        const cur = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
        themeBtn.textContent = cur === "light" ? "Chế độ Tối" : "Chế độ Sáng";
      };
      syncAdminThemeLabel();
      themeBtn.addEventListener("click", () => {
        const cur = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
        const next = cur === "light" ? "dark" : "light";
        document.documentElement.setAttribute("data-theme", next);
        try {
          localStorage.setItem("quizprep_theme_v1", next);
        } catch (_) {
          // ignore
        }
        syncAdminThemeLabel();
      });
    }

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && state.adminKey) {
        refreshStats();
      }
    });
  }

  // ==================== ADMIN COLLECTIONS CRUD ====================
  async function copyCollectionLink(collectionId) {
    const shareUrl = `${window.location.origin}/collection/${encodeURIComponent(collectionId)}`;
    try {
      await navigator.clipboard.writeText(shareUrl);
      showToast("Đã copy link gói môn học!");
    } catch (_) {
      showToast(`Link: ${shareUrl}`);
    }
  }

  async function loadCollectionsData() {
    try {
      state.collections = await adminFetch("/api/admin/collections");
      renderCollectionsTable();
    } catch (err) {
      showToast(`Lỗi tải gói môn học: ${err.message}`);
    }
  }

  function renderCollectionsTable() {
    const tbody = $("admin-collections-tbody");
    if (!tbody) return;
    clearChildren(tbody);

    const q = (state.collectionSearch || "").trim().toLowerCase();
    const filtered = (state.collections || []).filter((c) => {
      if (!q) return true;
      const hay = `${c.id} ${c.title || ""} ${c.subject || ""} ${c.owner_name || ""} ${c.owner_email || ""}`.toLowerCase();
      return hay.includes(q);
    });

    if (filtered.length === 0) {
      const tr = el("tr");
      const td = el("td", "py-8 px-4 text-center text-sm text-slate-500", "Chưa có gói môn học nào khớp tìm kiếm.");
      td.colSpan = 7;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    filtered.forEach((col) => {
      const tr = el("tr", "hover:bg-[#FAF9F5] transition-colors");

      const tdTitle = el("td", "py-3.5 px-4 max-w-xs");
      const link = el("a", "font-bold text-slate-900 hover:text-blue-600 break-anywhere block", col.title);
      link.href = `/collection/${col.id}`;
      link.target = "_blank";
      link.rel = "noopener";
      tdTitle.appendChild(link);
      tdTitle.appendChild(el("span", "text-[11px] font-code text-slate-400", `ID #${col.id}`));
      tr.appendChild(tdTitle);

      tr.appendChild(el("td", "py-3.5 px-3 text-xs font-semibold text-slate-700", col.subject || "—"));

      const tdCount = el("td", "py-3.5 px-3 text-center whitespace-nowrap");
      tdCount.appendChild(el("span", "font-code font-bold text-slate-800", `${col.exam_count} đề`));
      tdCount.appendChild(el("span", "text-xs text-slate-500 block", `${col.total_questions} câu`));
      tr.appendChild(tdCount);

      const tdOwner = el("td", "py-3.5 px-3");
      if (col.owner_name || col.owner_email) {
        tdOwner.appendChild(el("p", "text-xs font-semibold text-slate-800", col.owner_name || "Người dùng"));
        if (col.owner_email) {
          tdOwner.appendChild(el("p", "text-[11px] text-slate-500", col.owner_email));
        }
      } else {
        tdOwner.appendChild(
          el("span", "px-2 py-0.5 rounded-md bg-[#F3F1EA] text-slate-600 text-[11px] font-medium", "Khách")
        );
      }
      tr.appendChild(tdOwner);

      // Inline visibility switcher
      const tdVis = el("td", "py-3.5 px-3");
      const sel = document.createElement("select");
      sel.className = "px-2.5 py-1.5 rounded-lg border border-[#D8D4C8] bg-[#FAF9F5] text-xs font-semibold text-slate-700 focus:outline-none focus:ring-2 focus:ring-blue-600";
      [
        { value: "public", label: "Công khai" },
        { value: "unlisted", label: "Chỉ có link" },
        { value: "private", label: "Riêng tư" },
      ].forEach((opt) => {
        const o = document.createElement("option");
        o.value = opt.value;
        o.textContent = opt.label;
        sel.appendChild(o);
      });
      sel.value = col.visibility || "public";
      sel.addEventListener("change", async () => {
        const prev = col.visibility;
        const next = sel.value;
        sel.disabled = true;
        try {
          await adminFetch(`/api/collections/${col.id}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ visibility: next }),
          });
          col.visibility = next;
          showToast(`Đã đổi hiển thị gói #${col.id} sang "${sel.options[sel.selectedIndex].text}".`);
        } catch (err) {
          sel.value = prev;
          showToast(`Lỗi đổi hiển thị: ${err.message}`);
        } finally {
          sel.disabled = false;
        }
      });
      tdVis.appendChild(sel);
      tr.appendChild(tdVis);

      tr.appendChild(el("td", "py-3.5 px-3 text-xs text-slate-500 whitespace-nowrap", formatDateTimeVN(col.created_at)));

      const tdAct = el("td", "py-3.5 px-4 text-right whitespace-nowrap");
      const grp = el("div", "inline-flex items-center gap-1.5");

      const copyBtn = el(
        "button",
        "px-2.5 py-1.5 rounded-lg bg-[#FAF9F5] hover:bg-[#EFECE2] text-slate-700 border border-[#DFDBD0] text-xs font-semibold transition-colors",
        "Copy link"
      );
      copyBtn.type = "button";
      copyBtn.addEventListener("click", () => copyCollectionLink(col.id));

      const delBtn = el(
        "button",
        "px-2.5 py-1.5 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-semibold transition-colors",
        "Xóa"
      );
      delBtn.type = "button";
      delBtn.addEventListener("click", () => {
        openConfirmModal(
          "Xóa gói môn học",
          `Chỉ xóa gói "${col.title}" (ID #${col.id}), không xóa các bộ đề gốc bên trong. Bạn có chắc muốn xóa không?`,
          async () => {
            try {
              await adminFetch(`/api/collections/${col.id}`, { method: "DELETE" });
              showToast("Đã xóa gói môn học!");
              await loadCollectionsData();
            } catch (err) {
              showToast(`Không thể xóa gói: ${err.message}`);
            }
          }
        );
      });

      grp.appendChild(copyBtn);
      grp.appendChild(delBtn);
      tdAct.appendChild(grp);
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    });
  }

  async function init() {
    bindEvents();
    const saved = getSavedSessionKey();
    if (!saved) {
      showGateView();
      return;
    }
    try {
      const stats = await adminFetch("/api/admin/stats", {}, saved);
      state.adminKey = saved;
      enterWorkspace(stats);
    } catch (_) {
      saveSessionKey("");
      showGateView();
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
