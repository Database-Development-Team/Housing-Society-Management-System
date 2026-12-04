/* Toast notifications & Confirmation Modals */
(function () {
    var iconNames = {
        success: "check-circle-2",
        warning: "alert-triangle",
        danger: "alert-octagon",
        info: "info"
    };

    function showToast(message, category) {
        var container = document.getElementById("toast-container");
        if (!container || !message) return;
        var cat = category || "info";
        if (cat === "error") cat = "danger";

        var item = document.createElement("div");
        item.className = "toast-item toast-" + cat;
        item.setAttribute("role", "status");

        var iconWrap = document.createElement("span");
        iconWrap.className = "toast-icon";
        var iEl = document.createElement("i");
        iEl.setAttribute("data-lucide", iconNames[cat] || "info");
        iEl.className = "icon";
        iconWrap.appendChild(iEl);

        var msg = document.createElement("div");
        msg.className = "toast-msg";
        msg.textContent = message;

        var closeBtn = document.createElement("button");
        closeBtn.type = "button";
        closeBtn.className = "toast-close";
        closeBtn.setAttribute("aria-label", "Dismiss notification");
        closeBtn.innerHTML = "&times;";

        function dismiss() {
            item.classList.add("is-leaving");
            setTimeout(function () {
                if (item.parentNode) item.parentNode.removeChild(item);
            }, 180);
        }

        closeBtn.addEventListener("click", dismiss);
        item.appendChild(iconWrap);
        item.appendChild(msg);
        item.appendChild(closeBtn);
        container.appendChild(item);

        if (window.HSMS && window.HSMS.renderIcons) window.HSMS.renderIcons();

        var timer = setTimeout(dismiss, 4500);
        item.addEventListener("mouseenter", function () { clearTimeout(timer); });
        item.addEventListener("mouseleave", function () { timer = setTimeout(dismiss, 2500); });
    }

    function hydrateFlashToasts() {
        var flashBox = document.querySelector("[data-flash-container]");
        if (!flashBox) return;
        var alerts = flashBox.querySelectorAll("[data-flash-category]");
        alerts.forEach(function (el) {
            showToast(el.textContent.trim(), el.getAttribute("data-flash-category"));
        });
        flashBox.parentNode.removeChild(flashBox);
    }

    function initConfirmModal() {
        var modal = document.getElementById("confirm-modal");
        if (!modal) return;
        var titleEl = document.getElementById("confirm-modal-title");
        var msgEl = document.getElementById("confirm-modal-message");
        var confirmBtn = document.getElementById("confirm-modal-accept");
        var cancelBtn = document.getElementById("confirm-modal-cancel");
        var badgeEl = document.getElementById("confirm-modal-badge");
        var pendingCallback = null;
        var lastFocus = null;

        function closeModal() {
            modal.classList.remove("is-open");
            modal.setAttribute("aria-hidden", "true");
            pendingCallback = null;
            if (lastFocus && typeof lastFocus.focus === "function") lastFocus.focus();
        }

        function openConfirm(opts) {
            lastFocus = document.activeElement;
            if (titleEl) titleEl.textContent = opts.title || "Confirm Action";
            if (msgEl) msgEl.textContent = opts.message || "Are you sure you want to continue?";
            if (confirmBtn) {
                confirmBtn.textContent = opts.confirmText || "Confirm";
                confirmBtn.className = "btn " + (opts.variant === "warning" ? "btn-primary" : "btn-danger");
            }
            if (badgeEl) {
                badgeEl.classList.toggle("is-warning", opts.variant === "warning");
            }
            pendingCallback = opts.onConfirm || null;
            modal.classList.add("is-open");
            modal.setAttribute("aria-hidden", "false");
            if (confirmBtn) confirmBtn.focus();
        }

        if (cancelBtn) cancelBtn.addEventListener("click", closeModal);
        modal.addEventListener("click", function (e) {
            if (e.target === modal) closeModal();
        });
        document.addEventListener("keydown", function (e) {
            if (e.key === "Escape" && modal.classList.contains("is-open")) {
                closeModal();
            }
        });
        if (confirmBtn) {
            confirmBtn.addEventListener("click", function () {
                var cb = pendingCallback;
                closeModal();
                if (typeof cb === "function") cb();
            });
        }

        // Intercept [data-confirm-delete] links (e.g. in row action menus)
        document.addEventListener("click", function (e) {
            var link = e.target.closest("a[data-confirm-delete]");
            if (!link) return;
            e.preventDefault();
            var href = link.getAttribute("href");
            openConfirm({
                title: link.getAttribute("data-confirm-title") || "Confirm Deletion",
                message: link.getAttribute("data-confirm-message") || "Proceed to review and delete this record?",
                confirmText: "Continue",
                onConfirm: function () { window.location.href = href; }
            });
        });

        // Intercept form[data-confirm-submit] (delete & unassign forms)
        document.addEventListener("submit", function (e) {
            var form = e.target.closest("form[data-confirm-submit]");
            if (!form || form.dataset.confirmed === "1") return;
            e.preventDefault();
            openConfirm({
                title: form.getAttribute("data-confirm-title") || "Confirm Permanent Deletion",
                message: form.getAttribute("data-confirm-message") || "This action cannot be undone. Do you want to proceed?",
                confirmText: form.getAttribute("data-confirm-btn") || "Delete",
                onConfirm: function () {
                    form.dataset.confirmed = "1";
                    if (window.HSMS && window.HSMS.setButtonLoading) {
                        var btn = form.querySelector("button[type='submit']");
                        if (btn) window.HSMS.setButtonLoading(btn);
                    }
                    form.submit();
                }
            });
        });

        window.HSMS = window.HSMS || {};
        window.HSMS.confirm = openConfirm;
    }

    document.addEventListener("DOMContentLoaded", function () {
        hydrateFlashToasts();
        initConfirmModal();
    });

    window.HSMS = window.HSMS || {};
    window.HSMS.toast = showToast;
})();
