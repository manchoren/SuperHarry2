(function () {
  const gettext = window.django && window.django.gettext
    ? window.django.gettext
    : (text) => text;
  const draftKey = "interfaceLanguageDraft";
  const pendingLanguageKey = "interfaceLanguagePending";

  const openFileStore = () => new Promise((resolve, reject) => {
    const request = indexedDB.open("superharry-interface-language", 1);
    request.onupgradeneeded = () => {
      request.result.createObjectStore("pending-files");
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });

  const storePendingFiles = async () => {
    const db = await openFileStore();
    await new Promise((resolve, reject) => {
      const transaction = db.transaction("pending-files", "readwrite");
      const store = transaction.objectStore("pending-files");
      const inputs = Array.from(document.querySelectorAll('input[type="file"]'));
      const filesByInput = inputs
        .filter((input) => input.files?.length)
        .map((input) => ({
          id: input.id,
          name: input.name,
          files: Array.from(input.files),
        }));
      if (window.chatFilePond) {
        const pondFiles = window.chatFilePond.getFiles().map((item) => item.file);
        if (pondFiles.length) {
          const existing = filesByInput.find((entry) => entry.id === "attachment");
          if (existing) existing.files = pondFiles;
          else filesByInput.push({id: "attachment", name: "attachment", files: pondFiles});
        }
      }
      store.put(filesByInput, "chat-files");
      transaction.oncomplete = () => resolve();
      transaction.onerror = () => reject(transaction.error);
    });
    db.close();
  };

  const restorePendingFiles = async () => {
    const db = await openFileStore();
    const filesByInput = await new Promise((resolve, reject) => {
      const transaction = db.transaction("pending-files", "readonly");
      const request = transaction.objectStore("pending-files").get("chat-files");
      request.onsuccess = () => resolve(request.result || []);
      request.onerror = () => reject(request.error);
    });
    db.close();
    for (const entry of filesByInput) {
      const input = entry.id
        ? document.getElementById(entry.id)
        : document.querySelector(`input[type="file"][name="${CSS.escape(entry.name)}"]`);
      if (entry.id === "attachment" && window.chatFilePond) {
        for (const file of entry.files) await window.chatFilePond.addFile(file);
        continue;
      }
      if (!input) continue;
      const transfer = new DataTransfer();
      entry.files.forEach((file) => transfer.items.add(file));
      input.files = transfer.files;
      input.dispatchEvent(new Event("change", {bubbles: true}));
    }
  };

  const captureDraft = () => {
    const input = document.querySelector("#message");
    if (input) sessionStorage.setItem(draftKey, input.value);
  };

  const restoreDraft = () => {
    const draft = sessionStorage.getItem(draftKey);
    if (draft !== null) {
      const input = document.querySelector("#message");
      if (input) {
        input.value = draft;
        input.dispatchEvent(new Event("input", {bubbles: true}));
      }
      sessionStorage.removeItem(draftKey);
    }
  };

  const reloadAfterPreference = () => {
    window.location.assign(window.location.pathname + window.location.search);
  };

  restoreDraft();
  restorePendingFiles();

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
        captureDraft();
        await storePendingFiles();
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
          body: new URLSearchParams({
            language,
            active_response: document.querySelector("#composer")?.matches("[data-active-response='true'], [data-active-stream='true']")
              ? "true"
              : "false",
            csrfmiddlewaretoken: csrf,
          }),
          credentials: "same-origin",
        });
        if (!response.ok) {
          sessionStorage.removeItem(draftKey);
          return;
        }
        const responseState = await response.json().catch(() => ({}));
        const label = language === "es-419"
          ? gettext("Español (Latinoamérica)")
          : gettext("English");
        trigger.setAttribute("aria-label", gettext("Interface language") + ": " + label);
        closeAndRestoreFocus();
        sessionStorage.setItem("interfaceLanguageRestoreFocus", "1");
        if (responseState.active_response) {
          sessionStorage.setItem(pendingLanguageKey, language);
          return;
        }
        reloadAfterPreference();
      });
    });
  });
  window.addEventListener("chat:stream-ended", () => {
    if (sessionStorage.getItem(pendingLanguageKey)) {
      sessionStorage.removeItem(pendingLanguageKey);
      reloadAfterPreference();
    }
  });
  if (sessionStorage.getItem("interfaceLanguageRestoreFocus") === "1") {
    sessionStorage.removeItem("interfaceLanguageRestoreFocus");
    window.requestAnimationFrame(() => {
      document.querySelector("[data-interface-language] summary")?.focus();
    });
  }
})();
