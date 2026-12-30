const composer = document.querySelector("#composer");
const gettext = window.django && window.django.gettext
  ? window.django.gettext
  : (text) => text;
const ngettext = window.django && window.django.ngettext
  ? window.django.ngettext
  : (singular, plural, count) => count === 1 ? singular : plural;
const interpolate = window.django && window.django.interpolate
  ? (text, values) => window.django.interpolate(text, values, true)
  : (text, values) => text.replace(/%\(\w+\)s/g, (match) => values[match.slice(2, -2)]);
const input = document.querySelector("#message");
const statusMessage = document.querySelector("#chat-status");
const messages = document.querySelector("#messages");
const endActiveChatStream = () => {
  document.querySelector("#composer")?.removeAttribute("data-active-stream");
  window.dispatchEvent(new Event("chat:stream-ended"));
};
const skillMenuSearch = document.querySelector("#skill-menu-search");
const conversationModel = document.querySelector(".model-choice-list");
const selectedModelLabel = document.querySelector("#selected-model-label");
const reasoningControl = document.querySelector("#reasoning-effort");
const reasoningLabel = document.querySelector("#reasoning-label");
const compactContext = document.querySelector("#compact-context");
const contextCapacity = document.querySelector("#context-capacity");
const modelPicker = conversationModel?.closest(".model-controls");
const modelPickerSearch = document.querySelector("#model-picker-search");
const modelPickerRows = Array.from(conversationModel?.querySelectorAll(".model-choice") || []);
const reorderModelChoices = () => {
  modelPickerRows.sort((left, right) => {
    const favoriteDifference = Number(right.dataset.favorite === "true") - Number(left.dataset.favorite === "true");
    return favoriteDifference || left.dataset.model.localeCompare(right.dataset.model);
  });
  modelPickerRows.forEach((row) => conversationModel.append(row));
};

const contextPie = compactContext?.querySelector(".context-pie");
const contextAmount = document.querySelector("#context-amount");
let compactionEligible = compactContext?.getAttribute("aria-disabled") === "false";
let compacting = false;

function updateCompactionAvailability() {
  compactContext.setAttribute("aria-disabled", String(!compactionEligible || compacting));
}

function updateContextControls(state) {
  if (!contextCapacity || !compactContext) return;
  const limit = Number(state?.context_limit);
  const estimate = Number(state?.context_estimate || 0);
  const reservation = Number(state?.response_reservation_tokens || 0);
  if (limit > 0) {
    contextPie.style.setProperty("--context-used", `${state?.context_used_percent ?? 0}%`);
    contextCapacity.textContent = interpolate(gettext("Approximate context: %(used)s used, %(reserved)s reserved, %(capacity)s capacity"), {used: estimate, reserved: reservation, capacity: limit});
    contextAmount.textContent = `≈${estimate} / ${limit}`;
  } else {
    contextPie.style.removeProperty("--context-used");
    contextCapacity.textContent = gettext("Context capacity unknown");
    contextAmount.textContent = gettext("Context unknown");
  }
  compactionEligible = Boolean(state?.compact_eligible);
  updateCompactionAvailability();
}

async function refreshContextControls() {
  const url = contextCapacity?.dataset.contextUrl;
  if (!url) return;
  const response = await fetch(url, {cache: "no-store"});
  if (!response.ok) return;
  updateContextControls(await response.json());
}

document.querySelectorAll(".model-favorite").forEach((button) => button.addEventListener("click", async () => {
  const token = document.querySelector('#composer input[name="csrfmiddlewaretoken"]')?.value || "";
  const body = new FormData(); body.set("model", button.dataset.model); body.set("csrfmiddlewaretoken", token);
  const response = await fetch(button.dataset.endpoint, {method: "POST", body});
  if (!response.ok) { if (statusMessage) statusMessage.textContent = (await response.json().catch(() => ({}))).error || gettext("Favorite could not be updated."); return; }
  const result = await response.json();
  button.setAttribute("aria-pressed", String(result.favorite));
  const favoriteLabel = result.favorite
    ? interpolate(gettext("Remove %(model)s from favorites"), {model: button.dataset.model})
    : interpolate(gettext("Add %(model)s to favorites"), {model: button.dataset.model});
  button.setAttribute("aria-label", favoriteLabel);
  const row = button.closest(".model-choice");
  if (row) row.dataset.favorite = String(result.favorite);
  reorderModelChoices();
}));

const composerPopovers = Array.from(composer?.querySelectorAll("details.composer-popover") || []);
function closeComposerPopovers(except = null) {
  composerPopovers.forEach((popover) => {
    if (popover !== except) popover.open = false;
  });
}
document.querySelector("#close-chat-skills")?.addEventListener("click", (event) => {
  const popover = event.currentTarget.closest("details");
  popover.open = false;
  popover.querySelector("summary").focus({preventScroll: true});
});
composerPopovers.forEach((popover) => {
  popover.addEventListener("toggle", () => {
    if (popover.open) closeComposerPopovers(popover);
    if (popover === modelPicker && popover.open) {
      requestAnimationFrame(() => modelPickerSearch?.focus());
    }
  });
  popover.addEventListener("change", (event) => {
    if (event.target.matches("#attachment")) popover.open = false;
  });
});
document.addEventListener("click", (event) => {
  if (!composerPopovers.some((popover) => popover.open && popover.contains(event.target))) {
    closeComposerPopovers();
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !composerPopovers.some((popover) => popover.open)) return;
  const openPopover = composerPopovers.find((popover) => popover.open);
  event.preventDefault();
  event.stopPropagation();
  closeComposerPopovers();
  openPopover?.querySelector("summary")?.focus({preventScroll: true});
}, true);

if (modelPickerSearch && conversationModel) {
  const filterModels = () => {
    const query = modelPickerSearch.value.trim().toLocaleLowerCase();
    modelPickerRows.forEach((row) => {
      const match = `${row.dataset.model} ${row.dataset.label}`.toLocaleLowerCase().includes(query);
      row.hidden = !match;
    });
  };
  modelPickerSearch.addEventListener("input", filterModels);
}

compactContext?.addEventListener("click", async () => {
  const endpoint = compactContext.dataset.endpoint;
  if (!endpoint || !compactionEligible || compacting) return;
  compacting = true;
  updateCompactionAvailability();
  statusMessage.textContent = gettext("Compacting conversation context…");
  try {
    const form = new FormData();
    form.set("csrfmiddlewaretoken", document.querySelector('#composer input[name="csrfmiddlewaretoken"]')?.value || "");
    const response = await fetch(endpoint, {method: "POST", body: form});
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.error || gettext("The conversation could not be compacted."));
    statusMessage.textContent = result.message;
    if (result.context) updateContextControls(result.context);
    if (result.compacted) {
      const history = document.querySelector("#conversation-events") || (() => {
        const section = document.createElement("section");
        section.id = "conversation-events";
        section.setAttribute("aria-label", gettext("Conversation events"));
        document.querySelector("#composer")?.after(section);
        return section;
      })();

      function rerenderMermaidForTheme() {
        document.querySelectorAll("[data-assistant-source]").forEach((container) => {
          const source = container.dataset.assistantSourceValue;
          if (source != null) void renderMermaidBlocks(container, source);
        });
      }

      const mermaidThemeObserver = new MutationObserver((mutations) => {
        if (mutations.some((mutation) => mutation.attributeName === "data-theme" || mutation.attributeName === "class")) {
          rerenderMermaidForTheme();
        }
      });

      if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", () => {
          document.querySelectorAll("[data-assistant-source]").forEach((container) => {
            void renderMermaidBlocks(container);
          });
          mermaidThemeObserver.observe(document.documentElement, {attributes: true});
          mermaidThemeObserver.observe(document.body, {attributes: true});
        }, {once: true});
      } else {
        document.querySelectorAll("[data-assistant-source]").forEach((container) => {
          void renderMermaidBlocks(container);
        });
        mermaidThemeObserver.observe(document.documentElement, {attributes: true});
        mermaidThemeObserver.observe(document.body, {attributes: true});
      }
      const notice = document.createElement("p");
      notice.textContent = gettext("Conversation context compacted manually.");
      history.append(notice);
    }
  } catch (error) {
    statusMessage.textContent = error.message;
  } finally {
    compacting = false;
    updateCompactionAvailability();
  }
});

function showEffort(effort) {
  const loops = effort.startsWith("loop");
  const title = document.querySelector("#effort-title");
  if (title) title.textContent = loops ? "Loops" : gettext("Reasoning");
  const text = loops ? effort.slice(4) : effort === "none" ? gettext("Off") : effort[0].toUpperCase() + effort.slice(1);
  if (reasoningLabel) reasoningLabel.textContent = text;
  reasoningControl.setAttribute("aria-valuetext", text);
}

function applyReasoningOptions(option, requested = "none") {
  if (!reasoningControl) return "none";
  const efforts = (option?.dataset.efforts || "").split(",").filter(Boolean);
  const choices = ["none", ...efforts];
  const loops = efforts[0]?.startsWith("loop");
  reasoningControl.min = loops ? "1" : "0";
  reasoningControl.dataset.choices = choices.join(",");
  reasoningControl.max = String(efforts.length);
  reasoningControl.closest("label")?.toggleAttribute("hidden", efforts.length === 0);
  const effort = efforts.includes(requested) ? requested : loops ? option.dataset.loopDefault : "none";
  reasoningControl.value = String(Math.max(0, choices.indexOf(effort)));
  showEffort(effort);
  return effort;
}

reasoningControl?.addEventListener("input", () => {
  const choices = reasoningControl.dataset.choices.split(",");
  const effort = choices[Number(reasoningControl.value)] || "none";
  showEffort(effort);
});

function updateRemoteFullImageEligibility(selectedModel) {
  const control = document.querySelector("#remote-pixel-inspection");
  if (!(control instanceof HTMLInputElement)) return;
  const row = selectedModel?.closest(".model-choice");
  const policyAvailable = control.dataset.policyAvailable === "true";
  const nativeVision = row?.dataset.nativeVision === "true";
  control.disabled = !policyAvailable || nativeVision;
  if (control.disabled) control.checked = false;
}

const initialRemoteModel = conversationModel?.querySelector('input[name="model"]:checked');
if (initialRemoteModel) updateRemoteFullImageEligibility(initialRemoteModel);

reasoningControl?.addEventListener("change", async () => {
  if (!reasoningControl.dataset.endpoint) return;
  const effort = reasoningControl.dataset.choices.split(",")[Number(reasoningControl.value)] || "none";
  const form = new FormData();
  form.set("reasoning_effort", effort);
  form.set("csrfmiddlewaretoken", document.querySelector('#composer input[name="csrfmiddlewaretoken"]')?.value || "");
  const response = await fetch(reasoningControl.dataset.endpoint, {method: "POST", body: form});
  if (!response.ok) {
    if (statusMessage) statusMessage.textContent = (await response.json().catch(() => ({}))).error || gettext("The reasoning setting could not be saved.");
    window.location.reload();
  }
});

