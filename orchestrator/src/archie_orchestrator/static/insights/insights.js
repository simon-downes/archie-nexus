// Usage insights charts. Each <canvas data-chart="ID" data-kind="KIND"> is drawn from the
// JSON in <script type="application/json" id="chart-ID">, using the vendored Chart.js.
// No inline script or style is needed, so the viewer CSP (script-src 'self') holds.
(function () {
    "use strict";

    // Resolve a design token (often a light-dark() or oklch() value, which Chart.js can't
    // parse) to rgba() in the current colour scheme: a probe element resolves the
    // variable, and a 1x1 canvas turns whatever colour syntax that gives into pixels.
    var probe = document.createElement("span");
    probe.hidden = true;
    document.body.appendChild(probe);
    var pixel = document.createElement("canvas").getContext("2d", { willReadFrequently: true });

    function token(name) {
        probe.style.color = "var(" + name + ")";
        var resolved = getComputedStyle(probe).color;
        pixel.clearRect(0, 0, 1, 1);
        pixel.fillStyle = resolved;
        pixel.fillRect(0, 0, 1, 1);
        var p = pixel.getImageData(0, 0, 1, 1).data;
        return "rgba(" + p[0] + ", " + p[1] + ", " + p[2] + ", " + (p[3] / 255).toFixed(3) + ")";
    }

    var PALETTE = [1, 2, 3, 4, 5, 6].map(function (n) { return token("--ui-chart-" + n); });
    var TONES = { err: token("--ui-err"), warn: token("--ui-warn"), neutral: token("--ui-neutral") };


    function money(value) {
        return "$" + Number(value).toFixed(2);
    }

    function data(id) {
        var node = document.getElementById("chart-" + id);
        return node ? JSON.parse(node.textContent) : null;
    }

    function base(textColor, gridColor) {
        return {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            interaction: { mode: "index", intersect: false },
            plugins: { legend: { labels: { color: textColor, boxWidth: 12 } } },
            scales: {
                x: { ticks: { color: textColor }, grid: { color: gridColor } },
                y: { ticks: { color: textColor }, grid: { color: gridColor }, beginAtZero: true },
            },
        };
    }

    var builders = {
        // {days: [...], series: [{model, values}]}
        "stacked-bar": function (d, opts) {
            opts.scales.x.stacked = true;
            opts.scales.y.stacked = true;
            opts.scales.y.ticks.callback = money;
            opts.plugins.tooltip = { callbacks: { label: function (c) {
                return c.dataset.label + ": " + money(c.parsed.y);
            } } };
            return {
                type: "bar",
                data: {
                    labels: d.days,
                    datasets: d.series.map(function (s, i) {
                        return { label: s.model, data: s.values,
                                 backgroundColor: PALETTE[i % PALETTE.length] };
                    }),
                },
                options: opts,
            };
        },
        // {labels, values} — cost per turn
        "bar": function (d, opts) {
            opts.plugins.legend.display = false;
            opts.scales.y.ticks.callback = money;
            opts.scales.x.title = { display: true, text: "Turn", color: opts.scales.x.ticks.color };
            return {
                type: "bar",
                data: { labels: d.labels,
                        datasets: [{ label: "Cost", data: d.values, backgroundColor: PALETTE[0] }] },
                options: opts,
            };
        },
        // {labels, values} — cost per model, horizontal
        "hbar": function (d, opts) {
            opts.indexAxis = "y";
            opts.plugins.legend.display = false;
            opts.scales.x.ticks.callback = money;
            opts.scales.x.beginAtZero = true;
            return {
                type: "bar",
                data: { labels: d.labels,
                        datasets: [{ label: "Cost", data: d.values, backgroundColor: PALETTE[0] }] },
                options: opts,
            };
        },
        // {labels, values, turns, label?, axis?} — context tokens per root request, or Kiro's
        // context % per turn (089); null values are gaps
        "line": function (d, opts) {
            opts.plugins.legend.display = false;
            var axis = d.axis || "Request";  // "Turn" for Kiro: one root request per turn
            opts.scales.x.title = { display: true, text: axis, color: opts.scales.x.ticks.color };
            opts.plugins.tooltip = { callbacks: { title: function (items) {
                var i = items[0].dataIndex;
                if (axis === "Turn") { return "Turn " + d.turns[i]; }
                return "Request " + d.labels[i] + " (turn " + d.turns[i] + ")";
            } } };
            return {
                type: "line",
                data: { labels: d.labels,
                        datasets: [{ label: d.label || "Context tokens", data: d.values,
                                     borderColor: PALETTE[0], pointRadius: 0, tension: 0.1 }] },
                options: opts,
            };
        },
        // {days, request_errors, turn_errors, interruptions}
        "multi-line": function (d, opts) {
            opts.scales.y.ticks.precision = 0;
            var series = [["Request errors", d.request_errors, TONES.err],
                          ["Turn errors", d.turn_errors, TONES.warn],
                          ["Interruptions", d.interruptions, TONES.neutral]];
            return {
                type: "line",
                data: {
                    labels: d.days,
                    datasets: series.map(function (s) {
                        return { label: s[0], data: s[1], borderColor: s[2],
                                 backgroundColor: s[2], pointRadius: 2, tension: 0.1 };
                    }),
                },
                options: opts,
            };
        },
    };

    function draw() {
        if (typeof Chart === "undefined") {
            return;
        }
        var text = token("--ui-muted");
        // A fixed translucent grey reads on both light and dark themes.
        var gridColor = token("--ui-border");
        document.querySelectorAll("canvas[data-chart]").forEach(function (canvas) {
            var d = data(canvas.dataset.chart);
            var build = builders[canvas.dataset.kind];
            if (!d || !build) {
                return;
            }
            new Chart(canvas, build(d, base(text, gridColor)));
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", draw);
    } else {
        draw();
    }
})();
