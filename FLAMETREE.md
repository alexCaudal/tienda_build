# FinTienda application follow-up

The lead handler marks only new consented forms. The Netlify scheduled function
checks the same PostgreSQL queue every minute. At 5 minutes or later, during
10:00–20:00 America/Mexico_City, it can dispatch up to 10 calls per tick.
Overnight submissions wait for opening. Submissions older than 24 hours are
ignored. The clock starts on the first saved form, independent of redirects.
The latest application per phone wins. The worker respects no_llamar and a
12-hour call history window. A submitted form does not prove phone ownership.

## Production settings

Keep FT_CALLS_ENABLED unset until testing and approval. In Netlify scope these
variables to production Functions only. Never use a personal MCP login token.

- FT_VOICE_TOKEN: server-side bearer credential authorized for voice calls
  to agent 007708c5-10a4-4906-8e35-665c14d963e3. Rotate before expiry.
- FT_PRODUCTS: comma-separated product slugs (default vexi). An explicit *
  selects all product forms. The separate contact form is excluded.
- FT_CALLS_ENABLED: true to enable. Switch off to pause. Existing pending
  requests younger than 24 hours may be picked up when re-enabled.

Before enabling, verify the agent identifies itself as FinTienda throughout
the conversation and supports every enabled product. The first phrase is
overridden per call. The shared agent currently has card-specific instructions.
Verify caller ID, capacity and authorization for billable direct outbound calls.
A direct call bypasses the campaign. Maintain exclusions in no_llamar as well.
Only Mexican national 10-digit numbers are sent, prefixed with 52.

The worker writes an attempt to calls before dialing. ft_accepted means API
acceptance only. Investigate ft_rejected, ft_invalid and ft_unknown manually.
An interrupted worker will not redial. No call outcome webhook is installed.
Use the lead ID in calls to reconcile. No customer fields go into worker logs.

## Tests

Run node dev/ft-followup.test.mjs. For the PostgreSQL concurrency test, install
the existing dependencies at root and in dev, then run from dev:
node ft-postgres.mjs. Both suites use mock HTTP and never call a customer.