conversationModel?.addEventListener("change", async (changeEvent) => {
  if (!changeEvent.target.matches('input[name="model"]')) return;
  const selectedModel = changeEvent.target;
  conversationModel.closest("details")?.removeAttribute("open");
  const previous = conversationModel.dataset.selection || selectedModel.value;
  const previousOption = conversationModel.querySelector(`input[value="${CSS.escape(previous || "")}"]`);
  if (!conversationModel.dataset.endpoint) {
    conversationModel.dataset.selection = selectedModel.value;
    if (selectedModelLabel) selectedModelLabel.textContent = selectedModel.parentElement.textContent.trim() || gettext("Model");
    applyReasoningOptions(selectedModel);
    updateRemoteFullImageEligibility(selectedModel);
    const row = selectedModel.closest(".model-choice");
    const limit = Number(row?.dataset.contextLimit || 0);
    updateContextControls({context_limit: limit, context_estimate: 0, response_reservation_tokens: 0, context_used_percent: null, compact_eligible: false});
    return;
  }
  if (!window.confirm(gettext("Changing the model can affect conversation coherence. Change it?"))) {
    selectedModel.checked = false; previousOption.checked = true;
    if (selectedModelLabel) selectedModelLabel.textContent = previousOption?.textContent.trim() || gettext("Model");
    return;
  }
  const previousEffort = reasoningControl?.dataset.choices.split(",")[Number(reasoningControl.value)] || "none";
  const selectedEffort = applyReasoningOptions(selectedModel, previousEffort);
  const oldEfforts = previousOption.dataset.efforts;
  const form = new FormData();
  form.set("model", selectedModel.value);
  form.set("confirmed", "1");
  form.set("reasoning_effort", selectedEffort);
  form.set("csrfmiddlewaretoken", document.querySelector('#composer input[name="csrfmiddlewaretoken"]')?.value || "");
  const response = await fetch(conversationModel.dataset.endpoint, {method: "POST", body: form});
  if (!response.ok) {
    selectedModel.checked = false; previousOption.checked = true;
    previousOption.dataset.efforts = oldEfforts;
    if (selectedModelLabel) selectedModelLabel.textContent = previousOption?.textContent.trim() || gettext("Model");
    applyReasoningOptions(previousOption, previousEffort);
    if (statusMessage) statusMessage.textContent = (await response.json()).error || gettext("The model could not be changed.");
    return;
  }
  const result = await response.json().catch(() => ({}));
  conversationModel.dataset.selection = selectedModel.value;
  updateRemoteFullImageEligibility(selectedModel);
  if (selectedModelLabel) selectedModelLabel.textContent = selectedModel.parentElement.textContent.trim() || gettext("Model");
  if (result.context) updateContextControls(result.context);
  if (reasoningControl) {
    selectedModel.dataset.efforts = (result.efforts || []).join(",");
    applyReasoningOptions(selectedModel, result.reasoning_effort || "none");
  }
  const previousChoice = previousOption?.closest(".model-choice");
  if (previousChoice?.dataset.catalogDisabled === "true") {
    previousChoice.remove();
  }
  const events = document.querySelector("#conversation-events") || (() => {
    const section = document.createElement("section");
    section.id = "conversation-events";
    section.setAttribute("aria-label", gettext("Conversation events"));
    document.querySelector("#composer")?.after(section);
    return section;
  })();
  const event = document.createElement("p");
  event.textContent = interpolate(gettext("Model changed to %(model)s."), {model: selectedModel.parentElement.textContent.trim()});
  events.append(event);
});
function insertSkillMenuMention() {
  if (!skillMenuSearch || !input) return false;
  const name = skillMenuSearch.value.trim().replace(/^\//, "");
  const names = Array.from(document.querySelectorAll("#available-skills option"), option => option.value);
  if (!name || !names.some(available => available.toLowerCase() === name.toLowerCase())) return false;
  const mention = `/${name} `;
  const start = input.selectionStart;
  const end = input.selectionEnd;
  input.setRangeText(mention, start, end, "end");
  input.dispatchEvent(new Event("input", {bubbles: true}));
  input.focus();
  skillMenuSearch.value = "";
  skillMenuSearch.closest("details")?.removeAttribute("open");
  return true;
}

skillMenuSearch?.addEventListener("change", insertSkillMenuMention);
skillMenuSearch?.addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault();
  insertSkillMenuMention();
});

const highlights = document.querySelector("#message-highlights");
const skillSuggestions = document.querySelector("#skill-suggestions");
const skillSuggestionStatus = document.querySelector("#skill-suggestion-status");
const availableSkillOptions = Array.from(document.querySelectorAll("#available-skills option"), (option) => ({
  name: option.value,
  purpose: option.getAttribute("label") || option.textContent,
}));
const availableSkillNames = new Set(availableSkillOptions.map((item) => item.name.toLowerCase()));
let suggestionItems = [];
let activeSuggestion = -1;
let mentionStart = -1;

function updateHighlights() {
  if (!input || !highlights) return;
  const value = input.value;
  highlights.hidden = value.length === 0;
  const fragment = document.createDocumentFragment();
  const pattern = /\/([A-Za-z0-9](?:[A-Za-z0-9-]{0,46}[A-Za-z0-9])?)(?![A-Za-z0-9_/-])/g;
  let cursor = 0;
  for (const match of value.matchAll(pattern)) {
    const start = match.index;
    const end = start + match[0].length;
    const previous = value[start - 1];
    const isMention = !previous || !/[\w/]/.test(previous);
    fragment.append(document.createTextNode(value.slice(cursor, start)));
    if (isMention) {
      const marker = document.createElement("mark");
      const available = availableSkillNames.has(match[1].toLowerCase());
      marker.className = available ? "skill-mention" : "skill-mention is-unavailable";
      marker.textContent = match[0];
      fragment.append(marker);
    } else {
      fragment.append(document.createTextNode(match[0]));
    }
    cursor = end;
  }
  fragment.append(document.createTextNode(value.slice(cursor)));
  highlights.replaceChildren(fragment);
  highlights.scrollTop = input.scrollTop;
  highlights.scrollLeft = input.scrollLeft;
}

function closeSkillSuggestions() {
  if (!skillSuggestions) return;
  skillSuggestions.hidden = true;
  skillSuggestions.replaceChildren();
  suggestionItems = [];
  activeSuggestion = -1;
  mentionStart = -1;
  if (skillSuggestionStatus) skillSuggestionStatus.textContent = "";
  input?.removeAttribute("aria-activedescendant");
}

function selectSkillSuggestion(name) {
  if (!input || mentionStart < 0) return;
  input.setRangeText(`/${name} `, mentionStart, input.selectionStart, "end");
  input.dispatchEvent(new Event("input", {bubbles: true}));
  closeSkillSuggestions();
  input.focus();
}

function updateSkillSuggestions() {
  if (!input || !skillSuggestions || input.readOnly) return closeSkillSuggestions();
  const caret = input.selectionStart;
  const beforeCaret = input.value.slice(0, caret);
  const queryMatch = beforeCaret.match(/(?:^|[^\w/])\/([A-Za-z0-9-]*)$/);
  if (!queryMatch) return closeSkillSuggestions();
  const query = queryMatch[1].toLowerCase();
  mentionStart = caret - query.length - 1;
  suggestionItems = availableSkillOptions
    .filter((item) => item.name.toLowerCase().startsWith(query))
    .slice(0, 8);
  activeSuggestion = -1;
  skillSuggestions.replaceChildren();
  suggestionItems.forEach((item, index) => {
    const option = document.createElement("button");
    option.type = "button";
    option.id = `skill-suggestion-${index}`;
    option.className = "skill-suggestion";
    option.setAttribute("role", "option");
    option.setAttribute("aria-selected", "false");
    option.textContent = `/${item.name}${item.purpose ? ` - ${item.purpose}` : ""}`;
    option.addEventListener("mousedown", (event) => event.preventDefault());
    option.addEventListener("click", () => selectSkillSuggestion(item.name));
    skillSuggestions.append(option);
  });
  skillSuggestions.hidden = suggestionItems.length === 0;
  if (skillSuggestionStatus) {
    skillSuggestionStatus.textContent = suggestionItems.length
      ? `${suggestionItems.length} skill suggestions available.`
      : "No skill suggestions available.";
  }
  input.removeAttribute("aria-activedescendant");
}

function setActiveSuggestion(index) {
  if (!suggestionItems.length) return;
  activeSuggestion = (index + suggestionItems.length) % suggestionItems.length;
  skillSuggestions.querySelectorAll('[role="option"]').forEach((option, optionIndex) => {
    const active = optionIndex === activeSuggestion;
    option.setAttribute("aria-selected", String(active));
    if (active) {
      input.setAttribute("aria-activedescendant", option.id);
      option.scrollIntoView({block: "nearest"});
    }
  });
}

if (input && highlights && skillSuggestions) {
  input.addEventListener("input", () => {
    updateHighlights();
    updateSkillSuggestions();
  });
  input.addEventListener("click", updateSkillSuggestions);
  input.addEventListener("keyup", (event) => {
    if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) updateSkillSuggestions();
  });
  input.addEventListener("scroll", updateHighlights);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && (skillSuggestions.hidden || suggestionItems.length === 0)) {
      event.preventDefault();
      composer?.requestSubmit();
      return;
    }
    if (event.key === "Enter" && event.shiftKey && !skillSuggestions.hidden) closeSkillSuggestions();
    if (skillSuggestions.hidden) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActiveSuggestion(activeSuggestion + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveSuggestion(activeSuggestion < 0 ? suggestionItems.length - 1 : activeSuggestion - 1);
    } else if (event.key === "Enter" && suggestionItems.length) {
      event.preventDefault();
      selectSkillSuggestion(suggestionItems[activeSuggestion < 0 ? 0 : activeSuggestion].name);
    } else if (event.key === "Escape") {
      event.preventDefault();
      closeSkillSuggestions();
    }
  });
  updateHighlights();
}

const MAX_MERMAID_SOURCE_LENGTH = 50000;
const MAX_MERMAID_SOURCE_LINES = 500;
const MAX_MERMAID_COMPLEXITY = 300;

function mermaidTheme() {
  const root = document.documentElement;
  const theme = root.dataset.theme || root.dataset.shTheme || document.body?.dataset.theme || document.body?.dataset.shTheme || "";
  if (theme.includes("dark") || document.body?.classList.contains("theme-dark")) return "dark";
  return "default";
}

