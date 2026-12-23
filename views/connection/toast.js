const DURATIONS = {success: 2200, error: 3500};

let timer;
let currentId = 0;
let currentScope = null;
let shownWithModal = null;
let ariaInitialized = false;

function getElement() {
  const el = document.getElementById("panel-toast");
  if (el && !ariaInitialized) {
    ariaInitialized = true;
    if (typeof document.ariaNotify === "function") {
      el.setAttribute("aria-live", "off");
    }
  }
  return el;
}

function supportsPopover(el) {
  return typeof el.showPopover === "function" && typeof el.hidePopover === "function";
}

function normalizeState(state) {
  return state === "error" || state === "loading" ? state : "success";
}

export function hideToast({id, scope, modal, onlyLoading = false} = {}) {
  const el = getElement();
  if (!el) return;
  if (id !== undefined && id !== currentId) return;
  if (scope !== undefined && scope !== currentScope) return;
  if (modal !== undefined && modal !== shownWithModal) return;
  if (onlyLoading && el.dataset.state !== "loading") return;

  clearTimeout(timer);
  timer = undefined;
  currentScope = null;
  shownWithModal = null;

  if (supportsPopover(el)) {
    if (el.matches(":popover-open")) el.hidePopover();
  } else {
    el.classList.remove("toast-open");
    el.hidden = true;
  }
}

export function showToast(message, state = "success", {scope = null} = {}) {
  const el = getElement();
  if (!el) return 0;

  const normalized = normalizeState(state);
  const id = ++currentId;
  clearTimeout(timer);
  timer = undefined;
  currentScope = scope;

  const text = String(message ?? "");
  el.textContent = text;
  el.dataset.state = normalized;

  const openModal = document.querySelector("dialog:modal");
  if (supportsPopover(el)) {
    // Re-promote when a modal dialog sits above an already-open popover toast.
    if (openModal && el.matches(":popover-open") && shownWithModal !== openModal) {
      el.hidePopover();
    }
    if (!el.matches(":popover-open")) el.showPopover();
    shownWithModal = openModal;
  } else {
    el.classList.add("toast-open");
    el.hidden = false;
    shownWithModal = openModal;
  }

  if (typeof document.ariaNotify === "function") {
    document.ariaNotify(text, {priority: normalized === "error" ? "high" : "normal"});
  }

  if (normalized !== "loading") {
    timer = setTimeout(() => {
      if (id === currentId) hideToast({id});
    }, DURATIONS[normalized]);
  }
  return id;
}

export function createToast(scope) {
  return {
    show(message, state = "success") {
      return showToast(message, state, {scope});
    },
    hide(options = {}) {
      hideToast({...options, scope});
    },
    hideLoading(id) {
      hideToast(id === undefined ? {scope, onlyLoading: true} : {id, onlyLoading: true});
    },
  };
}
