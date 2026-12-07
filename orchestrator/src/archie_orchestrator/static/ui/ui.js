// Archie design system behaviour. Loaded (deferred) by templates/ui/base.html.
//
// Dialogs: a button with data-dialog-open="<id>" opens <dialog id="<id>"> as a modal.
// Cancel and Close buttons use method="dialog" or formmethod="dialog", and Esc closes
// natively, so closing needs no script.
document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-dialog-open]");
    if (!opener) return;
    const dialog = document.getElementById(opener.dataset.dialogOpen);
    if (dialog instanceof HTMLDialogElement && !dialog.open) {
        event.preventDefault();
        dialog.showModal();
    }
});

// Save forms: every form[data-save-form] (ui.edit_form, docs/web-ui.md).
//
// - Editing the form marks it dirty and shows "Unsaved changes" in its save bar. A form
//   the server re-renders after a failed save starts dirty (data-dirty="true").
// - Leaving the page while a save form is dirty asks first (the browser's own prompt).
//   The form's own plain submit, and a confirmed action submitted from a dialog, don't.
//   htmx prevents the submit events it sends itself, so those never count as leaving.
// - After a 422 the error summary takes focus, so the user sees what to fix.
// - A request htmx can't complete (another 4xx or 5xx, or no response) says so in the
//   save bar. A response with HX-Redirect (an expired login) never gets here: htmx
//   follows it before it handles errors.
{
    const SAVE_FORM = "form[data-save-form]";
    let leaving = false;

    const saveForm = (element) =>
        element instanceof Element ? element.closest(SAVE_FORM) : null;

    const setStatus = (form, state, text) => {
        const status = form.querySelector("[data-save-status]");
        if (!status) return;
        status.dataset.state = state;
        status.textContent = text;
    };

    const markDirty = (event) => {
        const form = saveForm(event.target);
        if (!form) return;
        form.dataset.dirty = "true";
        const status = form.querySelector("[data-save-status]");
        if (status && status.dataset.state !== "dirty") setStatus(form, "dirty", "Unsaved changes");
    };
    document.addEventListener("input", markDirty);
    document.addEventListener("change", markDirty);

    document.addEventListener("submit", (event) => {
        const form = event.target;
        if (event.defaultPrevented || !(form instanceof HTMLFormElement)) return;
        const method = event.submitter?.getAttribute("formmethod") || form.method;
        if (method.toLowerCase() === "dialog") return;
        if (form.matches(SAVE_FORM) || form.closest("dialog")) leaving = true;
    });
    window.addEventListener("pageshow", () => {
        leaving = false;
    });
    window.addEventListener("beforeunload", (event) => {
        if (leaving || !document.querySelector(`${SAVE_FORM}[data-dirty="true"]`)) return;
        event.preventDefault();
        event.returnValue = "";
    });

    const focusSummary = (root) => {
        const summary = root.querySelector("[data-error-summary]");
        if (summary) summary.focus();
    };
    focusSummary(document); // a 422 page loaded without htmx
    document.addEventListener("htmx:afterSettle", (event) => {
        if (event.target instanceof Element) focusSummary(event.target);
    });

    // The failed request came from a save form, or from elsewhere in its swap region
    // (a confirmation dialog); a dialog it came from closes so the message shows.
    const reportFailure = (element, reason) => {
        if (!(element instanceof Element)) return;
        const own = saveForm(element);
        const form = own || element.closest(".swap-region")?.querySelector(SAVE_FORM);
        if (!form) return;
        const dialog = element.closest("dialog");
        if (dialog?.open) dialog.close();
        const what = own ? "Not saved" : "That didn't work";
        setStatus(form, "error", `${what}${reason}`);
    };
    document.addEventListener("htmx:responseError", (event) => {
        const status = event.detail.xhr.status;
        reportFailure(event.detail.elt, ` (error ${status}). Reload the page and try again.`);
    });
    document.addEventListener("htmx:sendError", (event) => {
        reportFailure(event.detail.elt, ": Archie didn't respond. Try again.");
    });
}
