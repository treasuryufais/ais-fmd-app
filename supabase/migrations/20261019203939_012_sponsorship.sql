ALTER TABLE public.terms        ADD COLUMN IF NOT EXISTS sponsorship_goal numeric(12, 2);
ALTER TABLE public.transactions ADD COLUMN IF NOT EXISTS sponsor_name     text;;
