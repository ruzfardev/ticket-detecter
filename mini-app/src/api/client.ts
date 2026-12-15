import axios from "axios";
import { mockApi } from "./mock";
import type { SeatPrefs } from "@/lib/carLayouts";

const initData = window.Telegram?.WebApp?.initData ?? "";

export const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL || "",
  headers: {
    "Content-Type": "application/json",
    "X-Tg-Init-Data": initData,
  },
});

api.interceptors.response.use(
  r => r,
  err => {
    const status = err.response?.status;
    if (status === 401 && !mockApi.isEnabled) {
      window.Telegram?.WebApp?.showAlert?.(
        "Sessiya tugagan. Mini App ni qaytadan oching.",
        () => window.Telegram?.WebApp?.close?.(),
      );
    }
    return Promise.reject(err);
  },
);

// ---- Types ----

export type Me = {
  user: {
    id: number;
    tg_user_id: number;
    lang: string;
    tier: "free" | "premium";
    premium_until: string | null;
  };
  slot: { max: number; used: number };
  /** How often the watcher polls for this user's tier (seconds). */
  watcher?: { interval_s: number };
  /** Invite link; a friend's first alert gives both +7 days Premium. */
  invite?: { link: string; share_url: string };
};

/** All-time totals since launch, public (no auth). */
export type PublicStats = {
  since: string | null;
  users: number;
  alerts_created: number;
  seats_found: number;
  tickets_bought: number;
};

export type Station = {
  code: string;
  name: string;
  name_uz: string;
  name_ru: string;
  city: string | null;
};

export type TrainCarType = {
  type: string;
  /** eticket's own spelling, e.g. "Plaskartli". Falls back to `type`. */
  label?: string;
  free_seats: number;
  /** Cheapest tariff for this car type, in so'm. */
  price_uzs?: number | null;
  supports_berth: boolean;
  /** What the watcher has seen: this departure's trend and the route's habit. */
  insight?: CarInsight | null;
};

export type CarInsight = {
  /** Change in free seats over `trend_span_h` on this departure; negative = selling. */
  trend_delta: number | null;
  trend_span_h: number | null;
  /** On this route, how many days before departure the car type usually sells out. */
  sellout_days_p50: number | null;
  sold_out_n: number;
  instances_n: number;
};

export type Train = {
  number: string;
  brand: string;
  departure: string;
  arrival: string;
  time_on_way: string;
  dep_station: string;
  arr_station: string;
  car_types: TrainCarType[];
  train_id: string | null;
};

export type PaymentMethod = "payme" | "click" | "hamkorbank" | "kapitalbank";
export type SeatStrategy = "all" | "partial";
/** 'together' = one compartment only (never side berths); 'any' = anywhere in the car. */
export type SeatAdjacency = "any" | "together";

export type Subscription = {
  id: number;
  user_id: number;
  dep_code: string;
  arr_code: string;
  dep_name: string;
  arr_name: string;
  travel_date: string;
  train_numbers: string[];
  car_types: string[];
  berth: "lower" | "upper" | "any";
  /** Seats marked on the купе/плацкарт map, per car type; null = any seat. */
  seat_prefs?: SeatPrefs | null;
  is_active: boolean;
  muted_until: string | null;
  created_at: string;
  last_notified_at: string | null;
  notif_count: number;
  autobuy_enabled: boolean;
  autobuy_friend_id: number | null;
  autobuy_friend_name: string | null;
  autobuy_friend_ids?: number[] | null;
  autobuy_friend_names?: string[] | null;
  autobuy_payment_method: PaymentMethod | null;
  /** 'all' = everyone in one car or nothing; 'partial' = take what's there. */
  autobuy_seat_strategy?: SeatStrategy;
  autobuy_seat_adjacency?: SeatAdjacency;
  /** Children under 5 riding on a lap — no seat, not in friend_ids. */
  autobuy_lap_child_ids?: number[] | null;
  autobuy_lap_child_names?: string[] | null;
};

export type RailwayAccountStatus = {
  linked: boolean;
  link_status: "active" | "login_failed" | "revoked" | null;
  last_sync_at: string | null;
  last_login_at: string | null;
  masked_username: string | null;
  railway_user_id: string | null;
};

