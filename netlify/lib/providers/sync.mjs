// Conversions reported by the affiliate network (Sync, on Affise) for leads we sent with sub1 = lead id.
// Postback URL to set in the Sync partner panel (Postbacks → global postback, status "Any"):
//   https://<domain>/api/postback/sync?secret=<POSTBACK_SECRET_SYNC>&sub1={sub1}&goal={goal}&status={status}&sum={sum}&currency={currency}&offer={offerid}
// Affise status: 1 approved · 2 pending · 3 declined · 5 hold. A declined conversion means Sync or the
// advertiser rejected the conversion, not that the person was declined: the lead's status is left as it is.
// sub1 = c-<id> is an ad click without a lead (lib/ads.mjs): it comes back as click_id, not as a lead id.
// Only status 1 is an approval for Google Ads (approved: true); 2 and 5 still make the lead «convertido».
import { CLICK_PREFIX } from "../ads.mjs";

const STATUS = { 1: "aprobada", 2: "pendiente", 3: "rechazada", 5: "en hold" };

export default {
  id: "sync",

  parseEvent(p) {
    const st = String(p.status ?? "").trim();
    const goal = String(p.goal || "1").slice(0, 30);
    const pay = p.sum ? `, pago ${String(p.sum).slice(0, 12)} ${String(p.currency || "").slice(0, 6)}`.trimEnd() : "";
    const sub1 = String(p.sub1 || p.lead_id || "");
    const click = sub1.startsWith(CLICK_PREFIX) ? sub1.slice(CLICK_PREFIX.length) : "";
    return {
      lead_id: click ? "" : sub1,
      click_id: click,
      code: `sync_${goal}_${st || "x"}`.slice(0, 60),
      label: `Sync: meta ${goal}, ${STATUS[st] || st || "sin estatus"}${pay}`,
      status: ["1", "2", "5"].includes(st) ? "convertido" : null,
      approved: st === "1",
      payable: false, // Sync already has the conversion: nothing to relay
    };
  },
};
