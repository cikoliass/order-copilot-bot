(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const form = byId("pilot-form");
  if (!form) return;
  const config = window.KLYUCH_CONFIG || {};
  const button = byId("pilot-submit");
  const note = byId("pilot-note");
  const status = byId("pilot-status");
  const contact = form.elements.contact;
  const endpoint = typeof config.pilotEndpoint === "string" && /^\/(?!\/)[a-zA-Z0-9/_-]+$/.test(config.pilotEndpoint)
    && ["http:", "https:"].includes(location.protocol) ? config.pilotEndpoint : "";
  const email = typeof config.pilotEmail === "string" && /^[^\s@?&#]+@[^\s@?&#]+\.[^\s@?&#]+$/.test(config.pilotEmail) ? config.pilotEmail : "";
  const phoneOrHandle = (value) => /^@[A-Za-z][A-Za-z0-9_]{3,31}$/.test(value)
    || (/^\+?[\d()\s.\-]+$/.test(value) && /^\d{7,15}$/.test(value.replace(/\D/g, "")));

  if (endpoint) {
    button.textContent = "Оставить заявку на пилот";
    note.textContent = "Заявка сохранится в локальной базе на этом компьютере. На стенде её сможет посмотреть оператор.";
  } else if (email) {
    button.textContent = "Подготовить письмо";
    note.textContent = "Откроется черновик письма на " + email + ". Отправьте его в своей почте.";
  }
  for (const [rawUrl, label, hosts] of [
    [config.telegramBotUrl, "Открыть бота в Telegram", ["t.me", "telegram.me"]],
    [config.maxBotUrl, "Открыть бота в MAX", ["max.ru"]]
  ]) {
    if (!rawUrl) continue;
    try {
      const url = new URL(rawUrl);
      if (url.protocol !== "https:" || !hosts.includes(url.hostname) || url.username || url.password || url.port || url.pathname.length < 2) continue;
      const link = document.createElement("a");
      link.href = url.href;
      link.textContent = label;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      const links = byId("live-bots");
      links.append(link);
      links.hidden = false;
    } catch { /* An incomplete URL is not a usable demo destination. */ }
  }

  let requestId = "";
  let submitted = false;
  form.addEventListener("input", (event) => {
    if (typeof event.target.setCustomValidity === "function") event.target.setCustomValidity("");
    form.dataset.state = "idle";
    event.target.removeAttribute("aria-invalid");
    requestId = "";
    submitted = false;
    button.disabled = false;
    status.textContent = "";
  });

  function saveDraft(text) {
    const blobUrl = URL.createObjectURL(new Blob(["\uFEFF" + text], { type: "text/plain;charset=utf-8" }));
    const anchor = document.createElement("a");
    anchor.href = blobUrl;
    anchor.download = "Заявка на пилот Ключ.txt";
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (button.disabled || submitted) return;
    const volume = form.elements.dailyOrders;
    if (volume.validity.badInput || volume.value && (!Number.isInteger(volume.valueAsNumber) || volume.valueAsNumber < 1 || volume.valueAsNumber > 100000)) volume.setCustomValidity("Введите целое число заказов от 1 до 100 000.");
    for (const field of [form.elements.name, form.elements.company]) {
      if (!field.value.trim()) field.setCustomValidity("Заполните это поле.");
    }
    contact.setCustomValidity(phoneOrHandle(contact.value.trim()) ? "" : "Введите номер телефона или ник Telegram в формате @username.");
    if (!form.checkValidity()) {
      const invalid = form.querySelector(":invalid");
      form.dataset.state = "invalid";
      invalid.setAttribute("aria-invalid", "true");
      status.textContent = invalid.validationMessage;
      invalid.focus();
      return;
    }
    const payload = {
      name: form.elements.name.value.trim(),
      company: form.elements.company.value.trim(),
      contact: contact.value.trim(),
      dailyOrders: form.elements.dailyOrders.value ? Number(form.elements.dailyOrders.value) : null
    };
    const content = ["Заявка на 14-дневный пилот «Ключа»", "", "Имя: " + payload.name, "Компания: " + payload.company,
      "Контакт: " + payload.contact, "Заказов в день: " + (payload.dailyOrders ?? "не указано")].join("\n");
    if (!endpoint) {
      if (email) {
        location.href = "mailto:" + email + "?subject=" + encodeURIComponent("Пилот «Ключа»") + "&body=" + encodeURIComponent(content);
        status.textContent = "Отправьте подготовленное письмо в своём почтовом приложении.";
      } else {
        saveDraft(content);
        status.textContent = "Заявка подготовлена для скачивания. Передайте файл команде проекта.";
      }
      return;
    }
    if (!requestId) {
      const bytes = new Uint8Array(16);
      crypto.getRandomValues(bytes);
      requestId = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
    }
    button.disabled = true;
    for (const field of form.querySelectorAll("input")) field.readOnly = true;
    form.dataset.state = "pending";
    form.setAttribute("aria-busy", "true");
    status.textContent = "Сохраняем заявку…";
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(endpoint, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...payload, requestId }), signal: controller.signal });
      if (!response.ok || (await response.json()).accepted !== true) throw new Error("Request was not acknowledged.");
      form.reset();
      submitted = true;
      form.dataset.state = "success";
      status.textContent = "Заявка сохранена на этом компьютере";
    } catch {
      form.dataset.state = "failure";
      status.textContent = "Подтверждение не получено. Поля сохранены на экране, можно повторить отправку.";
    } finally {
      clearTimeout(timeout);
      form.removeAttribute("aria-busy");
      button.disabled = submitted;
      for (const field of form.querySelectorAll("input")) field.readOnly = false;
    }
  });
})();
