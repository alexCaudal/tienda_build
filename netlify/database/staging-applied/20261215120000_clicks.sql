-- Ad clicks that went to a company without our form (no lead): the Google Ads click id travels to the
-- affiliate network as sub1 = c-<id>, and the network's postback tells us whether the application was approved.
-- /api/ads/conversiones.csv hands the approved ones to Google Ads (offline conversion import).
-- No personal data: the product, Google's click ids and the postback events. purga.mjs deletes them.

CREATE TABLE clicks (
  id           uuid PRIMARY KEY,
  product      text NOT NULL,                   -- card slug: credmex, abea…
  gclid        text,                            -- Google Ads click ids (one of the three is set)
  gbraid       text,
  wbraid       text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  converted_at timestamptz,                     -- first approved postback: the conversion time sent to Google Ads
  status       text,                            -- latest status reported (aprobado stays once reached)
  events       jsonb NOT NULL DEFAULT '[]'::jsonb
);
CREATE INDEX clicks_converted_at ON clicks (converted_at) WHERE converted_at IS NOT NULL;
CREATE INDEX clicks_created_at ON clicks (created_at);
