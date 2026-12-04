/* Enhanced Forms: floating labels, inline validation, unsaved-changes guard, submit loading state */
(function () {
    function setButtonLoading(btn) {
        if (!btn || btn.classList.contains("is-loading")) return;
        btn.classList.add("is-loading");
        btn.disabled = true;
        var spinner = document.createElement("span");
        spinner.className = "btn-spinner";
        spinner.setAttribute("aria-hidden", "true");
        var label = btn.getAttribute("data-loading-text") || "Saving...";
        btn.textContent = "";
        btn.appendChild(spinner);
        btn.appendChild(document.createTextNode(" " + label));
    }

    function syncFloatState(wrap, input) {
        if (!wrap || !input) return;
        var hasVal = String(input.value || "").trim().length > 0;
        wrap.classList.toggle("is-filled", hasVal);
    }

    function getValidationMessage(input) {
        if (!input.validity) return "";
        if (input.validity.valueMissing) return "This field is required.";
        if (input.validity.typeMismatch) {
            if (input.type === "email") return "Enter a valid email address.";
            return "Enter a valid value.";
        }
        if (input.validity.patternMismatch) {
            return input.getAttribute("title") || "Format does not match the required pattern.";
        }
        if (input.validity.rangeUnderflow) return "Value must be at least " + input.min + ".";
        if (input.validity.rangeOverflow) return "Value must be at most " + input.max + ".";
        if (input.validity.tooShort) return "Must be at least " + input.minLength + " characters.";
        return input.validationMessage || "Invalid value.";
    }

    function validateField(input) {
        var group = input.closest(".field-group");
        if (!group) return input.checkValidity();
        var errEl = group.querySelector(".field-error");
        var valid = input.checkValidity();
        group.classList.toggle("has-error", !valid);
        group.classList.toggle("is-valid", valid && String(input.value || "").trim().length > 0 && !input.readOnly);
        if (errEl) {
            errEl.textContent = valid ? "" : getValidationMessage(input);
        }
        return valid;
    }

    function initForms() {
        document.querySelectorAll("form[data-enhanced-form]").forEach(function (form) {
            form.setAttribute("novalidate", "novalidate");

            var fields = Array.prototype.slice.call(form.querySelectorAll("input, select, textarea"))
                .filter(function (el) { return el.type !== "hidden" && el.type !== "submit" && el.type !== "button"; });

            // Initialize floating label state
            fields.forEach(function (el) {
                var wrap = el.closest(".field-float");
                if (wrap) {
                    if (el.tagName === "SELECT" || el.type === "date" || el.type === "month" || el.type === "time" || el.type === "datetime-local" || el.readOnly) {
                        wrap.classList.add("is-always-float");
                    }
                    syncFloatState(wrap, el);
                    el.addEventListener("input", function () { syncFloatState(wrap, el); });
                    el.addEventListener("change", function () { syncFloatState(wrap, el); });
                }

                el.addEventListener("blur", function () {
                    if (!el.readOnly && !el.disabled) validateField(el);
                });
                el.addEventListener("input", function () {
                    var group = el.closest(".field-group");
                    if (group && group.classList.contains("has-error")) validateField(el);
                });
            });

            // Watch programmatic value updates (e.g., resident_form autofill)
            var observerInterval = setInterval(function () {
                fields.forEach(function (el) {
                    var wrap = el.closest(".field-float");
                    if (wrap) syncFloatState(wrap, el);
                });
            }, 350);
            window.addEventListener("pagehide", function () { clearInterval(observerInterval); });

            // Unsaved-changes tracking
            var trackDirty = form.hasAttribute("data-track-dirty");
            var initialSnapshot = fields.map(function (el) { return el.name + "=" + el.value; }).join("&");
            var isDirty = false;
            var isSubmitting = false;
            var dirtyBadge = form.querySelector("[data-dirty-indicator]");

            function checkDirty() {
                if (!trackDirty || isSubmitting) return;
                var current = fields.map(function (el) { return el.name + "=" + el.value; }).join("&");
                isDirty = current !== initialSnapshot;
                if (dirtyBadge) dirtyBadge.classList.toggle("is-visible", isDirty);
            }

            if (trackDirty) {
                fields.forEach(function (el) {
                    el.addEventListener("input", checkDirty);
                    el.addEventListener("change", checkDirty);
                });

                window.addEventListener("beforeunload", function (e) {
                    if (isDirty && !isSubmitting) {
                        e.preventDefault();
                        e.returnValue = "";
                    }
                });

                form.querySelectorAll("[data-cancel-link]").forEach(function (link) {
                    link.addEventListener("click", function (e) {
                        if (!isDirty) return;
                        if (window.HSMS && window.HSMS.confirm) {
                            e.preventDefault();
                            var href = link.getAttribute("href");
                            window.HSMS.confirm({
                                title: "Discard Unsaved Changes?",
                                message: "You have unsaved edits on this form. If you leave now, your changes will be lost.",
                                confirmText: "Discard Changes",
                                variant: "warning",
                                onConfirm: function () {
                                    isDirty = false;
                                    window.location.href = href;
                                }
                            });
                        }
                    });
                });
            }

            form.addEventListener("submit", function (e) {
                var allValid = true;
                var firstBad = null;
                fields.forEach(function (el) {
                    if (el.disabled || el.readOnly) return;
                    if (!validateField(el)) {
                        allValid = false;
                        if (!firstBad) firstBad = el;
                    }
                });
                if (!allValid) {
                    e.preventDefault();
                    if (firstBad) firstBad.focus();
                    if (window.HSMS && window.HSMS.toast) {
                        window.HSMS.toast("Please fix the highlighted fields before submitting.", "warning");
                    }
                    return;
                }
                isSubmitting = true;
                isDirty = false;
                var submitBtn = form.querySelector("button[type='submit']");
                if (submitBtn) setButtonLoading(submitBtn);
            });
        });
    }

    document.addEventListener("DOMContentLoaded", initForms);

    window.HSMS = window.HSMS || {};
    window.HSMS.setButtonLoading = setButtonLoading;
})();