function mermaidSourceIsSafe(source) {
  if (!source || source.length > MAX_MERMAID_SOURCE_LENGTH) return false;
  if (source.split(/\r?\n/).length > MAX_MERMAID_SOURCE_LINES) return false;
  if (/https?:|\/\/|data:|javascript:/i.test(source)) return false;
  if (/^\s*click\b|^\s*link\b|<script|<iframe|<object|<embed|<foreignobject/i.test(source)) return false;
  const statements = source.split(/[\n;{}]/).filter(Boolean).length;
  if (statements > MAX_MERMAID_COMPLEXITY) return false;
  return true;
}

function sanitizeMermaidSvg(svg) {
  const documentFragment = new DOMParser().parseFromString(svg, "image/svg+xml");
  const root = documentFragment.documentElement;
  if (!root || root.nodeName.toLowerCase() === "parsererror" || root.nodeName.toLowerCase() !== "svg") return "";
  root.querySelectorAll("script,foreignObject,iframe,object,embed,a,image").forEach((element) => element.remove());
  root.querySelectorAll("*").forEach((element) => {
    Array.from(element.attributes).forEach((attribute) => {
      const name = attribute.name.toLowerCase();
      const value = attribute.value.trim();
      if (name.startsWith("on") || ((name === "href" || name.endsWith(":href")) && /^(?:https?:|javascript:|data:|\/\/)/i.test(value))) {
        element.removeAttribute(attribute.name);
      }
      if (name === "style" && /(?:https?:|javascript:|data:|\/\/|url\()/.test(value)) {
        element.removeAttribute(attribute.name);
      }
    });
  });
  return new XMLSerializer().serializeToString(root);
}

async function renderMermaidBlock(block, source) {
  block.replaceChildren();
  const wrapper = document.createElement("div");
  wrapper.className = "mermaid-diagram";
  wrapper.dataset.mermaidSource = source;
  block.append(wrapper);

  if (!mermaidSourceIsSafe(source)) {
    const pre = document.createElement("pre");
    pre.className = "mermaid-source";
    pre.textContent = `\`\`\`mermaid\n${source}\n\`\`\``;
    const error = document.createElement("small");
    error.className = "mermaid-render-error";
    error.setAttribute("role", "alert");
    error.textContent = gettext("Diagram was not rendered.");
    block.replaceChildren(pre, error);
    return;
  }

  if (!window.mermaid?.render) {
    const pre = document.createElement("pre");
    pre.className = "mermaid-source";
    pre.textContent = `\`\`\`mermaid\n${source}\n\`\`\``;
    block.replaceChildren(pre);
    return;
  }

  try {
    window.mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      suppressErrorRendering: true,
      theme: mermaidTheme(),
      flowchart: {htmlLabels: false},
    });
    const id = `mermaid-${Date.now()}-${Math.random().toString(36).replace(/[^a-z0-9]/g, "")}`;
    const result = await window.mermaid.render(id, source);
    const svg = sanitizeMermaidSvg(result.svg);
    if (!svg) throw new Error("Unsafe Mermaid SVG");
    wrapper.innerHTML = svg;
  } catch (_error) {
    const pre = document.createElement("pre");
    pre.className = "mermaid-source";
    pre.textContent = `\`\`\`mermaid\n${source}\n\`\`\``;
    const error = document.createElement("small");
    error.className = "mermaid-render-error";
    error.setAttribute("role", "alert");
    error.textContent = gettext("Diagram could not be rendered.");
    block.replaceChildren(pre, error);
  }
}

function appendAssistantText(container, text) {
  if (!text) return;
  container.append(document.createTextNode(text));
}

async function renderMermaidBlocks(container, sourceOverride = null) {
  if (!container) return;
  const source = sourceOverride ?? container.dataset.assistantSourceValue ?? container.textContent;
  container.dataset.assistantSourceValue = source;

  if (!source.includes("```")) {
    container.replaceChildren(document.createTextNode(source));
    return;
  }

  container.replaceChildren();
  let cursor = 0;
  const openingPattern = /^```[ \t]*mermaid[ \t]*\r?$/gm;
  let opening;
  while ((opening = openingPattern.exec(source))) {
    appendAssistantText(container, source.slice(cursor, opening.index));
    const contentStart = openingPattern.lastIndex;
    const closingPattern = /^```[ \t]*\r?$/gm;
    closingPattern.lastIndex = contentStart;
    const closing = closingPattern.exec(source);
    if (!closing) {
      const pre = document.createElement("pre");
      pre.className = "mermaid-source mermaid-source-incomplete";
      pre.dataset.mermaidIncomplete = "true";
      pre.textContent = source.slice(opening.index);
      container.append(pre);
      cursor = source.length;
      break;
    }

    const diagram = document.createElement("div");
    diagram.className = "mermaid-block";
    diagram.dataset.mermaidSource = source.slice(contentStart, closing.index).replace(/^\r?\n/, "").replace(/\r?\n$/, "");
    container.append(diagram);
    void renderMermaidBlock(diagram, diagram.dataset.mermaidSource);
    cursor = closingPattern.lastIndex;
  }
  if (cursor < source.length) appendAssistantText(container, source.slice(cursor));
}

function appendMessage(role, text, state = null) {
  const article = document.createElement("article");
  article.className = `sh-message${role === "You" ? " sh-message-user" : ""}`;
  if (state) article.dataset.state = state;
  const header = document.createElement("header");
  header.className = "message-header";
  const label = document.createElement("strong");
  label.className = "sh-message-label";
  label.textContent = role === "You" ? gettext("You") : role === "Assistant" ? gettext("Assistant") : role;
  header.append(label);
  if (role === "You") {
    const avatar = document.querySelector(".sidebar-footer .user-avatar");
    if (avatar) header.append(avatar.cloneNode(true));
  }
  article.append(header);
  let content;
  if (role === "Assistant") {
    const response = document.createElement("div");
    response.className = "assistant-response";
    response.dataset.view = "rendered";
    response.innerHTML = `
      <div class="assistant-response-controls" role="group" aria-label="${gettext("Assistant response view")}">
        <button type="button" class="sh-button sh-button-secondary assistant-view-button" data-view-action="rendered" aria-pressed="true">${gettext("Rendered")}</button>
        <button type="button" class="sh-button sh-button-secondary assistant-view-button" data-view-action="raw" aria-pressed="false">${gettext("Raw Markdown")}</button>
        <button type="button" class="sh-button sh-button-secondary" data-copy-response>${gettext("Copy response")}</button>
        <span class="assistant-copy-status" role="status" aria-live="polite"></span>
      </div>
    `;
    const source = document.createElement("pre");
    source.className = "assistant-response-source";
    source.hidden = true;
    source.textContent = text;
    response.append(source);
    content = document.createElement("p");
    content.className = "assistant-response-rendered";
    content.textContent = text;
    article.append(response, content);
    setupAssistantResponse(response);
  } else {
    content = document.createElement("p");
    content.textContent = text;
    article.append(content);
  }
  messages.append(article);
  if (role === "Assistant") void renderMermaidBlocks(content, text);
  return content;
}

function setupAssistantResponse(response) {
  if (!response || response.dataset.controlsReady) return;
  response.dataset.controlsReady = "true";
  const article = response.closest("article");
  const source = response.querySelector(".assistant-response-source");
  const sourceJson = response.querySelector("[data-assistant-response-source]");
  if (source && sourceJson) {
    try {
      const values = JSON.parse(sourceJson.textContent);
      if (Array.isArray(values) && typeof values[0] === "string") source.textContent = values[0];
    } catch {}
  }
  const renderedButtons = response.querySelectorAll("[data-view-action]");
  response.addEventListener("click", async (event) => {
    const viewButton = event.target.closest("[data-view-action]");
    if (viewButton) {
      const view = viewButton.dataset.viewAction;
      response.dataset.view = view;
      if (article) article.dataset.view = view;
      source.hidden = view !== "raw";
      for (const button of renderedButtons) {
        button.setAttribute("aria-pressed", button.dataset.viewAction === view ? "true" : "false");
      }
      return;
    }
    const copyButton = event.target.closest("[data-copy-response]");
    if (!copyButton) return;
    const status = response.querySelector(".assistant-copy-status");
    const text = source.textContent;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const temporary = document.createElement("textarea");
        temporary.value = text;
        temporary.setAttribute("readonly", "");
        temporary.style.position = "fixed";
        temporary.style.opacity = "0";
        document.body.append(temporary);
        temporary.select();
        if (!document.execCommand("copy")) throw new Error("Copy failed");
        temporary.remove();
      }
      status.textContent = gettext("Copied");
    } catch {
      status.textContent = gettext("Could not copy");
    }
  });
}

document.querySelectorAll(".assistant-response").forEach(setupAssistantResponse);

function ensureAssistantActivity(output) {
  const article = output.parentElement;
  if (!article) return null;
  let completed = null;
  if (output.hasChildNodes()) {
    completed = document.createElement("p");
    completed.className = "assistant-response-rendered";
    while (output.firstChild) completed.append(output.firstChild);
    article.insertBefore(completed, output);
  }
  const activity = document.createElement("div");
  activity.className = "assistant-activity sh-assistant-activity";
  activity.setAttribute("aria-label", gettext("Assistant attempt activity"));
  article.insertBefore(activity, output);
  return {element: activity, completed};
}

function updateLiveActivityRow(rows, row) {
  if (row.kind === "text") {
    if (rows.at(-1)?.kind !== "text") rows.push(row);
    return;
  }
  if (row.kind === "reasoning") {
    if (row.state === "running") {
      const existing = rows.findIndex(item => item.kind === "reasoning" && item.state === "running");
      if (existing >= 0) {
        rows[existing] = {
          ...rows[existing],
          segments: [...(rows[existing].segments || []), ...(row.segments || [])],
        };
      } else {
        rows.push({...row, segments: [...(row.segments || [])]});
      }
      return;
    }
    const existing = rows.findIndex(item => item.kind === "reasoning" && item.state === "running");
    if (existing >= 0) {
      rows[existing] = {
        ...row,
        segments: [...(rows[existing].segments || []), ...(row.segments || [])],
      };
      return;
    }
    rows.push({...row, segments: [...(row.segments || [])]});
    return;
  }
  if (["complete", "failed", "queued", "interrupted", "cancelled"].includes(row.state)) {
    const existing = rows.findIndex(item =>
      item.kind === row.kind &&
      item.label === row.label &&
      item.state === "running"
    );
    if (existing >= 0) {
      rows[existing] = row;
      return;
    }
  }
  rows.push(row);
}

