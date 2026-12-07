// Requirements table: column layout, Direct Link expansion and inline editing.
// Vanilla JS, no build step: this file is served as-is from /static.
//
// Layout state (which columns are visible, how wide they are) is a per-project
// preference in localStorage, so it never reloads the page and never becomes a
// shared setting. Widths sit on the <th> — the table is table-layout: fixed, so
// those are binding and a resize grows the table rather than squeezing its
// neighbours.
(function () {
  "use strict";

  var MIN_COL_WIDTH = 40; // px

  /* ---------------------------------------------------------------- state */

  function storageKey(table, kind) {
    return (
      "rm-sprint:" + kind + ":" + (table.dataset.storageKey || window.location.pathname)
    );
  }

  function loadState(table, kind) {
    try {
      return JSON.parse(window.localStorage.getItem(storageKey(table, kind))) || null;
    } catch (e) {
      return null; // unavailable or malformed — fall back to the defaults
    }
  }

  function saveState(table, kind, value) {
    try {
      window.localStorage.setItem(storageKey(table, kind), JSON.stringify(value));
    } catch (e) {
      /* localStorage unavailable — the layout still works for this session */
    }
  }

  function headers(table) {
    return Array.prototype.slice.call(table.querySelectorAll("thead th[data-col]"));
  }

  /* -------------------------------------------------------------- widths */

  // Keyed by column, not by index: the column set changes (chooser, schema)
  // and index-keyed widths would silently land on the wrong columns.
  function restoreWidths(table) {
    var widths = loadState(table, "colwidths");
    if (!widths) return;
    headers(table).forEach(function (th) {
      var width = widths[th.dataset.col];
      if (width) th.style.width = width;
    });
  }

  function persistWidths(table) {
    var widths = {};
    headers(table).forEach(function (th) {
      if (th.style.width) widths[th.dataset.col] = th.style.width;
    });
    saveState(table, "colwidths", widths);
  }

  function resetWidths(table) {
    headers(table).forEach(function (th) {
      th.style.width = th.dataset.defaultWidth;
    });
    persistWidths(table);
  }

  // Widen the column to its widest visible content, the way a spreadsheet
  // does. Measured by letting the cells size themselves for one frame with the
  // fixed layout suspended, rather than by guessing from character counts.
  function autoFit(table, th) {
    var index = headers(table).indexOf(th) + 1;
    var cells = table.querySelectorAll(
      "tbody > tr > td:nth-child(" + index + ")"
    );
    var probe = document.createElement("span");
    probe.style.cssText =
      "position:absolute;visibility:hidden;white-space:pre;font:inherit";
    document.body.appendChild(probe);
    var widest = 0;
    for (var i = 0; i < cells.length && i < 400; i++) {
      probe.textContent = cells[i].textContent.trim().split("\n")[0];
      widest = Math.max(widest, probe.offsetWidth);
    }
    probe.textContent = th.textContent.trim();
    widest = Math.max(widest, probe.offsetWidth);
    document.body.removeChild(probe);
    th.style.width = Math.max(MIN_COL_WIDTH, Math.min(widest + 32, 900)) + "px";
    persistWidths(table);
  }

  function initResizableColumns(table) {
    var ths = headers(table);
    ths.forEach(function (th) {
      th.dataset.defaultWidth = th.style.width;
    });
    restoreWidths(table);

    ths.forEach(function (th) {
      var handle = document.createElement("span");
      handle.className = "col-resize-handle";
      th.appendChild(handle);

      handle.addEventListener("mousedown", function (e) {
        e.preventDefault();
        e.stopPropagation();
        var startX = e.pageX;
        var startWidth = th.getBoundingClientRect().width;
        document.body.classList.add("col-resizing");

        // rAF-throttled like fitTableViewports's resize handler below: writing
        // th.style.width on every raw mousemove forces a layout recalc (the
        // table is table-layout: fixed) up to 60+ times/sec while dragging.
        var pendingX = null;
        function onMove(moveEvt) {
          pendingX = moveEvt.pageX;
          if (onMove.raf) return;
          onMove.raf = window.requestAnimationFrame(function () {
            onMove.raf = null;
            var next = Math.max(MIN_COL_WIDTH, startWidth + (pendingX - startX));
            th.style.width = next + "px";
          });
        }
        function onUp() {
          document.removeEventListener("mousemove", onMove);
          document.removeEventListener("mouseup", onUp);
          if (onMove.raf) window.cancelAnimationFrame(onMove.raf);
          document.body.classList.remove("col-resizing");
          persistWidths(table);
        }
        document.addEventListener("mousemove", onMove);
        document.addEventListener("mouseup", onUp);
      });

      handle.addEventListener("dblclick", function (e) {
        e.preventDefault();
        e.stopPropagation();
        autoFit(table, th);
      });
      // The handle sits on top of the header's sort link; keep a click on it
      // from navigating.
      handle.addEventListener("click", function (e) {
        e.preventDefault();
        e.stopPropagation();
      });
    });
  }

  /* ---------------------------------------------------- column visibility */

  function applyVisibility(table, hidden) {
    table.classList.add("hide-col");
    headers(table).forEach(function (th) {
      var box = document.getElementById("colcheck-" + th.dataset.col);
      if (box) box.checked = hidden.indexOf(th.dataset.col) === -1;
    });
    setHiddenStyle(table, hidden);
    saveState(table, "hiddencols", hidden);
  }

  // One generated stylesheet rule per hidden column, instead of walking every
  // cell to toggle a class. Both <th> and <td> already carry a c-<key> class
  // (requirements_table.html, _requirement_row.html), so a single rule set
  // covers headers and body cells together — and, unlike the per-cell pass it
  // replaces, needs no re-run for rows fetched later (Direct Link expansion):
  // the rule matches on class, not on when the cell was inserted. On
  // large documents the old pass walked 15-25k cells on every toggle;
  // this is O(hidden columns) instead.
  function setHiddenStyle(table, hidden) {
    if (!table.hideColStyle) {
      table.hideColStyle = document.createElement("style");
      document.head.appendChild(table.hideColStyle);
    }
    var selectors = hidden.map(function (key) {
      return ".table-reqs.hide-col .c-" + key;
    });
    table.hideColStyle.textContent = selectors.length
      ? selectors.join(", ") + " { display: none; }"
      : "";
  }

  function currentHidden(table) {
    return headers(table)
      .filter(function (th) {
        var box = document.getElementById("colcheck-" + th.dataset.col);
        return box && !box.checked;
      })
      .map(function (th) {
        return th.dataset.col;
      });
  }

  function initColumnChooser(table) {
    var saved = loadState(table, "hiddencols");
    // Defaults come from the server's column model: anything not checked in
    // the chooser markup starts hidden.
    var defaultHidden = headers(table)
      .filter(function (th) {
        var box = document.getElementById("colcheck-" + th.dataset.col);
        return box && !box.dataset.defaultOn;
      })
      .map(function (th) {
        return th.dataset.col;
      });
    applyVisibility(table, saved || defaultHidden);

    document.querySelectorAll(".column-chooser input[data-col]").forEach(function (box) {
      box.addEventListener("change", function () {
        var hidden = currentHidden(table);
        var key = box.dataset.col;
        var at = hidden.indexOf(key);
        if (box.checked && at !== -1) hidden.splice(at, 1);
        if (!box.checked && at === -1) hidden.push(key);
        applyVisibility(table, hidden);
      });
    });

    var toDefault = document.querySelector("[data-cols-default]");
    if (toDefault) {
      toDefault.addEventListener("click", function () {
        applyVisibility(table, defaultHidden);
      });
    }
    var toAll = document.querySelector("[data-cols-all]");
    if (toAll) {
      toAll.addEventListener("click", function () {
        applyVisibility(table, []);
      });
    }
    var reset = document.querySelector("[data-widths-reset]");
    if (reset) {
      reset.addEventListener("click", function () {
        resetWidths(table);
      });
    }
  }

  /* ------------------------------------------------- Direct Link expansion */

  // Rows are fetched the first time their key is clicked and then kept, so
  // toggling the same link again is instant. Pre-rendering them hidden cost
  // 29% of a 5.4 MB page for rows that were mostly never opened.
  function initLinkExpansion(table) {
    table.addEventListener("click", function (e) {
      var btn = e.target.closest(".link-toggle");
      if (!btn) return;

      var group = btn.closest("tbody.req-group");
      var anchor = btn.closest("tr");
      // Restricted to tr: the button names its target row in data-target-row,
      // and a looser selector matches the button itself.
      var existing = group.querySelector('tr[data-row="' + btn.dataset.targetRow + '"]');
      if (existing) {
        existing.classList.toggle("d-none");
        btn.classList.toggle("active");
        return;
      }
      if (btn.dataset.loading) return;
      btn.dataset.loading = "1";

      var url =
        table.dataset.rowUrl.replace("__ID__", btn.dataset.reqId) +
        "?rel=" +
        btn.dataset.rel;
      fetch(url, { headers: { Accept: "text/html" } })
        .then(function (r) {
          if (!r.ok) throw new Error("row " + r.status);
          return r.text();
        })
        .then(function (html) {
          var host = document.createElement("tbody");
          host.innerHTML = html.trim();
          var row = host.querySelector("tr");
          if (!row) return;
          row.dataset.row = btn.dataset.targetRow;
          // Column visibility is a stylesheet rule keyed on the c-<key> class
          // every cell already carries, so a freshly-fetched row is correctly
          // hidden/shown without touching it here.
          if (btn.dataset.rel === "parent") {
            group.insertBefore(row, anchor);
          } else {
            anchor.parentNode.insertBefore(row, anchor.nextSibling);
          }
          btn.classList.add("active");
        })
        .catch(function () {
          btn.classList.add("text-danger");
          btn.title = "could not load this requirement";
        })
        .finally(function () {
          delete btn.dataset.loading;
        });
    });
  }

  /* -------------------------------------------------------- inline editing */

  // Opening a clamped prose cell and editing it are one state: the cell becomes
  // a textarea holding the full text. Nothing commits until the row is saved,
  // so a stray keystroke costs nothing.
  function openEditor(cell) {
    if (cell.querySelector("textarea")) return;
    var area = document.createElement("textarea");
    area.className = "form-control form-control-sm cell-edit-area";
    area.value = cell.dataset.value !== undefined ? cell.dataset.value : cell.textContent.trim();
    cell.dataset.value = area.value;
    cell.textContent = "";
    cell.appendChild(area);
    cell.classList.add("open");
    area.style.height = Math.min(area.scrollHeight + 4, 400) + "px";
    area.focus();

    area.addEventListener("input", function () {
      area.style.height = "auto";
      area.style.height = Math.min(area.scrollHeight + 4, 400) + "px";
    });
    area.addEventListener("keydown", function (e) {
      if (e.key === "Escape") closeEditor(cell, cell.dataset.value);
    });
  }

  function closeEditor(cell, text) {
    cell.textContent = text;
    cell.dataset.value = text;
    cell.classList.remove("open");
  }

  function initInlineEditing(table) {
    table.addEventListener("click", function (e) {
      var editable = e.target.closest(".cell-editable");
      if (editable && !e.target.closest("textarea")) {
        openEditor(editable);
        return;
      }
      var clamped = e.target.closest(".cell-clamp");
      if (clamped && !clamped.classList.contains("cell-editable")) {
        clamped.classList.toggle("open");
      }
    });

    // A requirement that does not apply cannot be complied with. The server
    // enforces this on every write; echoing it here just means you see it
    // happen instead of watching the value change after a save.
    table.addEventListener("input", function (e) {
      var input = e.target;
      if (!input.name || input.name !== "applicability") return;
      if (input.value.trim().toUpperCase() !== "N") return;
      var row = input.closest("tr");
      var compliance = row && row.querySelector("input[name='compliance']");
      if (compliance) compliance.value = "-";
    });

    // Background save, the resolve-actions.js pattern: post the row, restate it
    // in place. The plain form POST still works with JS off.
    table.addEventListener("submit", function (e) {
      var form = e.target;
      if (!form.id || form.id.indexOf("inline-") !== 0) return;
      var row = form.closest("tr");
      if (!row) return;
      e.preventDefault();
      saveRow(form, row);
    });
  }

  function saveRow(form, row) {
    var data = new FormData();
    row.querySelectorAll("input[name][form='" + form.id + "']").forEach(function (input) {
      data.append(input.name, input.value);
    });
    // Only prose cells the user actually opened are posted. The endpoint tells
    // an absent field from a cleared one, so untouched Definitions are left
    // alone rather than re-submitted — which would otherwise turn every row
    // save into a Definition change record.
    var edited = [];
    row.querySelectorAll(".cell-editable").forEach(function (cell) {
      var area = cell.querySelector("textarea");
      if (!area) return;
      data.append(cell.dataset.field, area.value);
      edited.push(cell);
    });

    row.classList.add("row-saving");
    fetch(form.action, {
      method: "POST",
      body: data,
      headers: { Accept: "application/json" },
    })
      .then(function (r) {
        return r.json();
      })
      .then(function (result) {
        if (!result || !result.ok) throw new Error("save failed");
        edited.forEach(function (cell) {
          closeEditor(cell, result.values[cell.dataset.field] || "");
        });
        row.querySelectorAll("input[name][form='" + form.id + "']").forEach(function (input) {
          if (result.values[input.name] !== undefined) input.value = result.values[input.name];
        });
        row.classList.add("row-saved");
        window.setTimeout(function () {
          row.classList.remove("row-saved");
        }, 1300);
      })
      .catch(function () {
        // Fall back to the plain post/redirect/get so the edit is never lost.
        form.submit();
      })
      .finally(function () {
        row.classList.remove("row-saving");
      });
  }

  /* ------------------------------------------------------ viewport fitting */

  // Cap every table scroll box to the viewport space below it, so its
  // horizontal scrollbar and its sticky header stay on screen however many
  // rows the table has. style.css carries a static fallback for no-JS.
  var MIN_TABLE_HEIGHT = 240; // px — below this, scrolling in a slit is worse
  var VIEWPORT_GAP = 16;      // px of breathing room under the box

  function fitTableViewports() {
    var boxes = document.querySelectorAll(".table-responsive");
    boxes.forEach(function (box) {
      var available;
      if (boxes.length === 1) {
        // Measured against the document, not the current scroll position, so
        // the cap is the same whether or not the page is scrolled.
        box.style.maxHeight = "";
        var docTop = box.getBoundingClientRect().top + window.scrollY;
        available = window.innerHeight - docTop - VIEWPORT_GAP;
      } else {
        // Pages that stack tables (Resolve) can't all sit in one viewport;
        // give each one most of the screen so the next table's header stays
        // discoverable.
        available = window.innerHeight * 0.7;
      }
      box.style.maxHeight = Math.round(Math.max(MIN_TABLE_HEIGHT, available)) + "px";
    });
  }

  function onResize() {
    if (onResize.pending) window.cancelAnimationFrame(onResize.pending);
    onResize.pending = window.requestAnimationFrame(fitTableViewports);
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("table.table-reqs").forEach(function (table) {
      initResizableColumns(table);
      if (table.dataset.rowUrl) {
        initColumnChooser(table);
        initLinkExpansion(table);
        initInlineEditing(table);
      }
    });
    initTraceToggles();
    fitTableViewports();
    window.addEventListener("resize", onResize);
  });

  // Trace view: collapsed key list -> one key per line, and back.
  function initTraceToggles() {
    document.addEventListener("click", function (e) {
      var keyBtn = e.target.closest(".key-list-toggle");
      if (keyBtn) {
        keyBtn.closest(".key-list").classList.toggle("open");
        return;
      }
      if (e.target.closest("table.table-reqs")) return; // handled per table
      var clamped = e.target.closest(".cell-clamp");
      if (clamped) clamped.classList.toggle("open");
    });
  }
})();
