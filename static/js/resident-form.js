/* Dynamic house filtering, tenant locking, and identity auto-fill for /residents/new */
(function () {
    function parseJsonScript(id) {
        var el = document.getElementById(id);
        if (!el) return [];
        try {
            return JSON.parse(el.textContent || "[]");
        } catch (err) {
            return [];
        }
    }

    function isHouseEligible(house, role) {
        if (house.construction !== "HOUSE") {
            return false;
        }
        if (role === "OWNER") {
            return house.hasPrimary === "0" && house.leaseTenant === "";
        }
        if (role === "TENANT") {
            return house.hasPrimary === "0" && house.leaseTenant !== "";
        }
        if (role === "FAMILY_MEMBER" || role === "OTHER") {
            return house.hasPrimary === "1";
        }
        return false;
    }

    function clearFieldState(el) {
        if (!el) return;
        var group = el.closest(".field-group");
        if (!group) return;
        group.classList.remove("has-error", "is-valid");
        var errEl = group.querySelector(".field-error");
        if (errEl) {
            errEl.textContent = "";
        }
    }

    function initResidentForm() {
        var form = document.querySelector('form[action$="/residents/new"]') || document.querySelector("form[data-enhanced-form]");
        if (!form) return;

        var houseSelect = form.querySelector('[name="house_id"]');
        var relationSelect = form.querySelector('[name="relation_type"]');
        var tenantSelect = form.querySelector('[name="tenant_id"]');
        var nameInput = form.querySelector('[name="full_name"]');
        var cnicInput = form.querySelector('[name="cnic_number"]');
        var contactInput = form.querySelector('[name="contact_number"]');
        var submitBtn = form.querySelector('button[type="submit"]');
        var emptyMsgEl = document.getElementById("house-eligibility-message");

        if (!houseSelect || !relationSelect) return;

        var housesData = parseJsonScript("resident-houses-data");
        var tenantsData = parseJsonScript("resident-tenants-data");

        var allHouseOptions = Array.prototype.slice
            .call(houseSelect.querySelectorAll("option"))
            .filter(function (opt) { return opt.value !== ""; })
            .map(function (opt) {
                return {
                    value: opt.value,
                    label: opt.textContent.trim(),
                    construction: (opt.dataset.construction || "").trim(),
                    occupancy: (opt.dataset.occupancy || "").trim(),
                    hasPrimary: (opt.dataset.hasPrimary || "0").trim(),
                    leaseTenant: (opt.dataset.leaseTenant || "").trim()
                };
            });

        var hasNoRegisteredHouses = allHouseOptions.length === 0;
        var wasAutoFilled = false;

        function appendOption(selectEl, value, text, meta) {
            var opt = document.createElement("option");
            opt.value = value;
            opt.textContent = text;
            if (meta) {
                opt.dataset.construction = meta.construction;
                opt.dataset.occupancy = meta.occupancy;
                opt.dataset.hasPrimary = meta.hasPrimary;
                opt.dataset.leaseTenant = meta.leaseTenant;
            }
            selectEl.appendChild(opt);
        }

        function setEmptyMessage(message) {
            if (!emptyMsgEl) return;
            if (message) {
                emptyMsgEl.textContent = message;
                emptyMsgEl.hidden = false;
            } else {
                emptyMsgEl.textContent = "";
                emptyMsgEl.hidden = true;
            }
        }

        function syncHouseOptions() {
            var role = relationSelect.value;
            var previousHouseId = houseSelect.value;

            houseSelect.innerHTML = "";

            if (!role) {
                appendOption(houseSelect, "", "Select relation type first");
                houseSelect.value = "";
                houseSelect.disabled = true;
                setEmptyMessage("");
                clearFieldState(houseSelect);
                if (submitBtn) {
                    submitBtn.disabled = hasNoRegisteredHouses;
                }
                return;
            }

            var eligibleHouses = allHouseOptions.filter(function (house) {
                return isHouseEligible(house, role);
            });

            if (eligibleHouses.length === 0) {
                appendOption(houseSelect, "", "No eligible houses available");
                houseSelect.value = "";
                houseSelect.disabled = true;
                setEmptyMessage("No eligible houses for this relation type.");
                clearFieldState(houseSelect);
                if (submitBtn) {
                    submitBtn.disabled = true;
                }
                return;
            }

            appendOption(houseSelect, "", "Select House");
            eligibleHouses.forEach(function (house) {
                appendOption(houseSelect, house.value, house.label, house);
            });

            houseSelect.disabled = false;
            setEmptyMessage("");

            var stillEligible = eligibleHouses.some(function (house) {
                return house.value === previousHouseId;
            });
            houseSelect.value = stillEligible ? previousHouseId : "";
            if (!stillEligible) {
                clearFieldState(houseSelect);
            }

            if (submitBtn) {
                submitBtn.disabled = hasNoRegisteredHouses;
            }
        }

        function enableAllTenantOptions() {
            if (!tenantSelect) return;
            Array.prototype.forEach.call(tenantSelect.options, function (opt) {
                opt.disabled = false;
            });
        }

        function syncTenantAndAutoFill(options) {
            var shouldAutoFill = !options || options.autoFill !== false;
            var role = relationSelect.value;
            var selectedHouseId = houseSelect.value;

            if (tenantSelect) {
                enableAllTenantOptions();
            }

            if (role === "OWNER") {
                if (tenantSelect) {
                    tenantSelect.value = "";
                    tenantSelect.disabled = true;
                }

                if (selectedHouseId) {
                    var ownerHouse = housesData.find(function (h) {
                        return String(h.id) === String(selectedHouseId);
                    });
                    if (ownerHouse) {
                        if (shouldAutoFill) {
                            nameInput.value = ownerHouse.owner_name || "";
                            cnicInput.value = ownerHouse.owner_cnic || "";
                            contactInput.value = ownerHouse.owner_contact || "";
                            wasAutoFilled = true;
                        }
                        return;
                    }
                }
            } else if (role === "TENANT") {
                if (tenantSelect) {
                    tenantSelect.disabled = false;

                    if (selectedHouseId) {
                        var selectedOpt = houseSelect.options[houseSelect.selectedIndex];
                        var leaseTenantId = selectedOpt ? (selectedOpt.dataset.leaseTenant || "") : "";

                        Array.prototype.forEach.call(tenantSelect.options, function (opt) {
                            opt.disabled = (opt.value !== leaseTenantId);
                        });
                        tenantSelect.value = leaseTenantId;

                        if (leaseTenantId) {
                            var leaseTenant = tenantsData.find(function (t) {
                                return String(t.id) === String(leaseTenantId);
                            });
                            if (leaseTenant) {
                                if (shouldAutoFill) {
                                    nameInput.value = leaseTenant.name || "";
                                    cnicInput.value = leaseTenant.cnic || "";
                                    contactInput.value = leaseTenant.contact || "";
                                    wasAutoFilled = true;
                                }
                                return;
                            }
                        }
                    } else {
                        tenantSelect.value = "";
                    }
                }
            } else {
                if (tenantSelect) {
                    tenantSelect.value = "";
                    tenantSelect.disabled = (role === "FAMILY_MEMBER" || role === "OTHER");
                }
            }

            if (shouldAutoFill && wasAutoFilled) {
                nameInput.value = "";
                cnicInput.value = "";
                contactInput.value = "";
                wasAutoFilled = false;
            }
        }

        function detectInitialAutoFillState() {
            var role = relationSelect.value;
            if (!houseSelect.value || !nameInput) return;

            if (role === "OWNER") {
                var ownerHouse = housesData.find(function (h) {
                    return String(h.id) === String(houseSelect.value);
                });
                if (
                    ownerHouse &&
                    nameInput.value === (ownerHouse.owner_name || "") &&
                    cnicInput.value === (ownerHouse.owner_cnic || "") &&
                    contactInput.value === (ownerHouse.owner_contact || "")
                ) {
                    wasAutoFilled = true;
                }
            } else if (role === "TENANT" && tenantSelect && tenantSelect.value) {
                var tenant = tenantsData.find(function (t) {
                    return String(t.id) === String(tenantSelect.value);
                });
                if (
                    tenant &&
                    nameInput.value === (tenant.name || "") &&
                    cnicInput.value === (tenant.cnic || "") &&
                    contactInput.value === (tenant.contact || "")
                ) {
                    wasAutoFilled = true;
                }
            }
        }

        function handleRelationChange() {
            syncHouseOptions();
            syncTenantAndAutoFill({ autoFill: true });
        }

        function handleHouseChange() {
            syncTenantAndAutoFill({ autoFill: true });
        }

        function handleTenantChange() {
            syncTenantAndAutoFill({ autoFill: true });
        }

        relationSelect.addEventListener("change", handleRelationChange);
        houseSelect.addEventListener("change", handleHouseChange);
        if (tenantSelect) {
            tenantSelect.addEventListener("change", handleTenantChange);
        }

        // Initialize state on page load (handles fresh loads and validation-error re-renders).
        var hasServerError = Boolean(document.querySelector('.form-shell > .alert-danger[role="alert"]'));
        syncHouseOptions();
        syncTenantAndAutoFill({ autoFill: !hasServerError && Boolean(houseSelect.value) });
        if (hasServerError) {
            detectInitialAutoFillState();
        }
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", initResidentForm);
    } else {
        initResidentForm();
    }
})();
