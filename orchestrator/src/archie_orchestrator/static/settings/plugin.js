// Plugin pages (plugins_web.py): Connect starts an OAuth login in a new tab, waits for it
// to finish, then refreshes the plugin's status, credential row and form revision from the
// page (the other rows keep any unsaved edits; connecting saved enabled: true). Loaded (deferred) by templates/settings/plugin.html
// for admins on an OAuth plugin's page, so the page needs no inline script under the CSP.
(function () {
    "use strict";

    const POLL_MS = 2000;
    const LIMIT_MS = 10 * 60 * 1000;
    const JSON_HEADERS = { Accept: "application/json" };

    const say = (button, text, error) => {
        const message = button.parentElement.querySelector("[data-connect-message]");
        if (!message) return;
        message.textContent = text;
        message.classList.toggle("field-error", Boolean(error));
        message.setAttribute("role", error ? "alert" : "status");
        message.hidden = false;
    };

    const body = async (response) => {
        try {
            return await response.json();
        } catch {
            return {};
        }
    };

    const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

    // Each region from the re-rendered page, so the plugin's new state (connecting
    // enables it) shows without a reload, and the next save carries the new revision.
    const refresh = async (page) => {
        for (const id of ["#plugin-status", "#section-credential", "#plugin-revision"]) {
            await htmx.ajax("GET", page, { target: id, select: id, swap: "outerHTML" });
        }
    };

    const connect = async (button) => {
        const provider = button.dataset.oauthConnect;
        button.disabled = true;
        try {
            const response = await fetch("/api/auth/login/" + encodeURIComponent(provider), {
                method: "POST",
                headers: JSON_HEADERS,
            });
            const login = await body(response);
            if (!response.ok) {
                throw new Error(login.error || `The login didn't start (error ${response.status}).`);
            }
            window.open(login.authorization_url, "_blank", "noopener");
            say(button, "Finish signing in in the new tab. This page updates when you're done.");
            const started = Date.now();
            while (Date.now() - started < LIMIT_MS) {
                await pause(POLL_MS);
                const reply = await fetch("/api/auth/flow/" + encodeURIComponent(login.flow_id), {
                    headers: JSON_HEADERS,
                });
                const flow = await body(reply);
                if (!reply.ok) throw new Error(flow.error || "The login expired. Connect again.");
                if (flow.status === "succeeded") {
                    await refresh(button.dataset.page);
                    return;
                }
                if (flow.status === "failed") throw new Error(flow.error || "The login failed.");
            }
            throw new Error("The login timed out. Connect again.");
        } catch (error) {
            say(button, error.message, true);
            button.disabled = false;
        }
    };

    document.addEventListener("click", (event) => {
        const button = event.target.closest("[data-oauth-connect]");
        if (!button) return;
        event.preventDefault();
        connect(button);
    });
})();
