/* Command Palette: Ctrl+K / Cmd+K search, keyboard navigation, jump & Add actions */
(function () {
    function initCommandPalette() {
        var backdrop = document.getElementById("cmd-palette");
        var dataEl = document.getElementById("cmd-palette-data");
        if (!backdrop || !dataEl) return;

        var items = [];
        try {
            items = JSON.parse(dataEl.textContent || "[]");
        } catch (e) {
            items = [];
        }

        // Append built-in workspace commands
        items.push(
            { group: "Workspace", title: "Toggle Dark / Light Theme", keywords: "theme dark light mode", icon: "sun-moon", action: "toggle-theme", tag: "Shortcut" },
            { group: "Workspace", title: "Toggle Sidebar Collapse", keywords: "sidebar collapse expand menu", icon: "panel-left", action: "toggle-sidebar", tag: "Shortcut" }
        );

        var input = document.getElementById("cmd-palette-input");
        var list = document.getElementById("cmd-palette-list");
        var trigger = document.getElementById("cmd-palette-trigger");
        var triggerKbd = trigger ? trigger.querySelector(".cmd-kbd") : null;
        if (triggerKbd && navigator.platform && /Mac/i.test(navigator.platform)) {
            triggerKbd.textContent = "⌘ K";
        }

        var filtered = items.slice();
        var activeIdx = 0;
        var lastFocused = null;

        function runItem(item) {
            close();
            if (item.url) {
                window.location.href = item.url;
            } else if (item.action === "toggle-theme") {
                var tBtn = document.getElementById("theme-toggle");
                if (tBtn) tBtn.click();
            } else if (item.action === "toggle-sidebar") {
                var sBtn = document.getElementById("sidebar-collapse-btn");
                if (sBtn) sBtn.click();
            }
        }

        function renderList() {
            list.innerHTML = "";
            if (!filtered.length) {
                var empty = document.createElement("li");
                empty.className = "cmd-empty";
                empty.textContent = "No matching pages or actions.";
                list.appendChild(empty);
                return;
            }
            if (activeIdx >= filtered.length) activeIdx = 0;
            if (activeIdx < 0) activeIdx = filtered.length - 1;

            var lastGroup = null;
            filtered.forEach(function (item, idx) {
                if (item.group !== lastGroup) {
                    lastGroup = item.group;
                    var gl = document.createElement("li");
                    gl.className = "cmd-group-label";
                    gl.setAttribute("role", "presentation");
                    gl.textContent = item.group;
                    list.appendChild(gl);
                }
                var li = document.createElement("li");
                var row = document.createElement("button");
                row.type = "button";
                row.className = "cmd-item w-100" + (idx === activeIdx ? " is-active" : "");
                row.setAttribute("role", "option");
                row.setAttribute("aria-selected", idx === activeIdx ? "true" : "false");

                var left = document.createElement("span");
                left.className = "cmd-item-left";

                var icBox = document.createElement("span");
                icBox.className = "cmd-item-icon";
                var ic = document.createElement("i");
                ic.setAttribute("data-lucide", item.icon || "arrow-right");
                ic.className = "icon icon-sm";
                icBox.appendChild(ic);

                var label = document.createElement("span");
                label.textContent = item.title;

                left.appendChild(icBox);
                left.appendChild(label);

                var tag = document.createElement("span");
                tag.className = "cmd-item-tag";
                tag.textContent = item.tag || "";

                row.appendChild(left);
                row.appendChild(tag);
                row.addEventListener("mouseenter", function () {
                    activeIdx = idx;
                    updateActiveClass();
                });
                row.addEventListener("click", function () {
                    runItem(item);
                });
                li.appendChild(row);
                list.appendChild(li);
            });

            if (window.HSMS && window.HSMS.renderIcons) window.HSMS.renderIcons();
        }

        function updateActiveClass() {
            var btns = list.querySelectorAll(".cmd-item");
            btns.forEach(function (b, i) {
                var act = i === activeIdx;
                b.classList.toggle("is-active", act);
                b.setAttribute("aria-selected", act ? "true" : "false");
                if (act) b.scrollIntoView({ block: "nearest" });
            });
        }

        function filter(q) {
            var query = (q || "").trim().toLowerCase();
            if (!query) {
                filtered = items.slice();
            } else {
                filtered = items.filter(function (item) {
                    var hay = (item.title + " " + item.group + " " + (item.keywords || "")).toLowerCase();
                    return hay.indexOf(query) !== -1;
                });
            }
            activeIdx = 0;
            renderList();
        }

        function open() {
            lastFocused = document.activeElement;
            backdrop.classList.add("is-open");
            backdrop.setAttribute("aria-hidden", "false");
            input.value = "";
            filter("");
            setTimeout(function () { input.focus(); }, 10);
        }

        function close() {
            backdrop.classList.remove("is-open");
            backdrop.setAttribute("aria-hidden", "true");
            if (lastFocused && typeof lastFocused.focus === "function") lastFocused.focus();
        }

        if (trigger) trigger.addEventListener("click", open);
        backdrop.addEventListener("click", function (e) {
            if (e.target === backdrop) close();
        });

        input.addEventListener("input", function () {
            filter(input.value);
        });

        input.addEventListener("keydown", function (e) {
            if (e.key === "ArrowDown") {
                e.preventDefault();
                if (filtered.length) {
                    activeIdx = (activeIdx + 1) % filtered.length;
                    updateActiveClass();
                }
            } else if (e.key === "ArrowUp") {
                e.preventDefault();
                if (filtered.length) {
                    activeIdx = (activeIdx - 1 + filtered.length) % filtered.length;
                    updateActiveClass();
                }
            } else if (e.key === "Enter") {
                e.preventDefault();
                if (filtered[activeIdx]) runItem(filtered[activeIdx]);
            } else if (e.key === "Escape") {
                e.preventDefault();
                close();
            }
        });

        document.addEventListener("keydown", function (e) {
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
                e.preventDefault();
                if (backdrop.classList.contains("is-open")) close();
                else open();
            } else if (e.key === "Escape" && backdrop.classList.contains("is-open")) {
                close();
            }
        });
    }

    document.addEventListener("DOMContentLoaded", initCommandPalette);
})();
