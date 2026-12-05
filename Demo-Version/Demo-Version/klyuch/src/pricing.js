export const number = new Intl.NumberFormat("ru-RU", {
  maximumFractionDigits: 1,
});
export const ratio = new Intl.NumberFormat("ru-RU", {
  maximumFractionDigits: 2,
});
export const money = (value) => number.format(Math.round(value)) + " ₽";
export const plans = [
  { name: "Старт", price: 35000, orders: 1500 },
  { name: "Бизнес", price: 45000, orders: 3500 },
  { name: "Про", price: 80000, orders: 15000 },
];

export function choosePlan(orders, minimumPlan) {
  let best;
  for (const plan of plans.slice(minimumPlan)) {
    const packages = Math.max(0, Math.ceil((orders - plan.orders) / 1000));
    const total = plan.price + packages * 5000;
    if (!best || total <= best.total)
      best = { name: plan.name, packages, total };
  }
  return best;
}

export function calculate(orders, minutes, salary, minimumPlan) {
  const plan = choosePlan(orders, minimumPlan);
  const hours = (orders * minutes * 0.7) / 60;
  const gross = hours * (((salary / 0.87) * 1.302) / 176);
  const net = gross - plan.total;
  return { plan, hours, gross, net, months: net > 0 ? 80000 / net : null };
}
