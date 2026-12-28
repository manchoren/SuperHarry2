(() => {
  const gettext = window.django && window.django.gettext
    ? window.django.gettext
    : (message) => message;
  const ngettext = window.django && window.django.ngettext
    ? window.django.ngettext
    : (singular, plural, count) => count === 1 ? singular : plural;
  const tabs = document.querySelector("[data-settings-tabs]");
  if (tabs) {
    const links = Array.from(tabs.querySelectorAll("a[href^='#']"));
    const sections = links.map((link) => document.querySelector(link.hash)).filter(Boolean);
    const selectSection = () => {
      const requested = links.find((link) => link.hash === window.location.hash);
      const selected = requested || links.find((link) => link.classList.contains("is-active")) || links[0];
      links.forEach((link) => {
        const active = link === selected;
        link.classList.toggle("is-active", active);
        link.setAttribute("aria-selected", String(active));
        link.tabIndex = active ? 0 : -1;
        if (active) link.setAttribute("aria-current", "page");
        else link.removeAttribute("aria-current");
      });
      sections.forEach((section) => section.classList.toggle("is-active", `#${section.id}` === selected?.hash));
    };
    selectSection();
    window.addEventListener("hashchange", selectSection);
    tabs.addEventListener("keydown", (event) => {
      const index = links.indexOf(document.activeElement);
      if (index < 0 || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === "Home" ? 0
        : event.key === "End" ? links.length - 1
          : (index + (event.key === "ArrowRight" ? 1 : -1) + links.length) % links.length;
      links[next].click();
      links[next].focus();
    });
  }

  const fileInput = document.querySelector("#avatar");
  const preview = document.querySelector("#selected-avatar-preview");
  const saved = document.querySelector("#saved-avatar");
  const initial = document.querySelector("#avatar-initial");
  const cancelButton = document.querySelector("#cancel-avatar-selection");
  let previewUrl = null;

  if (fileInput && preview && cancelButton) {
    const restoreSavedImage = () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
      previewUrl = null;
      preview.removeAttribute("src");
      preview.hidden = true;
      if (saved) saved.hidden = !saved.getAttribute("src");
      if (initial) initial.hidden = Boolean(saved && saved.getAttribute("src"));
      fileInput.value = "";
      cancelButton.hidden = true;
    };

    fileInput.addEventListener("change", () => {
      const [file] = fileInput.files || [];
      if (!file) return;
      if (previewUrl) URL.revokeObjectURL(previewUrl);
      previewUrl = URL.createObjectURL(file);
      preview.src = previewUrl;
      preview.hidden = false;
      if (saved) saved.hidden = true;
      if (initial) initial.hidden = true;
      cancelButton.hidden = false;
    });
    fileInput.addEventListener("cancel", restoreSavedImage);
    cancelButton.addEventListener("click", restoreSavedImage);
  }

  const showPasswords = document.querySelector("#show-passwords");
  if (showPasswords) {
    showPasswords.addEventListener("change", () => {
      document.querySelectorAll(".password-form input[type='password'], .password-form input[type='text']")
        .forEach((input) => { input.type = showPasswords.checked ? "text" : "password"; });
    });
  }

  const workspaceQuotaForm = document.querySelector("[data-workspace-quota-form]");
  if (workspaceQuotaForm) {
    workspaceQuotaForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const feedback = workspaceQuotaForm.querySelector("[data-workspace-quota-feedback]");
      const submit = workspaceQuotaForm.querySelector('button[type="submit"]');
      submit.disabled = true;
      feedback.hidden = true;
      try {
        const response = await fetch(workspaceQuotaForm.getAttribute("action"), {
          method: "POST",
          body: new FormData(workspaceQuotaForm),
          credentials: "same-origin",
          headers: { "X-Requested-With": "XMLHttpRequest" },
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || gettext("Workspace limits could not be updated."));
        feedback.textContent = data.message;
        feedback.classList.remove("sh-notice-error");
      } catch (error) {
        feedback.textContent = error.message;
        feedback.classList.add("sh-notice-error");
      } finally {
        submit.disabled = false;
        feedback.hidden = false;
      }
    });
  }

  const visionPolicyForm = document.querySelector("[data-vision-policy-form]");
  if (visionPolicyForm) {
    visionPolicyForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const feedback = visionPolicyForm.querySelector("[data-vision-policy-feedback]");
      const submit = visionPolicyForm.querySelector('button[type="submit"]');
      submit.disabled = true;
      feedback.hidden = true;
      try {
        const response = await fetch(visionPolicyForm.getAttribute("action"), {
          method: "POST",
          body: new FormData(visionPolicyForm),
          credentials: "same-origin",
          headers: { "X-Requested-With": "XMLHttpRequest" },
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || gettext("Vision policy could not be updated."));
        feedback.textContent = data.message;
        feedback.classList.remove("sh-notice-error");
      } catch (error) {
        feedback.textContent = error.message;
        feedback.classList.add("sh-notice-error");
      } finally {
        submit.disabled = false;
        feedback.hidden = false;
      }
    });
  }

  const modelsPanel = document.querySelector("[data-models-panel]");
  if (modelsPanel) {
    const search = modelsPanel.querySelector("#model-settings-search");
    const availabilityFilter = modelsPanel.querySelector("[data-model-settings-filter]");
    const rows = Array.from(modelsPanel.querySelectorAll("[data-model-row]"));
    const empty = modelsPanel.querySelector("[data-model-settings-empty]");
    const clear = modelsPanel.querySelector("[data-model-settings-clear]");
    const selectAll = modelsPanel.querySelector("[data-model-select-all]");
    const selectedCount = modelsPanel.querySelector("[data-model-selected-count]");
    const enableSelected = modelsPanel.querySelector("[data-model-enable-selected]");
    const disableSelected = modelsPanel.querySelector("[data-model-disable-selected]");
    const bulkFeedback = modelsPanel.querySelector("[data-model-bulk-feedback]");
    const selected = new Set();

    const visibleRows = () => rows.filter((row) => !row.hidden);
    const updateSelection = () => {
      rows.forEach((row) => {
        const checkbox = row.querySelector("[data-model-select]");
        checkbox.checked = selected.has(row.dataset.model);
      });
      const count = selected.size;
      if (count === 0) selectedCount.textContent = gettext("0 selected");
      else if (count === 1) selectedCount.textContent = gettext("1 selected");
      else selectedCount.textContent = gettext("%(count)d selected").replace("%(count)d", String(count));
      enableSelected.disabled = count === 0;
      disableSelected.disabled = count === 0;
      const visible = visibleRows();
      selectAll.checked = visible.length > 0 && visible.every((row) => selected.has(row.dataset.model));
      selectAll.indeterminate = !selectAll.checked && visible.some((row) => selected.has(row.dataset.model));
    };
    const filterRows = () => {
      const query = search.value.trim().toLocaleLowerCase();
      const availability = availabilityFilter.value;
      let visible = 0;
      rows.forEach((row) => {
        const nameMatch = `${row.dataset.model} ${row.dataset.label}`.toLocaleLowerCase().includes(query);
        const availabilityMatch = availability === "all" || row.dataset.enabled === availability;
        const match = nameMatch && availabilityMatch;
        row.hidden = !match;
        if (!match) {
          selected.delete(row.dataset.model);
          row.querySelector("[data-model-select]").checked = false;
        }
        if (match) visible += 1;
      });
      empty.hidden = visible !== 0;
      updateSelection();
    };
    search.addEventListener("input", filterRows);
    availabilityFilter.addEventListener("change", filterRows);
    clear.addEventListener("click", () => {
      search.value = "";
      availabilityFilter.value = "all";
      filterRows();
      search.focus();
    });
    rows.forEach((row) => {
      row.querySelector("[data-model-select]").addEventListener("change", (event) => {
        if (event.currentTarget.checked) selected.add(row.dataset.model);
        else selected.delete(row.dataset.model);
        updateSelection();
      });
    });
    selectAll.addEventListener("change", () => {
      visibleRows().forEach((row) => {
        if (selectAll.checked) selected.add(row.dataset.model);
        else selected.delete(row.dataset.model);
      });
      updateSelection();
    });

    const runBulkUpdate = async (enabled) => {
      const modelIds = Array.from(selected);
      if (!modelIds.length) return;
      const modelRows = modelIds.map((modelId) => rows.find((row) => row.dataset.model === modelId)).filter(Boolean);
      const affected = enabled
        ? modelRows.filter((row) => row.dataset.enabled === "disabled")
        : modelRows.filter((row) => row.dataset.enabled === "available");
      if (enabled) {
        // Enable is immediate and applies only to models that are currently disabled.
      } else if (!window.confirm(
        (affected.length === 1
          ? gettext("Disable %(count)d selected model? Its saved favorites will be removed.")
          : gettext("Disable %(count)d selected models? Their saved favorites will be removed.")
        ).replace("%(count)d", String(affected.length))
      )) {
        return;
      }
      if (affected.length === 0) {
        bulkFeedback.textContent = enabled
          ? gettext("Enabled 0 models.")
          : gettext("Disabled 0 models. Removed 0 favorites.");
        bulkFeedback.classList.remove("sh-notice-error");
        bulkFeedback.hidden = false;
        selected.clear();
        updateSelection();
        return;
      }
      const body = new FormData();
      body.set("action", "bulk_availability");
      body.set("enabled", enabled ? "1" : "0");
      modelIds.forEach((modelId) => body.append("models", modelId));
      const csrf = modelsPanel.querySelector("[data-model-settings-form]").querySelector("[name='csrfmiddlewaretoken']");
      if (csrf) body.set("csrfmiddlewaretoken", csrf.value);
      bulkFeedback.hidden = true;
      enableSelected.disabled = true;
      disableSelected.disabled = true;
      try {
        const response = await fetch(modelsPanel.querySelector("[data-model-settings-form]").getAttribute("action"), {
          method: "POST",
          body,
          credentials: "same-origin",
          headers: { "X-Requested-With": "XMLHttpRequest" },
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || gettext("The selected models could not be updated."));
        affected.forEach((row) => {
          row.dataset.enabled = enabled ? "available" : "disabled";
          const availability = row.querySelector("[data-model-availability]");
          const favorite = row.querySelector("[data-model-favorite]");
          const favoriteValue = row.querySelector("[data-model-favorite-value]");
          availability.value = enabled ? "1" : "0";
          favorite.disabled = !enabled;
          if (!enabled) {
            favorite.classList.remove("is-favorite");
            favorite.setAttribute("aria-pressed", "false");
            favorite.setAttribute("aria-label", gettext("Add %(model_id)s to favorites").replace("%(model_id)s", row.dataset.model));
            favoriteValue.value = "1";
          }
        });
        selected.clear();
        filterRows();
        bulkFeedback.textContent = data.message;
        bulkFeedback.classList.remove("sh-notice-error");
      } catch (error) {
        bulkFeedback.textContent = error.message;
        bulkFeedback.classList.add("sh-notice-error");
      } finally {
        updateSelection();
        bulkFeedback.hidden = false;
      }
    };
    enableSelected.addEventListener("click", () => runBulkUpdate(true));
    disableSelected.addEventListener("click", () => runBulkUpdate(false));

    const updateModel = async (form, action) => {
      const row = form.closest("[data-model-row]");
      const feedback = form.querySelector("[data-model-settings-feedback]");
      const controls = Array.from(form.elements).filter((element) => element.matches("button, select"));
      const body = new FormData(form);
      body.set("action", action);
      controls.forEach((control) => { control.disabled = true; });
      feedback.hidden = true;
      try {
        const response = await fetch(form.getAttribute("action"), {
          method: "POST",
          body,
          credentials: "same-origin",
          headers: { "X-Requested-With": "XMLHttpRequest" },
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || gettext("The model could not be updated."));
        const availability = form.querySelector("[data-model-availability]");
        const favorite = form.querySelector("[data-model-favorite]");
        const favoriteValue = form.querySelector("[data-model-favorite-value]");
        if (action === "availability") {
          availability.value = data.enabled ? "1" : "0";
          row.dataset.enabled = data.enabled ? "available" : "disabled";
          favorite.disabled = !data.enabled;
          if (!data.enabled) {
            favorite.classList.remove("is-favorite");
            favorite.setAttribute("aria-pressed", "false");
            favorite.setAttribute("aria-label", gettext("Add %(model_id)s to favorites").replace("%(model_id)s", data.model));
            favoriteValue.value = "1";
          }
        } else {
          favorite.classList.toggle("is-favorite", data.favorite);
          favorite.setAttribute("aria-pressed", String(data.favorite));
          favorite.setAttribute(
            "aria-label",
            data.favorite
              ? gettext("Remove %(model_id)s from favorites").replace("%(model_id)s", data.model)
              : gettext("Add %(model_id)s to favorites").replace("%(model_id)s", data.model),
          );
          favoriteValue.value = data.favorite ? "0" : "1";
        }
        feedback.textContent = data.message;
        feedback.classList.remove("sh-notice-error");
        filterRows();
      } catch (error) {
        feedback.textContent = error.message;
        feedback.classList.add("sh-notice-error");
      } finally {
        controls.forEach((control) => { control.disabled = false; });
        if (action === "availability" && form.querySelector("[data-model-availability]").value === "0") {
          form.querySelector("[data-model-favorite]").disabled = true;
        }
        feedback.hidden = false;
        row.classList.add("is-updated");
      }
    };
    modelsPanel.querySelectorAll("[data-model-settings-form]").forEach((form) => {
      form.querySelector("[data-model-availability]").addEventListener("change", () => updateModel(form, "availability"));
      form.querySelector("[data-model-favorite]").addEventListener("click", (event) => {
        event.preventDefault();
        updateModel(form, "favorite");
      });
      form.addEventListener("submit", (event) => event.preventDefault());
    });
  }

  document.querySelectorAll(".telegram-delete-form").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });
})();
