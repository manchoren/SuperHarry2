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
})();
