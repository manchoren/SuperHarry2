(() => {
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
        if (!response.ok) throw new Error(data.error || "Workspace limits could not be updated.");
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
    const rows = Array.from(modelsPanel.querySelectorAll("[data-model-row]"));
    const empty = modelsPanel.querySelector("[data-model-settings-empty]");
    const clear = modelsPanel.querySelector("[data-model-settings-clear]");
    const filterRows = () => {
      const query = search.value.trim().toLocaleLowerCase();
      let visible = 0;
      rows.forEach((row) => {
        const match = `${row.dataset.model} ${row.dataset.label}`.toLocaleLowerCase().includes(query);
        row.hidden = !match;
        if (match) visible += 1;
      });
      empty.hidden = visible !== 0;
    };
    search.addEventListener("input", filterRows);
    clear.addEventListener("click", () => {
      search.value = "";
      filterRows();
      search.focus();
    });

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
        if (!response.ok) throw new Error(data.error || "The model could not be updated.");
        const availability = form.querySelector("[data-model-availability]");
        const favorite = form.querySelector("[data-model-favorite]");
        const favoriteValue = form.querySelector("[data-model-favorite-value]");
        if (action === "availability") {
          availability.value = data.enabled ? "1" : "0";
          favorite.disabled = !data.enabled;
          if (!data.enabled) {
            favorite.classList.remove("is-favorite");
            favorite.setAttribute("aria-pressed", "false");
            favorite.setAttribute("aria-label", `Add ${data.model} to favorites`);
            favoriteValue.value = "1";
          }
        } else {
          favorite.classList.toggle("is-favorite", data.favorite);
          favorite.setAttribute("aria-pressed", String(data.favorite));
          favorite.setAttribute("aria-label", `${data.favorite ? "Remove" : "Add"} ${data.model} ${data.favorite ? "from" : "to"} favorites`);
          favoriteValue.value = data.favorite ? "0" : "1";
        }
        feedback.textContent = data.message;
        feedback.classList.remove("sh-notice-error");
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
})();
