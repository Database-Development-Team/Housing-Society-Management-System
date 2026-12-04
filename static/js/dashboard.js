/* Dashboard interactions: personalized greeting, count-up KPIs, proportional bars */
(function () {
    function initGreeting() {
        var greetingEl = document.getElementById("dash-greeting");
        var dateEl = document.getElementById("dash-date");
        var now = new Date();
        if (greetingEl) {
             var hour = now.getHours();
            var salutation;
            if (hour >= 5 && hour < 12) salutation = "Good morning";
            else if (hour >= 12 && hour < 17) salutation = "Good afternoon";
            else if (hour >= 17 && hour < 21) salutation = "Good evening";
            else salutation = "Working late";
            var name = (greetingEl.getAttribute("data-user-name") || "").trim();
            greetingEl.textContent = name ? (salutation + ", " + name) : salutation;
        }
        if (dateEl) {
            try {
                dateEl.textContent = now.toLocaleDateString(undefined, {
                    weekday: "long",
                    year: "numeric",
                    month: "long",
                    day: "numeric"
                });
            } catch (e) {
                dateEl.textContent = now.toDateString();
            }
        }
    }

    function initCountUps() {
        var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        document.querySelectorAll("[data-countup]").forEach(function (el) {
            var target = parseInt(el.getAttribute("data-countup"), 10);
            if (isNaN(target) || target <= 0 || reduced) {
                if (!isNaN(target)) el.textContent = target.toLocaleString();
                return;
            }
            var duration = 450;
            var start = null;
            function step(ts) {
                if (!start) start = ts;
                var progress = Math.min((ts - start) / duration, 1);
                var eased = 1 - Math.pow(1 - progress, 3);
                el.textContent = Math.round(eased * target).toLocaleString();
                if (progress < 1) {
                    window.requestAnimationFrame(step);
                } else {
                    el.textContent = target.toLocaleString();
                }
            }
            window.requestAnimationFrame(step);
        });
    }

    function initFinanceBars() {
        document.querySelectorAll("[data-bar-width]").forEach(function (seg) {
            var w = parseFloat(seg.getAttribute("data-bar-width"));
            if (!isNaN(w)) {
                seg.style.width = Math.max(0, Math.min(100, w)) + "%";
            }
        });
    }

    document.addEventListener("DOMContentLoaded", function () {
        initGreeting();
        initCountUps();
        initFinanceBars();
    });
})();
