BEGIN;

ALTER TABLE public.workspace_video_generations
    ADD COLUMN IF NOT EXISTS happywan_requested_duration_sec integer
    CHECK (happywan_requested_duration_sec IS NULL OR
           (provider IS NOT DISTINCT FROM 'happywan' AND
            (happywan_requested_duration_sec = -1 OR happywan_requested_duration_sec BETWEEN 2 AND 45)));

COMMIT;
