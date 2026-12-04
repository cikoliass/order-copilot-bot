import { useEffect, useMemo, useRef, useState } from "react";
import {
  Mic,
  Package,
  RotateCcw,
  Search,
  SendHorizontal,
  ShoppingCart,
  Sparkles,
  Square,
  Trash2,
} from "lucide-react";
import { CartItem, CartState, CatalogItem, OrderSummary, webappApi } from "./api";

type Tab = "cart" | "catalog" | "orders";

interface TgWebApp {
  ready: () => void;
  expand: () => void;
  MainButton: {
    setText: (t: string) => void;
    show: () => void;
    hide: () => void;
    onClick: (cb: () => void) => void;
    offClick: (cb: () => void) => void;
    showProgress: () => void;
    hideProgress: () => void;
  };
  showAlert?: (msg: string) => void;
}

const CATEGORIES: { key: string; label: string; keywords: string[] }[] = [
  { key: "all", label: "Все", keywords: [] },
  { key: "veg", label: "Овощи", keywords: ["томат", "огур", "картоф", "лук", "морков", "перец", "капуст", "свекл", "зелен"] },
  { key: "fruit", label: "Фрукты", keywords: ["яблок", "лимон", "банан", "апельсин", "груш", "виноград", "ягод"] },
  { key: "dairy", label: "Молочка", keywords: ["молок", "сливк", "сыр", "масло", "творог", "йогурт", "сметан"] },
  { key: "meat", label: "Мясо и птица", keywords: ["говяд", "свин", "куриц", "цыплен", "филе", "фарш", "индейк"] },
  { key: "grocery", label: "Бакалея", keywords: ["мука", "сахар", "соль", "круп", "рис", "макарон", "соус", "кетчуп"] },
];

const DELIVERY_OPTIONS = ["По графику", "На завтра", "Послезавтра"];

function mapOrderStatus(rawStatus: string): { label: string; cls: string; isPending: boolean } {
  const low = (rawStatus || "").toLowerCase();
  if (low.includes("отмен") || low.includes("cancel")) {
    return { label: "✖️ Отменён", cls: "bg-zinc-500/20 text-zinc-300 border-zinc-500/30", isPending: false };
  }
  if (low.includes("успешно") || low.includes("подтвержд") || low.includes("synced") || low.includes("confirmed")) {
    return { label: "✅ Подтверждён в 1С", cls: "bg-emerald-500/20 text-emerald-300 border-emerald-500/30", isPending: false };
  }
  return { label: "⏳ В обработке", cls: "bg-amber-500/20 text-amber-300 border-amber-500/30", isPending: true };
}

