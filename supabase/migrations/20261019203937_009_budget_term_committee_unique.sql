DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'committeebudgets_term_committee_key'
           AND conrelid = 'public.committeebudgets'::regclass
    ) THEN
        ALTER TABLE public.committeebudgets
            ADD CONSTRAINT committeebudgets_term_committee_key UNIQUE (termid, committeeid);
    END IF;
END;
$$;;
