export const catalog = {
  tomato: {
    sku: "1042",
    name: "Томаты розовые Бакинские",
    unit: "кг",
    alternate: "tomatoVine",
  },
  tomatoVine: {
    sku: "1048",
    name: "Томаты розовые на ветке",
    unit: "кг",
    alternate: "tomato",
  },
  creamCheese: {
    sku: "2089",
    name: "Сыр творожный Cremette Professional",
    unit: "уп.",
    kg: 2,
    alternate: "creamCheeseSmall",
  },
  creamCheeseSmall: {
    sku: "2091",
    name: "Сыр творожный Cremette, малая упаковка",
    unit: "уп.",
    kg: 1,
    alternate: "creamCheese",
  },
  potato: {
    sku: "0411",
    name: "Картофель мытый",
    unit: "меш.",
    kg: 25,
    alternate: "potatoSmall",
  },
  potatoSmall: {
    sku: "0412",
    name: "Картофель мытый, малый мешок",
    unit: "меш.",
    kg: 10,
    alternate: "potato",
  },
  cream: {
    sku: "3050",
    name: "Сливки 33%",
    unit: "л",
    alternate: "creamLight",
  },
  creamLight: {
    sku: "3051",
    name: "Сливки 20%",
    unit: "л",
    alternate: "cream",
  },
  cheese: {
    sku: "3012",
    name: "Моцарелла для пиццы",
    unit: "шт.",
    kg: 1,
    alternate: "cheeseLarge",
  },
  cheeseLarge: {
    sku: "3013",
    name: "Моцарелла для пиццы, большая шайба",
    unit: "шт.",
    kg: 2,
    alternate: "cheese",
  },
  salmon: { sku: "8801", name: "Лосось охлаждённый, 5+ кг", unit: "шт." },
  salmonMedium: {
    sku: "8802",
    name: "Лосось охлаждённый, 4–5 кг",
    unit: "шт.",
  },
};

export const cases = {
  voice: {
    message:
      "На завтра три кило розовых томатов, две пачки креметте и мешок картошки.",
    time: "23:47",
    document: "00-00412",
    items: [
      ["tomato", 3],
      ["creamCheese", 2],
      ["potato", 1],
    ],
    explanation:
      "По прайсу ресторана одна пачка Cremette весит 2 кг, мешок картофеля — 25 кг.",
  },
  anomaly: {
    message: "Нам 15 литров сливок 33% и две шайбы моцареллы",
    time: "00:12",
    document: "00-00413",
    items: [
      ["cream", 15],
      ["cheese", 2],
    ],
    warning:
      "Сливки обычно заказывают по 1,5 л. Сегодня в сообщении 15 л. Уточните объём до подтверждения.",
    action: "Уточнить количество",
    question: "В заказе 15 л сливок, обычно берёте 1,5 л. Сколько привезти?",
    reply: "Да, полтора литра. Запятую пропустил.",
    resolution: "Повар подтвердил 1,5 л. Объём в черновике исправлен.",
  },
  stock: {
    message: "Лосось охлаждённый 5+ кг, 4 штуки.",
    time: "01:04",
    document: "00-00414",
    items: [["salmon", 4]],
    warning:
      "Лосось 5+ кг закончился. В наличии лосось 4–5 кг по 1 450 ₽/кг. Согласуйте замену с поваром.",
    action: "Предложить замену",
    question:
      "Лосось 5+ кг закончился. Подойдёт 4–5 кг по 1 450 ₽ за килограмм?",
    reply: "Подойдёт. Оставьте четыре штуки.",
    resolution: "Повар согласовал замену. В черновике лосось 4–5 кг.",
  },
};
