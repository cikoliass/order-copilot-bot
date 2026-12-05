import { useState } from "react";

const STEPS = [
  {
    id: "input",
    num: "Шаг 01",
    tab: "Повар отправляет заказ",
    title: "Голосом, текстом или в Mini App — как привык повар",
    copy: "Никаких новых приложений и сложных форм. Повар диктует голосовое или пишет в привычный чат Telegram, MAX, VK или WhatsApp на обычном кухонном языке.",
    bullets: [
      "Понимает разговорную речь, сленг и самоисправления",
      "Работает с голосовыми (OGG, MP3, WebM) через Yandex SpeechKit",
      "Отвечает мгновенно: сразу показывает индикатор обработки",
    ],
    badge: "Telegram · MAX · Входящее",
    lines: [
      { cls: "", left: "🎙 Голосовое · 0:11", right: "23:47" },
      { cls: "", left: "«На завтра: 3 кг розовых томатов, две пачки креметте и ящик колы»", right: "" },
    ],
  },
  {
    id: "match",
    num: "Шаг 02",
    tab: "AI-разбор и фасовки",
    title: "Сленг превращается в точные артикулы и килограммы",
    copy: "Бот сопоставляет разговорные названия с вашим прайс-листом, учитывает транслит брендов (Креметте → Cremette), падежи и коэффициенты фасовки.",
    bullets: [
      "Инвертированный поиск по каталогу за 1–2 мс",
      "Автопересчёт тары: 2 пачки × 2 кг = 4 кг",
      "Защита от подмены сортов (квашеная ≠ цветная капуста)",
    ],
    badge: "Сопоставление с прайсом 1С",
    lines: [
      { cls: "ok", left: "🟢 Томаты розовые свежие 1кг", right: "3 кг · 840 ₽" },
      { cls: "ok", left: "🟢 Сыр Cremette Professional (2 пач × 2 кг)", right: "4 кг · 4 800 ₽" },
      { cls: "ok", left: "🟢 Кола 0.33 стекло (1 ящ × 24 шт)", right: "24 шт · 2 640 ₽" },
    ],
  },
  {
    id: "control",
    num: "Шаг 03",
    tab: "Контроль ошибок",
    title: "Аномалии и стоп-лист подсвечиваются до отгрузки",
    copy: "Система проверяет остатки на складе, кратность упаковок и нетипичные объёмы. Если товара нет — сразу предлагает аналог в наличии.",
    bullets: [
      "🟢 Зелёный — позиция распознана и готова к отправке",
      "🟡 Жёлтый — аномальный объём или требуется уточнение",
      "🔴 Красный — нет на складе, предложен доступный аналог",
    ],
    badge: "Умная проверка корзины",
    lines: [
      { cls: "ok", left: "🟢 Томаты розовые · в наличии", right: "3 кг" },
      { cls: "warn", left: "🟡 Масло оливковое · обычно 1.5 л, сейчас 15 л", right: "Уточнить?" },
      { cls: "err", left: "🔴 Сливки Valio 33% · нет на складе", right: "Аналог: Petmol 33%" },
    ],
  },
  {
    id: "sync",
    num: "Шаг 04",
    tab: "Выгрузка в 1С и Б24",
    title: "Готовый «Заказ клиента» в 1С и сделка в Битрикс24",
    copy: "После подтверждения в чате или Mini App заказ мгновенно уходит в 1С:Fresh по OData и в Битрикс24 параллельно. При сбое сети срабатывает транзакционный Outbox.",
    bullets: [
      "Прямая выгрузка по GUID номенклатуры в 1С OData",
      "Автосоздание сделки с товарными позициями в Битрикс24",
      "Мгновенная PDF-фактура клиенту прямо в чат",
    ],
    badge: "Результат интеграции",
    lines: [
      { cls: "ok", left: "✅ 1С: Заказ клиента № ТД00-00412", right: "Проведён" },
      { cls: "ok", left: "✅ Битрикс24: Сделка Б24-891", right: "8 280 ₽" },
      { cls: "", left: "📄 Предварительная PDF-фактура", right: "Отправлена в чат" },
    ],
  },
];

export function Story() {
  const [active, setActive] = useState(0);
  const step = STEPS[active];

  return (
    <div className="stepper-shell">
      <div className="stepper-tabs" role="tablist" aria-label="Этапы работы">
        {STEPS.map((s, idx) => (
          <button
            key={s.id}
            type="button"
            role="tab"
            aria-selected={active === idx}
            className={"stepper-tab" + (active === idx ? " is-active" : "")}
            onClick={() => setActive(idx)}
          >
            <span className="stepper-num">{s.num}</span>
            <strong>{s.tab}</strong>
          </button>
        ))}
      </div>

      <div className="stepper-body" role="tabpanel">
        <div className="stepper-copy">
          <h3>{step.title}</h3>
          <p>{step.copy}</p>
          <ul className="stepper-bullets">
            {step.bullets.map((b) => (
              <li key={b}>{b}</li>
            ))}
          </ul>
          <a className="home-action" href="demo.html">
            Открыть интерактивное демо <span aria-hidden="true">→</span>
          </a>
        </div>

        <div className="stepper-preview">
          <span className="preview-badge">{step.badge}</span>
          <div className="preview-card">
            {step.lines.map((line, i) => (
              <div key={i} className={"preview-line " + line.cls}>
                <span>{line.left}</span>
                {line.right && <strong>{line.right}</strong>}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
