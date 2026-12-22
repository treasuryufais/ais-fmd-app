-- ===========================================================================
-- budget_buffers: the treasurer's hidden buffer on committee budgets.
-- Written 2026-12-22. Adds one empty table and changes nothing that exists.
--
-- `committeebudgets.budget_amount` stays the figure a VP sees on every page, in
-- the Streamlit app and on the new site. What the treasurer holds back on top
-- of it for one committee and term is stored here:
--
--     real budget = committeebudgets.budget_amount + budget_buffers.buffer_amount
--
-- It is its own table, not a column on `committeebudgets` or `terms`, because
-- both of those are read whole by pages a VP can open. No VP page reads this.
--
-- `buffer_percent` is the percentage the treasurer typed (10 = 10%), kept so
-- the form can show it again. `buffer_amount` is the dollars held back, stored
-- exactly so nothing has to be worked back from a rounded figure.
--
-- Until this runs, the new site's Treasury > Budgets page says the buffer is
-- not available on this database and saves budgets exactly as before. The
-- Streamlit app never reads the table.
--
-- Locked down the way 008 and 014 lock every table: RLS on, no policies, only
-- service_role. No foreign keys: `committees` is empty on live (see 013).
-- Every statement is safe to run twice.
-- ===========================================================================

CREATE TABLE IF NOT EXISTS public.budget_buffers (
    termid         text NOT NULL,
    committeeid    integer NOT NULL,
    buffer_percent numeric(5, 2) NOT NULL DEFAULT 0 CHECK (buffer_percent >= 0 AND buffer_percent <= 50),
    buffer_amount  numeric(12, 2) NOT NULL DEFAULT 0 CHECK (buffer_amount >= 0),
    updated_by     text,
    updated_at     timestamptz DEFAULT now(),
    PRIMARY KEY (termid, committeeid)
);

ALTER TABLE public.budget_buffers ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.budget_buffers FROM anon, authenticated;
GRANT ALL ON public.budget_buffers TO service_role;
