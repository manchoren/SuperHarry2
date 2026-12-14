import * as pdfjs from "./vendor/pdf.min.mjs";

pdfjs.GlobalWorkerOptions.workerSrc = new URL("./vendor/pdf.worker.min.mjs", import.meta.url).href;
const gettext = window.django && window.django.gettext
  ? window.django.gettext
  : (text) => text;
const panel = document.querySelector("#file-preview");
const title = document.querySelector("#preview-name");
const status = document.querySelector("#preview-status");
const image = document.querySelector("#preview-image");
const canvas = document.querySelector("#preview-pdf");
const pages = document.querySelector("#preview-pages");
const pageNumber = document.querySelector("#preview-page-number");
const download = document.querySelector("#preview-download");
const previous = document.querySelector("#preview-prev");
const next = document.querySelector("#preview-next");
let pdf = null;
let loadingTask = null;
let currentPage = 1;
let objectUrl = null;
let generation = 0;
let previewOpener = null;

function reset() {
  generation++;
  if (objectUrl) URL.revokeObjectURL(objectUrl);
  objectUrl = null;
  if (loadingTask) loadingTask.destroy();
  loadingTask = null;
  pdf = null;
  image.hidden = true;
  canvas.hidden = true;
  pages.hidden = true;
  download.hidden = true;
  status.textContent = "";
}

async function renderPage() {
  const document = pdf;
  previous.disabled = true;
  next.disabled = true;
  try {
    const page = await document.getPage(currentPage);
    if (document !== pdf) return;
    const viewport = page.getViewport({scale: 1});
    const scale = Math.min(1.5, 800 / viewport.width, 1200 / viewport.height);
    const scaled = page.getViewport({scale});
    canvas.width = Math.ceil(scaled.width);
    canvas.height = Math.ceil(scaled.height);
    await page.render({canvas, canvasContext: canvas.getContext("2d"), viewport: scaled}).promise;
    if (document === pdf) pageNumber.textContent = `Page ${currentPage} of ${document.numPages}`;
  } finally {
    if (document === pdf) {
      previous.disabled = currentPage <= 1;
      next.disabled = currentPage >= document.numPages;
    }
  }
}

async function showFile(name, file, url = null) {
  previewOpener = document.activeElement;
  reset();
  const request = generation;
  panel.hidden = false;
  title.textContent = name;
  status.textContent = gettext("Loading preview…");
  if (url) {
    download.href = url;
    download.hidden = false;
  }
  try {
    if (!file && url) {
      const response = await fetch(url);
      if (!response.ok) throw new Error("File is unavailable.");
      file = await response.blob();
    }
    if (request !== generation) return;
    if (/\.pdf$/i.test(name)) {
      const task = pdfjs.getDocument({data: await file.arrayBuffer(), isEvalSupported: false});
      loadingTask = task;
      const loaded = await task.promise;
      if (request !== generation) { await task.destroy(); return; }
      pdf = loaded;
      currentPage = 1;
      canvas.hidden = false;
      pages.hidden = false;
      await renderPage();
      status.textContent = "";
    } else if (/\.(png|jpe?g)$/i.test(name)) {
      objectUrl = URL.createObjectURL(new Blob([file], {type: /\.png$/i.test(name) ? "image/png" : "image/jpeg"}));
      image.src = objectUrl;
      image.alt = `Preview of ${name}`;
      image.hidden = false;
      status.textContent = "";
    } else {
      status.textContent = gettext("Preview is not available for this file.");
    }
  } catch {
    if (request === generation) status.textContent = gettext("Preview is unavailable for this file.");
  }
}

window.previewChatFile = (name, url) => showFile(name, null, url);
document.querySelector("#preview-close").addEventListener("click", () => {
  reset();
  panel.hidden = true;
  if (previewOpener instanceof HTMLElement) previewOpener.focus();
  previewOpener = null;
});
previous.addEventListener("click", () => { if (pdf && currentPage > 1) { currentPage--; renderPage().catch(() => { status.textContent = gettext("Preview is unavailable for this file."); }); } });
next.addEventListener("click", () => { if (pdf && currentPage < pdf.numPages) { currentPage++; renderPage().catch(() => { status.textContent = gettext("Preview is unavailable for this file."); }); } });
document.addEventListener("click", (event) => {
  const button = event.target.closest(".preview-file");
  if (button) showFile(button.dataset.name, null, button.dataset.url);
});

const attachmentUrls = [];
document.querySelectorAll(".chat-attachment-image[data-source], .chat-attachment-video[data-source]").forEach(async (media) => {
  try {
    const response = await fetch(media.dataset.source);
    if (!response.ok) throw new Error("Attachment is unavailable.");
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    attachmentUrls.push(url);
    if (media instanceof HTMLImageElement) {
      media.src = url;
    } else {
      media.src = URL.createObjectURL(new Blob([blob], {type: media.dataset.mediaType}));
      attachmentUrls.push(media.src);
    }
  } catch {
    media.removeAttribute("data-source");
    media.setAttribute("aria-label", `${media.getAttribute("aria-label") || media.alt}. Preview unavailable`);
  }
});
window.addEventListener("pagehide", () => attachmentUrls.forEach((url) => URL.revokeObjectURL(url)), {once: true});

if (window.FilePond && FilePond.supported()) {
  const attachmentPicker = document.querySelector("#attachment")?.closest("details");
  const freshAttachmentSubmissionId = () => {
    const field = document.querySelector('#composer input[name="submission_id"]');
    if (!field) return;
    field.value = window.crypto?.randomUUID ? window.crypto.randomUUID() : [
      "10000000-1000-4000-8000",
      Date.now().toString(16),
    ].join("-");
  };
  window.chatFilePond = FilePond.create(document.querySelector("#attachment"), {
    allowMultiple: true,
    allowProcess: false,
    labelIdle: 'Drop files here or <span class="filepond--label-action">browse</span>',
  });
  window.chatFilePond.on("addfile", (error, item) => {
    if (error) return;
    freshAttachmentSubmissionId();
    if (attachmentPicker) attachmentPicker.open = false;
    showFile(item.filename, item.file);
  });
  window.chatFilePond.on("removefile", () => {
    freshAttachmentSubmissionId();
  });
}
