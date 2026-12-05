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
