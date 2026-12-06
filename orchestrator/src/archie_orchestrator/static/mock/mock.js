// PROTOTYPE ONLY: settings-form behaviour for the mock pages (mock_config_web).
// Loaded (deferred) by templates/mock/base.html. In the real build this belongs in
// static/ui/ui.js, for every form marked data-settings.
//
// - Editing a form shows "Unsaved changes" in its save bar.
// - Leaving the page with unsaved changes asks first (the browser's own prompt).
// - A form htmx swaps in after a save starts clean, so the warning clears itself.
(function () {
    "use strict";

    function settingsForm(element) {
        return element instanceof Element ? element.closest("form[data-settings]") : null;
    }

    function markDirty(event) {
        var form = settingsForm(event.target);
        if (!form || form.dataset.dirty === "true") return;
        form.dataset.dirty = "true";
        var status = form.querySelector("[data-save-status]");
        if (status) {
            status.textContent = "Unsaved changes";
            status.classList.remove("is-saved");
        }
    }

    document.addEventListener("input", markDirty);
    document.addEventListener("change", markDirty);

    // Submitting isn't leaving: a plain (non-htmx) POST reloads the page on purpose.
    var submitting = false;
    document.addEventListener("submit", function (event) {
        if (settingsForm(event.target)) submitting = true;
    });
    document.addEventListener("htmx:afterRequest", function () {
        submitting = false;
    });

    window.addEventListener("beforeunload", function (event) {
        if (submitting) return;
        if (document.querySelector('form[data-settings][data-dirty="true"]')) {
            event.preventDefault();
            event.returnValue = "";
        }
    });
})();
