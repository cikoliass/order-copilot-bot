import { cases, catalog } from "./orders";

export function newOrder(id) {
  return {
    id,
    phase: id === "voice" ? "message" : "draft",
    asked: false,
    resolved: id === "voice",
    keep: false,
    editing: false,
    note: "",
    items: cases[id].items.map(([key, qty]) => ({ key, qty })),
  };
}
export function reduceOrder(s, action) {
  if (action.type === "restart") return newOrder(s.id);
  if (s.phase === "message")
    return action.type === "parse" ? { ...s, phase: "draft" } : s;
  if (s.phase !== "draft") return s;
  switch (action.type) {
    case "ask":
      return s.resolved ? s : { ...s, asked: true };
    case "switch-reply":
      return s.id === "anomaly" && s.asked && !s.resolved
        ? { ...s, keep: !s.keep }
        : s;
    case "apply": {
      if (!s.asked || s.resolved) return s;
      const replacement =
        s.id === "stock"
          ? { key: "salmonMedium", qty: 4 }
          : { key: "cream", qty: s.keep ? 15 : 1.5 };
      return {
        ...s,
        resolved: true,
        items: [replacement, ...s.items.slice(1)],
      };
    }
    case "confirm":
      return s.resolved && !s.editing ? { ...s, phase: "done" } : s;
    case "cancel":
      return { ...s, phase: "cancelled", editing: false };
    case "decline":
      return s.id === "stock" && !s.resolved ? { ...s, phase: "declined" } : s;
    case "edit":
      return s.id === "voice" && s.resolved ? { ...s, editing: true } : s;
    case "close-edit":
      return { ...s, editing: false };
    case "save": {
      if (!s.editing) return s;
      const { line, reason, qty } = action;
      const before = s.items[line];
      const item =
        reason === "quantity"
          ? { ...before, qty }
          : { ...before, key: catalog[before.key].alternate };
      const note =
        "Правка сохранена. " +
        catalog[item.key].name +
        " · SKU-" +
        catalog[item.key].sku +
        " · " +
        item.qty.toLocaleString("ru-RU") +
        " " +
        catalog[item.key].unit +
        ".";
      return {
        ...s,
        editing: false,
        note,
        items: s.items.map((old, i) => (i === line ? item : old)),
      };
    }
    default:
      return s;
  }
}
