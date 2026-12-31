// The messages under form fields, as the DOM has them: the server's are rendered by the page
// (FormField or its own `.invalid-feedback`), the browser's reason is added here.

export type FormControl = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

const OWN = "data-validation-message";

export function isFormControl(target: EventTarget | null): target is FormControl {
  return target instanceof HTMLInputElement || target instanceof HTMLSelectElement || target instanceof HTMLTextAreaElement;
}

/** The part of the page one field's messages sit in: its FormField, else the control's parent. */
export function fieldContainer(element: Element): HTMLElement {
  return element.closest<HTMLElement>("[data-form-field]") ?? element.parentElement!;
}

export function messagesIn(container: HTMLElement): HTMLElement[] {
  // A bare parent can hold other fields too, so only its own messages count.
  const selector = container.hasAttribute("data-form-field") ? ".invalid-feedback" : ":scope > .invalid-feedback";
  return [...container.querySelectorAll<HTMLElement>(selector)];
}

/** Why the browser refuses the value, in our words where its own are vague. */
function reason(control: FormControl): string {
  if (control.validity.typeMismatch && control.type === "url") {
    return "Enter a full address, starting with https://";
  }
  if (control.validity.typeMismatch && control.type === "email") {
    return "Enter an email address, for example wiki@lists.almalinux.org";
  }
  return control.validationMessage;
}

function isRefused(control: FormControl): boolean {
  return control.classList.contains("is-invalid") && control.willValidate && !control.validity.valid;
}

/** What the page itself shows: with such a message up, the browser's reason would be a second one. */
function hasPageMessage(messages: HTMLElement[]): boolean {
  return messages.some((message) => !message.hasAttribute(OWN) && !message.classList.contains("d-none"));
}

export function dropSpareReason(container: HTMLElement): void {
  const messages = messagesIn(container);
  if (hasPageMessage(messages)) {
    messages.find((message) => message.hasAttribute(OWN))?.remove();
  }
}

let messageCount = 0;

/**
 * Show the browser's reason in the field's error place, unless the page already says something there.
 * With `announce`, for a field the user is done with, words that changed since they were last
 * announced are announced again.
 */
export function syncReason(control: FormControl, { announce = false }: { announce?: boolean } = {}): void {
  const container = fieldContainer(control);
  const inFormField = container.hasAttribute("data-form-field");
  const messages = messagesIn(container);
  const own = messages.find((message) => message.hasAttribute(OWN) && (inFormField || message.dataset.for === control.name));
  const refused = inFormField
    ? [...container.querySelectorAll<FormControl>("input, select, textarea")].find(isRefused)
    : isRefused(control) ? control : undefined;

  if (!refused || hasPageMessage(messages)) {
    if (own) {
      own.remove();
      if (!inFormField) {
        describe(control, own.id, false);
      }
    }
    return;
  }
  const message = own ?? document.createElement("div");
  if (!own) {
    message.className = "invalid-feedback d-block";
    message.setAttribute(OWN, "");
    message.dataset.for = control.name;
    message.id = `field-reason-${++messageCount}`;
    if (inFormField) {
      container.append(message);
    } else {
      (control.closest(".input-group") ?? control).after(message);
    }
  }
  const text = reason(refused);
  if (message.textContent !== text) {
    message.textContent = text;
  }
  // AdminLTE's live region speaks a message when it is added to the page, not when its words change.
  if (!own || (announce && message.dataset.spoken !== text)) {
    message.dataset.spoken = text;
    own?.replaceWith(own.cloneNode(true));
  }
  // FormField ties its messages to its controls itself.
  if (!inFormField) {
    describe(control, message.id, true);
  }
}

function describe(control: FormControl, messageId: string, invalid: boolean): void {
  const ids = (control.getAttribute("aria-describedby") ?? "").split(" ").filter((id) => id && id !== messageId);
  if (invalid) {
    ids.push(messageId);
    control.setAttribute("aria-invalid", "true");
  } else {
    control.removeAttribute("aria-invalid");
  }
  if (ids.length) {
    control.setAttribute("aria-describedby", ids.join(" "));
  } else {
    control.removeAttribute("aria-describedby");
  }
}

/**
 * The field was edited, so what the server said about its old value goes. Hidden rather than
 * removed: the element is the page's.
 */
export function answerServerMessages(target: Element): void {
  const container = fieldContainer(target);
  // A page that recomputes its errors while the user types takes care of them itself.
  if (container.closest("[data-live-errors]")) {
    return;
  }
  for (const message of messagesIn(container)) {
    if (!message.hasAttribute(OWN) && message.classList.contains("d-block")) {
      message.classList.replace("d-block", "d-none");
      message.dataset.answered = "";
    }
  }
}

/** A new refusal may repeat a message an edit had hidden. */
export function restoreServerMessages(form: Element): void {
  for (const message of form.querySelectorAll<HTMLElement>(".invalid-feedback[data-answered]")) {
    message.classList.replace("d-none", "d-block");
    delete message.dataset.answered;
  }
}
