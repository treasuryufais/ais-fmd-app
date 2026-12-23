CREATE TABLE IF NOT EXISTS public.transaction_flags (
    flag_id                integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transaction_id         integer NOT NULL REFERENCES public.transactions (transactionid),
    booked_to_committee_id integer,
    flagged_by             text NOT NULL,
    note                   text NOT NULL
        CHECK (char_length(note) BETWEEN 5 AND 500),
    status                 text NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'resolved', 'dismissed')),
    flagged_at             timestamptz DEFAULT now(),
    resolved_at            timestamptz,
    resolved_by            text,
    resolution_note        text
);

CREATE INDEX IF NOT EXISTS ix_flags_status
    ON public.transaction_flags (status);

CREATE UNIQUE INDEX IF NOT EXISTS ux_flags_one_open
    ON public.transaction_flags (transaction_id) WHERE status = 'open';

ALTER TABLE public.transaction_flags ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.transaction_flags FROM anon, authenticated;
GRANT ALL ON public.transaction_flags TO service_role;;
