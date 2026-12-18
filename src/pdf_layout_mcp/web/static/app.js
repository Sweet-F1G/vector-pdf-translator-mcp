(() => {
  const state = {
    config: null,
    job: null,
    mode: "bridge",
    activeTab: "compare",
    currentPage: 1,
    batches: [],
    pollTimer: null,
    cacheDraft: {},
    glossaryDraft: [],
  };

  const $ = (id) => document.getElementById(id);

  function showToast(msg, kind = "ok") {
    const el = $("toast");
    el.textContent = msg;
    el.className = `toast ${kind}`;
    el.classList.remove("hidden");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.add("hidden"), 5000);
  }

  async function apiJson(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  function isRtlTarget(lang) {
    const low = (lang || "").toLowerCase();
    return low.includes("arabic") || low.includes("hebrew") || low === "ar" || low === "he" || low === "fa" || low === "ur";
  }

  function updateRtlVisibility() {
    $("rtl-box").classList.toggle("hidden", !isRtlTarget($("tgt-lang").value));
  }

  function setMode(mode) {
    state.mode = mode;
    $("mode-bridge-btn").classList.toggle("active", mode === "bridge");
    $("mode-api-btn").classList.toggle("active", mode === "api");
    $("panel-bridge").classList.toggle("hidden", mode !== "bridge");
    $("panel-api").classList.toggle("hidden", mode !== "api");
  }

  function setTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    if (!state.job) return;
    $("empty-state").classList.add("hidden");
    ["compare", "segments", "glossary"].forEach((t) => {
      $(`tab-${t}`).classList.toggle("hidden", t !== tab);
    });
  }

  function syncJobUI(job) {
    state.job = job;
    state.cacheDraft = { ...(job.cache || {}) };
    state.glossaryDraft = Object.entries(job.glossary || {}).map(([k, v]) => ({ k, v }));

    $("file-meta").textContent = `${job.filename} · ${job.page_count} page(s) · ${job.total_segments} unique segments`;
    $("btn-gen-prompts").disabled = false;
    $("btn-api-translate").disabled = false;
    $("btn-render").disabled = false;
    $("btn-export-cache").disabled = false;
    $("btn-download-pdf").disabled = !job.has_output;

    $("job-stats").classList.remove("hidden");
    $("stat-pages").textContent = `${job.page_count} page(s)`;
    $("stat-segs").textContent = `${job.translated_segments} / ${job.total_segments} translated`;
    $("stat-segs").className = job.pending_segments === 0 && job.total_segments > 0 ? "stat good" : "stat";

    const auditEl = $("stat-audit");
    if (!job.has_output) {
      auditEl.textContent = "Not rendered yet";
      auditEl.className = "stat";
    } else if (job.audit && job.audit.total_residual_lines === 0) {
      auditEl.textContent = "Audit: 0 residual lines";
      auditEl.className = "stat good";
    } else if (job.audit) {
      auditEl.textContent = `Audit: ${job.audit.total_residual_lines} residual line(s)`;
      auditEl.className = "stat warn";
    }

    if (state.currentPage > job.page_count) state.currentPage = 1;
    setTab(state.activeTab);
    refreshPreviews();
    renderSegmentsTable();
    renderGlossaryTable();
  }

  function refreshPreviews() {
    if (!state.job) return;
    const p = state.currentPage;
    const total = state.job.page_count;
    const v = state.job.render_version || 0;
    $("page-indicator").textContent = `Page ${p} of ${total}`;
    $("btn-prev-page").disabled = p <= 1;
    $("btn-next-page").disabled = p >= total;

    $("img-orig").src = `/api/studio/jobs/${state.job.job_id}/preview?kind=orig&page=${p}&v=${v}`;
    if (state.job.has_output) {
      $("img-trans").src = `/api/studio/jobs/${state.job.job_id}/preview?kind=translated&page=${p}&v=${v}`;
      $("img-trans").classList.remove("hidden");
      $("trans-placeholder").classList.add("hidden");
    } else {
      $("img-trans").classList.add("hidden");
      $("trans-placeholder").classList.remove("hidden");
    }
  }

  function renderSegmentsTable() {
    const tbody = $("seg-tbody");
    tbody.innerHTML = "";
    const q = ($("seg-search").value || "").toLowerCase();
    const filter = $("seg-filter").value;
    const entries = Object.entries(state.cacheDraft);

    entries.forEach(([src, tgt], idx) => {
      const isPending = !String(tgt || "").trim();
      if (filter === "pending" && !isPending) return;
      if (filter === "translated" && isPending) return;
      if (q && !src.toLowerCase().includes(q) && !String(tgt || "").toLowerCase().includes(q)) return;

      const tr = document.createElement("tr");
      const tdNum = document.createElement("td");
      tdNum.textContent = String(idx + 1);
      const tdSrc = document.createElement("td");
      tdSrc.className = "src-cell";
      tdSrc.textContent = src;

      const tdTgt = document.createElement("td");
      const inp = document.createElement("input");
      inp.type = "text";
      inp.className = `cell-input${isPending ? " pending" : ""}`;
      inp.value = tgt || "";
      inp.placeholder = "Enter translation...";
      inp.addEventListener("input", () => {
        state.cacheDraft[src] = inp.value;
        inp.classList.toggle("pending", !inp.value.trim());
      });
      tdTgt.appendChild(inp);

      tr.append(tdNum, tdSrc, tdTgt);
      tbody.appendChild(tr);
    });
  }

  function getGlossaryObject() {
    const obj = {};
    state.glossaryDraft.forEach(({ k, v }) => {
      if (k && k.trim() && v && v.trim()) obj[k.trim()] = v.trim();
    });
    return obj;
  }

  function renderGlossaryTable() {
    const tbody = $("glossary-tbody");
    tbody.innerHTML = "";
    state.glossaryDraft.forEach((item, idx) => {
      const tr = document.createElement("tr");
      const tdK = document.createElement("td");
      const inpK = document.createElement("input");
      inpK.type = "text";
      inpK.className = "cell-input";
      inpK.placeholder = "Source term (e.g. жила)";
      inpK.value = item.k;
      inpK.addEventListener("input", () => { state.glossaryDraft[idx].k = inpK.value; });
      tdK.appendChild(inpK);

      const tdV = document.createElement("td");
      const inpV = document.createElement("input");
      inpV.type = "text";
      inpV.className = "cell-input";
      inpV.placeholder = "Target translation (e.g. conductor)";
      inpV.value = item.v;
      inpV.addEventListener("input", () => { state.glossaryDraft[idx].v = inpV.value; });
      tdV.appendChild(inpV);

      const tdDel = document.createElement("td");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn ghost small";
      btn.textContent = "×";
      btn.addEventListener("click", () => {
        state.glossaryDraft.splice(idx, 1);
        renderGlossaryTable();
      });
      tdDel.appendChild(btn);

      tr.append(tdK, tdV, tdDel);
      tbody.appendChild(tr);
    });
  }

  async function handleFileUpload(file) {
    if (!file) return;
    $("file-meta").textContent = `Uploading & extracting ${file.name}...`;
    try {
      const b64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = () => reject(new Error("Failed to read PDF file."));
        reader.readAsDataURL(file);
      });
      const patterns = ($("protected-input").value || "").trim();
      const job = await apiJson("/api/studio/jobs", {
        method: "POST",
        body: JSON.stringify({
          filename: file.name,
          content_base64: b64,
          pages: ($("pages-input").value || "").trim() || null,
          extra_protected_patterns: patterns ? [patterns] : [],
        }),
      });
      state.currentPage = 1;
      state.batches = [];
      $("bridge-batches-wrap").classList.add("hidden");
      syncJobUI(job);
      showToast(`Extracted ${job.total_segments} segments from ${job.page_count} page(s).`, "ok");
    } catch (err) {
      $("file-meta").textContent = "Upload failed";
      showToast(err.message, "err");
    }
  }

  async function loadConfig() {
    try {
      const cfg = await apiJson("/api/studio/config");
      state.config = cfg;
      const pills = $("status-pills");
      pills.innerHTML = `<span class="pill ok">PyMuPDF</span><span class="pill ok">OpenAPI v${cfg.version}</span>`;
      let anyReady = false;
      Object.entries(cfg.providers || {}).forEach(([key, info]) => {
        const span = document.createElement("span");
        span.className = `pill${info.ready ? " ok" : ""}`;
        span.textContent = key;
        pills.appendChild(span);
        if (info.ready) anyReady = true;
      });
      if (anyReady) {
        const firstReady = Object.keys(cfg.providers).find((k) => cfg.providers[k].ready);
        if (firstReady) $("api-provider").value = firstReady;
      }
      updateModelPlaceholder();
    } catch (err) {
      showToast(`Config load warning: ${err.message}`, "err");
    }
  }

  function updateModelPlaceholder() {
    if (!state.config || !state.config.providers) return;
    const prov = $("api-provider").value;
    const info = state.config.providers[prov];
    if (info) {
      $("api-model").placeholder = info.default_model || "";
      $("api-base-url").placeholder = info.base_url || "Provider default";
    }
  }

  function renderSelectedBatch() {
    const idx = parseInt($("bridge-batch-select").value || "0", 10);
    const b = state.batches[idx];
    if (!b) return;
    $("bridge-prompt-preview").value = b.prompt;
  }

  async function saveCacheDraft() {
    if (!state.job) return;
    const updated = await apiJson(`/api/studio/jobs/${state.job.job_id}/cache`, {
      method: "POST",
      body: JSON.stringify({
        cache: state.cacheDraft,
        glossary: getGlossaryObject(),
      }),
    });
    syncJobUI(updated);
    return updated;
  }

  async function renderTranslatedPdf() {
    if (!state.job) return;
    $("btn-render").disabled = true;
    $("btn-render").textContent = "Rendering PDF...";
    try {
      await saveCacheDraft();
      const updated = await apiJson(`/api/studio/jobs/${state.job.job_id}/render`, {
        method: "POST",
        body: JSON.stringify({
          target_lang: $("tgt-lang").value,
          mirror_layout: $("mirror-layout").value,
        }),
      });
      syncJobUI(updated);
      setTab("compare");
      showToast("Translated PDF rendered! Inspect Before / After previews or click Download PDF.", "ok");
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      $("btn-render").disabled = false;
      $("btn-render").textContent = "Render Translated PDF";
    }
  }

  function startProgressPolling() {
    clearInterval(state.pollTimer);
    state.pollTimer = setInterval(async () => {
      if (!state.job) return;
      try {
        const job = await apiJson(`/api/studio/jobs/${state.job.job_id}`);
        const prog = job.progress || {};
        const pct = prog.total > 0 ? Math.round((prog.done / prog.total) * 100) : 100;
        $("api-progress-bar").style.width = `${Math.min(100, Math.max(8, pct))}%`;
        $("api-progress-text").textContent = prog.error ? `Error: ${prog.error}` : (prog.message || "Working...");

        if (prog.state === "done") {
          clearInterval(state.pollTimer);
          $("btn-api-translate").disabled = false;
          syncJobUI(job);
          showToast(prog.message || "Auto-translation finished!", "ok");
        } else if (prog.state === "error") {
          clearInterval(state.pollTimer);
          $("btn-api-translate").disabled = false;
          showToast(prog.error || "API translation failed.", "err");
        }
      } catch (err) {
        clearInterval(state.pollTimer);
        $("btn-api-translate").disabled = false;
        showToast(err.message, "err");
      }
    }, 900);
  }

  // Wire events
  const dz = $("dropzone");
  const fileInp = $("pdf-input");
  dz.addEventListener("click", () => fileInp.click());
  dz.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") fileInp.click(); });
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    const f = e.dataTransfer.files && e.dataTransfer.files[0];
    if (f) handleFileUpload(f);
  });
  fileInp.addEventListener("change", () => {
    if (fileInp.files && fileInp.files[0]) handleFileUpload(fileInp.files[0]);
  });

  $("tgt-lang").addEventListener("change", updateRtlVisibility);
  $("api-provider").addEventListener("change", updateModelPlaceholder);
  $("mode-bridge-btn").addEventListener("click", () => setMode("bridge"));
  $("mode-api-btn").addEventListener("click", () => setMode("api"));

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => setTab(btn.dataset.tab));
  });

  $("btn-prev-page").addEventListener("click", () => {
    if (state.currentPage > 1) { state.currentPage -= 1; refreshPreviews(); }
  });
  $("btn-next-page").addEventListener("click", () => {
    if (state.job && state.currentPage < state.job.page_count) { state.currentPage += 1; refreshPreviews(); }
  });

  $("seg-search").addEventListener("input", renderSegmentsTable);
  $("seg-filter").addEventListener("change", renderSegmentsTable);

  $("btn-gen-prompts").addEventListener("click", async () => {
    if (!state.job) return;
    try {
      const res = await apiJson(`/api/studio/jobs/${state.job.job_id}/bridge-prompts`, {
        method: "POST",
        body: JSON.stringify({
          source_lang: $("src-lang").value,
          target_lang: $("tgt-lang").value,
          dialect: isRtlTarget($("tgt-lang").value) ? $("arabic-dialect").value : null,
          batch_size: parseInt($("bridge-batch-size").value, 10),
          only_pending: true,
          glossary: getGlossaryObject(),
        }),
      });
      state.batches = res.batches || [];
      if (!state.batches.length) {
        showToast("All segments are already translated! You can click Render Translated PDF.", "ok");
        $("bridge-batches-wrap").classList.add("hidden");
        return;
      }
      const sel = $("bridge-batch-select");
      sel.innerHTML = "";
      state.batches.forEach((b, idx) => {
        const opt = document.createElement("option");
        opt.value = String(idx);
        opt.textContent = `Batch ${b.batch_index} / ${b.total_batches} (${b.item_count} segments)`;
        sel.appendChild(opt);
      });
      $("bridge-batches-wrap").classList.remove("hidden");
      renderSelectedBatch();
      showToast(`Generated ${state.batches.length} prompt batch(es). Click Copy Prompt.`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  $("bridge-batch-select").addEventListener("change", renderSelectedBatch);

  $("btn-copy-prompt").addEventListener("click", async () => {
    const txt = $("bridge-prompt-preview").value;
    if (!txt) return;
    try {
      await navigator.clipboard.writeText(txt);
      showToast("Prompt copied! Paste it into Kimi, ChatGPT, Claude, or Gemini.", "ok");
    } catch {
      $("bridge-prompt-preview").select();
      document.execCommand("copy");
      showToast("Prompt copied to clipboard.", "ok");
    }
  });

  $("btn-import-json").addEventListener("click", async () => {
    if (!state.job) return;
    const idx = parseInt($("bridge-batch-select").value || "0", 10);
    const batch = state.batches[idx];
    try {
      const updated = await apiJson(`/api/studio/jobs/${state.job.job_id}/bridge-import`, {
        method: "POST",
        body: JSON.stringify({
          raw_json: $("bridge-json-input").value,
          batch_keys: batch ? batch.keys : null,
        }),
      });
      $("bridge-json-input").value = "";
      syncJobUI(updated);
      showToast(`Imported ${updated.imported_now || 0} translation(s). ${updated.pending_segments} remaining.`, "ok");
      if (batch && idx + 1 < state.batches.length) {
        $("bridge-batch-select").value = String(idx + 1);
        renderSelectedBatch();
      }
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  $("btn-api-translate").addEventListener("click", async () => {
    if (!state.job) return;
    $("btn-api-translate").disabled = true;
    $("api-progress-wrap").classList.remove("hidden");
    $("api-progress-bar").style.width = "10%";
    $("api-progress-text").textContent = "Contacting LLM provider...";
    try {
      await apiJson(`/api/studio/jobs/${state.job.job_id}/translate-api`, {
        method: "POST",
        body: JSON.stringify({
          source_lang: $("src-lang").value,
          target_lang: $("tgt-lang").value,
          dialect: isRtlTarget($("tgt-lang").value) ? $("arabic-dialect").value : null,
          provider: $("api-provider").value,
          model: ($("api-model").value || "").trim() || null,
          api_key: ($("api-key").value || "").trim() || null,
          base_url: ($("api-base-url").value || "").trim() || null,
          glossary: getGlossaryObject(),
        }),
      });
      startProgressPolling();
    } catch (err) {
      $("btn-api-translate").disabled = false;
      showToast(err.message, "err");
    }
  });

  $("btn-render").addEventListener("click", renderTranslatedPdf);
  $("btn-save-cache").addEventListener("click", async () => {
    try {
      await saveCacheDraft();
      showToast("Saved segment edits & glossary.", "ok");
    } catch (err) { showToast(err.message, "err"); }
  });
  $("btn-save-rerender").addEventListener("click", renderTranslatedPdf);

  $("btn-add-term").addEventListener("click", () => {
    state.glossaryDraft.push({ k: "", v: "" });
    renderGlossaryTable();
  });

  $("btn-load-sample-glossary").addEventListener("click", () => {
    const sample = [
      { k: "жила", v: "conductor" },
      { k: "броня", v: "armor" },
      { k: "оболочка", v: "sheath" },
      { k: "оптическое волокно", v: "optical fiber" },
      { k: "номинальное напряжение", v: "rated voltage" },
      { k: "строительная длина", v: "delivery length" },
    ];
    const existing = new Set(state.glossaryDraft.map((x) => x.k));
    sample.forEach((item) => { if (!existing.has(item.k)) state.glossaryDraft.push(item); });
    renderGlossaryTable();
    showToast("Loaded sample electrical/cable glossary terms.", "ok");
  });

  $("btn-save-glossary").addEventListener("click", async () => {
    try {
      await saveCacheDraft();
      showToast("Glossary saved for next prompt / API batch.", "ok");
    } catch (err) { showToast(err.message, "err"); }
  });

  $("btn-download-pdf").addEventListener("click", () => {
    if (!state.job) return;
    window.location.href = `/api/studio/jobs/${state.job.job_id}/download`;
  });

  $("btn-export-cache").addEventListener("click", () => {
    if (!state.job) return;
    window.location.href = `/api/studio/jobs/${state.job.job_id}/cache-export`;
  });

  updateRtlVisibility();
  loadConfig();
})();
