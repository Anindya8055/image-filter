/**
 * Image Filter Studio — frontend controller (Parts 1–2).
 *
 * Responsibilities:
 *   - Drag & drop / browse upload with client-side pre-validation
 *   - Split original/preview viewers with synced zoom, pan and fit
 *   - Filter bar: category tabs + lazy-loaded filter thumbnails
 *   - Applying filters (with client + server caching)
 *   - Before/After comparison slider
 *
 * State is kept in a single `state` object; DOM lookups are done once.
 * The adjustment panel plugs in here in Part 3.
 */
(() => {
    "use strict";

    // ------------------------------------------------------------------ //
    // Config (mirrors the server; the server remains the authority)
    // ------------------------------------------------------------------ //
    const MAX_FILE_BYTES = 25 * 1024 * 1024;
    const ALLOWED_EXTENSIONS = ["jpg", "jpeg", "png", "webp", "bmp", "gif", "tif", "tiff"];
    const ZOOM_MIN = 0.05;
    const ZOOM_MAX = 8;
    const ZOOM_STEP = 1.25;
    const ADJUST_DEBOUNCE_MS = 220;

    // Slider definitions - mirror filters/adjustments.py (server re-clamps).
    const ADJUSTMENTS = [
        { group: "Light", key: "brightness", label: "Brightness", min: 0, max: 200, def: 100 },
        { group: "Light", key: "contrast", label: "Contrast", min: 0, max: 200, def: 100 },
        { group: "Light", key: "exposure", label: "Exposure", min: -100, max: 100, def: 0 },
        { group: "Light", key: "highlights", label: "Highlights", min: -100, max: 100, def: 0 },
        { group: "Light", key: "shadows", label: "Shadows", min: -100, max: 100, def: 0 },
        { group: "Light", key: "whites", label: "Whites", min: -100, max: 100, def: 0 },
        { group: "Light", key: "blacks", label: "Blacks", min: -100, max: 100, def: 0 },
        { group: "Color", key: "temperature", label: "Temperature", min: -100, max: 100, def: 0 },
        { group: "Color", key: "tint", label: "Tint", min: -100, max: 100, def: 0 },
        { group: "Color", key: "saturation", label: "Saturation", min: 0, max: 200, def: 100 },
        { group: "Color", key: "vibrance", label: "Vibrance", min: -100, max: 100, def: 0 },
        { group: "Color", key: "gamma", label: "Gamma", min: 50, max: 250, def: 100 },
        { group: "Color", key: "hue", label: "Hue", min: -180, max: 180, def: 0 },
        { group: "Effects", key: "sharpness", label: "Sharpness", min: 0, max: 100, def: 0 },
        { group: "Effects", key: "blur", label: "Blur", min: 0, max: 100, def: 0 },
        { group: "Effects", key: "noise_reduction", label: "Noise Reduction", min: 0, max: 100, def: 0 },
        { group: "Effects", key: "vignette", label: "Vignette", min: 0, max: 100, def: 0 },
        { group: "Effects", key: "grain", label: "Grain", min: 0, max: 100, def: 0 },
        { group: "Effects", key: "opacity", label: "Opacity", min: 0, max: 100, def: 100 },
    ];

    // ------------------------------------------------------------------ //
    // DOM
    // ------------------------------------------------------------------ //
    const el = {
        uploadStage: document.getElementById("upload-stage"),
        editorStage: document.getElementById("editor-stage"),
        dropzone: document.getElementById("dropzone"),
        fileInput: document.getElementById("file-input"),
        browseBtn: document.getElementById("browse-btn"),
        newImageBtn: document.getElementById("new-image-btn"),
        imageMeta: document.getElementById("image-meta"),
        previewCanvas: document.getElementById("preview-canvas"),
        previewImg: document.getElementById("preview-img"),
        previewSpinner: document.getElementById("preview-spinner"),
        compareBtn: document.getElementById("compare-btn"),
        compareLayer: document.getElementById("compare-layer"),
        compareImg: document.getElementById("compare-img"),
        compareHandle: document.getElementById("compare-handle"),
        filterTabs: document.getElementById("filter-tabs"),
        filterCards: document.getElementById("filter-cards"),
        adjustGroups: document.getElementById("adjust-groups"),
        resetAdjustBtn: document.getElementById("reset-adjust-btn"),
        exportName: document.getElementById("export-name"),
        exportFormat: document.getElementById("export-format"),
        exportQuality: document.getElementById("export-quality"),
        downloadBtn: document.getElementById("download-btn"),
        downloadBtnLabel: document.getElementById("download-btn-label"),
        batchDownloadBtn: document.getElementById("batch-download-btn"),
        batchBtnLabel: document.getElementById("batch-btn-label"),
        filmstrip: document.getElementById("filmstrip"),
        importLutBtn: document.getElementById("import-lut-btn"),
        lutInput: document.getElementById("lut-input"),
        zoomInBtn: document.getElementById("zoom-in-btn"),
        zoomOutBtn: document.getElementById("zoom-out-btn"),
        zoomFitBtn: document.getElementById("zoom-fit-btn"),
        zoom100Btn: document.getElementById("zoom-100-btn"),
        toast: document.getElementById("app-toast"),
        toastBody: document.getElementById("app-toast-body"),
    };

    const MAX_BATCH = 10;

    const state = {
        images: [],          // all uploaded images [{id, previewUrl, ...}]
        imageId: null,       // the ACTIVE image
        originalUrl: null,   // unfiltered preview URL of the active image
        imageWidth: 0,       // preview bitmap size (what the viewers render)
        imageHeight: 0,
        fullWidth: 0,        // full-resolution size (informational)
        fullHeight: 0,
        zoom: 1,
        panX: 0,
        panY: 0,
        uploading: false,
        catalog: null,       // {category: [{key, label}]} from /filters
        activeCategory: null,
        currentFilter: "normal",
        filteredUrls: {},    // filter key -> preview URL (client cache)
        adjustedUrls: {},    // JSON(filter+adjustments) -> URL (client cache)
        adjustments: {},     // current slider values
        applySeq: 0,         // guards against out-of-order preview responses
        compare: false,
        comparePct: 50,
        downloading: false,
    };

    const defaultAdjustments = () =>
        Object.fromEntries(ADJUSTMENTS.map((a) => [a.key, a.def]));

    const isIdentity = () =>
        ADJUSTMENTS.every((a) => state.adjustments[a.key] === a.def);

    state.adjustments = defaultAdjustments();

    // ------------------------------------------------------------------ //
    // Helpers
    // ------------------------------------------------------------------ //
    function notify(message, type = "danger") {
        el.toast.classList.remove("text-bg-danger", "text-bg-success");
        el.toast.classList.add(`text-bg-${type}`);
        el.toastBody.textContent = message;
        bootstrap.Toast.getOrCreateInstance(el.toast, { delay: 5000 }).show();
    }

    async function fetchJSON(url, options = {}, timeoutMs = 60_000) {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), timeoutMs);
        try {
            const response = await fetch(url, { ...options, signal: controller.signal });
            let payload = null;
            try { payload = await response.json(); } catch { /* non-JSON */ }
            if (!response.ok) {
                throw new Error(payload?.error || `Request failed (HTTP ${response.status}).`);
            }
            return payload;
        } catch (err) {
            if (err.name === "AbortError") {
                throw new Error("The request timed out. Please try again.");
            }
            throw err;
        } finally {
            clearTimeout(timeout);
        }
    }

    // ------------------------------------------------------------------ //
    // Upload flow
    // ------------------------------------------------------------------ //
    function validateFile(file) {
        const ext = file.name.includes(".") ? file.name.split(".").pop().toLowerCase() : "";
        if (!ALLOWED_EXTENSIONS.includes(ext)) {
            return "Unsupported file type. Please use JPG, PNG, WEBP, BMP, GIF or TIFF.";
        }
        if (file.size > MAX_FILE_BYTES) {
            return "File is too large. Maximum size is 25 MB.";
        }
        if (file.size === 0) {
            return "That file appears to be empty.";
        }
        return null;
    }

    async function uploadFiles(fileList) {
        if (state.uploading) return;

        let files = [...fileList];
        if (files.length > MAX_BATCH) {
            notify(`Up to ${MAX_BATCH} images at a time - using the first ${MAX_BATCH}.`, "success");
            files = files.slice(0, MAX_BATCH);
        }
        const valid = [];
        for (const file of files) {
            const clientError = validateFile(file);
            if (clientError) {
                notify(`${file.name}: ${clientError}`);
            } else {
                valid.push(file);
            }
        }
        if (!valid.length) return;

        state.uploading = true;
        el.dropzone.classList.add("is-busy");
        const browseLabel = el.browseBtn.innerHTML;

        const uploaded = [];
        try {
            for (let i = 0; i < valid.length; i++) {
                el.browseBtn.innerHTML =
                    '<span class="spinner-border spinner-border-sm me-2" aria-hidden="true"></span>' +
                    (valid.length > 1 ? `Uploading ${i + 1} / ${valid.length}…` : "Uploading…");
                const formData = new FormData();
                formData.append("image", valid[i]);
                const payload = await fetchJSON("upload", { method: "POST", body: formData });
                uploaded.push({
                    id: payload.image_id,
                    previewUrl: payload.preview_url,
                    width: payload.width,
                    height: payload.height,
                    previewWidth: payload.preview_width,
                    previewHeight: payload.preview_height,
                });
            }
        } catch (err) {
            notify(err.message || "Upload failed. Please try again.");
        } finally {
            state.uploading = false;
            el.dropzone.classList.remove("is-busy");
            el.browseBtn.innerHTML = browseLabel;
        }
        if (!uploaded.length) return;

        state.images = uploaded;
        state.currentFilter = "normal";
        state.filteredUrls = {};
        state.adjustedUrls = {};
        state.adjustments = defaultAdjustments();
        syncSliderUI();

        try {
            await ensureCatalog();
        } catch (err) {
            notify(err.message || "Could not load the filter catalog.");
            return;
        }
        activateImage(0);
        showEditor(state.originalUrl);
        buildFilterBar();
        renderFilmstrip();
        updateBatchButton();
    }

    /** Point the editor state at images[index] (does not reload the DOM). */
    function activateImage(index) {
        const img = state.images[index];
        state.imageId = img.id;
        state.originalUrl = img.previewUrl;
        state.imageWidth = img.previewWidth;
        state.imageHeight = img.previewHeight;
        state.fullWidth = img.width;
        state.fullHeight = img.height;
        state.filteredUrls[cacheKeyFor(img.id, "normal")] = img.previewUrl;
    }

    const cacheKeyFor = (imageId, filterKey) => `${imageId}|${filterKey}`;

    function switchImage(index) {
        if (state.images[index]?.id === state.imageId) return;
        state.applySeq++; // cancel any in-flight preview for the old image
        activateImage(index);
        el.imageMeta.textContent = `${state.fullWidth} × ${state.fullHeight} px`;
        el.compareImg.src = state.originalUrl;
        el.previewImg.onload = () => {
            el.previewImg.classList.add("is-loaded");
            zoomToFit();
        };
        renderFilmstrip();
        renderFilterCards(); // thumbnails belong to the new image
        requestPreview();    // re-apply current filter + adjustments
    }

    function renderFilmstrip() {
        const many = state.images.length > 1;
        el.filmstrip.classList.toggle("d-none", !many);
        if (!many) return;
        el.filmstrip.innerHTML = "";
        state.images.forEach((img, index) => {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = `ifs-film-thumb${img.id === state.imageId ? " active" : ""}`;
            btn.setAttribute("role", "option");
            btn.setAttribute("aria-selected", String(img.id === state.imageId));
            btn.setAttribute("aria-label", `Edit image ${index + 1} of ${state.images.length}`);
            const thumb = document.createElement("img");
            thumb.src = img.previewUrl;
            thumb.alt = "";
            thumb.loading = "lazy";
            btn.appendChild(thumb);
            btn.addEventListener("click", () => switchImage(index));
            el.filmstrip.appendChild(btn);
        });
    }

    function updateBatchButton() {
        const many = state.images.length > 1;
        el.batchDownloadBtn.classList.toggle("d-none", !many);
        if (many) {
            el.batchBtnLabel.textContent = `Download all ${state.images.length} as ZIP`;
        }
    }

    function showEditor(previewUrl) {
        el.uploadStage.classList.add("d-none");
        el.editorStage.classList.remove("d-none");
        el.imageMeta.textContent = `${state.fullWidth} × ${state.fullHeight} px`;
        setCompare(false);

        el.previewCanvas.classList.remove("is-ready");
        el.previewImg.classList.remove("is-loaded");

        el.previewImg.onload = () => {
            el.previewImg.classList.add("is-loaded");
            el.previewCanvas.classList.add("is-ready");
            zoomToFit();
        };
        el.previewImg.onerror = () =>
            notify("Could not load the preview. Please try uploading again.");

        el.previewImg.src = previewUrl;
        el.compareImg.src = previewUrl;
    }

    function resetToUpload() {
        state.images = [];
        state.imageId = null;
        state.filteredUrls = {};
        state.adjustedUrls = {};
        state.currentFilter = "normal";
        state.adjustments = defaultAdjustments();
        syncSliderUI();
        setCompare(false);
        el.filmstrip.classList.add("d-none");
        el.filmstrip.innerHTML = "";
        el.fileInput.value = "";
        el.previewImg.removeAttribute("src");
        el.compareImg.removeAttribute("src");
        el.filterCards.innerHTML = "";
        el.editorStage.classList.add("d-none");
        el.uploadStage.classList.remove("d-none");
        el.dropzone.focus();
    }

    // ------------------------------------------------------------------ //
    // Filter bar
    // ------------------------------------------------------------------ //
    async function ensureCatalog() {
        if (!state.catalog) {
            state.catalog = await fetchJSON("filters", {}, 15_000);
            state.activeCategory = Object.keys(state.catalog)[0];
        }
    }

    function buildFilterBar() {
        // Category pills
        el.filterTabs.innerHTML = "";
        Object.keys(state.catalog).forEach((category) => {
            const li = document.createElement("li");
            li.className = "nav-item";
            li.setAttribute("role", "presentation");
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = `nav-link${category === state.activeCategory ? " active" : ""}`;
            btn.textContent = category;
            btn.setAttribute("role", "tab");
            btn.addEventListener("click", () => {
                state.activeCategory = category;
                el.filterTabs.querySelectorAll(".nav-link").forEach((n) =>
                    n.classList.toggle("active", n === btn)
                );
                renderFilterCards();
            });
            li.appendChild(btn);
            el.filterTabs.appendChild(li);
        });
        renderFilterCards();
    }

    function renderFilterCards() {
        // Cards are (re)built per category; loading="lazy" means thumbnails
        // for off-screen cards are never even requested.
        el.filterCards.innerHTML = "";
        const filters = state.catalog[state.activeCategory] || [];
        filters.forEach(({ key, label }) => {
            const card = document.createElement("button");
            card.type = "button";
            card.className = `ifs-filter-card${key === state.currentFilter ? " active" : ""}`;
            card.dataset.filter = key;
            card.setAttribute("role", "option");
            card.setAttribute("aria-selected", String(key === state.currentFilter));
            card.setAttribute("aria-label", `Apply ${label} filter`);

            const img = document.createElement("img");
            img.loading = "lazy";
            img.decoding = "async";
            img.alt = "";
            img.src = `thumbnail/${state.imageId}/${key}`;

            const span = document.createElement("span");
            span.className = "ifs-filter-label";
            span.textContent = label;

            card.append(img, span);
            card.addEventListener("click", () => selectFilter(key));
            el.filterCards.appendChild(card);
        });
    }

    function markActiveCard() {
        el.filterCards.querySelectorAll(".ifs-filter-card").forEach((card) => {
            const active = card.dataset.filter === state.currentFilter;
            card.classList.toggle("active", active);
            card.setAttribute("aria-selected", String(active));
        });
    }

    function selectFilter(key) {
        if (!state.imageId || key === state.currentFilter) return;
        state.currentFilter = key;
        markActiveCard();
        requestPreview();
    }

    /**
     * Single entry point for updating the filtered preview: decides between
     * plain filter (no adjustments), /apply-filter and /adjust, with a
     * client-side cache and a sequence guard against out-of-order responses.
     */
    async function requestPreview() {
        if (!state.imageId) return;
        const seq = ++state.applySeq;
        const identity = isIdentity();
        const filterCacheKey = cacheKeyFor(state.imageId, state.currentFilter);
        const cacheKey = JSON.stringify({
            i: state.imageId, f: state.currentFilter, a: identity ? null : state.adjustments,
        });

        try {
            let url = identity ? state.filteredUrls[filterCacheKey] : state.adjustedUrls[cacheKey];
            if (!url) {
                el.previewSpinner.classList.remove("d-none");
                if (identity) {
                    const payload = await fetchJSON("apply-filter", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ image_id: state.imageId, filter: state.currentFilter }),
                    });
                    url = payload.preview_url;
                    state.filteredUrls[filterCacheKey] = url;
                } else {
                    const payload = await fetchJSON("adjust", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                            image_id: state.imageId,
                            filter: state.currentFilter,
                            adjustments: state.adjustments,
                        }),
                    });
                    url = payload.preview_url;
                    state.adjustedUrls[cacheKey] = url;
                }
            }
            // A newer request may have raced past this one - drop stale results.
            if (seq !== state.applySeq) return;
            swapPreview(url);
        } catch (err) {
            if (seq === state.applySeq) notify(err.message || "Could not update the preview.");
        } finally {
            if (seq === state.applySeq) el.previewSpinner.classList.add("d-none");
        }
    }

    // ------------------------------------------------------------------ //
    // Adjustment panel
    // ------------------------------------------------------------------ //
    let adjustTimer = null;

    function scheduleAdjust() {
        clearTimeout(adjustTimer);
        adjustTimer = setTimeout(requestPreview, ADJUST_DEBOUNCE_MS);
    }

    function buildAdjustPanel() {
        const groups = [...new Set(ADJUSTMENTS.map((a) => a.group))];
        el.adjustGroups.innerHTML = "";
        groups.forEach((group) => {
            const col = document.createElement("div");
            col.className = "mb-3";
            const title = document.createElement("div");
            title.className = "ifs-adjust-group-title";
            title.textContent = group;
            col.appendChild(title);

            ADJUSTMENTS.filter((a) => a.group === group).forEach((a) => {
                const row = document.createElement("div");
                row.className = "ifs-slider-row";

                const head = document.createElement("div");
                head.className = "ifs-slider-head";
                const label = document.createElement("label");
                label.setAttribute("for", `adj-${a.key}`);
                label.textContent = a.label;
                label.title = "Double-click to reset";
                const value = document.createElement("span");
                value.className = "ifs-slider-value";
                value.id = `adj-${a.key}-value`;
                head.append(label, value);

                const input = document.createElement("input");
                input.type = "range";
                input.id = `adj-${a.key}`;
                input.min = a.min;
                input.max = a.max;
                input.step = 1;
                input.value = a.def;
                input.setAttribute("aria-label", `${a.label}, ${a.min} to ${a.max}, default ${a.def}`);

                input.addEventListener("input", () => {
                    state.adjustments[a.key] = Number(input.value);
                    renderSliderValue(a);
                    scheduleAdjust();
                });
                // Double-click the label to reset one slider.
                label.addEventListener("dblclick", () => {
                    state.adjustments[a.key] = a.def;
                    input.value = a.def;
                    renderSliderValue(a);
                    scheduleAdjust();
                });

                row.append(head, input);
                col.appendChild(row);
            });
            el.adjustGroups.appendChild(col);
        });
        syncSliderUI();
    }

    function renderSliderValue(a) {
        const value = state.adjustments[a.key];
        const span = document.getElementById(`adj-${a.key}-value`);
        if (!span) return;
        span.textContent = String(value);
        span.classList.toggle("is-changed", value !== a.def);
    }

    function syncSliderUI() {
        ADJUSTMENTS.forEach((a) => {
            const input = document.getElementById(`adj-${a.key}`);
            if (input) input.value = state.adjustments[a.key];
            renderSliderValue(a);
        });
    }

    function resetAdjustments() {
        state.adjustments = defaultAdjustments();
        syncSliderUI();
        requestPreview();
    }

    // ------------------------------------------------------------------ //
    // LUT import
    // ------------------------------------------------------------------ //
    async function importLut(file) {
        if (!file.name.toLowerCase().endsWith(".cube")) {
            notify("Please choose a .cube LUT file.");
            return;
        }
        if (file.size > 2 * 1024 * 1024) {
            notify("LUT file is too large (max 2 MB).");
            return;
        }
        el.importLutBtn.disabled = true;
        const label = el.importLutBtn.textContent;
        el.importLutBtn.innerHTML =
            '<span class="spinner-border spinner-border-sm me-2" aria-hidden="true"></span>Importing…';
        try {
            const formData = new FormData();
            formData.append("lut", file);
            const payload = await fetchJSON("upload-lut", { method: "POST", body: formData }, 30_000);

            const entry = { key: payload.lut_key, label: payload.label };
            (state.catalog["My LUTs"] = state.catalog["My LUTs"] || []).push(entry);
            state.activeCategory = "My LUTs";
            buildFilterBar();
            selectFilter(entry.key); // apply immediately so the effect is obvious
            notify(`LUT "${payload.label}" imported.`, "success");
        } catch (err) {
            notify(err.message || "Could not import the LUT.");
        } finally {
            el.importLutBtn.disabled = false;
            el.importLutBtn.textContent = label;
            el.lutInput.value = "";
        }
    }

    // ------------------------------------------------------------------ //
    // Download
    // ------------------------------------------------------------------ //
    async function downloadImage() {
        if (!state.imageId || state.downloading) return;
        state.downloading = true;
        el.downloadBtn.disabled = true;
        el.downloadBtnLabel.innerHTML =
            '<span class="spinner-border spinner-border-sm me-2" aria-hidden="true"></span>Preparing…';

        try {
            const payload = await fetchJSON(
                "download",
                {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        image_id: state.imageId,
                        filter: state.currentFilter,
                        adjustments: state.adjustments,
                        format: el.exportFormat.value,
                        quality: Number(el.exportQuality.value),
                        filename: el.exportName.value,
                    }),
                },
                120_000 // full-resolution renders can take a while
            );
            const link = document.createElement("a");
            link.href = payload.download_url;
            link.download = payload.filename;
            document.body.appendChild(link);
            link.click();
            link.remove();
            notify(`Your image is downloading as ${payload.filename}.`, "success");
        } catch (err) {
            notify(err.message || "Could not prepare the download.");
        } finally {
            state.downloading = false;
            el.downloadBtn.disabled = false;
            el.downloadBtnLabel.textContent = "Download";
        }
    }

    async function batchDownload() {
        if (state.images.length < 2 || state.downloading) return;
        state.downloading = true;
        el.batchDownloadBtn.disabled = true;
        el.batchBtnLabel.innerHTML =
            '<span class="spinner-border spinner-border-sm me-2" aria-hidden="true"></span>Preparing ZIP…';
        try {
            const payload = await fetchJSON(
                "batch-download",
                {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        image_ids: state.images.map((img) => img.id),
                        filter: state.currentFilter,
                        adjustments: state.adjustments,
                        format: el.exportFormat.value,
                        quality: Number(el.exportQuality.value),
                        filename: el.exportName.value,
                    }),
                },
                300_000 // N full-resolution renders can take a while
            );
            const link = document.createElement("a");
            link.href = payload.download_url;
            link.download = payload.filename;
            document.body.appendChild(link);
            link.click();
            link.remove();
            notify(`${payload.count} images are downloading as ${payload.filename}.`, "success");
        } catch (err) {
            notify(err.message || "Could not prepare the batch download.");
        } finally {
            state.downloading = false;
            el.batchDownloadBtn.disabled = false;
            updateBatchButton();
        }
    }

    function swapPreview(url) {
        el.previewImg.classList.remove("is-loaded");
        el.previewImg.onload = () => el.previewImg.classList.add("is-loaded");
        el.previewImg.src = url;
    }

    // ------------------------------------------------------------------ //
    // Before / After comparison
    // ------------------------------------------------------------------ //
    function setCompare(on) {
        state.compare = on;
        el.compareBtn.setAttribute("aria-pressed", String(on));
        el.compareLayer.classList.toggle("d-none", !on);
        el.compareHandle.classList.toggle("d-none", !on);
        if (on) {
            state.comparePct = 50;
            positionCompare();
            applyTransform();
        }
    }

    function positionCompare() {
        const pct = Math.min(98, Math.max(2, state.comparePct));
        el.compareLayer.style.width = `${pct}%`;
        el.compareHandle.style.left = `${pct}%`;
        el.compareHandle.setAttribute("aria-valuenow", String(Math.round(pct)));
    }

    function bindCompareHandle() {
        let dragging = false;

        const moveTo = (clientX) => {
            const rect = el.previewCanvas.getBoundingClientRect();
            state.comparePct = ((clientX - rect.left) / rect.width) * 100;
            positionCompare();
        };

        el.compareHandle.addEventListener("pointerdown", (e) => {
            e.stopPropagation();
            dragging = true;
            el.compareHandle.setPointerCapture(e.pointerId);
        });
        el.compareHandle.addEventListener("pointermove", (e) => {
            if (dragging) moveTo(e.clientX);
        });
        const stop = () => { dragging = false; };
        el.compareHandle.addEventListener("pointerup", stop);
        el.compareHandle.addEventListener("pointercancel", stop);

        // Keyboard accessibility: arrow keys nudge the divider.
        el.compareHandle.addEventListener("keydown", (e) => {
            if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
                e.preventDefault();
                state.comparePct += e.key === "ArrowRight" ? 3 : -3;
                positionCompare();
            }
        });
    }

    // ------------------------------------------------------------------ //
    // Zoom & pan (all viewers share one transform so they stay in sync)
    // ------------------------------------------------------------------ //
    function applyTransform() {
        const t = `translate(${state.panX}px, ${state.panY}px) scale(${state.zoom})`;
        el.previewImg.style.transform = t;
        el.compareImg.style.transform = t;
    }

    function clampPan() {
        // Keep at least 60px of the image inside the viewport on every edge.
        const rect = el.previewCanvas.getBoundingClientRect();
        const w = state.imageWidth * state.zoom;
        const h = state.imageHeight * state.zoom;
        const margin = 60;
        state.panX = Math.min(rect.width - margin, Math.max(margin - w, state.panX));
        state.panY = Math.min(rect.height - margin, Math.max(margin - h, state.panY));
    }

    function setZoom(newZoom, focusX, focusY) {
        // Zoom around the focus point so the pixel under the cursor stays put.
        const zoom = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, newZoom));
        const scale = zoom / state.zoom;
        state.panX = focusX - (focusX - state.panX) * scale;
        state.panY = focusY - (focusY - state.panY) * scale;
        state.zoom = zoom;
        clampPan();
        applyTransform();
    }

    function zoomToFit() {
        const rect = el.previewCanvas.getBoundingClientRect();
        if (!state.imageWidth || !rect.width) return;
        const zoom = Math.min(
            rect.width / state.imageWidth,
            rect.height / state.imageHeight,
            1
        );
        state.zoom = zoom;
        state.panX = (rect.width - state.imageWidth * zoom) / 2;
        state.panY = (rect.height - state.imageHeight * zoom) / 2;
        applyTransform();
    }

    function zoomTo100() {
        const rect = el.previewCanvas.getBoundingClientRect();
        state.zoom = 1;
        state.panX = (rect.width - state.imageWidth) / 2;
        state.panY = (rect.height - state.imageHeight) / 2;
        clampPan();
        applyTransform();
    }

    function centerZoom(factor) {
        const rect = el.previewCanvas.getBoundingClientRect();
        setZoom(state.zoom * factor, rect.width / 2, rect.height / 2);
    }

    function bindViewer(canvas) {
        canvas.addEventListener(
            "wheel",
            (e) => {
                e.preventDefault();
                const rect = canvas.getBoundingClientRect();
                const factor = e.deltaY < 0 ? ZOOM_STEP : 1 / ZOOM_STEP;
                setZoom(state.zoom * factor, e.clientX - rect.left, e.clientY - rect.top);
            },
            { passive: false }
        );

        // Pointer Events cover mouse + touch; two active pointers = pinch zoom.
        const pointers = new Map();
        let lastPinch = null; // {dist, midX, midY}

        const pinchState = () => {
            const [a, b] = [...pointers.values()];
            return {
                dist: Math.hypot(a.x - b.x, a.y - b.y),
                midX: (a.x + b.x) / 2,
                midY: (a.y + b.y) / 2,
            };
        };

        canvas.addEventListener("pointerdown", (e) => {
            pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
            canvas.setPointerCapture(e.pointerId);
            canvas.classList.add("is-panning");
            lastPinch = pointers.size === 2 ? pinchState() : null;
        });
        canvas.addEventListener("pointermove", (e) => {
            if (!pointers.has(e.pointerId)) return;
            const prev = pointers.get(e.pointerId);
            pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });

            if (pointers.size === 2 && lastPinch) {
                const rect = canvas.getBoundingClientRect();
                const pinch = pinchState();
                if (lastPinch.dist > 0) {
                    setZoom(
                        state.zoom * (pinch.dist / lastPinch.dist),
                        pinch.midX - rect.left,
                        pinch.midY - rect.top
                    );
                }
                state.panX += pinch.midX - lastPinch.midX;
                state.panY += pinch.midY - lastPinch.midY;
                clampPan();
                applyTransform();
                lastPinch = pinch;
            } else if (pointers.size === 1) {
                state.panX += e.clientX - prev.x;
                state.panY += e.clientY - prev.y;
                clampPan();
                applyTransform();
            }
        });
        const endPointer = (e) => {
            pointers.delete(e.pointerId);
            lastPinch = pointers.size === 2 ? pinchState() : null;
            if (pointers.size === 0) canvas.classList.remove("is-panning");
        };
        canvas.addEventListener("pointerup", endPointer);
        canvas.addEventListener("pointercancel", endPointer);
    }

    // ------------------------------------------------------------------ //
    // Event wiring
    // ------------------------------------------------------------------ //
    el.browseBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        el.fileInput.click();
    });
    el.dropzone.addEventListener("click", () => el.fileInput.click());
    el.dropzone.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            el.fileInput.click();
        }
    });
    el.fileInput.addEventListener("change", () => {
        if (el.fileInput.files.length) uploadFiles(el.fileInput.files);
    });

    ["dragenter", "dragover"].forEach((evt) =>
        el.dropzone.addEventListener(evt, (e) => {
            e.preventDefault();
            el.dropzone.classList.add("is-dragover");
        })
    );
    ["dragleave", "drop"].forEach((evt) =>
        el.dropzone.addEventListener(evt, (e) => {
            e.preventDefault();
            el.dropzone.classList.remove("is-dragover");
        })
    );
    el.dropzone.addEventListener("drop", (e) => {
        const files = e.dataTransfer?.files;
        if (files?.length) uploadFiles(files);
    });
    // Don't let a stray drop outside the zone navigate the page away.
    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("drop", (e) => e.preventDefault());

    el.newImageBtn.addEventListener("click", resetToUpload);
    el.compareBtn.addEventListener("click", () => setCompare(!state.compare));
    el.resetAdjustBtn.addEventListener("click", resetAdjustments);
    el.downloadBtn.addEventListener("click", downloadImage);
    el.batchDownloadBtn.addEventListener("click", batchDownload);
    el.importLutBtn.addEventListener("click", () => el.lutInput.click());
    el.lutInput.addEventListener("change", () => {
        if (el.lutInput.files.length) importLut(el.lutInput.files[0]);
    });
    el.exportFormat.addEventListener("change", () => {
        // Quality only applies to lossy formats.
        el.exportQuality.disabled = el.exportFormat.value === "png";
    });
    el.zoomInBtn.addEventListener("click", () => centerZoom(ZOOM_STEP));
    el.zoomOutBtn.addEventListener("click", () => centerZoom(1 / ZOOM_STEP));
    el.zoomFitBtn.addEventListener("click", zoomToFit);
    el.zoom100Btn.addEventListener("click", zoomTo100);
    window.addEventListener("resize", () => {
        if (state.imageId) zoomToFit();
    });

    bindViewer(el.previewCanvas);
    bindCompareHandle();
    buildAdjustPanel();
})();
