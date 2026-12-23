CREATE TABLE IF NOT EXISTS public.profiles (
    email        text PRIMARY KEY,
    display_name text,
    role         text NOT NULL DEFAULT 'member'
        CHECK (role IN ('member', 'officer', 'treasurer', 'president', 'admin')),
    committee_id integer,
    created_at   timestamptz DEFAULT now(),
    created_by   text
);
ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.profiles FROM anon, authenticated;
GRANT ALL ON public.profiles TO service_role;;
