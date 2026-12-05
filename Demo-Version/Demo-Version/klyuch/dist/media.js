(() => {
  "use strict";

  // Укажите имена утверждённых файлов относительно dist/assets/media/.
  const assets = {
    H1: { type: "image", file: "", caption: "Сообщение повара в Telegram", alt: "Повар заказывает две пачки Cremette." },
    H2: { type: "image", file: "", caption: "Строка заказа в 1С", alt: "Cremette, две упаковки по два килограмма. Всего четыре килограмма." },
    V1: { type: "video", file: "", poster: "", captions: "", caption: "Один заказ от сообщения до черновика" },
    A1: { type: "audio", file: "", transcript: "", caption: "Голосовое сообщение повара" },
    S1: { type: "image", file: "", caption: "Сообщение ресторана в Telegram", alt: "Повар заказывает томаты, Cremette и мешок картофеля." },
    S2: { type: "image", file: "", caption: "Черновик заказа в 1С", alt: "В документе три позиции. Для Cremette указаны две упаковки по два килограмма." },
    "S2-crop": { type: "image", file: "", caption: "Строка Cremette крупным планом", alt: "SKU-2089. Две упаковки по два килограмма, всего четыре килограмма." },
    S3: { type: "image", file: "", caption: "До уточнения", alt: "В заказе 15 литров сливок при обычном объёме 1,5 литра." },
    S4: { type: "image", file: "", caption: "После уточнения", alt: "Оператор исправил сливки на 1,5 литра. Моцарелла — две штуки." },
    V2: { type: "video", file: "", poster: "", captions: "", caption: "Как оператор уточняет объём сливок" },
    S5: { type: "image", file: "", caption: "Остаток до замены", alt: "На складе закончился охлаждённый лосось размера 5+ кг." },
    S6: { type: "image", file: "", caption: "Согласованная замена", alt: "Четыре рыбы размера 4–5 кг по 1 450 рублей за килограмм. Итог зависит от фактического веса." },
    V3: { type: "video", file: "", poster: "", captions: "", caption: "Как оператор согласовывает замену лосося" },
    S7: { type: "image", file: "", approved: false, caption: "Запись в Битрикс24", alt: "Результат передачи подтверждённого заказа в Битрикс24." },
    S8: { type: "image", file: "", approved: false, caption: "Заказ по фотографии", alt: "Исходная фотография и распознанные позиции заказа." },
    S9: { type: "image", file: "", approved: false, caption: "Заказ в MAX", alt: "Сообщение ресторана в MAX и соответствующая строка заказа." }
  };

  // Each file is local. Empty entries leave the immediately visible teaching frame alone.
  const directory = "assets/media/";
  const active = new Set(Object.keys(assets).filter(id => {
    const asset = assets[id];
    return asset.file && asset.approved !== false
      && (asset.type !== "video" || (asset.poster && asset.captions))
      && (asset.type !== "audio" || asset.transcript.trim());
  }));
  const mounted = new WeakSet();

  function readyEvent(element, name) {
    return new Promise((resolve, reject) => {
      element.addEventListener(name, resolve, { once: true });
      element.addEventListener("error", reject, { once: true });
    });
  }

  function imageFile(file, alt) {
    const image = new Image();
    image.alt = alt;
    const ready = readyEvent(image, "load");
    image.src = directory + file;
    return { element: image, ready };
  }

  function player(asset) {
    const element = document.createElement(asset.type);
    element.preload = "auto";
    element.controls = true;
    element.setAttribute("aria-label", asset.caption);
    const ready = [readyEvent(element, "canplay")];
    if (asset.type === "video") {
      element.playsInline = true;
      const poster = imageFile(asset.poster, "");
      ready.push(poster.ready);
      element.poster = poster.element.src;
      const track = document.createElement("track");
      track.kind = "captions";
      track.srclang = "ru";
      track.label = "Русские субтитры";
      track.default = true;
      ready.push(readyEvent(track, "load"));
      track.src = directory + asset.captions;
      element.append(track);
      track.track.mode = "showing";
    }
    element.src = directory + asset.file;
    return { element, ready: Promise.all(ready) };
  }

  async function prepare(id) {
    if (!active.has(id)) return null;
    const asset = assets[id];
    const media = asset.type === "image" ? imageFile(asset.file, asset.alt) : player(asset);
    try {
      await media.ready;
      return { ...asset, element: media.element };
    } catch {
      return null;
    }
  }

  async function mount(slot, asset) {
    mounted.add(slot);
    const media = await prepare(slot.dataset.media);
    if (!media) return;
    if (!slot.isConnected) return;
    const figure = document.createElement("figure");
    figure.className = "approved-media";
    const caption = document.createElement("figcaption");
    caption.textContent = asset.caption;
    figure.append(media.element, caption);
    const fallback = Array.from(slot.querySelectorAll("[data-media-fallback]"))
      .filter(node => node.closest("[data-media]") === slot && !node.hidden);
    const transcript = slot.querySelector("[data-media-transcript]");
    const sample = transcript?.textContent;
    if (asset.type === "audio") {
      if (transcript) transcript.textContent = asset.transcript;
      else {
        const text = document.createElement("p");
        text.textContent = asset.transcript;
        figure.append(text);
      }
    }
    fallback.forEach(node => { node.hidden = true; });
    slot.prepend(figure);
    media.element.addEventListener("error", () => {
      figure.remove();
      fallback.forEach(node => { node.hidden = false; });
      if (asset.type === "audio" && transcript) transcript.textContent = sample;
    }, { once: true });
  }

  function refresh(root = document) {
    if (!active.size) return;
    root.querySelectorAll("[data-media]").forEach(slot => {
      const id = slot.dataset.media;
      if (active.has(id) && !mounted.has(slot) && !slot.closest("[hidden]")) mount(slot, assets[id]);
    });
  }

  window.KlyuchMedia = { refresh, prepare };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => refresh(), { once: true });
  else refresh();
})();
