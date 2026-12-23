// Products without an API: the lead stays with us and the person goes to the company's site.
// With a Sync tracking link, sub1 carries our lead id (to match Sync's conversion report and postbacks
// with our leads) and sub2 says whether the person came through the form or straight from a button.
// Without a lead, an ad click with a Google click id is stored by /go/ and travels as sub1 = c-<click id>.
import { CLICK_PREFIX } from "../ads.mjs";

export default {
  id: "redirect",

  /** /go/ stores a click without a lead only where its id comes back in the network's postbacks. */
  takesClick: ({ oferta }) => Boolean(oferta.tracking),

  outboundUrl({ oferta, lead, arm, click }) {
    if (!oferta.tracking) return oferta.url;
    const u = new URL(oferta.tracking);
    if (lead) u.searchParams.set("sub1", lead.id);
    else if (click) u.searchParams.set("sub1", CLICK_PREFIX + click);
    if (arm) u.searchParams.set("sub2", arm === "f" ? "form" : "directo");
    return u.toString();
  },
};
