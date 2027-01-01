// Live transcript updates for an active session.
//
// Opens an EventSource on #transcript's data-live-url and applies each
// "fragment" message with htmx.swap(): a plain element is appended to
// #transcript, and elements carrying hx-swap-oob are placed by id. The server
// sends persisted event ids as SSE ids; on reconnect the browser resends the
// last one as Last-Event-ID, and this script also passes it as ?after= so a
// fresh EventSource resumes from the same point.
(function () {
  "use strict";

  var transcript = document.getElementById("transcript");
  var stateEl = document.getElementById("live-state");
  var wrap = document.getElementById("live-wrap");
  if (!transcript || !transcript.dataset.liveUrl || !window.EventSource) {
    return;
  }

  var baseUrl = transcript.dataset.liveUrl;
  var lastId = transcript.dataset.lastEventId || "";
  var source = null;
  var retryMs = 1000;
  var finished = false;

  var LABELS = { connecting: "Connecting", live: "Live", reconnecting: "Reconnecting", ended: "Ended" };

  function setState(state) {
    if (stateEl) {
      stateEl.textContent = LABELS[state] || state;
    }
    if (wrap) {
      wrap.className = "live is-" + state;
    }
  }

  function apply(html) {
    var placeholder = document.getElementById("no-messages");
    if (placeholder) {
      placeholder.remove();
    }
    // Removal markers run first, so a fragment can clear an element and then
    // append a new one with the same id.
    var parsed = document.createElement("template");
    parsed.innerHTML = html;
    parsed.content.querySelectorAll("template[data-remove-id]").forEach(function (marker) {
      var stale = document.getElementById(marker.dataset.removeId);
      if (stale) {
        stale.remove();
      }
      marker.remove();
    });
    htmx.swap(transcript, parsed.innerHTML, { swapStyle: "beforeend" });
    // overlay.js reopens any open dialog that this swap replaced.
    document.dispatchEvent(new CustomEvent("viewer:fragment"));
  }

  function atBottom() {
    var doc = document.documentElement;
    return window.innerHeight + window.scrollY >= doc.scrollHeight - 80;
  }

  function onFragment(event) {
    var follow = atBottom();
    if (event.lastEventId) {
      lastId = event.lastEventId;
    }
    apply(event.data);
    if (follow) {
      window.scrollTo(0, document.documentElement.scrollHeight);
    }
  }

  function close() {
    finished = true;
    if (source) {
      source.close();
    }
    window.clearInterval(ticker);
  }

  // A running call's elapsed time, as shared/.../tool_rows.py format_elapsed writes it:
  // whole seconds, "12s" under a minute, "2m35s" from a minute. Keep the two in step.
  function formatElapsed(seconds) {
    var whole = Math.floor(seconds);
    if (whole < 60) {
      return whole + "s";
    }
    var rest = whole % 60;
    return Math.floor(whole / 60) + "m" + (rest < 10 ? "0" : "") + rest + "s";
  }

  // Shows each running row's elapsed time once it has run data-live-after ms, in the
  // warning colour from data-slow ms. A row swapped in by a fragment is picked up on the
  // next tick.
  function tick() {
    var now = Date.now();
    document.querySelectorAll(".row-elapsed[data-started-at]").forEach(function (el) {
      var elapsed = Math.max(0, now - Number(el.dataset.startedAt));
      if (elapsed < Number(el.dataset.liveAfter)) {
        return;
      }
      var time = el.querySelector(".row-elapsed-time");
      var slow = elapsed >= Number(el.dataset.slow);
      time.textContent = formatElapsed(elapsed / 1000);
      time.classList.toggle("row-warning", slow);
      time.classList.toggle("row-muted", !slow);
      el.hidden = false;
    });
  }

  var ticker = window.setInterval(tick, 1000);

  function connect() {
    var url = baseUrl + (lastId ? "?after=" + encodeURIComponent(lastId) : "");
    source = new EventSource(url);
    source.onopen = function () {
      retryMs = 1000;
      setState("live");
    };
    source.addEventListener("fragment", onFragment);
    source.addEventListener("end", function (event) {
      close();
      if (event.data) {
        apply(event.data);
      }
      setState("ended");
    });
    source.addEventListener("reload", function () {
      close();
      window.location.reload();
    });
    source.onerror = function () {
      if (finished) {
        return;
      }
      source.close();
      setState("reconnecting");
      // Partial streaming blocks are replaced once the final message arrives.
      document.querySelectorAll(".streaming").forEach(function (el) {
        el.classList.add("stale");
      });
      window.setTimeout(connect, retryMs);
      retryMs = Math.min(retryMs * 2, 30000);
    };
  }

  setState("connecting");
  connect();
})();
