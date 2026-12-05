import { Media } from "./Media";
export function Examples({ id }) {
  return (
    <>
      {id === "anomaly" && (
        <section
          className="dm-example"
          id="example-anomaly"
          aria-labelledby="example-anomaly-title"
        >
          <h2 id="example-anomaly-title">Пример уточнения количества</h2>
          <Media id="V2">
            <div className="dm-stills">
              <figure>
                <figcaption>До вопроса повару</figcaption>
                <strong>Сливки 33% · 15 л</strong>
                <p>
                  В десять раз больше обычного. Оператор запрашивает
                  подтверждение.
                </p>
              </figure>
              <figure>
                <figcaption>После ответа «полтора литра»</figcaption>
                <strong>Сливки 33% · 1,5 л</strong>
                <p>
                  Оператор исправил количество. Вторая строка осталась прежней —
                  две шайбы моцареллы.
                </p>
              </figure>
            </div>
          </Media>
        </section>
      )}
      {id === "stock" && (
        <section
          className="dm-example"
          id="example-stock"
          aria-labelledby="example-stock-title"
        >
          <h2 id="example-stock-title">Пример согласованной замены</h2>
          <Media id="V3">
            <div className="dm-stills">
              <figure>
                <figcaption>Исходная позиция · SKU-8801</figcaption>
                <strong>Лосось 5+ кг · остаток 0</strong>
                <p>
                  Ресторан заказал четыре рыбы. На складе есть другой размер.
                </p>
              </figure>
              <figure>
                <figcaption>После согласования · SKU-8802</figcaption>
                <strong>Лосось 4–5 кг · 4 шт.</strong>
                <p>
                  Цена — 1 450 ₽/кг. Сумма заказа станет известна после
                  взвешивания.
                </p>
              </figure>
            </div>
          </Media>
        </section>
      )}
    </>
  );
}
