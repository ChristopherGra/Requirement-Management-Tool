// Glossary acronyms in the requirements table.
//
// Acronyms are marked up client-side rather than at render time: the glossary
// changes independently of the requirements, and the server would otherwise
// have to re-scan every Title/Definition/Notes on every page load.
//
// Two things make this survivable on large documents (1143 and\n// 1658 rows). First, the tooltip is a *single* delegated Bootstrap instance on
// the table — one object with a `selector`, which builds a real tooltip only
// for the span actually hovered. Eagerly constructing one per span is what
// froze the tab: the initialisation ran per cell and re-initialised the whole
// document each time, ~1.5M Tooltip constructions for one PRD page load.
// Second, the rows are walked in idle-time chunks so the marking never blocks
// paint or input.
(function () {
  "use strict";

  var ROWS_PER_CHUNK = 60;

  // Cells carrying prose, addressed by their column class rather than by
  // position — columns can be hidden, reordered and sorted, and an index-based
  // selector silently marks up the wrong column when they are.
  var TEXT_CELLS = ".c-title, .c-definition, .c-notes, .c-remarks";

  var projectMatch = window.location.pathname.match(/\/projects\/([^/]+)/);
  if (!projectMatch) return;

  document.addEventListener("DOMContentLoaded", function () {
    var table = document.querySelector("table.table-reqs");
    if (!table || table.dataset.acronymsMarked) return;

    fetch("/projects/" + projectMatch[1] + "/glossary.json")
      .then(function (r) {
        return r.ok ? r.json() : null;
      })
      .then(function (glossary) {
        if (!glossary) return;
        var acronyms = Object.keys(glossary);
        if (!acronyms.length) return;
        table.dataset.acronymsMarked = "1";
        markUp(table, glossary, buildPattern(acronyms));
        attachTooltip(table);
      })
      .catch(function () {
        /* no glossary, no tooltips — the table itself is unaffected */
      });
  });

  // One alternation over the known acronyms, longest first so that a longer
  // entry wins over one that prefixes it (GNC1 before GNC). Scanning for the
  // glossary directly, instead of matching every capitalised token and then
  // looking it up, keeps the per-cell work proportional to what we can label.
  function buildPattern(acronyms) {
    var escaped = acronyms
      .slice()
      .sort(function (a, b) {
        return b.length - a.length;
      })
      .map(function (a) {
        return a.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      });
    return new RegExp("\\b(?:" + escaped.join("|") + ")\\b", "g");
  }

  function markUp(table, glossary, pattern) {
    var rows = table.querySelectorAll("tbody.req-group > tr:not(.link-row)");
    var i = 0;

    function chunk() {
      var end = Math.min(i + ROWS_PER_CHUNK, rows.length);
      for (; i < end; i++) {
        var cells = rows[i].querySelectorAll(TEXT_CELLS);
        for (var c = 0; c < cells.length; c++) {
          markCell(cells[c], glossary, pattern);
        }
      }
      if (i < rows.length) schedule(chunk);
    }
    schedule(chunk);
  }

  function schedule(fn) {
    if (window.requestIdleCallback) window.requestIdleCallback(fn, { timeout: 500 });
    else window.setTimeout(fn, 0);
  }

  function markCell(cell, glossary, pattern) {
    // Collected up front: replacing a text node while the walker is live
    // would invalidate its position.
    var walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT, {
      acceptNode: function (node) {
        // Editable values and button labels are not prose to annotate.
        var tag = node.parentNode.tagName;
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "BUTTON") {
          return NodeFilter.FILTER_REJECT;
        }
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    var texts = [];
    var node;
    while ((node = walker.nextNode())) texts.push(node);
    texts.forEach(function (text) {
      replaceMatches(text, glossary, pattern);
    });
  }

  function replaceMatches(node, glossary, pattern) {
    var text = node.nodeValue;
    pattern.lastIndex = 0;
    if (!pattern.test(text)) return;

    pattern.lastIndex = 0;
    var fragment = document.createDocumentFragment();
    var last = 0;
    var match;
    while ((match = pattern.exec(text))) {
      if (match.index > last) {
        fragment.appendChild(document.createTextNode(text.slice(last, match.index)));
      }
      var span = document.createElement("span");
      span.className = "acronym";
      span.textContent = match[0];
      // Read by the delegated tooltip; also the plain native tooltip when
      // Bootstrap's JS is unavailable.
      span.title = glossary[match[0]];
      fragment.appendChild(span);
      last = match.index + match[0].length;
    }
    if (last < text.length) {
      fragment.appendChild(document.createTextNode(text.slice(last)));
    }
    node.parentNode.replaceChild(fragment, node);
  }

  // Delegation: one instance for the whole table. Bootstrap resolves the
  // hovered descendant against `selector` and disposes the tooltip after it
  // hides, so memory stays flat however many acronyms are on the page.
  function attachTooltip(table) {
    if (typeof bootstrap === "undefined") return; // native title= still works
    new bootstrap.Tooltip(table, {
      selector: ".acronym",
      placement: "top",
      container: "body",
    });
  }
})();