function renderLiveActivity(activity, rows) {
  const openStates = new Map(
    Array.from(activity.querySelectorAll(":scope > details")).map(details => [details.dataset.activityKind, details.open])
  );
  activity.replaceChildren();
  let toolDetails = null;
  let toolActions = null;
  let toolActionRows = [];
  let noticeDetails = null;
  let noticeActions = null;
  let noticeRows = [];
  for (const [index, row] of rows.entries()) {
    if (row.kind === "tool") {
      if (!toolDetails) {
        toolActionRows = [];
        toolDetails = document.createElement("details");
        toolDetails.className = "assistant-activity-group";
        toolDetails.dataset.activityKind = `tools:${row.label}`;
        toolDetails.open = openStates.get(toolDetails.dataset.activityKind) || false;
        const summary = document.createElement("summary");
        const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        icon.setAttribute("class", "sh-icon");
        icon.setAttribute("aria-hidden", "true");
        const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
        use.setAttribute("href", "/static/superharry/vendor/fontawesome-icons.svg#puzzle-piece");
        icon.append(use);
        const count = document.createElement("span");
        count.className = "assistant-activity-count";
        summary.append(icon, count);
        toolDetails.append(summary);
        toolActions = document.createElement("ul");
        toolDetails.append(toolActions);
        activity.append(toolDetails);
      }
      const existing = toolActionRows.findIndex(item => item.label === row.label && item.state === "running");
      if (existing >= 0 && row.state !== "running") toolActionRows[existing] = row;
      else if (!toolActionRows.some(item => item === row)) toolActionRows.push(row);
      toolActions.replaceChildren();
      const toolCount = toolActionRows.length;
      const failedCount = toolActionRows.filter(item => item.state === "failed").length;
      const toolLabel = ngettext("%(count)s tool action", "%(count)s tool actions", toolCount);
      let summaryText = interpolate(toolLabel, {count: toolCount});
      if (toolCount === 1) {
        const action = toolActionRows[0];
        summaryText += ` · ${action.label}`;
        if (!failedCount) summaryText += ` · ${action.state}`;
      }
      if (failedCount) {
        const failedLabel = ngettext("%(count)s failed", "%(count)s failed", failedCount);
        summaryText += ` · ${interpolate(failedLabel, {count: failedCount})}`;
      }
      toolDetails.querySelector("summary .assistant-activity-count").textContent = summaryText;
      for (const action of toolActionRows) {
        const item = document.createElement("li");
        item.className = "assistant-activity-action";
        const heading = document.createElement("div");
        heading.className = "assistant-activity-action-heading";
        const label = document.createElement("span");
        label.textContent = action.label;
        const state = document.createElement("span");
        state.className = "assistant-activity-state";
        state.dataset.state = action.state;
        if (action.url) {
          const link = document.createElement("a");
          link.href = action.url;
          link.textContent = action.state === "queued" ? gettext("Queued; view run") : gettext("View result");
          state.append(link);
        } else {
          state.textContent = action.state === "interrupted"
            ? gettext("Interrupted")
            : action.state === "failed"
              ? gettext("Failed")
              : action.state === "running"
                ? gettext("Running")
                : action.state === "complete"
                  ? gettext("Complete")
                  : action.state;
        }
        state.dataset.state = action.state;
        heading.append(label, state);
        item.append(heading);
        if (action.operation || action.outcome || action.exit_code != null || action.parameters) {
          const details = document.createElement("dl");
          details.className = "assistant-activity-details";
          const appendDetail = (name, value) => {
            const row = document.createElement("div");
            const term = document.createElement("dt");
            term.textContent = name;
            const description = document.createElement("dd");
            description.textContent = String(value);
            row.append(term, description);
            details.append(row);
          };
          if (action.operation) appendDetail(gettext("Operation"), action.operation);
          if (action.parameters && typeof action.parameters === "object") {
            for (const [name, value] of Object.entries(action.parameters)) {
              if (name === "command") appendDetail(gettext("Command"), value);
              else if (name === "timeout") appendDetail(gettext("Timeout"), value);
              else if (name === "input_ids") appendDetail(gettext("Input IDs"), value);
              else if (name === "artifact_ids") appendDetail(gettext("Artifact IDs"), value);
              else appendDetail(name.replaceAll("_", " ").replace(/\b\w/g, letter => letter.toUpperCase()), value);
            }
          }
          if (action.outcome) appendDetail(gettext("Outcome"), action.outcome);
          if (action.exit_code != null) appendDetail(gettext("Exit code"), action.exit_code);
          item.append(details);
        }
        toolActions.append(item);
      }
    } else if (row.kind === "notice") {
      toolDetails = null;
      toolActions = null;
      toolActionRows = [];
      if (!noticeDetails) {
        noticeDetails = document.createElement("details");
        noticeDetails.className = "assistant-activity-notices sh-assistant-activity-notices";
        const summary = document.createElement("summary");
        const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        icon.setAttribute("class", "sh-icon");
        icon.setAttribute("aria-hidden", "true");
        const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
        use.setAttribute("href", "/static/superharry/components-icons.svg#icon-audit");
        icon.append(use);
        summary.append(icon, document.createTextNode(gettext("Agent activity")));
        noticeDetails.append(summary);
        noticeActions = document.createElement("ul");
        noticeDetails.append(noticeActions);
        activity.append(noticeDetails);
      }
      if (!noticeRows.some(item => item.label === row.label)) noticeRows.push(row);
      noticeActions.replaceChildren();
      for (const notice of noticeRows) {
        const item = document.createElement("li");
        item.textContent = notice.label;
        noticeActions.append(item);
      }
    } else if (row.kind === "reasoning") {
      toolDetails = null;
      toolActions = null;
      const reasoning = document.createElement("details");
      reasoning.className = "sh-reasoning-disclosure";
      reasoning.dataset.activityKind = `reasoning:${index}`;
      reasoning.open = row.state === "running";
      if (openStates.has(reasoning.dataset.activityKind) && row.state !== "running") {
        reasoning.open = openStates.get(reasoning.dataset.activityKind);
      }
      const summary = document.createElement("summary");
      const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      icon.setAttribute("class", "sh-icon");
      icon.setAttribute("aria-hidden", "true");
      const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
      use.setAttribute("href", "/static/superharry/vendor/fontawesome-icons.svg#brain");
      icon.append(use);
      const label = document.createElement("span");
      label.textContent = gettext("Reasoning");
      const state = document.createElement("span");
      state.className = "sh-reasoning-duration";
      state.textContent = row.duration_ms != null ? `${row.duration_ms} ms` : (row.state === "interrupted" ? gettext("Interrupted") : gettext("Running"));
      summary.append(icon, label, state);
      const content = document.createElement("p");
      content.textContent = (row.segments || []).join("");
      reasoning.append(summary, content);
      activity.append(reasoning);
    } else if (row.kind === "text") {
      toolDetails = null;
      toolActions = null;
      toolActionRows = [];
    }
  }
}

