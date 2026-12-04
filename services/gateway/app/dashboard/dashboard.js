"use strict";

const SAMPLE_DIFF = [
  "diff --git a/shipping.py b/shipping.py",
  "--- a/shipping.py",
  "+++ b/shipping.py",
  "@@ -1,3 +1,3 @@",
  " def qualifies_for_free_shipping(total, minimum):",
  '     """The minimum is inclusive."""',
  "-    return total >= minimum",
  "+    return total > minimum",
  "",
].join("\n");

const MAX_REVIEW_CHARS = 1_000_000;
const lookup = (id) => document.getElementById(id);
const authDialog = lookup("auth-dialog");
const authForm = lookup("auth-form");
const password = lookup("password");
const diff = lookup("diff");
const notes = lookup("notes");
const result = lookup("review-output");
const reviewMeta = lookup("review-meta");
const upgrade = lookup("upgrade");
const managePlan = lookup("manage-plan");

// Session and draft live only in this page. Reloading the page ends the session.
let session = null;
let authMode = "login";
let authRequest = null;
let runningReview = null;

class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function api(path, { body, method = "GET", token, signal } = {}) {
  const headers = new Headers();
  if (body !== undefined) headers.set("Content-Type", "application/json");
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(path, {
    method,
    headers,
    signal,
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
    redirect: "error",
  });
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    const message = typeof detail === "string"
      ? detail.slice(0, 300)
      : "Check your input and try again.";
    throw new ApiError(response.status, message);
  }
  return response;
}

function updateReviewControls() {
  const busy = runningReview !== null;
  const run = lookup("run-review");
  run.textContent = busy ? "Review in progress" : session ? "Run review" : "Sign in to review";
  run.disabled = busy;
  lookup("stop-review").hidden = !busy;
  lookup("sample").disabled = busy || (diff.value.trim() !== "" && diff.value !== SAMPLE_DIFF);
  diff.readOnly = busy;
  notes.readOnly = busy;
}

function reviewStatus(state, message) {
  const status = lookup("review-status");
  status.dataset.state = state;
  status.textContent = message;
}

function planName(plan) {
  return plan === "pro" ? "Pro" : "Free";
}

function billingStatus(message) {
  lookup("billing-status").textContent = message;
}

function setSession(nextSession) {
  session = nextSession;
  const signedIn = session !== null;
  const email = lookup("session-email");
  const plan = lookup("session-plan");
  email.textContent = session?.email ?? "";
  plan.textContent = signedIn ? planName(session.plan) : "";
  email.hidden = !signedIn;
  plan.hidden = !signedIn;
  lookup("sign-in").hidden = signedIn;
  lookup("sign-out").hidden = !signedIn;
  lookup("account").hidden = !signedIn;
  lookup("plan-link").hidden = !signedIn;
  upgrade.hidden = true;
  managePlan.hidden = true;
  billingStatus(signedIn ? "Checking your plan…" : "");
  updateReviewControls();
}

async function loadBilling(current) {
  try {
    const response = await api("/api/billing/status", { token: current.token });
    const status = await response.json();
    if (session !== current) return;
    const plan = planName(status.plan);
    lookup("session-plan").textContent = plan;
    upgrade.hidden = !(status.enabled === true && status.can_upgrade === true);
    managePlan.hidden = !(status.enabled === true && status.can_manage === true);
    billingStatus(status.enabled === true ? `${plan} plan` : `${plan} plan. Billing is disabled.`);
  } catch (error) {
    if (session !== current) return;
    billingStatus(error instanceof ApiError && error.status === 401
      ? "Sign in again to view billing."
      : "Could not load billing. Sign in again to retry.");
  }
}

async function openBilling(action, expectedOrigin) {
  const current = session;
  if (!current || upgrade.disabled || managePlan.disabled) return;
  upgrade.disabled = true;
  managePlan.disabled = true;
  billingStatus("Opening Stripe…");
  try {
    const response = await api(`/api/billing/${action}`, { method: "POST", token: current.token });
    const payload = await response.json();
    const url = new URL(payload.url);
    if (url.origin !== expectedOrigin || url.username || url.password) {
      throw new Error("Unexpected billing URL");
    }
    if (session === current) window.location.assign(url.href);
  } catch (error) {
    if (session === current) billingStatus(error instanceof ApiError ? error.message : "Could not open Stripe. Try again.");
  } finally {
    upgrade.disabled = false;
    managePlan.disabled = false;
  }
}