export type Friend = {
  id: number;
  railway_friend_id: string;
  firstname: string;
  lastname: string;
  midname: string | null;
  sex: "M" | "F" | null;
  birth_day: string;            // yyyy-mm-dd
  doc_type: string | null;
  doc_masked: string | null;
  citizenship: string | null;
  region_id: string | null;
  is_self: boolean;
};

export type SavedCard = {
  id: number;
  last4: string;
  holder_name: string | null;
  created_at: string;
  last_used_at: string | null;
};

export type AutobuyOrderStatus =
  | "reserving"
  | "awaiting_otp"
  /** Seats held; the user pays on Hamkorbank's page through `pay_url`. */
  | "awaiting_payment"
  | "paying"
  | "paid"
  | "failed"
  | "expired"
  | "cancelled";

export type AutobuyOrder = {
  id: number;
  subscription_id: number;
  user_id: number;
  railway_friend_cache_id: number | null;
  railway_order_id: string | null;
  payment_type: string | null;
  train_number: string;
  car_number: string;
  seat_number: number;
  seat_numbers?: number[] | null;
  passenger_names?: string[] | null;
  dep_code: string;
  arr_code: string;
  travel_date: string;
  amount_uzs: number | null;
  status: AutobuyOrderStatus;
  failure_reason: string | null;
  hold_until: string | null;
  trigger_source: "auto" | "manual";
  created_at: string;
  updated_at: string;
  friend_name: string | null;
  last4: string | null;
  seconds_until_expiry: number | null;
  /** Codes submitted so far; 0 until the user types one. */
  otp_attempts?: number;
  /** Set once eticket replied CONFIRMATION_PROCESSED — the code was taken. */
  otp_confirmed_at?: string | null;
  /** Hamkorbank's payment page, while status is awaiting_payment. */
  pay_url?: string | null;
};

export type PlansResponse = {
  premium: { id: string; days: number; stars: number; badge: string | null }[];
  donate: { id: string; stars: number; emoji: string; label: string }[];
  donate_custom_range: { min: number; max: number };
};

// ---- Endpoints (mocked when VITE_DEV_MOCK=true) ----

export const authTg = () =>
  mockApi.isEnabled
    ? mockApi.authTg()
    // 8 s cap so a dead network reaches the splash's retry state instead of
    // pulsing forever.
    : api.post<Me>("/api/v1/auth/tg", undefined, { timeout: 8000 }).then(r => r.data);

export const getMe = () =>
  mockApi.isEnabled
    ? mockApi.getMe()
    : api.get<Me>("/api/v1/me").then(r => r.data);

export const updateLang = (lang: string) =>
  mockApi.isEnabled
    ? mockApi.updateLang(lang)
    : api.patch("/api/v1/me", { lang }).then(r => r.data);

export const listStations = (q = "", lang = "uz") =>
  mockApi.isEnabled
    ? mockApi.listStations(q)
    : api.get<{ stations: Station[] }>("/api/v1/stations", { params: { q, lang } })
        .then(r => r.data.stations);

export const searchTrains = (body: { dep_code: string; arr_code: string; date: string }) =>
  mockApi.isEnabled
    ? mockApi.searchTrains(body)
    : api.post<{ trains: Train[] }>("/api/v1/trains/search", body).then(r => r.data.trains);

export const listSubscriptions = () =>
  mockApi.isEnabled
    ? mockApi.listSubscriptions()
    : api.get<{ subscriptions: Subscription[]; slot: { max: number; used: number } }>(
        "/api/v1/subscriptions"
      ).then(r => r.data);

export const createSubscription = (body: {
  dep_code: string; arr_code: string; travel_date: string;
  train_numbers: string[];
  car_types: string[]; berth: "lower" | "upper" | "any";
  seat_prefs?: SeatPrefs | null;
}) =>
  mockApi.isEnabled
    ? mockApi.createSubscription(body)
    : api.post<{ subscription: Subscription }>("/api/v1/subscriptions", body)
        .then(r => r.data.subscription);

export const patchSubscription = (id: number, body: { is_active?: boolean }) =>
  mockApi.isEnabled
    ? mockApi.patchSubscription(id, body)
    : api.patch<{ subscription: Subscription }>(`/api/v1/subscriptions/${id}`, body)
        .then(r => r.data.subscription);

