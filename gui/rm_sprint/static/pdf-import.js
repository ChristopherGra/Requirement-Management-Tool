/* PDF import setup page: page-drop thumbnails, header/footer crop drag, live
   extraction preview. Mirrors the patterns already used for the requirements
   table — mousedown/mousemove/mouseup-on-document for dragging (see
   .col-resize-handle in table-interactions.js), fetch + innerHTML swap for a
   server-rendered fragment (see initLinkExpansion there). */
(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    var form = document.getElementById("pdf-setup-form");
    if (!form) return; // not the PDF setup page

    initExcludedPages();
    initSchemeToggle();
    initCropDrag();
    initCropPreviewPage();
    initLivePreview(form);
  });

  /* ------------------------------------------------------- excluded pages */

  function parsePageRanges(spec) {
    var excluded = {};
    (spec || "").split(",").forEach(function (part) {
      part = part.trim();
      if (!part) return;
      var m = part.split("-");
      var start = parseInt(m[0], 10);
      var end = m.length > 1 ? parseInt(m[1], 10) : start;
      if (isNaN(start) || isNaN(end)) return;
      for (var n = start; n <= end; n++) excluded[n] = true;
    });
    return excluded;
  }

  function formatPageRanges(excluded) {
    var pages = Object.keys(excluded)
      .map(Number)
      .sort(function (a, b) { return a - b; });
    if (!pages.length) return "";
    var parts = [];
    var start = pages[0];
    var prev = pages[0];
    for (var i = 1; i < pages.length; i++) {
      if (pages[i] === prev + 1) {
        prev = pages[i];
        continue;
      }
      parts.push(start === prev ? String(start) : start + "-" + prev);
      start = prev = pages[i];
    }
    parts.push(start === prev ? String(start) : start + "-" + prev);
    return parts.join(", ");
  }

  function initExcludedPages() {
    var input = document.getElementById("excluded-pages-input");
    var strip = document.getElementById("pdf-thumb-strip");
    if (!input || !strip) return;

    function applyToThumbs() {
      var excluded = parsePageRanges(input.value);
      strip.querySelectorAll(".pdf-thumb").forEach(function (img) {
        var page1 = parseInt(img.dataset.page, 10) + 1;
        img.classList.toggle("excluded", !!excluded[page1]);
      });
    }

    strip.addEventListener("click", function (e) {
      var img = e.target.closest(".pdf-thumb");
      if (!img) return;
      var page1 = parseInt(img.dataset.page, 10) + 1;
      var excluded = parsePageRanges(input.value);
      if (excluded[page1]) delete excluded[page1];
      else excluded[page1] = true;
      input.value = formatPageRanges(excluded);
      applyToThumbs();
      input.dispatchEvent(new Event("change"));
    });

    input.addEventListener("input", applyToThumbs);
    applyToThumbs();
  }

  /* ------------------------------------------------------------- scheme */

  function initSchemeToggle() {
    var select = document.getElementById("scheme-select");
    var keywordBox = document.getElementById("keyword-line-settings");
    var tableIndexGroup = document.getElementById("table-index-group");
    if (!select) return;

    function apply() {
      var isKeyword = select.value === "keyword_line";
      keywordBox.classList.toggle("d-none", !isKeyword);
      tableIndexGroup.classList.toggle("d-none", isKeyword);
    }
    select.addEventListener("change", apply);
    apply();
  }

  /* --------------------------------------------------------- crop drag */

  function initCropDrag() {
    var stage = document.getElementById("pdf-crop-stage");
    var image = document.getElementById("pdf-crop-image");
    var headerInput = document.getElementById("header-pt-input");
    var footerInput = document.getElementById("footer-pt-input");
    if (!stage || !image) return;

    var pageHeightPt = parseFloat(stage.dataset.pageHeightPt) || 1;
    var shadeTop = stage.querySelector(".crop-shade-top");
    var shadeBottom = stage.querySelector(".crop-shade-bottom");
    var lineHeader = stage.querySelector(".crop-line-header");
    var lineFooter = stage.querySelector(".crop-line-footer");

    function render() {
      var headerPt = Math.max(0, parseFloat(headerInput.value) || 0);
      var footerPt = Math.max(0, parseFloat(footerInput.value) || 0);
      var headerPct = Math.min(100, (headerPt / pageHeightPt) * 100);
      var footerPct = Math.min(100, (footerPt / pageHeightPt) * 100);
      shadeTop.style.height = headerPct + "%";
      shadeBottom.style.height = footerPct + "%";
      lineHeader.style.top = headerPct + "%";
      lineFooter.style.top = 100 - footerPct + "%";
    }

    function startDrag(which, evt) {
      evt.preventDefault();
      document.body.classList.add("crop-dragging");

      function onMove(moveEvt) {
        var rect = image.getBoundingClientRect();
        var fraction = (moveEvt.clientY - rect.top) / rect.height;
        fraction = Math.min(1, Math.max(0, fraction));
        if (which === "header") {
          headerInput.value = Math.round(fraction * pageHeightPt);
        } else {
          footerInput.value = Math.round((1 - fraction) * pageHeightPt);
        }
        render();
      }
      function onUp() {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
        document.body.classList.remove("crop-dragging");
        headerInput.dispatchEvent(new Event("change"));
      }
      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
    }

    lineHeader.addEventListener("mousedown", function (e) { startDrag("header", e); });
    lineFooter.addEventListener("mousedown", function (e) { startDrag("footer", e); });
    headerInput.addEventListener("input", render);
    footerInput.addEventListener("input", render);
    image.addEventListener("load", render);
    render();
  }

  /* ------------------------------------------------------ preview page */

  function initCropPreviewPage() {
    var pageInput = document.getElementById("crop-preview-page");
    var image = document.getElementById("pdf-crop-image");
    if (!pageInput || !image) return;
    pageInput.addEventListener("change", function () {
      var page0 = Math.max(0, (parseInt(pageInput.value, 10) || 1) - 1);
      image.src = image.dataset.pageUrl.replace("__PAGE__", page0);
    });
  }

  /* -------------------------------------------------------- live preview */

  function initLivePreview(form) {
    var container = document.getElementById("pdf-preview-container");
    var url = form.dataset.previewUrl;
    if (!container || !url) return;

    var timer = null;
    function scheduleRefresh() {
      if (timer) clearTimeout(timer);
      timer = setTimeout(refresh, 400);
    }

    function refresh() {
      var data = new FormData(form);
      fetch(url, { method: "POST", body: data, headers: { Accept: "text/html" } })
        .then(function (r) { return r.text(); })
        .then(function (html) {
          container.innerHTML = html;
        })
        .catch(function () {
          container.innerHTML = '<p class="text-danger">Preview failed — the settings below still apply when you continue.</p>';
        });
    }

    form.addEventListener("input", scheduleRefresh);
    form.addEventListener("change", scheduleRefresh);
    refresh();
  }
})();