function authMessage(message, failed = false) {
  const status = lookup("auth-status");
  status.textContent = message;
  status.hidden = !message;
  status.toggleAttribute("data-error", failed);
}

function setAuthMode(mode) {
  authMode = mode;
  const signingUp = mode === "signup";
  const label = signingUp ? "Create account" : "Sign in";
  lookup("auth-title").textContent = label;
  lookup("auth-submit").textContent = label;
  lookup("auth-mode").textContent = signingUp ? "Use an existing account" : "Create an account";
  password.autocomplete = signingUp ? "new-password" : "current-password";
  authMessage("");
}

function openSignIn() {
  setAuthMode("login");
  if (!authDialog.open) authDialog.showModal();
  lookup("email").focus();
}

async function authenticate(event) {
  event.preventDefault();
  const request = new AbortController();
  authRequest = request;
  const submit = lookup("auth-submit");
  const switchMode = lookup("auth-mode");
  submit.disabled = true;
  switchMode.disabled = true;
  authMessage(authMode === "signup" ? "Creating account…" : "Signing in…");
  try {
    const credentials = { email: lookup("email").value.trim(), password: password.value };
    const response = await api(`/api/auth/${authMode}`, {
      method: "POST", body: credentials, signal: request.signal,
    });
    const { access_token: token } = await response.json();
    if (typeof token !== "string" || !token) throw new Error("Missing access token");
    const userResponse = await api("/api/users/me", { token, signal: request.signal });
    const user = await userResponse.json();
    if (request.signal.aborted) return;
    const current = { token, email: user.email, plan: user.plan };
    setSession(current);
    authForm.reset();
    authDialog.close();
    lookup("run-review").focus();
    void loadBilling(current);
  } catch (error) {
    if (!request.signal.aborted) {
      authMessage(error instanceof ApiError ? error.message : "Could not sign in. Try again.", true);
    }
  } finally {
    if (authRequest === request) {
      authRequest = null;
      submit.disabled = false;
      switchMode.disabled = false;
    }
  }
}

function eventFrame(frame) {
  let event = "message";
  const data = [];
  for (const line of frame.split(/\r\n|\n|\r/)) {
    if (line.startsWith("event:")) event = line.slice(6).trimStart();
    if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
  }
  return data.length ? { event, data: JSON.parse(data.join("\n")) } : null;
}

