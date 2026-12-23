CREATE TABLE IF NOT EXISTS public.statement_balances (
    id              integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account         text NOT NULL,
    period_start    date NOT NULL,
    period_end      date NOT NULL,
    opening_balance numeric NOT NULL,
    closing_balance numeric NOT NULL,
    source_file     text,
    recorded_at     timestamptz DEFAULT now(),
    CONSTRAINT statement_balances_period_key UNIQUE (account, period_start, period_end)
);;
