/* Interactive Client-Side Data Table Engine: search, sort, column toggle, density, pagination, CSV export, row menus */
(function () {
    function parseSortValue(text, type) {
        var clean = (text || "").trim();
        if (type === "num") {
            var n = parseFloat(clean.replace(/[^0-9.\-]/g, ""));
            return isNaN(n) ? Number.NEGATIVE_INFINITY : n;
        }
        return clean.toLowerCase();
    }

    function escapeCsv(val) {
        var s = (val || "").replace(/\s+/g, " ").trim();
        if (/[",\n]/.test(s)) {
            return '"' + s.replace(/"/g, '""') + '"';
        }
        return s;
    }

    function closeAllMenus(except) {
        document.querySelectorAll(".row-menu-pop.is-open, .dt-col-menu.is-open").forEach(function (el) {
            if (el !== except) {
                el.classList.remove("is-open");
                var owner = el.parentElement ? el.parentElement.querySelector("[aria-expanded]") : null;
                if (owner) owner.setAttribute("aria-expanded", "false");
            }
        });
    }

    function initDataTable(card) {
        var table = card.querySelector("table.dt-table");
        if (!table) return;
        var tbody = table.querySelector("tbody");
        if (!tbody) return;
        var allRows = Array.prototype.slice.call(tbody.querySelectorAll("tr"));
        var headers = Array.prototype.slice.call(table.querySelectorAll("thead th"));
        var tableId = card.getAttribute("data-table-id") || window.location.pathname;

        var searchInput = card.querySelector("[data-dt-search]");
        var densityBtn = card.querySelector("[data-dt-density]");
        var exportBtn = card.querySelector("[data-dt-export]");
        var colBtn = card.querySelector("[data-dt-col-toggle]");
        var colMenu = card.querySelector("[data-dt-col-menu]");
        var pageSizeSelect = card.querySelector("[data-dt-page-size]");
        var pageInfo = card.querySelector("[data-dt-page-info]");
        var pageBtns = card.querySelector("[data-dt-page-btns]");
        var noMatchBox = card.querySelector("[data-dt-no-match]");
        var clearSearchBtn = card.querySelector("[data-dt-clear-search]");

        var state = {
            query: "",
            sortCol: -1,
            sortDir: "asc",
            page: 1,
            pageSize: pageSizeSelect ? parseInt(pageSizeSelect.value, 10) || 10 : 10,
            hiddenCols: {}
        };

        // Restore density
        try {
            if (localStorage.getItem("hsms-dt-density") === "compact") {
                card.classList.add("is-compact");
            }
            var savedHidden = localStorage.getItem("hsms-dt-cols:" + tableId);
            if (savedHidden) state.hiddenCols = JSON.parse(savedHidden) || {};
        } catch (e) {}

        function syncDensityButton() {
            if (!densityBtn) return;
            var compact = card.classList.contains("is-compact");
            densityBtn.setAttribute("aria-pressed", compact ? "true" : "false");
            var label = densityBtn.querySelector("[data-density-label]");
            if (label) label.textContent = compact ? "Compact" : "Comfortable";
        }
        syncDensityButton();

        if (densityBtn) {
            densityBtn.addEventListener("click", function () {
                card.classList.toggle("is-compact");
                var compact = card.classList.contains("is-compact");
                try { localStorage.setItem("hsms-dt-density", compact ? "compact" : "comfortable"); } catch (e) {}
                syncDensityButton();
            });
        }

        // Column visibility menu
        function applyColumnVisibility() {
            headers.forEach(function (th, idx) {
                var hidden = !!state.hiddenCols[idx];
                th.classList.toggle("dt-col-hidden", hidden);
                allRows.forEach(function (row) {
                    if (row.cells[idx]) row.cells[idx].classList.toggle("dt-col-hidden", hidden);
                });
            });
        }

        if (colBtn && colMenu) {
            colMenu.innerHTML = "";
            headers.forEach(function (th, idx) {
                if (th.hasAttribute("data-no-hide")) return;
                var label = document.createElement("label");
                label.className = "dt-col-option";
                var cb = document.createElement("input");
                cb.type = "checkbox";
                cb.checked = !state.hiddenCols[idx];
                cb.addEventListener("change", function () {
                    if (cb.checked) {
                        delete state.hiddenCols[idx];
                    } else {
                        state.hiddenCols[idx] = true;
                    }
                    try { localStorage.setItem("hsms-dt-cols:" + tableId, JSON.stringify(state.hiddenCols)); } catch (e) {}
                    applyColumnVisibility();
                });
                var span = document.createElement("span");
                span.textContent = th.getAttribute("data-col-label") || th.textContent.trim();
                label.appendChild(cb);
                label.appendChild(span);
                colMenu.appendChild(label);
            });

            colBtn.addEventListener("click", function (e) {
                e.stopPropagation();
                var open = !colMenu.classList.contains("is-open");
                closeAllMenus(open ? colMenu : null);
                colMenu.classList.toggle("is-open", open);
                colBtn.setAttribute("aria-expanded", open ? "true" : "false");
            });
        }
        applyColumnVisibility();

        // Sorting
        headers.forEach(function (th, idx) {
            if (th.hasAttribute("data-no-sort")) return;
            th.classList.add("is-sortable");
            var labelText = th.textContent.trim();
            th.setAttribute("data-col-label", labelText);
            th.setAttribute("aria-sort", "none");
            th.setAttribute("tabindex", "0");
            var inner = document.createElement("span");
            inner.className = "th-inner";
            var textSpan = document.createElement("span");
            textSpan.textContent = labelText;
            var ind = document.createElement("span");
            ind.className = "sort-indicator";
            ind.setAttribute("aria-hidden", "true");
            ind.innerHTML = "&#9650;&#9660;";
            th.textContent = "";
            inner.appendChild(textSpan);
            inner.appendChild(ind);
            th.appendChild(inner);

            function doSort() {
                if (state.sortCol === idx) {
                    state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
                } else {
                    state.sortCol = idx;
                    state.sortDir = "asc";
                }
                headers.forEach(function (h, i) {
                    h.setAttribute("aria-sort", i === idx ? (state.sortDir === "asc" ? "ascending" : "descending") : "none");
                });
                var sortType = th.getAttribute("data-sort") || "text";
                allRows.sort(function (a, b) {
                    var va = parseSortValue(a.cells[idx] ? a.cells[idx].textContent : "", sortType);
                    var vb = parseSortValue(b.cells[idx] ? b.cells[idx].textContent : "", sortType);
                    if (va < vb) return state.sortDir === "asc" ? -1 : 1;
                    if (va > vb) return state.sortDir === "asc" ? 1 : -1;
                    return 0;
                });
                allRows.forEach(function (row) { tbody.appendChild(row); });
                state.page = 1;
                render();
            }

            th.addEventListener("click", doSort);
            th.addEventListener("keydown", function (e) {
                if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    doSort();
                }
            });
        });

        function getFilteredRows() {
            if (!state.query) return allRows;
            return allRows.filter(function (row) {
                return row.textContent.toLowerCase().indexOf(state.query) !== -1;
            });
        }

        function render() {
            var filtered = getFilteredRows();
            var total = filtered.length;
            var size = state.pageSize <= 0 ? (total || 1) : state.pageSize;
            var totalPages = Math.max(1, Math.ceil(total / size));
            if (state.page > totalPages) state.page = totalPages;

            var startIdx = (state.page - 1) * size;
            var endIdx = Math.min(total, startIdx + size);

            var visibleSet = new Set(filtered.slice(startIdx, endIdx));
            allRows.forEach(function (row) {
                row.classList.toggle("dt-row-hidden", !visibleSet.has(row));
            });

            if (noMatchBox) {
                noMatchBox.classList.toggle("is-visible", allRows.length > 0 && total === 0);
            }
            if (pageInfo) {
                pageInfo.textContent = total === 0
                    ? "Showing 0 of 0"
                    : ("Showing " + (startIdx + 1) + "–" + endIdx + " of " + total);
            }
            if (pageBtns) {
                pageBtns.innerHTML = "";
                if (totalPages > 1) {
                    var prev = document.createElement("button");
                    prev.type = "button";
                    prev.className = "dt-page-btn";
                    prev.textContent = "Prev";
                    prev.disabled = state.page <= 1;
                    prev.addEventListener("click", function () { state.page--; render(); });
                    pageBtns.appendChild(prev);

                    var maxButtons = 5;
                    var startPage = Math.max(1, state.page - 2);
                    var endPage = Math.min(totalPages, startPage + maxButtons - 1);
                    if (endPage - startPage + 1 < maxButtons) {
                        startPage = Math.max(1, endPage - maxButtons + 1);
                    }
                    for (var p = startPage; p <= endPage; p++) {
                        (function (pageNum) {
                            var b = document.createElement("button");
                            b.type = "button";
                            b.className = "dt-page-btn" + (pageNum === state.page ? " is-active" : "");
                            b.textContent = String(pageNum);
                            b.addEventListener("click", function () { state.page = pageNum; render(); });
                            pageBtns.appendChild(b);
                        })(p);
                    }

                    var next = document.createElement("button");
                    next.type = "button";
                    next.className = "dt-page-btn";
                    next.textContent = "Next";
                    next.disabled = state.page >= totalPages;
                    next.addEventListener("click", function () { state.page++; render(); });
                    pageBtns.appendChild(next);
                }
            }
        }

        if (searchInput) {
            searchInput.addEventListener("input", function () {
                state.query = searchInput.value.trim().toLowerCase();
                state.page = 1;
                render();
            });
        }
        if (clearSearchBtn && searchInput) {
            clearSearchBtn.addEventListener("click", function () {
                searchInput.value = "";
                state.query = "";
                state.page = 1;
                render();
                searchInput.focus();
            });
        }
        if (pageSizeSelect) {
            pageSizeSelect.addEventListener("change", function () {
                state.pageSize = parseInt(pageSizeSelect.value, 10) || 0;
                state.page = 1;
                render();
            });
        }

        // CSV export of currently visible (filtered + visible columns) rows
        if (exportBtn) {
            exportBtn.addEventListener("click", function () {
                var filtered = getFilteredRows();
                var exportColIndices = [];
                var headerLine = [];
                headers.forEach(function (th, idx) {
                    if (th.hasAttribute("data-no-export") || state.hiddenCols[idx]) return;
                    exportColIndices.push(idx);
                    headerLine.push(escapeCsv(th.getAttribute("data-col-label") || th.textContent));
                });
                var lines = [headerLine.join(",")];
                filtered.forEach(function (row) {
                    var cols = exportColIndices.map(function (idx) {
                        return escapeCsv(row.cells[idx] ? row.cells[idx].textContent : "");
                    });
                    lines.push(cols.join(","));
                });
                var blob = new Blob([lines.join("\r\n")], { type: "text/csv;charset=utf-8;" });
                var url = URL.createObjectURL(blob);
                var a = document.createElement("a");
                a.href = url;
                a.download = (card.getAttribute("data-export-name") || "export") + ".csv";
                document.body.appendChild(a);
                a.click();
                document.body.removeChild(a);
                URL.revokeObjectURL(url);
            });
        }

        render();
    }

    function initRowMenus() {
        document.addEventListener("click", function (e) {
            var btn = e.target.closest("[data-row-menu-btn]");
            if (btn) {
                e.stopPropagation();
                var pop = btn.parentElement.querySelector("[data-row-menu-pop]");
                if (!pop) return;
                var open = !pop.classList.contains("is-open");
                closeAllMenus(open ? pop : null);
                pop.classList.toggle("is-open", open);
                btn.setAttribute("aria-expanded", open ? "true" : "false");
                return;
            }
            if (!e.target.closest(".dt-col-menu") && !e.target.closest(".row-menu-pop")) {
                closeAllMenus(null);
            }
        });
        document.addEventListener("keydown", function (e) {
            if (e.key === "Escape") closeAllMenus(null);
        });
    }

    document.addEventListener("DOMContentLoaded", function () {
        document.querySelectorAll("[data-datatable]").forEach(initDataTable);
        initRowMenus();
    });
})();
