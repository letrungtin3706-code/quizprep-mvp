(() => {
  "use strict";

  // Local dev uses same-origin (or 127.0.0.1:8000); production split frontend uses Render API URL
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

  const DRAFT_STORAGE_KEY = "quizprep_active_session_v1";
  const AUTH_TOKEN_KEY = "quizprep_auth_token_v1";
  const ANALYTICS_SESSION_KEY = "quizprep_analytics_sid_v1";
  const THEME_STORAGE_KEY = "quizprep_theme_v1";
  const MAX_UPLOAD_BYTES = 2 * 1024 * 1024; // 2MB

  // ==================== STATE ====================
  const state = {
    exams: [],
    libraryScope: "all", // "all" | "mine"
    themePref: "dark", // "dark" | "light" | "auto"
    searchQuery: "",
    selectedSubject: "",
    selectedTag: "",
    currentUser: null,
    analyticsTimer: null,
    lastPingAt: 0,
    googleClientId: "",
    googleInitialized: false,
    pendingOtpEmail: "",
    forgotEmail: "",
    selectedExamSummary: null,
    manageExam: null,
    configMode: "exam", // "exam" | "study"
    studyStyle: "practice", // "practice" | "flashcard"
    studyLimit: null, // null (all) | 10 | 20 | 30
    activeSession: null, // { examId, examTitle, mode, questions, answers, remainingSeconds, totalDurationSeconds, elapsedSeconds, unlimitedTime, shuffle, shuffleOptions, optionOrderMap, locked }
    practiceSession: null, // { examId, examTitle, questions, currentIndex, selected, checkedResult, correctCount }
    flashcardSession: null, // { examId, examTitle, allCards, cards, currentIndex, isFlipped, knownIds, unknownCards }
    timerInterval: null,
    isSubmitting: false,
    lastResult: null,
    lastElapsedSeconds: null,
    resultFromHistory: false,
    resultFilter: "all",
    uploadMode: "file", // "file" | "text"
    selectedFile: null,
    previewState: null, // { parts: [{ title, description, questions, warnings }], activePartIndex, filterOnlyErrors, warnings }
    reportTarget: null, // { examId, questionId, content, options }
    exportExam: null, // { id, title }
    modalConfirmCallback: null,
    currentView: "view-home",
    preMixView: "view-library",
    examsLoadedPromise: null,
    collections: [],
    collectionScope: "all",
    collectionSearch: "",
    activeCollection: null,
    editingCollectionId: null,
    collectionDraftExamIds: [],
    collectionPickerSearch: "",
    createTargetCollectionId: null,
    createTargetCollectionTitle: "",
    addExamsSelection: [],
    addExamsSearch: "",
    draggingCollectionExamId: null,
  };

  // ==================== DOM HELPERS (BRule-03: Strict textContent, zero innerHTML) ====================
  const $ = (id) => document.getElementById(id);

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearChildren(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  // ==================== KATEX MATH RENDERING (CURRENCY-SAFE) ====================
  const CURRENCY_SENTINEL = "\uE001";

  function protectCurrencyInTextNodes(rootEl) {
    if (!rootEl) return [];
    const touched = [];
    const walker = document.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT);
    let node = walker.nextNode();
    while (node) {
      const parentTag = (node.parentElement && node.parentElement.tagName) || "";
      if (!/^(SCRIPT|STYLE|TEXTAREA|CODE|PRE|NOSCRIPT)$/i.test(parentTag)) {
        const orig = node.nodeValue || "";
        if (orig.includes("$")) {
          // Protect trailing currency like '50$' and standalone prefix currency like '$100'
          const guarded = orig
            .replace(/(\d[\d.,]*)\$(?!\S*[a-zA-Z\\^_=+\-*/()])/g, `$1${CURRENCY_SENTINEL}`)
            .replace(/(^|[\s(])\$(\d[\d.,]*)(?=\s|[.,;:!?)]|$)/g, `$1${CURRENCY_SENTINEL}$2`);
          if (guarded !== orig) {
            node.nodeValue = guarded;
            touched.push(node);
          }
        }
      }
      node = walker.nextNode();
    }
    return touched;
  }

  function restoreCurrencyInTextNodes(rootEl) {
    if (!rootEl) return;
    const walker = document.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT);
    let node = walker.nextNode();
    while (node) {
      if (node.nodeValue && node.nodeValue.includes(CURRENCY_SENTINEL)) {
        node.nodeValue = node.nodeValue.split(CURRENCY_SENTINEL).join("$");
      }
      node = walker.nextNode();
    }
  }

  function renderMathInElementSafe(targetEl) {
    if (!targetEl || typeof window.renderMathInElement !== "function") return;
    try {
      protectCurrencyInTextNodes(targetEl);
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
      // Never break UI rendering if a formula is malformed
    } finally {
      restoreCurrencyInTextNodes(targetEl);
    }
  }

  async function requestAiExplanation(questionId) {
    return apiFetch(`/api/questions/${questionId}/explain`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: false }),
    });
  }

  // ==================== IMAGE MEDIA & LIGHTBOX HELPERS ====================
  function openImageLightbox(src) {
    if (!src) return;
    const modal = $("image-lightbox");
    const img = $("image-lightbox-img");
    if (!modal || !img) return;
    img.src = src;
    modal.classList.remove("hidden");
  }

  function closeImageLightbox() {
    const modal = $("image-lightbox");
    const img = $("image-lightbox-img");
    if (!modal || !img) return;
    modal.classList.add("hidden");
    img.removeAttribute("src");
  }

  function createQuestionImageBox(imageData, stopFlipPropagation = false) {
    if (!imageData) return null;
    const wrap = el("div", "rounded-2xl border border-[#E5E2D9] bg-[#FAF9F5] p-2.5 space-y-1.5 text-center");
    const img = document.createElement("img");
    img.src = imageData;
    img.alt = "Hình ảnh minh họa câu hỏi";
    img.loading = "lazy";
    img.className = "max-h-64 w-auto max-w-full mx-auto rounded-xl object-contain cursor-zoom-in";
    img.addEventListener("click", (e) => {
      if (stopFlipPropagation) e.stopPropagation();
      openImageLightbox(imageData);
    });
    wrap.appendChild(img);
    wrap.appendChild(el("p", "text-[11px] text-slate-500", "Chạm vào ảnh để phóng to"));
    return wrap;
  }

  function compressImageFileClient(file) {
    return new Promise((resolve, reject) => {
      if (!file || !file.type || !file.type.startsWith("image/")) {
        reject(new Error("Vui lòng chọn file ảnh hợp lệ (PNG, JPG, WebP)."));
        return;
      }
      const reader = new FileReader();
      reader.onerror = () => reject(new Error("Không thể đọc file ảnh."));
      reader.onload = () => {
        const img = new Image();
        img.onerror = () => reject(new Error("Ảnh bị lỗi hoặc không được trình duyệt hỗ trợ."));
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
          const dataUri = canvas.toDataURL("image/jpeg", 0.78);
          resolve(dataUri);
        };
        img.src = reader.result;
      };
      reader.readAsDataURL(file);
    });
  }

  const VIEW_TITLES = {
    "view-home": "Tổng quan",
    "view-library": "Kho đề thi",
    "view-collections": "Gói môn học",
    "view-collection-detail": "Gói môn học",
    "view-create": "Tạo đề mới",
    "view-config": "Cấu hình ôn thi",
    "view-exam": "Phòng thi tập trung",
    "view-result": "Phân tích kết quả",
    "view-practice": "Luyện tập từng câu",
    "view-flashcard": "Thẻ ghi nhớ Flashcard",
    "view-history": "Lịch sử & Phân tích",
    "view-manage-exam": "Hiệu đính bộ đề",
    "view-settings": "Cài đặt",
  };

  const VIEW_TO_PATH = {
    "view-home": "/",
    "view-library": "/exams",
    "view-collections": "/collections",
    "view-create": "/create",
    "view-history": "/history",
    "view-settings": "/settings",
  };

  const VIEW_PAGE_TITLES = {
    "view-home": "Tổng quan — QuizPrep",
    "view-library": "Kho đề thi — QuizPrep",
    "view-collections": "Gói môn học — QuizPrep",
    "view-collection-detail": "Gói môn học — QuizPrep",
    "view-create": "Tạo đề mới — QuizPrep",
    "view-config": "Cấu hình ôn thi — QuizPrep",
    "view-exam": "Phòng thi tập trung — QuizPrep",
    "view-result": "Phân tích kết quả — QuizPrep",
    "view-practice": "Luyện tập từng câu — QuizPrep",
    "view-flashcard": "Thẻ ghi nhớ Flashcard — QuizPrep",
    "view-history": "Lịch sử & Phân tích — QuizPrep",
    "view-manage-exam": "Hiệu đính bộ đề — QuizPrep",
    "view-settings": "Cài đặt — QuizPrep",
  };

  function normalizePathname(pathname) {
    const raw = String(pathname || "/").trim();
    if (!raw || raw === "/") return "/";
    return raw.replace(/\/+$/, "") || "/";
  }

  function updateRouteUrl(path, { replace = false, title = null } = {}) {
    if (title) {
      document.title = title;
    }
    if (!path || window.location.protocol === "file:" || !window.history || !window.history.pushState) {
      return;
    }
    const target = path.startsWith("/") ? path : `/${path}`;
    const current = window.location.pathname + window.location.search;
    if (replace) {
      window.history.replaceState({ path: target }, "", target);
    } else if (current !== target) {
      window.history.pushState({ path: target }, "", target);
    }
  }

  function showView(viewId, options = {}) {
    const {
      skipHistory = false,
      replaceHistory = false,
      routePath = null,
      pageTitle = null,
    } = options;

    state.currentView = viewId;
    [
      "view-home",
      "view-library",
      "view-collections",
      "view-collection-detail",
      "view-create",
      "view-config",
      "view-exam",
      "view-result",
      "view-practice",
      "view-flashcard",
      "view-history",
      "view-manage-exam",
      "view-settings",
    ].forEach((id) => {
      if ($(id)) $(id).classList.toggle("hidden", id !== viewId);
    });
    if ($("topbar-view-title")) {
      $("topbar-view-title").textContent = VIEW_TITLES[viewId] || "QuizPrep";
    }
    $("nav-home-btn").classList.toggle("hidden", viewId === "view-home");
    $("nav-home-btn").classList.toggle("inline-flex", viewId !== "view-home");
    const isFocusView =
      viewId === "view-exam" || viewId === "view-practice" || viewId === "view-flashcard";
    document.body.classList.toggle("exam-focus-mode", isFocusView);

    const sideKeyMap = {
      "view-home": "home",
      "view-library": "library",
      "view-collections": "collections",
      "view-collection-detail": "collections",
      "view-create": "create",
      "view-history": "history",
      "view-settings": "settings",
    };
    updateSidebarActiveItem(sideKeyMap[viewId] || "");

    const resolvedTitle = pageTitle || VIEW_PAGE_TITLES[viewId] || "QuizPrep";
    document.title = resolvedTitle;
    if (!skipHistory) {
      const targetPath = routePath || VIEW_TO_PATH[viewId] || null;
      if (targetPath) {
        updateRouteUrl(targetPath, { replace: Boolean(replaceHistory) });
      }
    }

    closeMobileSidebar();
    window.scrollTo({ top: 0, behavior: "instant" });
  }

  function getSavedThemePreference() {
    try {
      const saved = localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === "light" || saved === "dark" || saved === "auto") return saved;
    } catch (_) {
      // ignore
    }
    return "dark";
  }

  function resolveTheme(pref) {
    if (pref === "auto") {
      return window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches
        ? "light"
        : "dark";
    }
    return pref === "light" ? "light" : "dark";
  }

  function applyThemePreference(pref) {
    const normalized = pref === "light" || pref === "auto" ? pref : "dark";
    state.themePref = normalized;
    try {
      localStorage.setItem(THEME_STORAGE_KEY, normalized);
    } catch (_) {
      // ignore
    }
    const resolved = resolveTheme(normalized);
    document.documentElement.setAttribute("data-theme", resolved);

    const topBtn = $("btn-topbar-theme");
    const sunIcon = $("icon-theme-sun");
    const moonIcon = $("icon-theme-moon");
    const labelEl = $("label-topbar-theme");
    if (topBtn) {
      const nextIsLight = resolved === "dark";
      const nextHint = nextIsLight ? "Chuyển sang giao diện Sáng" : "Chuyển sang giao diện Tối";
      topBtn.setAttribute("title", nextHint);
      topBtn.setAttribute("aria-label", nextHint);
      if (sunIcon) sunIcon.classList.toggle("hidden", !nextIsLight);
      if (moonIcon) moonIcon.classList.toggle("hidden", nextIsLight);
      if (labelEl) {
        labelEl.textContent = nextIsLight ? "Sáng" : "Tối";
      } else {
        topBtn.textContent = nextIsLight ? "Sáng" : "Tối";
      }
    }
    document.querySelectorAll(".theme-choice-card").forEach((card) => {
      const isSelected = card.dataset.themeChoice === normalized;
      card.classList.toggle("ring-2", isSelected);
      card.classList.toggle("ring-indigo-500", isSelected);
      card.classList.toggle("border-indigo-500", isSelected);
    });
  }

  function openMobileSidebar() {
    const sb = $("app-sidebar");
    const bd = $("mobile-sidebar-backdrop");
    if (sb) sb.classList.remove("-translate-x-full");
    if (bd) bd.classList.remove("hidden");
  }

  function closeMobileSidebar() {
    const sb = $("app-sidebar");
    const bd = $("mobile-sidebar-backdrop");
    if (sb) sb.classList.add("-translate-x-full");
    if (bd) bd.classList.add("hidden");
  }

  function updateSidebarActiveItem(activeKey) {
    const map = {
      home: "side-nav-home",
      library: "side-nav-library",
      collections: "side-nav-collections",
      create: "side-nav-create",
      mix: "side-nav-mix",
      history: "side-nav-history",
      settings: "side-nav-settings",
    };
    Object.entries(map).forEach(([k, id]) => {
      const btn = $(id);
      if (btn) btn.classList.toggle("is-active", k === activeKey);
    });
  }

  function renderScoreAreaChart(containerEl, historyItems) {
    if (!containerEl) return;
    clearChildren(containerEl);
    if (!Array.isArray(historyItems) || historyItems.length === 0) return;

    // Chronological order (oldest -> newest), max 12 recent attempts
    const points = historyItems.slice(0, 12).reverse();
    const w = 540;
    const h = 170;
    const padL = 32;
    const padR = 16;
    const padT = 16;
    const padB = 26;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;

    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
    svg.setAttribute("class", "w-full h-44");

    const defs = document.createElementNS(svgNS, "defs");
    const gradId = `qpAreaGrad-${Math.random().toString(36).slice(2, 7)}`;
    const grad = document.createElementNS(svgNS, "linearGradient");
    grad.setAttribute("id", gradId);
    grad.setAttribute("x1", "0%");
    grad.setAttribute("y1", "0%");
    grad.setAttribute("x2", "0%");
    grad.setAttribute("y2", "100%");
    const stop1 = document.createElementNS(svgNS, "stop");
    stop1.setAttribute("offset", "0%");
    stop1.setAttribute("stop-color", "#7C3AED");
    stop1.setAttribute("stop-opacity", "0.42");
    const stop2 = document.createElementNS(svgNS, "stop");
    stop2.setAttribute("offset", "100%");
    stop2.setAttribute("stop-color", "#4F46E5");
    stop2.setAttribute("stop-opacity", "0.02");
    grad.appendChild(stop1);
    grad.appendChild(stop2);
    defs.appendChild(grad);
    svg.appendChild(defs);

    // Horizontal grid lines (0, 5, 10)
    [0, 5, 10].forEach((val) => {
      const y = padT + plotH * (1 - val / 10);
      const line = document.createElementNS(svgNS, "line");
      line.setAttribute("x1", String(padL));
      line.setAttribute("x2", String(w - padR));
      line.setAttribute("y1", y.toFixed(1));
      line.setAttribute("y2", y.toFixed(1));
      line.setAttribute("stroke", "rgba(148, 163, 184, 0.2)");
      line.setAttribute("stroke-dasharray", "3 4");
      svg.appendChild(line);

      const lbl = document.createElementNS(svgNS, "text");
      lbl.setAttribute("x", String(padL - 8));
      lbl.setAttribute("y", (y + 3.5).toFixed(1));
      lbl.setAttribute("text-anchor", "end");
      lbl.setAttribute("fill", "#94A3B8");
      lbl.setAttribute("font-size", "10");
      lbl.textContent = String(val);
      svg.appendChild(lbl);
    });

    const coords = points.map((it, idx) => {
      const x =
        points.length === 1
          ? padL + plotW / 2
          : padL + (plotW * idx) / (points.length - 1);
      const scoreVal = Math.max(0, Math.min(10, Number(it.score) || 0));
      const y = padT + plotH * (1 - scoreVal / 10);
      return { x, y, score: scoreVal, label: `#${idx + 1}` };
    });

    // Smooth cubic bezier path
    let lineD = `M ${coords[0].x.toFixed(1)} ${coords[0].y.toFixed(1)}`;
    for (let i = 0; i < coords.length - 1; i += 1) {
      const p0 = coords[i];
      const p1 = coords[i + 1];
      const cx = ((p0.x + p1.x) / 2).toFixed(1);
      lineD += ` C ${cx} ${p0.y.toFixed(1)}, ${cx} ${p1.y.toFixed(1)}, ${p1.x.toFixed(1)} ${p1.y.toFixed(1)}`;
    }

    if (coords.length > 1) {
      const areaD = `${lineD} L ${coords[coords.length - 1].x.toFixed(1)} ${(padT + plotH).toFixed(1)} L ${coords[0].x.toFixed(1)} ${(padT + plotH).toFixed(1)} Z`;
      const areaPath = document.createElementNS(svgNS, "path");
      areaPath.setAttribute("d", areaD);
      areaPath.setAttribute("fill", `url(#${gradId})`);
      svg.appendChild(areaPath);

      const strokePath = document.createElementNS(svgNS, "path");
      strokePath.setAttribute("d", lineD);
      strokePath.setAttribute("fill", "none");
      strokePath.setAttribute("stroke", "#818CF8");
      strokePath.setAttribute("stroke-width", "2.5");
      strokePath.setAttribute("stroke-linecap", "round");
      svg.appendChild(strokePath);
    }

    coords.forEach((pt) => {
      const dot = document.createElementNS(svgNS, "circle");
      dot.setAttribute("cx", pt.x.toFixed(1));
      dot.setAttribute("cy", pt.y.toFixed(1));
      dot.setAttribute("r", "4");
      dot.setAttribute("fill", "#7C3AED");
      dot.setAttribute("stroke", "#F8FAFC");
      dot.setAttribute("stroke-width", "1.5");
      svg.appendChild(dot);

      const valTxt = document.createElementNS(svgNS, "text");
      valTxt.setAttribute("x", pt.x.toFixed(1));
      valTxt.setAttribute("y", (pt.y - 8).toFixed(1));
      valTxt.setAttribute("text-anchor", "middle");
      valTxt.setAttribute("fill", "#94A3B8");
      valTxt.setAttribute("font-size", "9.5");
      valTxt.textContent = pt.score.toFixed(1);
      svg.appendChild(valTxt);

      const xLbl = document.createElementNS(svgNS, "text");
      xLbl.setAttribute("x", pt.x.toFixed(1));
      xLbl.setAttribute("y", String(h - 6));
      xLbl.setAttribute("text-anchor", "middle");
      xLbl.setAttribute("fill", "#64748B");
      xLbl.setAttribute("font-size", "9.5");
      xLbl.textContent = pt.label;
      svg.appendChild(xLbl);
    });

    containerEl.appendChild(svg);
  }

  function renderHistoryWeakTopics(historyItems) {
    const container = $("history-weak-topics");
    if (!container) return;
    clearChildren(container);
    if (!Array.isArray(historyItems) || historyItems.length === 0) return;

    const byExam = new Map();
    historyItems.forEach((item) => {
      const key = item.exam_title || `Bộ đề #${item.exam_id}`;
      const cur = byExam.get(key) || { title: key, sum: 0, count: 0 };
      cur.sum += Number(item.score) || 0;
      cur.count += 1;
      byExam.set(key, cur);
    });

    const ranked = Array.from(byExam.values())
      .map((entry) => ({ title: entry.title, avg: entry.sum / entry.count, count: entry.count }))
      .sort((a, b) => a.avg - b.avg)
      .slice(0, 4);

    ranked.forEach((row) => {
      const pct = Math.max(0, Math.min(100, Math.round((row.avg / 10) * 100)));
      const wrap = el("div", "space-y-1");
      const top = el("div", "flex items-center justify-between gap-2 text-xs");
      top.appendChild(el("span", "font-semibold text-slate-800 truncate", row.title));
      top.appendChild(
        el(
          "span",
          `font-code font-bold shrink-0 ${pct < 50 ? "text-rose-700" : pct < 80 ? "text-amber-700" : "text-emerald-700"}`,
          `${row.avg.toFixed(1)}/10`
        )
      );
      const track = el("div", "w-full h-2 rounded-full bg-[#EFECE2] overflow-hidden");
      const bar = el(
        "div",
        `h-full w-full origin-left ${pct < 50 ? "bg-rose-500" : pct < 80 ? "bg-amber-500" : "bg-emerald-500"}`
      );
      bar.style.transform = `scaleX(${pct / 100})`;
      track.appendChild(bar);
      wrap.appendChild(top);
      wrap.appendChild(track);
      container.appendChild(wrap);
    });
  }

  async function loadDashboardHistorySummary() {
    const avgEl = $("dash-kpi-avg");
    const subEl = $("dash-kpi-avg-sub");
    const emptyEl = $("dash-progress-empty");
    const svgWrap = $("dash-progress-svg");
    if (!avgEl || !subEl || !emptyEl || !svgWrap) return;

    if (!state.currentUser) {
      avgEl.textContent = "—";
      subEl.textContent = "Đăng nhập để theo dõi";
      emptyEl.classList.remove("hidden");
      svgWrap.classList.add("hidden");
      return;
    }

    try {
      const items = await apiFetch("/api/me/history");
      if (!items || items.length === 0) {
        avgEl.textContent = "0.0";
        subEl.textContent = "Chưa có lượt làm bài";
        emptyEl.classList.remove("hidden");
        svgWrap.classList.add("hidden");
        return;
      }
      const avg = items.reduce((s, it) => s + (Number(it.score) || 0), 0) / items.length;
      avgEl.textContent = avg.toFixed(2);
      subEl.textContent = `Qua ${items.length} lượt nộp bài`;
      emptyEl.classList.add("hidden");
      svgWrap.classList.remove("hidden");
      renderScoreAreaChart(svgWrap, items);
    } catch (_) {
      // silent fail on dashboard widget
    }
  }

  function updateWorkspaceStatsSummary(exams) {
    const list = Array.isArray(exams) ? exams : [];
    const examCount = list.length;
    const totalQuestions = list.reduce((sum, e) => sum + (Number(e.total_questions) || 0), 0);
    if ($("dash-kpi-exams")) $("dash-kpi-exams").textContent = String(examCount);
    if ($("dash-kpi-questions")) $("dash-kpi-questions").textContent = String(totalQuestions);

    const recentBox = $("dash-recent-exams");
    if (!recentBox) return;
    clearChildren(recentBox);
    const topSix = list.slice(0, 6);
    if (topSix.length === 0) {
      recentBox.appendChild(
        el(
          "div",
          "col-span-full app-card rounded-2xl p-6 text-center text-sm text-slate-500",
          "Chưa có bộ đề nào. Hãy bấm '+ Tải đề cương mới' để bắt đầu!"
        )
      );
      return;
    }

    topSix.forEach((exam) => {
      const card = el("article", "app-card app-card-hover rounded-2xl p-4 flex flex-col justify-between gap-3");
      const top = el("div", "space-y-1.5");
      const badges = el("div", "flex items-center flex-wrap gap-1.5");
      badges.appendChild(
        el("span", "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-blue-50 text-blue-700 border border-blue-200", `${exam.total_questions} câu`)
      );
      if (exam.subject) {
        badges.appendChild(
          el("span", "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-[#F3F1EA] text-slate-700 border border-[#DFDBD0]", exam.subject)
        );
      }
      if (exam.visibility === "unlisted") {
        badges.appendChild(el("span", "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-amber-50 text-amber-800 border border-amber-200", "Chỉ có link"));
      } else if (exam.visibility === "private") {
        badges.appendChild(el("span", "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-100 text-slate-700 border border-slate-300", "Riêng tư"));
      }
      top.appendChild(badges);
      top.appendChild(el("h4", "text-sm font-extrabold text-slate-900 leading-snug line-clamp-2 break-anywhere", exam.title));
      card.appendChild(top);

      const btn = el("button", "btn-primary-cta w-full py-2 px-3 rounded-xl text-xs font-semibold text-center", "Vào ôn thi →");
      btn.type = "button";
      btn.addEventListener("click", () => openExamConfig(exam));
      card.appendChild(btn);
      recentBox.appendChild(card);
    });
  }

  let toastTimer = null;
  function showToast(message, options = null) {
    const toast = $("toast-banner");
    if (!toast) return;
    clearChildren(toast);
    toast.appendChild(el("span", "flex-1", String(message || "")));

    if (options && options.actionLabel && typeof options.onAction === "function") {
      const actBtn = el(
        "button",
        "px-2.5 py-1 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-xs font-bold shrink-0 transition-colors",
        options.actionLabel
      );
      actBtn.type = "button";
      actBtn.addEventListener("click", () => {
        if (toastTimer) clearTimeout(toastTimer);
        toast.classList.add("hidden");
        options.onAction();
      });
      toast.appendChild(actBtn);
    }

    toast.classList.remove("hidden");
    if (toastTimer) clearTimeout(toastTimer);
    const ms = (options && options.durationMs) || 2600;
    toastTimer = setTimeout(() => {
      toast.classList.add("hidden");
    }, ms);
  }

  async function copyShareLink(examId) {
    const shareUrl = `${window.location.origin}/exam/${encodeURIComponent(examId)}`;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(shareUrl);
      } else {
        const tmp = document.createElement("textarea");
        tmp.value = shareUrl;
        tmp.style.position = "fixed";
        tmp.style.opacity = "0";
        document.body.appendChild(tmp);
        tmp.select();
        document.execCommand("copy");
        document.body.removeChild(tmp);
      }
      showToast("Đã copy link!");
    } catch (_) {
      showToast(`Link chia sẻ: ${shareUrl}`);
    }
  }

  async function copyCollectionShareLink(collectionId) {
    const shareUrl = `${window.location.origin}/collection/${encodeURIComponent(collectionId)}`;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(shareUrl);
      } else {
        const tmp = document.createElement("textarea");
        tmp.value = shareUrl;
        tmp.style.position = "fixed";
        tmp.style.opacity = "0";
        document.body.appendChild(tmp);
        tmp.select();
        document.execCommand("copy");
        document.body.removeChild(tmp);
      }
      showToast("Đã copy link gói môn học!");
    } catch (_) {
      showToast(`Link gói môn học: ${shareUrl}`);
    }
  }

  function formatMMSS(totalSeconds) {
    const sec = Math.max(0, Math.floor(totalSeconds));
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  function formatDurationWords(totalSeconds) {
    const sec = Math.max(0, Math.floor(totalSeconds));
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    if (m === 0) return `${s} giây`;
    return `${m} phút ${String(s).padStart(2, "0")} giây`;
  }

  function looksLikeCodeSnippet(text) {
    const s = String(text || "");
    if (!s.trim()) return false;
    if (/<[a-z!?\/][^>]*>/i.test(s)) return true;
    if (/[{}]|=>|===|!==|\$_[A-Z]+|console\.|document\.|window\.|mysqli_/i.test(s)) return true;
    if (
      /^\s*(?:function|const|let|var|class|def|import|export|return|echo|print|SELECT|INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|if\s*\(|for\s*\(|while\s*\(|switch\s*\(|#include|<\?php|\$[a-z_]\w*\s*=)/im.test(
        s
      )
    ) {
      return true;
    }
    return false;
  }

  function formatDisplayProse(text) {
    const raw = String(text || "");
    if (!raw.includes("\n") || looksLikeCodeSnippet(raw)) return raw;
    return raw
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean)
      .join(" ");
  }

  function renderQuestionBody(container, contentText) {
    const raw = String(contentText || "");
    const lines = raw.split("\n");
    if (lines.length > 1) {
      const extraBody = lines.slice(1).join("\n");
      if (looksLikeCodeSnippet(extraBody)) {
        container.appendChild(
          el("p", "text-sm sm:text-base font-medium text-slate-900 leading-relaxed break-anywhere", lines[0] || "")
        );
        const pre = el(
          "pre",
          "mt-2.5 p-3 rounded-xl bg-slate-100 border border-slate-200 text-slate-800 font-mono text-xs sm:text-[13px] leading-relaxed whitespace-pre-wrap break-anywhere overflow-x-auto"
        );
        pre.textContent = extraBody;
        container.appendChild(pre);
        return;
      }
    }
    container.appendChild(
      el(
        "p",
        "text-sm sm:text-base font-medium text-slate-900 leading-relaxed whitespace-pre-wrap break-anywhere",
        formatDisplayProse(raw)
      )
    );
  }

  // ==================== DRAFT PERSISTENCE (AC-02.3) ====================
  function saveDraftToStorage() {
    if (!state.activeSession) return;
    try {
      const payload = {
        examId: state.activeSession.examId,
        examTitle: state.activeSession.examTitle,
        mode: state.activeSession.mode,
        questions: state.activeSession.questions,
        answers: state.activeSession.answers,
        remainingSeconds: state.activeSession.remainingSeconds,
        totalDurationSeconds: state.activeSession.totalDurationSeconds,
        elapsedSeconds: state.activeSession.elapsedSeconds || 0,
        unlimitedTime: Boolean(state.activeSession.unlimitedTime),
        shuffle: state.activeSession.shuffle,
        shuffleOptions: Boolean(state.activeSession.shuffleOptions),
        optionOrderMap: state.activeSession.optionOrderMap || {},
        locked: Boolean(state.activeSession.locked),
      };
      localStorage.setItem(DRAFT_STORAGE_KEY, JSON.stringify(payload));
    } catch (_) {
      // Ignore storage quota errors cleanly
    }
  }

  function loadDraftFromStorage() {
    try {
      const raw = localStorage.getItem(DRAFT_STORAGE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (!parsed || !parsed.examId || !Array.isArray(parsed.questions) || parsed.questions.length === 0) {
        return null;
      }
      return parsed;
    } catch (_) {
      return null;
    }
  }

  function clearDraftFromStorage() {
    try {
      localStorage.removeItem(DRAFT_STORAGE_KEY);
    } catch (_) {
      // Ignore
    }
  }

  function updateHomeDraftBanner() {
    const draft = loadDraftFromStorage();
    const banner = $("home-resume-banner");
    if (!draft) {
      banner.classList.add("hidden");
      return;
    }
    const answeredCount = Object.values(draft.answers || {}).filter(
      (arr) => Array.isArray(arr) && arr.length > 0
    ).length;
    const timeLabel = draft.unlimitedTime
      ? `Đã làm ${formatMMSS(draft.elapsedSeconds || 0)}`
      : `Còn lại ${formatMMSS(draft.remainingSeconds)}`;
    $("home-resume-text").textContent =
      `${draft.examTitle} · Đã chọn ${answeredCount}/${draft.questions.length} câu · ${timeLabel}`;
    banner.classList.remove("hidden");
  }

  // ==================== AUTH STORAGE & API HELPERS ====================
  function getAuthToken() {
    try {
      return localStorage.getItem(AUTH_TOKEN_KEY) || "";
    } catch (_) {
      return "";
    }
  }

  function setAuthToken(token) {
    try {
      if (token) localStorage.setItem(AUTH_TOKEN_KEY, token);
      else localStorage.removeItem(AUTH_TOKEN_KEY);
    } catch (_) {
      // Ignore storage errors
    }
  }

  async function apiFetch(path, options = {}) {
    const url = `${API_BASE}${path}`;
    const headers = new Headers(options.headers || {});
    const token = getAuthToken();
    if (token && !headers.has("Authorization")) {
      headers.set("Authorization", `Bearer ${token}`);
    }
    const response = await fetch(url, { ...options, headers });
    let data = null;
    const contentType = response.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      data = await response.json();
    } else {
      const text = await response.text();
      data = { detail: text };
    }
    if (!response.ok) {
      let msg = `Lỗi máy chủ (HTTP ${response.status})`;
      if (data && typeof data.detail === "string") {
        msg = data.detail;
      } else if (data && Array.isArray(data.detail) && data.detail.length > 0) {
        msg = data.detail.map((item) => item.msg || JSON.stringify(item)).join("; ");
      }
      const err = new Error(msg);
      err.status = response.status;
      throw err;
    }
    return data;
  }

  // ==================== HOME VIEW & SEARCH/FILTER (v1.3) ====================
  function extractExamTags(exam) {
    return String(exam.tags || "")
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean);
  }

  function populateExamFilterControls() {
    updateWorkspaceStatsSummary(state.exams);
    const subjectSelect = $("exams-subject-filter");
    const tagContainer = $("exams-tag-filters");
    if (!subjectSelect || !tagContainer) return;

    const subjects = Array.from(
      new Set(state.exams.map((e) => (e.subject || "").trim()).filter(Boolean))
    ).sort((a, b) => a.localeCompare(b, "vi"));

    clearChildren(subjectSelect);
    subjectSelect.appendChild(el("option", "", "Tất cả môn học")).value = "";
    subjects.forEach((subj) => {
      const opt = el("option", "", subj);
      opt.value = subj;
      subjectSelect.appendChild(opt);
    });
    if (state.selectedSubject && !subjects.includes(state.selectedSubject)) {
      state.selectedSubject = "";
    }
    subjectSelect.value = state.selectedSubject;

    const allTags = Array.from(
      new Set(state.exams.flatMap((e) => extractExamTags(e)))
    ).sort((a, b) => a.localeCompare(b, "vi"));

    if (state.selectedTag && !allTags.includes(state.selectedTag)) {
      state.selectedTag = "";
    }

    clearChildren(tagContainer);
    if (allTags.length === 0) {
      tagContainer.classList.add("hidden");
      tagContainer.classList.remove("flex");
      return;
    }

    tagContainer.classList.remove("hidden");
    tagContainer.classList.add("flex");
    tagContainer.appendChild(el("span", "text-xs font-medium text-slate-500 mr-1", "Tags:"));

    [{ label: "Tất cả", value: "" }, ...allTags.map((t) => ({ label: t, value: t }))].forEach(
      (chip) => {
        const active = state.selectedTag === chip.value;
        const btn = el(
          "button",
          active
            ? "px-2.5 py-1 rounded-full text-xs font-semibold bg-blue-600 text-white transition"
            : "px-2.5 py-1 rounded-full text-xs font-medium bg-slate-100 text-slate-700 hover:bg-slate-200 transition",
          chip.label
        );
        btn.type = "button";
        btn.addEventListener("click", () => {
          state.selectedTag = chip.value;
          populateExamFilterControls();
          renderExamsGrid(getFilteredExams());
        });
        tagContainer.appendChild(btn);
      }
    );
  }

  function getFilteredExams() {
    const q = state.searchQuery.trim().toLowerCase();
    const subj = state.selectedSubject.trim().toLowerCase();
    const tag = state.selectedTag.trim().toLowerCase();

    return state.exams.filter((exam) => {
      if (q) {
        const hay = `${exam.title || ""} ${exam.description || ""} ${exam.subject || ""} ${exam.tags || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (subj && (exam.subject || "").trim().toLowerCase() !== subj) {
        return false;
      }
      if (tag) {
        const tags = extractExamTags(exam).map((t) => t.toLowerCase());
        if (!tags.includes(tag)) return false;
      }
      if (state.libraryScope === "mine") {
        if (
          !state.currentUser ||
          exam.owner_id === null ||
          exam.owner_id === undefined ||
          Number(exam.owner_id) !== Number(state.currentUser.id)
        ) {
          return false;
        }
      }
      return true;
    });
  }

  function setLibraryScope(scope) {
    state.libraryScope = scope === "mine" && state.currentUser ? "mine" : "all";
    const isMine = state.libraryScope === "mine";
    if ($("tab-lib-all")) {
      $("tab-lib-all").className = !isMine
        ? "px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-semibold bg-white text-slate-900 shadow-sm transition-colors"
        : "px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-semibold text-slate-600 hover:text-slate-900 transition-colors";
    }
    if ($("tab-lib-mine")) {
      $("tab-lib-mine").className = isMine
        ? "px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-semibold bg-white text-slate-900 shadow-sm transition-colors"
        : "px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-semibold text-slate-600 hover:text-slate-900 transition-colors";
    }
    renderExamsGrid(getFilteredExams());
  }

  async function loadExams() {
    $("exams-loading").classList.remove("hidden");
    $("exams-slow-hint").classList.add("hidden");
    $("exams-error").classList.add("hidden");
    clearChildren($("exams-grid"));

    const slowTimer = setTimeout(() => {
      if (!$("exams-loading").classList.contains("hidden")) {
        $("exams-slow-hint").classList.remove("hidden");
      }
    }, 2500);

    try {
      const exams = await apiFetch("/api/exams");
      state.exams = exams;
      populateExamFilterControls();
      renderExamsGrid(getFilteredExams());
    } catch (err) {
      $("exams-error-text").textContent = `Không thể tải danh sách bộ đề: ${err.message}`;
      $("exams-error").classList.remove("hidden");
    } finally {
      clearTimeout(slowTimer);
      $("exams-slow-hint").classList.add("hidden");
      $("exams-loading").classList.add("hidden");
    }
  }

  function renderExamsGrid(exams) {
    const grid = $("exams-grid");
    clearChildren(grid);

    if (!exams || exams.length === 0) {
      grid.appendChild(
        el(
          "div",
          "col-span-full studio-card rounded-2xl p-7 text-center text-sm text-slate-600",
          state.exams.length === 0
            ? "Chưa có bộ đề nào trong thư viện. Hãy tải lên file đề cương bên dưới."
            : "Không tìm thấy bộ đề nào khớp với bộ lọc hiện tại."
        )
      );
      return;
    }

    exams.forEach((exam) => {
      const isOwner = Boolean(
        state.currentUser &&
          exam.owner_id !== null &&
          exam.owner_id !== undefined &&
          Number(exam.owner_id) === Number(state.currentUser.id)
      );

      const card = el(
        "article",
        "studio-card rounded-2xl p-5 hover:border-blue-400 transition-colors flex flex-col justify-between gap-4"
      );

      const top = el("div", "space-y-2.5");
      const badgeRow = el("div", "flex items-center flex-wrap gap-1.5");
      badgeRow.appendChild(
        el(
          "span",
          "inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold bg-blue-50 text-blue-700 border border-blue-200",
          `${exam.total_questions} câu hỏi`
        )
      );
      if (exam.subject) {
        badgeRow.appendChild(
          el(
            "span",
            "inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold bg-[#F3F1EA] text-slate-700 border border-[#DFDBD0]",
            exam.subject
          )
        );
      }
      if (exam.visibility === "unlisted") {
        badgeRow.appendChild(
          el(
            "span",
            "inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold bg-amber-50 text-amber-800 border border-amber-200",
            "Chỉ có link"
          )
        );
      } else if (exam.visibility === "private") {
        badgeRow.appendChild(
          el(
            "span",
            "inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold bg-slate-100 text-slate-700 border border-slate-300",
            "Riêng tư"
          )
        );
      }
      top.appendChild(badgeRow);
      top.appendChild(el("h3", "text-base font-extrabold text-slate-900 leading-snug break-anywhere", exam.title));
      top.appendChild(
        el(
          "p",
          "text-xs sm:text-sm text-slate-600 leading-relaxed line-clamp-3 break-anywhere",
          exam.description || "Bộ đề trắc nghiệm tự động bóc tách từ file đề cương."
        )
      );

      const tagsList = extractExamTags(exam);
      if (tagsList.length > 0) {
        const tagsWrap = el("div", "flex flex-wrap gap-1 pt-0.5");
        tagsList.forEach((tagText) => {
          tagsWrap.appendChild(
            el(
              "span",
              "inline-flex items-center px-2 py-0.5 rounded-md text-[11px] font-medium bg-[#FAF9F5] border border-[#E5E2D9] text-slate-600",
              `#${tagText}`
            )
          );
        });
        top.appendChild(tagsWrap);
      }

      const actions = el("div", "space-y-2 pt-1");
      const startBtn = el(
        "button",
        "w-full py-2.5 px-4 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold shadow-sm transition-colors",
        "Cấu hình & Làm bài →"
      );
      startBtn.type = "button";
      startBtn.addEventListener("click", () => openExamConfig(exam));
      actions.appendChild(startBtn);

      const subActions = el(
        "div",
        isOwner ? "grid grid-cols-3 gap-2" : "flex"
      );
      const shareBtn = el(
        "button",
        "w-full py-2 px-2.5 rounded-xl bg-[#FAF9F5] hover:bg-[#EFECE2] text-slate-700 text-xs font-semibold border border-[#DFDBD0] transition-colors",
        "Chia sẻ link"
      );
      shareBtn.type = "button";
      shareBtn.addEventListener("click", () => copyShareLink(exam.id));
      subActions.appendChild(shareBtn);

      if (isOwner) {
        const editBtn = el(
          "button",
          "w-full py-2 px-2.5 rounded-xl bg-amber-50 hover:bg-amber-100 text-amber-800 text-xs font-semibold border border-amber-200 transition-colors",
          "Sửa đề"
        );
        editBtn.type = "button";
        editBtn.addEventListener("click", () => openManageExam(exam.id));
        subActions.appendChild(editBtn);

        const deleteBtn = el(
          "button",
          "w-full py-2 px-2.5 rounded-xl bg-rose-50 hover:bg-rose-100 text-rose-700 text-xs font-semibold border border-rose-200 transition-colors",
          "Xóa đề"
        );
        deleteBtn.type = "button";
        deleteBtn.addEventListener("click", () => handleCardDeleteExam(exam));
        subActions.appendChild(deleteBtn);
      }

      actions.appendChild(subActions);
      card.appendChild(top);
      card.appendChild(actions);
      grid.appendChild(card);
    });
  }

  // ==================== UPLOAD LOGIC (FR-01) ====================
  function setUploadTab(mode) {
    state.uploadMode = mode;
    const isFile = mode === "file";
    $("panel-upload-file").classList.toggle("hidden", !isFile);
    $("panel-upload-text").classList.toggle("hidden", isFile);

    $("tab-upload-file").className = isFile
      ? "flex-1 sm:flex-initial px-4 py-2 rounded-lg text-xs sm:text-sm font-semibold bg-white text-slate-900 shadow-sm transition"
      : "flex-1 sm:flex-initial px-4 py-2 rounded-lg text-xs sm:text-sm font-semibold text-slate-600 hover:text-slate-900 transition";
    $("tab-upload-text").className = !isFile
      ? "flex-1 sm:flex-initial px-4 py-2 rounded-lg text-xs sm:text-sm font-semibold bg-white text-slate-900 shadow-sm transition"
      : "flex-1 sm:flex-initial px-4 py-2 rounded-lg text-xs sm:text-sm font-semibold text-slate-600 hover:text-slate-900 transition";
  }

  function updateSelectedFile(file) {
    state.selectedFile = file || null;
    const label = $("selected-file-name");
    if (!file) {
      label.classList.add("hidden");
      label.textContent = "";
      return;
    }
    const sizeKB = (file.size / 1024).toFixed(1);
    label.textContent = `${file.name} (${sizeKB} KB)`;
    label.classList.remove("hidden");
  }

  function showUploadError(message) {
    $("upload-success-box").classList.add("hidden");
    const box = $("upload-error-box");
    box.textContent = message;
    box.classList.remove("hidden");
  }

  async function handleUploadSubmit(event) {
    event.preventDefault();
    $("upload-error-box").classList.add("hidden");
    $("upload-success-box").classList.add("hidden");

    const formData = new FormData();
    const customTitle = $("upload-title").value.trim();
    const customSubject = $("upload-subject").value.trim();
    const customTags = $("upload-tags").value.trim();
    if (customTitle) formData.append("title", customTitle);
    if (customSubject) formData.append("subject", customSubject);
    if (customTags) formData.append("tags", customTags);

    const aiFallbackEl = $("upload-ai-fallback");
    if (aiFallbackEl) {
      formData.append("use_ai_fallback", aiFallbackEl.checked ? "true" : "false");
    }

    let rawSourceText = "";
    if (state.uploadMode === "file") {
      const file = state.selectedFile;
      if (!file) {
        showUploadError("Vui lòng chọn một file .pdf, .docx hoặc .txt để tải lên.");
        return;
      }
      const lowerName = file.name.toLowerCase();
      if (!lowerName.endsWith(".docx") && !lowerName.endsWith(".txt") && !lowerName.endsWith(".pdf")) {
        showUploadError("Định dạng file không hợp lệ. Chỉ hỗ trợ file .pdf, .docx hoặc .txt.");
        return;
      }
      if (file.size > MAX_UPLOAD_BYTES) {
        showUploadError("Dung lượng file vượt quá giới hạn 2MB.");
        return;
      }
      if (file.size === 0) {
        showUploadError("File tải lên đang rỗng.");
        return;
      }
      formData.append("file", file);
    } else {
      const rawText = $("upload-raw-text").value;
      if (!rawText.trim()) {
        showUploadError("Vui lòng dán nội dung đề cương vào ô văn bản.");
        return;
      }
      rawSourceText = rawText;
      formData.append("raw_text", rawText);
    }

    const submitBtn = $("btn-upload-submit");
    submitBtn.disabled = true;
    $("upload-submit-label").textContent = "Đang phân tích đề cương...";

    try {
      const res = await apiFetch("/api/exams/parse-preview", {
        method: "POST",
        body: formData,
      });

      openPreviewPanel(res, customTitle, customSubject, customTags, rawSourceText);
    } catch (err) {
      showUploadError(err.message);
    } finally {
      submitBtn.disabled = false;
      $("upload-submit-label").textContent = "Phân tích & Xem trước";
    }
  }

  // ==================== PARSER PREVIEW & QUICK EDIT (STEP 2) ====================
  function validatePreviewQuestion(q) {
    const content = (q.content || "").trim();
    const cleanedOpts = {};
    const validKeys = [];
    Object.entries(q.options || {}).forEach(([k, v]) => {
      const text = String(v || "").trim();
      if (text) {
        cleanedOpts[k] = text;
        validKeys.push(k);
      }
    });
    const validAnswers = (q.correct_answers || []).filter((k) => validKeys.includes(k));
    q.question_type = validAnswers.length > 1 ? "multiple" : "single";

    const reasons = [];
    if (!content) reasons.push("Thiếu nội dung câu hỏi.");
    if (validKeys.length < 2) reasons.push("Cần ít nhất 2 phương án có nội dung.");
    if (validAnswers.length === 0) reasons.push("Chưa có đáp án đúng (hãy tích chọn ít nhất 1 phương án).");

    q.needs_review = reasons.length > 0;
    q.warning_reason = reasons.length > 0 ? reasons.join(" ") : null;
    return !q.needs_review;
  }

  function syncPreviewVisibilityLock() {
    const privateRadio = $("preview-vis-private");
    const privateLabel = $("preview-vis-private-label");
    const privateHint = $("preview-private-hint");
    if (!privateRadio || !privateLabel || !privateHint) return;

    const isLoggedIn = Boolean(state.currentUser);
    privateRadio.disabled = !isLoggedIn;
    if (!isLoggedIn) {
      if (privateRadio.checked) {
        $("preview-vis-public").checked = true;
      }
      privateLabel.classList.add("opacity-60", "cursor-not-allowed");
      privateLabel.classList.remove("cursor-pointer", "hover:border-blue-400");
      privateHint.textContent = "Cần đăng nhập để tạo bộ đề riêng tư.";
    } else {
      privateLabel.classList.remove("opacity-60", "cursor-not-allowed");
      privateLabel.classList.add("cursor-pointer", "hover:border-blue-400");
      privateHint.textContent = "Chỉ mình bạn mới thấy và làm bộ đề này.";
    }
  }

  function getActivePreviewPart() {
    if (!state.previewState || !state.previewState.parts.length) return null;
    return state.previewState.parts[state.previewState.activePartIndex] || state.previewState.parts[0];
  }

  function openPreviewPanel(res, customTitle, customSubject, customTags, rawSourceText = "") {
    const rawParts = Array.isArray(res.parts) && res.parts.length > 0
      ? res.parts
      : [{ title: res.suggested_title || "Bộ đề mới", description: null, questions: res.questions || [], warnings: res.warnings || [] }];

    let nextLocalId = 1;
    const parts = rawParts.map((part, idx) => {
      const partTitle =
        rawParts.length === 1 && customTitle
          ? customTitle
          : part.title || res.suggested_title || `Bộ đề ${idx + 1}`;
      const questions = (part.questions || []).map((q) => {
        const opts = Object.assign({ A: "", B: "", C: "", D: "" }, q.options || {});
        const item = {
          _lid: nextLocalId++,
          order_index: q.order_index || 0,
          content: q.content || "",
          options: opts,
          question_type: q.question_type || "single",
          correct_answers: Array.isArray(q.correct_answers) ? q.correct_answers.slice() : [],
          explanation: q.explanation || "",
          image_data: q.image_data || null,
          needs_review: Boolean(q.needs_review),
          warning_reason: q.warning_reason || null,
        };
        validatePreviewQuestion(item);
        return item;
      });
      return {
        title: partTitle,
        description: part.description || "",
        questions,
        warnings: Array.isArray(part.warnings) ? part.warnings.slice() : [],
      };
    });

    state.previewState = {
      parts,
      activePartIndex: 0,
      filterOnlyErrors: false,
      warnings: Array.isArray(res.warnings) ? res.warnings.slice() : [],
      nextLocalId,
      rawSourceText: rawSourceText || "",
      usedAi: Boolean(res.used_ai),
    };

    $("preview-exam-subject").value = customSubject || "";
    $("preview-exam-tags").value = customTags || "";
    $("preview-vis-public").checked = true;
    syncPreviewVisibilityLock();

    $("upload-error-box").classList.add("hidden");
    $("upload-success-box").classList.add("hidden");
    $("preview-publish-error").classList.add("hidden");
    $("upload-step-1").classList.add("hidden");
    $("upload-preview-panel").classList.remove("hidden");

    renderPreviewPanel();
    const section = $("section-upload");
    if (section) section.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function closePreviewPanel() {
    state.previewState = null;
    $("upload-preview-panel").classList.add("hidden");
    $("upload-step-1").classList.remove("hidden");
    $("preview-publish-error").classList.add("hidden");
  }

  function updatePreviewStatsOnly() {
    const part = getActivePreviewPart();
    if (!part) return;
    const total = part.questions.length;
    const reviewCount = part.questions.filter((q) => q.needs_review).length;
    $("preview-stat-total").textContent = String(total);
    $("preview-stat-review").textContent = String(reviewCount);
    $("preview-stat-review").className =
      reviewCount > 0 ? "font-code text-rose-700" : "font-code text-emerald-700";

    const filterBtn = $("btn-preview-filter-errors");
    const active = Boolean(state.previewState && state.previewState.filterOnlyErrors);
    filterBtn.setAttribute("aria-pressed", active ? "true" : "false");
    filterBtn.textContent = active ? `Đang lọc câu lỗi (${reviewCount})` : `Chỉ hiện câu lỗi (${reviewCount})`;
    filterBtn.className = active
      ? "px-3 py-1.5 rounded-xl bg-rose-600 text-white border border-rose-600 text-xs font-semibold transition-colors"
      : "px-3 py-1.5 rounded-xl bg-white hover:bg-rose-50 text-rose-700 border border-rose-200 text-xs font-semibold transition-colors";

    const aiFixBtn = $("btn-preview-ai-fix");
    if (aiFixBtn) {
      if (reviewCount > 0) {
        aiFixBtn.classList.remove("hidden");
        if (!aiFixBtn.disabled) {
          aiFixBtn.textContent = `Sửa nhanh ${reviewCount} câu lỗi bằng AI`;
        }
      } else {
        aiFixBtn.classList.add("hidden");
      }
    }
  }

  async function handlePreviewAiFix() {
    const part = getActivePreviewPart();
    if (!part) return;
    const brokenPayload = [];
    part.questions.forEach((q, idx) => {
      if (q.needs_review) {
        const cleanOpts = {};
        Object.entries(q.options || {}).forEach(([k, v]) => {
          const val = String(v || "").trim();
          if (val) cleanOpts[k] = val;
        });
        brokenPayload.push({
          index: idx,
          content: q.content || "",
          options: cleanOpts,
          correct_answers: Array.isArray(q.correct_answers) ? q.correct_answers : [],
          explanation: (q.explanation || "").trim() || null,
          warning_reason: q.warning_reason || null,
        });
      }
    });

    if (brokenPayload.length === 0) {
      showToast("Không có câu lỗi nào cần AI sửa.");
      return;
    }

    const aiFixBtn = $("btn-preview-ai-fix");
    aiFixBtn.disabled = true;
    aiFixBtn.textContent = `Đang nhờ AI sửa ${brokenPayload.length} câu lỗi...`;

    try {
      const res = await apiFetch("/api/exams/ai-fix-questions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          questions: brokenPayload.slice(0, 40),
          raw_context: (state.previewState && state.previewState.rawSourceText) || null,
        }),
      });

      const fixedItems = Array.isArray(res.fixed_questions) ? res.fixed_questions : [];
      let fixedCount = 0;
      fixedItems.forEach((item) => {
        const target = part.questions[item.index];
        if (!target) return;
        if (item.content && item.content.trim()) target.content = item.content.trim();
        if (item.options && typeof item.options === "object" && Object.keys(item.options).length >= 2) {
          target.options = Object.assign({ A: "", B: "", C: "", D: "" }, item.options);
        }
        if (Array.isArray(item.correct_answers) && item.correct_answers.length > 0) {
          target.correct_answers = item.correct_answers.slice();
        }
        if (item.explanation && item.explanation.trim()) {
          target.explanation = item.explanation.trim();
        }
        if (validatePreviewQuestion(target)) {
          fixedCount += 1;
        }
      });

      aiFixBtn.disabled = false;
      updatePreviewStatsOnly();
      renderPreviewQuestions();
      showToast(
        fixedCount > 0
          ? `AI đã sửa xong ${fixedCount}/${brokenPayload.length} câu lỗi. Hãy kiểm tra lại trước khi xuất bản!`
          : "AI chưa thể tự xác định đáp án cho các câu lỗi. Bạn vui lòng tick chọn thủ công."
      );
    } catch (err) {
      aiFixBtn.disabled = false;
      updatePreviewStatsOnly();
      showToast(err.message);
    }
  }

  function renderPreviewPanel() {
    if (!state.previewState) return;
    const parts = state.previewState.parts;
    const activePart = getActivePreviewPart();
    if (!activePart) return;

    // Multi-part tabs
    const tabsBox = $("preview-parts-tabs");
    clearChildren(tabsBox);
    if (parts.length > 1) {
      tabsBox.classList.remove("hidden");
      parts.forEach((p, idx) => {
        const errCnt = p.questions.filter((q) => q.needs_review).length;
        const isActive = idx === state.previewState.activePartIndex;
        const label = errCnt > 0
          ? `Phần ${idx + 1}: ${p.questions.length} câu (${errCnt} lỗi)`
          : `Phần ${idx + 1}: ${p.questions.length} câu`;
        const btn = el(
          "button",
          isActive
            ? "px-3.5 py-1.5 rounded-xl bg-blue-600 text-white text-xs font-semibold transition-colors"
            : "px-3.5 py-1.5 rounded-xl bg-[#F3F1EA] hover:bg-[#E8E4D9] text-slate-700 border border-[#DFDBD0] text-xs font-semibold transition-colors",
          label
        );
        btn.type = "button";
        btn.addEventListener("click", () => {
          activePart.title = $("preview-exam-title").value.trim() || activePart.title;
          state.previewState.activePartIndex = idx;
          renderPreviewPanel();
        });
        tabsBox.appendChild(btn);
      });
    } else {
      tabsBox.classList.add("hidden");
    }

    $("preview-exam-title").value = activePart.title || "";
    updatePreviewStatsOnly();

    // Warnings list
    const warnBox = $("preview-parser-warnings-box");
    const warnList = $("preview-parser-warnings-list");
    clearChildren(warnList);
    if (activePart.warnings && activePart.warnings.length > 0) {
      activePart.warnings.forEach((w) => warnList.appendChild(el("li", "break-anywhere", w)));
      warnBox.classList.remove("hidden");
    } else {
      warnBox.classList.add("hidden");
    }

    // Publish button label
    $("btn-preview-publish").textContent =
      parts.length > 1
        ? `Lưu & Xuất bản tất cả ${parts.length} bộ đề`
        : "Lưu & Xuất bản bộ đề";

    renderPreviewQuestions();
  }

  function renderPreviewQuestions() {
    const part = getActivePreviewPart();
    const container = $("preview-questions-list");
    clearChildren(container);
    if (!part) return;

    const filterErrors = Boolean(state.previewState && state.previewState.filterOnlyErrors);
    const itemsToShow = part.questions
      .map((q, idx) => ({ q, idx }))
      .filter(({ q }) => (!filterErrors ? true : q.needs_review));

    if (itemsToShow.length === 0) {
      container.appendChild(
        el(
          "div",
          "rounded-2xl border border-[#E5E2D9] bg-[#FAF9F5] p-6 text-center text-sm text-slate-600",
          filterErrors
            ? "Tuyệt vời! Không còn câu hỏi nào cần kiểm tra lại."
            : "Chưa có câu hỏi nào. Bấm '+ Thêm câu mới' để thêm thủ công."
        )
      );
      return;
    }

    itemsToShow.forEach(({ q, idx }) => {
      const card = el(
        "article",
        q.needs_review
          ? "rounded-2xl border-2 border-rose-400 bg-rose-50/40 p-4 sm:p-5 space-y-3.5"
          : "rounded-2xl border border-[#E5E2D9] bg-white p-4 sm:p-5 space-y-3.5"
      );

      const header = el("div", "flex items-center justify-between gap-2 flex-wrap");
      const leftBadges = el("div", "flex items-center gap-2 flex-wrap");
      leftBadges.appendChild(
        el("span", "px-2.5 py-1 rounded-lg bg-slate-900 text-white text-xs font-bold", `Câu ${idx + 1}`)
      );
      const statusBadge = el(
        "span",
        q.needs_review
          ? "px-2.5 py-0.5 rounded-full text-xs font-semibold bg-rose-100 text-rose-800 border border-rose-300"
          : "px-2.5 py-0.5 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-800 border border-emerald-200",
        q.needs_review ? "Cần kiểm tra lại" : "Hợp lệ"
      );
      leftBadges.appendChild(statusBadge);
      header.appendChild(leftBadges);

      const delBtn = el(
        "button",
        "px-2.5 py-1 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-semibold transition-colors",
        "Xóa câu này"
      );
      delBtn.type = "button";
      delBtn.addEventListener("click", () => {
        part.questions = part.questions.filter((item) => item._lid !== q._lid);
        updatePreviewStatsOnly();
        renderPreviewQuestions();
      });
      header.appendChild(delBtn);
      card.appendChild(header);

      const warnBanner = el(
        "div",
        q.needs_review
          ? "rounded-xl bg-rose-100/80 border border-rose-300 px-3 py-2 text-xs font-semibold text-rose-900"
          : "hidden rounded-xl bg-rose-100/80 border border-rose-300 px-3 py-2 text-xs font-semibold text-rose-900",
        q.warning_reason || ""
      );
      card.appendChild(warnBanner);

      function syncCardValidationUI() {
        validatePreviewQuestion(q);
        if (q.needs_review) {
          card.className = "rounded-2xl border-2 border-rose-400 bg-rose-50/40 p-4 sm:p-5 space-y-3.5";
          statusBadge.className = "px-2.5 py-0.5 rounded-full text-xs font-semibold bg-rose-100 text-rose-800 border border-rose-300";
          statusBadge.textContent = "Cần kiểm tra lại";
          warnBanner.textContent = q.warning_reason || "";
          warnBanner.classList.remove("hidden");
        } else {
          card.className = "rounded-2xl border border-[#E5E2D9] bg-white p-4 sm:p-5 space-y-3.5";
          statusBadge.className = "px-2.5 py-0.5 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-800 border border-emerald-200";
          statusBadge.textContent = "Hợp lệ";
          warnBanner.textContent = "";
          warnBanner.classList.add("hidden");
        }
        updatePreviewStatsOnly();
      }

      // Question content
      const cId = `prev-q-content-${q._lid}`;
      const cWrap = el("div", "space-y-1");
      const cLbl = el("label", "block text-xs font-semibold text-slate-700", "Nội dung câu hỏi");
      cLbl.setAttribute("for", cId);
      const cArea = document.createElement("textarea");
      cArea.id = cId;
      cArea.rows = 2;
      cArea.value = q.content || "";
      cArea.className = "w-full px-3 py-2 rounded-xl border border-[#D8D4C8] bg-[#FAF9F5] focus:bg-white text-xs sm:text-sm focus:outline-none focus:ring-2 focus:ring-blue-600";
      cArea.addEventListener("input", () => {
        q.content = cArea.value;
        syncCardValidationUI();
      });
      cWrap.appendChild(cLbl);
      cWrap.appendChild(cArea);
      card.appendChild(cWrap);

      // Optional question image preview + upload/remove controls
      const imgSection = el("div", "space-y-2");
      const imgPreviewSlot = el("div");
      const imgCtrlRow = el("div", "flex flex-wrap items-center gap-2");
      const imgInputId = `prev-q-img-${q._lid}`;
      const imgUploadLbl = el(
        "label",
        "inline-flex items-center px-3 py-1.5 rounded-xl bg-[#FAF9F5] hover:bg-[#EFECE2] text-slate-700 border border-[#DFDBD0] text-xs font-semibold cursor-pointer transition-colors",
        q.image_data ? "Đổi ảnh minh họa" : "+ Thêm ảnh minh họa"
      );
      imgUploadLbl.setAttribute("for", imgInputId);
      const imgFileInp = document.createElement("input");
      imgFileInp.type = "file";
      imgFileInp.id = imgInputId;
      imgFileInp.accept = "image/*";
      imgFileInp.className = "hidden";

      const imgRemoveBtn = el(
        "button",
        q.image_data
          ? "px-3 py-1.5 rounded-xl bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-semibold transition-colors"
          : "hidden px-3 py-1.5 rounded-xl bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-semibold transition-colors",
        "Xóa ảnh"
      );
      imgRemoveBtn.type = "button";

      function refreshPreviewImgUI() {
        clearChildren(imgPreviewSlot);
        if (q.image_data) {
          const box = createQuestionImageBox(q.image_data);
          if (box) imgPreviewSlot.appendChild(box);
          imgUploadLbl.textContent = "Đổi ảnh minh họa";
          imgRemoveBtn.classList.remove("hidden");
        } else {
          imgUploadLbl.textContent = "+ Thêm ảnh minh họa";
          imgRemoveBtn.classList.add("hidden");
        }
      }
      imgFileInp.addEventListener("change", async (e) => {
        const file = e.target.files && e.target.files[0];
        if (!file) return;
        try {
          q.image_data = await compressImageFileClient(file);
          refreshPreviewImgUI();
        } catch (err) {
          showToast(err.message);
        } finally {
          imgFileInp.value = "";
        }
      });
      imgRemoveBtn.addEventListener("click", () => {
        q.image_data = null;
        refreshPreviewImgUI();
      });

      imgCtrlRow.appendChild(imgUploadLbl);
      imgCtrlRow.appendChild(imgFileInp);
      imgCtrlRow.appendChild(imgRemoveBtn);
      imgSection.appendChild(imgPreviewSlot);
      imgSection.appendChild(imgCtrlRow);
      refreshPreviewImgUI();
      card.appendChild(imgSection);

      // Options & Correct checkboxes
      const optsWrap = el("div", "space-y-2");
      optsWrap.appendChild(
        el("p", "text-xs font-semibold text-slate-700", "Phương án trả lời (tích ô vuông bên trái để chọn đáp án đúng)")
      );
      const optionKeys = Array.from(new Set(["A", "B", "C", "D", ...Object.keys(q.options || {})]));

      optionKeys.forEach((key) => {
        const row = el("div", "flex items-center gap-2");
        const chkId = `prev-q-${q._lid}-chk-${key}`;
        const inpId = `prev-q-${q._lid}-opt-${key}`;

        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.id = chkId;
        chk.checked = (q.correct_answers || []).includes(key);
        chk.className = "w-4 h-4 accent-emerald-600 shrink-0";
        chk.setAttribute("aria-label", `Chọn phương án ${key} là đáp án đúng`);
        chk.addEventListener("change", () => {
          const set = new Set(q.correct_answers || []);
          if (chk.checked) set.add(key);
          else set.delete(key);
          q.correct_answers = Array.from(set).sort();
          syncCardValidationUI();
        });

        const keyLbl = el("label", "w-6 text-xs font-bold text-slate-800 shrink-0", `${key}.`);
        keyLbl.setAttribute("for", inpId);

        const inp = document.createElement("input");
        inp.type = "text";
        inp.id = inpId;
        inp.value = (q.options && q.options[key]) || "";
        inp.placeholder = `Nội dung phương án ${key}`;
        inp.className = "flex-1 px-3 py-1.5 rounded-xl border border-[#D8D4C8] bg-[#FAF9F5] focus:bg-white text-xs sm:text-sm focus:outline-none focus:ring-2 focus:ring-blue-600";
        inp.addEventListener("input", () => {
          q.options[key] = inp.value;
          syncCardValidationUI();
        });

        row.appendChild(chk);
        row.appendChild(keyLbl);
        row.appendChild(inp);
        optsWrap.appendChild(row);
      });
      card.appendChild(optsWrap);

      // Explanation
      const eId = `prev-q-exp-${q._lid}`;
      const eWrap = el("div", "space-y-1");
      const eLbl = el("label", "block text-xs font-semibold text-slate-700", "Giải thích (tùy chọn)");
      eLbl.setAttribute("for", eId);
      const eArea = document.createElement("textarea");
      eArea.id = eId;
      eArea.rows = 1;
      eArea.value = q.explanation || "";
      eArea.placeholder = "Ghi chú hoặc giải thích đáp án (nếu có)";
      eArea.className = "w-full px-3 py-1.5 rounded-xl border border-[#D8D4C8] bg-[#FAF9F5] focus:bg-white text-xs sm:text-sm focus:outline-none focus:ring-2 focus:ring-blue-600";
      eArea.addEventListener("input", () => {
        q.explanation = eArea.value;
      });
      eWrap.appendChild(eLbl);
      eWrap.appendChild(eArea);
      card.appendChild(eWrap);

      // Live KaTeX formula preview strip when question/options contain LaTeX delimiters
      const combinedMathSample = [q.content || "", ...Object.values(q.options || {})].join(" ");
      if (/(\$\$|\$[^$\s]|\\\(|\\\[)/.test(combinedMathSample)) {
        const mathPreview = el(
          "div",
          "rounded-xl bg-[#FAF9F5] border border-[#E5E2D9] px-3 py-2 text-xs text-slate-700 space-y-1"
        );
        mathPreview.appendChild(el("p", "font-semibold text-slate-500", "Xem trước công thức toán (KaTeX):"));
        mathPreview.appendChild(el("p", "break-anywhere leading-relaxed", q.content || ""));
        card.appendChild(mathPreview);
      }

      container.appendChild(card);
    });
    renderMathInElementSafe(container);
  }

  function addEmptyPreviewQuestion() {
    const part = getActivePreviewPart();
    if (!part || !state.previewState) return;
    const newQ = {
      _lid: state.previewState.nextLocalId++,
      order_index: part.questions.length + 1,
      content: "",
      options: { A: "", B: "", C: "", D: "" },
      question_type: "single",
      correct_answers: [],
      explanation: "",
      image_data: null,
      needs_review: true,
      warning_reason: "Thiếu nội dung câu hỏi. Cần ít nhất 2 phương án có nội dung. Chưa có đáp án đúng (hãy tích chọn ít nhất 1 phương án).",
    };
    part.questions.push(newQ);
    state.previewState.filterOnlyErrors = false;
    updatePreviewStatsOnly();
    renderPreviewQuestions();
  }

  async function handlePublishPreview() {
    if (!state.previewState) return;
    const errBox = $("preview-publish-error");
    errBox.classList.add("hidden");

    const activePart = getActivePreviewPart();
    if (activePart) {
      activePart.title = $("preview-exam-title").value.trim() || activePart.title;
    }

    const parts = state.previewState.parts;
    const subject = $("preview-exam-subject").value.trim() || null;
    const tags = $("preview-exam-tags").value.trim() || null;
    const visRadio = document.querySelector('input[name="preview-visibility"]:checked');
    const visibility = visRadio ? visRadio.value : "public";

    if (visibility === "private" && !state.currentUser) {
      errBox.textContent = "Bạn cần đăng nhập để xuất bản bộ đề ở chế độ Riêng tư.";
      errBox.classList.remove("hidden");
      return;
    }

    // Validate all parts before sending
    for (let i = 0; i < parts.length; i += 1) {
      const part = parts[i];
      if (!part.title || !part.title.trim()) {
        errBox.textContent = `Vui lòng nhập tên cho bộ đề (Phần ${i + 1}).`;
        errBox.classList.remove("hidden");
        return;
      }
      if (!part.questions || part.questions.length === 0) {
        errBox.textContent = `Bộ đề "${part.title}" chưa có câu hỏi nào.`;
        errBox.classList.remove("hidden");
        return;
      }
      const badIndices = [];
      part.questions.forEach((q, qIdx) => {
        if (!validatePreviewQuestion(q)) {
          badIndices.push(qIdx + 1);
        }
      });
      if (badIndices.length > 0) {
        state.previewState.activePartIndex = i;
        state.previewState.filterOnlyErrors = true;
        renderPreviewPanel();
        errBox.textContent = `Còn ${badIndices.length} câu cần kiểm tra lại (Câu ${badIndices.slice(0, 8).join(", ")}${badIndices.length > 8 ? "..." : ""}). Vui lòng sửa hoặc xóa câu lỗi trước khi lưu.`;
        errBox.classList.remove("hidden");
        return;
      }
    }

    const publishBtn = $("btn-preview-publish");
    publishBtn.disabled = true;
    publishBtn.textContent = "Đang lưu bộ đề...";

    try {
      const createdItems = [];
      let totalSavedQuestions = 0;

      for (const part of parts) {
        const payloadQuestions = part.questions.map((q) => {
          const cleanOptions = {};
          Object.entries(q.options || {}).forEach(([k, v]) => {
            const trimmed = String(v || "").trim();
            if (trimmed) cleanOptions[k] = trimmed;
          });
          const validAns = (q.correct_answers || []).filter((k) => Boolean(cleanOptions[k]));
          return {
            content: q.content.trim(),
            options: cleanOptions,
            question_type: validAns.length > 1 ? "multiple" : "single",
            correct_answers: validAns,
            explanation: (q.explanation || "").trim() || null,
            image_data: q.image_data || null,
          };
        });

        const res = await apiFetch("/api/exams/from-preview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            title: part.title.trim(),
            description: (part.description || "").trim() || null,
            subject,
            tags,
            visibility,
            questions: payloadQuestions,
          }),
        });

        const items = Array.isArray(res.exams) && res.exams.length > 0
          ? res.exams
          : [{ exam_id: res.exam_id, title: res.title, total_questions: res.total_questions, visibility }];
        items.forEach((it) => createdItems.push(it));
        totalSavedQuestions += res.total_questions || payloadQuestions.length;
      }

      await loadExams();
      closePreviewPanel();

      // Auto-attach newly published exam(s) to target Collection if navigated via /create?collection=:id
      const targetColId = state.createTargetCollectionId;
      if (targetColId && createdItems.length > 0) {
        const newExamIds = createdItems.map((it) => Number(it.exam_id)).filter((n) => Number.isFinite(n) && n > 0);
        try {
          await apiFetch(`/api/collections/${targetColId}/items`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ exam_ids: newExamIds }),
          });
          clearCreateTargetCollection();
          $("upload-raw-text").value = "";
          $("upload-title").value = "";
          $("upload-subject").value = "";
          $("upload-tags").value = "";
          $("upload-file-input").value = "";
          updateSelectedFile(null);
          showToast(`Đã lưu ${createdItems.length} bộ đề mới và tự động gắn vào cuối gói!`);
          await openCollectionDetailById(targetColId);
          return;
        } catch (attachErr) {
          showToast(`Đã lưu đề nhưng chưa gắn được vào gói: ${attachErr.message}`);
        }
      }

      $("upload-success-text").textContent =
        `Xuất bản thành công ${createdItems.length} bộ đề với tổng cộng ${totalSavedQuestions} câu hỏi hợp lệ!`;

      const actionsContainer = $("upload-created-actions");
      clearChildren(actionsContainer);
      createdItems.forEach((item) => {
        const startBtn = el(
          "button",
          "px-3.5 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-xs sm:text-sm font-semibold transition-colors",
          `Làm ngay: ${item.title} (${item.total_questions} câu)`
        );
        startBtn.type = "button";
        startBtn.addEventListener("click", () => {
          openExamConfig({
            id: item.exam_id,
            title: item.title,
            description: item.description || "",
            total_questions: item.total_questions,
          });
        });
        actionsContainer.appendChild(startBtn);

        const copyBtn = el(
          "button",
          "px-3.5 py-2 rounded-lg bg-white hover:bg-[#EFECE2] text-slate-800 border border-[#DFDBD0] text-xs sm:text-sm font-semibold transition-colors",
          "Copy link chia sẻ"
        );
        copyBtn.type = "button";
        copyBtn.addEventListener("click", () => copyShareLink(item.exam_id));
        actionsContainer.appendChild(copyBtn);
      });

      $("upload-warnings-box").classList.add("hidden");
      $("upload-success-box").classList.remove("hidden");
      $("upload-raw-text").value = "";
      $("upload-title").value = "";
      $("upload-subject").value = "";
      $("upload-tags").value = "";
      $("upload-file-input").value = "";
      updateSelectedFile(null);
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      publishBtn.disabled = false;
      publishBtn.textContent =
        parts.length > 1
          ? `Lưu & Xuất bản tất cả ${parts.length} bộ đề`
          : "Lưu & Xuất bản bộ đề";
    }
  }

  // ==================== CONFIG VIEW (FR-02 / AC-02.1 + v1.1 Study Mode) ====================
  function setConfigModeTab(mode) {
    state.configMode = mode;
    const isExam = mode === "exam";
    $("panel-config-exam").classList.toggle("hidden", !isExam);
    $("panel-config-study").classList.toggle("hidden", isExam);

    $("tab-mode-exam").className = isExam
      ? "px-3 py-2.5 rounded-lg text-xs sm:text-sm font-semibold bg-white text-slate-900 shadow-sm transition"
      : "px-3 py-2.5 rounded-lg text-xs sm:text-sm font-semibold text-slate-600 hover:text-slate-900 transition";
    $("tab-mode-study").className = !isExam
      ? "px-3 py-2.5 rounded-lg text-xs sm:text-sm font-semibold bg-white text-slate-900 shadow-sm transition"
      : "px-3 py-2.5 rounded-lg text-xs sm:text-sm font-semibold text-slate-600 hover:text-slate-900 transition";
  }

  function setStudyStyle(style) {
    state.studyStyle = style;
    const isPractice = style === "practice";
    $("study-style-practice").className = isPractice
      ? "p-4 rounded-2xl border-2 border-blue-600 bg-blue-50/60 text-left space-y-1 transition-colors"
      : "p-4 rounded-2xl border-2 border-[#E5E2D9] bg-white hover:border-[#CFCBBE] text-left space-y-1 transition-colors";
    $("study-style-flashcard").className = !isPractice
      ? "p-4 rounded-2xl border-2 border-emerald-600 bg-emerald-50/60 text-left space-y-1 transition-colors"
      : "p-4 rounded-2xl border-2 border-[#E5E2D9] bg-white hover:border-[#CFCBBE] text-left space-y-1 transition-colors";
  }

  function renderStudyLimitChips(totalQuestions) {
    const container = $("study-limit-chips");
    clearChildren(container);

    const options = [{ label: `Toàn bộ (${totalQuestions} câu)`, value: null }];
    [10, 20, 30].forEach((n) => {
      if (n < totalQuestions) {
        options.push({ label: `Ngẫu nhiên ${n} câu`, value: n });
      }
    });

    if (state.studyLimit !== null && state.studyLimit >= totalQuestions) {
      state.studyLimit = null;
    }

    options.forEach((opt) => {
      const active = state.studyLimit === opt.value;
      const btn = el(
        "button",
        active
          ? "px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-slate-900 text-white border border-slate-900 transition"
          : "px-3.5 py-1.5 rounded-lg text-xs font-medium bg-white text-slate-700 border border-slate-300 hover:border-blue-500 hover:text-blue-600 transition",
        opt.label
      );
      btn.type = "button";
      btn.addEventListener("click", () => {
        state.studyLimit = opt.value;
        renderStudyLimitChips(totalQuestions);
      });
      container.appendChild(btn);
    });
  }

  function updateDurationControlsState() {
    const unlimited = $("config-unlimited-time").checked;
    $("config-duration").disabled = unlimited;
    document.querySelectorAll(".duration-preset").forEach((btn) => {
      btn.disabled = unlimited;
    });
  }

  function openExamConfig(examSummary, options = {}) {
    state.selectedExamSummary = examSummary;
    state.studyLimit = null;
    $("config-total-badge").textContent = `${examSummary.total_questions} câu hỏi`;

    const subjBadge = $("config-subject-badge");
    if (examSummary.subject) {
      subjBadge.textContent = examSummary.subject;
      subjBadge.classList.remove("hidden");
    } else {
      subjBadge.classList.add("hidden");
    }

    const tagsWrap = $("config-tags-list");
    clearChildren(tagsWrap);
    const tags = extractExamTags(examSummary);
    if (tags.length > 0) {
      tagsWrap.classList.remove("hidden");
      tagsWrap.classList.add("flex");
      tags.forEach((t) => {
        tagsWrap.appendChild(
          el("span", "px-2 py-0.5 rounded-md text-[11px] font-medium bg-slate-100 text-slate-600", `#${t}`)
        );
      });
    } else {
      tagsWrap.classList.add("hidden");
      tagsWrap.classList.remove("flex");
    }

    $("config-exam-title").textContent = examSummary.title;
    $("config-exam-desc").textContent =
      examSummary.description || "Thiết lập tùy chọn trước khi bắt đầu làm bài.";
    $("config-shuffle").checked = false;
    $("config-shuffle-options").checked = false;
    $("config-unlimited-time").checked = false;
    const suggestedMinutes = Math.max(10, Math.min(60, Math.ceil(examSummary.total_questions * 0.75)));
    $("config-duration").value = String(suggestedMinutes);
    updateDurationControlsState();
    $("config-error").classList.add("hidden");
    $("study-config-error").classList.add("hidden");
    $("study-shuffle").checked = true;
    setConfigModeTab("exam");
    setStudyStyle("practice");
    renderStudyLimitChips(examSummary.total_questions);
    showView("view-config", {
      skipHistory: Boolean(options.skipHistory),
      replaceHistory: Boolean(options.replaceHistory),
      routePath: `/exam/${examSummary.id}`,
      pageTitle: `${examSummary.title} — QuizPrep`,
    });
  }

  function shuffleArray(items) {
    const arr = items.slice();
    for (let i = arr.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [arr[i], arr[j]] = [arr[j], arr[i]];
    }
    return arr;
  }

  async function startNewExamSession() {
    if (!state.selectedExamSummary) return;
    const unlimitedTime = $("config-unlimited-time").checked;
    let totalDurationSeconds = 0;

    if (!unlimitedTime) {
      const durationMin = parseInt($("config-duration").value, 10);
      if (!Number.isFinite(durationMin) || durationMin < 1 || durationMin > 180) {
        $("config-error").textContent = "Vui lòng nhập thời gian làm bài từ 1 đến 180 phút.";
        $("config-error").classList.remove("hidden");
        return;
      }
      totalDurationSeconds = durationMin * 60;
    }

    const shuffle = $("config-shuffle").checked;
    const shuffleOptions = $("config-shuffle-options").checked;
    const startBtn = $("btn-start-exam");
    startBtn.disabled = true;
    startBtn.textContent = "Đang tải đề thi...";
    $("config-error").classList.add("hidden");

    try {
      const examDetail = await apiFetch(`/api/exams/${state.selectedExamSummary.id}`);
      const questions = shuffle ? shuffleArray(examDetail.questions) : examDetail.questions;
      const optionOrderMap = {};
      if (shuffleOptions) {
        questions.forEach((q) => {
          const origKeys = Object.keys(q.options_json || {}).sort();
          optionOrderMap[String(q.id)] = shuffleArray(origKeys);
        });
      }

      beginActiveSession({
        examId: examDetail.id,
        examTitle: examDetail.title,
        mode: "full",
        questions,
        answers: {},
        remainingSeconds: totalDurationSeconds,
        totalDurationSeconds,
        elapsedSeconds: 0,
        unlimitedTime,
        shuffle,
        shuffleOptions,
        optionOrderMap,
        locked: false,
      });
    } catch (err) {
      $("config-error").textContent = `Không thể tải đề thi: ${err.message}`;
      $("config-error").classList.remove("hidden");
    } finally {
      startBtn.disabled = false;
      startBtn.textContent = "Bắt đầu làm bài";
    }
  }

  // ==================== ACTIVE EXAM VIEW (FR-02, BRule-03) ====================
  function stopTimer() {
    if (state.timerInterval) {
      clearInterval(state.timerInterval);
      state.timerInterval = null;
    }
  }

  function updateTimerDisplay() {
    if (!state.activeSession) return;
    const box = $("exam-timer-box");

    box.classList.remove(
      "bg-slate-100",
      "text-slate-900",
      "border-slate-200",
      "bg-amber-50",
      "text-amber-700",
      "border-amber-300",
      "bg-rose-50",
      "text-rose-700",
      "border-rose-300"
    );

    if (state.activeSession.unlimitedTime) {
      box.textContent = `∞ ${formatMMSS(state.activeSession.elapsedSeconds || 0)}`;
      box.classList.add("bg-slate-100", "text-slate-900", "border-slate-200");
      return;
    }

    const sec = state.activeSession.remainingSeconds;
    box.textContent = formatMMSS(sec);

    if (sec <= 30) {
      box.classList.add("bg-rose-50", "text-rose-700", "border-rose-300");
    } else if (sec <= 120) {
      box.classList.add("bg-amber-50", "text-amber-700", "border-amber-300");
    } else {
      box.classList.add("bg-slate-100", "text-slate-900", "border-slate-200");
    }
  }

  function startTimer() {
    stopTimer();
    updateTimerDisplay();

    if (state.activeSession.unlimitedTime) {
      state.timerInterval = setInterval(() => {
        if (!state.activeSession || state.activeSession.locked) return;
        state.activeSession.elapsedSeconds = (state.activeSession.elapsedSeconds || 0) + 1;
        updateTimerDisplay();
        saveDraftToStorage();
      }, 1000);
      return;
    }

    if (state.activeSession.remainingSeconds <= 0) {
      handleTimeExpired();
      return;
    }

    state.timerInterval = setInterval(() => {
      if (!state.activeSession || state.activeSession.locked) return;
      state.activeSession.remainingSeconds = Math.max(0, state.activeSession.remainingSeconds - 1);
      updateTimerDisplay();
      saveDraftToStorage();

      if (state.activeSession.remainingSeconds === 0) {
        stopTimer();
        handleTimeExpired();
      }
    }, 1000);
  }

  function handleTimeExpired() {
    if (!state.activeSession) return;
    state.activeSession.locked = true;
    saveDraftToStorage();
    lockExamInputs(true);
    showExamBanner("Hết giờ làm bài (00:00)! Hệ thống đang tự động nộp bài...", "warning", false);
    submitExamAnswers();
  }

  function lockExamInputs(locked) {
    const inputs = $("exam-questions-container").querySelectorAll("input");
    inputs.forEach((inp) => {
      inp.disabled = locked;
    });
    $("btn-submit-exam").disabled = locked;
  }

  function showExamBanner(message, tone = "error", showRetry = false) {
    const banner = $("exam-status-banner");
    const textEl = $("exam-status-text");
    const retryBtn = $("btn-retry-submit");

    banner.classList.remove(
      "hidden",
      "bg-rose-50",
      "border-rose-200",
      "text-rose-800",
      "bg-amber-50",
      "border-amber-200",
      "text-amber-900"
    );

    if (tone === "warning") {
      banner.classList.add("bg-amber-50", "border-amber-200", "text-amber-900");
    } else {
      banner.classList.add("bg-rose-50", "border-rose-200", "text-rose-800");
    }

    textEl.textContent = message;
    retryBtn.classList.toggle("hidden", !showRetry);
    banner.classList.remove("hidden");
  }

  function hideExamBanner() {
    $("exam-status-banner").classList.add("hidden");
  }

  function beginActiveSession(session, options = {}) {
    state.activeSession = session;
    saveDraftToStorage();

    $("exam-active-title").textContent = session.examTitle;
    const modeBadge = $("exam-mode-badge");
    if (session.mode === "retry_wrong") {
      modeBadge.textContent = `Ôn lại câu sai (${session.questions.length} câu)`;
      modeBadge.classList.remove("hidden");
    } else {
      modeBadge.classList.add("hidden");
    }

    hideExamBanner();
    $("btn-submit-exam").disabled = Boolean(session.locked);
    renderExamQuestions();
    updateProgressIndicators();
    showView("view-exam", {
      skipHistory: true,
      pageTitle: `${session.examTitle} — QuizPrep`,
    });
    if (!options.skipHistory && window.location.protocol !== "file:" && window.history && window.history.pushState) {
      const examPath = `/exam/${session.examId}`;
      if (options.replaceHistory) {
        window.history.replaceState({ path: examPath }, "", examPath);
      }
      // Push a sentinel state on the same URL so Back always fires popstate and prompts confirmation
      window.history.pushState({ path: examPath, examSession: true }, "", examPath);
    }
    startTimer();
  }

  function updateProgressIndicators() {
    if (!state.activeSession) return;
    const questions = state.activeSession.questions;
    const answers = state.activeSession.answers;
    let answeredCount = 0;

    questions.forEach((q, idx) => {
      const selected = answers[String(q.id)] || [];
      const isAnswered = selected.length > 0;
      if (isAnswered) answeredCount++;

      // Update desktop & mobile nav buttons
      [`nav-d-${q.id}`, `nav-m-${q.id}`].forEach((btnId) => {
        const navBtn = $(btnId);
        if (!navBtn) return;
        navBtn.className = isAnswered
          ? "w-9 h-9 shrink-0 rounded-xl text-xs font-bold bg-blue-600 text-white hover:bg-blue-700 transition-colors"
          : "w-9 h-9 shrink-0 rounded-xl text-xs font-semibold bg-[#FAF9F5] text-slate-700 border border-[#D8D4C8] hover:border-blue-500 transition-colors";
        navBtn.setAttribute("aria-label", `Câu ${idx + 1}`);
      });
    });

    $("exam-progress-text").textContent = `Đã chọn ${answeredCount} / ${questions.length} câu`;
    $("sidebar-answered-pill").textContent = `${answeredCount}/${questions.length}`;
    const bar = $("exam-progress-bar");
    if (bar) {
      const ratio = questions.length > 0 ? answeredCount / questions.length : 0;
      bar.style.transform = `scaleX(${ratio})`;
    }
  }

  function renderExamQuestions() {
    const container = $("exam-questions-container");
    const navDesktop = $("exam-nav-desktop");
    const navMobile = $("exam-nav-mobile");
    clearChildren(container);
    clearChildren(navDesktop);
    clearChildren(navMobile);

    const session = state.activeSession;
    session.questions.forEach((q, idx) => {
      const displayNum = idx + 1;
      const qidKey = String(q.id);
      const selectedSet = new Set(session.answers[qidKey] || []);
      const isMultiple = q.question_type === "multiple";

      // Navigator buttons
      const dBtn = el("button", "", String(displayNum));
      dBtn.id = `nav-d-${q.id}`;
      dBtn.type = "button";
      const mBtn = el("button", "", String(displayNum));
      mBtn.id = `nav-m-${q.id}`;
      mBtn.type = "button";

      const scrollToQ = () => {
        const target = $(`q-card-${q.id}`);
        if (target) {
          const y = target.getBoundingClientRect().top + window.scrollY - 130;
          window.scrollTo({ top: y, behavior: "smooth" });
        }
      };
      dBtn.addEventListener("click", scrollToQ);
      mBtn.addEventListener("click", scrollToQ);
      navDesktop.appendChild(dBtn);
      navMobile.appendChild(mBtn);

      // Question card
      const card = el("article", "studio-card rounded-2xl p-4 sm:p-6 space-y-4");
      card.id = `q-card-${q.id}`;

      const header = el("div", "flex items-center justify-between gap-2 flex-wrap");
      const leftH = el("div", "flex items-center gap-2 flex-wrap");
      leftH.appendChild(
        el(
          "span",
          "inline-flex items-center px-2.5 py-1 rounded-lg text-xs font-bold bg-slate-900 text-white",
          `Câu ${displayNum}`
        )
      );
      leftH.appendChild(
        el(
          "span",
          isMultiple
            ? "inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold bg-amber-50 text-amber-800 border border-amber-200"
            : "inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold bg-[#F3F1EA] text-slate-600 border border-[#E2DFD5]",
          isMultiple ? "Chọn nhiều đáp án" : "Chọn 1 đáp án"
        )
      );
      header.appendChild(leftH);

      if (!session.flaggedIds) session.flaggedIds = [];
      const isFlagged = session.flaggedIds.includes(q.id);
      const flagBtn = el(
        "button",
        isFlagged
          ? "px-2.5 py-1 rounded-lg text-xs font-semibold bg-amber-500 text-white border border-amber-500 transition-colors"
          : "px-2.5 py-1 rounded-lg text-xs font-semibold bg-[#FAF9F5] hover:bg-amber-50 text-slate-600 hover:text-amber-800 border border-[#DFDBD0] transition-colors",
        isFlagged ? "Đã đánh dấu" : "Đánh dấu"
      );
      flagBtn.type = "button";
      flagBtn.addEventListener("click", () => {
        if (!session.flaggedIds) session.flaggedIds = [];
        const exists = session.flaggedIds.includes(q.id);
        if (exists) {
          session.flaggedIds = session.flaggedIds.filter((id) => id !== q.id);
        } else {
          session.flaggedIds.push(q.id);
        }
        const nowFlagged = !exists;
        flagBtn.textContent = nowFlagged ? "Đã đánh dấu" : "Đánh dấu";
        flagBtn.className = nowFlagged
          ? "px-2.5 py-1 rounded-lg text-xs font-semibold bg-amber-500 text-white border border-amber-500 transition-colors"
          : "px-2.5 py-1 rounded-lg text-xs font-semibold bg-[#FAF9F5] hover:bg-amber-50 text-slate-600 hover:text-amber-800 border border-[#DFDBD0] transition-colors";
        [dBtn, mBtn].forEach((nb) => {
          nb.classList.toggle("ring-2", nowFlagged);
          nb.classList.toggle("ring-amber-400", nowFlagged);
        });
        saveDraftToStorage();
      });
      if (isFlagged) {
        [dBtn, mBtn].forEach((nb) => nb.classList.add("ring-2", "ring-amber-400"));
      }
      header.appendChild(flagBtn);
      card.appendChild(header);

      const contentBox = el("div");
      renderQuestionBody(contentBox, q.content);
      card.appendChild(contentBox);

      if (q.image_data) {
        const imgBox = createQuestionImageBox(q.image_data);
        if (imgBox) card.appendChild(imgBox);
      }

      // Options (preserve original key in input.value even when option order is shuffled)
      const optionsWrap = el("div", "space-y-2.5");
      const sortedKeys = Object.keys(q.options_json || {}).sort();
      const mappedOrder =
        session.shuffleOptions &&
        session.optionOrderMap &&
        Array.isArray(session.optionOrderMap[qidKey])
          ? session.optionOrderMap[qidKey].filter((k) => Object.prototype.hasOwnProperty.call(q.options_json, k))
          : sortedKeys;
      const optionKeys = mappedOrder.length === sortedKeys.length ? mappedOrder : sortedKeys;
      const displayLetters = ["A", "B", "C", "D", "E", "F"];

      optionKeys.forEach((origKey, optIdx) => {
        const optText = q.options_json[origKey];
        const isChecked = selectedSet.has(origKey);
        const visualLabel = displayLetters[optIdx] || origKey;

        const label = el(
          "label",
          `flex items-start gap-3 p-3.5 rounded-xl border cursor-pointer transition min-h-[48px] ${
            isChecked
              ? "bg-blue-50/70 border-blue-500 ring-1 ring-blue-500"
              : "bg-white border-slate-200 hover:border-slate-300 hover:bg-slate-50"
          }`
        );

        const input = document.createElement("input");
        input.type = isMultiple ? "checkbox" : "radio";
        input.name = `question_${q.id}`;
        input.value = origKey;
        input.checked = isChecked;
        input.disabled = Boolean(session.locked);
        input.className = "mt-0.5 w-4 h-4 text-blue-600 border-slate-300 focus:ring-blue-500 shrink-0";

        input.addEventListener("change", () => {
          handleOptionChange(q.id, isMultiple, origKey, input.checked, optionsWrap);
        });

        const keyBadge = el(
          "span",
          "font-bold text-xs sm:text-sm text-slate-700 shrink-0 mt-0.5",
          `${visualLabel}.`
        );
        const textSpan = el(
          "span",
          "text-sm text-slate-800 leading-relaxed whitespace-pre-wrap break-anywhere",
          formatDisplayProse(optText)
        );

        label.appendChild(input);
        label.appendChild(keyBadge);
        label.appendChild(textSpan);
        optionsWrap.appendChild(label);
      });

      card.appendChild(optionsWrap);
      container.appendChild(card);
    });
    renderMathInElementSafe(container);
  }

  function handleOptionChange(questionId, isMultiple, optKey, checked, optionsWrap) {
    if (!state.activeSession || state.activeSession.locked) return;
    const qidKey = String(questionId);

    if (isMultiple) {
      const current = new Set(state.activeSession.answers[qidKey] || []);
      if (checked) current.add(optKey);
      else current.delete(optKey);
      state.activeSession.answers[qidKey] = Array.from(current).sort();
    } else {
      state.activeSession.answers[qidKey] = [optKey];
    }

    // Refresh visual highlight of option labels inside this card
    const labels = optionsWrap.querySelectorAll("label");
    labels.forEach((lbl) => {
      const inp = lbl.querySelector("input");
      const active = inp && inp.checked;
      lbl.className = `flex items-start gap-3 p-3.5 rounded-xl border cursor-pointer transition min-h-[48px] ${
        active
          ? "bg-blue-50/70 border-blue-500 ring-1 ring-blue-500"
          : "bg-white border-slate-200 hover:border-slate-300 hover:bg-slate-50"
      }`;
    });

    saveDraftToStorage();
    updateProgressIndicators();
  }

  // ==================== SUBMIT & NETWORK RETRY (AC-02.4, NFR-04) ====================
  function openConfirmModal(title, message, confirmLabel, onConfirm) {
    $("modal-title").textContent = title;
    $("modal-message").textContent = message;
    $("modal-confirm-btn").textContent = confirmLabel;
    state.modalConfirmCallback = onConfirm;
    $("confirm-modal").classList.remove("hidden");
  }

  function closeConfirmModal() {
    $("confirm-modal").classList.add("hidden");
    state.modalConfirmCallback = null;
  }

  function requestManualSubmit() {
    if (!state.activeSession || state.isSubmitting) return;
    const questions = state.activeSession.questions;
    const answers = state.activeSession.answers;
    const unanswered = questions.filter((q) => {
      const picked = answers[String(q.id)] || [];
      return picked.length === 0;
    }).length;

    if (unanswered > 0) {
      openConfirmModal(
        "Còn câu chưa trả lời",
        `Bạn còn ${unanswered} / ${questions.length} câu chưa chọn đáp án. Bạn có chắc chắn muốn nộp bài ngay không?`,
        "Vẫn nộp bài",
        () => submitExamAnswers()
      );
    } else {
      submitExamAnswers();
    }
  }

  async function submitExamAnswers() {
    if (!state.activeSession || state.isSubmitting) return;
    state.isSubmitting = true;
    const submitBtn = $("btn-submit-exam");
    const retryBtn = $("btn-retry-submit");
    submitBtn.disabled = true;
    retryBtn.disabled = true;
    submitBtn.textContent = "Đang chấm điểm...";

    const session = state.activeSession;
    const elapsed = session.unlimitedTime
      ? session.elapsedSeconds || 0
      : Math.max(0, session.totalDurationSeconds - session.remainingSeconds);

    const payload = {
      user_answers_json: session.answers,
      duration_seconds: elapsed,
    };
    if (session.mode === "retry_wrong") {
      payload.question_ids = session.questions.map((q) => q.id);
    }

    try {
      const result = await apiFetch(`/api/exams/${session.examId}/submit`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });

      stopTimer();
      clearDraftFromStorage();
      state.lastResult = result;
      state.lastElapsedSeconds = elapsed;
      state.resultFilter = "all";
      state.activeSession = null;
      renderResultView(false);
    } catch (err) {
      // NFR-04: Keep answers & draft intact, show Retry button
      if (!session.locked) {
        submitBtn.disabled = false;
      }
      retryBtn.disabled = false;
      showExamBanner(
        `Không thể nộp bài (${err.message}). Đáp án của bạn vẫn được lưu an toàn.`,
        "error",
        true
      );
    } finally {
      state.isSubmitting = false;
      submitBtn.textContent = "Nộp bài";
    }
  }

  // ==================== RESULT VIEW (FR-03, BRule-04) ====================
  function renderResultView(fromHistory = false) {
    const res = state.lastResult;
    if (!res) return;
    state.resultFromHistory = fromHistory;

    $("result-exam-title").textContent = res.exam_title;
    $("result-meta-text").textContent = `Mã lượt thi #${res.id} · Chấm điểm tự động theo BRule-02`;
    $("result-score").textContent = Number(res.score).toFixed(2);
    $("result-correct-ratio").textContent = `${res.correct_count} / ${res.total_questions}`;
    const accuracyPct =
      res.total_questions > 0
        ? Math.round((Number(res.correct_count) / Number(res.total_questions)) * 100)
        : 0;
    const ringEl = $("result-chart-ring");
    const pctEl = $("result-chart-pct");
    if (ringEl) {
      const circumference = 163.36;
      const offset = circumference * (1 - Math.max(0, Math.min(100, accuracyPct)) / 100);
      ringEl.setAttribute("stroke-dashoffset", offset.toFixed(2));
      ringEl.setAttribute(
        "stroke",
        accuracyPct >= 80 ? "#10B981" : accuracyPct >= 50 ? "#438CFF" : "#F43F5E"
      );
    }
    if (pctEl) pctEl.textContent = `${accuracyPct}%`;
    const durationVal =
      res.duration_seconds !== null && res.duration_seconds !== undefined
        ? res.duration_seconds
        : state.lastElapsedSeconds;
    $("result-duration-text").textContent =
      durationVal !== null && durationVal !== undefined
        ? `Thời gian: ${formatDurationWords(durationVal)}`
        : "Thời gian: Không ghi nhận";

    $("btn-result-history").classList.toggle("hidden", !fromHistory);

    const wrongCount = (res.wrong_question_ids || []).length;
    const isPerfect = wrongCount === 0 && res.total_questions > 0;
    $("result-perfect-banner").classList.toggle("hidden", !isPerfect);

    const retryWrongBtn = $("btn-retry-wrong");
    if (wrongCount > 0) {
      retryWrongBtn.textContent = `Ôn lại các câu sai (${wrongCount} câu)`;
      retryWrongBtn.classList.remove("hidden");
    } else {
      retryWrongBtn.classList.add("hidden");
    }

    setResultFilter("all");
    showView("view-result");
  }

  function setResultFilter(filterName) {
    state.resultFilter = filterName;
    document.querySelectorAll(".result-filter-btn").forEach((btn) => {
      const active = btn.dataset.filter === filterName;
      btn.className = active
        ? "result-filter-btn px-3 py-1.5 rounded-lg text-xs font-semibold bg-white text-slate-900 shadow-sm"
        : "result-filter-btn px-3 py-1.5 rounded-lg text-xs font-semibold text-slate-600 hover:text-slate-900";
    });
    renderResultDetails();
  }

  function renderResultDetails() {
    const res = state.lastResult;
    const container = $("result-details-container");
    clearChildren(container);
    if (!res || !Array.isArray(res.details)) return;

    const filtered = res.details.filter((d) => {
      if (state.resultFilter === "wrong") return !d.is_correct;
      if (state.resultFilter === "correct") return d.is_correct;
      return true;
    });

    if (filtered.length === 0) {
      container.appendChild(
        el(
          "div",
          "bg-white border border-slate-200 rounded-xl p-6 text-center text-sm text-slate-500",
          "Không có câu hỏi nào trong mục lọc này."
        )
      );
      return;
    }

    filtered.forEach((item, idx) => {
      const card = el(
        "article",
        `bg-white border rounded-2xl p-4 sm:p-6 shadow-sm space-y-4 ${
          item.is_correct ? "border-emerald-200" : "border-rose-200"
        }`
      );

      const userSet = new Set(item.user_answers || []);
      const correctSet = new Set(item.correct_answers || []);
      const isUnanswered = userSet.size === 0;

      // Card header
      const header = el("div", "flex items-center justify-between gap-2 flex-wrap");
      const leftMeta = el("div", "flex items-center gap-2");
      leftMeta.appendChild(
        el(
          "span",
          "inline-flex items-center px-2.5 py-1 rounded-lg text-xs font-bold bg-slate-900 text-white",
          `Câu ${item.order_index || idx + 1}`
        )
      );
      if (item.question_type === "multiple") {
        leftMeta.appendChild(
          el(
            "span",
            "inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold bg-amber-50 text-amber-800 border border-amber-200",
            "Nhiều đáp án"
          )
        );
      }
      header.appendChild(leftMeta);

      const rightMeta = el("div", "flex items-center gap-2 flex-wrap");
      if (item.is_correct) {
        rightMeta.appendChild(
          el(
            "span",
            "inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200",
            "Đúng"
          )
        );
      } else if (isUnanswered) {
        rightMeta.appendChild(
          el(
            "span",
            "inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold bg-rose-50 text-rose-700 border border-rose-200",
            "Bỏ trống (Sai)"
          )
        );
      } else {
        rightMeta.appendChild(
          el(
            "span",
            "inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold bg-rose-50 text-rose-700 border border-rose-200",
            "Sai"
          )
        );
      }
      const reportBtn = el(
        "button",
        "px-2.5 py-1 rounded-lg bg-[#FAF9F5] hover:bg-amber-50 text-slate-600 hover:text-amber-800 border border-[#DFDBD0] hover:border-amber-200 text-xs font-semibold transition-colors",
        "Báo lỗi câu này"
      );
      reportBtn.type = "button";
      reportBtn.addEventListener("click", () => {
        openReportModal({
          examId: res.exam_id,
          questionId: item.question_id,
          content: item.content,
          options: item.options_json || {},
        });
      });
      rightMeta.appendChild(reportBtn);
      header.appendChild(rightMeta);
      card.appendChild(header);

      // Question text (BRule-03 safe)
      const qBody = el("div");
      renderQuestionBody(qBody, item.content);
      card.appendChild(qBody);

      if (item.image_data) {
        const imgBox = createQuestionImageBox(item.image_data);
        if (imgBox) card.appendChild(imgBox);
      }

      // Options colored per AC-03.2
      const optsWrap = el("div", "space-y-2");
      const optKeys = Object.keys(item.options_json || {}).sort();
      optKeys.forEach((optKey) => {
        const isCorrectOpt = correctSet.has(optKey);
        const isUserOpt = userSet.has(optKey);

        let rowClass = "border-slate-200 bg-slate-50/50 text-slate-800";
        let tagText = "";
        let tagClass = "";

        if (isCorrectOpt && isUserOpt) {
          rowClass = "border-emerald-500 bg-emerald-50 text-emerald-950";
          tagText = "Bạn chọn đúng";
          tagClass = "bg-emerald-600 text-white";
        } else if (isCorrectOpt) {
          rowClass = "border-emerald-500 bg-emerald-50 text-emerald-950";
          tagText = "Đáp án đúng";
          tagClass = "bg-emerald-600 text-white";
        } else if (isUserOpt) {
          rowClass = "border-rose-400 bg-rose-50 text-rose-950";
          tagText = "Bạn chọn sai";
          tagClass = "bg-rose-600 text-white";
        }

        const row = el(
          "div",
          `flex flex-col sm:flex-row sm:items-center justify-between gap-2 p-3 rounded-xl border text-sm ${rowClass}`
        );
        const left = el("div", "flex items-start gap-2.5 min-w-0");
        left.appendChild(el("span", "font-bold shrink-0", `${optKey}.`));
        left.appendChild(
          el("span", "whitespace-pre-wrap break-anywhere leading-relaxed", formatDisplayProse(item.options_json[optKey]))
        );
        row.appendChild(left);

        if (tagText) {
          row.appendChild(
            el(
              "span",
              `px-2 py-0.5 rounded-md text-[11px] font-semibold shrink-0 self-start sm:self-center ${tagClass}`,
              tagText
            )
          );
        }
        optsWrap.appendChild(row);
      });
      card.appendChild(optsWrap);

      // Explanation box (BRule-04) + On-demand AI Explanation (Chặng 3)
      const expSlot = el("div");
      function renderResultExpContent(expText) {
        clearChildren(expSlot);
        if (expText) {
          const expBox = el(
            "div",
            "rounded-xl bg-amber-50 border border-amber-200 p-3.5 space-y-1"
          );
          expBox.appendChild(
            el("p", "text-xs font-semibold text-amber-900", "Lưu ý đối chiếu & Giải thích đáp án")
          );
          expBox.appendChild(
            el("p", "text-xs sm:text-sm text-amber-900 leading-relaxed whitespace-pre-wrap break-anywhere", expText)
          );
          expSlot.appendChild(expBox);
          renderMathInElementSafe(expBox);
        } else {
          const aiRow = el("div", "flex items-center gap-2 flex-wrap");
          const aiBtn = el(
            "button",
            "px-3.5 py-1.5 rounded-xl bg-blue-50 hover:bg-blue-100 text-blue-700 border border-blue-200 text-xs font-semibold transition-colors",
            "Giải thích bằng AI"
          );
          aiBtn.type = "button";
          const aiErr = el("span", "hidden text-xs text-rose-700");
          aiBtn.addEventListener("click", async () => {
            aiErr.classList.add("hidden");
            aiBtn.disabled = true;
            aiBtn.textContent = "Đang nhờ AI giải thích...";
            try {
              const resAi = await requestAiExplanation(item.question_id);
              item.explanation = resAi.explanation;
              renderResultExpContent(resAi.explanation);
            } catch (err) {
              aiErr.textContent = err.message;
              aiErr.classList.remove("hidden");
              aiBtn.disabled = false;
              aiBtn.textContent = "Giải thích bằng AI";
            }
          });
          aiRow.appendChild(aiBtn);
          aiRow.appendChild(aiErr);
          expSlot.appendChild(aiRow);
        }
      }
      renderResultExpContent(item.explanation);
      card.appendChild(expSlot);

      container.appendChild(card);
    });
    renderMathInElementSafe(container);
  }

  async function startRetryWrongSession() {
    const res = state.lastResult;
    if (!res || !res.wrong_question_ids || res.wrong_question_ids.length === 0) return;

    const btn = $("btn-retry-wrong");
    btn.disabled = true;
    btn.textContent = "Đang chuẩn bị câu sai...";

    try {
      // Fetch fresh public exam questions (without answers per NFR-03) and filter to wrong_question_ids
      const examDetail = await apiFetch(`/api/exams/${res.exam_id}`);
      const wrongSet = new Set(res.wrong_question_ids);
      const wrongQuestions = examDetail.questions.filter((q) => wrongSet.has(q.id));
      if (wrongQuestions.length === 0) {
        return;
      }

      const durationSeconds = Math.max(5, Math.ceil(wrongQuestions.length * 1)) * 60;
      beginActiveSession({
        examId: examDetail.id,
        examTitle: examDetail.title,
        mode: "retry_wrong",
        questions: wrongQuestions,
        answers: {},
        remainingSeconds: durationSeconds,
        totalDurationSeconds: durationSeconds,
        shuffle: false,
        locked: false,
      });
    } catch (err) {
      alert(`Không thể khởi tạo lượt ôn lại câu sai: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = `Ôn lại các câu sai (${res.wrong_question_ids.length} câu)`;
    }
  }

  function retakeFullExam() {
    if (!state.lastResult) return;
    const matched = state.exams.find((e) => e.id === state.lastResult.exam_id);
    openExamConfig(
      matched || {
        id: state.lastResult.exam_id,
        title: state.lastResult.exam_title,
        description: "",
        total_questions: state.lastResult.total_questions,
      }
    );
  }

  // ==================== STUDY MODE: PRACTICE & FLASHCARD (v1.1) ====================
  async function startStudySession() {
    if (!state.selectedExamSummary) return;
    const startBtn = $("btn-start-study");
    const errBox = $("study-config-error");
    errBox.classList.add("hidden");
    startBtn.disabled = true;
    startBtn.textContent = "Đang chuẩn bị nội dung học...";

    const shuffle = $("study-shuffle").checked;
    const params = new URLSearchParams({ shuffle: String(shuffle) });
    if (state.studyLimit !== null) {
      params.set("limit", String(state.studyLimit));
    }

    try {
      const data = await apiFetch(`/api/exams/${state.selectedExamSummary.id}/study?${params.toString()}`);
      if (!data.questions || data.questions.length === 0) {
        errBox.textContent = "Bộ đề này chưa có câu hỏi nào để học.";
        errBox.classList.remove("hidden");
        return;
      }

      if (state.studyStyle === "practice") {
        beginPracticeSession(data.id, data.title, data.questions);
      } else {
        beginFlashcardSession(data.id, data.title, data.questions);
      }
    } catch (err) {
      errBox.textContent = `Không thể tải chế độ học: ${err.message}`;
      errBox.classList.remove("hidden");
    } finally {
      startBtn.disabled = false;
      startBtn.textContent = "Bắt đầu học ngay";
    }
  }

  // ----- Practice Mode -----
  function beginPracticeSession(examId, examTitle, questions) {
    state.practiceSession = {
      examId,
      examTitle,
      questions,
      currentIndex: 0,
      selected: new Set(),
      checkedResult: null,
      correctCount: 0,
    };
    $("practice-exam-title").textContent = examTitle;
    $("practice-card").classList.remove("hidden");
    $("practice-summary").classList.add("hidden");
    renderCurrentPracticeQuestion();
    showView("view-practice");
  }

  function renderCurrentPracticeQuestion() {
    const ps = state.practiceSession;
    if (!ps) return;
    const total = ps.questions.length;
    const q = ps.questions[ps.currentIndex];
    const isMultiple = q.question_type === "multiple";

    $("practice-progress-label").textContent = `Câu ${ps.currentIndex + 1} / ${total}`;
    $("practice-score-label").textContent = `Đúng: ${ps.correctCount}`;
    const ratio = total > 0 ? (ps.currentIndex + (ps.checkedResult ? 1 : 0)) / total : 0;
    $("practice-progress-bar").style.transform = `scaleX(${ratio})`;

    $("practice-q-badge").textContent = `Câu ${ps.currentIndex + 1} (Gốc #${q.order_index})`;
    $("practice-q-type").textContent = isMultiple ? "Chọn nhiều đáp án" : "Chọn 1 đáp án";

    const qBody = $("practice-q-body");
    clearChildren(qBody);
    renderQuestionBody(qBody, q.content);
    if (q.image_data) {
      const imgBox = createQuestionImageBox(q.image_data);
      if (imgBox) qBody.appendChild(imgBox);
    }

    $("practice-error").classList.add("hidden");

    const feedbackBox = $("practice-feedback");
    const expBox = $("practice-explanation-box");
    const checkBtn = $("btn-practice-check");
    const nextBtn = $("btn-practice-next");

    if (ps.checkedResult) {
      feedbackBox.classList.remove("hidden", "bg-emerald-50", "border-emerald-200", "text-emerald-900", "bg-rose-50", "border-rose-200", "text-rose-900");
      if (ps.checkedResult.is_correct) {
        feedbackBox.classList.add("bg-emerald-50", "border-emerald-200", "text-emerald-900");
        $("practice-feedback-title").textContent = "Chính xác! Tuyệt vời.";
      } else {
        feedbackBox.classList.add("bg-rose-50", "border-rose-200", "text-rose-900");
        $("practice-feedback-title").textContent = `Chưa chính xác. Đáp án đúng là: ${ps.checkedResult.correct_answers.join(", ")}`;
      }
      if (ps.checkedResult.explanation) {
        $("practice-explanation-text").textContent = ps.checkedResult.explanation;
        expBox.classList.remove("hidden");
        $("practice-ai-explain-wrap").classList.add("hidden");
      } else {
        expBox.classList.add("hidden");
        $("practice-ai-explain-wrap").classList.remove("hidden");
        $("btn-practice-ai-explain").disabled = false;
        $("btn-practice-ai-explain").textContent = "Giải thích bằng AI";
      }
      checkBtn.classList.add("hidden");
      nextBtn.classList.remove("hidden");
      nextBtn.textContent = ps.currentIndex + 1 >= total ? "Xem tổng kết phiên học" : "Câu tiếp theo →";
    } else {
      feedbackBox.classList.add("hidden");
      expBox.classList.add("hidden");
      $("practice-ai-explain-wrap").classList.add("hidden");
      checkBtn.classList.remove("hidden");
      checkBtn.disabled = ps.selected.size === 0;
      nextBtn.classList.add("hidden");
    }

    // Render options
    const optsWrap = $("practice-options");
    clearChildren(optsWrap);
    const correctSet = new Set(ps.checkedResult ? ps.checkedResult.correct_answers : []);
    const optKeys = Object.keys(q.options_json || {}).sort();

    optKeys.forEach((optKey) => {
      const isSelected = ps.selected.has(optKey);
      const isChecked = Boolean(ps.checkedResult);
      const isCorrectOpt = correctSet.has(optKey);

      let cardStyle = "bg-white border-slate-200 hover:border-slate-300 hover:bg-slate-50";
      let badgeText = "";
      let badgeClass = "";

      if (isChecked) {
        if (isCorrectOpt) {
          cardStyle = "bg-emerald-50 border-emerald-500 text-emerald-950";
          badgeText = isSelected ? "Bạn chọn đúng" : "Đáp án đúng";
          badgeClass = "bg-emerald-600 text-white";
        } else if (isSelected) {
          cardStyle = "bg-rose-50 border-rose-400 text-rose-950";
          badgeText = "Bạn chọn sai";
          badgeClass = "bg-rose-600 text-white";
        } else {
          cardStyle = "bg-slate-50/60 border-slate-200 text-slate-600";
        }
      } else if (isSelected) {
        cardStyle = "bg-blue-50/70 border-blue-500 ring-1 ring-blue-500";
      }

      const label = el(
        "label",
        `flex items-start justify-between gap-3 p-3.5 rounded-xl border transition min-h-[48px] ${
          isChecked ? "cursor-default" : "cursor-pointer"
        } ${cardStyle}`
      );

      const left = el("div", "flex items-start gap-3 min-w-0");
      const input = document.createElement("input");
      input.type = isMultiple ? "checkbox" : "radio";
      input.name = "practice_option";
      input.value = optKey;
      input.checked = isSelected;
      input.disabled = isChecked;
      input.className = "mt-0.5 w-4 h-4 text-blue-600 border-slate-300 focus:ring-blue-500 shrink-0";

      input.addEventListener("change", () => {
        if (ps.checkedResult) return;
        if (isMultiple) {
          if (input.checked) ps.selected.add(optKey);
          else ps.selected.delete(optKey);
        } else {
          ps.selected = new Set([optKey]);
        }
        renderCurrentPracticeQuestion();
      });

      left.appendChild(input);
      left.appendChild(el("span", "font-bold text-xs sm:text-sm text-slate-700 shrink-0 mt-0.5", `${optKey}.`));
      left.appendChild(
        el("span", "text-sm leading-relaxed whitespace-pre-wrap break-anywhere", formatDisplayProse(q.options_json[optKey]))
      );
      label.appendChild(left);

      if (badgeText) {
        label.appendChild(
          el("span", `px-2 py-0.5 rounded-md text-[11px] font-semibold shrink-0 self-start sm:self-center ${badgeClass}`, badgeText)
        );
      }

      optsWrap.appendChild(label);
    });
    renderMathInElementSafe($("practice-card"));
  }

  async function checkPracticeAnswer() {
    const ps = state.practiceSession;
    if (!ps || ps.checkedResult || ps.selected.size === 0) return;

    const q = ps.questions[ps.currentIndex];
    const checkBtn = $("btn-practice-check");
    const errBox = $("practice-error");
    errBox.classList.add("hidden");
    checkBtn.disabled = true;
    checkBtn.textContent = "Đang kiểm tra...";

    try {
      const result = await apiFetch(`/api/exams/${ps.examId}/check-answer`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question_id: q.id,
          selected: Array.from(ps.selected),
        }),
      });
      ps.checkedResult = result;
      if (result.is_correct) {
        ps.correctCount += 1;
      }
      renderCurrentPracticeQuestion();
    } catch (err) {
      errBox.textContent = `Không thể kiểm tra đáp án: ${err.message}`;
      errBox.classList.remove("hidden");
      checkBtn.disabled = false;
    } finally {
      checkBtn.textContent = "Kiểm tra";
    }
  }

  function nextPracticeQuestion() {
    const ps = state.practiceSession;
    if (!ps) return;
    if (ps.currentIndex + 1 >= ps.questions.length) {
      $("practice-card").classList.add("hidden");
      $("practice-summary").classList.remove("hidden");
      const total = ps.questions.length;
      const pct = total > 0 ? Math.round((ps.correctCount / total) * 100) : 0;
      $("practice-summary-score").textContent = `${ps.correctCount} / ${total} câu đúng`;
      $("practice-summary-sub").textContent = `Tỷ lệ chính xác: ${pct}% trong lượt luyện tập vừa rồi.`;
      $("practice-progress-bar").style.transform = "scaleX(1)";
      return;
    }
    ps.currentIndex += 1;
    ps.selected = new Set();
    ps.checkedResult = null;
    renderCurrentPracticeQuestion();
  }

  // ----- Flashcard Mode -----
  function beginFlashcardSession(examId, examTitle, cards, allCardsOverride = null) {
    state.flashcardSession = {
      examId,
      examTitle,
      allCards: allCardsOverride || cards,
      cards,
      currentIndex: 0,
      isFlipped: false,
      knownCount: 0,
      unknownCards: [],
    };
    $("flashcard-exam-title").textContent = examTitle;
    $("flashcard-stage").classList.remove("hidden");
    $("flashcard-summary").classList.add("hidden");
    renderCurrentFlashcard();
    showView("view-flashcard");
  }

  function renderCurrentFlashcard() {
    const fc = state.flashcardSession;
    if (!fc) return;
    const total = fc.cards.length;
    const card = fc.cards[fc.currentIndex];

    $("flashcard-progress-label").textContent = `Thẻ ${fc.currentIndex + 1} / ${total}`;
    $("flashcard-known-label").textContent = `Đã nhớ: ${fc.knownCount}`;
    $("flashcard-unknown-label").textContent = `Chưa nhớ: ${fc.unknownCards.length}`;
    $("flashcard-progress-bar").style.transform = `scaleX(${total > 0 ? fc.currentIndex / total : 0})`;

    $("flashcard-inner").classList.toggle("is-flipped", fc.isFlipped);

    // Front face
    $("fc-front-badge").textContent = `Thẻ ${fc.currentIndex + 1} / ${total}`;
    const frontBody = $("fc-front-body");
    clearChildren(frontBody);
    renderQuestionBody(frontBody, card.content);
    if (card.image_data) {
      const imgBox = createQuestionImageBox(card.image_data, true);
      if (imgBox) frontBody.appendChild(imgBox);
    }

    const frontOpts = $("fc-front-options");
    clearChildren(frontOpts);
    const optKeys = Object.keys(card.options_json || {}).sort();
    optKeys.forEach((optKey) => {
      const optRow = el(
        "div",
        "flex items-start gap-2 px-3 py-2 rounded-lg bg-slate-50 border border-slate-200 text-xs sm:text-sm text-slate-700"
      );
      optRow.appendChild(el("span", "font-bold shrink-0", `${optKey}.`));
      optRow.appendChild(
        el("span", "whitespace-pre-wrap break-anywhere leading-relaxed", formatDisplayProse(card.options_json[optKey]))
      );
      frontOpts.appendChild(optRow);
    });

    // Back face
    const firstPromptLine = String(card.content || "").split("\n")[0] || "";
    $("fc-back-prompt").textContent = firstPromptLine;

    const backAnswers = $("fc-back-answers");
    clearChildren(backAnswers);
    (card.correct_answers || []).forEach((ansKey) => {
      const ansText = (card.options_json && card.options_json[ansKey]) || "";
      const pill = el(
        "div",
        "flex items-start gap-2.5 p-3.5 rounded-xl bg-emerald-500/20 border border-emerald-400/40 text-emerald-100 text-sm"
      );
      pill.appendChild(el("span", "font-extrabold text-emerald-300 shrink-0", `${ansKey}.`));
      pill.appendChild(el("span", "whitespace-pre-wrap break-anywhere leading-relaxed", ansText));
      backAnswers.appendChild(pill);
    });

    const expWrap = $("fc-back-explanation");
    if (card.explanation) {
      $("fc-back-exp-text").textContent = card.explanation;
      expWrap.classList.remove("hidden");
      $("fc-back-ai-wrap").classList.add("hidden");
    } else {
      expWrap.classList.add("hidden");
      $("fc-back-ai-wrap").classList.remove("hidden");
      $("btn-fc-ai-explain").disabled = false;
      $("btn-fc-ai-explain").textContent = "Giải thích bằng AI";
    }
    renderMathInElementSafe($("flashcard-stage"));
  }

  function flipFlashcard() {
    const fc = state.flashcardSession;
    if (!fc || state.currentView !== "view-flashcard" || !$("flashcard-summary").classList.contains("hidden")) {
      return;
    }
    fc.isFlipped = !fc.isFlipped;
    $("flashcard-inner").classList.toggle("is-flipped", fc.isFlipped);
  }

  function rateFlashcard(known) {
    const fc = state.flashcardSession;
    if (!fc) return;
    const currentCard = fc.cards[fc.currentIndex];
    if (known) {
      fc.knownCount += 1;
    } else {
      fc.unknownCards.push(currentCard);
    }

    if (fc.currentIndex + 1 >= fc.cards.length) {
      $("flashcard-stage").classList.add("hidden");
      $("flashcard-summary").classList.remove("hidden");
      $("flashcard-progress-bar").style.transform = "scaleX(1)";
      $("flashcard-known-label").textContent = `Đã nhớ: ${fc.knownCount}`;
      $("flashcard-unknown-label").textContent = `Chưa nhớ: ${fc.unknownCards.length}`;

      $("fc-summary-title").textContent = `Đã nhớ ${fc.knownCount} / ${fc.cards.length} thẻ`;
      const retryBtn = $("btn-fc-retry-unknown");
      if (fc.unknownCards.length > 0) {
        $("fc-summary-sub").textContent = `Còn ${fc.unknownCards.length} thẻ chưa nhớ. Bạn có thể bấm nút bên dưới để ôn lại ngay.`;
        retryBtn.textContent = `Ôn lại các thẻ chưa nhớ (${fc.unknownCards.length} thẻ)`;
        retryBtn.classList.remove("hidden");
      } else {
        $("fc-summary-sub").textContent = "Tuyệt vời! Bạn đã ghi nhớ toàn bộ các thẻ trong lượt học này.";
        retryBtn.classList.add("hidden");
      }
      return;
    }

    fc.currentIndex += 1;
    fc.isFlipped = false;
    renderCurrentFlashcard();
  }

  // ==================== AUTH MODAL & USER SESSION (v1.2) ====================
  function updateAuthHeaderUI() {
    const isLoggedIn = Boolean(state.currentUser);
    $("auth-guest-actions").classList.toggle("hidden", isLoggedIn);
    $("auth-guest-actions").classList.toggle("flex", !isLoggedIn);
    $("auth-user-actions").classList.toggle("hidden", !isLoggedIn);
    $("auth-user-actions").classList.toggle("flex", isLoggedIn);

    const avatarEl = $("header-user-avatar");
    const initEl = $("sidebar-user-initial");
    const emailEl = $("sidebar-user-email");
    const greetEl = $("dashboard-greeting");
    const setNameEl = $("settings-account-name");
    const setEmailEl = $("settings-account-email");
    const setBtnEl = $("btn-settings-auth-action");

    if (isLoggedIn) {
      const fullName = state.currentUser.full_name || "Học viên";
      $("header-user-name").textContent = fullName;
      if (emailEl) emailEl.textContent = state.currentUser.email || "";
      if (greetEl) greetEl.textContent = `Xin chào, ${fullName}!`;
      if (setNameEl) setNameEl.textContent = fullName;
      if (setEmailEl) setEmailEl.textContent = state.currentUser.email || "";
      if (setBtnEl) setBtnEl.textContent = "Đăng xuất";
      if ($("tab-lib-mine")) $("tab-lib-mine").classList.remove("hidden");
      if ($("tab-col-mine")) $("tab-col-mine").classList.remove("hidden");

      if (state.currentUser.avatar_url) {
        avatarEl.src = state.currentUser.avatar_url;
        avatarEl.alt = fullName;
        avatarEl.classList.remove("hidden");
        if (initEl) initEl.classList.add("hidden");
      } else {
        avatarEl.removeAttribute("src");
        avatarEl.classList.add("hidden");
        if (initEl) {
          initEl.textContent = fullName.trim().charAt(0).toUpperCase() || "U";
          initEl.classList.remove("hidden");
        }
      }
    } else {
      $("header-user-name").textContent = "";
      if (emailEl) emailEl.textContent = "";
      if (greetEl) greetEl.textContent = "Chào mừng trở lại!";
      if (setNameEl) setNameEl.textContent = "Chế độ Khách";
      if (setEmailEl) setEmailEl.textContent = "Đăng nhập để đồng bộ lịch sử làm bài và quản lý bộ đề riêng tư.";
      if (setBtnEl) setBtnEl.textContent = "Đăng nhập ngay";
      if ($("tab-lib-mine")) $("tab-lib-mine").classList.add("hidden");
      if (state.libraryScope === "mine") setLibraryScope("all");
      if ($("tab-col-mine")) $("tab-col-mine").classList.add("hidden");
      if (state.collectionScope === "mine") setCollectionScope("all");

      avatarEl.removeAttribute("src");
      avatarEl.classList.add("hidden");
      if (initEl) initEl.classList.remove("hidden");
    }

    if (state.exams.length > 0) {
      renderExamsGrid(getFilteredExams());
    }
    if (state.collections.length > 0) {
      renderCollectionsGrid(getFilteredCollections());
    }
    if (state.currentView === "view-collection-detail" && state.activeCollection) {
      renderCollectionDetail(state.activeCollection);
    }
    syncPreviewVisibilityLock();
    loadDashboardHistorySummary();
  }

  async function loadAuthConfig() {
    try {
      const cfg = await apiFetch("/api/auth/config");
      state.googleClientId = (cfg && cfg.google_client_id) || "";
      renderGoogleSignInButton();
    } catch (_) {
      state.googleClientId = "";
    }
  }

  async function handleGoogleCredentialResponse(response) {
    const errBox = $("google-signin-error");
    errBox.classList.add("hidden");
    if (!response || !response.credential) {
      errBox.textContent = "Không nhận được mã xác thực từ Google.";
      errBox.classList.remove("hidden");
      return;
    }

    try {
      const data = await apiFetch("/api/auth/google", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ credential: response.credential }),
      });
      setAuthToken(data.access_token);
      state.currentUser = data.user;
      updateAuthHeaderUI();
      loadExams();
      closeAuthModal();
    } catch (err) {
      errBox.textContent = err.message || "Đăng nhập Google thất bại.";
      errBox.classList.remove("hidden");
    }
  }

  function renderGoogleSignInButton(attempt = 0) {
    const container = $("google-signin-btn");
    const unconfigured = $("google-signin-unconfigured");
    if (!container) return;

    if (!state.googleClientId) {
      clearChildren(container);
      container.classList.add("hidden");
      unconfigured.classList.remove("hidden");
      return;
    }

    container.classList.remove("hidden");
    unconfigured.classList.add("hidden");

    const gsi = window.google && window.google.accounts && window.google.accounts.id;
    if (!gsi) {
      if (attempt < 15) {
        setTimeout(() => renderGoogleSignInButton(attempt + 1), 250);
      }
      return;
    }

    if (!state.googleInitialized) {
      gsi.initialize({
        client_id: state.googleClientId,
        callback: handleGoogleCredentialResponse,
      });
      state.googleInitialized = true;
    }

    clearChildren(container);
    const parentWidth = (container.parentElement && container.parentElement.clientWidth) || 0;
    const viewportCap = Math.max(200, window.innerWidth - 112);
    const targetWidth = parentWidth > 0 ? Math.min(parentWidth, viewportCap) : viewportCap;
    const btnWidth = Math.min(340, Math.max(200, Math.floor(targetWidth)));
    gsi.renderButton(container, {
      theme: "outline",
      size: window.innerWidth < 400 ? "medium" : "large",
      width: btnWidth,
      text: "signin_with",
      locale: "vi",
    });
  }

  async function loadCurrentUser() {
    const token = getAuthToken();
    if (!token) {
      state.currentUser = null;
      updateAuthHeaderUI();
      return;
    }
    try {
      const user = await apiFetch("/api/auth/me");
      state.currentUser = user;
    } catch (_) {
      setAuthToken("");
      state.currentUser = null;
    }
    updateAuthHeaderUI();
  }

  function setAuthModalMode(mode, emailOpt = "") {
    $("login-error").classList.add("hidden");
    $("login-success").classList.add("hidden");
    $("btn-login-goto-otp").classList.add("hidden");
    $("register-error").classList.add("hidden");
    $("google-signin-error").classList.add("hidden");
    $("otp-error").classList.add("hidden");
    $("otp-info").classList.add("hidden");
    $("forgot-error").classList.add("hidden");
    $("reset-error").classList.add("hidden");
    $("reset-info").classList.add("hidden");

    const showTabsAndGoogle = mode === "login" || mode === "register";
    $("auth-tabs").classList.toggle("hidden", !showTabsAndGoogle);
    $("auth-google-section").classList.toggle("hidden", !showTabsAndGoogle);
    $("form-login").classList.toggle("hidden", mode !== "login");
    $("form-register").classList.toggle("hidden", mode !== "register");
    $("form-verify-otp").classList.toggle("hidden", mode !== "otp");
    $("form-forgot-password").classList.toggle("hidden", mode !== "forgot");
    $("form-reset-password").classList.toggle("hidden", mode !== "reset");

    if (mode === "otp") {
      $("auth-modal-title").textContent = "Xác thực OTP";
      if (emailOpt) state.pendingOtpEmail = emailOpt;
      $("otp-target-info").textContent =
        `Nhập mã OTP 6 chữ số đã được gửi tới email: ${state.pendingOtpEmail} (hiệu lực 5 phút).`;
      $("otp-code-input").value = "";
      return;
    }

    if (mode === "forgot") {
      $("auth-modal-title").textContent = "Quên mật khẩu";
      if (emailOpt) $("forgot-email").value = emailOpt;
      return;
    }

    if (mode === "reset") {
      $("auth-modal-title").textContent = "Đặt lại mật khẩu";
      if (emailOpt) state.forgotEmail = emailOpt;
      $("reset-target-info").textContent =
        `Nhập mã OTP 6 số đã gửi tới ${state.forgotEmail} và mật khẩu mới.`;
      $("reset-otp-input").value = "";
      $("reset-new-password").value = "";
      return;
    }

    $("auth-modal-title").textContent = "Tài khoản QuizPrep";
    const isLogin = mode === "login";
    $("auth-tab-login").className = isLogin
      ? "px-3 py-2 rounded-lg text-xs sm:text-sm font-semibold bg-white text-slate-900 shadow-sm transition"
      : "px-3 py-2 rounded-lg text-xs sm:text-sm font-semibold text-slate-600 hover:text-slate-900 transition";
    $("auth-tab-register").className = !isLogin
      ? "px-3 py-2 rounded-lg text-xs sm:text-sm font-semibold bg-white text-slate-900 shadow-sm transition"
      : "px-3 py-2 rounded-lg text-xs sm:text-sm font-semibold text-slate-600 hover:text-slate-900 transition";
  }

  function openAuthModal(mode = "login", emailOpt = "") {
    setAuthModalMode(mode, emailOpt);
    $("auth-modal").classList.remove("hidden");
    if (mode === "login" || mode === "register") {
      renderGoogleSignInButton();
    }
  }

  function closeAuthModal() {
    $("auth-modal").classList.add("hidden");
  }

  async function handleLoginSubmit(event) {
    event.preventDefault();
    const errBox = $("login-error");
    const errText = $("login-error-text");
    const gotoOtpBtn = $("btn-login-goto-otp");
    const submitBtn = $("btn-login-submit");

    errBox.classList.add("hidden");
    gotoOtpBtn.classList.add("hidden");
    submitBtn.disabled = true;
    submitBtn.textContent = "Đang đăng nhập...";

    const email = $("login-email").value.trim().toLowerCase();
    const password = $("login-password").value;

    try {
      const data = await apiFetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      });
      setAuthToken(data.access_token);
      state.currentUser = data.user;
      updateAuthHeaderUI();
      loadExams();
      $("form-login").reset();
      closeAuthModal();
    } catch (err) {
      errText.textContent = err.message;
      errBox.classList.remove("hidden");
      if (err.status === 403) {
        state.pendingOtpEmail = email;
        gotoOtpBtn.classList.remove("hidden");
      }
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Đăng nhập";
    }
  }

  async function handleRegisterSubmit(event) {
    event.preventDefault();
    const errBox = $("register-error");
    const submitBtn = $("btn-register-submit");
    errBox.classList.add("hidden");
    submitBtn.disabled = true;
    submitBtn.textContent = "Đang gửi mã OTP...";

    const fullName = $("register-fullname").value.trim();
    const email = $("register-email").value.trim().toLowerCase();
    const password = $("register-password").value;

    try {
      const res = await apiFetch("/api/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          full_name: fullName,
          email,
          password,
        }),
      });
      state.pendingOtpEmail = res.email || email;
      setAuthModalMode("otp", state.pendingOtpEmail);
      $("otp-info").textContent = res.message || "Mã OTP đã được gửi tới email của bạn.";
      $("otp-info").classList.remove("hidden");
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Đăng ký & Nhận mã OTP";
    }
  }

  async function handleVerifyOtpSubmit(event) {
    event.preventDefault();
    const errBox = $("otp-error");
    const infoBox = $("otp-info");
    const submitBtn = $("btn-verify-otp-submit");
    errBox.classList.add("hidden");
    infoBox.classList.add("hidden");

    const otpCode = $("otp-code-input").value.trim();
    if (!/^\d{6}$/.test(otpCode)) {
      errBox.textContent = "Vui lòng nhập đủ 6 chữ số mã OTP.";
      errBox.classList.remove("hidden");
      return;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = "Đang xác thực...";

    try {
      const data = await apiFetch("/api/auth/verify-otp", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: state.pendingOtpEmail,
          otp_code: otpCode,
        }),
      });
      setAuthToken(data.access_token);
      state.currentUser = data.user;
      updateAuthHeaderUI();
      loadExams();
      $("form-register").reset();
      $("form-verify-otp").reset();
      closeAuthModal();
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Xác nhận mã OTP";
    }
  }

  async function handleResendOtp() {
    if (!state.pendingOtpEmail) return;
    const btn = $("btn-resend-otp");
    const errBox = $("otp-error");
    const infoBox = $("otp-info");
    errBox.classList.add("hidden");
    infoBox.classList.add("hidden");
    btn.disabled = true;
    btn.textContent = "Đang gửi lại...";

    try {
      const res = await apiFetch("/api/auth/resend-otp", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: state.pendingOtpEmail }),
      });
      infoBox.textContent = res.message || "Đã gửi lại mã OTP mới.";
      infoBox.classList.remove("hidden");
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Gửi lại mã OTP";
    }
  }

  async function handleForgotPasswordSubmit(event) {
    event.preventDefault();
    const errBox = $("forgot-error");
    const submitBtn = $("btn-forgot-submit");
    errBox.classList.add("hidden");

    const email = $("forgot-email").value.trim().toLowerCase();
    submitBtn.disabled = true;
    submitBtn.textContent = "Đang gửi mã OTP...";

    try {
      const res = await apiFetch("/api/auth/forgot-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email }),
      });
      state.forgotEmail = res.email || email;
      setAuthModalMode("reset", state.forgotEmail);
      $("reset-info").textContent = res.message || "Mã OTP đã được gửi tới email của bạn.";
      $("reset-info").classList.remove("hidden");
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Gửi mã OTP đặt lại mật khẩu";
    }
  }

  async function handleResetPasswordSubmit(event) {
    event.preventDefault();
    const errBox = $("reset-error");
    const infoBox = $("reset-info");
    const submitBtn = $("btn-reset-submit");
    errBox.classList.add("hidden");
    infoBox.classList.add("hidden");

    const otpCode = $("reset-otp-input").value.trim();
    const newPassword = $("reset-new-password").value;
    if (!/^\d{6}$/.test(otpCode)) {
      errBox.textContent = "Vui lòng nhập đủ 6 chữ số mã OTP.";
      errBox.classList.remove("hidden");
      return;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = "Đang đặt lại mật khẩu...";

    try {
      const res = await apiFetch("/api/auth/reset-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: state.forgotEmail,
          otp_code: otpCode,
          new_password: newPassword,
        }),
      });
      setAuthModalMode("login");
      $("login-email").value = state.forgotEmail;
      $("login-password").value = "";
      $("login-success").textContent =
        res.message || "Đặt lại mật khẩu thành công! Vui lòng đăng nhập.";
      $("login-success").classList.remove("hidden");
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Đặt lại mật khẩu";
    }
  }

  async function handleResendResetOtp() {
    if (!state.forgotEmail) return;
    const btn = $("btn-reset-resend");
    const errBox = $("reset-error");
    const infoBox = $("reset-info");
    errBox.classList.add("hidden");
    infoBox.classList.add("hidden");
    btn.disabled = true;
    btn.textContent = "Đang gửi lại...";

    try {
      const res = await apiFetch("/api/auth/forgot-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: state.forgotEmail }),
      });
      infoBox.textContent = res.message || "Đã gửi lại mã OTP mới.";
      infoBox.classList.remove("hidden");
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Gửi lại mã OTP";
    }
  }

  function handleLogout() {
    setAuthToken("");
    state.currentUser = null;
    updateAuthHeaderUI();
    loadExams();
    if (state.currentView === "view-history" || state.currentView === "view-manage-exam") {
      goHome();
    }
  }

  // ==================== PROFILE & HISTORY VIEW (v1.2) ====================
  function formatDateTimeVN(isoStr) {
    if (!isoStr) return "--";
    try {
      const date = new Date(isoStr);
      return date.toLocaleString("vi-VN", {
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch (_) {
      return String(isoStr);
    }
  }

  async function openHistoryView(options = {}) {
    if (!state.currentUser) {
      openAuthModal("login");
      return;
    }
    stopTimer();
    $("history-user-name").textContent = state.currentUser.full_name;
    $("history-user-email").textContent = state.currentUser.email;
    const histAvatar = $("history-user-avatar");
    if (state.currentUser.avatar_url) {
      histAvatar.src = state.currentUser.avatar_url;
      histAvatar.alt = state.currentUser.full_name;
      histAvatar.classList.remove("hidden");
    } else {
      histAvatar.removeAttribute("src");
      histAvatar.classList.add("hidden");
    }
    showView("view-history", {
      skipHistory: Boolean(options.skipHistory),
      replaceHistory: Boolean(options.replaceHistory),
    });
    await loadHistoryList();
  }

  async function loadHistoryList() {
    const loading = $("history-loading");
    const errBox = $("history-error");
    const listEl = $("history-list");
    loading.classList.remove("hidden");
    errBox.classList.add("hidden");
    clearChildren(listEl);

    try {
      const items = await apiFetch("/api/me/history");
      $("history-count-badge").textContent = `${items.length} lượt nộp bài`;

      const analyticsGrid = $("history-analytics-grid");
      if (!items || items.length === 0) {
        if (analyticsGrid) analyticsGrid.classList.add("hidden");
        listEl.appendChild(
          el(
            "div",
            "bg-white border border-slate-200 rounded-2xl p-6 text-center text-sm text-slate-500",
            "Bạn chưa có lượt nộp bài nào khi đăng nhập. Hãy chọn một bộ đề ở Kho đề thi để thi thử!"
          )
        );
        return;
      }

      if (analyticsGrid) {
        analyticsGrid.classList.remove("hidden");
        renderScoreAreaChart($("history-chart-svg"), items);
        renderHistoryWeakTopics(items);
      }

      items.forEach((item) => {
        const card = el(
          "article",
          "bg-white border border-slate-200 hover:border-blue-300 rounded-2xl p-4 sm:p-5 shadow-sm transition flex flex-col sm:flex-row sm:items-center justify-between gap-4"
        );

        const left = el("div", "space-y-1.5 min-w-0");
        left.appendChild(
          el("h4", "text-sm sm:text-base font-bold text-slate-900 break-anywhere", item.exam_title)
        );
        const meta = el("div", "flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-500");
        meta.appendChild(el("span", "", `Nộp lúc: ${formatDateTimeVN(item.submitted_at)}`));
        meta.appendChild(el("span", "", `Đúng: ${item.correct_count}/${item.total_questions} câu`));
        meta.appendChild(
          el(
            "span",
            "",
            item.duration_seconds !== null && item.duration_seconds !== undefined
              ? `Thời gian: ${formatDurationWords(item.duration_seconds)}`
              : "Thời gian: --"
          )
        );
        left.appendChild(meta);

        const right = el("div", "flex items-center justify-between sm:justify-end gap-3 shrink-0");
        const scoreBadge = el(
          "span",
          "px-3 py-1 rounded-xl bg-blue-50 border border-blue-200 text-blue-700 font-extrabold text-sm tabular-nums",
          `${Number(item.score).toFixed(2)} / 10`
        );
        const detailBtn = el(
          "button",
          "px-3.5 py-2 rounded-xl bg-slate-900 hover:bg-blue-600 text-white text-xs sm:text-sm font-semibold transition",
          "Xem chi tiết →"
        );
        detailBtn.type = "button";
        detailBtn.addEventListener("click", () => openHistoryAttemptDetail(item.attempt_id, detailBtn));

        right.appendChild(scoreBadge);
        right.appendChild(detailBtn);
        card.appendChild(left);
        card.appendChild(right);
        listEl.appendChild(card);
      });
    } catch (err) {
      if (err.status === 401) {
        handleLogout();
        openAuthModal("login");
        return;
      }
      errBox.textContent = `Không thể tải lịch sử làm bài: ${err.message}`;
      errBox.classList.remove("hidden");
    } finally {
      loading.classList.add("hidden");
    }
  }

  async function openHistoryAttemptDetail(attemptId, triggerBtn) {
    const errBox = $("history-error");
    errBox.classList.add("hidden");
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.textContent = "Đang tải...";
    }
    try {
      const detail = await apiFetch(`/api/me/history/${attemptId}`);
      state.lastResult = detail;
      state.lastElapsedSeconds = detail.duration_seconds;
      state.resultFilter = "all";
      renderResultView(true);
    } catch (err) {
      errBox.textContent = `Không thể mở chi tiết bài làm: ${err.message}`;
      errBox.classList.remove("hidden");
      if (triggerBtn) {
        triggerBtn.disabled = false;
        triggerBtn.textContent = "Xem chi tiết →";
      }
    }
  }

  // ==================== REALTIME ANALYTICS HEARTBEAT ====================
  function getOrCreateAnalyticsSessionId() {
    try {
      const existing = sessionStorage.getItem(ANALYTICS_SESSION_KEY);
      if (existing && existing.trim()) return existing.trim();
      let generated = "";
      if (window.crypto && typeof window.crypto.randomUUID === "function") {
        generated = window.crypto.randomUUID();
      } else {
        generated = `qp-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 11)}`;
      }
      sessionStorage.setItem(ANALYTICS_SESSION_KEY, generated);
      return generated;
    } catch (_) {
      return `qp-mem-${Date.now().toString(36)}`;
    }
  }

  async function sendAnalyticsPing() {
    if (document.hidden) return;
    const sessionId = getOrCreateAnalyticsSessionId();
    state.lastPingAt = Date.now();
    try {
      await fetch(`${API_BASE}/api/analytics/ping`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId }),
      });
    } catch (_) {
      // Silent fail — never interrupt user exam experience
    }
  }

  function initAnalyticsHeartbeat() {
    sendAnalyticsPing();
    if (state.analyticsTimer) clearInterval(state.analyticsTimer);
    state.analyticsTimer = setInterval(() => {
      if (!document.hidden) {
        sendAnalyticsPing();
      }
    }, 30000);

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && Date.now() - state.lastPingAt >= 15000) {
        sendAnalyticsPing();
      }
    });
  }

  // ==================== MANAGE / EDIT EXAM VIEW (v1.3 — OWNER ONLY ON USER PAGE) ====================
  async function openManageExam(examId) {
    if (!state.currentUser) {
      openAuthModal("login");
      return;
    }
    const summary = state.exams.find((e) => e.id === examId);
    if (
      summary &&
      (summary.owner_id === null ||
        summary.owner_id === undefined ||
        Number(summary.owner_id) !== Number(state.currentUser.id))
    ) {
      showToast("Bạn chỉ có thể sửa các bộ đề do tài khoản của bạn tạo.");
      return;
    }
    stopTimer();
    $("manage-exam-status").classList.add("hidden");
    $("manage-error").classList.add("hidden");
    $("manage-loading").classList.remove("hidden");
    clearChildren($("manage-questions-list"));
    showView("view-manage-exam");

    try {
      const data = await apiFetch(`/api/exams/${examId}/study?shuffle=false`);
      state.manageExam = data;
      $("manage-total-badge").textContent = `${data.total_questions} câu hỏi`;
      $("manage-exam-title").value = data.title || "";
      $("manage-exam-subject").value = data.subject || "";
      $("manage-exam-tags").value = data.tags || "";
      $("manage-exam-visibility").value = data.visibility || "public";
      $("manage-exam-desc").value = data.description || "";
      renderManageQuestions(data.questions || []);
    } catch (err) {
      $("manage-error").textContent = `Không thể tải dữ liệu chỉnh sửa đề: ${err.message}`;
      $("manage-error").classList.remove("hidden");
    } finally {
      $("manage-loading").classList.add("hidden");
    }
  }

  function renderManageQuestions(questions) {
    const container = $("manage-questions-list");
    clearChildren(container);

    if (!questions || questions.length === 0) {
      container.appendChild(
        el(
          "div",
          "bg-white border border-slate-200 rounded-2xl p-6 text-center text-sm text-slate-500",
          "Bộ đề này chưa còn câu hỏi nào."
        )
      );
      return;
    }

    questions.forEach((q, idx) => {
      const card = el("article", "bg-white border border-slate-200 rounded-2xl p-4 sm:p-6 shadow-sm space-y-4");
      card.id = `manage-q-card-${q.id}`;

      const topRow = el("div", "flex items-center justify-between gap-2 flex-wrap");
      topRow.appendChild(
        el(
          "span",
          "inline-flex items-center px-2.5 py-1 rounded-lg text-xs font-bold bg-slate-900 text-white",
          `Câu ${idx + 1} (ID #${q.id})`
        )
      );
      const deleteBtn = el(
        "button",
        "px-3 py-1 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-semibold transition",
        "Xóa câu hỏi"
      );
      deleteBtn.type = "button";
      topRow.appendChild(deleteBtn);
      card.appendChild(topRow);

      // Content textarea
      const contentGroup = el("div", "space-y-1");
      contentGroup.appendChild(el("label", "block text-xs font-semibold text-slate-700", "Nội dung câu hỏi"));
      const contentInput = document.createElement("textarea");
      contentInput.rows = 3;
      contentInput.value = q.content || "";
      contentInput.className =
        "w-full px-3 py-2 rounded-xl border border-slate-300 text-xs sm:text-sm font-mono focus:outline-none focus:ring-2 focus:ring-blue-500";
      contentGroup.appendChild(contentInput);
      card.appendChild(contentGroup);

      // Question image preview + upload/remove (Chặng 4)
      let currentImageData = q.image_data || null;
      const mImgWrap = el("div", "space-y-2");
      const mImgPreview = el("div");
      const mImgCtrl = el("div", "flex flex-wrap items-center gap-2");
      const mImgId = `manage-q-img-${q.id}`;
      const mImgLbl = el(
        "label",
        "inline-flex items-center px-3 py-1.5 rounded-xl bg-[#FAF9F5] hover:bg-[#EFECE2] text-slate-700 border border-[#DFDBD0] text-xs font-semibold cursor-pointer transition-colors",
        currentImageData ? "Đổi ảnh minh họa" : "+ Thêm ảnh minh họa"
      );
      mImgLbl.setAttribute("for", mImgId);
      const mImgInp = document.createElement("input");
      mImgInp.type = "file";
      mImgInp.id = mImgId;
      mImgInp.accept = "image/*";
      mImgInp.className = "hidden";
      const mImgDel = el(
        "button",
        currentImageData
          ? "px-3 py-1.5 rounded-xl bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-semibold transition-colors"
          : "hidden px-3 py-1.5 rounded-xl bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-semibold transition-colors",
        "Xóa ảnh"
      );
      mImgDel.type = "button";
      function renderManageImg() {
        clearChildren(mImgPreview);
        if (currentImageData) {
          const box = createQuestionImageBox(currentImageData);
          if (box) mImgPreview.appendChild(box);
          mImgLbl.textContent = "Đổi ảnh minh họa";
          mImgDel.classList.remove("hidden");
        } else {
          mImgLbl.textContent = "+ Thêm ảnh minh họa";
          mImgDel.classList.add("hidden");
        }
      }
      mImgInp.addEventListener("change", async (e) => {
        const f = e.target.files && e.target.files[0];
        if (!f) return;
        try {
          currentImageData = await compressImageFileClient(f);
          renderManageImg();
        } catch (err) {
          showToast(err.message);
        } finally {
          mImgInp.value = "";
        }
      });
      mImgDel.addEventListener("click", () => {
        currentImageData = null;
        renderManageImg();
      });
      mImgCtrl.appendChild(mImgLbl);
      mImgCtrl.appendChild(mImgInp);
      mImgCtrl.appendChild(mImgDel);
      mImgWrap.appendChild(mImgPreview);
      mImgWrap.appendChild(mImgCtrl);
      renderManageImg();
      card.appendChild(mImgWrap);

      // Options + correct answer checkboxes
      const optsGroup = el("div", "space-y-2");
      optsGroup.appendChild(
        el("p", "text-xs font-semibold text-slate-700", "Các phương án & Đáp án đúng (tích chọn để đánh dấu đúng)")
      );
      const optInputs = {};
      const correctChecks = {};
      const correctSet = new Set(q.correct_answers || []);
      const optKeys = Object.keys(q.options_json || {}).sort();

      optKeys.forEach((key) => {
        const row = el("div", "flex items-center gap-2");
        const chkLabel = el("label", "flex items-center gap-1.5 px-2.5 py-2 rounded-xl bg-slate-100 border border-slate-200 cursor-pointer shrink-0");
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.checked = correctSet.has(key);
        chk.className = "w-4 h-4 text-emerald-600 rounded border-slate-300 focus:ring-emerald-500";
        chkLabel.appendChild(chk);
        chkLabel.appendChild(el("span", "text-xs font-bold text-slate-800", key));
        correctChecks[key] = chk;

        const inp = document.createElement("input");
        inp.type = "text";
        inp.value = q.options_json[key] || "";
        inp.className =
          "flex-1 min-w-0 px-3 py-2 rounded-xl border border-slate-300 text-xs sm:text-sm focus:outline-none focus:ring-2 focus:ring-blue-500";
        optInputs[key] = inp;

        row.appendChild(chkLabel);
        row.appendChild(inp);
        optsGroup.appendChild(row);
      });
      card.appendChild(optsGroup);

      // Explanation textarea
      const expGroup = el("div", "space-y-1");
      expGroup.appendChild(el("label", "block text-xs font-semibold text-slate-700", "Giải thích / Ghi chú hiệu đính (tùy chọn)"));
      const expInput = document.createElement("textarea");
      expInput.rows = 2;
      expInput.value = q.explanation || "";
      expInput.placeholder = "Nhập giải thích nếu có...";
      expInput.className =
        "w-full px-3 py-2 rounded-xl border border-slate-300 text-xs sm:text-sm focus:outline-none focus:ring-2 focus:ring-blue-500";
      expGroup.appendChild(expInput);
      card.appendChild(expGroup);

      const statusLine = el("div", "hidden rounded-xl p-2.5 text-xs");
      card.appendChild(statusLine);

      const saveRow = el("div", "flex justify-end");
      const saveBtn = el(
        "button",
        "px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-700 disabled:bg-blue-400 text-white text-xs sm:text-sm font-semibold shadow-sm transition",
        "Lưu câu hỏi"
      );
      saveBtn.type = "button";
      saveRow.appendChild(saveBtn);
      card.appendChild(saveRow);

      saveBtn.addEventListener("click", async () => {
        statusLine.classList.add("hidden");
        const optionsPayload = {};
        const selectedAnswers = [];
        optKeys.forEach((k) => {
          const val = optInputs[k].value.trim();
          if (val) {
            optionsPayload[k] = val;
            if (correctChecks[k].checked) selectedAnswers.push(k);
          }
        });

        saveBtn.disabled = true;
        saveBtn.textContent = "Đang lưu...";
        try {
          const updated = await apiFetch(`/api/questions/${q.id}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              content: contentInput.value,
              options_json: optionsPayload,
              correct_answers_json: selectedAnswers,
              explanation: expInput.value.trim() || null,
              image_data: currentImageData,
            }),
          });
          q.content = updated.content;
          q.options_json = updated.options_json;
          q.correct_answers = updated.correct_answers;
          q.explanation = updated.explanation;
          q.image_data = updated.image_data || null;

          statusLine.className = "rounded-xl p-2.5 text-xs bg-emerald-50 border border-emerald-200 text-emerald-800";
          statusLine.textContent = "Đã lưu thay đổi câu hỏi!";
          statusLine.classList.remove("hidden");
        } catch (err) {
          statusLine.className = "rounded-xl p-2.5 text-xs bg-rose-50 border border-rose-200 text-rose-800";
          statusLine.textContent = err.message;
          statusLine.classList.remove("hidden");
        } finally {
          saveBtn.disabled = false;
          saveBtn.textContent = "Lưu câu hỏi";
        }
      });

      deleteBtn.addEventListener("click", () => {
        openConfirmModal(
          "Xóa câu hỏi",
          `Bạn có chắc chắn muốn xóa Câu ${idx + 1} khỏi bộ đề này không?`,
          "Xóa câu hỏi",
          async () => {
            try {
              const delRes = await apiFetch(`/api/questions/${q.id}`, { method: "DELETE" });
              state.manageExam.questions = (state.manageExam.questions || []).filter((item) => item.id !== q.id);
              state.manageExam.total_questions = delRes.total_questions;
              $("manage-total-badge").textContent = `${delRes.total_questions} câu hỏi`;
              renderManageQuestions(state.manageExam.questions);
              await loadExams();
              showToast("Đã xóa câu hỏi!");
            } catch (err) {
              statusLine.className = "rounded-xl p-2.5 text-xs bg-rose-50 border border-rose-200 text-rose-800";
              statusLine.textContent = `Không thể xóa câu hỏi: ${err.message}`;
              statusLine.classList.remove("hidden");
            }
          }
        );
      });

      container.appendChild(card);
    });
  }

  async function handleManageSaveExam(event) {
    event.preventDefault();
    if (!state.manageExam) return;
    const statusBox = $("manage-exam-status");
    const saveBtn = $("btn-manage-save-exam");
    statusBox.classList.add("hidden");
    saveBtn.disabled = true;
    saveBtn.textContent = "Đang lưu...";

    try {
      const updated = await apiFetch(`/api/exams/${state.manageExam.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: $("manage-exam-title").value.trim(),
          subject: $("manage-exam-subject").value.trim() || null,
          tags: $("manage-exam-tags").value.trim() || null,
          visibility: $("manage-exam-visibility").value || "public",
          description: $("manage-exam-desc").value.trim() || null,
        }),
      });
      state.manageExam.title = updated.title;
      state.manageExam.subject = updated.subject;
      state.manageExam.tags = updated.tags;
      state.manageExam.visibility = updated.visibility;
      state.manageExam.description = updated.description;
      await loadExams();
      statusBox.className = "rounded-xl p-3 text-xs sm:text-sm bg-emerald-50 border border-emerald-200 text-emerald-800";
      statusBox.textContent = "Đã cập nhật thông tin bộ đề thành công!";
      statusBox.classList.remove("hidden");
    } catch (err) {
      statusBox.className = "rounded-xl p-3 text-xs sm:text-sm bg-rose-50 border border-rose-200 text-rose-800";
      statusBox.textContent = err.message;
      statusBox.classList.remove("hidden");
    } finally {
      saveBtn.disabled = false;
      saveBtn.textContent = "Lưu thông tin đề";
    }
  }

  function handleCardDeleteExam(exam) {
    if (!exam || !exam.id) return;
    openConfirmModal(
      "Xóa bộ đề thi",
      `Bạn có chắc chắn muốn xóa toàn bộ đề "${exam.title}" và tất cả câu hỏi bên trong không? Hành động này không thể hoàn tác.`,
      "Xóa bộ đề",
      async () => {
        try {
          await apiFetch(`/api/exams/${exam.id}`, { method: "DELETE" });
          await loadExams();
          showToast("Đã xóa bộ đề!");
        } catch (err) {
          showToast(`Không thể xóa bộ đề: ${err.message}`);
        }
      }
    );
  }

  function handleManageDeleteExam() {
    if (!state.manageExam) return;
    const examId = state.manageExam.id;
    const examTitle = state.manageExam.title;
    openConfirmModal(
      "Xóa bộ đề thi",
      `Bạn có chắc chắn muốn xóa toàn bộ đề "${examTitle}" và tất cả câu hỏi bên trong không? Hành động này không thể hoàn tác.`,
      "Xóa bộ đề",
      async () => {
        try {
          await apiFetch(`/api/exams/${examId}`, { method: "DELETE" });
          state.manageExam = null;
          await loadExams();
          goHome();
          showToast("Đã xóa bộ đề!");
        } catch (err) {
          $("manage-error").textContent = `Không thể xóa bộ đề: ${err.message}`;
          $("manage-error").classList.remove("hidden");
        }
      }
    );
  }

  // ==================== NAVIGATION & CLIENT-SIDE ROUTER (History API) ====================
  function goHome(options = {}) {
    stopTimer();
    state.activeSession = null;
    state.practiceSession = null;
    state.flashcardSession = null;
    updateHomeDraftBanner();
    showView("view-home", {
      skipHistory: Boolean(options.skipHistory),
      replaceHistory: Boolean(options.replaceHistory),
    });
  }

  async function openExamById(examId, options = {}) {
    if (!Number.isFinite(examId) || examId <= 0) {
      showToast("Đường dẫn bộ đề không hợp lệ.");
      goHome({ replaceHistory: true });
      return;
    }
    if (state.examsLoadedPromise) {
      try {
        await state.examsLoadedPromise;
      } catch (_) {
        // Fallback to direct API fetch below
      }
    }
    const found = state.exams.find((e) => Number(e.id) === Number(examId));
    if (found) {
      openExamConfig(found, options);
      return;
    }
    try {
      const detail = await apiFetch(`/api/exams/${examId}`);
      openExamConfig(detail, options);
    } catch (_) {
      showToast("Không tìm thấy bộ đề được chia sẻ.");
      goHome({ replaceHistory: true });
    }
  }

  async function resolveRoute(pathname, search = "", { fromPopState = false, replace = false } = {}) {
    const cleanPath = normalizePathname(pathname);
    const params = new URLSearchParams(search || "");

    // Backward compatibility: /?exam=12 -> /exam/12 via replaceState
    if (cleanPath === "/" && params.has("exam")) {
      const legacyExamId = parseInt(params.get("exam"), 10);
      if (Number.isFinite(legacyExamId) && legacyExamId > 0) {
        updateRouteUrl(`/exam/${legacyExamId}`, { replace: true });
        await openExamById(legacyExamId, { skipHistory: true });
        return;
      }
    }

    // Close mix modal if navigating away from /mix
    if (cleanPath !== "/mix" && $("mix-modal") && !$("mix-modal").classList.contains("hidden")) {
      closeMixModal(true);
    }

    if (cleanPath === "/") {
      goHome({ skipHistory: fromPopState, replaceHistory: replace });
      return;
    }
    if (cleanPath === "/exams") {
      stopTimer();
      state.activeSession = null;
      state.practiceSession = null;
      state.flashcardSession = null;
      showView("view-library", { skipHistory: fromPopState, replaceHistory: replace });
      return;
    }
    if (cleanPath === "/collections") {
      stopTimer();
      state.activeSession = null;
      state.practiceSession = null;
      state.flashcardSession = null;
      await openCollectionsView({ skipHistory: fromPopState, replaceHistory: replace });
      return;
    }
    const colMatch = cleanPath.match(/^\/collection\/(\d+)$/);
    if (colMatch) {
      stopTimer();
      state.activeSession = null;
      state.practiceSession = null;
      state.flashcardSession = null;
      const targetColId = parseInt(colMatch[1], 10);
      await openCollectionDetailById(targetColId, { skipHistory: fromPopState, replaceHistory: replace });
      return;
    }
    if (cleanPath === "/create") {
      stopTimer();
      state.activeSession = null;
      state.practiceSession = null;
      state.flashcardSession = null;
      const colParam = params.get("collection");
      const targetColId = colParam ? parseInt(colParam, 10) : NaN;
      if (Number.isFinite(targetColId) && targetColId > 0) {
        await setCreateTargetCollection(targetColId);
      } else {
        clearCreateTargetCollection();
      }
      showView("view-create", {
        skipHistory: fromPopState,
        replaceHistory: replace,
        routePath: Number.isFinite(targetColId) && targetColId > 0 ? `/create?collection=${targetColId}` : "/create",
      });
      return;
    }
    if (cleanPath === "/mix") {
      stopTimer();
      state.activeSession = null;
      state.practiceSession = null;
      state.flashcardSession = null;
      if (!VIEW_TO_PATH[state.currentView]) {
        showView("view-library", { skipHistory: true });
      }
      if (state.examsLoadedPromise) {
        try {
          await state.examsLoadedPromise;
        } catch (_) {
          // render modal even if exams failed
        }
      }
      openMixModal({ skipHistory: fromPopState, replaceHistory: replace });
      return;
    }
    if (cleanPath === "/history") {
      stopTimer();
      state.activeSession = null;
      state.practiceSession = null;
      state.flashcardSession = null;
      if (state.currentUser) {
        await openHistoryView({ skipHistory: fromPopState, replaceHistory: replace });
      } else {
        showView("view-home", { skipHistory: true });
        updateSidebarActiveItem("history");
        document.title = "Lịch sử & Phân tích — QuizPrep";
        if (!fromPopState) {
          updateRouteUrl("/history", { replace: Boolean(replace) });
        }
        openAuthModal("login");
      }
      return;
    }
    if (cleanPath === "/settings") {
      stopTimer();
      state.activeSession = null;
      state.practiceSession = null;
      state.flashcardSession = null;
      showView("view-settings", { skipHistory: fromPopState, replaceHistory: replace });
      return;
    }

    const examMatch = cleanPath.match(/^\/exam\/(\d+)$/);
    if (examMatch) {
      stopTimer();
      state.activeSession = null;
      state.practiceSession = null;
      state.flashcardSession = null;
      const targetId = parseInt(examMatch[1], 10);
      await openExamById(targetId, { skipHistory: fromPopState, replaceHistory: replace });
      return;
    }

    // Fallback unknown SPA path to Dashboard
    goHome({ replaceHistory: true });
  }

  function handlePopState() {
    // Safety guard when user presses Back during an active unlocked Exam Mode session
    if (state.currentView === "view-exam" && state.activeSession && !state.activeSession.locked) {
      const targetPathname = window.location.pathname;
      const targetSearch = window.location.search;
      const examPath = `/exam/${state.activeSession.examId}`;
      if (window.history && window.history.pushState) {
        window.history.pushState({ path: examPath }, "", examPath);
      }
      document.title = `${state.activeSession.examTitle} — QuizPrep`;
      openConfirmModal(
        "Rời khỏi phòng thi?",
        "Bạn đang làm bài thi. Nháp bài làm và các đáp án đã chọn vẫn được lưu tự động trong trình duyệt để bạn tiếp tục sau. Bạn có chắc muốn quay lại không?",
        "Rời phòng thi",
        () => {
          stopTimer();
          saveDraftToStorage();
          state.activeSession = null;
          updateHomeDraftBanner();
          resolveRoute(targetPathname, targetSearch, { fromPopState: false, replace: true });
        }
      );
      return;
    }

    resolveRoute(window.location.pathname, window.location.search, { fromPopState: true });
  }

  // ==================== REPORT QUESTION, MIX EXAMS & EXPORT ====================
  function openReportModal(target) {
    if (!target || !target.examId || !target.questionId) return;
    state.reportTarget = target;
    $("report-question-preview").textContent = target.content || "";
    $("report-reason").value = "";
    $("report-error").classList.add("hidden");
    const guestWrap = $("report-guest-name-wrap");
    if (state.currentUser) {
      guestWrap.classList.add("hidden");
      $("report-reporter-name").value = "";
    } else {
      guestWrap.classList.remove("hidden");
    }

    const optsBox = $("report-suggested-options");
    clearChildren(optsBox);
    const keys = Object.keys(target.options || {}).sort();
    keys.forEach((k) => {
      const id = `report-opt-${k}`;
      const lbl = el(
        "label",
        "inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-[#D8D4C8] bg-[#FAF9F5] hover:border-blue-400 cursor-pointer text-xs font-semibold text-slate-800 transition-colors"
      );
      lbl.setAttribute("for", id);
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.id = id;
      chk.name = "report-suggested";
      chk.value = k;
      chk.className = "accent-blue-600";
      lbl.appendChild(chk);
      lbl.appendChild(document.createTextNode(`Đáp án ${k}`));
      optsBox.appendChild(lbl);
    });

    $("report-modal").classList.remove("hidden");
  }

  function closeReportModal() {
    state.reportTarget = null;
    $("report-modal").classList.add("hidden");
  }

  async function handleReportSubmit(event) {
    event.preventDefault();
    if (!state.reportTarget) return;
    const errBox = $("report-error");
    errBox.classList.add("hidden");

    const reason = $("report-reason").value.trim();
    if (reason.length < 3) {
      errBox.textContent = "Vui lòng nhập lý do ngắn gọn (ít nhất 3 ký tự).";
      errBox.classList.remove("hidden");
      return;
    }

    const suggested = Array.from(document.querySelectorAll('input[name="report-suggested"]:checked')).map(
      (i) => i.value
    );
    const reporterName = $("report-reporter-name").value.trim() || null;

    const submitBtn = $("btn-report-submit");
    submitBtn.disabled = true;
    submitBtn.textContent = "Đang gửi...";
    try {
      await apiFetch("/api/reports", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          exam_id: state.reportTarget.examId,
          question_id: state.reportTarget.questionId,
          suggested_answers: suggested.length > 0 ? suggested : null,
          reason,
          reporter_name: reporterName,
        }),
      });
      closeReportModal();
      showToast("Đã gửi báo lỗi tới quản trị viên. Cảm ơn bạn đã góp ý!");
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Gửi báo lỗi";
    }
  }

  function updateMixTotalPreview() {
    let total = 0;
    document.querySelectorAll(".mix-source-row").forEach((row) => {
      const chk = row.querySelector(".mix-source-check");
      const num = row.querySelector(".mix-source-count");
      if (chk && num) {
        num.disabled = !chk.checked;
        if (chk.checked) {
          const val = parseInt(num.value, 10);
          if (Number.isFinite(val) && val > 0) total += val;
        }
      }
    });
    $("mix-total-preview").textContent = String(total);
  }

  function openMixModal(options = {}) {
    const { skipHistory = false, replaceHistory = false } = options;
    if (state.currentView === "view-collection-detail" && state.activeCollection) {
      state.preMixView = "view-collection-detail";
    } else if (VIEW_TO_PATH[state.currentView]) {
      state.preMixView = state.currentView;
    }
    $("mix-error").classList.add("hidden");
    $("mix-exam-title").value = "";
    $("mix-exam-subject").value = "";
    $("mix-deduplicate").checked = true;

    const visSelect = $("mix-exam-visibility");
    const privateOpt = visSelect.querySelector('option[value="private"]');
    if (privateOpt) {
      privateOpt.disabled = !state.currentUser;
    }
    visSelect.value = "unlisted";

    const list = $("mix-sources-list");
    clearChildren(list);

    const eligible = (state.exams || []).filter((e) => (e.total_questions || 0) > 0);
    if (eligible.length === 0) {
      list.appendChild(
        el("p", "p-4 text-center text-xs sm:text-sm text-slate-500", "Chưa có bộ đề nào để trộn.")
      );
    } else {
      eligible.forEach((exam) => {
        const row = el("div", "mix-source-row px-3.5 py-2.5 flex items-center justify-between gap-3 bg-white");
        const chkId = `mix-src-chk-${exam.id}`;
        const numId = `mix-src-cnt-${exam.id}`;

        const left = el("label", "flex items-start gap-2.5 min-w-0 flex-1 cursor-pointer");
        left.setAttribute("for", chkId);
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.id = chkId;
        chk.dataset.examId = String(exam.id);
        chk.className = "mix-source-check mt-1 w-4 h-4 accent-blue-600 shrink-0";
        chk.addEventListener("change", updateMixTotalPreview);

        const info = el("span", "min-w-0");
        info.appendChild(el("span", "block text-xs sm:text-sm font-bold text-slate-900 truncate", exam.title));
        info.appendChild(
          el(
            "span",
            "block text-[11px] text-slate-500",
            `${exam.total_questions} câu${exam.subject ? ` (${exam.subject})` : ""}`
          )
        );
        left.appendChild(chk);
        left.appendChild(info);

        const right = el("div", "flex items-center gap-1.5 shrink-0");
        const numLbl = el("label", "text-[11px] font-semibold text-slate-600", "Lấy");
        numLbl.setAttribute("for", numId);
        const num = document.createElement("input");
        num.type = "number";
        num.id = numId;
        num.min = "1";
        num.max = String(exam.total_questions);
        num.value = String(Math.min(10, exam.total_questions));
        num.disabled = true;
        num.className = "mix-source-count w-16 px-2 py-1 rounded-lg border border-[#D8D4C8] bg-[#FAF9F5] focus:bg-white text-xs font-code text-center disabled:opacity-50";
        num.addEventListener("input", updateMixTotalPreview);

        right.appendChild(numLbl);
        right.appendChild(num);
        right.appendChild(el("span", "text-[11px] text-slate-500", "câu"));

        row.appendChild(left);
        row.appendChild(right);
        list.appendChild(row);
      });
    }

    updateMixTotalPreview();
    $("mix-modal").classList.remove("hidden");
    updateSidebarActiveItem("mix");
    document.title = "Trộn đề liên chương — QuizPrep";
    if (!skipHistory) {
      updateRouteUrl("/mix", { replace: Boolean(replaceHistory) });
    }
  }

  function closeMixModal(silent = false) {
    $("mix-modal").classList.add("hidden");
    if (!silent && normalizePathname(window.location.pathname) === "/mix") {
      if (state.preMixView === "view-collection-detail" && state.activeCollection) {
        showView("view-collection-detail", {
          routePath: `/collection/${state.activeCollection.id}`,
          pageTitle: `${state.activeCollection.title} — QuizPrep`,
        });
        return;
      }
      const returnView = state.preMixView && VIEW_TO_PATH[state.preMixView] ? state.preMixView : "view-library";
      showView(returnView);
    }
  }

  async function handleMixSubmit(event) {
    event.preventDefault();
    const errBox = $("mix-error");
    errBox.classList.add("hidden");

    const title = $("mix-exam-title").value.trim();
    if (!title) {
      errBox.textContent = "Vui lòng nhập tên cho bộ đề tổng hợp.";
      errBox.classList.remove("hidden");
      return;
    }

    const sources = [];
    document.querySelectorAll(".mix-source-row").forEach((row) => {
      const chk = row.querySelector(".mix-source-check");
      const num = row.querySelector(".mix-source-count");
      if (chk && chk.checked && num) {
        const examId = parseInt(chk.dataset.examId, 10);
        const count = parseInt(num.value, 10);
        if (Number.isFinite(examId) && Number.isFinite(count) && count >= 1) {
          sources.push({ exam_id: examId, count });
        }
      }
    });

    if (sources.length === 0) {
      errBox.textContent = "Vui lòng tick chọn ít nhất 1 bộ đề nguồn và nhập số câu muốn rút.";
      errBox.classList.remove("hidden");
      return;
    }

    const visibility = $("mix-exam-visibility").value || "unlisted";
    if (visibility === "private" && !state.currentUser) {
      errBox.textContent = "Bạn cần đăng nhập để lưu đề tổng hợp ở chế độ Riêng tư.";
      errBox.classList.remove("hidden");
      return;
    }

    const btn = $("btn-mix-submit");
    btn.disabled = true;
    btn.textContent = "Đang trộn bộ đề...";
    try {
      const res = await apiFetch("/api/exams/mix", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title,
          subject: $("mix-exam-subject").value.trim() || null,
          visibility,
          sources,
          deduplicate: $("mix-deduplicate").checked,
          save_as_exam: true,
        }),
      });
      await loadExams();
      closeMixModal(true);
      const dedupNote =
        res.deduplicated_count > 0 ? ` (đã lọc ${res.deduplicated_count} câu trùng)` : "";
      showToast(`Đã tạo đề trộn "${res.title}" gồm ${res.total_questions} câu${dedupNote}!`);
      if (res.exam_id) {
        openExamConfig({
          id: res.exam_id,
          title: res.title,
          subject: res.subject,
          visibility: res.visibility,
          total_questions: res.total_questions,
        });
      }
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Tạo đề tổng hợp & Thi ngay";
    }
  }

  // ==================== COLLECTIONS / STUDY SETS (GÓI MÔN HỌC) ====================
  function setCollectionScope(scope) {
    state.collectionScope = scope === "mine" && state.currentUser ? "mine" : "all";
    const isMine = state.collectionScope === "mine";
    if ($("tab-col-all")) {
      $("tab-col-all").className = !isMine
        ? "px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-semibold bg-white text-slate-900 shadow-sm transition-colors"
        : "px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-semibold text-slate-600 hover:text-slate-900 transition-colors";
    }
    if ($("tab-col-mine")) {
      $("tab-col-mine").className = isMine
        ? "px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-semibold bg-white text-slate-900 shadow-sm transition-colors"
        : "px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-semibold text-slate-600 hover:text-slate-900 transition-colors";
    }
    renderCollectionsGrid(getFilteredCollections());
  }

  function getFilteredCollections() {
    const q = (state.collectionSearch || "").trim().toLowerCase();
    return (state.collections || []).filter((col) => {
      if (state.collectionScope === "mine") {
        if (!state.currentUser || Number(col.owner_id) !== Number(state.currentUser.id)) {
          return false;
        }
      }
      if (q) {
        const hay = `${col.title || ""} ${col.subject || ""} ${col.description || ""} ${col.owner_name || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  async function loadCollections() {
    const loading = $("collections-loading");
    const errBox = $("collections-error");
    const grid = $("collections-grid");
    if (!grid) return;

    if (loading) loading.classList.remove("hidden");
    if (errBox) errBox.classList.add("hidden");
    clearChildren(grid);

    try {
      const items = await apiFetch("/api/collections");
      state.collections = Array.isArray(items) ? items : [];
      renderCollectionsGrid(getFilteredCollections());
    } catch (err) {
      if ($("collections-error-text")) {
        $("collections-error-text").textContent = `Không thể tải gói môn học: ${err.message}`;
      }
      if (errBox) errBox.classList.remove("hidden");
    } finally {
      if (loading) loading.classList.add("hidden");
    }
  }

  function formatVisibilityLabel(vis) {
    if (vis === "unlisted") return "Chỉ có link";
    if (vis === "private") return "Riêng tư";
    return "Công khai";
  }

  function renderCollectionsGrid(collections) {
    const grid = $("collections-grid");
    if (!grid) return;
    clearChildren(grid);

    if (!collections || collections.length === 0) {
      const empty = el(
        "div",
        "col-span-full studio-card rounded-2xl p-8 text-center space-y-3"
      );
      empty.appendChild(
        el(
          "p",
          "text-sm font-semibold text-slate-700",
          state.collections.length === 0
            ? "Chưa có gói môn học nào. Hãy gom các chương của một môn vào chung 1 link chia sẻ cho lớp!"
            : "Không tìm thấy gói môn học nào khớp với bộ lọc hiện tại."
        )
      );
      if (state.collections.length === 0) {
        const createBtn = el(
          "button",
          "btn-primary-cta px-4 py-2 rounded-xl text-xs sm:text-sm font-semibold",
          "+ Tạo gói môn học đầu tiên"
        );
        createBtn.type = "button";
        createBtn.addEventListener("click", () => openCollectionModal(null));
        empty.appendChild(createBtn);
      }
      grid.appendChild(empty);
      return;
    }

    collections.forEach((col) => {
      const isOwner = Boolean(
        state.currentUser &&
          col.owner_id !== null &&
          col.owner_id !== undefined &&
          Number(col.owner_id) === Number(state.currentUser.id)
      );

      const card = el(
        "article",
        "studio-card rounded-2xl p-5 hover:border-blue-400 transition-colors flex flex-col justify-between gap-4"
      );

      const top = el("div", "space-y-2.5");
      const badges = el("div", "flex items-center flex-wrap gap-1.5");
      badges.appendChild(
        el(
          "span",
          "inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold bg-blue-50 text-blue-700 border border-blue-200",
          `${col.exam_count} bộ đề`
        )
      );
      badges.appendChild(
        el(
          "span",
          "inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200",
          `${col.total_questions} câu`
        )
      );
      if (col.subject) {
        badges.appendChild(
          el(
            "span",
            "inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold bg-[#F3F1EA] text-slate-700 border border-[#DFDBD0]",
            col.subject
          )
        );
      }
      if (col.visibility === "unlisted") {
        badges.appendChild(
          el("span", "inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold bg-amber-50 text-amber-800 border border-amber-200", "Chỉ có link")
        );
      } else if (col.visibility === "private") {
        badges.appendChild(
          el("span", "inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-100 text-slate-700 border border-slate-300", "Riêng tư")
        );
      }
      top.appendChild(badges);

      top.appendChild(el("h3", "text-base font-extrabold text-slate-900 leading-snug break-anywhere", col.title));
      top.appendChild(
        el(
          "p",
          "text-xs sm:text-sm text-slate-600 leading-relaxed line-clamp-2 break-anywhere",
          col.description || "Thư mục gom các bộ đề ôn tập cùng môn học."
        )
      );
      if (col.owner_name) {
        top.appendChild(el("p", "text-[11px] text-slate-500", `Tạo bởi: ${col.owner_name}`));
      }

      const actions = el("div", "space-y-2 pt-1");
      const openBtn = el(
        "button",
        "btn-primary-cta w-full py-2.5 px-4 rounded-xl text-sm font-semibold text-center",
        "Mở gói môn học →"
      );
      openBtn.type = "button";
      openBtn.addEventListener("click", () => openCollectionDetailById(col.id));
      actions.appendChild(openBtn);

      const subActions = el("div", isOwner ? "grid grid-cols-3 gap-2" : "flex");
      const shareBtn = el(
        "button",
        "w-full py-2 px-2.5 rounded-xl bg-[#FAF9F5] hover:bg-[#EFECE2] text-slate-700 text-xs font-semibold border border-[#DFDBD0] transition-colors",
        "Copy link"
      );
      shareBtn.type = "button";
      shareBtn.addEventListener("click", () => copyCollectionShareLink(col.id));
      subActions.appendChild(shareBtn);

      if (isOwner) {
        const editBtn = el(
          "button",
          "w-full py-2 px-2.5 rounded-xl bg-amber-50 hover:bg-amber-100 text-amber-800 text-xs font-semibold border border-amber-200 transition-colors",
          "Sửa"
        );
        editBtn.type = "button";
        editBtn.addEventListener("click", async () => {
          try {
            const detail = await apiFetch(`/api/collections/${col.id}`);
            openCollectionModal(detail);
          } catch (err) {
            showToast(err.message);
          }
        });
        subActions.appendChild(editBtn);

        const delBtn = el(
          "button",
          "w-full py-2 px-2.5 rounded-xl bg-rose-50 hover:bg-rose-100 text-rose-700 text-xs font-semibold border border-rose-200 transition-colors",
          "Xóa"
        );
        delBtn.type = "button";
        delBtn.addEventListener("click", () => confirmDeleteCollection(col));
        subActions.appendChild(delBtn);
      }

      actions.appendChild(subActions);
      card.appendChild(top);
      card.appendChild(actions);
      grid.appendChild(card);
    });
  }

  async function openCollectionsView(options = {}) {
    showView("view-collections", {
      skipHistory: Boolean(options.skipHistory),
      replaceHistory: Boolean(options.replaceHistory),
    });
    await loadCollections();
  }

  async function openCollectionDetailById(collectionId, options = {}) {
    if (!Number.isFinite(collectionId) || collectionId <= 0) {
      showToast("Đường dẫn gói môn học không hợp lệ.");
      openCollectionsView({ replaceHistory: true });
      return;
    }

    $("collection-detail-error").classList.add("hidden");
    $("collection-detail-loading").classList.remove("hidden");
    clearChildren($("collection-detail-exams"));

    showView("view-collection-detail", {
      skipHistory: Boolean(options.skipHistory),
      replaceHistory: Boolean(options.replaceHistory),
      routePath: `/collection/${collectionId}`,
      pageTitle: "Gói môn học — QuizPrep",
    });

    try {
      const detail = await apiFetch(`/api/collections/${collectionId}`);
      state.activeCollection = detail;
      document.title = `${detail.title} — QuizPrep`;
      if ($("topbar-view-title")) {
        $("topbar-view-title").textContent = detail.title;
      }
      renderCollectionDetail(detail);
    } catch (err) {
      state.activeCollection = null;
      $("collection-detail-error").textContent = err.message || "Không thể tải gói môn học này.";
      $("collection-detail-error").classList.remove("hidden");
    } finally {
      $("collection-detail-loading").classList.add("hidden");
    }
  }

  function closeAllCollectionDropdowns() {
    if ($("collection-add-menu")) $("collection-add-menu").classList.add("hidden");
    if ($("btn-collection-add-menu")) $("btn-collection-add-menu").setAttribute("aria-expanded", "false");
    document.querySelectorAll(".col-exam-more-menu").forEach((m) => m.classList.add("hidden"));
  }

  async function setCreateTargetCollection(collectionId, knownTitle = "") {
    state.createTargetCollectionId = Number(collectionId);
    let title = knownTitle;
    if (!title) {
      if (state.activeCollection && Number(state.activeCollection.id) === Number(collectionId)) {
        title = state.activeCollection.title;
      } else {
        try {
          const detail = await apiFetch(`/api/collections/${collectionId}`);
          title = detail.title;
        } catch (_) {
          title = `Gói #${collectionId}`;
        }
      }
    }
    state.createTargetCollectionTitle = title;
    if ($("create-target-collection-name")) {
      $("create-target-collection-name").textContent = title;
    }
    if ($("create-target-collection-banner")) {
      $("create-target-collection-banner").classList.remove("hidden");
    }
  }

  function clearCreateTargetCollection() {
    state.createTargetCollectionId = null;
    state.createTargetCollectionTitle = "";
    if ($("create-target-collection-banner")) {
      $("create-target-collection-banner").classList.add("hidden");
    }
  }

  function renderCollectionDetail(col) {
    $("collection-detail-count-badge").textContent = `${col.exam_count} bộ đề`;
    $("collection-detail-questions-badge").textContent = `${col.total_questions} tổng câu hỏi`;

    const subjBadge = $("collection-detail-subject-badge");
    if (col.subject) {
      subjBadge.textContent = col.subject;
      subjBadge.classList.remove("hidden");
    } else {
      subjBadge.classList.add("hidden");
    }

    $("collection-detail-visibility-badge").textContent = formatVisibilityLabel(col.visibility);
    $("collection-detail-title").textContent = col.title;
    $("collection-detail-desc").textContent =
      col.description || "Chọn từng bộ đề bên dưới để thi thử bấm giờ, luyện tập có AI giải thích hoặc học Flashcard.";

    const metaEl = $("collection-detail-meta");
    if (col.owner_name) {
      metaEl.textContent = `Tạo bởi: ${col.owner_name}`;
      metaEl.classList.remove("hidden");
    } else {
      metaEl.textContent = "";
      metaEl.classList.add("hidden");
    }

    const isOwner = Boolean(
      state.currentUser &&
        col.owner_id !== null &&
        col.owner_id !== undefined &&
        Number(col.owner_id) === Number(state.currentUser.id)
    );
    $("collection-detail-owner-actions").classList.toggle("hidden", !isOwner);
    if ($("collection-add-exam-wrap")) {
      $("collection-add-exam-wrap").classList.toggle("hidden", !isOwner);
    }
    if ($("collection-drag-hint")) {
      $("collection-drag-hint").classList.toggle("hidden", !isOwner || !(col.exams && col.exams.length > 1));
    }

    const listEl = $("collection-detail-exams");
    clearChildren(listEl);

    const exams = Array.isArray(col.exams) ? col.exams : [];
    if (exams.length === 0) {
      listEl.appendChild(
        el(
          "div",
          "studio-card rounded-2xl p-6 text-center text-sm text-slate-500",
          isOwner
            ? "Gói môn học hiện chưa có bộ đề nào. Bấm '+ Thêm bộ đề' ở góc trên để thêm ngay!"
            : "Gói môn học này hiện chưa có bộ đề nào hiển thị."
        )
      );
      return;
    }

    exams.forEach((exam, idx) => {
      const isExamOwner = Boolean(
        state.currentUser &&
          exam.owner_id !== null &&
          exam.owner_id !== undefined &&
          Number(exam.owner_id) === Number(state.currentUser.id)
      );

      const row = el(
        "article",
        "studio-card rounded-2xl p-4 sm:p-5 hover:border-blue-400 transition-colors flex flex-col sm:flex-row sm:items-center justify-between gap-4 relative"
      );
      row.dataset.examId = String(exam.id);

      if (isOwner) {
        row.draggable = true;
        row.addEventListener("dragstart", (e) => {
          state.draggingCollectionExamId = Number(exam.id);
          row.classList.add("opacity-60");
          if (e.dataTransfer) {
            e.dataTransfer.effectAllowed = "move";
            e.dataTransfer.setData("text/plain", String(exam.id));
          }
        });
        row.addEventListener("dragend", () => {
          state.draggingCollectionExamId = null;
          row.classList.remove("opacity-60");
          listEl.querySelectorAll("article").forEach((elItem) => {
            elItem.classList.remove("ring-2", "ring-blue-500");
          });
        });
        row.addEventListener("dragover", (e) => {
          if (!state.draggingCollectionExamId || state.draggingCollectionExamId === Number(exam.id)) return;
          e.preventDefault();
          row.classList.add("ring-2", "ring-blue-500");
        });
        row.addEventListener("dragleave", () => {
          row.classList.remove("ring-2", "ring-blue-500");
        });
        row.addEventListener("drop", (e) => {
          e.preventDefault();
          row.classList.remove("ring-2", "ring-blue-500");
          const draggedId = state.draggingCollectionExamId;
          const targetId = Number(exam.id);
          if (!draggedId || draggedId === targetId) return;
          const currentIds = (state.activeCollection.exams || []).map((ex) => Number(ex.id));
          const fromIdx = currentIds.indexOf(draggedId);
          const toIdx = currentIds.indexOf(targetId);
          if (fromIdx === -1 || toIdx === -1) return;
          currentIds.splice(fromIdx, 1);
          currentIds.splice(toIdx, 0, draggedId);
          reorderActiveCollectionExams(currentIds);
        });
      }

      const left = el("div", "flex items-start gap-3 min-w-0");

      if (isOwner) {
        const dragHandle = el(
          "span",
          "hidden sm:inline-flex items-center justify-center w-6 h-9 text-slate-400 hover:text-slate-600 cursor-grab active:cursor-grabbing select-none shrink-0 mt-0.5",
          "⋮⋮"
        );
        dragHandle.setAttribute("title", "Kéo thả để đổi thứ tự");
        left.appendChild(dragHandle);
      }

      const orderNum = el(
        "span",
        "w-9 h-9 rounded-xl bg-blue-50 border border-blue-200 text-blue-700 font-code font-bold text-xs flex items-center justify-center shrink-0 mt-0.5",
        String(idx + 1).padStart(2, "0")
      );
      const info = el("div", "min-w-0 space-y-1");
      info.appendChild(el("h4", "text-sm sm:text-base font-extrabold text-slate-900 leading-snug break-anywhere", exam.title));
      const subMeta = el("div", "flex flex-wrap items-center gap-2 text-xs text-slate-500");
      subMeta.appendChild(el("span", "font-semibold text-blue-700", `${exam.total_questions} câu hỏi`));
      if (exam.subject) subMeta.appendChild(el("span", "", `· ${exam.subject}`));
      if (exam.tags) subMeta.appendChild(el("span", "", `· ${exam.tags}`));
      info.appendChild(subMeta);
      if (exam.description) {
        info.appendChild(el("p", "text-xs text-slate-600 line-clamp-2 break-anywhere", exam.description));
      }
      left.appendChild(orderNum);
      left.appendChild(info);

      const right = el("div", "flex items-center gap-2 shrink-0 self-end sm:self-center");

      if (isOwner && exams.length > 1) {
        const moveWrap = el("div", "inline-flex items-center gap-1");
        const upBtn = el(
          "button",
          "w-7 h-8 rounded-lg bg-[#FAF9F5] hover:bg-[#EFECE2] border border-[#DFDBD0] text-xs font-bold text-slate-700 disabled:opacity-35 transition-colors",
          "↑"
        );
        upBtn.type = "button";
        upBtn.disabled = idx === 0;
        upBtn.setAttribute("aria-label", "Di chuyển lên");
        upBtn.addEventListener("click", () => {
          if (idx === 0) return;
          const ids = exams.map((ex) => Number(ex.id));
          [ids[idx - 1], ids[idx]] = [ids[idx], ids[idx - 1]];
          reorderActiveCollectionExams(ids);
        });

        const downBtn = el(
          "button",
          "w-7 h-8 rounded-lg bg-[#FAF9F5] hover:bg-[#EFECE2] border border-[#DFDBD0] text-xs font-bold text-slate-700 disabled:opacity-35 transition-colors",
          "↓"
        );
        downBtn.type = "button";
        downBtn.disabled = idx === exams.length - 1;
        downBtn.setAttribute("aria-label", "Di chuyển xuống");
        downBtn.addEventListener("click", () => {
          if (idx >= exams.length - 1) return;
          const ids = exams.map((ex) => Number(ex.id));
          [ids[idx], ids[idx + 1]] = [ids[idx + 1], ids[idx]];
          reorderActiveCollectionExams(ids);
        });

        moveWrap.appendChild(upBtn);
        moveWrap.appendChild(downBtn);
        right.appendChild(moveWrap);
      }

      const startBtn = el(
        "button",
        "btn-primary-cta px-4 py-2 rounded-xl text-xs sm:text-sm font-semibold whitespace-nowrap",
        "Vào ôn thi"
      );
      startBtn.type = "button";
      startBtn.addEventListener("click", () => openExamConfig(exam));
      right.appendChild(startBtn);

      // Compact 3-dot secondary actions menu (⋮)
      const moreWrap = el("div", "relative");
      const moreBtn = el(
        "button",
        "w-9 h-9 rounded-xl bg-[#FAF9F5] hover:bg-[#EFECE2] text-slate-700 border border-[#DFDBD0] text-base font-bold flex items-center justify-center transition-colors",
        "⋮"
      );
      moreBtn.type = "button";
      moreBtn.setAttribute("aria-label", "Thao tác khác cho bộ đề này");

      const menu = el(
        "div",
        "col-exam-more-menu hidden absolute right-0 mt-1.5 w-48 rounded-2xl bg-white border border-[#D8D4C8] shadow-xl p-1.5 z-30 space-y-0.5"
      );

      const mShare = el(
        "button",
        "w-full text-left px-3 py-2 rounded-xl hover:bg-[#F3F1EA] text-xs font-semibold text-slate-800 transition-colors",
        "Chia sẻ đề này"
      );
      mShare.type = "button";
      mShare.addEventListener("click", () => {
        closeAllCollectionDropdowns();
        copyShareLink(exam.id);
      });
      menu.appendChild(mShare);

      const mExport = el(
        "button",
        "w-full text-left px-3 py-2 rounded-xl hover:bg-[#F3F1EA] text-xs font-semibold text-slate-800 transition-colors",
        "Xuất .docx / .pdf"
      );
      mExport.type = "button";
      mExport.addEventListener("click", () => {
        closeAllCollectionDropdowns();
        openExportModal(exam);
      });
      menu.appendChild(mExport);

      if (isExamOwner) {
        const mEdit = el(
          "button",
          "w-full text-left px-3 py-2 rounded-xl hover:bg-[#F3F1EA] text-xs font-semibold text-amber-800 transition-colors",
          "Sửa bộ đề"
        );
        mEdit.type = "button";
        mEdit.addEventListener("click", () => {
          closeAllCollectionDropdowns();
          openManageExam(exam.id);
        });
        menu.appendChild(mEdit);
      }

      if (isOwner) {
        const mRemove = el(
          "button",
          "w-full text-left px-3 py-2 rounded-xl hover:bg-rose-50 text-xs font-semibold text-rose-700 transition-colors",
          "Gỡ khỏi gói"
        );
        mRemove.type = "button";
        mRemove.addEventListener("click", () => {
          closeAllCollectionDropdowns();
          removeExamFromActiveCollection(exam);
        });
        menu.appendChild(mRemove);
      }

      moreBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const wasHidden = menu.classList.contains("hidden");
        closeAllCollectionDropdowns();
        if (wasHidden) menu.classList.remove("hidden");
      });

      moreWrap.appendChild(moreBtn);
      moreWrap.appendChild(menu);
      right.appendChild(moreWrap);

      row.appendChild(left);
      row.appendChild(right);
      listEl.appendChild(row);
    });
  }

  async function reorderActiveCollectionExams(newExamIds) {
    if (!state.activeCollection) return;
    const colId = state.activeCollection.id;
    try {
      const updated = await apiFetch(`/api/collections/${colId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ exam_ids: newExamIds }),
      });
      state.activeCollection = updated;
      renderCollectionDetail(updated);
      showToast("Đã cập nhật thứ tự bộ đề!");
    } catch (err) {
      showToast(`Không thể đổi thứ tự: ${err.message}`);
    }
  }

  async function removeExamFromActiveCollection(exam) {
    if (!state.activeCollection || !exam) return;
    const colId = state.activeCollection.id;
    const previousOrder = (state.activeCollection.exams || []).map((e) => Number(e.id));

    try {
      const updated = await apiFetch(`/api/collections/${colId}/items/${exam.id}`, {
        method: "DELETE",
      });
      state.activeCollection = updated;
      renderCollectionDetail(updated);
      loadCollections();

      showToast(`Đã gỡ "${exam.title}" khỏi gói.`, {
        actionLabel: "Hoàn tác",
        durationMs: 5000,
        onAction: async () => {
          try {
            const restored = await apiFetch(`/api/collections/${colId}`, {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ exam_ids: previousOrder }),
            });
            state.activeCollection = restored;
            renderCollectionDetail(restored);
            loadCollections();
            showToast("Đã khôi phục bộ đề về vị trí cũ!");
          } catch (restoreErr) {
            showToast(`Không thể hoàn tác: ${restoreErr.message}`);
          }
        },
      });
    } catch (err) {
      showToast(`Không thể gỡ bộ đề: ${err.message}`);
    }
  }

  async function handleDuplicateActiveCollection() {
    if (!state.activeCollection) return;
    if (!state.currentUser) {
      showToast("Vui lòng đăng nhập để nhân bản gói về tài khoản riêng của bạn.");
      openAuthModal("login");
      return;
    }
    const btn = $("btn-collection-duplicate");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Đang nhân bản...";
    }
    try {
      const cloned = await apiFetch(`/api/collections/${state.activeCollection.id}/duplicate`, {
        method: "POST",
      });
      loadCollections();
      showToast(`Đã nhân bản thành "${cloned.title}" về tài khoản của bạn!`);
      await openCollectionDetailById(cloned.id);
    } catch (err) {
      showToast(`Không thể nhân bản gói: ${err.message}`);
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "Nhân bản gói";
      }
    }
  }

  async function openAddExamsToCollectionModal() {
    if (!state.activeCollection) return;
    if (state.examsLoadedPromise) {
      try {
        await state.examsLoadedPromise;
      } catch (_) {
        // continue
      }
    }
    state.addExamsSelection = [];
    state.addExamsSearch = "";
    if ($("add-exams-search")) $("add-exams-search").value = "";
    $("add-exams-error").classList.add("hidden");
    renderAddExamsPicker();
    $("collection-add-exams-modal").classList.remove("hidden");
  }

  function closeAddExamsToCollectionModal() {
    $("collection-add-exams-modal").classList.add("hidden");
    state.addExamsSelection = [];
  }

  function renderAddExamsPicker() {
    const list = $("add-exams-picker-list");
    const countEl = $("add-exams-count");
    if (!list || !countEl) return;
    clearChildren(list);

    const existingIds = new Set(((state.activeCollection && state.activeCollection.exams) || []).map((e) => Number(e.id)));
    const selectedSet = new Set((state.addExamsSelection || []).map(Number));
    countEl.textContent = String(selectedSet.size);

    const q = (state.addExamsSearch || "").trim().toLowerCase();
    const candidates = (state.exams || []).filter((e) => {
      if (existingIds.has(Number(e.id))) return false;
      if (!q) return true;
      const hay = `${e.title || ""} ${e.subject || ""} ${e.tags || ""}`.toLowerCase();
      return hay.includes(q);
    });

    if (candidates.length === 0) {
      list.appendChild(
        el(
          "p",
          "p-5 text-center text-xs sm:text-sm text-slate-500",
          q ? "Không tìm thấy bộ đề nào phù hợp." : "Tất cả bộ đề hiện có đều đã nằm trong gói này."
        )
      );
      return;
    }

    candidates.forEach((exam) => {
      const id = `add-ex-chk-${exam.id}`;
      const row = el("label", "flex items-center gap-3 px-3.5 py-2.5 bg-white hover:bg-[#FAF9F5] cursor-pointer transition-colors");
      row.setAttribute("for", id);

      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.id = id;
      chk.checked = selectedSet.has(Number(exam.id));
      chk.className = "w-4 h-4 accent-blue-600 shrink-0";
      chk.addEventListener("change", () => {
        const numId = Number(exam.id);
        if (chk.checked) {
          if (!state.addExamsSelection.includes(numId)) state.addExamsSelection.push(numId);
        } else {
          state.addExamsSelection = state.addExamsSelection.filter((x) => Number(x) !== numId);
        }
        countEl.textContent = String(state.addExamsSelection.length);
      });

      const info = el("div", "min-w-0");
      info.appendChild(el("p", "text-xs sm:text-sm font-bold text-slate-900 truncate", exam.title));
      info.appendChild(
        el("p", "text-[11px] text-slate-500 truncate", `${exam.total_questions} câu${exam.subject ? ` · ${exam.subject}` : ""}`)
      );
      row.appendChild(chk);
      row.appendChild(info);
      list.appendChild(row);
    });
  }

  async function handleConfirmAddExamsToCollection() {
    if (!state.activeCollection) return;
    const errBox = $("add-exams-error");
    errBox.classList.add("hidden");
    if (!state.addExamsSelection || state.addExamsSelection.length === 0) {
      errBox.textContent = "Vui lòng chọn ít nhất 1 bộ đề để thêm vào gói.";
      errBox.classList.remove("hidden");
      return;
    }

    const btn = $("btn-add-exams-confirm");
    btn.disabled = true;
    btn.textContent = "Đang thêm...";
    try {
      const updated = await apiFetch(`/api/collections/${state.activeCollection.id}/items`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ exam_ids: state.addExamsSelection.slice() }),
      });
      const addedCount = state.addExamsSelection.length;
      state.activeCollection = updated;
      renderCollectionDetail(updated);
      closeAddExamsToCollectionModal();
      loadCollections();
      showToast(`Đã thêm ${addedCount} bộ đề vào cuối gói!`);
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Thêm vào gói";
    }
  }

  function renderCollectionModalSelectedList() {
    const container = $("collection-selected-list");
    const countEl = $("collection-selected-count");
    if (!container || !countEl) return;

    const ids = state.collectionDraftExamIds || [];
    countEl.textContent = String(ids.length);
    clearChildren(container);

    if (ids.length === 0) {
      container.appendChild(
        el("p", "text-xs text-slate-500 text-center py-2", "Chưa chọn bộ đề nào. Tích chọn ở danh sách bên dưới để thêm vào gói.")
      );
      return;
    }

    const examMap = new Map((state.exams || []).map((e) => [Number(e.id), e]));
    if (state.activeCollection && Array.isArray(state.activeCollection.exams)) {
      state.activeCollection.exams.forEach((e) => {
        if (!examMap.has(Number(e.id))) examMap.set(Number(e.id), e);
      });
    }

    let draggingDraftId = null;

    ids.forEach((eid, idx) => {
      const exam = examMap.get(Number(eid));
      const row = el(
        "div",
        "flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-xl bg-white border border-[#E5E2D9] cursor-grab active:cursor-grabbing transition-colors"
      );
      row.draggable = true;

      row.addEventListener("dragstart", (e) => {
        draggingDraftId = Number(eid);
        row.classList.add("opacity-60");
        if (e.dataTransfer) {
          e.dataTransfer.effectAllowed = "move";
          e.dataTransfer.setData("text/plain", String(eid));
        }
      });
      row.addEventListener("dragend", () => {
        draggingDraftId = null;
        row.classList.remove("opacity-60");
        container.querySelectorAll("div[draggable='true']").forEach((item) => {
          item.classList.remove("ring-2", "ring-blue-500");
        });
      });
      row.addEventListener("dragover", (e) => {
        if (!draggingDraftId || draggingDraftId === Number(eid)) return;
        e.preventDefault();
        row.classList.add("ring-2", "ring-blue-500");
      });
      row.addEventListener("dragleave", () => {
        row.classList.remove("ring-2", "ring-blue-500");
      });
      row.addEventListener("drop", (e) => {
        e.preventDefault();
        row.classList.remove("ring-2", "ring-blue-500");
        const targetId = Number(eid);
        if (!draggingDraftId || draggingDraftId === targetId) return;
        const copy = state.collectionDraftExamIds.map(Number);
        const fromIdx = copy.indexOf(draggingDraftId);
        const toIdx = copy.indexOf(targetId);
        if (fromIdx === -1 || toIdx === -1) return;
        copy.splice(fromIdx, 1);
        copy.splice(toIdx, 0, draggingDraftId);
        state.collectionDraftExamIds = copy;
        renderCollectionModalSelectedList();
      });

      const left = el("div", "flex items-center gap-2 min-w-0");
      const handle = el("span", "text-slate-400 select-none text-xs font-bold shrink-0", "⋮⋮");
      handle.setAttribute("title", "Kéo thả để đổi thứ tự");
      left.appendChild(handle);
      left.appendChild(el("span", "font-code text-[11px] font-bold text-blue-700 shrink-0", `#${idx + 1}`));
      left.appendChild(
        el("span", "text-xs font-semibold text-slate-800 truncate", exam ? exam.title : `Bộ đề #${eid}`)
      );

      const ctrls = el("div", "flex items-center gap-1 shrink-0");
      const upBtn = el("button", "px-1.5 py-0.5 rounded bg-[#FAF9F5] hover:bg-[#EFECE2] border border-[#DFDBD0] text-[11px] font-bold text-slate-700 disabled:opacity-40", "↑");
      upBtn.type = "button";
      upBtn.disabled = idx === 0;
      upBtn.addEventListener("click", () => {
        if (idx === 0) return;
        const copy = state.collectionDraftExamIds.slice();
        [copy[idx - 1], copy[idx]] = [copy[idx], copy[idx - 1]];
        state.collectionDraftExamIds = copy;
        renderCollectionModalSelectedList();
      });

      const downBtn = el("button", "px-1.5 py-0.5 rounded bg-[#FAF9F5] hover:bg-[#EFECE2] border border-[#DFDBD0] text-[11px] font-bold text-slate-700 disabled:opacity-40", "↓");
      downBtn.type = "button";
      downBtn.disabled = idx === ids.length - 1;
      downBtn.addEventListener("click", () => {
        if (idx >= ids.length - 1) return;
        const copy = state.collectionDraftExamIds.slice();
        [copy[idx], copy[idx + 1]] = [copy[idx + 1], copy[idx]];
        state.collectionDraftExamIds = copy;
        renderCollectionModalSelectedList();
      });

      const rmBtn = el("button", "px-1.5 py-0.5 rounded bg-rose-50 hover:bg-rose-100 border border-rose-200 text-[11px] font-bold text-rose-700", "✕");
      rmBtn.type = "button";
      rmBtn.addEventListener("click", () => {
        state.collectionDraftExamIds = state.collectionDraftExamIds.filter((id) => Number(id) !== Number(eid));
        renderCollectionModalSelectedList();
        renderCollectionModalPicker();
      });

      ctrls.appendChild(upBtn);
      ctrls.appendChild(downBtn);
      ctrls.appendChild(rmBtn);
      row.appendChild(left);
      row.appendChild(ctrls);
      container.appendChild(row);
    });
  }

  function renderCollectionModalPicker() {
    const picker = $("collection-exams-picker");
    if (!picker) return;
    clearChildren(picker);

    const q = (state.collectionPickerSearch || "").trim().toLowerCase();
    const selectedSet = new Set((state.collectionDraftExamIds || []).map(Number));
    const filtered = (state.exams || []).filter((e) => {
      if (!q) return true;
      const hay = `${e.title || ""} ${e.subject || ""} ${e.tags || ""}`.toLowerCase();
      return hay.includes(q);
    });

    if (filtered.length === 0) {
      picker.appendChild(el("p", "p-4 text-center text-xs text-slate-500", "Không tìm thấy bộ đề nào."));
      return;
    }

    filtered.forEach((exam) => {
      const id = `col-pick-exam-${exam.id}`;
      const row = el("label", "flex items-center justify-between gap-3 px-3.5 py-2.5 bg-white hover:bg-[#FAF9F5] cursor-pointer transition-colors");
      row.setAttribute("for", id);

      const left = el("div", "flex items-start gap-2.5 min-w-0");
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.id = id;
      chk.checked = selectedSet.has(Number(exam.id));
      chk.className = "mt-0.5 w-4 h-4 accent-blue-600 shrink-0";
      chk.addEventListener("change", () => {
        const numId = Number(exam.id);
        if (chk.checked) {
          if (!state.collectionDraftExamIds.includes(numId)) {
            state.collectionDraftExamIds.push(numId);
          }
        } else {
          state.collectionDraftExamIds = state.collectionDraftExamIds.filter((x) => Number(x) !== numId);
        }
        renderCollectionModalSelectedList();
      });

      const info = el("div", "min-w-0");
      info.appendChild(el("p", "text-xs sm:text-sm font-bold text-slate-900 truncate", exam.title));
      info.appendChild(
        el("p", "text-[11px] text-slate-500 truncate", `${exam.total_questions} câu${exam.subject ? ` · ${exam.subject}` : ""}`)
      );
      left.appendChild(chk);
      left.appendChild(info);
      row.appendChild(left);
      picker.appendChild(row);
    });
  }

  async function openCollectionModal(editCol = null) {
    if (state.examsLoadedPromise) {
      try {
        await state.examsLoadedPromise;
      } catch (_) {
        // continue
      }
    }
    $("collection-modal-error").classList.add("hidden");
    state.collectionPickerSearch = "";
    if ($("collection-picker-search")) $("collection-picker-search").value = "";

    const visSelect = $("collection-input-visibility");
    const privateOpt = visSelect.querySelector('option[value="private"]');
    if (privateOpt) {
      privateOpt.disabled = !state.currentUser;
    }

    if (editCol) {
      state.editingCollectionId = editCol.id;
      $("collection-modal-title").textContent = "Chỉnh sửa gói môn học";
      $("btn-collection-modal-submit").textContent = "Lưu thay đổi gói";
      $("collection-input-title").value = editCol.title || "";
      $("collection-input-subject").value = editCol.subject || "";
      $("collection-input-desc").value = editCol.description || "";
      visSelect.value = editCol.visibility || "unlisted";
      state.collectionDraftExamIds = (editCol.exams || []).map((e) => Number(e.id));
    } else {
      state.editingCollectionId = null;
      $("collection-modal-title").textContent = "Tạo gói môn học mới";
      $("btn-collection-modal-submit").textContent = "Tạo gói & Lấy link chia sẻ";
      $("collection-input-title").value = "";
      $("collection-input-subject").value = "";
      $("collection-input-desc").value = "";
      visSelect.value = "unlisted";
      state.collectionDraftExamIds = [];
    }

    renderCollectionModalSelectedList();
    renderCollectionModalPicker();
    $("collection-modal").classList.remove("hidden");
  }

  function closeCollectionModal() {
    $("collection-modal").classList.add("hidden");
    state.editingCollectionId = null;
  }

  async function handleCollectionFormSubmit(event) {
    event.preventDefault();
    const errBox = $("collection-modal-error");
    errBox.classList.add("hidden");

    const title = $("collection-input-title").value.trim();
    if (!title) {
      errBox.textContent = "Vui lòng nhập tên gói môn học.";
      errBox.classList.remove("hidden");
      return;
    }
    if (!state.collectionDraftExamIds || state.collectionDraftExamIds.length === 0) {
      errBox.textContent = "Vui lòng chọn ít nhất 1 bộ đề thi để thêm vào gói.";
      errBox.classList.remove("hidden");
      return;
    }

    const visibility = $("collection-input-visibility").value || "unlisted";
    if (visibility === "private" && !state.currentUser) {
      errBox.textContent = "Bạn cần đăng nhập để lưu gói môn học ở chế độ Riêng tư.";
      errBox.classList.remove("hidden");
      return;
    }

    const payload = {
      title,
      subject: $("collection-input-subject").value.trim() || null,
      description: $("collection-input-desc").value.trim() || null,
      visibility,
      exam_ids: state.collectionDraftExamIds.slice(),
    };

    const btn = $("btn-collection-modal-submit");
    const isEdit = Boolean(state.editingCollectionId);
    const editId = state.editingCollectionId;
    btn.disabled = true;
    btn.textContent = isEdit ? "Đang lưu..." : "Đang tạo gói...";

    try {
      const saved = isEdit
        ? await apiFetch(`/api/collections/${editId}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          })
        : await apiFetch("/api/collections", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });

      closeCollectionModal();
      loadCollections();
      showToast(
        isEdit
          ? "Đã cập nhật gói môn học!"
          : `Đã tạo gói "${saved.title}"! Copy link /collection/${saved.id} để gửi lớp.`
      );
      await openCollectionDetailById(saved.id);
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = isEdit ? "Lưu thay đổi gói" : "Tạo gói & Lấy link chia sẻ";
    }
  }

  function confirmDeleteCollection(col) {
    if (!col || !col.id) return;
    openConfirmModal(
      "Xóa gói môn học",
      `Chỉ xóa gói "${col.title}", không xóa các bộ đề gốc bên trong. Bạn có chắc chắn muốn xóa gói này không?`,
      "Xóa gói",
      async () => {
        try {
          await apiFetch(`/api/collections/${col.id}`, { method: "DELETE" });
          showToast("Đã xóa gói môn học.");
          if (state.activeCollection && Number(state.activeCollection.id) === Number(col.id)) {
            state.activeCollection = null;
          }
          await openCollectionsView({ replaceHistory: true });
        } catch (err) {
          showToast(`Không thể xóa gói: ${err.message}`);
        }
      }
    );
  }

  function openMixModalForCollection(col) {
    if (!col || !Array.isArray(col.exams) || col.exams.length === 0) return;
    openMixModal();
    $("mix-exam-title").value = `Đề tổng hợp — ${col.title}`;
    if (col.subject) $("mix-exam-subject").value = col.subject;
    const targetIds = new Set(col.exams.map((e) => Number(e.id)));
    document.querySelectorAll(".mix-source-row").forEach((row) => {
      const chk = row.querySelector(".mix-source-check");
      if (chk && targetIds.has(Number(chk.dataset.examId))) {
        chk.checked = true;
      }
    });
    updateMixTotalPreview();
  }

  function openExportModal(examSummary) {
    if (!examSummary || !examSummary.id) return;
    state.exportExam = examSummary;
    $("export-exam-name").textContent = examSummary.title || `Bộ đề #${examSummary.id}`;
    $("export-fmt-docx").checked = true;
    $("export-include-answers").checked = true;
    $("export-error").classList.add("hidden");
    $("export-modal").classList.remove("hidden");
  }

  function closeExportModal() {
    state.exportExam = null;
    $("export-modal").classList.add("hidden");
  }

  async function handleExportDownload() {
    if (!state.exportExam) return;
    const errBox = $("export-error");
    errBox.classList.add("hidden");

    const fmtRadio = document.querySelector('input[name="export-format"]:checked');
    const fmt = fmtRadio ? fmtRadio.value : "docx";
    const includeAnswers = $("export-include-answers").checked ? "true" : "false";

    const btn = $("btn-export-download");
    btn.disabled = true;
    btn.textContent = "Đang tạo file...";
    try {
      const headers = {};
      const token = getAuthToken();
      if (token) headers.Authorization = `Bearer ${token}`;

      const resp = await fetch(
        `${API_BASE}/api/exams/${state.exportExam.id}/export?format=${encodeURIComponent(fmt)}&include_answers=${includeAnswers}`,
        { headers }
      );
      if (!resp.ok) {
        let msg = `Không thể xuất file (HTTP ${resp.status}).`;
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
      const filename = match ? match[1] : `QuizPrep_exam_${state.exportExam.id}.${fmt}`;

      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      closeExportModal();
      showToast(`Đã tải về ${filename}!`);
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Tải file về máy";
    }
  }

  function bindEvents() {
    $("nav-logo-btn").addEventListener("click", goHome);
    $("nav-home-btn").addEventListener("click", goHome);
    if ($("btn-mobile-menu")) {
      $("btn-mobile-menu").addEventListener("click", openMobileSidebar);
    }
    if ($("btn-close-mobile-menu")) {
      $("btn-close-mobile-menu").addEventListener("click", closeMobileSidebar);
    }
    if ($("mobile-sidebar-backdrop")) {
      $("mobile-sidebar-backdrop").addEventListener("click", closeMobileSidebar);
    }
    if ($("side-nav-home")) {
      $("side-nav-home").addEventListener("click", () => goHome());
    }
    if ($("side-nav-library")) {
      $("side-nav-library").addEventListener("click", () => showView("view-library"));
    }
    if ($("side-nav-collections")) {
      $("side-nav-collections").addEventListener("click", () => openCollectionsView());
    }
    if ($("btn-library-open-collections")) {
      $("btn-library-open-collections").addEventListener("click", () => openCollectionsView());
    }
    if ($("side-nav-create")) {
      $("side-nav-create").addEventListener("click", () => {
        clearCreateTargetCollection();
        showView("view-create");
      });
    }
    if ($("side-nav-mix")) {
      $("side-nav-mix").addEventListener("click", () => {
        closeMobileSidebar();
        openMixModal();
      });
    }
    if ($("side-nav-history")) {
      $("side-nav-history").addEventListener("click", () => {
        closeMobileSidebar();
        if (state.currentUser) {
          openHistoryView();
        } else {
          openAuthModal("login");
        }
      });
    }
    if ($("side-nav-settings")) {
      $("side-nav-settings").addEventListener("click", () => showView("view-settings"));
    }

    // Topbar quick actions & theme toggle
    if ($("btn-topbar-create")) {
      $("btn-topbar-create").addEventListener("click", () => {
        clearCreateTargetCollection();
        showView("view-create");
      });
    }
    if ($("btn-topbar-theme")) {
      $("btn-topbar-theme").addEventListener("click", () => {
        const currentResolved = document.documentElement.getAttribute("data-theme") || "dark";
        applyThemePreference(currentResolved === "dark" ? "light" : "dark");
      });
    }
    if ($("topbar-search-input")) {
      $("topbar-search-input").addEventListener("input", (e) => {
        const val = e.target.value || "";
        state.searchQuery = val;
        if ($("exams-search-input")) $("exams-search-input").value = val;
        renderExamsGrid(getFilteredExams());
        if (val.trim() && state.currentView !== "view-library") {
          showView("view-library");
        }
      });
    }

    // Dashboard CTAs & Quick Mode Cards
    if ($("btn-dash-new-exam")) {
      $("btn-dash-new-exam").addEventListener("click", () => showView("view-create"));
    }
    if ($("btn-dash-open-history")) {
      $("btn-dash-open-history").addEventListener("click", () => {
        if (state.currentUser) openHistoryView();
        else openAuthModal("login");
      });
    }
    if ($("btn-dash-start-first")) {
      $("btn-dash-start-first").addEventListener("click", () => showView("view-library"));
    }
    if ($("btn-dash-view-all")) {
      $("btn-dash-view-all").addEventListener("click", () => showView("view-library"));
    }
    if ($("btn-mode-card-exam")) {
      $("btn-mode-card-exam").addEventListener("click", () => {
        if (state.exams.length > 0) {
          openExamConfig(state.exams[0]);
          setConfigModeTab("exam");
        } else {
          showView("view-library");
        }
      });
    }
    if ($("btn-mode-card-practice")) {
      $("btn-mode-card-practice").addEventListener("click", () => {
        if (state.exams.length > 0) {
          openExamConfig(state.exams[0]);
          setConfigModeTab("study");
          setStudyStyle("practice");
        } else {
          showView("view-library");
        }
      });
    }
    if ($("btn-mode-card-flashcard")) {
      $("btn-mode-card-flashcard").addEventListener("click", () => {
        if (state.exams.length > 0) {
          openExamConfig(state.exams[0]);
          setConfigModeTab("study");
          setStudyStyle("flashcard");
        } else {
          showView("view-library");
        }
      });
    }
    if ($("btn-mode-card-mix")) {
      $("btn-mode-card-mix").addEventListener("click", openMixModal);
    }

    // Library scope tabs & Settings theme cards
    if ($("tab-lib-all")) $("tab-lib-all").addEventListener("click", () => setLibraryScope("all"));
    if ($("tab-lib-mine")) $("tab-lib-mine").addEventListener("click", () => setLibraryScope("mine"));
    document.querySelectorAll(".theme-choice-card").forEach((card) => {
      card.addEventListener("click", () => applyThemePreference(card.dataset.themeChoice));
    });
    if ($("btn-settings-auth-action")) {
      $("btn-settings-auth-action").addEventListener("click", () => {
        if (state.currentUser) handleLogout();
        else openAuthModal("login");
      });
    }
    $("btn-refresh-exams").addEventListener("click", loadExams);
    $("btn-retry-exams").addEventListener("click", loadExams);

    // Home search & filter (v1.3)
    $("exams-search-input").addEventListener("input", (e) => {
      state.searchQuery = e.target.value || "";
      renderExamsGrid(getFilteredExams());
    });
    $("exams-subject-filter").addEventListener("change", (e) => {
      state.selectedSubject = e.target.value || "";
      renderExamsGrid(getFilteredExams());
    });

    // Draft resume / discard
    $("btn-resume-draft").addEventListener("click", () => {
      const draft = loadDraftFromStorage();
      if (draft) {
        beginActiveSession(draft);
      }
    });
    $("btn-discard-draft").addEventListener("click", () => {
      clearDraftFromStorage();
      updateHomeDraftBanner();
    });

    // Upload tabs & dropzone
    $("tab-upload-file").addEventListener("click", () => setUploadTab("file"));
    $("tab-upload-text").addEventListener("click", () => setUploadTab("text"));

    const fileInput = $("upload-file-input");
    fileInput.addEventListener("change", (e) => {
      updateSelectedFile(e.target.files[0] || null);
    });

    const dropzone = $("file-dropzone");
    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("border-blue-500", "bg-blue-50/50");
    });
    dropzone.addEventListener("dragleave", () => {
      dropzone.classList.remove("border-blue-500", "bg-blue-50/50");
    });
    dropzone.addEventListener("drop", (e) => {
      e.preventDefault();
      dropzone.classList.remove("border-blue-500", "bg-blue-50/50");
      if (e.dataTransfer && e.dataTransfer.files.length > 0) {
        updateSelectedFile(e.dataTransfer.files[0]);
      }
    });

    $("upload-form").addEventListener("submit", handleUploadSubmit);

    // Parser Preview & Quick Edit (Step 2)
    $("btn-preview-back").addEventListener("click", closePreviewPanel);
    if ($("btn-preview-ai-fix")) {
      $("btn-preview-ai-fix").addEventListener("click", handlePreviewAiFix);
    }
    $("btn-preview-filter-errors").addEventListener("click", () => {
      if (!state.previewState) return;
      state.previewState.filterOnlyErrors = !state.previewState.filterOnlyErrors;
      updatePreviewStatsOnly();
      renderPreviewQuestions();
    });
    $("btn-preview-add-q").addEventListener("click", addEmptyPreviewQuestion);
    $("btn-preview-publish").addEventListener("click", handlePublishPreview);
    $("preview-exam-title").addEventListener("input", () => {
      const part = getActivePreviewPart();
      if (part) part.title = $("preview-exam-title").value;
    });

    // Config view
    $("btn-config-back").addEventListener("click", goHome);
    $("btn-config-export").addEventListener("click", () => {
      if (state.selectedExamSummary) openExportModal(state.selectedExamSummary);
    });
    $("btn-config-share").addEventListener("click", () => {
      if (state.selectedExamSummary) copyShareLink(state.selectedExamSummary.id);
    });
    $("config-unlimited-time").addEventListener("change", updateDurationControlsState);
    $("tab-mode-exam").addEventListener("click", () => setConfigModeTab("exam"));
    $("tab-mode-study").addEventListener("click", () => setConfigModeTab("study"));
    $("study-style-practice").addEventListener("click", () => setStudyStyle("practice"));
    $("study-style-flashcard").addEventListener("click", () => setStudyStyle("flashcard"));
    $("btn-start-study").addEventListener("click", startStudySession);
    document.querySelectorAll(".duration-preset").forEach((btn) => {
      btn.addEventListener("click", () => {
        if ($("config-unlimited-time").checked) return;
        $("config-duration").value = btn.dataset.minutes;
      });
    });
    $("btn-start-exam").addEventListener("click", startNewExamSession);

    // Practice view (v1.1)
    $("btn-practice-exit").addEventListener("click", () => {
      if (state.selectedExamSummary) openExamConfig(state.selectedExamSummary);
      else goHome();
    });
    $("btn-practice-report").addEventListener("click", () => {
      const ps = state.practiceSession;
      if (!ps) return;
      const q = ps.questions[ps.currentIndex];
      if (!q) return;
      openReportModal({
        examId: ps.examId,
        questionId: q.id,
        content: q.content,
        options: q.options_json || {},
      });
    });
    $("btn-practice-check").addEventListener("click", checkPracticeAnswer);
    $("btn-practice-ai-explain").addEventListener("click", async () => {
      const ps = state.practiceSession;
      if (!ps || !ps.checkedResult) return;
      const q = ps.questions[ps.currentIndex];
      if (!q) return;
      const btn = $("btn-practice-ai-explain");
      btn.disabled = true;
      btn.textContent = "Đang nhờ AI giải thích...";
      $("practice-error").classList.add("hidden");
      try {
        const resAi = await requestAiExplanation(q.id);
        ps.checkedResult.explanation = resAi.explanation;
        q.explanation = resAi.explanation;
        $("practice-explanation-text").textContent = resAi.explanation;
        $("practice-explanation-box").classList.remove("hidden");
        $("practice-ai-explain-wrap").classList.add("hidden");
        renderMathInElementSafe($("practice-explanation-box"));
      } catch (err) {
        $("practice-error").textContent = err.message;
        $("practice-error").classList.remove("hidden");
        btn.disabled = false;
        btn.textContent = "Giải thích bằng AI";
      }
    });
    $("btn-practice-next").addEventListener("click", nextPracticeQuestion);
    $("btn-practice-restart").addEventListener("click", () => {
      if (state.practiceSession) {
        beginPracticeSession(
          state.practiceSession.examId,
          state.practiceSession.examTitle,
          shuffleArray(state.practiceSession.questions)
        );
      }
    });
    $("btn-practice-config").addEventListener("click", () => {
      if (state.selectedExamSummary) openExamConfig(state.selectedExamSummary);
      else goHome();
    });
    $("btn-practice-home").addEventListener("click", goHome);

    // Flashcard view (v1.1)
    $("btn-flashcard-exit").addEventListener("click", () => {
      if (state.selectedExamSummary) openExamConfig(state.selectedExamSummary);
      else goHome();
    });
    $("flashcard-scene").addEventListener("click", flipFlashcard);
    $("btn-fc-flip").addEventListener("click", (e) => {
      e.currentTarget.blur();
      flipFlashcard();
    });
    $("btn-fc-unknown").addEventListener("click", (e) => {
      e.currentTarget.blur();
      rateFlashcard(false);
    });
    $("btn-fc-known").addEventListener("click", (e) => {
      e.currentTarget.blur();
      rateFlashcard(true);
    });
    $("btn-fc-report").addEventListener("click", () => {
      const fc = state.flashcardSession;
      if (!fc) return;
      const card = fc.cards[fc.currentIndex];
      if (!card) return;
      openReportModal({
        examId: fc.examId,
        questionId: card.id,
        content: card.content,
        options: card.options_json || {},
      });
    });
    $("btn-fc-ai-explain").addEventListener("click", async (e) => {
      e.stopPropagation();
      const fc = state.flashcardSession;
      if (!fc) return;
      const card = fc.cards[fc.currentIndex];
      if (!card) return;
      const btn = $("btn-fc-ai-explain");
      btn.disabled = true;
      btn.textContent = "Đang nhờ AI giải thích...";
      try {
        const resAi = await requestAiExplanation(card.id);
        card.explanation = resAi.explanation;
        $("fc-back-exp-text").textContent = resAi.explanation;
        $("fc-back-explanation").classList.remove("hidden");
        $("fc-back-ai-wrap").classList.add("hidden");
        renderMathInElementSafe($("fc-back-explanation"));
      } catch (err) {
        showToast(err.message);
        btn.disabled = false;
        btn.textContent = "Giải thích bằng AI";
      }
    });

    // Report, Mix & Export modals
    $("btn-report-close").addEventListener("click", closeReportModal);
    $("btn-report-cancel").addEventListener("click", closeReportModal);
    $("report-form").addEventListener("submit", handleReportSubmit);

    $("btn-open-mix-modal").addEventListener("click", () => openMixModal());
    $("btn-mix-close").addEventListener("click", () => closeMixModal(false));
    $("btn-mix-cancel").addEventListener("click", () => closeMixModal(false));
    $("mix-form").addEventListener("submit", handleMixSubmit);

    $("btn-export-close").addEventListener("click", closeExportModal);
    $("btn-export-cancel").addEventListener("click", closeExportModal);
    $("btn-export-download").addEventListener("click", handleExportDownload);

    // Collections / Study Sets events
    if ($("btn-open-create-collection")) {
      $("btn-open-create-collection").addEventListener("click", () => openCollectionModal(null));
    }
    if ($("tab-col-all")) {
      $("tab-col-all").addEventListener("click", () => setCollectionScope("all"));
    }
    if ($("tab-col-mine")) {
      $("tab-col-mine").addEventListener("click", () => setCollectionScope("mine"));
    }
    if ($("collections-search-input")) {
      $("collections-search-input").addEventListener("input", (e) => {
        state.collectionSearch = e.target.value || "";
        renderCollectionsGrid(getFilteredCollections());
      });
    }
    if ($("btn-refresh-collections")) {
      $("btn-refresh-collections").addEventListener("click", loadCollections);
    }
    if ($("btn-retry-collections")) {
      $("btn-retry-collections").addEventListener("click", loadCollections);
    }
    if ($("btn-collection-back")) {
      $("btn-collection-back").addEventListener("click", () => openCollectionsView());
    }
    if ($("btn-collection-share")) {
      $("btn-collection-share").addEventListener("click", () => {
        if (state.activeCollection) copyCollectionShareLink(state.activeCollection.id);
      });
    }
    if ($("btn-collection-mix")) {
      $("btn-collection-mix").addEventListener("click", () => {
        if (state.activeCollection) openMixModalForCollection(state.activeCollection);
      });
    }
    if ($("btn-collection-duplicate")) {
      $("btn-collection-duplicate").addEventListener("click", handleDuplicateActiveCollection);
    }
    if ($("btn-collection-add-menu")) {
      $("btn-collection-add-menu").addEventListener("click", (e) => {
        e.stopPropagation();
        const menu = $("collection-add-menu");
        if (!menu) return;
        const wasHidden = menu.classList.contains("hidden");
        closeAllCollectionDropdowns();
        if (wasHidden) {
          menu.classList.remove("hidden");
          $("btn-collection-add-menu").setAttribute("aria-expanded", "true");
        }
      });
    }
    if ($("btn-col-add-existing")) {
      $("btn-col-add-existing").addEventListener("click", () => {
        closeAllCollectionDropdowns();
        openAddExamsToCollectionModal();
      });
    }
    if ($("btn-col-add-create")) {
      $("btn-col-add-create").addEventListener("click", async () => {
        closeAllCollectionDropdowns();
        if (!state.activeCollection) return;
        const colId = state.activeCollection.id;
        await setCreateTargetCollection(colId, state.activeCollection.title);
        showView("view-create", { routePath: `/create?collection=${colId}` });
      });
    }
    if ($("btn-clear-target-collection")) {
      $("btn-clear-target-collection").addEventListener("click", () => {
        clearCreateTargetCollection();
        updateRouteUrl("/create", { replace: true });
      });
    }
    if ($("btn-add-exams-close")) {
      $("btn-add-exams-close").addEventListener("click", closeAddExamsToCollectionModal);
    }
    if ($("btn-add-exams-cancel")) {
      $("btn-add-exams-cancel").addEventListener("click", closeAddExamsToCollectionModal);
    }
    if ($("btn-add-exams-confirm")) {
      $("btn-add-exams-confirm").addEventListener("click", handleConfirmAddExamsToCollection);
    }
    if ($("add-exams-search")) {
      $("add-exams-search").addEventListener("input", (e) => {
        state.addExamsSearch = e.target.value || "";
        renderAddExamsPicker();
      });
    }
    document.addEventListener("click", () => {
      closeAllCollectionDropdowns();
    });
    if ($("btn-collection-edit")) {
      $("btn-collection-edit").addEventListener("click", () => {
        if (state.activeCollection) openCollectionModal(state.activeCollection);
      });
    }
    if ($("btn-collection-delete")) {
      $("btn-collection-delete").addEventListener("click", () => {
        if (state.activeCollection) confirmDeleteCollection(state.activeCollection);
      });
    }
    if ($("btn-collection-modal-close")) {
      $("btn-collection-modal-close").addEventListener("click", closeCollectionModal);
    }
    if ($("btn-collection-modal-cancel")) {
      $("btn-collection-modal-cancel").addEventListener("click", closeCollectionModal);
    }
    if ($("collection-picker-search")) {
      $("collection-picker-search").addEventListener("input", (e) => {
        state.collectionPickerSearch = e.target.value || "";
        renderCollectionModalPicker();
      });
    }
    if ($("collection-form")) {
      $("collection-form").addEventListener("submit", handleCollectionFormSubmit);
    }

    // Image Lightbox
    $("btn-lightbox-close").addEventListener("click", closeImageLightbox);
    $("image-lightbox").addEventListener("click", (e) => {
      if (e.target === $("image-lightbox")) closeImageLightbox();
    });
    $("btn-fc-retry-unknown").addEventListener("click", () => {
      const fc = state.flashcardSession;
      if (fc && fc.unknownCards.length > 0) {
        beginFlashcardSession(fc.examId, fc.examTitle, fc.unknownCards.slice(), fc.allCards);
      }
    });
    $("btn-fc-restart").addEventListener("click", () => {
      const fc = state.flashcardSession;
      if (fc) {
        beginFlashcardSession(fc.examId, fc.examTitle, fc.allCards.slice(), fc.allCards);
      }
    });
    $("btn-fc-home").addEventListener("click", goHome);

    document.addEventListener("keydown", (e) => {
      if (e.code === "Escape") {
        if (!$("confirm-modal").classList.contains("hidden")) {
          closeConfirmModal();
          return;
        }
        if (!$("auth-modal").classList.contains("hidden")) {
          closeAuthModal();
          return;
        }
        if ($("collection-modal") && !$("collection-modal").classList.contains("hidden")) {
          closeCollectionModal();
          return;
        }
        if ($("collection-add-exams-modal") && !$("collection-add-exams-modal").classList.contains("hidden")) {
          closeAddExamsToCollectionModal();
          return;
        }
      }
      if (state.currentView !== "view-flashcard") return;
      if (e.code === "Space" && !$("flashcard-stage").classList.contains("hidden")) {
        const tag = (e.target && e.target.tagName) || "";
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "BUTTON") return;
        e.preventDefault();
        flipFlashcard();
      }
    });

    // Exam view
    $("btn-submit-exam").addEventListener("click", requestManualSubmit);
    $("btn-retry-submit").addEventListener("click", submitExamAnswers);

    // Modal
    $("modal-cancel-btn").addEventListener("click", closeConfirmModal);
    $("modal-confirm-btn").addEventListener("click", () => {
      const cb = state.modalConfirmCallback;
      closeConfirmModal();
      if (cb) cb();
    });

    // Result view
    $("btn-result-history").addEventListener("click", openHistoryView);
    $("btn-retry-wrong").addEventListener("click", startRetryWrongSession);
    $("btn-retake-full").addEventListener("click", retakeFullExam);
    $("btn-result-home").addEventListener("click", goHome);
    document.querySelectorAll(".result-filter-btn").forEach((btn) => {
      btn.addEventListener("click", () => setResultFilter(btn.dataset.filter));
    });

    // Auth header & modal (v1.2)
    $("btn-open-login").addEventListener("click", () => openAuthModal("login"));
    $("btn-open-register").addEventListener("click", () => openAuthModal("register"));
    $("btn-nav-history").addEventListener("click", openHistoryView);
    $("btn-logout").addEventListener("click", handleLogout);
    $("auth-modal-close").addEventListener("click", closeAuthModal);
    $("auth-tab-login").addEventListener("click", () => setAuthModalMode("login"));
    $("auth-tab-register").addEventListener("click", () => setAuthModalMode("register"));
    $("form-login").addEventListener("submit", handleLoginSubmit);
    $("btn-login-goto-otp").addEventListener("click", () => {
      setAuthModalMode("otp", state.pendingOtpEmail);
    });
    $("form-register").addEventListener("submit", handleRegisterSubmit);
    $("form-verify-otp").addEventListener("submit", handleVerifyOtpSubmit);
    $("btn-resend-otp").addEventListener("click", handleResendOtp);
    $("btn-otp-back").addEventListener("click", () => setAuthModalMode("register"));
    $("btn-login-forgot").addEventListener("click", () => {
      setAuthModalMode("forgot", $("login-email").value.trim().toLowerCase());
    });
    $("form-forgot-password").addEventListener("submit", handleForgotPasswordSubmit);
    $("btn-forgot-back").addEventListener("click", () => setAuthModalMode("login"));
    $("form-reset-password").addEventListener("submit", handleResetPasswordSubmit);
    $("btn-reset-resend").addEventListener("click", handleResendResetOtp);
    $("btn-reset-back").addEventListener("click", () => setAuthModalMode("login"));

    // History view (v1.2)
    $("btn-history-refresh").addEventListener("click", loadHistoryList);
    $("btn-history-home").addEventListener("click", goHome);

    // Manage exam view (v1.3)
    $("btn-manage-back").addEventListener("click", goHome);
    $("manage-exam-form").addEventListener("submit", handleManageSaveExam);
    $("btn-manage-delete-exam").addEventListener("click", handleManageDeleteExam);

    // Browser Back / Forward navigation (History API)
    window.addEventListener("popstate", handlePopState);
  }

  async function init() {
    applyThemePreference(getSavedThemePreference());
    bindEvents();
    initAnalyticsHeartbeat();
    loadAuthConfig();

    const userPromise = loadCurrentUser();
    const examsPromise = loadExams();
    state.examsLoadedPromise = examsPromise;

    const pathname = normalizePathname(window.location.pathname);
    const search = window.location.search || "";
    const hasLegacyExamParam = new URLSearchParams(search).has("exam");

    // AC-02.3: Automatically restore active exam session on F5 / page reload
    const savedDraft = loadDraftFromStorage();
    if (
      savedDraft &&
      (pathname === `/exam/${savedDraft.examId}` || (pathname === "/" && !hasLegacyExamParam))
    ) {
      beginActiveSession(savedDraft, { replaceHistory: true });
      return;
    }

    updateHomeDraftBanner();
    if (pathname === "/history") {
      await userPromise;
    }
    await resolveRoute(pathname, search, { fromPopState: true });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
