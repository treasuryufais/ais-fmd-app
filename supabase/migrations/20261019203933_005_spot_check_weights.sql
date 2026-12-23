ALTER TABLE public.labeled_examples
    ADD COLUMN IF NOT EXISTS sample_weight double precision;

COMMENT ON COLUMN public.labeled_examples.sample_weight IS
    'Spot-checks only: how many auto-applied rows this checked row stands for. '
    'NULL for other labels and for spot-checks recorded before weights existed.';;
