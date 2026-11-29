document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("form[data-warn-unsaved]").forEach((form) => {
    let dirty = false;
    let submitted = false;
    form.addEventListener("input", () => { dirty = true; });
    form.addEventListener("change", () => { dirty = true; });
    form.addEventListener("submit", () => { submitted = true; dirty = false; });
    window.addEventListener("beforeunload", (event) => {
      if (!dirty || submitted) return;
      event.preventDefault();
      event.returnValue = "";
    });
  });
});
