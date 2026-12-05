import { useState } from "react";
import { plans, calculate, money, number, ratio } from "./pricing";

const fields = [
  {
    id: "order-count",
    output: "order-value",
    label: "Заказов в месяц",
    min: 300,
    max: 15000,
    step: 100,
    display: (n) => number.format(n),
  },
  {
    id: "order-minutes",
    output: "minute-value",
    label: "Ввод одного заказа",
    min: 4,
    max: 10,
    step: 0.5,
    display: (n) => number.format(n) + " мин",
  },
  {
    id: "operator-salary",
    output: "salary-value",
    label: "Оператору на руки в месяц",
    min: 70000,
    max: 110000,
    step: 1000,
    display: money,
  },
];
const plural = new Intl.PluralRules("ru");
const daysText = { one: "день", few: "дня", many: "дней", other: "дней" };
const descriptions = [
  "MAX или Telegram. Голос и текст, подбор товаров и фасовок, выгрузка черновика заказа.",
  "Всё из «Старта», плюс оба мессенджера и почта. Проверка остатков и необычных объёмов, подсказки по регулярным позициям.",
  "Всё из «Бизнеса», плюс несколько складов и юрлиц, словарь сети, выделенный контур и приоритетная поддержка.",
];
export function Commerce() {
  const [values, setValues] = useState([3500, 6, 90000]);
  const [minimum, setMinimum] = useState(1);
  const { plan, hours, gross, net, months } = calculate(...values, minimum);
  const days = Math.max(1, Math.round(months * 30));
  return (
    <>
      <section
        className="biz-section"
        id="calculator"
        aria-labelledby="calc-heading"
      >
        <div className="wrap">
          <p className="eyebrow">Экономика</p>
          <h2 className="biz-title" id="calc-heading">
            Сколько времени
            <br />
            вернётся команде?
          </h2>
          <div className="calc-layout">
            <form
              onSubmit={(e) => e.preventDefault()}
              className="calc-inputs"
              id="cost-inputs"
              aria-label="Параметры расчёта"
            >
              {fields.map((field, i) => {
                const value = values[i];
                const display = field.display(value);
                return (
                  <div className="calc-field" key={field.id}>
                    <label htmlFor={field.id}>{field.label}</label>
                    <output htmlFor={field.id} id={field.output}>
                      {display}
                    </output>
                    <input
                      id={field.id}
                      type="range"
                      min={field.min}
                      max={field.max}
                      step={field.step}
                      value={value}
                      aria-valuetext={display}
                      style={{
                        "--filled":
                          ((value - field.min) / (field.max - field.min)) *
                            100 +
                          "%",
                      }}
                      onChange={(event) =>
                        setValues(
                          values.map((n, j) =>
                            j === i ? Number(event.target.value) : n,
                          ),
                        )
                      }
                    />
                    <div className="calc-limits" aria-hidden="true">
                      <span>{field.display(field.min)}</span>
                      <span>{field.display(field.max)}</span>
                    </div>
                  </div>
                );
              })}
              <label className="calc-select" htmlFor="needed-plan">
                Какие функции нужны?
                <select
                  id="needed-plan"
                  value={minimum}
                  onChange={(e) => setMinimum(Number(e.target.value))}
                >
                  <option value="0">Один канал, голос и текст</option>
                  <option value="1">
                    Оба мессенджера, остатки и проверка объёма
                  </option>
                  <option value="2">Несколько складов или юрлиц</option>
                </select>
              </label>
            </form>
            <div className="calc-result" aria-live="polite" aria-atomic="true">
              <p className="calc-caption">
                Высвобождённое время команды за месяц
              </p>
              <p className="calc-hours">
                <span id="hours-saved">{number.format(hours)}</span>{" "}
                <small>ч</small>
              </p>
              <p className="calc-fte" style={{ margin: "-8px 0 18px", fontSize: "0.88rem", opacity: 0.85 }}>
                ≈ {ratio.format(hours / 168)} полных ставок операторов (по 168 раб. ч/мес)
              </p>
              <dl className="calc-ledger">
                <div>
                  <dt>Оценка стоимости этого времени</dt>
                  <dd id="gross-saving">{money(gross)}</dd>
                </div>
                <div>
                  <dt id="tariff-label">
                    Тариф «{plan.name}»
                    {plan.packages ? " + пакеты (" + plan.packages + ")" : ""}
                  </dt>
                  <dd id="tariff-cost">{money(plan.total)}</dd>
                </div>
                <div className="calc-total">
                  <dt>После оплаты тарифа</dt>
                  <dd id="net-saving" key={net} className="value-change">
                    {money(net)}
                  </dd>
                </div>
              </dl>
              <p className="calc-payback" id="payback-time">
                {months
                  ? "Окупаемость подключения — " +
                    ratio.format(months) +
                    " мес. (≈ " +
                    days +
                    " " +
                    daysText[plural.select(days)] +
                    ")."
                  : "Не окупается при этих условиях"}
              </p>
              <p className="calc-payback" id="roi-value">
                Стоимость высвобожденного времени к цене тарифа —{" "}
                {ratio.format(gross / plan.total)}×.
              </p>
            </div>
          </div>
          <p className="model-note">
            Расчёт предполагает, что 70% времени ручного ввода можно вернуть
            команде. Пилот покажет фактическую долю.
          </p>
          <p className="model-note">
            Для демо выбираем самый доступный тариф с нужными функциями. Каждая
            начатая тысяча заказов сверх лимита стоит 5 000 ₽. При равной цене
            берём старший тариф.
          </p>
          <details className="calc-method">
            <summary>Как устроен расчёт</summary>
            <p>
              За основу взяты 176 рабочих часов в месяц, коэффициенты 0,87 и
              1,302 для пересчёта зарплаты в затраты работодателя. Это оценка
              стоимости высвобожденного времени. Фактический эффект измеряется
              на пилоте.
            </p>
            <p id="subscription-share">
              Доля подписки в пересчёте на один заказ —{" "}
              {ratio.format(plan.total / values[0])} ₽.
            </p>
            <p>
              Окупаемость в месяцах равна стоимости подключения (80 000 ₽),
              делённой на оценку стоимости времени после оплаты тарифа. Для
              пересчёта в дни принимаем месяц за 30 дней.
            </p>
          </details>
        </div>
      </section>

      <section
        className="biz-section tariff-section"
        id="pricing"
        aria-labelledby="tariff-heading"
      >
        <div className="wrap">
          <p className="eyebrow">Тарифы</p>
          <h2 className="biz-title" id="tariff-heading">
            От одного канала
            <br />
            до нескольких складов.
          </h2>
          <div className="tariff-list">
            {plans.map((option, i) => (
              <article
                key={option.name}
                className="tariff-row"
                data-recommended={option.name === plan.name}
              >
                <div>
                  <h3>{option.name}</h3>
                  <p className="tariff-limit">
                    До {number.format(option.orders)} заказов в месяц
                  </p>
                </div>
                <p className="tariff-desc">{descriptions[i]}</p>
                <p className="tariff-price">
                  {money(option.price)}
                  <small>в месяц</small>
                  {option.name === plan.name && (
                    <small className="tariff-pick">По вашему расчёту</small>
                  )}
                </p>
              </article>
            ))}
          </div>
          <p className="tariff-terms">
            Подключение к 1С и настройка прайса — 80 000 ₽ однократно после
            пилота, если решите продолжить. Пилот на 14 дней — 0 ₽.
          </p>
        </div>
      </section>
    </>
  );
}
