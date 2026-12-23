CREATE OR REPLACE FUNCTION public.locked_term_for(p_date date)
RETURNS text
LANGUAGE sql
STABLE
SET search_path = public, pg_temp
AS $$
    SELECT t."Semester"
      FROM public.terms t
     WHERE t.locked
       AND p_date IS NOT NULL
       AND p_date BETWEEN t.start_date AND t.end_date
     ORDER BY t.start_date
     LIMIT 1;
$$;

CREATE OR REPLACE FUNCTION public.import_statement(
    p_records   jsonb,
    p_file_name text,
    p_actor     text
)
RETURNS TABLE (inserted integer, skipped integer)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_inserted integer := 0;
    v_total    integer := 0;
    v_id       integer;
    v_row      jsonb;
    v_blocked  text;
BEGIN
    SELECT string_agg(DISTINCT term, ', ' ORDER BY term)
      INTO v_blocked
      FROM (
          SELECT public.locked_term_for((r ->> 'transaction_date')::date) AS term
            FROM jsonb_array_elements(p_records) AS r
      ) candidates
     WHERE term IS NOT NULL;

    IF v_blocked IS NOT NULL THEN
        RAISE EXCEPTION
            '% is closed. Reopen the term on the Treasury page to import transactions dated inside it.',
            v_blocked
            USING ERRCODE = 'raise_exception';
    END IF;

    FOR v_row IN SELECT * FROM jsonb_array_elements(p_records)
    LOOP
        v_total := v_total + 1;

        INSERT INTO public.transactions
            (transaction_date, amount, details, budget_category,
             purpose, account, source_file, natural_key)
        VALUES (
            (v_row ->> 'transaction_date')::date,
            (v_row ->> 'amount')::numeric,
             v_row ->> 'details',
            NULLIF(v_row ->> 'budget_category', '')::integer,
            NULLIF(v_row ->> 'purpose', ''),
             v_row ->> 'account',
            p_file_name,
             v_row ->> 'natural_key'
        )
        ON CONFLICT (natural_key) WHERE natural_key IS NOT NULL DO NOTHING
        RETURNING transactionid INTO v_id;

        IF v_id IS NOT NULL THEN
            v_inserted := v_inserted + 1;
            INSERT INTO public.transaction_audit
                (transaction_id, action, new_value, actor)
            VALUES (v_id, 'insert', v_row ->> 'details', p_actor);
        END IF;
    END LOOP;

    INSERT INTO public.uploaded_files (file_name, row_count, uploaded_by)
    VALUES (p_file_name, v_inserted, p_actor)
    ON CONFLICT (file_name) DO UPDATE
        SET row_count = EXCLUDED.row_count,
            uploaded_at = now();

    RETURN QUERY SELECT v_inserted, v_total - v_inserted;
END;
$$;

DROP FUNCTION IF EXISTS public.apply_transaction_edits(jsonb, text);

CREATE OR REPLACE FUNCTION public.apply_transaction_edits(
    p_changes jsonb,
    p_actor   text
)
RETURNS TABLE (updated integer, unchanged integer, blocked integer, blocked_terms text)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_updated   integer := 0;
    v_unchanged integer := 0;
    v_blocked   integer := 0;
    v_terms     text[]  := ARRAY[]::text[];
    v_closed    text;
    v_row       jsonb;
    v_id        integer;
    v_purpose   text;
    v_committee integer;
    v_old       record;
BEGIN
    FOR v_row IN SELECT * FROM jsonb_array_elements(p_changes)
    LOOP
        v_id        := (v_row ->> 'transactionid')::integer;
        v_purpose   := NULLIF(v_row ->> 'purpose', '');
        v_committee := NULLIF(v_row ->> 'budget_category', '')::integer;

        SELECT purpose, budget_category, transaction_date INTO v_old
        FROM public.transactions WHERE transactionid = v_id;

        IF NOT FOUND THEN
            CONTINUE;
        END IF;

        v_closed := public.locked_term_for(v_old.transaction_date);
        IF v_closed IS NOT NULL THEN
            v_blocked := v_blocked + 1;
            IF NOT (v_closed = ANY (v_terms)) THEN
                v_terms := array_append(v_terms, v_closed);
            END IF;
            CONTINUE;
        END IF;

        IF v_old.purpose IS NOT DISTINCT FROM v_purpose
           AND v_old.budget_category IS NOT DISTINCT FROM v_committee THEN
            v_unchanged := v_unchanged + 1;
            CONTINUE;
        END IF;

        UPDATE public.transactions
           SET purpose = v_purpose, budget_category = v_committee
         WHERE transactionid = v_id;

        IF v_old.purpose IS DISTINCT FROM v_purpose THEN
            INSERT INTO public.transaction_audit
                (transaction_id, action, field, old_value, new_value, actor)
            VALUES (v_id, 'update', 'purpose', v_old.purpose, v_purpose, p_actor);
        END IF;

        IF v_old.budget_category IS DISTINCT FROM v_committee THEN
            INSERT INTO public.transaction_audit
                (transaction_id, action, field, old_value, new_value, actor)
            VALUES (v_id, 'update', 'budget_category',
                    v_old.budget_category::text, v_committee::text, p_actor);
        END IF;

        v_updated := v_updated + 1;
    END LOOP;

    RETURN QUERY SELECT
        v_updated,
        v_unchanged,
        v_blocked,
        array_to_string(v_terms, ', ');
END;
$$;;
