import {
  useEffect,
  useLayoutEffect,
  useReducer,
  useRef,
  useState,
} from "react";
import { createRoot } from "react-dom/client";
import { cases, catalog } from "./orders";
import { newOrder, reduceOrder } from "./demo-state";
import { Media } from "./Media";
import { Examples } from "./Examples";

const names = {
  voice: "Голос с кухни",
  anomaly: "Ошибка в объёме",
  stock: "Замена товара",
};
const symbols = {
  voice: "M3 10v4m4-8v12m5-16v20m5-16v12m4-8v4",
  anomaly: "M12 3 2 21h20ZM12 9v5m0 3v.5",
  stock: "M3 8h16m-4-4 4 4-4 4M21 16H5m4-4-4 4 4 4",
};
const number = (n) => n.toLocaleString("ru-RU");
const isFinal = (s) => ["cancelled", "declined", "done"].includes(s.phase);
function label(s) {
  if (s.phase === "message") return "Ожидает разбора";
  if (isFinal(s))
    return {
      done: "Проведён",
      declined: "Замена отклонена",
      cancelled: "Отменён",
    }[s.phase];
  return s.resolved
    ? "Черновик"
    : s.asked
      ? "Ответ получен"
      : "Требует проверки";
}
function Action({ id, run, quiet = false, children }) {
  return (
    <button
      type="button"
      className={quiet ? "dm-quiet" : "dm-primary"}
      data-action={id}
      onClick={() => run(id)}
    >
      {children}
    </button>
  );
}
function Bubble({ author, time, operator = false, children, reply = false }) {
  return (
    <div
      className={
        "dm-bubble" +
        (operator ? " dm-bot" : "") +
        (reply ? " dm-incoming" : "")
      }
      tabIndex={reply ? -1 : undefined}
      data-reply={reply || undefined}
    >
      <div className="dm-author">{author}</div>
      {children}
      <span className="dm-time">{time}</span>
    </div>
  );
}
function Chat({ s, run }) {
  const c = cases[s.id];
  return (
    <section className="dm-chat" aria-label="Учебный чат Telegram">
      <header className="dm-chat-head">
        <span className="dm-telegram" aria-hidden="true">
          <svg viewBox="0 0 24 24">
            <path d="M3 11 21 4l-3 16-6-5-3 3 .6-5L17 7l-8 5z" />
          </svg>
        </span>
        <div>
          <h2>Telegram</h2>
          <p>Чат с рестораном</p>
        </div>
      </header>
      <div className="dm-conversation" id="dm-conversation">
        <Bubble author="Повар" time={c.time}>
          {s.id === "voice" ? (
            <Media id="A1">
              <div className="dm-audio">
                <img
                  width="160"
                  height="36"
                  src="assets/voice-to-rows.svg"
                  alt=""
                />
                <small>Образец голосового · расшифровка</small>
              </div>
              <p>
                На завтра три кило розовых томатов,{" "}
                <mark className={s.phase === "draft" ? "word-match" : ""}>
                  две пачки креметте
                </mark>{" "}
                и мешок картошки.
              </p>
            </Media>
          ) : (
            <p>{c.message}</p>
          )}
        </Bubble>
        {s.asked && (
          <>
            <Bubble operator author="Оператор" time={c.time}>
              <p>{c.question}</p>
            </Bubble>
            <Bubble reply author="Повар" time={c.time}>
              <p>
                {s.keep
                  ? "Всё верно, нужны именно 15 литров. Завтра банкет."
                  : c.reply}
              </p>
            </Bubble>
            {s.id === "anomaly" && !s.resolved && !isFinal(s) && (
              <Action id="switch-reply" run={run} quiet>
                Другой ответ повара · {s.keep ? "1,5" : "15"} л
              </Action>
            )}
          </>
        )}
        {s.id === "voice" && <Media id="S1" />}
      </div>
      <div className="dm-chat-foot">Учебная переписка</div>
    </section>
  );
}

