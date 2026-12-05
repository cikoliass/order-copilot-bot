export interface CartItem {
  id: string;
  sku_id: string | null;
  raw_name: string;
  catalog_name: string | null;
  raw_quantity: number;
  raw_unit: string;
  final_quantity: number;
  base_unit: string;
  price: number;
  total_sum: number;
  status: "RECOGNIZED" | "NEEDS_REVIEW" | "AMBIGUOUS" | "NOT_FOUND" | "OUT_OF_STOCK";
  unit_incompatible?: boolean;
  recalculation_hint: string | null;
  pack_warning: string | null;
  ambiguous_candidates?: string[];
  is_out_of_stock: boolean;
  suggested_analog_sku: string | null;
  suggested_analog_name: string | null;
}

export interface CartState {
  draft_id: string | null;
  revision: number;
  status: string;
  delivery_date: string | null;
  total_amount: number;
  items: CartItem[];
}

export interface CatalogItem {
  sku_id: string;
  name: string;
  price: number;
  unit: string;
}

export interface OrderSummary {
  id: number;
  doc: string;
  status: string;
  total_amount: number;
  delivery_date: string;
  items_count: number;
  created_at: string;
}

function getInitData(): string {
  const tg = (window as unknown as { Telegram?: { WebApp?: { initData?: string } } }).Telegram?.WebApp;
  return tg?.initData || "";
}

async function apiFetch<T>(url: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers || {});
  const initData = getInitData();
  if (initData) headers.set("X-Telegram-Init-Data", initData);
  const res = await fetch(url, { ...options, headers });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }));
    throw new Error(err.detail || `HTTP ${res.status}`);
  }
  return res.json();
}

export const webappApi = {
  getMe: () => apiFetch<{ first_name: string; counterparty_name: string; is_authorized: boolean }>("/api/webapp/me"),
  getCart: () => apiFetch<CartState>("/api/webapp/cart"),
  parseText: (text: string) =>
    apiFetch<CartState>("/api/webapp/cart/parse", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    }),
  parseVoice: (blob: Blob) => {
    const form = new FormData();
    const mime = (blob.type || "").toLowerCase();
    const ext = mime.includes("ogg")
      ? "ogg"
      : mime.includes("mp4") || mime.includes("m4a")
        ? "mp4"
        : mime.includes("wav")
          ? "wav"
          : "webm";
    form.append("voice", blob, `voice.${ext}`);
    return apiFetch<CartState>("/api/webapp/cart/parse", { method: "POST", body: form });
  },
  addItem: (sku_id: string, quantity = 1, unit?: string) =>
    apiFetch<CartState>("/api/webapp/cart/add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sku_id, quantity, unit }),
    }),
  updateItem: (itemId: string, quantity: number, unit?: string) =>
    apiFetch<CartState>(`/api/webapp/cart/items/${encodeURIComponent(itemId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ quantity, unit }),
    }),
  deleteItem: (itemId: string) => apiFetch<CartState>(`/api/webapp/cart/items/${encodeURIComponent(itemId)}`, { method: "DELETE" }),
  loadIdeal: () => apiFetch<CartState>("/api/webapp/cart/ideal", { method: "POST" }),
  clearCart: () => apiFetch<CartState>("/api/webapp/cart", { method: "DELETE" }),
  submitOrder: (delivery_date?: string) =>
    apiFetch<{ document_number: string; state: string; total_amount: number }>("/api/webapp/orders/submit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ delivery_date }),
    }),
  getOrders: () => apiFetch<{ orders: OrderSummary[] }>("/api/webapp/orders"),
  deleteOrder: (orderId: number) => apiFetch<{ status: string }>(`/api/webapp/orders/${orderId}`, { method: "DELETE" }),
  repeatOrder: (orderId: number) => apiFetch<CartState>(`/api/webapp/orders/${orderId}/repeat`, { method: "POST" }),
  searchCatalog: (q: string) => apiFetch<{ items: CatalogItem[] }>(`/webapp/catalog?q=${encodeURIComponent(q)}`),
};
