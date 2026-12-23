ALTER TABLE public.transactions ADD COLUMN IF NOT EXISTS source_file text;
ALTER TABLE public.transactions ADD COLUMN IF NOT EXISTS natural_key text;
ALTER TABLE public.transactions ADD COLUMN IF NOT EXISTS created_at timestamptz DEFAULT now();

CREATE UNIQUE INDEX IF NOT EXISTS ux_transactions_natural_key
    ON public.transactions (natural_key)
    WHERE natural_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_transactions_date
    ON public.transactions (transaction_date);
CREATE INDEX IF NOT EXISTS ix_transactions_committee
    ON public.transactions (budget_category);

ALTER TABLE public.terms ADD COLUMN IF NOT EXISTS locked boolean NOT NULL DEFAULT false;
ALTER TABLE public.terms ADD COLUMN IF NOT EXISTS locked_at timestamptz;
ALTER TABLE public.terms ADD COLUMN IF NOT EXISTS locked_by text;
ALTER TABLE public.terms ADD COLUMN IF NOT EXISTS dues_rates text;
ALTER TABLE public.terms ADD COLUMN IF NOT EXISTS dues_rates_verified boolean NOT NULL DEFAULT false;

ALTER TABLE public.uploaded_files ADD COLUMN IF NOT EXISTS row_count integer DEFAULT 0;
ALTER TABLE public.uploaded_files ADD COLUMN IF NOT EXISTS uploaded_by text;

CREATE TABLE IF NOT EXISTS public.transaction_audit (
    audit_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transaction_id integer,
    action         text NOT NULL,
    field          text,
    old_value      text,
    new_value      text,
    actor          text,
    changed_at     timestamptz DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_audit_txn
    ON public.transaction_audit (transaction_id);
CREATE INDEX IF NOT EXISTS ix_audit_changed_at
    ON public.transaction_audit (changed_at DESC);

CREATE TABLE IF NOT EXISTS public.merchants (
    merchant_id    integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    merchant_key   text NOT NULL UNIQUE,
    canonical_name text,
    committee_id   integer REFERENCES public.committees ("CommitteeID"),
    purpose        text,
    hit_count      integer DEFAULT 0,
    source         text DEFAULT 'learned',
    updated_at     timestamptz DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.labeled_examples (
    label_id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source            text NOT NULL,
    source_ref        text,
    era               text,
    transaction_id    integer,
    transaction_date  date,
    amount            numeric,
    details           text NOT NULL,
    account           text,
    committee_id      integer NOT NULL REFERENCES public.committees ("CommitteeID"),
    purpose           text,
    model_committee   integer,
    model_confidence  numeric,
    model_source      text,
    labeled_by        text NOT NULL,
    labeled_at        timestamptz DEFAULT now(),
    natural_key       text UNIQUE
);

CREATE INDEX IF NOT EXISTS ix_labeled_examples_source
    ON public.labeled_examples (source);
CREATE INDEX IF NOT EXISTS ix_labeled_examples_committee
    ON public.labeled_examples (committee_id);

CREATE TABLE IF NOT EXISTS public.members (
    member_id      integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    term_id        text NOT NULL REFERENCES public.terms ("TermID"),
    full_name      text NOT NULL,
    match_key      text NOT NULL,
    alt_keys       text,
    preferred_name text,
    claims_paid    boolean NOT NULL DEFAULT false,
    email          text,
    ufid           text,
    committee_id   integer REFERENCES public.committees ("CommitteeID"),
    notes          text,
    source_file    text,
    uploaded_by    text,
    uploaded_at    timestamptz DEFAULT now(),
    CONSTRAINT members_term_match_key UNIQUE (term_id, match_key)
);

CREATE INDEX IF NOT EXISTS ix_members_term ON public.members (term_id);;
