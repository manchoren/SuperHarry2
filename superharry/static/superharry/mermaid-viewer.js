(function () {
  "use strict";

  function gettext(text) {
    return window.django?.gettext ? window.django.gettext(text) : text;
  }

  function iconButton(label, className) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className || "sh-button sh-button-secondary";
    button.textContent = label;
    button.setAttribute("aria-label", label);
    return button;
  }

  class MermaidDiagramViewer {
    constructor(element) {
      this.element = element;
      this.source = element.dataset.mermaidSource || "";
      this.scale = 1;
      this.panX = 0;
      this.panY = 0;
      this.opener = null;
    }

    setup() {
      if (this.element.dataset.viewerReady === "true") return;
      this.element.dataset.viewerReady = "true";

      const toolbar = document.createElement("div");
      toolbar.className = "mermaid-diagram-toolbar";
      const expand = iconButton(gettext("Expand diagram"), "sh-button sh-button-quiet");
      expand.classList.add("mermaid-expand");
      toolbar.append(expand);
      this.element.append(toolbar);
      expand.addEventListener("click", () => this.open(expand));
    }

    open(opener) {
      this.opener = opener;
      const dialog = document.createElement("dialog");
      dialog.className = "mermaid-viewer";
      dialog.setAttribute("aria-label", gettext("Diagram viewer"));
      dialog.setAttribute("role", "dialog");

      const header = document.createElement("header");
      header.className = "mermaid-viewer-header";
      const title = document.createElement("h2");
      title.textContent = gettext("Diagram viewer");
      const close = iconButton(gettext("Close viewer"), "sh-button sh-button-quiet");
      close.classList.add("mermaid-close");
      header.append(title, close);

      const controls = document.createElement("div");
      controls.className = "mermaid-viewer-controls";
      const zoomIn = iconButton(gettext("Zoom in"), "sh-button sh-button-secondary");
      const zoomOut = iconButton(gettext("Zoom out"), "sh-button sh-button-secondary");
      const reset = iconButton(gettext("Reset view"), "sh-button sh-button-secondary");
      const sourceToggle = iconButton(gettext("Show source"), "sh-button sh-button-secondary");
      const copy = iconButton(gettext("Copy source"), "sh-button sh-button-secondary");
      controls.append(zoomIn, zoomOut, reset, sourceToggle, copy);

      const viewport = document.createElement("div");
      viewport.className = "mermaid-viewer-viewport";
      viewport.tabIndex = 0;
      viewport.setAttribute("role", "region");
      viewport.setAttribute("aria-label", gettext("Diagram canvas"));
      const content = document.createElement("div");
      content.className = "mermaid-viewer-content";
      const svg = this.element.querySelector("svg")?.cloneNode(true);
      if (svg) content.append(svg);
      else content.textContent = gettext("Diagram unavailable");
      viewport.append(content);

      const source = document.createElement("textarea");
      source.className = "mermaid-viewer-source";
      source.value = this.source;
      source.readOnly = true;
      source.setAttribute("aria-label", gettext("Mermaid source"));
      source.hidden = true;

      const feedback = document.createElement("p");
      feedback.className = "mermaid-viewer-feedback";
      feedback.setAttribute("role", "status");
      feedback.setAttribute("aria-live", "polite");

      dialog.append(header, controls, viewport, source, feedback);
      document.body.append(dialog);
      this.dialog = dialog;
      this.scale = 1;
      this.panX = 0;
      this.panY = 0;
      this.applyTransform(content);

      const closeViewer = () => {
        if (dialog.open) dialog.close();
        dialog.remove();
        this.opener?.focus();
      };
      close.addEventListener("click", closeViewer);
      dialog.addEventListener("cancel", (event) => {
        event.preventEventDefault?.();
        event.preventDefault();
        closeViewer();
      });
      dialog.addEventListener("close", () => {
        dialog.remove();
        this.opener?.focus();
      });

      zoomIn.addEventListener("click", () => {
        this.scale = Math.min(6, this.scale * 1.25);
        this.applyTransform(content);
      });
      zoomOut.addEventListener("click", () => {
        this.scale = Math.max(0.25, this.scale / 1.25);
        this.applyTransform(content);
      });
      reset.addEventListener("click", () => {
        this.scale = 1;
        this.panX = 0;
        this.panY = 0;
        this.applyTransform(content);
        viewport.focus();
      });

      sourceToggle.addEventListener("click", () => {
        const showingSource = !source.hidden;
        if (showingSource) {
          source.hidden = true;
          viewport.hidden = false;
          sourceToggle.textContent = gettext("Show source");
          sourceToggle.setAttribute("aria-label", gettext("Show source"));
        } else {
          viewport.hidden = true;
          source.hidden = false;
          sourceToggle.textContent = gettext("Show diagram");
          sourceToggle.setAttribute("aria-label", gettext("Show diagram"));
          source.focus();
          source.select();
        }
      });

      copy.addEventListener("click", async () => {
        let copied = false;
        try {
          if (!navigator.clipboard?.writeText) throw new Error("Clipboard unavailable");
          await navigator.clipboard.writeText(this.source);
          copied = true;
        } catch (_) {
          const temporary = document.createElement("textarea");
          temporary.value = this.source;
          temporary.style.position = "fixed";
          temporary.style.opacity = "0";
          document.body.append(temporary);
          temporary.select();
          try {
            copied = document.execCommand("copy") === true;
          } catch (_) {
            copied = false;
          } finally {
            temporary.remove();
          }
        }
        feedback.textContent = copied
          ? gettext("Source copied")
          : gettext("Copy failed");
      });

      let dragging = false;
      let lastX = 0;
      let lastY = 0;
      viewport.addEventListener("pointerdown", (event) => {
        dragging = true;
        lastX = event.clientX;
        lastY = event.clientY;
        viewport.setPointerCapture(event.pointerId);
      });
      viewport.addEventListener("pointermove", (event) => {
        if (!dragging) return;
        this.panX += event.clientX - lastX;
        this.panY += event.clientY - lastY;
        lastX = event.clientX;
        lastY = event.clientY;
        this.applyTransform(content);
      });
      viewport.addEventListener("pointerup", (event) => {
        dragging = false;
        viewport.releasePointerCapture(event.pointerId);
      });
      viewport.addEventListener("keydown", (event) => {
        const step = event.shiftKey ? 40 : 20;
        if (event.key === "+" || event.key === "=") {
          event.preventDefault();
          this.scale = Math.min(6, this.scale * 1.25);
        } else if (event.key === "-") {
          event.preventDefault();
          this.scale = Math.max(0.25, this.scale / 1.25);
        } else if (event.key === "ArrowLeft") {
          event.preventDefault();
          this.panX -= step;
        } else if (event.key === "ArrowRight") {
          event.preventDefault();
          this.panX += step;
        } else if (event.key === "ArrowUp") {
          event.preventDefault();
          this.panY -= step;
        } else if (event.key === "ArrowDown") {
          event.preventDefault();
          this.panY += step;
        } else if (event.key === "0") {
          event.preventDefault();
          this.scale = 1;
          this.panX = 0;
          this.panY = 0;
        } else {
          return;
        }
        this.applyTransform(content);
      });

      dialog.showModal();
      close.focus();
    }

    applyTransform(content) {
      content.style.transform = `translate(${this.panX}px, ${this.panY}px) scale(${this.scale})`;
    }

    static setup(root) {
      const scope = root || document;
      if (scope instanceof Element && scope.matches("[data-mermaid-source]")) {
        new MermaidDiagramViewer(scope).setup();
      }
      scope.querySelectorAll("[data-mermaid-source]").forEach((element) => {
        new MermaidDiagramViewer(element).setup();
      });
    }
  }

  window.MermaidDiagramViewer = MermaidDiagramViewer;
  MermaidDiagramViewer.setup(document);
  new MutationObserver((records) => {
    for (const record of records) {
      record.addedNodes.forEach((node) => {
        if (!(node instanceof Element)) return;
        MermaidDiagramViewer.setup(node);
      });
    }
  }).observe(document.documentElement, {childList: true, subtree: true});
})();
