CREATE TABLE IF NOT EXISTS public.llm_runs (
    run_id             integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    purpose            text NOT NULL CHECK (purpose IN ('categorize', 'spend_review')),
    model              text NOT NULL,
    status             text NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'done', 'failed', 'abandoned')),
    started_by         text NOT NULL,
    started_at         timestamptz NOT NULL DEFAULT now(),
    finished_at        timestamptz,
    rows_planned       integer NOT NULL DEFAULT 0 CHECK (rows_planned >= 0),
    calls_planned      integer NOT NULL DEFAULT 0 CHECK (calls_planned >= 0),
    calls_made         integer NOT NULL DEFAULT 0 CHECK (calls_made >= 0),
    input_tokens       integer NOT NULL DEFAULT 0,
    output_tokens      integer NOT NULL DEFAULT 0,
    cache_read_tokens  integer NOT NULL DEFAULT 0,
    cache_write_tokens integer NOT NULL DEFAULT 0,
    reserved_usd       numeric(10, 6) NOT NULL CHECK (reserved_usd >= 0),
    cost_usd           numeric(10, 6) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
    error              text
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_llm_runs_one_running
    ON public.llm_runs (status) WHERE status = 'running';

CREATE INDEX IF NOT EXISTS ix_llm_runs_started_at
    ON public.llm_runs (started_at);

CREATE TABLE IF NOT EXISTS public.spend_reviews (
    review_id              integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transaction_id         integer NOT NULL REFERENCES public.transactions (transactionid),
    booked_committee_id    integer NOT NULL,
    verdict                text NOT NULL CHECK (verdict IN ('fits', 'question', 'other_committee')),
    suggested_committee_id integer,
    confidence             numeric(4, 3) CHECK (confidence BETWEEN 0 AND 1),
    reason                 text CHECK (char_length(reason) <= 300),
    message_to_vp          text CHECK (char_length(message_to_vp) <= 500),
    status                 text NOT NULL
        CHECK (status IN ('cleared', 'open', 'resolved', 'dismissed')),
    run_id                 integer REFERENCES public.llm_runs (run_id),
    model                  text,
    prompt_version         text,
    reviewed_at            timestamptz DEFAULT now(),
    resolved_at            timestamptz,
    resolved_by            text,
    resolution_note        text,
    UNIQUE (transaction_id, booked_committee_id)
);

CREATE INDEX IF NOT EXISTS ix_spend_reviews_status
    ON public.spend_reviews (status);

ALTER TABLE public.llm_runs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.llm_runs FROM anon, authenticated;
GRANT ALL ON public.llm_runs TO service_role;

ALTER TABLE public.spend_reviews ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.spend_reviews FROM anon, authenticated;
GRANT ALL ON public.spend_reviews TO service_role;;