async function readReply(body, output) {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  let answerArrived = false;
  let answerSource = "";
  let answerSegmentStart = 0;
  let spanningMermaid = null;
  const runningTools = new Map();
  let block = null;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw new Error(gettext("The model reply was interrupted."));
      const lines = (pending + value).split("\n");
      pending = lines.pop();
      for (const line of lines) {
        const event = JSON.parse(line);
        if (event.cancelled) return "cancelled";
        if (event.error) {
          const diagnostic = event.diagnostic_id ? ` Diagnostic ID: ${event.diagnostic_id}.` : "";
          throw new Error(event.error + diagnostic);
        }
        if (event.done) {
          return "complete";
        }
        if (event.activity) {
          const row = event.activity;
          const isTool = row.kind === "tool";
          const previous = isTool && row.state !== "running" && runningTools.get(row.label);
          if (!previous && (!block || output.hasChildNodes())) {
            const ensured = ensureAssistantActivity(output);
            if (ensured) block = {element: ensured.element, rows: []};
            if (ensured?.completed) {
              const openingPattern = /^```[ \t]*mermaid[ \t]*\r?$/gm;
              let opening = null;
              let match;
              while ((match = openingPattern.exec(answerSource))) {
                const closingPattern = /^```[ \t]*\r?$/gm;
                closingPattern.lastIndex = openingPattern.lastIndex;
                const closing = closingPattern.exec(answerSource);
                if (!closing) {
                  opening = match;
                  break;
                }
              }
              if (opening) {
                spanningMermaid = {
                  anchor: ensured.completed,
                  start: answerSegmentStart,
                  openingIndex: opening.index,
                  contentStart: openingPattern.lastIndex,
                };
              }
            }
            answerSegmentStart = answerSource.length;
          }
          const target = previous || block;
          if (previous) runningTools.delete(row.label);
          if (isTool && row.state === "running") runningTools.set(row.label, target);
          updateLiveActivityRow(target.rows, row);
          if (target.element) renderLiveActivity(target.element, target.rows);
          continue;
        }
        if (event.run_status) {
          const status = event.run_status;
          const article = output.parentElement;
          if (article) {
            let container = article.querySelector(`.skill-artifacts[data-run-id="${status.job_id}"]`);
            if (!container) {
              container = document.createElement("div");
              container.className = "skill-artifacts";
              container.dataset.runId = status.job_id;
              container.dataset.statusUrl = status.status_url;
              container.setAttribute("aria-live", "polite");
              article.insertBefore(container, output.nextSibling);
              setupSkillArtifacts(container);
            }
          }
          continue;
        }
        if (event.skill_failure) {
          const failure = event.skill_failure;
          const article = output.parentElement;
          if (article && !article.querySelector(".skill-failure")) {
            const notice = document.createElement("div");
            notice.className = "sh-notice sh-notice-error skill-failure";
            notice.dataset.resultUrl = failure.result_url || "";
            notice.setAttribute("role", "status");
            notice.setAttribute("aria-live", "polite");
            const label = document.createElement("strong");
            label.textContent = failure.status === "timeout"
              ? `Skill timed out: ${failure.skill_name}`
              : `Skill failed: ${failure.skill_name}`;
            notice.append(label);
            if (failure.reason) notice.append(document.createTextNode(` ${failure.reason}`));
            if (failure.result_url) {
              notice.append(document.createTextNode(" "));
              const link = document.createElement("a");
              link.href = failure.result_url;
              link.textContent = gettext("View recorded result");
              notice.append(link);
            }
            article.insertBefore(notice, output);
          }
          continue;
        }
        if (event.reasoning) {
          continue;
        }
        if (event.model_event) {
          if (event.model_event === "Auto model is unknown") continue;
          if (!liveActivityRows.some(row => row.kind === "notice" && row.label === event.model_event)) {
            liveActivityRows.push({kind: "notice", label: event.model_event, state: "complete"});
            if (liveActivity) renderLiveActivity(liveActivity, liveActivityRows);
          }
          continue;
        }
        if (typeof event.text === "string") {
          if (event.text.trim()) {
            answerArrived = true;
          }
          if (event.text) {
            const source = output.closest("article")?.querySelector(".assistant-response-source");
            if (source) source.textContent += event.text;
            answerSource += event.text;
            if (spanningMermaid) {
              const closingPattern = /^```[ \t]*\r?$/gm;
              closingPattern.lastIndex = spanningMermaid.contentStart;
              const closing = closingPattern.exec(answerSource);
              if (closing) {
                const closingEnd = closingPattern.lastIndex;
                void renderMermaidBlocks(
                  spanningMermaid.anchor,
                  answerSource.slice(spanningMermaid.start, closingEnd),
                );
                answerSegmentStart = closingEnd;
                spanningMermaid = null;
                if (closingEnd < answerSource.length) {
                  void renderMermaidBlocks(output, answerSource.slice(answerSegmentStart));
                } else {
                  output.replaceChildren();
                }
              }
            } else {
              void renderMermaidBlocks(output, answerSource.slice(answerSegmentStart));
            }
          }
        }
      }
    }
  } finally {
    await reader.cancel();
  }
}

let chatGeneration = 0;
let submittingChat = false;

let composerAbortController = null;
let composerCancellationPoll = null;

function markAttemptCancelled(article) {
  if (!article) return;
  if (article.querySelector(".sh-attempt-cancelled")) return;
  const marker = document.createElement("span");
  marker.className = "sh-attempt-cancelled";
  marker.setAttribute("role", "status");
  marker.setAttribute("aria-label", gettext("Cancelled"));
  const icon = document.createElement("svg");
  icon.className = "sh-icon";
  icon.setAttribute("aria-hidden", "true");
  const use = document.createElement("use");
  use.setAttribute("href", "/static/superharry/components-icons.svg#icon-x");
  icon.append(use);
  const label = document.createElement("span");
  label.textContent = gettext("Cancelled");
  marker.append(icon, label);
  article.querySelector(".message-header")?.append(marker);
}

function restoreComposerSend() {
  if (!composer) return;
  const button = composer.querySelector(".sh-send");
  if (!button) return;
  button.type = "submit";
  button.classList.remove("sh-cancel-attempt");
  button.textContent = gettext("Send");
  button.disabled = false;
  delete button.dataset.cancelUrl;
  if (composerCancellationPoll) window.clearInterval(composerCancellationPoll);
  composerCancellationPoll = null;
  composerAbortController = null;
  input.readOnly = false;
}

function startComposerCancellationPolling(button, cancelUrl) {
  if (!cancelUrl) return;
  if (!composerCancellationPoll) {
    composerCancellationPoll = window.setInterval(async () => {
      try {
        const response = await fetch(cancelUrl, {cache: "no-store"});
        if (!response.ok) return;
        const data = await response.json();
        if (data.status === "cancelled") {
          const articles = document.querySelectorAll("#messages article");
          markAttemptCancelled(articles[articles.length - 1]);
          statusMessage.textContent = gettext("Assistant attempt cancelled.");
          restoreComposerSend();
        } else if (data.status === "complete") {
          statusMessage.textContent = gettext("Assistant attempt complete.");
          restoreComposerSend();
        } else if (data.status === "failed") {
          restoreComposerSend();
        }
      } catch {
        // The attempt remains cancellable after transient status failures.
      }
    }, 250);
  }
}

async function requestComposerCancel(button) {
  const cancelUrl = button.dataset.cancelUrl;
  if (!cancelUrl) return;
  button.textContent = gettext("Cancelling…");
  button.disabled = false;
  const token = composer.querySelector('input[name="csrfmiddlewaretoken"]')?.value;
  try {
    const response = await fetch(cancelUrl, {
      method: "POST",
      headers: token ? {"X-CSRFToken": token} : {},
    });
    if (!response.ok) return;
    const data = await response.json();
    if (data.status !== "cancelling") {
      if (data.status === "cancelled") {
        const articles = document.querySelectorAll("#messages article");
        markAttemptCancelled(articles[articles.length - 1]);
        statusMessage.textContent = gettext("Assistant attempt cancelled.");
      } else {
        statusMessage.textContent = gettext("Assistant attempt complete.");
      }
      restoreComposerSend();
      return;
    }
  } catch {
    return;
  }
  composerAbortController?.abort();
  startComposerCancellationPolling(button, cancelUrl);
}

function switchComposerToCancel(button, submissionKey) {
  if (!button || !submissionKey) return;
  button.type = "button";
  button.classList.add("sh-cancel-attempt");
  button.textContent = gettext("Cancel");
  button.disabled = false;
  button.dataset.cancelUrl = `/chat/submissions/${submissionKey}/cancel/`;
  button.onclick = () => requestComposerCancel(button);
}

if (composer) {
  const initialCancelButton = composer.querySelector(".sh-cancel-attempt");
  if (initialCancelButton) {
    initialCancelButton.onclick = () => requestComposerCancel(initialCancelButton);
    if (initialCancelButton.textContent.trim() === gettext("Cancelling…")) {
      startComposerCancellationPolling(initialCancelButton, initialCancelButton.dataset.cancelUrl);
    }
  }
}

function freshSubmissionId(form) {
  const field = form?.querySelector('input[name="submission_id"]');
  if (!field) return;
  field.value = window.crypto?.randomUUID ? window.crypto.randomUUID() : [
    "10000000-1000-4000-8000",
    Date.now().toString(16),
  ].join("-");
}

let composerSubmissionState = "ready";
let composerSubmissionSignature = "";
let composerClearedSignature = "";
let composerReplayPayload = null;

function cloneFormData(source) {
  const clone = new FormData();
  source.forEach((value, key) => clone.append(key, value));
  return clone;
}

function clearComposerAfterPersistence(form) {
  if (form !== composer) return;
  const remoteFullImage = form.querySelector("#remote-pixel-inspection");
  if (remoteFullImage instanceof HTMLInputElement) {
    remoteFullImage.checked = false;
  }
  const message = form.querySelector("#message");
  if (message) {
    message.value = "";
    updateHighlights();
  }
  if (window.chatFilePond) {
    window.chatFilePond.removeFiles();
  }
  const attachment = form.querySelector("#attachment");
  if (attachment instanceof HTMLInputElement) {
    attachment.value = "";
    attachment.dispatchEvent(new Event("change"));
  }
  composerClearedSignature = composerSignature(form);
}

async function refreshConversationAttachments(location) {
  if (!location) return;
  try {
    const response = await fetch(location, {cache: "no-store"});
    if (!response.ok) return;
    const html = await response.text();
    const documentFragment = new DOMParser().parseFromString(html, "text/html");
    const savedSources = documentFragment.querySelectorAll("#files-sources-list [data-source-id]");
    const current = document.querySelector("#files-sources-list");
    if (!current || !savedSources.length) return;
    current.querySelector(".sh-empty")?.remove();
    const currentIds = new Set(Array.from(current.querySelectorAll("[data-source-id]"), (row) => row.dataset.sourceId));
    const newSources = Array.from(savedSources).filter((row) => !currentIds.has(row.dataset.sourceId));
    current.prepend(...newSources);
    current.dispatchEvent(new CustomEvent("chat-sources-added", {detail: newSources}));
  } catch {
    // The saved attachment remains available in Django history.
  }
}

function attachmentSignature(form) {
  if (window.chatFilePond) {
    return window.chatFilePond.getFiles()
      .map((item) => [item.filename, item.file?.size, item.file?.lastModified])
      .sort((left, right) => JSON.stringify(left).localeCompare(JSON.stringify(right)))
      .join("|");
  }
  const files = Array.from(form.querySelector("#attachment")?.files || []);
  return files
    .map((file) => [file.name, file.size, file.lastModified])
    .sort((left, right) => JSON.stringify(left).localeCompare(JSON.stringify(right)))
    .join("|");
}

function composerSignature(form) {
  const fields = new FormData(form);
  const entries = [];
  fields.forEach((value, key) => {
    if (key !== "submission_id" && key !== "attachment" && !(value instanceof File)) {
      entries.push([key, String(value)]);
    }
  });
  entries.push(["attachments", attachmentSignature(form)]);
  return JSON.stringify(entries.sort(([left], [right]) => left.localeCompare(right)));
}

composer?.querySelector("#message")?.addEventListener("input", () => {
  composerSubmissionState = "changed";
  freshSubmissionId(composer);
});
composer?.querySelectorAll("#attachment, #auto-tool-discovery, #permission-mode").forEach((field) => {
  field.addEventListener("change", () => {
    composerSubmissionState = "changed";
    freshSubmissionId(composer);
  });
});

const permissionMode = composer?.querySelector("#permission-mode");
let savedMode = permissionMode?.value;
let savingMode = false;
function showPermissionMode(mode) {
  if (!permissionMode || !["interactive", "full"].includes(mode)) return;
  savedMode = mode;
  permissionMode.value = mode;
  document.querySelector("#permission-label").textContent = permissionMode.selectedOptions[0].textContent;
  document.querySelector("#permission-error").hidden = true;
}

async function savePermissionMode() {
  const mode = permissionMode.value;
  const url = permissionMode.dataset.url;
  if (!url) return showPermissionMode(mode);
  const error = document.querySelector("#permission-error");
  error.hidden = true;
  savingMode = true;
  permissionMode.disabled = true;
  const post = () => fetch(url, {
    method: "POST",
    body: new URLSearchParams({
      permission_mode: mode,
      csrfmiddlewaretoken: composer.querySelector('input[name="csrfmiddlewaretoken"]').value,
    }),
  });
  try {
    let response = await post().catch(() => null);
    if (!response?.ok) {
      // A lost response can follow a successful write. Check before retrying.
      const current = await fetch(url, {cache: "no-store"});
      if (!current.ok) throw new Error();
      const state = await current.json();
      if (state.csrf_token) {
        document.querySelectorAll('input[name="csrfmiddlewaretoken"]').forEach(field => {
          field.value = state.csrf_token;
        });
      }
      if (state.permission_mode === mode) return showPermissionMode(mode);
      if (response?.status !== 403) {
        showPermissionMode(state.permission_mode);
        throw new Error();
      }
      response = await post();
    }
    if (!response.ok || (await response.json()).permission_mode !== mode) throw new Error();
    showPermissionMode(mode);
  } catch {
    showPermissionMode(savedMode);
    error.textContent = gettext("Could not save permissions. Try again.");
    error.hidden = false;
  } finally {
    savingMode = false;
    permissionMode.disabled = false;
    if (permissionMode.closest("details").open) permissionMode.focus();
  }
}
permissionMode?.addEventListener("change", savePermissionMode);

function ensureConversationSidebarRow(nav, item) {
  let row = nav.querySelector(`[data-row-conversation-id="${item.id}"]`);
  if (!row) {
    row = document.createElement("li");
    row.className = "conversation-row";
    row.dataset.rowConversationId = String(item.id);
    const link = document.createElement("a");
    const heading = document.createElement("span");
    heading.className = "conversation-row-heading";
    const title = document.createElement("span");
    title.className = "conversation-title";
    heading.append(title, nav.querySelector(".conversation-telegram-template").content.cloneNode(true));
    const state = document.createElement("small");
    state.className = "conversation-state";
    state.dataset.conversationId = String(item.id);
    state.setAttribute("aria-live", "polite");
    link.append(heading, state);
    const deleteForm = document.createElement("form");
    deleteForm.method = "post";
    deleteForm.action = `/chat/${item.id}/delete/`;
    deleteForm.className = "conversation-delete-form";
    const confirmed = document.createElement("input");
    confirmed.type = "hidden";
    confirmed.name = "confirmed";
    confirmed.value = "1";
    deleteForm.append(confirmed);
    const token = document.querySelector('#composer input[name="csrfmiddlewaretoken"]')?.value;
    if (token) {
      const csrf = document.createElement("input");
      csrf.type = "hidden";
      csrf.name = "csrfmiddlewaretoken";
      csrf.value = token;
      deleteForm.append(csrf);
    }
    const remove = document.createElement("button");
    remove.type = "submit";
    remove.className = "conversation-delete";
    remove.setAttribute("aria-label", interpolate(gettext("Delete conversation: %(title)s"), {title: item.title || ""}));
    remove.title = gettext("Delete conversation");
    remove.onclick = () => confirm(gettext("Permanently delete this conversation?"));
    const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    icon.setAttribute("class", "sh-icon");
    icon.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", "/static/superharry/components-icons.svg#icon-trash");
    icon.append(use);
    remove.append(icon);
    deleteForm.append(remove);
    row.append(link, deleteForm);
  }
  const title = row.querySelector(".conversation-title");
  if (title.textContent !== item.title) title.textContent = item.title;
  row.querySelector(".conversation-telegram").hidden = !item.telegram_linked;
  const link = row.querySelector("a");
  link.href = item.url;
  const selected = nav.dataset.activeId === String(item.id);
  if (selected) link.setAttribute("aria-current", "page");
  else link.removeAttribute("aria-current");

  const form = row.querySelector(".conversation-delete-form");
  let returnTo = form.elements.namedItem("return_to_conversation");
  if (!nav.dataset.activeId || selected) {
    returnTo?.remove();
  } else {
    if (!returnTo) {
      returnTo = document.createElement("input");
      returnTo.type = "hidden";
      returnTo.name = "return_to_conversation";
      form.append(returnTo);
    }
    returnTo.value = nav.dataset.activeId;
  }
  return row;
}

function continueWithFirstConversation(location, title) {
  if (!location) return;
  if (permissionMode) permissionMode.dataset.url = new URL("permissions/", new URL(location, window.location.href)).pathname;
  window.history.replaceState({}, "", location);
  composer.action = new URL("send/", new URL(location, window.location.href)).pathname;
  const conversationId = location.match(/\/chat\/(\d+)\/?$/)?.[1];
  if (conversationId) {
    if (conversationNav) {
      conversationNav.dataset.activeId = conversationId;
      conversationNav.dataset.seenUrl = new URL("seen/", new URL(location, window.location.href)).pathname;
      if (title) {
        const group = conversationNav.querySelector('[data-group="today"]');
        group.querySelector("ul").prepend(
          ensureConversationSidebarRow(conversationNav, {id: conversationId, title, url: location})
        );
        group.open = true;
        conversationNav.querySelector(".conversation-empty").hidden = true;
      }
      updateConversationStates();
    }
    conversationModel.dataset.endpoint = `/chat/${conversationId}/model/`;
    if (contextCapacity) contextCapacity.dataset.contextUrl = `/chat/${conversationId}/context/`;
    if (compactContext) compactContext.dataset.endpoint = `/chat/${conversationId}/compact/`;
  }
  const memoryChoice = composer.querySelector('input[name="memory_enabled"][type="checkbox"]');
  if (memoryChoice) {
    const enabled = memoryChoice.checked;
    const memoryWrap = memoryChoice.closest(".memory-toggle-wrap");
    if (memoryWrap) {
      const state = document.createElement("p");
      state.className = "conversation-memory-state";
      state.setAttribute("role", "status");
      state.setAttribute("aria-label", interpolate(gettext("Saved memory is %(state)s"), {state: enabled ? gettext("on") : gettext("off")}));
      state.setAttribute("title", interpolate(gettext("Saved memory is %(state)s"), {state: enabled ? gettext("on") : gettext("off")}));
      state.innerHTML = `${gettext("Saved memory")} <strong>${enabled ? gettext("On") : gettext("Off")}</strong>`;
      memoryWrap.replaceWith(state);
    }
  }
}

function markRejectedOptimisticMessage(message) {
  if (!message) return;
  message.dataset.state = "rejected";
  if (message.querySelector(".message-send-state")) return;
  const failed = document.createElement("small");
  failed.className = "message-send-state";
  failed.textContent = gettext("Send failed — text kept in the composer; edit and resend.");
  message.append(failed);
}

function showActiveReply(active) {
  const previous = statusMessage.querySelector("[data-blocking-chat]");
  if (!active) {
    if (previous) statusMessage.textContent = gettext("You can send your message now.");
    return;
  }
  const key = [active.conversation_id, active.awaiting_approval].join("-");
  if (previous?.dataset.blockingChat === key) return;
  const link = document.createElement("a");
  link.href = active.url;
  link.target = "_blank";
  link.rel = "noopener";
  link.dataset.blockingChat = key;
  link.textContent = interpolate(gettext("Open chat %(id)s"), {id: active.conversation_id});
  statusMessage.textContent = active.awaiting_approval
    ? gettext("This chat needs your approval. Approve or deny the request before sending another message.")
    : gettext("A reply is in progress. Wait for it to finish or cancel it in the active chat.");
  statusMessage.append(" ", link);
}

async function submitChat(event) {
  event.preventDefault();
  if (savingMode) return;
  const chatButtons = [composer.querySelector(".sh-send"), ...messages.querySelectorAll(".chat-retry button")];
  const form = event.currentTarget;
  const sendingMessage = form === composer;
  const firstMessage = sendingMessage && !/\/chat\/\d+\/send\/$/.test(new URL(form.action, window.location.href).pathname);
  if (chatButtons[0].disabled || (sendingMessage && !input.value.trim())) return;
  chatGeneration++;

  if (!sendingMessage) {
    freshSubmissionId(form);
  } else {
    const signature = composerSignature(form);
    const unchangedUncertainReplay =
      composerSubmissionState === "uncertain"
      && signature === composerClearedSignature
      && composerReplayPayload;
    if (!unchangedUncertainReplay) {
      freshSubmissionId(form);
    }
    if (!unchangedUncertainReplay) {
      composerSubmissionSignature = signature;
      composerSubmissionState = "pending";
    }
  }
  let data =
    sendingMessage
    && composerSubmissionState === "uncertain"
    && composerSignature(form) === composerClearedSignature
    && composerReplayPayload
      ? cloneFormData(composerReplayPayload)
      : new FormData(form);
  data.set("live_skills", "1");
  if (sendingMessage && reasoningControl) {
    data.set("reasoning_effort", reasoningControl.dataset.choices.split(",")[Number(reasoningControl.value)] || "none");
  }
  if (sendingMessage) {
    const remotePixelInspection = form.querySelector("#remote-pixel-inspection");
    if (remotePixelInspection?.checked && !remotePixelInspection.disabled) {
      data.set("vision_request", "1");
      data.set("remote_vision_approval", "1");
    } else {
      data.set("vision_request", "off");
      data.set("remote_vision_approval", "off");
    }
  }
  if (sendingMessage && window.chatFilePond) {
    data.delete("attachment");
    window.chatFilePond.getFiles().forEach((item) => data.append("attachment", item.file, item.filename));
  }
  let optimisticUser = null;
  let optimisticAssistant = null;
  if (sendingMessage) {
    optimisticUser = appendMessage("You", String(data.get("message") || "").trim(), "sending").parentElement;
    optimisticAssistant = appendMessage("Assistant", "");
    updateHighlights();
    closeSkillSuggestions();
    const submissionKey = String(data.get("submission_id") || "");
    switchComposerToCancel(composer.querySelector(".sh-send"), submissionKey);
    composerAbortController = new AbortController();
    composer?.setAttribute("data-active-stream", "true");
  }
  chatButtons.forEach((button) => {
    if (sendingMessage && button === composer?.querySelector(".sh-send")) return;
    button.disabled = true;
  });
  input.readOnly = true;
  statusMessage.textContent = gettext("Waiting for the model…");
  let response;
  submittingChat = true;
  try {
    response = await fetch(form.action, {
      method: "POST",
      body: data,
      signal: sendingMessage ? composerAbortController?.signal : undefined,
    });
    if (!response.ok) {
      if (sendingMessage) composerSubmissionState = "rejected";
      markRejectedOptimisticMessage(optimisticUser);
      const error = await response.json().catch(() => ({}));
      if (sendingMessage && response.status === 409 && error.active_reply) {
        optimisticUser?.remove();
        optimisticAssistant?.closest("article")?.remove();
        restoreComposerSend();
        endActiveChatStream();
        chatButtons.forEach(button => { button.disabled = false; });
        showActiveReply(error.active_reply);
        return;
      }
      if (sendingMessage && response.status === 409 && error.permission_mode) {
        showPermissionMode(error.permission_mode);
        optimisticUser?.remove();
        optimisticAssistant?.closest("article")?.remove();
        restoreComposerSend();
        throw new Error(gettext("Permissions changed. Review the current mode before sending."));
      }
      const diagnostic = error.diagnostic_id ? ` Diagnostic ID: ${error.diagnostic_id}.` : "";
      throw new Error((error.error || gettext("Your message could not be sent.")) + diagnostic);
    }
    if (sendingMessage && optimisticUser) optimisticUser.dataset.state = "accepted";
    const conversationId = response.headers.get("X-Conversation-Id");
    const location = response.headers.get("Location")
      || (conversationId ? `/chat/${conversationId}/` : null);
    const conversationTitle = response.headers.get("X-Conversation-Title");
    if (sendingMessage) {
      composerReplayPayload = cloneFormData(data);
      composerSubmissionSignature = composerSignature(form);
      clearComposerAfterPersistence(form);
      refreshConversationAttachments(location);
    }
    if (sendingMessage && location) {
      composer.action = new URL("send/", new URL(location, window.location.href)).pathname;
    }
    if (location && firstMessage) {
      continueWithFirstConversation(location, conversationTitle);
      if (permissionMode && permissionMode.value !== data.get("permission_mode")) {
        await savePermissionMode();
      }
    }
    if (response.status === 204 && location) {
      if (sendingMessage) composerSubmissionState = "accepted";
      if (optimisticUser) optimisticUser.dataset.state = "accepted";
      if (sendingMessage) {
        refreshContextControls();
        restoreComposerSend();
        endActiveChatStream();
      }
      return;
    }
    if (!response.headers.get("Content-Type")?.startsWith("application/x-ndjson")) {
      throw new Error(gettext("Sign in again to continue."));
    }
    if (sendingMessage) {
      if (optimisticUser) optimisticUser.dataset.state = "accepted";
      input.value = "";
      updateHighlights();
    }
    const output = optimisticAssistant || appendMessage("Assistant", "");
    statusMessage.textContent = gettext("Receiving reply…");
    try {
      const outcome = await readReply(response.body, output);
      if (outcome === "cancelled") {
        markAttemptCancelled(output.parentElement);
        statusMessage.textContent = gettext("Assistant attempt cancelled.");
        restoreComposerSend();
        endActiveChatStream();
        return;
      } else if (outcome === "complete") {
        restoreComposerSend();
        endActiveChatStream();
      }
    } catch (error) {
      if (sendingMessage) composerSubmissionState = "uncertain";
      if (firstMessage && location) {
        continueWithFirstConversation(location, response.headers.get("X-Conversation-Title"));
        throw error;
      }
      throw error;
    }
    if (sendingMessage) refreshContextControls();
    if (sendingMessage) composerSubmissionState = "accepted";
    statusMessage.textContent = gettext("Reply complete.");
    input.readOnly = false;
    chatButtons.forEach((button) => { button.disabled = false; });
  } catch (error) {
    if (sendingMessage) endActiveChatStream();
    if (sendingMessage && error.name === "AbortError") {
      const articles = document.querySelectorAll("#messages article");
      markAttemptCancelled(articles[articles.length - 1]);
      statusMessage.textContent = gettext("Assistant attempt cancelled.");
      restoreComposerSend();
      endActiveChatStream();
      return;
    }
    statusMessage.textContent = error.message;
    const recoveryLocation = response?.headers?.get("Location");
    if (firstMessage && recoveryLocation) {
      continueWithFirstConversation(recoveryLocation, response?.headers?.get("X-Conversation-Title"));
      input.readOnly = false;
      chatButtons.forEach((button) => { button.disabled = false; });
      refreshContextControls();
      return;
    }
    if (!response?.ok || !recoveryLocation || !firstMessage) {
      input.readOnly = false;
      if (input.value) updateHighlights();
      chatButtons.forEach((button) => { button.disabled = false; });
    }
  } finally {
    submittingChat = false;
  }
}

composer.addEventListener("submit", submitChat);
messages.querySelectorAll(".chat-retry").forEach(form => form.addEventListener("submit", submitChat));

const conversationNav = document.querySelector(".conversation-nav");
let sidebarBusy = false;
let sidebarOpenedId;
function conversationSeenLabel(timestamp) {
  if (!timestamp) return gettext("Seen");
  const seconds = Math.max(0, (Date.now() - Date.parse(timestamp)) / 1000);
  if (seconds < 60) return gettext("Seen just now");
  const units = [
    [31536000, "Seen %(count)s y ago"],
    [604800, "Seen %(count)s wk ago"],
    [86400, "Seen %(count)s d ago"],
    [3600, "Seen %(count)s h ago"],
    [60, "Seen %(count)s min ago"],
  ];
  const [size, template] = units.find(([length]) => seconds >= length);
  const count = Math.floor(seconds / size);
  return interpolate(ngettext(template, template, count), {count});
}

async function syncTranscript(current, activeId) {
  if (submittingChat || messages.querySelector(".chat-approval")) return false;
  if (messages.dataset.version === current.history_version) return true;
  const generation = chatGeneration;
  const response = await fetch(current.url, {cache: "no-store"});
  if (!response.ok) return false;
  const saved = new DOMParser().parseFromString(await response.text(), "text/html").querySelector("#messages");
  if (!saved || messages.querySelector(".chat-approval") || generation !== chatGeneration || activeId !== conversationNav.dataset.activeId ||
      document.visibilityState !== "visible") return false;
  messages.replaceChildren(...saved.children);
  messages.dataset.version = saved.dataset.version;
  messages.querySelectorAll(".chat-retry").forEach(form => form.addEventListener("submit", submitChat));
  messages.querySelectorAll(".skill-artifacts").forEach(setupSkillArtifacts);
  return true;
}

async function updateConversationStates() {
  if (!conversationNav || sidebarBusy) return;
  sidebarBusy = true;
  const activeId = conversationNav.dataset.activeId;
  try {
    let response = await fetch(conversationNav.dataset.statusUrl, {cache: "no-store"});
    if (!response.ok) return;
    let data = await response.json();
    const current = data.conversations.find((item) => String(item.id) === activeId);
    const opened = activeId !== sidebarOpenedId;
    if (activeId !== conversationNav.dataset.activeId) return;
    if (document.visibilityState === "visible" && current && await syncTranscript(current, activeId) &&
        (opened || current.state === "unread")) {
      const token = document.querySelector('#composer input[name="csrfmiddlewaretoken"]')?.value;
      if (token) {
        const body = new URLSearchParams();
        if (opened) body.set("opened", "1");
        const marked = await fetch(conversationNav.dataset.seenUrl, {method: "POST", headers: {"X-CSRFToken": token}, body});
        if (marked.ok) {
          sidebarOpenedId = activeId;
          response = await fetch(conversationNav.dataset.statusUrl, {cache: "no-store"});
          if (response.ok) data = await response.json();
        }
      }
    }
    if (activeId !== conversationNav.dataset.activeId) return;

    if (!submittingChat && current?.state !== "thinking") showActiveReply(null);
    const ids = new Set(data.conversations.map((item) => String(item.id)));
    conversationNav.querySelectorAll(".conversation-row").forEach((row) => {
      if (!ids.has(row.dataset.rowConversationId)) row.remove();
    });
    conversationNav.querySelector(".conversation-empty").hidden = ids.size > 0;
    const nextRows = new Map();
    for (const item of [...data.conversations].reverse()) {
      const row = ensureConversationSidebarRow(conversationNav, item);
      const group = conversationNav.querySelector(`[data-group="${item.group}"]`);
      const list = group.querySelector("ul");
      const next = nextRows.get(item.group) || null;
      if (row.parentElement !== list && String(item.id) === activeId) group.open = true;
      if (row.parentElement !== list || row.nextElementSibling !== next) list.insertBefore(row, next);
      nextRows.set(item.group, row);
      const label = row.querySelector(".conversation-state");
      const status = item.state === "thinking"
        ? `◌ ${gettext("Thinking…")}`
        : item.state === "unread"
          ? `● ${gettext("New response")}`
          : `✓ ${conversationSeenLabel(item.last_opened)}`;
      if (label.textContent !== status) label.textContent = status;
    }
  } catch { /* Retry on the next poll. */ }
  finally {
    sidebarBusy = false;
    if (activeId !== conversationNav.dataset.activeId) updateConversationStates();
  }
}

// Leaving a streaming page closes its HTTP connection and interrupts the reply.
document.addEventListener("click", event => {
  if (!composer?.hasAttribute("data-active-stream") || event.defaultPrevented ||
      event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const link = event.target.closest(".new-chat-link, .conversation-nav .conversation-row > a");
  if (!link) return;
  event.preventDefault();
  if (link.href !== window.location.href) window.open(link.href, "_blank", "noopener");
});

if (conversationNav) {
  updateConversationStates();
  window.setInterval(updateConversationStates, 5000);
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") updateConversationStates(); });
}

function setupSkillArtifacts(container) {
  let panel, timer;
  let revision = 0;
  let decisionMessage = "";
  let answeredKey = null;

  function showApproval(approval) {
    if (approval?.key === answeredKey || (panel && approval?.key === panel.dataset.key)) return;
    const hadFocus = panel?.contains(document.activeElement);
    panel?.remove();
    panel = null;
    if (!approval) {
      if (hadFocus) input?.focus({preventScroll: true});
      return;
    }
    decisionMessage = "";
    const section = new DOMParser().parseFromString(approval.html, "text/html").querySelector("section");
    const form = section.querySelector("form");
    const heading = section.querySelector("h2");
    const feedback = document.createElement("p");
    feedback.setAttribute("role", "alert");
    panel = section;
    panel.append(feedback);
    panel.dataset.key = approval.key;
    panel.classList.add("sh-card", "chat-approval");
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (!event.submitter || section !== panel || form.ariaBusy === "true") return;
      const decision = event.submitter.value;
      const body = new FormData(form);
      body.set("decision", decision);
      revision++;
      clearTimeout(timer);
      form.ariaBusy = "true";
      const controls = form.querySelectorAll("button");
      controls.forEach(button => { button.disabled = true; });
      feedback.textContent = gettext("Saving your decision…");
      try {
        const response = await fetch(form.action, {
          method: "POST", headers: {Accept: "application/json"}, body, redirect: "error",
        });
        if (response.status === 409 || response.status === 404) {
          decisionMessage = gettext("This request has expired or was already answered.");
        } else {
          if (!response.ok || (await response.json()).decision !== decision) throw new Error();
          decisionMessage = decision === "approve" ? gettext("Approved") : gettext("Denied");
        }
        answeredKey = section.dataset.key;
        panel.remove();
        panel = null;
        container.textContent = decisionMessage;
        if (container.isConnected) input?.focus({preventScroll: true});
      } catch {
        feedback.textContent = gettext("Could not confirm your decision. Check the request and try again.");
        form.ariaBusy = "false";
        controls.forEach(button => { button.disabled = false; });
      } finally {
        refresh();
      }
    });
    container.before(panel);
    if (!document.querySelector(".chat-approval:focus-within")) {
      if (!document.hasFocus()) window.focus();
      if (document.hidden) {
        const title = document.title;
        document.title = gettext("Approval requested") + " · " + title;
        document.addEventListener("visibilitychange", () => { document.title = title; }, {once: true});
      }
      heading.focus({preventScroll: true});
      heading.scrollIntoView({block: "center", behavior: "instant"});
    }
  }

  async function refresh() {
    if (!container.isConnected) return;
    const current = revision;
    try {
      const response = await fetch(container.dataset.statusUrl, {cache: "no-store"});
      if (current !== revision || !container.isConnected) return;
      if (response.status === 404) {
        showApproval(null);
        container.textContent = gettext("This task is no longer available.");
        return;
      }
      if (!response.ok) throw new Error();
      const value = await response.json();
      if (current !== revision || !container.isConnected) return;
      showApproval(value.approval);
      container.replaceChildren();
      if (panel) {
        timer = window.setTimeout(refresh, 2000);
        return;
      }
      const status = document.createElement("p");
      status.className = "skill-run-status";
      status.dataset.state = value.status || "queued";
      const statusLabels = {
        queued: gettext("Queued"),
        offline: gettext("Worker offline"),
        running: gettext("Running"),
        complete: gettext("Completed"),
        failed: gettext("Failed"),
        timeout: gettext("Timed out"),
      };
      status.textContent = [decisionMessage, statusLabels[value.status] || gettext("Queued")].filter(Boolean).join(" · ");
      container.append(status);
      if (value.browser_result && !container.closest("article")?.textContent.includes(`Read-only browser result for job ${container.dataset.runId}:`)) {
        const result = document.createElement("div");
        result.className = "chat-browser-result";
        result.textContent = [value.browser_result.output, ...value.browser_result.citations].join("\n");
        container.append(result);
      }
      if (value.artifacts.length) {
        window.dispatchEvent(new CustomEvent("conversation-result-published", {
          detail: { artifacts: value.artifacts },
        }));
      }
      value.artifacts.forEach((artifact) => {
        const row = document.createElement("p");
        if (artifact.removed) {
          row.textContent = `${artifact.name} is no longer available`;
          container.append(row);
          return;
        }
        const link = document.createElement("a");
        link.href = artifact.url;
        link.textContent = interpolate(gettext("Download %(name)s"), {name: artifact.name});
        row.append(link);
        const preview = document.createElement("button");
        preview.type = "button";
        preview.textContent = gettext("Preview");
        preview.addEventListener("click", async () => {
          if (!window.previewChatFile) await import("./file-preview.js");
          window.previewChatFile(artifact.name, artifact.url);
        });
        row.append(document.createTextNode(" "), preview);
        if (artifact.partial) row.append(document.createTextNode(" (partial result)"));
        container.append(row);
      });
      const previousNotice = Array.from(container.closest("article")?.querySelectorAll(".skill-failure") || [])
        .find((notice) => notice.dataset.resultUrl === value.result_url);
      const denied = value.reason === "browser_consent_denied";
      if (denied) status.textContent = gettext("Denied");
      if (value.status === "complete" || denied) previousNotice?.remove();
      if (!denied && (value.status === "failed" || value.status === "timeout" || value.uncertain) &&
          !previousNotice) {
        const notice = document.createElement("div");
        notice.className = "sh-notice sh-notice-error skill-failure";
        notice.dataset.resultUrl = value.result_url;
        notice.setAttribute("role", "status");
        notice.setAttribute("aria-live", "polite");
        const label = document.createElement("strong");
        label.textContent = value.uncertain
          ? interpolate(gettext("Skill outcome uncertain: %(skill)s"), {skill: value.skill_name})
          : value.status === "timeout"
            ? interpolate(gettext("Skill timed out: %(skill)s"), {skill: value.skill_name})
            : interpolate(gettext("Skill failed: %(skill)s"), {skill: value.skill_name});
        notice.append(label);
        const reason = value.message || value.reason;
        if (reason) {
          notice.append(document.createTextNode(` ${reason}`));
        }
        if (value.result_url) {
          notice.append(document.createTextNode(" "));
          const link = document.createElement("a");
          link.href = value.result_url;
          link.textContent = gettext("View recorded result");
          notice.append(link);
        }
        if (value.uncertain && value.retry_url) {
          const retryForm = document.createElement("form");
          retryForm.method = "post";
          retryForm.action = value.retry_url;
          retryForm.className = "chat-skill-retry";
          const csrf = document.querySelector('input[name="csrfmiddlewaretoken"]');
          if (csrf) {
            const csrfInput = document.createElement("input");
            csrfInput.type = "hidden";
            csrfInput.name = "csrfmiddlewaretoken";
            csrfInput.value = csrf.value;
            retryForm.append(csrfInput);
          }
          const button = document.createElement("button");
          button.type = "submit";
          button.className = "sh-button sh-button-secondary";
          button.textContent = gettext("Retry");
          retryForm.append(button);
          notice.append(document.createTextNode(" "), retryForm);
        }
        container.before(notice);
      }
      if (value.pending) timer = window.setTimeout(refresh, 1500);
      else if (value.status !== "complete" && value.artifacts.length) container.append(document.createTextNode(gettext("Execution failed or timed out; these files are partial.")));
    } catch {
      if (current === revision) timer = window.setTimeout(refresh, 5000);
    }
  }
  refresh();
}

document.querySelectorAll(".skill-artifacts").forEach(setupSkillArtifacts);

(() => {
  const panel = document.querySelector("#conversation-files-panel");
  const toggle = document.querySelector("#files-panel-toggle");
  const close = document.querySelector("#files-panel-close");
  if (!panel || !toggle) return;

  const narrow = () => window.matchMedia("(max-width: 50rem)").matches;
  let panelOpener = toggle;

  function setPanel(open, opener = toggle) {
    panel.hidden = !open;
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) {
      panelOpener = opener;
      window.requestAnimationFrame(() => panel.querySelector("#source-upload")?.focus());
    }
  }

  const preview = document.querySelector("#file-preview");

  function openFilesFromPreview() {
    preview.dispatchEvent(new Event("chat-preview-dismiss"));
    setPanel(true);
  }

  toggle.addEventListener("click", () => {
    if (preview && !preview.hidden) openFilesFromPreview();
    else setPanel(panel.hidden);
  });
  document.querySelector("#preview-files")?.addEventListener("click", openFilesFromPreview);
  close?.addEventListener("click", () => {
    setPanel(false);
    panelOpener?.focus();
  });

  if (narrow()) setPanel(false);
  else if (panel.querySelectorAll("#files-sources-list li[data-source-id], #files-results-list li, #files-working-list li").length &&
           !panel.querySelector(".sh-empty")) {
    setPanel(true, toggle);
  }

  window.addEventListener("resize", () => {
    if (narrow() && !panel.hidden) setPanel(false);
  });

  const form = document.querySelector("#source-upload-form");
  const sources = panel.querySelector("#files-sources-list");
  function addDeleteButton(row) {
    const name = row.querySelector("strong").textContent;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "sh-button sh-button-danger";
    button.textContent = gettext("Delete");
    button.setAttribute("aria-label", interpolate(gettext("Delete %(name)s"), {name}));
    button.addEventListener("click", async () => {
      if (!window.confirm(interpolate(gettext("Are you sure you want to permanently delete %(name)s?"), {name}))) return;
      const status = panel.querySelector("#source-upload-status");
      button.disabled = true;
      try {
        const response = await fetch(`/inputs/${row.dataset.sourceId}/delete/`, {
          method: "POST",
          headers: {
            "X-CSRFToken": form.elements.csrfmiddlewaretoken.value,
            "X-Requested-With": "XMLHttpRequest",
          },
        });
        if (response.status !== 204) throw new Error();
        row.remove();
        if (!sources.childElementCount) {
          const empty = document.createElement("li");
          empty.className = "sh-empty";
          empty.textContent = gettext("No sources yet.");
          sources.append(empty);
        }
        status.textContent = gettext("File deleted.");
        form.querySelector("#source-upload").focus();
      } catch {
        button.disabled = false;
        status.textContent = gettext("The file could not be deleted.");
      }
    });
    row.querySelector(".conversation-file-actions").append(button);
  }
  sources.querySelectorAll("[data-source-id]").forEach(addDeleteButton);

  form?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const status = document.querySelector("#source-upload-status");
    const input = form.querySelector("#source-upload");
    if (!input?.files.length) {
      status.textContent = gettext("Choose at least one file.");
      return;
    }
    const data = new FormData(form);
    status.textContent = gettext("Adding files…");
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: data,
        headers: {"X-Requested-With": "XMLHttpRequest"},
      });
      const payload = await response.json();
      if (!response.ok) {
        status.textContent = payload.error || gettext("The upload was rejected.");
        input.value = "";
        return;
      }
      if (payload.redirect_url) {
        continueWithFirstConversation(payload.redirect_url, payload.title);
        form.action = new URL("sources/upload/", new URL(payload.redirect_url, window.location.href)).pathname;
      }
      const list = document.querySelector("#files-sources-list");
      list.querySelector(".sh-empty")?.remove();
      payload.sources.forEach((source) => {
        if (list.querySelector(`[data-source-id="${source.id}"]`)) return;
        const row = document.createElement("li");
        row.dataset.sourceId = String(source.id);
        const name = document.createElement("strong");
        name.textContent = source.name;
        const actions = document.createElement("div");
        actions.className = "conversation-file-actions";
        const download = document.createElement("a");
        download.className = "sh-button sh-button-secondary";
        download.href = `/inputs/${source.id}/download/`;
        download.textContent = gettext("Download");
        actions.append(download);
        row.append(name, actions);
        addDeleteButton(row);
        list.append(row);
      });
      status.textContent = gettext("Files added.");
      input.value = "";
      setPanel(true);
    } catch {
      status.textContent = gettext("The upload could not be completed.");
    }
  });

  window.addEventListener("conversation-result-published", (event) => {
    const list = document.querySelector("#files-results-list");
    if (!list) return;
    list.querySelector(".sh-empty")?.remove();
    event.detail.artifacts.forEach((artifact) => {
      const existing = Array.from(list.querySelectorAll("li")).find(
        (row) => row.dataset.resultName === artifact.name
      );
      const row = existing || document.createElement("li");
      row.dataset.resultName = artifact.name;
      row.replaceChildren();
      const name = document.createElement("strong");
      name.textContent = artifact.name;
      row.append(name);
      if (artifact.partial) {
        const partial = document.createElement("small");
        partial.textContent = gettext("Partial result");
        row.append(partial);
      }
      const actions = document.createElement("div");
      actions.className = "conversation-file-actions";
      if (/\.pdf$/i.test(artifact.name)) {
        const preview = document.createElement("button");
        preview.type = "button";
        preview.className = "sh-button sh-button-quiet preview-file";
        preview.dataset.url = artifact.url;
        preview.dataset.name = artifact.name;
        preview.textContent = gettext("Preview");
        actions.append(preview);
      }
      const download = document.createElement("a");
      download.className = "sh-button sh-button-secondary";
      download.href = artifact.url;
      download.textContent = gettext("Download");
      actions.append(download);
      row.append(actions);
      if (!existing) list.append(row);
    });
  });
})();