function Lines({ s }) {
  return (
    <table className="dm-lines" aria-label="Позиции заказа">
      <colgroup>
        <col style={{ width: "64%" }} />
        <col />
      </colgroup>
      <thead>
        <tr>
          <th>Номенклатура</th>
          <th>Количество</th>
        </tr>
      </thead>
      <tbody>
        {s.items.map(({ key, qty }, i) => {
          const product = catalog[key];
          const cream = s.id === "anomaly" && i === 0;
          return (
            <tr key={i} className={!s.resolved && i === 0 ? "dm-tr-alert" : ""}>
              <td>
                <span className={key === "salmonMedium" ? "changed-item" : ""}>
                  {product.name}
                  {product.kg && ", " + product.kg + " кг"}
                </span>
                <span className="dm-sku">
                  SKU-{product.sku}
                  {key === "salmon" && " · Остаток 0"}
                </span>
                {key === "salmonMedium" && (
                  <small className="dm-qty-hint">
                    Вместо SKU-8801 · лосось 5+ кг
                  </small>
                )}
                {key === "creamCheese" && s.phase === "draft" && (
                  <details className="dm-match">
                    <summary>Почему эта позиция?</summary>
                    <p>
                      «Две пачки креметте» совпали со строкой прайса ресторана.
                      Одна упаковка весит 2 кг, две — 4 кг.
                    </p>
                    <Media id="S2-crop" />
                  </details>
                )}
              </td>
              <td>
                <span className={cream && s.resolved ? "changed-amount" : ""}>
                  {number(qty)}&nbsp;{product.unit}
                </span>
                {cream && (
                  <small className="dm-change">
                    {s.resolved
                      ? s.keep
                        ? "Объём подтверждён"
                        : "Было 15 л"
                      : "В сообщении"}
                  </small>
                )}
                {product.kg && (
                  <small
                    className={
                      "dm-qty-hint" +
                      (key === "creamCheese" ? " pack-reveal" : "")
                    }
                  >
                    {product.kg} кг × {number(qty)} = {number(qty * product.kg)}{" "}
                    кг
                  </small>
                )}
                {key === "salmonMedium" && (
                  <small className="dm-qty-hint">1 450 ₽/кг</small>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
function OrderNote({ s }) {
  const c = cases[s.id];
  if (s.phase === "done")
    return (
      <div className="dm-note dm-success">
        В учебной 1С проведён заказ № {c.document}. В Битрикс24 создана учебная
        карточка заказа.
      </div>
    );
  if (s.phase === "declined" || s.phase === "cancelled")
    return (
      <div className="dm-note">
        {s.phase === "declined"
          ? "Оператор отклонил замену. Исходного лосося нет в наличии."
          : "Оператор отменил заказ."}{" "}
        Черновик закрыт без передачи в 1С и Битрикс24.
      </div>
    );
  if (s.resolved)
    return (
      <div className="dm-note">
        {s.note ||
          (s.keep
            ? "Повар подтвердил 15 л для банкета. Оператор сохранил исходный объём."
            : c.resolution || c.explanation)}
      </div>
    );
  if (s.id === "stock")
    return (
      <div className="dm-warning">
        <b>Доступная замена · SKU-8802</b>
        <div className="stock-offer">
          <strong>Лосось 4–5 кг</strong>
          <strong>1 450 ₽/кг</strong>
        </div>
        <p>
          {s.asked
            ? "Повар согласен на четыре рыбы. Примените замену в черновике."
            : "В заказе четыре рыбы. Согласуйте другой размер с поваром."}
        </p>
      </div>
    );
  return (
    <div className="dm-warning">
      <b>«Ключ» отметил необычный объём</b>
      <div className="dm-compare">
        <span>
          <small>В сообщении</small>15 л
        </span>
        <span>
          <small>Обычно</small>1,5 л
        </span>
      </div>
      <p>
        {s.asked
          ? s.keep
            ? "Повар подтвердил 15 л для банкета."
            : "Повар уточнил количество. Внесите 1,5 л в строку сливок."
          : "В десять раз больше обычного. Уточните количество перед подтверждением."}
      </p>
    </div>
  );
}
function Edit({ s, save }) {
  const [reason, setReason] = useState("quantity");
  const [line, setLine] = useState(0);
  const product = catalog[s.items[line].key],
    alt = catalog[product.alternate];
  const changeReason = (r) => {
    setReason(r);
    if (r === "pack" && !product.kg)
      setLine(s.items.findIndex((x) => catalog[x.key].kg));
  };
  function submit(e) {
    e.preventDefault();
    const field = e.currentTarget.elements.amount;
    if (field && !field.validity.valid) {
      field.setCustomValidity(
        "Введите положительное количество в указанной единице.",
      );
      field.reportValidity();
      return;
    }
    save({ type: "save", line, reason, qty: field?.valueAsNumber });
  }
  return (
    <form id="dm-edit-form" className="dm-edit" noValidate onSubmit={submit}>
      <label>
        Причина правки
        <select
          name="reason"
          value={reason}
          onChange={(e) => changeReason(e.target.value)}
        >
          <option value="quantity">Неверное количество</option>
          <option value="sku">Неверный товар (SKU)</option>
          <option value="pack">Неверная фасовка</option>
        </select>
      </label>
      <div className="dm-fields">
        <label>
          Позиция
          <select
            name="line"
            value={line}
            onChange={(e) => setLine(Number(e.target.value))}
          >
            {s.items.map(
              ({ key }, i) =>
                (reason !== "pack" || catalog[key].kg) && (
                  <option value={i} key={i}>
                    {catalog[key].name}
                  </option>
                ),
            )}
          </select>
        </label>
        {reason === "quantity" ? (
          <label>
            Новое количество, {product.unit}
            <input
              key={line}
              name="amount"
              type="number"
              required
              defaultValue={s.items[line].qty}
              min={product.unit === "кг" ? 0.01 : 1}
              step={product.unit === "кг" ? 0.01 : 1}
              max="99999"
              onInput={(e) => e.target.setCustomValidity("")}
            />
          </label>
        ) : (
          <label>
            Заменить на
            <select name="replacement">
              <option>
                {alt.name} · SKU-{alt.sku}
                {alt.kg && " · " + alt.kg + " кг"}
              </option>
            </select>
          </label>
        )}
      </div>
    </form>
  );
}
function Actions({ s, run }) {
  const act = (id, text, quiet = false) => (
    <Action id={id} run={run} quiet={quiet}>
      {text}
    </Action>
  );
  if (s.phase === "message") return act("parse", "Разобрать сообщение");
  if (isFinal(s)) return act("restart", "Пройти ещё раз");
  if (s.editing)
    return (
      <>
        <button className="dm-primary" type="submit" form="dm-edit-form">
          Сохранить правку
        </button>
        {act("close-edit", "Вернуться", true)}
      </>
    );
  const apply =
    s.id === "stock"
      ? "Применить замену"
      : s.keep
        ? "Оставить 15 л"
        : "Применить 1,5 л";
  return (
    <>
      {s.resolved
        ? act("confirm", "Подтвердить заказ")
        : s.asked
          ? act("apply", apply)
          : act("ask", cases[s.id].action)}
      {s.id === "stock" &&
        !s.resolved &&
        act("decline", "Отклонить замену", true)}
      {s.id === "voice" && act("edit", "Исправить позицию", true)}
      {act("cancel", "Отменить заказ", true)}
    </>
  );
}
function Workspace({ id, restart }) {
  const [s, dispatch] = useReducer(reduceOrder, id, newOrder);
  const actions = useRef(null),
    main = useRef(null),
    focusNext = useRef("");
  function run(type) {
    if (type === "restart") {
      restart(true);
      return;
    }
    focusNext.current = type;
    dispatch({ type });
  }
  useLayoutEffect(() => {
    if (!focusNext.current) return;
    const mobileReply =
      focusNext.current === "ask" && matchMedia("(max-width:670px)").matches;
    const target = s.editing
      ? main.current.querySelector('[name="reason"]')
      : mobileReply
        ? main.current.querySelector("[data-reply]")
        : actions.current.querySelector("button");
    target?.focus({ preventScroll: !mobileReply && !s.editing });
    focusNext.current = "";
  }, [s]);
  const screen =
    id === "voice"
      ? "S2"
      : id === "stock"
        ? s.resolved
          ? "S6"
          : "S5"
        : s.resolved && !s.keep
          ? "S4"
          : "S3";
  return (
    <div ref={main}>
      <div className="dm-workspace" data-scenario={id}>
        <Chat s={s} run={run} />
        <section className="dm-document" aria-labelledby="dm-doc-title">
          <header className="dm-doc-head">
            <div>
              <p className="dm-doc-context">1С · Рабочее место оператора</p>
              <h2 id="dm-doc-title">Заказ покупателя</h2>
            </div>
            <span
              className="dm-status"
              id="dm-status"
              data-tone={
                s.phase === "done"
                  ? "ok"
                  : !s.resolved && !isFinal(s)
                    ? "warn"
                    : ""
              }
            >
              {label(s)}
            </span>
          </header>
          <div className="dm-doc-body" id="dm-doc-body">
            {s.phase === "message" ? (
              <div className="dm-empty">
                <span aria-hidden="true" className="sheet-glyph"></span>
                <h3>Пока без позиций</h3>
                <p>
                  Разберите сообщение, чтобы сопоставить товары с прайсом
                  ресторана.
                </p>
              </div>
            ) : (
              <>
                {id === "voice" && s.phase === "draft" && (
                  <div className="dm-draft-sign">
                    <img src="assets/voice-to-rows.svg" alt="" />
                    Голосовое разобрано · 3 позиции
                  </div>
                )}
                <Lines s={s} />
                {id === "stock" && s.resolved && (
                  <p className="dm-weight">
                    Согласовано 4 рыбы. Итоговый вес и сумма — после
                    взвешивания.
                  </p>
                )}
                <OrderNote s={s} />
                {s.editing && (
                  <Edit
                    s={s}
                    save={(a) => {
                      focusNext.current = "save";
                      dispatch(a);
                    }}
                  />
                )}
                <Media key={screen} id={screen} />
              </>
            )}
          </div>
          <div className="dm-actionbar" id="dm-actionbar" ref={actions}>
            <Actions s={s} run={run} />
          </div>
        </section>
      </div>
      <aside className="dm-bottom">
        <button
          className="dm-quiet"
          id="dm-restart"
          onClick={() => restart(true)}
        >
          ↺ Начать заново
        </button>
        <p>Все сообщения, остатки и документы демонстрационные.</p>
        <a href="index.html#pilot">Попробовать на своём прайсе</a>
      </aside>
      <Examples id={id} />
      <span className="dm-sr" role="status">
        {label(s)}.{" "}
        {s.asked && !s.resolved
          ? "Ответ повара получен."
          : s.phase === "draft" && s.resolved
            ? s.keep
              ? "Согласовано 15 л."
              : cases[id].resolution || cases[id].explanation
            : ""}
      </span>
    </div>
  );
}
function fromUrl() {
  const id = new URLSearchParams(location.search).get("case");
  return Object.hasOwn(cases, id) ? id : "voice";
}
function Demo() {
  const [id, setId] = useState(fromUrl),
    [session, setSession] = useState(0);
  const focus = useRef(false);
  const reset = (moveFocus = false) => {
    focus.current = moveFocus;
    setSession((n) => n + 1);
  };
  useLayoutEffect(() => {
    if (focus.current) {
      document.querySelector("#dm-actionbar button")?.focus();
      focus.current = false;
    }
  }, [session]);
  useEffect(() => {
    const pop = () => {
      setId(fromUrl());
      reset();
    };
    window.addEventListener("popstate", pop);
    return () => window.removeEventListener("popstate", pop);
  }, []);
  function select(e, next) {
    if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
    e.preventDefault();
    if (next === id) return;
    try {
      history.pushState(null, "", e.currentTarget.href);
    } catch {
      location.href = e.currentTarget.href;
      return;
    }
    setId(next);
    reset();
  }
  return (
    <>
      <nav className="dm-cases" aria-label="Сценарии заказов">
        {Object.entries(names).map(([key, name]) => (
          <a
            key={key}
            className="dm-case"
            data-case={key}
            aria-current={id === key ? "page" : undefined}
            href={"?case=" + key}
            onClick={(e) => select(e, key)}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d={symbols[key]} />
            </svg>
            {name}
          </a>
        ))}
      </nav>
      <Workspace key={id + session} id={id} restart={reset} />
    </>
  );
}
createRoot(document.getElementById("demo-view")).render(<Demo />);
