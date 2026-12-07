// Background saves for the Resolve view.
//
// A decision used to be a form post plus a redirect back to this page, and
// this page carries every unresolved reference and every requirement without
// flowdown of the project — megabytes of markup rebuilt to change one badge.
// Here the decision is posted with fetch and the row is restated in place;
// only the counters that follow from the rows are recomputed. The forms stay
// real forms, so with JavaScript off (or a failed request) the plain
// post/redirect/get still applies the same decision.
(function () {
  "use strict";

  var parentRows = {}; // parent key -> <tr>
  var requirementRows = {}; // requirement id -> <tr>

  function index() {
    document.querySelectorAll("tr.state-row").forEach(function (row) {
      if (row.dataset.parentKey) parentRows[row.dataset.parentKey] = row;
      if (row.dataset.reqId) requirementRows[row.dataset.reqId] = row;
    });
  }

  function setState(row, state) {
    row.dataset.state = state || "open";
    row.classList.remove("state-saved");
    void row.offsetWidth; // restart the flash even on a repeated decision
    row.classList.add("state-saved");
  }

  function noteInput(row) {
    return row.querySelector("input[name='note']");
  }

  function applyParentDecision(data) {
    (data.keys || []).forEach(function (key) {
      var row = parentRows[key];
      if (!row) return;
      setState(row, data.decision);
      // Clearing a decision drops its note server-side; a decision that came
      // from a group button carries no note field to sync.
      if (!data.decision && noteInput(row)) noteInput(row).value = "";
    });
  }

  function applyResolution(data) {
    var row = requirementRows[data.requirement_id];
    if (!row) return;
    setState(row, data.resolution);
    if (noteInput(row)) noteInput(row).value = data.note || "";
  }

  // Counters are derived from the rows rather than reported by the server:
  // the rows are the state the user just changed, so they cannot disagree.
  function countStates(scope) {
    var counts = {};
    scope.querySelectorAll("tr.state-row").forEach(function (row) {
      var state = row.dataset.state || "open";
      counts[state] = (counts[state] || 0) + 1;
    });
    return counts;
  }

  function refreshCounts() {
    var pending = { parents: 0, requirements: 0 };
    document.querySelectorAll("[data-review]").forEach(function (card) {
      var counts = countStates(card);
      card.querySelectorAll("[data-count-state]").forEach(function (el) {
        el.textContent = counts[el.dataset.countState] || 0;
      });
      var key = card.dataset.review === "parents" ? "parents" : "requirements";
      pending[key] += counts.open || 0;
    });

    document.querySelectorAll("[data-total]").forEach(function (el) {
      el.textContent = pending[el.dataset.total];
    });
    var open = pending.parents + pending.requirements;
    document.querySelectorAll("[data-banner]").forEach(function (el) {
      el.hidden = el.dataset.banner === "pending" ? open === 0 : open > 0;
    });

    document.querySelectorAll("tbody.req-group").forEach(function (group) {
      var counts = countStates(group);
      var decided = (counts.external || 0) + (counts.missing_doc || 0);
      group.querySelectorAll("[data-group-actions]").forEach(function (el) {
        el.hidden = el.dataset.groupActions === "open" ? !counts.open : !decided;
      });
    });
  }

  // Prefix groups start collapsed once every reference in them is decided
  // (see resolve.html) so a project with hundreds of resolved references
  // doesn't bury the ones still open; the header row toggles the rest.
  function initGroupToggles() {
    document.querySelectorAll("tr.group-header").forEach(function (header) {
      var group = header.closest("tbody.req-group");
      var btn = header.querySelector(".group-toggle-btn");
      var caret = header.querySelector(".group-caret");
      if (!group || !btn) return;

      function setExpanded(expanded) {
        group.querySelectorAll("tr.state-row").forEach(function (row) {
          row.classList.toggle("d-none", !expanded);
        });
        btn.setAttribute("aria-expanded", expanded ? "true" : "false");
        if (caret) caret.textContent = expanded ? "▼" : "▶";
      }

      header.addEventListener("click", function (e) {
        if (e.target.closest("form")) return; // group action buttons stay theirs
        setExpanded(btn.getAttribute("aria-expanded") !== "true");
      });
    });
  }

  function showError(message) {
    var host = document.querySelector(".container-fluid");
    if (!host) {
      window.alert(message);
      return;
    }
    var box = document.createElement("div");
    box.className = "alert alert-danger alert-dismissible fade show";
    box.textContent = message;
    var close = document.createElement("button");
    close.type = "button";
    close.className = "btn-close";
    close.setAttribute("data-bs-dismiss", "alert");
    box.appendChild(close);
    host.insertBefore(box, host.firstChild);
  }

  // A request that never came back may or may not have been written; repeating
  // it as a plain submit is safe (the same decision twice is a no-op) and
  // leaves the user on a page that matches the database.
  function fallbackSubmit(form, submitter) {
    if (submitter && submitter.name) {
      var hidden = document.createElement("input");
      hidden.type = "hidden";
      hidden.name = submitter.name;
      hidden.value = submitter.value;
      form.appendChild(hidden);
    }
    form.submit();
  }

  // form.elements covers the buttons and the note input that sit outside the
  // <form> and are tied to it by their form attribute.
  function buttonsOf(form) {
    return Array.prototype.filter.call(form.elements, function (el) {
      return el.tagName === "BUTTON";
    });
  }

  function save(form, submitter) {
    var body = new URLSearchParams(new FormData(form));
    if (submitter && submitter.name) body.set(submitter.name, submitter.value);

    var buttons = buttonsOf(form);
    buttons.forEach(function (button) {
      button.disabled = true;
    });

    fetch(form.action, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
      },
      body: body.toString(),
    })
      .then(function (response) {
        return response.json().then(function (data) {
          return { ok: response.ok, data: data };
        });
      })
      .then(function (result) {
        buttons.forEach(function (button) {
          button.disabled = false;
        });
        if (!result.ok || !result.data.ok) {
          showError(result.data.error || "The decision could not be saved.");
          return;
        }
        if (result.data.keys) applyParentDecision(result.data);
        else applyResolution(result.data);
        refreshCounts();
      })
      .catch(function () {
        fallbackSubmit(form, submitter);
      });
  }

  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form.matches || !form.matches("form[data-async]")) return;
    // Which button was pressed *is* the decision. Without a submitter the
    // browser's own post is the only thing that still carries it.
    if (!e.submitter) return;
    e.preventDefault();
    save(form, e.submitter);
  });

  function init() {
    index();
    initGroupToggles();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
