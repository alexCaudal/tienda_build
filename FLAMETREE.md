# FinTienda → Flametree Flows / Vexi pilot

This branch adds a scheduled Netlify function. It leaves the form, the lender redirect and the existing queue timing unchanged. No activation by default. One enrollment per minute at most, only initial Vexi application assistance. Excludes other offers, approval, decline and activation. When the Vexi API is off, pendiente_api normally becomes eligible after 60 minutes.

## Setup

1. Use a dedicated **Flows** campaign in https://portal.flametree.ai/flows/ for Mexican Spanish. Define text attributes phone, name, product, reason, lead_id. Map phone to the voice destination. Trigger on new participant creation only, with one outbound voice action using the approved Valeria agent and connected number. Configure allowed calling hours, opt-outs and suppression before dialing. Keep it paused during import validation. Check that the tenant uses the documented Flametree API, not a different FlameReach endpoint.
2. In Netlify Functions environment set FT_START_AT to the UTC launch boundary in YYYY-MM-DDTHH:mm:ssZ format. Only leads created on or after this instant qualify. Set FT_MODE=preview to count eligible rows without reserving or sending. Use isolated test data and a fresh cutoff before production. Set FT_FLOW_ID to the Flow campaign ID and FT_API_KEY to the tenant secret from Settings → Identity → Tenants. Keep the secret out of Git and the browser.
3. Run node --test dev/flametree.test.mjs. Deploy and use Run now on ft-vexi with preview first. For the first import use an isolated database containing only a consenting tester's application, a paused test Flow and FT_MODE=live. Verify one object_id matching the lead UUID, no duplicate after a second tick and no contact beyond that tester. A successful import does not confirm a call. Confirm voice routing with the tester before enabling production. Set FT_MODE=off to stop new imports and pause the Flow separately to stop queued calls.
4. Keep manual CSV reservation separate during the pilot. For results use the existing authenticated POST /api/cc/resultado with lead_id, resultado, origen=flametree and clave set to the unique call ID. Configure that integration separately or use manual result import. Record no_llamar immediately in both systems. FinTienda cannot cancel a participant already handed off. Verify consent wording and suppression handling before live traffic.

## Operations

Check Netlify logs for ft_vexi. ft_enrolled means one accepted record. The job clears cc_proximo on reservation so the normal queue cannot blindly redeliver it. Absence of a result requires reconciliation. ft_pending, ft_rejected or ft_unknown on an exported reservation pauses new automatic handoffs. Check the Flow by object_id before any replay. A changed status can supersede a reservation. Review state_changed in both systems.

    SELECT id, cc_estado, cc_resultado, cc_bloqueo
    FROM leads WHERE cc_estado='exportado' AND cc_proximo IS NULL
      AND cc_resultado IN ('ft_pending','ft_unknown','ft_rejected','ft_enrolled');

For a confirmed import record the actual outcome through the result endpoint. For a confirmed rejection correct the configuration and release only the affected reservation after confirming the participant is absent. Never clear the whole queue. Retry scheduling after a call remains with the existing manual queue. Monitor exported records daily.

API: https://docs.flametree.ai/api-reference/flametree/flametree-api
