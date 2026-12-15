import { useMemo } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  CalendarDays, TrainFront, Armchair, Activity,
  Pause, Play, Trash2, ArrowDownToLine, ArrowUpToLine, Minus,
  Zap, Pencil, LayoutGrid,
} from "lucide-react";

import {
  deleteSubscription, listOrders, listSubscriptions, patchSubscription,
} from "@/api/client";
import { useWizard } from "@/store/wizard";
import { carTypeLabels } from "@/lib/cartypes";
import { prefRows } from "@/lib/carLayouts";
import { useHaptic } from "@/hooks/useHaptic";
import { useTelegram } from "@/hooks/useTelegram";
import { Screen } from "@/components/Screen";
import { StatusView } from "@/components/StatusView";
import { Badge } from "@/components/ui/badge";
import { ListGroup, ListRow } from "@/components/ui/list";

function berth(b: string) {
  if (b === "lower") return { Icon: ArrowDownToLine, text: "pastki" };
  if (b === "upper") return { Icon: ArrowUpToLine, text: "tepa" };
  return { Icon: Minus, text: "har qanday" };
}

export function SubDetails() {
  const { id } = useParams<{ id: string }>();
  const subId = Number(id);
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { showConfirm } = useTelegram();
  const haptic = useHaptic();

  const { data, isLoading } = useQuery({
    queryKey: ["subs"],
    queryFn: listSubscriptions,
  });
  const sub = useMemo(
    () => data?.subscriptions.find(s => s.id === subId),
    [data, subId],
  );
  const loadFromSub = useWizard(s => s.loadFromSub);

  // Editing replaces the subscription, which must not happen while an
  // auto-buy order is still holding seats for it. Not gated on
  // autobuy_enabled: auto-buy may have been switched off since the order.
  const orders = useQuery({ queryKey: ["orders"], queryFn: listOrders });
  const liveOrder = (orders.data ?? []).some(
    o => o.subscription_id === subId
      && ["reserving", "awaiting_otp", "awaiting_payment", "paying"].includes(o.status),
  );

  const toggle = useMutation({
    mutationFn: () => patchSubscription(subId, { is_active: !sub?.is_active }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["subs"] }),
    onError: (err: any) => {
      haptic.notify("error");
      const code = err.response?.data?.error?.code;
      if (code === "slot_limit_reached") {
        // Resuming can legitimately fail: a free account has one slot, so a
        // second active subscription is rejected. Without this the row just
        // dimmed and sprang back, which reads as a dead button.
        toast.error("Slot to'lgan — boshqa xabarnomani pauza qiling yoki Premium oling");
        return;
      }
      if (code === "not_found" || code === "forbidden") {
        toast.error("Xabarnoma topilmadi");
        qc.invalidateQueries({ queryKey: ["subs"] });
        return;
      }
      toast.error(err.response?.data?.error?.message || err.message || "Bajarilmadi");
    },
  });

  const remove = useMutation({
    mutationFn: () => deleteSubscription(subId),
    onSuccess: () => {
      toast.success("O'chirildi");
      qc.invalidateQueries({ queryKey: ["subs"] });
      qc.invalidateQueries({ queryKey: ["me"] });
      navigate("/home", { replace: true });
    },
    onError: () => {
      haptic.notify("error");
      toast.error("O'chirib bo'lmadi");
    },
  });

  if (isLoading) return <StatusView kind="loading" />;
  if (!sub) {
    return (
      <StatusView
        kind="empty"
        header="Topilmadi"
        description="Bu xabarnoma o'chirilgan yoki mavjud emas."
      />
    );
  }

  const { Icon: BerthIcon, text: berthText } = berth(sub.berth);
  const seatRows = prefRows(sub.seat_prefs);
  const busy = toggle.isPending || remove.isPending;

  return (
    <Screen
      padded
      title={`${sub.dep_name} → ${sub.arr_name}`}
      subtitle={
        <span className="inline-flex items-center gap-2">
          <Badge variant={sub.is_active ? "success" : "muted"}>
            {sub.is_active ? "Aktiv" : "Pauzada"}
          </Badge>
        </span>
      }
    >
      <ListGroup label="Tafsilotlar">
        <ListRow
          before={<CalendarDays className="h-5 w-5 text-ink" strokeWidth={1.75} />}
          title={sub.travel_date}
          subtitle="Sana"
        />
        <ListRow
          before={<TrainFront className="h-5 w-5 text-ink" strokeWidth={1.75} />}
          title={sub.train_numbers.length ? sub.train_numbers.join(", ") : "Har qanday"}
          subtitle={sub.train_numbers.length > 1 ? `Poyezdlar · ${sub.train_numbers.length} ta` : "Poyezd"}
        />
        <ListRow
          before={<Armchair className="h-5 w-5 text-ink" strokeWidth={1.75} />}
          title={carTypeLabels(sub.car_types) || "Barchasi"}
          subtitle="Vagon turi"
        />
        {seatRows.length > 0 ? (
          seatRows.map(r => (
            <ListRow
              key={r.type}
              before={<LayoutGrid className="h-5 w-5 text-ink" strokeWidth={1.75} />}
              title={r.text}
              subtitle={`Joylar · ${r.type}`}
            />
          ))
        ) : (
          <ListRow
            before={<BerthIcon className="h-5 w-5 text-ink" strokeWidth={1.75} />}
            title={berthText}
            subtitle="Joy turi"
          />
        )}
        <ListRow
          before={<Activity className="h-5 w-5 text-ink" strokeWidth={1.75} />}
          title={sub.is_active ? "Aktiv" : "Pauzada"}
          subtitle="Holat"
        />
      </ListGroup>

      <ListGroup
        label="Avto sotib olish"
        footer={
          sub.train_numbers.length === 0
            ? "Poyezd tanlanmagan — avto sotib olish birinchi joy chiqqan istalgan poyezdga chipta oladi."
            : sub.autobuy_enabled
              ? "Chipta topilganda avtomatik bron qilinadi — sizga faqat SMS kod kerak bo'ladi"
              : "Yoqilsa, chipta topilgan paytda avtomatik bron qilinadi"
        }
      >
        <ListRow
          before={
            <Zap
              className={`h-5 w-5 ${sub.autobuy_enabled ? "text-coral" : "text-muted-soft"}`}
              strokeWidth={1.75}
            />
          }
          title={sub.autobuy_enabled ? "Yoqilgan" : "O'chirilgan"}
          subtitle={
            sub.autobuy_enabled
              ? sub.autobuy_friend_names?.length
                ? `${sub.autobuy_friend_names.length} yo'lovchi: ${sub.autobuy_friend_names.join(", ")}${sub.autobuy_lap_child_names?.length ? ` · quchoqda: ${sub.autobuy_lap_child_names.join(", ")}` : ""}${sub.autobuy_friend_names.length > 1 ? (sub.autobuy_seat_adjacency === "together" ? " · yonma-yon" : " · istalgan joy") : ""}`
                : sub.autobuy_friend_name
                  ? `Yo'lovchi: ${sub.autobuy_friend_name}`
                  : "Yo'lovchi tanlanmagan"
              : "Sozlash uchun bosing"
          }
          after={
            sub.autobuy_enabled ? (
              <Badge variant="coral">Faol</Badge>
            ) : undefined
          }
          onClick={() => navigate(`/sub/${subId}/autobuy`)}
          chevron
        />
      </ListGroup>

      <ListGroup label="Statistika">
        <ListRow
          title={new Date(sub.created_at).toLocaleString()}
          subtitle="Yaratilgan"
        />
        <ListRow
          title={sub.notif_count.toString()}
          subtitle="Yuborilgan xabarlar"
        />
        {sub.last_notified_at && (
          <ListRow
            title={new Date(sub.last_notified_at).toLocaleString()}
            subtitle="Oxirgi xabar"
          />
        )}
      </ListGroup>

      <ListGroup label="Boshqarish">
        <ListRow
          before={<Pencil className="h-5 w-5 text-ink" strokeWidth={1.75} />}
          title="Tahrirlash"
          subtitle={
            liveOrder
              ? "Buyurtma jarayonda — tugashini kuting"
              : "Sana, poyezd yoki vagonni o'zgartirish"
          }
          chevron={!liveOrder}
          disabled={busy || liveOrder}
          onClick={() => {
            haptic.selection();
            loadFromSub(sub);
            navigate("/new/confirm");
          }}
        />
        <ListRow
          before={
            sub.is_active ? (
              <Pause className="h-5 w-5 text-ink" strokeWidth={1.75} />
            ) : (
              <Play className="h-5 w-5 text-ink" strokeWidth={1.75} />
            )
          }
          title={sub.is_active ? "Pauza qilish" : "Davom ettirish"}
          disabled={busy}
          onClick={() => toggle.mutate()}
        />
        <ListRow
          before={<Trash2 className="h-5 w-5 text-error" strokeWidth={1.75} />}
          title="O'chirish"
          destructive
          disabled={busy}
          onClick={async () => {
            if (await showConfirm("O'chirishni xohlaysizmi?")) remove.mutate();
          }}
        />
      </ListGroup>
    </Screen>
  );
}
