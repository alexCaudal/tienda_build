# FinTienda Vexi pilot on the private staging site

The Vexi form posts to the site's own `/api/lead` function. After validation,
consent and database storage, the function submits one participant to the
configured FlameReach Flow. FlameTree controls the voice agent, dialing time,
retry policy and results. The site has no dialer or scheduled import job.
It sends no historical leads, marketing preferences, last names or email.

## Enable one test

1. Deploy only the `lead` function to the private `tienda-build-valeria-staging`
   project. Its primary deployment context in Netlify is called `production`.
   Site identity is checked separately. Keep the public FinTienda site unchanged.
2. Set `FT_API_KEY` as a server-side Functions secret in the staging project.
   Use the tenant key authorized for the private Flow participants API.
3. Choose a fresh random test address under example.com. Configure
   `FT_REACH_PILOT` for the private project with a JSON object containing
   `flow` (campaign UUID), `contact` (hex SHA-256 of E.164 phone, newline and
   lowercase trimmed test email) and `expires` (UTC ISO timestamp within one
   hour). For manual staging builds, a temporary copy of
   `netlify/lib/ft-pilot-config.mjs` may export that object instead.
   The runtime setting takes priority. Keep the repository default null.
   Never commit the contact, its digest, a credential or a live test setting.
4. Use the actual Vexi form and mandatory consent. No other offer, number,
   email or deploy preview can trigger the test. The Flow should import
   `phone`, `client_name` and `is_test`. The site's lead UUID is the stable
   `object_id`. Omit `call_immediately` and schedule overrides.

## Verify the result

Check the form response and the site's `vexi_pilot` log with the lead UUID.
`created` or `updated` indicates one confirmed participant import. Check
the active Flow's uploads, participant and communication history separately
for dialing and completion. The site records the import in `leads.cc_resultado`.
It never fabricates a call record.

- `disabled` means the form was saved outside the pilot criteria.
- `no_key` means the server credential is missing. For `auth_401` or
  `auth_403`, check the tenant key and permission for the chosen Flow.
- `skipped` covers an existing reservation, opt-out or recent call.
- `rejected` indicates a refusal. `unknown`, `ft_pending` or a dropped response
  require reconciliation using the original object ID before any new test.

The unique `ft_reach_pilot` lookup reserves a test before transmission and
prevents replays across concurrent requests. Never release it automatically.
A fresh test requires an intentional new configuration. Expiration stops new
imports. A participant already accepted is managed in FlameReach.

## Local checks

With the root and dev dependencies installed, run the following from the root.
All external requests in these tests are simulated.

```sh
node --test dev/ft-followup.test.mjs
(cd dev && node ft-postgres.mjs && FT_DRIVER=neon-http node ft-postgres.mjs)
(cd dev && node run-tests.mjs && node test-sheets.mjs)
```