async function readReview(response, onEvent) {
  if (!response.body || !response.headers.get("Content-Type")?.startsWith("text/event-stream")) {
    throw new Error("Expected review stream");
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) throw new Error("Review stream ended before completion");
      buffer += value;
      let separator = /\r\n\r\n|\n\n|\r\r/.exec(buffer);
      while (separator) {
        const item = eventFrame(buffer.slice(0, separator.index));
        buffer = buffer.slice(separator.index + separator[0].length);
        if (item && onEvent(item)) return;
        separator = /\r\n\r\n|\n\n|\r\r/.exec(buffer);
      }
      if (buffer.length > MAX_REVIEW_CHARS) throw new Error("Review event is too large");
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

function formatReview(text) {
  // Use text nodes for every value from the reviewer, including headings.
  const content = document.createDocumentFragment();
  for (const block of text.split(/\n(?=#{1,6} )/)) {
    const heading = /^(?:#{1,6}) ([^\n]+)\n?/.exec(block);
    if (heading) {
      const title = document.createElement("h3");
      title.textContent = heading[1];
      content.append(title);
    }
    const body = block.slice(heading?.[0].length ?? 0).trim();
    if (body) {
      const paragraph = document.createElement("p");
      paragraph.textContent = body;
      content.append(paragraph);
    }
  }
  result.replaceChildren(content);
}

function finishReview(data, text) {
  if (!text.trim()) {
    resetReview();
    reviewStatus("error", "The reviewer returned no text. Try again.");
    return;
  }
  const model = data.model === "fake" ? "Demo reviewer" : data.model;
  const usage = data.usage;
  if (typeof model === "string" && Number.isInteger(usage?.input_tokens) && Number.isInteger(usage?.output_tokens)) {
    const format = new Intl.NumberFormat();
    const input = format.format(usage.input_tokens);
    const output = format.format(usage.output_tokens);
    reviewMeta.textContent = `${model} · ${input} input tokens · ${output} output tokens`;
    reviewMeta.hidden = false;
  }
  formatReview(text);
  reviewStatus(data.truncated ? "stopped" : "complete",
    data.truncated ? "Output limit reached · partial review" : "Review complete");
}

function resetReview() {
  result.replaceChildren();
  result.hidden = true;
  lookup("review-empty").hidden = false;
  reviewMeta.hidden = true;
  reviewMeta.textContent = "";
}

async function runReview(event) {
  event.preventDefault();
  if (runningReview) return;
  if (!session) {
    openSignIn();
    return;
  }
  if (!diff.value.trim()) {
    diff.focus();
    reviewStatus("error", "Paste a diff before starting a review.");
    return;
  }
  const controller = new AbortController();
  runningReview = controller;
  updateReviewControls();
  resetReview();
  reviewStatus("running", "Reviewing patch…");

  const stream = document.createElement("pre");
  const text = document.createTextNode("");
  stream.className = "review-stream";
  stream.append(text);
  result.append(stream);

  try {
    const response = await api("/api/reviews/stream", {
      method: "POST",
      token: session.token,
      signal: controller.signal,
      body: { diff: diff.value, notes: notes.value.trim() || null },
    });
    await readReview(response, (item) => {
      if (controller.signal.aborted) return true;
      const { event: kind, data } = item;
      if (kind === "text" && typeof data.text === "string") {
        if (text.length + data.text.length > MAX_REVIEW_CHARS) throw new Error("Review is too large");
        text.appendData(data.text);
        result.hidden = false;
        lookup("review-empty").hidden = true;
      } else if (kind === "done") {
        finishReview(data, text.data);
        return true;
      } else if (kind === "error") {
        throw new ApiError(502, data.message || "The reviewer returned an error.");
      }
      return false;
    });
  } catch (error) {
    if (controller.signal.aborted) return;
    if (error instanceof ApiError && error.status === 401) {
      setSession(null);
      reviewStatus("error", "Your session ended. Sign in to run the review.");
    } else {
      const message = error instanceof ApiError ? error.message : "The review ended unexpectedly. Try again.";
      reviewStatus("error", text.length ? `Partial review. ${message}` : message);
    }
  } finally {
    if (runningReview === controller) {
      runningReview = null;
      updateReviewControls();
    }
  }
}

function stopReview() {
  if (!runningReview) return;
  runningReview.abort();
  runningReview = null;
  updateReviewControls();
  reviewStatus("stopped", result.hidden ? "Review stopped" : "Review stopped · partial review");
  lookup("run-review").focus();
}

lookup("sample").addEventListener("click", () => {
  diff.value = SAMPLE_DIFF;
  diff.focus();
  updateReviewControls();
});
diff.addEventListener("input", updateReviewControls);
lookup("sign-in").addEventListener("click", openSignIn);
lookup("sign-out").addEventListener("click", () => {
  stopReview();
  lookup("review-form").reset();
  resetReview();
  reviewStatus("idle", "Ready for a patch");
  setSession(null);
  lookup("sign-in").focus();
});
lookup("close-auth").addEventListener("click", () => authDialog.close());
lookup("auth-mode").addEventListener("click", () => setAuthMode(authMode === "login" ? "signup" : "login"));
authDialog.addEventListener("close", () => {
  if (!authDialog.open) {
    authRequest?.abort();
    password.value = "";
  }
});
authForm.addEventListener("submit", authenticate);
lookup("review-form").addEventListener("submit", runReview);
lookup("stop-review").addEventListener("click", stopReview);
upgrade.addEventListener("click", () => openBilling("checkout", "https://checkout.stripe.com"));
managePlan.addEventListener("click", () => openBilling("portal", "https://billing.stripe.com"));
