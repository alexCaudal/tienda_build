// Runs every night: deletes leads whose last change is older than RETENTION_MONTHS (12 by default, as the
// privacy notice says), their lookups and their row in the call-center sheet, and old ad clicks (store.purge).
import { CONFIG } from "../lib/config.mjs";
import { purge } from "../lib/store.mjs";
import { clearLeadRow } from "../lib/sheets.mjs";

export default async () => {
  const r = await purge({ months: CONFIG.retentionMonths, onDelete: (lead) => clearLeadRow(lead.id) });
  console.log("purga", JSON.stringify(r));
  return new Response(JSON.stringify(r), { headers: { "content-type": "application/json" } });
};

export const config = { schedule: "17 9 * * *" }; // 09:17 UTC = 03:17 in Mexico City
