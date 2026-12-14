(function () {
  const gettext = window.django && window.django.gettext
    ? window.django.gettext
    : (text) => text;
  document.querySelectorAll("[data-interface-language]").forEach((selector) => {
    const details = selector;
    const trigger = details.querySelector("summary");
    const choices = Array.from(details.querySelectorAll("[data-interface-language-choice]"));

    const closeAndRestoreFocus = () => {
      details.open = false;
      trigger.focus();
    };

    trigger.addEventListener("click", () => {
      window.setTimeout(() => {
        if (details.open) choices.find((choice) => choice.getAttribute("aria-checked") === "true")?.focus();
      }, 0);
    });

    details.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && details.open) {
        event.preventEvent?.();
        event.preventDefault();
        closeAndRestoreFocus();
        return;
      }
      if (!details.open || !["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const index = choices.indexOf(document.activeElement);
      let next = index;
      if (event.key === "ArrowDown") next = (index + 1) % choices.length;
      if (event.key === "ArrowUp") next = (index - 1 + choices.length) % choices.length;
      if (event.key === "Home") next = 0;
      if (event.key === "End") next = choices.length - 1;
      choices[next]?.focus();
    });

    choices.forEach((choice) => {
      choice.addEventListener("click", async () => {
        const language = choice.dataset.interfaceLanguageChoice;
        document.querySelectorAll("[data-interface-language-input]").forEach((input) => {
          input.value = language;
        });
        const csrf = document.querySelector("input[name=csrfmiddlewaretoken]")?.value
          || document.cookie.match(/(?:^|; )csrftoken=([^;]+)/)?.[1]
          || "";
        const response = await fetch("/interface-language/", {
          method: "POST",
          headers: {
            "Content-Type": "application/x-www-form-urlencoded",
            "X-CSRFToken": csrf,
          },
          body: new URLSearchParams({language, csrfmiddlewaretoken: csrf}),
          credentials: "same-origin",
        });
        if (!response.ok) return;
        const label = language === "es-419"
          ? gettext("Español (Latinoamérica)")
          : gettext("English");
        trigger.setAttribute("aria-label", gettext("Interface language") + ": " + label);
        closeAndRestoreFocus();
        sessionStorage.setItem("interfaceLanguageRestoreFocus", "1");
        window.location.assign(window.location.pathname + window.location.search);
      });
    });
  });
  if (sessionStorage.getItem("interfaceLanguageRestoreFocus") === "1") {
    sessionStorage.removeItem("interfaceLanguageRestoreFocus");
    window.requestAnimationFrame(() => {
      document.querySelector("[data-interface-language] summary")?.focus();
    });
  }
})();