export const deleteSubscription = (id: number) =>
  mockApi.isEnabled
    ? mockApi.deleteSubscription(id)
    : api.delete(`/api/v1/subscriptions/${id}`).then(() => null);

export const getPublicStats = () =>
  mockApi.isEnabled
    ? Promise.resolve<PublicStats>({ since: "2026-05-23", users: 43, alerts_created: 136, seats_found: 20, tickets_bought: 2 })
    : api.get<PublicStats>("/api/v1/public/stats").then(r => r.data);

export const getPlans = () =>
  mockApi.isEnabled
    ? mockApi.getPlans()
    : api.get<PlansResponse>("/api/v1/payments/plans").then(r => r.data);

export const getInvoice = (plan: string, amount?: number) =>
  mockApi.isEnabled
    ? mockApi.getInvoice(plan, amount)
    : api.get<{ invoice_link: string; type: string; plan: string; stars_amount: number }>(
        "/api/v1/payments/invoice",
        { params: { plan, amount } },
      ).then(r => r.data);

// ---- Railway account & hamrohlar (Phase A) ----

export const getRailwayStatus = () =>
  mockApi.isEnabled
    ? mockApi.getRailwayStatus()
    : api.get<{ account: RailwayAccountStatus }>("/api/v1/railway-account/status")
        .then(r => r.data.account);

export const linkRailway = (username: string, password: string) =>
  mockApi.isEnabled
    ? mockApi.linkRailway(username, password)
    : api.post<{ account: RailwayAccountStatus }>(
        "/api/v1/railway-account/link",
        { username, password },
      ).then(r => r.data.account);

export const unlinkRailway = () =>
  mockApi.isEnabled
    ? mockApi.unlinkRailway()
    : api.post<{ account: RailwayAccountStatus }>("/api/v1/railway-account/unlink")
        .then(r => r.data.account);

export const getFriends = () =>
  mockApi.isEnabled
    ? mockApi.getFriends()
    : api.get<{ friends: Friend[] }>("/api/v1/friends").then(r => r.data.friends);

export const syncFriends = () =>
  mockApi.isEnabled
    ? mockApi.syncFriends()
    : api.post<{ friends: Friend[] }>("/api/v1/friends/sync").then(r => r.data.friends);

export const patchAutobuy = (
  subId: number,
  body: {
    enabled: boolean;
    friend_ids?: number[] | null;
    payment_method?: PaymentMethod | null;
    seat_strategy?: SeatStrategy | null;
    lap_child_ids?: number[] | null;
    seat_adjacency?: SeatAdjacency | null;
  },
) =>
  mockApi.isEnabled
    ? mockApi.patchAutobuy(subId, body)
    : api
        .patch<{ subscription: Subscription }>(
          `/api/v1/subscriptions/${subId}/autobuy`,
          body,
        )
        .then(r => r.data.subscription);

// ---- Cards (Phase C) ----

export const getCard = () =>
  mockApi.isEnabled
    ? mockApi.getCard()
    : api.get<{ card: SavedCard | null }>("/api/v1/cards").then(r => r.data.card);

export const saveCard = (body: { pan: string; exp_mmyy: string; holder_name?: string | null }) =>
  mockApi.isEnabled
    ? mockApi.saveCard(body)
    : api.post<{ card: SavedCard }>("/api/v1/cards", body).then(r => r.data.card);

export const deleteCard = () =>
  mockApi.isEnabled
    ? mockApi.deleteCard()
    : api.delete("/api/v1/cards").then(() => null);

// ---- Orders (Phase B+C) ----

export const listOrders = () =>
  mockApi.isEnabled
    ? mockApi.listOrders()
    : api.get<{ orders: AutobuyOrder[] }>("/api/v1/orders").then(r => r.data.orders);

export const getOrder = (id: number) =>
  mockApi.isEnabled
    ? mockApi.getOrder(id)
    : api.get<{ order: AutobuyOrder }>(`/api/v1/orders/${id}`).then(r => r.data.order);

