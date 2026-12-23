CREATE TABLE IF NOT EXISTS public.committee_plan_lines (
    line_id      integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    committee_id integer NOT NULL,
    semester     text NOT NULL,
    purpose      text NOT NULL,
    amount       numeric(12, 2) NOT NULL CHECK (amount > 0),
    note         text CHECK (note IS NULL OR char_length(note) <= 200),
    updated_by   text,
    updated_at   timestamptz DEFAULT now(),
    UNIQUE (committee_id, semester, purpose)
);

CREATE TABLE IF NOT EXISTS public.budget_requests (
    request_id   integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    committee_id integer NOT NULL,
    semester     text NOT NULL,
    amount       numeric(12, 2) NOT NULL CHECK (amount > 0),
    reason       text NOT NULL CHECK (char_length(reason) BETWEEN 10 AND 500),
    requested_by text NOT NULL,
    requested_at timestamptz DEFAULT now(),
    UNIQUE (committee_id, semester)
);

ALTER TABLE public.committee_plan_lines ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.committee_plan_lines FROM anon, authenticated;
GRANT ALL ON public.committee_plan_lines TO service_role;

ALTER TABLE public.budget_requests ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.budget_requests FROM anon, authenticated;
GRANT ALL ON public.budget_requests TO service_role;;
