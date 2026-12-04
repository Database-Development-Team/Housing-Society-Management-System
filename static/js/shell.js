/* Application Shell: Lucide icons, theme toggle, collapsible sidebar, mobile drawer */
(function () {
    function renderIcons() {
        if (window.lucide && typeof window.lucide.createIcons === "function") {
            window.lucide.createIcons();
        }
    }

    function updateThemeButton(btn, theme) {
        if (!btn) return;
        var isDark = theme === "dark";
        btn.setAttribute("aria-label", isDark ? "Switch to light theme" : "Switch to dark theme");
        btn.setAttribute("title", isDark ? "Switch to light theme" : "Switch to dark theme");
        var sun = btn.querySelector("[data-theme-icon='light']");
        var moon = btn.querySelector("[data-theme-icon='dark']");
        if (sun) sun.style.display = isDark ? "inline-block" : "none";
        if (moon) moon.style.display = isDark ? "none" : "inline-block";
    }

    function initThemeToggle() {
        var btn = document.getElementById("theme-toggle");
        var current = document.documentElement.getAttribute("data-theme") || "light";
        updateThemeButton(btn, current);
        if (!btn) return;
        btn.addEventListener("click", function () {
            var next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
            document.documentElement.setAttribute("data-theme", next);
            try { localStorage.setItem("hsms-theme", next); } catch (e) {}
            updateThemeButton(btn, next);
        });
    }

    function initSidebar() {
        var collapseBtn = document.getElementById("sidebar-collapse-btn");
        if (collapseBtn) {
            var collapsed = document.documentElement.getAttribute("data-sidebar") === "collapsed";
            collapseBtn.setAttribute("aria-expanded", collapsed ? "false" : "true");
            collapseBtn.addEventListener("click", function () {
                var isCollapsed = document.documentElement.getAttribute("data-sidebar") === "collapsed";
                if (isCollapsed) {
                    document.documentElement.removeAttribute("data-sidebar");
                    collapseBtn.setAttribute("aria-expanded", "true");
                    try { localStorage.removeItem("hsms-sidebar-collapsed"); } catch (e) {}
                } else {
                    document.documentElement.setAttribute("data-sidebar", "collapsed");
                    collapseBtn.setAttribute("aria-expanded", "false");
                    try { localStorage.setItem("hsms-sidebar-collapsed", "1"); } catch (e) {}
                }
            });
        }

        var mobileBtn = document.getElementById("mobile-menu-btn");
        var backdrop = document.getElementById("sidebar-backdrop");
        function setDrawer(open) {
            document.body.classList.toggle("drawer-open", open);
            if (mobileBtn) mobileBtn.setAttribute("aria-expanded", open ? "true" : "false");
        }
        if (mobileBtn) {
            mobileBtn.addEventListener("click", function () {
                setDrawer(!document.body.classList.contains("drawer-open"));
            });
        }
        if (backdrop) {
            backdrop.addEventListener("click", function () { setDrawer(false); });
        }
        document.addEventListener("keydown", function (e) {
            if (e.key === "Escape" && document.body.classList.contains("drawer-open")) {
                setDrawer(false);
            }
        });
    }

    function initStatusPillsAndInputs() {
        var map = {
            "OPEN": "st-red", "IN_PROGRESS": "st-amber", "RESOLVED": "st-green", "CLOSED": "st-grey",
            "PENDING": "st-amber", "ACTIVE": "st-green", "EXPIRED": "st-grey", "TERMINATED": "st-red",
            "VERIFIED": "st-green", "REJECTED": "st-red",
            "PAID": "st-green", "UNPAID": "st-amber",
            "VACANT": "st-grey", "OWNER-OCCUPIED": "st-blue", "TENANT-OCCUPIED": "st-green",
            "COMPLETED": "st-green", "UNDER_CONSTRUCTION": "st-amber", "RENOVATING": "st-violet",
            "APPROVED": "st-green", "CANCELLED": "st-red",
            "ASSIGNED": "st-blue", "INACTIVE": "st-grey"
        };
        document.querySelectorAll("td").forEach(function (td) {
            if (td.querySelector(".badge, .status-pill")) return;
            var text = td.textContent.trim();
            if (map[text]) {
                var span = document.createElement("span");
                span.className = "status-pill " + map[text];
                span.textContent = text;
                td.textContent = "";
                td.appendChild(span);
            }
        });

        document.querySelectorAll("[data-name]").forEach(function (el) {
            el.addEventListener("input", function () {
                el.value = el.value.replace(/[^A-Za-z .'-]/g, "");
            });
        });
        document.querySelectorAll("[data-digits]").forEach(function (el) {
            el.addEventListener("input", function () {
                el.value = el.value.replace(/[^0-9]/g, "");
            });
        });
    }

    document.addEventListener("DOMContentLoaded", function () {
        renderIcons();
        initThemeToggle();
        initSidebar();
        initStatusPillsAndInputs();
    });

    window.HSMS = window.HSMS || {};
    window.HSMS.renderIcons = renderIcons;
})();