export const submitOrderOtp = (id: number, otp: string) =>
  mockApi.isEnabled
    ? mockApi.submitOrderOtp(id, otp)
    : api.post<{ order: AutobuyOrder }>(`/api/v1/orders/${id}/otp`, { otp })
        .then(r => r.data.order);

export const resendOrderOtp = (id: number) =>
  mockApi.isEnabled
    ? mockApi.resendOrderOtp(id)
    : api.post(`/api/v1/orders/${id}/resend-otp`).then(() => null);

export const cancelOrder = (id: number) =>
  mockApi.isEnabled
    ? mockApi.cancelOrder(id)
    : api.post<{ order: AutobuyOrder }>(`/api/v1/orders/${id}/cancel`)
        .then(r => r.data.order);

/* ── Purchased tickets (eticket cabinet) ─────────────────────────────── */

export type PurchasedTicket = {
  order_id: string;
  order_item_id: string;
  created_at: string;        // "2026-08-20 11:47:55" — send back verbatim
  final_status: string;      // order-level
  amount_uzs: number;
  train_number: string;
  car_number: string;
  car_type: string;
  dep_station: string;
  arr_station: string;
  dep_at: string;            // "2026-10-15 17:20:00" (Tashkent wall clock)
  arr_at: string;
  seats: string[];
  qr_url: string | null;
  /** From eticket's month archive rather than the active list. The detail
   *  endpoint differs, so it is echoed back on detail / PDF calls. */
  archived: boolean;
  /** Which eticket order system holds the leg: "v2" (orders until late
   *  September 2026) or "v3" (since). Echoed back like `archived`. */
  source: "v2" | "v3";
  /** Per-ticket status and passenger — the list itself carries none, the
   *  backend fetches the detail for each leg. */
  tickets: LegTicket[];
  /** Every ticket on the leg has been returned. */
  returned: boolean;
  /** False when the status lookup failed; `tickets` is then empty. */
  status_known: boolean;
};

/** An order eticket holds but has not been paid for — it sits in the active
 *  list as RESERVATION_SUCCEEDED / ORDER_IN_PROCESS with ticket status "None". */
export const isReservedLeg = (t: PurchasedTicket) =>
  t.final_status.startsWith("RESERVATION") || t.final_status === "ORDER_IN_PROCESS";

export type LegTicket = {
  ticket_id: string;
  seat: string;
  status: string;            // ConfirmedTicket, ReturnedTicket, … (v3: CONFIRMED, RETURNED, …)
  passenger_name: string;
};

/** What the backend needs to find one leg again on eticket. */
type LegRef = Pick<PurchasedTicket,
  "order_id" | "order_item_id" | "created_at" | "archived" | "source">;

const legBody = (t: LegRef) => ({
  order_id: t.order_id, order_item_id: t.order_item_id,
  created_at: t.created_at, archived: t.archived, source: t.source,
});

export type TicketDetail = {
  tickets: {
    ticket_id: string;
    status: string;          // per-ticket; independent of the order status
    seat_number: string;
    amount_uzs: number;
    passenger_name: string;
  }[];
  return_available_until: string | null;
};

export const listTickets = () =>
  mockApi.isEnabled
    ? mockApi.listTickets()
    : api.get<{ tickets: PurchasedTicket[] }>("/api/v1/tickets")
        .then(r => r.data.tickets);

/** Past trips for one calendar month ("2026-08"). eticket archives a trip once
 *  it is over and serves the archive only month by month. */
export const listArchivedTickets = (month: string) =>
  mockApi.isEnabled
    ? mockApi.listArchivedTickets(month)
    : api.get<{ month: string; tickets: PurchasedTicket[] }>(
        "/api/v1/tickets/archive", { params: { month } },
      ).then(r => r.data.tickets);

export const getTicketDetail = (t: LegRef) =>
  mockApi.isEnabled
    ? mockApi.getTicketDetail()
    : api.post<TicketDetail>("/api/v1/tickets/detail", legBody(t))
        .then(r => r.data);

export const sendTicketPdf = (t: LegRef) =>
  mockApi.isEnabled
    ? Promise.resolve({ sent: true })
    : api.post<{ sent: boolean }>("/api/v1/tickets/pdf/send", legBody(t))
        .then(r => r.data);
