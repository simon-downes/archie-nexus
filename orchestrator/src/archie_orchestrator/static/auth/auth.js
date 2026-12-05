// Credentials page: Connect starts an OAuth login in a new tab, Refresh renews a token.
// Both call the JSON API and report in #auth-message. Loaded (deferred) by
// templates/auth_status.html, so the page needs no inline script under the CSP.
(function () {
    "use strict";

    var message = document.getElementById("auth-message");

    function showMessage(text, error) {
        if (!message) return;
        message.querySelector("p").textContent = text;
        message.classList.remove("tone-ok", "tone-err");
        message.classList.add(error ? "tone-err" : "tone-ok");
        message.setAttribute("role", error ? "alert" : "status");
        message.hidden = false;
    }

    async function action(button) {
        var provider = button.dataset.provider;
        var name = button.dataset.action;
        button.disabled = true;
        try {
            var response = await fetch("/api/auth/" + name + "/" + encodeURIComponent(provider), {
                method: "POST",
            });
            var data = await response.json();
            if (!response.ok) throw new Error(data.error || "Request failed");
            if (name === "login") {
                window.open(data.authorization_url, "_blank", "noopener");
                showMessage(
                    "Authorization started for " + provider +
                        ". Complete it in the new browser tab, then refresh this page.",
                    false
                );
                button.disabled = false;
            } else {
                showMessage("Refreshed " + provider + " credentials.", false);
                setTimeout(function () { window.location.reload(); }, 500);
            }
        } catch (error) {
            showMessage(error.message, true);
            button.disabled = false;
        }
    }

    document.querySelectorAll("button[data-action]").forEach(function (button) {
        button.addEventListener("click", function () { action(button); });
    });
})();
