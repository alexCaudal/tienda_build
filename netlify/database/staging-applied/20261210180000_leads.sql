-- FinTienda: leads, lookups, call-center queue and call log.
-- Netlify applies every file of this folder, in name order, right before a deploy is published.
-- Never edit a file that was already applied: add a new one with a later number.

CREATE TABLE leads (
  id           text PRIMARY KEY,
  version      integer NOT NULL DEFAULT 1,      -- grows with every change: two writers never overwrite each other
  created_at   timestamptz NOT NULL,
  updated_at   timestamptz NOT NULL,            -- last change or last call: the retention job counts from here
  product      text NOT NULL,                   -- card slug: vexi, credmex…
  provider     text,                            -- integration that handles the product: vexi, redirect…
  status       text NOT NULL,                   -- lib/estados.mjs
  marketing    boolean,                         -- may we offer other products? null = not asked yet
  celular      text,                            -- 10 digits: one call per phone at a time, and "find this person"
  cc_motivo    text,                            -- why the call center should call (lib/llamadas.mjs); null = no call needed
  cc_estado    text,                            -- pendiente | exportado | hecho | agotado | humano | no_llamar
  cc_intentos  integer NOT NULL DEFAULT 0,
  cc_proximo   timestamptz,                     -- not before this moment
  cc_bloqueo   timestamptz,                     -- handed to the call platform until this moment
  cc_resultado text,                            -- result of the last call
  data         jsonb NOT NULL                   -- the whole lead as the functions use it
);
CREATE INDEX leads_updated_at ON leads (updated_at);
CREATE INDEX leads_product_status ON leads (product, status);
CREATE INDEX leads_cola ON leads (cc_proximo) WHERE cc_estado IN ('pendiente', 'exportado');
CREATE INDEX leads_celular ON leads (celular);

-- "who is this?" lookups. E-mail, phone and CURP are stored hashed; ext = "<integration>:<the company's id>".
CREATE TABLE lookups (
  kind    text NOT NULL,
  key     text NOT NULL,
  lead_id text NOT NULL REFERENCES leads (id) ON DELETE CASCADE,
  at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (kind, key)
);
CREATE INDEX lookups_lead ON lookups (lead_id);

-- affiliate ids we sent out: one click can produce more than one application
CREATE TABLE lead_tracks (
  track   text NOT NULL,
  lead_id text NOT NULL REFERENCES leads (id) ON DELETE CASCADE,
  n       bigserial,
  PRIMARY KEY (track, lead_id)
);
CREATE INDEX lead_tracks_lead ON lead_tracks (lead_id);

-- every call reported by the call center (AI platform or a person)
CREATE TABLE calls (
  id                 bigserial PRIMARY KEY,
  lead_id            text NOT NULL REFERENCES leads (id) ON DELETE CASCADE,
  at                 timestamptz NOT NULL DEFAULT now(),
  origen             text,
  motivo             text,
  resultado          text NOT NULL,
  resultado_original text,
  fecha_promesa      date,
  duracion_s         integer,
  notas              text,
  grabacion          text,
  datos              jsonb,
  clave              text UNIQUE                 -- the platform's call id, or a fingerprint of the row: the same
                                                 -- outcome file uploaded twice is counted once
);
CREATE INDEX calls_lead ON calls (lead_id, at);

-- People who asked not to be called. Only a fingerprint of the phone is kept, and it outlives the lead:
-- deleting a person's data must not put them back in the call queue if they apply again.
CREATE TABLE no_llamar (
  tel_hash text PRIMARY KEY,
  at       timestamptz NOT NULL DEFAULT now(),
  origen   text
);

CREATE TABLE orphan_events (
  id   bigserial PRIMARY KEY,
  at   timestamptz NOT NULL DEFAULT now(),
  data jsonb NOT NULL
);

CREATE TABLE rate_limits (
  hour    text NOT NULL,
  ip_hash text NOT NULL,
  n       integer NOT NULL DEFAULT 0,
  PRIMARY KEY (hour, ip_hash)
);

-- Flat view for reports and segments (one row per lead, the fields people filter by).
CREATE VIEW leads_vista AS
SELECT
  id, created_at, updated_at, product, status, marketing,
  data -> 'contact' ->> 'nombres'            AS nombres,
  data -> 'contact' ->> 'ap_paterno'         AS ap_paterno,
  data -> 'contact' ->> 'celular'            AS celular,
  data -> 'contact' ->> 'email'              AS email,
  data -> 'identity' ->> 'cp'                AS cp,
  data -> 'identity' ->> 'entidad_nac'       AS entidad_nac,
  data -> 'attribution' ->> 'utm_source'     AS utm_source,
  data -> 'attribution' ->> 'utm_campaign'   AS utm_campaign,
  data -> 'attribution' ->> 'utm_content'    AS utm_content,
  data -> 'origen' ->> 'pagina'              AS pagina_origen,   -- page the form was on (e.g. another brand's page)
  data -> 'perfil'                           AS perfil,
  cc_motivo, cc_estado, cc_intentos, cc_proximo, cc_resultado
FROM leads;