export default function App() {
  const [tab, setTab] = useState<Tab>("cart");
  const [cart, setCart] = useState<CartState | null>(null);
  const [catalog, setCatalog] = useState<CatalogItem[]>([]);
  const [orders, setOrders] = useState<OrderSummary[]>([]);
  const [inputText, setInputText] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [category, setCategory] = useState("all");
  const [deliveryDate, setDeliveryDate] = useState("На завтра");
  const [loading, setLoading] = useState(false);
  const [recording, setRecording] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mediaRecRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<BlobPart[]>([]);

  const tg = (window as unknown as { Telegram?: { WebApp?: TgWebApp } }).Telegram?.WebApp;

  const refreshCart = async () => {
    try {
      const data = await webappApi.getCart();
      setCart(data);
      if (data.delivery_date) setDeliveryDate(data.delivery_date);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  useEffect(() => {
    tg?.ready();
    tg?.expand();
    refreshCart();
  }, []);

  useEffect(() => {
    if (tab === "catalog") {
      webappApi.searchCatalog(searchQuery).then((d) => setCatalog(d.items)).catch(() => {});
    } else if (tab === "orders") {
      webappApi.getOrders().then((d) => setOrders(d.orders)).catch(() => {});
    }
  }, [tab, searchQuery]);

  const handleSubmit = async () => {
    if (!cart || cart.items.length === 0 || loading) return;
    setLoading(true);
    setError(null);
    tg?.MainButton.showProgress();
    try {
      const res = await webappApi.submitOrder(deliveryDate);
      tg?.showAlert?.(`Заказ ${res.document_number} оформлен (${res.total_amount.toFixed(2)} ₽)`);
      await refreshCart();
      setTab("orders");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      tg?.MainButton.hideProgress();
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!tg?.MainButton) return;
    if (tab === "cart" && cart && cart.items.length > 0) {
      tg.MainButton.setText(`ОТПРАВИТЬ ЗАКАЗ (${cart.total_amount.toFixed(0)} ₽)`);
      tg.MainButton.show();
      tg.MainButton.onClick(handleSubmit);
      return () => tg.MainButton.offClick(handleSubmit);
    }
    tg.MainButton.hide();
  }, [tab, cart, deliveryDate]);

  const handleParse = async () => {
    if (!inputText.trim() || loading) return;
    setLoading(true);
    setError(null);
    try {
      setCart(await webappApi.parseText(inputText.trim()));
      setInputText("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };

  const toggleVoice = async () => {
    if (recording && mediaRecRef.current) {
      mediaRecRef.current.stop();
      setRecording(false);
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const rec = new MediaRecorder(stream);
      chunksRef.current = [];
      rec.ondataavailable = (e) => { if (e.data.size > 0) chunksRef.current.push(e.data); };
      rec.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(chunksRef.current, { type: "audio/ogg" });
        setLoading(true);
        try {
          setCart(await webappApi.parseVoice(blob));
        } catch (e) {
          setError((e as Error).message);
        } finally {
          setLoading(false);
        }
      };
      mediaRecRef.current = rec;
      rec.start();
      setRecording(true);
    } catch {
      setError("Доступ к микрофону запрещён или недоступен");
    }
  };

  const handleIdeal = async () => {
    setLoading(true);
    setError(null);
    try {
      setCart(await webappApi.loadIdeal());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };

  const handleQty = async (it: CartItem, delta: number) => {
    const next = it.final_quantity + delta;
    if (next <= 0) {
      setCart(await webappApi.deleteItem(it.id));
    } else {
      setCart(await webappApi.updateItem(it.id, next, it.base_unit));
    }
  };

  const cartBySku = useMemo(() => {
    const map = new Map<string, CartItem>();
    for (const it of cart?.items || []) {
      if (it.sku_id) map.set(it.sku_id, it);
    }
    return map;
  }, [cart]);

  const filteredCatalog = useMemo(() => {
    const cat = CATEGORIES.find((c) => c.key === category);
    if (!cat || cat.keywords.length === 0) return catalog;
    return catalog.filter((item) => {
      const low = item.name.toLowerCase();
      return cat.keywords.some((kw) => low.includes(kw));
    });
  }, [catalog, category]);

  const cartCount = cart?.items.length || 0;

  return (
    <div className="min-h-screen bg-tgBg text-tgText pb-24 px-3 pt-2.5">
      {error && (
        <div className="mb-3 rounded-xl bg-red-500/20 border border-red-500/40 px-3 py-2 text-xs text-red-200">
          {error}
        </div>
      )}

      {/* 2. Вкладка «Корзина» */}
      {tab === "cart" && (
        <div className="space-y-3">
          <div className="flex gap-2">
            <input
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && handleParse()}
              placeholder="Напишите товары: 2 кг томатов, 3 кг огурцов..."
              className="flex-1 rounded-xl bg-tgSecondary px-3 py-2.5 text-sm outline-none border border-white/10"
            />
            <button
              onClick={handleParse}
              disabled={loading}
              title="Добавить"
              className="rounded-xl bg-tgButton text-tgButtonText px-3.5 py-2 flex items-center justify-center"
            >
              <SendHorizontal className="w-4 h-4" />
            </button>
          </div>

          <div className="flex gap-2">
            <button
              onClick={handleIdeal}
              disabled={loading}
              className="flex-1 flex items-center justify-center gap-1.5 rounded-xl bg-tgSecondary py-2 text-xs font-medium border border-white/10"
            >
              <Sparkles className="w-4 h-4 text-amber-400" /> Идеальный заказ
            </button>
            <button
              onClick={toggleVoice}
              disabled={loading}
              className={`flex items-center justify-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-medium border ${
                recording
                  ? "bg-red-500/20 border-red-500/50 text-red-300"
                  : "bg-tgSecondary border-white/10"
              }`}
            >
              {recording ? <Square className="w-3.5 h-3.5 fill-current" /> : <Mic className="w-4 h-4 text-sky-400" />}
              {recording ? "Стоп" : "Голосом"}
            </button>
          </div>

          {/* Селектор даты доставки */}
          <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5">
            {DELIVERY_OPTIONS.map((opt) => (
              <button
                key={opt}
                onClick={() => setDeliveryDate(opt)}
                className={`px-3 py-1.5 rounded-full text-xs font-medium shrink-0 border transition ${
                  deliveryDate === opt
                    ? "bg-tgButton text-tgButtonText border-transparent"
                    : "bg-tgSecondary text-tgHint border-white/10"
                }`}
              >
                📅 {opt}
              </button>
            ))}
          </div>

          {!cart || cart.items.length === 0 ? (
            <div className="rounded-2xl bg-tgSecondary p-6 text-center text-sm text-tgHint border border-white/5">
              Напишите список товаров выше, надиктуйте голосом или нажмите «Идеальный заказ».
            </div>
          ) : (
            <div className="space-y-2">
              {cart.items.map((it) => (
                <div
                  key={it.id}
                  className={`rounded-xl bg-tgSecondary p-3 border ${
                    it.status === "NOT_FOUND" || it.is_out_of_stock ? "border-red-500/50" : "border-white/5"
                  }`}
                >
                  <div className="flex justify-between items-start gap-2">
                    <div className="min-w-0">
                      <div className="text-sm font-semibold truncate">{it.catalog_name || it.raw_name}</div>
                      {it.status === "NOT_FOUND" || !it.sku_id ? (
                        <div className="text-xs text-red-400 font-medium mt-0.5">
                          ⚠️ Товара «{it.raw_name}» нет у поставщика
                        </div>
                      ) : (
                        <div className="text-xs text-tgHint">
                          {it.price} ₽/{it.base_unit} • Итого: <b>{it.total_sum.toFixed(2)} ₽</b>
                        </div>
                      )}
                      {it.is_out_of_stock && (
                        <div className="text-xs text-red-400 font-medium mt-0.5">
                          🔴 Нет в наличии на складе{it.suggested_analog_name ? ` (аналог: ${it.suggested_analog_name})` : ""}
                        </div>
                      )}
                      {it.recalculation_hint && (
                        <div className="text-[11px] text-amber-300 mt-1">ℹ️ {it.recalculation_hint}</div>
                      )}
                      {it.pack_warning && (
                        <div className="text-[11px] text-amber-400 mt-0.5">📦 {it.pack_warning}</div>
                      )}
                    </div>
                    <button onClick={() => webappApi.deleteItem(it.id).then(setCart)} className="text-tgHint hover:text-red-400 p-1">
                      <Trash2 className="w-4 h-4" />
                    </button>
                  </div>
                  <div className="mt-2 flex items-center justify-end gap-2">
                    <button onClick={() => handleQty(it, -1)} className="w-8 h-8 rounded-lg bg-tgBg font-bold">−</button>
                    <span className="min-w-[44px] text-center text-sm font-semibold">
                      {it.final_quantity} {it.base_unit}
                    </span>
                    <button onClick={() => handleQty(it, 1)} className="w-8 h-8 rounded-lg bg-tgButton text-tgButtonText font-bold">+</button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* 3. Вкладка «Каталог» */}
      {tab === "catalog" && (
        <div className="space-y-3">
          <div className="relative">
            <Search className="w-4 h-4 text-tgHint absolute left-3 top-3" />
            <input
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Поиск по номенклатуре..."
              className="w-full rounded-xl bg-tgSecondary pl-9 pr-3 py-2.5 text-sm outline-none border border-white/10"
            />
          </div>

          <div className="flex gap-1.5 overflow-x-auto pb-1">
            {CATEGORIES.map((c) => (
              <button
                key={c.key}
                onClick={() => setCategory(c.key)}
                className={`px-3 py-1.5 rounded-full text-xs font-medium shrink-0 border ${
                  category === c.key
                    ? "bg-tgButton text-tgButtonText border-transparent"
                    : "bg-tgSecondary text-tgHint border-white/10"
                }`}
              >
                {c.label}
              </button>
            ))}
          </div>

          <div className="space-y-2">
            {filteredCatalog.map((c) => {
              const inCart = cartBySku.get(c.sku_id);
              return (
                <div key={c.sku_id} className="rounded-xl bg-tgSecondary p-3 flex justify-between items-center gap-2 border border-white/5">
                  <div className="min-w-0">
                    <div className="text-sm font-medium truncate">{c.name}</div>
                    <div className="text-xs text-tgHint">{c.price} ₽ / {c.unit}</div>
                  </div>
                  {inCart ? (
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button onClick={() => handleQty(inCart, -1)} className="w-7 h-7 rounded-lg bg-tgBg font-bold text-sm">−</button>
                      <span className="min-w-[26px] text-center text-xs font-semibold">{inCart.final_quantity}</span>
                      <button onClick={() => handleQty(inCart, 1)} className="w-7 h-7 rounded-lg bg-tgButton text-tgButtonText font-bold text-sm">+</button>
                    </div>
                  ) : (
                    <button
                      onClick={() => webappApi.parseText(`1 ${c.unit} ${c.name}`).then(setCart)}
                      className="rounded-lg bg-tgButton text-tgButtonText px-3 py-1.5 text-xs font-semibold shrink-0"
                    >
                      + В корзину
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* 4. Вкладка «Мои заказы» */}
      {tab === "orders" && (
        <div className="space-y-2.5">
          {orders.length === 0 ? (
            <div className="rounded-2xl bg-tgSecondary p-6 text-center text-sm text-tgHint">Заказов пока нет.</div>
          ) : (
            orders.map((o) => {
              const st = mapOrderStatus(o.status);
              const deliv = o.delivery_date === "По регламенту" ? "по графику" : o.delivery_date;
              return (
                <div key={o.id} className="rounded-xl bg-tgSecondary p-3 space-y-2 border border-white/5">
                  <div className="flex justify-between items-center gap-2">
                    <span className="text-sm font-semibold">№ {o.doc}</span>
                    <span className="text-sm font-bold">{o.total_amount.toFixed(2)} ₽</span>
                  </div>
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <span className={`text-[11px] px-2 py-0.5 rounded-full border font-medium ${st.cls}`}>
                      {st.label}
                    </span>
                    <span className="text-xs text-tgHint">Доставка: {deliv}</span>
                  </div>
                  <div className="flex gap-2 pt-1">
                    <button
                      onClick={() => webappApi.repeatOrder(o.id).then((c) => { setCart(c); setTab("cart"); })}
                      className="flex-1 flex items-center justify-center gap-1.5 rounded-lg bg-tgBg py-1.5 text-xs font-medium border border-white/10"
                    >
                      <RotateCcw className="w-3.5 h-3.5" /> Повторить
                    </button>
                    {st.isPending && (
                      <button
                        onClick={() => {
                          if (window.confirm(`Отменить заказ № ${o.doc}?`)) {
                            webappApi.deleteOrder(o.id).then(() => setOrders((prev) => prev.filter((x) => x.id !== o.id)));
                          }
                        }}
                        className="rounded-lg bg-red-500/15 text-red-300 border border-red-500/30 px-3 py-1.5 text-xs font-medium"
                      >
                        Отменить
                      </button>
                    )}
                  </div>
                </div>
              );
            })
          )}
        </div>
      )}

      {/* 5. Нижняя навигация со счётчиком корзины */}
      <nav className="fixed bottom-0 left-0 right-0 bg-tgSecondary border-t border-white/10 flex justify-around py-2 px-2">
        <button onClick={() => setTab("cart")} className={`relative flex flex-col items-center text-xs ${tab === "cart" ? "text-tgButton font-semibold" : "text-tgHint"}`}>
          <div className="relative">
            <ShoppingCart className="w-5 h-5 mb-0.5" />
            {cartCount > 0 && (
              <span className="absolute -top-1.5 -right-2.5 min-w-[16px] h-4 px-1 rounded-full bg-tgButton text-tgButtonText text-[10px] font-bold flex items-center justify-center">
                {cartCount}
              </span>
            )}
          </div>
          Корзина
        </button>
        <button onClick={() => setTab("catalog")} className={`flex flex-col items-center text-xs ${tab === "catalog" ? "text-tgButton font-semibold" : "text-tgHint"}`}>
          <Search className="w-5 h-5 mb-0.5" /> Каталог
        </button>
        <button onClick={() => setTab("orders")} className={`flex flex-col items-center text-xs ${tab === "orders" ? "text-tgButton font-semibold" : "text-tgHint"}`}>
          <Package className="w-5 h-5 mb-0.5" /> Мои заказы
        </button>
      </nav>
    </div>
  );
}
